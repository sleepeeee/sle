---
name: research-goal
description: 將研究交接、上一輪結果或下一階段意圖整理成可驗證的長期 goal；先盤點與三方案拍板，再依既有 SLE plan/ship 推進，每個研究 stage 持續查 RAG／圖譜並保留雙臂審查、決策影響與證據邊界。
---

# sle / research-goal — 科研目標入口

這是跨研究主題的協調層，不是新的 runner、狀態機、goal API 或 autopilot，也不取代 `/sle:explore`、`/sle:plan`、`/sle:ship`。它把研究問題、證據、實驗與收尾接成一份可追溯契約；執行仍交給既有 SLE 工具。

## 先判斷模式與權限

1. 把輸入當成研究交接、上一輪結果、下一階段意圖或明確的 prompt 請求。先確認目前的目標專案、宿主能力與使用者允許的範圍。
2. 使用者說「只讀」、「只要 prompt」、「paste-only」或只是在討論時，只查證、整理與審查；不得建立原生 goal、開 change、跑 plan/ship、實驗、訓練、設備操作或其他外部副作用。prompt-only 仍須在討論後經兩席研究審查，再交付可貼入的 Markdown。
3. 只有使用者明確核准研究方向、執行範圍與預核分支後，才可進入 plan/ship。goal 不會替使用者擴大時間、費用、權限、資料或外部操作授權。

## 工作流程

### 1. 完整盤點

初始研究 stage 載入並遵循既有 [explore](../explore/SKILL.md) 的六動作；以下盤點、why-now（現在的阻斷與相對既有工作的新增資訊）、雙臂與拍板是其研究情境補充，不是在做完後再重跑另一輪 explore。

每個新 goal 先做一次可追溯 coverage，並在目標專案既有 work log 或允許的 runtime 證據留下查詢、時間、來源、健康狀態與缺口：

- 讀目標專案的狀態、工作規則與既有 MISSION；依其 RAG contract 查 RAG，先確認 validation、source drift、lock 與 operation health。
- 查 graph 的關係（既有卡片、決策、實驗、change 互相影響什麼），再查相符的 active/archive change 與 `experiments/` 卡。
- 依題目展開影響決策的原始論文、數字、公式、表格與圖；外部查詢優先使用可追溯的一手來源，記 identifier、版本或 URL。

不以 grep 冒充 RAG，不以零命中或雙臂共識證明「不存在／已證明」，不 dump 全庫，也不跨未授權 root 搜尋。RAG fail-closed、外部來源故障或原文受限時，記錄 blocked coverage 與允許的替代來源；證據不足只能形成未定稿或資料蒐集方案，不繞 gate、不自動安裝修復。

盤點後用白話分成四類：已由原始證據驗證、代理自述、候選解釋、尚缺件。卡片標題、摘要、trace 路徑與模型共識都不能取代原始證據。

每個具體事實（樣品種類/ID、觀察期間、材料、儀器、校準結果、路徑、數字）都需能指回使用者輸入或實讀證據。模板有欄位不代表能用「合理猜測」補成已知：沒提供就填「未提供／待核對」，不得自造名稱、路徑、時間或精度並標verified/passed。分析方法、閾值與資源值可以提出有理由的設計選擇，但必須標「提議／待核准」，不能混進既有事實。不適用欄位寫理由，不編假數值填滿；未知不是N/A，必要資料未知仍是未完成的gate。

### 2. 白話選項與使用者拍板

候選盤點完成後、整理方案前，主協調者必須實際呼叫既有 `/sle:muse` 的兩個非主駕駛席位，再以既有 `/sle:review` 審查初始盤點與待選方向；這是初始研究 stage 的雙臂輸入，須記錄實際席位、替代者與讀過的證據。muse 只提供角度，review 才提供席位 verdict。

S0即使還沒有change，也要先把盤點/候選保存為目標專案允許的runtime實體檔，將其絕對路徑、原始證據路徑及`SCAN_ROOTS`交review，不拿空diff或不存在的design當標的。只允許診斷暫存，不藉此提早建立研究卡/change；若使用者禁止任何落盤且無合法file-path載體，明示正式review無法完成，只能交未審草稿，不能偷偷寫檔或冒稱通過。

把盤點結果翻成三個實質不同、可執行的方案，通常涵蓋「重用既有方法／資料」、「最小新增驗證」與「結合或轉向」。每案說清楚使用者會看到的差別、好處、代價／風險、所需範圍與可能分支；列出推薦案及推薦理由，也列出未採納的 muse 建議與原因。每次需要使用者決策都一次問一題，依宿主提問工具呈現三個真實可行方案與一個推薦；現實中少於三個時如實列出，不為湊數捏造選項。

