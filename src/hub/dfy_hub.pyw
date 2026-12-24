"""大肥魚 L2 本機統一閘道層（127.0.0.1:18766）。

四層架構職責（純閘道，嚴禁塞入領域商業邏輯）：
- 提供 Obsidian Craft v2 單一設計色票（/_hub/tokens.css）與主介面（/_hub/）
- 提供 SSE 即時事件匯流排（/_hub/api/events，支援 Last-Event-ID 斷線續傳）
- 委派 L1 領域服務（hub_radar / hub_video / hub_services / studio_server）
- 安全反向代理核心 18765（單源隔離、CRLF／開放代理防護、有界 LRU 靜態快取）
- 透過 L0 FlightRecorder（SQLite WAL）記錄延遲 P95/P99 與關鍵事件，關機時優雅 checkpoint。
"""
from __future__ import annotations

import atexit, http.client, json, mimetypes, os, socket, sys, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import hub_anime as anime  # noqa: E402
import hub_chronicle as chronicle  # noqa: E402
import hub_contracts as C  # noqa: E402
import hub_infra as infra  # noqa: E402
import hub_macros as macros  # noqa: E402
import hub_radar as radar  # noqa: E402
import hub_services as services  # noqa: E402
import hub_video as video  # noqa: E402
import hub_weapons as weapons  # noqa: E402

# 向後相容符號別名（供既有回歸測試與外部工具引用）
HOME = C.HOME
HUB_HOST, HUB_PORT = C.HUB_HOST, C.HUB_PORT
CORE_HOST, CORE_PORT = C.CORE_HOST, C.CORE_PORT
VRAM_MODE_FILE = C.VRAM_MODE_FILE
_RADAR_STATE = radar.RADAR_STATE
rotate_large_logs = infra.rotate_large_logs
sanitize_proxy_path = infra.sanitize_proxy_path

_HUB_START_TS = time.time()
_TELEMETRY = infra.TelemetrySampler(err_log=C.HUB_ERR_LOG, disk_anchor=str(C.HOME.anchor or "E:\\"))
_STATIC_CACHE = infra.BoundedStaticCache(max_entries=64, ttl_sec=15.0)
_EVENT_BUS = infra.EventBus(history_size=80)
_FLIGHT = infra.FlightRecorder(C.HUB_STATE_DB, max_events=500, err_log=C.HUB_ERR_LOG)
_CMD_LIMITER = infra.RateLimiter(min_interval_sec=2.0)
_HYGIENE_LAST: dict[str, Any] = {}
_FILE_MEM_CACHE: dict[str, tuple[int, bytes]] = {}
_STOP_EVENT = threading.Event()

atexit.register(_FLIGHT.checkpoint_close)


def _load_cached_file(path: Path, fallback: bytes) -> bytes:
    """mtime_ns 感知記憶體快取：未改檔零磁碟 I/O，改檔立即生效。"""
    key = str(path)
    if not path.is_file():
        return fallback
    try:
        m = path.stat().st_mtime_ns
        hit = _FILE_MEM_CACHE.get(key)
        if hit and hit[0] == m:
            return hit[1]
        raw = path.read_bytes()
        _FILE_MEM_CACHE[key] = (m, raw)
        return raw
    except OSError as exc:
        infra.log_hub_error(C.HUB_ERR_LOG, f"file_cache:{path.name}", exc)
        return fallback


def _load_hub_html() -> bytes:
    return _load_cached_file(C.HUB_HTML_FILE, b"<h1>hub_ui.html missing</h1>")

def _load_tokens_css() -> bytes:
    return _load_cached_file(C.OBSIDIAN_TOKENS_FILE, b"/* tokens missing */")

def rewrite_hub_headers(items) -> dict[str, str]:
    return infra.rewrite_hub_headers(items, hub_host=HUB_HOST, hub_port=HUB_PORT, core_host=CORE_HOST, core_port=CORE_PORT)

def _hub_telemetry() -> dict[str, Any]:
    return _TELEMETRY.sample(active_game=str(radar.RADAR_STATE.get("game_active") or ""))

