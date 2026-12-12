---
name: sle-host-adapter
description: "Check SLE effective version, capabilities and entrypoint when preparing a formal Goal or investigating host compatibility. Not a runtime policy adapter."
---

# SLE 有效契約查核

只處理相容性；角色與資格由 [角色與查驗時點](../sle-goal-designer/references/goal-role-boundary.md) 定義，輸出由 [claude-command-transport](../claude-command-transport/SKILL.md) 定義。

每次新設計或實質修訂正式 Goal，解析 `sleepeeee/sle` main 的完整 SHA，核對已發布、實際安裝、active run 釘選及目前可用入口；不能查接收機器就標待核，不把遠端候選、manifest 版號或靜態 L1/L2 當實呼。選可證適用的有效 SHA，從同一快照實讀 `skills/research-goal/SKILL.md`、`skills/research-run/SKILL.md`、`skills/rigor/SKILL.md`；同一任務只讀一次，若版本改變則重新校核。必要時查 README、RELEASE、實際宿主契約與上述技能的引用；新舊或正文衝突要定向看實作/驗收證據，不猜、不私造平行政策。

先查原任務治理及交接，舊帳維持 guarded。新任務依有效 `research-goal` 與政策解析 `governance.mode`，勿用宿主名稱、個人預設或自主授權推測有效模式。使用者明示改模式也必須核實安全交接。已知接收端不支援指定模式時，只交標明限制的草稿，不擅自改模式或追認歷史成果。

只在設計決策受影響時擴讀：
- 探索/原生 Agent/模式：`skills/explore/SKILL.md`、`skills/explore/references/delegation.md`、`skills/about/references/autonomy.md`、`skills/exp/SKILL.md`。能力存在不證宿主已安裝或實際可調用；不把角色當正式席。autopilot 依現行顯式入口，不自動啟用。
- 中斷、批次關閉、依賴與新路線：依 `research-run` 指路核對原件、依賴、當前授權與在途狀態。僅 Guarded 需要機械驗證時讀 `skills/research-run/references/direct-seat-v2.md`、`ledger-ops.md` 及對應入口。來源缺失或舊 run 不假造 CAS/收據、不強制遷移。
- 機制/因果假說資格：`skills/research-run/references/hypothesis-lifecycle-ops.md` 與其隨版契約；實際本機支援與手簽待接收端依法查。
- 輸出、呈現與停止有變：當前 `research-goal`/`research-run` 及其引用；若需資料呈現讀 `skills/about/references/presentation.md`。不維護 Council、等待器、補位、Recovery 命令、帳本 schema 或 hook 的另一套流程。

有效入口支持 native 就按正本交付；入口確實不支持/契約未知才走合法非 native 或條件 brief，不能把接收端實際接受尚未核實等同入口不支援。僅更換接收宿主，科學使命、範圍、答案資格與授權不變；已知能力差異實質影響可行性才明說。跨宿主保持原 Goal/run、證據、計時及審查歷史。設計不修改或啟動 SLE。
