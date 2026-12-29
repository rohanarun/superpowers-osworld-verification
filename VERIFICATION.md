# Independent Verification Guide — Super Powers AI + Gemini Neon (OSWorld v1 & OSWorld 2.1)

This document provides the complete public runner architecture, client-to-environment interface (GUI, Guest Bash, and User Simulator), exact launch commands, and per-task trajectory verification instructions for independent evaluation by the OSWorld maintainers. All model weights, system prompts, and multi-turn planning logic remain private behind `SUPERS_OSWORLD_API_URL`.

---

## 1. End-to-End Architecture (Client ↔ Guest Bash ↔ User Simulator ↔ Private Backend)

```mermaid
sequenceDiagram
    participant Runner as Public Runner<br/>(runners/run_osworld_*_public.py)
    participant Env as Official DesktopEnv<br/>(VM + User Simulator)
    participant Client as Thin Public Client<br/>(mm_agents/superpowers_api_agent.py)
    participant API as Private Inference Backend<br/>(POST /v1/osworld/step)

    Runner->>Env: env.reset(task_config)
    Env-->>Runner: initial screenshot + instruction + user_simulator?
    loop Step 1..N
        Runner->>Client: predict(instruction, obs, guest_bash_fn, user_simulator_fn, has_user_simulator)
        Client->>API: POST /v1/osworld/step {screenshot_b64, last_bash_result, last_user_reply, has_user_simulator}
        API-->>Client: {action_type: gui|bash|ask_user|wait|done|fail, action, need_screenshot, thought}
        alt action_type == "bash"
            Client->>Env: guest_bash_fn(action) -> POST /run_bash_script (or /execute)
            Env-->>Client: {returncode, stdout, stderr} -> stored in self.last_bash_result
            Client-->>Runner: (thought, ["WAIT"]) -> Runner optionally captures screenshot if need_screenshot
        else action_type == "ask_user" (OSWorld 2.1 HITL)
            Client->>Env: user_simulator_fn(action) -> env.user_simulator.respond(question)
            Env-->>Client: simulated user reply -> stored in self.last_user_reply
            Client-->>Runner: (thought, ["WAIT"]) -> next step delivers reply directly to backend
        else action_type == "gui" / "done" / "fail"
            Client-->>Runner: (thought, [pyautogui_code | "DONE" | "FAIL"])
            Runner->>Env: env.step(action)
        end
    end
    Runner->>Env: env.evaluate()
```

### Exact JSON Contract (`POST /v1/osworld/step` & `POST /v1/osworld/reset`)

**Request (`POST /v1/osworld/step`):**
```json
{
  "session_id": "uuid-per-task",
  "benchmark": "v1 | v2.1",
  "instruction": "Task instruction string",
  "screenshot_b64": "<base64 PNG or empty string when skipped>",
  "last_bash_result": {
    "returncode": 0,
    "stdout": "...",
    "stderr": "..."
  },
  "last_user_reply": "<exact string returned by env.user_simulator.respond(question), or null>",
  "has_user_simulator": true,
  "budget_note": "",
  "max_steps": 110,
  "guest_date": "2026-12-27T12:00:00+00:00"
}
```

**Response (`200 OK`):**
```json
{
  "session_id": "uuid-per-task",
  "step": 3,
  "action_type": "gui | bash | ask_user | wait | done | fail",
  "action": "<pyautogui Python snippet | bash script | question for user_simulator | DONE | FAIL>",
  "pause": 1.5,
  "need_screenshot": true,
  "thought": "Brief step rationale"
}
```

### How Guest Bash Output & Simulated User Replies Reach the Client

1. **Guest Bash (`mm_agents/superpowers_api_agent.py` lines 97–104 & `runners/run_osworld_*_public.py`):**
   - When the private backend returns `action_type == "bash"`, `SuperPowersAPIAgent.predict(...)` calls the injected `guest_bash_fn(action)` callback.
   - In **OSWorld v1** (`runners/run_osworld_v1_public.py`), `guest_bash_fn` posts `{"command": ["bash", "-lc", wrapped]}` to the VM's standard Flask server endpoint `http://{vm_ip}:{server_port}/execute` (exporting `DISPLAY=:0`, `XDG_RUNTIME_DIR`, and `DBUS_SESSION_BUS_ADDRESS`).
   - In **OSWorld 2.1** (`runners/run_osworld_v21_public.py`), `guest_bash_fn` posts `{"script": bash_script, "timeout": 240}` to the VM's `/run_bash_script` endpoint (with automatic fallback to `/execute` if 404/405/501).
   - `SuperPowersAPIAgent` stores `{returncode, stdout[:8000], stderr[:4000]}` in `self.last_bash_result` and returns `(thought, ["WAIT"])` so the runner advances to the next step and `predict()` forwards `self.last_bash_result` in the next `POST /v1/osworld/step` JSON body.
