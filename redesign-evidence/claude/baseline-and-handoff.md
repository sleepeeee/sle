# 基準快照與跨階段交接契約（Claude 候選）

基準 `de65d8d`（v0.9.43），工作樹 `C:/sle-redesign-claude`，分支 `redesign/autonomous-explore-claude`。Python 3.11.9，起始 `git status --short` 為空。

---

## 任務 B：跨階段交接契約

### B0. 先講結論

1. 這個基準裡**沒有** `typed_action`、`phase` 型別或任何「交接物件」；`sle_policy.py` 只管三件事：審查席位派發（`dispatch_plan` :560）、CLI/網頁席位閘（`check_web_dispatch` :680、`check_cli_dispatch` :728）、Git 動作閘（`git_check` :805）。階段之間的交接**全靠 SKILL.md 文字與主代理自律**，只有少數幾處有程式驗。
2. repo 內 grep `AI-proxy／代決／UD-／user-decisions` 零命中；「AI 代決」目前只有兩種散落格式（plan 的「該輪處置摘要」、autopilot 的「三欄」），沒有統一記錄。
3. 自由被鎖死的地方集中在四類：explore 的「六動作全跑、沒有快速通道」、explore 的「決策題沒得到明確回覆就不進 plan」、plan/ship 的輪數上限與「已知風險」流程、research-run 的「超出 goal 授權就關路線」。

### B1. 交接圖

```
使用者話
  │
  ▼
explore ──(入口：無；先前討論不算數 explore:12)
  │ 出口產物：對話內「一句話 what」＋「這次實際做了什麼」清單；可選 REF/Finding 卡(tentative)；可選 MISSION offer
  │ 檢查者：無程式；explore:15 靠主代理自律「決策題要使用者明確回覆」
  ▼
plan ──(入口：explore 的 what；plan:23-29 比對 active change；沒 .rsx 先 /sle:init)
  │ 出口產物：openspec change（proposal/tasks/design/spec delta）、proposal 內「plan 審查已用輪數：N／3」、
  │          design 內「審查處置」段、tasks 內「已知風險」段、（昂貴計算）起跑單檔
  │ 程式檢查：openspec CLI（hook openspec_scaffold_guard.py 擋手刻 change）、council.py/dispatch-plan（政策鎖 run-id）、
  │          sle_upgrade.py --check-notes（開場）
  │ 純文字：輪數記帳、風險分流、「核心目標不可改」
  ▼
ship ──(入口：plan 已交接，「使用者不需再次確認」ship:8；沒檢查 plan 是否真的 PROCEED，只讀 tasks.md)
  │ 出口產物：實作 diff、.rsx/run/review/<change>-diff.txt、.rsx/drift-hunts/<change>.md、歸檔、Finding/ADR/REF、
  │          status.md、log*.md、commit、「commit 落點」結果、起跑單檔
  │ 程式檢查：sle_policy.py git-check（commit/push/archive）、openspec validate --strict、sle_upgrade.py --check-notes、
  │          prepend_log.py、release.py（bump/land）、review_pin.py、council.py
  │ 純文字：review 兩輪、閘門「使用者點頭」、「別的模型看過才算做完」
  ▼
exp（ship 第 1 步或 ad-hoc 呼叫）：設計站六問→卡→跑→收卡；probe-<slug>/ 輕量容器
  │ 程式：openspec 無；hooks/post_tool_use_index.py（寫卡索引）；check_goal_ledger.py hypothesis-check（只有填 hypothesis_refs 才觸發 exp:108）
  ▼
（研究線）research-goal ──產出 /goal 文字（≤4000 UTF-16 碼元，research-goal:74）──▶ 新對話 research-run
  research-goal 入口：載入 explore 六動作（research-goal:20）；出口：goal 文字，不動手（research-goal:12）
  research-run 入口：goal 本身；每題：review 三關（第一關 muse＋review＋drift 各兩席、第二關結論 review 兩席、第三關收尾 drift 兩席＋終驗）
  程式檢查：check_goal_ledger.py（start/freeze/fallback/final-check/check/contract-check/hypothesis-check/provenance-check，:6919-7012）
           只讀 council.py 寫的 `.rsx/run/council/log.<arm>.jsonl`＋自己的凍結紀錄
autopilot：只接 plan 續跑與 ship，MUST NOT 接 explore（autopilot:49）；起跑條件 tasks.md 有未完成項＋核心方案已拍板（autopilot:31）
review／muse／drift-hunt：被呼叫，回 `status / failed_arm / evidence / replaces_arm / pause_reason / verdicts` 固定區塊（review:34-35），放行由 caller 判
```

