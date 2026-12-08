# inv-core：核心技能規則清冊與載入成本（Claude 候選，基準 v0.9.43）

範圍與讀取：已全文讀完 `skills/{explore,plan,ship,review,drift-hunt,muse,rigor,init}/SKILL.md` 與各自 references、`skills/about/SKILL.md`、`about/references/policy.md`、`rsx-exchange.md`、`prompts/` 全部（含 scouts）、`templates/` 全部的標題與關鍵段、`AGENTS.md`、`README.md`。
**只讀部分、未全讀**：`about/references/council.md`（71,547 B，只讀目錄、第一節開頭、「選難度」行，其餘 unknown）、`council-web-v1.md`（只讀開頭，網頁席位 wire 契約，非技能規則）、`claude-shaped-science.md`（只讀開頭與目錄，外部文章對照，非規則）、`rigor/references/lenses.md`（行被截 260 字元，十二節只讀到各節開頭）、`templates/exp.md` 第 61 行之後與 `templates/lit.md`（只讀標題）、`prompts/lit_ingest.md`（只讀開頭 900 B，屬 lit 技能，非本範圍核心）。
行號皆為該檔 `cat -n` 行號。

---

## 1. 載入成本表

說明：「description」欄是 frontmatter `description:` 整行 bytes（含 `description: ` 前綴與換行，約比純文字多 14 B）。9 個核心技能的 description 合計 2,392 B，每次對話都載入（還沒算 autopilot、exp、lit 等其他技能）。

| 技能 | SKILL.md bytes | description bytes | 備註 |
|---|---|---|---|
| explore | 8,567 | 455 | description 本身就寫死「六動作全跑、沒有快速通道」 |
| plan | 10,793 | 379 | |
| ship | 21,086 | 271 | 最大；第 6 步（80–126 行）約占一半 |
| review | 9,058 | 134 | 第 14、26–27 行各為單一超長 bullet |
| drift-hunt | 6,145 | 127 | |
| muse | 4,610 | 287 | |
| rigor | 5,327 | 209 | |
| about | 5,586 | 431 | 說明書，本身不做事 |
| init | 3,288 | 99 | |
| 合計 | 74,460 | 2,392 | |

Reference / 依賴檔載入分類（依 SKILL.md 原文）：

| 檔 | bytes | 被誰引用（行） | 分類 |
|---|---|---|---|
| explore/references/scout-pool.md | 2,996 | explore:30 | **必讀**（第 4 步「每次都要」查外部，派法在此） |
| prompts/scouts/tech.md | 2,724 | scout-pool:92 | 預設必讀（「預設」派） |
| prompts/scouts/lit-light.md | 3,704 | scout-pool:93 | 預設必讀（學術題才派，scout-pool:100–101） |
| prompts/scouts/community.md | 2,931 | scout-pool:94 | 條件（使用者明說口碑） |
| prompts/scouts/video.md | 2,733 | scout-pool:95 | 條件（使用者明說影片） |
| prompts/muse.md | 1,487 | muse:81 | 必讀（muse 每次都要填） |
| templates/ref.md / finding.md | 480 / 467 | explore:65–66、ship:92–94 | 條件（達寫卡門檻才讀） |
| templates/adr.md | 359 | plan:53、ship:94 | 條件（架構級決策） |
| prompts/adversarial_review.md | 4,071 | review（council.py 內部餵入；SKILL 未直接點名） | 由 council.py 載，主代理不必讀；但範本內含事故補丁，每席每輪都吃 |
| prompts/drift_hunt.md | 3,757 | drift-hunt:58 | 必讀（填空格） |
| templates/drift-hunt.md | 1,080 | drift-hunt:79 | 必讀（落檔） |
| about/references/council.md | **71,547** | review:14,15,20,28、drift-hunt:76,78、muse:75,91,93、plan:55、ship:71 | 名義「條件／故障才讀」，實質上 review／drift／muse 的**每次派發**都被指去讀（review:28「照那份做」、muse:75），是全 repo 最大的載入成本；整份 71 KB 無漸進揭露，只有目錄與第一節分診表 |
| about/references/policy.md | 7,820 | review:14、plan:39（隱含）、ship:56（隱含） | 條件，但每輪派發前實質需要 `dispatch-plan` 用法 |
| about/references/rsx-exchange.md | 9,153 | drift_hunt.md:339（派發時要列進 SCAN_ROOTS）、plan/ship 隱含 notes 規則 | 條件 |
| about/references/council-web-v1.md | 10,878 | 只被 council.md 引用 | 條件（網頁席位 wire 契約） |
| about/references/claude-shaped-science.md | 12,133 | about:32 | 條件；性質是外部文章對照，不是規則，可整份移出載入路徑 |
| rigor/references/lenses.md | 7,745 | rigor:90 | 條件（「依題挑用」）；但 rigor:92 對科研強制讀第十二節 |
| templates/exp.md | 12,137 | explore 未引用；exp 技能引用 | 條件（本範圍只列 schema 對 explore 的影響，見第 4 節） |
| templates/lit.md | 3,255 | lit 技能 | 非本範圍 |
| 外部：`~/.agent-rules/shared/costly-run-preflight.md` | unknown（plugin 外） | plan:33、ship:16,68、about:17 | 條件，且是**使用者個人環境路徑**，分發給別人就斷 |

典型觸發成本（估算，bytes）：
- 只觸發 explore：8.6 K（SKILL）+ 3.0 K（scout-pool）+ 約 6–9 K scout 範本 + rigor 5.3 K（explore:32 要求載入）+ muse 4.6 K + muse prompt 1.5 K，約 29–32 K；若 muse 派發再被指去讀 council.md，加 71.5 K。
- plan 一輪審查：10.8 K + review 9.1 K + drift-hunt 6.1 K + 兩份 prompt 7.8 K + council.md 71.5 K + policy.md 7.8 K，約 113 K。
- ship：21.1 K + review/drift 同上。

---

