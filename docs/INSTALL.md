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
| 可以把內容送到網頁 GPT／Gemini 嗎？ | `consent.web_transfer`：allow／deny（沒問過是 `unasked`） |
| 可以用付費資源嗎（API 額度、雲端算力）？ | `consent.paid_resources`（技能層級約定：程式未強制，花錢前 Agent 照它問） |
| 異質席耗盡時，可以降級用同源子代理嗎？ | `consent.cli_fallback`（沒 allow 時 `dispatch-plan` 回 `PAUSE`） |
| 自主程度 | `autonomy.mode`：interactive／assisted／autonomous（見 skills/about/references/autonomy.md） |
| 新任務如何舉證？ | `governance.mode` 預設 `guarded`，可選 `trust` |
| 新研究每關各動作要幾席？ | `research.min_seats` 為 1–3，預設 2，舊任務不變 |
| 有自備的降級後端嗎？（多數人沒有，留空） | `council.fallback.custom_backends`：目前只認 `school-agent`；沒列就不探測、不呼叫 |
| 要不要綁 Google Docs 歷史紀錄？ | `history.doc_url`、`history.write` |

新任務先看單次明示設定，再看專案、全域及公開預設。例如單次設定可用 `--set governance.mode=trust`，先確認這是新任務。舊任務與進行中的工作沿用原模式。Guarded 用帳本協助驗證，Trust 以工作紀錄、原件與獨立審查驗證。兩者的研究標準、審查預算、權限和已撤回資格都不變。只有使用者明示才在安全交接點換模式，見[政策](../skills/about/references/policy.md)與[研究交接](../skills/research-run/references/research-seats.md)。

**審查底線**：Review 與 Drift Hunt 各至少要一個獨立席位。只有一種訂閱時，保底是**同源獨立子代理**（`dispatch-plan` 回 `subagent-only`、標「同源、非異質」）。不得把同源子代理說成異質模型，不得把主 Agent 自審說成獨立審查。

**審查配置配方**（`--scope global` 是全域，`--scope project --cwd <專案>` 是只改這個專案；`<宿主>` 是你目前用的宿主）：

| 情境 | 做法 |
|---|---|
| 只有一種訂閱（同源子代理保底） | 把 `council.seats.claude／codex／gemini／chatgpt／gemini_web.enabled` **五個全設 `false`**（宿主自己的席位本來就不會被派；其他三個是避免派到你沒有訂閱的臂）；`dispatch-plan` 回 `subagent-only` |
| 一個異質 CLI | 只留 codex 或 gemini 的 `enabled=true`，其餘 false |
| 兩個異質 CLI | codex 與 gemini 都 `true`（預設） |
| 網頁席 | `consent.web_transfer` 不是 `allow` 時程式一律拒派網頁席。使用者**不同意**時設 `deny`（並可把 `council.seats.chatgpt／gemini_web.enabled` 設 `false`） |
| 某階段不用某席 | `council.dispatch.<席>.<plan／ship／review／drift_hunt／muse>` 設 `off`（`merged`／`fallback` 只限網頁席） |
| 網頁席不可用時 | `council.seats.<網頁席>.fallback`：`subagent`（降同源子代理）或 `absent`（不補） |

Review 與 Drift Hunt 的保底席位不能被關掉；同一項設定也可只對單次覆寫：`--set key=JSON`。

寫入方式：`python scripts/sle_policy.py set <key> <JSON> --scope global`。每一項授權逐項寫入；三個 `consent.*` 都問完才把 `setup.confirmed` 設成 `true`（它只是「首次設定已跑過」的紀錄，不代表任何授權）。舊版只設了 `setup.confirmed=true` 的使用者：三項授權會是 `unasked`，網頁席暫時不派，補問即可。全域 `deny` 不能被專案層推翻。之後開工前你（Agent）先讀對應鍵，已是 `allow`／`deny` 就不再重問。專案層的確認由 `/sle:init` 在初始化時展示並存檔。

## 5. Google Docs 歷史紀錄（標準配備）

照 [history-template.md](history-template.md) 建使用者自己的文件，把網址設為 `history.doc_url`。**不要**索取密碼或 token，**不要**把文件設成公開。授權用各宿主自己的 Google Docs 連接器（使用者在宿主內點授權）。連不上時：對話照常，明說「歷史紀錄未保存」。

## 6. 驗證（驗能力，不是驗檔案存在）

```powershell
python scripts/sle_doctor.py
python scripts/sle_policy.py dispatch-plan --stage review --host <你的宿主> --cwd <專案>
```

`dispatch_status` 不是 `PAUSE`／`pause-no-eligible-resource` 才算審查可用。`fallback-only` 只在 `fallback_ladder` 不為空時可用（程式在空階梯時已改回 `PAUSE`）。若是 `subagent-only`（單一訂閱保底），不需要另外探測：各宿主都能派原生子代理，這是基本能力；實際派不出去時才回 `PAUSE` 並告訴使用者，不得改由主 Agent 自審。只選網頁席時，另確認 `git-check --action push --purpose snapshot` 不是被禁止（`ask_user:true` 代表每次派發前要問你）。

**完整安裝必備（`full_install`）**：Ego Browser、Google Docs 歷史、提示詞架構師、生產力外掛。它們不是核心執行必要，但完整首次安裝要逐項完成：

- Ego Browser：Windows 到 https://lite.ego.app/ 下載安裝程式並執行，開啟 ego lite 完成 onboarding，再開新終端機讓 PATH 生效。
- Google Docs 歷史：照 [history-template.md](history-template.md) 建自己的文件，設 `history.doc_url`。
- 兩個外掛：見 [PLUGINS.md](PLUGINS.md)；無法探測，使用者明說裝好才記進 `setup.acknowledged`。

使用者拒絕或無法授權時，不冒稱完成：`sle_doctor.py` 會回 `full_ok:false` 與 `incomplete_full`，你要對使用者寫「完整設定尚未完成」及受影響能力（`affects`）。核心工作（`core_ok:true`）照常，不被擋。執行期的局部故障（Docs 暫時連不上）不等於安裝未完成。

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
