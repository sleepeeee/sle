---
name: autopilot
disable-model-invocation: true
description: 僅使用者顯式呼叫。離場接管 plan/ship，待辦逐項設成帶判準的目標依序推進，岔路改問異質雙臂，Git 動作依政策（`sle_policy.py git-check`）自主進行；花錢計算只在出發前簽好的條件式起跑單內開跑。
---

# sle / autopilot — 離場託管（Git 依政策自主、不繞閘門；花錢計算只在條件式起跑單內）

使用者要離開電腦、手上的 change 還沒做完時用：AI 把剩下的計畫與施工做完，原本要問使用者的岔路改問顧問模型（名單取自 `dispatch-plan --stage review --host claude` 的 `cli`，依政策啟閉，不寫死兩個 provider；呼叫帶本輪 `--policy-run-id`），但由主代理拍板。Git 動作依政策自主進行（每次先跑 `python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_policy.py git-check --action commit|push|archive --workflow autopilot --cwd <cwd> [--gates-passed]`，`allow:false` 就不做；審查快照推送加 `--purpose snapshot`）：在里程碑、審查前、實驗成果保存與完成時 commit，並把審查前快照與未放行成果推到工作分支，讓網頁席位讀得到；歸檔與收尾只在驗收與放行閘門都過後。`hard_limits`（強推、改寫歷史、刪遠端分支、範圍外檔案、秘密、繞過 review／release land／研究帳本）永遠適用。審查席依政策派，不因 autopilot 而排除。

## 中心思想

1. **使用者不在場，唯一能取代他當場點頭的是事先講定的判準。** 啟動前把未完成待辦逐項設成帶機械判準的目標，經使用者確認後凍結，離場期間不改。
2. **存檔依政策，不繞閘門。** commit、push、archive 以 `git-check` 為準：commit／push 可在工作分支自主做（只含本 change 範圍內的檔案，先看 `git status` 與 diff、不提交秘密、不碰他線的檔）；`tasks.md` 只在該 task 的機械判準已有證據時打勾；`openspec archive` 只在 review 全席放行、drift 重大項已納入裁決、驗收與（動到可分發檔時）release land 都完成、沒有「閘門後」task 待裁定時，帶 `--gates-passed` 問過 `git-check` 才做。
3. **顧問給意見，主代理拍板。** 另外兩個模型多給候選與反例，不是審查閘門；最終決定權在主代理，並以 AI-PROXY 記下採納哪一方、依據、另一方異議。
4. **花錢只在出發前簽好的條件式起跑單內。** 其餘情況一律停在閘門，雙臂不是核准者。
5. **卡住不停手，但沒事可試就停。** 同一路徑正常重試，連續無進展才降級，全部達標或窮盡就收尾，繼續呼叫模型不是嘗試，是燒錢。

> **僅支援 Claude Code。** 動手前先確認環境變數 `CLAUDECODE` 是否為 `1`；不是就停下來說明，MUST NOT 改任何檔案。MUST NOT 用 `CLAUDE_CODE_*` 前綴匹配代替——Codex 環境也帶那個前綴的變數，會誤判。

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換）：plugin 根＝本 SKILL.md 所在目錄的上上層（本機即 `C:/sle`）；MUST NOT 把含未替換變數的命令原樣丟進 shell，先組出絕對路徑再執行。

## 1. 啟動（使用者還在場時做完）

1. **宿主檢查**：`CLAUDECODE` 不通過 → 停。
2. **待辦逐項設成目標，攤給使用者確認**：從當前 change 的 `tasks.md` 撈未完成項，一項一個目標，順序照 `tasks.md`，MUST NOT 重排、合併或自己增列。攤出清單，等他直接回覆「開始」才動手；離場前的一般對話不算確認。
3. **寫交接補充**（`.rsx/notes/status.md` 的「交接補充」子段，不另建檔）：change 絕對路徑 / 每項目標一句話結論＋寫著全文的檔案絕對路徑（`.rsx/findings/F-NNN-*.md`、`.rsx/notes/backlog/<ID>.md`、`log*.md` 的段標題）/ 使用者這次的紅線與偏好 / 已否決的死路 / 權限邊界。四個 marker 各出現一次且順序不變，MUST NOT 動 MISSION 段。內容要自足：那一句話本身要能獨立看懂（不是「有 N 個問題」那種代稱），全文留在該檔、不塞進 TACTICAL——超長交接內容的溢出出口見 `sle-workflow` 規格該條 Scenario（本檔不重抄規則）。
   寫之前先跑 `python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_upgrade.py --check-notes <目標專案>`；非零 exit 或出現 `AUTO` 項目，就照它印的出口先跑 `--fix-notes` 並重驗，不要帶著未處理項出發。日誌三層預算由 `prepend_log.py` 每次寫入後自動輪替。
