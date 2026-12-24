"""大肥魚 L1 領域服務：核心狀態、服務啟停、VRAM 調度、單實例視窗喚回與本機快取。

架構不變量：
- 嚴格位於 Layer 1，僅相依 hub_contracts / hub_infra / dfy_paths。
- 絕不自動啟動本機重型大模型（Qwen4 / MiniCPM-V），僅在使用者明確請求時切換。
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

import dfy_paths as P
import hub_contracts as C
import hub_infra as infra

_SVC_HEALTH_CACHE: dict[str, Any] = {"at": 0.0, "data": None}
_SVC_HEALTH_LOCK = threading.Lock()
_SVC_HEALTH_REFRESHING = False


def core_status() -> dict[str, Any]:
    """探測 18765 核心 /readyz 健康狀態（純本機 loopback，不經系統代理）。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://{C.CORE_HOST}:{C.CORE_PORT}/readyz", timeout=1.0) as r:
            body = json.loads(r.read(4096).decode("utf-8"))
            return {
                "ready": bool(body.get("ready")),
                "version": str(body.get("version") or body.get("product") or "核心"),
            }
    except Exception:
        return {"ready": False, "version": "未啟動"}


def _refresh_services_health_sync() -> dict[str, Any]:
    global _SVC_HEALTH_REFRESHING
    targets = [
        ("core", "大肥魚核心", "dafeiyu serve"),
        ("watchdog", "核心看守", "核心看守.pyw"),
        ("keeper", "手機守護", "連線守護.pyw"),
        ("pet", "電腦桌寵", "大肥魚桌寵.pyw"),
        ("skydive", "浮影指揮條 (Glance)", "skydive_overlay.pyw"),
        ("tts", "GPU 語音 TTS", "tts_worker.py"),
    ]
    found: dict[str, dict[str, Any]] = {k: {"id": k, "name": lbl, "alive": False, "ram_mb": 0.0} for k, lbl, _ in targets}
    try:
        ps_cmd = (
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
            "Get-CimInstance Win32_Process -Filter \"Name LIKE 'python%'\" "
            "| Select-Object WorkingSetSize,CommandLine | ConvertTo-Json -Compress"
        )
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "IDLE_PRIORITY_CLASS", 0x40)
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=flags, timeout=4,
        )
        raw = (r.stdout or "").strip()
        if raw:
            rows = json.loads(raw)
            if isinstance(rows, dict):
                rows = [rows]
            for row in rows:
                cmd = str(row.get("CommandLine") or "")
                ram = float(row.get("WorkingSetSize") or 0) / (1024 * 1024)
                for k, _lbl, pat in targets:
                    if pat in cmd:
                        found[k]["alive"] = True
                        found[k]["ram_mb"] = round(found[k]["ram_mb"] + ram, 1)
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "services.health_snapshot", exc)
    data = {"ok": True, "items": [found[k] for k, _, _ in targets], "updated_at": time.strftime("%H:%M:%S")}
    with _SVC_HEALTH_LOCK:
        _SVC_HEALTH_CACHE["at"] = time.monotonic()
        _SVC_HEALTH_CACHE["data"] = data
        _SVC_HEALTH_REFRESHING = False
    return data


def services_health_snapshot() -> dict[str, Any]:
    """一次掃描大肥魚全家桶 6 項常駐服務存活與記憶體佔用（Stale-While-Revalidate 零阻塞快取）。"""
    global _SVC_HEALTH_REFRESHING
    now = time.monotonic()
    with _SVC_HEALTH_LOCK:
        cached = _SVC_HEALTH_CACHE["data"]
        age = now - _SVC_HEALTH_CACHE["at"]
        if cached is not None:
            if age >= 8.0 and not _SVC_HEALTH_REFRESHING:
                _SVC_HEALTH_REFRESHING = True
                threading.Thread(target=_refresh_services_health_sync, daemon=True, name="dfy-svc-health").start()
            return cached
        if not _SVC_HEALTH_REFRESHING:
            _SVC_HEALTH_REFRESHING = True
            threading.Thread(target=_refresh_services_health_sync, daemon=True, name="dfy-svc-health").start()
    return _refresh_services_health_sync()


