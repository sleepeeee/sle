# sle — Simple Lazy Engineering（極簡研發流）

rsx 的極簡替身，做成可分發的 Claude Code plugin。以 OpenSpec（`opsx:*`）為底層、
砍掉繁重儀式——靠**雙臂對抗審查**、**漂移獵人**和 **ship 階段事件閘門**三層守門，其餘交給 LLM 判斷。**80% 想清楚，20% 做。**
知識卡寫入即自動向量索引（`post_tool_use_index.py`，引擎選配——不裝一切照常、grep 兜底）。

設計理念 / 守門哲學 / sle↔srsx 交換契約 / 產出時機地圖 → `/sle:about`（跨切設計參考；sle 無中央 SOP 檔，各 skill 自包含）。

## init + 三階段 + 2 個守門技能 + 1 個發想技能 + 2 個工具型技能（plugin skill，手動＋模型雙觸發）

| skill | 階段 | 做什麼 |
|---|---|---|
| `/sle:init` | 初始化 | 自帶 `.rsx/` 初始化（無 srsx 依賴）。**新專案先跑這個。** |
| `/sle:explore` | 想清楚 | 意圖逆推 → why-now → 盤本地知識(RAG→grep) → **scout pool router**（tech / lit-light / community / video）找現成 → 定案（對話為主、高閾值 offer REF）|
| `/sle:plan` | 定計劃 | **開頭「完整流程總覽」契約表（總覽+打勾+紅線+三態、純提示層）** → `opsx:propose` 寫一頁 → drift-hunt+review **自動收斂迴圈**（必要外擴不限輪數自動吸收，drift-hunt 阻擋先自動修正回下一輪重跑；只有因果惡化 Critical、同根因連續 3 輪無實質進展、或漂移枯竭僵持〔連 2 完整輪次 0 新真且非 PROCEED 席位無新 finding、經只讀出口驗證抽核〕才停問你）→ 你拍板（架構級記 ADR）|
| `/sle:ship` | 做+收尾 | **開頭「§0 完整流程總覽」契約表（7 步+打勾+不可跳過紅線；step 2/3 打勾有 commit hook 兜底）** → `opsx:apply`(debug 順序/FAIL→PAUSE，含 `/sle:exp` 路由) → `/sle:review` 審實作 → `/sle:drift-hunt` 驗掃 → validate → sync/archive → 產出捕捉（含 CONDITIONAL 實驗彙整） → 資源感知 RAG 索引；v0.7.11 起 §1 預設派便宜模型 executor 實作、多檔同步先列清單、§6 commit 前核對 manifest 版本 |
| `/sle:drift-hunt` | 守門（獨立） | 派子代理掃連帶影響、只列不改、落檔 `.rsx/drift-hunts/<id>.md`。預設單臂序列降級（首臂依主駕駛：Claude 開車 codex→gemini→Explore、Codex 開車 claude→gemini→PAUSE）；`--arm both` 強制雙臂並行 |
| `/sle:review` | 守門（獨立） | 雙臂對抗審查（臂集合**依主駕駛防自審路由**：Claude 開車 codex ‖ gemini、Codex 開車 claude ‖ gemini、council.py 為主、Explore 為降級補位〔Codex 側無 Explore→fail-safe PAUSE〕）。預設 `--arm auto = both`；衝突攤牌、不機械整合 |
| `/sle:muse` | 發想（獨立、純手動） | 手動召異質雙臂當發想夥伴補角度（臂集合依主駕駛路由；早喊深挖問題 / 晚喊檢查方案）。**非守門**——不出 verdict、不擋流程；產出當線索、分 idea/fact-claim，user 過濾 |
| `/sle:lit` | 研究工具（獨立、純手動） | 多主題批量文獻深探：aero 搜尋 → recall-first 過濾 → 主代理序列下載+驗檔 → 並行 Sonnet 子代理建三層 LIT 卡 → literature RAG 索引。產物落 `.rsx/literature/`（LIT 卡+RUN log）。不參與 ship 事件閘門（序列 IO/並行認知） |
| `/sle:exp` | 研究工具（change 內外皆可、非守門） | 陪一個實驗走完一生：正式 EXP 走設計站六問(mode 分級) → 開卡 → 跑 → 收卡；批次探針 `probe-<slug>/` 只需 Trigger/Status、跳過 prereg，需 confirmatory 結論時升級正式 EXP。根目錄白名單限 EXP/probe/shared/README；`concluded`/`promoted` 需 `Reviewed`，三入口抽查整個 probe，已 `Reviewed: yes` 且被本 change 觸及仍須重掃。三紅線走純紀律 A、`/sle:review` 抽查兜底。產物落專案根 `experiments/`。不參與 ship 事件閘門 |

