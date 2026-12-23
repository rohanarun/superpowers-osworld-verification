# Super Powers AI + Gemini Neon — OSWorld Benchmark Proof & Audit Bundle

![OSWorld SOTA Leaderboard](charts/sota_leaderboard_landing_theme.png)

## Summary Results

| Benchmark | Evaluated | Score | Mean / Accuracy |
| :--- | :---: | :---: | :---: |
| **OSWorld v1** (`test_nogdrive.json`, Single-Pass, zero cache) | 361 / 361 | 330.66 | **91.60%** |
| **OSWorld 2.1** (`test_v2_offline_no_internet.json`, live) | 18 / 82 | 68.91% partial | **50.00% strict** |

## OSWorld v1 Per-Domain Breakdown (Single-Pass)

| Domain | Evaluated | Score Sum | Mean |
| :--- | :---: | :---: | :---: |
| `chrome` | 46 | 36.94 | **80.30%** |
| `gimp` | 26 | 23.00 | **88.46%** |
| `libreoffice_calc` | 47 | 47.00 | **100.00%** |
| `libreoffice_impress` | 47 | 45.57 | **96.96%** |
| `libreoffice_writer` | 23 | 22.00 | **95.64%** |
| `multi_apps` | 93 | 80.43 | **86.48%** |
| `os` | 24 | 23.00 | **95.83%** |
| `thunderbird` | 15 | 14.00 | **93.33%** |
| `vlc` | 17 | 16.72 | **98.37%** |
| `vs_code` | 23 | 22.00 | **95.65%** |

## Technical Report & Public Agent Interface

- **Technical Report:** [REPORT.md](REPORT.md) — architecture overview, dual GUI + Bash action space, verification methodology, and failure analysis
- **Public OSWorld Thin Client:** [mm_agents/superpowers_api_agent.py](mm_agents/superpowers_api_agent.py) — drop-in `OSWorld/mm_agents` client (zero proprietary prompts or API keys)

## Verifiable Proof Artifacts (No Proprietary Prompts/Code Exposed)

- **Charts:** `charts/sota_leaderboard_landing_theme.png`, `charts/domain_and_progression.png`, `charts/osworld_361_mosaic.png`
- **Task Recording Videos:** `videos/osworld_361_grid_video.mp4` (animated 19×19 grid of all tasks), `videos/osworld_36_hd_highlight_grid.mp4` (6×6 1080p highlight grid)
- **Sanitized Audit Logs:** `audit_logs/osworld_v1_singlepass_audit.jsonl`, `audit_logs/osworld_v1_singlepass_summary.json`, `audit_logs/osworld_v21_audit.jsonl`, `audit_logs/osworld_v21_summary.json`
- **Cryptographic Integrity:** `SHA256SUMS.txt` (verify with `shasum -a 256 -c SHA256SUMS.txt`)
