---
name: research-run
description: 執行 research-goal 的研究時載入——SLE 路由、審查輪次、票根與建卡細則
---

# sle / research-run — 研究執行

接手研究任務單的一方照這份做。長跑會遇到對話壓縮，所以每條規則只寫一次、壞了就重載。`${CLAUDE_PLUGIN_ROOT}` 未替換時先組絕對路徑（見 [council.md](../about/references/council.md)「派發卡」第 8 點）。

## 何時載入、誰優先

- 開工、每題開工、對話壓縮或中斷恢復後，與 `sle:rigor` 一起用 Skill 載入；任一載入失敗就 PAUSE 回報。中斷恢復另跑 `sle_recovery.py resume` 與 `check_goal_ledger.py gap-plan` 重建狀態（`UNKNOWN` 不算完成，局部 `HARD_BLOCKED` 只停受影響範圍，見 [council.md](../about/references/council.md) 恢復段），不憑記憶補規則。
- 適用研究 goal 的接收者，以及在本對話直接做研究的人；一般開發任務誤載入時忽略。
- 與 goal 衝突時，goal 的授權、禁令、題目、完成條件優先；本技能不擴張 goal 沒核准的範圍。goal 禁用外部審查臂，該題結論標 exploratory 並註明無法取得審查。

## 核心原則

1. **先懂再做。** 先弄清使命、既有知識與證據、哪個未知是承重的，再選下一步。
2. **方法自由。** 選資訊量最大的方法：推導、證明、文獻、既有資料分析、反例、數值試算、模型比較或實驗都行。不必先開 probe，不必每條路都開 change 或 EXP 卡；純推導、純文獻的交付不需要 EXP 卡，不得為了過帳本造卡、搬檔或改名。
3. **探索和正式驗證分開。** 低風險探索、文獻查閱、既有資料分析不走三關。只有會被依賴、或要宣稱確認性的主張，才走三關、預登記與獨立驗證。探索結果標 exploratory＋原始證據路徑，MUST NOT 回填成確認證據。
4. **輪數有上限。** 設計關最多政策 plan 值（預設 3）輪，結論關最多政策 ship 值（預設 2）輪，全席 `PROCEED` 就提前結束。語意只看 [policy.md](../about/references/policy.md)「審查輪數的唯一語意」。
5. **底線不放寬。** 證據資格、預登記、凍結判準、goal 授權與安全硬停，任何情況都不放寬。
6. **關路線，不關題。** 失敗或正式資格失效只關閉那條路線，換實質不同的路線續攻。
7. **終驗只核對。** 終驗核對既定四項，FAIL 最多重驗一次，不開新審查輪。
8. **壓縮後重載。** 重載本技能，從 log 與帳本讀狀態，不靠記憶。

## 審查與路線關閉

1. **主張被依賴前先過 review。** 會被後續工作或他題依賴的主張，先跑 `/sle:review`，所有要求席位 `PROCEED` 且無未處置 blocking finding 才可用。`USER_FOCUS` 寫明審的是科研主張：量綱與邊界、機制到觀測量的映射、樣品 identity 與獨立 n、不確定度與統計規則、確認性資格、負控制資格、競爭假設有沒有被公平檢驗；要求審查者實讀原始證據。沒帶這些的 `PROCEED` 不能放行科研結論。主代理每席至少抽 1 條 finding，親自 `grep -n` 回原文；finding 的實證分類依目標專案的審查判別紀錄（有就讀，沒有就以原文為準）。
2. **三關，每關做完才往下。** 「題目原文＋各關已用輪數」寫進 log 固定位置，開題先讀；一輪同時審幾題就各題都記一輪；拆子題、改名、重開 invocation 都不重置（範圍型題命題不同的子題各自計）。

   下表的 **N** 是這本帳本鎖定的席數：新帳本來自 `research.min_seats`（1–3），沒標註的舊帳本是 2；以帳本為準，不自己猜：v2 看 `gap-plan` 的 `stage_gaps`（設計關是 `required_seats_per_kind`，結論與收尾是各自的 `required_seats`；終驗那列固定 1 次，不是席數）；v1 看 `check` 輸出的「x／N 席」。

   | 關 | 時點 | muse | review | drift-hunt |
   |---|---|---|---|---|
   | 一、設計 | 判定標準寫好，凍結與開跑前 | N 席，凍結前完成 | N 席，凍結前完成；審題目與判定標準；上限＝plan 值，有採納修改才下一輪、只驗改處 | N 席，凍結前完成；1 輪 |
   | 二、結論 | 結果出來、被依賴或寫卡前 | 不必派（假設或方法實質改動才再派 1 次，全程 ≤2） | N 席，派在凍結後；審結論有沒有超過證據、有沒有別的解釋；上限＝ship 值，有採納修改才下一輪、專驗修法 | 不必派（整份計畫重寫時補 1 輪） |
   | 三、收尾 | 卡片與文件寫完、交付前 | 不必派 | 不再派；改派終驗 | N 席，在第二關 N 席都完成後；帶第二關最後一輪的 `--round`，不另開一輪 |

   - 帳本按「關」計席：每關每個動作 N 席、不逐題，muse／review／drift_hunt 各自計數。表中輪數是上限，不是席位下限；標「不必派」的缺了不判 FAIL。
   - 第一關 review 處置完才凍結，凍結後才開跑。凍結檔不改，要修就另存新版並標 post-hoc。沒有判定標準的題（文獻、推導），在第一次出數字或寫卡前凍結「要回答什麼、什麼算數」的計畫檔。
   - 逐條回覆表 `<run>/dispositions.md`：每條 finding 一行，寫來源席位與輪次、題號、採納或否決、改在哪（file:line）或否決理由。
   - muse 只給角度、不放行；帶本 run 的 `--change` 時算在當前階段的輪裡。輪數用完後 muse 只當線索，不得據以改定稿結論。
   - v2 起帳、派席和補位依 [研究派席順序](references/direct-seat-v2.md)，第一關 Muse 只審中立發想問題。依 [council.md](../about/references/council.md) 處理失敗並登記。額度牆不原樣重跑，降級不得降低 N，席數不足不能往下。
