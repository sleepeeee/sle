---
name: drift-hunt
description: 掃描變更的連帶影響與漂移，只列不改；plan 與 ship 會呼叫它取得資訊，但它不擋路。
argument-hint: '[--arm {auto|codex|gemini|claude|both}] [--prompt-limit N]'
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

1. 以 [`prompts/drift_hunt.md`](../../prompts/drift_hunt.md) 為範本組出給掃描臂的 prompt，填三個空格：`{{TARGET_LABEL}}`（change 名；plan 階段要標明）、`{{USER_FOCUS}}`、`{{REVIEW_INPUT}}`（改動檔絕對路徑＋≤300 字摘要＋`SCAN_ROOTS`，不貼全文）。
2. 用 `council.py` 派掃描臂（**先判斷難度再派，不要預設 normal**：碰設計取捨／跨多檔或跨模組／安全或資料遺失／上一輪被打回 → `hard`；單檔小改／文件／純確認事實 → `easy`；其餘 `normal`。額度 <30% 且不是 easy → `saver`。gemini 臂撞額度牆時 `council.py` 會自動換下一個額度群組的模型（不含 gpt），不必手動，也不要因此改派子代理。先 `--quota`；剩餘 <30% 帶 `--tier saver`（easy 題維持 easy），其餘依題目難度帶 `--tier easy|normal|hard`，準則見 council.md；不帶＝normal）；臂的選法、監看與故障處理照 [council.md](../about/references/council.md)（研究 goal 接收模式要帶 `--command drift_hunt`，見 `sle:research-run`）。跑的期間看 live log，log 暫時不長不代表掛了，等 council 自己結束。
3. 核實後照 [`templates/drift-hunt.md`](../../templates/drift-hunt.md) 落檔 `.rsx/drift-hunts/<change>.md`（獨立呼叫用 `adhoc-<YYYYMMDD-HHMM>.md`），重跑用 `<change>-2.md`、`-3.md`。
4. 回給呼叫方：狀態（`COMPLETED`；沒掃完回 `PAUSE`＋原因，例如 `incomplete-verification`、`orphan_reap_failed`）、各席實際由誰執行、報告路徑、這次改動造成且還沒修的條目。