## 結構

```
.claude-plugin/  plugin.json + marketplace.json     plugin manifest（directory source）；hooks 註冊在 hooks/hooks.json（非 plugin.json，見下）
skills/          init/explore/plan/ship + drift-hunt/review/muse/lit/exp/SKILL.md + about/SKILL.md
                                                    9 個工作流 + 守門 skill + 發想 skill + 工具型 skill + /sle:about（跨切設計參考）
scripts/         sle_init.py sle_upgrade.py council.py sle_guard.py prepend_log.py lit_openalex.py
                                                    .rsx 初始化（sle_init）+ migration helpers（sle_upgrade、late import 子模組）+ 三臂 CLI dispatch（codex/gemini/claude、review/drift-hunt/muse 三個 caller、主駕駛防自審路由住 skill 層）+ ship 事件閘門 CLI + log.md 安全 prepend + OpenAlex 批次摘要補值（stdlib、熔斷、--selfcheck）
hooks/           pre_tool_use.py test_pre_tool_use.py post_tool_use_index.py _run_index.py
                 test_post_tool_use_index.py README.md hooks.json
                                                    hooks.json 為 hooks 註冊 SSOT——Claude Code 只認獨立 hooks.json、不認 plugin.json 內 hooks 段。
                                                    PreToolUse commit guard（28 case self-check）+ PostToolUse auto-index hook（知識卡寫入即向量索引、12 group self-check）
prompts/         adversarial_review.md drift_hunt.md muse.md lit_ingest.md  council.py 餵三個 caller 的 prompt（review/drift-hunt 各 3 placeholder、muse 2 placeholder）+ lit 建卡子代理 prompt（2 placeholder、Sonnet）
prompts/scouts/  tech.md lit-light.md community.md video.md  sle:explore stage 4 scout pool 模板（child-ctx 蒸餾）
templates/       finding.md adr.md ref.md drift-hunt.md lit.md exp.md  .rsx 兼容的輕量追溯模板 + drift-hunt 落檔模板 + 三層 LIT 文獻卡模板 + EXP 卡+config.yaml 合一模板
README.md  CLAUDE.md                                （無 SOP.md——跨切內容收進 /sle:about；experiments/ 與 .rsx/ 根目錄白名單由 drift-hunt 契約掃描）
```

`/sle:init` 會建 `.rsx/` 5 個子目錄：`knowledge/` `decisions/` `findings/` `notes/` + `drift-hunts/`（每次漂移盤點一檔）。`notes/` 拆三檔（**契約 v0.1**）：`status.md`（當前狀態 marker、AI 主動載入）+ `log.md`（工作日誌 prepend、不主動載入、按需 grep）+ `BACKLOG.md`（5 區待辦）。Handoff（換視窗交接）= AI 把當下 session 精華塞 status.md「交接補充」段，MUST NOT 寫入 MISSION；內容依性質分流，不另建交接資料夾；交接內容 SHALL 自足（引用問題／結論／待辦／警告寫全文，MUST NOT 只寫「有 N 個問題」類代稱）；新視窗讀 status.md 即接續。drift-hunt 同一 change 多輪報告另寫 `.rsx/drift-hunts/<change-name>-INDEX.md`，只增不改。`experiments/` 根目錄只允許正式 EXP、`probe-<slug>`、`shared/`、README 與工具鏈豁免；`.rsx/` 根目錄白名單與 SRSX 認養例外由 drift-hunt 契約掃描。

> **為什麼現在是 skill**：曾因「plugin skill 補全觸發名是裸 `/explore`、會跟系統既有 `opsx:explore` 等撞名」
> 而選 command 形式。現行做法：frontmatter `name:` 填裸名（如 `name: explore`），plugin 安裝時自動加上
> `sle:` 前綴，`/sle:explore` 這條乾淨 namespace 一樣拿得到，撞名疑慮已解——遂改回 skill 形式，換得
> model 可自動觸發（不必 user 手動打 `/sle:xxx`）。

## 安裝

```bash
/plugin marketplace add C:/sle
/plugin install sle@sle
```

裝完重啟 session（或 `/reload-plugins`）。**新專案先 `/sle:init`** 建 `.rsx/`，再 `/sle:explore`。
（已有 `.rsx/`——例如 srsx 建的——可直接 `/sle:explore`。）

## 更新（改了 plugin 後）

directory-source plugin 會把內容**複製**到 cache、跑的是 cache 那份，且 `plugin.json` 的 `version`
是更新開關——**光改檔不 bump version，cache 不會更新**。改完跑：

