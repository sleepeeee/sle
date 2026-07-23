---
name: about
description: 需要 SLE 設計動機／契約／職責分界參考時可自動查閱 — 跨切設計參考（非工作流階段）
---

# sle / about — 設計與契約參考

> 這**不是工作流階段**（不像 init/explore/plan/ship 會「做事」）。它是 sle 的**跨切設計參考**：
> 要懂「sle 是什麼、怎麼守品質、跟 srsx 怎麼相容、產出落哪」時叫出來看。各 skill 的操作細節在它們自己檔內。

## 理念：保留靈魂、砍掉儀式

rsx 把工作流複雜化 100 倍——schema/gate/checkbox/ledger/enum/crossref 回填/紅旗 regex…LLM 變強後反而綁手。
sle 保留靈魂、砍掉儀式：

| 靈魂（留）| 儀式（砍）|
|---|---|
| 蘇格拉底式釐清需求 | Tier 分流 L0/L1/L2 |
| 站在巨人肩膀（找現成、避免重造輪子）| Stage 0–7 checkbox 地獄 |
| 雙臂對抗審查（計劃 + 實作）| Intent Snapshot 機械 gate |
| 漂移獵人（連帶影響 + 實際漂移）| align ledger / scan_agent enum |
| 可追溯（產出兼容 .rsx）| 所有 `check_*` 機械關卡、crossref 回填儀式 |

**時間分配理想：80% 想清楚 / 探索邊界 / 建計劃，20% 做。**

## 守門哲學：兩個工具 + 一個事件閘門

1. **雙臂對抗審查** = `/sle:review`（plan 審計劃 + ship 審實作 + ad-hoc 可獨立呼叫）：異質雙臂各持反方挑毛病、**mid-run 觀察 + `TaskOutput(block=true)` 收尾**（允許 background + 必收尾、擋 fire-and-forget）。**臂集合依主駕駛防自審路由**：Claude Code 開車召 codex ‖ gemini、Codex 開車召 claude ‖ gemini——防「主駕駛召同源臂 = 自己審自己」違背對抗審查獨立性。

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換，如 Codex 環境）：plugin 根 = 本 SKILL.md 所在目錄的上上層（`<plugin根>/skills/<name>/SKILL.md`）；本機安裝下即 `C:/sle`（分發到他機時以實際安裝根為準）。MUST NOT 把含未替換變數的命令原樣丟進 shell——先組出絕對路徑再執行。

   穩定走 `${CLAUDE_PLUGIN_ROOT}/scripts/council.py`、缺一臂補 `Agent(subagent_type="Explore")`、雙臂全壞跟 user 攤牌不假裝雙視角。
   council.py 內部 codex 走 `--json` JSONL 串流（`thread.started` 0.5s 即時 liveness）+ Popen 兩條並行 reader thread（防 stderr deadlock）+ 60s 報告卡 + 60s 0 event 早夭（exit 7 silent-arm）+ rate-limit retry 一次（exit 6）+ gemini prompt 長度預檢（物理 fail-safe >16k 字元降級）+ **SLE_PROMPT_LIMIT=8000 mechanical gate**（sle 紀律、CLI `--prompt-limit` > env > 8000、超 exit 3）+ live tee 到 `.rsx/run/council/live.<arm>.log`（mid-run 可 `tail -f`）+ structured trace 到 `.rsx/run/council/traces/<ts>-<arm>.log`（含 token usage；所有 runtime state 全 ignored 落 `.rsx/run/`）。**review/drift prompt 採 file-path mode**（REVIEW_INPUT 為路徑清單 + 摘要 + focus、reviewer 自讀檔）。
   council.py 寫 per-arm log（`.rsx/run/council/log.<arm>.jsonl`）防雙臂並行寫 race；主代理整合階段合併寫主 `.rsx/run/council/log.jsonl`。
   exit code：0=ok / 3=CLI 不可用 / 4=timeout / 5=weak / 6=rate-limit / 7=silent-arm。
   **claude 臂（SLE 雙平台化最後一塊）職責分界**：`--arm claude` = headless `claude -p --output-format json --no-session-persistence`，**只在 Codex 開車時被召**（Codex 環境無 Claude Code 內建 subagent、與 codex/gemini CLI 臂對稱）。因 json 非串流不套 60s 早夭（等效 `--early-fail-s 0`、muse 先例）、靠 skill 傳短 `--timeout 180` 兜底、無 mid-run live log；`_claude_env` 剝全 `ANTHROPIC_*` 防路由回 driver 後端自審 + 防殘留 proxy token 覆蓋 OAuth 打官方 401。**防自審路由智能全住 skill 層**（review/drift-hunt/muse），council.py 保持 dumb dispatcher（只加「能跑 claude 臂」、不偵測主駕駛）；主駕駛偵測 = `CLAUDECODE` env 三態（有=Claude / 無且確認 Codex / 都不確認 fail loud 要顯式 `--arm`），`council-arm-routing` spec 為路由單一 SSOT、三 skill 以「依 council-arm-routing」DRY 引用。**Codex 側降級鏈末端無 Explore 構造** → 雙 CLI 均失效 fail-safe `PAUSE`、不假裝自審。claude 臂載入完整 sle plugin 為 v1 已知代價（獨立性不如不載 sle 的 codex/gemini、於 `prompts/adversarial_review.md` 加中立聲明補強）；整合層（spawn/auth/env）留 Codex 側實測關卡。
