# sle hooks 註冊

Hook 腳本共用，但事件 manifest 依宿主分開：Claude 與 Codex 由各自 plugin manifest 指向
`hooks/claude-codex-hooks.json`；AGY 讀 plugin 根目錄的 `hooks.json`（Gemini CLI 宿主已於 2026-12-10 退役）。

source 的 `hooks/hooks.json` 刻意保持 `{"hooks":{}}`，避免 Claude/Codex/AGY 的事件 schema 互撞。AGY 部署走 `scripts/stage_gemini_extension.py`（複製來源並排除本機殘留，步驟見 `RELEASE.md`）。

## 現有 hook

| Hook | matcher | 做什麼 |
|---|---|---|
| `post_tool_use_index.py` | `Edit\|Write\|MultiEdit`（PostToolUse） | **不預設註冊**（手動或專案自行掛載；ship 第 7 步兜底）；掛載後為知識卡寫入即向量索引（best-effort 即時增量）——三重 guard（工具名 / 知識卡路徑 / sle 專案）皆滿足才 spawn `_run_index.py` 背景執行；引擎（mcall）未裝 → WARNING + exit 0、不阻擋寫入 |
| `pre_tool_use_notes_guard.py` | `Read`（PreToolUse） | **僅 Claude Code**。只攔 `Read` 整檔讀逾 30KB、不攔 `Write`；守衛集合只有 `.rsx/notes/log*.md`（含當月活檔 `log.md` 與 `notes/archive/` 同名檔）與 `.rsx/notes/backlog/<ID>.md`，被擋時提示改用 `grep` 或 `offset`／`limit` 取段。三份知識目錄刻意不守（Q2 只提示不阻擋；目錄靠 grep 按需讀）。`status.md` 與 `BACKLOG.md` 明確不守衛（寫入端已封頂，再擋會把剛放行的檔讀死）。AGY 不覆蓋——它們讀另外兩份 manifest（見下方載入實測）。**Codex 讀的是同一份**：`.codex-plugin/plugin.json` 的 `hooks` 欄就指 `hooks/claude-codex-hooks.json`，所以它理論上會載入本 guard，但**尚未實測**（第二個 `PreToolUse` matcher 的實際行為待測），不要把「同一份檔」當成「已經生效」 |

| `pre_tool_use_qualification_guard.py` | `Write\|Edit\|MultiEdit\|apply_patch`（PreToolUse） | **僅 Claude Code（註冊於同一份 manifest）**。擋代理把檔案寫進 `~/.sle/qualification/`——那是 `contract-check` 讀的兩份資格紀錄（`support/` 由 `scripts/qualification_records.py` 在 L1∧L2 通過時寫、`grants/` 只有使用者手簽），代理能寫就等於自報資格。讀取不受限。上限如實寫：它只看宿主工具的呼叫參數，`Bash` 重定向繞得過，真正的支點是產生者那邊「驗不過就寫不出來」；AGY 的 manifest 刻意不列；Codex 指同一份檔但**未實測** |
| `kb_hooks.py` | 見下「知識鉤子」 | 按事件給方法，具檢索權限才附專案線索。只提示、不阻擋。 |
| `council_dispatch_guard.py` | `Bash\|PowerShell\|shell\|exec_command`（PreToolUse） | 只保護派發與等待。宿主管理背景作業，先保存完整輸出，再從檔案取片段。需要等待時按原派發編號設期限。 |

Claude／Codex 的共用 shell 事件無法可靠辨識任務模式。兩種模式都保留脫離宿主、管線截斷或遮蔽輸出、按全機行程名等待及無期限等待的防護。正常呼叫不附加用法說明，回覆內容由研究者判讀。

`post_tool_use_index.py` 的背景索引邏輯（鎖協定、collection 範圍、standalone 模式供
`/sle:ship` 第 7 步前景呼叫）全在 `_run_index.py`；細節見該檔 docstring。

## 改動後生效

