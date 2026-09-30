---
name: plan
description: 把 explore 定案的方向變成可執行的 OpenSpec change：用 opsx:propose 建立或接續 change，跑 drift-hunt 與 review 自動收斂最多三輪，可驗收的低風險殘項寫進 tasks 後直接交給 ship。使用者說要定計劃、寫 proposal、開新 change，或 /sle:explore 剛結束需要往下推進時使用。
---

# sle / plan

前提：`/sle:explore` 已確認目標與方案。使用者輸入一次後就會離席，所以這個 skill 要自己把計畫、審查與 ship 交接走完（例外：有正式開跑閘門時，ship 會停在閘門等使用者點頭）。

三輪是收斂預算，不是品質保證。可逆、可驗收的低風險殘項自己吸收掉；把已知的高風險或方向不明的問題靜默帶進實作，使用者會在 ship 之後才發現，那時修復成本高得多。

## 流程

1. **接續或建立 change**
   - 讀取目前專案的 `.rsx/notes/status.md`、`BACKLOG.md`（若存在），並提醒 `48hr-followup` 區的逾期項。專案無 `.rsx/` 時先 `/sle:init`，否則 ADR 與 trace 寫不進去。
   - 以 `/sle:explore` 已定案的核心目標、status 與 proposal 比對 active changes。只接續目標相符且 `tasks.md` 未完成的 change，不覆寫既有內容；沒有相符者就執行 `opsx:propose` 建立 change。
   - 多個候選都相符時，依 status、最近交接與 proposal 範圍選擇；證據仍無法判定時才 `PAUSE`，列出候選與差異讓使用者決定。
   - 沒有相符者時，建立 change 固定執行官方 CLI 三步：`openspec new change "<name>"` → `openspec status --change "<name>" --json` → 對每個 artifact 執行 `openspec instructions <artifact> --change "<name>" --json`。
   - 禁止照舊 change 目錄手刻新目錄或 `.openspec.yaml`。官方 template 會隨 schema 演進，CLI 產生的 metadata 是可追溯入口；若 hook 擋下寫入，先執行上述 CLI，不要改用另一份 markdown 複製品。

2. **補齊 change artifacts**
   - 補齊 `proposal.md`、`tasks.md`、必要的 `design.md` 與最小 spec delta。長度配合內容需要，不補湊章節或重複摘要。
   - 目標 repo、opsx 或既有 artifacts 無法可靠讀取時，回傳 `PAUSE` 與 evidence。
   - 可讀但這次沒實測的假設，在 proposal 明寫「未驗證」。review 是審查，不能代替實測。
   - **花錢或長跑計算的正式開跑閘門**：計畫含觸發起跑單的計算（預計超過 1 小時、跨夜、花錢、或一次開多台／同時放多件長工作）時，依起跑單（正本 `~/.agent-rules/shared/costly-run-preflight.md`；不存在時用 `/sle:exp` 可偵測性段的備援）把 `tasks.md` 拆成「建置＋先導」與「正式開跑閘門」兩類 task：
     - 先導壓在觸發門檻以下（本機、< 1 小時、不花錢），跑到判定程式吐出結論並貼原始結論行；壓不下來 → `PAUSE` 問使用者。先導之後改過程式或設定就重跑先導。
     - 入口檢查屬建置 task（第 1 步做、不花錢）：專案所有正式啟動方式都先讀先導的判定值（不是 exit code），不合格就拒跑，並貼一次拒跑實測。閘門 task 只剩點頭後送出。
     - 依賴正式計算結果的 task（收結果、分析）標「閘門後」。起跑單檔放 change 目錄，先導跑完後由主代理填好六題與先導原文。
     - 出口告知使用者「本 change 的 ship 會停在閘門等你點頭」。

