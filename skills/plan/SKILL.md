---
name: plan
description: 把 explore 定案的方向變成可執行的 OpenSpec change：用 opsx:propose 建立或接續 change，跑 drift-hunt 與 review 自動收斂，同一 change 累計最多三輪，用完仍沒過就把已知風險寫進 tasks 照計畫交給 ship。使用者說要定計劃、寫 proposal、開新 change，或 /sle:explore 剛結束需要往下推進時使用。
---

# sle / plan

把 `/sle:explore` 想清楚的方向寫成照著做的待辦清單，並請別的模型先挑毛病，免得做到一半才發現方向錯。使用者輸入一次後多半已離席，所以 plan 要自己把計畫、審查與 ship 交接走完。

可逆小修、一般除錯、低風險探索不必開 change 或送審；輪數與上限用完的出口只有一份正本：[policy.md](../about/references/policy.md)「審查輪數的唯一語意」。

## 中心思想

1. **方向錯要在動手前抓到。** 計畫寫完一定過 `/sle:review`（兩個外部模型挑毛病），不自己讀自己寫的就算過。
2. **三輪是收斂預算，不是品質保證。** 第三輪之後的審查多半在鑽牛角尖，實際做一步拿到的證據更有用；用完仍沒解的問題寫成已知風險放進 tasks 與回報，不靜默帶進實作。
3. **各席意見不同時，看風險決定誰拍板。** review 會把分歧與整合判斷放進回傳結果：可逆、低風險或只是方向判斷不同的，主代理自己拍板，以 AI-PROXY 一行（格式見 [autonomy.md](../about/references/autonomy.md)）記進該輪處置摘要；涉及權限或秘密、資料破壞、不可逆、對外契約、金錢或外部系統副作用、資安漏洞的，停下攤給使用者。不取平均、不挑寬鬆的那席。任一臂 `FAIL` 照 `FAIL` 處理（見第 4 點），兩臂都沒 `FAIL`、只是結論不同才算分歧。
4. **放行只看 review。** drift-hunt 每一輪先跑，提供「改了 X 還有誰會過時」的資訊，不擋路。
5. **沒實測的假設要明寫。** 可讀但這次沒驗證的，在 proposal 標「未驗證」；review 是審查，不能代替實測。
6. **使用者離席，不要卡在「建議你下一步跑 ship」。** 全席通過或分流結果是往下，就直接呼叫 `/sle:ship`。

## 怎麼做

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換）：plugin 根＝本 SKILL.md 所在目錄的上上層（本機即 `C:/sle`）；MUST NOT 把含未替換變數的命令原樣丟進 shell，先組出絕對路徑再執行。

1. **接續或建立 change**
   - 讀 `.rsx/notes/status.md`、`BACKLOG.md`（若存在），提醒 `48hr-followup` 區逾期項。專案無 `.rsx/` 先 `/sle:init`。
     `BACKLOG.md` 是索引：每區 ≤30 列、一格一句話，要看明細才開 `backlog/<來源 ID>.md`，**一次只開一個**（同時開多個會找不到哪個是現行版）。
     要查歷史（做過沒有、上次怎麼卡的）SHALL `grep -rn --include="log*.md" "<關鍵字>" .rsx/notes` 跨所有月檔查，MUST NOT 整檔 `Read` 任何 `log*.md`；只查單檔 `log.md` 會漏掉月檔、把做過的事重做一遍。
     開場 SHALL 跑 `python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_upgrade.py --check-notes <cwd>`（只讀不改），紅牌照它的出口處理；若有 `AUTO` 項目，執行 `--fix-notes` 並重驗，避免 `Done`／明細封存只報不做。日誌三層預算由 `prepend_log.py` 每次寫入後自動輪替。**黃牌清單（待辦哪區逾 30 列、最舊 10 列）SHALL 原帖在使用者可見的輸出裡**——那條上限靠你把它攤出來才有效，默默跳過等於沒有。
   - 先讀 explore 出口的共享理解摘要與 AI-PROXY 清單（未解項、風險、授權範圍帶進 proposal；授權沒涵蓋的事不在計畫裡預設放行）。以其定案的目標、status 與 proposal 比對 active changes：只接續目標相符且 `tasks.md` 未完成的 change，不覆寫既有內容；多個候選都相符就依 status、最近交接與 proposal 範圍選，證據仍判不了才 `PAUSE` 列出候選讓使用者決定。
   - 沒有相符者就 `opsx:propose`，固定走官方 CLI 三步：`openspec new change "<name>"` → `openspec status --change "<name>" --json` → 對每個 artifact 跑 `openspec instructions <artifact> --change "<name>" --json`。禁止照舊 change 目錄手刻新目錄或 `.openspec.yaml`；hook 擋下寫入就先跑上述 CLI。