### B2. 各階段「入口條件／出口產物／下一階段收到時檢查什麼」

| 階段 | 入口條件 | 出口產物 | 下游收件時實際查什麼 | 誰查 |
|---|---|---|---|---|
| explore | 使用者模糊方向；無任何前置檢查 | 一句話 what；定案可偽證形式（研究類，explore:73）；實際做了什麼清單（explore:74）；達門檻的 REF/Finding | plan 開場讀 status/BACKLOG、比對 active change（plan:24-28）；**不驗 explore 是否真跑過六動作**，也沒有 explore 產物檔 | 純文字 |
| plan | explore what；專案有 `.rsx/` | change 檔＋輪數行＋審查處置＋已知風險 | ship 讀 `tasks.md`；autopilot 要求 `tasks.md` 存在且有未完成項（autopilot:31）；hook 查 change 是否由 `openspec new` 建（`hooks/openspec_scaffold_guard.py`） | 部分程式 |
| ship | plan 完成；`git-check` 放行才 commit/push/archive（ship:10） | commit、歸檔、紀錄 | commit 落點用 `git merge-base --is-ancestor`（ship:113）；`openspec validate --strict`；`--check-notes` | 程式 |
| exp | 專案已 init；命中起跑單條件 | EXP 卡、results、起跑單 | `check_goal_ledger.py hypothesis-check`（選擇性）；`probe-` 目錄結構「只管根目錄」（exp:26） | 部分程式 |
| research-goal | 載入 explore 六動作；使用者拍板方案（research-goal:26-30） | `/goal` 文字 | 長度驗證指令（research-goal:74）；固定句與正本逐字相同（:73）；goal 本身不再被審（:77） | 長度為程式，其餘純文字 |
| research-run | goal；先 `check_goal_ledger.py start`（research-run:51） | 結果區塊、卡、終驗 | `check_goal_ledger.py check` 第一行 LEDGER PASS／FAIL | **程式（唯一有硬帳的交接）** |
| autopilot | `CLAUDECODE=1`；使用者回「開始」（autopilot:26）；目標三欄（目標／判準／邊界）凍結 | 收尾報告、交接補充 | git-check `--workflow autopilot`；起跑單四欄；降級階梯 | 部分程式 |

### B3. 探索階段的自由被下游重新鎖死（`檔:行`）

| # | 探索面的自由（想要的行為） | 鎖死位置 | 鎖法 |
|---|---|---|---|
| 1 | 先 Probe 試算再決定方向 | `skills/explore/SKILL.md:20` 「這階段只思考，不實作、不產 proposal／tasks」；`:12` 「沒有快速通道」 | explore 不能碰任何計算；`probe-<slug>/` 只存在於 exp（`skills/exp/SKILL.md:28`），而 exp 的入口是 ship 第 1 步或使用者另行呼叫，explore 無法呼叫 |
| 2 | probe 結果回灌方向 | `skills/exp/SKILL.md:30-31` 探針不得承載確認性結論，升級要先 commit prereg 再寫結果；`:107` 卡凍結 | 探針→EXP 單向且昂貴；探索階段拿 probe 結果改方案時沒有一條路徑不撞「時序倒置」 |
| 3 | 可逆事項由 AI 代決 | `skills/explore/SKILL.md:15` 「決策題沒得到使用者明確回覆就不進 plan（AI 自己覺得『應該夠清楚了』不算共識）」；`:32` 「要正式選擇時用 AskUserQuestion」；`:34` 「決策題預設一題一答」 | 沒有「可逆低風險 → AI 代決並記錄」分支；對照 plan:14 與 `research-run:81` 才有代決空間，即「越往下游越自由，越往上游越不自由」，方向顛倒 |
| 4 | 範圍小就少做 | `skills/explore/SKILL.md:12,18` 六動作全跑；`:31` muse「必跑」；`:30` 外部 prior-art「每次都要」 | description 與中心思想雙重鎖（`explore:3`） |
| 5 | explore 結果可以含未驗證假設往下走 | `skills/plan/SKILL.md:16` 「沒實測的假設要明寫、標未驗證」；`:50` 三輪用完含未驗證假設照寫已知風險 | 允許但只能在 plan 之後以風險形式出現，explore 不能「探索中承認不確定就先走」 |
| 6 | plan 階段改變方向 | `skills/plan/SKILL.md:53` 「核心目標不可改，其餘自己修」；`:51` 涉及權限、不可逆等一律 PAUSE | explore 定案的 what 被當成不可變；若 plan 審查發現方向有誤，沒有「回 explore」的邊，只有 PAUSE |
| 7 | ship 中途發現要 explore | `skills/ship/SKILL.md:8` 「plan 已交接，使用者不需再次確認」；`:18` 假設錯就 PAUSE；`autopilot:49` autopilot 不接 explore | 回退邊只有「停下等人」 |
| 8 | 研究探索中隨時試新路線 | `skills/research-run/SKILL.md:24` 從未審過的新路線只能寫 work log、標 exploratory、不算結論；`:81` 超出 goal 授權就關閉路線並記「需使用者拍板」 | 探索自由被降成「不計入結論」 |
| 9 | goal 內的彈性 | `skills/research-goal/SKILL.md:12` 預設只討論不動手；`:14` 可預見要問使用者的事要「這階段先問完」；`:20` 又強制套 explore 六動作；`:28` 生成階段 muse＋review 各一次，之後禁止再審（`:77`） | 與 explore 同鎖；加上 goal 文字上限 4000，研究 explore 的彈性被壓成一頁 |
| 10 | 花錢／長算的探路 | `skills/plan/SKILL.md:33-37` 先導兩階；`skills/ship/SKILL.md:42` 「本步不花錢」，閘門 task 與「閘門後」task 一律不做 | 目前 2026-12-03 起遠端算力免簽，但 plan/ship 仍把「先導」排到 plan 之後，explore 看不到任何算力 |

