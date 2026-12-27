#!/usr/bin/env python3
"""v2 JSON-RPC session wrapper around OSWorld's DesktopEnv (qemu_attached) with
dual action support: GUI (pyautogui) + Guest Bash execution (/execute).

Protocol (newline-delimited JSON on stdin/stdout; all library logs go to stderr):
  -> stdout: {"event": "ready", "domain": ..., "task_id": ..., "instruction": ..., "screenshot": ..., "guest_date": ...}
  <- stdin:  {"cmd": "step", "action_type": "gui"|"bash"|"wait"|"done"|"fail", "action": "...", "pause": 2.0, "thought": "..."}
  -> stdout: {"event": "stepped", "step": 1, "screenshot": ..., "done": false, "bash_output": ..., "bash_error": ..., "bash_returncode": ...}
  <- stdin:  {"cmd": "evaluate", "actor_state": "succeeded", "terminal_action": "DONE"}
  -> stdout: {"event": "evaluated", "score": 1.0, "evaluation_path": ...}
"""
import argparse
import hashlib
import json
import os
import pathlib
import sys
import time
import traceback
import requests

_RPC_OUT = sys.stdout
sys.stdout = sys.stderr

ROOT = pathlib.Path(__file__).resolve().parent
REPO = ROOT.parent / "OSWorld"
sys.path.insert(0, str(ROOT / "upstream-runtime"))
os.chdir(REPO)

from desktop_env.desktop_env import DesktopEnv


def emit(payload: dict) -> None:
    _RPC_OUT.write(json.dumps(payload, default=str) + "\n")
    _RPC_OUT.flush()


def write_json(path: pathlib.Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2, default=str))


