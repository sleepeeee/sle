# 研究類技能規則清冊調查（唯讀；基準 v0.9.43）

範圍：`skills/{exp,research-goal,research-run,autopilot,consolidate,lit,fig,debug}` 的 SKILL.md 與 references 全量讀完（13 檔，無漏）。另只讀了 `templates/exp.md` 前 30 行、`explore/references/scout-pool.md` 前 20 行、`scripts/check_goal_ledger.py` 的 grep 命中，用來對照 Probe 與 Scout；未讀 council.md、ship、plan、review、rigor、explore 主檔。位元組為 `wc -c`（中文三位元組），description 位元組不含 `description: `。

## 1. 載入成本表

| 檔 | 位元組 | 行 | description 位元組 | 載入類別 |
|---|---|---|---|---|
| exp/SKILL.md | 20292 | 115 | 125 | 觸發必讀（全檔） |
| exp/references/stats.md | 2888 | 46 | - | 條件才讀：exp:21、44、45、105 指向（n≤5、多重比較、保留測試時） |
| research-goal/SKILL.md | 16381 | 83 | 182 | 觸發必讀；內含約 1.2K 碼元固定句（:53-66）要原樣貼入 goal |
| research-run/SKILL.md | 23022 | 88 | 94 | 觸發必讀；goal 固定句要求每次壓縮或恢復後重載（research-goal:54） |
| research-run/references/execution-and-delivery.md | 5134 | 41 | - | 觸發必讀：「開工或恢復時讀」（research-run:86） |
| research-run/references/hypothesis-lifecycle-ops.md | 15592 | 35 | - | 條件必讀：形成正式交接、宣告重要假說結論、升格確認性主張前（research-run:19；ops:3 要求重新讀） |
| research-run/references/scientific-hypothesis-lifecycle-v1.md | 12378 | 45 | - | 只被 contract-check 做 digest 比對；沒有任何規則要求 agent 讀全文，實為資料檔 |
| research-run/references/direct-seat-v2.md | 12311 | 57 | - | 條件才讀：只有 `start --ledger-schema v2` 才讀（research-run:88） |
| autopilot/SKILL.md | 13634 | 98 | 261 | 使用者顯式呼叫時全讀（:3 disable-model-invocation） |
| consolidate/SKILL.md | 6772 | 46 | 341 | 觸發必讀 |
| lit/SKILL.md | 9347 | 106 | 101 | 觸發必讀 |
| fig/SKILL.md | 3441 | 40 | 133 | 觸發必讀 |
| debug/SKILL.md | 2347 | 25 | 130 | 觸發必讀 |

加總：八個 SKILL.md 共 95,236 B；五個 references 共 48,303 B；合計約 143.5 KB。

典型研究 goal 開工常駐：research-run 23.0K + execution-and-delivery 5.1K + 假說題幾乎必讀的 hypothesis-lifecycle-ops 15.6K + exp 20.3K，約 64K，尚不含 rigor、council.md、ship、plan。goal 固定句要求開工、每題開工、壓縮或恢復後都重載（research-goal:54），成本會重複付。

觀察：
- description 很短（94–341 B），不是成本重點。consolidate 的 341 B 最長。
- 成本集中在三處單行：research-run:45-59「審查帳」（約 6.4K，全檔最大單條）、hypothesis-lifecycle-ops:7（約 6K 單行）、exp:47（約 2.4K 單行）。

## 2. 規則清冊

分類：保留／合併（指出重複正本）／移 ref／程式／測試／歸檔／刪候選。「日誌式」指把實測日期或事故過程寫進規則；「補丁式」指例外句疊在例外句上。

### 2.1 exp/SKILL.md