3. **自動審查迴圈**
   - 每輪固定順序：`/sle:drift-hunt` → `/sle:review`。**一輪需同時具備兩個產物才成立**：一份 drift-hunt 報告落檔路徑、一組 review verdict（每席位一個）；缺任一者不計入輪數，也不得依其修正計畫檔。動手修正計畫檔（Edit/Write）**之前**，先在回應內填一行：`Round N: drift-hunt=<報告路徑>, review=<各席位 verdict>`。
   - 任一 drift-hunt/review 回 `PAUSE`、`incomplete-verification` 或 `orphan_reap_failed` 都視為產物不完整：不得計入輪次、不得產生 `PROCEED` 或 done event；先保留 root PID／trace evidence，下一次 invocation 再依同一 change 重新嘗試原席位。
   - 兩者的 `REVIEW_INPUT` 固定列 `SCAN_ROOTS`（絕對路徑根目錄＋用途）、`proposal.md`、`tasks.md`、存在的 `design.md`、全部 spec delta、本輪 drift-hunt 報告的絕對路徑，與**本次 invocation 已完成輪次清單**（各輪 drift-hunt 路徑＋verdict）。缺 `SCAN_ROOTS` 或 spec delta 會讓審查席位越界或看不到正式契約，回來的 `PROCEED` 是假的；輪次清單不完整時，focus 要求審查席位回報一條 finding。
   - 第二輪起，`REVIEW_INPUT` 另附上一輪的 finding 與處置摘要，focus 要求先驗證「處置是否解決原問題、有無引入新的不一致」，再找新問題。
   - review 的 focus 是挑計劃毛病：未列風險、漏掉的案例、是否最小化、有無過度設計、scope 是否合理。
   - drift-hunt 只讀掃描連帶影響並落檔，提供資訊但不阻擋——但仍必跑，不因「不阻擋」而略過：它與 review 的偵測面不重疊，跳過等於計畫可能審到全席 PROCEED，同時與既有資產互相矛盾而無人發現。
   - 非 `PROCEED` 就修正計畫檔與必要 spec，再開下一輪。**修正計畫檔之後的再審就是新的一輪，需要新的 drift-hunt**，不是「同一輪的延續」：drift-hunt 掃的是**當前計畫檔狀態**與既有資產的一致性，檔案一改上一份報告就過期，它不是「這個 change 掃過一次就結束」的一次性動作。修正本身引入的新漂移（改了 A 忘記同步 B、整檔重寫掉了前輪才補進去的內容）正是它要抓、而 review 抓不到的東西。
   - 動手修正前先載入 `sle:rigor`，在該輪處置摘要寫明這次是「補丁或方向問題」與理由；這個判斷不改變輪次、收斂或分流時點。
   - 審查輪之間若冒出**工具或世界的事實**（別的 change 也會踩到，例如某個 CLI 的隱藏限制），當下照 explore「知識錨定」的門檻與卡型寫卡，並列進該輪處置摘要；只關乎這份計畫措辭的 finding 留在 design，不寫卡。
   - 「只重審尚未通過的席位」是**輪內的席位選擇**，省的是已通過席位的重複付費，不是略過 drift-hunt 的理由。修正若動到已通過席位審過的決策、範圍或驗收條件，把變更摘要與相關路徑送回該席位做 delta review。
   - 若修正方式是**整檔重寫**（Write 取代逐點 Edit），SHALL 逐條核對前面各輪 drift-hunt/review 的處置清單是否仍在檔內。
   - 所有要求席位 `PROCEED` 可提前結束。最多三輪，第一輪計入；只計本次 invocation 實跑的輪數，重新呼叫從 1 起算，不讀歷史 log 回推。
   - **autopilot 分流**：非 autopilot 期間本節行為不變。autopilot 生效期間**三輪上限不適用**，改由 autopilot 的降級階梯控制（同一項目連 3 輪無實質改善才換路徑）；態 1 的「升級使用者裁決」改為記錄後再試。細則見 `skills/autopilot/SKILL.md`。

4. **第三輪風險分流**（autopilot 期間輪數上限不適用，本節改為「達降級門檻時的風險分流」——判準相同，只是觸發點由第三輪換成 autopilot 的降級階梯；細則見 `skills/autopilot/SKILL.md`）
   - **寫進 `tasks.md` 後接 `/sle:ship`**：只剩 `CONDITIONAL` 的 Minor finding，且每項都具體、局部、可逆、能寫成明確 task 與驗收條件。寫入時記下來源席位、finding、修正方式與驗收條件。
   - **回傳 `PAUSE`**，列出 evidence、已嘗試的修正與需要的決策：
     - 任一 `FAIL`、Critical/Major finding，或席位自己回 `PAUSE`
     - 必要假設未驗證、與核心目標或方案衝突、需要使用者專屬資訊
     - 即使 finding 標成 Minor，只要涉及權限或秘密、資料破壞、不可逆 migration、對外契約破壞、金錢或外部系統副作用

5. **完成 plan**
   - 架構級決策（多決策／不可逆／跨模組）才照 plugin 的 `templates/adr.md` 寫 `.rsx/decisions/ADR-NN-<topic>.md`；ID 接既有流水，填必要欄即可。
   - 列出本輪 review 的 log/trace 路徑與結果。
   - 全席 `PROCEED` 或低風險分流成立時，直接呼叫 `/sle:ship`。停在「建議你下一步跑 ship」等於把已經離席的使用者卡住。有正式開跑閘門時，呼叫前先告知使用者「ship 會停在閘門等你點頭」。

## 審查席位

通常使用主代理以外的兩個 agent：Claude、Codex、Gemini/AGY 依主駕駛路由選擇。

外部 agent 失敗時照降級階梯補位：一臂掛 → 派一個 subagent 執行同一席位（優先 `subagent_type="verifier"`，不可用則 `general-purpose` 並顯式帶 `model="sonnet"`；權限等同外部 agent，結果就是該席位結果）；兩臂都掛 → 同規格派兩個 subagent 補兩個席位，不縮成單一視角；subagent 機制本身也叫不起來 → 先修執行環境，修好後補回席位再繼續，不能把沒審過的計畫當成審過。執行故障修復不計入三輪，下一次 invocation 重新嘗試原 agent。拿到 `[HEALTH-PROBE]` 診斷先依風險分級分流再判斷要不要補位。完整階梯與健康探針分流準則見 [../about/references/council.md](../about/references/council.md)。

已 `PROCEED` 的席位在同一 invocation 後續輪次預設不再呼叫，避免為純文字修正重複付費。

## 自動修正邊界

主代理可補漏掉的 task、spec delta、受影響檔案與驗收條件，但使用者已拍板的核心目標、核心方案與明確不做項不能改——那是他離席前唯一給定的東西。第三輪（autopilot 期間為達降級門檻時）帶入 ship 的殘項只能是低風險、可驗收工作；它不豁免 ship 對實作的完整 review。

主代理環境或 subagent 機制本身故障時，先修復執行環境再補回該席位，這類修復不算 review 輪。一般審查 finding 自己修掉，不要逐輪回頭問使用者。

## 追溯

runtime state 與 council trace 放目標專案 `.rsx/run/`；change artifacts 留在 opsx/OpenSpec 既有位置，drift-hunt 報告與 git commit 留在既有位置。不要新增 plan ledger、FSM、workflow runner 或其他狀態區塊。

## 出口

回報：change 名、計畫檔、每輪 drift-hunt/review 結果、最後輪數、第三輪分流結果；若已接續 `/sle:ship`，列出帶入的 residual tasks，若 `PAUSE` 則列出阻塞證據與所需決策。