2. **漂移獵人** = `/sle:drift-hunt`（plan 預掃 + ship 驗掃 + ad-hoc 可獨立呼叫）：派子代理（codex 為主、配 Grep/Glob/Read）**只列不改**找連帶影響/漂移，type 分流（literal/contract）；主代理依 type 驗證、落檔 `.rsx/drift-hunts/<id>.md`、verdict 攤給 user。**plan 內部呼叫時走自動收斂迴圈**（每輪都重跑、與 review 三態判定並用），阻擋項先自動修正、回下一輪重跑驗證，僅衝突 / 因果惡化 Critical / 同根因連續 3 輪無實質進展 / 漂移枯竭僵持才攤給 user，細節見 `plan.md`。
   `--arm` 預設 `auto`（單臂序列降級、首臂依主駕駛：Claude 開車 codex→gemini→Explore、Codex 開車 claude→gemini→fail-safe PAUSE）；`--arm both` 強制雙臂並行（recall 翻倍）。

   **muse 例外**：`/sle:muse` 是 council.py 的**第三個 caller**，非審查、非 file-path mode——`CURRENT_THINKING` 帶 context 直接餵、非路徑清單。muse 呼叫顯式傳 `--prompt-limit 0 --min-chars 0 --early-fail-s 0 --command muse`（放寬三個 review 專用機制），council.py 對 `command==muse` 有輸出保全分支（timeout/非0退出碼有內容時不降級）。**muse 不是守門工具**——不出 verdict、不擋任何流程，是發想夥伴（見下）。
3. **ship 事件閘門** = PreToolUse hook + `.rsx/run/guard.jsonl` 事件流（ignored、不進 git；append-only 進 git 會引並行 merge conflict 三問題）：review/drift-hunt 跑完 SHALL append guard event；ship commit（msg 含 `sle ship:`）前 hook 查 `.rsx/run/guard.jsonl` 是否有 ship phase review_done + drift_hunt_done、缺則 deny。root marker 仍 `.rsx/sle.lock`（與 functional state 路徑解耦、hook 找專案 root 機制保留）。極小 scope 的機械強制（不查 verdict 內容、不擋 push、踩到再開新 change 升級）。

機械關卡：`openspec validate --strict`（archive 前；openspec 不在則人工對齊、不死鎖）+ ship 事件閘門。其餘全靠這兩工具 + 你的判斷。

## 背景自動化：auto-index hook（跟守門分開，非階段非守門）

`hooks/post_tool_use_index.py` + `hooks/_run_index.py`：知識卡（`.rsx/{knowledge,decisions,findings,literature,drift-hunts}` + openspec archive/specs）寫入當下**嘗試觸發 best-effort 增量向量索引**（撞鎖即讓、不排隊，非每次必達），讓 explore 中 ad-hoc 建的 REF 通常不必等到 `/sle:ship` 才進索引。三重 guard（Write/Edit/MultiEdit + 知識卡路徑 + `.rsx/sle.lock` 專案）皆滿足才 spawn 背景 helper；引擎（mcall/RAG）未裝 → WARNING + exit 0、不阻擋寫入、grep 仍可查。

