"""大肥魚 L0 工程基礎設施模組（SSOT）。

職責（嚴禁 import 任何 Layer 1 / Layer 2 模組）：
1. 結構化錯誤日誌（log_hub_error，上限 512KB 自動截斷，杜絕靜默吞錯）。
2. 原子 JSON 讀寫與 .bak 自動災難復原（write_json_atomic / read_json_resilient）。
3. SQLite WAL 飛行紀錄器（FlightRecorder，500 筆環形黑盒子＋P95/P99 延遲直方圖）。
4. 支援 Last-Event-ID 斷線續傳的 SSE 即時事件匯流排（EventBus）。
5. 斷路器（CircuitBreaker，防核心重啟風暴）與 API 防連點節流器（RateLimiter）。
6. 安全代理路徑消毒、Origin 標頭重寫、有界 LRU 靜態快取、分層硬體遙測與日誌衛生。
"""
from __future__ import annotations

import collections
import ctypes
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

_ERR_LOG_LOCK = threading.Lock()
_ERR_LOG_MAX_BYTES = 512 * 1024


def log_hub_error(log_file: Path, context: str, exc: BaseException | str) -> None:
    """將例外寫入結構化 hub_errors.log（上限 512KB 自動截斷，杜絕靜默吞錯）。"""
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        msg = (
            f"[{ts}] [{context}] {type(exc).__name__}: {exc}\n"
            if isinstance(exc, BaseException)
            else f"[{ts}] [{context}] {exc}\n"
        )
        with _ERR_LOG_LOCK:
            if log_file.is_file() and log_file.stat().st_size > _ERR_LOG_MAX_BYTES:
                tail = log_file.read_bytes()[-128 * 1024:]
                nl = tail.find(b"\n")
                if nl >= 0:
                    tail = tail[nl + 1:]
                log_file.write_bytes(tail)
            with log_file.open("a", encoding="utf-8") as fp:
                fp.write(msg)
    except OSError:
        pass


