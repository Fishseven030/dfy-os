"""大肥魚 L1 領域服務：遊戲讓路事件雷達與 Echo 本機螢幕時間統計。

架構不變量：
- 嚴格位於 Layer 1，僅相依 hub_contracts / hub_infra。
- 100% 本機離線，只記錄前景程式執行檔名（不讀視窗標題、不截圖），確保零隱私外洩。
- 遊戲讓路狀態一律依 hub_contracts.RadarState 契約鍵名（game_active）讀寫。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import datetime as _dt
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

import hub_contracts as C
import hub_infra as infra

RADAR_STATE: C.RadarState = {"game_active": "", "prev_mode": "", "last_event": ""}

GAME_EXES: tuple[str, ...] = (
    "r5apex.exe", "r5apex_dx12.exe", "dontstarve_steam.exe",
    "dontstarve_dedicated_server_nullrenderer.exe",
    "valorant-win64-shipping.exe", "genshinimpact.exe", "starrail.exe",
    "overwatch.exe", "cs2.exe", "league of legends.exe", "eldenring.exe",
    "cyberpunk2077.exe", "monsterhunterwilds.exe", "monsterhunterworld.exe", "tslgame.exe",
)

APP_LABELS: dict[str, str] = {
    "msedge.exe": "Edge 瀏覽器 / 啟動中心",
    "chrome.exe": "Chrome 瀏覽器",
    "discord.exe": "Discord",
    "code.exe": "VS Code",
    "antigravity.exe": "Antigravity 開發",
    "obs64.exe": "OBS 直播錄影",
    "r5apex.exe": "Apex Legends",
    "r5apex_dx12.exe": "Apex Legends",
    "dontstarve_steam.exe": "飢荒聯機版",
    "explorer.exe": "檔案總管 / 桌面",
    "pythonw.exe": "大肥魚桌面工具",
}

APP_CATEGORY: dict[str, str] = {
    "code.exe": "創作開發", "antigravity.exe": "創作開發", "obs64.exe": "創作開發",
    "capcut.exe": "創作開發", "adobe premiere pro.exe": "創作開發", "pythonw.exe": "創作開發",
    "krita.exe": "創作開發", "cubismeditor5.exe": "創作開發",
    "msedge.exe": "瀏覽查資料", "chrome.exe": "瀏覽查資料", "explorer.exe": "瀏覽查資料",
    "discord.exe": "社交聊天", "line.exe": "社交聊天",
    "r5apex.exe": "遊戲娛樂", "r5apex_dx12.exe": "遊戲娛樂", "dontstarve_steam.exe": "遊戲娛樂",
    "valorant-win64-shipping.exe": "遊戲娛樂", "genshinimpact.exe": "遊戲娛樂", "steam.exe": "遊戲娛樂",
}


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
    ]


class _POWER_THROTTLING_STATE(ctypes.Structure):
    _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG), ("StateMask", wintypes.ULONG)]


_PRIO_MAP = {"idle": 0x00000040, "below_normal": 0x00004000, "normal": 0x00000020}
_SCREEN_TIME_BUF: dict[str, int] = {}
_SCREEN_TIME_LAST_FLUSH = 0.0


def list_running_exe_names() -> set[str]:
    """純 Win32 Toolhelp32 快照列舉運行中執行檔名（0 子行程、0 閃框、耗時 <1ms）。"""
    names: set[str] = set()
    if os.name != "nt":
        return names
    k32 = ctypes.windll.kernel32
    snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snap in (0, -1, ctypes.c_void_p(-1).value):
        return names
    try:
        pe = _PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        if k32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                if pe.szExeFile:
                    names.add(str(pe.szExeFile).lower())
                if not k32.Process32NextW(snap, ctypes.byref(pe)):
                    break
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "radar.toolhelp32", exc)
    finally:
        k32.CloseHandle(snap)
    return names


def apply_process_eco_qos(pid: int | None = None, *, priority: str = "below_normal", eco: bool = False) -> bool:
    """為指定 PID 套用 Windows 優先權分級與 Windows 11 效率模式（EcoQoS），避免搶佔前景遊戲/工作資源。"""
    if os.name != "nt":
        return False
    k32 = ctypes.windll.kernel32
    hproc = k32.GetCurrentProcess() if pid is None else k32.OpenProcess(0x0200 | 0x0400, False, int(pid))
    if not hproc:
        return False
    ok = False
    try:
        pflag = _PRIO_MAP.get(priority, 0x00004000)
        ok = bool(k32.SetPriorityClass(hproc, pflag))
        # ProcessPowerThrottling = 4, Version = 1, PROCESS_POWER_THROTTLING_EXECUTION_SPEED = 0x1
        st = _POWER_THROTTLING_STATE(1, 0x1, 0x1 if eco else 0x0)
        k32.SetProcessInformation(hproc, 4, ctypes.byref(st), ctypes.sizeof(st))
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "radar.eco_qos", exc)
    finally:
        if pid is not None:
            k32.CloseHandle(hproc)
    return ok


def rebalance_dfy_priorities(*, game_mode: bool = False) -> dict[str, int]:
    """依分級策略重整所有大肥魚常駐行程優先權（互動層 BELOW_NORMAL；純守護層 IDLE+EcoQoS；遊戲中全降 IDLE+EcoQoS）。"""
    stats = {"interactive": 0, "background": 0}
    if os.name != "nt":
        return stats
    try:
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' OR Name='python.exe'\" | Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000), timeout=6,
        )
        raw = (r.stdout or "").strip()
        if not raw:
            return stats
        import json as _json
        rows = _json.loads(raw)
        if isinstance(rows, dict):
            rows = [rows]
        for row in rows:
            pid = int(row.get("ProcessId") or 0)
            cmd = str(row.get("CommandLine") or "")
            if pid <= 0 or ("大肥魚" not in cmd and "dafeiyu" not in cmd):
                continue
            is_bg = any(k in cmd for k in ("核心看守", "連線守護", "大肥魚桌寵", "watch_inbox", "tts_worker", "asr_worker"))
            if game_mode or is_bg:
                if apply_process_eco_qos(pid, priority="idle", eco=True):
                    stats["background"] += 1
            else:
                if apply_process_eco_qos(pid, priority="below_normal", eco=False):
                    stats["interactive"] += 1
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "radar.rebalance", exc)
    return stats


def idle_seconds() -> float:
    """回傳使用者距離上次鍵鼠操作的閒置秒數。"""
    try:
        lii = _LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            tick = ctypes.windll.kernel32.GetTickCount()
            return max(0.0, ((tick - lii.dwTime) & 0xFFFFFFFF) / 1000.0)
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "radar.idle_seconds", exc)
    return 0.0


def foreground_exe_name() -> str:
    """只取得前景視窗執行檔名（不讀標題，100% 隱私安全）。"""
    try:
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if not hwnd:
            return ""
        pid = ctypes.c_ulong(0)
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        hproc = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid.value)
        if not hproc:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            sz = ctypes.c_ulong(512)
            if ctypes.windll.kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(sz)):
                return Path(buf.value).name.lower()
        finally:
            ctypes.windll.kernel32.CloseHandle(hproc)
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "radar.foreground_exe", exc)
    return ""


def record_screen_time_tick(delta_sec: int = 10, *, force_flush: bool = False) -> None:
    """累積單次活躍螢幕時間（記憶體彙總、每 60 秒原子落盤一次，減少 83% 磁碟 I/O）。"""
    global _SCREEN_TIME_LAST_FLUSH
    if idle_seconds() <= 180.0:
        exe = foreground_exe_name()
        if exe:
            _SCREEN_TIME_BUF[exe] = _SCREEN_TIME_BUF.get(exe, 0) + int(delta_sec)
    now_m = time.monotonic()
    if not _SCREEN_TIME_BUF or (not force_flush and (now_m - _SCREEN_TIME_LAST_FLUSH) < 60.0):
        return
    pending = dict(_SCREEN_TIME_BUF)
    _SCREEN_TIME_BUF.clear()
    _SCREEN_TIME_LAST_FLUSH = now_m
    day = time.strftime("%Y-%m-%d")
    doc = infra.read_json_resilient(C.SCREEN_TIME_FILE, err_log=C.HUB_ERR_LOG)
    days = doc.get("days") if isinstance(doc.get("days"), dict) else {}
    today = days.get(day) if isinstance(days.get(day), dict) else {
        "total_sec": 0, "apps": {}, "first_seen": time.strftime("%H:%M")
    }
    apps = today.get("apps") if isinstance(today.get("apps"), dict) else {}
    added = 0
    for k_exe, sec in pending.items():
        apps[k_exe] = int(apps.get(k_exe) or 0) + sec
        added += sec
    today["apps"] = apps
    today["total_sec"] = int(today.get("total_sec") or 0) + added
    today["last_seen"] = time.strftime("%H:%M")
    days[day] = today
    for old_k in sorted(days.keys())[:-14]:
        days.pop(old_k, None)
    infra.write_json_atomic(C.SCREEN_TIME_FILE, {"days": days, "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")})


def screen_time_today() -> dict[str, Any]:
    """產出今日 Echo 專注收工卡資料（含 4 大分類、7 日趨勢與昨日對比）。"""
    today_dt = _dt.date.today()
    day = today_dt.isoformat()
    yest_day = (today_dt - _dt.timedelta(days=1)).isoformat()
    doc = infra.read_json_resilient(C.SCREEN_TIME_FILE, err_log=C.HUB_ERR_LOG)
    days = doc.get("days") if isinstance(doc.get("days"), dict) else {}
    today = days.get(day) if isinstance(days.get(day), dict) else {"total_sec": 0, "apps": {}, "first_seen": "", "last_seen": ""}
    yest = days.get(yest_day) if isinstance(days.get(yest_day), dict) else {"total_sec": 0}
    total = int(today.get("total_sec") or 0)
    yest_total = int(yest.get("total_sec") or 0)
    apps = today.get("apps") if isinstance(today.get("apps"), dict) else {}
    ranked = sorted(apps.items(), key=lambda kv: int(kv[1]), reverse=True)[:6]
    top_apps = [
        {
            "exe": k,
            "label": APP_LABELS.get(k, k.removesuffix(".exe")),
            "category": APP_CATEGORY.get(k, "其他"),
            "minutes": round(int(v) / 60.0, 1),
            "pct": round((int(v) / max(1, total)) * 100.0, 1),
        }
        for k, v in ranked
    ]
    cat_sec: dict[str, int] = {"創作開發": 0, "瀏覽查資料": 0, "社交聊天": 0, "遊戲娛樂": 0, "其他": 0}
    for k, v in apps.items():
        cat = APP_CATEGORY.get(k, "其他")
        cat_sec[cat] = cat_sec.get(cat, 0) + int(v)
    categories = [
        {"name": cn, "minutes": round(sec / 60.0, 1), "pct": round((sec / max(1, total)) * 100.0, 1)}
        for cn, sec in cat_sec.items() if sec > 0
    ]
    focus_pct = round((cat_sec["創作開發"] / max(1, total)) * 100.0, 1) if total > 0 else 0.0
    week_bars = []
    for off in range(6, -1, -1):
        d_str = (today_dt - _dt.timedelta(days=off)).isoformat()
        rec = days.get(d_str) if isinstance(days.get(d_str), dict) else {}
        week_bars.append({"date": d_str[5:], "minutes": round(int(rec.get("total_sec") or 0) / 60.0, 1), "is_today": off == 0})
    h = int(time.strftime("%H"))
    greeting = "早安專注卡" if h < 12 else ("午後專注卡" if h < 19 else "晚安收工卡")
    return {
        "ok": True,
        "date": day,
        "card_title": greeting,
        "total_minutes": round(total / 60.0, 1),
        "today_total_sec": total,
        "delta_vs_yesterday_min": round((total - yest_total) / 60.0, 1),
        "focus_pct": focus_pct,
        "first_seen": str(today.get("first_seen") or ""),
        "last_seen": str(today.get("last_seen") or ""),
        "categories": categories,
        "top_apps": top_apps,
        "week_bars": week_bars,
    }


def build_recent_activity_summary(days_window: int = 7) -> dict[str, Any]:
    """靜默活動觀察員（無需開桌寵、0 VRAM、純本機隱私安全）：
    統整近 7 天螢幕活躍分類、最常使用工具、Git 專案實績與最新剪片動態，寫入 recent-activity-summary.json 供DFY Assistant讀取。
    """
    today_dt = _dt.date.today()
    doc = infra.read_json_resilient(C.SCREEN_TIME_FILE, err_log=C.HUB_ERR_LOG)
    all_days = doc.get("days") if isinstance(doc.get("days"), dict) else {}
    total_sec = 0
    app_totals: dict[str, int] = {}
    cat_totals: dict[str, int] = {"創作開發": 0, "瀏覽查資料": 0, "社交聊天": 0, "遊戲娛樂": 0, "其他": 0}
    active_days = 0
    for off in range(days_window):
        d_str = (today_dt - _dt.timedelta(days=off)).isoformat()
        rec = all_days.get(d_str)
        if not isinstance(rec, dict):
            continue
        sec = int(rec.get("total_sec") or 0)
        if sec > 0:
            active_days += 1
            total_sec += sec
        for exe, s in (rec.get("apps") or {}).items():
            si = int(s or 0)
            app_totals[exe] = app_totals.get(exe, 0) + si
            cat = APP_CATEGORY.get(exe, "其他")
            cat_totals[cat] = cat_totals.get(cat, 0) + si

    top_apps = [
        {"label": APP_LABELS.get(k, k.removesuffix(".exe")), "minutes": round(v / 60.0, 1)}
        for k, v in sorted(app_totals.items(), key=lambda kv: kv[1], reverse=True)[:5]
    ]
    categories = [
        {"name": cn, "minutes": round(sec / 60.0, 1), "pct": round(sec / max(1, total_sec) * 100.0, 1)}
        for cn, sec in cat_totals.items() if sec > 0
    ]
    focus_pct = round(cat_totals["創作開發"] / max(1, total_sec) * 100.0, 1) if total_sec > 0 else 0.0

    # 讀取近 7 天本機 Git 實績（讓DFY Assistant知道你實際完成了什麼，不偷讀程式碼內容）
    recent_commits: list[str] = []
    for repo in (C.HOME, *C.EXTRA_REPOS):
        if not (repo / ".git").exists():
            continue
        try:
            r = subprocess.run(
                ["git", "-C", str(repo), "log", f"--since={days_window} days ago", "-n8", "--format=%ad %s", "--date=format:%m/%d"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=4,
            )
            for ln in (r.stdout or "").splitlines():
                if ln.strip():
                    recent_commits.append(f"[{repo.name}] {ln.strip()[:80]}")
        except Exception as exc:
            infra.log_hub_error(C.HUB_ERR_LOG, "observer.git", exc)

    latest_video = ""
    if C.VIDEO_OUT_DIR.is_dir():
        dirs = sorted((d for d in C.VIDEO_OUT_DIR.iterdir() if d.is_dir()), key=lambda p: p.stat().st_mtime, reverse=True)
        if dirs:
            latest_video = dirs[0].name

    summary = {
        "ok": True,
        "window_days": days_window,
        "active_days": active_days,
        "total_hours": round(total_sec / 3600.0, 1),
        "focus_pct": focus_pct,
        "categories": categories,
        "top_apps": top_apps,
        "recent_commits": recent_commits[:8],
        "latest_video_project": latest_video,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    infra.write_json_atomic(C.OBSERVER_SUMMARY_FILE, summary)
    return summary


_LAST_EVOLVE_FILE = C.DATA_DIR / "last-evolve-day.txt"


def should_run_nightly_evolution(
    now_hm: str, last_day: str, today: str, *, game_active: bool = False, uptime_sec: float = 180.0
) -> bool:
    """純函式判斷是否應執行每日自主進化（支援半夜關機後首次開機 2 分鐘靜默補跑，遊戲中絕不觸發，每日最多 1 次）。"""
    if game_active or last_day == today or uptime_sec < 120.0:
        return False
    return bool(now_hm)


def _read_last_evolve_day() -> str:
    try:
        return _LAST_EVOLVE_FILE.read_text(encoding="utf-8").strip() if _LAST_EVOLVE_FILE.is_file() else ""
    except OSError as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "radar.read_evolve_day", exc)
        return ""


def _write_last_evolve_day(day: str) -> None:
    try:
        _LAST_EVOLVE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _LAST_EVOLVE_FILE.write_text(day, encoding="utf-8")
    except OSError as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "radar.write_evolve_day", exc)


def is_game_full_shutdown_enabled(vdoc: dict[str, Any] | None = None) -> bool:
    """檢查是否啟用「遊戲零殘留全退場模式」（優先讀 vram-mode.json，其次讀開源 config/modules.json，預設 True）。"""
    if isinstance(vdoc, dict) and "game_full_shutdown" in vdoc:
        return bool(vdoc.get("game_full_shutdown"))
    mfile = C.HOME / "config" / "modules.json"
    if mfile.is_file():
        mdoc = infra.read_json_resilient(mfile, err_log=C.HUB_ERR_LOG)
        if "game_full_shutdown" in mdoc:
            return bool(mdoc.get("game_full_shutdown"))
    return True


def shutdown_entire_dfy_suite(
    game_exe: str,
    *,
    flight: infra.FlightRecorder | None = None,
    stop_event: Any = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """偵測遊戲時優雅存檔並徹底關閉整套大肥魚（0 背景行程殘留，僅能手動重開）。"""
    msg = f"偵測到 {game_exe}，執行零殘留全退場（所有背景服務安全關閉，請於遊戲結束後手動開啟）"
    RADAR_STATE["game_active"] = game_exe
    RADAR_STATE["last_event"] = msg
    if flight:
        flight.record("game_full_shutdown", msg, game_exe)
        flight.checkpoint_close()
    if not dry_run and os.name == "nt":
        my_pid = os.getpid()
        ps = (
            f"$me={my_pid}; Get-CimInstance Win32_Process | Where-Object {{ "
            f"$_.ProcessId -ne $me -and ($_.CommandLine -like '*skydive_overlay*' -or $_.CommandLine -like '*glance_hud*' "
            f"-or $_.CommandLine -like '*dafeiyu*serve*' -or $_.CommandLine -like '*核心看守*' -or $_.CommandLine -like '*連線守護*' "
            f"-or $_.CommandLine -like '*大肥魚桌寵*' -or $_.CommandLine -like '*watch_inbox*' -or $_.CommandLine -like '*tts_worker*' "
            f"-or $_.CommandLine -like '*hub_edge_profile*') "
            f"}} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"
        )
        try:
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000), timeout=6)
        except Exception as exc:
            infra.log_hub_error(C.HUB_ERR_LOG, "radar.full_shutdown", exc)
    if stop_event is not None:
        stop_event.set()
    return {"ok": True, "action": "game_full_shutdown", "game": game_exe, "dry_run": dry_run}


def run_radar_loop(
    *,
    set_vram_mode: Callable[[str], dict[str, Any]],
    event_bus: infra.EventBus | None = None,
    flight: infra.FlightRecorder | None = None,
    on_game_ended: Callable[[str], None] | None = None,
    stop_event: Any = None,
) -> None:
    """每 10 秒背景巡檢：零子行程 Toolhelp32 遊戲偵測、60 秒批次落盤螢幕時間、動態優先權分級與 EcoQoS。"""
    started_m = time.monotonic()
    last_obs_ts = 0.0
    last_qos_ts = -999.0
    last_evolve_day = _read_last_evolve_day()
    apply_process_eco_qos(None, priority="below_normal", eco=False)
    while not (stop_event is not None and stop_event.is_set()):
        try:
            record_screen_time_tick(10)
            now_m = time.monotonic()
            if now_m - last_obs_ts >= 600.0:
                build_recent_activity_summary(7)
                last_obs_ts = now_m
            if now_m - last_qos_ts >= 300.0:
                rebalance_dfy_priorities(game_mode=bool(RADAR_STATE["game_active"]))
                last_qos_ts = now_m
            today_d = time.strftime("%Y-%m-%d")
            if should_run_nightly_evolution(
                time.strftime("%H:%M"), last_evolve_day, today_d,
                game_active=bool(RADAR_STATE["game_active"]), uptime_sec=(now_m - started_m),
            ):
                last_evolve_day = today_d
                _write_last_evolve_day(today_d)
                try:
                    import auto_evolve as _ae
                    res_ev = _ae.run_evolution_cycle(dry_run=False)
                    if flight:
                        flight.record("nightly_evolve", f"自主進化完成 (ok={res_ev.get('ok')})", str(res_ev.get("report_path") or ""))
                except Exception as exc_ev:
                    infra.log_hub_error(C.HUB_ERR_LOG, "radar.nightly_evolve", exc_ev)
            vdoc = infra.read_json_resilient(C.VRAM_MODE_FILE, err_log=C.HUB_ERR_LOG)
            if vdoc.get("auto_game_yield", True):
                running = list_running_exe_names()
                hit = next((g for g in GAME_EXES if g in running), "")
                cur_mode = str(vdoc.get("mode") or "voice_first")
                if hit and not RADAR_STATE["game_active"]:
                    if is_game_full_shutdown_enabled(vdoc):
                        time.sleep(5)
                        if hit in list_running_exe_names():
                            shutdown_entire_dfy_suite(hit, flight=flight, stop_event=stop_event)
                            return
                        continue
                    RADAR_STATE["game_active"] = hit
                    rebalance_dfy_priorities(game_mode=True)
                    try:
                        import hub_weapons as _hw
                        _hw.save_context_capsule(f"遊戲前現場_{hit}", f"偵測到 {hit} 啟動前自動封存的工作現場")
                    except Exception as exc_cap:
                        infra.log_hub_error(C.HUB_ERR_LOG, "radar.pre_game_capsule", exc_cap)
                    if cur_mode != "game_yield":
                        RADAR_STATE["prev_mode"] = cur_mode
                        set_vram_mode("game_yield")
                        msg = f"偵測到 {hit}，已自動切換遊戲讓路模式（背景降為效率模式）"
                        RADAR_STATE["last_event"] = msg
                        if flight:
                            flight.record("game_yield", msg, hit)
                        if event_bus:
                            event_bus.publish("game_yield", {"active": True, "game": hit, "msg": msg})
                elif not hit and RADAR_STATE["game_active"]:
                    old_g = RADAR_STATE["game_active"]
                    RADAR_STATE["game_active"] = ""
                    rebalance_dfy_priorities(game_mode=False)
                    restore = RADAR_STATE.get("prev_mode") or "voice_first"
                    RADAR_STATE["prev_mode"] = ""
                    if cur_mode == "game_yield":
                        set_vram_mode(restore)
                        msg = f"{old_g} 已關閉，已自動恢復 {restore}"
                        RADAR_STATE["last_event"] = msg
                        if flight:
                            flight.record("game_restore", msg, restore)
                        if event_bus:
                            event_bus.publish("game_yield", {"active": False, "game": old_g, "msg": msg})
                    if on_game_ended is not None:
                        try:
                            on_game_ended(old_g)
                        except Exception as exc_cb:
                            infra.log_hub_error(C.HUB_ERR_LOG, "radar.on_game_ended", exc_cb)
        except Exception as exc:
            infra.log_hub_error(C.HUB_ERR_LOG, "event_radar", exc)
        time.sleep(10)