改了 `hooks.json` 或任一 hook 腳本後：

```bash
/plugin update sle@sle && /reload-plugins
```

（或重啟 session）。發布一個版本要動**四份檔、五處**：三份有 `version` 欄的宿主 manifest
（`.claude-plugin/plugin.json`、`.codex-plugin/plugin.json`、根目錄 `plugin.json`）
一起 bump 到同一版號，加上 `.claude-plugin/marketplace.json` 的**兩個 description 欄**
（頂層 `description` 與 `plugins[0].description`；那檔沒有 `version` 欄，不是版號來源）。
directory-source plugin 靠 version 變化才更新 cache，漏一份該宿主就繼續跑舊版；marketplace 那兩欄沒同步，
`codex plugin list` 就會講出錯的版號。正本見根目錄 `AGENTS.md`。

## 驗證 hook 真的有載入

```bash
# PostToolUse auto-index：用 Claude/Codex 的 Write 或 Edit 工具（不是 shell echo/redirect——
# hook matcher 只認 Write/Edit/MultiEdit 這三個工具事件，echo 不會觸發）在 sle 專案寫一張知識卡，
# 例如請 AI「在 .rsx/knowledge/REF-test.md 寫一行測試文字」，稍等幾秒（背景執行）後檢查：
cat .rsx/run/index.log

# 手動 stdin payload 模擬（不需真的觸發 Write 事件、直接測 hook 本體是否運作）：
# file_path SHALL 給絕對路徑（guard 從 file_path 自身目錄找專案根、與 payload 的 cwd 無關，
# 也與呼叫時的實際 process cwd 無關——這是 review 修過的跨專案 bug 修正，見 CLAUDE.md）
echo '{"tool_name":"Write","tool_input":{"file_path":"<你的-sle-專案根>/.rsx/knowledge/REF-test.md"}}' \
  | python "${CLAUDE_PLUGIN_ROOT}/hooks/post_tool_use_index.py"
```
## OpenSpec scaffold guard

`openspec_scaffold_guard.py` 以相同 path policy 配接三個宿主：Claude/Codex/AGY 的 `PreToolUse`。高階寫入工具若目標是沒有 `.openspec.yaml` 的 active change（包含手寫 metadata 本身）會被拒絕；先跑 `openspec new change "<name>"`。已有 metadata 的 artifact、`openspec/specs/**`、`openspec/changes/archive/**` 放行。

限制：這個 hook 不攔 Shell 重導向或 Python/sed/awk 直接寫檔；它是防止 agent 誠實但偷懶手刻 change 的窄 guard，不是完整安全邊界。Claude/Codex 與 AGY 的輸出 JSON 由腳本依事件自動切換。

手動 self-check：

```powershell
py -3.11 C:/sle/hooks/test_openspec_scaffold_guard.py
```

## 資格紀錄寫入安全網（`pre_tool_use_qualification_guard.py`）

給 AI 看的：`check_goal_ledger.py contract-check` 判「接收宿主支援」與「授權」兩維時，讀的是
`~/.sle/qualification/` 下的兩份 JSON。誰都能寫那個目錄，這兩維就退回自報。本 hook 擋住寫入工具
（`Write`／`Edit`／`MultiEdit`／`apply_patch`，含 patch 本文裡的路徑）碰那個目錄，被擋時講清楚兩條正路：
支援紀錄跑 `python -B scripts/qualification_records.py`（該宿主的 L1∧L2 真的過才寫得出來），
授權紀錄請使用者本人簽到 `grants/`。

已知上限（不得在別處宣稱成「代理無法偽造」）：

- 它看的是宿主送來的工具呼叫參數。`Bash` 的 `echo … > ~/.sle/qualification/…` 不是寫檔工具呼叫，擋不到。
- 真正的支點在產生者：`record_support()` 在該宿主 L1 或 L2 沒過、或安裝處那份契約與被驗 commit 位元組不同時
  什麼都不寫。守門只是讓「那個目錄裡的檔不是代理寫的」這件事在正當流程裡站得住。