索引語意誠實定位：**hook 是 best-effort 即時層、`/sle:ship` 第 7 步的前景呼叫才是完整性兜底**（同一鎖天然互斥、無需人工判斷順序）。鎖協定內聚在 helper 單一進程、背景永不搶 stale（撞鎖即讓，殘留鎖最遲一個 ship 週期由前景清理）——這是刻意的簡化取捨：曾設計過雙向雙鎖協定應付「本機全域索引 hook 與 plugin hook 並存」，但複雜度全為伺候單一機器的過渡狀態，故改讓 sle 專案的自動索引寫入路徑唯一化。**已知限制**：若某專案同時具備其他 rsx 相容工具的 root marker（例如 `.rsx/config.yaml`）與本 plugin 的 `.rsx/sle.lock`，該類「雙棲」專案仍可能雙寫入——純 sle 專案（僅有 sle.lock）不受影響。

不隨 `/sle:review`/`/sle:drift-hunt` 守門、不寫 guard event、不影響 ship 事件閘門判定。

## 發想工具：`/sle:muse`（跟守門分開，非攻擊姿態）

`/sle:review`（批判、出 verdict、擋放行）跟 `/sle:muse`（brainstorm、補角度、不擋）是**不同認知任務**，
同用 council.py 基建但姿態相反。muse 補的洞：`opsx:explore` 只是同一顆 Claude 腦袋換姿態、推理分布沒變；
scout pool 找的是外部 prior art（蒐集），不是「另一顆腦袋幫你想這題」——異質模型視角這個洞，muse 補。

一個 skill 兩用法（靠喊的時機自分）：**早喊**＝思考還模糊 → 雙臂拆問題/挑假設；**晚喊**＝已有方案 →
雙臂補漏的替代路徑/盲區。純手動、獨立可呼叫、任何階段都能喊，例行成本零（不用的人完全不受影響）。

產出當線索，主代理蒸餾時分 `idea`（發想線索）vs `fact-claim`（事實宣稱，未經驗證 MUST NOT 進決策）；
交還 user 過濾，**不寫入 proposal/decision/REF 等決策資產**（防線：外部模型的「面向」可能憑印象
捏造，不能直接進決策）；真的浮出的洞見，走既有 `.rsx/knowledge/` REF offer 流程。runtime trace 仍留
`.rsx/run/council/`（可 `SLE_COUNCIL_TRACE=0` 關）。

## 研究工具：`/sle:lit`（文獻深探，工具型、非守門）

多主題批量文獻深探（正式承接 research pack `/research:explore`）：aero 搜尋（誠實
留痕票根、SEARCH_FAILED 工具故障≠缺口）→ recall-first 負向過濾（僅剔明確不相關）→ **主代理序列**下載＋
pypdf 驗檔（90s/篇＋連 3 篇失敗熔斷）→ **並行 Sonnet 子代理**建三層 LIT 卡（≤3 分批、全知識點抽取、
abstract-only 誠實分級）→ 結構化回報對帳（`N = F + A + E + 排除`）→ literature RAG 索引。產物落
`.rsx/literature/`（LIT 卡＋RUN log 流水帳；PDF 快取 `pdfs/` gitignore）。
**不參與 ship 事件閘門**（同 muse、不寫 guard event）；架構＝主代理序列 IO、子代理並行認知。
與 explore 的 lit-light scout 分工：scout 只偵察摘要層（情報、用完即丟）、lit 深探入庫（持久資產）；
scout 強命中 → 主代理 offer 升級 `/sle:lit`。

## 研究工具：`/sle:exp`（實驗記錄，工具型、非守門）

