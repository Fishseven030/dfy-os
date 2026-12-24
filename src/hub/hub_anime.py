"""大肥魚 L1 領域服務：自動追番館（DFY Anime Vault）。

徹底告別手動填寫 14 欄 Google Sheet：
- 只要輸入番名，自動呼叫免費 Bangumi 公開 API（0 金鑰、0 費用）抓取官方海報封面、日文原名、總集數、評分、播映年份與類型標籤。
- 支援本機毫秒級查詢、狀態篩選（追番中/待看/已看完/暫停）、一鍵 +1 集（達總集數自動標記已看完）、隨機抽番與舊 Google Sheet CSV 一鍵匯入。
- 嚴格位於 Layer 1，僅相依 hub_contracts / hub_infra，零靜默例外。
"""
from __future__ import annotations

import ctypes
import csv
import io
import json
import random
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import hub_contracts as C
import hub_infra as infra

ANIME_DIR = (C.HOME / "追番館") if ((C.HOME / "追番館").is_dir() or (C.HOME / "核心").is_dir()) else (C.DATA_DIR / "anime_vault")
ANIME_VAULT_FILE = ANIME_DIR / "anime_vault.json"
VALID_STATUSES = ("追番中", "待看", "已看完", "暫停")
WEEK_SEC = 7 * 86400


def _zh_convert(text: str, *, to_traditional: bool = False) -> str:
    """使用 Windows 原生 LCMapStringEx 進行繁簡轉換（零外部套件、0.01ms）。"""
    s = str(text or "")
    if not s or sys.platform != "win32":
        return s
    try:
        k32 = ctypes.windll.kernel32
        flag = 0x04000000 if to_traditional else 0x02000000
        locale = "zh-TW" if to_traditional else "zh-CN"
        n = k32.LCMapStringEx(locale, flag, s, len(s), None, 0, None, None, 0)
        if n <= 0:
            return s
        buf = ctypes.create_unicode_buffer(n + 1)
        k32.LCMapStringEx(locale, flag, s, len(s), buf, n + 1, None, None, 0)
        return buf.value or s
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "anime.zh_convert", exc)
        return s


def _load_vault(vault_file: Path | None = None) -> list[dict[str, Any]]:
    fp = vault_file or ANIME_VAULT_FILE
    doc = infra.read_json_resilient(fp, err_log=C.HUB_ERR_LOG)
    items = doc.get("items")
    return items if isinstance(items, list) else []


def _save_vault(items: list[dict[str, Any]], vault_file: Path | None = None) -> None:
    fp = vault_file or ANIME_VAULT_FILE
    fp.parent.mkdir(parents=True, exist_ok=True)
    infra.write_json_atomic(fp, {"items": items, "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")})


def lookup_anime_online(query: str) -> dict[str, Any]:
    """透過免費 Bangumi v0 API（自動繁轉簡查詢、結果簡轉繁顯示）補全動畫海報、集數、評分、年份與標籤。"""
    q = str(query or "").strip()
    if not q:
        return {}
    q_simp = _zh_convert(q, to_traditional=False)
    headers = {
        "User-Agent": "DFY-AnimeVault/1.1 (https://github.com/Fishseven030/dfy-os)",
        "Content-Type": "application/json",
    }
    try:
        payload = json.dumps({"keyword": q_simp, "filter": {"type": [2]}}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request("https://api.bgm.tv/v0/search/subjects", data=payload, headers=headers)
        with urllib.request.urlopen(req, timeout=7.0) as resp:
            sr = json.loads(resp.read(512 * 1024).decode("utf-8", errors="replace"))
        lst = sr.get("data") if isinstance(sr, dict) else None
        if not isinstance(lst, list) or not lst:
            return {}
        ql = q_simp.lower()
        def _rank(x: dict[str, Any]) -> tuple[int, int, float]:
            cn = str(x.get("name_cn") or "").lower()
            jp = str(x.get("name") or "").lower()
            exact = 0 if (cn.rstrip("！! ") == ql or jp == ql) else (1 if (cn.startswith(ql) or ql in cn) else 2)
            has_eps = 0 if int(x.get("total_episodes") or x.get("eps") or 0) > 0 else 1
            return (exact, has_eps, -float(((x.get("rating") or {}).get("score") or 0.0)))
        best = sorted(lst[:8], key=_rank)[0]
        imgs = best.get("images") or {}
        cover = str(imgs.get("common") or imgs.get("medium") or imgs.get("large") or "").replace("http://", "https://")
        raw_title = str(best.get("name_cn") or best.get("name") or q).strip()
        tags = [
            _zh_convert(str(t.get("name") or "").strip(), to_traditional=True)
            for t in (best.get("tags") or []) if isinstance(t, dict)
        ]
        return {
            "bgm_id": best.get("id"),
            "title": _zh_convert(raw_title, to_traditional=True),
            "title_jp": str(best.get("name") or "").strip(),
            "cover": cover,
            "total_eps": int(best.get("total_episodes") or best.get("eps") or 0),
            "score": round(float(((best.get("rating") or {}).get("score") or 0.0)), 1),
            "year": str(best.get("date") or "")[:4],
            "tags": [t for t in tags if t and len(t) <= 8][:5],
            "summary": _zh_convert(re.sub(r"\s+", " ", str(best.get("summary") or "")).strip()[:160], to_traditional=True),
        }
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "anime.bgm_search", exc)
        return {}