- :9 一實驗一卡、change 內與 ad-hoc 共用入口：保留。
- :11、research-run:59、autopilot:21、lit:23 都有 `${CLAUDE_PLUGIN_ROOT}` 字面未替換說明：合併。同一句在四個技能重複，且硬編碼 `C:/sle`；放一處（about）或由 hook 展開。
- :17-22 六條原則：保留。:19 與 :101、:20 與 :93、:22 與 :107 重複，可刪下方重述。
- :26 實驗目錄白名單：交程式（sle_init 或 hook 檢查目錄根）。「第二份前先複製進 shared/ 並用已知答案案例測」是方法論，保留。
- :28-32 probe 契約：保留（探索通道的正本，見第 3 節）。:32 `Reviewed` 寫回規則與 ship:62 重複，只留一處。
- :36-46 設計站六問與確認型降級：保留。:41「tasks.md 有已知風險段時只能開 exploratory」把降級與 change 狀態耦合，宜由程式檢查。
- :47 假說×可觀測量規則（單行約 2.4K）：實質保留，但是重複正本。與 templates/exp.md:70 近乎逐字重複；與 hypothesis-lifecycle-ops:21、:27 重複；與 v1 契約第 2 節重複。凍結範圍又指向 `openspec/specs/sle-exp/spec.md`，是跨 repo 硬編碼，且句中自我免責（「本檔不自加凍結欄位」）屬補丁式。建議移 ref，SKILL 只留一句觸發條件加指標。
- :48 muse 補盲點：保留。
- :52 編號主代理串行分配：交程式（掃目錄取最大號加 1）。
- :54 ad-hoc 不改 change 欄：保留。
- :59 變體落點不得用環境變數前綴：保留；可加 lint。
- :61 跑前 commit（確認型）：保留；「驗不了先填後跑本身」是誠實限制，保留。
- :63-70 repro 四欄擷取命令：交程式（`pip freeze`、`nvidia-smi`、`git rev-parse` 應是 script）。data_version 已指向 templates，合格。
- :72-87 可偵測性與起跑單備援：可偵測性保留；:78-83 備援是 `costly-run-preflight.md` 的第二份（:76 自稱正本存在），重複正本，降為條件 ref。:85-87 先導與速度體檢保留。
- :91-97 背景長跑：:91、:93 保留。:94 的難度判斷與 council.md「選難度」、autopilot:64 重複，改指正本；另含 `CronCreate`、`durable` 工具名硬編碼。:97「同一測試連兩次失敗」與 debug:164 三次不一致。
- :101-107 收卡紀律：保留。:107 自稱唯一正本，與 :47 指向 spec 為唯一正本衝突。
- :108 機械旁證（約 1.3K）：補丁式儀式。先寫一行再跑、跑完不得改卡是為了 sha 綁定，應由程式自動完成（`hypothesis-check` 寫檔並補觀察行）；exit 語義自稱摘抄 ops:9，是重複正本。
- :111 抽查物證：刪候選，與 :102 ddof 重複。證明安全：內容完全被 :102 涵蓋。
- :115 出口段：與 ship 彙整重複，留一句。

### 2.2 exp/references/stats.md

- 小樣本最小 p 表、多重比較、獨立單位、負控制、ddof、保留測試：保留。結構合理（SKILL 一句、這裡細節）。表附 python 單行驗證，是現成的最小可跑檢查。

### 2.3 research-goal/SKILL.md

- :12-16 五條中心思想：保留。
- :16 與 :74 的 4000 碼元與 1200 碼元預算：交程式（:74 現在是每次貼 `python -c`，應是 script 或帳本子命令）。
- :18-24 盤點：與 explore 重複，已指路。:24「模型排序不可信，只交候選」是有效原則，保留。
- :28-35 拍板：保留。:32 的審查等待時間（15–20 分鐘、90 分鐘、gemini 是瓶頸）是日誌式實測，歸檔。:35 遠端算力簽核語句與 :49、execution-and-delivery:19 重複三次，合併。
- :41、:43、:45 假說生命週期交接：:41 自述「這裡重抄過一次並漏掉來源旗標」，屬事故補丁；三段相鄰補丁與 ops:17 重複。合併為一段指標。:43 描述 GPT 與研究者的互動模式，與 Claude 執行無關，只應留在 v1 契約。
- :48-65 固定句本體：必須逐字貼入，保留；但 :56 內含三關摘要，與 research-run:26-36 重複，漂移風險。
- :68-77 交付前自檢：保留；:77 是歷史教訓（審了不收斂），規則一句，細節歸檔。
- :83 末段交付告知：含 `claude -p` 實測日期（2026-10-24）與版本 2.1.257、評估器特性，日誌式、硬編碼版本號，細節歸檔。

