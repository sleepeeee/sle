# research-goal 長契約與科研審查焦點

這份reference是內部完整性清單，不是要交給使用者填寫的計畫報告。依已核准內容把下方各面向編成命令式指令；最終只輸出一個text區塊，第一行/goal加可驗收完成條件，再寫角色與研究工作。不能逐欄照抄空表，不能僅交附件或指回上一對話；未知寫清楚及補件/停止規則，不捏造。生成者prompt-only與接收者的研究執行授權分開，前者不帶進新對話。

本 reference/source 不硬編作者機器的預設路徑、宿主、樣本數或資源值。生成給當前專案的 goal 時，必須先解析並填入該專案實際可解析的絕對路徑（含需要交給審查者的 scope root）；不得猜路徑或沿用作者環境預設。不要把 `<...>` 佔位符、未決欄位或推測數值當成已核准事實。缺件要列在 `Open gaps`，只有使用者核准的資料蒐集分支才能處理。

每次需要使用者決策都一次問一題，依當前宿主可用的提問工具呈現三個真實可行方案與一個推薦；若現實中少於三個，明列實際候選與缺件，不為湊數捏造選項。這項規則同時適用於初始方向、執行範圍、預核分支與後續越界請求。

填寫規則：每個「已知事實」必須可定位至輸入或實讀證據；未提供的種類/條件/期間/ID/精度/路徑填未提供，不能因模板有欄位就補一個看似合理的值。方法或閾值的設計提議明標待核准，不標成reported/verified/passed。不適用時寫N/A與原因；未知不能填N/A來免除必要gate。

## Claude /goal 原生規範

