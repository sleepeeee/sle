# 宿主原生角色（subagent / custom agent）規格調查

調查日 2026-12-08。標記：【官方】= 官方文件（WebFetch 取得，是小模型摘要，非逐字全文）；【實測】= 本機指令輸出；unknown = 沒查到。

## 0. 本機版本【實測】
- `claude --version` = 2.1.337；`codex --version` = codex-cli 0.174.0；`gemini --version` = 0.65.0；`agy --version` = 1.5.25；`antigravity` 指令不存在。
- `codex features list`：`plugins` stable true；`multi_agent` deprecated true；`multi_agent_v2` stable false；`plugin_hooks` removed。沒有任何「plugin agents」旗標。

## 1. Claude Code【官方 https://code.claude.com/docs/en/sub-agents、/plugins-reference】
- 格式：Markdown + YAML frontmatter，body 為 system prompt。只有 `name`、`description` 必填。
- frontmatter 欄位全表：name、description、tools、disallowedTools、model（sonnet/opus/haiku/fable/完整 ID/inherit）、permissionMode、maxTurns、autoCompactWindow、skills、mcpServers、hooks、memory（user/project/local）、background、omitClaudeMd、effort（low/medium/high/xhigh/max）、isolation（worktree）、color、initialPrompt、experimental。不認得的欄位靜默忽略（不報錯）。name 不可含 `:`（保留給 plugin 命名空間）。
- plugin agent 命名：一律加命名空間。plugin `sle` 的 `agents/review/security.md` → `sle:review:security`；一般檔 `agents/scout.md` → `sle:scout`。呼叫：`claude --agent sle:scout`、`@agent-sle:scout`，Agent 工具的 subagent_type 同名。
- plugin agent 被忽略的欄位：`hooks`、`mcpServers`、`permissionMode`（官方明文，安全理由）；表中另標 `initialPrompt` 也忽略。`tools`、`disallowedTools`、`model`、`effort`、`skills`、`memory`、`maxTurns`、`background`、`isolation` 未被列為受限（官方未明說 plugin 內是否全數生效：unknown，需實測）。
- 發現優先序：managed settings(1) > `--agents` CLI(2) > 專案 `.claude/agents/`(3) > `~/.claude/agents/`(4) > plugin `agents/`(5，最低)。同名取高優先。因為 plugin 名帶命名空間，`sle:scout` 與使用者層 `scout` 實際不是同名，不會互相蓋過（我的推論，待 H01 實測）。
- plugin.json：`agents` 欄位是路徑或路徑陣列，**只收 `.md` 檔、不收目錄**，且**取代**預設 `agents/` 掃描；不寫 `agents` 欄位時預設掃根目錄 `agents/`（Standard layout）。路徑須 `./` 開頭、在 plugin 根內、必須存在。頂層未知鍵被剝除，plugin 照載。
- `tools` 是否真限制權限：只限「可呼叫哪些工具」，不限工具能做什麼。給了 Bash 就能改檔；`disallowedTools: Bash(git push *)` 仍會移除整個 Bash。主對話在 bypassPermissions/acceptEdits/auto 時，子代理沿用該模式，忽略自己的 permissionMode。所以「唯讀角色」要靠 tools 只給 Read/Glob/Grep（不給 Bash/Edit/Write）才是硬限制。
- 驗證：`claude plugin validate <dir>`（官方指令，可離線跑；H01 可用）。

## 2. Codex【官方 https://developers.openai.com/codex/subagents → 308 轉 https://learn.chatgpt.com/docs/agent-configuration/subagents】
- 每檔一個 agent 的獨立 TOML。必填：`name`、`description`、`developer_instructions`。
- 可選：`model`、`model_reasoning_effort`、`model_reasoning_summary`、`model_verbosity`；能力裁減 `features.shell_tool/apps/plugins/memories/request_permissions_tool = false`、`skills.config`、`skills.bundled.enabled`、`skills.include_instructions`。`nickname_candidates` 該頁未提（unknown）。
- **`sandbox_mode`、`approval_policy`、`model_provider`、`mcp_servers` 放在 agent 檔裡不會覆寫父設定**（官方明文）。「Subagents inherit your current sandbox policy」；要求「別編輯」的指示不構成唯讀沙盒。→ Codex 角色不能用角色檔做成技術唯讀；只能靠父 session 的 sandbox（例如 `codex -s read-only`）。任務原文提到的 `sandbox_mode` 欄位在此是無效欄位。
- 發現路徑：`~/.codex/agents/`（個人）、`.codex/agents/`（專案）。以 `name` 欄位為準（非檔名）；與內建（如 `explorer`）同名時自訂優先。
- 呼叫：在提示詞中按 `name` 點名（例如「請 pr_explorer …」）。全域設定 `[agents]`：`enabled`（預設 true）、`max_concurrent_threads_per_session`、`default_subagent_model`、`default_subagent_reasoning_effort`、`interrupt_message`；`agents.max_threads` 為舊別名。`max_depth` 未提。
- **Codex plugin 能否攜帶 agents：官方 plugins/build 頁未提（agents/subagents: Not mentioned）。** 該頁列出可攜帶的是 skills、MCP（.mcp.json）、apps（.app.json）、hooks（hooks/hooks.json）、assets。`codex features list` 也無對應旗標。結論：視為**不能**（unknown→保守當 false），H02 要實測確認。順帶：Codex 官方建議新 package 用根目錄 `plugin.json`（`.codex-plugin/plugin.json` 為相容 fallback）；SLE 兩者皆有。
- 不需要 feature flag：`agents.enabled` 預設 true（`multi_agent` 旗標已 deprecated 且為 true）。