- `QUAL_ROOT` 與產生者各持一份常數（hook 不能 import `scripts/`，那會在 hook 啟動時跑 git）；
  測試檔有一條斷言兩側相同，改路徑只改一邊就會紅。

手動 self-check：

```bash
python C:/sle/hooks/test_qualification_guard.py
```

七組案例，含六條**反向對照**（寫本體同名檔、`qualification.bak/`、同父目錄的別子目錄、`~/.sle/` 其他檔、
讀取該目錄、非寫檔工具）——只驗「種錯會紅」的守門抓不到「守門太窄」，所以合法輸入必須放行這條是硬性案例。
變異測試（太寬／太窄／搬家三型各自轉紅）在
`C:/sle_speace/openspec/changes/research-qualification-producers/evidence/producer-writer/mutate.py`。

### 宿主載入實測（誠實標）

| 宿主 | manifest | 狀態 |
|---|---|---|
| Claude Code | `hooks/claude-codex-hooks.json`（plugin 通道） | 註冊完成；測試檔綠；照宿主的真實呼叫形態（`CLAUDE_PLUGIN_ROOT` ＋ stdin）實測過寫 `grants/x.json` 得到 `permissionDecision=deny`、寫本體檔無輸出。**尚未**在真的 session 裡讓代理親手寫那個目錄 |
| Codex | 同上 | **未實測** |
| AGY | 根目錄 `hooks.json` | 刻意不列 |

## notes 讀取安全網（`pre_tool_use_notes_guard.py`）

給 AI 看的：`.rsx/notes/log*.md` 與 `backlog/<ID>.md` 是越寫越長的檔，整檔 `Read` 一個
200KB 的月檔等於把整個 context 換成舊帳。本 hook 在 `Read` 之前擋掉「整檔讀逾 30KB」
這一種讀法，並提示改用 `grep` 或 `offset`／`limit` 取段。它不擋 `Write`，也不管
`status.md` 與 `BACKLOG.md`（那兩檔由寫入端預算封頂，讀取端再擋會把剛放行的檔讀死）。

已知上限：只攔 `Read` 工具。`Bash` 的 `cat`／PowerShell 的 `Get-Content` 讀同一個檔它看不到——
這是提示網，不是強制品管，真正的封頂在寫入端（`scripts/sle_upgrade.py`）。

手動 self-check：

```bash
python C:/sle/hooks/test_pre_tool_use_notes_guard.py
```


### 宿主載入實測（誠實標，未測前不得宣稱多宿主）

| 宿主 | manifest | 狀態 |
|---|---|---|
| Claude Code | `hooks/claude-codex-hooks.json`（plugin 通道） | 註冊完成；測試檔綠 |
| Codex | 同上（`.codex-plugin/plugin.json` 的 `hooks` 欄指這份） | **尚未驗證觸發**——2026-11-17 以 0.8.98 隔離執行未見載入警告，但 Codex 回報沒有原生 `Read` 工具，沒有發生 `Read` 事件；不能推論 matcher 已生效或被忽略。0.8.99 尚未安裝 |
| AGY | plugin 根目錄 `hooks.json`（本 guard 未列入） | 預設不含此 guard（刻意不加） |

Codex 實測須先確認安裝版本，再用隔離專案中超過 30KB 的測試檔，確認宿主實際送出原生
`Read` 整檔事件；只有事件被 guard 拒絕才算通過。指定 offset／limit 的部分讀取本來就放行，
不能作為拒絕測試。沒有 `Read` 事件或沒有警告，均不足以證明 matcher 已載入或生效。
若出現 hook 載入錯誤或警告，再依 tasks 6.5 處理。

## 知識鉤子（`kb_hooks.py`）

