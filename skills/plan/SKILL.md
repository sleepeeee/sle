---
name: plan
description: explore 已定案要產計劃時可主動建議 — 定計劃：漂移獵人＋雙臂審自動收斂
---

# sle / plan — 定計劃（最貴、要審）

> 前提：`/sle:explore` 已定案，手上有一句話 what。沒有就先回 explore。
> 哲學：最少檔案、最少儀式。靠雙臂對抗審查 + 漂移獵人守門，不靠機械 gate。繁中溝通、識別符英文。
> **開場**：若專案有 `.rsx/notes/BACKLOG.md`，先掃 `48hr-followup` 區、提醒逾期未處理項（sle 無排程，
> 靠進工作流時 review）。若專案無 `.rsx/`，本 change 的追溯收尾需先 `/sle:init`。

## 完整流程總覽（進來先讀完，別急著動手）

plan = propose 一頁計劃 → drift-hunt+review 自動收斂迴圈 → 你拍板。
核心是中間的迴圈：每輪先 drift-hunt 再 review，用三態決定「放行 / 自動修 / 停下問你」。

| # | 步驟 → 做什麼 | 完成條件 / 出口 | 打勾 | 細節 |
|---|---|---|---|---|
| 0 | **開場探測** → Glob 查 change artifacts 是否已存在（PAUSE 後重呼防呆） | 判定全新 / 續跑 / 已完成 | [ ] | §0 開場探測 |
| 1 | **寫一頁計劃** → `opsx:propose` 產 proposal/tasks/最小 spec delta | 精簡不灌水；複雜才寫 design.md | [ ] | §1 |
| 2 | **自動收斂迴圈** → 每輪 drift-hunt→review，三態判定（見下框） | 態 2 兩臂 PROCEED 才出迴圈 | [ ] | §2 |
| 3 | **拍板記 ADR** → 架構級決策當下記 `.rsx/decisions/` | 一般小改免 | [ ] | §3 |
| ✔ | **出口** → 計劃 + 連帶影響攤給你、拍板才進 `/sle:ship` | commit `sle plan: <change>` | [ ] | 出口 |

  迴圈三態（step 2 每輪固定順序；另受下方停損契約約束）：
      ① drift-hunt 先跑 ──阻擋?──是──→ 自動修正、不跑本輪 review、回下一輪重跑 drift-hunt 驗證
                          │              （除非命中停損契約才停、問你——見下）
                          │否／已修正無停損
      ② review 再跑 ──判定──→
          態1 衝突（兩臂分歧 / 降級剩一臂 / 無有效 verdict）→ 停、問你
          態2 兩臂皆 PROCEED（唯一放行出口）───────────→ 出迴圈、拍板
          態3 其餘（單臂 Critical / 兩臂 FAIL / 兩臂 CONDITIONAL）→ 自動修、回頭重跑
      態3 出圈唯二停損見 §2「審查迴圈停損契約」（因果惡化 Critical / 同根因連續 3 輪無實質進展），非固定輪數

> 🔴 **不可跳過紅線**：step 2 迴圈裡的 drift-hunt + review 是硬紅線，MUST NOT 跳。
> 態 2（兩臂都 PROCEED）是唯一能出迴圈的出口——沒跑到、或自行認定「應該沒問題」就放行，
> 違反契約。要跳必須明說、問你。
>
> **打勾語義**：打勾 = 每完成一步在對話內明文報告、非改檔、`[ ]` 僅視覺參考。
> **定位**：plan 打勾**純提示層**（plan 無機械閘門、靠 LLM 自律 + 固定結果 block 與語義停損）；
> 不像 ship 第 2/3 步有 commit hook 兜底。本表是流程 anchor、非機械驗證器。

## 0. 開場探測（PAUSE 後重新呼叫的防呆）

**解析 `<change-name>`**：若當下對話已知道 change 名（如剛從 `/sle:explore` 定案、或使用者直接說了名稱）就直接用；全新對話視窗、context 為空時，SHALL 用 Glob 列出 `openspec/changes/` 下的子目錄（`openspec list --json` 亦可）取得候選——**零候選**（全新專案或當下無任何進行中 change）→ 視為全新 change，直接進入第 1 步 propose（由 propose 本身向使用者確認名稱）；**恰一候選** → 直接用它；**多候選** → 詢問使用者是哪一個。

