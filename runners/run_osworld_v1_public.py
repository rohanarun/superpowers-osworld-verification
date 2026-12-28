#!/usr/bin/env python3
"""Public OSWorld v1 Runner for Independent Verification (Super Powers AI + Gemini Neon).

Connects the thin public client (`mm_agents/superpowers_api_agent.py`) to upstream
`xlang-ai/OSWorld`'s `DesktopEnv` with:
  - Standard GUI (`pyautogui`) actions executed through `env.step(action)`
  - Guest Bash execution through the VM's official HTTP `/execute` endpoint,
    returning `{returncode, stdout, stderr}` back to `SuperPowersAPIAgent` on the next turn
  - Unmodified official `env.evaluate()` scoring and full per-task `trajectory.jsonl` logging

All model weights, system prompts, and multi-turn orchestration remain private behind
`SUPERS_OSWORLD_API_URL` (POST `/v1/osworld/step` and `/v1/osworld/reset`).

Example launch command (upstream OSWorld repo root):
    export SUPERS_OSWORLD_API_URL="https://api.getsupers.com"
    export SUPERS_OSWORLD_API_KEY="<verification-token>"
    python runners/run_osworld_v1_public.py \
        --osworld_root /path/to/OSWorld \
        --provider_name aws \
        --test_all_meta_path evaluation_examples/test_nogdrive.json \
        --result_dir ./results/superpowers_v1 \
        --max_steps 65
"""
import argparse
import json
import os
import pathlib
import sys
import time
from typing import Any, Dict, List, Optional
import requests


def resolve_guest_base_url(env) -> str:
    """Resolve the guest OSWorld Flask server URL (`http://<vm_ip>:<server_port>`)."""
    vm_ip = getattr(env, "vm_ip", None) or "127.0.0.1"
    server_port = getattr(env, "server_port", None) or 5000
    return f"http://{vm_ip}:{server_port}"


def make_guest_bash_fn(guest_base: str, timeout: int = 180):
    """Create a guest Bash callback that invokes the VM's official `/execute` endpoint
    and returns `{returncode, output, error}` for `SuperPowersAPIAgent.predict(...)`.
    """
    def _run_bash(script: str) -> Dict[str, Any]:
        wrapped = (
            "export DISPLAY=${DISPLAY:-:0}; "
            "export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}; "
            "export DBUS_SESSION_BUS_ADDRESS=${DBUS_SESSION_BUS_ADDRESS:-unix:path=/run/user/$(id -u)/bus}; "
            + script
        )
        r = requests.post(
            f"{guest_base.rstrip('/')}/execute",
            json={"command": ["bash", "-lc", wrapped]},
            timeout=timeout,
        )
        r.raise_for_status()
        data = r.json()
        return {
            "returncode": data.get("returncode", 0),
            "output": data.get("output") or "",
            "error": data.get("error") or "",
        }

    return _run_bash


