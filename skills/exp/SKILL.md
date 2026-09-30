---
name: exp
description: 執行訓練／評估／數值實驗時可主動遵循 — 設計站六問→開卡→跑→收卡，一實驗一卡永不刪
argument-hint: '<想跑什麼（一句話描述實驗意圖）>'
---

# sle / exp — 實驗記錄（陪一個實驗走完一生）

> **工具型 skill**：獨立可呼叫、**不參與 ship 收尾守門**（同 muse/lit）。
> **兩用法一個入口**：change 內（`/sle:ship` 執行 task 含訓練/評估/數值實驗時以此慣例執行）＋ ad-hoc 獨立呼叫（探索性小實驗、不開 change、`change: ad-hoc`）。
> **EXP 卡 = 過程層**：可多、可失敗、**永不刪**——放棄的實驗改 `status: aborted`，不刪檔。
> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換，如 Codex 環境）：plugin 根 = 本 SKILL.md 所在目錄的上上層（`<plugin根>/skills/<name>/SKILL.md`）；本機安裝下即 `C:/sle`（分發到他機時以實際安裝根為準）。MUST NOT 把含未替換變數的命令原樣丟進 shell——先組出絕對路徑再執行。

> 前提：專案已 `/sle:init`（實驗目錄——`.rsx/sle.lock` 的 `experiments_dir`，未設定時為專案根 `experiments/`——`/sle:exp` 開第一張卡時 lazy 建，非 init 預建）。schema SSOT = `${CLAUDE_PLUGIN_ROOT}/templates/exp.md`。
> 哲學：ponytail + karpathy。誠實紅線走純紀律 A（零機械驗證器）、靠 SHALL 句 ＋ `/sle:review` 抽查兜底。繁中溝通、識別符英文。

## 0. 實驗目錄根目錄與資產分流

根目錄白名單固定為四類：`EXP-NN_<slug>/`、`probe-<slug>/`（`<slug>` 非空）、`shared/`、`README.md`；另豁免 `.gitkeep`／`.gitignore` 等版本控制工具鏈檔案。白名單只約束根目錄，`probe-<slug>/` 與 `shared/` 內部不掃描結構。

實驗目錄的 `shared/` 收容跨多個 EXP 或 probe 共用的執行程式碼（harness、runner、proxy 等）與資料（fixture、schema、設定檔）。先保持扁平，不預先切 `tools/`／`patches/`／`fixtures/` 子資料夾；量體確實需要時再分。

若判斷是 `probe-<slug>/` 批次探針，跳過下方六問設計站與 prereg 三欄，直接建立 README：第一行 `Trigger: ...`，第二行 `Status: active`。探針內部可自由保存過程檔；同名 slug 不可重開，須以新 slug 開新一批。Status 升級值中的 `<NN>` 是占位符，MUST 替換為實際 EXP 編號（如 `promoted-to-EXP-01`），不可留字面 `<NN>`。

探針不得承載同時具備明確 `primary_metric`、baseline 比較、支撐決策三特徵的 confirmatory 結論；命中即升級正式 EXP，將 Status 改為 `promoted-to-EXP-<NN>`，新卡目的或 notes 寫「由 `probe-<slug>` 升級」，原 probe 不刪。**升級不豁免 EXP 卡自己的 prereg 先行紀律**：MUST NOT 把探針既有的探索性結果直接回填當成 `EXP-NN.md` 的確認性結果，仍須先過設計站或至少走一輪獨立的 prereg commit、其後才寫入結果 commit，否則 `/sle:review` 會判 prereg/result 時序倒置為 Critical。`Reviewed` 在 Status 首次變為 `concluded`／`promoted-to-EXP-<NN>` 時加 `Reviewed: no`；`/sle:ship`、`/sle:review` 抽查確認乾淨或已升級後，由呼叫端主代理寫回 `Reviewed: yes`（ad-hoc `/sle:drift-hunt` 只列建議、MUST NOT 改檔；`/sle:plan` 自動審查迴圈內部呼叫本輪同樣 MUST NOT 寫回；hunter 永遠只讀）。`Reviewed: yes` 後視同封存，續添實質內容要新 slug；訂正舊內容須同步改回 `no`。


