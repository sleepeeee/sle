# 審查帳操作細則（research-run 條件參考）

`SKILL.md` 的「審查帳用工具蓋章」只留原則；**登記席位、凍結、終驗登記、補位、查帳前讀本檔**。內容是 `check_goal_ledger.py` 與 `council.py` 行為的操作說明；程式行為與本檔不一致時以程式為準。`${CLAUDE_PLUGIN_ROOT}` 未替換時照 `SKILL.md` 開頭規定組絕對路徑。v2 帳（direct seat）另見 [direct-seat-v2.md](direct-seat-v2.md)。

- drift-hunt 的臂要帶 `--command drift_hunt`，muse 帶 `--command muse`，review 用預設；其他 command 名不算。每個臂都加 `--change <帳本目錄名>`（goal 名＝`.rsx/run/<goal 名>/`；帳本靠它確定歸屬，同對話多個 goal、對話恢復都不會混帳；新帳本遇到既沒 change 也沒對話標記的派發會直接略過、不算席位）和 `--difficulty easy|normal|hard`：先判斷難度再派（準則與額度政策見 [council.md](../../about/references/council.md)「選難度」）。
- 逐關、逐席位檢查（派發先後、平行派發都不影響；**不逐題**，報告有沒有寫題號也不影響計數）：以本輪**第一次** `freeze` 登記的時間為界——第一關的 muse、review、drift-hunt 要有兩席在該次凍結前**完成**（派得再早，沒回來就處置不了）；第二關的結論 review 要有兩席派在該次凍結**之後**；收尾 drift-hunt 要有兩席派在第二關結論 review 兩席都完成後（第一次終驗前就湊齊兩席時，終驗後補派的 delta review 不推遲這個時點；終驗前只有一席，事後補的那席也算，收尾 drift-hunt 要在它之後重跑，否則該關判席位不足）；終驗要有登記、晚於所有 review 與 drift-hunt 的完成，終驗後交付檔不得再改。每一次 `freeze` 與 `final-check` 登記、每一關派了哪些席位、每席實際跑的模型名，都由帳本逐行列出，要查涵蓋範圍就看那份清單。
- 席位＝臂；一臂掛掉時登記過的補位算那個臂。**計數單位**：v1 帳的席位名取自 council log 的**檔名**（`log.<arm>.jsonl` 的 `<arm>`），計數走 set，同名派一百次仍只算一席，補位要與**同名**的失敗紀錄配對才算那個臂；子代理不寫 council log，v1 帳不計席（v2 帳的子代理與 Web 席走 direct seat，見 [direct-seat-v2.md](direct-seat-v2.md)）。湊不齊照實報，MUST NOT 以重派、多派或補位宣稱兩席。本機可取的席位名要實查：`ls <cwd>/.rsx/run/council/log.*.jsonl`，逐檔 `grep -c '"change": "<run 目錄名>"'`；可用席位名不足兩個時各關 2 席不可達，屬環境事實、補派解不了。
- 各席 verdict 以該席報告原文為準，結果區塊照原值寫，不自己改寫。
- council.py 的讀取範圍只吃 `--scan-root <絕對目錄>`（可重複，review／drift_hunt 必給）；prompt 內的 `SCAN_ROOTS` 文字不再被解析。被擋下的指紋與處置以 [council.md](../../about/references/council.md)「派發閘門」為正本，本檔不重抄。
- 開工第一件事：`python ${CLAUDE_PLUGIN_ROOT}/scripts/check_goal_ledger.py start --run <cwd>/.rsx/run/<goal 名>`（壓縮或恢復後重跑不會重設起點；沒 start 就 freeze 會被拒；範圍型題後續批次的目錄見「範圍型題」第 1 點）。`--questions <題數>` 是可選的人讀備註，帳本不對它做任何判定，要查哪一關派了哪些席位就看帳本列出的清單。
- 凍結判定標準時：`… freeze --run <同上> --label <人讀備忘，例：預登記 v1> <判定標準檔或資料夾…>`。**判定標準與預登記要寫在獨立的檔**（例如 `experiments/EXP-NN_*/PREREG.md`），凍結只鎖它；結果與觀察寫別的檔。不要凍結會寫入結果的實驗卡（同卡寫結果會讓雜湊永遠報「凍結後被改」）。
- 終驗報告存檔後：先寫 `<run>/dispositions.md`（每條 finding 的來源與處置，無 finding 時註明），再 `… final-check --run <同上> --report <終驗報告> --final <結果檔與本次新建或更新的卡…>`。v2 一律加 `--finding-dispositions <處置 JSON>`，無 finding 時給 `{}`。回覆表會列入交付檔，後續改動須連同新版終驗報告重新登記。
- 最後一回合：`… check --run <同上> --cwd <cwd>`，原始輸出貼進對話（範圍型題只對最後一批重跑，見「範圍型題」第 6 點）。
- 臂掛掉照 council.md 補位時，存檔後登記：`… fallback --run <同上> --kind review|drift|muse --seat <被補的臂> --model <模型> --label <備忘> <輸出檔>`。補位要對得上同一臂 3 小時內、且**已跑完**的失敗紀錄（一筆失敗抵一次）、補位檔登記後不再改，否則「補位無效」；PASS 行標「補位=N」，結果照實寫「由 subagent 補位」。
- FAIL 只在第一行頭（`LEDGER FAIL …`）列缺口，照它補（重派、重驗、重新登記、或對點名的卡跑 `hypothesis-check` 並把 stdout 原樣存成同資料夾 `hypothesis-check.txt`）後重跑 check（「參考（不判）」行的計數不是 FAIL 的一部分）。補不了的缺口（例：臂與補位都叫不起來、該階段輪數已用完、自己的指令弄丟登記）列進總表，終態處置依 SKILL.md 第 6 條，**不擋 goal 結束**。凍結檔在凍結後被改：用到該判準的題，結論資格一律改標 post-hoc；之後改回原版也不能撤銷，因為帳本只比對當下檔案，證明不了中途沒用改過的判準。**不換新 run 目錄、不重設帳本**（帳本錯誤訊息裡「換一個新的 --run 目錄」只適用開工前，研究中不照做；範圍型題每批一個 run 目錄是正常用法，不在此限）。
- 輸出接在頭行下面：四行各關明細（第一關 muse／review／drift-hunt、第二關結論 review 並標出派在第一次終驗前有幾席、第三關收尾 drift-hunt、第四關觸發卡數與待驗清單——那行固定列出未覆蓋的引用邊，所以「已標待驗」不等於引用全查過）、終驗登記逐行、補位登記，再接「參考（不判）」行（動過的卡與 change 狀態加補位／臂失敗等計數，不判 PASS／FAIL，總表照實引用）；席位換過級時另有「席位各級明細（第幾關）」印型號與 exit，所以「參考（不判）」不是最後一行，判讀別照行數找它；實驗沒開卡、change 沒做完要在總表寫出來。
- 這是記帳不是防偽：log、帳、補位檔與終驗報告都是接收者寫得到的檔，評估器只讀對話。`LEDGER PASS` 只代表五類旁證合格**且終驗有登記**（派過臂並回來、凍結檔沒改、終驗報告有登記且之後交付檔沒再動、交付卡的假說回報在且不過期）；那層回報由接收者自己產生，屬記帳不屬防偽。不代表終驗判定可交付，不代表讀過或算對，也不知道結果何時算出、卡片何時寫完。