```bash
# bump plugin.json 的 version → 再：
/plugin update sle@sle && /reload-plugins
# 或最確實：
/plugin uninstall sle@sle && /plugin install sle@sle   # 然後完全重啟
```

## 前置（選配）

- **向量索引引擎**（`post_tool_use_index.py` 自動索引 + `/sle:ship` 第 7 步兜底）：
  不裝一切照常——知識仍可 grep，ship 收尾的索引步驟自動略過、不卡收尾。要開語意搜尋，
  推薦裝法：PATH 上放一支 `mcall`（或設 `RSX_MCALL_PATH` env 指到它），底層需要
  Python venv + `sentence-transformers` + `chromadb` + `BAAI/bge-m3` 權重（約 2GB）。
  引擎本身尚未打包成獨立 repo（追蹤中，見 BACKLOG SLE-41）——這段先寫需求綱要，
  獨立 repo 就緒後補安裝連結。`~/.local/bin/mcall` 只是 mcall 解析的 fallback 路徑之一，
  不是推薦安裝位置。**POSIX 平台的自動索引 detach/鎖行為尚未真機驗證**（本機僅 Windows）。
  另需 `python` 在 PATH（hooks 與 `council.py` 皆同前提）。
- **雙臂審查**（`/sle:review`）：**臂集合依主駕駛防自審路由**（v0.7.13 add-claude-arm）——Claude Code 開車召 `codex` + `gemini`/`agy` CLI、Codex 開車召 `claude`（headless `claude -p`）+ `gemini`（防自己審自己）；任一在 PATH → 走 `council.py` 穩定路徑。缺一臂或都沒有 → Claude 開車自動降級 `Agent(subagent_type="Explore")` 補位（Claude Code 內建、權限對齊「除改檔案外都給」），**Codex 開車無 Explore 構造 → 雙 CLI 均失效 fail-safe `PAUSE` 不假裝自審**。雙臂全壞時（Claude 側）補 1 個 Explore + 跟 user 攤牌不假裝雙視角。主駕駛偵測 = `CLAUDECODE` env 三態（有=Claude / 無且確認 Codex / 都不確認 fail loud 要顯式 `--arm`）。
- **漂移獵人**（`/sle:drift-hunt`）：同樣依主駕駛序列降級——Claude 開車 codex → gemini → Explore、Codex 開車 claude → gemini → fail-safe PAUSE（單臂預設）。`--arm both` 雙臂並行。
- **底層**：`openspec` CLI（`opsx:*` 依賴）。
- **`/sle:explore` 第 4 步 scout pool**（v1）：
  - **Agent-Reach**（多平台搜尋路由）：`pipx install git+https://github.com/Panniantong/agent-reach.git` → `agent-reach install --env=auto`。提供 tech / community / video scout 的通道（Exa 語意 / GitHub / Jina / Reddit / Twitter / YouTube / B站 等）。`agent-reach doctor` 查當前通道後端。Cookie 配置 **user 自做、agent 不接觸**（嚴禁貼進對話 transcript）。
  - **aero**（學術文獻多源搜尋）：lit-scout-light 與 `/sle:lit` 的通道；本機入口 `C:/aeroscholar-cli/.venv/Scripts/aero.exe`（裸 `aero` 不在 PATH）。`/sle:lit` 另用 OpenAlex 免費 API 補摘要（`scripts/lit_openalex.py`、免 key）。
  - **video-summarizer skill**（YouTube/B站 + 字幕 + 留言）：video-scout 首選；不可用時降級 agent-reach。

## council.py 進階：env vars + exit codes + log/trace 位置

可選 env vars（設 0 通常為「關閉」逃生口）：