def write_json_atomic(path: Path, data: Any, *, keep_backup: bool = True) -> None:
    """原子寫入 JSON（先保留 .bak 備份，寫入 .tmp 後 os.replace，斷電絕不寫壞設定檔）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    if keep_backup and path.is_file():
        bak = path.with_suffix(path.suffix + ".bak")
        try:
            shutil.copy2(path, bak)
        except OSError:
            pass
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)


def read_json_resilient(path: Path, *, err_log: Path | None = None) -> dict[str, Any]:
    """具容錯自癒能力的 JSON 讀取：主檔損毀時自動從 .bak 復原並紀錄錯誤。"""
    if path.is_file():
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(doc, dict):
                return doc
        except Exception as exc:
            if err_log:
                log_hub_error(err_log, f"json.corrupt:{path.name}", exc)
            bak = path.with_suffix(path.suffix + ".bak")
            if bak.is_file():
                try:
                    recovered = json.loads(bak.read_text(encoding="utf-8"))
                    if isinstance(recovered, dict):
                        write_json_atomic(path, recovered, keep_backup=False)
                        if err_log:
                            log_hub_error(err_log, f"json.recovered:{path.name}", "已從 .bak 自動復原")
                        return recovered
                except Exception as exc2:
                    if err_log:
                        log_hub_error(err_log, f"json.bak_failed:{path.name}", exc2)
    return {}


def sanitize_proxy_path(raw_path: str) -> str | None:
    """安全正規化代理路徑（不變量：拒絕換行注入、絕對 URL 與開放代理，只允許 `/` 開頭本機路徑）。"""
    if not raw_path or "\r" in raw_path or "\n" in raw_path:
        return None
    if not raw_path.startswith("/") or raw_path.startswith("//"):
        return None
    return raw_path


def rewrite_hub_headers(items, *, hub_host: str, hub_port: int, core_host: str, core_port: int) -> dict[str, str]:
    """僅將本機啟動管理中心（18766）的 Origin／Referer 轉寫為核心（18765），外部來源原樣保留供核心攔截。"""
    hub_origins = (f"http://{hub_host}:{hub_port}", f"http://localhost:{hub_port}")
    core_origin = f"http://{core_host}:{core_port}"
    fwd: dict[str, str] = {}
    for k, v in items:
        lk = k.lower()
        if lk in ("host", "connection", "accept-encoding", "proxy-connection"):
            continue
        if lk == "origin" and v.rstrip("/") in hub_origins:
            v = core_origin
        elif lk == "referer":
            for ho in hub_origins:
                if v == ho or v.startswith(ho + "/"):
                    v = core_origin + v[len(ho):]
                    break
        fwd[k] = v
    fwd["Host"] = f"{core_host}:{core_port}"
    fwd["Connection"] = "keep-alive"
    return fwd


class BoundedStaticCache:
    """執行緒安全、有上限（預設 64 筆）與 TTL 的靜態資源快取，附命中統計。"""

    def __init__(self, max_entries: int = 64, ttl_sec: float = 15.0) -> None:
        self.max_entries = max(1, int(max_entries))
        self.ttl_sec = float(ttl_sec)
        self._lock = threading.Lock()
        self._store: dict[str, tuple[float, int, str, list[tuple[str, str]], bytes]] = {}
        self.hits = 0
        self.misses = 0

    def get(self, key: str):
        now = time.monotonic()
        with self._lock:
            hit = self._store.get(key)
            if hit and (now - hit[0]) < self.ttl_sec:
                self.hits += 1
                return hit
            self.misses += 1
            return None

    def put(self, key: str, status: int, reason: str, headers: list[tuple[str, str]], data: bytes) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._store) >= self.max_entries and key not in self._store:
                oldest_k = min(self._store.items(), key=lambda kv: kv[1][0])[0]
                self._store.pop(oldest_k, None)
            self._store[key] = (now, status, reason, headers, data)

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {"entries": len(self._store), "max": self.max_entries, "hits": self.hits, "misses": self.misses}


class FlightRecorder:
    """SQLite WAL 持久化黑盒子飛行紀錄器（500 筆環形事件＋API 延遲 P95/P99 直方圖）。"""

    def __init__(self, db_path: Path, *, max_events: int = 500, err_log: Path | None = None) -> None:
        self._db_path = db_path
        self._max_events = max(50, int(max_events))
        self._err_log = err_log
        self._lock = threading.Lock()
        self._latencies: collections.deque[float] = collections.deque(maxlen=200)
        self._recent_cache: list[dict[str, Any]] = []
        self._cmd_ask_today: dict[str, int] = {"day": "", "count": 0}
        self._init_db()

    def _connect(self, *, init_wal: bool = False) -> sqlite3.Connection:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self._db_path), timeout=5.0, check_same_thread=False)
        if init_wal:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=NORMAL")
        return con

    def _init_db(self) -> None:
        with self._lock:
            con: sqlite3.Connection | None = None
            try:
                con = self._connect(init_wal=True)
                with con:
                    con.execute(
                        "CREATE TABLE IF NOT EXISTS flight_events ("
                        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                        "ts REAL NOT NULL, iso TEXT NOT NULL, "
                        "kind TEXT NOT NULL, summary TEXT NOT NULL, detail TEXT NOT NULL)"
                    )
            except Exception as exc:
                if self._err_log:
                    log_hub_error(self._err_log, "flight_recorder.init", exc)
            finally:
                if con is not None:
                    con.close()

    def record(self, kind: str, summary: str, detail: str = "") -> int:
        now = time.time()
        iso = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
        with self._lock:
            con: sqlite3.Connection | None = None
            try:
                con = self._connect()
                with con:
                    cur = con.execute(
                        "INSERT INTO flight_events (ts, iso, kind, summary, detail) VALUES (?, ?, ?, ?, ?)",
                        (now, iso, str(kind)[:40], str(summary)[:160], str(detail)[:600]),
                    )
                    row_id = int(cur.lastrowid or 0)
                    con.execute(
                        "DELETE FROM flight_events WHERE id <= (SELECT MAX(id) - ? FROM flight_events)",
                        (self._max_events,),
                    )
                    self._recent_cache.insert(0, {"id": row_id, "ts": now, "iso": iso, "kind": str(kind)[:40], "summary": str(summary)[:160], "detail": str(detail)[:600]})
                    if len(self._recent_cache) > self._max_events:
                        del self._recent_cache[self._max_events:]
                    return row_id
            except Exception as exc:
                if self._err_log:
                    log_hub_error(self._err_log, "flight_recorder.write", exc)
                return 0
            finally:
                if con is not None:
                    con.close()

    def recent(self, limit: int = 30) -> list[dict[str, Any]]:
        lim = max(1, min(200, int(limit)))
        with self._lock:
            if self._recent_cache:
                return list(self._recent_cache[:lim])
            con: sqlite3.Connection | None = None
            try:
                con = self._connect()
                rows = con.execute(
                    "SELECT id, ts, iso, kind, summary, detail FROM flight_events ORDER BY id DESC LIMIT ?",
                    (200,),
                ).fetchall()
                self._recent_cache = [
                    {"id": r[0], "ts": r[1], "iso": r[2], "kind": r[3], "summary": r[4], "detail": r[5]}
                    for r in rows
                ]
                return list(self._recent_cache[:lim])
            except Exception as exc:
                if self._err_log:
                    log_hub_error(self._err_log, "flight_recorder.read", exc)
                return []
            finally:
                if con is not None:
                    con.close()

    def record_latency(self, ms: float) -> None:
        with self._lock:
            self._latencies.append(max(0.0, float(ms)))

    def latency_stats(self) -> dict[str, float | int]:
        with self._lock:
            vals = sorted(self._latencies)
        if not vals:
            return {"samples": 0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0}
        n = len(vals)
        return {
            "samples": n,
            "p50_ms": round(vals[int(n * 0.50)], 2),
            "p95_ms": round(vals[min(n - 1, int(n * 0.95))], 2),
            "p99_ms": round(vals[min(n - 1, int(n * 0.99))], 2),
        }

    def bump_cmd_ask_count(self) -> int:
        day = time.strftime("%Y-%m-%d")
        with self._lock:
            if self._cmd_ask_today["day"] != day:
                self._cmd_ask_today = {"day": day, "count": 0}
            self._cmd_ask_today["count"] += 1
            return self._cmd_ask_today["count"]

    def cmd_ask_today(self) -> int:
        day = time.strftime("%Y-%m-%d")
        with self._lock:
            return self._cmd_ask_today["count"] if self._cmd_ask_today["day"] == day else 0

    def checkpoint_close(self) -> None:
        """關機前強制 WAL checkpoint 並關閉連線，確保零鎖檔且資料完整落盤。"""
        with self._lock:
            con: sqlite3.Connection | None = None
            try:
                con = self._connect()
                con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception as exc:
                if self._err_log:
                    log_hub_error(self._err_log, "flight_recorder.checkpoint", exc)
            finally:
                if con is not None:
                    con.close()


class EventBus:
    """輕量 SSE 即時事件匯流排（支援 Last-Event-ID 斷線續傳與多視窗廣播）。"""

    def __init__(self, history_size: int = 80) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._seq = 0
        self._history: collections.deque[tuple[int, str, dict[str, Any]]] = collections.deque(maxlen=history_size)

    def publish(self, event: str, data: dict[str, Any]) -> int:
        with self._cond:
            self._seq += 1
            eid = self._seq
            self._history.append((eid, event, dict(data)))
            self._cond.notify_all()
            return eid

    def replay_since(self, last_id: int) -> list[tuple[int, str, dict[str, Any]]]:
        with self._lock:
            return [item for item in self._history if item[0] > last_id]

    def wait_next(self, last_id: int, timeout: float = 15.0) -> list[tuple[int, str, dict[str, Any]]]:
        with self._cond:
            missed = [item for item in self._history if item[0] > last_id]
            if missed:
                return missed
            self._cond.wait(timeout=timeout)
            return [item for item in self._history if item[0] > last_id]


class CircuitBreaker:
    """斷路器（防止核心或外部任務無限重啟風暴拖垮電腦）。"""

    def __init__(self, max_attempts: int = 2, window_sec: float = 600.0) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.window_sec = float(window_sec)
        self._lock = threading.Lock()
        self._timestamps: collections.deque[float] = collections.deque()

    def allow(self) -> bool:
        now = time.monotonic()
        with self._lock:
            while self._timestamps and (now - self._timestamps[0]) > self.window_sec:
                self._timestamps.popleft()
            if len(self._timestamps) >= self.max_attempts:
                return False
            self._timestamps.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._timestamps.clear()


class RateLimiter:
    """API 防連點節流器（保護 DeepSeek API 額度，防止誤連點狂送）。"""

    def __init__(self, min_interval_sec: float = 2.0) -> None:
        self.min_interval_sec = float(min_interval_sec)
        self._lock = threading.Lock()
        self._last_ts = 0.0

    def try_acquire(self) -> tuple[bool, float]:
        now = time.monotonic()
        with self._lock:
            rem = self.min_interval_sec - (now - self._last_ts)
            if rem > 0:
                return False, round(rem, 1)
            self._last_ts = now
            return True, 0.0


def rotate_large_logs(log_dir: Path, *, max_bytes: int = 5 * 1024 * 1024, keep_bytes: int = 1024 * 1024) -> list[dict[str, Any]]:
    """安全輪替過大的純文字日誌（超過 max_bytes 時保留最新 keep_bytes 尾端，被鎖定時略過）。"""
    rotated: list[dict[str, Any]] = []
    if not log_dir.is_dir():
        return rotated
    for p in log_dir.glob("*.log"):
        if not p.is_file() or p.name.endswith(".prev.log"):
            continue
        try:
            sz = p.stat().st_size
            if sz <= max_bytes:
                continue
            with p.open("rb") as fp:
                fp.seek(max(0, sz - keep_bytes))
                tail = fp.read()
            nl = tail.find(b"\n")
            if 0 <= nl < 2048:
                tail = tail[nl + 1:]
            with p.open("r+b") as fp:
                fp.seek(0)
                fp.write(tail)
                fp.truncate()
            rotated.append({"file": p.name, "before_kb": round(sz / 1024, 1), "after_kb": round(len(tail) / 1024, 1)})
        except OSError:
            continue
    return rotated


def maintain_system_hygiene(home: Path) -> dict[str, Any]:
    """啟動時執行輕量工程衛生維護：輪替超大日誌 + 清理 24 小時前殘留暫存檔。"""
    rotated = rotate_large_logs(home / "核心" / "current" / "data" / "logs")
    cleaned_tmp = 0
    tmp_dir = home / "桌寵" / "_skydive_tmp"
    cutoff = time.time() - 86400
    if tmp_dir.is_dir():
        for f in tmp_dir.iterdir():
            try:
                if f.is_file() and f.stat().st_mtime < cutoff:
                    f.unlink()
                    cleaned_tmp += 1
            except OSError:
                pass
    return {"rotated_logs": rotated, "cleaned_tmp_files": cleaned_tmp, "checked_at": time.strftime("%Y-%m-%d %H:%M:%S")}


class TelemetrySampler:
    """執行緒安全分層硬體遙測：RAM/磁碟 5s 快取（零開銷 Win32）、GPU nvidia-smi 15s 快取。"""

    def __init__(self, err_log: Path | None = None, disk_anchor: str = "E:\\") -> None:
        self._lock = threading.Lock()
        self._err_log = err_log
        self._disk_anchor = disk_anchor
        self._ram_ts = 0.0
        self._gpu_ts = 0.0
        self._vram_used_mb = 0
        self._vram_total_mb = 0
        self._data: dict[str, Any] = {}

    def sample(self, active_game: str = "") -> dict[str, Any]:
        with self._lock:
            now = time.time()
            if now - self._ram_ts < 5.0 and self._data:
                out = dict(self._data)
                out["game_running"] = bool(active_game)
                out["game_name"] = active_game
                return out
            ram_pct = 0
            try:
                class _MEMSTAT(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                    ]
                ms = _MEMSTAT()
                ms.dwLength = ctypes.sizeof(_MEMSTAT)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
                    ram_pct = int(ms.dwMemoryLoad)
            except Exception as exc:
                if self._err_log:
                    log_hub_error(self._err_log, "telemetry.ram", exc)

            disk_free_gb = 0.0
            try:
                usage = shutil.disk_usage(self._disk_anchor)
                disk_free_gb = round(usage.free / (1024 ** 3), 1)
            except OSError as exc:
                if self._err_log:
                    log_hub_error(self._err_log, "telemetry.disk", exc)

            if now - self._gpu_ts >= 15.0:
                try:
                    r = subprocess.run(
                        ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
                        capture_output=True, text=True, timeout=2,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    if r.returncode == 0 and r.stdout.strip():
                        parts = [p.strip() for p in r.stdout.strip().splitlines()[0].split(",")]
                        if len(parts) >= 2:
                            self._vram_used_mb = int(float(parts[0]))
                            self._vram_total_mb = int(float(parts[1]))
                except Exception as exc:
                    if self._err_log:
                        log_hub_error(self._err_log, "telemetry.gpu", exc)
                self._gpu_ts = now

            self._data = {
                "ram_pct": ram_pct,
                "vram_used_gb": round(self._vram_used_mb / 1024.0, 1) if self._vram_used_mb else 0.0,
                "vram_total_gb": round(self._vram_total_mb / 1024.0, 1) if self._vram_total_mb else 0.0,
                "disk_free_gb": disk_free_gb,
                "game_running": bool(active_game),
                "game_name": active_game,
            }
            self._ram_ts = now
            return dict(self._data)