def vram_local_status() -> dict[str, Any]:
    """讀取 vram-mode.json 與本機可用實體 RAM。"""
    cfg = infra.read_json_resilient(C.VRAM_MODE_FILE, err_log=C.HUB_ERR_LOG)
    free_gb = None
    if os.name == "nt":
        try:
            class _MS(ctypes.Structure):
                _fields_ = [(n, ctypes.c_ulong if i < 2 else ctypes.c_ulonglong) for i, n in enumerate(
                    ("dwLength", "dwMemoryLoad", "ullTotalPhys", "ullAvailPhys", "ullTotalPageFile",
                     "ullAvailPageFile", "ullTotalVirtual", "ullAvailVirtual", "ullAvailExtendedVirtual"))]
            st = _MS()
            st.dwLength = ctypes.sizeof(_MS)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                free_gb = round(st.ullAvailPhys / (1024 ** 3), 2)
        except Exception as exc:
            infra.log_hub_error(C.HUB_ERR_LOG, "vram.ram_probe", exc)
    return {
        "mode": cfg.get("mode", "voice_first"),
        "auto_game_yield": cfg.get("auto_game_yield", True),
        "free_ram_gb": free_gb,
        "min_free_ram_gb_a3b": cfg.get("min_free_ram_gb_a3b", 14.0),
    }


def vram_set_local_mode(mode: str) -> dict[str, Any]:
    """原子更新顯卡調度模式。"""
    if mode not in C.ALLOWED_VRAM_MODES:
        return {"ok": False, "msg": "不支援的顯卡模式"}
    cfg = infra.read_json_resilient(C.VRAM_MODE_FILE, err_log=C.HUB_ERR_LOG)
    cfg["mode"] = mode
    cfg.setdefault("auto_game_yield", True)
    cfg.setdefault("min_free_ram_gb_a3b", 14.0)
    infra.write_json_atomic(C.VRAM_MODE_FILE, cfg)
    return {"ok": True, "mode": mode, "msg": f"已切換顯卡模式：{mode}"}


def run_briefing_now() -> dict[str, Any]:
    """手動執行一次早安簡報腳本並讀取結果。"""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.run([str(P.PY_PET), "-B", str(C.BRIEFING_SCRIPT)], cwd=str(C.BRIEFING_DIR), timeout=20, creationflags=flags)
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "briefing.run", exc)
    doc = infra.read_json_resilient(C.BRIEFING_JSON, err_log=C.HUB_ERR_LOG)
    return doc if doc else {"ok": False, "markdown": "尚未產生簡報或網路無法連線。"}


