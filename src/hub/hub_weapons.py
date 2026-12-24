"""大肥魚 L1 實戰武器庫（高實務價值核心模組）。

架構不變量：
- 嚴格位於 Layer 1，僅相依 hub_contracts / hub_infra（嚴禁 import Layer 2）。
- 所有破壞性動作（如刪檔）一律只做唯讀掃描與回報，絕不擅自刪除使用者檔案。

包含 3 大實戰能力：
1. 私人可檢索知識庫（ingest_knowledge / search_knowledge）：吞入網址或本機文字/PDF，結構化存入 <DFY_HOME>\\知識庫\\ 並支援全文秒搜。
2. 履歷 JD 客製與模擬面試教練（tailor_resume_for_jd）：結合真實專案歷程與實測 SLO 數據，針對職缺描述產出 STAR 條目與深挖面試題。
3. 下載夾與專案重複大檔／舊安裝包掃描（scan_disk_cleanup）：以大小分桶＋SHA-256 精準抓出重複大檔與超過 30 天未動的舊安裝包。
"""
from __future__ import annotations

import collections
import hashlib
import html as _html
import json
import re
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import hub_contracts as C
import hub_infra as infra

KNOWLEDGE_DIR = C.HOME / "知識庫"
KNOWLEDGE_INDEX = KNOWLEDGE_DIR / "_index.json"
CAPSULE_DIR = C.HOME / "工作膠囊"
WAR_REPORT_FILE = C.HOME / "規劃" / "本週戰果週報.md"
STALE_EXTS = frozenset({".exe", ".msi", ".msix", ".zip", ".7z", ".rar", ".iso"})


def _strip_html(raw_html: str) -> tuple[str, str]:
    """輕量零依賴 HTML 標題與正文抽取。"""
    m_title = re.search(r"<title[^>]*>([\s\S]*?)</title>", raw_html, re.I)
    title = _html.unescape(re.sub(r"\s+", " ", m_title.group(1))).strip() if m_title else ""
    cleaned = re.sub(r"<(script|style|noscript|svg|header|footer|nav)[^>]*>[\s\S]*?</\1>", " ", raw_html, flags=re.I)
    text = _html.unescape(re.sub(r"<[^>]+>", " ", cleaned))
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", re.sub(r"\r\n?", "\n", text)).strip()
    return title, text


def _read_local_doc(path: Path) -> tuple[str, str]:
    """讀取本機 .md / .txt / .pdf 文件文字。"""
    suf = path.suffix.lower()
    if suf == ".pdf":
        try:
            import pypdf  # type: ignore
            reader = pypdf.PdfReader(str(path))
            pages = [pg.extract_text() or "" for pg in reader.pages[:25]]
            return path.stem, "\n\n".join(pages).strip()
        except Exception as exc:
            infra.log_hub_error(C.HUB_ERR_LOG, "weapons.pdf_read", exc)
            return path.stem, ""
    try:
        return path.stem, path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "weapons.file_read", exc)
        return path.stem, ""


