#!/usr/bin/env python3
"""JSON-RPC session wrapper around OSWorld 2.1's DesktopEnv (qemu_attached) with
dual action support: GUI (pyautogui) + Guest Bash execution (/execute).
"""
import argparse
import json
import os
import pathlib
import re
import shutil
import sys
import time
import traceback
import requests

_RPC_OUT = sys.stdout
sys.stdout = sys.stderr

V2_ROOT = pathlib.Path(os.environ.get("OSWORLD_V2_ROOT", pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(V2_ROOT))
os.chdir(V2_ROOT)

try:
    import dotenv
    dotenv.load_dotenv(V2_ROOT / ".env", override=False)
except Exception:
    pass

os.environ.setdefault("OSWORLD_FILE_BASE_URL", str(V2_ROOT / "cache" / "osworld_v2_assets_v2.1"))
os.environ.setdefault("OSWORLD_BENCHMARK_RELEASE", "osworld-v2.1")
os.environ.setdefault("WEBSITE_HOST_SUFFIX", "site.hku.icu")

from desktop_env.desktop_env import DesktopEnv
from task_loader import find_task_class_path, load_task_from_file


NO_USER_SIMULATOR_REPLY = (
    "No interactive user simulator is configured for this task; "
    "proceed using local files/web apps."
)


def extract_task_instruction(task_obj) -> str:
    """Read a task's current instruction, preferring dict storage over class
    attributes because BaseTask(dict).__setattr__ writes into self[key] while
    getattr() hits stale class-level `instruction` attributes (Tasks 021, 026, 041).
    """
    if task_obj is None:
        return ""
    if isinstance(task_obj, dict) or (hasattr(task_obj, "get") and callable(getattr(task_obj, "get"))):
        try:
            val = task_obj.get("instruction", None)
        except TypeError:
            val = task_obj.get("instruction")
        if val:
            return str(val)
    val = getattr(task_obj, "instruction", "")
    return str(val) if val else ""


def resolve_post_reset_instruction(
    task_obj,
    env,
    obs=None,
    phases=None,
    pre_reset_instruction: str = "",
) -> str:
    """Resolve the authoritative instruction after env.reset(task_config=task_obj)."""
    if phases:
        first_phase = phases[0]
        if isinstance(first_phase, dict) and first_phase.get("instruction"):
            return str(first_phase["instruction"])
    post_task_instr = extract_task_instruction(task_obj)
    if post_task_instr and post_task_instr != pre_reset_instruction:
        return post_task_instr
    obs_instr = obs.get("instruction") if isinstance(obs, dict) else None
    env_instr = getattr(env, "instruction", None)
    for cand in (obs_instr, env_instr, post_task_instr, pre_reset_instruction):
        if cand:
            return str(cand)
    return ""


def query_user_simulator(env, question: str) -> str:
    """Query env.user_simulator.respond(...) matching official OSWorld 2.1 semantics."""
    sim = getattr(env, "user_simulator", None)
    if sim is None:
        return NO_USER_SIMULATOR_REPLY
    answer = sim.respond(question if question else "")
    return "" if answer is None else str(answer)


def emit(payload: dict) -> None:
    _RPC_OUT.write(json.dumps(payload, default=str) + "\n")
    _RPC_OUT.flush()


def write_json(path: pathlib.Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2, default=str))


_SETUP_CACHE_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}_",
    re.IGNORECASE,
)


def prune_setup_asset_copies(cache_root: pathlib.Path) -> None:
    """Delete large UUID-prefixed setup asset copies after env.reset() while
    preserving env.cache_dir and stateful website cookie JSONs needed by evaluate().
    """
    if not cache_root.exists():
        return
    try:
        for p in cache_root.rglob("*"):
            if p.is_file() and _SETUP_CACHE_UUID_RE.match(p.name):
                try:
                    p.unlink()
                except Exception:
                    pass
    except Exception:
        pass