### 2.4 research-run/SKILL.md

- :10-14 載入與優先序：保留；goal 禁用審查臂時標 exploratory 是有效規則。
- :19 假說生命週期觸發器：保留；「重抄過一次並寫錯」歸檔。
- :23 主張被依賴前先過 review＋USER_FOCUS 清單：保留（科研保護）。
- :24 預算用完後新路線不算結論：保留，防「燒光額度換免審交卷」。
- :25 主代理抽驗指向 `C:/sle_speace/openspec/specs/review/spec.md` 與 `C:/碩班主題研究/.rsx/knowledge/REF-...`：硬編碼跨 repo 絕對路徑，移 ref，不放進可分發技能本體。
- :26-33 三關表：保留，核心。:34-36「席位數與輪數上限是兩件事」是防誤讀補丁段，改表格欄名即可，不需一整段文字。
- :38-39 凍結與逐條回覆表：保留。
- :40 終驗（約 1K）：四項任務保留；「回溯 11 次 goal…11/11…約 85 個主張裡 15 個對不上」是日誌式數據，歸檔。
- :41 上限用完以 exploratory 收尾：保留；「gemini 幾乎每輪報 Critical」是對特定模型的日誌式觀察，改寫成「不以零 Critical 為停止條件」。
- :42 岔路 muse 不計上限：保留。與關卡 muse（:30、:36）同詞兩義，是 :34-36 補丁段的成因。
- :43 一臂掛掉：與 council.md 重複，含「現在後備只剩 claude 家族」時點性描述，日誌式；改指 council.md。
- :45-59 審查帳（約 6.4K）：大半是 `check_goal_ledger.py` 行為說明，確定性判斷應在程式內。逐子條：
  - :46 `--command`、`--change`、`--difficulty` 必帶：程式（council.py 缺參數就拒收，現靠文字）。
  - :47 逐關逐席位時序：程式已實作，文字刪候選；證明方式是 check_goal_ledger self-check 與既有測試仍通過。
  - :48-49 席位＝臂、verdict 照原值：保留一句。
  - :50 掃描根：程式已拒絕缺參數，文字刪候選。
  - :51-55 start／freeze／final-check／check／fallback 命令：保留範本，移 ref（`ledger-commands.md`）。
  - :52 判定標準寫獨立檔、不凍結實驗卡：事故補丁，保留，移 ref；可由 freeze 檢查拒絕含結果欄的檔。
  - :56 FAIL 處置、post-hoc 不可撤銷、不換新 run 目錄：保留（證據資格保護），移 ref。
  - :57 輸出格式說明：刪候選（輸出自帶標籤）。
  - :58 記帳不是防偽：保留一句誠實邊界。
  - :59 `${CLAUDE_PLUGIN_ROOT}`：合併。
- :60 做不到只關閉路線：保留。
- :61 不可判定只限一種：保留（科研保護）。
- :62 無路可走：保留；「讓原生連續無工具呼叫停止機制還控制權」耦合 `/goal` 宿主內部行為，需標註。
- :64-74 範圍型題七點：保留實質；`g1-muse-prompt.md`、`check-NN.txt` 命名是流程儀式，可程式化（`check --save` 已有）。:74 後批回寫改變前批結論算修訂，保留。
- :76-82 使用者不在場：與 autopilot 第 3 節、research-goal:14 重複，見第 4 節。:81 超出授權不做，保留。
- :86-88 兩個指標：保留。

### 2.5 research-run/references/execution-and-delivery.md