def run_service_action(action: str, *, flight: infra.FlightRecorder | None = None) -> dict[str, Any]:
    """執行啟動中心的服務控制與資料夾開啟指令。"""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if flight:
        flight.record("service_action", f"執行服務動作：{action}")
    if action == "start_all":
        ps = C.HOME / "設定" / "啟動全部.ps1"
        subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps)], creationflags=flags)
        return {"ok": True, "msg": "已觸發一鍵全部啟動"}
    if action in ("start_core", "restart_core"):
        cmd = C.HOME / "核心" / "current" / "windows" / "啟動-隱藏.cmd"
        subprocess.Popen(["cmd", "/c", str(cmd)], cwd=str(cmd.parent), creationflags=flags)
        return {"ok": True, "msg": "已啟動大肥魚核心"}
    if action == "stop_core":
        ps = C.HOME / "核心" / "current" / "windows" / "安全停止.ps1"
        subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps)], creationflags=flags)
        return {"ok": True, "msg": "已送出核心安全停止"}
    if action == "start_pet":
        ps = C.HOME / "設定" / "啟動全部.ps1"
        subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps), "-Only", "pet"], creationflags=flags)
        return {"ok": True, "msg": "已啟動桌面桌寵"}
    if action == "start_skydive":
        sky = C.HOME / "桌寵" / "skydive_overlay.pyw"
        if sky.is_file():
            subprocess.Popen([str(P.PY_PET_W), "-B", str(sky)], cwd=str(sky.parent), creationflags=flags)
            return {"ok": True, "msg": "已啟動 Skydive 懸浮指揮條（Ctrl+Alt+Space 喚出）"}
        return {"ok": False, "msg": "找不到 skydive_overlay.pyw"}
    if action == "start_phone":
        ps = C.HOME / "手機" / "USB連線.ps1"
        if ps.is_file():
            subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-NoExit", "-File", str(ps)], cwd=str(ps.parent))
            return {"ok": True, "msg": "已啟動手機 USB／Wi-Fi 連線視窗"}
        return {"ok": False, "msg": "找不到手機連線腳本"}
    folder_map: dict[str, tuple[Path, str]] = {
        "open_studio_root": (C.STUDIO_ROOT, "已開啟大肥魚剪片工作室資料夾"),
        "open_video_dir": (C.VIDEO_DIR, "已開啟剪片程式資料夾"),
        "open_video_inbox": (C.VIDEO_INBOX_DIR, "已開啟待剪原檔資料夾"),
        "open_video_out": (C.VIDEO_OUT_DIR, "已開啟成品輸出資料夾"),
        "open_video_sfx": (C.VIDEO_SFX_DIR, "已開啟獨立音效庫資料夾"),
        "open_video_bgm": (C.VIDEO_BGM_DIR, "已開啟獨立配樂庫資料夾"),
        "open_lords_dir": (C.LORDS_DIR, "已開啟資料夾"),
        "open_dst_dir": (C.DST_DIR, "已開啟飢荒夥伴資料夾"),
    }
    if action in folder_map:
        target, msg = folder_map[action]
        target.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(["explorer.exe", str(target)])
        return {"ok": True, "msg": msg}
    if action == "dst_start_bridge":
        cmd = C.DST_DIR / "啟動飢荒DFY Assistant.cmd"
        if cmd.is_file():
            subprocess.Popen(["cmd", "/c", "start", "", str(cmd)], cwd=str(C.DST_DIR))
            return {"ok": True, "msg": "已啟動飢荒DFY Assistant Bridge"}
        return {"ok": False, "msg": "找不到 啟動飢荒DFY Assistant.cmd"}
    if action == "dst_install_mod":
        cmd = C.DST_DIR / "安裝Mod到飢荒.cmd"
        if cmd.is_file():
            subprocess.Popen(["cmd", "/c", "start", "", str(cmd)], cwd=str(C.DST_DIR))
            return {"ok": True, "msg": "已開啟飢荒 Mod 一鍵同步工具"}
        return {"ok": False, "msg": "找不到 安裝Mod到飢荒.cmd"}
    if action == "dst_review_notes":
        pyw = C.DST_DIR / "審核飢荒手札視窗.pyw"
        if pyw.is_file():
            subprocess.Popen([str(P.PY_PET_W), "-B", str(pyw)], cwd=str(C.DST_DIR), creationflags=flags)
            return {"ok": True, "msg": "已開啟飢荒手札審核視窗"}
        return {"ok": False, "msg": "找不到 審核飢荒手札視窗.pyw"}
    if action == "open_board":
        board = C.HOME / "規劃" / "大肥魚指揮台.html"
        if board.is_file():
            webbrowser.open(board.as_uri())
            return {"ok": True}
        return {"ok": False, "msg": "找不到指揮台檔案"}
    return {"ok": False, "msg": f"未知操作：{action}"}


def qwen4_status() -> dict[str, Any]:
    """檢查本機 Qwen4-35B-A3B 是否運行於 18900（純讀取，絕不自動啟動）。"""
    alive = False
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{C.QWEN4_PORT}/health", timeout=0.6) as r:
            alive = r.status == 200
    except Exception:
        alive = False
    pid = 0
    if C.QWEN4_PID_FILE.is_file():
        try:
            pid = int(C.QWEN4_PID_FILE.read_text(encoding="utf-8").strip())
        except Exception as exc:
            infra.log_hub_error(C.HUB_ERR_LOG, "qwen4.pid_read", exc)
    return {"running": alive or pid > 0, "ready": alive, "pid": pid, "port": C.QWEN4_PORT}


def qwen4_toggle(enable: bool) -> dict[str, Any]:
    """手動啟停本機 Qwen4-35B-A3B（僅在使用者明確點擊時執行，絕不自動啟動）。"""
    st = qwen4_status()
    if not enable:
        if st["pid"] > 0:
            try:
                ctypes.windll.kernel32.TerminateProcess(
                    ctypes.windll.kernel32.OpenProcess(0x0001, False, int(st["pid"])), 0
                )
            except Exception as exc:
                infra.log_hub_error(C.HUB_ERR_LOG, "qwen4.stop", exc)
            C.QWEN4_PID_FILE.unlink(missing_ok=True)
        return {"ok": True, "running": False, "msg": "已停止本機 Qwen4-35B-A3B"}
    if st["running"]:
        return {"ok": True, "running": True, "pid": st["pid"], "msg": f"Qwen4 已在運行（PID {st['pid']}）"}
    vst = vram_local_status()
    if vst.get("free_ram_gb") is not None and float(vst["free_ram_gb"]) < float(vst.get("min_free_ram_gb_a3b", 14.0)):
        return {"ok": False, "running": False, "msg": f"可用 RAM 僅 {vst['free_ram_gb']}GB，低於安全門檻，已阻止啟動以防當機"}
    return {"ok": False, "running": False, "msg": "目前策略以雲端 DeepSeek 為主，未自動拉起本機 35B 模型"}


