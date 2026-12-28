#!/usr/bin/env python3
"""Public OSWorld 2.1 Runner for Independent Verification (Super Powers AI + Gemini Neon).

Connects the thin public client (`mm_agents/superpowers_api_agent.py`) to upstream
`xlang-ai/OSWorld-V2` (`osworld-v2.1`) with:
  - Standard GUI (`pyautogui`) actions via `env.step(action)`
  - Guest Bash execution via the VM's `/run_bash_script` endpoint (with `/execute` fallback),
    passing `{returncode, stdout, stderr}` back to `SuperPowersAPIAgent` on the next turn
  - Interactive User Simulator integration via `env.user_simulator.respond(question)`,
    passing the exact simulated user reply back to `SuperPowersAPIAgent` as `last_user_reply`
  - Multi-phase task support (`task_obj.get_phases()`) and `need_screenshot` optimization
  - Unmodified official `env.evaluate()` scoring and full per-task `trajectory.jsonl` logging

All model weights, system prompts, and multi-turn orchestration remain private behind
`SUPERS_OSWORLD_API_URL` (POST `/v1/osworld/step` and `/v1/osworld/reset`).

Example launch command (upstream OSWorld-V2 repo root):
    export SUPERS_OSWORLD_API_URL="https://api.getsupers.com"
    export SUPERS_OSWORLD_API_KEY="<verification-token>"
    export WEBSITE_HOST_SUFFIX="site.hku.icu"
    python runners/run_osworld_v21_public.py \
        --osworld_v2_root /path/to/OSWorld-V2 \
        --provider_name aws \
        --manifest evaluation_examples/test_v2.json \
        --result_dir ./results/superpowers_v21 \
        --max_steps 110
"""
import argparse
import json
import os
import pathlib
import shutil
import sys
import time
from typing import Any, Dict, List, Optional
import requests


NO_USER_SIMULATOR_REPLY = (
    "No interactive user simulator is configured for this task; "
    "proceed using local files/web apps."
)


def resolve_guest_base_url(env) -> str:
    vm_ip = getattr(env, "vm_ip", None) or "127.0.0.1"
    server_port = getattr(env, "server_port", None) or 5000
    return f"http://{vm_ip}:{server_port}"