3. **輪數用完。** 不再開輪。已審過但未收斂的結果寫進已知風險，以 exploratory 結論收尾（verdict 照結果方向填，exploratory 是資格標籤）。之後才開始的新路線可以做，但只算未審探索：寫進 work log、標 exploratory（未審），不算結論、不輸出結果區塊、不被他題依賴、不得改在他題名下重新送審；跑完以「無審查額度、無法放行」關閉，該題保持未完成（範圍型題以子題為單位）。這條防的是燒完額度換免審交卷。審查臂常報 Critical，「零 Critical」不是停止條件；收斂由主代理逐條判「新的、成立的、會改結論的」。
4. **終驗**（第三關最後一步）。收尾 drift-hunt 處置完後，派一個沒寫過結論的全新 context 子代理（優先 `verifier`，不得用 fork），給它逐條回覆表、交付檔與原始輸出路徑，要它：①逐條確認採納的 finding 真的照寫的改了；②逐條拿交付檔數字對原始輸出；③列出外部臂沒審過的新宣稱；④對照 run log 自報輪數與 `council/log.*.jsonl` 事件數，對不上寫「無法驗證」。終驗只登記不判定，不算一輪。FAIL 就修完重驗，**最多重驗一次**；仍 FAIL 就把對不上的項目寫進 `<run>/known-risks.md`、相關主張不算確認性，照常收尾。有沒審過的新宣稱，刪出交付檔、移到 work log 標未審後再終驗，不另開審查輪。登記 PASS 後交付檔不再改，之後的發現只寫 `known-risks.md`。登記命令與之後的漂移檢查見 [ledger-ops.md](references/ledger-ops.md)。
5. **正式資格失效就關閉這條正式路線。** 觸發（任一）：第一關輪數用完仍有 blocking finding 沒被之後的合格席重審；`freeze` 被拒，且 `pre-freeze`／`gap-plan` 顯示剩餘輪數內補不齊（`RECOVERABLE` 這類可修缺口先照 `next_legal_operations` 修，不算失效）；需要的席位走完降級階梯仍湊不齊。關閉時把 `gap-plan` 與理由寫進 work log，當下 `check --save` 存 `check-NN.txt`；之後不再派這條路線的第二、三關與終驗，它的 LEDGER FAIL 是預期的，收尾貼這份檔。已產出的結果拿不到 confirmatory 資格。MUST NOT 換名、重開相同命題、事後凍結或補造紀錄取得資格。v2 帳要在同一 goal 開下一批，照 [direct-seat-v2.md](references/direct-seat-v2.md) 的 `close-incomplete`／`successor-admit`；未取得收據不開後繼批。先查 `gap-plan` 的 `design_recovery`，局部未知只停受影響路線，其他獨立題依自身資格繼續。
6. **審查帳用工具蓋章。** `check_goal_ledger.py` 只讀 council log 與自己的凍結紀錄，接收者自己寫的字不算。席位只認 council.py／direct seat 的 muse／review／drift-hunt；Scout 與原生角色（prior-art、lit-scout、falsifier、knowledge）的回程是線索，不計席。登記、凍結、補位、查帳前讀 [ledger-ops.md](references/ledger-ops.md)；v2 帳各類席位見 [direct-seat-v2.md](references/direct-seat-v2.md)。已關閉的路線不必單獨送審。
7. **做不到只關閉那條路線，不結束該題。** 失敗、先導不過、需授權、科學停損都一樣：記進 work log——跑了什麼、原始輸出在哪、為什麼關、關掉的範圍——再換實質不同的假設或方法續攻，只換參數不算。選路線看它解除哪個承重歧義，MUST NOT 以「容易過關」為理由。不設路線數上限。「卡點」只是路線狀態，不是題目的出口。
8. **不可判定只限一種**：已依凍結的樣本量與精度跑完，在事先登記的檢定力或精度下仍分不開。沒跑、沒授權、超時、工具壞、資源不足、沒有後續想法，都不算不可判定，凍結判準時也不能預先這樣寫；寫了一律無效，命中時照第 7 條關閉路線。超時後延長時限重跑可以，但不算新路線。

