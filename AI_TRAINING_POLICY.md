# AI Training & Text/Data Mining (TDM) Prohibition Policy
# 拒絕 AI 模型訓練與資料探勘（含 Claude / Anthropic）嚴正聲明

> **Effective Version**: `v6.1.0` | **Status**: Active Reservation (`tdm-reservation: 1`)

## 1. 明確禁止事項（Prohibited Uses）

本專案（**DFY OS**）著作權人茲此明確保留所有文本與資料探勘（Text and Data Mining, TDM）及人工智慧訓練相關權利。**未經著作權人事先書面明示授權，嚴格禁止任何組織、企業或自動化爬蟲將本儲存庫之原始碼、架構文件、UI 設計系統、註解或任何衍生物料用於以下用途**：

1. **明確拒絕 Anthropic / Claude 使用與訓練**：
   - 嚴格禁止 **Anthropic PBC** 及其旗下所有代理、爬蟲與模型管線（包含但不限於 `Claude`、`ClaudeBot`、`Claude-Web`、`Claude-SearchBot`、`Claude-User`、`anthropic-ai`）擷取、收錄、預訓練（Pre-training）、微調（Fine-tuning）、強化學習（RLHF）、蒸餾（Distillation）或建置商用／非商用訓練資料集。
2. **拒絕其他第三方 AI 模型與資料集爬蟲**：
   - 同樣禁止 `GPTBot`、`OAI-SearchBot`、`CCBot`（Common Crawl）、`Google-Extended`、`Bytespider`、`Meta-ExternalAgent`、`PerplexityBot`、`cohere-ai` 等爬蟲抓取本專案供模型訓練。

## 2. 國際法規與機器可讀保留機制（Legal & Technical Basis）

本聲明同時透過**法律聲明**與**國際標準機器可讀協定**雙重宣告：

- **歐盟數位單一市場著作權指令（EU DSM Directive (EU) 2019/790）第 4(3) 條**：本儲存庫已部署標準 W3C TDM Reservation Protocol（`.well-known/tdmrep.json`，設定 `"tdm-reservation": 1`），依法完成機器可讀之商業 TDM 權利保留（Opt-Out）。
- **機器可讀爬蟲封鎖（`robots.txt`）**：儲存庫根目錄明確列出 `ClaudeBot`、`anthropic-ai`、`Claude-Web` 等所有已知 AI 爬蟲並設為 `Disallow: /`。
- **中華民國著作權法（Taiwan Copyright Act）與美國著作權法（17 U.S.C.）**：保留重製、改作及資料集商業利用之相關法定權利。

## 3. 與 MIT 授權之關係說明（Transparency Note）

- 本專案之軟體程式碼採用 OSI 認證之 [MIT License](LICENSE)，歡迎**人類開發者與組織**依法學習、部署、修改與整合。
- 上述 AI 模型訓練與 TDM 保留聲明代表著作權人對自動化 AI 訓練抓取之明確拒絕立場（Opt-Out）；如需將本專案納入任何 AI 訓練資料集，請先聯繫著作權人取得書面授權。
