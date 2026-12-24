"""Zero-Secret & Clean-Repo Security Audit for DFY OS Open Source."""
from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
FORBIDDEN_EXTS = {".sqlite", ".db", ".seal", ".token", ".key", ".pem", ".env", ".gguf", ".safetensors"}
SECRET_PATTERNS = [
    ("OpenAI/DeepSeek Key", re.compile(r"sk-[A-Za-z0-9_-]{20,}")),
    ("GitHub PAT", re.compile(r"ghp_[A-Za-z0-9]{20,}")),
    ("Google API Key", re.compile(r"AIza[0-9A-Za-z_-]{25,}")),
    ("Private Key Block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("Hardcoded Local User Path", re.compile(r"C:[\\/]Users[\\/]USER\b", re.I)),
]


REQUIRED_FILES = [
    "VERSION",
    "CHANGELOG.md",
    "LICENSE",
    "NOTICE",
    "SECURITY.md",
    "AI_TRAINING_POLICY.md",
    "LEGAL_AND_COMPLIANCE.md",
    "robots.txt",
    ".well-known/tdmrep.json",
    "start.py",
    "start_dfy.bat",
    "docs/CUSTOM_CHARACTER_AND_API.md",
    "config/persona.example.json",
    ".env.example",
]
SEMVER_RX = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")


def main() -> int:
    issues: list[str] = []
    for rel in REQUIRED_FILES:
        if not (ROOT / rel).is_file():
            issues.append(f"MISSING_COMPLIANCE_FILE: {rel}")
    vf = ROOT / "VERSION"
    if vf.is_file():
        ver = vf.read_text(encoding="utf-8").strip()
        if not SEMVER_RX.match(ver):
            issues.append(f"INVALID_SEMVER_VERSION: {ver!r}")
    scanned = 0
    for p in ROOT.rglob("*"):
        if ".git" in p.parts or not p.is_file():
            continue
        if p.name == "security_audit.py":
            continue
        scanned += 1
        if p.suffix.lower() in FORBIDDEN_EXTS or (p.name.startswith(".env") and p.name != ".env.example"):
            issues.append(f"FORBIDDEN_FILE: {p.relative_to(ROOT)}")
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for label, rx in SECRET_PATTERNS:
            for m in rx.finditer(txt):
                # 忽略測試或範例用的明顯假字串
                val = m.group(0)
                if "1234567890" in val or "abcdef" in val.lower():
                    continue
                issues.append(f"{label} in {p.relative_to(ROOT)}")
    if issues:
        print("SECURITY_AUDIT_FAILED:")
        for it in issues:
            print(" -", it)
        return 1
    print(f"SECURITY_AUDIT_PASSED: scanned={scanned} files, 0 secrets, 0 forbidden files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