### B4. 授權來源與流動

```
使用者（聊天原話）
  ├─▶ AskUserQuestion 選項回覆（explore:22,32；research-goal:30）──▶ 記在對話，無落檔格式
  ├─▶ 「開始」（autopilot:26）──▶ 目標清單凍結（三欄），status.md「交接補充」(autopilot:27)
  ├─▶ 起跑單點頭（ship:69；exp:76）──▶ 原話記入起跑單檔（唯一有「原話記錄」要求的授權）
  └─▶ 手簽授權紀錄（--grant-record，check_goal_ledger.py:55,6982）──▶ authorization_status：ok／expired／missing
                                      （代理不寫；只有 research 假說契約線用；:5437 標「使用者（手簽，代理不寫）」）
sle_policy.py（使用者/專案/全域三層設定，`.sle/policy`；defaults 在 scripts/sle_policy_defaults.json:155-168）
  ├─ git：commit/push/archive ∈ {auto, never}；autopilot 子表 inherit（git_check:805-823）
  ├─ dispatch：席位開關、max_rounds（plan 預設 3，ship 預設 2）
  └─ HARD_LIMITS（:41）：任何層都不能放寬
AI 代決：
  ├─ plan:14 「主代理自己拍板並把理由記進該輪處置摘要」（design.md/proposal.md 的『審查處置』段）
  ├─ autopilot:66 「採納與否記三欄：採納哪一方／依據什麼證據／另一方的異議」，且「沒有計數器，靠自律」
  └─ research-run:60,81 關閉路線＋「需使用者拍板」記進 run/work log
```

AI-proxy 目前**沒有統一紀錄格式**：三處各寫各的，無編號、無可 grep 的固定標頭、無「是否可逆」欄、無使用者事後否決的回寫路徑。沒有任何 script 讀它們。`~/.agent-rules` 的 UD（user decision）在外部專案（碩班主題研究）存在，但本 repo 的程式與 skill 完全不認識。

### B5. 交接檢查：程式 vs 純提示詞

程式在做：

| 檢查 | 檔／函式 |
|---|---|
| Git 動作閘 | `scripts/sle_policy.py:git_check` |
| 席位派發與網頁／CLI 閘、`[POLICY-DENIED]` exit 2 | `sle_policy.py:dispatch_plan`、`check_web_dispatch`、`check_cli_dispatch`；`council.py` 自己拒絕被政策關的臂 |
| 政策 run-id 鎖定 | `sle_policy.py:lock`（:399）、`read_lock`（:368） |
| 審查帳（三關席位、凍結檔 sha256、終驗順序、假說契約） | `scripts/check_goal_ledger.py`（`start/freeze/fallback/final-check/check/contract-check/hypothesis-check/provenance-check`） |
| notes 預算（紅牌/黃牌/AUTO） | `scripts/sle_upgrade.py:check_notes`（:691）；`--fix-notes` |
| 日誌寫入與輪替 | `scripts/prepend_log.py` |
| 手刻 change 被擋 | `hooks/openspec_scaffold_guard.py`（只擋 Write/Edit 類工具，不擋 shell） |
| notes/資格目錄寫入守門 | `hooks/pre_tool_use_notes_guard.py`、`hooks/pre_tool_use_qualification_guard.py` |
| 知識卡寫入後增量索引 | `hooks/post_tool_use_index.py`、`_run_index.py` |
| 版號／分發／整合 | `scripts/release.py`、`release_verify.py`、`review_pin.py` |
| 席位憑據 | `scripts/qualification_records.py`（寫入拒絕 L1/L2 不過） |

