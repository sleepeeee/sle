---
name: drift-hunt
description: 掃描變更的連帶影響與漂移，只列不改；plan 與 ship 會呼叫它取得資訊，但它不擋路。
argument-hint: '[--arm {auto|codex|gemini|claude|<網頁席位名>|both}] [--prompt-limit N]'
---

# sle / drift-hunt

回答「改了 X，還有誰會跟著過時？」可獨立使用，也由 `/sle:plan`、`/sle:ship` 呼叫。

## 原則

1. **只看不動。** 只列出漂移，不改任何檔案（包含 `Reviewed` 欄）。
2. **寧可多報，但每條都核實。** 外部臂會湊數：主代理逐條驗證、刪掉假的；`literal` 找不到的，先想是不是 `contract` 再刪。
3. **沒掃完不等於沒漂移。** 臂掛了、超出範圍、輸出是空的，都照實回報「沒掃完」和原因，不當成零漂移。
4. **只提供資訊，不擋路。** 能不能放行由 `/sle:review` 決定。這次改動造成的，主代理修掉或寫進 tasks；以前就有的記下來就好。
5. **報告只代表掃描當下。** 東西改了就過期；重跑另開新檔，不覆寫舊的。

## 怎麼跑

1. 以 [`prompts/drift_hunt.md`](../../prompts/drift_hunt.md) 為範本組出給掃描臂的 prompt，填三個空格：`{{TARGET_LABEL}}`（change 名；plan 階段要標明）、`{{USER_FOCUS}}`、`{{REVIEW_INPUT}}`（改動檔絕對路徑＋≤300 字摘要＋`SCAN_ROOTS`，不貼全文）。範本裡的 `${CLAUDE_PLUGIN_ROOT}` 也要由你在派發前換成 plugin 根**絕對路徑**——宿主只对 SKILL.md 做變數替換、不對 prompt 範本做，留字面進派發單等於給席位一條讀不到正本的斷頭路。

   `REVIEW_INPUT` **另附 `.rsx/` 完整機械清單檔案的絕對路徑**：清單含檔名＋bytes＋mtime，由主代理用 `ls`／`stat` 等級的指令產生，MUST NOT 由 LLM 摘要或挑重點。每次呼叫以唯一檔名放在 `<cwd>/.rsx/run/review/`，寫完才派工；將 `<cwd>` 列入 `SCAN_ROOTS`，所有席位與補位結束前不得移除或覆寫。席位讀不到清單時回 `incomplete-verification`。席位只拿改動檔時看不到專案級累積；清單存檔可避開派工長度上限。

   用外掛內的 `python <外掛>/scripts/drift_inventory.py --cwd <專案根>` 產生唯一清單。研究 v2 盲審用 `direct_seat.py inventory --cwd <專案根> --run <帳本目錄>`，輸出清單路徑、雜湊和 bytes。它保留每筆 metadata，對已登記的他席報告個別以代號代換其檔名，保留所在資料夾與副檔名。兩席共用同一份清單。

   清單記錄目錄、空目錄與其他檔案的 `path`、`type`、`bytes`、`mtime_ns`，含連結的 `target` 或 `target_error`。連結及重解析點只列本身，**不得展開其目標**。席位可以看 `run/council`、`run/tmp` 的 metadata，**不得開啟其內容**。唯一定版清單完整寫入才公開，生成失敗時不派工。

   派發單成形長這樣（每個根用 council.py 的 `--scan-root` 逐條宣告（可重複；下方 prompt 內的 `SCAN_ROOTS：` 行只是說明、不再解析）；白名單正本在 plugin 內，不列進席位就讀不到、只能回 `incomplete-verification`）：

   ```
   SCAN_ROOTS：C:/some/project
   SCAN_ROOTS：<SLE plugin 根目錄絕對路徑>
   改動檔：C:/some/project/scripts/x.py（逐條絕對路徑）
   摘要：≤300 字
   .rsx/ 完整機械清單（原始 metadata、未摘要）：C:/some/project/.rsx/run/review/<本輪唯一檔名>.jsonl
   清單中的 run/council、run/tmp 只看檔名與 metadata，不得開啟內容；必要證據不可讀時回 incomplete-verification。
   ```
2. 用 `council.py` 派掃描臂（**先判斷難度再派（準則與額度政策只在 [council.md](../about/references/council.md)「選難度」一節），帶 `--difficulty easy|normal|hard`；`council.py` 自己依額度套 saver，不必先跑 `--quota`、不必記門檻。**gemini 臂撞額度牆時 `council.py` 會自動換下一個額度群組的模型（不含 gpt；現在後備只剩 claude 家族＝同源席位，回報須標明（Codex 開車時為雙席同源）），不必手動，也不要因此改派子代理。臂的選法、監看與故障處理照 [council.md](../about/references/council.md)（每次 drift-hunt 均帶 `--command drift_hunt` 和 `--policy-host <目前宿主>`；研究 goal 接收模式另見 `sle:research-run`）。跑的期間看 live log，log 暫時不長不代表掛了，等 council 自己結束。
   本輪政策鎖：被 plan／ship 呼叫時沿用它們那輪的 run-id；獨立呼叫先 `sle_policy.py lock --cwd <cwd> --run-id <change>-drift-<序>`，之後 `council.py`／`web_seat.py` 都帶 `--policy-run-id <同 id>`。
   網頁席位依政策派（先跑 `python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_policy.py dispatch-plan --stage <plan|ship|review|drift_hunt|muse> --host <claude|codex|gemini|agy> --cwd <cwd>`；輸出含即時資源狀態，若條件觸發才列 Gemini Web；形態通常是 `drift_hunt`，plan／ship 階段由政策決定是否併入 `review+drift_hunt`）：`web_seat.py <seat> dispatch --policy-stage <階段> --policy-host <目前宿主> --command drift_hunt --inventory-file <本輪清單>`，流程與降級只在 [council.md](../about/references/council.md)「網頁席位」一節；同一變更的後續輪可帶 `--continue-from` 接續同一個對話（見 council.md）；它與其他臂同樣是「列出來給主代理逐條核實」，高層漂移（使命、架構、策略、研究方向、證據層級、契約）以它回程的 `strategic_findings`／`findings` 為線索，**重大漂移必須納入 review 裁決**，不因 drift-hunt 本身不擋放行就忽略。
3. 核實後照 [`templates/drift-hunt.md`](../../templates/drift-hunt.md) 落檔 `.rsx/drift-hunts/<change>.md`（獨立呼叫用 `adhoc-<YYYYMMDD-HHMM>.md`），重跑用 `<change>-2.md`、`-3.md`。
4. 回給呼叫方：狀態（`COMPLETED`；沒掃完回 `PAUSE`＋原因，例如 `incomplete-verification`、`orphan_reap_failed`）、各席實際由誰執行、報告路徑、這次改動造成且還沒修的條目。