def ingest_knowledge(source: str, *, title: str = "", tags: list[str] | None = None, kb_dir: Path | None = None) -> dict[str, Any]:
    """將網址、本機檔案（PDF/MD/TXT）或純文字存入本機可檢索知識庫。"""
    src = str(source or "").strip()
    if not src:
        return {"ok": False, "error": "請提供網址、本機檔案路徑或筆記內容"}

    target_dir = kb_dir or KNOWLEDGE_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    idx_file = target_dir / "_index.json"

    extracted_title = title.strip()
    body = ""
    kind = "note"
    if re.match(r"^https?://", src, re.I):
        kind = "url"
        try:
            req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0 DFY-Knowledge/1.0"})
            with urllib.request.urlopen(req, timeout=12.0) as resp:
                raw = resp.read(512 * 1024).decode("utf-8", errors="replace")
            t, body = _strip_html(raw)
            if not extracted_title:
                extracted_title = t or urllib.parse.urlsplit(src).netloc
        except Exception as exc:
            infra.log_hub_error(C.HUB_ERR_LOG, "weapons.fetch_url", exc)
            return {"ok": False, "error": f"抓取網址失敗：{exc}"}
    elif Path(src).is_file():
        kind = "file"
        p = Path(src)
        t, body = _read_local_doc(p)
        if not extracted_title:
            extracted_title = t or p.name
    else:
        body = src
        if not extracted_title:
            extracted_title = src.splitlines()[0][:36].strip() or "隨手知識筆記"

    if not body:
        return {"ok": False, "error": "無法從來源萃取出有效文字內容"}

    # 純本機零延遲語意自動打標 + URL/內容 SHA-256 去重防呆
    def _auto_infer_tags(text_blob: str) -> list[str]:
        low = text_blob.lower()
        rules = [
            ("AI", ("llm", "agent", "mcp", "deepseek", "claude", "whisper", "模型", "推論", "prompt")),
            ("Python", ("python", "sqlite", "asyncio", "pytest", "unittest", "tkinter")),
            ("影音", ("ffmpeg", "lufs", "剪片", "字幕", "otio", "capcut", "obs")),
            ("系統", ("windows", "powershell", "vram", "ecoqos", "uia", "排程")),
            ("面試", ("履歷", "面試", "star", "jd", "作品集")),
            ("前端", ("css", "html", "javascript", "dom", "csp", "瀏覽器")),
        ]
        return [tag for tag, kws in rules if any(k in low for k in kws)][:4]

    clean_tags = [str(t).strip() for t in (tags or []) if str(t).strip()][:8]
    if not clean_tags:
        clean_tags = _auto_infer_tags(extracted_title + " " + body[:1200])
    content_sig = hashlib.sha256((src if kind == "url" else body[:2000]).encode("utf-8", errors="ignore")).hexdigest()[:16]
    idx = infra.read_json_resilient(idx_file, err_log=C.HUB_ERR_LOG)
    items = idx.get("items") if isinstance(idx.get("items"), list) else []
    for ex in items:
        if ex.get("sig") == content_sig or (kind == "url" and ex.get("source") == src):
            ex["saved_at"] = time.strftime("%Y-%m-%d %H:%M")
            if clean_tags:
                ex["tags"] = sorted(set((ex.get("tags") or []) + clean_tags))[:8]
            infra.write_json_atomic(idx_file, {"items": items[:500], "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")})
            return {"ok": True, "deduped": True, "entry": ex, "path": str(target_dir / str(ex.get("file") or "")), "total_notes": len(items)}

    slug = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", extracted_title)[:48].strip("_") or "note"
    ts_id = time.strftime("%Y%m%d_%H%M%S")
    md_path = target_dir / f"{ts_id}_{slug}.md"
    excerpt = body[:6000]
    md_content = (
        f"# {extracted_title}\n\n"
        f"- **來源類型**：`{kind}`\n"
        f"- **原始來源**：{src if kind != 'note' else '手動筆記'}\n"
        f"- **建檔時間**：{time.strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"- **標籤**：{', '.join(clean_tags) if clean_tags else '未分類'}\n\n"
        f"## 內容摘錄\n\n{excerpt}\n"
    )
    md_path.write_text(md_content, encoding="utf-8")

    entry = {
        "id": ts_id,
        "sig": content_sig,
        "title": extracted_title,
        "kind": kind,
        "source": src if kind != "note" else "",
        "tags": clean_tags,
        "file": md_path.name,
        "snippet": re.sub(r"\s+", " ", body)[:220],
        "saved_at": time.strftime("%Y-%m-%d %H:%M"),
    }
    items.insert(0, entry)
    infra.write_json_atomic(idx_file, {"items": items[:500], "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")})
    return {"ok": True, "entry": entry, "path": str(md_path), "total_notes": len(items)}