## 1. 設計站（六問，mode 分級）

開卡前 SHALL 過設計站：

過設計站時載入 `sle:rigor`，寫出這個設計要排除的競爭解釋。

① 要回答什麼（一句、可偽證形式）② 變因（改什麼／量什麼／固定什麼）③ 對照（跟誰比——基線落點）④ n（幾個 seed；n<3 只能當線索）⑤ 混淆（切分／洩漏）⑥ 可行性（可偵測性＋資源預算）。

> **問④ 先問一句：這個 n 撐得起你要用的判準嗎？** 要用任何檢定宣稱顯著之前，SHALL 先算**那個檢定在這個 n 下的最小可能 p 值**。這個下限**依檢定而定、不能互相套用**：無母數的成對 Wilcoxon signed-rank 只用差值的符號與秩，n 太小時排列數就不夠，最小可能 p 有硬下限；而有母數的成對 t 檢定吃差值的大小，效應夠大時 n=3 也能到 p≈3e-5（實測差值 `[10.0, 10.1, 10.2]`）。所以下面這張表**只適用於成對 Wilcoxon**：
>
> | n | 3 | 4 | 5 | 6 |
> |---|---|---|---|---|
> | 雙尾最小可能 p | 0.25 | 0.125 | 0.0625 | 0.03125 |
>
> 所以**用成對 Wilcoxon 時，n≤5 MUST NOT 以雙尾 p 值宣稱顯著**——那不是「沒達到」，是數學上不可能達到，跑完再發現等於白燒 GPU。改報**兩組各自的原始點列**（候選 `[88.2, 89.1, 86.5]`、baseline `[87.0, 87.5, 85.0]`）**加上逐 seed 的成對差值**（`Δ = [+1.2, +1.6, +1.5]`）——只給一組 `runs` 不算數，成對比較的資訊在差值裡。MUST NOT 只報 mean±std（n=3 的 std 本身極不穩定）。要用 p 值宣稱就把 n 提到 6 以上，或換一個不靠 α=0.05 的判準。
> **配對憑什麼成立**：逐 seed 差值 SHALL 以**相同的 seed 值**互相對應——候選卡與 baseline 卡的 `repro.seeds` SHALL 是同一組值（其餘隨機性由此被控制住）。**兩卡 seeds 不同就 MUST NOT 稱為「成對」**，只能各自報原始點列、不宣稱配對關係。按陣列順序硬湊出來的 Δ 表沒有統計意義。
> **換別的檢定就 SHALL 自己算那個檢定的下限**，MUST NOT 把這張表當成「所有檢定在小 n 都不能用」——有母數檢定換來的是分布假設，那些假設在 n=3 同樣無法檢驗，該質疑的是假設而不是搬錯一張表。
> 驗證指令（表上的數字都出自這一行，換檢定就改這一行自己重算）：`python -c "from scipy.stats import wilcoxon; import numpy as np; print([wilcoxon(np.arange(1.,n+1.), alternative='two-sided', method='exact').pvalue for n in range(3,7)])"`

> **問④再加一件事：同一輪同時檢定多個 metric 或多組設定時的多重比較校正。** `mode: confirmatory` 的卡若在同一輪對多個 metric 或多組設定各跑一次顯著性檢定（例如 5 個下游任務各測一次），SHALL 明寫用了什麼多重比較校正（Bonferroni、Benjamini-Hochberg FDR 等）或說明為何不需要（例如只有一個預先鎖定的 primary metric、其餘為 exploratory 陳述）。MUST NOT 讓「多個檢定裡剛好有一個 p<0.05」被直接寫成「確認顯著」——那是假陽性率隨檢定數上升的必然結果，不是訊號。

> **問⑤ 先問一句：算 n 的時候，一個獨立單位是什麼？** SHALL 明寫獨立單位（晶圓／批次／樣本／小圖）。**處理施加在哪個層級，獨立複製就在哪個層級**——一片晶圓切出的 500 個小圖，若前處理是施加在整片晶圓上，n 是 1 不是 500。拿 500 去算顯著性會得到憑空長出來的信心（假複製）。
> 這跟既有的「切分策略申報」是**兩個不同的錯**：那條管洩漏（同一片同時進 train 與 test），本條管**假 n**（把非獨立的重複量測當成獨立樣本）。**MUST NOT 以「已申報 by-wafer 切分」代替本問**——切分對了，n 照樣可能算錯一個數量級。