## 3. 本機現況【實測】
- `~/.claude/agents/`：executor、mech-executor、scout、security-executor、verifier（.md）。`~/.codex/agents/`：同五名各一份 + `-terra` 五份（.toml）。
- Claude 版 scout.md frontmatter：name、description、model: haiku、effort: low、tools: Read, Glob, Grep。Codex 版 scout.toml：name、description、developer_instructions（結尾附「唯讀工作紀律；技術權限繼承父對話」說明）；五個標準角色不固定 model/effort（`C:/agent-infra/agent-rules/codex-only/model-dispatch.md` §2，使用者 2026-09-23 指定）；`*-terra` 固定 `gpt-5.6-terra` + `high`。
- 兩側 description 與 body 文字不同，不是同一份正文機械生成的。
- 生成者：grep `C:/agent-infra`（排除 .venv、worktrees、archive、.git、.rsx、reports、openspec、venvs）**找不到任何寫出這些角色檔的腳本**；`agent-rules/scripts/deploy.py` 只處理 AGENTS.md/CLAUDE.md/GEMINI.md 入口，不碰 agents。兩個角色檔都沒有「Generated … DO NOT EDIT」標頭。結論：**手工維護，無可重用的生成邏輯**（角色對照表在 `agent-rules/codex-only/model-dispatch.md`、`claude-only/model-dispatch.md`，是文件不是產生器）。SLE 若要「一份正本→雙宿主」，生成器需自寫；字段映射很小（見 §6）。
- 注意：使用者層已有 scout/executor/verifier 等名。SLE 新角色若叫同名，Claude 側因命名空間（`sle:xxx`）不衝突；Codex 側無命名空間，同名會與使用者層互撞，須用 `sle_` 前綴等獨特名（Codex `name` 欄位為準）。

## 4. Agent Skills 規範【官方 https://agentskills.io/specification】
- SKILL.md frontmatter：`name`（必填，≤64 字，小寫字母數字與連字號，不可首尾/連續連字號，須等於父目錄名）、`description`（必填，1–1024 字，說明做什麼與何時用）、`license`、`compatibility`（≤500 字）、`metadata`（字串對字串）、`allowed-tools`（空白分隔，實驗性）。
- 漸進揭露：metadata ≈100 token 啟動即載入；SKILL.md body 啟用時載入，建議 <5000 token、<500 行；`scripts/`、`references/`、`assets/` 按需載入；引用檔從 SKILL.md 起算只深一層。驗證：`skills-ref validate ./skill`。

## 5. SLE 候選工作樹的打包面【實測，讀檔】
- 四份 manifest 現況（皆 v0.9.43）：`.claude-plugin/plugin.json`（含 `hooks`，**沒有** `agents` 欄位）；`.codex-plugin/plugin.json`（`skills: ./skills/`、`hooks`）；根 `plugin.json` 與 `gemini-extension.json` 只有 name/version/description（AGY/Gemini 靠目錄慣例載入）；`hooks.json` 為根部 openspec-scaffold-guard。`.claude-plugin/marketplace.json` 的 source 是 `./`，故整個 repo 根就是 plugin 根；頂層 `agents/` 會被 Claude 預設掃描，**不必改 manifest**（若加 `agents` 欄位反而會取代預設掃描，且只收 .md 檔）。
- `scripts/release.py` L41：`DIST_RE = ^((skills|scripts|hooks|prompts|templates|commands|agents)/|hooks\.json$)` —— **`agents/` 已被列為可分發**，`is_distributable('agents/x.md')` 為 True，改動會要求 bump（pre-commit/pre-push 守門）。不需改 release.py。
- 若另放生成物目錄（例如 `codex-agents/`）則**不在** DIST_RE，需加進 `DIST_RE` 或 `DIST_EXTRA`，否則不會觸發升版檢查；建議放 `agents/` 之下（例如 `agents/codex/*.toml`）以免改判準。但注意 Claude 會遞迴掃 `agents/`，把 `.toml` 當非 .md 應被忽略（官方只說掃 Markdown agent；實際對 .toml 是否忽略：unknown，H01 用 `claude plugin validate` + `/agents` 列表確認）。
- `scripts/stage_gemini_extension.py`：以 `shutil.copytree` 複製整個 plugin 根，只排除 `.git/__pycache__/*.pyc/.claude/.vscode/.codex/.agents/.playwright-mcp/.rsx`，`agents/` 會被整包帶進 Gemini staging（無害：Gemini extension 沒有 agents 載入慣例的證據，unknown；0.65.0 是否把 `agents/` 當 subagent 載入：unknown，需 H 級實測）。self-check 的 JUNK_DIRS 固定清單不含 `agents`，不會誤擋。`.claude-plugin` 不被 `.claude` ignore 誤擋（已有測試）。
- `.gitignore` 忽略 `.claude/`、`.codex/`、`.agents/*`（除 marketplace.json）：因此專案層 `.codex/agents/`、`.claude/agents/` 都不能放 source；source 只能放 `agents/`（頂層）。
- RELEASE.md 沒有 agents 相關描述（grep 無命中）→ 發布文件需補一段（若採用）。