- :5-11 工作時間目標：保留；「每輪重取 date」是儀式；超時行為在 research-goal:35 重複。
- :13-19 SLE 流程路由：保留；:19 起跑單與 research-goal:35、:49 重複，合併。
- :21-29 RAG 與圖譜票根：六個觸發點、每次三行，強儀式，探索時最重的負擔。是否為硬 gate：unknown（未讀專案契約）。建議探索期收斂到形成結論前與寫卡前，其他觸發點交使用者判斷，我不擅自降級。
- :31-37 沉澱與追溯：保留；:36 負控制與 exp:43、stats.md 重複。
- :39-41 結果區塊：與 research-goal:57-65 六欄重複，已指路。

### 2.6 research-run/references/hypothesis-lifecycle-ops.md

- :7 契約資格核對（約 6K 單行）：日誌式與補丁式嚴重（「舊版要呼叫端自己帶齊三個值，連維護者都抄錯過」等）。確定性判斷全在 `contract-check`。保留命令與六種狀態語義（改表格），事故敘述歸檔，處置建議由腳本輸出。
- :9 hypothesis-check exit 語義：此為正本；exp:108、templates/exp.md 是摘抄。保留此處。
- :11、:13 第四關比對規則：程式已實作，文字只留 agent 動作（stdout 原樣存檔）；其餘刪候選，證明方式是 self-check 與測試。
- :17 訓練互動不改 Claude 長時程執行：與 research-goal:43 重複。
- :19、:21 假說身分、選實驗資訊價值：與 exp:47 重複。
- :23-27 主張分級 L1／L2／L3 與探索層路由（約 3K）：保留，是現行「探索與嚴謹並存」的主機制（見第 3 節）；寫法是事故補丁（「把因果卡改名成 case-21.md」），事故案例轉測試，規則本體縮短。
- :29-35 證據追溯：保留；:31 `--record-dir` 括號長說明歸檔。

### 2.7 research-run/references/scientific-hypothesis-lifecycle-v1.md

- 全檔是被 digest 鎖定的核准契約，不得縮寫，否則 `contract-check` 內容維失敗。保留原檔。載入成本實為零（無規則要求讀）。
- :38 的「非 SLE 已部署功能聲明」免責，與 ops、research-goal 措辭三處相似。

### 2.8 research-run/references/direct-seat-v2.md

- :46-55 流程命令：保留，移 `ledger-commands.md`。
- :57-59 席數與「異質是標示不是硬閘門」：保留（席位規則）；「使用者 2026-12-01 取捨」歸檔，保留規則。
- :61-67 起帳、定版副本、pre-freeze：條件才讀。
- :69-78 產生端與 gate：多為程式行為說明，agent 價值低；留「被拒原因表」。
- :80-87 宿主子代理優先於學校模型：與原生角色（需求 2）相關，保留。
- :89-94 實跑教訓：日誌式，自稱皆已修並有回歸測試，歸檔，留一行指標。
- :96-98 邊界誠實揭露：保留。

### 2.9 autopilot/SKILL.md

- :9、:14、:70 三處講同一件 Git 政策：合併。`git-check` 程式已有，文字留命令與 `hard_limits`。
- :13、:41 目標三欄（目標、判準、邊界）凍結：保留，授權模式核心。
- :19 `CLAUDECODE=1` 檢查：保留；「MUST NOT 用 CLAUDE_CODE_* 前綴」是歷史補丁，宜由 script 偵測。
- :27-28 交接補充四 marker：`sle_upgrade.py --check-notes` 已有，文字指路即可。
- :29 睡眠斷網告知：保留（誠實告知）。
- :31 拒絕啟動條件：保留，可程式化檢查 tasks.md。
- :45 條件式起跑單：與 research-goal:49、exp:76-83、execution-and-delivery:19 重複，第四份。
- :49 只接 plan 與 ship，不接 explore：與需求直接相關，見第 4 節。
- :57-61 卡住問 Codex／Gemini：寫死兩臂與命令，與 :9「不寫死兩個 provider」自相矛盾。
- :64 難度：重複 council.md。
- :68-74 權限與 ship 進度：與 ship 重複，指標化。
- :76-82 降級門檻「連續 3 輪無實質改善」：保留；與 research-run:62 無路可走是不同單位的停止規則。
- :84 每次換階段重讀交接補充：保留。
- :86-98 收尾報告五項：保留；:98 覆寫提醒是補丁式。