> **問③ 分清基線與負控制**：基線（baseline）答的是「效能贏過誰」；負控制答的是「怎麼排除不是目標機制造成的訊號」，兩者是不同問題。`mode: confirmatory` 的卡若涉及機制或因果宣稱，SHALL 額外明確負控制設計——走過與處理組相同的流程、只在目標機制那一步刻意不啟動；MUST NOT 把既有的 `baseline: true` 卡直接當成已經做過負控制。

- **`mode: exploratory`**：①② 必過即可開跑，③-⑥ 有想到就填、不強制。
- **`mode: confirmatory`**：六問全過才開卡；缺任一 → **明示降級** exploratory（對話中告知缺哪欄、補齊可升格——非 silent 降、亦非強制中斷詢問）。
- prereg 三欄（`primary_metric` / `success_threshold` / `stop_rule`）＝問①③的設計結論落檔，不是與設計脫節的額外填表義務。
- **可偵測性自問**（問⑥前置）：進新訊號類型的實驗前先問「物理上看得見嗎」（SNR / Rose criterion 類 sanity check）；不通過 → 寫 Finding 評估 pivot、MUST NOT 直接燒 GPU。
- 設計卡關或高 GPU 成本的大實驗 → hint 手動 `/sle:muse` 補盲點（純選用、不改本流程）。

## 2. 開卡

- **編號**：主代理**串行分配**——掃實驗目錄現有卡（含 `status: running` 者）取最大號 +1；背景 run 進行中 MUST NOT 並行開第二張卡搶號。
- 建實驗目錄下的 `EXP-NN_<slug>/`（`EXP-NN.md` + `config.yaml` + `results/`）；照 `${CLAUDE_PLUGIN_ROOT}/templates/exp.md` 填必要欄。
- **血緣 `parent:`**：這張卡延續哪張卡的結論就填那張的 id；該實驗線的第一張（通常 `baseline: true`）與 ad-hoc 單張隨手實驗留空。判準一句——說得出「這張建立在那張的結論之上」→ 那張就是 `parent`；說不出、兩張只是同一個問題的不同答案 → 兩張**同 `parent`**、彼此是兄弟。
- **有贏家就往下接**：一輪＝同 `parent` 的那幾張（同一個決策的互斥選項）。某一輪已經出現 `decision: promote` 的贏家後，下一輪 SHALL 掛在那張贏家底下，**MUST NOT 跳過它、把 `parent` 指回更早的根卡**——那等於白跑上一輪。若一輪跑完真的沒有贏家可 promote，SHALL 在卡的觀察欄寫明為什麼（都沒過門檻／彼此無差異），MUST NOT 靠一直開兄弟卡把這件事拖著。
  **一輪可以很寬**：消融實驗、超參數網格、多模型平行比對，本來就是同一個決策下的一整排兄弟，全部同 `parent` 完全正確，**MUST NOT 為了讓樹看起來有深度而硬把互不相依的實驗掛成父子**——假血緣比扁平更糟。
- `change:` 欄語意：change 內執行填 change name；ad-hoc 填 `"ad-hoc"`——**升級為正式 change 後此欄 MUST NOT 改**（歷史誠實：它就是 ad-hoc 時期跑的；不移檔，與永不刪原則一致，見下「升級路徑」）。
- confirmatory 缺 prereg 任一欄 → 依第 1 步規則自動降級 exploratory、卡 `mode` 同步改。

## 3. 跑

> **變體落點（開跑前先確認）**：卡與卡的差異 SHALL 全部可以只看卡就重建——落在進 git 的 `config.yaml`／程式碼，或**把完整執行指令原樣抄進卡的「設定」段**（argparse 型專案用 `python train.py --lr 3e-4` 這種顯式參數傳超參，是可以的，抄進去就行）。MUST NOT 用環境變數前綴（`LR=3e-4 python train.py`）或任何沒被抄進卡的臨時參數——那個值不在 `repro.code_commit`、不在 `config.yaml`、也不在卡上，這張卡重現不了、跟兄弟卡也不能比，等於架空 repro 四欄。至於換 entrypoint、換框架、換資料管線這種結構性改動，那是換了一條實驗線：開新的根卡（`parent` 留空）、目的段寫明與舊線的關係，MUST NOT 在既有樹中途悄悄換掉。

