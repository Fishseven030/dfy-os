"""大肥魚 L1 領域服務：剪片工作室任務排程、丟片監控與緊急停止。

架構不變量：
- 嚴格位於 Layer 1，僅相依 hub_contracts / hub_infra / dfy_paths。
- 所有背景剪片子行程一律套用 BELOW_NORMAL_PRIORITY_CLASS，確保不干擾日常使用電腦。
- 任務結束或異常時即時推播 SSE video_done 事件並紀錄於飛行紀錄器。
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Any

import dfy_paths as P
import hub_contracts as C
import hub_infra as infra

VIDEO_LOCK = threading.Lock()
VIDEO_JOB: dict[str, Any] = {"running": False, "file": "", "output": "", "log": ""}

_LOW_PRIO_FLAGS = (
    getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "IDLE_PRIORITY_CLASS", 0x40)
    if os.name == "nt" else 0
)


def _pid_alive(pid: int) -> bool:
    if pid <= 0 or os.name != "nt":
        return False
    try:
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return False
        try:
            code = ctypes.c_ulong(0)
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259
        finally:
            k32.CloseHandle(h)
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "video.pid_alive", exc)
        return False


def _kill_pid(pid: int) -> None:
    if pid <= 0 or os.name != "nt":
        return
    try:
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x0001, False, int(pid))
        if h:
            try:
                k32.TerminateProcess(h, 0)
            finally:
                k32.CloseHandle(h)
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "video.kill_pid", exc)


def video_watch_pid() -> int:
    """回傳目前執行中的丟片自動監控 PID（若已結束則清理殘留 pid 檔）。"""
    if not C.VIDEO_WATCH_PID.is_file():
        return 0
    try:
        pid = int(C.VIDEO_WATCH_PID.read_text(encoding="utf-8").strip())
        if _pid_alive(pid):
            return pid
        C.VIDEO_WATCH_PID.unlink(missing_ok=True)
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "video.watch_pid", exc)
    return 0


def video_watch_toggle(enable: bool, burn_sub: bool = False) -> dict[str, Any]:
    """開啟或關閉待剪原檔資料夾自動監控。"""
    pid = video_watch_pid()
    if not enable:
        if pid > 0:
            _kill_pid(pid)
            C.VIDEO_WATCH_PID.unlink(missing_ok=True)
        return {"ok": True, "running": False, "msg": "已停止丟片自動監控"}
    if pid > 0:
        return {"ok": True, "running": True, "pid": pid, "msg": f"監控中（PID {pid}）"}
    C.VIDEO_INBOX_DIR.mkdir(parents=True, exist_ok=True)
    flags = _LOW_PRIO_FLAGS | getattr(subprocess, "DETACHED_PROCESS", 0)
    cmd = [str(P.PY_PET_W), "-B", str(C.VIDEO_WATCH_SCRIPT)]
    if burn_sub:
        cmd.append("--burn-sub")
    p = subprocess.Popen(cmd, cwd=str(C.VIDEO_DIR), creationflags=flags, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"ok": True, "running": True, "pid": p.pid, "msg": f"已開啟丟片自動剪片監控（PID {p.pid}）"}


def pick_video_file() -> dict[str, Any]:
    """透過 Windows 原生檔案挑選視窗選取待剪影片。"""
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askopenfilename(
            title="選擇要自動剪輯的影片",
            filetypes=[("影片檔案", "*.mp4 *.mkv *.mov *.ts *.flv *.avi *.webm"), ("全部檔案", "*.*")],
        )
        root.destroy()
        return {"ok": True, "path": path or ""}
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "video.pick", exc)
        return {"ok": False, "path": "", "msg": str(exc)}


def stop_video_cut(event_bus: infra.EventBus | None = None, flight: infra.FlightRecorder | None = None) -> dict[str, Any]:
    """緊急停止目前進行中的剪片與背景 ffmpeg，並清理 gpu_worker.lock。"""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        subprocess.run(["taskkill", "/F", "/IM", "ffmpeg.exe"], capture_output=True, creationflags=flags, timeout=5)
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "video.stop_ffmpeg", exc)
    try:
        (C.DATA_DIR / "gpu_worker.lock").unlink(missing_ok=True)
    except OSError as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "video.unlock", exc)
    with VIDEO_LOCK:
        VIDEO_JOB.update(running=False, log="已手動停止剪片任務並釋放系統資源。")
    if flight:
        flight.record("video_stop", "使用者手動緊急停止剪片")
    if event_bus:
        event_bus.publish("video_done", {"ok": False, "stopped": True, "msg": "已手動停止剪片"})
    return {"ok": True, "msg": "已緊急停止剪片並釋放 CPU/GPU"}


def video_status() -> dict[str, Any]:
    """彙整目前剪片進度、監控狀態與待剪資料夾影片數。"""
    with VIDEO_LOCK:
        st = dict(VIDEO_JOB)
    wpid = video_watch_pid()
    wdoc = infra.read_json_resilient(C.VIDEO_WATCH_STATUS, err_log=C.HUB_ERR_LOG)
    pdoc = infra.read_json_resilient(C.VIDEO_PROGRESS_FILE, err_log=C.HUB_ERR_LOG)
    inbox_cnt = (
        sum(1 for f in C.VIDEO_INBOX_DIR.iterdir() if f.is_file() and f.suffix.lower() in C.ALLOWED_VIDEO_EXTS)
        if C.VIDEO_INBOX_DIR.is_dir() else 0
    )
    st.update(watch_running=wpid > 0, watch_pid=wpid, watch_detail=str(wdoc.get("detail") or ""), progress=pdoc, inbox_count=inbox_cnt)
    return st


def load_studio_module():
    """延遲載入 video_editor/studio_server.py 模組。"""
    import importlib.util
    import sys as _sys
    if str(C.VIDEO_DIR) not in _sys.path:
        _sys.path.insert(0, str(C.VIDEO_DIR))
    mod = _sys.modules.get("dfy_pr_studio_mod")
    if mod is None:
        spec = importlib.util.spec_from_file_location("dfy_pr_studio_mod", str(C.VIDEO_DIR / "studio_server.py"))
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        _sys.modules["dfy_pr_studio_mod"] = mod
        spec.loader.exec_module(mod)
    return mod


def handle_studio_post(path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """委派處理 /_hub/studio_api/api/project/<name>/<action> POST 請求。"""
    mod = load_studio_module()
    if mod is None:
        return 503, {"ok": False, "error": "studio_server.py missing"}
    parts = [x for x in path.split("/") if x]
    if len(parts) == 4 and parts[0] == "api" and parts[1] == "project":
        proj, action = parts[2], parts[3]
        dispatch = {
            "edl": lambda: mod.save_project_edl(proj, body),
            "restore": lambda: mod.restore_project_edl(proj),
            "export_otio": lambda: mod.export_project_otio(proj),
            "import_capcut": lambda: mod.import_project_to_capcut(proj),
            "rerender": lambda: mod.start_rerender_project(proj, burn_sub=bool(body.get("burn_sub"))),
        }
        if action in dispatch:
            return 200, dispatch[action]()
        if action == "open_folder":
            proj_dir = mod._safe_project_dir(proj)
            if proj_dir and os.name == "nt":
                os.startfile(str(proj_dir))  # type: ignore[attr-defined]
                return 200, {"ok": True}
            return 404, {"ok": False, "error": "找不到資料夾"}
    return 404, {"ok": False, "error": "not found"}


def save_dropped_video(raw_name: str, length: int, rfile, *, flight: infra.FlightRecorder) -> tuple[int, dict[str, Any]]:
    """接收瀏覽器拖放影片串流寫入待剪原檔（1MB 分塊防 OOM + 副檔名白名單）。"""
    import re as _re
    import time as _time
    import urllib.parse as _up
    safe_name = _re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(_up.unquote(raw_name).strip()).name).strip(". ")
    if not safe_name or Path(safe_name).suffix.lower() not in C.ALLOWED_VIDEO_EXTS:
        return 400, {"ok": False, "error": "僅支援 mp4 / mkv / mov / ts / flv / avi / webm 影片格式"}
    if length <= 0:
        return 400, {"ok": False, "error": "檔案大小為 0"}
    C.VIDEO_INBOX_DIR.mkdir(parents=True, exist_ok=True)
    dest = C.VIDEO_INBOX_DIR / safe_name
    if dest.exists():
        dest = C.VIDEO_INBOX_DIR / f"{dest.stem}_{int(_time.time())}{dest.suffix}"
    written, remaining = 0, length
    try:
        with dest.open("wb") as fp:
            while remaining > 0:
                chunk = rfile.read(min(remaining, 1024 * 1024))
                if not chunk:
                    break
                fp.write(chunk)
                written += len(chunk)
                remaining -= len(chunk)
    except Exception as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, "video.drop", exc)
        dest.unlink(missing_ok=True)
        return 500, {"ok": False, "error": f"寫入失敗：{exc}"}
    flight.record("video_drop", f"拖放匯入：{dest.name}", f"{written} bytes")
    return 200, {"ok": True, "path": str(dest), "name": dest.name, "size": written}


def auto_cut_after_game(
    old_game: str,
    *,
    event_bus: infra.EventBus | None = None,
    flight: infra.FlightRecorder | None = None,
) -> None:
    """遊戲關閉後自動偵測待剪原檔夾新錄影（等待檔案大小穩定 2 秒），以低優先權自動開剪並推播 SSE 通知。"""
    import time as _time
    st = video_status()
    if st.get("running") or not C.VIDEO_INBOX_DIR.is_dir():
        return
    vids = sorted(
        (f for f in C.VIDEO_INBOX_DIR.iterdir() if f.is_file() and f.suffix.lower() in C.ALLOWED_VIDEO_EXTS),
        key=lambda p: p.stat().st_mtime, reverse=True,
    )
    if not vids:
        return
    cand = vids[0]
    sz1 = cand.stat().st_size
    _time.sleep(2.0)
    if cand.is_file() and cand.stat().st_size == sz1 and sz1 > 100_000:
        res = run_video_cut(str(cand), {"profile": "fps", "digest_max_clips": 10}, event_bus=event_bus, flight=flight)
        if res.get("ok") and event_bus:
            event_bus.publish("game_yield", {"active": False, "game": old_game, "msg": f"偵測到遊戲結束，已於背景自動開剪 {cand.name}"})


def extract_last_json_object(text: str) -> dict[str, Any] | None:
    """從可能夾雜進度日誌或 Windows 路徑的 stdout 中，由後往前精準擷取最後一個合法 JSON 物件。"""
    s = (text or "").strip()
    if not s:
        return None
    dec = json.JSONDecoder()
    pos = len(s)
    while True:
        idx = s.rfind("{", 0, pos)
        if idx < 0:
            return None
        try:
            obj, _end = dec.raw_decode(s, idx)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
        pos = idx


def run_video_cut(
    video_path: str,
    opts: dict[str, Any] | None = None,
    *,
    event_bus: infra.EventBus | None = None,
    flight: infra.FlightRecorder | None = None,
) -> dict[str, Any]:
    """在背景低優先權執行緒啟動自動剪片（BELOW_NORMAL_PRIORITY_CLASS，絕不卡日常使用）。"""
    vp = Path(video_path)
    if not vp.is_file():
        return {"ok": False, "msg": "找不到指定影片檔案"}
    opts = opts or {}
    with VIDEO_LOCK:
        if VIDEO_JOB["running"]:
            return {"ok": False, "msg": "已有剪片任務執行中"}
        VIDEO_JOB.update(running=True, file=str(vp), output="", log="啟動自動剪片引擎…")

    if flight:
        flight.record("video_start", f"開始剪片：{vp.name}", str(opts.get("profile") or "auto"))

    def _worker() -> None:
        cmd = [str(P.PY_PET), "-B", str(C.VIDEO_SCRIPT), str(vp), "--out", str(C.VIDEO_OUT_DIR)]
        digest_n = int(opts.get("digest_max_clips") or 0)
        if digest_n > 0:
            cmd += ["--digest-max-clips", str(digest_n)]
        if opts.get("normalize_audio") is False:
            cmd.append("--no-loudnorm")
        if opts.get("make_shorts") is False:
            cmd.append("--no-shorts")
        if opts.get("make_thumbnails") is False:
            cmd.append("--no-thumbs")
        if opts.get("burn_sub"):
            cmd.append("--burn-sub")
        if opts.get("use_local_vlm") is False:
            cmd.append("--no-vlm")
        if opts.get("skip_lobby") is False:
            cmd.append("--keep-lobby")
        if opts.get("profile"):
            cmd += ["--profile", str(opts["profile"])]
        if opts.get("director_instruction"):
            cmd += ["--director", str(opts["director_instruction"])]
        if opts.get("from_edl"):
            cmd += ["--from-edl", str(opts["from_edl"])]
        try:
            proc = subprocess.run(
                cmd, cwd=str(C.VIDEO_DIR), capture_output=True, text=True,
                encoding="utf-8", errors="replace", creationflags=_LOW_PRIO_FLAGS, timeout=3600,
            )
            out_txt = (proc.stdout or "").strip()
            summary_log = ""
            out_dir_str = str(C.VIDEO_OUT_DIR)
            ok_done = False
            try:
                doc = extract_last_json_object(out_txt)
                if doc is not None:
                    out_dir_str = str(doc.get("output_dir") or out_dir_str)
                    if doc.get("rough_cut_ok"):
                        ok_done = True
                        summary_log = (
                            f"剪輯完成！輸出至：{out_dir_str}\n"
                            f"・原片 {doc.get('original_seconds', 0)}s → 精剪 {doc.get('kept_seconds', 0)}s（省下 {doc.get('saved_seconds', 0)}s）\n"
                            f"・編碼器：{doc.get('video_encoder', 'auto')}｜AI 看畫面：{'啟用' if doc.get('vlm_used') else '未啟用'}｜剔除大廳：{doc.get('skipped_lobby_count', 0)} 段"
                        )
                    else:
                        summary_log = f"未產出成片：{doc.get('error') or doc.get('skipped_reason') or '未知原因'}"
            except Exception as exc:
                infra.log_hub_error(C.HUB_ERR_LOG, "video.parse_report", exc)
            if not summary_log:
                raw_out = out_txt + ("\n" + proc.stderr if proc.stderr else "")
                summary_log = raw_out.strip()[-1200:] or ("完成！" if proc.returncode == 0 else f"結束碼 {proc.returncode}")
            with VIDEO_LOCK:
                VIDEO_JOB.update(running=False, output=out_dir_str, log=summary_log)
            if flight:
                flight.record("video_done", f"剪片結束：{vp.name} (ok={ok_done})", out_dir_str)
            if event_bus:
                event_bus.publish("video_done", {"ok": ok_done, "file": vp.name, "output": out_dir_str})
        except Exception as exc:
            infra.log_hub_error(C.HUB_ERR_LOG, "video.worker", exc)
            with VIDEO_LOCK:
                VIDEO_JOB.update(running=False, log=f"執行失敗：{exc}")
            if event_bus:
                event_bus.publish("video_done", {"ok": False, "file": vp.name, "error": str(exc)})

    threading.Thread(target=_worker, daemon=True).start()
    return {"ok": True, "msg": "已於背景低優先權啟動自動剪片"}
