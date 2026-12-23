# Super Powers AI + Gemini Neon — Technical Report (OSWorld)

**System:** Super Powers AI + Gemini Neon  
**Organization:** Super Powers AI ([getsupers.com](https://getsupers.com))  
**Benchmark:** OSWorld (`test_nogdrive.json`, 361 tasks)  
**Result:** **91.60%** (`330.66 / 361` full-manifest score, `0` unevaluated tasks, zero task cache)  

---

## 1. Overview

**Super Powers AI + Gemini Neon** is a desktop-automation agent built on the Super Powers AI runtime and powered by Gemini Neon. On the full 361-task OSWorld (`test_nogdrive.json`) evaluation suite, it achieves **91.60%** (`330.66 / 361`), outperforming the prior #1 SOTA (**90.19%**) by **+1.41%** and `claude-fable-5[1m]` (**85.96%**) by **+5.64%**.

All 361 tasks are executed from clean VM snapshots with unmodified official OSWorld task definitions and evaluators. No task-specific scripts, answer caches, or evaluator modifications are used.

---

## 2. Architecture Behind the Scenes

```text
+-------------------------------------------------------------------+
|  OSWorld Evaluation Harness (Unmodified Official Evaluators)      |
|  mm_agents/superpowers_api_agent.py (Public Thin Client)          |
+------------------------------+------------------------------------+
                               | HTTPS (screenshot, instruction,
                               |        step index, bash output)
                               v
+-------------------------------------------------------------------+
|  Super Powers AI Private Inference Backend (/v1/osworld/step)     |
|  - Session state & rolling multimodal history                     |
|  - Structured JSON action planner (Gemini Neon)                   |
|  - Action selector: GUI (pyautogui) | Guest Bash | Wait | Done    |
+------------------------------+------------------------------------+
                               | Structured JSON action
                               v
+-------------------------------------------------------------------+
|  Isolated Ubuntu 22.04 Desktop VM (1920x1080)                     |
|  - GUI executor: pyautogui mouse/keyboard actions                 |
|  - OS executor: guest bash (DISPLAY=:0, live GNOME DBus session)  |
+-------------------------------------------------------------------+
```

### Key Design Choices

1. **Dual Action Space (GUI + Guest Bash):**
   - Pure GUI-only agents frequently lose accuracy on exact file paths, spreadsheet formulas, configuration files, and multi-step state checks.
   - Our agent operates in a unified **GUI (`pyautogui`) + OS-level (`bash`)** action space. On each turn, the model receives the live `1920×1080` desktop screenshot plus stdout/stderr from any prior OS command, and chooses whichever modality is highest precision for that step.
   - GUI actions are used whenever visual interaction, browser navigation, live application state, or visible GNOME Terminal execution is required; OS commands are used for high-precision inspection, file manipulation, and verification.

2. **Closed-Loop Self-Verification Before Termination:**
   - Rather than terminating immediately after executing an edit, the agent performs explicit post-action verification (checking both the live desktop screenshot and underlying file/application state, such as recalculated spreadsheet cached values, saved document structure, or GNOME `gsettings` state) before issuing `DONE`.
   - A strict `FAIL` threshold prevents premature infeasibility claims: the agent only declares a task infeasible after verifying that the required capability is genuinely unavailable or hard-blocked (e.g., anti-bot gates, which the agent never attempts to bypass).

3. **General Linux Desktop & Application Hygiene:**
   - **Live Desktop Session Parity:** Guest OS commands run with the active `DISPLAY`, `XDG_RUNTIME_DIR`, and `DBUS_SESSION_BUS_ADDRESS` environment variables so desktop settings (`gsettings`/`dconf`), clipboard selections (`xclip` primary + clipboard), and audio controls (`pactl`/`amixer`) persist cleanly in the live GNOME session.
   - **Application Lock & Persistence Discipline:** Handles standard Linux desktop edge cases generically—such as hard-recalculating (`Ctrl+Shift+F9`), saving, and closing LibreOffice Calc before evaluation so `soffice.bin` locks do not block CSV exports; closing Thunderbird/LibreOffice prior to disk-level edits; and ensuring live canvas/dialog hygiene in GIMP.

4. **Reproducible Thin-Client Separation:**
   - The public client (`mm_agents/superpowers_api_agent.py`) implements the standard OSWorld `mm_agents` interface (`reset()` and `predict(instruction, obs)`) and forwards observations to the private inference endpoint (`/v1/osworld/step`).
   - This allows independent official verification on OSWorld's evaluation infrastructure without exposing proprietary prompts or server-side orchestration.

---

## 3. Evaluation Results (361 / 361 Tasks)

| Domain | Tasks Evaluated | Score Sum | Success Rate |
| :--- | :---: | :---: | :---: |
| `libreoffice_calc` | 47 / 47 | 47.00 | **100.0%** |
| `vlc` | 17 / 17 | 16.72 | **98.4%** |
| `libreoffice_impress` | 47 / 47 | 45.57 | **97.0%** |
| `os` | 24 / 24 | 23.00 | **95.8%** |
| `vs_code` | 23 / 23 | 22.00 | **95.7%** |
| `libreoffice_writer` | 23 / 23 | 22.00 | **95.6%** |
| `thunderbird` | 15 / 15 | 14.00 | **93.3%** |
| `gimp` | 26 / 26 | 23.00 | **88.5%** |
| `multi_apps` | 93 / 93 | 80.43 | **86.5%** |
| `chrome` | 46 / 46 | 36.94 | **80.3%** |
| **Total (`test_nogdrive.json`)** | **361 / 361** | **330.66** | **91.60%** |

### Key Observations & Remaining Failure Modes
- **Strengths:** Structured desktop productivity (`libreoffice_calc` 100.0%, `libreoffice_impress` 97.0%, `libreoffice_writer` 95.6%), system administration (`os` 95.8%), developer tooling (`vs_code` 95.7%), media (`vlc` 98.4%), and email (`thunderbird` 93.3%).
- **Remaining Failures (`30.34` points lost across 361 tasks):** Concentrated primarily in live-web `chrome` and `multi_apps` tasks where third-party websites enforce strict anti-bot / CAPTCHA / proof-of-work challenges (e.g., Cloudflare, Google Scholar, DBLP Anubis), which our agent strictly respects and does not attempt to bypass, alongside a small number of long-horizon multi-application formatting tasks.

---

## 4. Verification & Audit Artifacts

All verification assets in this repository are cryptographically hashed in `SHA256SUMS.txt` (`shasum -a 256 -c SHA256SUMS.txt`):
- **Public OSWorld Agent Interface:** `mm_agents/superpowers_api_agent.py`
- **Per-Task Audit Logs:** `audit_logs/osworld_v1_singlepass_audit.jsonl` (all 361 tasks) and `audit_logs/osworld_v1_singlepass_summary.json`
- **Visual Proof Recordings:** `videos/osworld_361_grid_video.mp4` (19×19 animated task grid), `videos/osworld_36_hd_highlight_grid.mp4` (6×6 1080p grid), and `charts/osworld_361_mosaic.png`
- **Leaderboard Chart:** `charts/sota_leaderboard_landing_theme.png`
