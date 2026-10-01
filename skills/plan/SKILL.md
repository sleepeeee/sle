---
name: plan
description: 把 explore 定案的方向變成可執行的 OpenSpec change：用 opsx:propose 建立或接續 change，跑 drift-hunt 與 review 自動收斂最多三輪，可驗收的低風險殘項寫進 tasks 後直接交給 ship。使用者說要定計劃、寫 proposal、開新 change，或 /sle:explore 剛結束需要往下推進時使用。
---

# sle / plan

把 `/sle:explore` 想清楚的方向寫成照著做的待辦清單，並請別的模型先挑毛病，免得做到一半才發現方向錯。使用者輸入一次後多半已離席，所以 plan 要自己把計畫、審查與 ship 交接走完。

## 中心思想

1. **方向錯要在動手前抓到。** 計畫寫完一定過 `/sle:review`（兩個外部模型挑毛病），不自己讀自己寫的就算過。
2. **三輪是收斂預算，不是品質保證。** 可逆、可驗收的低風險殘項自己吸收進 tasks；已知的高風險或方向不明的問題靜默帶進實作，使用者會在 ship 之後才發現，修復成本高得多。
3. **兩臂意見不同時，看風險決定誰拍板。** review 會把分歧與整合判斷放進回傳結果：可逆、低風險的，主代理自己拍板並把理由記進該輪處置摘要；涉及方向、權限或秘密、資料破壞、不可逆、對外契約、金錢的，停下攤給使用者。不取平均、不挑寬鬆的那席。任一臂 `FAIL` 照 `FAIL` 處理（見第 4 點），兩臂都沒 `FAIL`、只是結論不同才算分歧。
4. **放行只看 review。** drift-hunt 每一輪先跑，提供「改了 X 還有誰會過時」的資訊，不擋路。
5. **沒實測的假設要明寫。** 可讀但這次沒驗證的，在 proposal 標「未驗證」；review 是審查，不能代替實測。
6. **使用者離席，不要卡在「建議你下一步跑 ship」。** 全席通過或低風險分流成立，就直接呼叫 `/sle:ship`。

## 怎麼做

1. **接續或建立 change**
   - 讀 `.rsx/notes/status.md`、`BACKLOG.md`（若存在），提醒 `48hr-followup` 區逾期項。專案無 `.rsx/` 先 `/sle:init`。
   - 以 explore 定案的目標、status 與 proposal 比對 active changes：只接續目標相符且 `tasks.md` 未完成的 change，不覆寫既有內容；多個候選都相符就依 status、最近交接與 proposal 範圍選，證據仍判不了才 `PAUSE` 列出候選讓使用者決定。
   - 沒有相符者就 `opsx:propose`，固定走官方 CLI 三步：`openspec new change "<name>"` → `openspec status --change "<name>" --json` → 對每個 artifact 跑 `openspec instructions <artifact> --change "<name>" --json`。禁止照舊 change 目錄手刻新目錄或 `.openspec.yaml`；hook 擋下寫入就先跑上述 CLI。

2. **補齊 artifacts**：`proposal.md`、`tasks.md`、必要的 `design.md` 與最小 spec delta，長度配合內容，不湊章節。目標 repo、opsx 或既有 artifacts 讀不了，回 `PAUSE` 附 evidence。

   **花錢或長跑計算**（預計超過 1 小時、跨夜、花錢、或一次開多台／多件長工作；起跑單正本 `~/.agent-rules/shared/costly-run-preflight.md`，不存在時用 `/sle:exp` 可偵測性段的備援）：把 `tasks.md` 拆成「建置＋先導」與「正式開跑閘門」兩類。
   - 先導壓在觸發門檻以下（本機、< 1 小時、不花錢），跑到判定程式吐出結論並貼原始結論行；壓不下來 → `PAUSE`；先導後改過程式或設定就重跑。
   - 入口檢查屬建置 task：專案所有正式啟動方式先讀先導的判定值（不是 exit code），不合格就拒跑，並貼一次拒跑實測。閘門 task 只剩點頭後送出。
   - 依賴正式結果的 task（收結果、分析）標「閘門後」；起跑單檔放 change 目錄，先導跑完後由主代理填好六題與先導原文。
   - 交接 ship 前告知使用者「ship 會停在閘門等你點頭」。