2. **補齊 artifacts**：`proposal.md`、`tasks.md`、必要的 `design.md` 與最小 spec delta，長度配合內容，不湊章節。目標 repo、opsx 或既有 artifacts 讀不了，回 `PAUSE` 附 evidence。

   **昂貴計算**（觸發條件唯一定義在 `~/.agent-rules/shared/costly-run-preflight.md`，本檔不複製門檻；該檔不存在時用 `/sle:exp` 可偵測性段的備援）：把 `tasks.md` 拆成「建置＋先導」與「正式開跑閘門」兩類。
   - 先導照該檔的兩階設計跑：極小階只看 crash／NaN／OOM／判定程式直接吐 FAIL，過了才進統計階；跑到判定程式吐出結論並貼原始結論行；壓不下來 → `PAUSE`；修過程式或設定就重跑對應階。
   - 入口檢查屬建置 task：專案所有正式啟動方式先讀先導的判定值（不是 exit code），不合格就拒跑，並貼一次拒跑實測。閘門 task 只剩點頭後送出。
   - 依賴正式結果的 task（收結果、分析）標「閘門後」；起跑單檔放 change 目錄，先導跑完後由主代理填好六題與先導原文。目前沒有任何算力需要簽（2026-12-03：Colab 也直接調用；會超過平台硬上限或額外付費的除外）；先導原文寫進 log 即放行，不等使用者點頭。
   - 交接 ship 前不必告知使用者「ship 會停在閘門」：現行沒有要簽的算力；日後正本若新增要簽的種類，才告知。

3. **審查迴圈**（同一 change 累計最多三輪，全席 `PROCEED` 可提前結束；輪數上限與下文所有「三輪」都以政策為準：每輪開始先 `sle_policy.py lock --cwd <cwd> --run-id <change>-plan-r<N>` 鎖定政策，再 `dispatch-plan --stage plan --host <claude|codex|gemini|agy> --run-id <同 id>`；同一輪暫時性故障重試用 `lock ... --reuse` 沿用原鎖；這輪之後的 `council.py`／`web_seat.py` 呼叫都帶 `--policy-run-id <同 id>` 取 `max_rounds`、`web`、`order`，預設 3；設定中途改了，下一輪才生效）
   - 派發順序照 `order`：政策開網頁席位合併派發（預設）時，網頁席位的 `review+drift_hunt` 與 CLI drift-hunt 並行，收集可用漂移結果後再跑 CLI review（review 讀 CLI 這份 drift 報告）；沒有網頁席位就照下一條的先 drift-hunt 再 review。同一 change 後續輪網頁席位依政策帶 `--continue-from` 接續（延續審查，回報要標明）；重大使命、架構、策略或契約漂移必須進 review 裁決。
   - 每輪先 `/sle:drift-hunt`、再 `/sle:review`，focus 是挑計畫毛病：未列風險、漏掉的案例、是否最小化、有無過度設計、scope 是否合理。`REVIEW_INPUT` 列讀取範圍（council.py 以 `--scan-root` 傳）、`proposal.md`、`tasks.md`、`design.md`（若有）、全部 spec delta、本輪 drift-hunt 報告路徑，與已完成輪次清單。
   - 非 `PROCEED` 就修計畫檔與必要 spec 再開下一輪；動手修正前載入 `sle:rigor`，把該輪處置摘要寫進 `design.md`（沒有就 `proposal.md`）的「審查處置」段，寫明這次是補丁還是方向問題與理由；檔一改上一份 drift-hunt 報告就過期，所以下一輪要重跑。第二輪起另附上一輪的 finding 與處置摘要，要求審查席先驗證「處置是否解決原問題、有無引入新不一致」，再找新問題。
   - drift-hunt 或 review 回 `PAUSE`、`incomplete-verification`、`orphan_reap_failed`，都是產物不完整：不計輪次、不得據以修正計畫或當成 `PROCEED`，保留 root PID／trace evidence，下一次 invocation 再重試原席位。
   - 輪數按同一 change 累計，重開 invocation 或改名都不歸零：開場先讀 `proposal.md` 的「plan 審查已用輪數：N／3」，每輪結束更新；沒有這行時，這次新建的 change 從 0 起，接續既有 change 就數「審查處置」段已記的完整輪次並補上；處置段也缺或不全時查審查證據（log、trace），仍無法核實就寫「無法核實」並當作已用完，不推定為 0；輪數行與處置段不一致取較大者並更正；重開時附上前幾輪 drift-hunt 報告與「審查處置」段；只有使用者明說要再審才加輪。已 `PROCEED` 的席位後續輪次預設不再叫；修正若動到它審過的決策、範圍或驗收條件，把變更摘要送回它重看，算在下一輪內、不另計輪；第三輪處置完就不再派實質審查，也不再送回。
   - 審查中冒出工具或世界的事實（別的 change 也會踩到），照 explore「知識錨定」寫卡；只關乎這份計畫措辭的留在 design。