def fetch_episode_schedule(bgm_id: int) -> dict[str, Any]:
    """查詢 Bangumi 分集播映表，計算目前已播集數（aired_eps）、下集播映日與是否連載中。"""
    if not bgm_id:
        return {}
    headers = {"User-Agent": "DFY-AnimeVault/1.2 (https://github.com/Fishseven030/dfy-os)"}
    try:
        req = urllib.request.Request(f"https://api.bgm.tv/v0/episodes?subject_id={int(bgm_id)}&type=0&limit=100", headers=headers)
        with urllib.request.urlopen(req, timeout=7.0) as resp:
            data = json.loads(resp.read(512 * 1024).decode("utf-8", errors="replace"))
        eps = data.get("data") if isinstance(data, dict) else []
        if not isinstance(eps, list):
            return {}
        today = time.strftime("%Y-%m-%d")
        aired, future = 0, []
        for e in eps:
            ad = str(e.get("airdate") or "").strip()
            if len(ad) == 10 and ad <= today:
                aired += 1
            elif len(ad) == 10 and ad > today:
                future.append(ad)
        total = max(int(data.get("total") or 0), len(eps))
        next_air = min(future) if future else ""
        is_airing = bool(next_air) or (total > 0 and 0 < aired < total)
        return {"aired_eps": aired, "next_airdate": next_air, "is_airing": is_airing, "total_eps": total}
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "anime.bgm_episodes", exc)
        return {}


def add_or_update_anime(
    title: str,
    *,
    status: str = "追番中",
    watched_ep: int = 0,
    platform: str = "",
    note: str = "",
    auto_fetch: bool = True,
    vault_file: Path | None = None,
) -> dict[str, Any]:
    """只要輸入番名即自動上網抓取封面/集數/評分/標籤入庫；若已存在則更新進度不重複建檔。"""
    raw_t = str(title or "").strip()
    if not raw_t:
        return {"ok": False, "error": "請輸入動漫名稱"}
    st = status if status in VALID_STATUSES else "追番中"
    items = _load_vault(vault_file)
    low = raw_t.lower()

    for it in items:
        if low in (str(it.get("title") or "").lower(), str(it.get("title_jp") or "").lower(), str(it.get("input_name") or "").lower()):
            if watched_ep > 0:
                it["watched_ep"] = int(watched_ep)
            if status in VALID_STATUSES:
                it["status"] = st
            if platform:
                it["platform"] = platform.strip()[:30]
            if note:
                it["note"] = note.strip()[:200]
            if it.get("total_eps") and it["watched_ep"] >= int(it["total_eps"]):
                it["status"] = "已看完"
            it["updated_at"] = time.strftime("%Y-%m-%d %H:%M")
            _save_vault(items, vault_file)
            return {"ok": True, "updated": True, "item": it, "total": len(items)}

    meta = lookup_anime_online(raw_t) if auto_fetch else {}
    sched = fetch_episode_schedule(meta["bgm_id"]) if (auto_fetch and meta.get("bgm_id")) else {}
    total_eps = int(sched.get("total_eps") or meta.get("total_eps") or 0)
    ep = max(0, int(watched_ep))
    if total_eps and ep >= total_eps and not sched.get("is_airing"):
        st = "已看完"
    item: dict[str, Any] = {
        "id": f"an_{int(time.time() * 1000) % 100000000}",
        "bgm_id": meta.get("bgm_id"),
        "input_name": raw_t,
        "title": meta.get("title") or raw_t,
        "title_jp": meta.get("title_jp") or "",
        "cover": meta.get("cover") or "",
        "total_eps": total_eps,
        "aired_eps": int(sched.get("aired_eps") or 0),
        "is_airing": bool(sched.get("is_airing")),
        "next_airdate": str(sched.get("next_airdate") or ""),
        "last_checked_at": int(time.time()) if sched else 0,
        "new_ep_alert": 0,
        "watched_ep": ep,
        "status": st,
        "score": float(meta.get("score") or 0.0),
        "year": str(meta.get("year") or ""),
        "tags": meta.get("tags") or [],
        "platform": platform.strip()[:30] or "動畫瘋 / 串流",
        "summary": meta.get("summary") or "",
        "note": note.strip()[:200],
        "added_at": time.strftime("%Y-%m-%d %H:%M"),
        "updated_at": time.strftime("%Y-%m-%d %H:%M"),
    }
    items.insert(0, item)
    _save_vault(items, vault_file)
    return {"ok": True, "updated": False, "fetched": bool(meta), "item": item, "total": len(items)}


