# Super Powers AI + Gemini Neon — OSWorld v1 & OSWorld 2.1 Benchmark Proof Bundle

**[getsupers.com](https://getsupers.com)** · **[Super Powers Mac App](https://getsupers.com/mac/)** ([Download DMG](https://app.getsupers.com/public-media/SuperPowersMac.dmg)) · **[Technical Report](REPORT.md)**

![OSWorld 2.1 SOTA Leaderboard](charts/sota_leaderboard_v21_landing_theme.png)

![OSWorld 2.1 10-Track Breakdown](charts/osworld_v21_tracks_landing_theme.png)

![OSWorld v1 SOTA Leaderboard](charts/sota_leaderboard_landing_theme.png)

## Summary Results

| Benchmark | Evaluated | Primary Score | Strict / Margin vs Prior #1 SOTA |
| :--- | :---: | :---: | :---: |
| **OSWorld v1** (`test_nogdrive.json`, Single-Pass, zero cache) | 361 / 361 | **91.60%** (330.66) | **+1.41%** vs prior #1 SOTA (90.19%) |
| **OSWorld 2.1** (`test_v2.json`, zero cache, unmodified evaluators) | 103 / 108 (95.4%) | **83.77% Partial** (86.29 / 103) | **55.34% Strict** (57/103, **+0.74%** vs 54.60% SOTA) · **+1.97%** Partial vs 81.80% SOTA |

> Full technical methodology, architecture, and transparent accounting of the 5 Apple Silicon x86_64-TCG / upstream-blocked OSWorld 2.1 tasks (`024, 055, 056, 064, 075`), CAPTCHA safety refusals (`011, 098`), and upstream BudgetWise backend bug (`020`) are documented in **[REPORT.md](REPORT.md)**.

## OSWorld 2.1 Per-Track Breakdown (`test_v2.json`)

| Capability Track | Evaluated | Partial Mean | Strict (1.000) |
| :--- | :---: | :---: | :---: |
| Multimodal Editing | 26 / 30 | **88.12%** | 14 / 26 (53.8%) |
| Visual-Spatial Precision | 42 / 45 | **86.36%** | 25 / 42 (59.5%) |
| Multi-Item State Tracking | 43 / 43 | **85.56%** | 23 / 43 (53.5%) |
| Cross-Source Reasoning | 45 / 46 | **82.84%** | 22 / 45 (48.9%) |
| Conflict Disambiguation | 38 / 39 | **81.08%** | 21 / 38 (55.3%) |
| Implicit State Inference | 41 / 43 | **80.40%** | 24 / 41 (58.5%) |
| Tutorial Following | 19 / 22 | **76.97%** | 11 / 19 (57.9%) |
| Dynamic Environment | 10 / 10 | **69.38%** | 5 / 10 (50.0%) |
| Human-in-the-Loop | 5 / 6 | **68.10%** | 3 / 5 (60.0%) |
| Streaming Interaction | 6 / 6 | **60.84%** | 3 / 6 (50.0%) |

## OSWorld v1 Per-Domain Breakdown (Single-Pass, 361 / 361)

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

## Verifiable Proof Artifacts (Zero Proprietary Prompts / API Keys Exposed)

- **Technical Report:** `REPORT.md`
- **Public OSWorld Thin-Client Agent:** `mm_agents/superpowers_api_agent.py`
- **Charts & Contact Mosaics:** `charts/sota_leaderboard_v21_landing_theme.png`, `charts/osworld_v21_tracks_landing_theme.png`, `charts/osworld_v21_103_mosaic.png`, `charts/sota_leaderboard_landing_theme.png`, `charts/domain_and_progression.png`, `charts/osworld_361_mosaic.png`
- **Task Recording Wall Videos:** `videos/osworld_v21_103_grid_video.mp4` (animated 11×10 wall of all 103 evaluated OSWorld 2.1 tasks), `videos/osworld_v21_36_hd_highlight_grid.mp4` (6×6 HD wall of 36 strict 1.000 passes), `videos/osworld_361_grid_video.mp4` (animated 19×19 OSWorld v1 wall), `videos/osworld_36_hd_highlight_grid.mp4` (6×6 1080p OSWorld v1 highlight wall)
- **Sanitized Audit Logs:** `audit_logs/osworld_v21_audit.jsonl`, `audit_logs/osworld_v21_summary.json`, `audit_logs/osworld_v1_singlepass_audit.jsonl`, `audit_logs/osworld_v1_singlepass_summary.json`
- **Cryptographic Integrity:** `SHA256SUMS.txt` (verify with `shasum -a 256 -c SHA256SUMS.txt`)
