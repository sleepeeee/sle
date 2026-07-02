# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 這是什麼

sle（Simple Lazy Engineering）＝ rsx 的**極簡替身**，做成可分發的 Claude Code plugin。
以 OpenSpec（`opsx:*`）為底層、砍掉繁重儀式（schema / checkbox / ledger / crossref）——
靠**雙臂對抗審查**、**漂移獵人**和 **ship 階段事件閘門**（add-review-event-gate 2026-06-29）三層守門 + LLM 判斷。哲學：ponytail（最少檔案/儀式）、**80% 想清楚 20% 做**。

> 設計動機 / 守門哲學 / 交換契約 / 時機地圖 / 規範 → `/sle:about`（`commands/about.md`，跨切設計參考；無中央 SOP 檔）。rsx 本體在 `C:\SRSX`。

## 架構（big picture）

- **init（第 0 階段）+ 三階段（explore/plan/ship）+ 2 個守門 command（drift-hunt/review）+ 1 個發想 command（muse）+ 2 個工具型 command（lit/exp）+ `/sle:about`（跨切設計參考、非階段）**
  （`commands/{init,explore,plan,ship,drift-hunt,review,muse,lit,exp,about}.md` → `/sle:init` `/sle:explore` `/sle:plan` `/sle:ship` `/sle:drift-hunt` `/sle:review` `/sle:muse` `/sle:lit` `/sle:exp`，各 self-contained）：
  - `init`：自帶 `.rsx/` 初始化（`scripts/sle_init.py`，無 srsx 依賴）。產出合「sle↔srsx 交換契約 v0.1」（notes 拆檔、與 SRSX known divergence）。**新專案先跑這個。**
  - `explore`：吸收 opsx:explore 姿態 + 意圖逆推 + why-now + 盤本地知識(RAG→grep) + **scout pool router 找現成** + 定案。對話為主、可選知識錨定（高閾值 offer REF），不產 change 儀式檔。第 4 步「站在巨人肩膀」改為 router + 4 個 scout pool（tech / lit-light / community / video）child-ctx 蒸餾後回主代理；主 ctx 只進結論（非全 noise）。設計見 `C:/sle_speace/.rsx/decisions/ADR-03-scout-pool-router-explore-stage-4.md`。想不清楚時可手動 `/sle:muse` 換角度（純選用）。
  - `plan`：`opsx:propose` 寫一頁（PAUSE 後重呼叫先探測 artifacts 是否已存在，存在則跳過）→ **drift-hunt + review 自動收斂迴圈**（三態判定：態 1 衝突即停 / 態 2 兩臂一致 PROCEED 即唯一出口 / 態 3 其餘一律自動修正重跑，連 3 輪落態 3 才 PAUSE 問 user；ADR-09）→ 使用者拍板。第 1 步寫完、進第 2 步前可手動 `/sle:muse` 檢查方案（純選用）。
  - `ship`：`opsx:apply`（Apply 紀律：debug 順序 + FAIL→PAUSE；task 含訓練/評估/數值實驗 → 以 `/sle:exp` 慣例執行）→ **跑 `/sle:review` 審實作** → **跑 `/sle:drift-hunt` 驗掃** → `openspec validate` → `opsx:sync`/`opsx:archive` → 產出捕捉（Finding 有門檻 + 負結果/pivot + `experiments/` 存在時 CONDITIONAL 實驗彙整、幂等 + retro）→ Post-ship 資源感知 RAG 索引（掃 `.rsx/drift-hunts/` 一併）。FAIL→PAUSE 卡關時可手動 `/sle:muse` 召異質雙臂補盲點（純選用）。
  - `drift-hunt`：派子代理（codex 為主、配 Grep/Glob/Read）掃連帶影響、只列不改、type 分流（literal/contract）、落檔 `.rsx/drift-hunts/<id>.md`。`--arm` 旗標預設 `auto`（單臂序列降級 codex→gemini→Explore）；`--arm both` 強制雙臂並行。獨立可呼叫或被 plan/ship 內部呼叫。
  - `review`：雙臂對抗審查（codex ‖ gemini 並行）。`--arm` 預設 `auto = both`；衝突攤牌、不機械整合；缺一補 Explore、雙臂全壞跟 user 攤牌不假裝雙視角。獨立可呼叫或被 plan/ship 內部呼叫。
  - `muse`（add-muse-command 新增）：**發想、非守門**——手動召 codex‖gemini 異質雙臂當發想夥伴補角度，不出 verdict、不擋任何流程。一個 command 兩用法（早喊深挖問題 / 晚喊檢查方案，靠喊的時機自分）。複用 council.py（第三個 caller `--command muse`），產出當線索（分 idea/fact-claim）交還 user 過濾、不寫入決策資產。純手動、獨立可呼叫、例行成本零。
  - `lit`（add-sle-lit-command 新增）：**研究工具、非守門**——多主題批量文獻深探，正式承接 research pack `/research:explore` 職責（sle-research milestone）。管線：aero 搜尋（票根留痕、SEARCH_FAILED 工具故障≠缺口、SI DOI 正規化）→ OpenAlex 缺摘要補值（`scripts/lit_openalex.py`、熔斷）→ recall-first 負向過濾（僅剔明確不相關；庫內 abstract-only 卡有升級例外）→ **主代理序列** download+fitz 驗檔（60s/篇+連 3 篇失敗熔斷、card_path 唯一化）→ **並行 Sonnet 子代理** ≤3 分批建三層 LIT 卡（`prompts/lit_ingest.md`、全知識點抽取、>10 卡攤規模問 user）→ 結構化回報對帳（failed 重派 1 次；等式 N=F+A+E+排除）→ 主代理序列回填 crossref → RUN log 流水帳 → literature RAG 索引。產物落 `.rsx/literature/`（PDF 快取 `pdfs/` gitignore、輪後保留）。**不參與 ship 事件閘門**；架構=主代理序列 IO、子代理並行認知（`C:/sle_speace/.rsx/decisions/ADR-12`）。與 lit-light scout 分工：scout 偵察摘要層用完即丟、lit 深探入庫；scout 強命中 → 主代理 offer 升級 lit。
  - `exp`（add-sle-exp-command 新增）：**研究工具、非守門**——陪一個實驗走完一生（生命週期慣例、非批量管線）：設計站六問（mode 分級：exploratory ①② 即可、confirmatory 全過）→ 開卡（`experiments/EXP-NN_<slug>/`、主代理串行編號、prereg 落檔）→ 跑（confirmatory 跑前先路徑限定 commit 卡目錄——D5 時序證據；repro 四欄 AI 順手擷取；長訓練背景 Bash 發出 + task_id 記卡 + 卡標 running + 結束回合、由 harness 完成通知驅動收卡、非發出即當成功——D6）→ 收卡（runs 全記、mean±std+n 級 confidence、失敗照寫、debug 5 步、G2 不讀 results/ 大檔）。**三紅線走純紀律 A**（零機械驗證器）：runs 全記／prereg 先行／新 metric 首個非-baseline confirmatory 前需 baseline done 卡，抽查物證留卡 frontmatter、由 `/sle:review` 抽查（見 `review.md`）。**兩用法一入口**：change 內（`ship.md` apply 段路由）＋ ad-hoc（`change: ad-hoc`，升級為正式 change 不改此欄）。`experiments/*/results/` gitignore、卡本體進 git、EXP 卡過程層永不刪。`/sle:ship` 收尾掛 CONDITIONAL 幂等彙整（死路清單＋升級評估＋比較表，回寫 `integrated_in`）。**不參與 ship 事件閘門**；schema SSOT = `templates/exp.md`；零新腳本（repro 擷取用現成指令、不建 helper）。