| Env | 預設 | 說明 |
|---|---|---|
| `SLE_EARLY_FAIL_S` | `60` | 60s 0 event/chunk 就提早 fail（exit 7 silent-arm）；設 0 完全關閉早夭、等到 timeout |
| `SLE_RATE_LIMIT_RETRY_S` | `30` | 偵測到 rate-limit 時 sleep 多久 retry 1 次；設 0 關閉 retry、直接回 exit 6 |
| `SLE_COUNCIL_TRACE` | `1` | 是否寫 structured trace；設 0 為**隱私逃生口**（trace 可能含 prompt 回顯 / model 內部訊息），非僅省 disk |
| `SLE_GEMINI_PROMPT_LIMIT` | `16000` | gemini prompt 字元數物理 fail-safe（防 Windows ARG_MAX）；設 0 關預檢（spawn fail 仍走 exit 3） |
| `SLE_PROMPT_LIMIT` | `8000` | sle 紀律 mechanical gate（file-path mode 後 prompt 該 ≤ 8000）；CLI `--prompt-limit N` 優先 > env > 8000；超 → exit 3 fail loud。**muse 例外**：`/sle:muse` 傳 `--prompt-limit 0` 關閉（非 file-path mode、`CURRENT_THINKING` 帶 context 易撞 8000） |
| `SLE_GEMINI_EXTRA_DIRS` | `""` | agy 跨 root workspace：用 `os.pathsep` 分隔多個額外 dir、council.py 自動 `agy --add-dir <each>` |
| `SLE_BYPASS_GUARD` | `""` | hook bypass scope-to-change：值 SHALL == commit msg 中的 change name（不接受 `=1`）；放行時 append `bypass_used` event + 顯眼 stderr warning；ship 完 SHALL `unset` |

CLI 覆寫（`--command`/`--min-chars`/`--early-fail-s`）：muse 是發想（非審查），
`/sle:muse` 顯式傳 `--min-chars 0`（免 weak verdict 降級）+ `--early-fail-s 0`（muse 會呼叫工具深挖、
期間無 stdout、免 60s 早夭誤殺）+ `--command muse`（live/trace 檔名帶前綴、log rec 帶 `command` 欄位供
`/sle:review`/`/sle:drift-hunt` 合併時過濾掉並行跑的 muse 行）。`--command` 預設 `review`（向後相容，
不影響既有 live/trace 檔名）。

Exit codes（council.py → 主代理降級判斷）：

| exit | 意義 | 主代理動作 |
|---|---|---|
| 0 | ok（verdict ≥ 50 字；muse 傳 `--min-chars 0` 則任何非空輸出皆算） | 採信 |
| 3 | CLI/runtime 不可用 / 預檢失敗 / transport fail | 降級 |
| 4 | timeout（**muse 例外**：已讀到內容時改回 0，保全部分輸出、不觸發降級） | 降級 |
| 5 | weak verdict（rc 0 但 < 50 字；**muse 傳 `--min-chars 0` 免疫**） | 視情況採信或重派 |
| 6 | rate-limit（retry 一次仍失敗） | 降級 |
| 7 | silent-arm（60s 0 event/chunk；**muse 傳 `--early-fail-s 0` 關閉**） | 降級 |

Log / trace 位置（v0.7.0 起所有 runtime state 全 ignored 落 `.rsx/run/`、`.sle/` 完全 retire）：

v0.7.0：所有 runtime state 落 `.rsx/run/`、整個 `.gitignore`、**不進 git**——避免並行 append merge conflict + git diff 雜訊 + 假稽核（三臂顧問共識）。

| 檔 | 用途 |
|---|---|
| `.rsx/run/guard.jsonl` | ship 階段事件閘門票根 |
| `.rsx/run/council/log.<arm>.jsonl` | 各臂 per-arm 結構化 log |
| `.rsx/run/council/log.jsonl` | master log（主代理整合階段合併） |
| `.rsx/run/council/traces/<ts>-<arm>.log`（muse：`<ts>-muse-<arm>.log`） | structured trace（prompt head + stdout + stderr + token usage、size cap 1MB） |
| `.rsx/run/council/live.<arm>.log` + `live.codex.err.log`（muse：`live.muse.<arm>.log`） | mid-run live tee（`tail -f` 看進度） |
| `.rsx/run/tmp/*` | git diff 暫存、review/ship/drift-hunt prompt 暫存 |

## 與 rsx 的關係

- **不需先裝 srsx**：`/sle:init` 自帶 `.rsx/` 初始化（引擎 `scripts/sle_init.py`，零 srsx import）。只裝 sle + opsx 就能單獨用。
- **過程**：sle 簡化（只剩 ship 階段事件閘門當機械關卡、其餘無儀式）。
- **產出**：架構/功能/產出與 rsx 同種且相容——findings/ADR/REF 寫進 `.rsx/`、能被 rsx RAG 掃到。
- **協同演化（非位元相同）**：sle 產出合「sle↔srsx 交換契約 v0.1」（見 `/sle:about`、含 notes 拆檔 known divergence）。刻意不寫 srsx 內部機械
  （`_STANDARDS`/`config.yaml`/`standards_hash`/`magnet`），改用 `.rsx/sle.lock` 標記來源。日後裝 srsx →
  跑 `rsx init` 即「認養」本專案（補那些、保留 sle 既有資產）。
- 兩者共存：同一專案可用 rsx 跑重型 change、用 sle 跑輕量需求。