## 2. 規則清冊

分類代號：【保留】【合併→正本位置】【移條件 ref】【交程式（已有/該有）】【轉回歸測試（事故）】【歷史可歸檔】【刪除候選】。另標 ⚑日誌/事故補丁、⇄跨檔重複、✖衝突、📍硬編碼、⛓固定儀式。

### 2.1 explore（SKILL.md、scout-pool.md）

| 檔:行 | 規則（摘要） | 分類 |
|---|---|---|
| explore:3, 12, 18, 31 | 「六動作全跑、沒有快速通道」「先前討論過不算數」「每次從頭走完」 | ⛓ 與新需求直接衝突（改版要三模式、可自主）；**刪除候選（改寫為模式化）**。保護目的（別跳過查證）併入新迴圈 |
| explore:12 | 「全域求快偏好管字數、不管要不要問使用者／查證」 | ✖ 與全域 karpathy「預設自主完成、可逆細節自行決定」張力；【歷史可歸檔】（是對某次 agent 過度省略的補丁） |
| explore:13 | 事實自己查、決策才問 | 【保留】= 新 Grill 迴圈的核心，改為「先查事實」的第一條 |
| explore:14 | 先借鑑再發明 | 【保留】（與 rigor:105、scouts 的「取名字」重複，見 ⇄） |
| explore:15 | 決策題沒得到明確回覆就不進 plan；AI 覺得夠清楚不算共識 | 【保留，必要保護】但限縮為「會改變決策且不可逆的題」；半自主／全自主模式需另寫授權門 |
| explore:16, 29 | 工具壞了要講、降級要在出口說明 | 【保留】誠實揭露；可併成一條通則（about:18 已有同義，⇄ 合併→about 中心思想 5） |
| explore:20 | 開頭必叫 `opsx:explore` | ⛓ 固定儀式；叫不起來自己照做，等於可選 → 【刪除候選】改成可選姿態 |
| explore:22 | 步驟 1 意圖逆推：必以 AskUserQuestion 問候選 | ⛓ 必問、✖ 全域規則「可逆細節自行決定」；改成「只問會改變決策的題」 |
| explore:23 | why-now 必答 | ⛓；【保留】但降為問題樹的一個節點，不必每次 |
| explore:24–29 | 本地知識盤點：mcall → grep → LIT → EXP 卡，逐項「實際跑」 | 【移條件 ref】（流程細節）；「不用我大概知道代替」保留為一句；mcall 缺席的降級 :29 可由腳本偵測（交程式：`mcall doctor` 已有） |
| explore:30 | 外部 prior art 每次必查，範圍窄可自己查但要實際發搜尋 | ⛓ 必查；改為「依缺口由主代理自主派」 |
| explore:31 | muse 必跑、先告知使用者要花額度 | ⛓ 必跑 ⚑；**「告知花額度」是付費保護，保留**；「必跑」改為依缺口 |
| explore:31 | 想法與待驗證事實分開，未驗證事實不進決策、不自動寫進決策資產 | 【保留，證據資格保護】 |
| explore:32 | 攤方案前載入 rigor；至少兩個競爭解讀、寫出什麼會推翻推薦 | 【合併→rigor】（rigor:102–108 已含同義，⇄）；「至少兩個解讀」是固定數字儀式 |
| explore:32 | muse 提出但不採納的路線也列出並寫原因 | 【保留】輕量、有用 |
| explore:34 | 一題一答附推薦；可合併 | 【保留】併入新迴圈 |
| explore:36–45 | 提問紀律：用生活情境、三件事、不用術語、不用空形容詞，附 ❌/✅ 例 | 【保留原則】、【移條件 ref】（範例搬 reference）；「AI 之後怎麼幫你做事」那段較長 → 條件 |
| explore:47–50 | milestone 錨定：先問、高閾值，會改寫 MISSION | 【保留，授權保護】（改 MISSION＝修改持久設定，必須先問）；「offer 疲勞」理由一句即可 |
| explore:52–68 | 知識錨定：達門檻當下寫、不先問；四類才值得寫；30 天邊界；卡型 REF／Finding；source 標確定程度；自己寫的卡是線索不是證據 | 全 SLE 寫卡**唯一門檻正本**（plan/ship/muse/debug/about 皆指向此）。【保留】但門檻文字應搬到單一 reference（about 或 templates），explore 只留指針；:68 「自己剛寫的卡是線索不是證據」為證據資格保護【保留】 |
| explore:62 | 「30 天後重讀不能直接避免重踩」 | 【保留】（可判準，非日誌） |
| explore:72–75 | 出口：不產 change 儀式檔；一句話 what；研究 claim 要寫成可偽證形式；簡列做了什麼 | 【保留】；「簡列這次做了什麼（含查詢與命中、降級、問答）」是固定報告儀式 → 縮為「與預設不同的才寫」 |
| scout-pool:5 | 單點查證不必派 scout | 【保留】 |
| scout-pool:7 | `${CLAUDE_PLUGIN_ROOT}` 字面未替換就自行推導 plugin 根，括號內寫「本機即 C:/sle」 | 📍⇄（同一段在 plan:21、ship:30、review:24、muse:84、init:50 各抄一次，共 6 檔）；【交程式】由 hook／宿主在載入時替換，或 scripts 提供 `plugin_root.py`；刪除全部 6 段 |
| scout-pool:9–14 | 取名字／先找專業做法／附出處／scout 只客觀 | ⇄ 與 4 個 scout 範本逐字重複；【合併→新 scout agent 定義】 |
| scout-pool:90–107 | 4 scout 對照表、問題形狀派工表、預設最多 2 並行、lit 升級由主代理判斷 | 改版後由 agent 定義 + 主代理依缺口自主派；表格可留作 description 提示。「≥3 fan-out 先攤預估 token 成本給使用者」**為付費／額度保護，保留** |
| scout-pool:111–113 | 派工信封四格；ONE_LINE_WHAT 或 DECISION_CRITERIA 空白不派，scout 端回 INVALID_BRIEF | 【交程式】原生 agent 可用必填欄位 schema 取代，4 個範本的 INVALID_BRIEF 段刪除 |
| scout-pool:115 | 優先試 `agent-reach doctor` 活通道，Exa 命中率比 WebSearch 高 | 📍外部工具名；【移 agent 定義】並標明可替換 |

