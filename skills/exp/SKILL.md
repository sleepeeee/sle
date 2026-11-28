---
name: exp
description: 執行訓練／評估／數值實驗時可主動遵循 — 設計站六問→開卡→跑→收卡，一實驗一卡永不刪
argument-hint: '<想跑什麼（一句話描述實驗意圖）>'
---

# sle / exp — 實驗記錄

跑實驗像記帳：一個實驗一張卡，失敗的也留著，事後能誠實回頭查。工具型技能，不參與 ship 收尾守門；change 內（`/sle:ship` 遇到含訓練、評估、數值實驗的 task）與 ad-hoc 獨立呼叫（卡上 `change: ad-hoc`）共用這個入口。

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換）：plugin 根＝本 SKILL.md 所在目錄的上上層（本機即 `C:/sle`）；MUST NOT 把含未替換變數的命令原樣丟進 shell，先組出絕對路徑再執行。

前提：專案已 `/sle:init`。實驗目錄是 `.rsx/sle.lock` 的 `experiments_dir`，未設定時為專案根 `experiments/`，開第一張卡時才建。卡的格式見 `${CLAUDE_PLUGIN_ROOT}/templates/exp.md`。

## 原則

1. **一實驗一卡，永不刪。** 放棄的實驗標 `status: aborted`，不刪檔；卡就是帳，失敗的才最需要留。
2. **先想、先寫，再跑。** 開卡前過設計站；確認型（confirmatory）實驗把「怎樣算贏」寫成 prereg 並 commit 後才開跑，不然結果出來再定標準就不是確認。
3. **全部 run 都記（runs 全記）。** 只記好看的 seed 等於造假；沒答到問題的 run 也記，標「無效：原因」。
4. **沒讀到產物不准寫結果。** 背景任務送出不等於成功，讀了 `results/` 才收卡；要寫「全程無 OOM／NaN」這類否定，先對整個 log 搜過、記下搜了什麼與命中幾筆，沒搜就寫「尾段未見、未全檔查證」。
5. **樣本少就老實說。** n 不夠就降級成線索，說「比較好」要有對照；統計細節在 [references/stats.md](references/stats.md)。
6. **答完的卡不再改。** 要試新變體就開新卡，不回頭改舊卡。

## 0. 實驗目錄與探針

實驗目錄根只允許四類：`EXP-NN_<slug>/`、`probe-<slug>/`（`<slug>` 非空）、`shared/`、`README.md`；另豁免 `.gitkeep`／`.gitignore` 等版本控制檔。只管根目錄，`probe-<slug>/` 與 `shared/` 內部不掃描結構。`shared/` 放跨多個 EXP 或 probe 共用的執行程式與資料（harness、fixture、設定檔），先保持扁平。同一功能（建模型、量測、判定）要寫第二份前（開卡時先查 `shared/` 與 parent 卡有沒有），先把第一份複製進 `shared/`、用一個答案已知的案例測過（期望值不能來自被測程式；找不到這種案例就在卡上寫明未測），新實驗改用它；之後改 `shared/` 的程式就重跑那個案例。已收卡的實驗資料夾不動，舊結果靠卡上的 `repro.code_commit` 重現。

**`probe-<slug>/` 批次探針**：連續試探、敘事型除錯用的輕量容器，跳過設計站與 prereg，直接建 README（格式見範本）：第一行 `Trigger: ...`、第二行 `Status: active`。內部可自由放過程檔；同名 slug 不重開，新一批用新 slug。

- 探針不得承載同時具備 `primary_metric`、baseline 比較、支撐決策三特徵的確認性結論；出現就升級：Status 改 `promoted-to-EXP-<NN>`（`<NN>` 換成實際編號，不可留字面），新卡的目的或觀察寫「由 `probe-<slug>` 升級」，原探針不刪。
- 升級不豁免 prereg 先行：MUST NOT 把探針既有結果直接回填成新卡的確認性結果，要先 commit prereg、之後才寫結果，否則 `/sle:review` 判為時序倒置。
- `Reviewed`：Status 首次變 `concluded`／`promoted-to-EXP-<NN>` 時加 `Reviewed: no`；`/sle:ship`、`/sle:review` 確認沒有未升級的確認性宣稱後，由呼叫端主代理寫回 `yes`。`/sle:drift-hunt` 只列建議、plan 自動審查迴圈內也不寫，hunter 永遠只讀。`yes` 後視同封存，續添實質內容要開新 slug，訂正舊內容要先改回 `no`。