在使用者明確核准以下三件事前停止，不呼叫 plan/ship，也不開始正式實驗：

- 研究方向與要回答的判別問題；
- 執行範圍（資料、程式、設備、成本、時間與可接受副作用）；
- 預核分支、觸發證據、後續行動與各自上限。

只有上一輪「完成」宣稱時，也照同一流程查證後等待選擇；標題或代理報告不是完成證據。若新資訊只支持探索，不把它升格成確認性結論。

### 3. 形成長 goal 契約

使用者拍板後，讀唯一的 [goal contract reference](references/goal-contract.md)，逐欄形成通常涵蓋完整研究生命週期的 goal。不得用想像的數值、樣本、CLI、作者機器預設或宿主語法填空；生成給當前專案的 goal 必須先解析並填入實際可解析的絕對路徑。缺資料就標為未決並放進核准的資料蒐集分支。契約至少包含主問題、分層假設、觀測映射、對照與變因、樣本與不確定度、分析準則、研究 stages、雙臂時點、預核分支、資源／權限、停止／恢復與知識捕捉。

先檢查原生 goal 能力與現況：

先查看本回合實際暴露的工具/宿主能力說明與schema，按語意辨識建立、查詢與更新能力，不用固定`goal_*`前綴猜名稱。未暴露且無已驗證入口就標unavailable，不發明`codex goal`/`agy goal`等shell探針，也不因文字出現`/goal`就聲稱有API。

- 沒有原生 goal 工具時，明說「Markdown 執行契約模式」，把核准正文保留在允許的對話或 runtime；不得宣稱已建立原生目標。若使用者要求一定要原生模式，`PAUSE`。
- 有原生 goal 工具且沒有衝突、使用者已核准執行時，實際依當前宿主工具建立或接續 goal，並讀回結果確認；只寫 Markdown 不算 native goal 已設定。不明示 token budget 時不自訂；沒有工具時不捏造 CLI。
- 有不同的 active goal 時保留原目標，明示衝突並請使用者決定；不得覆寫、另開 task/session 逃避或隱式啟動 autopilot。
- 有相符的 goal/change 時只續接未完成範圍；沒有相符 change 時，核准前只保留草案，核准後才交 `/sle:plan` 用官方 CLI scaffold 建立 change，把核准正文存入 `design.md`、把執行步驟對齊 `tasks.md`。不得手刻 change 目錄、另建 goal ledger 或在未審前啟動依賴工作。

### 4. 以研究 stage 推進

goal 事先列出有實質輸入與輸出的 stages；每段依序做：

1. 依下方觸發規則查RAG內容與圖譜關係，形成綁定本輪輸入/結果版本的當前檢索包。
2. 主協調者透過既有 `/sle:muse` 讓兩個非主駕駛視角挑戰方法與假設，提供該檢索包與原始證據；muse 是線索，不是 verdict。
3. 執行該 stage 的核准工作，並保留輸入、產物版本與 scope；新假設/結果/分支再觸發查證，不能只沿用本段開頭資料。
4. 形成結論前補齊當前查證，將delta與票根送 `/sle:review`；所有要求席位與科研證據 focus 齊備且放行後，才把產物交給依賴 stage。

**持續查證觸發**：每研究stage開始/中斷恢復；提出或實質修訂假設、模型、參數或量測方法；用於決策的新觀測/分析結果到達；實際切換預核分支前；形成/升格結論、實質寫卡及交接前，都必須重查RAG＋圖譜。純拼字排版不觸發本要求，也不放寬其他review規則。中途按本輪問題做定向查詢，不是反覆dump全庫。

RAG查內容、公式/參數適用性、既有方法、反例與已否決路徑；圖譜查支持/矛盾/限制/取代的證據鏈及受影響下游卡片/stage。命中後回原始來源核對，不能把關係邊當因果證明。每包先存允許且不入索引的runtime，摘要併現有design/tasks/log/status，不另建ledger。

每次觸發的票根必記：trigger及stage/claim/decision/branch/action；本輪輸入/觀測/分析產物的原檔指標與版本/hash；兩路實際查詢字串、入口/profile/scope、時間、健康及可得來源/索引/圖譜版本；命中ID/原始證據路徑、新增/矛盾/失效內容；這些證據如何改變本輪決策（無改變也須理由）。版本不可得明記未知，不補造hash或只寫「已查」。雙臂讀delta摘要、票根與原檔，而非整庫傾倒。

