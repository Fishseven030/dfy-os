# DFY OS — Local-First Modular Personal AI Operating System

> **Ultra-lightweight (~188 MB RAM, 0 VRAM), 4-layer modular Windows AI agent harness** featuring a hybrid concurrent tool engine, Windows UIA screen co-pilot, zero-friction clipboard radar, Flow Macros, and autonomous daily maintenance.

## Highlights

- **Strict 4-Layer Architecture (`src/hub/`)**: L0 Contracts & SQLite WAL Infrastructure → L1 Domain Services → L2 Thin Gateway (`<= 450` lines) → L3 Single Design Token System (`Obsidian Craft v2`).
- **Hybrid Agent Engine (`src/agent/agent_engine.py`)**:
  - Parallel read-only tool execution (`ThreadPoolExecutor`) + strict serial write execution.
  - 20s TTL read-only tool result cache (`~0.01ms` cache hit).
  - Progressive structured context compaction (preserves prompt cache hit rate).
  - `ToolErrorAdvisor` anti-loop recovery + `redact_secrets()` key masking.
- **DFY Glance HUD (`src/hud/`)**:
  - Global `Ctrl + Alt + Space` launcher with 0-VRAM Windows UIA structured window snapshots & multi-step transparent callout overlays.
  - Passive zero-friction clipboard bubble (auto-detects Tracebacks, URLs, long English text, minified JSON; auto-silenced during gaming).
- **Flow Macros & Autonomous Evolution (`src/hub/hub_macros.py`, `auto_evolve.py`)**:
  - One-click multi-tool macros (`morning_boot`, `pre_game_shield`, `interview_prep`, `deep_cleanup_audit`).
  - Windows 11 EcoQoS process tiering + automatic game-yield protection + catch-up daily maintenance.
- **Multi-Source Daily Briefing (`src/plugins/briefing/`)**: Whitelisted HTTPS RSS aggregator with smart sentence trimming and 2-column interactive magazine UI.

## Repository Structure

```text
DFY-OS-OpenSource/
├── config/modules.example.json   # Pluggable module toggles
├── src/
│   ├── agent/                    # Hybrid concurrent agent engine
│   ├── hub/                      # L0-L2 modular gateway, macros, radar, weapons, evolution
│   ├── hud/                      # Windows UIA Glance HUD & clipboard co-pilot
│   ├── plugins/briefing/         # Whitelisted multi-source RSS briefing worker
│   └── ui/                       # Obsidian Craft v2 tokens & web dashboards
├── scripts/security_audit.py     # Zero-secret pre-publish scanner
├── ARCHITECTURE.md
├── SECURITY.md
└── LICENSE (MIT)
```

## Quick Start (Windows 10 / 11, Python 3.11+)

1. Copy `config/modules.example.json` to `config/modules.json` and choose your modules.
2. Run the security audit before publishing any custom changes:
   ```powershell
   python scripts/security_audit.py
   ```
3. Configure your own OpenAI-compatible / DeepSeek backend endpoint locally (never commit API keys or `.env` files).

## License

MIT License — see [LICENSE](LICENSE).