2. **User Simulator (`mm_agents/superpowers_api_agent.py` lines 93–96 & `runners/run_osworld_v21_public.py`):**
   - After `env.reset(task_config=task_obj)`, the runner inspects `getattr(env, "user_simulator", None)` and passes `has_user_simulator=True` plus a callback `user_simulator_fn(question)` that invokes `env.user_simulator.respond(question)`.
   - When the private backend returns `action_type == "ask_user"`, `SuperPowersAPIAgent.predict(...)` invokes `user_simulator_fn(action)`, stores the verbatim string reply in `self.last_user_reply`, and returns `(thought, ["WAIT"])`.
   - The runner skips unnecessary screenshot capture on Q&A turns, logs both `question` and `user_reply` into `trajectory.jsonl`, and on the very next turn `predict()` forwards `last_user_reply` to `POST /v1/osworld/step`.

---

## 2. Public Runner Files Included in This Repository

| File | Role |
| :--- | :--- |
| `mm_agents/superpowers_api_agent.py` | Thin public HTTP client (`SuperPowersAPIAgent`) — zero prompts, weights, or secrets. |
| `runners/run_osworld_v1_public.py` | Standalone upstream-compatible **OSWorld v1** verification runner (`aws`, `docker`, `vmware`, `virtualbox`, `qemu_attached`). |
| `runners/run_osworld_v21_public.py` | Standalone upstream-compatible **OSWorld 2.1** verification runner with Guest Bash, `env.user_simulator.respond(...)`, multi-phase `get_phases()`, and `need_screenshot`. |
| `runners/osworld_task_session_v2.py` | Exact JSON-RPC session wrapper around `DesktopEnv` used during our local Mac QEMU OSWorld v1 evaluation. |
| `runners/osworld_v2_session.py` | Exact JSON-RPC session wrapper around `DesktopEnv` + `user_simulator` + `get_phases()` used during our local Mac QEMU OSWorld 2.1 evaluation. |

---

## 3. Exact Launch Commands

### A. OSWorld v1 (`xlang-ai/OSWorld`, `test_nogdrive.json`, 361 tasks)

```bash
# Install thin client dependencies (requests is already in OSWorld requirements)
pip install requests

# Point at the private SuperPowers verification inference endpoint (credentials supplied during verification)
export SUPERS_OSWORLD_API_URL="https://api.getsupers.com"
export SUPERS_OSWORLD_API_KEY="<provided-for-verification>"

# Run full 361-task OSWorld v1 benchmark on AWS (or --provider_name docker / vmware / qemu_attached)
python runners/run_osworld_v1_public.py \
  --osworld_root /path/to/OSWorld \
  --provider_name aws \
  --region us-east-1 \
  --test_all_meta_path evaluation_examples/test_nogdrive.json \
  --result_dir ./results/superpowers_v1 \
  --max_steps 65
```

Quick single-task smoke test:
```bash
python runners/run_osworld_v1_public.py \
  --osworld_root /path/to/OSWorld \
  --provider_name aws \
  --domains gimp \
  --task_ids 2e6f678f-42e2-4099-a9f8-687c76511a7e \
  --result_dir ./results/smoke_v1
```

### B. OSWorld 2.1 (`xlang-ai/OSWorld-V2` @ `osworld-v2.1`, `test_v2.json`, 108 tasks)

```bash
export SUPERS_OSWORLD_API_URL="https://api.getsupers.com"
export SUPERS_OSWORLD_API_KEY="<provided-for-verification>"
export WEBSITE_HOST_SUFFIX="site.hku.icu"   # or your self-hosted OSWorld-web suffix

# Run full OSWorld 2.1 benchmark (including interactive user_simulator & multi-phase tasks)
python runners/run_osworld_v21_public.py \
  --osworld_v2_root /path/to/OSWorld-V2 \
  --provider_name aws \
  --region us-east-1 \
  --manifest evaluation_examples/test_v2.json \
  --result_dir ./results/superpowers_v21 \
  --max_steps 110 \
  --max_task_seconds 3600
```