擬查問題與已執行票根分開：未實際呼叫就寫「待執行」，health/時間/版本/命中未取得就寫未知；案例中的預期命中也不可填成實測。未讀限制內容、未判斷適用性及未過必要審查前，決策只能是「待評估／暫停」或明示條件分支，不預填採納；來源被取代先核對影響範圍，不自動宣稱舊來源全部錯誤。

只有同一當前檢索包已涵蓋相鄰觸發的全部claim/decision/branch/action，且本輪輸入/觀測/分析、來源/索引/圖譜版本、scope與健康有未變證據，才可共用；每個trigger仍有影響欄。不同問題、結果v2取代v1、未知版本或僅時間很近，都不能復用開場/舊票根，須補查。

發現來源撤回/取代/新限制或來源、索引、圖譜版本變化時，核對受影響主張、分支、已知下游stage及review票根，標失效範圍並針對相關scope補審，不重置五輪。依賴鏈不完整就明記範圍未知，不捏造完整圖。

兩路健康分報：blocked/not-configured/unknown不能冒稱查詢成功，grep/直接讀檔不能冒充RAG或graph。缺必要證據時暫停依賴它的決策/主張，只能保留候選、走已核准補件分支或做不依賴缺件的已核准工作。不得擅裝引擎、改圖或繞fail-closed；正常index/validate/fragment只依專案契約及授權做，寫新卡後於下次依賴檢索前處理必要更新，不為審計票根自我重索引循環。自己/同輪代理剛寫的候選卡及其衍生邊只作線索，需標provenance、回獨立原始證據，不算獨立背書，不假設後端有未驗證filter參數。

文獻、圖譜與 RAG 操作先採目標專案指定的 skill 與 contract；若專案有 `lit-sweep` override 就遵守它，不直接改用 `/sle:lit`，沒有 override 才用既有 SLE 研究入口。重用既有 [muse](../muse/SKILL.md)、[review](../review/SKILL.md)、[exp](../exp/SKILL.md)、[plan](../plan/SKILL.md)、[ship](../ship/SKILL.md) 路由，不新造下載／OCR 管線或複製 dispatcher。只有主協調者派臂；外部臂或補位者只能讀指定 scope，不得遞迴呼叫 `research-goal`、muse、review 或 council。相同問題、相同產物版本、相同 scope 且實際讀過相同科研證據的票根可復用；版本或 scope 改變要做 delta review，舊票根失效但已花輪次不歸零。

同版只審程式 diff 的票根不能當科研 stage 放行。科研 review 的 `USER_FOCUS` 必須包含量綱／邊界／對稱與可識別性、原始資料到觀測量映射、統計與校準不確定度、探索性／確認性資格、可主張與不可主張，並要求 reviewer 實讀對應原始證據；完整內容見 reference。stage 有 blocking finding、席位缺席或未審科研主張時，留在本 stage 修正或 `PAUSE`，不得以 muse、單元測試、語法 validate 或全綠流程補過。

研究stage放行須每個要求席位都`PROCEED`且沒有未處置的blocking finding；一席`CONDITIONAL`/`FAIL`/缺席即不放行，不投票平均、不以總分抵銷。修正後依受影響scope複審；plan既有Minor分流只可交可驗收的修正工作，不能把尚未通過的科研gate當成已過。

### 5. 守住輪次與故障邊界

每個研究 stage 只有一個累計 review 預算，最多五個完整輪次（含首次），不做五乘五；`r` 跨同一 stage 的所有版本累計，不因版本或合法 delta 重設。plan 與 ship 若在同一問題、版本、scope 覆蓋同一研究 stage，可引用同一輪；不能各自重新取得五輪。每次進入或重入 plan／stage review 前：

```text
r = 該 stage 已完成的完整 review 輪次
remaining = 5 - r
```

把 `stage / current version / current scope / r / remaining` 寫入 caller context，其中 `r` 是該 stage 跨所有版本的累計；每輪完成後更新 status/log 再判斷。`r >= 5` 仍阻斷就立即 `PAUSE`；`r = 4` 的本次 caller 只准一輪。中斷、換 invocation、票根失效、版本 delta 或 resume 都不得把 r 重設為零。這是 skill 層的守紀律，不聲稱新增機械計數器，也不改寫既有 plan 的核心流程。

普通臂故障照現有 SLE review/muse 的宿主路由與有限降級階梯處理：既有 CLI 階梯用盡後，同席最多一輪合法補位；回報原臂、實際替代者、模型／工具差異與獨立性，不能把補位冒稱原 CLI 成功。補位仍不足就保留未審草稿，不進依賴 gate。若遇到 owned process 未安全收回、exit 8、`orphan_reap_failed` 或既有規則禁止的 fallback，保留 root PID、trace 與 cleanup 證據，立即 `PAUSE`，同次不得補位。工具／環境失敗不是物理反證，禁止無限修環境。