def focus_existing_hub_window() -> bool:
    """若已有「大肥魚啟動中心」視窗開著，直接喚回置頂，絕不再開新分頁。"""
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32
        found_hwnds: list[int] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def _enum_cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value or ""
            if "大肥魚啟動中心" in title or "大肥魚啟動管理中心" in title:
                found_hwnds.append(hwnd)
                return False
            return True

        user32.EnumWindows(_enum_cb, 0)
        if found_hwnds:
            hwnd = found_hwnds[0]
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)
            user32.SetForegroundWindow(hwnd)
            return True
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "window.focus", exc)
    return False


def ask_core_from_hub(
    prompt: str,
    *,
    limiter: infra.RateLimiter,
    flight: infra.FlightRecorder,
) -> dict[str, Any]:
    """供 Ctrl+K 指揮面板直接呼叫本機 18765 核心（私人模式 desktop-chat + 防連點額度保護）。"""
    q = prompt.strip()
    if not q:
        return {"ok": False, "error": "請輸入指令"}
    if len(q) > 4000:
        q = q[:4000]
    allowed, wait_s = limiter.try_acquire()
    if not allowed:
        return {"ok": False, "error": f"請稍候 {wait_s} 秒再送出（防連點額度保護）"}
    if not C.DESKTOP_TOKEN_FILE.is_file():
        return {"ok": False, "error": "找不到 desktop.token，請先確認大肥魚核心已啟動"}
    try:
        token = C.DESKTOP_TOKEN_FILE.read_text(encoding="utf-8").strip()
        payload = {"model": "dafeiyu", "messages": [{"role": "user", "content": q}], "user": "desktop-chat"}
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(
            f"http://{C.CORE_HOST}:{C.CORE_PORT}/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
            method="POST",
        )
        with opener.open(req, timeout=25.0) as resp:
            doc = json.loads(resp.read(128 * 1024).decode("utf-8"))
        msg = (doc.get("choices") or [{}])[0].get("message") or {}
        reply = str(msg.get("content") or "").strip()
        cnt = flight.bump_cmd_ask_count()
        flight.record("cmd_ask", f"Ctrl+K 詢問（今日第 {cnt} 次）", q[:120])
        return {"ok": True, "reply": reply or "（核心未回傳文字）"}
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "cmd.ask", exc)
        return {"ok": False, "error": f"連線核心失敗：{exc}"}


def run_backup_snapshot(*, flight: infra.FlightRecorder) -> dict[str, Any]:
    """執行 SHA-256 設定與記憶快照備份。"""
    import importlib.util
    script = C.HERE / "backup_snapshot.py"
    if not script.is_file():
        return {"ok": False, "error": "尚未安裝 backup_snapshot.py"}
    try:
        spec = importlib.util.spec_from_file_location("dfy_backup_mod", str(script))
        if spec is None or spec.loader is None:
            return {"ok": False, "error": "無法載入備份模組"}
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        res = mod.create_snapshot()
        flight.record("backup", "建立 SHA-256 設定與記憶快照", str(res.get("archive") or ""))
        return res
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "backup.run", exc)
        return {"ok": False, "error": str(exc)}


def open_app_window(force_new: bool = False) -> None:
    """以 Edge App Mode 開啟或喚回單一原生大肥魚視窗。"""
    if not force_new and focus_existing_hub_window():
        return
    url = f"http://{C.HUB_HOST}:{C.HUB_PORT}/_hub/"
    edge = next(
        (p for p in (
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ) if Path(p).is_file()),
        None,
    )
    if edge:
        C.EDGE_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.Popen([
            edge, f"--app={url}", f"--user-data-dir={C.EDGE_PROFILE_DIR}",
            "--window-size=1320,880", "--no-first-run", "--no-default-browser-check",
            "--disable-features=msEdgeSidebarV2",
        ])
    else:
        webbrowser.open(url)