### 2.2 plan

| 檔:行 | 規則 | 分類 |
|---|---|---|
| plan:3, 13, 39 | 「累計最多三輪」寫在 description、中心思想、流程三處，卻同時說「以政策為準 max_rounds」 | ⇄✖ 數字三處硬編碼，正本是 `sle_policy.py` 的 `max_rounds`；【合併→政策】，SKILL 只寫「依 dispatch-plan」 |
| plan:12 | 計畫一定過 `/sle:review`，不自讀自過 | 【保留】 |
| plan:14, 51 | 分歧時依風險拍板；風險類清單（權限/秘密/資料破壞/不可逆/對外契約/金錢/外部副作用/資安） | ⇄ 同一份清單另在 plan:51、ship:18、ship:56 各抄（共 4 份）；**這是必要保護（授權/付費/破壞）**，應【合併→單一 reference 或政策 hard_limits】，其餘三處改指針 |
| plan:15–17 | drift-hunt 不擋路；未驗證假設標「未驗證」；不要停在「建議你跑 ship」 | 【保留】；:17 對半自主模式需調整（半自主可能要停） |
| plan:21 | PLUGIN_ROOT 字面段 | 📍⇄ 見上，【交程式】 |
| plan:24–27 | 讀 status/BACKLOG；BACKLOG 一次開一個；查歷史用 grep 月檔、不整檔 Read log；開場跑 `sle_upgrade.py --check-notes`；黃牌清單必須原帖貼出 | ⚑ 事故補丁式（SHALL/MUST NOT 5 處）。`--check-notes` 已是程式【交程式（已有）】，「黃牌原帖貼出」應由腳本輸出強制而非靠敘述；「grep 月檔不整檔讀」【轉回歸測試】（對應 log 被截斷尾部靜默抹掉事故，ship:99 也有） |
| plan:28 | 與 active change 比對再接續，不覆寫；判不了就 PAUSE | 【保留】 |
| plan:29 | 固定走 `openspec new change`→`status`→`instructions` 三步 | 【交程式（已有 hook）】`openspec_scaffold_guard` 已擋手刻；敘述可縮為一句 |
| plan:31 | artifacts 長度配合內容、不湊章節 | 【保留】 |
| plan:33–37 | 昂貴計算：兩階先導、入口檢查、起跑單；引用外部 `~/.agent-rules/shared/costly-run-preflight.md`；「2026-12-03：目前沒有任何算力需要簽」 | 📍個人環境路徑；⚑ 含日期的現況宣告（:36）；✖ 與 ship:8、ship:68 的「有要簽的算力要使用者點頭」是死分支（現行無此種類）。**付費保護必留**，但條文應移到條件 reference，日期宣告歸檔 |
| plan:39–46 | 審查迴圈：lock → dispatch-plan → 派發順序、`--continue-from`、輪數記在 proposal「已用輪數 N／3」、PAUSE 不計輪、已 PROCEED 席位不再叫… | 大量機械規則（單一 bullet 近 1 KB）。【交程式】輪數記帳（`plan 審查已用輪數：N／3` 文字計數，plan:44）、`--policy-run-id` 一致性、PAUSE 不計輪，都應由 `sle_policy.py`/council 腳本記錄，而非靠 LLM 解析 markdown 行 |
| plan:42 | 動手修計畫前載入 rigor、處置摘要寫進 design「審查處置」段 | 【保留】；「補丁還是方向問題」是好規則 |
| plan:46 | autopilot 期間三輪不適用 | 【移條件 ref（autopilot）】 |
| plan:48–51 | 收斂分流：Minor 寫進 tasks；三輪用完仍有 Critical 寫「已知風險」段；PAUSE 條件 | 【保留】結構；風險清單⇄見上 |
| plan:53 | ADR 只在架構級決策才寫 | 【保留】 |
| plan:55 | 外部臂故障照 council.md | 【保留】指針 |

### 2.3 ship