主代理 SHALL 用 Glob/ls 檢查 `openspec/changes/<change-name>/proposal.md` 與 `tasks.md`（**不含** `design.md`——它依第 1 步既有規則「只在真的複雜時才寫」，屬可選檔案，不列入判斷條件）是否已存在：

- **兩者皆存在，且 `tasks.md` 未全部勾選 `[x]`**（代表這是接續一個已 PAUSE 的 change，而非全新 change）→ SHALL 跳過第 1 步 propose，直接從第 2 步「自動收斂迴圈」續跑，視為新一輪計數起點（輪數規則見下）。MUST NOT 重新執行 propose 覆寫使用者手動修正的內容。
- **兩者皆存在，但 `tasks.md` 已全部勾選 `[x]`**（代表已完成、只是還沒 `/sle:ship` 歸檔）→ MUST NOT 當成續跑中的 change 自動接續，SHALL 提示使用者「這個 change 看起來已完成，是否要改跑 `/sle:ship` 歸檔」。
- **任一不存在** → 視為全新 change，正常進入第 1 步。

## 1. 寫一頁計劃

進入 `opsx:propose`，產出精簡 artifacts：
- `proposal.md`：why + what + 選定方案（一頁，不灌水）
- `tasks.md`：可逐項勾的任務
- 最小 `specs/<cap>/spec.md` delta（openspec 硬性要 ≥1 delta，保持最小）
- `design.md` **只在真的複雜時才寫**（多決策 / 不可逆 / 跨模組）
- 專案無 `openspec/` → 先 `openspec init`

**關鍵假設先實跑**：proposal 的關鍵假設若涉及外部工具行為（CLI 參數、API 回應、依賴能力存在與否），SHALL 在進入第 2 步迴圈前先以**單次唯讀 / 非破壞性快速驗證呼叫**（如 `--help`、`--version`、dry-run、讀取式 API 試打）驗證，MUST NOT 以文件轉述或審查臂背書替代——審查臂只能讀文件、驗不出工具真實行為。有副作用的呼叫不在 plan 階段跑（留給 ship 實作段）；呼叫要求互動輸入或無回應 → 立即終止；驗不了 → 在 proposal 明文標「假設未驗證」。

**實測數字附出處**：proposal/design 中的實測性數字（時延、吞吐、大小、輪數等）SHALL 以統一格式附產生方式——`（來源: <指令或 log 路徑>）`；沒測過就誠實寫「未測」，MUST NOT 憑印象填數。

> 寫完一頁計劃、進第 2 步前，可手動 `/sle:muse` 換角度檢查方案（純選用、不改本流程）。

## 2. 自動收斂迴圈（drift-hunt + review，三態判定）

```
propose 完成（或第 0 步探測後跳過）
     │
     ▼
┌─ drift-hunt 預掃/驗掃 ──────────────────┐
│  （每輪都重跑，不做差量範圍判斷）        │
│  阻擋？──是──→ 自動修正，不進本輪 review，回下一個完整輪次重跑 drift-hunt 驗證 │
│  （除非命中停損契約：因果惡化 Critical／同根因連續3輪無實質進展／  │
│   方向衝突／prompt-roots 明確 PAUSE／審查席位不可用 → 才停、問 user）    │
└──────────────┬───────────────────────────┘
               │ 否（或已無阻擋）
               ▼
┌─ review 審計劃 ──────────────────────────┐
│  吃 skills/review/SKILL.md 第 3 步已產出的整合結果，    │
│  不自行重解雙臂原始分數，三態判定：        │
│                                          │
│  態 1 衝突（優先判定）──→ 停、問 user     │
│  態 2 PROCEED（唯一出口）──→ 拍板         │
│  態 3 自動修正 ──→ 修正後回到 drift-hunt  │
└──────────────────────────────────────────┘
```

**每輪分兩個時間點檢查，順序固定**：