4. **告知**：終端機開著不等於 session 活著，睡眠、斷網、配額用完、CLI 崩潰都會停在半路，沒有自動復活；早上要靠 diff 對帳，不靠它的敘述。

**直接拒絕啟動**（不要自己補）：沒有 active change 或 `tasks.md` 不存在／全做完；核心方案還沒經使用者拍板（要 `/sle:explore` 定案的等他回來）；不在 Claude Code。

### 目標的三欄（缺一不可）

| 欄 | 寫什麼 |
|---|---|
| **目標** | 這項做到什麼算數，一句話；動詞具體（「改完 X 檔的 Y 行為」），不寫「處理 X」「優化 Y」 |
| **判準** | 可機械核對的證據：要跑的指令與期待輸出、要存在的檔案絕對路徑、要通過的 spec 條文編號 |
| **邊界** | 這項明確不做什麼（沿用使用者的不做項與紅線） |

判準不能是「看起來對」「品質提升」。寫不出機械判準的項目標「判準待定」，啟動前攤給使用者當場補或劃掉；MUST NOT 自己編判準。清單確認後凍結：執行中發現要新增目標、改判準或動邊界，記下來維持原清單等他回來裁，MUST NOT 改目標讓它變得達得到。

### 條件式起跑單（待辦含正式開跑閘門時）

起跑單正本 `~/.agent-rules/shared/costly-run-preflight.md`（不存在時用 `/sle:exp` 可偵測性段的備援）。啟動確認時請使用者一併簽，四欄全填才算：哪幾件工作／花費上限／停損條件／先導三區判準（明顯過／明顯不過／中間），與待辦清單在同一則訊息攤出；使用者回覆的原話記入起跑單並寫進交接補充，agent MUST NOT 自行寫入簽核。先導跑完時把 `git status --short` 與 `git diff --stat` 記進起跑單，當作「沒改過」的比對基準（之前的改動不算，之後任何改動都算）。未簽或缺欄 → 該閘門停住，其他目標照常推進。

## 2. 接管範圍

autopilot 本身只接 `plan` 續跑與 `ship`，待辦只來自 `tasks.md`；MUST NOT 把「開始」當成探索授權。中途發現需要 explore 定案就停手，寫進收尾報告；除非使用者另外明示探索的自主範圍（見 [autonomy.md](../about/references/autonomy.md)），那時才可在該範圍內回 explore，並以 AI-PROXY 記錄、目標清單仍凍結。plan 的席位補位與 ship 的實作派工（`verifier`／`executor`）維持原行為；為起跑單中途檢查排叫醒不在此限。

## 3. 卡住時問 Codex / Gemini

命中任一就問，其餘自己決定：同一根因連續 2 次修正仍失敗；改動範圍明顯超出預期（估 1 個檔、實際動 3 個以上）；要做不可逆或高影響的動作；既有 spec／ADR／測試與工作樹互相矛盾且證據裁不出來；看起來要改使用者拍板的範圍、不做項或權限邊界。

不要問：既有測試就能唯一判定的、低風險可逆的內部命名、同一題已問過。

`council.py` 沒有 `--arm both`，呼叫兩次單臂；監看與故障分診照 [council.md](../about/references/council.md)。這兩條走 `--command review`，所以呼叫時 **SHALL 帶 `--scan-root <絕對目錄>`**（可重複），否則 `council.py` 直接 exit PAUSE 不派臂並寫 blocked log（那是閘門，不是臂故障、不補位）：

```
python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --arm codex  --prompt-file <cwd>/.rsx/run/tmp/autopilot-ask.md --cwd <目標專案> --command review --policy-host <目前宿主> --policy-run-id <本輪 run-id> --difficulty <easy|normal|hard> --scan-root <絕對目錄>
python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --arm gemini --prompt-file <cwd>/.rsx/run/tmp/autopilot-ask.md --cwd <目標專案> --command review --policy-host <目前宿主> --policy-run-id <本輪 run-id> --difficulty <easy|normal|hard> --scan-root <絕對目錄>
```