### 6. 科學證據、分支與結果

把基本原理、近似、文獻參數、校準與待驗假設分層；先核對量綱、守恆／對稱、幾何／邊界與可識別性，再依 `/sle:exp` 設計。確認性工作在跑前鎖定判準、資料／程式版本與已見資料；結果已先看過、或是事後分析的，一律標為 exploratory／post-hoc，不用 hash、重跑或改名製造假 prereg。不得把 seed 當獨立樣品、代數回擬當物理驗證、無誤差模型的統計量當排除上限，或跨樣品數字當同樣品因果；模型 review 不代替原始資料。

`p >= alpha`或信賴區間包含零只能支持「在此方法/樣本下未檢出差異」，不能證明相同或等效。等效/非劣性或排除上限需事先合理界定效應界限、檢定與精度/可偵測性；界限未定或区間太寬時回報證據不足，不事後選界限讓負結果過關。

只依核准的觸發證據、後續行動與上限切換分支，記錄 trigger、選擇與異議。分支外的昂貴訓練、新設備、追加資料或高影響外部操作只保存建議與依據並回問使用者；這類越界決策同樣一次問一題、提供三個真實可行方案與推薦，少於三個就如實列出，不捏造選項。分開記錄：假設的合格負結果、數值／量測 qualification failure、工具／infra failure、goal complete。合格負結果可以完成原本就要判別該假設的 goal；未完成必做工作、未過資格 gate 或工具故障不能 archive／complete，也不能調判準求正結果。

以兩個獨立欄位回報：`research_outcome`（範圍內支持／反駁／無定論／尚無資格評估）與`workflow_outcome`（完成／暫停／未完成），另列資格/工具失敗原因。CI過寬的`inconclusive`不是反駁，不塞進`hypothesis_negative`。若核准目標是固定樣本的證據評估、已完成全部必做工作並允許無定論出口，流程可完成但科研仍無定論；若仍缺必做校準或量測，則流程也未完成。

### 7. 追溯與交給既有收尾

從開始就寫既有 run/work log；stage 切換與 `PAUSE` 更新目標專案的 status、log 與相關 EXP 卡，使下一個 session 能恢復。關鍵數字、圖、公式、版本、反例、限制、票根摘要與處置寫成文字，不只留 ignored trace。只有可重用的新決策／知識／發現才依專案 schema 建立或更新 ADR、REF、Finding、LIT／EXP；沒有新知不湊卡，修正回原來源。

使用者拍板且 goal 契約核准後立即交 `/sle:plan` 建／續 change，再交 `/sle:ship`；把研究 stages 與 gates 寫入 `design.md`／`tasks.md`，由 ship 的 apply 依 tasks 執行。每個 stage 的研究 gate 與卡片草稿須在依賴轉場及最終收尾 review 前通過對應科研審查；最後依既有 ship 七步順序收尾，取得知識捕捉、精確 scope 本機提交、歸檔與索引的實際證據。不 push、不吸入旁人修改。交付時分開報告研究結果、程式／流程結果、卡片與索引健康；required index／asset gate 未完成就如實標示，不能以卡片存在、validate 通過或負結果冒稱全完成。保留 MISSION 與無關工作樹變更。

plan生成tasks時，每個研究stage都必須有顯式任務：`RAG/graph當前查證→muse（問題與輸入）→核准工作→依觸發補查與決策影響→review（科研USER_FOCUS、原始證據路徑、SCAN_ROOTS、剩餘輪次、兩席verdict）→gate核對`。新結果/分支/結論/交接的檢索點與科學focus文字須寫入tasks並指回goal；不能只寫「多用知識庫」或讓ship通用review猜需求。ship執行這些tasks取得stage票根，最終review只在scope真正覆蓋時復用。

handoff前完成當前RAG/graph查證，逐stage對帳goal與tasks中的檢索/影響項、muse項、工作項、科研review項及gate；缺任一項先補齊，不因「精簡goal」省掉最後的整合/收尾stage之muse或知識查證。這是內容核對，不聲稱新增了腳本層防呆。

若已建立原生 goal，只有全部必做工作完成才依宿主工具更新完成狀態並讀回。本文的 `PAUSE`、`qualification_failed` 等是報告分類，不是可直接傳給所有宿主的 API 枚舉；暫停、阻塞與完成均遵守該宿主當前工具的條件，不能虛構状态或為取代另一active goal而先假報完成。