### ① 跑前 commit 檢查（confirmatory 卡 SHALL 最先做——放在本步驟開頭顯眼位置，防埋在中間被注意力漏掉）

`mode: confirmatory` 的卡：`git status` 該卡目錄，未 clean → 先 `git add <卡目錄> && git commit -m "exp: EXP-NN 開卡＋prereg" -- <卡目錄>`（**commit SHALL 以路徑限定範圍**、防誤把 user 已 staged 的其他檔一併提交）再啟動實驗。exploratory 卡無此要求。

> 此檢查機械與紀律都只能驗「卡與結果分屬不同 commit」，驗不了「先填後跑」本身是否被繞（開卡＋結果一起 commit 時時序證據即失效）——此限制明寫在此，不假裝防禦完美。`/sle:review` 抽查配套查法：`git log --follow <卡>` 核對 commit 序。

### ② repro 四欄自動擷取（AI 跑實驗當下順手做，人零成本；零新腳本，四條現成指令）

```bash
git rev-parse HEAD                                  # → repro.code_commit
# data_version：合成 = hash(生成參數+seed)；真實 <1GB = 逐檔 sha256 聚合；≥1GB = 檔名+size manifest hash
pip freeze > results/env.txt                         # → repro.env_lock；另補一行 CUDA 版本：有 nvidia-smi 則 `nvidia-smi --query-gpu=driver_version,cuda_version --format=csv,noheader`，無 GPU（CPU-only 實驗）則記 "N/A"
# seeds：本次計畫要跑的 seed 清單，先寫入卡 repro.seeds
# 這張卡之後要跟 baseline 做成對比較 → SHALL 直接沿用 baseline 卡的 repro.seeds 原值（同一組 seed 才配得起來）
```

### ③ 可偵測性 / 資源前置檢查（E10）

命中起跑單觸發條件的計算（不限訓練、含 ad-hoc 實驗）開跑前 SHALL 寫起跑單、跑先導、取得使用者點頭（原話記入起跑單；從 ship 呼叫時第 1 步只跑到先導），正式開跑腳本先讀先導判定值、不合格就拒跑。起跑單（正本 `~/.agent-rules/shared/costly-run-preflight.md`；不存在時用 `/sle:exp` 可偵測性段的備援）。已在 ship 閘門或條件式起跑單點過頭的不重問；ad-hoc 的起跑單放該 EXP 資料夾，要外部審查就改走 plan→ship。

**備援**（正本不存在時用）：
- 觸發：預計超過 1 小時、跨夜、花錢（不設金額下限）、或一次開多台／同時放多件長工作；< 1 小時且 < 1 點可只答第 1、3、4 題並標明「精簡版」。
- 六題，每題附數字、路徑或輸出摘錄，只寫「已完成」視同沒做：①這筆花費買到什麼、全部成功能不能回答問題 ②最可能結果與三個最可能作廢原因、各由哪個檢查點提早抓到，最可能結果答不了問題就先改設計 ③判定程式驗過貼近門檻的好案例會過、壞案例會擋 ④縮小版跑到判定結論、讀了內容並貼原始結論行、說明它代表正式規模的哪些風險 ⑤誰在看、看什麼、何時停 ⑥花費上限、估算依據與分批解鎖（先買一小段，合格再開下一批）。細節以正本為準。
- 條件式起跑單四欄（離場用）：工作、花費上限、停損、先導三區（明顯過／明顯不過／中間）。
- 拒跑：任一題答不出或不合格、原始結論行缺漏、沒有點頭（沉默、概括授權不算）、先導不合格 → 不開跑。
- 開跑後：貼排程編號與下次檢查時間；預登記期間中途只看收斂／結構／資源；規則擋掉合理結果時停下攤證據；先導失敗不得跳過直接上正式規模。