兩條先判斷難度再派（準則與額度政策只在 [council.md](../about/references/council.md)「選難度」一節），帶 `--difficulty easy|normal|hard`；`council.py` 自己依額度套 saver，不必先跑 `--quota`、不必記門檻。（詳細見 council.md；gemini 臂撞額度牆 `council.py` 會自動換額度群組（後備只剩 claude 家族＝同源席位，回報須標明），不必改派子代理。）

採納與否以 AI-PROXY 一行記錄（格式見 [autonomy.md](../about/references/autonomy.md)：決定／依據／可逆／異議，等同原三欄）。兩臂都叫不起來就照降級階梯補位，補位也不行就記「本次無外部視角」自己決定，MUST NOT 寫成「已取得雙模型確認」。顧問建議改動使用者拍板的目標、不做項或權限邊界 → 記下來，維持原拍板。這些觸發條件沒有計數器，靠自律；失敗次數與根因判定要寫進收尾報告。

## 4. 權限

Git 動作一律先問政策：`sle_policy.py git-check --action <commit|push|archive> --workflow autopilot --cwd <cwd>`（push 必須帶 `--purpose snapshot|release`；歸檔另帶 `--gates-passed`，且只在「中心思想」第 2 點列的條件全成立時才帶）。MUST NOT 做 `hard_limits` 內的事：強制推送、改寫歷史、刪遠端分支、提交範圍外檔案或秘密、繞過 review／release land／研究帳本／放行。`git add` 只加本 change 範圍內的明確路徑（不用 `git add -A`／`.`）；多工作線並行時先確認分支與檔案歸屬沒有衝突。Git 審查快照不等於正式發布：推到工作分支只是讓審查席讀得到，正式整合照專案 Git 策略與 release land。

**ship 跑到哪**：§1 `opsx:apply` → §2 實作 review → §3 drift-hunt → §4 `openspec validate --strict` →（有閘門時）閘門處理；全部判準達成且 `git-check --action archive --gates-passed` 放行時，才續跑 ship 的歸檔與收尾，否則停在這裡留給使用者。§2 用絕對路徑清單傳檔案給審查臂（審查前先依政策 commit／push 快照，讓網頁席位讀得到）。

**唯一的花錢例外**是第 4 步後的閘門處理，且只在簽好的條件式起跑單範圍內：先導的原始結論行落在「明顯過」，且先導之後沒改過（開跑前再跑 `git status --short` 與 `git diff --stat`，和基準比，有新改動即失效；改了就依 plan 重跑先導、以新結果為準，但先導判出中間或不合格後不在此列）才可開跑。開跑時先記工作編號，並排跨 session 仍有效的中途檢查（`CronCreate` 的 `durable: true` 或監控腳本）。其餘（中間、明顯不過、任何改動、未簽或缺欄）一律停在閘門；除此之外 MUST NOT 觸發任何花錢或長跑計算。

## 5. 卡住不停手，但沒事可試就停

每個未完成目標以 `pwsh -NoProfile -File <plugin-root>/scripts/research_run.ps1 recovery resume --cwd <目標專案> --ledger-run <ledger run> --policy-run-id <policy lock ID> --host claude` 重建跨工具狀態；兩種 ID 可不同，多個 policy lock 可重複提供。此入口輸出原始 machine-readable Recovery JSON。對每個尚未終態的 Council/Web dispatch，各做一次有期限、status-only 的 Recovery watch：`python <plugin-root>/scripts/sle_recovery.py watch --cwd <目標專案> --target-type <council|web> --target-id <dispatch_id> --deadline <該次觀測的 Unix deadline> --timeout <秒數> --run-id <policy lock ID>`；`deadline` 取該次觀測的明確截止時間，`timeout` 不得超過其剩餘時間。每個 dispatch 每次恢復最多觀測一次，不得用迴圈輪詢、無限等待、延長既有 deadline 或由 watchdog 自行重派。若輸出 `COLLECT_REQUIRED`，只依輸出的 owner action 收集／對帳，不新派同一 dispatch。遇到失敗或帳本缺口，依輸出的 Recovery action 與 `check_goal_ledger.py gap-plan` 繼續，只在 closure receipt 證明已列舉且無未知項時關閉該單一路線；`UNKNOWN` 留在待查狀態並繼續其他獨立且已授權目標。硬煞車、全域資源暫停、授權與預算限制優先；外部副作用狀態不明時標記未解，不自動重播。

