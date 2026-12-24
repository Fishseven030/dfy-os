# Security Policy & Safety Guardrails

DFY OS is built around **Local-First Privacy** and **Human-in-the-Loop Safety**:

1. **Zero Secret Leakage (`redact_secrets`)**: Both `src/agent/agent_engine.py` and `src/hud/glance_hud.pyw` automatically mask API keys (`sk-*`, `ghp_*`, `AIza*`, `Bearer *`) before context compaction or external LLM forwarding.
2. **Read-Only by Default**: Disk cleanup and system diagnostics never auto-delete user files.
3. **UI Automation Safety Guard**:
   - Sensitive UI buttons (Delete, Format, Pay, Transfer, Checkout, Uninstall) are hard-blocked from auto-clicking.
   - Moving the mouse > 35px or double-pressing `Esc` immediately aborts automated actions.
4. **Strict Loopback Isolation**: All local gateways bind to `127.0.0.1` by default; LAN binding requires explicit `DFY_HUB_HOST` opt-in.
5. **Pre-Publish Audit**: Run `python scripts/security_audit.py` before any commit or push to guarantee zero leaked keys, tokens, or personal database files.