陪一個實驗走完一生（sle 內建研究能力的一環）：設計站六問（mode
分級：exploratory ①② 即可、confirmatory 全過）→ 開卡（`experiments/EXP-NN_<slug>/`、主代理串行編
號、prereg 落檔）→ 跑（confirmatory 跑前先路徑限定 commit 卡目錄取得時序證據；repro 四欄 AI 順手
擷取；長訓練背景發出 + task_id 記卡 + 卡標 running + 結束回合，由 harness 完成通知驅動收卡，非發
出即當成功）→ 收卡（runs 全記、mean±std+n 級 confidence、失敗照寫、debug 5 步、G2 不讀 results/
大檔）。三紅線（runs 全記／prereg 先行／baseline 強制）走**純紀律 A**（零機械驗證器）、抽查物證留
卡 frontmatter、`/sle:review` 抽查兜底。**兩用法一入口**：change 內（`ship.md` apply 段路由）＋
ad-hoc（`change: ad-hoc`，升級為正式 change 不改此欄）。`/sle:ship` 收尾掛 CONDITIONAL 幂等實驗彙
整（死路清單＋升級評估＋比較表，回寫 `integrated_in`）。**不參與 ship 事件閘門**；零新腳本（repro
擷取用現成指令、不建 helper）；schema SSOT = `templates/exp.md`。與 lit 的本質差異：lit 是批量管線
（一次呼叫有頭有尾），exp 是生命週期慣例（陪一個實驗走完一生）。

## sle ↔ srsx 交換契約 v0.1

原則：架構/功能/產出「種類與相容性」一樣（**非逐字相同**）；過程可重設計；srsx 也可為配合 sle 而改（協同演化）。

`/sle:init` 產出 `.rsx/` 最小骨架——`{knowledge,decisions,findings,notes,drift-hunts}/` + 資產 schema +
`notes/{status,log,BACKLOG}.md`（**v0.1 拆檔**：status = 當前狀態 marker 結構、log = 工作日誌 prepend、BACKLOG = 5 區 srsx 相容）+ REF-001 + CLAUDE.md `sle:awareness` 區塊 +
`.rsx/sle.lock`（`contract: sle-rsx-exchange-v0.1` / `generator: sle@ver`）。`drift-hunts/` 為每次 `/sle:drift-hunt` 一檔的稽核落點。

**刻意不產出** srsx 內部機械：`_STANDARDS*` / `config.yaml` / `standards_hash` / `init_magnet` / `AGENTS.md`；
**用 `sle.lock` 而非 `rsx.lock`** → srsx 視專案「未初始化」→ 裝 srsx 後 `rsx init` 乾淨「認養」（補機械、保留 sle 資產），不誤判為壞 rsx 專案。

### v0.1 notes 拆檔（與 SRSX known divergence）

sle notes 從單檔 `latest.md`（Zone A + Zone B）拆成：
- **`status.md`**：當前狀態快照、含 MISSION + TACTICAL 雙 marker 區、ship 收尾 MISSION 不洗 / TACTICAL 覆寫、AI 主動載入
- **`log.md`**：工作日誌段（`## YYYY-MM-DD <change>` prepend）、最新在最上、不主動載入、按需 grep
- **`BACKLOG.md`**：5 區待辦（不變）

> ⚠️ **與 SRSX known divergence**：SRSX 仍用單檔 latest.md + `notes/archive/YYYY-MM.md` 按月歸檔結構。SRSX 端工具（`packs/common/checks/notes_checks.py:check_latest_sync` / `context_checks.py` / `packs/rsx/scripts/rotate_zone_b.py`）**不認** status.md / log.md；裝 SRSX 的 user 在 sle 專案內跑 SRSX 工作流（如 `rsx:archive` 觸發 `maintain_checks`）會中斷。要在 sle 專案用 SRSX 工具須等 SRSX 對齊 follow-up 完成（尚未著手）。本 SSOT MUST NOT 對 SRSX 行為做 SHALL 承諾——divergence 由 user 後續決定 SRSX 端跟拆 / 加識別 / 兩者皆做。

### Notes 結構職責

| 檔 | 在幹嘛 | 載入策略 | 寫入時機 |
|---|---|---|---|
| `status.md` | 當前狀態（大方向 + 戰術 + 交接補充）、新視窗讀完就懂 | AI 主動載入 | ship 收尾覆寫 TACTICAL 段；user 喊換視窗時即時更新 |
| `log.md` | 工作日誌段（prepend、最新在最上、append-only）| 不主動載入、按需 grep | ship 收尾 prepend 一段 |
| `BACKLOG.md` | 待辦追蹤 SSOT（5 區）| 按需讀 | ship parking + user 編 |

**職責分界**：歷史問 `log.md`、待辦問 `BACKLOG.md`、其他不來 status 攬。

### Handoff 流程（換視窗交接）