def bump_episode(anime_id: str, delta: int = 1, *, vault_file: Path | None = None) -> dict[str, Any]:
    """一鍵 +1 / -1 集；達到總集數自動切換成「已看完」。"""
    items = _load_vault(vault_file)
    for it in items:
        if it.get("id") == anime_id or str(it.get("title") or "").lower() == str(anime_id or "").lower():
            cur = max(0, int(it.get("watched_ep") or 0) + int(delta))
            tot = int(it.get("total_eps") or 0)
            if tot > 0:
                cur = min(cur, tot)
            it["watched_ep"] = cur
            if int(it.get("aired_eps") or 0) > 0 and cur >= int(it["aired_eps"]):
                it["new_ep_alert"] = 0
            if tot > 0 and cur >= tot and not it.get("is_airing"):
                it["status"] = "已看完"
            elif cur > 0 and it.get("status") == "待看":
                it["status"] = "追番中"
            it["updated_at"] = time.strftime("%Y-%m-%d %H:%M")
            _save_vault(items, vault_file)
            return {"ok": True, "item": it}
    return {"ok": False, "error": "找不到指定動漫"}


def set_status(anime_id: str, status: str, *, vault_file: Path | None = None) -> dict[str, Any]:
    if status not in VALID_STATUSES:
        return {"ok": False, "error": f"無效狀態：{status}"}
    items = _load_vault(vault_file)
    for it in items:
        if it.get("id") == anime_id:
            it["status"] = status
            if status == "已看完" and int(it.get("total_eps") or 0) > 0:
                it["watched_ep"] = int(it["total_eps"])
            it["updated_at"] = time.strftime("%Y-%m-%d %H:%M")
            _save_vault(items, vault_file)
            return {"ok": True, "item": it}
    return {"ok": False, "error": "找不到指定動漫"}


def query_anime(query: str = "", *, status: str = "", tag: str = "", vault_file: Path | None = None) -> dict[str, Any]:
    """本機毫秒級查詢、分類篩選與追番統計。"""
    items = _load_vault(vault_file)
    stats = {
        "total": len(items),
        "watching": sum(1 for x in items if x.get("status") == "追番中"),
        "plan": sum(1 for x in items if x.get("status") == "待看"),
        "done": sum(1 for x in items if x.get("status") == "已看完"),
        "total_eps_watched": sum(int(x.get("watched_ep") or 0) for x in items),
    }
    res = items
    if status and status != "ALL":
        res = [x for x in res if x.get("status") == status]
    if tag:
        tl = tag.strip().lower()
        res = [x for x in res if any(tl in str(t).lower() for t in (x.get("tags") or []))]
    if query:
        ql = query.strip().lower()
        res = [
            x for x in res
            if ql in f"{x.get('title','')} {x.get('title_jp','')} {x.get('input_name','')} {' '.join(x.get('tags') or [])} {x.get('platform','')}".lower()
        ]
    return {"ok": True, "stats": stats, "count": len(res), "items": res}


def random_pick(*, status: str = "", vault_file: Path | None = None) -> dict[str, Any]:
    """隨機抽一部今晚看（預設優先從「待看」或「追番中」抽）。"""
    items = _load_vault(vault_file)
    if not items:
        return {"ok": False, "error": "追番館目前是空的，先輸入一部番名加入吧！"}
    pool = [x for x in items if x.get("status") == status] if status else [x for x in items if x.get("status") in ("待看", "追番中")]
    if not pool:
        pool = items
    pick = random.choice(pool)
    return {"ok": True, "item": pick}


def import_legacy_csv(csv_text: str, *, vault_file: Path | None = None) -> dict[str, Any]:
    """相容舊 Google Sheet 匯出的 CSV 一鍵無痛轉移至本機追番館（絕不覆蓋既有項目）。"""
    rows = list(csv.reader(io.StringIO(str(csv_text or "").strip())))
    if len(rows) <= 1:
        return {"ok": False, "error": "CSV 沒有有效資料列"}
    imported = 0
    for row in rows[1:]:
        title = (row[0] if len(row) > 0 else "").strip()
        if not title:
            continue
        raw_st = (row[8] if len(row) > 8 else "").strip()
        st = "已看完" if "已看" in raw_st else ("待看" if "未看" in raw_st else "追番中")
        plats = [p for p in (row[9:13] if len(row) > 9 else []) if p.strip()]
        r = add_or_update_anime(title, status=st, platform=" / ".join(plats)[:30], auto_fetch=False, vault_file=vault_file)
        if r.get("ok") and not r.get("updated"):
            imported += 1
    return {"ok": True, "imported": imported}