- **`scripts/sle_init.py`**（v0.7.1 瘦身 1224→781 行）：`/sle:init` 的引擎。對標 srsx `rsx_init.py` 但只產契約最小骨架（`.rsx/` 5 個子目錄：knowledge/decisions/findings/notes/drift-hunts + REF-001-why-sle + **notes/{status,log,BACKLOG}**（契約 v0.1 拆檔；status = 當前狀態 MISSION/TACTICAL marker 結構、log = 工作日誌 prepend、BACKLOG = 5 區）+ `sle.lock` contract `sle-rsx-exchange-v0.1`）；純 stdlib、零 srsx import、模板內聯。`ensure_upgrade_structure()` 在既有 `.rsx/sle.lock` 場景補建缺失目錄（drift-hunts/）+ **atomic migration 既有 latest.md → status/log + timestamped bak + 同步更新 CLAUDE.md awareness directive**（cap-latest-md-zone-b 2026-06-29）；migration helpers 抽到 [scripts/sle_upgrade.py](scripts/sle_upgrade.py)（cap-hook-and-migration-split v0.7.1）。**project CLAUDE awareness 模板**（`_awareness_block`）加了 `/sle:muse`、`/sle:lit`、`/sle:exp` 三個獨立段（非塞進四階段表——三者是 ad-hoc 工具、非階段；lit 段含 `.rsx/literature/` 資產指引、exp 段含 `experiments/` 資產指引）；既有專案升級路徑（`ensure_upgrade_structure` 內 `already_migrated=True` 分支）也**無條件呼叫一次** `_update_existing_claude_awareness`，避免舊專案漏補 muse/lit/exp awareness。詳見 `/sle:about` 交換契約段。
- **`scripts/sle_upgrade.py`**（v0.7.1 新增、460 行）：sle_init.py 的 migration 子模組。抽出 `_status_md_valid` / `_log_md_valid` / `_split_latest_md` / `_migrate_latest_to_status_log` / `_update_existing_claude_awareness` / `_migrate_to_run`（含 _STATUS_MARKERS / _ZONE_B_HEAD / _FENCE_RE / _fenced_ranges / _in_fence / _next_bak_name helpers）。對 sle_init.py 的依賴用 **late import**（避免 circular）：phase / fail / LOG_HEADER / _BEGIN_RE / _END_RE / _classify / _awareness_block 在 function body 內 import。只被 sle_init 呼叫、不暴露公開 API。
- **`scripts/prepend_log.py`**：log.md 安全 prepend 工具（cap-latest-md-zone-b 新增）。Why：AI 直接 Read 整 log.md 再寫回有 context truncate 上限（~3200 行）、大 log.md 反寫會 silent 抹除尾部歷史；本腳本在 Python 層做檔案 IO、不經 LLM context、不受 truncate 限制。ship 第 6 步 log.md 寫入 SHALL 用此腳本（`cat <<'EOF' | python prepend_log.py .rsx/notes/log.md`）、MUST NOT AI 直接拼接。
- **`scripts/council.py`**：雙臂審查的 CLI dispatch（harden v2 + ADR-02 後）。codex 走 `--json` JSONL 串流（thread.started 0.5s 即時 liveness）+ Popen 兩條並行 reader thread（防 stderr deadlock、E-2 實證）+ thread.join 防 race（M-1）+ 60s 報告卡 + 60s 0 event 早夭（exit 7 silent-arm、兩臂通用）+ stderr 捕獲入 log + 真實 gemini rc（pty.wait）+ rate-limit retry 一次（exit 6）+ gemini prompt 長度預檢（>16k 字元降級防 ARG_MAX、E-3 實證 agy 無 stdin/file 繞道）+ live tee `.rsx/run/council/live.<arm>.log`（mid-run tail -f、純工作）+ structured trace `.rsx/run/council/traces/<ts>-<arm>.log`（含 token usage、size cap 1MB newline-bounded、v0.6.0 起 functional state 落 `.rsx/`、relocate-sle-state-to-rsx）+ per-arm log 分流。exit code：0/3=不可用/4=timeout/5=weak/6=rate-limit/7=silent-arm。env vars 見 README 表（SLE_EARLY_FAIL_S / SLE_RATE_LIMIT_RETRY_S / SLE_COUNCIL_TRACE / SLE_GEMINI_PROMPT_LIMIT）。**v0.7.4（add-muse-command）**：新增第三個 caller `--command`（review/drift_hunt/muse，預設 review、向後相容既有 live/trace 檔名）+ `--min-chars`（覆寫 `MIN_VERDICT_CHARS`）+ `--early-fail-s`（覆寫 `EARLY_FAIL_S`）——三者皆為 module-level global（單 process 只服務單一 arm+command、main() 用 `global` 賦值直接覆寫既有全域讀取點，無需逐層傳參）；`command==muse` 時 `run_arm` 有輸出保全分支（timeout/非 0 退出碼但有內容 → exit 回 0、不降級）；`_log`/`_setup_live_log`/`_write_trace` 皆帶 command 資訊（log rec 加 `command` 欄位供合併過濾、live/trace 檔名非 review 時加前綴）；self-check 擴到 13 cases（含一條走真正 `main()` argv 解析路徑的端到端驗證）。
- **`prompts/{adversarial_review,drift_hunt}.md`**：council.py 餵兩臂的 sle-owned prompt（3 placeholder：`{{TARGET_LABEL}}` / `{{USER_FOCUS}}` / `{{REVIEW_INPUT}}`，主代理替換）。`adversarial_review.md` 抄 codex plugin v1.0.4 改寫繁中極簡；`drift_hunt.md` 承襲 SRSX L-009 v6 對話式（dogfood 4x recall）。**REVIEW_INPUT SHALL 為「檔案絕對路徑清單 + 改動摘要（≤300 字）+ focus」**（switch-review-to-file-path-mode 2026-06-29、SLE-20 ladder 最高 rung：reviewer 是 agentic CLI、自讀檔比塞全文準）、MUST NOT 貼 proposal/spec/diff 全文。template 加 SHALL Read 指示 + 已讀證據格式要求（防偷懶）。council.py 加 `SLE_PROMPT_LIMIT=8000` mechanical gate（CLI `--prompt-limit` > env > 8000）、超 exit 3 fail loud。
- **`prompts/muse.md`**（add-muse-command 新增）：council.py 第三個 caller 的發想 prompt，**2 placeholder**（`{{PROBLEM_AND_GOAL}}` / `{{CURRENT_THINKING}}`，非上面兩份的 3 個）+ 放開所有工具、唯一紅線不改檔 + ponytail；非 file-path mode（muse 是發想非審查，內容直接濃縮帶入、不強制列路徑自讀）。
- **`prompts/scouts/{tech,lit-light,community,video}.md`**（add-scout-pool-and-agent-reach 新增）：sle:explore stage 4 scout pool 模板、主代理 dispatch Explore subagent 用、child-ctx 蒸餾。4 個 placeholder（ONE_LINE_WHAT / WHY_NOW / DECISION_CRITERIA / LOCAL_KNOWLEDGE）；主代理 dispatch 前自檢空欄、scout 端 INVALID_BRIEF 兜底。預設候選 tech + lit-light；community / video 屬「user 明說才啟」；v1 預設並行上限 2 scout、fan-out ≥3 須攤 cost。詳 ADR-03。
- **`scripts/sle_guard.py` + `hooks/pre_tool_use.py`**（v0.7.1 hook 瘦身 645→406 行；add-review-event-gate 2026-06-29 + relocate-sle-state-to-rsx v0.6.0 + cap-hook-and-migration-split v0.7.1 把 17 case self-check 拆到 [hooks/test_pre_tool_use.py](hooks/test_pre_tool_use.py)；驗證跑 `python hooks/test_pre_tool_use.py`）：ship 階段事件閘門最小機械強制——review/drift-hunt 跑完 SHALL `python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_guard.py append <event-json>` 寫 **`.rsx/run/guard.jsonl`**；ship commit（msg 含 `sle ship:`）前 PreToolUse hook 攔 Bash、查 guard.jsonl 缺事件 deny + actionable msg。**v0.7.0 起 functional state 全 ignored 落 `.rsx/run/`**（ADR-08 supersede ADR-07；三臂顧問共識：append-only 進 git 引 merge conflict + diff 雜訊 + 假稽核三問題）；**v0.6.0 root marker `.sle/` → `.rsx/sle.lock`** 不動（hook 找專案 root 機制保留）；**v0.7.0 `.sle/` 完全 retire**（升級 migration 自動 rename 為 `.sle.bak-<ts>-retired-N/`）。設計重點：shlex argv parse 防 chained / quoting 繞過、change name regex `\S+` 支援 dash、互動式 commit 在 sle 專案 deny、非 SLE 專案 / 一般 commit + exception → safe pass、ship commit + 缺 / 損壞 / exception → safe deny、不擋 push、不查 verdict 內容（踩到再升級）。**v0.7.2（harden-commit-guard）健壯化**：`CHANGE_RE.findall` 抽**所有** `sle ship:` change 逐一驗（防 `-m x -m y` 夾帶未審、SLE-25）+ `_strip_heredocs` line scanner 剝**已閉合** heredoc body（避免 body 內字面 `git commit` 誤擋、SLE-23、未閉合不剝防 false-negative）+ `pointer_check.py` 讀 SKILL.md 用 `utf-8-sig` 容忍 BOM（SLE-13）；self-check 28 cases（SLE-35：本行舊標 21 為過時數字，add-sle-exp-command 順手核對修正）。muse 不擋任何流程、不加 hook（F-005 教訓的機械版；F-006 教訓拆小 change 重啟）。
- **`templates/{finding,adr,ref,drift-hunt,lit,exp}.md`**（追溯產出模板）：兼容 `.rsx` 的最小 schema。`drift-hunt.md`：frontmatter（id/date/scope/hunter/findings_count）+ Hunter 原始清單表 + 主代理驗證表 + Verdict 段。`lit.md`（add-sle-lit-command）：三層 LIT 文獻卡（常駐/按需/指標層、abstract-only WARNING 三級紀律、DOI 去重+升級例外、ID 生成規則）——改造自 srsx research pack `lit_card_template.md`、`/sle:lit` 建卡規格 SSOT。`exp.md`（add-sle-exp-command）：EXP 卡＋`config.yaml` 合一檔（id/change/status/mode/gpu_hours/references_to/supports_findings/prereg/repro/runs/next/created + optional integrated_in/task_id）——改造自 srsx research pack `exp_record_template.md`＋`exp_config_template.yaml`，砍 `template_version`/`prereg_confirmed`/`repro.content_hash` 等機械 gate 專屬欄；`/sle:exp` 開卡規格 SSOT。
- **`scripts/lit_openalex.py`** + **`prompts/lit_ingest.md`**（add-sle-lit-command）：前者 = OpenAlex 批次摘要補值 helper（stdlib、3s timeout/篇、連 3 次 transient 熔斷、`--selfcheck` 5 assertions）；後者 = lit 建卡 Sonnet 子代理 prompt（2 placeholder：`{{DISPATCH_JSON}}` D9 格式 / `{{TOPICS_CONTEXT}}`；只寫指定 card_path、cites 只列 DOI 或精確標題、結尾強制結構化回報 JSON）。
  注意：`sle:init` 的初始化模板**內聯在 `sle_init.py`**，不在此（兩類用途不同）。