| 檔:行 | 規則 | 分類 |
|---|---|---|
| ship:10 | Git 動作先跑 `sle_policy.py git-check` | 【保留】已是程式；:10 與 ship:56、76、82 重複提 `git-check` 4 次 ⇄，縮為一處 |
| ship:14 | 別的模型看過才算做完；第 2、3 步不能默默略過 | 【保留】核心 |
| ship:16 | 花錢只有「要簽」的要點頭；先導不合格不為過關重跑 | 【保留，付費保護】；與 plan:36 重複，⇄；外部路徑 📍 |
| ship:18 | 不確定或不可逆就停 | 【保留】= 授權保護；風險清單⇄ |
| ship:20–28 | 7 步表 | 【保留】 |
| ship:34 | 卡住時查根因順序：重現→最小化→中間輸出→對齊文件→REF | ⇄ 與 debug 技能重疊（本範圍外）；【合併→debug】 |
| ship:36 | 同一測試連兩次失敗且假設可能錯→PAUSE | ⛓ 固定數字「兩次」；與 rigor:111「連兩次沒進展」、debug「三次門檻」(rigor:90) 數字不一致 ✖ |
| ship:38 | 派工預設 executor，單檔小修自己做，prompt 要寫「測試失敗即停」 | 【保留】；「顯式帶名稱才吃到便宜模型」是宿主特定知識，宜放 agent 定義 |
| ship:40–42 | 多檔一致先列清單；實驗走 /sle:exp；本步不花錢 | 【保留】 |
| ship:46–56 | 審實作：review 輸入格式、`git add -N`、diff 暫存檔寫在 run/review 不准 run/tmp、最多兩輪、兩輪用完分流 | ⚑ :51 括號是 gemini deny 清單事故補丁；:56 單一 bullet 約 1.3 KB，內含政策、輪數、順序、head_sha、分流 5 種規則。【交程式】diff 檔建立與路徑（該有 `review_pin.py`/`council.py --diff-file`）；輪數交政策；分流風險清單⇄ |
| ship:60–62 | drift-hunt 落檔；`probe-<slug>/` 的 `Reviewed: yes` 由 ship 寫回 | 【保留】但屬 exp 的耦合，【移條件 ref（experiments 存在時）】 |
| ship:64–72 | 機械關卡：`openspec validate --strict`；正式開跑閘門含 council 難度判斷、改考卷標記、修 3 次 PAUSE | 【保留】validate；閘門段與 plan:33–37 ⇄ 重複，且含死分支；難度判準⇄（見 review）；【移條件 ref】 |
| ship:76–78 | 歸檔前先 commit 再跑落點檢查；「順序反了就會重演 F-042」 | ⚑ 事故；【轉回歸測試】（F-042：spec 已標 Done、分發版停在舊內容）；規則本身【保留】 |
| ship:84–90 | 覆寫 status/BACKLOG 前先驗 notes，非零 exit 不寫回；紅牌不自己刪內容 | 【交程式（已有）】`sle_upgrade.py --check-notes/--fix-notes` + `pre_tool_use_notes_guard.py` hook；敘述縮為一句 |
| ship:92–95 | Finding／過程卡判定／ADR-REF 兜底 | ⇄ 門檻指向 explore:52；【合併→知識錨定正本】 |
| ship:95 | 實驗彙整（死路清單、升級評估、done 卡摘要、回寫 integrated_in） | ⚑ 大段只在實驗目錄存在才用；【移條件 ref／exp 技能】，【交程式】回寫 `integrated_in` 可由腳本做 |
| ship:96 | BACKLOG：描述 ≤200 bytes、區 ≤30 列、超長落 backlog/ | 【交程式（已有）】`--check-notes` 已檢；刪文字 |
| ship:97–98 | status.md：4 marker、≤2,000 bytes、三個 `###`、每節一行；覆寫前 grep log 確認舊內容可找到 | 【交程式（已有）】marker 檢查與預算已在腳本；「刪除安全閘」概念【保留】一句 |
| ship:99–103 | log 用 prepend_log.py，不 Read 整檔；輪替由腳本做 | 【交程式（已有）】`prepend_log.py`；與 plan:26 ⇄ |
| ship:105 | 版本：commit 前確認 bump；其他專案讀 `git show HEAD:<manifest>` 再 +1；「2026-11-26 撞號實例」 | 📍⚑ 含 `C:/sle`、日期；【交程式（已有）】`release.py bump`；實例【歷史可歸檔】 |
| ship:106 | 整合（有他線並行）：`SLE_RELEASE_DEFER=1`、`release.py land`、`review_pin.py` | 📍sle 自身專屬流程，不該在通用 ship 內；【移條件 ref（source repo）／AGENTS.md】 |
| ship:107 | commit 只提交明確路徑，不用 `git add -A`；「2026-11-26 `a2417ee` 實例」 | 【保留】規則；⚑ 實例歸檔；【轉回歸測試】（他線改動被一起提交）→ 已有 hard_limits「提交範圍外檔案」 |
| ship:108–126 | commit 落點四行 git 指令、exit code 判讀、5 種拿不到綠燈情況、`@{u}` 警告、PowerShell 5.1 ParserError | ⚑ 約 3.5 KB 日誌式事故累積（F-042、兩席審查實測、PowerShell）。**最該交程式**：寫 `scripts/landing_check.py`（輸出 `ok|remote-missing|no-remote|branch-unknown` 與 exit code）取代整段；規則以回歸測試固化（F-042）|
| ship:128–138 | 兜底索引；mcall、`_run_index.py`、exit 3 重試 60–90 秒；文獻索引依 `rag_profiles.py` 分派 | 【移條件 ref】（只有 mcall 存在才用）；:138 `rag_profiles.py` 是個別專案（碩班研究）契約洩漏進通用技能 📍 |
| ship:140–144 | 出口一句話＋retro 一句；「已發布」只在比過四宿主 hash 後才准寫 | 【保留】；retro 一句為固定儀式但成本低；「四宿主」📍sle 專屬（:126 同） |

### 2.4 review