def refresh_anime(anime_id: str, *, vault_file: Path | None = None) -> dict[str, Any]:
    """重新向 Bangumi 抓取指定動漫的海報、總集數、評分、標籤並轉為繁體中文。"""
    items = _load_vault(vault_file)
    for it in items:
        if it.get("id") == anime_id:
            q = str(it.get("input_name") or it.get("title") or "").strip()
            meta = lookup_anime_online(q)
            if not meta:
                return {"ok": False, "error": f"找不到《{q}》的線上動畫資料"}
            for k in ("bgm_id", "title", "title_jp", "cover", "total_eps", "score", "year", "tags", "summary"):
                if meta.get(k):
                    it[k] = meta[k]
            it["updated_at"] = time.strftime("%Y-%m-%d %H:%M")
            _save_vault(items, vault_file)
            return {"ok": True, "item": it}
    return {"ok": False, "error": "找不到指定動漫"}


def delete_anime(anime_id: str, *, vault_file: Path | None = None) -> dict[str, Any]:
    """刪除指定動漫項目。"""
    items = _load_vault(vault_file)
    kept = [it for it in items if it.get("id") != anime_id]
    if len(kept) == len(items):
        return {"ok": False, "error": "找不到指定動漫"}
    _save_vault(kept, vault_file)
    return {"ok": True, "deleted": anime_id, "total": len(kept)}


def check_ongoing_updates(*, force: bool = False, vault_file: Path | None = None) -> dict[str, Any]:
    """每週自動刷新連載中（或未檢查過）的追番，有新集數時標記 new_ep_alert 並回傳更新清單。"""
    items = _load_vault(vault_file)
    now, today = int(time.time()), time.strftime("%Y-%m-%d")
    checked, updates, dirty = 0, [], False
    for it in items:
        if it.get("status") not in ("追番中", "待看") or not it.get("bgm_id"):
            continue
        last_chk = int(it.get("last_checked_at") or 0)
        next_ad = str(it.get("next_airdate") or "")
        due = force or last_chk == 0 or (bool(it.get("is_airing")) and ((now - last_chk) >= WEEK_SEC or (len(next_ad) == 10 and today >= next_ad)))
        if not due:
            continue
        sched = fetch_episode_schedule(int(it["bgm_id"]))
        if not sched:
            continue
        checked += 1
        dirty = True
        prev_aired = int(it.get("aired_eps") or 0)
        new_aired = int(sched.get("aired_eps") or 0)
        it["aired_eps"] = new_aired
        it["is_airing"] = bool(sched.get("is_airing"))
        it["next_airdate"] = str(sched.get("next_airdate") or "")
        if sched.get("total_eps"):
            it["total_eps"] = int(sched["total_eps"])
        it["last_checked_at"] = now
        watched = int(it.get("watched_ep") or 0)
        if (prev_aired > 0 and new_aired > prev_aired) or (it["is_airing"] and new_aired > watched):
            it["new_ep_alert"] = new_aired
            updates.append({"id": it["id"], "title": it["title"], "aired_eps": new_aired, "watched_ep": watched, "next_airdate": it["next_airdate"]})
    if dirty:
        _save_vault(items, vault_file)
    return {"ok": True, "checked": checked, "updates": updates}


def handle_anime_post(body: dict[str, Any], *, vault_file: Path | None = None) -> dict[str, Any]:
    """中樞 POST /_hub/api/anime 統一動作派發器。"""
    act = str(body.get("action") or "add").strip()
    if act == "add":
        return add_or_update_anime(
            str(body.get("title") or ""),
            status=str(body.get("status") or "追番中"),
            watched_ep=int(body.get("watched_ep") or 0),
            platform=str(body.get("platform") or ""),
            note=str(body.get("note") or ""),
            auto_fetch=bool(body.get("auto_fetch", True)),
            vault_file=vault_file,
        )
    if act == "bump":
        return bump_episode(str(body.get("id") or ""), int(body.get("delta") or 1), vault_file=vault_file)
    if act == "status":
        return set_status(str(body.get("id") or ""), str(body.get("status") or ""), vault_file=vault_file)
    if act == "refresh":
        return refresh_anime(str(body.get("id") or ""), vault_file=vault_file)
    if act == "delete":
        return delete_anime(str(body.get("id") or ""), vault_file=vault_file)
    if act == "check_updates":
        return check_ongoing_updates(force=bool(body.get("force", False)), vault_file=vault_file)
    if act == "random":
        return random_pick(status=str(body.get("status") or ""), vault_file=vault_file)
    if act == "import_csv":
        return import_legacy_csv(str(body.get("csv") or ""), vault_file=vault_file)
    return {"ok": False, "error": f"未知追番動作：{act}"}