- **`.claude-plugin/`**：`plugin.json`（manifest）+ `marketplace.json`（directory source 指向本 repo）。

## 關鍵紀律（非顯而易見，會踩坑）

- **`C:\sle` 只放 plugin 源碼，dogfood 過程產物去隔壁 `C:\sle_speace`**：本 repo 是要打包分發的 plugin
  本體（commands/scripts/templates/.claude-plugin），**不該**塞「用 sle 跑 sle 自己」過程產生的
  `.rsx/` `openspec/changes/*` `.sle/` 等流程治理檔。AI 直接在 `C:\sle` 跑 `sle_init.py` 或
  `openspec new` 會汙染——清理：`mv CLAUDE.md.sle-bak-* CLAUDE.md` 還原 + `trash .rsx openspec`
  送回收筒。**正確做法**：dogfood 切到 `cd C:/sle_speace`（已備好 `.rsx/` `openspec/` `.sle/`），
  artifacts 寫在那邊；只有「最終要改的程式碼」（commands/*.md 等）才寫回 `C:\sle`。
- **改了 plugin 要 bump version 才生效**：本 plugin 是 directory-source，install 時 Claude Code **複製一份**到
  `~/.claude/plugins/cache/sle/sle/<version>/`、跑的是 cache 那份。`plugin.json` 有固定 `version`，
  **光改檔案不 bump version → cache 不更新、改動不生效**。正確流程：
  改 `C:\sle` → `plugin.json` version 遞增 → `/plugin update sle@sle` → `/reload-plugins`（或重啟 session）。
  （懶人版：`/plugin uninstall sle@sle` + `/plugin install sle@sle` + `/reload-plugins`。）
  bump version 同時是**分發紀律**——別人也靠版本號變化才收得到更新。
  **版本紀律（user 2026-06-30 拍板）**：每次 ship 一律 +0.0.1（patch）、不要 +0.1.0（minor）。目前 0.7.6、下次 ship → 0.7.7 → 0.7.8... 不再走「functional change → minor、breaking → major」semver 慣例；理由：sle 還在 dogfood 迭代、minor/major 區分對 user 無實際價值（user = 自己），patch-only 簡單一致。要回 semver 等 sle 對外發布或多人協作再議。
  **加 command/script/template/prompt/hooks 時，同步 checklist（一起改才不漂移）**：`plugin.json` version + `plugin.json`
  description + `hooks/hooks.json`（hooks 註冊 SSOT、**不是** `plugin.json` 內 hooks 段——Claude Code 只認獨立檔；F-007 教訓、add-review-event-gate ship 後發現）+ `marketplace.json` description + `README.md` 結構圖 + 本檔架構段 + **`commands/about.md`**（跨切設計參考、muse 這類新工具的定位/職責分界要在此補——add-muse-command 踩到一次漏列、順手補進本 checklist）+ 含 `prompts/` 目錄（**含子目錄 `prompts/scouts/`**）+ `hooks/` 目錄 + `scripts/sle_guard.py` 等新 script。
  ⚠️ **Claude Code 2.1.x hook 輸出格式**（F-007 教訓、add-review-event-gate ship 後 user 試 runtime probe 發現）：PreToolUse hook 的 deny / allow 訊息 **必須包在 `hookSpecificOutput`** 內、不是 top-level：
  ```json
  // ❌ 錯（top-level、Claude Code 忽略、命令照跑）
  {"permissionDecision": "deny", "permissionDecisionReason": "..."}
  // ✅ 對（nested、Claude Code 認得）
  {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "..."}}
  ```
  allow / pass-through = 不寫 `permissionDecision` 鍵（避免 explicit allow 跳過其他 permission check）。範本見 `hooks/pre_tool_use.py` `_allow()` / `_deny()` + ARS `ars_write_scope_guard.py` SSOT。
  ⚠️ **ARS scope-guard 擋 Write/Edit/MultiEdit 對 enforcement infrastructure** = `.claude-plugin/plugin.json` / `marketplace.json` / `hooks/hooks.json` / `hooks/*.sh` 等（見 ARS `INFRA_PROTECTED_GLOBS`）、agent 用 Write tool 改不動。
  **繞道**（user 授權後可用）：**主代理 Bash heredoc** 可繞過 Write guard、實測成功（`cat > C:/sle/hooks/hooks.json <<'JSON' ... JSON`）——ARS guard 對 Bucket A subagent wholesale deny Bash、但對主代理 Bash 不擋 infra 路徑寫入；user 不在不要擅自繞、user 明示授權再用。  
  保險路線：user 手寫 / PowerShell `Set-Content` 一行解決。
- **觸發＝plugin command**：`/sle:init` `/sle:explore` `/sle:plan` `/sle:ship` `/sle:drift-hunt` `/sle:review` `/sle:muse` `/sle:lit` `/sle:exp`（規則：`commands/<檔名>.md` → `/<plugin>:<檔名>`，**無子目錄**）。手動觸發、不自動。
  曾試 skill 形式，但 plugin **skill 的補全名是裸 `/explore`**（Claude Code 不自動加 `sle:` 前綴）、會撞系統既有 `opsx:explore` 等，故定為 command（git 史有完整經過）。
- **雙臂召喚**（ADR-01 後）：council.py 為主、`Agent(codex:codex-rescue)‖Agent(gemini:gemini-rescue)` 為降級。
  允許 background Bash 跑 council.py + 主代理輪詢觀察 live log，但**必須** `TaskOutput(block=true)` 等到 task 真正結束才進下一步——擋 fire-and-forget 假成功的紀律保留，只放寬「過程中能不能看」。
- **產出兼容但簡化**：findings/ADR/REF 寫進**目標專案**的 `.rsx/`（不是寫進本 repo），ID 接該專案流水；
  填模板必要欄即可，**不回填雙向 crossref、不跑 gate**。EXP 實驗卡例外落**目標專案根** `experiments/`（非 `.rsx/` 內——過程層性質異於 `.rsx/` 知識資產，`results/` 重產物 gitignore、卡本體進 git）。

## 常用指令

```bash
python scripts/council.py --self-check                                  # 驗 council.py
python scripts/council.py --arm codex --prompt-file P.md --cwd PROJ     # 單臂審查（另開 gemini 臂並行）
```

## 雙臂調用（已校準 + e2e 實測，參考 SRSX codex/gemini_dispatch.py）

兩臂皆**自包含**（不依賴 gemini-plugin / srsx），符合 sle 標準安裝目標。實測：codex 3449 字 / gemini 3665 字、皆 exit 0。

- **codex 臂**（ADR-02、harden-council-observability）：`shutil.which("codex")` 解析**完整路徑** + `exec --json --skip-git-repo-check -` 吃 stdin。Popen 兩條 daemon thread 並行 drain stdout/stderr（E-2 實證 stderr=PIPE 不讀會死鎖 ≥ 2 min）；proc.wait() 後必 thread.join() 防尾巴 events 漏（gemini M-1）。verdict text = join 所有 `item.completed` 含 `item.text` 的 events（不挑 item.type、forward-compat reasoning/thinking）。token usage 從 `turn.completed.usage` 取入 log。
- **gemini 臂**：spawn 前 `len(prompt)` > 16000 字元 → 直接 `_ArmUnavailable` 降級（agy `-p` only argv、Windows CreateProcess UTF-16 wchar_t 32767 + escape 1.5-2x 膨脹）。pywinpty ConPTY spawn `agy --dangerously-skip-permissions --add-dir <cwd> -p <prompt> --print-timeout`、`os.chdir(cwd)` best-effort + finally restore（PtyProcess.spawn 無 cwd kwarg）、chunks 即時 tee 到 live log、`pty.exitstatus` 拿真實 rc。**SLE_PROMPT_LIMIT=8000 是 sle 紀律 mechanical gate**（switch-review-to-file-path-mode、file-path mode 後 prompt 該 ≤ 8000）、`SLE_GEMINI_PROMPT_LIMIT=16000` 留作 agy 物理 fail-safe（雙層守）。跨 root 用 env `SLE_GEMINI_EXTRA_DIRS` 加額外 workspace dir。
- **降級訊號（完整 exit code）**：0=ok / 3=CLI 不可用 / transport fail / 預檢失敗 / 4=timeout / 5=weak verdict / **6=rate-limit（retry 一次仍失敗）** / **7=silent-arm（60s 0 event/chunk）**。主代理據 `exit ≥ 3` 走降級鏈（drift-hunt 序列 codex→gemini→Explore；review 補位 Explore）。muse 呼叫傳 `--prompt-limit 0 --min-chars 0 --early-fail-s 0 --command muse` 放寬三個 review 專用機制（見上「架構」段 council.py 條目）。
- **log + trace**（v0.7.0 起所有 runtime state 全 ignored 落 `.rsx/run/`、ADR-08 supersede ADR-07、`.sle/` 完全 retire）：council.py 寫 `.rsx/run/council/log.<arm>.jsonl` 含 `stderr_head/trace_path/token_usage/retry_count/report60s_chars/unknown_event_lines/command`；structured trace `.rsx/run/council/traces/<ts>-<arm>.log`（muse：`<ts>-muse-<arm>.log`）含 prompt head + stdout + stderr + exit + duration + token_usage（size cap 1MB、newline-bounded）；live tee `.rsx/run/council/live.<arm>.log`（muse：`live.muse.<arm>.log`，mid-run `tail -f`）。主代理整合階段合併 per-arm log 寫主 `.rsx/run/council/log.jsonl`（**SHALL 排除 `command=="muse"` 的行**、防並行跑污染）、Explore fallback verdict 也由主代理 append 主檔（帶 `command` 欄位）。
- **SLE-6 已落地**（harden-council-observability 2026-06-28）：完整 council.py 排查性 / exit code 細分 / rate-limit / structured trace 全在此 change 處理。
