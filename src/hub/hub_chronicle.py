"""大肥魚 L1 領域服務：全專案工程歷程彙整與自動同步引擎。

核心職責：
1. 讀取 chronicle_data.json（策展歷程）並即時融合真實動態資料：
   - <DFY_HOME> 與 <EXTRA_TOOL_HUB> 的最新 Git commit / tag 紀錄
   - 實機硬體遙測、錯誤日誌大小、剪片專案數與 SHA-256 備份快照狀態
2. 支援輸出獨立離線版精美網頁（<DFY_HOME>\\規劃\\專案歷程總覽.html），
   並由 Git post-commit hook 在未來每次提交時自動重新同步，確保永遠不會過時。
"""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

import hub_contracts as C
import hub_infra as infra

CHRONICLE_DATA_FILE = C.HERE / "chronicle_data.json"
CHRONICLE_HTML_FILE = C.HERE / "project_chronicle.html"
STANDALONE_OUT_FILE = C.HOME / "規劃" / "專案歷程總覽.html"


def _git_recent_commits(repo: Path, limit: int = 20) -> list[dict[str, str]]:
    """讀取指定 Git 倉庫最新提交與版本標籤（純唯讀，失敗時安全回傳空陣列）。"""
    if not (repo / ".git").exists():
        return []
    try:
        r = subprocess.run(
            ["git", "-C", str(repo), "log", f"-n{limit}", "--format=%h|%ad|%D|%s", "--date=format:%Y-%m-%d %H:%M"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out: list[dict[str, str]] = []
        for ln in (r.stdout or "").splitlines():
            parts = ln.split("|", 3)
            if len(parts) == 4:
                out.append({
                    "repo": repo.name,
                    "hash": parts[0].strip(),
                    "date": parts[1].strip(),
                    "refs": parts[2].strip(),
                    "subject": parts[3].strip(),
                })
        return out
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, f"chronicle.git:{repo.name}", exc)
        return []


def _git_tags(repo: Path, limit: int = 10) -> list[str]:
    if not (repo / ".git").exists():
        return []
    try:
        r = subprocess.run(
            ["git", "-C", str(repo), "tag", "--sort=-creatordate"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return [t.strip() for t in (r.stdout or "").splitlines() if t.strip()][:limit]
    except Exception:
        return []


def _latest_backup_info() -> dict[str, Any]:
    bdir = C.HOME / "備份快照"
    if not bdir.is_dir():
        return {"exists": False}
    metas = sorted(bdir.glob("dafeiyu_snapshot_*.sha256.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not metas:
        return {"exists": False}
    doc = infra.read_json_resilient(metas[0], err_log=C.HUB_ERR_LOG)
    return {
        "exists": True,
        "archive": doc.get("archive", metas[0].name),
        "created_at": doc.get("created_at", ""),
        "size_kb": doc.get("size_kb", 0),
        "sha256_short": str(doc.get("sha256") or "")[:14],
    }


def build_chronicle_payload() -> dict[str, Any]:
    """組裝完整歷程資料（策展紀錄 ＋ 即時 Git 歷史 ＋ 系統快照指標）。"""
    base = infra.read_json_resilient(CHRONICLE_DATA_FILE, err_log=C.HUB_ERR_LOG)
    commits: list[dict[str, str]] = []
    tags_map: dict[str, list[str]] = {}
    for repo in (C.HOME, Path(r"<EXTRA_TOOL_HUB>")):
        if repo.is_dir():
            commits.extend(_git_recent_commits(repo, limit=18))
            tags_map[repo.name] = _git_tags(repo, limit=8)
    commits.sort(key=lambda x: x["date"], reverse=True)

    studio_projects_cnt = 0
    if C.VIDEO_OUT_DIR.is_dir():
        studio_projects_cnt = sum(1 for d in C.VIDEO_OUT_DIR.iterdir() if d.is_dir())

    err_kb = 0.0
    if C.HUB_ERR_LOG.is_file():
        try:
            err_kb = round(C.HUB_ERR_LOG.stat().st_size / 1024.0, 1)
        except OSError:
            pass

    return {
        "ok": True,
        "synced_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "title": base.get("title", "全專案工程歷程總覽"),
        "subtitle": base.get("subtitle", ""),
        "profile": base.get("profile", {}),
        "projects": base.get("projects", []),
        "live": {
            "commits": commits[:24],
            "tags": tags_map,
            "studio_projects_count": studio_projects_cnt,
            "hub_errors_kb": err_kb,
            "backup": _latest_backup_info(),
            "local_brain_enabled": bool(infra.read_json_resilient(C.LOCAL_BRAIN_FILE).get("enabled", False)),
        },
    }


def export_standalone_html(out_path: Path | None = None) -> dict[str, Any]:
    """將最新歷程資料內嵌輸出為獨立離線 HTML（免啟動伺服器也可直接雙擊開啟）。"""
    if not CHRONICLE_HTML_FILE.is_file():
        return {"ok": False, "error": "project_chronicle.html missing"}
    payload = build_chronicle_payload()
    html = CHRONICLE_HTML_FILE.read_text(encoding="utf-8")
    tokens_css = C.OBSIDIAN_TOKENS_FILE.read_text(encoding="utf-8") if C.OBSIDIAN_TOKENS_FILE.is_file() else ""
    inject = (
        f"<style>{tokens_css}</style>\n"
        f"<script>window.__CHRONICLE_PRELOAD__ = {json.dumps(payload, ensure_ascii=False)};</script>"
    )
    rendered = html.replace('<link rel="stylesheet" href="/_hub/tokens.css">', inject, 1)
    target = out_path or STANDALONE_OUT_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".html.tmp")
    tmp.write_text(rendered, encoding="utf-8")
    tmp.replace(target)
    return {"ok": True, "path": str(target), "synced_at": payload["synced_at"], "commits_count": len(payload["live"]["commits"])}


if __name__ == "__main__":
    import sys
    if "--export" in sys.argv:
        print(json.dumps(export_standalone_html(), ensure_ascii=False))
    else:
        print(json.dumps(build_chronicle_payload(), ensure_ascii=False)[:400])