冒煙（先導）規模 SHALL 壓在觸發門檻以下，用同一套設定與判定程式跑到判定程式吐出結論並貼原始結論行；只量速度、只跑前幾輪、只檢查輸出欄位不算。以冒煙實測重估正式跑的時間，超過原估 **50%** SHALL 停下重評（不硬跑到底，對齊全域資源感知規則）——卡標 `status: interrupted`、觀察欄記「smoke 量測顯示原估算偏低，需重新評估參數/資源預算」；重評後決定改參數重跑（沿用同卡續跑）或改方向放棄（改標 `aborted`）。

### ④ 背景生命週期（通知驅動收卡，非阻塞乾等）

> **log 要印什麼才算證據**：`results/train.log` 是這張卡日後唯一可稽的現場。**發出訓練指令時**（不是改別人的訓練腳本）SHALL 順手包一層：開頭 echo 一次執行身分——哪張 EXP 卡、`repro.code_commit`、本次 seed、與 baseline 的關鍵參數差異；結尾 echo 一行可 grep 的結構化最終指標（例如 `RESULT primary_metric=0.8123 seed=3 epochs=40`）；預估超過十分鐘的訓練另 SHALL 有週期性軌跡行（每 N step 一行），不能只有最後一個數字。
> **這是啟動時的包裝慣例，不是收卡的放行條件。** 用現成開源腳本、log 只有 `Validation mAP: 0.85` 這種自由格式時：照樣從 log 讀出結果填進 `runs`（**runs 全記紅線優先**，MUST NOT 因為格式不合就少記一筆，更 MUST NOT 叫使用者把跑了幾小時的訓練重跑一次），只在觀察欄照實寫一行「本次無結構化結果行，結果由人工判讀尾段」當作這張卡的已知弱點。下一張卡再把包裝補上。

- **短實驗**（≤10 分鐘級）：當前回合同步等待完成即可。
- **長訓練**：背景 Bash 發出（訓練指令 SHALL 重導向 `> results/train.log 2>&1`——防完成時大量 stdout 灌爆對話）→ **task_id 記入卡 frontmatter**（多實驗並行時對應完成通知用）→ 卡標 `status: running` → **結束當前回合、釋放控制權**（不阻塞乾等——工具等待有 10 分鐘級上限，且阻塞期間 user 無法互動；`TaskOutput(block=true)` 只適合 review 那種分鐘級場景，訓練場景硬等會撐不住）。
- **完成通知**＝執行環境的背景任務完成通知（Claude Code harness 內建、任務結束自動送達，非新機制）；通知到達 SHALL 讀 `results/` 實際產物（結構化結果＋log 尾段，MUST NOT 全文讀入大 log）**才**收卡。**MUST NOT 發出即視為成功、MUST NOT 未讀 results/ 就填結果。**
- **觸發起跑單的長跑**：釋放控制權之前 SHALL 排叫醒（`CronCreate`；跨 session 用 `durable: true`）或指定監控腳本，並記入卡觀察欄；`ScheduleWakeup` 只供 `/loop`；完成通知不是唯一觀察點。每次檢查照起跑單第 5 題、結果寫進觀察欄，碰到停損就停止並找使用者。雲端或遠端計算改記工作編號（取代 task_id），恢復時用它查狀態、MUST NOT 重送。
- OOM／中斷 → `status: interrupted`（checkpoint 續跑）；放棄 → `aborted`。
- **session 中斷恢復**：新 session 見 `status: running` 卡而對應背景任務已不在 → 讀 `results/` 現況判定（有完整產物 → 收卡；無或半套 → 標 `interrupted` 待裁定，`results/` 檔案 mtime 陳舊度作輔助判據）；MUST NOT 讓 running 卡永久懸置——觸發時機＝下次任何 sle 流程接觸實驗目錄時順手處理（無 daemon、不設自動時限）。

### ⑤ FAIL→PAUSE 沿用（`ship.md` 既有機制，禁 fake green）

同一測試連兩次失敗且假設可能本身就錯 → 停掉調參 loop、列「假設 vs 實測」衝突表、派子代理多角度驗證（理論／參考實作／替代策略）。**禁 fake green**：MUST NOT 改測試／改判準讓結果變綠。