def guest_bash(guest_base: str, script: str, timeout: int = 240) -> dict:
    env_prefix = (
        "export DISPLAY=${DISPLAY:-:0}\n"
        "export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}\n"
        "export DBUS_SESSION_BUS_ADDRESS=${DBUS_SESSION_BUS_ADDRESS:-unix:path=/run/user/$(id -u)/bus}\n"
        "export PATH=\"$HOME/.local/bin:$PATH\"\n"
    )
    bash_script = "#!/bin/bash\n" + env_prefix + script + "\n"
    r = requests.post(
        guest_base + "/run_bash_script",
        json={"script": bash_script, "timeout": timeout},
        timeout=timeout + 30,
    )
    if r.status_code in (404, 405, 501):
        wrapped = (
            "export DISPLAY=${DISPLAY:-:0}; "
            "export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}; "
            "export DBUS_SESSION_BUS_ADDRESS=${DBUS_SESSION_BUS_ADDRESS:-unix:path=/run/user/$(id -u)/bus}; "
            + script
        )
        r = requests.post(
            guest_base + "/execute",
            json={"command": ["bash", "-lc", wrapped]},
            timeout=timeout + 30,
        )
        r.raise_for_status()
        return r.json()
    if r.status_code == 500:
        try:
            data = r.json()
            if isinstance(data, dict) and ("output" in data or "message" in data):
                return {
                    "status": data.get("status", "error"),
                    "output": data.get("output") or "",
                    "error": data.get("error") or data.get("message") or "",
                    "returncode": data.get("returncode", -1),
                }
        except Exception:
            pass
    r.raise_for_status()
    return r.json()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--max-steps", type=int, default=120)
    parser.add_argument("--environment", type=pathlib.Path, required=True)
    parser.add_argument("--model", default="super-powers-ai-mac-neon-v2.1")
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()

    environment = json.loads(args.environment.read_text())
    guest_base = environment["server_url"].rstrip("/")

    out_dir = V2_ROOT / "runs" / args.suite / "tasks" / args.task
    if (out_dir / "evaluation.json").exists() and not args.overwrite:
        emit({"event": "error", "error": f"Task already evaluated: {out_dir / 'evaluation.json'}"})
        return 1
    out_dir.mkdir(parents=True, exist_ok=True)

    task_path = find_task_class_path(args.task, str(V2_ROOT / "evaluation_examples"), domain="tasks", eval_version="v2")
    if not task_path:
        emit({"event": "error", "error": f"Task file not found for task_id={args.task}"})
        return 1
    task_obj = load_task_from_file(task_path)
    if isinstance(task_obj, type):
        task_obj = task_obj()
    pre_reset_instruction = extract_task_instruction(task_obj)
    instruction = pre_reset_instruction

    write_json(
        out_dir / "provenance.json",
        {
            "task_id": args.task,
            "task_file": task_path,
            "benchmark_release": "osworld-v2.1",
            "model": args.model,
            "action_space": "pyautogui+bash",
            "environment": environment,
            "started_at": time.time(),
        },
    )

    env = DesktopEnv(
        provider_name="qemu_attached",
        path_to_vm=str(args.environment),
        snapshot_name=environment["snapshot"],
        action_space="pyautogui",
        cache_dir=str(out_dir / "cache"),
        screen_size=(1920, 1080),
        headless=True,
        require_a11y_tree=False,
        require_terminal=False,
        os_type="Ubuntu",
    )
    env.server_port = str(env.server_port)

    traj_path = out_dir / "trajectory.jsonl"
    if args.overwrite and traj_path.exists():
        traj_path.unlink()

    step_no = 0
    action_count = 0
    terminal_stepped = False

    try:
        obs = env.reset(task_config=task_obj)
        prune_setup_asset_copies(out_dir / "cache")
        phases = []
        get_phases_fn = getattr(task_obj, "get_phases", None)
        if callable(get_phases_fn):
            phases = list(get_phases_fn() or [])
        phase_idx = 0
        phase_results = []
        phase_total_score = 0.0
        phase_final_evaluated = False
        instruction = resolve_post_reset_instruction(
            task_obj,
            env,
            obs=obs,
            phases=phases,
            pre_reset_instruction=pre_reset_instruction,
        )
        if instruction:
            env.instruction = instruction
            user_sim = getattr(env, "user_simulator", None)
            if user_sim is not None and getattr(user_sim, "instruction", None) != instruction:
                try:
                    user_sim.reset(instruction=instruction)
                except Exception:
                    pass

        guest_date = ""
        try:
            init_cmd = (
                "(DISPLAY=:0 xrandr --output Virtual-1 --mode 1920x1080 || true; "
                "DISPLAY=:0 xset s off -dpms s noblank || true; "
                "gsettings set org.gnome.desktop.session idle-delay 0 || true; "
                "gsettings set org.gnome.desktop.screensaver lock-enabled false || true; "
                "DISPLAY=:0 xdotool mousemove_relative 1 0 || true) >/dev/null 2>&1; "
                "date -Iseconds && date"
            )
            gd = guest_bash(guest_base, init_cmd, timeout=25)
            guest_date = (gd.get("output") or "").strip()
        except Exception:
            pass

        if not obs or not obs.get("screenshot"):
            obs = None
            for _attempt in range(20):
                try:
                    cand = env._get_obs()
                    if cand and cand.get("screenshot"):
                        obs = cand
                        break
                except Exception:
                    pass
                try:
                    r = requests.get(f"{guest_base}/screenshot", timeout=15)
                    if r.status_code == 200 and r.content:
                        obs = {"screenshot": r.content}
                        break
                except Exception:
                    pass
                time.sleep(3.0)
        if not obs or not obs.get("screenshot"):
            raise RuntimeError("Guest screenshot remained None after 20 attempts on reset")
        init_png = out_dir / "step-000.png"
        last_png_bytes = obs["screenshot"]
        init_png.write_bytes(last_png_bytes)
        (out_dir / "initial.png").write_bytes(last_png_bytes)

        has_user_simulator = bool(getattr(env, "user_simulator", None) is not None)
        emit(
            {
                "event": "ready",
                "task_id": args.task,
                "instruction": instruction,
                "screenshot": str(init_png),
                "screenshot_path": str(init_png),
                "guest_date": guest_date,
                "run_dir": str(out_dir),
                "has_user_simulator": has_user_simulator,
            }
        )

        for raw_line in sys.stdin:
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            msg = json.loads(raw_line)
            cmd = msg.get("cmd")

            if cmd == "step":
                action_type = str(msg.get("action_type", "gui")).strip().lower()
                action = str(msg.get("action", "")).strip()
                pause = float(msg.get("pause", 1.5))
                thought = msg.get("thought", "")
                need_screenshot_raw = msg.get("need_screenshot", True)
                need_screenshot = True if need_screenshot_raw is None else bool(need_screenshot_raw)

                upper_act = action.upper()
                if action_type in ("done", "fail", "wait"):
                    upper_act = action_type.upper()

                if action_type == "ask_user":
                    capture_screenshot = False
                else:
                    capture_screenshot = not (
                        action_type == "bash"
                        and upper_act not in ("DONE", "FAIL", "WAIT")
                        and not need_screenshot
                    )

                bash_out = None
                bash_err = None
                bash_rc = None
                user_reply = None
                done = False
                obs = None
                step_no += 1

                next_phase_info = None
                if action_type == "ask_user":
                    user_reply = query_user_simulator(env, action)
                    done = False
                elif upper_act in ("DONE", "FAIL", "WAIT"):
                    if upper_act == "DONE" and phases:
                        cur_p = phases[phase_idx]
                        p_score = float(cur_p["evaluate"](env)) if callable(cur_p.get("evaluate")) else 0.0
                        phase_total_score += p_score
                        phase_results.append({
                            "phase_index": phase_idx + 1,
                            "phase_name": cur_p.get("name", f"Phase {phase_idx + 1}"),
                            "score": p_score,
                        })
                        gate_min = cur_p.get("gate_min_score")
                        gated_out = (gate_min is not None and p_score < float(gate_min)) or (bool(cur_p.get("gate")) and p_score <= 0.0)
                        if (not gated_out) and (phase_idx + 1) < len(phases):
                            phase_idx += 1
                            np_obj = phases[phase_idx]
                            if callable(np_obj.get("setup")):
                                np_obj["setup"](env.setup_controller, use_proxy=bool(getattr(task_obj, "proxy", False)))
                            time.sleep(float(np_obj.get("pause_after_setup_seconds", 5)))
                            env.instruction = np_obj["instruction"]
                            obs = env._get_obs()
                            done = False
                            next_phase_info = {
                                "phase_index": phase_idx + 1,
                                "phase_name": np_obj.get("name", f"Phase {phase_idx + 1}"),
                                "instruction": np_obj["instruction"],
                            }
                        else:
                            phase_final_evaluated = True
                            terminal_stepped = True
                            obs, reward, done, info = env.step("DONE", pause=0)
                    elif upper_act == "WAIT":
                        env.is_environment_used = True
                        env.action_history.append("WAIT")
                        if pause > 0:
                            time.sleep(pause)
                        obs = env._get_obs()
                        done = False
                    else:
                        if upper_act in ("DONE", "FAIL"):
                            terminal_stepped = True
                        obs, reward, done, info = env.step(upper_act, pause=0)
                elif action_type == "bash":
                    action_count += 1
                    try:
                        res = guest_bash(guest_base, action, timeout=240)
                        bash_out = (res.get("output") or "")[:8000]
                        bash_err = (res.get("error") or "")[:4000]
                        bash_rc = res.get("returncode", 0)
                    except Exception as exc:
                        bash_out = ""
                        bash_err = str(exc)
                        bash_rc = -1
                    env.is_environment_used = True
                    env.action_history.append(f"BASH: {action[:200]}")
                    if pause > 0:
                        time.sleep(min(pause, 10.0))
                    if capture_screenshot:
                        obs = env._get_obs()
                else:
                    action_count += 1
                    obs, reward, done, info = env.step(action, pause=pause)

                step_png = None
                if capture_screenshot:
                    if not obs or not obs.get("screenshot"):
                        try:
                            guest_bash(
                                guest_base,
                                "DISPLAY=:0 xset s reset >/dev/null 2>&1 || true; "
                                "DISPLAY=:0 xdotool mousemove_relative 1 0 >/dev/null 2>&1 || true",
                                timeout=10,
                            )
                        except Exception:
                            pass
                        try:
                            r_ss = requests.get(f"{guest_base}/screenshot", timeout=5)
                            if r_ss.status_code == 200 and r_ss.content:
                                obs = {"screenshot": r_ss.content}
                        except Exception:
                            pass

                    step_png = out_dir / f"step-{step_no:03d}.png"
                    if obs and obs.get("screenshot"):
                        png_bytes = obs["screenshot"]
                        last_png_bytes = png_bytes
                    else:
                        png_bytes = last_png_bytes
                    step_png.write_bytes(png_bytes)

                step_png_str = str(step_png) if step_png is not None else None
                traj_entry = {
                    "step": step_no,
                    "action_type": action_type,
                    "thought": thought,
                    "action": action,
                    "pause": pause,
                    "need_screenshot": capture_screenshot,
                    "bash_returncode": bash_rc,
                    "bash_output": bash_out,
                    "bash_error": bash_err,
                    "done": bool(done),
                    "screenshot": step_png_str,
                    "at": time.time(),
                }
                if action_type == "ask_user":
                    traj_entry["question"] = action
                    traj_entry["user_reply"] = user_reply
                    traj_entry["user_answer"] = user_reply
                with traj_path.open("a") as tf:
                    tf.write(json.dumps(traj_entry) + "\n")

                emit(
                    {
                        "event": "stepped",
                        "step": step_no,
                        "screenshot": step_png_str,
                        "screenshot_path": step_png_str,
                        "done": bool(done),
                        "bash_returncode": bash_rc,
                        "bash_output": bash_out,
                        "bash_error": bash_err,
                        "user_reply": user_reply,
                        "next_phase": next_phase_info,
                    }
                )

            elif cmd == "evaluate":
                actor_state = msg.get("actor_state", "succeeded")
                terminal_action = msg.get("terminal_action")
                if terminal_action in ("DONE", "FAIL") and not terminal_stepped:
                    env.step(terminal_action, pause=0)
                    terminal_stepped = True

                if phases:
                    if not phase_final_evaluated and phase_idx < len(phases):
                        cur_p = phases[phase_idx]
                        p_score = float(cur_p["evaluate"](env)) if callable(cur_p.get("evaluate")) else 0.0
                        phase_total_score += p_score
                        phase_results.append({
                            "phase_index": phase_idx + 1,
                            "phase_name": cur_p.get("name", f"Phase {phase_idx + 1}"),
                            "score": p_score,
                        })
                        phase_final_evaluated = True
                    score = round(max(0.0, min(1.0, phase_total_score)), 4)
                    eval_details = {"score": score, "phases": phase_results}
                else:
                    raw_eval = env.evaluate()
                    if isinstance(raw_eval, dict):
                        score = float(raw_eval.get("score", raw_eval.get("total_score", 0.0)))
                        eval_details = raw_eval
                    else:
                        score = float(raw_eval)
                        eval_details = None

                final_obs = env._get_obs()
                if final_obs and final_obs.get("screenshot"):
                    (out_dir / "final.png").write_bytes(final_obs["screenshot"])

                eval_record = {
                    "score": score,
                    "strict_pass": score >= 0.999,
                    "task_id": args.task,
                    "benchmark_release": "osworld-v2.1",
                    "evaluated_at": time.time(),
                    "actor_state": actor_state,
                    "terminal_action": terminal_action,
                    "runner_iterations": step_no,
                    "action_count": action_count,
                    "max_steps": args.max_steps,
                    "model": args.model,
                    "eval_details": eval_details,
                }
                write_json(out_dir / "evaluation.json", eval_record)
                emit(
                    {
                        "event": "evaluated",
                        "score": score,
                        "strict_pass": score >= 0.999,
                        "evaluation_path": str(out_dir / "evaluation.json"),
                    }
                )
                break

            elif cmd == "quit":
                emit({"event": "closed"})
                break
    except Exception as exc:
        emit({"event": "error", "error": str(exc), "traceback": traceback.format_exc()})
        return 1
    finally:
        try:
            env.close()
        except Exception:
            pass
        cache_dir = out_dir / "cache"
        if cache_dir.exists():
            shutil.rmtree(cache_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
