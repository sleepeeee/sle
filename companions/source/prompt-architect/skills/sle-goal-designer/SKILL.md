---
name: sle-goal-designer
description: "Design or materially revise an explicitly intended SLE research Goal for any host. Verify the effective contract, scope and plain-text payload; not for general prompts, progress reports or running research."
---

# SLE 研究 Goal 設計

依 [角色與查驗時點](references/goal-role-boundary.md) 區分 GPT 外部設計、宿主設計與接收端執行。先用 [sle-host-adapter](../sle-host-adapter/SKILL.md) 確認有效版本、任務治理與可用入口。執行契約由同一版本的 `research-goal`、`research-run`、`rigor` 共同決定，不拼接不同版本。

## 核實使命

依 [prompt-architect](../prompt-architect/SKILL.md) 與 [Goal 歷史](references/history-policy.md) 查同研究線前輪、實際交付與訪談，只補查影響決策的新證據及未解衝突。依專案章程核對有效使命、使用者決策、來源與授權，已批准的不重問。優先聚焦 1–3 個承重未知，各寫什麼答案算數與合理終點，不為湊數增減既有義務。

- 固定題鎖定明確命題，達終態即交付，不為湊工時另找題。範圍型鎖定範圍內外、判別問題、答案資格和資源，接收者自選子題。候選方向不列成固定步驟，單批通過不結束全題。到工作時間目標不開新批，必要收尾可超時。混合題分列義務。
- 先導只提供候選假說。未審成果不作正式結論或相依主張的證據。留給接收端選工具、方法與有授權的可逆取捨，探索角色不當審查席，新增能力不擴權。
- 續接要核對原任務、歷史資格、停止原因、已用工時、輪次、在途回程與依賴。Guarded 引用既有查帳與合法收據。Trust 引用工作日誌、定版原件與實際處置，不要求起帳、收據或機械 PASS。未知依賴不算獨立，未結清不稱關閉，換宿主不改模式、預算或歷史資格。

## 交付

直接按有效 `skills/research-goal/SKILL.md` 組四段，不在此維護第二份固定句或完成範本。首行列全部頂層題號、逐題終態、該模式的驗證輸出及終態總表，不放工時或派席條件。背景含原件、核准範圍、工作目標及原文資源句。問題列答案資格、適用界線及限制，不把工具失效或未跑改稱科學不可判定。最後按正本只取與有效模式相符的接收者行及全部共用文字，逐字核對。舊版單一固定句僅供原相容任務，不能用它啟動 Trust。

依有效 `research-run` 反查終態。沒有合格子題、正式資格連續失效、局部可恢復、前批無法合法收尾或超過工作目標時，是否仍能依法交付或續攻？已關閉批引用當時證據，不重跑洗掉失敗。有合格候選且未達其他交付條件時要續攻。

依 [傳輸契約](../claude-command-transport/SKILL.md) 實測全文及固定段長度，核對治理、入口與可貼上的純文字。驗長不等於宿主已接受。事前說明啟動與取代活動 Goal 的風險，設計時不自行啟動、替換或清除。依 Goal 歷史規則保存同一份正文及設計資料，回讀失敗明示，訪談由主持技能寫一次。