只是提示詞文字：

- explore 六動作是否真的跑過、muse 是否呼叫、決策題是否真得到明確回覆。
- plan「輪數行」與「審查處置」段一致性（plan:44 自己寫「不一致取較大者」，無腳本）。
- ship 兩輪上限、`PROCEED` 判讀、風險分流、「別的模型看過才算做完」。
- AI 代決的所有紀錄（B4）。
- autopilot 降級門檻（自承「沒有計數器，靠自律」，autopilot:66 附近）。
- research-goal 的固定句逐字相同（只有長度有驗證指令）。
- 昂貴計算：「先導原文寫進 log」是否做了；`exp:82` 拒跑條件。

### B6. 把 explore 改成 adaptive 循環＋三模式時，必須同步改的下游檔

（「三模式」依主代理題意視為例如 Think／Probe／Decide 之類；以下以「explore 增加：可迴圈、可先導試算、可記 AI 代決」為前提推導。）

| 檔 | 為什麼必須同步 |
|---|---|
| `skills/explore/SKILL.md`（:3 description、:12、:15、:18-32、:70-74） | 本體。description 現在寫「六動作全跑、沒有快速通道」，會與新模式互斥；`description` 是 skill 觸發文字，也同步進四份 manifest 的描述範圍外（不用動），但改 SKILL 必須 bump 版號（AGENTS.md 規定走 `release.py bump --to`） |
| `skills/explore/references/scout-pool.md` | 動作 4 的派法；若改成「依模式/依需要才查」，派法的前置條件要改 |
| `skills/plan/SKILL.md`（:6-17、:23-29、:53） | plan 把 explore 的 what 當不可變核心（:53）、入口只讀 status/BACKLOG；adaptive explore 的產出（例如含 probe 結果、AI 代決紀錄）要有入口位置，否則 plan 看不到 |
| `skills/plan/SKILL.md:33-37` 昂貴計算段 | 若 explore 允許 probe 試算，plan 的「建置＋先導」會與 probe 重複；要定 probe 與 plan 先導的關係（可重用？） |
| `skills/ship/SKILL.md:8,42` | 「plan 已交接不再確認」與「本步不花錢」要承接 explore 已授權的 probe；否則 probe 授權在 ship 被再鎖 |
| `skills/research-goal/SKILL.md:20,26-30,77` | 它「載入並遵循 explore 的六動作」；explore 改了，這句引用的語意就換了（goal 總是走完整六動作還是看模式？）；另外 `:14` 「可預見的問題先問完」要與 AI 代決對齊 |
| `skills/research-run/SKILL.md:14,24,81` | 與 goal 衝突時 goal 優先；若 explore 產出 AI 代決紀錄，research-run 要知道哪些事屬「goal 已授權」，否則 `:81` 仍會把它當未授權關路線 |
| `skills/autopilot/SKILL.md:49` | 明文「MUST NOT 接 explore」；若 explore 變成可自主的 adaptive 循環，這條要重新定（哪一模式可託管） |
| `skills/exp/SKILL.md:26-31` | probe 容器、prereg、升級規則；explore 的 Probe 若落在 `probe-<slug>/`，必須對得上 `Reviewed: no/yes`、「不得承載確認性結論」 |
| `skills/about/SKILL.md` 與 `skills/about/references/policy.md` | 設計理念說明書；寫「explore 六動作」與「資產誕生時機」，改了不同步會自相矛盾 |
| `skills/muse/SKILL.md:1-35`、`prompts/muse.md` | explore 動作 5「必跑」；三模式若可略過 muse，這些「explore 固定跑一次」的措辭要改 |
| `skills/review/SKILL.md`、`skills/drift-hunt/SKILL.md` | 只在 plan/ship 內被叫；若 explore 新增迴圈需要審查，才改。否則不動 |
| `scripts/sle_policy.py` + `scripts/sle_policy_defaults.json` | 若要有「AI 代決」授權旗標或 explore 階段 dispatch-plan（`--stage` 現有 plan/ship/review/drift_hunt/muse，沒有 explore；muse 在 explore 時以 `--stage muse` 取）；新增 stage 或政策鍵要同步 `validate`（:211）與 self-check（:918） |
| `templates/`（`ref.md`、`finding.md`、`exp.md`、`adr.md`） | AI 代決若要落檔，模板需要新欄位（或新模板）；現有 `status: tentative` Finding 已是半成品 |
| `plugin.json`、`.claude-plugin/`、`.codex-plugin/`、`gemini-extension.json`、`.agents/plugins/marketplace.json` | 版號 bump（AGENTS.md：沒 bump 等於沒發布）；description 六處由 `release.py bump` 寫 |
| `README.md`、`RELEASE.md` | 若 README 列了 explore 六動作／流程描述，一併同步（未逐行確認，列為待查） |
| `hooks/*` | 目前沒有 hook 攔 explore；若新增「explore 產物」檢查才需動。`hooks.json` 與 `claude-codex-hooks.json`、`gemini-hooks.json` 三份 schema 要同改 |