4. **收斂時的風險分流**（三輪用完、或有殘項時）
   - **寫進 `tasks.md` 後接 ship**：只剩 `CONDITIONAL` 的 Minor，且每項具體、局部、可逆、能寫成明確 task 與驗收條件；記下來源席位、finding、修正方式與驗收條件。
   - **三輪用完仍有 `FAIL`、Critical/Major（含前輪修法新引入的）、方向不明、必要假設未驗證或與核心目標衝突**：一次補丁就能解的先補、不開下一輪；補不掉的照計畫往下，每條寫進 `tasks.md` 的「已知風險」段（來源席位、finding、為什麼不再修；與核心目標衝突的列最前）並放進回報，這個 change 產出的研究結果標 exploratory。修法會違反使用者固定底線（範圍、資源、安全、授權）或 proposal 明確不動項時不套用，finding 照列已知風險。
   - **`PAUSE`**（只停受影響的操作，不依賴它的工作照分流繼續；列 evidence、已試的修正與需要的決策）：涉及權限或秘密、資料破壞、不可逆 migration、對外契約破壞、金錢或外部系統副作用、會引入資安漏洞（資料外洩、竄改、服務癱瘓）（即使標成 Minor）；缺使用者專屬資訊。與上一條都符合時照本條停。

5. **完成**：核心目標不自行更改，其餘自己修，不逐輪回頭問使用者；審查顯示核心方向本身可能錯時回 `/sle:explore`（互動與 assisted 超出授權類別就問，autonomous 且授權涵蓋才 AI-PROXY 後回去，否則 PAUSE；規則見 autonomy.md）。架構級決策（多決策／不可逆／跨模組）才照 `templates/adr.md` 寫 `.rsx/decisions/ADR-NN-<topic>.md`。全席 `PROCEED` 或分流結果是往下就呼叫 `/sle:ship`；殘項與已知風險都列給 ship，不豁免 ship 對實作的完整 review。

審查席位是主代理以外的兩個 agent，外部臂故障照 [council.md](../about/references/council.md) 補位，執行故障不算輪。runtime state 與 council trace 放目標專案 `.rsx/run/`。

## 出口

回報（呈現依 [presentation.md](../about/references/presentation.md)）：change 名、計畫檔、每輪 drift-hunt／review 結果、log／trace 路徑與輪數、主代理替使用者拍板的分歧與理由、分流結果；已接 ship 就列帶入的殘項與已知風險，`PAUSE` 就列阻塞證據與所需決策。
