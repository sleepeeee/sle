# Claude 候選設計稿（共同契約）

基準 `de65d8d`（v0.9.43）。分支 `redesign/autonomous-explore-claude`。證據來源：同目錄 `inv-core.md`、`inv-research.md`、`history-retro.md`、`hosts.md`、`baseline-and-handoff.md`。

## 0. 根因（依證據）

| 觀察 | 位置 | 根因判斷 | 替代解釋（證據能否區分） |
|---|---|---|---|
| 探索卡一開就被當確認級 | `templates/exp.md:69` 預設帶「事前判別對照」＋ `hypothesis-lifecycle-ops:27` 見節即剝奪降級 | 範本預設值鎖死（規則對，預設錯） | 研究者本就想做確認（G8 批 6 起帳 16 分鐘開兩卡，但結果自承非首次推導 → 偏向預設造成） |
| explore 不能試算、必問、必跑 muse | `explore:12,15,18,20,30,31` | 固定儀式寫進中心思想與 description | 使用者 /goal 明文要求不問（history-retro §7）→ 部分是授權寫法，不全是框架 |
| AI 代決越上游越不自由 | explore:15 vs plan:14、research-run:81 | 沒有統一模式與代決紀錄 | 無 |
| 收尾行政 46%、B3 卡關 9.5 h | history-retro §3、§6 | 帳本／共享檔競寫／證據雜湊（工具與流程），不是探索提示詞 | 單一宿主（Codex），不能推廣到 Claude |
| 審查載入 113 KB | inv-core 載入表 | council.md 名義故障才讀、實際每次讀 | 無 |

不做的事：不改 `--cwd` 守門決策（使用者已決定不加程式守門）、不改 `scientific-hypothesis-lifecycle-v1.md`（digest 鎖）、不改 council 席位與帳本計席規則、不動起跑單（AGENTS.md 現行契約：花錢計算只在簽好的條件式起跑單內）。

## 1. 架構

```
使用者授權（聊天原話／goal 固定句／autopilot 開始／專案常設決策）
        │  決定模式：interactive（預設）｜assisted｜autonomous
        ▼
  explore 循環 ─┬─ 問題樹：事實／偏好／授權／需實測 四類節點
               ├─ 事實 → 自己查 或 依缺口派原生角色（prior-art／lit-scout／falsifier）
               ├─ 需實測 → probe-<slug>/（授權內）→ 結果只當候選假說
               ├─ 偏好／取捨 → interactive 問；assisted/autonomous 在授權內 AI-PROXY
               ├─ 挑戰假設 → falsifier 角色／rigor／muse（有競爭方向且值得才叫）
               └─ 答後重算依賴；已核實決定不重問
        │  出口：共享理解摘要＋一句 what（研究主張寫成可偽證）＋AI-PROXY 清單
        ▼
  plan / research-goal → ship / research-run（正式關卡、預登記、三關、終驗：不變）
        │  plan/ship 發現方向錯 → 回 explore（interactive 問；autonomous 授權內 AI-PROXY）
```

## 2. 模式與代決（單一正本：`skills/about/references/autonomy.md`）

| 模式 | 誰給 | AI 可自決 | 必停 |
|---|---|---|---|
| interactive（預設） | 不用給 | 查事實、挑戰假設、提推薦 | 偏好與取捨要人答；方向核准 ≠ 執行授權 |
| assisted | 使用者原話列出可委派的類別 | 委派類別內的可逆事項 | 其他取捨問人 |
| autonomous | 使用者原話／goal 固定句／autopilot「開始」／專案常設決策，須寫明範圍 | 範圍內選推薦項 | 硬停清單 |

- 切換只能由使用者授權；AI 不自升級；沒回應不是同意；AI 代決不是使用者批准。
- **硬停清單**（任何模式）：額外付費或超出已簽上限、範圍外的不可逆操作、改預登記判準／門檻／停損（要使用者原話）、實體新實驗、改研究使命、憑證。遇到就停該路線、記證據、做其他合法工作。
- **AI-PROXY 紀錄**（一行、可 grep，寫在該階段原本的紀錄處，不建新帳本）：
  `AI-PROXY｜YYYY-MM-DD｜模式｜決定：…｜依據：…｜可逆：是｜異議／被放棄的選項：…`
  不可逆的事不能用 AI-PROXY。使用者事後否決 → 原行下追加 `否決：…`，不刪原行。