## 6. 建議落點與安裝方式
**正本**：`agents/roles.yaml`（或每角色一份 `agents/_src/<role>.md`：frontmatter 含 role 名、描述、`access: readonly|write`、tools 清單、model/effort 可選，body 為提示詞）。
**生成（兩側映射很小）**：
- Claude：輸出 `agents/<role>.md`，frontmatter = name、description、tools（唯讀角色只給 `Read, Glob, Grep`，這是唯一硬限制）、model/effort（可選）；不寫 hooks/mcpServers/permissionMode（plugin 內會被忽略）。呼叫名自動是 `sle:<role>`。
- Codex：輸出 `<role>.toml` = name（加獨特前綴如 `sle-scout`）、description、developer_instructions（body + 「唯讀為工作紀律，技術權限繼承父 session」一句，沿用使用者現有寫法）、model/model_reasoning_effort 可選。**不要寫 sandbox_mode**（無效）。
**Codex 安裝（plugin 不能攜帶，保守假設）**：
1. 合法 fallback A：`scripts/` 內加安裝腳本，把生成的 TOML 寫到使用者**明確指定**的目錄（預設 `~/.codex/agents/` 屬使用者全域設定，須使用者當次授權或 `--dest` 顯式參數；不要靜默寫）。
2. fallback B（測試/專案用）：寫到目標專案的 `.codex/agents/`（該專案自己的 gitignore 自行決定），或測試用臨時專案。
3. 唯讀硬限制在 Codex 只能由呼叫方設：`codex exec -s read-only`（或對應 sandbox 設定）執行父 session。
**Claude 安裝**：隨 plugin 發布，不需要額外步驟；發布後版本需 bump（`release.py bump --to`）。

## 7. H01 / H02 實測做法（皆不花錢或極小額，未實際執行）
H01（Claude plugin agents，不呼叫模型）：
1. 在臨時目錄複製一份 plugin（含 `agents/probe.md`，frontmatter 同時含 tools、model、effort、permissionMode、hooks、mcpServers 各一個假值）。
2. `claude plugin validate <dir>`：確認通過、看有無對未知/受限欄位的警告。
3. `claude --plugin-dir <dir>` 互動啟動後，看 `/agents` 是否列出 `sle:probe`；確認使用者層同名 `probe` 並存不互蓋；放一個 `agents/x.toml` 看是否被忽略或報錯。
4. （小額，需當次授權）派一次 `sle:probe` 用 haiku/low，要求它嘗試 Write，驗證 tools 只給 Read/Glob/Grep 時被擋。
H02（Codex）：
1. 離線：在臨時專案 `.codex/agents/sle-probe.toml` 放 TOML（含刻意加的 `sandbox_mode = "workspace-write"`）；`codex doctor`/`codex debug`（先看 `--help`）檢查設定是否載入、是否對無效欄位警告。
2. 驗 plugin 不載 agents：做含 `agents/` 的 `.codex-plugin` 套件，`codex plugin marketplace add <local>` → `codex plugin add`（會動使用者 Codex 設定，需先得使用者授權或用 `CODEX_HOME` 指向臨時目錄隔離）；安裝後檢查 CODEX_HOME 下是否出現 agents 並以 `codex exec` 小額點名驗證（花錢，需授權）。
3. 驗唯讀：`codex exec -s read-only` 指派 sle-probe 嘗試寫檔，確認寫入被擋，同時確認僅靠角色檔文字不能擋。
未查到（unknown）：Codex plugin 是否有未公開的 agents 欄位；Gemini 0.65.0／AGY 1.5.25 對頂層 `agents/` 的行為；plugin 內 `tools`/`model` 欄位實際生效程度。