User 喊「換視窗 / 寫交接 / 存狀態」（自然語觸發詞、無硬性語法）或 explicit backup phrase「**寫交接到 status**」（必定觸發 handoff、不允許判為非交接意圖）→ 主代理：
- 當下進度歸 TACTICAL「現在在做什麼」；本 session 結論、下一步、warning 歸「交接補充」
- 已沉澱的長期結論歸 `.rsx/findings/` 或 `log.md`，MUST NOT 持續堆在交接補充
- **交接補充是交接內容唯一入口**，MUST NOT 另建 `.rsx/handoffs/` 或其他交接檔案／資料夾
- **MUST NOT** 動 MISSION 段
- 若浮出 milestone 級目標／門檻／安全邊界，先留交接補充並提醒走 `/sle:explore` milestone offer；handoff 本身仍不得寫 MISSION
- **交接內容 SHALL 自足**：引用的問題／結論／待辦／警告寫全文，MUST NOT 只寫「有 N 個問題」「已分析完」這類需要前一場對話 context 才能解讀的代稱；新視窗僅憑 status.md 即可無損接手
- 寫完告知 user：新視窗讀 `.rsx/notes/status.md` 即接續

### `.rsx/` 根目錄白名單

只允許 `knowledge/`、`decisions/`、`findings/`、`notes/`、`drift-hunts/`、`run/`、存在即代表有使用的 `literature/`、`sle.lock`，以及 SRSX 認養後合法產生的 `rsx.lock`／`config.yaml`／`_STANDARDS*`／`init_magnet` 等機械資產。AI 產出的 ADR、Finding、REF、診斷或交接等知識資產 MUST 放到對應子目錄，不可散落專案根或另創 `.rsx/` 子目錄。使用者個人檔案與專案既有工具／設定檔不在這條 AI-only 規則管轄範圍；產出者不明只列非阻擋 warning。

## 產出時機地圖（哪種知識資產在哪階段誕生）

**REF → explore**（找到值得重用就 offer、高閾值）、**ADR → plan**（架構級拍板當下；ship 兜底）、
**Finding → ship**（實測冒出、有門檻）。一律判斷觸發、offer 制、非 gate。
**LIT ＋ RUN log → `/sle:lit`**（文獻深探當場批量建卡＋流水帳——唯一非 offer 制的資產誕生點，批量
入庫是該 skill 本職；缺口卡仍 offer 制、三件套齊備才建）。
**EXP → `/sle:exp`**（隨實驗當下建，過程層永不刪、非 offer 制——開實驗就開卡是該 skill 本職；
`/sle:ship` 收尾彙整死路清單／升級評估／比較表，見 sle-exp spec）。
（各資產的 schema / 怎麼寫，看 explore / plan / ship / lit 各自檔內——刻意各描述一遍。）

**muse（任何階段手動喊）→ 線索不落檔、真洞才走既有 REF offer**：muse 的雙臂輸出本身 MUST NOT
自動寫入任何決策資產（idea/fact-claim 交還 user 過濾），僅當使用者判斷「這是值得跨 change 重用的
真洞」才走上面 explore 的 REF offer 流程——muse 自己不是知識資產的誕生點，只是觸發契機。

## 可追溯（大量簡化、仍留痕）

每步留可回溯痕跡 + ship 階段事件閘門：openspec change artifacts（proposal/tasks/spec、進 git）+ runtime state 全落 `.rsx/run/`（ignored、不進 git；含 guard.jsonl ship 票根 / council/log.*.jsonl 雙臂留痕 / traces/ structured trace / live.<arm>.log mid-run tail-f / index.lock 自動索引鎖 / index.log 自動索引背景輸出——`.rsx/run/index.log` 是 auto-index hook 唯一可觀測窗口，背景失敗查這裡）+ `.rsx/` findings/ADR/REF/LIT 卡+RUN log（進 git；literature 的 `pdfs/` 除外、ignored）+ 專案根 `experiments/` EXP 卡＋config.yaml（進 git；`results/` 重產物除外、ignored）+ `.rsx/notes/log.md`（工作日誌歸檔、不入 RAG 但 grep 可達）+ git commit。`SLE_COUNCIL_TRACE=0` 為 trace 隱私逃生口。

## 全域規範

繁體中文溝通 / 文件 / 註解；程式識別符英文。UTF-8 無 BOM。