## 3. 原生角色

- **正本就是 `agents/<role>.md`**（Claude plugin 原生格式，只用標準欄位 name/description/tools/model）。Claude 自動發現，呼叫名 `sle:<role>`。
- **Codex**：`scripts/gen_codex_agents.py --dest <目錄>` 安裝時才從 `agents/*.md` 轉成 `sle-<role>.toml`（不提交生成物 → 沒有 drift）。`--dest` 必填，不預設寫 `~/.codex/agents`。唯讀在 Codex 只能由父 session `-s read-only` 保證，TOML 不寫 sandbox_mode。
- **其他宿主 fallback**：讀 `agents/<role>.md` 本文當提示詞，交給宿主通用子代理，同一信封，回報標 `fallback`。角色完全不可用 → 主代理自己查並說明少了哪層。
- 角色（3 個，取代 4 個 scout）：
  - `prior-art`：外部現成方案；通道 tech（預設）／community／video（問題問口碑或教學影片時）。
  - `lit-scout`：`aero search` 挑 3–5 篇，不下載不入庫。
  - `falsifier`：唯讀，用量綱、極限、守恆、對稱、競爭解釋攻擊一個主張或方案，回報最可能推翻它的觀測（history-retro：EXP-405 守恆式誤套是凍結前才被抓到）。
- 信封：問題｜why-now｜決策準則｜已知（不要重找）｜授權邊界｜來源版本。問題或決策準則空 → `INVALID_BRIEF`。
- 回程：結論｜證據（出處＋版本／日期）｜實際用的工具與通道｜失效通道｜限制｜影響哪個決定。
- 派工：依缺口；單點查證自己做；不固定派工數；interactive 下一次派 ≥3 先講預估成本。角色回程是線索，**不計入任何 Council 席位**（muse/review/drift 只經 council.py／direct seat）。寫入型子代理必須分到互不重疊的路徑或序列化。

## 4. 探索與驗證邊界

- explore 可在授權內開 `probe-<slug>/`（算力去哪裡跑依專案規則）。
- EXP 範本「事前判別對照」改為**選用段**（預設不帶，確認級重要假說才加），ledger 規則不變（有該段即確認級）。
- 補明文通道：probe／exploratory 結果可列為**候選假說來源**（標 exploratory＋路徑），永不當確認證據；確認要新的預登記＋新資料或合法判準。
- 不變：預登記與凍結、不回填、留出只用一次、負對照、n 與多重比較、三關、終驗、預算不重置、前批阻塞不可繞過。

## 5. 呈現（單一正本：`skills/about/references/presentation.md`）

簡單問題用文字；比較用表；依賴用樹；時序用流程；數據用帶單位與來源的圖（走 fig，真實原始資料）。Markdown/ASCII 是基線，Mermaid 只在宿主會渲染時用，否則給等價 ASCII；必要時自足離線 HTML（無外部 script、無私密資料）。示意圖標「示意」。標示：觀察／推論／候選／AI-PROXY／使用者決定／未知。

## 6. 實作分工（檔案互不重疊）

| 線 | 擁有的檔 |
|---|---|
| I1 角色 | `agents/*`、`scripts/gen_codex_agents.py`、`skills/explore/references/delegation.md`（新）、刪 `skills/explore/references/scout-pool.md` 與 `prompts/scouts/`、`AGENTS.md`、`RELEASE.md` |
| I2 探索與模式 | `skills/explore/SKILL.md`、`skills/about/SKILL.md`、`skills/about/references/autonomy.md`（新）、`skills/about/references/presentation.md`（新）、`skills/plan/SKILL.md`、`skills/ship/SKILL.md`、`skills/autopilot/SKILL.md`、`skills/consolidate/SKILL.md`、`README.md` |
| I3 研究面 | `skills/exp/**`、`templates/exp.md`、`skills/research-goal/**`、`skills/research-run/**`（不含 `scientific-hypothesis-lifecycle-v1.md`）、`skills/lit/**`、`skills/fig/**`、`skills/debug/**` |
| I4 審查載入 | `skills/about/references/council.md`、`skills/about/references/policy.md`、`skills/review/**`、`skills/drift-hunt/**`、`skills/muse/**`、`prompts/*.md`（不含 scouts）、`skills/rigor/**`、`skills/init/**` |

版號、manifest、commit 由主代理最後統一做。
