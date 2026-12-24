"""大肥魚一鍵設定與記憶快照備份工具（帶 SHA-256 校驗與 7 份自動輪替）。

僅備份核心設定、加密記憶庫、剪片風格記憶與 Echo 螢幕時間，絕不打包大型模型權重或影片。
"""
from __future__ import annotations

import hashlib
import json
import time
import zipfile
from pathlib import Path
from typing import Any

import hub_contracts as C

BACKUP_ROOT = C.HOME / "備份快照"
MAX_KEEP = 7


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(262144), b""):
            h.update(chunk)
    return h.hexdigest()


def create_snapshot(out_dir: Path | None = None) -> dict[str, Any]:
    """建立單筆 ZIP 備份快照並回傳 SHA-256 校驗碼，同時自動輪替保留最近 7 份。"""
    target_dir = out_dir or BACKUP_ROOT
    target_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    zip_path = target_dir / f"dafeiyu_snapshot_{ts}.zip"

    candidates = [
        C.DATA_DIR / "core.sqlite",
        C.DATA_DIR / "ledger.sqlite",
        C.DATA_DIR / "brain.seal",
        C.DATA_DIR / "config.json",
        C.DATA_DIR / "vram-mode.json",
        C.DATA_DIR / "local-brain.json",
        C.DATA_DIR / "screen-time.json",
        C.DATA_DIR / "hub_state.sqlite",
        C.STUDIO_ROOT / "_剪輯風格記憶.json",
        C.HOME / "追番館" / "anime_vault.json",
        C.HOME / "設定" / "obsidian_tokens.css",
    ]
    core_src = C.HOME / "核心" / "current" / "src" / "dafeiyu"
    core_files = [
        core_src / "agent_engine.py",
        core_src / "assistant_tools.py",
        core_src / "server.py",
        core_src / "util.py",
        core_src / "static" / "app.css",
        core_src / "static" / "index.html",
    ]
    included: list[str] = []
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for src in candidates:
            if src.is_file():
                arc = src.name
                zf.write(src, arcname=arc)
                included.append(arc)
        for csrc in core_files:
            if csrc.is_file():
                arc = f"core_src/{csrc.relative_to(core_src).as_posix()}"
                zf.write(csrc, arcname=arc)
                included.append(arc)

    digest = _sha256_file(zip_path)
    meta = {
        "ok": True,
        "archive": zip_path.name,
        "path": str(zip_path),
        "files_count": len(included),
        "files": included,
        "size_kb": round(zip_path.stat().st_size / 1024.0, 1),
        "sha256": digest,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    zip_path.with_suffix(".sha256.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    # 自動輪替保留最新 MAX_KEEP 份
    zips = sorted(target_dir.glob("dafeiyu_snapshot_*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in zips[MAX_KEEP:]:
        old.unlink(missing_ok=True)
        old.with_suffix(".sha256.json").unlink(missing_ok=True)
    return meta


if __name__ == "__main__":
    print(json.dumps(create_snapshot(), ensure_ascii=False, indent=2))