最小斷裂風險排序：research-goal（直接引用）＞ autopilot:49 ＞ plan:53 ＞ ship:8,42 ＞ about/muse 文字。

---

## 任務 A：基準測試快照

環境：Python 3.11.9；起始 `git status --short` 為空；HEAD de65d8d。基準 scripts 與 hooks 在第一輪清單中**全數存在**（沒有「不存在」項）。

### A1. 已完成（耗時 / exit / 末行）

| command | exit | 耗時 | 末行 |
|---|---|---|---|
| `python scripts/council.py --self-check` | 0 | 165s | `council.py self-check OK` |
| `python scripts/sle_policy.py --self-check` | 0 | 17s | `sle_policy self-check OK` |
| `python scripts/sle_init.py --self-check` | 0 | 9s | `sle_init.py self-check OK（含 notes 預算驗證器）` |
| `python scripts/chatgpt_seat.py --self-check` | 0 | 46s | `chatgpt_seat self-check: ALL PASS` |
| `python scripts/prepend_log.py --self-check` | 0 | 1s | `prepend_log.py self-check OK（...）` |

### A2. 其餘項目（背景串列，全數 exit 0）

| command | exit | 耗時 |
|---|---|---|
| scripts/check_goal_ledger.py --self-check | 0 | 177s（末行：全部情境通過） |
| scripts/wait_council.py --self-check | 0 | 28s |
| scripts/release.py --self-check | 0 | 94s |
| scripts/release_verify.py --self-check | 0 | 243s（V1–V14；L3 實呼不執行） |
| scripts/qualification_records.py --self-check | 0 | 61s |
| scripts/direct_seat.py --self-check | 0 | 5s |
| scripts/web_seat.py --self-check | 0 | 0s |
| scripts/web_seat_core.py --self-check | 0 | 0s |
| scripts/gemini_web_seat.py --self-check | 0 | 1s |
| scripts/council_stats.py --self-check | 0 | 0s |
| scripts/review_pin.py --self-check | 0 | 6s |
| scripts/stage_gemini_extension.py --self-check | 0 | 1s |
| scripts/lit_openalex.py --selfcheck | 0 | 0s |
| hooks/test_openspec_scaffold_guard.py | 0 | 0s |
| hooks/test_post_tool_use_index.py | 0 | 1s（16 groups） |
| hooks/test_pre_tool_use_notes_guard.py | 0 | 0s（9 組） |
| hooks/test_qualification_guard.py | 0 | 0s（9 組；有一行預期 WARNING） |

22 項全 exit 0。（第一輪中途停掉 check_goal_ledger 後，其後項目以串列重跑；council／sle_policy／sle_init／chatgpt_seat／prepend_log 為第一輪結果。）

### A3. 其他含 self-check／test 的檔
`scripts/`：council_arms.py、council_shared.py、drift_inventory.py、pointer_check.py（需外部 agent-reach，不跑）、sle_upgrade.py（`--check-notes`）、research_run.ps1；未逐一確認其旗標。

### A4. 殘留物與工作樹
`git status --short`：僅 `?? redesign-evidence/`。頂層無 `.rsx/`、`.sle/`。**`hooks/__pycache__/` 冒出**（hook 測試產生，被 .gitignore 擋，未刪，交主代理處理）；scripts 下未見 `__pycache__`。
