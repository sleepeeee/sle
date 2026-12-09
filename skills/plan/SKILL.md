---
name: plan
description: 把 explore 定案的方向變成可執行的 OpenSpec change：用 opsx:propose 建立或接續 change，跑 drift-hunt 與 review 自動收斂，同一 change 累計輪數有政策上限，用完仍沒過就把已知風險寫進 tasks 照計畫交給 ship。使用者說要定計劃、寫 proposal、開新 change，或 /sle:explore 剛結束需要往下推進時使用。
---

# sle / plan

把 `/sle:explore` 想清楚的方向寫成照著做的待辦清單，並請別的模型先挑毛病，免得做到一半才發現方向錯。使用者輸入一次後多半已離席，所以 plan 要自己把計畫、審查與 ship 交接走完。

可逆小修、一般除錯、低風險探索不必開 change 或送審；輪數與上限用完的出口只有一份正本：[policy.md](../about/references/policy.md)「審查輪數的唯一語意」。

## 中心思想

1. **方向錯要在動手前抓到。** 計畫寫完一定過 `/sle:review`（兩個外部模型挑毛病），不自己讀自己寫的就算過。
2. **輪數上限是收斂預算，不是品質保證。** 最後一輪（政策 `max_rounds.plan`）之後的審查多半在鑽牛角尖，實際做一步拿到的證據更有用；用完仍沒解的問題寫成已知風險放進 tasks 與回報，不靜默帶進實作。
3. **各席意見不同時，看風險決定誰拍板。** review 會把分歧與整合判斷放進回傳結果：可逆、低風險或只是方向判斷不同的，主代理自己拍板，以 AI-PROXY 一行（格式見 [autonomy.md](../about/references/autonomy.md)）記進該輪處置摘要；屬第 4 步 `PAUSE` 清單的，停下攤給使用者。不取平均、不挑寬鬆的那席。任一臂 `FAIL` 照 `FAIL` 處理（見第 4 點），兩臂都沒 `FAIL`、只是結論不同才算分歧。
4. **放行只看 review。** drift-hunt 每一輪先跑，提供「改了 X 還有誰會過時」的資訊，不擋路。
5. **沒實測的假設要明寫。** 可讀但這次沒驗證的，在 proposal 標「未驗證」；review 是審查，不能代替實測。
6. **使用者離席，不要卡在「建議你下一步跑 ship」。** 全席通過或分流結果是往下，就直接呼叫 `/sle:ship`。

## 怎麼做

> `${CLAUDE_PLUGIN_ROOT}` 未替換時先組絕對路徑（見 [council.md](../about/references/council.md)「派發卡」第 8 點）。

1. **接續或建立 change**
   - 讀 `.rsx/notes/status.md`、`BACKLOG.md`（若存在），提醒 `48hr-followup` 區逾期項。專案無 `.rsx/` 先 `/sle:init`。開場跑 `sle_upgrade.py --check-notes <cwd>`；BACKLOG 明細一次只開一個、查歷史 grep 全部月檔、紅牌／`AUTO`／黃牌的處理照 [rsx-exchange.md](../about/references/rsx-exchange.md)「notes 結構與預算」。
   - 先讀 explore 出口的共享理解摘要與 AI-PROXY 清單（未解項、風險、授權範圍帶進 proposal；授權沒涵蓋的事不在計畫裡預設放行）。以其定案的目標、status 與 proposal 比對 active changes：只接續目標相符且 `tasks.md` 未完成的 change，不覆寫既有內容；多個候選都相符就依 status、最近交接與 proposal 範圍選，證據仍判不了才 `PAUSE` 列出候選讓使用者決定。
   - 沒有相符者就 `opsx:propose`，固定走官方 CLI 三步：`openspec new change "<name>"` → `openspec status --change "<name>" --json` → 對每個 artifact 跑 `openspec instructions <artifact> --change "<name>" --json`。禁止照舊 change 目錄手刻新目錄或 `.openspec.yaml`；hook 擋下寫入就先跑上述 CLI。

2. **補齊 artifacts**：`proposal.md`、`tasks.md`、必要的 `design.md` 與最小 spec delta，長度配合內容，不湊章節。目標 repo、opsx 或既有 artifacts 讀不了，回 `PAUSE` 附 evidence。

   **昂貴計算**（觸發、起跑單、先導、簽核與否的唯一正本：[exp](../exp/SKILL.md)「可偵測性」段與 `~/.agent-rules/shared/costly-run-preflight.md`，不存在時用 [preflight-fallback.md](../exp/references/preflight-fallback.md)；本檔不複製門檻）：把 `tasks.md` 拆成「建置＋先導」（含入口檢查：正式啟動方式先讀先導判定值、不合格拒跑，貼一次拒跑實測）與「正式開跑閘門」；依賴正式結果的 task 標「閘門後」；起跑單檔放 change 目錄，先導跑完由主代理填好。先導壓不下來 → `PAUSE`。

