"""大肥魚 Skydive 螢幕伴隨指揮模式（Windows 單實例版 v1.0）。

借鑑 OpenAI Skydive 人機互動理念，專為 Windows 本機與大肥魚系統打造：
1. 全域快捷鍵 Ctrl + Alt + Space：在任何視窗上方瞬間喚出懸浮指揮條，直接下達指令。
2. 透明穿透螢幕標註層（WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST）：
   在螢幕任意座標畫出高對比焦點框與氣泡指引，完全不擋滑鼠點擊。
3. 最高主控權安全煞車（Kill Switch）：
   - 連按兩下 Esc（600ms 內）立即中止所有螢幕操作並清除標註。
   - 執行自動點擊前偵測滑鼠位移 > 35px 立刻自動暫停讓出控制權。
4. 雙模整合：
   - 直接呼叫大肥魚實戰助手（今日簡報／電腦狀態／最新剪片解說／待辦清單），0 延遲秒回。
   - 「指給我看：...」／「幫我點：...」：截取目前螢幕交由本機 MiniCPM-V（若已啟動）定位目標座標，
     先在螢幕透明層畫框標示，確認模式才執行精準點擊（絕不自動偷啟本機大模型）。
"""
from __future__ import annotations

import atexit
import base64
import ctypes
from ctypes import wintypes
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.request
from pathlib import Path
from typing import Any

from PIL import ImageGrab

HOME = Path(os.environ.get("DFY_HOME") or Path(__file__).resolve().parents[1])
CORE_SRC = HOME / "核心" / "current" / "src"
DATA_DIR = HOME / "核心" / "current" / "data"
if str(CORE_SRC) not in sys.path:
    sys.path.insert(0, str(CORE_SRC))

LOCAL_VLM_URL = "http://127.0.0.1:18901/v1/chat/completions"


def _resolve_node_host() -> str:
    """支援雙機主從模式：可透過 DFY_REMOTE_HOST 或 data/remote-node.json 指向舊筆電 24/7 區網 IP（預設本機 127.0.0.1）。"""
    env_h = (os.environ.get("DFY_REMOTE_HOST") or "").strip()
    if env_h:
        return env_h
    cfg = DATA_DIR / "remote-node.json"
    if cfg.is_file():
        try:
            doc = json.loads(cfg.read_text(encoding="utf-8-sig"))
            h = str(doc.get("host") or "").strip()
            if h:
                return h
        except Exception:
            pass
    return "127.0.0.1"


_NODE_HOST = _resolve_node_host()
CORE_BASE_URL = f"http://{_NODE_HOST}:18765"
HUB_BASE_URL = f"http://{_NODE_HOST}:18766"

# Windows API 常數
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
VK_SPACE = 0x20
VK_ESCAPE = 0x1B
WM_HOTKEY = 0x0312
HOTKEY_ID_TOGGLE = 1001

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def _get_cursor_pos() -> tuple[int, int]:
    pt = _POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def _click_at(x: int, y: int) -> None:
    u32 = ctypes.windll.user32
    u32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    u32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.04)
    u32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


def _vlm_running() -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:18901/health", timeout=0.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _ask_dafeiyu_core(prompt: str) -> str | None:
    """透過本機 desktop.token 向大肥魚核心（127.0.0.1:18765）發起私人對話。"""
    tok_file = DATA_DIR / "desktop.token"
    if not tok_file.is_file():
        return None
    try:
        token = tok_file.read_text(encoding="utf-8").strip()
        if not token:
            return None
        payload = {
            "model": "dafeiyu",
            "messages": [{"role": "user", "content": prompt}],
            "user": "desktop-chat",
        }
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(
            f"{CORE_BASE_URL}/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
            method="POST",
        )
        with opener.open(req, timeout=25.0) as resp:
            body = json.loads(resp.read(128 * 1024).decode("utf-8"))
        msg = (body.get("choices") or [{}])[0].get("message") or {}
        txt = str(msg.get("content") or "").strip()
        return txt or None
    except Exception:
        return None


