# Contributing to DFY OS

Thank you for your interest in contributing to **DFY OS**!

## Engineering Standards
1. **Strict 4-Layer Architecture**: Respect L0 → L1 → L2 → L3 boundaries defined in [ARCHITECTURE.md](ARCHITECTURE.md). Zero silent `except Exception: pass`.
2. **Semantic Versioning 2.0.0**: All releases strictly follow `MAJOR.MINOR.PATCH` (`VERSION` + `CHANGELOG.md` + annotated Git tag `vX.Y.Z`).
3. **Conventional Commits**: Use `feat(...)`, `fix(...)`, `security(...)`, `docs(...)`, `refactor(...)`.
4. **Mandatory Pre-Push Audit**: Run both commands and ensure 0 errors before opening a PR:
   ```powershell
   python -m compileall -q src scripts
   python scripts/security_audit.py
   ```
5. **AI Training Policy**: All contributions are subject to [LICENSE](LICENSE), [NOTICE](NOTICE), and [AI_TRAINING_POLICY.md](AI_TRAINING_POLICY.md).
