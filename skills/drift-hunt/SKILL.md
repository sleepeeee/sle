---
name: drift-hunt
description: 掃描變更的連帶影響，追查漂移根因並建議如何避免重複維護。唯讀，不裁決放行。
argument-hint: '[--arm {auto|codex|gemini|claude|<網頁席位名>|both}] [--prompt-limit N]'
---

# sle / drift-hunt

改了這裡，誰會過時？下次能否只改一處？獨立使用及 Plan、Ship、研究派席都沿用[如何避免再漂移](../../prompts/drift_hunt.md#如何避免再漂移)。向網頁席、補位席或自然語言席派發時，把這段問題帶入本次關注方向。

Trust 新研究三關依[研究派席](../research-run/references/research-seats.md)。沿用當輪完整盲審清單，請各席查連帶影響、漏項及未掃範圍，主代理逐一核實。略過下方一般範本、派發指令與回覆格式。

## 原則

1. **只看不動。** 提出發現與預防建議，不改任何檔案（包含 `Reviewed` 欄）。
2. **寧可多報，但每條都核實。** 外部臂會湊數：主代理逐條驗證、刪掉假的；`literal` 找不到的，先想是不是 `contract` 再刪。
3. **沒掃完不等於沒漂移。** 臂掛了、超出範圍、輸出是空的，都照實回報「沒掃完」和原因，不當成零漂移。
4. **只提供資訊，不擋路。** 能不能放行由 `/sle:review` 決定。模型席算在呼叫方當輪裡（帶同一個 `--change`／`--round`），不是額外一輪。這次改動造成的，主代理修掉或寫進 tasks；以前就有的記下來就好。
5. **報告只代表掃描當下。** 東西改了就過期；重跑另開新檔，不覆寫舊的。

## 怎麼跑

1. 以 [`prompts/drift_hunt.md`](../../prompts/drift_hunt.md) 為範本組出給掃描臂的 prompt，填三個空格：`{{TARGET_LABEL}}`（change 名；plan 階段要標明）、`{{USER_FOCUS}}`、`{{REVIEW_INPUT}}`（改動檔絕對路徑＋≤300 字摘要＋`SCAN_ROOTS`，不貼全文）。範本裡的 `${CLAUDE_PLUGIN_ROOT}` 派發前要由你換成 plugin 根絕對路徑（council.md「派發卡」第 8 點）。

   `REVIEW_INPUT` **另附 `.rsx/` 完整機械清單檔案的絕對路徑**：清單含檔名＋bytes＋mtime，由主代理用 `ls`／`stat` 等級的指令產生，MUST NOT 由 LLM 摘要或挑重點。每次呼叫以唯一檔名放在 `<cwd>/.rsx/run/review/`，寫完才派工；將 `<cwd>` 列入 `SCAN_ROOTS`，所有席位與補位結束前不得移除或覆寫。席位讀不到清單時回 `incomplete-verification`。席位只拿改動檔時看不到專案級累積；清單存檔可避開派工長度上限。

   用外掛內的 `python <外掛>/scripts/drift_inventory.py --cwd <專案根>` 產生唯一清單。Guarded v2 與 Trust 的研究盲審用 `direct_seat.py inventory --cwd <專案根> --run <研究目錄>`，輸出清單路徑、雜湊和 bytes。它保留每筆 metadata，將已收回的他席報告檔名逐一換成代號，保留所在資料夾與副檔名。各席共用同一份清單。

   清單記錄目錄、空目錄與其他檔案的 `path`、`type`、`bytes`、`mtime_ns`，含連結的 `target` 或 `target_error`。連結及重解析點只列本身，**不得展開其目標**。席位可以看 `run/council`、`run/tmp` 的 metadata，**不得開啟其內容**。唯一定版清單完整寫入才公開，生成失敗時不派工。

   派發單成形長這樣（讀取範圍用 `--scan-root` 傳，見 council.md「派發閘門」；下方 `SCAN_ROOTS：` 行只是說明；plugin 根目錄也要列進去，白名單正本在那裡，不列席位就讀不到、只能回 `incomplete-verification`）：

   ```
   SCAN_ROOTS：C:/some/project
   SCAN_ROOTS：<SLE plugin 根目錄絕對路徑>
   改動檔：C:/some/project/scripts/x.py（逐條絕對路徑）
   摘要：≤300 字
   .rsx/ 完整機械清單（原始 metadata、未摘要）：C:/some/project/.rsx/run/review/<本輪唯一檔名>.jsonl
   清單中的 run/council、run/tmp 只看檔名與 metadata，不得開啟內容；必要證據不可讀時回 incomplete-verification。
   ```
2. 用 `council.py` 派掃描臂，照 [council.md](../about/references/council.md)「派發卡」：先判斷難度再帶 `--difficulty easy|normal|hard`（準則與撞額度牆的處置、同源揭露只在 council.md，不要因此改派子代理）；每次 drift-hunt 均帶 `--command drift_hunt` 和 `--policy-host <目前宿主>`（研究 goal 接收模式另見 `sle:research-run`）。監看與故障分診看 [council-triage.md](../about/references/council-triage.md)。跑的期間看 live log，log 暫時不長不代表掛了，等 council 自己結束。
   本輪政策鎖：被 plan／ship 呼叫時沿用它們那輪的 run-id；獨立呼叫的 run-id 用 `<change>-drift-<序>`，鎖與 `dispatch-plan` 照派發卡，之後 `council.py`／`web_seat.py` 都帶同一個 `--policy-run-id`。
   網頁席位依 `dispatch-plan` 的 `web` 派（形態通常是 `drift_hunt`，plan／ship 階段由政策決定是否併入 `review+drift_hunt`）：`web_seat.py <seat> dispatch --policy-stage <階段> --policy-host <目前宿主> --policy-run-id <本輪 run-id> --command drift_hunt --inventory-file <本輪清單>`，流程與降級只在 [council.md](../about/references/council.md)「網頁席位」一節；同一變更的後續輪可帶 `--continue-from`（延續審查，非盲審，須標明；見 council.md）；它與其他臂同樣是「列出來給主代理逐條核實」，高層漂移（使命、架構、策略、研究方向、證據層級、契約）以它回程的 `strategic_findings`／`findings` 為線索，重大漂移不因 drift-hunt 不擋放行就忽略：交回呼叫方，輪數還有剩就進 review，用完就由主代理處置（policy.md「審查輪數的唯一語意」）。
3. 核實後照 [`templates/drift-hunt.md`](../../templates/drift-hunt.md) 落檔 `.rsx/drift-hunts/<change>.md`（獨立呼叫用 `adhoc-<YYYYMMDD-HHMM>.md`），重跑用 `<change>-2.md`、`-3.md`。
4. 回給呼叫方：狀態（`COMPLETED`；沒掃完回 `PAUSE`＋原因，例如 `incomplete-verification`、`orphan_reap_failed`）、各席實際由誰執行、報告路徑、這次改動造成且還沒修的條目。
