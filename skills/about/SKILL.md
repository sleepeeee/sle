---
name: about
description: SLE 的設計理念、品質把關方式、資產誕生時機的說明書，本身不做事。需要知道 sle 為什麼這樣設計、review 與 drift-hunt 怎麼分工、知識產出落在哪個階段、跟 srsx 怎麼相容時查閱；**外部審查臂（codex／gemini／claude）跑起來看不到進度、掛住、逾時、exit 非 0 時，失敗分診表也在這裡**（`references/council-triage.md` 第一節）。
---

# sle / about：設計理念說明書

SLE 要解決的事：讓 AI 寫東西之前先想清楚、寫完有人從不同角度挑毛病、產出的知識留得下來。這份只講「為什麼這樣設計」，不做任何事。

**正在跑 review／drift-hunt／muse 而臂沒有回應、逾時或 exit 非 0 → 直接看 [references/council-triage.md](references/council-triage.md) 第一節，不用讀完本檔。** 審查臂怎麼叫看 [references/council.md](references/council.md)，壞了怎麼辦看 council-triage.md。

## 中心思想

1. **保留靈魂、砍掉儀式。** 留：釐清需求、找現成方案、異質模型對抗審查、漂移掃描、可追溯（產出兼容 `.rsx`）。砍：分流、checkbox 階段、機械 gate、ledger、回填（例外見第 4 點：研究 goal 的審查帳只讀既有 council log）。時間分配的理想是 80% 想清楚／探索邊界／建計劃，20% 做。
2. **review 擋、drift-hunt 不擋。** `/sle:review` 讓異質模型各持反方挑毛病（plan 審計劃、ship 審實作、也可獨立叫），是唯一阻擋點；`/sle:drift-hunt` 只讀、列出連帶影響，主代理核實後落檔 `.rsx/drift-hunts/<id>.md`，給資訊不擋路。
3. **審查席位不能是自己。** 同一個模型審自己剛寫的東西，會原封不動複製自己的盲點。臂依主駕駛路由（網頁席位是否派、怎麼派由政策決定，見 [policy.md](references/policy.md)；席位流程見 council.md「第三席」）：Claude Code 開車召 codex ‖ gemini，Codex 開車召 claude ‖ gemini。臂的數量照使用者配置（`dispatch-plan`），外部臂失敗時照 `fallback_ladder` 補回同樣席數，降級階梯見 [council.md](references/council.md)。研究 v2 另依 [研究派席順序](../research-run/references/direct-seat-v2.md)。研究 goal 每關的席數是帳本鎖定的 N（舊帳本 2）；v1 帳只印各席實際模型名、v2 另印家族統計，主代理不得把型號或家族相同的席位講成異質來源。
4. **只有一道機械關卡。** `openspec validate --strict`（archive 前；openspec 不在則人工對齊，不死鎖）。另有一個提示層：昂貴計算的起跑單與先導（簽核與否的規則見 [exp](../exp/SKILL.md)「可偵測性」）。其餘靠技能契約與既有 log／trace 回溯，不新增 workflow runner 或狀態機；研究 goal 的 `scripts/check_goal_ledger.py` 讀既有 council log、登記檔與交付卡片的假說回報，印一份人能逐行讀的清單／PASS 或 FAIL；它不是宿主層的硬擋（不跑它就只是沒有這層證據），但 ship 以 `LEDGER PASS` 作為放行條件之一（首行同時含固定句「探索層：本結果不構成正式放行」時**不算放行**，那只是探索層，見 `skills/research-run/references/hypothesis-lifecycle-ops.md`）；研究 goal 最後一回合要貼原始輸出（範圍型題每批一本帳，前面各批貼當時存下的那一份），FAIL 能補就補、補不了列缺口並讓流程報未完成，不擋 goal 結束。
5. **打不通就留空值，不冒充過關。** 檢查、探測、審查遇到工具不可用、逾時或無法判定時，SHALL 記為未知／未查證，MUST NOT 用預設值或樂觀假設冒充已過關。
6. **知識當下寫、依確定程度標記。** 達門檻就在發現的當下寫卡，不等收尾；Finding 先寫 `tentative`，由 ship 判定。各資產的 schema 與寫法在 explore／plan／ship／lit 各自檔內。
7. **explore 是依缺口走的循環，不是固定六步。** 查得到的自己查、只問會改變決策的題；AI 能代決多少由使用者授權的模式決定，代決一律留 AI-PROXY 一行，唯一正本 [references/autonomy.md](references/autonomy.md)；對使用者呈現的方式（表、樹、圖、標示觀察／推論／候選）見 [references/presentation.md](references/presentation.md)。探索中的 probe 結果只是候選假說來源，不是確認證據。

## 產出時機地圖

| 資產 | 誕生於 | 機制 |
|---|---|---|
| REF | explore／plan／ship 任一階段 | 達門檻當下寫、`source:` 標確定程度（official-docs／experiment／inferred），ship 判定 |
| ADR | `/sle:plan` 架構級拍板當下（ship 兜底） | 判斷觸發 |
| Finding | explore／plan／ship 任一階段 | 有門檻；當下寫 `status: tentative`，ship 第 6 步判定 confirmed／disproved |
| LIT 卡 + RUN log | `/sle:lit` | 批量入庫是該技能本職，非 offer 制 |
| EXP 卡 | `/sle:exp` | 開實驗就開卡，過程層永不刪 |
| 圖與產生它的腳本 | `/sle:fig` | 有東西要畫才產 |

研究情境的交接與執行見 [`/sle:research-goal`](../research-goal/SKILL.md)、[`/sle:research-run`](../research-run/SKILL.md)；思考素養見 [`/sle:rigor`](../rigor/SKILL.md)；外部文章〈Claude-shaped science〉與 SLE 的對照（支持與挑戰）見 [references/claude-shaped-science.md](references/claude-shaped-science.md)。其餘工具型技能（muse、lit、exp、fig、debug）各自的說明看它們自己的 SKILL.md。

## sle ↔ srsx 交換契約

架構、功能、產出的「種類與相容性」一樣（非逐字相同）；過程可重設計。`/sle:init` 產出 `.rsx/` 最小骨架，刻意不產 srsx 內部機械，並用 `sle.lock` 而非 `rsx.lock`，這樣裝了 srsx 後 `rsx init` 會乾淨認養。`.rsx/` 是 SLE 資料目錄，不是可切換的工作流程。完整契約、notes 結構、handoff 流程、`.rsx/` 根目錄白名單與追溯落點見 [references/rsx-exchange.md](references/rsx-exchange.md)。

## 全域規範

繁體中文溝通／文件／註解；程式識別符英文。UTF-8 無 BOM。
