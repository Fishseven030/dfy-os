# Custom Character, Persona & LLM API Setup Guide
# 自訂專屬角色、人設、Live2D 與 LLM API 接入指南

> **Version**: `v6.1.2` | **適用對象**：想在 DFY OS 上打造專屬 AI 夥伴、換上自己角色或串接 LLM API 的使用者。

---

## 為什麼開源版沒有內附預設角色與語音？

DFY OS 採取 **「核心架構開源、角色與記憶私有」** 原則：
- 避免私人訂製 Live2D 立繪、畫師授權素材、語音模型權重與個人對話記憶外流。
- 讓每位使用者都能 **100% 合法且乾淨地** 放入自己喜歡的角色、聲音與 API Key。

> **免 API Key 也能先用**：雙擊 `start_dfy.bat` 即可立即使用 **自動追番館、多來源每日簡報、即時硬體監控、遊戲讓路護盾、Flow Macros、時光膠囊**。只有在你想使用「AI 聊天」或「專屬角色互動」時才需要以下設定。

---

## 步驟一：建立自己的 AI 角色與人設（Persona）

1. 複製範本檔 `config/persona.example.json` 為 `config/persona.json`：
   ```powershell
   Copy-Item config\persona.example.json config\persona.json
   ```
2. 打開 `config/persona.json`，改成你喜歡的名字、稱呼與性格（`system_prompt`）：
   ```json
   {
     "name": "你的角色名稱（例如：小助手 / Nova）",
     "user_title": "希望他怎麼稱呼你",
     "language": "zh-TW",
     "tone": "簡潔、務實、幽默",
     "system_prompt": "請在這裡寫下你想要的性格、說話風格與專業領域。"
   }
   ```

---

## 步驟二：安全接入自己的 LLM API（DeepSeek / OpenAI / 本機 Ollama）

1. 複製 `.env.example` 為 `.env`（`.env` 已列入 `.gitignore`，絕不會被推上 GitHub）：
   ```powershell
   Copy-Item .env.example .env
   ```
2. 編輯 `.env`，填入你自己的 API 供應商與金鑰：
   - **DeepSeek API**：`LLM_API_BASE=https://api.deepseek.com/v1`、`LLM_MODEL=deepseek-chat`
   - **OpenAI API**：`LLM_API_BASE=https://api.openai.com/v1`、`LLM_MODEL=gpt-4o-mini`
   - **本機離線 Ollama**：`LLM_API_BASE=http://127.0.0.1:11434/v1`、`LLM_MODEL=qwen2.5:7b`
3. 你的對話服務可綁定於 `http://127.0.0.1:18765`，`src/hub/dfy_hub.pyw` 的反向代理會自動與中控台「控制台」分頁對接，並可直接使用 `src/agent/agent_engine.py` 的混合併發工具調度與 `redact_secrets()` 防外洩保護。

> [!WARNING]
> **安全紅線**：切勿將 `.env` 或任何真實 API Key 寫死進 `.py` 檔案或提交到公開 Repo；推送任何修改前請務必執行 `python scripts/security_audit.py`。

---

## 步驟三（選配）：外掛自己的桌寵角色（Live2D / VTube Studio）與語音

1. **視覺桌寵角色**：
   - 準備你擁有合法授權的 Live2D 模型（`.model3.json`）或使用 **VTube Studio / 自訂桌面視窗**。
   - 在 `config/persona.json` 的 `optional_avatar` 填入你的本機模型路徑，並搭配 `src/hud/glance_hud.pyw`（`Ctrl + Alt + Space` 浮影指揮條）作為桌面互動入口。
2. **語音合成（TTS）與顯存建議**：
   - 若你的顯卡為 **8GB VRAM（如 RTX 3060 Ti）且平時會玩 3A 遊戲**，強烈建議保持 `config/modules.json` 內的 `"voice_tts": false` 或使用雲端輕量 TTS，避免本機模型佔用顯存影響遊戲效能。
   - DFY OS 的 `src/hub/hub_radar.py` 會自動偵測遊戲啟動並觸發讓路保護（EcoQoS）。
