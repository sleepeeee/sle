# 科研假說生命週期細則（research-run 專用）

`SKILL.md` 的「科研假說生命週期」段是觸發器，本檔是細則。未讀本檔不得代為宣稱已遵循下列規則；對話壓縮後 `SKILL.md` 只自動補回前段，本檔 MUST 在形成正式交接或宣告重要假說結論前重新讀取。

## 契約資格核對

先以接收端隨版 `scripts/check_goal_ledger.py contract-check` 核對本技能隨版 `references/scientific-hypothesis-lifecycle-v1.md` 的契約 ID／版本及核准 digest；接收端先解析已載入的 SLE 插件根與該契約檔絕對路徑，再執行 `python -B "<插件根>/scripts/check_goal_ledger.py" contract-check --contract "<契約絕對路徑>" --contract-id scientific-hypothesis-lifecycle/v1 --version 1.0.0`（尖括號為呼叫前須解析的路徑提示，不原樣執行）。此唯讀入口不需研究帳本。它查兩維：**內容維**比對核准 digest，**來源維**比對腳本內建的固定 commit／path／origin，並要求該 commit 的 blob 與本機 bytes 相同。來源維的三個值由腳本內建的 `_FIXED_SOURCE_*` 決定，呼叫端要帶 `--source-repo`、`--source-commit`、`--source-path` 才會被查；不帶就是 `LOCAL_MATCH`（來源維 unknown），帶了但不等 pin 就是 `SOURCE_UNSUPPORTED`。`exit 0` 只代表 content∧source 兩維 ok，**不代表正式交接資格**：接收端支援與最新有效授權在本專案沒有任何產生者（無紀錄格式、無效期、無撤回核對），查不到就標 unknown 缺件。來源維也只到「本機所見的上游追蹤參考可達該 commit」，本機 `git update-ref` 就能捏造，所以不證明獨立驗證了遠端，也不證明機械強制。兩維任一不合格或 unknown → 停止依賴此契約的正式交接，保留合法舊路由。一般工程與無新增語義的單純重現不因此擋住。

`hypothesis-check`（EXP 卡的假說引用旁證）的 exit 語義**以本段為正本**，`skills/exp/SKILL.md` 與 `templates/exp.md` 是摘抄，不一致時以本段為準：0＝卡上宣稱的每筆旁證全部合格；1＝有宣稱與實況不符（狀態漂移、快照不同源、欄位重複、把現行 `disproved`／`refuted` 的紀錄當前依賴）；2＝缺件、讀不到或格式不合格，是 **unknown——既不是合格也不是不合格**，不得讀成放行、也不得寫成不合格。

本入口的正式呼叫者是 `check_goal_ledger.py check` 的**第四關**：它逐張卡重跑一次，並比對存下的 `experiments/EXP-*/hypothesis-check.txt`。所以「跑過 hypothesis-check」要成為證據，只有一個辦法——把 stdout **原樣**寫進那張卡目錄的 `hypothesis-check.txt`。卡內寫一行「機械旁證：見某檔」不是證據；檔不存在，第四關報「回報缺件」，它無法區分「從未執行」與「驗證器不在」，兩者都不放行。沒列入本次交付的卡若上游已被反證，第四關列「待驗」不阻擋該 goal，但那張卡不會被驗，終驗席仍要看見它。

## 訓練互動與 Claude 長時程執行

研究者與 GPT 的訓練互動不改 Claude 長時程執行：在原使命及授權內照既有規則設計、判斷、更新、Council 審查與完整交付，不等研究者答覆、不延遲既有六欄和範圍型交付。回程附可追溯假說版本、原始證據與分析結果，供 GPT 後續按研究者選擇互動。是否已看過 AI 結論不構成 SLE 通用閘門。

## 假說身分與證據演進

重要假說沿既有 Finding／EXP 記可核實 ID、版本、條件、關係、預測、正反原始證據、狀態、改變理由與未解問題，保留舊版；小想法沿用輕量紀錄。EXP 卡側的欄位定義與留空條件見 `templates/exp.md` 的 `hypothesis_refs`／`prereg_matrix_ref`。依 `sle:rigor` 定性更新及判斷共存，僅在合理模型和先驗／似然時量化；未知不是反證。重要科學假說的確認性驗證或重要機制／因果驗證依 `sle:exp` 在看結果前固定判別對照及控制；已看過結果不可冒充事前。選實驗比較可改變的決策、資訊價值、成本、風險及可行性，在核准硬上限內按證據動態分配並保留獨立確認，不放寬凍結、停止或既有續攻規則。

## 主張分級與科學查核

依實際主張分 L1 探索、L2 確認、L3 重要機制／因果／論文：L2 須事前判準與控制，L3 再經獨立反證及既有 `/sle:review` 的 Scientific Audit；探索不得回填升格或規避更嚴的既有三關。USER_FOCUS 除原有項目外核查第一原理、原始資料、負控制、凍結、重現及物理外推，區分靜態推論、他人日誌與授權內親自重現；必要證據或席位缺失不得放行確認性主張，既有政策允許的 exploratory 收尾仍依原關卡處理，不冒稱已通過確認。

## 證據追溯與失效傳播

重要主張與批次在既有紀錄保留 Run／EXP、程式版本、參數／seed、原始資料身份與校驗、方法、產物、範圍及支持反對證據；重要決策記 checkpoint 及依賴。上游失效就逐一標受影響分支待驗或失效，核實並保留獨立分支與歷史。科學與程序知識邏輯分離、互相引用；不創平行庫（限定：`hypothesis-check` 目前只在 `.rsx/findings`／`.rsx/claims`／`.rsx/knowledge` 三個目錄找紀錄，假說放在別處它會回 unknown——那不是叫你把同一份假說再抄進這三個目錄湊過關；要支援專案自有紀錄層，得先給 validator 加覆寫目錄的入口，目前刻意沒有）。回程列實際研究版本、假說變動與證據、依賴狀態、審查覆蓋／缺件、剩餘判別問題、資源及研究／流程狀態。

## 客觀資格與 unknown

客觀資格依既有可信權威與機械入口核對；缺來源、有效性、時序或驗證能力標 unknown，停止依賴缺件的行動，不擋不依賴它的合法工作。歷史批准 hash 不證明未撤權；共享硬上限按原授權使用既有原子控制器，不以快照假稱預留。ledger PASS 不代表科學正確，也不能獨自證明每題事前凍結或目錄新增檔未變。