獨立審查只讀派件。派遣端負責乾淨上下文及讀取範圍，不能用 Hook 靜默推斷審查資格。巢狀審查、明示審查、身分殘缺或矛盾時保持靜默。工作區只採宿主明示的有效目錄，必須唯一指向同一個 SLE 專案。環境變數與工具目標不能選根。含上層跳轉、跨根、巢狀另一專案與連結改道的目標略過。入口檔連結改道不讀。

**完全沒有角色欄位**時只給不含專案內容的方法，不檢索、不讀設定、不碰提醒狀態。

- 開場按需查現況與原件。壓縮後仍可接手，普通提問與搜尋不重播。
- 支援寫前事件的 Write 或單檔新增補丁，建立 reports 頂層 Markdown 或 scripts、tools 直屬工具（排除 test_ 開頭）前提醒查重。建立報告後須有 Write 回報 create，或單一 Add File 補丁有明確成功結果且無失敗訊號，才提醒按需留下發現。修改、混合補丁、結果未知略過。依新建動作提示，同題另建一份可能再次收到。
- AGY 只在開場提供這段方法。純方法不為工具事件新增待送紀錄。

**自動檢索**限宿主明示 `thread_source=user` 且無其他角色欄位的主持者，或帶有效識別碼的工作代理。等價欄位一起核對。宿主可能省略身分。

沒有提示時，主持者仍可按題目用 `kb_index.py query` 查相關目錄列，再讀原文。無須回執或重複寫卡。

**多工作樹。** 查詢會一併比對同一個 git 倉庫裡其他分支、遠端追蹤分支與分離頭工作樹已提交、目前 HEAD 沒有的卡，只讀已提交的物件：不 fetch、不進別的工作樹資料夾、看不到未提交與被忽略的內容。結果以「HEAD＋未併入的 ref 尖端」為鍵快取在 `.rsx/run/kb-index/elsewhere.json`，ref 沒動不重掃；最多掃最近 40 個未併入的 ref，超過的在查詢範圍那行標明沒掃。專案不要這項功能時在 `.rsx/sle.lock` 加 `kb_elsewhere: off`。三份目錄是可重建的衍生物，建議不納入版控（加進 `.gitignore`）：各線只提交自己的卡時，被追蹤的目錄一定落後，合併還會衝突；衝突時跑一次 `kb_index.py build` 即可重生。
`INDEX.md`（知識卡）、`ASSETS.md`（可重用工具與文件）、`DECISIONS.md`（使用者定案，來源 `.rsx/user-decisions/`）。目錄格式隨外掛版本演進：共用同一專案的宿主要一起更新，否則舊版外掛會把目錄重建成舊格式，新的標示（同號、交接逐項）會時有時無。 標題與路徑會寫進目錄：外形像金鑰的標題退回檔名、路徑像金鑰的檔不列，但這只是樣式偵測，擋不住任意形式的秘密；要保密的交接資料不要提交，或用 `.gitignore` 排除。
這支 hook 在下列時機拿當下文字去比對目錄，命中就把少量列（含來源路徑）注入上下文；列只是指針，不是證據：