### 2.10 consolidate/SKILL.md

- :109-115 中心思想：保留。
- :123 硬編碼 `C:/Users/a2519/.agentsview/bin/agentsview.exe`：使用者專屬路徑，不應在可分發技能。
- :127「實測 >2 分鐘」、:129「實測使用者幾乎不這樣講」、:133「2026-12-02 實測 F532」「F127 12/12」：日誌式，歸檔，規則本體保留。
- :131 「曾發生查表面 SHG 沒查球差而重複發明 F099」：專案專屬事故，轉測試或 hook，不該出現在分發技能。
- :133 `scripts/build_kb_index.py`、`research_evidence.py`：碩班專案專屬，移專案層。
- :134 碩班合作約定正本位置：專案特定，移專案 AGENTS。
- :144 shortcut 註解：已標上限，保留。
- 與 ship 第 6 步、knowledge_sediment_guard 重疊，已指路。

### 2.11 lit/SKILL.md

- :11-19 七條原則：保留。
- :25、:31、:50、:55、:62-64 硬編碼 `C:/aeroscholar-cli/.venv/...`。
- :52 debug Chrome :9222、`D:\ChromeDebug`：硬編碼；與碩班 AGENTS 的 AERO 校園 Chrome（9223，不連 9223 以外）與「本專案 MUST NOT 使用 /sle:lit」衝突。
- :56 pypdf 單行：交程式。
- :62 引擎 PaddleOCR-VL 1.6：與碩班 AGENTS「PDF 轉檔唯一入口 pdf2md、PaddleOCR 一律禁止」衝突。
- :67 manifest 欄位清單：與 templates/lit.md 重複，留一處。
- :73 Sonnet 子代理：模型名硬編碼。
- :77-95 run log 範本與對帳等式 `N = F + A + E + irrelevant + duplicate`：對帳等式交程式，範本移 templates。
- :99-103 `scripts/rag_profiles.py`：專案專屬，不在本 repo。

### 2.12 fig、debug

- fig 全檔保留，無日誌式。:138-139 落點硬編碼 `.rsx/knowledge/figures`、`.rsx/findings/figures`，屬 sle:init 目錄約定，可接受。
- debug 全檔保留。:162 的 `grep --include="log*.md"` 是補丁式（只查 log.md 漏月檔），可進 script。:164 三次門檻與 exp:97 兩次門檻並存，:166 以優先聲明處理。

### 2.13 衝突清單

1. 凍結正本：exp:47 指 spec 為唯一正本；exp:107 自稱唯一正本。
2. 失敗門檻：exp:97 兩次、debug:164 三次，:166 以優先宣告收拾。
3. autopilot:9 不寫死 provider，:57-61 寫死 codex 與 gemini。
4. lit 技能硬編碼的 aero、PaddleOCR、:9222，與碩班專案規則衝突（專案再以「禁用 /sle:lit」否決）。
5. research-goal 固定句內的三關摘要與 research-run 三關表並存，漂移風險。
6. 「使用者不在場不得提問」同時出現在 research-goal:14、固定句、research-run:78、autopilot 第 3 節，與互動模式需求衝突。
7. 起跑單：autopilot:45 仍要簽四欄，research-goal:49 與 execution-and-delivery:19 說 2026-12-03 起遠端算力自證不簽。同一使用者政策在兩處說法不一致；哪邊該改需使用者確認，我不擅自判。

## 3. Probe 與 exploratory／confirmatory 的現行契約

### 3.1 Probe

