# SubWise AI：智慧訂閱管理 Agent

用自然語言查詢訂閱、計算費用、找出近期扣款，並在預算內規劃要保留哪些服務。

- **LLM 完全在本機執行**：Ollama + 開源模型 `qwen3.5:4b`（Apache 2.0）。不需要 API Key，也不使用任何商業 AI 服務。
- **除 LLM server 外都在 Podman 執行**：Flask 網站、Agent、SQLite。
- 可以接著討論已完成的方案，例如「Disney+ 也要留」或「預算改成 1300 元」，Agent 會沿用原本的條件重新規劃。
- 20 個端到端案例、10 個保留案例與 10 個接續討論案例的結果在 `evaluation/results/`。
- 作者：資工三 黃郁宸 411385049

| 文件（.docx 與 .pdf） | 內容 |
|---|---|
| `documents/01_專案規劃文件` | What / Why / Plan |
| `documents/02_技術報告文件` | How |
| `documents/03_自我評估報告` | 20 個測試案例、10 個保留案例、10 個接續討論案例與檢討 |

## 快速開始

網站和模型都在執行者自己的電腦上運作，沒有公開網址。第一次使用請照以下步驟，之後只需要做第 3、4 步。

1. 安裝 Podman 與 Ollama（見下方「1. 安裝」）。
2. 在 GitHub 頁面按 **Code → Download ZIP** 並解壓縮，或使用 `git clone https://github.com/AlexHuangYuchen/subwise-ai-agent.git`。
3. 開啟有 `start.ps1` 的資料夾，在空白處按右鍵選「在終端機中開啟」，執行：

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\start.ps1 -Demo
   ```

   第一次會自動下載模型（約 3.4 GB）、建立 Podman machine 並建置映像，需要等待一段時間。看到 `SubWise AI is ready` 就完成了。
4. 用瀏覽器開啟 <http://127.0.0.1:5004>，以 `student@example.com`／`subwise-demo` 登入，再按「開啟 SubWise AI 訂閱分析 Agent」。

可以依序輸入這三句試用：

```text
我想把月費降到 1000 元，ChatGPT 和 Google Drive 不能取消，請規劃方案
那 Disney+ 也要留
預算改成 1300 元
```

## 系統需求

- Windows 11 + WSL2（其他作業系統未測試）
- [Podman](https://podman.io/) 5 以上、[Ollama](https://ollama.com/download)
- 建議 16 GB 記憶體、6 GB 顯示記憶體；模型檔約 3.4 GB。沒有獨立顯示卡也能執行，但較慢。

Python 套件列在 `requirements.txt`，建置映像時會自動安裝。

## 1. 安裝

需要先有 WSL2。執行 `wsl --status` 若顯示尚未安裝，請以系統管理員身分開啟 PowerShell 執行下列指令，再重新開機：

```powershell
wsl --install --no-distribution
```

安裝 Podman 與 Ollama，完成後開啟 Ollama：

```powershell
winget install --id RedHat.Podman --exact --source winget
```

```powershell
winget install --id Ollama.Ollama --exact --source winget
```

模型會在第一次執行 `start.ps1` 時自動下載，也可以先手動下載：

```powershell
ollama pull qwen3.5:4b
```

## 2. 設定

使用預設值時可以跳過這一步，`start.ps1` 會自動建立 `agent.env`。

```powershell
Copy-Item agent.env.example agent.env
```

| 環境變數 | 預設值 | 說明 |
|---|---|---|
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | 模型伺服器；只接受本機或私有網路 |
| `OLLAMA_MODEL` | `qwen3.5:4b` | 模型名稱；拒絕 cloud 標籤 |
| `OLLAMA_TIMEOUT` | `180` | 單次呼叫逾時秒數 |
| `OLLAMA_NUM_CTX` | `8192` | 上下文長度 |
| `GMAIL_USER`、`GMAIL_APP_PASSWORD` | 空白 | 選用，Email 扣款提醒的寄件帳號與 Gmail 應用程式密碼 |
| `REMINDER_HOUR` | `9` | 每天幾點開始自動寄提醒（臺北時間） |

## 3. 建置與執行

在專案根目錄執行：

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

腳本會確認 Ollama 與模型、建立並啟動 Podman machine、建置映像、接通容器與 Ollama，最後啟動網站。看到 `SubWise AI is ready` 就完成了。

| 參數 | 用途 |
|---|---|
| `-Demo` | 同時建立示範帳號與訂閱資料，可重複執行 |
| `-Build` | 修改程式後重新建置映像 |
| `-Port 5005` | 改用其他埠 |

只想建置映像：

```powershell
podman build -t subwise:hw4 -f Containerfile .
```

網站啟動後，也可以單獨建立示範資料：

```powershell
podman exec subwise python seed_demo.py
```

開啟 <http://127.0.0.1:5004>，以 `student@example.com`／`subwise-demo` 登入，再從首頁進入 Agent。

停止（資料會保留在 `subwise_data` volume）：

```powershell
powershell -ExecutionPolicy Bypass -File .\stop.ps1
```

### Email 扣款提醒（選用）

1. 在 `agent.env` 填入 `GMAIL_USER` 與 `GMAIL_APP_PASSWORD`，再重新執行 `start.ps1`。
2. 用自己的 Email 註冊帳號，並在首頁按「開啟 Email 提醒」。

容器執行期間，每天 9:00 起自動檢查，在扣款前 7、3、2、1 天與當天寄信。之後每小時再檢查一次，補寄失敗或錯過的提醒；已寄過的不會重複寄送。電腦或容器關閉時不會寄信。

想立即檢查一次：

```powershell
podman exec subwise python send_reminders.py
```

## 4. 測試

自動化測試（不需要模型）：

```powershell
podman run --rm subwise:hw4 python -m unittest discover -s tests -t . -v
```

使用真正本地模型的 20 個案例（網站須先啟動）：

```powershell
podman exec subwise python evaluation/run_eval.py --fresh
```

加上 `--raw` 會關閉 Guardrails，作為對照組；加上 `--holdout` 改跑 10 個保留案例；加上 `--followup` 改跑 10 個接續討論案例。

## 預期輸出

- 自動化測試：`Ran 85 tests`、`OK`
- 輸入「我想把月費降到 1000 元，ChatGPT 和 Google Drive 不能取消，請規劃方案」：建議取消 Netflix 與 Disney+，剩餘月費 NT$880，下方有已驗證的方案表與執行追蹤。
- 輸入「預算 500 元，ChatGPT 和 Google Drive 不能取消，請規劃」：說明必要服務需 NT$700，沒有可行方案。
- 完成第一個方案後接著輸入「預算改成 1300 元」：沿用 ChatGPT 與 Google Drive，建議取消 Disney+，剩餘月費 NT$1,270。

## 除錯建議

| 狀況 | 處理方式 |
|---|---|
| 無法連線到 Ollama | 開啟 Ollama 後重新執行 `start.ps1`；電腦睡眠後連線中斷也用同樣方式恢復 |
| 模型下載失敗 | 確認網路後執行 `ollama pull qwen3.5:4b`，再重新執行 `start.ps1` |
| 找不到 `podman` 或 `ollama` | 確認已安裝，關閉 PowerShell 後重新開啟 |
| Podman machine 無法建立 | 確認 WSL2 已安裝並重新開機過；執行 `wsl --status` 檢查 |
| 顯示需要 rootless machine | 執行 `podman machine stop`，再執行 `podman machine set --rootful=false` |
| 回應很慢或逾時 | 關閉占用顯示卡的程式，或調大 `OLLAMA_TIMEOUT` |
| 網站沒有回應 | 執行 `podman logs subwise` 查看錯誤 |
| 5004 埠已被占用 | `start.ps1` 後面加上 `-Port 5005` |

## 容器如何連到 Ollama

Ollama 預設只接受本機連線，容器無法直接存取。`start.ps1` 利用 Podman machine 內建的 SSH，把 VM 的 `127.0.0.1:11434` 轉到主機的 Ollama，再以 `--network pasta:-T,11434` 讓容器使用這個埠。這樣不必修改防火牆，也不會把模型開放給區域網路。

## 專案結構

```text
README.md  requirements.txt  Containerfile  agent.env.example  start.ps1  stop.ps1
src/         Flask 網站、Agent、工具、記憶、Guardrails、模型介面
tests/       自動化測試
evaluation/  端到端案例與結果
documents/   規劃文件、技術報告、自我評估報告
```

## 限制

Agent 只做分析，不會取消或修改訂閱。系統不會連線到 Netflix 等平台，節費方案是依使用者輸入的資料模擬比較。