def guest_bash(guest_base: str, script: str, timeout: int = 60) -> dict:
    wrapped = (
        "export DISPLAY=${DISPLAY:-:0}; "
        "export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}; "
        "export DBUS_SESSION_BUS_ADDRESS=${DBUS_SESSION_BUS_ADDRESS:-unix:path=/run/user/$(id -u)/bus}; "
        + script
    )
    r = requests.post(
        guest_base + "/execute",
        json={"command": ["bash", "-lc", wrapped]},
        timeout=timeout,
    )
    r.raise_for_status()
    return r.json()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", required=True)
    parser.add_argument("--domain", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--max-steps", type=int, default=60)
    parser.add_argument(
        "--environment",
        type=pathlib.Path,
        default=ROOT / "next-qemu-environment" / "environment.json",
    )
    parser.add_argument("--model", default="gemini-neon-v2")
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()

    environment = json.loads(args.environment.read_text())
    guest_base = environment["server_url"].rstrip("/")

    out_dir = ROOT / "runs" / args.suite / args.domain / args.task
    if (out_dir / "evaluation.json").exists() and not args.overwrite:
        emit({"event": "error", "error": f"Task already evaluated: {out_dir / 'evaluation.json'}"})
        return 1
    out_dir.mkdir(parents=True, exist_ok=True)

    task_path = REPO / "evaluation_examples" / "examples" / args.domain / f"{args.task}.json"
    task = json.loads(task_path.read_text())

    write_json(
        out_dir / "provenance.json",
        {
            "task_id": task["id"],
            "domain": args.domain,
            "task_sha256": hashlib.sha256(task_path.read_bytes()).hexdigest(),
            "model": args.model,
            "actor": "antigravity-gemini-neon-v2-gui-bash",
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
        env.reset(task_config=task)
        try:
            display = guest_bash(guest_base, "DISPLAY=:0 xrandr --output Virtual-1 --mode 1920x1080", timeout=20)
            write_json(out_dir / "display-setup.json", display)
        except Exception as exc:
            write_json(out_dir / "display-setup.json", {"warning": str(exc)})

        guest_date = ""
        try:
            gd = guest_bash(guest_base, "date -Iseconds && date", timeout=15)
            guest_date = (gd.get("output") or "").strip()
        except Exception:
            pass

        obs = env._get_obs()
        init_png = out_dir / "step-000.png"
        init_png.write_bytes(obs["screenshot"])
        (out_dir / "initial.png").write_bytes(obs["screenshot"])

        emit(
            {
                "event": "ready",
                "domain": args.domain,
                "task_id": args.task,
                "instruction": task["instruction"],
                "screenshot": str(init_png),
                "guest_date": guest_date,
                "run_dir": str(out_dir),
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

                # Support legacy DONE/FAIL/WAIT strings even if action_type=="gui"
                upper_act = action.upper()
                if action_type in ("done", "fail", "wait"):
                    upper_act = action_type.upper()

                bash_out = None
                bash_err = None
                bash_rc = None
                done = False
                step_no += 1

                if upper_act in ("DONE", "FAIL", "WAIT"):
                    if upper_act in ("DONE", "FAIL"):
                        terminal_stepped = True
                    obs, reward, done, info = env.step(upper_act, pause=pause if upper_act == "WAIT" else 0)
                elif action_type == "bash":
                    action_count += 1
                    try:
                        res = guest_bash(guest_base, f"export DISPLAY=:0; {action}", timeout=60)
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
                    obs = env._get_obs()
                else:
                    action_count += 1
                    obs, reward, done, info = env.step(action, pause=pause)

                if not obs or not obs.get("screenshot"):
                    obs = env._get_obs()

                step_png = out_dir / f"step-{step_no:03d}.png"
                step_png.write_bytes(obs["screenshot"])

                with traj_path.open("a") as tf:
                    tf.write(
                        json.dumps(
                            {
                                "step": step_no,
                                "action_type": action_type,
                                "thought": thought,
                                "action": action,
                                "pause": pause,
                                "bash_returncode": bash_rc,
                                "bash_output": bash_out,
                                "bash_error": bash_err,
                                "done": bool(done),
                                "screenshot": str(step_png),
                                "at": time.time(),
                            }
                        )
                        + "\n"
                    )

                emit(
                    {
                        "event": "stepped",
                        "step": step_no,
                        "screenshot": str(step_png),
                        "done": bool(done),
                        "bash_returncode": bash_rc,
                        "bash_output": bash_out,
                        "bash_error": bash_err,
                    }
                )

            elif cmd == "evaluate":
                actor_state = msg.get("actor_state", "succeeded")
                terminal_action = msg.get("terminal_action")
                if terminal_action in ("DONE", "FAIL") and not terminal_stepped:
                    env.step(terminal_action, pause=0)
                    terminal_stepped = True

                score = float(env.evaluate())
                final_obs = env._get_obs()
                if final_obs and final_obs.get("screenshot"):
                    (out_dir / "final.png").write_bytes(final_obs["screenshot"])

                eval_record = {
                    "score": score,
                    "task_id": task["id"],
                    "domain": args.domain,
                    "evaluated_at": time.time(),
                    "actor_state": actor_state,
                    "terminal_action": terminal_action,
                    "runner_iterations": step_no,
                    "action_count": action_count,
                    "max_steps": args.max_steps,
                    "model": args.model,
                    "development": True,
                }
                write_json(out_dir / "evaluation.json", eval_record)
                emit(
                    {
                        "event": "evaluated",
                        "score": score,
                        "evaluation_path": str(out_dir / "evaluation.json"),
                        "record": eval_record,
                    }
                )
                break

            elif cmd == "quit":
                emit({"event": "closed"})
                break
            else:
                emit({"event": "error", "error": f"Unknown cmd: {cmd}"})

    except Exception as exc:
        emit(
            {
                "event": "error",
                "error": str(exc),
                "traceback": traceback.format_exc(),
            }
        )
        return 1
    finally:
        try:
            env.close()
        except Exception:
            pass

    return 0


if __name__ == "__main__":
    sys.exit(main())