**時間點 1（drift-hunt 跑完、review 還沒跑）**：跑 `/sle:drift-hunt`（內部呼叫等同 `--arm auto`、單臂 codex 優先序列降級），把當前 change 範圍（`proposal.md`/`design.md`/`tasks.md` + **全部 spec delta 檔案** + 受影響檔清單）帶入——每輪固定含 spec delta，缺席會讓審查臂看不到正式契約、造成假性 PROCEED。落檔 `.rsx/drift-hunts/<change-name>.md`（同 change 重跑加序號 `-2`/`-3`...，**每輪的完整歷史紀錄靠這些編號檔保留**）。主代理依 type 分流驗證後，`proposal.md` 連帶影響段 SHALL **只反映最新一輪的驗證結果**（覆寫，非累加）：真正的修正內容在 `proposal.md`/`design.md`/`tasks.md` 的主文（why/what/tasks 等），連帶影響段只是給雙臂審查看的當下摘要，覆寫它不會抹除任何已完成的修正；歷史細節需要時查對應編號的 `.rsx/drift-hunts/` 檔案。

- **drift-hunt 阻擋處理（在此時間點做，review 還沒跑）**：若本輪 drift-hunt 落檔 Verdict 段「阻擋 N 項」非零，**先自動修正、不進本輪 review**，回到下一個完整輪次重跑 drift-hunt 驗證是否已消除；除非命中下列任一停損條件才交還使用者：(1) 因果惡化——本輪阻擋可因果追溯到上一輪修法引入新 Critical；(2) 同一阻擋根因連續 3 次修正輪仍未解且每輪修法無可指出的實質改善（根因消除或 failure scenario 實質緩解，非單純 severity/措辭調整）；(3) 有效 finding 的必要修法指向 proposal 明確不動項或 user 固定底線 → 方向衝突；(4) drift-hunt 子流程本身回 `status: PAUSE`（prompt/roots 超限、審查席位不可用等）。命中任一 → 立即停止、列出具體發現與已嘗試修法、問使用者，MUST NOT 繼續跑 review（省下這輪雙臂 review 的 token）
- 阻擋數為 0、或已自動修正且未命中上述停損 → 繼續跑 review

**時間點 2（review 跑完，只剩 (a)/(b)/(c) 三態判定）**：跑 `/sle:review`（內部呼叫等同 `--arm auto = both`、雙臂並行），frame = 審計劃（注入 `{{USER_FOCUS}}` = 「挑計劃毛病：未列風險、漏案例、是否最小化、有無過度設計、scope 是否合理」），**REVIEW_INPUT 列檔案絕對路徑（固定含 proposal/design/tasks + 全部 spec delta 檔案 + 受影響檔）+ 改動摘要（≤300 字）+ focus**（走 file-path mode、不貼 proposal/design/spec 全文、reviewer 自讀檔）。吃 skills/review/SKILL.md 第 3 步已產出的整合結果判定：

- (a) 一臂 PROCEED、另一臂**非** PROCEED（CONDITIONAL 或 FAIL 皆算，不論評分差多少）→ 態 1 衝突。這是唯一真正代表「該不該 ship」方向性分歧的情況。**兩臂皆 PROCEED**（不論分差多少，如 10 分 vs 7 分）→ 一律走態 2 直接放行；**兩臂皆非 PROCEED**（如 FAIL=3 vs CONDITIONAL=6）→ 兩臂已達成「還沒好」的共識、不是分歧，一律走態 3 自動修正（依兩臂全部 Critical/Major 修，嚴重的那臂天然涵蓋較寬鬆那臂的疑慮）。**(a) 的單臂情境僅限使用者顯式指定單臂**（`--arm codex`/`--arm gemini`）——此時沒有「另一臂」可比較，唯一產出的 verdict 若為 PROCEED 直接走態 2、非 PROCEED 直接走態 3，MUST NOT 因「另一臂不存在」誤判為 (a) 衝突。**雙臂模式（`--arm auto`/`both`）下沒有「降級到只剩 1 個 verdict 但未觸發 (b)/(c)」這種情況**——雙臂模式真的降到剩 1 個 verdict，必然已經是走 (b) 或 (c)。
- (b) 雙臂降級至僅剩 1 個 Explore 補位自審、`review.md` 依其既有規則明文「攤牌、信心降」→ 態 1 衝突
- (c) 任一已執行的審查通道完全未產出任何有效 verdict 標籤（非 PROCEED/CONDITIONAL/FAIL 三態之一、徹底無輸出）→ 態 1 衝突。**若該通道已由 Explore 成功補位並產出 verdict，不算「完全未產出」**，仍照該 verdict 走三態判定；僅當補位本身也失敗、拿不到任何有效標籤時才觸發 (c)
- 命中 (a)/(b)/(c) 任一 → 立即停止迴圈、列出分歧 + 主代理整合判斷、交給使用者決定，MUST NOT 自動裁決分歧；三者皆未命中 → 進態 2 或態 3（見下）

