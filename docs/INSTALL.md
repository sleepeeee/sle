# SLE 安裝契約（給 AI Agent 讀）

使用者把本倉庫網址交給你，就照這份做。一步一步來，每步先報「第幾步／共 8 步（0–7）」。**不替使用者決定授權；未確認的設定保持待確認。**

支援宿主：Windows 上的 Claude Code、Codex、Antigravity（AGY）。

## 0. 先決條件（Agent 先確認）

- 需要 git 與 Python ≥ 3.11 才能取得並執行本倉庫；缺哪個先問使用者要不要裝。
- 取得來源：`git clone https://github.com/sleepeeee/sle.git`，之後所有指令都在該目錄下執行。

## 1. 探測

```powershell
python scripts/sle_doctor.py
```

讀 JSON：`core_ok`、`missing_core`、`hosts`。依賴分級與取得方式的唯一正本是 [dependencies.json](dependencies.json)。`status: manual` 代表無法自動探測，要問使用者。缺選配工具**不得**擋住核心安裝。

## 2. 補核心依賴

只補 `missing_core`：git、python ≥ 3.11、至少一個宿主、openspec。每一項先告訴使用者要裝什麼，取得同意再裝。

## 3. 安裝 SLE 外掛

- Claude Code：`/plugin marketplace add sleepeeee/sle` 然後 `/plugin install sle@sle`
- Codex：`codex plugin marketplace add sleepeeee/sle` 然後 `codex plugin add sle@sle`
- AGY：在 clone 的目錄跑 `python scripts/stage_gemini_extension.py <你的使用者目錄>/.gemini/config/plugins/sle`（目的地必須不存在；舊版先移到 `plugins/` 以外再裝）。細節與邊界見 [hooks/README.md](../hooks/README.md)。

裝完重啟宿主，確認技能清單看得到 `sle:*`。

## 4. 首次設定（必須問使用者，不得全預設）

用一次可點選的問題集中問。每題附後果與建議。答案寫進 `~/.sle/policy.json`（個人層），專案可再覆寫。

| 要問的事 | 對應鍵 |
|---|---|
| 你有哪些 AI 訂閱／CLI？（決定審查席） | `council.seats.*.enabled` |
| 審查偏好：同源子代理／一個異質／兩個異質／加網頁席 | `council.dispatch.*` |
| 可以自動 commit 嗎？ | `git.commit`：ask／auto／never |
| 可以自動 push 嗎？ | `git.push`：ask／auto／never |
| 可以把內容送到網頁 GPT／Gemini 嗎？ | `council.seats.chatgpt／gemini_web.enabled` |
| 自主程度 | 見 skills/about/references/autonomy.md |
| 要不要綁 Google Docs 歷史紀錄？ | `history.doc_url`、`history.write` |

**審查底線**：Review 與 Drift Hunt 各至少要一個獨立席位。只有一種訂閱時，保底是**同源獨立子代理**（`dispatch-plan` 回 `subagent-only`、標「同源、非異質」）。不得把同源子代理說成異質模型，不得把主 Agent 自審說成獨立審查。

**審查配置配方**（`--scope global` 是全域，`--scope project --cwd <專案>` 是只改這個專案；`<宿主>` 是你目前用的宿主）：

| 情境 | 做法 |
|---|---|
| 只有一種訂閱（同源子代理保底） | 把 `council.seats.claude／codex／gemini／chatgpt／gemini_web.enabled` **五個全設 `false`**（宿主自己的席位本來就不會被派；其他三個是避免派到你沒有訂閱的臂）；`dispatch-plan` 回 `subagent-only` |
| 一個異質 CLI | 只留 codex 或 gemini 的 `enabled=true`，其餘 false |
| 兩個異質 CLI | codex 與 gemini 都 `true`（預設） |
| 網頁席 | `setup.confirmed` 不是 `true` 時程式一律拒派網頁席；使用者同意送網頁後才設 `true`。使用者**不同意**時，把 `council.seats.chatgpt／gemini_web.enabled` 設 `false` |
| 某階段不用某席 | `council.dispatch.<席>.<plan／ship／review／drift_hunt／muse>` 設 `off`（`merged`／`fallback` 只限網頁席） |
| 網頁席不可用時 | `council.seats.<網頁席>.fallback`：`subagent`（降同源子代理）或 `absent`（不補） |