依[官方goal文件](https://code.claude.com/docs/en/goal)（2026-09-01查核；本機2.1.228亦核對到4000上限）：`/goal <condition>`立即開回合並取代同session舊goal，空參數查狀態，`/goal clear`清除。生成者須在交付前討論提醒只貼到無其他active goal的新對話；正文不能阻止已發生的覆寫，不要求接收者重設同一goal。

condition至多4000字元；**code block內除了開頭一次/goal前綴，其後所有文字（包括後續段落）都要計數**，不是只計首行。用文字工具對原樣完整輸出作UTF-16/CRLF驗長，未過不得交最終版。以終點、背景授權、科研方法、stages與共用守門、停止追溯五段編寫，共同約束只寫一次；下方清單用來核對覆蓋，不把每個欄位與review全文逐段展開複製。先寫可驗收研究終點、實際檢查方式及限制，再寫執行指令，不能把「扮演專家／完成計畫書」當研究完成。

原生評估器只看對話、不獨立讀檔或跑工具；指示接收者每輪將實際查驗摘要、原始證據指標、雙席verdict、尚缺項/停止原因呈現在對話中。評估器放行不能代替原文/數據/科學資格或SLE雙臂；原生清除/失敗不等於研究成功或物理反證。

/goal不更改permission mode，受workspace trust/hooks政策限制；不得為執行goal自動關閉保護。resume/背景check-in/自動清除細節依接收者版本核對，不套較新文件為舊版保證；SLE已花review輪次從持久紀錄續計。未實際測試的原生命令行為不可稱已實測。

## 內部goal內容清單（編譯成指令，不原樣交付）

````text
/goal <在核准範圍完成的可驗收研究終點、必要證明及終止界線>

你是<與本題相符的研究角色>。接收者任務是執行以下已核准研究，不是再次設計提示詞；先核對專案/證據與必要gate，不因已核准方向就假定結果已通過。

## 0. 核准與執行模式

- 負責人／日期：
- 目標專案與 repository scope（填目前專案實際解析的絕對路徑）：
- 接收宿主與原生goal能力：<實際已知或待核對；不沿用生成者狀態>
- 接收者允許的研究動作：<真實核准範圍；不是生成者的prompt-only限制>
- 研究主張模式：<exploratory | confirmatory | mixed>
- 使用者已核准的方向：
- 使用者已核准的執行範圍：
- 使用者已核准的分支與上限：
- 明確不在範圍內：
- 接收者goal/change現況：<待核對或真實證據；已由/goal建立則不重複建立>
- 契約狀態：<draft | approved | paused | complete>

原生能力先看本回合實際工具與schema，按功能而非名稱前綴判斷；沒有可用能力就用Markdown模式，不猜shell子命令。S0盤點在允許runtime留下實體審查檔、以絕對路徑與SCAN_ROOTS送review；若不允許此類落盤就保留未審草稿。

### Open gaps：缺件與執行資格

| 缺件 | 是事實缺口還是設計待決 | 影響的stage/gate | 核准的補件行動 | 暫時允許做什麼 |
|---|---|---|---|---|
| <未提供或未核對項> | <類別> | <依賴> | <分支或尚未核准> | <範圍> |

scope/root/權限未確定時不開始plan寫入或執行；資源上限未定不啟動對應昂貴工作，只可做已允許的有界查證。觀測/誤差/樣本等必要資料缺失時，不跑依賴它的推論，只走已核准的補件分支。`execute`是意圖，不表示所有gate已通過。

## 1. 決策目標

- 一句可偽證的主要研究問題：
- 本 goal 必須支援的決策：
- 足以判定負結果的條件：
- 本 goal 不得主張的內容：

「未檢出差異」不等於「相同／等效」。若決策要證明等效/非劣性或排除某效應，事先列出有理由的效應界限、方法與精度需求；p值未顯著或CI含零不能單獨滿足該目標，區間太寬就走證據不足分支。

## 2. 證據分層表

| 層級 | 敘述 | 來源或版本 | 狀態 | 限制／下一查核 |
|---|---|---|---|---|
| 第一性原理 | <量綱、守恆、對稱、幾何、邊界> | <來源> | verified / candidate | <限制> |
| 近似 | <模型簡化與適用區間> | <來源> | verified / candidate | <失效測試> |
| 文獻參數 | <數值、範圍或方法> | <論文 identifier 與段落／圖> | reported / reproduced | <可轉移限制> |
| 校準 | <儀器、程式或參考校準> | <版本與原始證據> | passed / pending | <不確定度> |
| 假設 | <可測試的機制> | <理由與競爭假設> | untested / supported / disfavoured | <反證條件> |

每個會影響決策的數字、方程式、表格或圖，都要記錄實際讀過的原始證據、可得的版本／hash，以及它是 caption、observed、derived 還是 uncertain。摘要、卡片或模型共識不可代替原文與原始資料。

### 持續RAG／圖譜查證與決策影響

每研究stage開始/中斷恢復、新增或實質修訂假設/模型/參數/量測方法、用於決策的新觀測或分析結果到達、實際切換預核分支、形成/升格結論、實質寫卡及交接前，都要針對本輪問題查RAG內容與圖譜關係。純拼字排版不額外重查全庫；初始全面盤點仍保留。

每個當前檢索包填下表，raw票根放允許且不入索引的runtime，摘要併已有design/tasks/log/status。表可重用但不是另建ledger。

| 欄位 | 本輪實際證據 |
|---|---|
| 觸發與決策 | trigger、stage、claim、decision、branch/action；每觸發各自記影響 |
| 本輪研究輸入 | 輸入/觀測/分析產物的原檔指標、版本/hash；不可得寫未知，不能據此復用 |
| RAG查詢 | 實際問題、入口/profile/collection/scope、時間、health、可得來源與索引版本 |
| 圖譜查詢 | 實際關係問題、入口/scope、時間、health與可得graph版本；支持/矛盾/限制/取代與下游影響 |
| 命中與核對 | 實際ID/原始證據路徑、來源身分；回原文/數據，不用邊或摘要代替 |
| 相對前包的變化 | 新增、矛盾、撤回/取代、失效依據與受影響主張/分支/stage/票根 |
| 決策影響 | 採納/修正/否決/暫停/無改變及理由；雙臂需讀delta、票根與原檔 |

擬查問題不是已執行票根：未呼叫寫待執行，未取得的health/時間/版本/命中寫未知，案例預期命中不能冒充實測。限制內容與適用性未核實、必要review未過前，決策寫待評估/暫停或明示條件，不預填採納。來源被取代先查影響範圍，不推定整份舊證據皆錯。

RAG回答內容/方法/公式參數適用性與反例，graph回答關係與影響，兩者不可互代。成功零命中、blocked、not-configured與unknown分開記；直接讀檔/grep的fallback不得標成已查graph或RAG。

相鄰觸發只有在同一當前包已涵蓋全部claim/decision/branch/action，且本輪研究輸入/觀測/分析、來源/索引/圖譜版本、scope與健康可證明未變，才可共用；每個trigger仍有獨立影響說明。不能只因同stage、時間很近或外部庫未變就沿用舊包；新結果、不同問題或未知版本須補查，不自訂TTL。

發現來源撤回/取代/新限制或版本變動時，沿已知依賴核對下游主張/分支/stage與review票根、標明失效或未知範圍；補審不重置五輪。缺必要證據就暫停依賴決策，只能做不依賴缺件的已核准工作/補件分支或交未定稿。不得自行安裝、寫圖或繞過專案健康gate；index/validate/fragment依授權及契約，在新卡後、下次需用前處理。自產候選卡及其衍生邊不是獨立證據，標provenance並回獨立原始來源，不編造filter參數。

## 3. 可觀測量與可識別性

- 目標潛在量或機制：
- 可觀測量、單位、範圍與解析度：
- 從機制到可觀測量的映射：
- 校準與儀器／模型 response：
- 混淆因子與 nuisance variables：
- 可識別與不可識別的部分，以及能分離候選解釋的獨立量測：
- 量綱、邊界、對稱、幾何與守恆檢查：

## 4. 變因、對照、樣本與不確定度

- 自變因與允許水準：
- 依規則取得的依變觀測量：
- 固定控制與 baseline：
- 比較組／同樣品或跨樣品邊界：
- 樣品 identity 與獨立樣品數：
- seed／repeat 數（不可代替獨立樣品）：
- 隨機化、切分、洩漏與順序控制：
- 量測、校準、模型誤差與傳播規則：
- 最小可偵測差異或其他敏感度限制：
- 缺失／無效資料規則：

## 5. 分析與 preregistration 狀態

- 每項主張的研究模式：<confirmatory | exploratory>
- 確認性 primary metric：
- 跑前鎖定的成功準則與排除規則：
- 跑前鎖定的 stopping rule：
- 跑前鎖定的資料、程式、環境與分析版本：
- 分析前已存取或已看過的資料、日期與範圍：
- 分析前未見且保留的資料與存取紀錄：
- 事後分析及其 exploratory／post-hoc 標記：
- 替代解釋、負控制與預定反例：
- 分析輸出與不確定度摘要：

資料早於本契約本身不會自動使分析成為 post-hoc：若有存取紀錄、結果尚未被看過，且資料保留與分析規則／版本在分析前鎖定，可依證據判為確認性。若已見結果被用來產生假設、調整門檻／停止規則或選擇分析，就不能再宣稱該主張是獨立確認，應標 exploratory／post-hoc。hash、改名或另跑一次都不能補造 preregistration。

## 6. 研究 stages 與 gates

| Stage | 輸入版本／scope | 工作與可觀測輸出 | 執行前 muse | 輸出後 review | 進下一段的 gate | 累計 r／remaining |
|---|---|---|---|---|---|---|
| S0 | <盤點 scope> | <問題圖／證據分層表> | required | required | <coverage 與核准> | <r>／<5-r> |
| S1 | <版本> | <設計或校準產物> | required | required | <科學與證據 gate> | <r>／<5-r> |
| S2 | <版本> | <EXP 結果／分析> | required | required | <資格與主張 gate> | <r>／<5-r> |
| S3 | <版本> | <整合／知識捕捉> | required | required | <ship gate> | <r>／<5-r> |

每個 stage 必須有實質輸入、輸出與 gate；stage 名稱與數量可依研究改變。同一 stage 只有一個 review 預算，最多五個完整輪次（含首次），而且 `r` 累計該 stage 的所有版本與合法 delta，不按版本或 scope 重新計算。不要為 plan、stage、ship 各自取得五輪。每次 plan 或 stage review caller 先以該 stage 的累計 `r` 計算 `remaining = 5-r`，把目前版本／scope、r 與 remaining 傳入；resume、版本改變、票根失效或中斷都不歸零。`r >= 5` 仍有 blocker 就 `PAUSE`。

既有票根只有在問題、產物版本、scope 與科研證據涵蓋完全相同，且審查者實際讀過那些證據時才可供該席復用。版本或 scope 改變須做 delta review，但仍使用同一 stage 的剩餘預算。只審程式 diff 的票根永遠不能滿足研究 gate。

plan必須把每stage展成tasks中的當前RAG/graph檢索、muse、執行、觸發後補查/影響、科研review及gate核對項；不能只在S0有檢索任務。分支切換、結論及交接前的檢索任務也需顯式列出。review項內嵌下節USER_FOCUS、當前票根、實際證據路徑/SCAN_ROOTS、stage剩餘輪次，指回本goal；不得依賴ship通用code-review猜科研需求。所有要求席位PROCEED且無未解blocking才可轉場；CONDITIONAL/FAIL/缺席不能由平均分數或多數決補過。

handoff先查當前RAG/graph，再逐stage列出`knowledge-refresh-task / decision-impact / muse-task / work-task / science-review-task / gate`的對應task編號與票根；任何一格缺失先補齊再交付，包含最終整合/收尾stage。不要另寫runner或把此紀律描述成機械強制。

## 7. 研究 review 必備的 USER_FOCUS

每個研究 stage 的 `/sle:review` 都使用以下 focus；可依 stage 改寫例子，但不得刪掉任何面向：

```text
請審查研究主張與 stage 產物，不要只看程式 diff。
請直接實讀引用的原始資料、來源文字、方程式、表格與相關圖；若受限、未讀或阻塞，逐項明列。
請檢查：
1. 單位、量綱一致性、尺度、幾何、邊界條件、對稱與守恆；
2. 提議機制到每個可觀測量的映射，包括校準、解析度、混淆因子與可識別性；
3. 原始資料 provenance、樣品 identity、獨立 n、對照、切分／洩漏、不確定度模型、統計規則與誤差傳播；
4. 確認性資格：preregistration 的準則／stopping rule 與資料／程式版本是否在執行前鎖定；否則標 exploratory 或 post-hoc；
5. 反例與替代機制，以及證據是否真的能區分它們；
6. 哪些主張有證據支持、哪些仍是候選、哪些超出 scope。
7. 每個觸發的RAG/graph是否實際重查、票根是否綁定當前輸入/觀測/分析版本與兩路健康；是否有新反例/取代/失效依據，如何影響本輪及下游決策。檢查合併條件，不把開場票根、自產候選卡或「已查」口號當新證據。

不要把卡片摘要、模型共識、代數回擬、seed 數、hash、unit test 或語法 validation 當成原始證據或物理驗證。負結果只有在 goal 是已核准的判別問題、且所有資格工作完成時才可通過；工具或 infrastructure failure 不是科學負結果。
```

每席必須回傳含證據路徑的 `PROCEED`、`CONDITIONAL` 或 `FAIL` verdict。muse 可以挑戰假設與提出替代方案，但不能提供 review verdict；blocking finding、缺席席位或未審科研主張都阻止依賴 stage 轉場。

## 8. Review 路由、安全與有限補位

- 由主協調者呼叫既有 SLE `/sle:muse` 與 `/sle:review` 路由。不要嵌入 Claude-only Agent 呼叫、複製 dispatcher，或讓被派席位再呼叫研究 workflow。
- 保留原始席位與實際替代者，記錄宿主、工具、模型 family 差異、失敗原因、獨立性與各席實讀證據；補位不可冒稱原 CLI 成功。
- 一般臂故障只可依當前宿主可用的既有 fallback ladder；CLI階梯用盡後，同席最多一輪合法補位，不足時保留未審產物並 `PAUSE`。不把失敗 invocation 當完整科研 review 輪次。
- `exit 8`、`orphan_reap_failed`、owned process 未安全收回或規則禁止 fallback 時立即安全 `PAUSE`，保留 root PID、trace 與 cleanup evidence；同一 invocation 不派替代席位。
- 工具或環境失敗不是假設的反證；不得靠無限修環境消耗輪次。研究資格不足時不能由 muse、單元測試或語法驗證補過。

## 9. 預核分支表

| 分支 | 觸發證據 | 允許行動 | 資源／時間上限 | 停止條件 | 核准／異議紀錄 |
|---|---|---|---|---|---|
| B0 | <證據> | <行動> | <上限> | <停止> | <紀錄> |
| B1 | <證據> | <行動> | <上限> | <停止> | <紀錄> |
| B-negative | <合格負結果證據> | 回報負結果並完成判別 goal | <上限> | <必做工作未完成> | <紀錄> |
| B-inconclusive | <合格評估但精度/資料無法區分> | 依核准範圍回報無定論 | <上限> | <必做工作未完成或此出口未核准> | <紀錄> |
| B-data | <coverage 或資格缺口> | 只蒐集已核准的缺件 | <上限> | <證據仍不足> | <紀錄> |

只能自動切換表內分支；實際切換前先完成當前RAG/graph查證，記錄實際 trigger、票根、選擇、行動、異議與結果，不能把事前核准當作免查證。分支外方向、昂貴實驗、新設備、追加花費或高影響外部操作必須回問使用者。依當前宿主提問工具一次問一題，提供三個真實可行方案與推薦；少於三個就如實列出，不捏造，未核准前不行動。

## 10. 資源、權限、停止與恢復

- 允許的工具、root、帳號、資料與外部操作：
- 沒有新核准不得做的事：
- 資源預算與 foreground／互動限制：
- 遇到安全、權限、資料完整性、成本或 liveness failure 的停止條件：
- 安全恢復點與 checkpoint：
- 中斷後仍有效的內容與必須重審的內容：
- 恢復前必備證據：

不要為了讓 gate 變綠而刪除、覆寫、廣泛 kill 或靜默清理資料／process。無法證明安全恢復時保留最後 checkpoint 並標記 `PAUSED`。

## 11. 追溯與完成條件

- run/work log 位置與開始時間：
- 每個 stage、分支、pause、resume 的 status 更新及當前檢索票根/決策影響：
- EXP 卡、prereg／result commit 順序與 raw result 位置：
- ADR／REF／Finding／LIT 更新、來源、限制與 review 票根：
- design/tasks change 與精確核准 scope：
- required index、figure／asset 與 validation receipt：
- 研究結果、程式／流程結果、知識卡片結果與索引健康的分開摘要：

完成必須同時具備所有必做 stage 產物、科研 review、專案 gates 與知識捕捉。以兩欄分報，不把它們壓成同一個verdict：

- `research_outcome`：`supported_within_scope`／`refuted_within_scope`／`inconclusive`／`not_assessable`。
- `workflow_outcome`：`complete`／`paused`／`incomplete`；另列`qualification_failed`或`tool_failed`的具體原因（若有）。

未檢出、CI過寬或等效檢驗無定論屬`inconclusive`，不能以`hypothesis_negative`暗示反駁或證實不等效。已核准固定樣本證據評估、所有必做工作完成且允許無定論出口時，可`research_outcome=inconclusive`與`workflow_outcome=complete`並存；尚缺必做校準/量測時則workflow未完成。不得為了正結果或結案事後改判準。

只有既有 `/sle:ship` 可執行最終 review／drift／validate／sync／archive／index 與精確 scope 的 local commit；不 push。required index 或 asset gate 失敗時分開回報，並依專案 contract 保持未歸檔或 paused。

以上分類不是宿主goal API的枚舉。已建立原生goal者僅在必做工作全部完成時，依宿主實際工具標完成並讀回；暫停/阻塞遵守宿主工具條件，不能虛構狀態、提前標完成或覆寫其他active goal。
````

## 交付前最小核對

只交單一/goal文字區塊、condition實測≤4000；正文可獨立理解且無空欄/聊天回指，明示接收者執行核准研究而非再產文。必要警語留在block。已核准方向不重問；新矛盾、越界或路徑失效先停並請求核准/映射，不猜cwd。下列科研要件不可因壓字數省略。

1. 沒有使用者核准，不跑 plan／ship 或正式實驗。
2. 沒有原始證據，不把候選、摘要、共識或程式綠燈升格成科學結論。
3. 每個 stage 與關鍵決策/結論/交接都有當前RAG/圖譜查證及影響；muse、科研focus review、跨版本累計 `r`／`5-r` 與可恢復追溯齊備。
4. 研究、流程、卡片、索引四種結果分開回報；負結果與工具失敗不混寫。