def run_task(
    env,
    agent,
    domain: str,
    task_id: str,
    task_config: Dict[str, Any],
    out_dir: pathlib.Path,
    max_steps: int,
) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    traj_path = out_dir / "trajectory.jsonl"
    if traj_path.exists():
        traj_path.unlink()

    agent.reset()
    obs = env.reset(task_config=task_config)
    guest_base = resolve_guest_base_url(env)
    guest_bash_fn = make_guest_bash_fn(guest_base, timeout=180)

    # Read guest clock so relative-date instructions respect VM timezone
    guest_date = ""
    try:
        gd = guest_bash_fn("date -Iseconds && date")
        guest_date = (gd.get("output") or "").strip()
    except Exception:
        pass

    instruction = task_config["instruction"]
    if not obs or not obs.get("screenshot"):
        obs = env._get_obs()
    if obs and obs.get("screenshot"):
        (out_dir / "step-000.png").write_bytes(obs["screenshot"])

    terminal_action = None
    action_count = 0
    step_no = 0

    for step_idx in range(1, max_steps + 1):
        step_no = step_idx
        # Capture bash execution result via wrapper so we can log it cleanly into trajectory.jsonl
        bash_record: Dict[str, Any] = {}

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

        thought, actions = agent.predict(
            instruction=instruction,
            obs=obs,
            guest_bash_fn=_logged_bash,
            guest_date=guest_date,
        )
        act = actions[0] if actions else "WAIT"
        upper_act = act.strip().upper()
        done = False

        if bash_record:
            # Bash command already ran inside _logged_bash and populated agent.last_bash_result
            # for the next predict() call; capture fresh desktop screenshot after short settle.
            time.sleep(min(max(0.0, float(getattr(agent, "last_pause", 0.5))), 10.0))
            obs = env._get_obs()
            action_type = "bash"
            logged_action = bash_record["command"]
        elif upper_act in ("DONE", "FAIL"):
            terminal_action = upper_act
            obs, _reward, done, _info = env.step(upper_act, pause=0)
            action_type = upper_act.lower()
            logged_action = upper_act
        elif upper_act == "WAIT":
            obs, _reward, done, _info = env.step("WAIT", pause=float(getattr(agent, "last_pause", 2.0)))
            action_type = "wait"
            logged_action = "WAIT"
        else:
            action_count += 1
            obs, _reward, done, _info = env.step(act, pause=float(getattr(agent, "last_pause", 1.5)))
            action_type = "gui"
            logged_action = act

        if not obs or not obs.get("screenshot"):
            obs = env._get_obs()
        step_png = out_dir / f"step-{step_no:03d}.png"
        if obs and obs.get("screenshot"):
            step_png.write_bytes(obs["screenshot"])

        entry = {
            "step": step_no,
            "action_type": action_type,
            "thought": thought,
            "action": logged_action,
            "bash_returncode": bash_record.get("returncode"),
            "bash_output": bash_record.get("output"),
            "bash_error": bash_record.get("error"),
            "done": bool(done),
            "screenshot": step_png.name,
            "at": time.time(),
        }
        with traj_path.open("a", encoding="utf-8") as tf:
            tf.write(json.dumps(entry, ensure_ascii=False) + "\n")

        if terminal_action in ("DONE", "FAIL") or done:
            break

    if terminal_action not in ("DONE", "FAIL"):
        env.step("DONE", pause=0)
    score = float(env.evaluate())
    record = {
        "benchmark": "osworld-v1",
        "domain": domain,
        "task_id": task_id,
        "score": score,
        "steps": step_no,
        "action_count": action_count,
        "terminal_action": terminal_action,
        "evaluated_at": time.time(),
    }
    (out_dir / "evaluation.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


def main() -> int:
    p = argparse.ArgumentParser(description="Public OSWorld v1 verification runner for SuperPowersAPIAgent.")
    p.add_argument("--osworld_root", required=True, help="Path to xlang-ai/OSWorld checkout.")
    p.add_argument("--provider_name", default="aws", help="DesktopEnv provider: aws, docker, vmware, virtualbox, qemu_attached.")
    p.add_argument("--path_to_vm", default=None, help="VM path / environment.json (required for vmware/virtualbox/qemu_attached).")
    p.add_argument("--region", default="us-east-1", help="AWS region when provider_name=aws.")
    p.add_argument("--snapshot_name", default="init_state")
    p.add_argument("--test_all_meta_path", default="evaluation_examples/test_nogdrive.json")
    p.add_argument("--result_dir", default="./results/superpowers_v1")
    p.add_argument("--api_url", default=os.environ.get("SUPERS_OSWORLD_API_URL", "http://127.0.0.1:8787"))
    p.add_argument("--api_key", default=os.environ.get("SUPERS_OSWORLD_API_KEY", ""))
    p.add_argument("--max_steps", type=int, default=65)
    p.add_argument("--domains", nargs="*", default=None, help="Optional subset of domains to evaluate.")
    p.add_argument("--task_ids", nargs="*", default=None, help="Optional subset of task IDs to evaluate.")
    p.add_argument("--skip_existing", action="store_true", help="Skip tasks that already have a valid evaluation.json.")
    p.add_argument("--summary_path", default=None, help="Optional explicit path for this process's summary JSON.")
    args = p.parse_args()

    osworld_root = pathlib.Path(args.osworld_root).resolve()
    repo_root = pathlib.Path(__file__).resolve().parent.parent
    if str(osworld_root) not in sys.path:
        sys.path.append(str(osworld_root))
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    os.chdir(osworld_root)

    from desktop_env.desktop_env import DesktopEnv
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

    meta_path = pathlib.Path(args.test_all_meta_path)
    if not meta_path.is_absolute():
        meta_path = osworld_root / meta_path
    manifest = json.loads(meta_path.read_text(encoding="utf-8"))

    result_dir = pathlib.Path(args.result_dir).resolve()
    result_dir.mkdir(parents=True, exist_ok=True)

    env_kwargs: Dict[str, Any] = {
        "provider_name": args.provider_name,
        "snapshot_name": args.snapshot_name,
        "action_space": "pyautogui",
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
        benchmark="v1",
        max_steps=args.max_steps,
    )

    records: List[Dict[str, Any]] = []
    domain_filter = set(args.domains or [])
    task_filter = set(args.task_ids or [])
    summary_file = pathlib.Path(args.summary_path).resolve() if args.summary_path else (result_dir / "summary.json")

    def _write_summary() -> None:
        summary = {
            "benchmark": "osworld-v1",
            "agent": "Super Powers AI + Gemini Neon",
            "evaluated_tasks": len(records),
            "score_sum": sum(float(r.get("score", 0.0) or 0.0) for r in records),
            "mean_pct": (sum(float(r.get("score", 0.0) or 0.0) for r in records) / len(records) * 100.0) if records else 0.0,
            "results": records,
            "updated_at": time.time(),
        }
        tmp_s = summary_file.with_suffix(".json.tmp")
        tmp_s.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        tmp_s.replace(summary_file)

    try:
        for domain, ids in manifest.items():
            if domain_filter and domain not in domain_filter:
                continue
            for task_id in ids:
                if task_filter and task_id not in task_filter:
                    continue
                task_path = osworld_root / "evaluation_examples" / "examples" / domain / f"{task_id}.json"
                task_config = json.loads(task_path.read_text(encoding="utf-8"))
                out_dir = result_dir / domain / task_id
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
                        rec = run_task(env, agent, domain, task_id, task_config, out_dir, args.max_steps)
                        break
                    except Exception as exc:
                        print(f"[v1] ERROR on {domain}/{task_id[:8]} (attempt {attempt + 1}/2): {exc}", flush=True)
                        if attempt == 0:
                            time.sleep(5.0)
                            continue
                        rec = {
                            "benchmark": "osworld-v1",
                            "domain": domain,
                            "task_id": task_id,
                            "score": 0.0,
                            "steps": 0,
                            "action_count": 0,
                            "terminal_action": "ERROR",
                            "error": str(exc),
                            "evaluated_at": time.time(),
                        }
                        out_dir.mkdir(parents=True, exist_ok=True)
                        eval_file.write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
                assert rec is not None
                records.append(rec)
                _write_summary()
                mean = sum(float(r.get("score", 0.0) or 0.0) for r in records) / len(records) * 100.0
                print(
                    f"[v1] {domain}/{task_id[:8]} score={rec['score']:.4f} "
                    f"({rec['steps']} steps) | running mean={mean:.2f}% ({len(records)} tasks)",
                    flush=True,
                )
    finally:
        try:
            env.close()
        except Exception:
            pass

    _write_summary()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