## 1. 設計站

開卡前回答六問，並載入 `sle:rigor`，寫出這個設計要排除的競爭解釋：

① 要回答什麼（一句、可偽證）② 變因（改什麼、量什麼、固定什麼）③ 對照（跟誰比）④ n（幾個 seed；n<3 只當線索）⑤ 混淆（切分、洩漏）⑥ 可行性（看不看得見、資源預算，見第 3 步「可偵測性」）

- **`mode: exploratory`**：①② 必答即可開跑，其餘有想到就填。
- **`mode: confirmatory`**：六問全答才開卡；缺任一項就明示降級成 exploratory（對話中說缺哪欄，補齊可升格），不默默降、也不強制中斷詢問；所屬 change 的 `tasks.md` 有「已知風險」段時只能開 exploratory。
- prereg 三欄（`primary_metric`、`success_threshold`、`stop_rule`）是問①③的結論落檔；`primary_metric` 要與同資料夾 `config.yaml` 一致。`success_threshold` 也寫明哪種結果算推翻、哪種算無定論；怎樣都會成功的設計沒有機會失敗，不能標 confirmatory。
- 問③基線：新 `primary_metric` 的第一張非 baseline 確認性卡之前，要有同 metric 且 `baseline: true`、`status: done` 的卡（至少 majority-class 或 random 這種基本對照）；沒有就標明「未與基線比較」。涉及機制或因果宣稱的確認性卡另設負控制（走相同流程、只在目標機制那步不啟動），baseline 不算負控制。
- 問④ n：宣稱顯著之前，先算該檢定在此 n 下的最小可能 p 值；成對 Wilcoxon 在 n≤5 不得宣稱雙尾顯著，改報兩組原始點列與逐 seed 成對差值（表與驗證指令在 stats.md）。
- 問④ 多重比較：同一輪檢定多個 metric 或設定，要寫明用哪種校正或為何不需要；「剛好一個 p<0.05」不算確認。
- 問⑤ 獨立單位：明寫處理施加在哪一層、獨立複製就在哪一層，「已申報切分」不能代替。
- **重要科學假說的確認性驗證或重要機制／因果驗證的事前判別**：看結果前，在此 EXP 卡或其引用的固定版本正式紀錄建立「假說 × 可觀測量」對照，列條件下各合理假說的預期方向／範圍或可判定條件、最具辨識力的觀測、反例與負控制、結果→決策。明列數值精度、噪聲、量測鏈、隨機與共同系統誤差、獨立單位、樣本數、檢定力及混淆；可信數值或模型未知就記 unknown，不得捏造。比較完整量測與分析設計；所有已規劃觀測的預測相同，或考慮完整誤差、獨立樣本數及檢定力仍無法區分時，記不可區分或重設計，MUST NOT 僅憑該設計的觀測宣稱已分辨，其他合格證據另行核實；共同觀測可在合格證據下同時支持多個假說相對第三解釋，但不能單靠它判其中一個優於另一個。探索後形成的預測只能標 exploratory；新的確認性實驗須在看其結果前另定判準，將對照及引用一起依既有 prereg 流程固定並 commit；固定版本引用只證明所指內容身分，commit 時間或順序本身不能證明執行者先前未看結果，須以可信來源核實每項預測的實際時序，缺證標 unknown，不能聲稱事前確認。卡被回答後的凍結範圍以 `openspec/specs/sle-exp/spec.md`「已回答的卡凍結」為唯一正本（列 `prereg` 三欄、同資料夾 `config.yaml`、結果欄，未列判別段），本檔不自加凍結欄位；看結果後改寫判別預測屬回填，由「探索後形成的預測只能標 exploratory、不回填」那條管。資料或判別能力未知時不宣稱已取得確認資格。選實驗時比較能否改變決策、資訊價值、可行性、成本、風險與剩餘不確定性；無可信模型不虛構資訊價值數字。保持已核准資源上限及更嚴的既有 gate；一般工程、只比較方法效能、未檢驗重要科學假說且不提出機制／因果主張的確認性實驗，及僅探索不因本條硬套矩陣；探索標籤不得豁免重要機制／因果主張適用的獨立查核與確認資格要求。
- 設計卡關或 GPU 成本高的大實驗，可手動 `/sle:muse` 補盲點。

