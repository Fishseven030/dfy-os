# DFY OS (`v6.2.0`) — Local-First Modular Personal AI Operating System

![Version](https://img.shields.io/badge/version-v6.2.0-blue?style=flat-square)
![SemVer](https://img.shields.io/badge/SemVer-2.0.0-informational?style=flat-square)
![License](https://img.shields.io/badge/license-MIT-green?style=flat-square)
![AI Training](https://img.shields.io/badge/AI%20Training-Prohibited%20(No%20Claude%20%2F%20TDM%20Opt--Out)-red?style=flat-square)

> **Ultra-lightweight (~188 MB RAM, 0 VRAM), 4-layer modular Windows AI agent harness** featuring a hybrid concurrent tool engine, Windows UIA screen co-pilot, zero-friction clipboard radar, Flow Macros, DFY Anime Vault, and autonomous daily maintenance.

> [!CAUTION]
> **法律警語與拒絕 AI 訓練聲明（Legal Notice & No AI Training）**
> - 本專案依「現狀（AS IS）」提供，100% 本機運行、零遙測，使用者須自行保管第三方 API 金鑰並遵守所有適用法規；詳見 [LEGAL_AND_COMPLIANCE.md](LEGAL_AND_COMPLIANCE.md) 與 [SECURITY.md](SECURITY.md)。
> - **明確拒絕 Claude / Anthropic 及第三方 AI 抓取訓練**：本專案已透過 [AI_TRAINING_POLICY.md](AI_TRAINING_POLICY.md)、[robots.txt](robots.txt) 與 W3C TDMRep（[.well-known/tdmrep.json](.well-known/tdmrep.json)，EU Directive 2019/790 Art. 4(3)）聲明保留所有文本與資料探勘（TDM）權利，**未經書面授權嚴禁 Anthropic（`ClaudeBot` / `Claude-Web` / `anthropic-ai`）或任何第三方用於 AI 模型訓練與資料集建置**。

## Highlights (`v6.1.0`)

- **Strict 4-Layer Architecture (`src/hub/`)**: L0 Contracts & SQLite WAL Infrastructure → L1 Domain Services → L2 Thin Gateway (`<= 450` lines) → L3 Single Design Token System (`Obsidian Craft v2`).
- **Hybrid Agent Engine (`src/agent/agent_engine.py`)**:
  - Parallel read-only tool execution (`ThreadPoolExecutor`) + strict serial write execution.
  - 20s TTL read-only tool result cache (`~0.01ms` cache hit).
  - Progressive structured context compaction (preserves prompt cache hit rate).
  - `ToolErrorAdvisor` anti-loop recovery + `redact_secrets()` key masking.
- **DFY Anime Vault (`src/hub/hub_anime.py`)** *(New in v6.1.0)*:
  - Zero-manual-entry visual poster wall with native Windows `LCMapStringEx` Traditional↔Simplified Chinese lookup against Bangumi v0 API.
  - Automated weekly ongoing-anime episode checker (`next_airdate` & `🆕` new-episode alerts), `+1 / -1` progress controls, `🎲` random picker, external watch links, and legacy CSV import.
- **DFY Glance HUD (`src/hud/`)**:
  - Global `Ctrl + Alt + Space` launcher with 0-VRAM Windows UIA structured window snapshots & multi-step transparent callout overlays.
  - Passive zero-friction clipboard bubble (auto-detects Tracebacks, URLs, long English text, minified JSON; auto-silenced during gaming).
- **Zero-Residue Game Exit Mode (`src/hub/hub_radar.py`)** *(New in v6.2.0)*:
  - Detects launching games via 0-subprocess Win32 Toolhelp32 (5-second confirmation), cleanly checkpoints SQLite WAL, and shuts down the entire DFY OS stack with **0 lingering background processes** (no auto-restart; manual relaunch only). Configurable via `"game_full_shutdown": true` in `config/modules.json`.
- **Flow Macros & Autonomous Evolution (`src/hub/hub_macros.py`, `auto_evolve.py`)**:
  - One-click multi-tool macros (`morning_boot`, `pre_game_shield`, `interview_prep`, `deep_cleanup_audit`).
  - Windows 11 EcoQoS process tiering + automatic game-yield protection + catch-up daily maintenance.
- **Multi-Source Daily Briefing (`src/plugins/briefing/`)**: Whitelisted HTTPS RSS aggregator with smart sentence trimming and 2-column interactive magazine UI.

## Repository Structure

```text
DFY-OS-OpenSource/
├── .well-known/tdmrep.json       # W3C TDM Reservation Protocol (EU DSM Art. 4 Opt-Out)
├── config/modules.example.json   # Pluggable module toggles
├── src/
│   ├── agent/                    # Hybrid concurrent agent engine
│   ├── hub/                      # L0-L2 modular gateway, anime vault, macros, radar, weapons, evolution
│   ├── hud/                      # Windows UIA Glance HUD & clipboard co-pilot
│   ├── plugins/briefing/         # Whitelisted multi-source RSS briefing worker
│   └── ui/                       # Obsidian Craft v2 tokens & web dashboards
├── scripts/security_audit.py     # Zero-secret, SemVer & compliance pre-publish gate
├── VERSION                       # Strict SemVer 2.0.0 (6.1.0)
├── CHANGELOG.md                  # Keep a Changelog 1.1.0
├── AI_TRAINING_POLICY.md         # Explicit No-AI-Training / No-Claude Opt-Out Policy
├── LEGAL_AND_COMPLIANCE.md       # Disclaimer, GDPR/Taiwan PDPA Privacy & Lawful Use
├── SECURITY.md                   # Security guardrails & vulnerability reporting
├── ARCHITECTURE.md               # 4-layer architecture specification
├── robots.txt                    # Machine-readable AI crawler disallow list
├── NOTICE                        # Copyright, TDM reservation & trademark notice
└── LICENSE                       # MIT License
```

## Quick Start — 1-Click Out-of-the-Box (Windows 10 / 11, Python 3.11+)

### Option A: Double-Click Launch (No API Key Required!)
1. Download or clone this repository:
   ```powershell
   git clone https://github.com/Fishseven030/dfy-os.git
   cd dfy-os
   ```
2. **Double-click `start_dfy.bat`** (or run `python start.py`).
3. It automatically initializes `data/` and `config/modules.json`, boots the local Hub at `http://127.0.0.1:18766/_hub/`, and opens your browser!

**Works immediately with 0 API keys & 0 pip installs (Python stdlib only)**:
- **DFY Anime Vault** (auto-fetch posters, episodes, ratings, weekly ongoing-anime checks, `▶ 動畫瘋` watch links)
- **Multi-Source Daily Briefing** (whitelisted RSS tech/news magazine)
- **Real-Time Hardware Telemetry & Flight Recorder** (RAM / VRAM / Disk / HTTP Latency)
- **Flow Macros & Context Warp Capsules**

### Option B: Optional Full Features
- Install optional dependencies for Glance HUD screen capture & extended telemetry:
  ```powershell
  pip install -r requirements.txt
  ```
- To enable the AI Chat tab (`127.0.0.1:18765`), create your own character persona, or pair a Live2D desktop avatar, follow the step-by-step guide: **[docs/CUSTOM_CHARACTER_AND_API.md](docs/CUSTOM_CHARACTER_AND_API.md)** (with ready-to-copy `config/persona.example.json` and `.env.example`).
- Run the strict pre-publish security & compliance audit before any commit:
  ```powershell
  python -m compileall -q src scripts start.py
  python scripts/security_audit.py
  ```

## Versioning & Governance

- **Versioning**: Strictly adheres to [Semantic Versioning 2.0.0](https://semver.org/) (`VERSION` + [CHANGELOG.md](CHANGELOG.md) + signed/annotated Git tags `vX.Y.Z`).
- **License & Policies**: [LICENSE](LICENSE) (MIT) · [NOTICE](NOTICE) · [AI_TRAINING_POLICY.md](AI_TRAINING_POLICY.md) · [LEGAL_AND_COMPLIANCE.md](LEGAL_AND_COMPLIANCE.md) · [SECURITY.md](SECURITY.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