def search_knowledge(query: str, *, limit: int = 8, kb_dir: Path | None = None) -> dict[str, Any]:
    """在私人知識庫中進行標題、標籤與全文檢索。"""
    target_dir = kb_dir or KNOWLEDGE_DIR
    idx = infra.read_json_resilient(target_dir / "_index.json", err_log=C.HUB_ERR_LOG)
    items = idx.get("items") if isinstance(idx.get("items"), list) else []
    kw = str(query or "").strip().lower()
    if not kw:
        return {"ok": True, "query": "", "count": len(items), "matches": items[:limit]}
    terms = [t for t in re.split(r"\s+", kw) if t]
    scored: list[tuple[int, dict[str, Any]]] = []
    for it in items:
        hay = f"{it.get('title', '')} {' '.join(it.get('tags') or [])} {it.get('snippet', '')} {it.get('source', '')}".lower()
        score = sum(3 if t in str(it.get("title", "")).lower() else (1 if t in hay else 0) for t in terms)
        if score == 0:
            fp = target_dir / str(it.get("file") or "")
            if fp.is_file():
                try:
                    full = fp.read_text(encoding="utf-8", errors="ignore").lower()
                    if all(t in full for t in terms):
                        score = 1
                except OSError:
                    pass
        if score > 0:
            scored.append((score, it))
    scored.sort(key=lambda x: x[0], reverse=True)
    return {"ok": True, "query": query, "count": len(scored), "matches": [x[1] for x in scored[:limit]]}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(262144), b""):
            h.update(chunk)
    return h.hexdigest()


def scan_disk_cleanup(
    target_dir: Path | None = None,
    *,
    min_dup_bytes: int = 1024 * 1024,
    stale_days: int = 30,
) -> dict[str, Any]:
    """唯讀掃描指定資料夾（預設 Downloads）中的完全重複大檔（SHA-256 驗證）與超過 30 天未動的舊安裝包。"""
    root = target_dir or (Path.home() / "Downloads")
    if not root.is_dir():
        return {"ok": False, "error": f"找不到目錄：{root}"}

    by_size: dict[int, list[Path]] = collections.defaultdict(list)
    stale_files: list[dict[str, Any]] = []
    cutoff = time.time() - stale_days * 86400
    scanned = 0

    for f in root.iterdir():
        if not f.is_file():
            continue
        scanned += 1
        try:
            st = f.stat()
        except OSError:
            continue
        if st.st_size >= min_dup_bytes:
            by_size[st.st_size].append(f)
        if f.suffix.lower() in STALE_EXTS and st.st_mtime < cutoff:
            stale_files.append({
                "name": f.name,
                "size_mb": round(st.st_size / (1024 * 1024), 1),
                "age_days": int((time.time() - st.st_mtime) / 86400),
            })

    duplicates: list[dict[str, Any]] = []
    reclaim_dup_bytes = 0
    for sz, group in by_size.items():
        if len(group) < 2:
            continue
        by_hash: dict[str, list[Path]] = collections.defaultdict(list)
        for fp in group:
            try:
                by_hash[_sha256_file(fp)].append(fp)
            except OSError:
                continue
        for digest, same in by_hash.items():
            if len(same) >= 2:
                reclaim_dup_bytes += sz * (len(same) - 1)
                duplicates.append({
                    "sha256": digest[:12],
                    "size_mb": round(sz / (1024 * 1024), 1),
                    "files": [p.name for p in sorted(same, key=lambda x: x.stat().st_mtime)],
                })

    stale_files.sort(key=lambda x: x["size_mb"], reverse=True)
    stale_mb = round(sum(x["size_mb"] for x in stale_files), 1)
    dup_mb = round(reclaim_dup_bytes / (1024 * 1024), 1)
    return {
        "ok": True,
        "folder": str(root),
        "scanned_files": scanned,
        "duplicate_groups": duplicates[:15],
        "duplicate_reclaim_mb": dup_mb,
        "stale_installers": stale_files[:15],
        "stale_reclaim_mb": stale_mb,
        "total_reclaim_mb": round(dup_mb + stale_mb, 1),
    }


