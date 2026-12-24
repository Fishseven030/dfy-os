"""大肥魚 L0 契約層（SSOT — Single Source of Truth）。

集中定義全系統共用的路徑常數、Port、白名單與 TypedDict 狀態契約。
架構不變量：
- 本模組位於 Layer 0，嚴禁 import 任何 Layer 1 / Layer 2 模組（hub_radar / hub_video / hub_services / 大肥魚啟動管理中心）。
- 所有跨模組共用鍵名（如 RadarState.game_active）一律以本契約為準，杜絕字串拼錯。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import TypedDict

# === 核心目錄與埠號常數（同時相容本機完整版與 GitHub 開源版目錄結構） ===
HERE = Path(__file__).resolve().parent
_DEFAULT_HOME = HERE.parents[1] if (HERE.name == "hub" and HERE.parent.name == "src") else HERE.parent
HOME = Path(os.environ.get("DFY_HOME") or _DEFAULT_HOME)


def _pick_existing(primary: Path, *fallbacks: Path) -> Path:
    for p in (primary, *fallbacks):
        if p.exists():
            return p
    return primary


EXTRA_REPOS: tuple[Path, ...] = tuple(
    p for p in (HOME.parent / "工具啟動中心",) if p != HOME and p.exists()
)
DATA_DIR = (HOME / "核心" / "current" / "data") if (HOME / "核心").is_dir() else (HOME / "data")
LOGS_DIR = DATA_DIR / "logs"

CORE_HOST = os.environ.get("DFY_CORE_HOST") or "127.0.0.1"
CORE_PORT = int(os.environ.get("DFY_CORE_PORT") or 18765)
HUB_HOST = os.environ.get("DFY_HUB_HOST") or "127.0.0.1"
HUB_PORT = int(os.environ.get("DFY_HUB_PORT") or 18766)
QWEN4_PORT = 18900

# === 關鍵狀態與設定檔路徑（SSOT） ===
VRAM_MODE_FILE = DATA_DIR / "vram-mode.json"
SCREEN_TIME_FILE = DATA_DIR / "screen-time.json"
OBSERVER_SUMMARY_FILE = DATA_DIR / "recent-activity-summary.json"
LOCAL_BRAIN_FILE = DATA_DIR / "local-brain.json"
DESKTOP_TOKEN_FILE = DATA_DIR / "desktop.token"
HUB_STATE_DB = DATA_DIR / "hub_state.sqlite"
HUB_ERR_LOG = LOGS_DIR / "hub_errors.log"

EDGE_PROFILE_DIR = DATA_DIR / "hub_edge_profile" if not (HERE / "hub_edge_profile").exists() else (HERE / "hub_edge_profile")
HUB_HTML_FILE = _pick_existing(HERE / "hub_ui.html", HERE.parent / "ui" / "hub_ui.html")
OBSIDIAN_TOKENS_FILE = _pick_existing(HERE / "obsidian_tokens.css", HERE.parent / "ui" / "obsidian_tokens.css")

BRIEFING_DIR = _pick_existing(HOME / "工作外掛" / "briefing_worker", HERE.parent / "plugins" / "briefing")
BRIEFING_SCRIPT = BRIEFING_DIR / "daily_briefing.py"
BRIEFING_JSON = BRIEFING_DIR / "runtime" / "briefing_latest.json"

VIDEO_DIR = HOME / "工作外掛" / "video_editor"
VIDEO_SCRIPT = VIDEO_DIR / "auto_cut.py"
VIDEO_WATCH_SCRIPT = VIDEO_DIR / "watch_inbox.py"
VIDEO_WATCH_PID = VIDEO_DIR / "runtime" / "watch.pid"
VIDEO_WATCH_STATUS = VIDEO_DIR / "runtime" / "watch_status.json"
VIDEO_PROGRESS_FILE = VIDEO_DIR / "runtime" / "progress.json"

STUDIO_ROOT = Path(os.environ.get("DFY_VIDEO_STUDIO") or (Path(HOME.anchor or str(HOME)) / "大肥魚剪片工作室"))
VIDEO_INBOX_DIR = STUDIO_ROOT / "待剪原檔"
VIDEO_OUT_DIR = STUDIO_ROOT / "成品輸出"
VIDEO_BGM_DIR = STUDIO_ROOT / "配樂庫"
VIDEO_SFX_DIR = STUDIO_ROOT / "音效庫"

QWEN4_DIR = HOME / "安裝工具" / "qwen4_brain"
QWEN4_PID_FILE = DATA_DIR / "qwen4_strata.pid"
DST_DIR = HOME / "遊戲夥伴" / "飢荒"
LORDS_DIR = HOME / "工作外掛" / "example_plugin_bot"

ALLOWED_VIDEO_EXTS = frozenset({".mp4", ".mkv", ".mov", ".ts", ".flv", ".avi", ".webm"})
ALLOWED_VRAM_MODES = frozenset({"voice_first", "game_yield", "offline_coexist", "night_workshop"})


class RadarState(TypedDict):
    """遊戲讓路事件雷達狀態契約（全系統唯一鍵名來源）。"""
    game_active: str
    prev_mode: str
    last_event: str


class TelemetrySnapshot(TypedDict):
    """環境硬體遙測快照契約。"""
    ram_pct: int
    vram_used_gb: float
    vram_total_gb: float
    disk_free_gb: float
    game_running: bool
    game_name: str


class FlightEvent(TypedDict):
    """黑盒子飛行紀錄器單筆事件契約。"""
    id: int
    ts: float
    iso: str
    kind: str
    summary: str
    detail: str