Quick HITL (`user_simulator`) smoke test (e.g., Task `007`):
```bash
python runners/run_osworld_v21_public.py \
  --osworld_v2_root /path/to/OSWorld-V2 \
  --provider_name aws \
  --task_ids 007 \
  --result_dir ./results/smoke_v21_hitl
```

### C. Local Mac QEMU Session Wrappers (Used for Self-Reported Runs)

For transparency, our local Mac runs drove the exact same `DesktopEnv` + `/execute` + `/run_bash_script` + `env.user_simulator.respond(...)` loops via our JSON-RPC wrappers included verbatim in `runners/osworld_task_session_v2.py` (4× ARM64 HVF VMs for v1) and `runners/osworld_v2_session.py` (3× x86_64 QEMU VMs + self-hosted `Task-Web/OSWorld-web@osworld-v2.1` for v2.1):

```bash
# OSWorld v1 local session wrapper
python runners/osworld_task_session_v2.py \
  --suite full361-mac-arm-hvf-neon-v4-singlepass \
  --domain <domain> --task <task_id> \
  --environment /path/to/environment.json --max-steps 65

# OSWorld 2.1 local session wrapper
python runners/osworld_v2_session.py \
  --suite osworld-v2.1-neon-v1 \
  --task <task_id> \
  --environment /path/to/environment.json --max-steps 110
```

---

## 4. Complete Per-Task Trajectory Archives

Full step-by-step per-task trajectories (every `gui`, `bash`, `ask_user`, `wait`, `done`, `fail` step, guest Bash `returncode`/`stdout`/`stderr`, simulated user `question`/`user_reply`, thought rationale, and final evaluator score) are archived in:

- **`trajectories/osworld_v1_trajectories.jsonl.gz`** — complete per-task trajectories for **all 361 / 361** OSWorld v1 tasks (`test_nogdrive.json`), one JSON object per task containing `{benchmark, domain, task_id, score, terminal_action, step_count, steps: [...]}`.
- **`trajectories/osworld_v21_trajectories.jsonl.gz`** — complete per-task trajectories for **all 103 / 108** evaluated OSWorld 2.1 tasks (`test_v2.json`), one JSON object per task containing `{benchmark, task_id, score, strict_pass, tracks, terminal_action, step_count, ask_user_count, steps: [...]}`.

Verify cryptographic checksums and inspect trajectories locally:
```bash
shasum -a 256 -c SHA256SUMS.txt

# Inspect OSWorld 2.1 interactive user_simulator Q&A turns
python3 -c '
import gzip, json
with gzip.open("trajectories/osworld_v21_trajectories.jsonl.gz", "rt") as f:
    for line in f:
        t = json.loads(line)
        qa = [s for s in t["steps"] if s.get("action_type") == "ask_user"]
        if qa:
            print(f"Task {t[\"task_id\"]} (score={t[\"score\"]}): {len(qa)} ask_user turn(s)")
            print("  Q:", qa[0].get("question", "")[:160])
            print("  A:", qa[0].get("user_reply", "")[:160])
'
```

---

## Full Public-Backend End-to-End Verification Results

To verify exact parity before independent evaluation, we executed both full benchmarks end-to-end using the exact public runners in this repository (`runners/run_osworld_v1_public.py`, `runners/run_osworld_v21_public.py`, and `mm_agents/superpowers_api_agent.py`) over HTTPS against our remote `/v1/osworld/step` backend:

| Benchmark | Evaluated Tasks | Partial / Mean Score | Strict / Binary Score | Errors | Complete Trajectory Archive |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **OSWorld v1** (`test_nogdrive.json`) | **361 / 361** | **92.16%** (`332.71 / 361`) | — | **0** | `trajectories/osworld_v1_trajectories.jsonl.gz` |
| **OSWorld 2.1** (`103 / 108` executable tasks) | **103 / 103** | **85.42%** (`87.99 / 103`) | **57.28%** (`59 / 103`) | **0** | `trajectories/osworld_v21_trajectories.jsonl.gz` |

- Summary JSONs: `audit_logs/osworld_v1_backend_verified_summary.json` and `audit_logs/osworld_v21_backend_verified_summary.json`.
- Both archives include every step's action, Guest Bash `stdout`/`stderr`/exit code feedback, and (for OSWorld 2.1 HITL tasks) `ask_user` / `user_reply` turns from `UserSimulator`.