## 2. 開卡

- **編號**：主代理串行分配，掃實驗目錄現有卡（含 `status: running`）取最大號加 1；背景 run 進行中不並行開第二張。
- 建 `EXP-NN_<slug>/`（`EXP-NN.md`＋`config.yaml`＋`results/`），照範本填必要欄。
- `change:` 填 change name，ad-hoc 填 `"ad-hoc"`；之後升級成正式 change 也 MUST NOT 改這欄、不移檔（它就是 ad-hoc 時期跑的）。ad-hoc 探索出訊號後，由使用者決定開正式 change，plan 引用探索卡 id，用確認型實驗坐實。
- 確認型缺 prereg 任一欄，依第 1 步降級，卡的 `mode` 同步改。

## 3. 跑

**變體落點**：卡與卡的差異要只看卡就能重建——落在進 git 的 `config.yaml`／程式碼，或把完整執行指令原樣抄進卡的「設定」段。MUST NOT 用環境變數前綴（`LR=3e-4 python train.py`）或沒抄進卡的臨時參數。換 entrypoint、框架、資料管線這種結構性改動是另一條實驗線，開新卡並在目的段寫明與舊線的關係。

**跑前 commit（確認型最先做）**：`git status` 該卡目錄與用到的 `shared/` 檔，未 clean 就先 `git add <卡目錄> <用到的 shared 檔> && git commit -m "exp: EXP-NN 開卡＋prereg" -- <卡目錄> <用到的 shared 檔>`（commit 以路徑限定範圍，避免連帶提交使用者已 staged 的其他檔），再開跑。探索型不必。這只能驗「卡與結果分屬不同 commit」，驗不了先填後跑本身；`/sle:review` 用 `git log --follow <卡>` 核對 commit 序。

**repro 四欄（跑的當下順手擷取）**：
```bash
git rev-parse HEAD                                  # → repro.code_commit
# data_version＋data_version_kind：四種 kind 與各自能證明什麼，正本在 templates/exp.md 的欄位註解，本檔不重寫
#   只有 per-file-sha256（逐檔內容雜湈，<1GB）可作可信內容校驗；synthetic-params 與 name-size-manifest 只是資料識別
pip freeze > results/env.txt                         # → repro.env_lock；另補一行 CUDA：有 nvidia-smi 用 `nvidia-smi --query-gpu=driver_version,cuda_version --format=csv,noheader`，無 GPU 記 "N/A"
# seeds：本次要跑的 seed 清單，先寫入 repro.seeds；之後要跟 baseline 成對比較就直接沿用 baseline 卡的 seeds 原值
```

### 可偵測性

進新訊號類型的實驗前先問「物理上看得見嗎」（SNR、Rose criterion 這類 sanity check）；通不過就寫 Finding 評估換路，不直接燒 GPU。

命中起跑單觸發條件的計算（不限訓練、含 ad-hoc）開跑前照正本判定：要簽的那種寫起跑單、跑先導、取得使用者點頭（原話記入起跑單；從 ship 呼叫時第 1 步只跑到先導）；免簽的那種跑先導自證、原始結論行寫進 log 即放行，不打斷使用者。正式開跑腳本先讀先導判定值，不合格就拒跑。起跑單正本是 `~/.agent-rules/shared/costly-run-preflight.md`；不存在時用下面的備援。已在 ship 閘門或條件式起跑單點過頭的不重問；ad-hoc 的起跑單放該 EXP 資料夾，要外部審查就改走 plan→ship。