**態 2（PROCEED，迴圈唯一出口）**：走到時間點 2 判定（代表 drift-hunt 阻擋已為 0 或已自動修正且未命中停損）、且所有已執行並成功產出 verdict 的臂皆 PROCEED、未觸發 (b)/(c) → 迴圈結束，**列出每輪實際呼叫 `council.py` 產生的 log 路徑 + `elapsed_s`/`token_usage`（Explore 降級輪改列 verdict 字數 + 執行時間點）作為「確實執行過工具、非主代理幻想結果」的佐證**，進第 3 步拍板。此佐證要求與 PAUSE 分支相同、不是只在卡住時才需要。

**態 3（自動修正，除態 1、2 外的所有情況）**：含單臂 Critical、兩臂一致 FAIL、兩臂皆 CONDITIONAL（無 Critical 但有 Major 待修）等任何中間態 → 主代理自動修正 `proposal.md`/`design.md`/`tasks.md`、回到 drift-hunt 重跑、重跑 review，**不中途詢問使用者**。**每輪修正 SHALL 在主代理當下對話 context 內累積記錄「這輪改了什麼、為何上輪沒過」**（不需另建持久化檔案——同一次 `/sle:plan` 呼叫全程都在同一個對話 session 內，PAUSE 時直接引用 context 內的累積記錄即可；若使用者在全新對話 session 重新呼叫、需要重建歷史，SHALL 讀取 `.rsx/drift-hunts/<change-name>-N.md` 各編號檔 + `.rsx/run/council/log.jsonl` 對應 `trace_path` 重建每輪細節，不需要額外新機制）。

**輪數計數**：SHALL 只計**本次 `/sle:plan` 這一次指令呼叫（invocation）**內實際跑的迴圈輪數；MUST NOT 讀取 `.rsx/run/council/log.*.jsonl` 歷史紀錄**來推算過去的輪數**、MUST NOT 把同一對話 session 中先前呼叫留下的失敗紀錄計入這一次的輪數。每次重新呼叫 `/sle:plan`（含 PAUSE 後使用者要求繼續，即使在同一個對話 session 內）都是一次新的計數起點，從 1 開始。**此限制只針對「用歷史 log 推算輪數」，不影響下面「讀取本次呼叫產生的 log 以列出執行佐證」。**

**審查迴圈停損契約（取代固定輪數）**：

- 每次 `/sle:plan` 是新的 invocation。開始時從 proposal 的 Impact 正向項重建 accepted scope，排除明確不動項與 `.rsx` 控制面；必要且查證過的外擴直接更新 Impact，下一輪重建完整 REVIEW_INPUT，不因外擴或總輪數停下。
- proposal 的連帶影響段固定保留三個區塊：`最新一輪摘要`（每輪覆寫）、`未解根因追蹤清單`（按 failure scenario／evidence 計數）與 `invocation 失效臂集合`（只記本次已可靠確認的失效臂）。context 壓縮後，先讀回這三區再繼續；不得從對話記憶猜輪次。
- 只有兩種新停損：上一輪修法可因果追溯地引入新 Critical；或同一根因連續 3 個計數輪次沒有根因消除／failure scenario 實質緩解的新證據。計數輪次分兩種：**完整 review 輪次**（所有要求席位皆產出 verdict，含 Explore 合法佔位）與 **drift-hunt 修正輪**（同一阻擋根因連續 3 次修正仍未解，避免只跑 drift-hunt、不進 review 的迴圈繞過停損無限空轉）；同一根因若跨兩種入口轉移，以新種類建新追蹤行從 1 重算、原行保留並互相標注轉移關係，兩行「合計」達 3 個計數輪次無實質改善時同樣判空轉。不同根因的新 finding、已改善後暴露的下一個問題不累計；單純改 severity、evidence 定位或路徑措辭不算進展、也不得歸零計數。
- 失效臂只接受 exit 7，或非成功工作中可分離的 runtime stderr/diagnostic 明文 quota、rate-limit、429；exit 3/4/5/6、401、混合 stdout 與一般 transport failure 不得冒充斷路。已斷路的臂在本 invocation 後續輪次直接跳過並記 evidence，不另發健康 probe、不跨 invocation 持久化。
- drift-hunt/review 必須先回固定六欄 block：`status / failed_arm / evidence / replaces_arm / pause_reason / verdicts`。caller 先驗證欄位順序、唯一性、合法值與要求席位完整性；解析失敗、席位缺失或 `COMPLETED` 沒有可解析 evidence/verdicts 一律 fail-safe `PAUSE`。
- drift-hunt 落檔的阻擋數與 Verdict 段不一致時，以落檔驗證表為準；`PAUSE` 不進 review。審查臂提出環境規則／不存在類 finding 時，主代理先在完整 verification roots 內以 Grep/Glob/Read/ls 實證，再分類 `confirmed`、`unsupported-claim`、`not-yet-created`、`confirmed-absent`、`incomplete-verification` 或 `claim-refuted`。
- 無額外健康探針、無 `council.py`/script/hook/FSM 修改。不維護外擴或總輪數計數，只有上述兩種停損會 PAUSE；正常的新 finding、drift-hunt 已修阻擋、或有實質改善的迭代一律自動繼續。