| 檔:行 | 規則 | 分類 |
|---|---|---|
| review:9, 13 | 不自審；審查者是兩個不同來源 | 【保留，核心】 |
| review:13 | `auto`/`both` 與 council.py 沒有 `--arm both` 同名不同義 | 【交程式】council.py 加別名或報錯更清楚；敘述刪 |
| review:14（1a） | 網頁席位由政策決定；`required` 席失敗 PAUSE；`--continue-from` 不是盲審須標明；`--arm <網頁席名>` 單席重審；autopilot 同政策 | 單一 bullet 約 1.3 KB。【合併→policy.md】（policy.md:30–33 已有同義，⇄）；「延續審查必須標明」【保留，證據資格】 |
| review:15（1b） | 先判難度再派；council.py 自己套 saver | ⇄ 同句另在 drift-hunt:76、muse:91、ship:71 各抄（4 份）；正本在 council.md:82「選難度」；【合併→council.md】，三處改一句指針 |
| review:16 | 席位附 C/M/m 與 file:line；不要求固定標題；≥7 PROCEED、5–6 CONDITIONAL、<5 FAIL；評分缺失自己判 | ✖ 與 prompts/adversarial_review.md:300–317 的固定輸出格式（Critical/Major/Minor/整體）並存，SKILL 說「不要求覆誦固定標題」，prompt 卻規定格式；【合併→一處】。三值門檻 5/7【交程式】`merge-log`／council 可算 |
| review:16 | 要查席位有沒有真讀檔，抽一條 finding 自己 grep 回原文 | 【保留，證據資格保護】 |
| review:17–18 | 任一席嚴重疑慮不放行；分歧不取平均、不挑寬鬆 | 【保留】 |
| review:19 | 指定單臂壞了直接 PAUSE，不降級 | 【保留】 |
| review:20 | 補位不冒充：額度牆不原樣重跑、同源須標明、補位 subagent 優先 verifier、`model="sonnet"` | 單一 bullet 約 900 B；⇄ council.md「降級階梯」；【合併→council.md】；「不假造席位／不冒充」【保留】 |
| review:24 | PLUGIN_ROOT 字面段 | 📍⇄ 【交程式】 |
| review:26 | REVIEW_INPUT 必列 SCAN_ROOTS；缺則不得派發；根缺失回 `incomplete-verification` | 【交程式（部分已有）】`--scan-root` 已程式化，「缺 SCAN_ROOTS 不得派」可由 council.py exit 強制 |
| review:27 | 並行派發；`--policy-run-id`、`--policy-host`、push snapshot、`wait_council.py` 不寫 sleep；`--prompt-file` `--cwd` 一律絕對 | 單一 bullet 約 1.5 KB；⇄ plan:39、drift-hunt:77、muse:93；【交程式】一支 `dispatch_round.py` 封裝 lock＋dispatch-plan＋並行派＋等＋merge-log；`wait_council.py` 已有 |
| review:29–30 | orphan_reap_failed 固定走 PAUSE；結果區塊固定六欄位 | 【保留】PAUSE 規則；六欄位【交程式（schema 驗證）】 |
| review:33–37 | 被 plan/ship 呼叫時只回結果；各席一致 PROCEED 時自問共享盲點 | 【保留】後者是輕量有用規則 |

### 2.5 drift-hunt

| 檔:行 | 規則 | 分類 |
|---|---|---|
| drift-hunt:50–54 | 只看不動；寧多報但逐條核實；沒掃完≠沒漂移；不擋路；報告只代表當下 | 【保留】 |
| drift-hunt:58 | 範本內的 PLUGIN_ROOT 要主代理派發前換成絕對路徑，宿主只替換 SKILL.md | ⇄📍 同 PLUGIN_ROOT 問題的另一型；【交程式】council.py 在讀取範本時自己替換 |
| drift-hunt:60–64 | `.rsx/` 機械清單：檔名＋bytes＋mtime、由 `ls/stat` 產生不得 LLM 摘要、唯一檔名、連結不展開、run/council 與 run/tmp 只看 metadata | 【交程式（已有）】`drift_inventory.py`、`direct_seat.py inventory`；敘述只留「用此腳本」。「連結不得展開／不得開內容」是安全邊界【保留】在腳本 |
| drift-hunt:66–75 | 派發單成形範例（SCAN_ROOTS 等） | ✖ 同時說「prompt 內 SCAN_ROOTS 行只是說明、不再解析」——說明性範例保留一份即可，與 review:26 重複 ⇄ |
| drift-hunt:76–78 | council 派發、難度、gemini 換池、政策鎖、網頁席位 | ⇄ 與 review/muse 同一段落多份 |
| drift-hunt:79–80 | 落檔 `.rsx/drift-hunts/<change>.md`，重跑 -2/-3；回報狀態 | 【保留】；落檔命名可交程式 |
| prompts/drift_hunt.md:332 | 「至少 10 處以上漂移」誘導，後句又說不湊數 | ⚑✖ 刻意口語（:5 註解稱實測提升召回）但自相矛盾；**保留需有證據**（規則：不能證明刪除安全就保留）；建議轉成回歸測試（以固定樣本比較召回），再決定 |
| prompts/drift_hunt.md:339 | `.rsx/` 根與 notes 白名單正本在 rsx-exchange.md，不重抄 | 【保留，單一正本典範】 |
| prompts/drift_hunt.md:340 | 唯讀；「2026-10-25」審查臂建 3 commit 推 GitHub 事故 | ⚑ 事故補丁；規則【保留】、日期與實例【歷史可歸檔】；同事故在 adversarial_review.md:284 又抄一次 ⇄；【交程式】council.py 已強制唯讀（council.md「唯讀 caller」節）則 prompt 內長段可縮 |
| prompts/drift_hunt.md:342, adversarial_review.md:292, muse.md:26 | 「要符合 ponytail 理念」 | 📍使用者個人偏好洩漏進分發 prompt（3 檔）；【刪除候選】或改為宿主可插入的選用片段。安全性：不影響保護規則 |

### 2.6 muse

| 檔:行 | 規則 | 分類 |
|---|---|---|
| muse:3, 67 | 「explore 第 5 動作固定跑一次」 | ⛓ 固定儀式；改為依缺口 |
| muse:71 | 找不同來源，不找自己；Codex 開車 codex→claude | 【保留，核心】 |
| muse:72 | 只聊天不動檔案；結果當線索 | 【保留，必要保護】（prompts/muse.md:14 紅線同） |
| muse:73 | 想法與事實分開、事實列待驗證 | 【保留，證據資格】（⇄ explore:31） |
| muse:74 | 任一臂 exit ≥3 照降級；最後一句標明雙臂／單臂／補位 | 【保留】揭露；降級細節⇄council.md |
| muse:79 | 先告知使用者要花額度 | 【保留，付費保護】 |
| muse:80 | 兩格濃縮、不超過 14000 字（gemini 命令列上限 16000） | 📍數字；【交程式】council.py 檢查長度並明確報錯（上限本就在程式） |
| muse:84 | PLUGIN_ROOT 字面段 | 📍⇄ |
| muse:87–93 | 兩個 council 命令、難度判斷、gemini 換池、live log 檔名、trace 位置、網頁席位 muse 形態 | ⇄ 與 review/drift-hunt；單段約 2 KB；【合併→council.md】，muse 只留與 review 不同處（`--command muse`、不接續、不 push snapshot） |
| prompts/muse.md:16–24 | 五個提示（別只押一個答案、換位置、找有沒有人做過、回到基本限制、事前驗屍） | ⇄ 與 rigor 核心、scout 範本重複；但它是給外部臂的**自足 prompt**，【保留】；改版應成為「想法生成」的單一正本，rigor 引用它 |