- 位置：exp:26 目錄根只允許 `EXP-NN_<slug>/`、`probe-<slug>/`（slug 非空）、`shared/`、`README.md`，內部不掃描結構。
- 能做什麼：exp:28 輕量容器，跳過設計站與 prereg，README 第一行 `Trigger: ...`、第二行 `Status: active`，可自由放過程檔，同 slug 不重開。格式見 templates/exp.md:9-17，Status 三態 `active | concluded | promoted-to-EXP-<NN>`。
- 不能宣稱：exp:30 不得承載「同時具備 `primary_metric`、baseline 比較、支撐決策」三特徵的確認性結論。三特徵須並存才觸發，界線較寬鬆；是否有程式檢查：unknown（只見 sle_init.py、sle_upgrade.py 提到 `probe-`，未讀內容）。
- 升格：exp:30 出現三特徵就升級，Status 改 `promoted-to-EXP-<NN>`（換成實際編號）、新卡目的寫「由 `probe-<slug>` 升級」、原探針不刪。exp:31 升級不豁免 prereg 先行，MUST NOT 把探針結果直接回填成新卡確認性結果，要先 commit prereg 再寫結果，否則 `/sle:review` 判時序倒置。
- 審查標記：exp:32 `Reviewed: no|yes`，yes 由 ship／review 呼叫端主代理寫，drift-hunt 只讀；ship:62 重述。
- 帳本：探針不進研究帳本；帳本只計 `final-check --final` 列入的卡（research-run:53）。

### 3.2 exploratory 與 confirmatory EXP

- 欄位：templates/exp.md:31 `mode: exploratory | confirmatory`。
- exploratory：exp:40 只答①②即可開跑；exp:61 不需跑前 commit。
- confirmatory：exp:41 六問全答，缺項明示降級；exp:42 prereg 三欄（`primary_metric`、`success_threshold`、`stop_rule`），success_threshold 要寫明何者算推翻與無定論；exp:43 baseline 與負控制；exp:44-46 n、多重比較、獨立單位；exp:61 跑前 commit；exp:105 保留測試只在宣告勝出時用一次；exp:106 假設不回頭改；exp:107 卡凍結（prereg、config.yaml、結果欄）。
- 不可回填：exp:47「探索後形成的預測只能標 exploratory；新確認性實驗須在看結果前另定判準」；templates/exp.md:106（規則 3）exploratory 不得升格；ops:25「探索不得回填升格」；v1:49、:66。
- 降級資格不看標籤：ops:27，卡有 `hypothesis_refs`、`prereg_matrix_ref` 或「## 事前判別對照」節即是確認或因果級，寫 `mode: exploratory` 也回全套閘門。程式在 `check_goal_ledger.py`（:1319 `_EXPLORATORY_MODE`、:1322 固定句「探索層：本結果不構成正式放行」、:1349 判卡、:1403 `_exploratory_lane`）。探索級批次只有在缺口全是席位數不足且交付卡全為探索級時才放行，輸出附固定句。這是現行「自由探索與嚴謹並存」的主機制。
- 重要機制或因果的事前判別：exp:47 與 templates/exp.md:70（假說×可觀測量）；一般工程、方法比較、純探索不強套。

### 3.3 帳本與審查預算

- 預算：research-run:26 同題累計三輪，只計審查研究主張、判定標準或結果的 review；拆子題、改名、重開不重置；範圍型題命題不同的子題各自計（:70）。
- 計席：research-run:36 按關計，每關每個必備動作加起來兩席、不逐題，muse／review／drift_hunt 各自計數、不互抵。council.py 寫 `<cwd>/.rsx/run/council/log.<arm>.jsonl`，`check_goal_ledger.py` 只讀它與凍結紀錄（:45）。v2 帳以 direct seat 計入（direct-seat-v2:44），freeze 前每類要 2 個獨立 context（:57）。
- 三關：一設計（muse、review、drift-hunt 各兩席，凍結前完成；:30）；二結論（review 兩席派在凍結後；:31）；三收尾（drift-hunt 兩席、全新子代理終驗；:32、:40）。
- Scout：研究帳本席位類型只有 muse／review／drift，沒有 scout；Scout 在 explore 內（scout-pool.md）。所以「Scout 不計正式席位」現況已成立，但原因是研究期沒有這條路，不是明文規定。

