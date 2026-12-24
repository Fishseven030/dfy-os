# 大肥魚系統架構手冊（ARCHITECTURE & ADR）

> 30 秒快速對齊整套架構、邊界、埠號與絕對紅線，避免未來重複踩坑或重複造輪子。

## 1. 四層嚴格單向架構（嚴禁反向或循環 import）
- **Layer 0 — 契約與基礎設施（SSOT）**：
  - `設定/hub_contracts.py`：全系統共用路徑常數、埠號與 TypedDict 狀態契約（如 `RadarState.game_active`）。
  - `設定/hub_infra.py`：原子寫檔＋`.bak` 損毀自癒、SQLite WAL 飛行紀錄器（`hub_state.sqlite`）、SSE `Last-Event-ID` `EventBus`、斷路器 `CircuitBreaker`、API 節流器、有界 LRU 快取、結構化錯誤日誌 `hub_errors.log`。
  - `設定/backup_snapshot.py`：一鍵設定與加密記憶庫快照（SHA-256 校驗、7 份輪替）。
- **Layer 1 — 高內聚領域服務**：
  - `設定/hub_radar.py`：遊戲讓路事件雷達＋Echo 本機螢幕時間（純離線，只記 exe 名）。
  - `設定/hub_video.py`：背景低優先權（`BELOW_NORMAL_PRIORITY_CLASS`）剪片任務排程與丟片監控。
  - `設定/hub_services.py`：核心健康檢查、服務控制、VRAM 模式與單實例 Edge 視窗喚回。
  - `工作外掛/video_editor/studio_server.py` + `auto_cut.py` + `scene_director.py`：Premiere Pro 風格 NLE、HTTP 206 串流、240-bin 波形、多幀視覺導演、章節標題卡與嚴格品管。
  - `桌寵/skydive_overlay.pyw` + `skydive_vision_worker.ps1` + `skydive_asr_worker.py`：Win11 DWM 圓角懸浮條、0 VRAM 離線讀屏 OCR、常駐延遲載入 Whisper 語音。
- **Layer 2 — 本機統一閘道（<= 450 行）**：
  - `設定/大肥魚啟動管理中心.pyw`：純 HTTP 路由、`/_hub/tokens.css`、`/_hub/api/events` (SSE)、反向代理 `18765`。
- **Layer 3 — 單一設計表現層（Obsidian Craft v2）**：
  - `設定/obsidian_tokens.css`（SSOT）、`設定/hub_ui.html`、`工作外掛/video_editor/studio_ui.html`、`核心/current/src/dafeiyu/static/app.css`。

## 2. 本機埠號與關鍵設定檔
- `127.0.0.1:18765`：大肥魚核心（DeepSeek API 存於加密 `brain.seal`，私人對話 payload 必帶 `"user": "desktop-chat"`）。
- `127.0.0.1:18766`：大肥魚統一啟動管理中心（`/_hub/` 主入口、`/_hub/studio` 剪片工作室、`/_hub/api/health/diagnostics` 診斷、`/_hub/api/events` SSE）。
- `核心/current/data/local-brain.json`：**紅線：`enabled` 必須維持 `false`**（8GB 顯卡絕不自動啟動本機大模型）。

## 3. 關鍵架構決策紀錄（ADR）
- **ADR-01 Zero-Bloat Native Local-First**：拒絕 Docker / Electron / 重型前端打包鏈，全生態 6 服務常駐記憶體壓在 `< 280 MB`。
- **ADR-02 WMI 獨立進程重啟**：在 Windows 終端重啟背景服務一律用 `Win32_Process.Create`，避免受 Job Object 連坐終止。
- **ADR-03 機器強制防線**：每次提交前由 `.git/hooks/pre-commit` 與 `設定/verify_all.py` 強制檢查 AST 分層邊界、未定義變數、零靜默例外與 DOM/API 一致性。