命中停損時 PAUSE，列出以下內容攤給使用者，MUST NOT 繼續自動修補：
- 卡在哪（本輪 verdict 摘要）
- 已嘗試過的修法（每輪迭代 SHALL 累積記錄做了什麼修改 + 為何沒過，PAUSE 輸出直接引用這份累積記錄）
- 每輪實際呼叫 `council.py` 產生的 log 路徑 + `elapsed_s`/`token_usage` 作為「確實執行過工具、非主代理幻想結果」的佐證；該輪若由 Explore 降級執行，改列 verdict 字數 + 執行時間點

**per-arm log 合併**：由 `review.md` 第 4 步統一處理（只合併每次呼叫新增的行，含提早 exit 無新行的例外），此處不重複規則。

**呼叫 drift-hunt 與 review 時的內部覆寫**：迴圈內部呼叫 `/sle:review`/`/sle:drift-hunt` 時，這兩份文件自身的通用出口語意（「攤給 user」「回工修改、再跑一輪」）由本節定義的停止條件（態 1 衝突 / 審查迴圈停損契約：因果惡化 Critical 或同根因連續 3 輪無實質進展）主導出口決策——`skills/review/SKILL.md`/`skills/drift-hunt/SKILL.md` 各自已加一句「若由 `/sle:plan` 迴圈呼叫則交回 plan 規則決定」澄清句，此處不重複覆寫。傳遞 invocation 失效臂集合給這兩份文件時，SHALL 以本次內部呼叫的 context 覆寫傳入，MUST NOT 偽裝成 user-facing `--arm` 顯式單臂參數（顯式單臂語意保留給使用者真的要強制單臂時用）。

## 3. 拍板若是架構級決策 → 當下記 ADR

使用者拍板的方案若屬**架構級**（多決策 / 不可逆 / 跨模組——同 `design.md` 門檻），

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換，如 Codex 環境）：plugin 根 = 本 SKILL.md 所在目錄的上上層（`<plugin根>/skills/<name>/SKILL.md`）；本機安裝下即 `C:/sle`（分發到他機時以實際安裝根為準）。MUST NOT 把含未替換變數的命令原樣丟進 shell——先組出絕對路徑再執行。

照 `${CLAUDE_PLUGIN_ROOT}/templates/adr.md` 寫 `.rsx/decisions/ADR-NN-<topic>.md`（記選什麼、否決什麼、為什麼）。
ID 接 `.rsx` 既有流水；填必要欄即可、不回填雙向 crossref。一般小改不必。**ADR 的主場在這（決策當下）**，ship 只兜底補漏。

> 職責界定：**plan 開場掃 BACKLOG `48hr-followup` + 連帶影響**；**explore 掃 prior-work / 既有 REF / RAG**（避免重疊）。

## 出口
- 計劃（態 2 PROCEED 後）+ 連帶影響清單攤給使用者，**看一眼拍板**才進 `/sle:ship`。
- commit：`git add -A && git commit -m "sle plan: <change>"`。
