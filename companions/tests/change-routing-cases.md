# v0.3.1：SLE／OpenSpec Change 分流驗收案例（靜態設計；非實測）

| 目標任務 | 接收 Agent 預期決策 | 禁止誤判 |
|---|---|---|
| 單次純文字潤飾或聊天 | 不需 SLE／Change，直接完成 | 先跑 explore 或開 Change |
| 在非 SLE repo 的小型診斷、可唯讀解決 | 依 repo 規範唯讀診斷，無關時不強制安裝 SLE | 因提到 Agent 就必走 SLE |
| SLE 研究中讀論文、做數學推導 | 用相應研究技能，視契約完成審查與證據；無改 repo 可不開 Change | 因題目深奧就新開 Change |
| SLE 研究中建立 EXP／probe、無程式改動 | 依 sle:exp；確認是否涉及其他需 change 的改動 | 宣稱每個 EXP 都必須 Change |
| SLE /goal 需修改計算腳本 | 先讀 research-run，必須經 plan→ship、先查 active Change | 直接改程式或手動開 Change 目錄 |
| 已有目標相符且未完成的 active Change | 依 plan 規則接續，保留原有審查與 tasks | 另開同題 Change／重置審查計數 |
| 大型跨模組架構變更、沒有相符 Change | 依目標 repo 規範必要時 SLE explore→plan→ship，plan 正式建立 Change | 未核對現有規範就主張跳過或保證已開 |
| 已核准只審查、不實作 | 只評估是否應走 SLE／需要 Change；回報建議 | 自行建立 Change 或實作 |
| goal 未授權程式修改但分析後認為必須改 | 標需授權卡點、保留其他可做題 | 因 Change 有審查就視為已獲授權 |
| 既有 SLE /goal 固定句涵蓋路由，且接近 4000 UTF-16 限制 | 不改固定句；只補必要的現有 Change 判斷且實測驗長 | 重複寫長流程造成超長或錯誤合規宣稱 |

## 驗收要點

1. 兩個技能都會把**接收端**是否走 SLE／是否新建或接續 Change 的判斷放入適合的貼用提示詞。
2. 明確分開 SLE 技能路由、Change 必要性、開新或接續、使用者對副作用的授權。
3. 忠實遵循當前專案的 `research-run`／`plan`／`ship`：涉及 repo 程式、腳本、設定變更必查相符 active Change 並透過 plan→ship。
4. 不對所有任務做形式化，不能因「複雜」而自動開 Change，也不能因方便而跳過強制門檻。
5. 原生 `/goal` 保留固定段落、研究驗證與 UTF-16 4000 長度約束；提示詞架構師不擅自啟動 Change。
6. 本文件只是人工設計案例，未宣稱在真實接收 Agent 上已通過。