### 2.7 rigor（含 lenses.md）

| 檔:行 | 規則 | 分類 |
|---|---|---|
| rigor:88 | 只改變當下怎麼想，不改流程、輪次、關卡 | 【保留】 |
| rigor:90, 92, 94 | 指針、科研強制讀第十二節、排正式批次前先驗必要條件（各組差值皆正→加權總差值必正） | :94 是一條具體統計事故補丁 ⚑，沒有出處；【轉回歸測試／移 lenses 例子】 |
| rigor:96 | 出處清單（Chamberlin…JCGM） | 【歷史可歸檔】→ references，不必每次載入（約 600 B） |
| rigor:102–108 | 七步核心（定義問題、≥3 視角、≥2 競爭解釋、先用已知排除、最能區分的檢驗、攻擊自己、結論只到證據層級） | 【保留】= 新 explore「嚴謹驗證」半邊的骨幹。固定數字：「至少三個視角」「至少兩個競爭解釋」為⛓；改成「依題」 |
| rigor:111 | 連兩次沒進展就退一步 | ⛓✖ 與 ship:36「兩次」、debug「三次」數字不統一 |
| rigor:113–116 | 證據與誠實：摘要/卡片不是原始證據；seed 非獨立樣品；不捏造；報告總共試了幾種 | 【保留，證據資格保護，必要】 |
| lenses §1–§11 | 視角、量測鏈、因果、尺度、異常、驗證、區分檢驗、強度階梯、已知假設未知、分析習慣 | 【保留】條件 reference；§8 結論階梯與 rigor:102 重複 ⇄ |
| lenses §12 | 科研競爭假說與更新（通常二至五項、標來源等級…） | 【保留】；與 research-run 的 hypothesis-lifecycle 可能重複（本範圍外，unknown） |

### 2.8 about / init / README / AGENTS.md

| 檔:行 | 規則 | 分類 |
|---|---|---|
| about:14（中心思想 1） | 「保留靈魂、砍掉儀式…80% 想清楚 20% 做」 | 【保留】；與 explore:12「慢在這裡」⇄；:14 括號內「例外見第 4 點」是修補式 |
| about:15–16 | review 擋、drift-hunt 不擋；審查席不能是自己；研究 goal 審查帳只印模型名不做家族推論 | 【保留】；⇄ review:9,13、drift-hunt:53、AGENTS.md:22（唯一流程）三處 |
| about:17（中心思想 4） | 單一 bullet 約 1.6 KB，混了 openspec validate、算力政策（含 2026 現況）、`check_goal_ledger.py`、LEDGER PASS、探索層字樣 | ⚑ 日誌式堆疊；【拆開】validate 保留；算力→歸 costly-run-preflight；ledger→research-run reference。「探索層：本結果不構成正式放行」是**探索/嚴謹並存**的現成語意，可擴用 |
| about:18 | 打不通就留空值，不冒充過關 | 【保留，核心保護】；explore:16、drift-hunt:52 為其特例 ⇄ |
| about:19, 21–32 | 知識當下寫；產出時機地圖 | 【保留】；與 explore:52–68、ship:92–94 ⇄ |
| about:34–36 | sle↔srsx 交換契約 | 【移條件 ref】已在 rsx-exchange.md；SKILL 已是指針 |
| about:38–40 | 全域規範：繁中、UTF-8 | ⇄ 與使用者全域 CLAUDE.md 重複，【刪除候選】（宿主已載入） |
| about description:3 | 把「council 失敗分診表」寫進 description | 把故障排除塞進 description 讓每次對話多 ~200 B；可縮 |
| init:48–65 | 已有 sle.lock 則跳過；`--with-opsx`；舊 latest.md「0.8.85 起拔除自動遷移」 | ⚑ 版本史補丁（:61–65）；【歷史可歸檔】，改成「舊格式請手動」一行 |
| init:50 | PLUGIN_ROOT 字面段 | 📍⇄ |
| init:67–81 | 產出樹 | ⇄ rsx-exchange.md:14–20 同義；【合併→rsx-exchange】 |
| init:87 | commit 只提交明確路徑，不用 `git add -A` | ⇄ ship:107 同句 |
| README:44–60 | 前置：mcall 需 sentence-transformers+chromadb+bge-m3 2GB；Agent-Reach；aero 路徑 `C:/aeroscholar-cli/...`；POSIX 未驗證 | 📍；【保留】為使用者說明，但硬編碼路徑應改成「設環境變數」 |
| README:62–64, 75–77 | council 細節、OpenSpec 建立規則 | ⇄ council.md、plan:29 重複；【合併】 |
| AGENTS.md:7–8, 14–18, 69 | `.rsx/` 不應存在；`--cwd` 鐵則「已在 2026-07-02、2026-08-06、2026-08-09 各漏一次」；「已決定不在 council.py 加程式守門」 | 📍專屬 dogfood 規則，非分發規則，【保留於 AGENTS.md 但歸檔日期】；✖ 這是「最常踩的坑」卻明言不加守門——**最值得【交程式】**：council.py 在 `--cwd` 解析到 plugin root（有 `.claude-plugin/` 或本 repo marker）時直接 exit 2；並【轉回歸測試】三次漏犯 |
| AGENTS.md:24 | 版本 bump 規則（使用者 2026-12-03 規定每次最小刻度） | ⚑ 日期式使用者規定；【保留】（機器可檢：pre-commit 已有），日期歸檔 |
| AGENTS.md:63 | claude 臂 live 測試花費 `0.4315` 實測 | ⚑ 日誌式；【歷史可歸檔】 |

### 2.9 prompts/scouts 與 templates