### 3.4 research-run 批次與 muse 選題

- 批：research-run:66-74。每批獨立 run 目錄（`<goal>`、`-b2`、`-b3`，:68）；上一批終驗登記並查帳才能 start 下一批。
- 第一關順序：muse 先派、判定標準後寫（:69）；prompt 只給使命、已知證據、限制、未解歧義與既有子題，不列自己的推導、不排序；muse 回來才選子題，凍結前逐條回應，prompt 另存 `g1-muse-prompt.md` 一起凍結。
- 候選三件事（:72）：解除哪個歧義、可執行的檢驗、不同結果改變哪個既存科學判讀。放下只有四種理由：超出範圍、未授權、已有失敗證據、缺資料；「比較不值得」只能排順序。
- 交付（:73）：工作時間達標；或無合格候選且再跑 muse 也提不出；或新批席位湊不齊。

### 3.5 會讓探索太早被鎖成正式 EXP 的條款

1. 範本預設帶「## 事前判別對照」節（exp:108 自述預設要跑旁證；ops:27 見節即剝奪降級資格）：照範本開的探索卡預設被當確認級候選。這是最強的早鎖機制。
2. exp:30 探針只能無結論；結果要被引用就得升格重做。缺少「探索結果可作候選假說來源、但不得回填確認性證據」的正式通道。
3. research-run:23 任何會被後續依賴的主張先過 review，預算三輪；探索結果一被依賴即進入預算與三關。
4. exp:36「開卡前答六問並載入 sle:rigor」：exploratory 已放寬為①②，但仍沒有「先跑再補記」路徑；Probe 是唯一免設計站的入口。
5. execution-and-delivery:21-29 票根六個觸發點、每次三行：不鎖定但拖慢探索。
6. exp:41 把降級與 change 的「已知風險」段耦合：反向保護，不是早鎖。

### 3.6 不可降級的科研保護（建議原樣保留）

- 預登記與凍結：exp:18、:42、:61、:107；research-run:38、:56（凍結檔被改標 post-hoc 且不可撤銷）。
- 不可回填：exp:31、:47、:106；ops:25；v1:49、:66。
- 保留測試只用一次：exp:105、stats.md:152-160。
- 負控制與基線：exp:43、stats.md:144。
- n 與多重比較：exp:44-45、stats.md:120-138。
- runs 全記、誠實記錄、讀產物才收卡：exp:19、:20、:93、:101-103。
- 不可判定只限一種：research-run:61。
- 預算用完後不得免審交卷：research-run:24。
- 審查席數、盲審、終驗：research-run:30-32、:40；direct-seat-v2:57-59、:72-78。
- 起跑單與先導：exp:76-87、execution-and-delivery:19。
- 來源分級（consolidate:113）、識別碼誠實（lit:15）。
- L1／L2／L3 分級，探索不得規避更嚴的既有三關：ops:25。

## 4. autopilot 與三模式（需求 3）

### 4.1 現狀

- autopilot 是離場託管，只有使用者顯式呼叫（:3），僅 Claude Code（:19）。邊界：不接 explore（:49）；待辦只來自 `tasks.md`（:26）；目標清單離場期間凍結（:41）；Git 依政策（:9、:70）；花錢計算只在簽好的條件式起跑單內（:45、:74）。
- research-goal 是第二條離場路徑：goal 交出後使用者不在場（research-run:78），岔路問雙臂、主代理拍板（:80），完成條件、無路可走、範圍型題交付都在固定句。
- 本批技能內看不到「模式」這個概念；互動模式只是 explore／plan 的預設行為。explore／plan／about 內是否有模式切換：unknown（未讀）。

### 4.2 對照

