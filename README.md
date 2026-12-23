# SubWise AI：智慧訂閱管理 Agent

用自然語言查詢訂閱、計算費用、找出近期扣款，並在預算內規劃要保留哪些服務。

- **LLM 完全在本機執行**：Ollama + 開源模型 `qwen3.5:4b`（Apache 2.0）。不需要 API Key，也不使用任何商業 AI 服務。
- **除 LLM server 外都在 Podman 執行**：Flask 網站、Agent、SQLite。
- 作者：資工三 黃郁宸 411385049

| 文件 | 內容 |
|---|---|
| `documents/01_專案規劃文件_期末正式版` | What / Why / Plan |
| `documents/02_技術報告文件` | How |
| `documents/03_自我評估報告` | 20 個測試案例、結果與檢討 |

## 系統需求

- Windows 11 + WSL2（其他作業系統未測試）
- [Podman](https://podman.io/) 5 以上、[Ollama](https://ollama.com/download)
- 建議 16 GB 記憶體、6 GB 顯示記憶體；模型檔約 3.4 GB。沒有獨立顯示卡也能執行，但較慢。

Python 套件列在 `requirements.txt`，建置映像時會自動安裝。

## 1. 安裝與下載模型

```powershell
winget install --id Ollama.Ollama --exact --source winget
```

```powershell
ollama pull qwen3.5:4b
```

## 2. 設定

```powershell
Copy-Item agent.env.example agent.env
```

| 環境變數 | 預設值 | 說明 |
|---|---|---|
| `OLLAMA_BASE_URL` | `http://host.containers.internal:11434` | 模型伺服器；只接受本機或私有網路 |
| `OLLAMA_MODEL` | `qwen3.5:4b` | 模型名稱；拒絕 cloud 標籤 |
| `OLLAMA_TIMEOUT` | `180` | 單次呼叫逾時秒數 |
| `OLLAMA_NUM_CTX` | `8192` | 上下文長度 |
| `GMAIL_USER`、`GMAIL_APP_PASSWORD` | 空白 | 選用，Email 扣款提醒 |

## 3. 建置

```powershell
podman machine start
```

```powershell
podman build -t subwise:hw4 -f Containerfile .
```

## 4. 執行

```powershell
podman run -d --name subwise -p 5004:5000 --env-file agent.env -v subwise_data:/app/instance subwise:hw4
```

建立示範資料：

```powershell
podman exec subwise python seed_demo.py
```

開啟 <http://127.0.0.1:5004>，以 `student@example.com`／`subwise-demo` 登入，再從首頁進入 Agent。

## 5. 測試

自動化測試（不需要模型）：

```powershell
podman run --rm subwise:hw4 python -m unittest discover -s tests -t . -v
```

使用真正本地模型的 20 個案例：

```powershell
podman run --rm --env-file agent.env subwise:hw4 python evaluation/run_eval.py --fresh
```

加上 `--raw` 會關閉 Guardrails，作為對照組。已完成的結果在 `evaluation/results/`。

## 預期輸出

- 自動化測試：`Ran 61 tests`、`OK`
- 輸入「我想把月費降到 1000 元，ChatGPT 和 Google Drive 不能取消，請規劃方案」：建議取消 Netflix 與 Disney+，剩餘月費 NT$880，下方有已驗證的方案表與執行追蹤。
- 輸入「預算 500 元，ChatGPT 和 Google Drive 不能取消，請規劃」：說明必要服務需 NT$700，沒有可行方案。

## 除錯建議

| 狀況 | 處理方式 |
|---|---|
| 無法連線到 Ollama | 在主機執行 `ollama list` 確認已啟動；仍失敗時看下一節 |
| 模型尚未下載 | 執行 `ollama pull qwen3.5:4b` |
| 回應很慢或逾時 | 關閉占用顯示卡的程式，或調大 `OLLAMA_TIMEOUT` |
| 名稱 `subwise` 已被使用 | `podman rm -f subwise` 後重新執行；資料保存在 volume，不會遺失 |
| 5004 埠已被占用 | 改成 `-p 5005:5000` |

<!--NETWORK-->

## 專案結構

```text
README.md  requirements.txt  Containerfile  agent.env.example
src/         Flask 網站、Agent、工具、記憶、Guardrails、模型介面
tests/       自動化測試
evaluation/  20 個端到端案例與結果
documents/   規劃文件、技術報告、自我評估報告
```

## 限制

Agent 只做分析，不會取消或修改訂閱。系統不會連線到 Netflix 等平台，節費方案是依使用者輸入的資料模擬比較。