讀 JSON 時以 `event_plans[]` 的 `source.row.event_id` 綁定局部路線，以 `failure_class`、`actions[]` 與 `closure_receipt` 分別判斷失敗類型、可做步驟及掃描是否完整；`hard_pauses[]` 或 `closure=HARD_BLOCKED` 代表停止其明確影響範圍。`UNKNOWN` 只封住該路線的結論，只有另經核對不共享受阻資源、無科學依賴且有授權的目標才可續做。`execution_states` 是 action 執行帳本，不代表目標完成狀態。現有入口尚未提供獨立、機器可寫的 Autopilot 目標游標；恢復時必須重新讀凍結目標清單及逐項證據，不得聲稱已有程式級跨目標 watchdog 或自動排程。

一次只執行一個目標，預設依清單順序。若 Recovery 證明眼前只有局部路線受阻，或狀態仍為 `UNKNOWN`，不得把它標完成；可以把該目標保留為未完成，經核對科學依賴、共享資源、授權與預算後，接續下一個明確獨立且可執行的目標。回來恢復時回到原目標清單重新核對，不得因跳過局部阻塞而改寫目標、重設輪數或把缺證據當窮盡。全域資源暫停、全域授權及預算硬煞車不得跳過；局部 `HARD_BLOCKED` 僅停止受影響範圍，其他目標須先確認獨立且合法。**降級門檻只有一個：同一目標連續 3 個完整輪次無實質改善**（計數單位是目標不是根因），門檻之前在同一路徑正常重試。「無實質改善」沿用 `ADR-21`，並以該目標的判準為尺：要有問題消除或 failure scenario 實質緩解的新證據，改 severity、挪證據定位、調措辭不算。判準達成 → 記核對證據，換下一個目標。

達門檻後依序降級，不在同一層原地重試：① 換路徑（同目標、不同做法），計數歸零 ② 路徑窮盡 → 換下一個目標，原目標記「路徑已窮盡」＋判準卡在哪一條 ③ 全部達標或窮盡 → 停手，產出收尾報告。

plan 的三輪上限、ship 第 2 步的兩輪上限與 FAIL→PAUSE，在 autopilot 期間都解讀為「記錄後再試」，不是終止；plan 目標達降級門檻時照 plan「收斂時的風險分流」：非安全類帶已知風險往下，安全類停在待使用者裁定。**閘門停等例外**：先導判出中間或不合格後，MUST NOT 重跑先導或為過關改程式或門檻（先導因程式崩潰沒產出判定時照一般除錯）；停在閘門是該目標的終態「待使用者裁定」，不計入降級、不阻擋其他目標，「閘門後」task 留給使用者。

**每次換階段或換目標前，先重讀 `status.md` 的交接補充，逐字核對下一個目標的三欄，以磁碟內容為準。** 對話被壓縮後，記憶裡的紅線、死路、判準都可能走樣。

## 6. 收尾報告

使用者回來時先給這五項；第 1、2 項逐個目標寫，順序照清單，一個都不省（沒動到的標「未開始」）：

1. 每個目標做了什麼＋判準核到哪一步：達判準（附指令與實際輸出等證據）／部分達（哪一條沒過）／未達／判準待定
2. 卡在哪、根因判定、試了幾次
3. 替使用者做過的全部決策（採納方 / 證據 / 另一方異議）
4. 被改動的檔案路徑，逐一列出
5. Git 動作紀錄：每次 commit／push／archive 的分支、SHA、`git-check` 輸出（含 policy_sha）；沒做的標明原因（政策不允許、閘門未過、`hard_limits`）

有開跑或停在閘門時另加：起跑單路徑、工作編號、排程（或監控腳本）、花費上限、停損條件；停在閘門再附先導原始結論行。

交接補充會在使用者早上自己跑完 `ship` 第 6 步時被整段覆寫（TACTICAL 段），收尾報告的內容要自己留一份。
