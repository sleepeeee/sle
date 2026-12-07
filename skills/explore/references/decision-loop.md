# 探索與決策契約

## 模式與授權

- interactive（預設）：每輪向人提問，最後確認共享理解；確認方向不等於授權執行。
- assisted：明確委派的可逆決策採推薦；使命、不可逆操作、重大風險及未委派取捨仍問人。
- autonomous：只有明確授權或已核准 research-goal 接收模式才啟用。AI 以證據與異議自行解決決策樹，逐項標 AI-proxy；無法核實的事實記 unknown，不能投票變成事實。涉及擴權、費用、資料外送、跨線修改、變更既有 gate 時停止該路線。不得把無回覆解讀成許可。
- 保留上位政策、專案規則、凍結與留出資料邊界。模式切換記在既有對話或 work log，無新台帳。

## 決策樹

問題標 fact / preference / authorization / empirical。維持依賴、既有決定、證據、可逆性及下一步。事實由工具或專業角色查；經驗問題用最小可行試驗；偏好按模式處理；授權由人決定。每輪根據答案重算前沿，已解不再問，衝突才重開相關分支。比較至少兩個實質方向，無其他方向須說明原因。退出時列剩餘風險；模式不會把未知變已知。

## 知識檢索

本地 RAG→grep→外部查證：mcall doctor 健康時用 mcall vec query --source-type rsx_ref "<語義查詢>" --top-k 8；有 .rsx/literature/ 另查 literature 至少兩種措辭；grep .rsx/knowledge/、實驗目錄（.rsx/sle.lock 的 experiments_dir，未設用 experiments/）標題與 primary_metric 補漏。缺 mcall 才降級關鍵字匹配，據實標明；研究 Goal 另遵循 execution-and-delivery 的 RAG／圖譜票根，不以此替代。外部 prior art 實際搜尋；窄題主代理可自行查。輸出引用回原件、列不可用工具及覆蓋缺口。可重用既有查證僅當範圍、版本、時效、健康可核實未變。

## 探索與驗證界線

探索容許改方法、看圖、推導、試算及失敗；在授權內使用既有 exp 的 probe 與 exploratory 模式。無正式 claim、無依賴性結論、無留出揭盲；探索證據保留探索資格。計算仍受現行成本與資源政策、資料治理限制。production/shared code 的持久變更仍走 plan/ship，不用 scratch 繞過。需要確認性或可被依賴主張時走 research-run 三關、獨立資料／新判準與現行假說契約；已看過的資料永不追認為事前。探索結果可作動機而非確認證據。