## 4. 收卡

- **runs 全記紅線（禁挑 seed）**：卡 SHALL 記錄全部 run（`runs` 長度 ≥ `repro.seeds` 長度）；MUST NOT 只記結果好看的子集。
- **結果報告**：mean±std ＋ confidence 標籤（n<3 → `tentative`；3≤n<5 → `low`；n≥5 → `standard`；DRL 類從嚴 n≥10）。寫下 std 之前先確認用的是哪個 `ddof`，見下一條。
- **變異定義要一致、而且寫出來**：同一份產出（同一張卡、同一份報告、同一篇論文的同一張表）裡所有標準差 SHALL 用**同一個 `ddof`**，並在卡上註明用的是哪一個。母體標準差（`ddof=0`，`numpy.std` 的預設）與樣本標準差（`ddof=1`）在小 n 下差距很大，混用會系統性偏差、而且**不會有任何報錯**。科學報告預設用**樣本標準差（`ddof=1`）**——它才是變異的無偏估計；特別注意 `numpy.std` 預設是 `ddof=0`、`pandas.std` 預設是 `ddof=1`，同一份分析混用兩個函式就會混到兩種定義。這條的實測案例（同一篇論文的手算與表格混用、n=5 低估變異約 10-13%）記在本次 change 的 ADR，不在此重述。
- **誠實記錄**：失敗與異常照寫觀察欄；訓練失敗走 **debug 5 步**（dataset→比值→collapse→物理對齊→prior work），MUST NOT 直覺調參。
- **三層驗證**（E5）：引用新公式或量化 claim → 第一手來源 → ≥2 獨立交叉 → 主動列反例證偽。
- **G2 上下文紀律**：主代理讀卡本體結論，MUST NOT 讀 `results/` 原始大檔；日後要稽核曲線／checkpoint 細節 → checkout 對應 `repro.code_commit` 重跑，卡本身只記統計摘要。
- **截斷不是不存在**：只讀尾段正是上一條的要求，所以「那段裡沒看到」MUST NOT 當成「沒發生」的證據。要在卡上寫「全程無 OOM／無 NaN／未 collapse」這類否定斷言，SHALL 先對整檔針對性搜尋（如 `grep -c "OOM\|NaN" results/train.log`）並在觀察欄記下查了什麼、命中幾筆；沒查就照實寫「尾段未見、未全檔查證」。
- **先問這次答到了沒**：跑掛、指標根本沒記到、變體其實沒生效 → 這次 run **什麼都沒答到**，不是收卡：卡標 `status: interrupted`、在觀察欄**追加一行帶序號的記錄**（`repair #1：<為什麼沒答到>`），修好重跑。判斷「這是第幾次」SHALL 先讀觀察欄既有的 `repair #` 行、不靠記憶（跨 session、跨天的背景訓練很常見）；**同一張卡累到 `repair #2` 還是沒答到，SHALL 停下把兩次失敗攤給 user 裁定**，MUST NOT 自行發動第三次。
  沒答到的 run **仍然 SHALL 記進 `runs`** 並標「無效：<原因>」——runs 全記紅線不因「這次不算數」而豁免，MUST NOT 用「變體沒生效」當理由把不利的 run 從清單裡拿掉。
- **保留測試集與假設鎖定**：`mode: confirmatory` 涉及調參或搜尋（反覆調超參數、架構變體、prompt 措辭去提升某個 metric）時，SHALL 區分 **dev 評估**（過程中可反覆查看、用來決定下一步）與**保留測試評估**（只在最終合併/宣告勝出時用一次，MUST NOT 在調參過程中被查看或當搜尋訊號）。dev 表現好、保留測試沒過關，不是「還沒調好」，是訊號被搜尋過程利用（過擬合到 dev）——SHALL 誠實記錄這個落差，MUST NOT 隱藏或重跑保留測試直到過關。
  這不新增任何超越既有機制的重跑許可：「指標卡住不動」若導致 run 完全沒答到（跑掛、沒記到、變體沒生效），走上面的 `repair #N`；run 本身有效但指標不支持假設或不如預期，不適用 `repair`，SHALL 依下面的三選一正常收卡，要試下一個設定 SHALL 開新卡走 `parent` 血緣，MUST NOT 把「指標卡住、想換個設定」當「無效 run」對已回答的卡發動 `repair`（違反下面的卡凍結）。執行者 MUST NOT 在同一張卡的觀察欄事後把假設改寫成一個更容易成立的說法、藉此宣稱原假設驗證通過；假設不成立時 MUST NOT 填 `promote`——依後續意圖填 `stop`（終止這條線或另起新線）或 `refill`（同一輪嘗試替代假設），真的要驗證一個實質不同的假設 SHALL 開新卡並以 `parent` 記錄血緣。