def _ask_core_from_hub(prompt: str) -> dict[str, Any]:
    return services.ask_core_from_hub(prompt, limiter=_CMD_LIMITER, flight=_FLIGHT)

def _run_backup_now() -> dict[str, Any]:
    return services.run_backup_snapshot(flight=_FLIGHT)


def _maintain_system_hygiene() -> dict[str, Any]:
    res = infra.maintain_system_hygiene(HOME)
    _HYGIENE_LAST.clear()
    _HYGIENE_LAST.update(res)
    _FLIGHT.record("hygiene", "完成啟動日誌與暫存巡檢", json.dumps(res, ensure_ascii=False))
    return res


def _context_hints() -> dict[str, Any]:
    hints: list[dict[str, str]] = []
    t = _hub_telemetry()
    if t.get("game_running"):
        hints.append({"kind": "warn", "tab": "services", "text": f"遊戲讓路中 ({t.get('game_name')})"})
    if t.get("disk_free_gb", 99.0) > 0 and t["disk_free_gb"] < 20.0:
        hints.append({"kind": "warn", "tab": "services", "text": f"磁碟剩餘 {t['disk_free_gb']}G"})
    vs = video.video_status()
    if vs.get("running"):
        hints.append({"kind": "info", "tab": "video", "text": "剪片進行中"})
    elif int(vs.get("inbox_count") or 0) > 0:
        hints.append({"kind": "info", "tab": "video", "text": f"待剪 {vs['inbox_count']} 支"})
    return {"ok": True, "hints": hints}


def _hub_diagnostics() -> dict[str, Any]:
    logs_kb: dict[str, float] = {}
    if C.LOGS_DIR.is_dir():
        for p in sorted(C.LOGS_DIR.glob("*.log")):
            try:
                logs_kb[p.name] = round(p.stat().st_size / 1024.0, 1)
            except OSError:
                pass
    return {
        "ok": True,
        "uptime_sec": int(time.time() - _HUB_START_TS),
        "static_cache": _STATIC_CACHE.stats(),
        "latency": _FLIGHT.latency_stats(),
        "cmd_ask_today": _FLIGHT.cmd_ask_today(),
        "telemetry": _hub_telemetry(),
        "logs_kb": logs_kb,
        "hygiene": dict(_HYGIENE_LAST),
    }


def _new_core_conn() -> http.client.HTTPConnection:
    conn = http.client.HTTPConnection(CORE_HOST, CORE_PORT, timeout=30)
    conn.connect()
    if conn.sock is not None:
        try:
            conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
    return conn


class HubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send_bytes(self, raw: bytes, ctype: str, status: int = 200, cache_ctrl: str = "no-store") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", cache_ctrl)
        self.end_headers()
        self.wfile.write(raw)

    def _send_json(self, obj: dict[str, Any], status: int = 200) -> None:
        self._send_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

    def _read_body_json(self) -> dict[str, Any]:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception as exc:
            infra.log_hub_error(C.HUB_ERR_LOG, "http.body_json", exc)
            return {}

    def _write_proxied_response(
        self, status: int, reason: str, headers: list[tuple[str, str]], data: bytes, send_body: bool
    ) -> None:
        self.send_response(status, reason)
        for k, v in headers:
            lk = k.lower()
            if lk in ("transfer-encoding", "connection", "content-length"):
                continue
            if lk == "x-frame-options":
                self.send_header("X-Frame-Options", "SAMEORIGIN")
                continue
            if lk == "content-security-policy":
                self.send_header("Content-Security-Policy", v.replace("frame-ancestors 'none'", "frame-ancestors 'self'"))
                continue
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if send_body and data:
            self.wfile.write(data)

    def _proxy_core(self, method: str) -> None:
        safe_path = sanitize_proxy_path(self.path)
        if safe_path is None:
            self._send_json({"ok": False, "error": "invalid_proxy_path"}, status=400)
            return
        _static_exact = ("/app.js", "/app-ui.js", "/app.css", "/avatar.png", "/url-clean.js")
        is_static_get = method == "GET" and (safe_path.startswith("/static/") or safe_path.split("?", 1)[0] in _static_exact)
        if is_static_get:
            hit = _STATIC_CACHE.get(safe_path)
            if hit:
                self._write_proxied_response(hit[1], hit[2], hit[3], hit[4], send_body=True)
                return
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n > 0 else None
        fwd_headers = rewrite_hub_headers(self.headers.items())
        conn: http.client.HTTPConnection | None = None
        try:
            conn = _new_core_conn()
            conn.request(method, safe_path, body=body, headers=fwd_headers)
            resp = conn.getresponse()
            data = resp.read()
            resp_headers = list(resp.getheaders())
            if is_static_get and resp.status == 200 and len(data) <= 512 * 1024:
                _STATIC_CACHE.put(safe_path, resp.status, resp.reason, resp_headers, data)
            self._write_proxied_response(resp.status, resp.reason, resp_headers, data, send_body=(method != "HEAD"))
        except Exception as exc:
            self._send_bytes(f"大肥魚核心未啟動或連線中斷：{exc}".encode("utf-8"), "text/plain; charset=utf-8", status=503)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def _handle_sse(self) -> None:
        """SSE 即時事件串流（支援 Last-Event-ID 斷線續傳與 15 秒心跳保活）。"""
        raw_last = self.headers.get("Last-Event-ID") or urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("last_id", ["0"])[0]
        try:
            last_id = max(0, int(raw_last))
        except ValueError:
            last_id = 0
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while not _STOP_EVENT.is_set():
                items = _EVENT_BUS.wait_next(last_id, timeout=15.0)
                if not items:
                    self.wfile.write(b": ping\n\n")
                else:
                    for eid, ev_name, payload in items:
                        last_id = eid
                        self.wfile.write(f"id: {eid}\nevent: {ev_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

    def _handle_video_drop(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        st, doc = video.save_dropped_video(self.headers.get("X-Filename") or "", length, self.rfile, flight=_FLIGHT)
        self._send_json(doc, status=st)

    def _handle_pr_studio(self, method: str, raw_path: str) -> None:
        mod = video.load_studio_module()
        if mod is None:
            self._send_json({"ok": False, "error": "studio_server.py missing"}, status=503); return
        path = urllib.parse.unquote(raw_path).removeprefix("/_hub/studio_api")
        if method == "POST":
            st, doc = video.handle_studio_post(path, self._read_body_json())
            self._send_json(doc, status=st); return
        if path == "/api/projects":
            self._send_json(mod.list_projects()); return
        if path == "/api/render_status":
            with mod._RENDER_LOCK:
                self._send_json(dict(mod._RENDER_STATE)); return
        if path.startswith("/api/project/"):
            detail = mod.load_project_detail(path.removeprefix("/api/project/").strip("/"))
            self._send_json(detail if detail else {"ok": False, "error": "找不到指定專案"}, status=200 if detail else 404); return
        if path.startswith("/media/"):
            parts = path.removeprefix("/media/").split("/", 1)
            proj_dir = mod._safe_project_dir(parts[0]) if len(parts) == 2 else None
            target = (proj_dir / parts[1]).resolve() if proj_dir else None
            if not proj_dir or not target or not target.is_file():
                self._send_json({"ok": False, "error": "not found"}, status=404); return
            try:
                target.relative_to(proj_dir.resolve())
            except ValueError:
                self._send_json({"ok": False, "error": "forbidden"}, status=403); return
            total = target.stat().st_size
            ctype = mimetypes.guess_type(str(target))[0] or ("video/mp4" if target.suffix.lower() == ".mp4" else "application/octet-stream")
            rng = self.headers.get("Range") or ""
            start, end, status = 0, total - 1, 200
            if rng.startswith("bytes="):
                ps = rng[6:].split("-", 1)
                if ps[0].strip().isdigit(): start = int(ps[0].strip())
                if len(ps) > 1 and ps[1].strip().isdigit(): end = min(total - 1, int(ps[1].strip()))
                start, end, status = max(0, min(start, total - 1)), max(start, min(end, total - 1)), 206
            length = end - start + 1
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            self.end_headers()
            with target.open("rb") as fp:
                fp.seek(start)
                rem = length
                while rem > 0:
                    chunk = fp.read(min(262144, rem))
                    if not chunk: break
                    self.wfile.write(chunk)
                    rem -= len(chunk)
            return
        self._send_json({"ok": False, "error": "not found"}, status=404)

    def do_GET(self) -> None:
        t0 = time.perf_counter()
        path = urllib.parse.urlsplit(self.path).path
        try:
            if path in ("/_hub", "/_hub/"):
                self._send_bytes(_load_hub_html(), "text/html; charset=utf-8"); return
            if path == "/_hub/tokens.css":
                self._send_bytes(_load_tokens_css(), "text/css; charset=utf-8"); return
            if path in ("/_hub/chronicle", "/_hub/chronicle/"):
                self._send_bytes(_load_cached_file(chronicle.CHRONICLE_HTML_FILE, b"<h1>chronicle missing</h1>"), "text/html; charset=utf-8"); return
            if path in ("/_hub/studio", "/_hub/studio/"):
                raw = _load_cached_file(C.VIDEO_DIR / "studio_ui.html", b"<h1>studio_ui.html missing</h1>").decode("utf-8", "replace")
                self._send_bytes(raw.replace("<head>", '<head>\n<script>window.__STUDIO_API_BASE__="/_hub/studio_api";</script>', 1).encode("utf-8"), "text/html; charset=utf-8"); return
            if path == "/_hub/api/events": self._handle_sse(); return
            if path.startswith("/_hub/studio_api/") or path.startswith("/media/"): self._handle_pr_studio("GET", path); return
            get_routes = {
                "/_hub/api/core/status": services.core_status,
                "/_hub/api/telemetry": _hub_telemetry,
                "/_hub/api/health/diagnostics": _hub_diagnostics,
                "/_hub/api/flight-recorder": lambda: {"ok": True, "events": _FLIGHT.recent(40), "latency": _FLIGHT.latency_stats()},
                "/_hub/api/chronicle/live": chronicle.build_chronicle_payload,
                "/_hub/api/services/health": services.services_health_snapshot,
                "/_hub/api/context/hints": _context_hints,
                "/_hub/api/screentime/today": radar.screen_time_today,
                "/_hub/api/observer/recent": lambda: radar.build_recent_activity_summary(7),
                "/_hub/api/weapons/cleanup": weapons.scan_disk_cleanup,
                "/_hub/api/weapons/search": lambda: weapons.search_knowledge(urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("q", [""])[0]),
                "/_hub/api/weapons/capsules": weapons.list_context_capsules,
                "/_hub/api/weapons/war-report": weapons.build_weekly_war_report,
                "/_hub/api/macros": macros.list_macros,
                "/_hub/api/anime": lambda: anime.query_anime(urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("q", [""])[0]),
                "/_hub/api/vram/status": services.vram_local_status,
                "/_hub/api/qwen4/status": services.qwen4_status,
                "/_hub/api/briefing/latest": lambda: infra.read_json_resilient(C.BRIEFING_JSON, err_log=C.HUB_ERR_LOG),
                "/_hub/api/video/status": video.video_status,
            }
            if path in get_routes:
                self._send_json(get_routes[path]()); return
            self._proxy_core("GET")
        finally:
            if path.startswith("/_hub/") and path != "/_hub/api/events":
                _FLIGHT.record_latency((time.perf_counter() - t0) * 1000.0)

    def do_POST(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        if path.startswith("/_hub/studio_api/"):
            self._handle_pr_studio("POST", path); return
        if path == "/_hub/api/video/drop":
            self._handle_video_drop(); return
        if path == "/_hub/api/backup":
            self._send_json(_run_backup_now()); return
        if path == "/_hub/api/focus":
            body = self._read_body_json()
            tab = str(body.get("tab") or "")
            if tab:
                _EVENT_BUS.publish("focus_tab", {"tab": tab})
            services.open_app_window(force_new=False)
            self._send_json({"ok": True, "tab": tab}); return
        post_routes = {
            "/_hub/api/service": lambda b: services.run_service_action(str(b.get("action") or ""), flight=_FLIGHT),
            "/_hub/api/video/pick": lambda _b: video.pick_video_file(),
            "/_hub/api/video/run": lambda b: video.run_video_cut(str(b.get("path") or ""), b, event_bus=_EVENT_BUS, flight=_FLIGHT),
            "/_hub/api/video/stop": lambda _b: video.stop_video_cut(event_bus=_EVENT_BUS, flight=_FLIGHT),
            "/_hub/api/video/watch": lambda b: video.video_watch_toggle(bool(b.get("enable")), bool(b.get("burn_sub"))),
            "/_hub/api/vram/mode": lambda b: services.vram_set_local_mode(str(b.get("mode") or "")),
            "/_hub/api/qwen4/toggle": lambda b: services.qwen4_toggle(bool(b.get("enable"))),
            "/_hub/api/briefing/run": lambda _b: services.run_briefing_now(),
            "/_hub/api/cmd/ask": lambda b: _ask_core_from_hub(str(b.get("prompt") or "")),
            "/_hub/api/weapons/ingest": lambda b: weapons.ingest_knowledge(str(b.get("source") or ""), title=str(b.get("title") or ""), tags=b.get("tags") if isinstance(b.get("tags"), list) else None),
            "/_hub/api/weapons/jd": lambda b: _ask_core_from_hub(weapons.build_jd_tailor_prompt(str(b.get("jd") or ""))),
            "/_hub/api/weapons/capsule": lambda b: weapons.restore_context_capsule(str(b.get("id") or "")) if b.get("action") == "restore" else weapons.save_context_capsule(str(b.get("name") or ""), str(b.get("note") or "")),
            "/_hub/api/macros/run": lambda b: macros.run_macro(str(b.get("id") or "")),
            "/_hub/api/anime": lambda b: anime.handle_anime_post(b),
        }
        if path in post_routes:
            self._send_json(post_routes[path](self._read_body_json())); return
        self._proxy_core("POST")

    def do_PUT(self) -> None: self._proxy_core("PUT")
    def do_DELETE(self) -> None: self._proxy_core("DELETE")
    def do_PATCH(self) -> None: self._proxy_core("PATCH")


class _QuietServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        if isinstance(exc, OSError) and getattr(exc, "winerror", None) in (10053, 10054):
            return
        infra.log_hub_error(C.HUB_ERR_LOG, "http.server", exc if isinstance(exc, BaseException) else str(exc))


def _hub_already_running() -> bool:
    try:
        with socket.create_connection((HUB_HOST, HUB_PORT), timeout=0.4):
            return True
    except OSError:
        return False


def main() -> None:
    no_open = "--no-open" in sys.argv
    if _hub_already_running():
        if not no_open:
            services.open_app_window()
        return
    server = _QuietServer((HUB_HOST, HUB_PORT), HubHandler)
    _FLIGHT.record("hub_start", f"大肥魚統一閘道啟動於 {HUB_HOST}:{HUB_PORT}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(
        target=radar.run_radar_loop,
        kwargs={"set_vram_mode": services.vram_set_local_mode, "event_bus": _EVENT_BUS, "flight": _FLIGHT, "on_game_ended": lambda g: video.auto_cut_after_game(g, event_bus=_EVENT_BUS, flight=_FLIGHT), "stop_event": _STOP_EVENT},
        daemon=True,
    ).start()
    threading.Thread(target=_maintain_system_hygiene, daemon=True).start()
    time.sleep(0.15)
    if not no_open:
        services.open_app_window()
    try:
        while not _STOP_EVENT.is_set():
            _STOP_EVENT.wait(60)
    except KeyboardInterrupt:
        _STOP_EVENT.set()
    finally:
        server.shutdown()
        _FLIGHT.checkpoint_close()


if __name__ == "__main__":
    main()