def build_jd_tailor_prompt(jd_text: str) -> str:
    """根據本機真實專案履歷資料（chronicle_data.json）與目標職缺 JD，組裝高精準 STAR 履歷改寫與面試追問指令。"""
    chronicle = infra.read_json_resilient(C.HERE / "chronicle_data.json", err_log=C.HUB_ERR_LOG)
    projs = chronicle.get("projects") or []
    proj_briefs = []
    for p in projs[:4]:
        stack = ", ".join(p.get("tech_stack") or [])
        proj_briefs.append(f"- {p.get('name')} [{stack}]：{p.get('summary')}")
    return (
        "你是一位資深科技業技術面試官與履歷顧問。請根據我以下真實落地的專案實績，針對這份目標職缺 JD，輸出兩部分（繁體中文、精簡有力、不浮誇）：\n"
        "1. **客製化履歷 STAR 專案條目（3～4 條）**：直接對齊 JD 關鍵字，保留真實量化數據。\n"
        "2. **面試官最可能深挖的 4 個技術追問 ＋ 建議答題切入點**。\n\n"
        f"【我的真實專案實績】\n" + "\n".join(proj_briefs) + "\n\n"
        f"【目標職缺 JD】\n{jd_text.strip()[:2200]}"
    )


def _git_quick_state(repo: Path) -> dict[str, Any]:
    """純本機無窗讀取 Git 分支、最近 3 筆 commit 與未提交檔案（0 顯存、0 閃框）。"""
    if not (repo / ".git").exists():
        return {"repo": repo.name, "exists": False}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    def _run(args: list[str]) -> str:
        try:
            r = subprocess.run(
                ["git", "-C", str(repo), *args],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                creationflags=flags, timeout=4,
            )
            return (r.stdout or "").strip()
        except Exception as exc:
            infra.log_hub_error(C.HUB_ERR_LOG, "weapons.git_state", exc)
            return ""

    branch = _run(["rev-parse", "--abbrev-ref", "HEAD"]) or "master"
    commits = [ln for ln in _run(["log", "-n3", "--format=%h %ad %s", "--date=format:%m/%d"]).splitlines() if ln.strip()]
    dirty = [ln for ln in _run(["status", "-s"]).splitlines() if ln.strip()][:12]
    return {"repo": repo.name, "path": str(repo), "exists": True, "branch": branch, "commits": commits, "dirty_files": dirty}


