"""大肥魚 L1 情境自動化巨集引擎（DFY Flow Macros）。

架構不變量：
- 嚴格位於 Layer 1（行數 <= 300 行），僅相依標準庫與 hub_contracts / hub_infra /
  hub_radar / hub_weapons / hub_chronicle / backup_snapshot / auto_evolve；
  嚴禁 import 大肥魚啟動管理中心。
- 零靜默吞錯：所有例外一律呼叫 infra.log_hub_error(C.HUB_ERR_LOG, ...) 紀錄。
- 絕不花錢、絕不刪檔、絕不改動 local-brain.json（僅唯讀核查）。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Callable

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import auto_evolve
import backup_snapshot
import hub_chronicle
import hub_contracts as C
import hub_infra as infra
import hub_radar
import hub_weapons

_MACROS_META: tuple[dict[str, Any], ...] = (
    {
        "id": "morning_boot", "title": "晨間一鍵開工", "icon": "☀️",
        "desc": "讀取最新晨間進化戰報、還原最新時光膠囊並回報系統健康與 7 天活躍摘要。",
        "steps": ["讀取最新晨間進化戰報摘要", "還原最新時光膠囊工作現場", "回報系統健康與近 7 天活躍摘要"],
    },
    {
        "id": "pre_game_shield", "title": "遊戲一鍵護盾", "icon": "🎮",
        "desc": "封存遊戲前工作現場時光膠囊，並將所有大肥魚背景進程降為 Idle + EcoQoS。",
        "steps": ["封存「遊戲前工作現場」時光膠囊", "將背景進程重整為 Idle + EcoQoS 護盾模式"],
    },
    {
        "id": "interview_prep", "title": "面試一鍵備戰", "icon": "🎯",
        "desc": "產出最新本週戰果週報、同步離線履歷站並確認靜態發佈站就緒狀態。",
        "steps": ["產出最新近 7 天本週戰果週報", "同步離線履歷站（export_standalone_html）", "確認靜態發佈站狀態"],
    },
    {
        "id": "deep_cleanup_audit", "title": "系統深度唯讀健檢", "icon": "🛡️",
        "desc": "唯讀掃描重複大檔與舊安裝包、建立 SHA-256 備份快照並回報日誌與可釋放空間。",
        "steps": ["唯讀掃描下載夾重複大檔與舊安裝包（絕不刪檔）", "建立 SHA-256 校驗備份快照", "回報 hub_errors.log 大小與可釋放空間"],
    },
)


def list_macros() -> dict[str, Any]:
    """回傳內建 4 套情境自動化巨集清單。"""
    return {"ok": True, "count": len(_MACROS_META), "macros": [dict(m, steps=list(m["steps"])) for m in _MACROS_META]}


def _stat_err_log() -> tuple[int, float]:
    """唯讀取得 hub_errors.log 位元組數與 KB。"""
    if not C.HUB_ERR_LOG.is_file():
        return 0, 0.0
    try:
        sz = C.HUB_ERR_LOG.stat().st_size
        return sz, round(sz / 1024.0, 2)
    except OSError as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "macros.err_log_stat", exc)
        return 0, 0.0


def _read_local_brain_safe() -> tuple[bool, bool]:
    """唯讀核查 local-brain.json 是否維持 enabled=false 安全紅線。"""
    doc = infra.read_json_resilient(C.LOCAL_BRAIN_FILE, err_log=C.HUB_ERR_LOG)
    enabled = bool(doc.get("enabled", False))
    return enabled, (enabled is False)


def _exec_step(
    macro_id: str,
    step_id: str,
    name: str,
    fn: Callable[[], tuple[bool, str, dict[str, Any]]],
) -> dict[str, Any]:
    """執行單一巨集步驟並記錄耗時（ms）與結構化結果，例外統一寫入 hub_errors.log。"""
    t0 = time.perf_counter()
    try:
        ok, summary, data = fn()
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        err = "" if ok else str(data.get("error") or summary)
        return {"id": step_id, "name": name, "ok": bool(ok), "elapsed_ms": elapsed_ms, "summary": summary, "data": data, "error": err}
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        infra.log_hub_error(C.HUB_ERR_LOG, f"macros.{macro_id}.{step_id}", exc)
        err_msg = f"{type(exc).__name__}: {exc}"
        return {"id": step_id, "name": name, "ok": False, "elapsed_ms": elapsed_ms, "summary": f"步驟失敗：{err_msg}", "data": {}, "error": err_msg}


def _morning_read_report() -> tuple[bool, str, dict[str, Any]]:
    rp = auto_evolve.MORNING_REPORT_FILE
    if not rp.is_file():
        return True, "尚未產出晨間進化戰報（可執行夜間進化生成）", {"exists": False, "path": str(rp)}
    lines = [ln.strip() for ln in rp.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    status_line = next((ln for ln in lines if "執行狀態" in ln), "")
    finish_line = next((ln for ln in lines if "完成時間" in ln), "")
    mtime = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(rp.stat().st_mtime))
    return True, f"已讀取晨間戰報（更新於 {mtime}）", {
        "exists": True, "path": str(rp), "updated_at": mtime,
        "status_line": status_line, "finish_line": finish_line, "excerpt": "\n".join(lines[:8]),
    }


def _morning_restore_capsule() -> tuple[bool, str, dict[str, Any]]:
    res = hub_weapons.restore_context_capsule()
    if not res.get("ok"):
        return True, "尚無封存的時光膠囊（略過還原）", {"restored": False, "note": res.get("error", "")}
    cap = res.get("capsule") if isinstance(res.get("capsule"), dict) else {}
    return True, f"已還原時光膠囊《{cap.get('name', '未命名')}》（{cap.get('saved_at', '')}）", {
        "restored": True, "capsule_id": cap.get("id", ""), "name": cap.get("name", ""),
        "saved_at": cap.get("saved_at", ""), "brief": res.get("brief", ""),
    }


def _morning_health_and_activity() -> tuple[bool, str, dict[str, Any]]:
    act = hub_radar.build_recent_activity_summary(7)
    tel = infra.TelemetrySampler(err_log=C.HUB_ERR_LOG, disk_anchor=str(C.HOME.anchor or "E:\\")).sample()
    err_bytes, err_kb = _stat_err_log()
    brain_en, brain_safe = _read_local_brain_safe()
    summary = (
        f"近 7 天活躍 {act.get('active_days', 0)} 天／{act.get('total_hours', 0.0)} 小時"
        f"（專注 {act.get('focus_pct', 0.0)}%）；RAM {tel.get('ram_pct', 0)}%、磁碟剩餘 {tel.get('disk_free_gb', 0.0)} GB"
    )
    return bool(act.get("ok", True)) and brain_safe, summary, {
        "activity": {
            "active_days": act.get("active_days", 0), "total_hours": act.get("total_hours", 0.0),
            "focus_pct": act.get("focus_pct", 0.0), "commits_count": len(act.get("recent_commits") or []),
            "latest_video_project": act.get("latest_video_project", ""),
        },
        "telemetry": tel, "hub_errors_bytes": err_bytes, "hub_errors_kb": err_kb,
        "local_brain_enabled": brain_en, "local_brain_safe": brain_safe,
    }


def _run_morning_boot() -> list[dict[str, Any]]:
    return [
        _exec_step("morning_boot", "read_morning_report", "讀取最新晨間進化戰報摘要", _morning_read_report),
        _exec_step("morning_boot", "restore_capsule", "還原最新時光膠囊工作現場", _morning_restore_capsule),
        _exec_step("morning_boot", "health_and_activity", "回報系統健康與近 7 天活躍摘要", _morning_health_and_activity),
    ]


def _run_pre_game_shield() -> list[dict[str, Any]]:
    def _save_cap() -> tuple[bool, str, dict[str, Any]]:
        res = hub_weapons.save_context_capsule("遊戲前工作現場", "透過遊戲一鍵護盾巨集自動封存")
        cap = res.get("capsule") if isinstance(res.get("capsule"), dict) else {}
        ok = bool(res.get("ok"))
        msg = f"已封存《{cap.get('name', '遊戲前工作現場')}》（ID: {cap.get('id', '')}）" if ok else "封存時光膠囊失敗"
        return ok, msg, {"capsule_id": cap.get("id", ""), "path": res.get("path", ""), "total": res.get("total", 0)}

    def _rebalance() -> tuple[bool, str, dict[str, Any]]:
        stats = hub_radar.rebalance_dfy_priorities(game_mode=True)
        return True, f"已將 {int(stats.get('background', 0))} 個背景行程切換為 Idle + EcoQoS 護盾模式", {"priorities": stats}

    return [
        _exec_step("pre_game_shield", "save_pre_game_capsule", "封存「遊戲前工作現場」時光膠囊", _save_cap),
        _exec_step("pre_game_shield", "rebalance_game_mode", "切換背景進程至 Idle + EcoQoS", _rebalance),
    ]


def _run_interview_prep() -> list[dict[str, Any]]:
    def _war_report() -> tuple[bool, str, dict[str, Any]]:
        res = hub_weapons.build_weekly_war_report(7)
        msg = f"已產出本週戰果週報（{res.get('commits_count', 0)} 筆 Commit、知識庫 {res.get('kb_count', 0)} 筆）"
        return bool(res.get("ok")), msg, {
            "path": res.get("path", ""), "commits_count": res.get("commits_count", 0),
            "kb_count": res.get("kb_count", 0), "capsules_count": res.get("capsules_count", 0),
        }

    def _sync_chronicle() -> tuple[bool, str, dict[str, Any]]:
        res = hub_chronicle.export_standalone_html()
        ok = bool(res.get("ok"))
        msg = f"已同步離線履歷站（{res.get('commits_count', 0)} 筆 Commit）" if ok else f"離線履歷站同步失敗：{res.get('error', '')}"
        return ok, msg, res

    def _check_publish() -> tuple[bool, str, dict[str, Any]]:
        idx_p, noj_p = auto_evolve.PUBLISH_INDEX_FILE, auto_evolve.PUBLISH_NOJEKYLL_FILE
        idx_ok, noj_ok = idx_p.is_file(), noj_p.is_file()
        size_kb = round(idx_p.stat().st_size / 1024.0, 1) if idx_ok else 0.0
        mtime = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(idx_p.stat().st_mtime)) if idx_ok else ""
        ready = idx_ok and noj_ok
        msg = f"靜態發佈站{'已就緒' if ready else '未就緒'}（index.html {size_kb} KB，.nojekyll {'存在' if noj_ok else '缺失'}）"
        return ready, msg, {
            "ready": ready, "publish_index": str(idx_p), "index_exists": idx_ok,
            "size_kb": size_kb, "updated_at": mtime, "nojekyll_exists": noj_ok,
        }

    return [
        _exec_step("interview_prep", "weekly_war_report", "產出最新近 7 天本週戰果週報", _war_report),
        _exec_step("interview_prep", "sync_standalone_resume", "同步離線履歷站", _sync_chronicle),
        _exec_step("interview_prep", "check_publish_site", "確認靜態發佈站狀態", _check_publish),
    ]


def _run_deep_cleanup_audit() -> list[dict[str, Any]]:
    scan_holder: dict[str, Any] = {}

    def _scan() -> tuple[bool, str, dict[str, Any]]:
        res = hub_weapons.scan_disk_cleanup()
        scan_holder.update(res)
        ok = bool(res.get("ok"))
        msg = (
            f"唯讀掃描 {res.get('scanned_files', 0)} 檔：重複大檔 {res.get('duplicate_reclaim_mb', 0.0)} MB、"
            f"舊安裝包 {res.get('stale_reclaim_mb', 0.0)} MB（共可釋放 {res.get('total_reclaim_mb', 0.0)} MB）"
            if ok else f"掃描失敗：{res.get('error', '')}"
        )
        return ok, msg, {
            "folder": res.get("folder", ""), "scanned_files": res.get("scanned_files", 0),
            "duplicate_groups_count": len(res.get("duplicate_groups") or []),
            "duplicate_reclaim_mb": res.get("duplicate_reclaim_mb", 0.0),
            "stale_installers_count": len(res.get("stale_installers") or []),
            "stale_reclaim_mb": res.get("stale_reclaim_mb", 0.0),
            "total_reclaim_mb": res.get("total_reclaim_mb", 0.0),
        }

    def _snapshot() -> tuple[bool, str, dict[str, Any]]:
        res = backup_snapshot.create_snapshot()
        ok = bool(res.get("ok"))
        msg = f"已建立 SHA-256 快照 {res.get('archive', '')}（{res.get('size_kb', 0.0)} KB）" if ok else "快照建立失敗"
        return ok, msg, {
            "archive": res.get("archive", ""), "files_count": res.get("files_count", 0),
            "size_kb": res.get("size_kb", 0.0), "sha256_short": str(res.get("sha256") or "")[:16],
        }

    def _audit_summary() -> tuple[bool, str, dict[str, Any]]:
        err_bytes, err_kb = _stat_err_log()
        brain_en, brain_safe = _read_local_brain_safe()
        reclaim_mb = float(scan_holder.get("total_reclaim_mb", 0.0))
        msg = f"hub_errors.log {err_kb} KB｜可釋放空間 {reclaim_mb} MB｜local-brain={'安全(false)' if brain_safe else '異常(true)'}"
        return brain_safe, msg, {
            "hub_errors_bytes": err_bytes, "hub_errors_kb": err_kb, "total_reclaim_mb": reclaim_mb,
            "local_brain_enabled": brain_en, "local_brain_safe": brain_safe,
        }

    return [
        _exec_step("deep_cleanup_audit", "scan_disk_cleanup", "唯讀掃描重複大檔與舊安裝包", _scan),
        _exec_step("deep_cleanup_audit", "create_backup_snapshot", "建立 SHA-256 備份快照", _snapshot),
        _exec_step("deep_cleanup_audit", "report_audit_metrics", "回報錯誤日誌大小與可釋放空間", _audit_summary),
    ]


_RUNNERS: dict[str, Callable[[], list[dict[str, Any]]]] = {
    "morning_boot": _run_morning_boot,
    "pre_game_shield": _run_pre_game_shield,
    "interview_prep": _run_interview_prep,
    "deep_cleanup_audit": _run_deep_cleanup_audit,
}


def detect_hardware_tier() -> dict[str, Any]:
    """自動偵測目前電腦硬體檔位（low / mid / high），供低配文書機自動降級保護與可攜診斷。"""
    tel = infra.TelemetrySampler(err_log=C.HUB_ERR_LOG, disk_anchor=str(C.HOME.anchor or str(C.HOME))).sample()
    vram_gb = float(tel.get("vram_total_gb") or 0.0)
    total_ram_gb = 0.0
    try:
        import ctypes as _ct
        class _MEM( _ct.Structure):
            _fields_ = [("dwLength", _ct.c_uint32), ("dwMemoryLoad", _ct.c_uint32),
                        ("ullTotalPhys", _ct.c_uint64), ("ullAvailPhys", _ct.c_uint64),
                        ("ullTotalPageFile", _ct.c_uint64), ("ullAvailPageFile", _ct.c_uint64),
                        ("ullTotalVirtual", _ct.c_uint64), ("ullAvailVirtual", _ct.c_uint64),
                        ("ullAvailExtendedVirtual", _ct.c_uint64)]
        m = _MEM(); m.dwLength = _ct.sizeof(_MEM)
        if _ct.windll.kernel32.GlobalMemoryStatusEx(_ct.byref(m)):
            total_ram_gb = round(m.ullTotalPhys / (1024 ** 3), 1)
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "macros.hw_tier", exc)
    if total_ram_gb <= 12.0 or vram_gb < 3.5:
        tier, advice = "low", "文書低配檔位：自動走 0 顯存雲端大腦＋預錄語音降級＋CPU ultrafast 輕量編碼"
    elif total_ram_gb < 24.0 or vram_gb < 7.0:
        tier, advice = "mid", "中階均衡檔位：啟用 NVENC 硬體剪片＋Whisper 語音＋預錄／快取語音"
    else:
        tier, advice = "high", "滿血工作站檔位：全功能運作（含 GPU 語音合成、遊戲讓路 EcoQoS）"
    return {"ok": True, "tier": tier, "ram_total_gb": total_ram_gb, "vram_total_gb": vram_gb, "advice": advice}


def run_macro(macro_id: str) -> dict[str, Any]:
    """依序執行指定情境巨集，記錄每步耗時與結果並回傳結構化報告。"""
    mid = str(macro_id or "").strip()
    meta = next((m for m in _MACROS_META if m["id"] == mid), None)
    runner = _RUNNERS.get(mid)
    if meta is None or runner is None:
        return {
            "ok": False, "macro_id": mid, "title": "", "total_ms": 0.0,
            "summary": f"找不到情境巨集：{mid}", "error": f"unknown macro_id: {mid}", "steps": [],
        }

    t_all = time.perf_counter()
    steps = runner()
    total_ms = round((time.perf_counter() - t_all) * 1000.0, 1)
    all_ok = all(bool(s.get("ok")) for s in steps)
    passed = sum(1 for s in steps if s.get("ok"))
    status_txt = "完成" if all_ok else "部分異常"
    summary = f"{meta['icon']} {meta['title']} {status_txt}（{passed}/{len(steps)} 步驟通過，耗時 {total_ms} ms）"
    return {"ok": all_ok, "macro_id": mid, "title": meta["title"], "total_ms": total_ms, "summary": summary, "steps": steps}


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] != "--list":
        print(json.dumps(run_macro(sys.argv[1]), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(list_macros(), ensure_ascii=False, indent=2))