下表限可檢索的事件，實際投遞應另核對宿主版本及事件。成果提醒限可辨識的主代理和同一工作階段。可辨識的新提問或 SessionStart 明示 compact、clear 後可再提醒，普通恢復不重置。延後補送也算一次，先寫卡則取消待送。AGY 連續相同提問可能合併。既有工作階段狀態逾七天未用可被清理，含尚未送出的提示。Shell 寫檔、非標準路徑或缺事件時，依[研究文件指引](../skills/research-run/references/execution-and-delivery.md#研究文件怎麼讀寫)接手。

標記：**原生**＝事件當下注入；**事後**＝動作完成後才提示；**部分**＝等到可注入的事件補送；**不支援**＝宿主沒有能注入的事件。

| 行為 | Claude Code | Codex | Antigravity |
|---|---|---|---|
| 新提問檢索 | 原生（`UserPromptSubmit`） | 原生（同一份註冊） | 原生（`PreInvocation` 的 `injectSteps`） |
| 搜尋後附目錄（INDEX／ASSETS／DECISIONS） | 原生（Grep、shell 內 grep/rg/findstr/Select-String） | 原生，只有 shell 搜尋（Codex 沒有 Grep 工具） | 部分（`PostToolUse` 只記錄，下一次可注入時有餘裕才補注） |
| 提問使用者／寫卡前查定案 | 原生（`PreToolUse` 的 AskUserQuestion、ExitPlanMode、寫卡） | 只有寫卡前（沒有 AskUserQuestion） | 不支援 |
| 新建工具檔前查資產 | 原生（Write 新檔到工具目錄） | 原生（apply_patch 新檔） | 不支援 |
| 新建主報告前查既有資產 | Write 建立 reports 頂層 Markdown 時用檔名及可得標題查詢 | apply_patch 新增檔同左 | 不支援 |
| 使用者定案後提醒寫 UD 卡 | 原生（AskUserQuestion／ExitPlanMode 之後，下一次提問或 SessionStart 補送） | 不支援（沒有對應工具） | 不支援 |
| 寫出成果時提醒寫卡 | 原生（寫出報告或實驗成果後，每個提示週期一次，專用交接目錄 _handoff 除外） | 同 Claude（apply_patch） | 部分（下一次可用的提問或 SessionStart 補送） |
| 目錄新鮮度 | 檢索前先 `kb_index.ensure`（簽章沒變就秒回） | 同 | 同 |
| 其他分支已提交的卡 | 開場提示張數；提問與搜尋時跟本地列一起比對，列尾標「他處未整合」與來源 | 同 | 同（限可注入的事件） |

規則：只用 additionalContext／injectSteps，**從不** deny／block；無命中、非 SLE 專案、`SLE_COUNCIL_NESTED=1`（審查臂與 direct seat）、名單外或型別不明的子代理（工作名單見 `kb_index.WORK_AGENTS`，型別轉小寫核對）、
任何例外 → 無輸出、exit 0。
gitignore 無法核實（git 工作樹內批次查詢逾時、git 起不來、逐檔查詢全錯）→ 目錄不重建、保留上一版、本次不檢索不輸出，60 秒內不重跑 git；`kb_index.py check` 會說明原因。宿主的 hook 環境 PATH 沒有 git 時，知識提示會一直靜默（換來不把私有檔收進目錄）。
同一提問週期、同一代理的同一列只推一次（狀態在 `.rsx/run/kb-hooks/`；沒有 session id 就不去重）；新提問、來源檔大小或修改時間變動、compact／clear 後都會再推。每個查詢只看前幾名，推過的不拿後面的列遞補；多份目錄都命中時每份至少一列，總數最多 5 列。
既有 AGENTS.md 缺知識入口句時，升級在檔尾補一句（原文不動）；沒升級的舊專案只在獲准檢索時由 `SessionStart` 補注同一句（`kb_index.KB_ENTRY`）。
向量索引鉤子 `post_tool_use_index.py` 不再預設註冊（程式與測試保留，ship 第 7 步的兜底索引照舊）。

已知上限：子代理靠型別名單辨識，違規把審查派給名單內型別會被注入；檢索是字面比對（相對 idf），
同義詞撞不到；第一次在大型專案建目錄約 10 秒（之後秒回），timeout 設 30 秒。

手動 self-check：

```bash
python C:/sle/hooks/test_kb_hooks.py
python C:/sle/scripts/kb_index.py --self-check
```

### 宿主載入實測

Claude Code 與 Codex 共用 `hooks/claude-codex-hooks.json`，AGY 用根目錄 `hooks.json`。驗收分開記錄註冊、實際事件與 Agent 收件。Claude Code 學校路徑實測有 Write 建立訊號，Codex 原生壓縮事件可省略角色。此表為註冊與處理能力。Codex 真實 apply_patch 與 AGY 事件投遞未驗證，須另查當次宿主收件紀錄。版本與未覆蓋項留在當次 Change 驗收紀錄。