| 檔:行 | 規則 | 分類 |
|---|---|---|
| tech:172–175、lit-light:108–111、community:48–51、video:223–226 | 四份同構的「取名字／先找專業做法／搜不到≠沒人做過／出處」四條原則 | ⇄ 逐字級重複 4 次（約 4×700 B）；【合併→單一 scout agent 定義】 |
| 4 scouts 的信封＋INVALID_BRIEF 段 | 四格信封、空白就拒收 | ⇄ 4 次；【交程式／agent schema】 |
| community:55 | Cookie 平台單次 explore Reddit＋Twitter＋小紅書累計查詢 ≤3 條，不 retry，429 立停 | 【保留，帳號/風控保護】；固定數字「≤3」為⛓但屬風控，保留 |
| lit-light:95 | 不下載全文、不入庫、不假裝讀過全文 | 【保留，授權保護】（下載需許可） |
| lit-light:108 | 同一問題換 ≥4 種措辭搜；輸出要列實際措辭 | ⛓ 固定數字；改為「列實際措辭、承認少查」；誠實回報段 :144–147【保留】 |
| lit-light:115–117 | 唯一通道 `C:/aeroscholar-cli/.venv/Scripts/aero.exe`；旗標清單；不含 Google Scholar | 📍硬編碼機器路徑、⚑ 舊旗標「已不存在」；【改為環境探測】 |
| video:228 | `D:/爬攻略/` venv 壞就降級 | 📍個人機器路徑 |
| tech:177 | 通道順序 Exa→GitHub→WebSearch→Jina | 📍工具名；原生 agent 化後改為能力描述 |
| templates/adr、finding、ref、drift-hunt | 簡潔 schema | 【保留】（共約 2.4 KB，成本低） |
| templates/exp.md（12 KB） | EXP 卡＋config；`probe-<slug>/README.md` 三欄（Trigger/Status/Reviewed）；prereg、repro、hypothesis_refs 等 | 見第 3 節；體積大，【移條件 ref】；`hypothesis_refs` 的 SHA/commit 快照欄位細節屬 validator，【交程式（已有）】 |

---

## 3. explore / muse / scouts 專章

### 3.1 會讓 agent 太早鎖死探索或過度問使用者的規則
1. explore description:3 + explore:12：「六動作全跑、沒有快速通道」「先前討論過不算數」——任何自由探索（含一個小問題）都必須走完意圖逆推、本地盤點、外部 prior art、muse、攤方案，才能「進 plan」。這是與改版需求 (1)(2) 的直接衝突。
2. explore:22：步驟 1 必須用 `AskUserQuestion` 讓使用者確認「真正想要什麼」。多數時候 agent 能先查事實再推；與全域「可逆細節自行決定」張力。
3. explore:15：決策題沒得到「明確回覆」就不進 plan。自主／半自主模式要保留的是「不可逆／花錢／授權才停」，而非所有決策題。
4. explore:32：攤方案時至少兩個競爭解讀＋推翻條件＋「用現成／自己做／結合」三選項要使用者拍板，是固定形狀的方案表，會把「探索」過早收斂成「選哪個方案」。
5. explore:73：出口要把定案濃縮成「做 X 達 Y，若 Z 則證偽」可偽證句。**這是把探索提前形式化的入口**：研究 claim 一進 explore 出口就得寫成可偽證形式，再進 plan→`/sle:exp` 開卡；`explore` 本身沒有任何「探針／草稿（probe）」概念（grep 無 `probe`），而 templates/exp.md:9–19 已有輕量 `probe-<slug>/README.md`（Status `active|concluded|promoted-to-EXP-NN`），ship:62 與 drift_hunt 才提到它。結論：自由探索與正式 EXP 之間缺一個 explore 階段可用的「探索層」，about:17 的「探索層：本結果不構成正式放行」是現成語意可延伸。
6. explore:64–66：探索中即寫 Finding `status: tentative`，這是正面設計（暫時性標記），但門檻與 ship 判定捆綁，會讓探索期的猜測進入正式 `.rsx/findings/`；建議探索結果預設走 probe／筆記層，達 :56–60 門檻才升為卡。
7. explore:31／muse:3,67：muse 必跑一次，需先告知使用者「花額度與時間」；全自主模式下這變成每次都花額度。
8. scout-pool:99–107：派工表預設 tech＋lit-light；「徹底盤」fan-out≥3 要先攤預估 token 給使用者——這條屬付費保護，但目前由「規則表」決定派誰，主代理無自主依缺口派工的空間。
9. rigor:102–108 的「至少三個視角、至少兩個競爭解釋」放在每次載入的核心循環，探索初期可能被當成儀式。

### 3.2 必要保護（改版不可刪）
- **授權／持久設定**：explore:47–50（milestone 先問才改 MISSION）；plan:51／ship:18／ship:56（權限、秘密、資料破壞、不可逆、對外契約、金錢、外部副作用、資安→停下）；ship:10 `git-check`；hard_limits（policy.md:32）；drift-hunt/review 唯讀紅線（prompts/muse.md:14、drift_hunt.md:340、adversarial_review.md:284）。
- **付費／額度**：muse:79、explore:31 的「先告知要花額度」；scout-pool:104 fan-out≥3 先攤 token 成本；plan:33–37＋ship:16,64–72 的昂貴計算先導／起跑單（死分支但保護意圖需保留於 reference）；`live-arm` 花費警告（AGENTS.md:63）。
- **證據資格**：explore:31（未驗證事實不進決策）、:68（自己剛寫的卡是線索不是證據）；rigor:113–116；review:16（抽一條 finding 回原文驗）；review:6/muse:73（補位不冒充、同源須標明、延續審查須標明）；drift-hunt:52（沒掃完不等於沒漂移）；about:18（打不通就留空值）；scouts 的「出處可追、沒看到標未確認」（tech:175、lit-light:111、lit-light:144–147 誠實回報）。
- **風控／下載**：community.md:55（Cookie 平台查詢上限、429 停）、lit-light:95（不下載不入庫）。
- **知識門檻**：explore:56–62（避免寫卡洪水；「30 天後重讀」判準）。

