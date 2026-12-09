# sle hooks 註冊

Hook 腳本共用，但事件 manifest 依宿主分開：Claude 與 Codex 由各自 plugin manifest 指向
`hooks/claude-codex-hooks.json`；Gemini source 是 `hooks/gemini-hooks.json`，以
`scripts/stage_gemini_extension.py` 產生其固定要求的 `hooks/hooks.json`；AGY 讀 plugin 根目錄的 `hooks.json`。

source 的 `hooks/hooks.json` 刻意保持 `{"hooks":{}}`，避免 Claude/Codex/Gemini 的事件 schema 互撞。Gemini 不可直接 `gemini extensions link C:/sle`；validator 會通過，但 runtime 不會載入 guard。必須先 staging：

```powershell
$version = (Get-Content -Raw C:\sle\gemini-extension.json | ConvertFrom-Json).version
$stage = Join-Path $env:LOCALAPPDATA "sle\gemini\$version"
python C:\sle\scripts\stage_gemini_extension.py $stage
gemini extensions link $stage
```

## 現有 hook

| Hook | matcher | 做什麼 |
|---|---|---|
| `post_tool_use_index.py` | `Edit\|Write\|MultiEdit`（PostToolUse） | 知識卡寫入即自動向量索引（best-effort 即時增量）——三重 guard（工具名 / 知識卡路徑 / sle 專案）皆滿足才 spawn `_run_index.py` 背景執行；引擎（mcall）未裝 → WARNING + exit 0、不阻擋寫入 |
| `pre_tool_use_notes_guard.py` | `Read`（PreToolUse） | **僅 Claude Code**。只攔 `Read` 整檔讀逾 30KB、不攔 `Write`；守衛集合只有 `.rsx/notes/log*.md`（含當月活檔 `log.md` 與 `notes/archive/` 同名檔）與 `.rsx/notes/backlog/<ID>.md`，被擋時提示改用 `grep` 或 `offset`／`limit` 取段。三份知識目錄刻意不守（Q2 只提示不阻擋；目錄靠 grep 按需讀）。`status.md` 與 `BACKLOG.md` 明確不守衛（寫入端已封頂，再擋會把剛放行的檔讀死）。AGY／Gemini 不覆蓋——它們讀另外兩份 manifest（見下方載入實測）。**Codex 讀的是同一份**：`.codex-plugin/plugin.json` 的 `hooks` 欄就指 `hooks/claude-codex-hooks.json`，所以它理論上會載入本 guard，但**尚未實測**（第二個 `PreToolUse` matcher 的實際行為待測），不要把「同一份檔」當成「已經生效」 |

| `pre_tool_use_qualification_guard.py` | `Write\|Edit\|MultiEdit\|apply_patch`（PreToolUse） | **僅 Claude Code（註冊於同一份 manifest）**。擋代理把檔案寫進 `~/.sle/qualification/`——那是 `contract-check` 讀的兩份資格紀錄（`support/` 由 `scripts/qualification_records.py` 在 L1∧L2 通過時寫、`grants/` 只有使用者手簽），代理能寫就等於自報資格。讀取不受限。上限如實寫：它只看宿主工具的呼叫參數，`Bash` 重定向繞得過，真正的支點是產生者那邊「驗不過就寫不出來」；AGY／Gemini 的 manifest 刻意不列；Codex 指同一份檔但**未實測** |
| `kb_hooks.py` | 見下「知識鉤子」 | 新任務、搜尋後、提問／寫卡前、新建工具前，把 `.rsx/notes/` 三份知識目錄的相關列提示給 agent；有實質成果沒寫卡時下一次提問輕量提醒。**只提示、從不阻擋** |
| `council_dispatch_guard.py` | `Bash\|PowerShell`（PreToolUse） | 擋派／等 council 臂的四種壞寫法（二次背景化、輸出接 tail/head、全機行程名當完成條件、無逾時等待迴圈）。2026-12-09 自碩班專案整合；只掛 Claude／Codex |

`post_tool_use_index.py` 的背景索引邏輯（鎖協定、collection 範圍、standalone 模式供
`/sle:ship` 第 7 步前景呼叫）全在 `_run_index.py`；細節見該檔 docstring。

## 改動後生效

改了 `hooks.json` 或任一 hook 腳本後：

```bash
/plugin update sle@sle && /reload-plugins
```

（或重啟 session）。發布一個版本要動**五份檔、六處**：四份有 `version` 欄的宿主 manifest
（`.claude-plugin/plugin.json`、`.codex-plugin/plugin.json`、`gemini-extension.json`、根目錄 `plugin.json`）
一起 bump 到同一版號，加上 `.claude-plugin/marketplace.json` 的**兩個 description 欄**
（頂層 `description` 與 `plugins[0].description`；那檔沒有 `version` 欄，不是第五份版號來源）。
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

`openspec_scaffold_guard.py` 以相同 path policy 配接四個宿主：Claude/Codex/AGY 的 `PreToolUse`，以及 Gemini CLI 的 `BeforeTool`。高階寫入工具若目標是沒有 `.openspec.yaml` 的 active change（包含手寫 metadata 本身）會被拒絕；先跑 `openspec new change "<name>"`。已有 metadata 的 artifact、`openspec/specs/**`、`openspec/changes/archive/**` 放行。