- **決策三選一（填 `decision` 欄）**：`status` 轉 `done`／`failed`／`aborted` 任一都 SHALL 填 `decision`（放棄的卡填 `stop`——**MUST NOT 靠標 `aborted` 跳過決策與上面的修復上限**），三選一——
  - `promote`：這張明顯勝出 → 它成為下一輪的 `parent`（下一輪的新卡 `parent` 填它）。
  - `refill`：答到了但沒有明顯贏家 → 開同 `parent` 的下一張兄弟卡，試這個決策的另一個選項。
  - `stop`：達到 `prereg.success_threshold`、觸發 `stop_rule`、同一輪連三次沒進展，或這張卡本來就沒有後續延續意圖（隨手單張實驗屬此）→ 停，結論收進 Finding。
- **卡凍結**：`status` 轉 `done`／`failed`／`aborted` 後，`prereg`／`config.yaml`／結果欄 MUST NOT 再改——要試新變體 SHALL 開 child 卡（`parent` 指向它）。被回答**前**（含 `interrupted` 續跑、E10 重評後改參數）不受此限；`integrated_in` 回寫、引用回填、錯字訂正屬 metadata 例外。
- 收卡後 **commit 該卡**（更新落 git；`results/` 本身 gitignore、不進）。

## 三紅線（SHALL、純紀律 A——零機械驗證器，`/sle:review` 抽查兜底）

1. **runs 全記**：記錄 runs 數 SHALL ≥ 用過 seeds 數（禁挑 seed）。
2. **prereg 先行**：`mode: confirmatory` SHALL 開卡時填齊三欄（防事後補標準）；時序證據見第 3 步①「跑前 commit 檢查」。
3. **baseline 強制**：新 `primary_metric` 的**第一個非-baseline 的**（此「非-baseline 的」限定防自我阻擋遞迴——`baseline: true` 的卡自身不受此檢查）confirmatory EXP 前 SHALL 存在 `baseline: true` 且 `status: done` 的同 metric EXP（至少 trivial 基線：majority-class 或 random；建議另含一個傳統方法）；無 baseline 的效果宣稱 SHALL 標明「未與基線比較」。

抽查物證＝卡 frontmatter 保留 seeds/runs 原始值，**加上卡本體註明的 `ddof`**（在卡文，不在 frontmatter）；`/sle:review` 具體查法見 `skills/review/SKILL.md` 與 `sle-exp` spec 的「review 實驗抽查」段。**翻案條件**：dogfood 或日常實證 AI 漏記／作弊 → 加回機械單卡自驗（否決過的 B-2 方案，30-50 行）。

## 升級路徑（ad-hoc → 正式 change）

探索卡出訊號 → **user 決策**開正式 change、plan 引用探索卡 id 當動機、confirmatory 實驗坐實原假設；原探索卡 **MUST NOT** 改 `change:` 欄（歷史誠實）、不移檔（與永不刪原則一致）。

## 出口

- 卡 ＋ `config.yaml` ＋（如有）`results/` 落實驗目錄的 `EXP-NN_<slug>/`；卡本體 commit 入 git（`results/` gitignore）。
- `/sle:ship` 收尾會掃實驗目錄做死路彙整＋升級評估＋比較摘要表（見 `ship.md`）；`change: ad-hoc` 的卡由之後任一 change 的 ship 順手蓋棺一次（`integrated_in` 幂等標記）。
- **收卡後提示下一步**：結果需要畫成圖或放進報告／知識卡時，SHALL 指向 `/sle:fig`；不需要視覺化的卡收完即結束，不強迫接續。