---

## 4. 全局觀察

- **跨檔重複正本（⇄）最嚴重的 6 組**：(a) PLUGIN_ROOT 字面段 6 檔；(b) 風險分流清單 4 份（plan:14,51、ship:18,56）；(c) 難度判斷＋gemini 換池句 4 檔（review:15、drift-hunt:76、muse:91、ship:71）；(d) 網頁席位／policy-run-id／dispatch-plan 流程 4 檔（review:14,27、plan:39–40、drift-hunt:77–78、muse:93）；(e) scouts 四原則＋信封＋INVALID_BRIEF 4 檔；(f) 知識錨定門檻在 explore 為正本，ship/plan/muse/about 皆重述。
- **衝突清單**：
  1. explore「無快速通道、先前討論不算數」vs 改版需求（自主模式）與全域「預設自主」。
  2. 輪數：plan「三輪」寫死 vs plan:39「以政策為準」；ship「兩輪」同。
  3. 重試門檻：ship:36「兩次」、rigor:111「兩次沒進展」、rigor:90「debug 的三次門檻」、ship:71「修 3 次」、全域「連續三次」。
  4. review:16「不要求固定標題」vs adversarial_review.md:300–317 固定輸出格式。
  5. drift_hunt.md:332「至少 10 處」vs 同句「不為湊數」。
  6. plan:36／ship:8,68 vs「現行沒有要簽的算力」：死分支。
  7. drift-hunt:66 派發單範例含 `SCAN_ROOTS：` 行但同段說「不再解析」。
- **硬編碼 / 個人環境（📍）**：`C:/sle`（scout-pool:7、plan:21、ship:30,105,126、review:24、muse:84、init:50）、`C:/aeroscholar-cli/...`（lit-light:115、README:59）、`D:/爬攻略/`（video:228）、`~/.agent-rules/shared/costly-run-preflight.md`（plan:33、ship:16,68、about:17）、`rag_profiles.py`（ship:138，碩班專案契約）、AGENTS.md 全文（dogfood 專屬，合理但含 7 個日期、12 個絕對路徑）。
- **日誌式／事故補丁寫法（⚑）熱點**：ship:105–126（日期、commit hash、F-042、兩席審查實測、PowerShell 5.1）、ship:51 括號、drift_hunt.md:340／adversarial_review.md:284（2026-10-25 事故重複兩次）、about:17、plan:26–27、init:61–65（0.8.85 版本史）、AGENTS.md:18,24,63。
- **可交程式（已有）**：notes 預算與 marker（`sle_upgrade.py`）、log 輪替（`prepend_log.py`）、openspec 手刻擋（hook）、版本 bump（`release.py` + pre-commit）、git 政策（`sle_policy.py git-check`）、機械清單（`drift_inventory.py`）、等待（`wait_council.py`）、scan-root（council.py）。**該有**：`landing_check.py`（ship 落點）、`plugin_root` 自動替換、`--cwd` 指向 plugin 本體的 exit 2 守門、輪數記帳（取代 markdown 行計數）、`dispatch_round.py`（封裝 lock＋dispatch-plan＋派＋等＋merge）、review 三值歸類（評分→PROCEED/CONDITIONAL/FAIL）。
- **council.md 71.5 KB**：名義上是「故障才看」的手冊，實質上 review/drift-hunt/muse 的「怎麼派」也指向它。需拆成「派發（短）」與「分診／降級／環境變數（條件）」。我只讀了目錄、第一節開頭、「選難度」行，其餘內容 unknown；建議分段判斷，不建議未讀完就刪。

---

## 5. 摘要：前 5 個最值得改的點

1. **explore 改寫成問題樹＋三模式 Grill 迴圈**：刪除「六動作全跑、沒有快速通道、先前討論過不算數」（description:3、explore:12,18,22,31）；保留「事實先查、只問會改變決策的題、不可逆／付費／授權才停」（explore:13,15,47–50）；補一個探索層（probe／草稿，延用 templates/exp.md:9–19 與 about:17「探索層」語意），讓 explore:73 的可偽證句只在升級到 plan／exp 時才強制。
2. **scouts 原生 agent 化＋合併重複**：4 範本重複 4 條原則、信封、INVALID_BRIEF（約 3 KB），改成 1 個 agent 定義＋通道清單；INVALID_BRIEF 改成必填 schema；硬編碼 `C:/aeroscholar-cli`、`D:/爬攻略/` 改能力探測；保留付費（fan-out≥3 攤成本）、風控（community:55）、不下載（lit-light:95）三項保護。
3. **ship 第 6 步 commit 落點（ship:108–126）與 notes/版本細節交程式**：寫 `landing_check.py`，並把 F-042、2026-11-26 撞號、`a2417ee` 轉成回歸測試；ship 從 21 KB 可降到約一半。
4. **council.md（71.5 KB）與跨檔重複流程拆分**：「派發」短卡（lock／dispatch-plan／policy-run-id／難度）一份正本，review、drift-hunt、muse、plan、ship 只留指針；移除 6 處 PLUGIN_ROOT 字面段（交宿主／腳本替換）；風險分流清單合併為一份（4→1）。
5. **處理硬編碼與衝突**：AGENTS.md `--cwd` 鐵則三次漏犯卻「不加程式守門」→ 加 council.py 守門與測試；輪數、重試次數統一由政策／單一 reference 提供（plan「三輪」、ship「兩輪」、「兩次／三次」）；移除 prompts 內個人偏好「要符合 ponytail 理念」（3 檔）與 about「全域規範」重複段；`drift_hunt.md`「至少 10 處」需先有召回測試才可動。

（未做：council.md 全文與 lenses.md 長行未完整讀；沒有跑任何 self-check 或實測；刪除候選均未實際驗證依賴者，執行前需 grep 呼叫者。）