限制：這個 hook 不攔 Shell 重導向或 Python/sed/awk 直接寫檔；它是防止 agent 誠實但偷懶手刻 change 的窄 guard，不是完整安全邊界。Gemini/Claude/Codex 的輸出 JSON 由腳本依事件自動切換。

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
| Gemini CLI | `hooks/gemini-hooks.json` | 刻意不列 |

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
| Gemini CLI | 讀 `hooks/gemini-hooks.json`（另一份檔，本 guard 未列入） | 預設不含此 guard（刻意不加） |

Codex 實測須先確認安裝版本，再用隔離專案中超過 30KB 的測試檔，確認宿主實際送出原生
`Read` 整檔事件；只有事件被 guard 拒絕才算通過。指定 offset／limit 的部分讀取本來就放行，
不能作為拒絕測試。沒有 `Read` 事件或沒有警告，均不足以證明 matcher 已載入或生效。
若出現 hook 載入錯誤或警告，再依 tasks 6.5 處理。

## 知識鉤子（`kb_hooks.py`）

給 AI 看的：每個 SLE 專案的 `.rsx/notes/` 有三份機械生成的目錄（`scripts/kb_index.py`）：
`INDEX.md`（知識卡）、`ASSETS.md`（可重用工具與文件）、`DECISIONS.md`（使用者定案，來源 `.rsx/user-decisions/`）。
這支 hook 在下列時機拿當下文字去比對目錄，命中就把少量列（含來源路徑）注入上下文；列只是指針，不是證據：

標記：**原生**＝事件當下注入；**事後**＝動作完成後才提示；**部分**＝延到下一次提問補注；**不支援**＝宿主沒有能注入的事件。

| 行為 | Claude Code | Codex | Gemini CLI | Antigravity |
|---|---|---|---|---|
| 新提問檢索 | 原生（`UserPromptSubmit`） | 原生（同一份註冊） | 原生（`BeforeAgent`） | 原生（`PreInvocation` 的 `injectSteps`） |
| 搜尋後附目錄 | 原生（Grep、shell 內 grep/rg/findstr/Select-String） | 原生，只有 shell 搜尋（Codex 沒有 Grep 工具） | 原生（`AfterTool`） | 部分（`PostToolUse` 只記錄，下一次 `PreInvocation` 補注） |
| 提問使用者／寫卡前查定案 | 原生（`PreToolUse` 的 AskUserQuestion、ExitPlanMode、寫卡） | 只有寫卡前（沒有 AskUserQuestion） | 不支援（`BeforeTool` 不能注入） | 不支援 |
| 新建工具檔前查資產 | 原生（Write 新檔到工具目錄） | 原生（apply_patch 新檔） | 事後（`write_file` 之後，無法確知是否新建） | 不支援 |
| 使用者定案後提醒寫 UD 卡 | 原生（AskUserQuestion／ExitPlanMode 之後，下一次提問注入） | 不支援（沒有對應工具） | 不支援 | 不支援 |
| 實質產出沒寫卡的提醒 | 工具活動計數，下一次提問或 compact 後注入 | 同 Claude | 同（`BeforeAgent`） | 同（`PreInvocation`） |
| 目錄新鮮度 | 每次觸發先 `kb_index.ensure`（簽章沒變就秒回） | 同 | 同 | 同 |

規則：只用 additionalContext／injectSteps，**從不** deny／block；無命中、非 SLE 專案、`SLE_COUNCIL_NESTED=1`（審查臂與 direct seat）、任何子代理（payload 帶 agent_id／agent_type，含 general-purpose 審查備援席）、
任何例外 → 無輸出、exit 0。
同一 session 的同一列只推一次（狀態在 `.rsx/run/kb-hooks/`；沒有 session id 就不去重）；卡片改了列文字就變，會再推；compact／clear 後重置。每次最多 5 列。
舊專案的 AGENTS.md 沒有知識入口句時，`SessionStart` 補注一句（`kb_index.KB_ENTRY`）；init 不改既有 AGENTS.md。

已知上限：工作型子代理也拿不到提示（為了不破審查盲審）；檢索是字面比對（相對 idf），
同義詞撞不到；第一次在大型專案建目錄約 10 秒（之後秒回），timeout 設 30 秒。

手動 self-check：

```bash
python C:/sle/hooks/test_kb_hooks.py
python C:/sle/scripts/kb_index.py --self-check
```

### 宿主載入實測（誠實標，未測前不得宣稱多宿主）

| 宿主 | manifest | 狀態 |
|---|---|---|
| Claude Code | `hooks/claude-codex-hooks.json` | 測試檔綠；真實 session 觸發**待驗收** |
| Codex | 同上 | **未驗證** |
| Gemini CLI | `hooks/gemini-hooks.json`（staging 後） | **未驗證** |
| AGY | 根目錄 `hooks.json` 的 `sle-kb-hooks` | **未驗證** |
