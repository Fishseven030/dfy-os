r"""大肥魚共用路徑（P0 可攜）：根目錄＝這個檔案的上一層，或環境變數 DFY_HOME。

整套搬到別的資料夾／別台電腦（例如 D:\DaFeiYu）不用改程式。
外部工具（語音 runtime 與模型、ffmpeg、adb）預設都在 安裝工具（11-24 起不再借用 AI劇）；要放別處寫在 設定\paths.json。
找不到就由呼叫端降級。只用標準函式庫（語音 runtime 的 Python 也能 import）。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

HOME = Path(os.environ.get("DFY_HOME") or Path(__file__).resolve().parents[1])
CONFIG = HOME / "設定" / "paths.json"


def _config() -> dict:
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def tool(name: str, default: Path) -> Path:
    """設定檔有寫且存在就用設定的；否則用預設（可能不存在，由呼叫端檢查）。"""
    value = _config().get(name)
    if value and Path(value).exists():
        return Path(value)
    return default


CORE = HOME / "核心" / "current"
DATA = CORE / "data"
GATEWAY_TOKEN = DATA / "gateway.token"   # 只給程式用，不印出
DESKTOP_TOKEN = DATA / "desktop.token"   # 0.5.39：電腦聊天視窗讀 /v1/dafeiyu/recent 專用（核心產生；只給程式用，不印出）
PET = HOME / "桌寵"
VOICE = HOME / "角色素材" / "聲線"
TOOLS = HOME / "安裝工具"
TTS_PYTHON = tool("tts_python", TOOLS / "tts_runtime" / "Scripts" / "python.exe")
TTS_MODEL = tool("tts_model", TOOLS / "models" / "Qwen3-TTS-1.7B-Base")
FFMPEG = tool("ffmpeg", TOOLS / "ffmpeg" / "ffmpeg.exe")
ADB = tool("adb", TOOLS / "platform-tools" / "adb.exe")
OPENCC = tool("opencc", TOOLS / "py_opencc")
JDK = tool("jdk", TOOLS / "jdk17")

# 11-25（排程 #68b 環境獨立）：大肥魚自己的 Python（安裝工具\python311 是本體，兩個 venv 各放自己要的套件）。
#   PY_CORE：核心（只用標準函式庫；cryptography 等由核心自己 third_party 已核對雜湊的那份載入）
#   PY_PET ：桌寵、聊天視窗、看守、手機守護、學習程式（numpy、Pillow）
# 找不到私用的才退回系統 Python（C:\Program Files\Python311），而且 PY_FALLBACK 會列出是哪幾個退回了
# （健康頁標黃、獨立性檢查列在「還在外面」）。不會默默用系統的。
SYSTEM_PYTHON_DIR = Path(os.environ.get("ProgramFiles") or r"C:\Program Files") / "Python311"   # 退路
PY_BASE = TOOLS / "python311"


def _python(venv: str, windowed: bool) -> tuple[Path, bool]:
    name = "pythonw.exe" if windowed else "python.exe"
    own = TOOLS / venv / "Scripts" / name
    if own.is_file() and (TOOLS / venv / "pyvenv.cfg").is_file():
        return own, False
    return SYSTEM_PYTHON_DIR / name, True


PY_CORE, _core_fb = _python("venv_core", False)
PY_CORE_W, _ = _python("venv_core", True)
PY_PET, _pet_fb = _python("venv_pet", False)
PY_PET_W, _ = _python("venv_pet", True)
PY_FALLBACK = [k for k, fb in (("core", _core_fb), ("pet", _pet_fb)) if fb]