**備援**（正本不存在時用）：
- 觸發：預計超過 1 小時、跨夜、花錢（不設金額下限）、或一次開多台／同時放多件長工作；< 1 小時且 < 1 點可只答第 1、3、4 題並標明「精簡版」。
- 六題，每題附數字、路徑或輸出摘錄，只寫「已完成」視同沒做：①這筆花費買到什麼、全部成功能不能回答問題，超過 1 小時另寫實際比較過的更省做法與排除理由（只寫「沒有」不算） ②最可能結果與三個最可能作廢原因、各由哪個檢查點提早抓到，最可能結果答不了問題就先改設計 ③判定程式驗過貼近門檻的好案例會過、壞案例會擋 ④縮小版跑到判定結論、讀了內容並貼原始結論行、說明它代表正式規模的哪些風險 ⑤誰在看、看什麼、何時停（進度看結果檔累計；速率掉到先導的幾分之一，原預估作廢、先診斷再重估） ⑥花費上限、估算依據與分批解鎖（先買一小段，合格再開下一批）。細節以正本為準。
- 條件式起跑單四欄（離場用）：工作、花費上限、停損、先導三區（明顯過／明顯不過／中間）。
- 拒跑：任一題答不出或不合格、原始結論行缺漏、要簽的那種沒有點頭（沉默、概括授權不算）、免簽的那種先導原文沒寫進 log、先導不合格，都不開跑。
- 開跑後：貼排程編號與下次檢查時間；預登記期間中途只看收斂、結構、資源；規則擋掉合理結果時停下攤證據；先導失敗不得跳過直接上正式規模。

先導規模壓在觸發門檻以下，用同一套設定與判定程式跑到判定程式吐出結論並貼原始結論行；只量速度、只跑前幾輪、只檢查輸出欄位都不算。用先導實測重估正式跑的時間，超過原估 50% 就停下重評：改參數續跑同一張卡，或放棄並標 `aborted`。

跑先導前先做**速度體檢**，不設時數上限的長跑尤其要做：量實際速度（每秒步數或樣本數）與硬體用量（GPU 使用率、顯存、用到幾個 CPU 核心），跟這台機器該有的速度比——例如訓練就拿掉資料讀取、反覆餵同一批，量純計算速度。GPU 使用率長期低於約 70%、或實際速度不到純計算速度的七成（參考值），代表設定在拖慢（資料讀取、batch 太小、跑到 CPU、太常評估或存檔），修好再跑先導；改到會影響結果的參數（如 batch size）要在卡上寫明。數字與判讀寫進卡的觀察欄。先導過了才為速度改設定，就重跑先導、以新結果為準。

### 背景長跑

- **log 是這張卡日後唯一可稽的現場。** 發出訓練指令時（不是改別人的腳本）順手包一層：開頭印一次執行身分（哪張卡、`repro.code_commit`、本次 seed、與 baseline 的關鍵參數差異），結尾印一行可 grep 的最終指標（如 `RESULT primary_metric=0.8123 seed=3 epochs=40`），預估超過十分鐘的另加週期性軌跡行。沒有結構化結果行就照樣從 log 讀出結果、記全 runs，不要使用者重跑，觀察欄註明「本次無結構化結果行」。
- 短實驗（約 10 分鐘內）在當前回合同步等完。長訓練用背景 Bash 發出，指令重導向 `> results/train.log 2>&1`，卡標 `status: running`，然後結束當前回合、釋放控制權，不阻塞乾等。
- 完成通知到達後，讀 `results/` 實際產物（結構化結果加 log 尾段，不全文讀入大 log）才收卡。MUST NOT 發出即視為成功、MUST NOT 沒讀 `results/` 就填結果。
- 觸發起跑單的長跑：釋放控制權前先排叫醒（`CronCreate`，跨 session 用 `durable: true`）或指定監控腳本，記在卡觀察欄；每次檢查照起跑單第 5 題，碰到停損就呼叫異質雙臂裁決（**先判斷難度再派，不要預設 normal**：碰設計取捨／跨多檔或跨模組／安全或資料遺失／上一輪被打回 → `hard`；單檔小改／文件／純確認事實 → `easy`；其餘 `normal`。額度政策由 `council.py --difficulty` 自己套（見 council.md「選難度」），不必先查額度。見 `skills/about/references/council.md`）並附原始輸出原文，不自行請示使用者。雲端或遠端計算改記工作編號，恢復時用它查狀態，MUST NOT 重送。
- **沒答到不算收卡。** 跑掛、指標沒記到、實際跑的不是卡上那個實驗（變體沒生效、只跑子集、換了資料），這次什麼都沒答到：卡維持 `running`，`runs` 記一筆「無效：原因」，修好重跑；反覆修不好就停下把失敗攤給使用者。
- session 中斷後，新 session 見 `status: running` 卡而背景任務已不在，讀 `results/` 判定：有完整產物就收卡，沒答到就照上一條處理。下次任何 sle 流程接觸實驗目錄時順手做，不設自動時限。
- 同一測試連兩次失敗、假設可能本身就錯時，停掉調參、列「假設 vs 實測」衝突表；MUST NOT 改測試或判準讓結果變綠。