## 終態

每題最後落入四種終態之一，終態不等於成功（範圍型題的終態在交付時給）：

| 終態 | 什麼時候 |
|---|---|
| 合格結論 | 三關與終驗走完，資格 confirmatory；verdict 為支持、反駁或判準事先定義的不可判定 |
| 僅探索成果 | 有結果方向但沒取得 confirmatory 資格。已審未收斂的輸出 exploratory 結論；未審的只在終態表列發現與原始證據路徑，不輸出結果區塊 |
| 合理停止 | 每條候選路線都已關閉並附失敗證據，最後一次關閉後再跑一次 `/sle:muse` 仍無實質不同的新路線；或範圍型題依交付條件交付 |
| 受阻 | 不依賴某個缺件（資源、授權、工具、審查席位）的候選路線都已關閉、再跑一次 muse 仍無新路線，而那個缺件在 goal 授權內解不開；寫明缺什麼、誰能解 |

兩列的 muse 若跑不成，記證據、標「無外部視角」，照樣成立。

某題到終態的那一回合，在對話貼一行「題 N 終態：…｜原因｜證據路徑」，然後做其他題。所有題都有終態時：先跑 `check_goal_ledger check` 貼原始輸出，再貼終態總表（只彙整先前已宣告的終態與結果區塊）、`workflow_outcome` 與 `goal_status: 已終止`，然後結束。`workflow_outcome`＝完成，只在每題都是合格結論或已審 exploratory 結論、且沒有補不了的帳本缺口時；其餘報未完成。只有合格結論與已審 exploratory 結論輸出 `## 題 N 結果`。之後被 `/goal` 擋回只回一行「終態已貼，見上方」，不呼叫工具、不開新路線。

## 範圍型題

goal 把某題標為「範圍型」時，該題開工前 MUST 讀 [scope-batches.md](references/scope-batches.md)：以批工作、每批 muse 先於判定標準、按命題計輪、子題紀錄、每批查帳與下一步比較、交付條件與帳的限制都在那裡。沒讀就開批，該批的帳與交付會對不上。固定題單的題不必讀。

## 科研假說生命週期（啟用已核准契約時）

形成正式交接、宣告重要假說結論或升格確認性主張前，SHALL 先讀 [hypothesis-lifecycle-ops.md](references/hypothesis-lifecycle-ops.md) 並照其第一節跑 `contract-check`；未讀不得宣稱已遵循。帶 `hypothesis_refs` 的卡由帳本第四關逐張重驗，回報檔原樣存在 `experiments/EXP-*/hypothesis-check.txt`。本機 hash 或 `LEDGER PASS` 不證明遠端、宿主支援、授權或科學正確。一般工程與單純重現不受影響。

## 使用者不在場（autonomous 模式）

goal 是 autonomous 模式的授權載體：它寫明的範圍就是可代決的範圍，模式、硬停與 AI-PROXY 格式只看 [autonomy.md](../about/references/autonomy.md)。執行中不向使用者提問、不停下等回覆。恢復入口與局部阻塞語意見 [direct-seat-v2.md](references/direct-seat-v2.md#故障恢復入口)。

- goal 沒寫到的岔路，可逆且在授權範圍內的：用 `/sle:muse` 問雙臂，主代理選推薦項，work log 寫一行 AI-PROXY；兩臂都叫不起來就選較保守、可逆的做法，依據寫「本次無外部視角」。
- 命中硬停清單不用 AI-PROXY：關閉那條路線並記「需使用者拍板」，改走其他合法路線。其他技能寫「停下找使用者」的地方，一律改成同樣處理。

## 計時、流程與交付

開工或恢復時讀 [execution-and-delivery.md](references/execution-and-delivery.md)：記工作時間、SLE 流程路由、RAG 與圖譜票根、建卡與結果彙整都在那裡。
