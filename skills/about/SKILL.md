---
name: about
description: SLE 的設計理念、品質把關方式、資產誕生時機的說明書，本身不做事。需要知道 sle 為什麼這樣設計、review 與 drift-hunt 怎麼分工、知識產出落在哪個階段、跟 srsx 怎麼相容時查閱；**外部審查臂（codex／gemini／claude）跑起來看不到進度、掛住、逾時、exit 非 0 時，失敗分診表也在這裡**（`references/council-triage.md` 第一節）。
---

# sle / about：設計理念說明書

先釐清使命、授權與既有工作，再按缺口選技能。延續任務先查原紀錄；治理與切換見 [政策](references/policy.md#治理與接續)。

派席看 [Council 派發卡](references/council.md)。無回應、逾時或非零退出，直接查 [失敗分診表](references/council-triage.md)。

## 中心思想

1. **共用工作方法。** Explore 查證與定方向，Plan 定方案及驗收，Ship 實作、獨立驗證與交付。Guarded 以機械檢核輔助驗證，Trust 用工作紀錄和原件交叉核對。兩者都保留授權、審查、反證及歷史資格。
2. **Review 判斷放行。** Plan 審計畫，Ship 審成果。Drift Hunt 唯讀追查連帶影響，主代理核實後寫入 `.rsx/drift-hunts/<id>.md`，不單獨阻擋。Muse 提出假設，不放行。
3. **禁止自審。** 按 `dispatch-plan` 派席與補位，保持席數、獨立上下文及盲審；如實標示同源。科研另依[研究派席順序](../research-run/references/research-seats.md)。
4. **依工作驗收。** 工程歸檔前跑 `openspec validate <change> --strict`，工具缺失則人工對齊並揭露。昂貴計算先看 [exp 的可偵測性與簽核](../exp/SKILL.md)。研究依 research-run 核對三關、終驗、失效及交付；探索不當正式放行，缺證據列未完成。
5. **打不通就留空值，不冒充過關。** 檢查、探測、審查遇到工具不可用、逾時或無法判定時，SHALL 記為未知／未查證，MUST NOT 用預設值或樂觀假設冒充已過關。
6. **知識當下寫、依確定程度標記。** 達門檻就在發現的當下寫卡，不等收尾；Finding 先寫 `tentative`，由 ship 判定。各資產的 schema 與寫法在 explore／plan／ship／lit 各自檔內。
7. **Explore 依缺口迭代。** 只問改變決策的問題。代決範圍與 AI-PROXY 看 [autonomy](references/autonomy.md)，對外說明見 [presentation](references/presentation.md)。探測只產生候選假說。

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