## 4. 收卡

- **runs 全記**：`runs` 長度不得少於 `repro.seeds`，不得只記好看的子集。
- **結果報告**：mean±std 加 confidence 標籤——n<3 `tentative`、3≤n<5 `low`、n≥5 `standard`（DRL 類從嚴，n≥10）。同一份產出的 std 用同一個 `ddof` 並在卡上註明，預設 `ddof=1`。
- **誠實記錄**：失敗與異常照寫觀察欄，不憑直覺調參；引用新公式或量化 claim 要回第一手來源並主動列反例。
- **讀卡不讀大檔**：主代理讀卡本體的結論，不讀 `results/` 原始大檔；要稽核曲線或 checkpoint，checkout 對應 `repro.code_commit` 重跑，卡只記統計摘要。
- **保留測試**：確認型涉及反覆調參或搜尋時，dev 評估可反覆看，保留測試只在最終宣告勝出時用一次，不當搜尋訊號；dev 好、保留測試沒過是過擬合，照實記錄，不重跑到過關（細節見 stats.md）。
- **假設不回頭改**：MUST NOT 事後把假設改寫成更容易成立的說法來宣稱通過；要驗實質不同的假設就開新卡。
- **卡凍結**（本條是唯一正本，`templates/exp.md` 規則 1 指回這裡，兩處不得各列一份）：`status` 轉 `done`／`failed`／`aborted` 後，`prereg`、`config.yaml`、結果欄（`runs`／結果表／觀察）MUST NOT 再改；要試新變體開新卡。被回答前（含先導重評後改參數續跑）不受此限；`integrated_in` 回寫、`supports_findings`／`next` 引用回填、錯字訂正屬 metadata 例外。
- **機械旁證（收卡前跑）**：`hypothesis_refs`／`prereg_matrix_ref` 任一填過，**或**「## 事前判別對照」段還在，都要在收卡前跑一次 `python ${CLAUDE_PLUGIN_ROOT}/scripts/check_goal_ledger.py hypothesis-check --project <專案根> --exp <卡>`（`${CLAUDE_PLUGIN_ROOT}` 未替換時照本檔開頭的規定組出絕對路徑，不准把含未替換變數的命令原樣丟進 shell）。照範本開的卡預設就帶著該段，所以預設要跑；兩欄都留空**且**該段已刪才不必跑。順序是固定的：**先**在卡的觀察欄寫好一行 `機械旁證：見同資料夾 hypothesis-check.txt（收卡前跑）`，**然後**才跑檢查、把 stdout 原樣存進那個檔。跑完不得再回頭改卡——改過的卡與回報檔裡的 `exp_sha256` 對不上，綁定當場失效；要改卡就重跑檢查覆寫回報。回報檔的身份由它自己的 sha256 承載，不准抄進卡本體。exit 0／1／2 的語義正本在 `skills/research-run/references/hypothesis-lifecycle-ops.md`「契約資格核對」，本檔這句是摘抄、兩者不一致時以正本為準；這裡只留最容易被讀錯的一句：**2 不是合格也不是不合格**。判別段還是範本那段尖括號原文時會被當占位符擋下（exit 2），這是預期行為。它的正式呼叫者是帳本的**第四關**（`check_goal_ledger.py check` 逐張卡重驗，並比對你存下的回報檔）：exit 0 只代表機械旁證過，代表不了這張卡能放行——能不能放行由第四關連同回報是否存在、是否過期一起判。
- 收卡後 commit 該卡（`results/` gitignore、不進）。結果要畫成圖或放進報告時指向 `/sle:fig`。

抽查物證是卡 frontmatter 保留的 seeds／runs 原始值，加上卡本文註明的 `ddof`。

## 出口

卡、`config.yaml`、`results/` 都落在實驗目錄的 `EXP-NN_<slug>/`，卡本體進 git；收卡前跑過機械旁證的卡另有 `hypothesis-check.txt`（也進 git，是 `.txt` 所以不會被當成卡）。`/sle:ship` 收尾掃實驗目錄做彙整；`change: ad-hoc` 的卡由之後任一 change 的 ship 順手彙整一次，用 `integrated_in` 標記避免重複。