3. **審查迴圈**（輪數上限與用完出口以政策為準，見 [policy.md](../about/references/policy.md)「審查輪數的唯一語意」，全席 `PROCEED` 可提前結束；每輪 run-id＝`<change>-plan-r<N>`，鎖、`dispatch-plan --stage plan`、`--policy-run-id` 一律照 [council.md](../about/references/council.md)「派發卡」）
   - 派發順序照 `order`（網頁席位合併派發時的順序見 council.md「合併派發」）；沒有網頁席位就照下一條的先 drift-hunt 再 review。同一 change 後續輪網頁席位依政策帶 `--continue-from` 接續（延續審查，回報要標明）；重大使命、架構、策略或契約漂移必須進 review 裁決。
   - 每輪先 `/sle:drift-hunt`、再 `/sle:review`，focus 是挑計畫毛病：未列風險、漏掉的案例、是否最小化、有無過度設計、scope 是否合理。`REVIEW_INPUT` 列讀取範圍（council.py 以 `--scan-root` 傳）、`proposal.md`、`tasks.md`、`design.md`（若有）、全部 spec delta、本輪 drift-hunt 報告路徑，與已完成輪次清單。
   - 非 `PROCEED` 就修計畫檔與必要 spec 再開下一輪；動手修正前載入 `sle:rigor`，把該輪處置摘要寫進 `design.md`（沒有就 `proposal.md`）的「審查處置」段，寫明這次是補丁還是方向問題與理由；檔一改上一份 drift-hunt 報告就過期，所以下一輪要重跑。第二輪起另附上一輪的 finding 與處置摘要，要求審查席先驗證「處置是否解決原問題、有無引入新不一致」，再找新問題。
   - `PAUSE`／`incomplete-verification`／`orphan_reap_failed` 不計輪、不得據以修計畫或當 `PROCEED`：見 policy.md 同節。
   - 輪數記帳：開場讀 `proposal.md` 的「plan 審查已用輪數：N／M」（M＝政策 plan 上限），每輪結束更新；沒有這行時，新建的 change 從 0 起，接續既有 change 就數「審查處置」段已記的完整輪次並補上；處置段也缺或不全時查審查證據（log、trace），仍無法核實就寫「無法核實」並當作已用完，不推定為 0；輪數行與處置段不一致取較大者並更正；重開時附上前幾輪 drift-hunt 報告與「審查處置」段。已 `PROCEED` 的席位後續輪次預設不再叫；修正若動到它審過的決策、範圍或驗收條件，把變更摘要送回它重看，算在下一輪內、不另計輪；最後一輪處置完就不再派實質審查，也不再送回。
   - 審查中冒出工具或世界的事實（別的 change 也會踩到），照 explore「知識錨定」寫卡；只關乎這份計畫措辭的留在 design。

4. **收斂時的風險分流**（輪數用完、或有殘項時）
   - **寫進 `tasks.md` 後接 ship**：只剩 `CONDITIONAL` 的 Minor，且每項具體、局部、可逆、能寫成明確 task 與驗收條件；記下來源席位、finding、修正方式與驗收條件。
   - **最後一輪用完仍有 `FAIL`、Critical/Major（含前輪修法新引入的）、方向不明、必要假設未驗證或與核心目標衝突**：一次補丁就能解的先補、不開下一輪；補不掉的照計畫往下，每條寫進 `tasks.md` 的「已知風險」段（來源席位、finding、為什麼不再修；與核心目標衝突的列最前）並放進回報，這個 change 產出的研究結果標 exploratory。修法會違反使用者固定底線（範圍、資源、安全、授權）或 proposal 明確不動項時不套用，finding 照列已知風險。
   - **`PAUSE`**（只停受影響的操作，不依賴它的工作照分流繼續；列 evidence、已試的修正與需要的決策）：涉及權限或秘密、資料破壞、不可逆 migration、對外契約破壞、金錢或外部系統副作用、會引入資安漏洞（資料外洩、竄改、服務癱瘓）（即使標成 Minor）；缺使用者專屬資訊。與上一條都符合時照本條停。

5. **完成**：核心目標不自行更改，其餘自己修，不逐輪回頭問使用者；審查顯示核心方向本身可能錯時回 `/sle:explore`（模式規則見 [autonomy.md](../about/references/autonomy.md)「回 explore 的邊」）。架構級決策（多決策／不可逆／跨模組）才照 `templates/adr.md` 寫 `.rsx/decisions/ADR-NN-<topic>.md`。全席 `PROCEED` 或分流結果是往下就呼叫 `/sle:ship`；殘項與已知風險都列給 ship，不豁免 ship 對實作的完整 review。

審查席位是主代理以外的兩個 agent，外部臂故障照 [council.md](../about/references/council.md) 補位，執行故障不算輪。runtime state 與 council trace 放目標專案 `.rsx/run/`。

## 出口

回報（呈現依 [presentation.md](../about/references/presentation.md)）：change 名、計畫檔、每輪 drift-hunt／review 結果、log／trace 路徑與輪數、主代理替使用者拍板的分歧與理由、分流結果；已接 ship 就列帶入的殘項與已知風險，`PAUSE` 就列阻塞證據與所需決策。
