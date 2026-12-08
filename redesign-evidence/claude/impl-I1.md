# I1 實作紀錄：原生角色

## 修改

| 檔 | 內容 | 理由 |
|---|---|---|
| `agents/prior-art.md`（新） | 合併 tech／community／video 三個 scout；tools `Read, Glob, Grep, Bash, WebSearch, WebFetch` | 3 角色取代 4 scout；通道由信封選填欄指定 |
| `agents/lit-scout.md`（新） | 取代 lit-light；同 tools | 同上 |
| `agents/falsifier.md`（新） | 新角色；tools 只有 `Read, Glob, Grep`（硬唯讀） | design §3 |
| `scripts/gen_codex_agents.py`（新） | `agents/*.md` → `<dest>/sle-<name>.toml`；`--dest` 必填、`--dry-run`、`--self-check`；只用標準函式庫，輸出固定 LF | design §3 |
| `skills/explore/references/delegation.md`（新） | 取代 scout-pool.md：缺口選角表、信封六欄、宿主可用性、回程不計席位、寫入型子代理分路徑、explore 出口記錄 | design §3 |
| `skills/explore/references/scout-pool.md`、`prompts/scouts/*`（`git rm`） | 刪除 | 內容已遷入 agents 與 delegation |
| `AGENTS.md` | self-check 清單加 `gen_codex_agents.py --self-check` | 任務 5 |
| `RELEASE.md` | 新增「Codex 角色安裝」一節（`--dest` 明確指定、不預設寫全域、不含 sandbox_mode） | 任務 5 |

## 保留的舊保護

取名換詞搜（≥3／≥4 組）、先找專業做法、搜不到不等於沒有（寫明試過什麼）、每事實附出處且沒看到標「未確認」、不替使用者做價值判斷、community 風控（≤3 條 Cookie 平台查詢、不 retry、429 即停）與不登入／不輸入憑證、lit-scout 不下載不入庫不建卡、aero 不含 Google Scholar 與 `source_failures:` 原樣抄、video 首選 `video-summarizer` 並以 `VIDEO_UNAVAILABLE` 降級、搜尋誠實回報（措辭、失效來源、少查了什麼）、INVALID_BRIEF、單點查證自己做、`${CLAUDE_PLUGIN_ROOT}` 未替換那句。

## 移除什麼與為何安全

- 寫死路徑 `C:/aeroscholar-cli/.venv/Scripts/aero.exe`、`D:/爬攻略/`：改為先探測（`aero --help`、`agent-reach doctor`、`gh --version`），探測不到記入「失效通道」。風險：舊檔列的「可用旗標清單」不再抄（會過期），改以 `--help` 為準。
- 預設最多 2 個並行、`lit-light` 強訊號時主代理提議升級 `/sle:lit` 的說明：改為「不固定派工數、interactive 一次 ≥3 先講成本」；升級提議仍由主代理判斷（lit-scout 本文仍禁止建議升級）。
- 舊 placeholder `{{...}}`：角色是 agent 檔不是範本，信封改由派工提示詞填六欄。
- prior-art、lit-scout 有 Bash 所以非技術唯讀，本文承認，只有 falsifier 硬唯讀。

## 測試

| 指令 | exit | 末行 |
|---|---|---|
| `python scripts/gen_codex_agents.py --self-check` | 0 | `gen_codex_agents self-check OK` |
| `python scripts/gen_codex_agents.py`（無 --dest） | 2 | `error: --dest 必填：…` |
| `python scripts/stage_gemini_extension.py --self-check` | 0 | `stage_gemini_extension.py self-check: ok` |
| `python scripts/release.py --self-check` | 0 | `[release] 讀取失敗注入 OK（T-R8-05：pre-commit／推送／L1／L3）` |
| `claude plugin validate C:/sle-redesign-claude` | 0 | `✔ Validation passed with warnings`（唯一警告 ICON_MISSING，與本改動無關；未驗證 agents 是否被列出） |
| `git diff --check` | 0（無輸出） | |

未驗證：Claude 實際載入 `sle:prior-art` 等（需 H01 互動實測）；Codex 讀取產出的 TOML；Gemini staging 帶入 `agents/` 後 Gemini／AGY 的行為（hosts.md 標 unknown）。

## 別人檔案裡待改的引用（主代理處理）

- `skills/explore/SKILL.md:3`（description 含 scout 字樣）、`:30`（連結 `references/scout-pool.md`，須改為 `references/delegation.md`）、`:74`（「派了哪些 scout」）。
- `README.md:57-60`：「第 4 步 scout pool」、「lit-scout-light」、「video-scout」，並含 `C:/aeroscholar-cli/...aero.exe` 本機路徑。
- 工作樹其餘位置無 `prompts/scouts`、`tech-scout`、`lit-light` 的引用（grep 已掃，排除 redesign-evidence 與 .git）。
- 版號：新增 agents/ 為可分發檔，需主代理最後 `release.py bump --to`。

## 工作樹殘留

頂層無 `__pycache__/`、`.rsx/`。（`scripts/__pycache__` 未檢查頂層以外。）