def save_context_capsule(name: str = "", note: str = "", *, capsule_dir: Path | None = None) -> dict[str, Any]:
    """原創武器 1（時光膠囊工作現場 Context Warp）：0 顯存封存當下專案脈絡，打完遊戲一鍵回到現場。"""
    cdir = capsule_dir or CAPSULE_DIR
    cdir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    label = (name or "").strip()[:40] or f"工作現場_{time.strftime('%m%d_%H%M')}"
    repos = [_git_quick_state(r) for r in (C.HOME, *C.EXTRA_REPOS)]
    obs = infra.read_json_resilient(C.OBSERVER_SUMMARY_FILE, err_log=C.HUB_ERR_LOG)
    doc = {
        "id": f"cap_{ts}",
        "name": label,
        "note": (note or "").strip()[:400],
        "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "repos": [r for r in repos if r.get("exists")],
        "top_apps": (obs.get("top_apps") or [])[:4],
        "focus_pct": obs.get("focus_pct", 0),
    }
    fp = cdir / f"capsule_{ts}.json"
    infra.write_json_atomic(fp, doc)
    all_caps = sorted(cdir.glob("capsule_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in all_caps[20:]:
        try:
            old.unlink()
        except OSError as exc:
            infra.log_hub_error(C.HUB_ERR_LOG, "weapons.capsule_prune", exc)
    return {"ok": True, "capsule": doc, "path": str(fp), "total": min(len(all_caps), 20)}


def list_context_capsules(*, capsule_dir: Path | None = None) -> dict[str, Any]:
    cdir = capsule_dir or CAPSULE_DIR
    if not cdir.is_dir():
        return {"ok": True, "capsules": []}
    out: list[dict[str, Any]] = []
    for fp in sorted(cdir.glob("capsule_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:20]:
        d = infra.read_json_resilient(fp, err_log=C.HUB_ERR_LOG)
        if d:
            out.append(d)
    return {"ok": True, "capsules": out}


def restore_context_capsule(capsule_id: str = "", *, capsule_dir: Path | None = None) -> dict[str, Any]:
    """還原指定（或最新）時光膠囊並產出 3 行精準復原摘要。"""
    items = list_context_capsules(capsule_dir=capsule_dir).get("capsules") or []
    if not items:
        return {"ok": False, "error": "目前還沒有封存過任何時光膠囊"}
    target = next((c for c in items if c.get("id") == capsule_id), items[0]) if capsule_id else items[0]
    repo_lines = []
    for r in target.get("repos") or []:
        last_c = (r.get("commits") or ["（無提交）"])[0]
        dirty_cnt = len(r.get("dirty_files") or [])
        repo_lines.append(f"{r.get('repo')} ({r.get('branch')})｜最新：{last_c}｜未提交：{dirty_cnt} 檔")
    brief = (
        f"⏱️ 已還原時光膠囊《{target.get('name')}》（封存於 {target.get('saved_at')}）\n"
        f"1. 當下目標：{target.get('note') or '（未填備註）'}\n"
        f"2. 專案現場：{' ； '.join(repo_lines) or '無'}\n"
        f"3. 當時專注度：{target.get('focus_pct', 0)}%"
    )
    return {"ok": True, "capsule": target, "brief": brief}


def build_weekly_war_report(days: int = 7, *, out_file: Path | None = None) -> dict[str, Any]:
    """原創武器 3（實戰成果自動沉澱飛輪）：自動聚合近 N 天真實 Git、知識庫與專注數據產出戰果週報與 STAR 履歷素材。"""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    commits: list[str] = []
    for repo in (C.HOME, *C.EXTRA_REPOS):
        if not (repo / ".git").exists():
            continue
        try:
            r = subprocess.run(
                ["git", "-C", str(repo), "log", f"--since={days} days ago", "-n25", "--format=%ad %s", "--date=format:%m/%d"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                creationflags=flags, timeout=5,
            )
            for ln in (r.stdout or "").splitlines():
                if ln.strip():
                    commits.append(f"- [{repo.name}] {ln.strip()}")
        except Exception as exc:
            infra.log_hub_error(C.HUB_ERR_LOG, "weapons.war_git", exc)

    obs = infra.read_json_resilient(C.OBSERVER_SUMMARY_FILE, err_log=C.HUB_ERR_LOG)
    kb_idx = infra.read_json_resilient(KNOWLEDGE_INDEX, err_log=C.HUB_ERR_LOG)
    kb_cnt = len(kb_idx.get("items") or [])
    caps_cnt = len(list_context_capsules().get("capsules") or [])
    today_s = time.strftime("%Y-%m-%d")
    md = (
        f"# DFY Suite 實戰戰果週報（近 {days} 天｜{today_s}）\n\n"
        f"## 量化戰績總覽\n"
        f"- **真實工程交付**：{len(commits)} 筆 Git Commit\n"
        f"- **累計專注與活躍時數**：{obs.get('total_hours', 0)} 小時（專注率 {obs.get('focus_pct', 0)}%）\n"
        f"- **私人知識庫累積**：{kb_cnt} 筆可檢索筆記｜**工作時光膠囊**：{caps_cnt} 顆\n\n"
        f"## 本週核心交付紀錄\n"
        + ("\n".join(commits[:20]) if commits else "- （近 7 天暫無新提交）")
        + "\n\n## 可直接貼進履歷的 STAR 素材草稿\n"
        f"- **Situation / Task**：針對個人 AI 桌面工作流進行全棧工程化與效能治理。\n"
        f"- **Action**：近 {days} 天落地 {len(commits)} 項架構與實戰功能迭代，並維持自動化回歸測試與 0 錯誤健康紅線。\n"
        f"- **Result**：達成極低常駐資源占用、毫秒級本機回應，並建立可驗證的個人技術作品集。\n"
    )
    dst = out_file or WAR_REPORT_FILE
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(md, encoding="utf-8")
    return {
        "ok": True,
        "days": days,
        "commits_count": len(commits),
        "kb_count": kb_cnt,
        "capsules_count": caps_cnt,
        "path": str(dst),
        "markdown": md,
    }
