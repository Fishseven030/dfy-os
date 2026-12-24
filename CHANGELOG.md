# Changelog

All notable changes to **DFY OS** are documented in this file.

The format strictly follows [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/),
and this project adheres strictly to [Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html).

## [6.2.1] - 2026-12-24

### Fixed
- **Zero-Residue Game Exit (`src/hub/hub_radar.py`)**: Also cleanly closes the dedicated `hub_edge_profile` Edge App window during game shutdown (without touching the user's normal browser), preventing a lingering `127.0.0.1 ERR_CONNECTION_REFUSED` window.

## [6.2.0] - 2026-12-24

### Added
- **Zero-Residue Game Exit Mode (`src/hub/hub_radar.py`, `src/hub/dfy_hub.pyw`)**:
  - Enabled by default (`"game_full_shutdown": true` in `config/modules.json` / `vram-mode.json`).
  - Uses zero-subprocess Windows Toolhelp32 detection with a 5-second anti-false-positive confirmation window; once a supported game launches, DFY OS cleanly flushes SQLite WAL (`checkpoint_close`), terminates all DFY background processes (HUD, core, watchers), and exits itself with **0% CPU / 0 MB RAM / 0 VRAM / 0 lingering background processes**.
  - Never auto-restarts during or after gameplay — users manually relaunch via `start_dfy.bat` whenever ready. Can be switched back to EcoQoS yield mode by setting `"game_full_shutdown": false`.

## [6.1.2] - 2026-12-24

### Added
- **Custom Character, Persona & LLM API Guide (`docs/CUSTOM_CHARACTER_AND_API.md`)**: Bilingual (Traditional Chinese + English) step-by-step guide explaining how to create your own AI character persona, safely connect OpenAI / DeepSeek / local Ollama APIs, and optionally pair your own licensed Live2D desktop avatar or TTS voice.
- Added safe template files `config/persona.example.json` and `.env.example` (zero real credentials).

## [6.1.1] - 2026-12-24

### Fixed
- **Open-Source Dual-Layout Auto-Resolution (`src/hub/hub_contracts.py`, `src/hub/hub_anime.py`)**: Automatically resolves `src/ui/hub_ui.html`, `src/ui/obsidian_tokens.css`, `src/plugins/briefing/daily_briefing.py`, and `data/` on fresh GitHub clones (fixing `hub_ui.html missing` when launched directly from the open-source layout).
- Added `DFY_HUB_PORT` / `DFY_CORE_PORT` environment variable support for conflict-free local execution.

### Added
- **Zero-Config 1-Click Launchers (`start.py`, `start_dfy.bat`)**: Double-click `start_dfy.bat` (or run `python start.py`) to auto-initialize `data/` and `config/modules.json`, start the local Hub (`127.0.0.1:18766`), verify HTTP 200 readiness, and automatically open the browser dashboard.

## [6.1.0] - 2026-12-24

### Added
- **DFY Anime Vault (`src/hub/hub_anime.py`)**: Zero-manual-entry anime tracker replacing manual spreadsheet workflows.
  - Native Windows `LCMapStringEx` Traditional↔Simplified Chinese conversion (zero external dependencies, `0.01ms`) for seamless Traditional Chinese search against Bangumi v0 API and Traditional Chinese display output.
  - Automated weekly ongoing-anime episode schedule check (`fetch_episode_schedule` & `check_ongoing_updates`), integrated into both Hub background checks and `auto_evolve.py`.
  - Visual poster card wall in `src/ui/hub_ui.html` with `+1 / -1` episode controls, `▶ 動畫瘋` external watch links, `🔄` metadata refresh, `✕` delete, `📡 檢查更新` manual trigger, `🎲 今晚看哪部` random picker, and `🆕` new-episode alerts.
  - Legacy CSV import compatibility (`import_legacy_csv`).
- **Strict Governance, Legal & AI Opt-Out Suite**:
  - Added `VERSION` (`6.1.0`), `CHANGELOG.md`, `NOTICE`, `LEGAL_AND_COMPLIANCE.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`.
  - Added explicit AI/TDM opt-out prohibiting Anthropic/Claude and third-party AI training via `AI_TRAINING_POLICY.md`, `robots.txt`, and W3C TDMRep `.well-known/tdmrep.json` (EU Directive 2019/790 Art. 4(3)).

### Security
- Enhanced `scripts/security_audit.py` to enforce strict SemVer 2.0.0 validation, mandatory compliance file presence, and zero-secret/zero-PII guarantees in CI.

## [6.0.0] - 2026-12-24

### Added
- Initial public clean-room release of **DFY OS** 4-layer modular local-first personal AI OS (`src/hub`, `src/agent`, `src/hud`, `src/plugins/briefing`, `src/ui`, `ARCHITECTURE.md`, `SECURITY.md`, GitHub Actions CI).