| 需求模式 | 現有對應 | 缺什麼 |
|---|---|---|
| 互動 | explore／plan／exp 預設走法 | 沒有名稱，也沒有宣告；「停下找使用者」散在各技能 |
| 半自主 | 沒有 | 使用者在場但 agent 在授權範圍內自主探索，只在科研 gate 或授權外才問；缺授權清單（哪些自決、哪些必問） |
| 全自主 | autopilot（plan／ship）加 research-goal 接收模式（研究） | 兩套各有停止規則、授權文字、岔路處理；autopilot 不能接 explore |

### 4.3 重疊與衝突

1. 兩套「使用者不在場」岔路處理（autopilot 第 3 節與 research-run:78-82），邏輯相同（採納哪方、依據、異議），重複正本。
2. 三套停止規則：autopilot:78（連續 3 輪無實質改善）、research-run:62（無路可走）、範圍型題 :73（交付條件）。單位不同（目標、路線、批）。
3. 授權文字不一致：見 2.13 第 7 點。
4. autopilot 寫死 provider：見 2.13 第 3 點。
5. autopilot 的「凍結目標清單」（:41）與自主探索（會產生新目標）互斥；若要自主探索，需要「探索預算與邊界」型授權，而非目標清單型。
6. 模式切換載體：現有載體是 goal 固定句、條件式起跑單、交接補充，皆文字，沒有機器可讀的模式授權紀錄。可借 `~/.sle/qualification/grants/`（使用者手簽、代理唯讀，ops:7，hooks/pre_tool_use_qualification_guard.py 擋寫入）的形式。是否適合：unknown（未讀該機制的程式）。

## 5. 摘要（最後 10 行）

1. 載入成本約 143.5 KB；開工常駐約 64 KB，goal 要求壓縮後重載。最大省位元組處是 research-run:45-59（約 6.4K 的帳本行為說明，應移 ref、確定性判斷交程式）與 ops:7（約 6K 事故敘述）。
2. 最強早鎖機制：範本預設帶「## 事前判別對照」節，加上 ops:27 剝奪降級資格，導致探索卡預設被當確認級。建議範本預設不帶、需要才加，並保留 ops:27 判準。
3. Probe 無結論通道太窄（exp:30）；缺「探索結果可引用為候選假說來源、不得回填確認證據」的明文通道。exp:47、ops:25 的不回填原則必須保留。
4. 重複正本：起跑單四份（exp:76-83、autopilot:45、research-goal:49、execution-and-delivery:19）、`${CLAUDE_PLUGIN_ROOT}` 說明四份、假說矩陣三份（exp:47、templates:70、ops:21）、三關摘要兩份、凍結兩處皆稱唯一正本。
5. 日誌式與硬編碼：ops:7、direct-seat-v2:89-94、consolidate 的 F099／F532／agentsview 路徑、lit 的 aero／PaddleOCR（與碩班專案規則衝突）、research-run:25 跨 repo 路徑，應歸檔或移出分發技能。
6. 三模式：互動無名稱、半自主不存在、全自主有兩套重疊機制。缺機器可讀的模式授權紀錄。起跑單政策分歧（autopilot 要簽、goal 自證）需使用者確認。
7. Scout 不計席位現況已成立（帳本只認 muse／review／drift），但研究期未規定可派 Scout，也未明文不入帳。
8. 不可降級保留見 3.6；v1 契約檔被 digest 鎖定，不得縮寫。
9. 可交程式：4000／1200 碼元驗長、EXP 編號、repro 四欄、hypothesis-check 寫檔順序、lit 對帳等式、council 必帶參數。
10. 前 5 個最值得改：(1) research-run:45-59 移 ref 並程式化；(2) 範本預設判別節早鎖；(3) 探索結果可引用不可回填通道；(4) 起跑單與授權文字合併單一正本；(5) 事故敘述歸檔、硬編碼路徑移出分發技能。未讀：council.md、ship、plan、review、rigor、explore 主檔、openspec spec、check_goal_ledger.py 全檔。