def make_guest_bash_fn(guest_base: str, timeout: int = 240):
    """Invoke the guest VM's `/run_bash_script` (falling back to `/execute`) and return
    `{returncode, output, error}` to `SuperPowersAPIAgent.predict(...)`.
    """
    def _run_bash(script: str) -> Dict[str, Any]:
        env_prefix = (
            "export DISPLAY=${DISPLAY:-:0}\n"
            "export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}\n"
            "export DBUS_SESSION_BUS_ADDRESS=${DBUS_SESSION_BUS_ADDRESS:-unix:path=/run/user/$(id -u)/bus}\n"
            'export PATH="$HOME/.local/bin:$PATH"\n'
        )
        bash_script = "#!/bin/bash\n" + env_prefix + script + "\n"
        r = requests.post(
            f"{guest_base.rstrip('/')}/run_bash_script",
            json={"script": bash_script, "timeout": timeout},
            timeout=timeout + 30,
        )
        if r.status_code in (404, 405, 501):
            wrapped = env_prefix.replace("\n", "; ") + script
            r = requests.post(
                f"{guest_base.rstrip('/')}/execute",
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

    return _run_bash


def make_user_simulator_fn(env):
    """Return a callback calling `env.user_simulator.respond(question)` (or None if disabled)."""
    sim = getattr(env, "user_simulator", None)
    if sim is None:
        return None

    def _ask_user(question: str) -> str:
        answer = sim.respond(question if question else "")
        return "" if answer is None else str(answer)

    return _ask_user


def extract_task_instruction(task_obj) -> str:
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


def extract_instruction(task_obj, env, obs, phases, pre_reset_instruction: str = "") -> str:
    if phases and isinstance(phases[0], dict) and phases[0].get("instruction"):
        return str(phases[0]["instruction"])
    post_task_instr = extract_task_instruction(task_obj)
    if post_task_instr and post_task_instr != pre_reset_instruction:
        return post_task_instr
    obs_instr = obs.get("instruction") if isinstance(obs, dict) else None
    env_instr = getattr(env, "instruction", None)
    for cand in (obs_instr, env_instr, post_task_instr, pre_reset_instruction):
        if cand:
            return str(cand)
    return ""


def run_task(
    env,
    agent,
    task_id: str,
    task_obj,
    out_dir: pathlib.Path,
    max_steps: int,
    max_task_seconds: float,
) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    traj_path = out_dir / "trajectory.jsonl"
    if traj_path.exists():
        traj_path.unlink()

    agent.reset()
    pre_reset_instruction = extract_task_instruction(task_obj)
    obs = env.reset(task_config=task_obj)
    guest_base = resolve_guest_base_url(env)
    guest_bash_fn = make_guest_bash_fn(guest_base, timeout=240)

    phases = list(task_obj.get_phases() or []) if callable(getattr(task_obj, "get_phases", None)) else []
    phase_idx = 0
    phase_results: List[Dict[str, Any]] = []
    phase_total_score = 0.0
    phase_final_evaluated = False

    instruction = extract_instruction(task_obj, env, obs, phases, pre_reset_instruction=pre_reset_instruction)
    if instruction:
        env.instruction = instruction
        sim = getattr(env, "user_simulator", None)
        if sim is not None and getattr(sim, "instruction", None) != instruction:
            try:
                sim.reset(instruction=instruction)
            except Exception:
                pass

    user_simulator_fn = make_user_simulator_fn(env)
    has_user_simulator = user_simulator_fn is not None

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
        gd = guest_bash_fn(init_cmd)
        guest_date = (gd.get("output") or "").strip()
    except Exception:
        pass

    if not obs or not obs.get("screenshot"):
        obs = env._get_obs()
    if obs and obs.get("screenshot"):
        (out_dir / "step-000.png").write_bytes(obs["screenshot"])

    terminal_action = None
    action_count = 0
    step_no = 0
    t0 = time.monotonic()

    for step_idx in range(1, max_steps + 1):
        elapsed = time.monotonic() - t0
        if max_task_seconds > 0 and elapsed >= max_task_seconds:
            break
        budget_note = ""
        if max_task_seconds > 0 and (max_task_seconds - elapsed) <= 180.0:
            budget_note = f"\nNote: ~{int(max(0, max_task_seconds - elapsed))}s remaining; finalize and verify deliverables."

        step_no = step_idx
        bash_record: Dict[str, Any] = {}
        qa_record: Dict[str, Any] = {}

        def _logged_bash(cmd: str) -> Dict[str, Any]:
            nonlocal action_count
            action_count += 1
            try:
                res = guest_bash_fn(cmd)
            except Exception as exc:
                res = {"returncode": -1, "output": "", "error": str(exc)}
            bash_record["command"] = cmd
            bash_record["returncode"] = res.get("returncode", 0)
            bash_record["output"] = (res.get("output") or "")[:8000]
            bash_record["error"] = (res.get("error") or "")[:4000]
            env.is_environment_used = True
            env.action_history.append(f"BASH: {cmd[:200]}")
            return res

        def _logged_ask_user(question: str) -> str:
            reply = user_simulator_fn(question) if user_simulator_fn else NO_USER_SIMULATOR_REPLY
            qa_record["question"] = question
            qa_record["user_reply"] = reply
            return reply

        thought, actions = agent.predict(
            instruction=instruction,
            obs=obs or {},
            guest_bash_fn=_logged_bash,
            user_simulator_fn=_logged_ask_user,
            has_user_simulator=has_user_simulator,
            guest_date=guest_date,
            budget_note=budget_note,
        )
        act = actions[0] if actions else "WAIT"
        upper_act = act.strip().upper()
        done = False
        capture_screenshot = True

        if qa_record:
            # User simulator Q&A turn: reply is stored in agent.last_user_reply for next predict()
            action_type = "ask_user"
            logged_action = qa_record["question"]
            capture_screenshot = False
            obs = {}
        elif bash_record:
            # Bash turn: output is stored in agent.last_bash_result for next predict()
            action_type = "bash"
            logged_action = bash_record["command"]
            capture_screenshot = bool(agent.last_need_screenshot)
            time.sleep(min(max(0.0, float(getattr(agent, "last_pause", 0.5))), 10.0))
            obs = env._get_obs() if capture_screenshot else {}
        elif upper_act == "DONE" and phases:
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
            action_type = "done"
            logged_action = "DONE"
            if (not gated_out) and (phase_idx + 1) < len(phases):
                phase_idx += 1
                np_obj = phases[phase_idx]
                if callable(np_obj.get("setup")):
                    np_obj["setup"](env.setup_controller, use_proxy=bool(getattr(task_obj, "proxy", False)))
                time.sleep(float(np_obj.get("pause_after_setup_seconds", 5)))
                instruction = np_obj["instruction"]
                env.instruction = instruction
                obs = env._get_obs()
            else:
                phase_final_evaluated = True
                terminal_action = "DONE"
                obs, _reward, done, _info = env.step("DONE", pause=0)
        elif upper_act in ("DONE", "FAIL"):
            terminal_action = upper_act
            obs, _reward, done, _info = env.step(upper_act, pause=0)
            action_type = upper_act.lower()
            logged_action = upper_act
        elif upper_act == "WAIT":
            env.is_environment_used = True
            env.action_history.append("WAIT")
            time.sleep(float(getattr(agent, "last_pause", 2.0)))
            obs = env._get_obs()
            action_type = "wait"
            logged_action = "WAIT"
        else:
            action_count += 1
            obs, _reward, done, _info = env.step(act, pause=float(getattr(agent, "last_pause", 1.5)))
            action_type = "gui"
            logged_action = act

        step_png_name = None
        if capture_screenshot and obs and obs.get("screenshot"):
            step_png = out_dir / f"step-{step_no:03d}.png"
            step_png.write_bytes(obs["screenshot"])
            step_png_name = step_png.name

        entry: Dict[str, Any] = {
            "step": step_no,
            "action_type": action_type,
            "thought": thought,
            "action": logged_action,
            "need_screenshot": capture_screenshot,
            "bash_returncode": bash_record.get("returncode"),
            "bash_output": bash_record.get("output"),
            "bash_error": bash_record.get("error"),
            "done": bool(done),
            "screenshot": step_png_name,
            "at": time.time(),
        }
        if qa_record:
            entry["question"] = qa_record["question"]
            entry["user_reply"] = qa_record["user_reply"]
        with traj_path.open("a", encoding="utf-8") as tf:
            tf.write(json.dumps(entry, ensure_ascii=False) + "\n")

        if terminal_action in ("DONE", "FAIL") or done:
            break

    if terminal_action not in ("DONE", "FAIL"):
        env.step("DONE", pause=0)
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
        score = round(max(0.0, min(1.0, phase_total_score)), 4)
        eval_details: Any = {"score": score, "phases": phase_results}
    else:
        raw_eval = env.evaluate()
        if isinstance(raw_eval, dict):
            score = float(raw_eval.get("score", raw_eval.get("total_score", 0.0)))
            eval_details = raw_eval
        else:
            score = float(raw_eval)
            eval_details = None

    record = {
        "benchmark": "osworld-v2.1",
        "task_id": task_id,
        "score": score,
        "strict_pass": score >= 0.999,
        "steps": step_no,
        "action_count": action_count,
        "has_user_simulator": has_user_simulator,
        "terminal_action": terminal_action,
        "eval_details": eval_details,
        "evaluated_at": time.time(),
    }
    (out_dir / "evaluation.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


def main() -> int:
    p = argparse.ArgumentParser(description="Public OSWorld 2.1 verification runner for SuperPowersAPIAgent.")
    p.add_argument("--osworld_v2_root", required=True, help="Path to xlang-ai/OSWorld-V2 checkout (osworld-v2.1).")
    p.add_argument("--provider_name", default="aws", help="DesktopEnv provider: aws, docker, vmware, qemu_attached.")
    p.add_argument("--path_to_vm", default=None, help="VM path / environment.json (required for vmware/qemu_attached).")
    p.add_argument("--region", default="us-east-1", help="AWS region when provider_name=aws.")
    p.add_argument("--snapshot_name", default="init_state")
    p.add_argument("--manifest", default="evaluation_examples/test_v2.json")
    p.add_argument("--result_dir", default="./results/superpowers_v21")
    p.add_argument("--api_url", default=os.environ.get("SUPERS_OSWORLD_API_URL", "http://127.0.0.1:8787"))
    p.add_argument("--api_key", default=os.environ.get("SUPERS_OSWORLD_API_KEY", ""))
    p.add_argument("--website_host_suffix", default=os.environ.get("WEBSITE_HOST_SUFFIX", "site.hku.icu"))
    p.add_argument("--max_steps", type=int, default=140)
    p.add_argument("--max_task_seconds", type=float, default=0.0, help="Optional per-task wall-clock cap in seconds (0 = unlimited, bounded by --max_steps).")
    p.add_argument("--task_ids", nargs="*", default=None, help="Optional subset of task IDs (e.g. 001 007 023).")
    p.add_argument("--skip_existing", action="store_true", help="Skip tasks that already have a valid evaluation.json.")
    p.add_argument("--summary_path", default=None, help="Optional explicit path for this process's summary JSON.")
    args = p.parse_args()

    os.environ["WEBSITE_HOST_SUFFIX"] = args.website_host_suffix
    os.environ.setdefault("OSWORLD_BENCHMARK_RELEASE", "osworld-v2.1")

    v2_root = pathlib.Path(args.osworld_v2_root).resolve()
    try:
        import dotenv  # type: ignore
        if (v2_root / ".env").exists():
            dotenv.load_dotenv(v2_root / ".env", override=False)
    except Exception:
        pass
    local_assets_cache = v2_root / "cache" / "osworld_v2_assets_v2.1"
    if local_assets_cache.exists():
        os.environ.setdefault("OSWORLD_FILE_BASE_URL", str(local_assets_cache))
    repo_root = pathlib.Path(__file__).resolve().parent.parent
    if str(v2_root) not in sys.path:
        sys.path.append(str(v2_root))
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    os.chdir(v2_root)

    from desktop_env.desktop_env import DesktopEnv
    from task_loader import find_task_class_path, load_task_from_file
    agent_file = repo_root / "mm_agents" / "superpowers_api_agent.py"
    if agent_file.exists():
        import importlib.util
        _spec = importlib.util.spec_from_file_location("superpowers_api_agent_local", str(agent_file))
        _mod = importlib.util.module_from_spec(_spec)
        assert _spec and _spec.loader
        _spec.loader.exec_module(_mod)
        SuperPowersAPIAgent = _mod.SuperPowersAPIAgent
    else:
        from mm_agents.superpowers_api_agent import SuperPowersAPIAgent

    manifest_path = pathlib.Path(args.manifest)
    if not manifest_path.is_absolute():
        manifest_path = v2_root / manifest_path
    tasks = list(json.loads(manifest_path.read_text(encoding="utf-8")).get("tasks", []))
    if args.task_ids:
        wanted = set(args.task_ids)
        tasks = [t for t in tasks if t in wanted]

    result_dir = pathlib.Path(args.result_dir).resolve()
    result_dir.mkdir(parents=True, exist_ok=True)

    pid_cache_dir = result_dir / f".cache_{os.getpid()}"
    pid_cache_dir.mkdir(parents=True, exist_ok=True)
    env_kwargs: Dict[str, Any] = {
        "provider_name": args.provider_name,
        "snapshot_name": args.snapshot_name,
        "action_space": "pyautogui",
        "cache_dir": str(pid_cache_dir),
        "screen_size": (1920, 1080),
        "headless": True,
        "require_a11y_tree": False,
        "require_terminal": False,
        "os_type": "Ubuntu",
    }
    if args.path_to_vm:
        env_kwargs["path_to_vm"] = args.path_to_vm
    if args.provider_name == "aws":
        env_kwargs["region"] = args.region

    env = DesktopEnv(**env_kwargs)
    if getattr(env, "server_port", None) is not None:
        env.server_port = str(env.server_port)
    agent = SuperPowersAPIAgent(
        api_url=args.api_url,
        api_key=args.api_key,
        benchmark="v2.1",
        max_steps=args.max_steps,
    )

    records: List[Dict[str, Any]] = []
    summary_file = pathlib.Path(args.summary_path).resolve() if args.summary_path else (result_dir / "summary.json")

    def _write_summary() -> None:
        summary = {
            "benchmark": "osworld-v2.1",
            "agent": "Super Powers AI + Gemini Neon",
            "evaluated_tasks": len(records),
            "partial_score_sum": sum(float(r.get("score", 0.0) or 0.0) for r in records),
            "partial_mean_pct": (sum(float(r.get("score", 0.0) or 0.0) for r in records) / len(records) * 100.0) if records else 0.0,
            "strict_pass_count": sum(1 for r in records if r.get("strict_pass")),
            "strict_accuracy_pct": (sum(1 for r in records if r.get("strict_pass")) / len(records) * 100.0) if records else 0.0,
            "results": records,
            "updated_at": time.time(),
        }
        tmp_s = summary_file.with_suffix(".json.tmp")
        tmp_s.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        tmp_s.replace(summary_file)

    try:
        for tid in tasks:
            task_path = find_task_class_path(tid, str(v2_root / "evaluation_examples"), domain="tasks", eval_version="v2")
            if not task_path:
                print(f"[v2.1] Skipping missing task {tid}", flush=True)
                continue
            out_dir = result_dir / "tasks" / tid
            eval_file = out_dir / "evaluation.json"
            if args.skip_existing and eval_file.exists():
                try:
                    prev = json.loads(eval_file.read_text(encoding="utf-8"))
                    if isinstance(prev, dict) and "score" in prev and not prev.get("error"):
                        records.append(prev)
                        continue
                except Exception:
                    pass
            rec: Optional[Dict[str, Any]] = None
            for attempt in range(2):
                try:
                    task_obj = load_task_from_file(task_path)
                    if isinstance(task_obj, type):
                        task_obj = task_obj()
                    rec = run_task(env, agent, tid, task_obj, out_dir, args.max_steps, args.max_task_seconds)
                    break
                except Exception as exc:
                    print(f"[v2.1] ERROR on Task {tid} (attempt {attempt + 1}/2): {exc}", flush=True)
                    if attempt == 0:
                        time.sleep(5.0)
                        continue
                    rec = {
                        "benchmark": "osworld-v2.1",
                        "task_id": tid,
                        "score": 0.0,
                        "strict_pass": False,
                        "steps": 0,
                        "action_count": 0,
                        "terminal_action": "ERROR",
                        "has_user_simulator": False,
                        "error": str(exc),
                        "evaluated_at": time.time(),
                    }
                    out_dir.mkdir(parents=True, exist_ok=True)
                    eval_file.write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
            # Prune per-PID temporary downloaded setup assets to avoid disk bloat across 103+ tasks
            try:
                for child in pid_cache_dir.iterdir():
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
            except Exception:
                pass
            assert rec is not None
            records.append(rec)
            _write_summary()
            pm = sum(float(r.get("score", 0.0) or 0.0) for r in records) / len(records) * 100.0
            sa = sum(1 for r in records if r.get("strict_pass")) / len(records) * 100.0
            print(
                f"[v2.1] Task {tid} score={rec['score']:.4f} strict={rec['strict_pass']} "
                f"({rec['steps']} steps, hitl={rec['has_user_simulator']}) | "
                f"partial={pm:.2f}% strict={sa:.2f}% ({len(records)} tasks)",
                flush=True,
            )
    finally:
        try:
            env.close()
        except Exception:
            pass
        shutil.rmtree(pid_cache_dir, ignore_errors=True)

    _write_summary()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