3. **審查迴圈**（最多三輪，全席 `PROCEED` 可提前結束）
   - 每輪先 `/sle:drift-hunt`、再 `/sle:review`，focus 是挑計畫毛病：未列風險、漏掉的案例、是否最小化、有無過度設計、scope 是否合理。`REVIEW_INPUT` 列 `SCAN_ROOTS`、`proposal.md`、`tasks.md`、`design.md`（若有）、全部 spec delta、本輪 drift-hunt 報告路徑，與本次 invocation 已完成輪次清單。
   - 非 `PROCEED` 就修計畫檔與必要 spec 再開下一輪；動手修正前載入 `sle:rigor`，在該輪處置摘要寫明這次是補丁還是方向問題與理由；檔一改上一份 drift-hunt 報告就過期，所以下一輪要重跑。第二輪起另附上一輪的 finding 與處置摘要，要求審查席先驗證「處置是否解決原問題、有無引入新不一致」，再找新問題。
   - drift-hunt 或 review 回 `PAUSE`、`incomplete-verification`、`orphan_reap_failed`，都是產物不完整：不計輪次、不得據以修正計畫或當成 `PROCEED`，保留 root PID／trace evidence，下一次 invocation 再重試原席位。
   - 只計本次 invocation 實跑的輪數，不讀歷史 log 回推。已 `PROCEED` 的席位後續輪次預設不再叫；修正若動到它審過的決策、範圍或驗收條件，把變更摘要送回做 delta review。
   - 審查中冒出工具或世界的事實（別的 change 也會踩到），照 explore「知識錨定」寫卡；只關乎這份計畫措辭的留在 design。
   - autopilot 期間三輪上限不適用，改由 autopilot 的降級階梯控制；第 4 點的風險分流判準不變，只是觸發點改成達到降級門檻，需要使用者拍板的分歧記進收尾報告、該目標停下待裁定。見 [autopilot](../autopilot/SKILL.md)。

4. **收斂時的風險分流**（三輪用完、或有殘項時）
   - **寫進 `tasks.md` 後接 ship**：只剩 `CONDITIONAL` 的 Minor，且每項具體、局部、可逆、能寫成明確 task 與驗收條件；記下來源席位、finding、修正方式與驗收條件。
   - **`PAUSE`**（列 evidence、已試的修正與需要的決策）：任一 `FAIL`、Critical/Major、席位自己回 `PAUSE`；必要假設未驗證、與核心目標衝突、需要使用者專屬資訊；或即使標成 Minor，只要涉及權限或秘密、資料破壞、不可逆 migration、對外契約破壞、金錢或外部系統副作用。

5. **完成**：核心目標不可改，其餘自己修，不逐輪回頭問使用者。架構級決策（多決策／不可逆／跨模組）才照 `templates/adr.md` 寫 `.rsx/decisions/ADR-NN-<topic>.md`。全席 `PROCEED` 或低風險分流成立就呼叫 `/sle:ship`；帶入的殘項只能是低風險、可驗收工作，不豁免 ship 對實作的完整 review。

審查席位是主代理以外的兩個 agent，外部臂故障照 [council.md](../about/references/council.md) 補位，執行故障不算輪。runtime state 與 council trace 放目標專案 `.rsx/run/`。

## 出口

回報：change 名、計畫檔、每輪 drift-hunt／review 結果、log／trace 路徑與輪數、主代理替使用者拍板的分歧與理由、分流結果；已接 ship 就列帶入的殘項，`PAUSE` 就列阻塞證據與所需決策。