Review 與 Drift Hunt 的保底席位不能被關掉；同一項設定也可只對單次覆寫：`--set key=JSON`。

寫入方式：`python scripts/sle_policy.py set <key> <JSON> --scope global`。做完設 `setup.confirmed=true`。之後開工前你（Agent）先 `get setup.confirmed`，是 true 就不再重問。

## 5. Google Docs 歷史紀錄（標準配備）

照 [history-template.md](history-template.md) 建使用者自己的文件，把網址設為 `history.doc_url`。**不要**索取密碼或 token，**不要**把文件設成公開。授權用各宿主自己的 Google Docs 連接器（使用者在宿主內點授權）。連不上時：對話照常，明說「歷史紀錄未保存」。

## 6. 驗證（驗能力，不是驗檔案存在）

```powershell
python scripts/sle_doctor.py
python scripts/sle_policy.py dispatch-plan --stage review --host <你的宿主> --cwd <專案>
```

`dispatch_status` 不是 `PAUSE`／`pause-no-eligible-resource` 才算審查可用。若是 `subagent-only` 且 `baseline_must_probe:true`，還要先完成宿主子代理探測（`actions` 內的 `HOST_TOOL_PROBE`），沒通過就**不算**可用。`baseline_try_spawn:true`（Claude／AGY 宿主，沒有探測通道）則由你直接試派一個宿主子代理，派得出來才算可用，派不出就回 `PAUSE` 並告訴使用者。只選網頁席時，另確認 `git-check --action push --purpose snapshot` 不是被禁止（`ask_user:true` 代表每次派發前要問你）。

**標準配備（非阻斷）**：Ego Browser、Google Docs 歷史、提示詞架構師、生產力外掛不影響核心。逐項問使用者「要裝／先略過」；略過就記下受影響功能（見 dependencies.json 的 `affects`），不卡後面的步驟。提示詞架構師與生產力外掛目前尚未隨本倉庫分發，見 [PLUGINS.md](PLUGINS.md)，一律標「未交付」。

**run-bound 驗證**（要驗宿主子代理探測時）：先 `sle_policy.py lock --cwd <專案> --run-id install-check-1`，再 `dispatch-plan ... --run-id install-check-1`，照 `actions` 的 `HOST_TOOL_PROBE` 做並寫 receipt，重跑 `dispatch-plan` 確認 `capability_probe_state` 變成已觀測。

## 7. 新專案

在專案目錄跑 `/sle:init`。專案繼承全域設定；**init 完成後由你（Agent）把該專案的審查配置展示給使用者確認，允許覆寫**（`--scope project`）。

## 重跑、修復、更新

整份流程可重跑：探測 → 只補缺 → 不覆寫既有 `~/.sle/policy.json`。

**一般使用者更新**（從 GitHub 安裝的）：
- Claude Code：`claude plugin marketplace update sle`，再 `claude plugin update sle@sle`，重啟宿主。
- Codex：`codex plugin marketplace upgrade sle`，再 `codex plugin add sle@sle`。
- AGY：重新 clone 或 pull 後，照第 3 步的 staging 指令（目的地先移走）。

[RELEASE.md](../RELEASE.md) 是**維護者**的發布與部署流程，一般使用者不必看。

## 選配環境變數

`SLE_CONTACT_EMAIL`：給 OpenAlex 文獻搜尋提高速率的聯絡信箱，使用者自己設，沒設也能用。

## 不要做的事

不要替使用者購買或訂閱任何服務；不要把 token／Cookie 貼進對話；不要把個人路徑寫進本倉庫。