class _VisionWorkerClient:
    """常駐背景 Windows UIA ＋ Windows 11 原生離線 OCR 通道（零子行程啟動延遲、0 VRAM）。"""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._ocr_ok = False
        self._ocr_seq = 0
        self._tmp_dir = HOME / "桌寵" / "_skydive_tmp"
        self._tmp_dir.mkdir(parents=True, exist_ok=True)

    def _ensure(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        ps1 = Path(__file__).resolve().parent / "skydive_vision_worker.ps1"
        if not ps1.is_file():
            return False
        try:
            self._proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            ready_line = self._proc.stdout.readline() if self._proc.stdout else ""
            doc = json.loads(ready_line) if ready_line.strip().startswith("{") else {}
            self._ocr_ok = bool(doc.get("ocr"))
            return bool(doc.get("ready"))
        except Exception:
            self._proc = None
            return False

    def request(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if not self._ensure() or not self._proc or not self._proc.stdin or not self._proc.stdout:
                return {"ok": False, "error": "worker_unavailable"}
            try:
                self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                self._proc.stdin.flush()
                line = self._proc.stdout.readline()
                if line and line.strip().startswith("{"):
                    return json.loads(line)
            except Exception as exc:
                self._proc = None
                return {"ok": False, "error": str(exc)}
            return {"ok": False, "error": "empty_response"}

    def locate_uia(self, goal: str) -> dict[str, Any]:
        return self.request({"op": "uia", "goal": goal})

    def snapshot_uia(self, limit: int = 60) -> dict[str, Any]:
        """Windows-MCP 風格結構化 UIA 快照：回傳前景視窗可互動元件編號清單（0 VRAM）。"""
        return self.request({"op": "snapshot", "limit": int(limit)})

    def locate_ocr(self, goal: str) -> dict[str, Any]:
        img = ImageGrab.grab()
        self._ocr_seq = (self._ocr_seq + 1) % 4
        tmp_p = self._tmp_dir / f"ocr_{self._ocr_seq}.png"
        # 保留原生解析度（不縮圖），繁體中文細字辨識率大幅提升
        img.save(tmp_p, format="PNG")
        return self.request({"op": "ocr", "goal": goal, "img": str(tmp_p), "sx": 1.0, "sy": 1.0})

    def close(self) -> None:
        """關閉常駐視覺 worker 子行程，杜絕孤兒 PowerShell 進程殘留。"""
        with self._lock:
            p = self._proc
            self._proc = None
        if p is not None:
            for pipe in (p.stdin, p.stdout):
                try:
                    if pipe:
                        pipe.close()
                except Exception:
                    pass
            try:
                p.terminate()
                p.wait(timeout=1.5)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    def read_screen(self) -> dict[str, Any]:
        """擷取目前螢幕並以 Windows 11 原生離線 OCR 讀取完整畫面文字（0 VRAM）。"""
        img = ImageGrab.grab()
        self._ocr_seq = (self._ocr_seq + 1) % 4
        tmp_p = self._tmp_dir / f"ocr_{self._ocr_seq}.png"
        img.save(tmp_p, format="PNG")
        return self.request({"op": "read_screen", "img": str(tmp_p)})


class _AsrWorkerClient:
    """常駐離線語音辨識通道（延遲載入 faster-whisper，首次使用後常駐記憶體，後續秒回）。"""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()

    def _ensure(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        tts_py = HOME / "安裝工具" / "tts_runtime" / "Scripts" / "python.exe"
        worker = Path(__file__).resolve().parent / "skydive_asr_worker.py"
        if not tts_py.is_file() or not worker.is_file():
            return False
        try:
            self._proc = subprocess.Popen(
                [str(tts_py), "-X", "utf8", "-B", str(worker)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            ready = self._proc.stdout.readline() if self._proc.stdout else ""
            return bool(ready and json.loads(ready).get("ready"))
        except Exception:
            self._proc = None
            return False

    def transcribe(self, wav_path: Path) -> str:
        with self._lock:
            if not self._ensure() or not self._proc or not self._proc.stdin or not self._proc.stdout:
                return ""
            try:
                self._proc.stdin.write(json.dumps({"op": "transcribe", "wav": str(wav_path)}, ensure_ascii=False) + "\n")
                self._proc.stdin.flush()
                line = self._proc.stdout.readline()
                if not line:
                    self._proc = None
                    return ""
                doc = json.loads(line)
                return str(doc.get("text") or "").strip() if doc.get("ok") else ""
            except Exception:
                self._proc = None
                return ""


    def close(self) -> None:
        """關閉常駐語音辨識子行程，避免退出時殘留 Whisper 進程。"""
        with self._lock:
            p = self._proc
            self._proc = None
        if p is not None:
            for pipe in (p.stdin, p.stdout):
                try:
                    if pipe:
                        pipe.close()
                except Exception:
                    pass
            try:
                p.terminate()
                p.wait(timeout=1.5)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass


_ASR_WORKER = _AsrWorkerClient()
_VISION_WORKER = _VisionWorkerClient()


def _cleanup_workers() -> None:
    _ASR_WORKER.close()
    _VISION_WORKER.close()


atexit.register(_cleanup_workers)


def _read_current_screen_text() -> dict[str, Any]:
    return _VISION_WORKER.read_screen()


# 敏感動作關鍵字：自動點擊模式遇到此類按鈕一律拒絕自動點擊，改為僅畫框請使用者手動確認
_DANGEROUS_UI_KEYWORDS = (
    "刪除", "永久刪除", "移除", "清除全部", "格式化", "重設", "卸載", "解除安裝",
    "付款", "結帳", "轉帳", "下單", "購買", "確認送出", "Delete", "Remove", "Format", "Purchase", "Pay",
)


def is_sensitive_ui_label(label: str) -> bool:
    low = (label or "").lower()
    return any(k.lower() in low for k in _DANGEROUS_UI_KEYWORDS)


_SECRET_PAT = re.compile(r"(?i)(?:sk-[a-z0-9_-]{16,}|ghp_[a-z0-9]{20,}|AIza[0-9A-Za-z_-]{20,}|Bearer\s+[A-Za-z0-9._-]{16,})")


def redact_secrets(text: str) -> str:
    """送往外部大腦前自動遮罩敏感金鑰／Token，防止剪貼簿副駕駛誤洩密鑰。"""
    return _SECRET_PAT.sub("[REDACTED_SECRET]", str(text or ""))


def classify_clipboard_intent(text: str) -> tuple[str, str] | None:
    """原創武器 2（零摩擦剪貼簿感知氣泡）：純本機規則辨識剪貼簿意圖（絕不自動上傳，點了才觸發）。"""
    s = (text or "").strip()
    if len(s) < 12 or len(s) > 4000:
        return None
    if (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
        try:
            json.loads(s)
            if "\n" not in s and len(s) >= 24:
                return ("json_pretty", "✨ 本機一鍵美化 JSON")
        except Exception:
            pass
    if re.search(r"Traceback \(most recent call last\)|(?:Error|Exception|JSONDecodeError|SyntaxError|TypeError|ValueError):", s):
        return ("debug", "🔧 3 秒解這個報錯")
    if re.fullmatch(r"https?://[^\s]+", s):
        return ("ingest", "📚 一鍵收進知識庫")
    ascii_letters = sum(1 for ch in s if "a" <= ch.lower() <= "z")
    cjk_chars = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")
    if len(s) >= 48 and ascii_letters >= 30 and cjk_chars < 6 and (ascii_letters / max(1, len(s))) > 0.52:
        return ("translate", "🌐 3 秒翻譯並回貼")
    return None


def format_uia_snapshot_for_llm(snap: dict[str, Any]) -> str:
    """將 UIA 結構化快照壓縮為極精簡的編號清單，讓純文字 DeepSeek 0 顯存看懂整個視窗。"""
    win = str(snap.get("window") or "未知視窗")[:80]
    elems = snap.get("elements") or []
    lines = [f"目前前景視窗：{win}（共 {len(elems)} 個可互動元件）"]
    for el in elems[:60]:
        lines.append(f"[{el.get('id')}] {el.get('type')} \"{el.get('name')}\" ({el.get('x')},{el.get('y')})")
    return "\n".join(lines)


def parse_uia_plan_json(raw: str, elements: list[dict[str, Any]], *, max_steps: int = 4) -> dict[str, Any]:
    """嚴格解析 LLM 回傳的 UIA 編號計畫，只接受快照內真實存在的 id（防座標幻覺）。"""
    by_id = {int(e["id"]): e for e in elements if isinstance(e, dict) and "id" in e}
    m = re.search(r"\{[\s\S]*\}", raw or "")
    if not m:
        return {"ok": False, "error": "核心未回傳有效 JSON 步驟", "steps": []}
    try:
        doc = json.loads(m.group(0))
    except Exception:
        return {"ok": False, "error": "JSON 解析失敗", "steps": []}
    summary = str(doc.get("summary") or "").strip()[:160]
    raw_steps = doc.get("steps") if isinstance(doc.get("steps"), list) else []
    if not raw_steps and "id" in doc:
        raw_steps = [{"id": doc.get("id"), "note": doc.get("note") or summary}]
    resolved: list[dict[str, Any]] = []
    for st in raw_steps[:max_steps]:
        if not isinstance(st, dict):
            continue
        try:
            eid = int(st.get("id"))
        except Exception:
            continue
        el = by_id.get(eid)
        if not el:
            continue
        resolved.append({
            "id": eid,
            "x": int(el["x"]),
            "y": int(el["y"]),
            "w": max(36, int(el.get("w") or 80)),
            "h": max(26, int(el.get("h") or 34)),
            "name": str(el.get("name") or ""),
            "type": str(el.get("type") or ""),
            "note": str(st.get("note") or el.get("name") or "")[:36],
            "sensitive": is_sensitive_ui_label(str(el.get("name") or "")),
        })
    if not resolved:
        return {"ok": False, "error": summary or "目前視窗找不到對應目標元件", "steps": []}
    return {"ok": True, "summary": summary, "steps": resolved}


def plan_uia_steps_with_core(goal: str, snap: dict[str, Any], *, max_steps: int = 4) -> dict[str, Any]:
    """將結構化 UIA 快照交給 18765 DeepSeek 核心，產出精準元件編號導引步驟。"""
    elems = snap.get("elements") or []
    if not elems:
        return {"ok": False, "error": "目前前景視窗沒有可辨識的 UIA 互動元件", "steps": []}
    snap_txt = format_uia_snapshot_for_llm(snap)
    prompt = (
        "你是 Windows 桌面導引助手。以下是我目前前景視窗的 UIA 可互動元件編號清單：\n"
        f"{snap_txt}\n\n"
        f"我的目標：{goal}\n"
        f"請只從上述編號中挑選最相關的 1~{max_steps} 個元件順序，嚴格只輸出單一 JSON（不要加任何多餘說明或 markdown）：\n"
        '{"summary":"一句話總結操作路徑","steps":[{"id":編號,"note":"12字內動作說明"}]}'
    )
    raw = _ask_dafeiyu_core(prompt)
    if not raw:
        return {"ok": False, "error": "連不上大肥魚核心（18765）", "steps": []}
    return parse_uia_plan_json(raw, elems, max_steps=max_steps)


def locate_target_via_uia(goal: str) -> dict[str, Any]:
    """躍遷 2（常駐版）：Windows 原生 UIA 精準定位（零子行程延遲、0 VRAM）。"""
    return _VISION_WORKER.locate_uia(goal)


def locate_target_via_ocr(goal: str) -> dict[str, Any]:
    """十倍進化：Windows 11 原生離線 OCR 全螢幕文字座標定位（通殺瀏覽器／Electron／遊戲設定，0 VRAM）。"""
    return _VISION_WORKER.locate_ocr(goal)


def locate_target_on_screen(goal: str) -> dict[str, Any]:
    """三級火箭混合定位：
    1. 常駐 Windows UIA（~20ms、0 VRAM）
    2. 常駐 Windows 11 原生離線 OCR（~100ms、0 VRAM，通殺所有軟體畫面文字）
    3. 已啟動的本機 MiniCPM-V 視覺模型（處理無文字純圖示按鈕；絕不自動偷啟）
    """
    uia = locate_target_via_uia(goal)
    if uia.get("ok"):
        return uia
    ocr = locate_target_via_ocr(goal)
    if ocr.get("ok"):
        return ocr
    if not _vlm_running():
        samples = ocr.get("samples") or []
        hint = f"（畫面上掃到的文字範例：{'、'.join(samples[:5])}）" if samples else ""
        return {
            "ok": False,
            "error": f"UIA 與 Windows 離線 OCR 皆未找到「{goal}」{hint}",
        }
    img = ImageGrab.grab()
    sw, sh = img.size
    thumb = img.copy()
    thumb.thumbnail((1280, 720))
    buf = io.BytesIO()
    thumb.save(buf, format="JPEG", quality=80)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    prompt = (
        f"使用者想在這個 Windows 螢幕上找到：「{goal}」。\n"
        "請輸出目標按鈕或區域的歸一化座標（0~1000，左上角 0,0，右下角 1000,1000）。\n"
        '只輸出單行純JSON：{"found":true,"x":500,"y":500,"w":120,"h":48,"label":"簡短說明"}'
    )
    payload = {
        "model": "MiniCPM-V-4.6",
        "max_tokens": 180,
        "temperature": 0.05,
        "chat_template_kwargs": {"enable_thinking": False},
        "messages": [{
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                {"type": "text", "text": prompt},
            ],
        }],
    }
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(
            LOCAL_VLM_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req, timeout=20.0) as resp:
            body = json.loads(resp.read(128 * 1024).decode("utf-8"))
        msg = (body.get("choices") or [{}])[0].get("message") or {}
        content = str(msg.get("content") or "")
        m = re.search(r"\{.*?\}", content, re.S)
        if not m:
            return {"ok": False, "error": "視覺模型未回傳有效座標"}
        doc = json.loads(m.group(0))
        if not doc.get("found"):
            return {"ok": False, "error": f"畫面上找不到「{goal}」"}
        cx = int(max(0, min(1000, float(doc.get("x", 500)))) / 1000.0 * sw)
        cy = int(max(0, min(1000, float(doc.get("y", 500)))) / 1000.0 * sh)
        bw = max(60, int(max(20, min(600, float(doc.get("w", 140)))) / 1000.0 * sw))
        bh = max(36, int(max(20, min(400, float(doc.get("h", 54)))) / 1000.0 * sh))
        return {"ok": True, "x": cx, "y": cy, "w": bw, "h": bh, "label": str(doc.get("label") or goal)[:36]}
    except Exception as exc:
        return {"ok": False, "error": f"視覺定位逾時或失敗：{exc}"}


class AnnotationOverlay:
    """全螢幕 100% 透明、滑鼠完全可穿透的視覺標註層（Skydive 風格畫框與氣泡）。"""

    TRANS_COLOR = "#010101"

    def __init__(self, master: tk.Tk) -> None:
        self.master = master
        self.win = tk.Toplevel(master)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.attributes("-transparentcolor", self.TRANS_COLOR)
        sw = master.winfo_screenwidth()
        sh = master.winfo_screenheight()
        self.win.geometry(f"{sw}x{sh}+0+0")
        self.win.configure(bg=self.TRANS_COLOR)
        self.canvas = tk.Canvas(self.win, bg=self.TRANS_COLOR, highlightthickness=0, width=sw, height=sh)
        self.canvas.pack(fill="both", expand=True)
        self._apply_click_through()
        self.win.withdraw()
        self._clear_job: str | None = None

    def _apply_click_through(self) -> None:
        self.win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(self.win.winfo_id()) or self.win.winfo_id()
        style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        ctypes.windll.user32.SetWindowLongW(
            hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW
        )

    def show_callout(self, cx: int, cy: int, w: int, h: int, label: str, *, duration_ms: int = 4500, color: str = "#7c6af6") -> None:
        self.canvas.delete("all")
        x1, y1 = max(6, cx - w // 2), max(6, cy - h // 2)
        x2, y2 = x1 + w, y1 + h
        # 外光暈＋主焦點框＋中心準星
        self.canvas.create_rectangle(x1 - 3, y1 - 3, x2 + 3, y2 + 3, outline="#38bdf8", width=2)
        self.canvas.create_rectangle(x1, y1, x2, y2, outline=color, width=3)
        self.canvas.create_oval(cx - 5, cy - 5, cx + 5, cy + 5, fill="#f43f5e", outline="#ffffff", width=1)
        # 氣泡標籤
        ty = y1 - 34 if y1 > 46 else y2 + 10
        tag_w = max(140, min(380, len(label) * 14 + 34))
        self.canvas.create_rectangle(x1, ty, x1 + tag_w, ty + 28, fill="#141826", outline=color, width=2)
        self.canvas.create_text(
            x1 + 12, ty + 14, anchor="w", text=f"🐟 {label}",
            fill="#f8fafc", font=("Microsoft JhengHei UI", 10, "bold"),
        )
        self.win.deiconify()
        self.win.lift()
        if self._clear_job:
            self.master.after_cancel(self._clear_job)
        self._clear_job = self.master.after(duration_ms, self.clear)

    def show_multi_callouts(self, steps: list[dict[str, Any]], *, duration_ms: int = 6500) -> None:
        """一次在透明穿透層畫出多步編號焦點框（①②③），教學導引不擋滑鼠點擊。"""
        self.canvas.delete("all")
        palette = ["#818cf8", "#34d399", "#fbbf24", "#f472b6"]
        for idx, st in enumerate(steps[:4]):
            cx, cy = int(st["x"]), int(st["y"])
            w, h = max(36, int(st.get("w") or 80)), max(26, int(st.get("h") or 34))
            color = palette[idx % len(palette)]
            x1, y1 = max(6, cx - w // 2), max(6, cy - h // 2)
            x2, y2 = x1 + w, y1 + h
            self.canvas.create_rectangle(x1 - 2, y1 - 2, x2 + 2, y2 + 2, outline="#38bdf8", width=1)
            self.canvas.create_rectangle(x1, y1, x2, y2, outline=color, width=3)
            label = f"#{idx + 1} {st.get('note') or st.get('name') or ''}"[:34]
            ty = y1 - 32 if y1 > 44 else y2 + 8
            tag_w = max(120, min(360, len(label) * 14 + 28))
            self.canvas.create_rectangle(x1, ty, x1 + tag_w, ty + 26, fill="#141826", outline=color, width=2)
            self.canvas.create_text(
                x1 + 10, ty + 13, anchor="w", text=label,
                fill="#f8fafc", font=("Microsoft JhengHei UI", 9, "bold"),
            )
        self.win.deiconify()
        self.win.lift()
        if self._clear_job:
            self.master.after_cancel(self._clear_job)
        self._clear_job = self.master.after(duration_ms, self.clear)

    def clear(self) -> None:
        self.canvas.delete("all")
        self.win.withdraw()
        self._clear_job = None


class SkydiveApp:
    def __init__(self) -> None:
        self.root = tk.Tk()
        if os.name == "nt":
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)  # Per-Monitor DPI Aware（高分屏文字銳利不糊）
            except Exception:
                pass
        self.root.title("大肥魚 · 浮影指揮條 (DFY Glance HUD)")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        try:
            self.root.attributes("-alpha", 0.96)
        except Exception:
            pass
        self.root.configure(bg="#09090b")
        self.stop_event = threading.Event()
        self.last_esc_ts = 0.0
        self.visible = False
        self._cmd_history: list[str] = []
        self._hist_idx: int = -1

        # 實戰助手引擎（免開大腦也能秒答所有 L1 系統／剪片／待辦指令）
        try:
            from dafeiyu.assistant_tools import AssistantToolkit
            self.toolkit = AssistantToolkit(DATA_DIR)
        except Exception:
            self.toolkit = None

        self.overlay = AnnotationOverlay(self.root)
        self._build_bar()
        self._build_passive_pill()
        self._start_hotkey_and_esc_watcher()
        self._last_clip_seen = ""
        self.root.after(2200, self._poll_clipboard_passive)

    def _build_passive_pill(self) -> None:
        """螢幕右下角極簡零摩擦剪貼簿感知小膠囊（不搶焦點、3.5 秒自動淡出、遊戲模式靜音）。"""
        self._pill_win = tk.Toplevel(self.root)
        self._pill_win.overrideredirect(True)
        self._pill_win.attributes("-topmost", True)
        try:
            self._pill_win.attributes("-alpha", 0.95)
        except Exception:
            pass
        self._pill_win.configure(bg="#09090b")
        self._pill_mode = ""
        pill_frame = tk.Frame(
            self._pill_win, bg="#101014",
            highlightthickness=1, highlightbackground="#818cf8",
        )
        pill_frame.pack(fill="both", expand=True)
        self._pill_btn = tk.Button(
            pill_frame, text="", command=self._on_passive_pill_click,
            bg="#16161b", fg="#f4f4f5",
            activebackground="#818cf8", activeforeground="#09090b",
            bd=0, padx=16, pady=9, cursor="hand2",
            font=("Microsoft JhengHei UI", 9, "bold"),
        )
        self._pill_btn.pack(fill="both", expand=True)
        self._pill_win.withdraw()
        self._pill_hide_job: str | None = None

    def _is_game_yield(self) -> bool:
        try:
            doc = json.loads((DATA_DIR / "vram-mode.json").read_text(encoding="utf-8-sig"))
            return isinstance(doc, dict) and doc.get("mode") == "game_yield"
        except Exception:
            return False

    def _poll_clipboard_passive(self) -> None:
        try:
            if not self.visible and not self._is_game_yield():
                clip = self.root.clipboard_get().strip()
                if clip and clip != self._last_clip_seen:
                    self._last_clip_seen = clip
                    hit = classify_clipboard_intent(clip)
                    if hit:
                        mode, label = hit
                        self._pill_mode = mode
                        self._pill_btn.configure(text=f"🐟 {label}")
                        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
                        self._pill_win.geometry(f"+{sw - 220}+{sh - 104}")
                        self._pill_win.deiconify()
                        self._pill_win.lift()
                        if self._pill_hide_job:
                            self.root.after_cancel(self._pill_hide_job)
                        self._pill_hide_job = self.root.after(3500, self._pill_win.withdraw)
        except Exception:
            pass
        self.root.after(1400, self._poll_clipboard_passive)

    def _on_passive_pill_click(self) -> None:
        self._pill_win.withdraw()
        mode = self._pill_mode
        if mode == "json_pretty":
            try:
                pretty = json.dumps(json.loads(self._last_clip_seen), ensure_ascii=False, indent=2)
                self.root.clipboard_clear()
                self.root.clipboard_append(pretty)
                self._last_clip_seen = pretty
                self.show_bar()
                self.reply_lbl.configure(text="✨ 已在本機 0 延遲美化 JSON 並寫回剪貼簿（直接 Ctrl+V）", fg="#34d399")
            except Exception as exc:
                self.show_bar()
                self.reply_lbl.configure(text=f"JSON 解析失敗：{exc}", fg="#fbbf24")
            return
        if mode == "ingest":
            self.show_bar()
            self.reply_lbl.configure(text="📚 正在收進私人知識庫…", fg="#a5b4fc")

            def _do_ingest() -> None:
                try:
                    clip = self._last_clip_seen
                    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                    req = urllib.request.Request(
                        f"{HUB_BASE_URL}/_hub/api/weapons/ingest",
                        data=json.dumps({"source": clip}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with opener.open(req, timeout=12.0) as r:
                        d = json.loads(r.read().decode("utf-8"))
                    msg = f"✅ 已收藏進知識庫：《{(d.get('entry') or {}).get('title', '筆記')}》（共 {d.get('total_notes', 0)} 筆）" if d.get("ok") else str(d.get("error"))
                    self.root.after(0, lambda: self.reply_lbl.configure(text=msg[:220], fg="#34d399" if d.get("ok") else "#fbbf24"))
                except Exception as exc:
                    self.root.after(0, lambda: self.reply_lbl.configure(text=f"收藏失敗：{exc}", fg="#fbbf24"))

            threading.Thread(target=_do_ingest, daemon=True).start()
        elif mode in ("debug", "translate"):
            self.show_bar()
            self.run_clipboard_copilot(mode)

    def _build_bar(self) -> None:
        sw = self.root.winfo_screenwidth()
        bar_w = 768
        x = (sw - bar_w) // 2
        self.root.geometry(f"{bar_w}x194+{x}+52")

        outer = tk.Frame(self.root, bg="#09090b", highlightbackground="#272730", highlightthickness=1)
        outer.pack(fill="both", expand=True)

        # 頂部 2px Obsidian Craft v2 微光飾條
        tk.Frame(outer, bg="#818cf8", height=2).pack(fill="x")

        top = tk.Frame(outer, bg="#09090b")
        top.pack(fill="x", padx=18, pady=(11, 5))
        tk.Label(
            top, text="DF", bg="#818cf8", fg="#09090b",
            font=("Segoe UI", 8, "bold"), padx=6, pady=1,
        ).pack(side="left", padx=(0, 8))
        tk.Label(
            top, text="浮影指揮條 · DFY Glance", bg="#09090b", fg="#f4f4f5",
            font=("Microsoft JhengHei UI", 10, "bold"),
        ).pack(side="left")
        tk.Label(
            top, text="Ctrl+Alt+Space 喚出 · ↑↓ 歷史 · 雙擊 Esc 緊急煞車", bg="#09090b", fg="#a1a1aa",
            font=("Microsoft JhengHei UI", 8),
        ).pack(side="left", padx=12)
        tk.Button(
            top, text="✕", command=self.hide_bar, bg="#16161b", fg="#d4d4d8",
            activebackground="#272730", activeforeground="#f4f4f5",
            bd=0, padx=9, pady=2, cursor="hand2", font=("Segoe UI", 9, "bold"),
        ).pack(side="right")

        row = tk.Frame(outer, bg="#09090b")
        row.pack(fill="x", padx=18, pady=(4, 7))
        self.entry = tk.Entry(
            row, bg="#101014", fg="#f4f4f5", insertbackground="#818cf8",
            selectbackground="#818cf8", selectforeground="#09090b",
            relief="flat", highlightthickness=1, highlightbackground="#272730", highlightcolor="#818cf8",
            font=("Microsoft JhengHei UI", 11),
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=8, padx=(0, 10))
        self.entry.bind("<Return>", lambda _e: self.on_submit())
        self.entry.bind("<Escape>", lambda _e: self.hide_bar())
        self.entry.bind("<Up>", lambda _e: self._history_step(-1))
        self.entry.bind("<Down>", lambda _e: self._history_step(1))

        tk.Button(
            row, text="執行", command=self.on_submit, bg="#f4f4f5", fg="#09090b",
            activebackground="#818cf8", activeforeground="#09090b",
            bd=0, padx=15, pady=7, cursor="hand2", font=("Microsoft JhengHei UI", 9, "bold"),
        ).pack(side="left", padx=(0, 7))
        tk.Button(
            row, text="語音", command=self.listen_voice, bg="#16161b", fg="#818cf8",
            activebackground="#272730", activeforeground="#f4f4f5",
            bd=0, padx=12, pady=7, cursor="hand2", font=("Microsoft JhengHei UI", 9, "bold"),
        ).pack(side="left", padx=(0, 7))
        tk.Button(
            row, text="讀屏", command=self.quick_read_screen, bg="#16161b", fg="#34d399",
            activebackground="#272730", activeforeground="#f4f4f5",
            bd=0, padx=12, pady=7, cursor="hand2", font=("Microsoft JhengHei UI", 9, "bold"),
        ).pack(side="left", padx=(0, 7))
        tk.Button(
            row, text="導引", command=self.quick_uia_guide, bg="#16161b", fg="#fbbf24",
            activebackground="#272730", activeforeground="#f4f4f5",
            bd=0, padx=12, pady=7, cursor="hand2", font=("Microsoft JhengHei UI", 9, "bold"),
        ).pack(side="left", padx=(0, 7))
        tk.Button(
            row, text="畫框", command=self.demo_callout, bg="#16161b", fg="#d4d4d8",
            activebackground="#272730", activeforeground="#f4f4f5",
            bd=0, padx=12, pady=7, cursor="hand2", font=("Microsoft JhengHei UI", 9),
        ).pack(side="left")

        # 剪貼簿 3 秒副駕駛快操列（Ctrl+C 後一鍵處理並自動寫回剪貼簿供 Ctrl+V）
        cb_row = tk.Frame(outer, bg="#09090b")
        cb_row.pack(fill="x", padx=18, pady=(0, 7))
        tk.Label(
            cb_row, text="剪貼簿快操", bg="#09090b", fg="#a1a1aa",
            font=("Microsoft JhengHei UI", 9),
        ).pack(side="left", padx=(0, 8))
        for lbl, mode in [("精準翻譯", "translate"), ("3點摘要", "summarize"), ("解報錯", "debug"), ("幫寫回覆", "reply")]:
            tk.Button(
                cb_row, text=lbl, command=lambda m=mode: self.run_clipboard_copilot(m),
                bg="#16161b", fg="#f4f4f5", activebackground="#818cf8", activeforeground="#09090b",
                bd=0, padx=10, pady=3, cursor="hand2", font=("Microsoft JhengHei UI", 9),
            ).pack(side="left", padx=(0, 6))

        # 底部 Raycast 風格狀態提示列
        tk.Frame(outer, bg="#16161b", height=1).pack(fill="x")
        footer = tk.Frame(outer, bg="#101014")
        footer.pack(fill="both", expand=True)
        self.reply_lbl = tk.Label(
            footer,
            text="支援：導引：目標 · 存膠囊 · 回現場 · 戰果週報 · 今日簡報 · 電腦狀態 · 看這頁 · 指給我看：按鈕",
            bg="#101014", fg="#a1a1aa", anchor="w", justify="left", wraplength=728,
            font=("Microsoft JhengHei UI", 9),
        )
        self.reply_lbl.pack(fill="both", expand=True, padx=18, pady=(7, 9))
        self._apply_win11_dwm_style()

    def _apply_win11_dwm_style(self) -> None:
        """套用 Windows 11 原生 DWM 圓角與柔和邊框（DWMWA_WINDOW_CORNER_PREFERENCE=33）。"""
        if os.name != "nt":
            return
        try:
            self.root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            dwm = ctypes.windll.dwmapi
            pref = ctypes.c_int(2)  # DWMWCP_ROUND
            dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 33, ctypes.byref(pref), ctypes.sizeof(pref))
            border_color = ctypes.c_uint32(0x00302727)  # BGR for #272730
            dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 34, ctypes.byref(border_color), ctypes.sizeof(border_color))
        except Exception:
            pass

    def _history_step(self, delta: int) -> str:
        if not self._cmd_history:
            return "break"
        if self._hist_idx < 0:
            self._hist_idx = len(self._cmd_history)
        self._hist_idx = max(0, min(len(self._cmd_history), self._hist_idx + delta))
        self.entry.delete(0, tk.END)
        if self._hist_idx < len(self._cmd_history):
            self.entry.insert(0, self._cmd_history[self._hist_idx])
        return "break"

    def show_bar(self) -> None:
        self.visible = True
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        self.entry.focus_set()
        self.entry.select_range(0, tk.END)

    def hide_bar(self) -> None:
        self.visible = False
        self.root.withdraw()

    def toggle_bar(self) -> None:
        if self.visible:
            self.hide_bar()
        else:
            self.show_bar()

    def emergency_stop(self) -> None:
        self.stop_event.set()
        self.overlay.clear()
        self.reply_lbl.configure(text="🛑 已觸發雙擊 Esc 緊急煞車：所有螢幕操作與標註已立即停止！", fg="#fda4af")

    def listen_voice(self) -> None:
        """優先使用 Windows 原生 winmm 錄音 4 秒 → 本機 faster-whisper 高精度台灣繁中轉寫（免裝額外套件）。"""
        self.reply_lbl.configure(text="🎤 正在聆聽（4 秒，請直接說話）…", fg="#68b5ff")

        def _worker() -> None:
            wav_p = HOME / "桌寵" / "_skydive_tmp" / "voice_cmd.wav"
            wav_p.parent.mkdir(parents=True, exist_ok=True)
            heard = ""
            # 1. Windows 原生 winmm.dll mciSendString 錄音 4 秒（零第三方依賴）
            try:
                winmm = ctypes.windll.winmm
                alias = "dfyskyrec"
                winmm.mciSendStringW(f"close {alias}", None, 0, None)
                winmm.mciSendStringW(f"open new Type waveaudio Alias {alias}", None, 0, None)
                winmm.mciSendStringW(f"set {alias} time format ms bitspersample 16 channels 1 samplespersec 16000", None, 0, None)
                winmm.mciSendStringW(f"record {alias}", None, 0, None)
                time.sleep(4.0)
                winmm.mciSendStringW(f"stop {alias}", None, 0, None)
                winmm.mciSendStringW(f'save {alias} "{wav_p}"', None, 0, None)
                winmm.mciSendStringW(f"close {alias}", None, 0, None)
            except Exception:
                pass

            # 2. 透過常駐 faster-whisper 語音引擎轉寫台灣繁中（首次載入後免重啟子行程）
            if wav_p.is_file() and wav_p.stat().st_size > 1000:
                self.root.after(0, lambda: self.reply_lbl.configure(text="本機常駐 Whisper 辨識繁中語音中…", fg="#a5b4fc"))
                heard = _ASR_WORKER.transcribe(wav_p)

            if heard:
                def _apply() -> None:
                    self.entry.delete(0, tk.END)
                    self.entry.insert(0, heard)
                    self.on_submit()
                self.root.after(0, _apply)
            else:
                self.root.after(0, lambda: self.reply_lbl.configure(
                    text="🎤 沒聽到清晰語音（請確認麥克風未靜音），可直接打字執行。", fg="#fcd34d"
                ))

        threading.Thread(target=_worker, daemon=True).start()

    def run_clipboard_copilot(self, mode: str) -> None:
        """剪貼簿 3 秒副駕駛：讀取剪貼簿 → 交給核心處理 → 結果自動寫回剪貼簿可直接 Ctrl+V。"""
        try:
            clip = self.root.clipboard_get().strip()
        except Exception:
            clip = ""
        if not clip:
            self.reply_lbl.configure(text="剪貼簿目前是空的，先在任何地方 Ctrl+C 複製文字再點這裡。", fg="#fbbf24")
            return
        safe_clip = redact_secrets(clip)
        prompts = {
            "translate": ("翻譯中…", f"請將以下內容精準自然地翻譯為繁體中文（只輸出譯文，不要多餘前言）：\n{safe_clip[:2400]}"),
            "summarize": ("摘要中…", f"請將以下內容整理為 3 個最關鍵的繁體中文重點條列（簡短精準）：\n{safe_clip[:2800]}"),
            "debug": ("分析報錯中…", f"請針對以下錯誤訊息，直接給出「根因」與「具體修復步驟」（繁體中文、精簡）：\n{safe_clip[:2400]}"),
            "reply": ("草擬回覆中…", f"請幫我針對以下訊息草擬一則得體、自然、簡潔的繁體中文回覆（只輸出可直接貼上的回覆正文）：\n{safe_clip[:2000]}"),
        }
        status_txt, prompt = prompts.get(mode, prompts["summarize"])
        self.reply_lbl.configure(text=status_txt, fg="#a5b4fc")

        def _worker() -> None:
            reply = _ask_dafeiyu_core(prompt)
            if not reply:
                self.root.after(0, lambda: self.reply_lbl.configure(text="連不上大肥魚核心（18765）。", fg="#fbbf24"))
                return
            def _done() -> None:
                try:
                    self.root.clipboard_clear()
                    self.root.clipboard_append(reply)
                except Exception:
                    pass
                self.reply_lbl.configure(text="已寫回剪貼簿（直接 Ctrl+V）｜" + reply.replace("\n", " ")[:220], fg="#34d399")
            self.root.after(0, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def quick_read_screen(self) -> None:
        q = self.entry.get().strip()
        cmd = f"看這頁：{q}" if (q and not q.startswith("看這頁")) else (q or "看這頁")
        self.entry.delete(0, tk.END)
        self.entry.insert(0, cmd)
        self.on_submit()

    def quick_uia_guide(self) -> None:
        """一鍵 UIA 結構化視窗導引：有輸入目標就 AI 畫框導引，沒輸入就拍視窗元件快照。"""
        q = self.entry.get().strip()
        cmd = f"導引：{q}" if (q and not re.match(r"^(?:導引|教我|怎麼|看視窗|自動做)", q)) else (q or "看視窗")
        self.entry.delete(0, tk.END)
        self.entry.insert(0, cmd)
        self.on_submit()

    def demo_callout(self) -> None:
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.overlay.show_callout(sw // 2, sh // 2, 260, 76, "Skydive 透明畫框就緒（滑鼠完全可穿透）", duration_ms=3500)
        self.reply_lbl.configure(text="✅ 已在螢幕中央顯示透明畫框（完全不擋滑鼠點擊，3.5 秒後自動消失）。", fg="#86efac")

    def on_submit(self) -> None:
        cmd = self.entry.get().strip()
        if not cmd:
            return
        if not self._cmd_history or self._cmd_history[-1] != cmd:
            self._cmd_history.append(cmd)
            if len(self._cmd_history) > 40:
                self._cmd_history = self._cmd_history[-40:]
        self._hist_idx = -1
        self.stop_event.clear()
        self.reply_lbl.configure(text="處理中…", fg="#a5b4fc")
        threading.Thread(target=self._exec_worker, args=(cmd,), daemon=True).start()

    def _exec_worker(self, cmd: str) -> None:
        # -1. 零顯存複合指令：喚回啟動中心並直達對應分頁（剪片／收工卡／系統）
        m_anime = re.match(r"^(?:追番|收番|看番)[：:\s]+(.+)$", cmd.strip())
        if m_anime:
            title = m_anime.group(1).strip()
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                req = urllib.request.Request(
                    f"{HUB_BASE_URL}/_hub/api/anime",
                    data=json.dumps({"action": "add", "title": title, "status": "追番中"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"}, method="POST",
                )
                with opener.open(req, timeout=10.0) as r:
                    d = json.loads(r.read().decode("utf-8"))
                it = d.get("item") or {}
                msg = f"🎬 已自動收錄《{it.get('title')}》（共 {it.get('total_eps') or '?'} 集｜★ {it.get('score') or '-'}）" if d.get("ok") else str(d.get("error"))
                self.root.after(0, lambda: self.reply_lbl.configure(text=msg[:240], fg="#34d399" if d.get("ok") else "#fbbf24"))
            except Exception as exc:
                self.root.after(0, lambda: self.reply_lbl.configure(text=f"收番失敗：{exc}", fg="#fbbf24"))
            return

        if re.match(r"^(?:抽番|隨機抽番|今晚看哪部)$", cmd.strip()):
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                req = urllib.request.Request(
                    f"{HUB_BASE_URL}/_hub/api/anime",
                    data=json.dumps({"action": "random"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"}, method="POST",
                )
                with opener.open(req, timeout=6.0) as r:
                    d = json.loads(r.read().decode("utf-8"))
                it = d.get("item") or {}
                msg = f"🎲 今晚推薦：《{it.get('title')}》（{it.get('status')} · {it.get('watched_ep')}/{it.get('total_eps') or '?'} 集 · ★{it.get('score') or '-'}）" if d.get("ok") else str(d.get("error"))
                self.root.after(0, lambda: self.reply_lbl.configure(text=msg[:240], fg="#34d399" if d.get("ok") else "#fbbf24"))
            except Exception as exc:
                self.root.after(0, lambda: self.reply_lbl.configure(text=f"抽番失敗：{exc}", fg="#fbbf24"))
            return

        m_cap_save = re.match(r"^(?:存膠囊|封存現場|工作膠囊)(?:[：:\s]+(.*))?$", cmd.strip())
        if m_cap_save:
            note = (m_cap_save.group(1) or "").strip()
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                req = urllib.request.Request(
                    f"{HUB_BASE_URL}/_hub/api/weapons/capsule",
                    data=json.dumps({"action": "save", "name": note[:24], "note": note}).encode("utf-8"),
                    headers={"Content-Type": "application/json"}, method="POST",
                )
                with opener.open(req, timeout=6.0) as r:
                    d = json.loads(r.read().decode("utf-8"))
                msg = f"⏱️ 已封存時光膠囊《{(d.get('capsule') or {}).get('name')}》（共 {d.get('total', 1)} 顆）" if d.get("ok") else str(d.get("error"))
                self.root.after(0, lambda: self.reply_lbl.configure(text=msg, fg="#34d399"))
            except Exception as exc:
                self.root.after(0, lambda: self.reply_lbl.configure(text=f"封存失敗：{exc}", fg="#fbbf24"))
            return

        if re.match(r"^(?:回現場|還原膠囊|回到現場)$", cmd.strip()):
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                req = urllib.request.Request(
                    f"{HUB_BASE_URL}/_hub/api/weapons/capsule",
                    data=json.dumps({"action": "restore"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"}, method="POST",
                )
                with opener.open(req, timeout=6.0) as r:
                    d = json.loads(r.read().decode("utf-8"))
                txt = (d.get("brief") or d.get("error") or "").replace("\n", " ｜ ")[:260]
                self.root.after(0, lambda: self.reply_lbl.configure(text=txt, fg="#34d399" if d.get("ok") else "#fbbf24"))
            except Exception as exc:
                self.root.after(0, lambda: self.reply_lbl.configure(text=f"還原失敗：{exc}", fg="#fbbf24"))
            return

        if re.match(r"^(?:戰果週報|本週戰果|週報)$", cmd.strip()):
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(f"{HUB_BASE_URL}/_hub/api/weapons/war-report", timeout=8.0) as r:
                    d = json.loads(r.read().decode("utf-8"))
                msg = f"🏆 本週戰果週報已產出：{d.get('commits_count', 0)} 筆提交｜{d.get('kb_count', 0)} 筆知識庫｜存於 {d.get('path')}" if d.get("ok") else str(d.get("error"))
                self.root.after(0, lambda: self.reply_lbl.configure(text=msg[:240], fg="#34d399"))
            except Exception as exc:
                self.root.after(0, lambda: self.reply_lbl.configure(text=f"週報失敗：{exc}", fg="#fbbf24"))
            return

        m_open = re.match(r"^(?:打開|開啟|切換)(剪片|剪片工作室|收工卡|專注卡|系統|顯卡)$", cmd.strip())
        if m_open:
            kw = m_open.group(1)
            tab = "video" if "剪片" in kw else ("echo" if ("收工" in kw or "專注" in kw) else "services")
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                req = urllib.request.Request(
                    f"{HUB_BASE_URL}/_hub/api/focus",
                    data=json.dumps({"tab": tab}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with opener.open(req, timeout=3.0) as _r:
                    pass
                self.root.after(0, self.hide_bar)
            except Exception:
                self.root.after(0, lambda: self.reply_lbl.configure(text="無法連線啟動中心（18766）。", fg="#fbbf24"))
            return

        # -0.5. 零顯存複合指令：看這頁並記待辦（離線 OCR → DeepSeek 摘要並寫入待辦）
        if re.match(r"^(?:看這頁並記待辦|讀屏記待辦|記下這頁待辦)", cmd.strip()):
            self.root.after(0, self.hide_bar)
            time.sleep(0.18)
            scr = _read_current_screen_text()
            self.root.after(0, self.show_bar)
            if not scr.get("ok") or not str(scr.get("text") or "").strip():
                self.root.after(0, lambda: self.reply_lbl.configure(text="畫面讀不到可辨識文字，無法建立待辦。", fg="#fbbf24"))
                return
            self.root.after(0, lambda: self.reply_lbl.configure(text="已擷取畫面文字，正在交給大肥魚記成待辦…", fg="#a5b4fc"))
            reply = _ask_dafeiyu_core(
                f"請根據以下我目前螢幕上的文字，提煉成 1 條簡短明確的待辦事項，並直接幫我加入待辦清單：\n{scr['text'][:1800]}"
            )
            txt = (reply or "連線核心失敗").replace("\n", " ")[:260]
            self.root.after(0, lambda: self.reply_lbl.configure(text=txt, fg="#34d399" if reply else "#fbbf24"))
            return

        # 0. 零顯存「看這頁」讀屏問答（Windows 11 原生離線 OCR → 交給 18765 核心直接解答）
        m_read = re.match(r"^(?:看這頁|看畫面|這畫面|翻譯這頁|這什麼意思)(?:[：:\s]+(.*))?$", cmd)
        if m_read:
            user_q = (m_read.group(1) or "").strip() or "請用繁體中文精簡說明我目前螢幕上在顯示什麼；如果畫面裡有報錯或重點，請直接指出解法或摘要。"
            self.root.after(0, self.hide_bar)
            time.sleep(0.18)
            scr = _read_current_screen_text()
            self.root.after(0, self.show_bar)
            if not scr.get("ok") or not str(scr.get("text") or "").strip():
                self.root.after(0, lambda: self.reply_lbl.configure(
                    text="目前畫面讀不到可辨識文字（可能是純圖片或全螢幕遊戲）。", fg="#fbbf24"
                ))
                return
            self.root.after(0, lambda: self.reply_lbl.configure(
                text=f"已擷取畫面 {scr.get('lines', 0)} 行文字，正在請大肥魚分析…", fg="#a5b4fc"
            ))
            prompt = (
                f"【使用者目前螢幕畫面 OCR 文字】\n{scr['text']}\n\n"
                f"【使用者問題】\n{user_q}\n"
                f"（請直接針對畫面內容精簡回覆，200 字以內）"
            )
            reply = _ask_dafeiyu_core(prompt)
            if reply:
                short = reply.replace("\n", " ")[:280]
                self.root.after(0, lambda: self.reply_lbl.configure(text=short, fg="#f4f4f5"))
            else:
                self.root.after(0, lambda: self.reply_lbl.configure(
                    text="連不上大肥魚核心（18765），但已擷取文字：" + str(scr["text"])[:160].replace("\n", " "),
                    fg="#fbbf24",
                ))
            return

        # 0.8. Windows-MCP 風格：UIA 結構化視窗快照 / AI 多步教學畫框導引 / 安全多步代操（0 顯存）
        if re.match(r"^(?:看視窗|視窗快照|掃描視窗)$", cmd.strip()):
            self.root.after(0, self.hide_bar)
            time.sleep(0.18)
            snap = _VISION_WORKER.snapshot_uia(60)
            self.root.after(0, self.show_bar)
            if not snap.get("ok"):
                self.root.after(0, lambda: self.reply_lbl.configure(text=f"無法取得視窗快照：{snap.get('error')}", fg="#fbbf24"))
                return
            elems = snap.get("elements") or []
            preview = "、".join(str(e.get("name")) for e in elems[:8])
            msg = f"視窗「{str(snap.get('window') or '')[:26]}」掃到 {len(elems)} 個可互動元件：{preview}"
            self.root.after(0, lambda: self.reply_lbl.configure(text=msg[:240], fg="#34d399"))
            return

        m_uiguide = re.match(r"^(?:導引|教我|怎麼|步驟)[：:\s]+(.+)$", cmd.strip())
        m_uiauto = re.match(r"^(?:自動做|幫我做)[：:\s]+(.+)$", cmd.strip())
        if m_uiguide or m_uiauto:
            goal = (m_uiguide or m_uiauto).group(1).strip()
            auto_exec = bool(m_uiauto)
            self.root.after(0, self.hide_bar)
            time.sleep(0.18)
            snap = _VISION_WORKER.snapshot_uia(60)
            if not snap.get("ok") or not (snap.get("elements") or []):
                self.root.after(0, lambda: (self.show_bar(), self.reply_lbl.configure(text="目前視窗抓不到 UIA 互動元件（若為純圖或遊戲可改用「讀屏」）。", fg="#fbbf24")))
                return
            if not auto_exec:
                plan = plan_uia_steps_with_core(goal, snap, max_steps=4)
                if not plan.get("ok"):
                    self.root.after(0, lambda: (self.show_bar(), self.reply_lbl.configure(text="⚠️ " + str(plan.get("error")), fg="#fbbf24")))
                    return
                steps = plan["steps"]
                self.root.after(0, lambda: self.overlay.show_multi_callouts(steps, duration_ms=6500))
                seq = " → ".join(f"#{i + 1} {s['name']}" for i, s in enumerate(steps))
                tip = plan.get("summary") or seq
                self.root.after(0, lambda: (self.show_bar(), self.reply_lbl.configure(text=f"🎯 導引完成：{tip}（{seq}）"[:250], fg="#34d399")))
                return

            # 安全多步代操（最多 3 步；每步重新抓快照、攔截敏感按鈕、0.8 秒緩衝動滑鼠即讓權）
            done_steps: list[str] = []
            for step_idx in range(3):
                if self.stop_event.is_set():
                    return
                if step_idx > 0:
                    time.sleep(0.45)
                    snap = _VISION_WORKER.snapshot_uia(60)
                    if not snap.get("ok") or not (snap.get("elements") or []):
                        break
                sub_goal = goal if not done_steps else f"{goal}（已完成：{' → '.join(done_steps)}；若已達成目標請回傳空 steps）"
                plan = plan_uia_steps_with_core(sub_goal, snap, max_steps=1)
                if not plan.get("ok") or not plan.get("steps"):
                    break
                st = plan["steps"][0]
                if st.get("sensitive"):
                    self.root.after(0, lambda s=st: self.overlay.show_callout(s["x"], s["y"], s["w"], s["h"], f"⚠️ 敏感操作請手動點：{s['name']}", duration_ms=6000, color="#f43f5e"))
                    self.root.after(0, lambda s=st: (self.show_bar(), self.reply_lbl.configure(text=f"🛡️ 已攔截敏感按鈕「{s['name']}」，僅畫框請你親自確認點擊。", fg="#fda4af")))
                    return
                self.root.after(0, lambda s=st, n=step_idx + 1: self.overlay.show_callout(s["x"], s["y"], s["w"], s["h"], f"第{n}步：{s['note']}", duration_ms=2500))
                p0 = _get_cursor_pos()
                for _ in range(8):
                    if self.stop_event.is_set():
                        return
                    p1 = _get_cursor_pos()
                    if abs(p1[0] - p0[0]) + abs(p1[1] - p0[1]) > 35:
                        self.root.after(0, lambda: (self.show_bar(), self.reply_lbl.configure(text="✋ 偵測到你手動移動滑鼠，已自動停止並讓出控制權。", fg="#fcd34d")))
                        return
                    time.sleep(0.1)
                _click_at(st["x"], st["y"])
                done_steps.append(st["name"])
            msg = f"✅ 已安全完成 {len(done_steps)} 步：{' → '.join(done_steps)}" if done_steps else "⚠️ 未找到可安全執行的步驟。"
            self.root.after(0, lambda: (self.show_bar(), self.reply_lbl.configure(text=msg[:240], fg="#86efac" if done_steps else "#fbbf24")))
            return

        # 1. 螢幕視覺引導 / 安全點擊模式
        m_guide = re.match(r"^(?:指給我看|找一下|在哪裡)[：:\s]+(.+)$", cmd)
        m_click = re.match(r"^(?:幫我點|點擊)[：:\s]+(.+)$", cmd)
        if m_guide or m_click:
            target = (m_guide or m_click).group(1).strip()
            is_click = bool(m_click)
            self.root.after(0, self.hide_bar)
            time.sleep(0.18)
            res = locate_target_on_screen(target)
            if not res.get("ok"):
                # 語意備援：若字面比對失敗，改用 UIA Snapshot + DeepSeek 語意匹配
                snap = _VISION_WORKER.snapshot_uia(60)
                if snap.get("ok") and snap.get("elements"):
                    plan = plan_uia_steps_with_core(target, snap, max_steps=1)
                    if plan.get("ok") and plan.get("steps"):
                        st = plan["steps"][0]
                        res = {"ok": True, "x": st["x"], "y": st["y"], "w": st["w"], "h": st["h"], "label": st["name"]}
            if not res.get("ok"):
                self.root.after(0, lambda: (self.show_bar(), self.reply_lbl.configure(text="⚠️ " + str(res.get("error")), fg="#fcd34d")))
                return
            x, y, w, h, lbl = res["x"], res["y"], res["w"], res["h"], res["label"]
            self.root.after(0, lambda: self.overlay.show_callout(x, y, w, h, lbl, duration_ms=4500))
            if is_click:
                p0 = _get_cursor_pos()
                for _ in range(8):  # 0.8 秒確認緩衝：動滑鼠或雙擊 Esc 立刻取消
                    if self.stop_event.is_set():
                        return
                    p1 = _get_cursor_pos()
                    if abs(p1[0] - p0[0]) + abs(p1[1] - p0[1]) > 35:
                        self.root.after(0, lambda: (self.show_bar(), self.reply_lbl.configure(text="✋ 偵測到你手動移動滑鼠，已自動讓出控制權。", fg="#fcd34d")))
                        return
                    time.sleep(0.1)
                _click_at(x, y)
                self.root.after(0, lambda: (self.show_bar(), self.reply_lbl.configure(text=f"✅ 已標註並點擊「{lbl}」({x}, {y})", fg="#86efac")))
            else:
                self.root.after(0, lambda: (self.show_bar(), self.reply_lbl.configure(text=f"🎯 已在螢幕畫框標出「{lbl}」({x}, {y})", fg="#86efac")))
            return

        # 2. 優先走本機零延遲實戰助手快車道
        if self.toolkit is not None:
            fast = self.toolkit.try_local_reply(cmd)
            if fast:
                short = fast.replace("\n", " ｜ ")[:240]
                self.root.after(0, lambda: self.reply_lbl.configure(text=short, fg="#e2e8f0"))
                return

        # 3. 完整對話：轉發給大肥魚核心（127.0.0.1:18765，支援完整大腦與 10 項平行實戰工具）
        reply = _ask_dafeiyu_core(cmd)
        if reply:
            short = reply.replace("\n", " ")[:240]
            self.root.after(0, lambda: self.reply_lbl.configure(text=f"🐟 {short}", fg="#e2e8f0"))
            return

        self.root.after(0, lambda: self.reply_lbl.configure(
            text="⚠️ 連不上大肥魚核心（18765），請先在啟動中心確認核心已啟動。",
            fg="#fcd34d",
        ))

    def _start_hotkey_and_esc_watcher(self) -> None:
        # 執行緒 1：Windows 原生全域熱鍵 Ctrl+Alt+Space
        def hotkey_loop() -> None:
            u32 = ctypes.windll.user32
            u32.RegisterHotKey(None, HOTKEY_ID_TOGGLE, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_SPACE)
            msg = wintypes.MSG()
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID_TOGGLE:
                    self.root.after(0, self.toggle_bar)
            u32.UnregisterHotKey(None, HOTKEY_ID_TOGGLE)

        # 執行緒 2：輕量輪詢雙擊 Esc 緊急煞車（免裝鍵盤 hook）
        def esc_loop() -> None:
            u32 = ctypes.windll.user32
            prev_down = False
            while True:
                down = bool(u32.GetAsyncKeyState(VK_ESCAPE) & 0x8000)
                if down and not prev_down:
                    now = time.monotonic()
                    if now - self.last_esc_ts <= 0.6:
                        self.last_esc_ts = 0.0
                        self.root.after(0, self.emergency_stop)
                    else:
                        self.last_esc_ts = now
                prev_down = down
                time.sleep(0.03)

        threading.Thread(target=hotkey_loop, daemon=True).start()
        threading.Thread(target=esc_loop, daemon=True).start()

    def run(self, show_on_start: bool = True) -> None:
        if show_on_start:
            self.show_bar()
        else:
            self.hide_bar()
        self.root.mainloop()


def _acquire_single_instance() -> bool:
    if os.name != "nt":
        return True
    k32 = ctypes.windll.kernel32
    k32.CreateMutexW(None, False, "Local\\DaFeiYuSkydiveOverlay_v1")
    return k32.GetLastError() != 183


if __name__ == "__main__":
    if not _acquire_single_instance():
        sys.exit(0)
    app = SkydiveApp()
    app.run(show_on_start="--hidden" not in sys.argv)
