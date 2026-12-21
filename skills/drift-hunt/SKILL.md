---
name: drift-hunt
description: 掃描變更的連帶影響，追查漂移根因並建議如何避免重複維護。唯讀，不裁決放行。
---

# sle / drift-hunt

改了這裡，誰會過時？下次能否只改一處？獨立使用及 Plan、Ship、研究派席都沿用[如何避免再漂移](../../prompts/drift_hunt.md#如何避免再漂移)。向網頁席、補位席或自然語言席派發時，把這段問題帶入本次關注方向。

派席（何時派、怎麼派、降級、回程處置、研究三關、輪數）只看[派席手冊](../about/references/seats.md)，這裡不重抄。研究收尾的漂移掃描沿用當輪完整盲審清單，請各席查連帶影響、漏項及未掃範圍，主代理逐一核實。

## 原則

1. **只看不動。** 提出發現與預防建議，不改任何檔案（包含 `Reviewed` 欄）。
2. **寧可多報，但每條都核實。** 外部臂會湊數：主代理逐條驗證、刪掉假的；`literal` 找不到的，先想是不是 `contract` 再刪。
3. **沒掃完不等於沒漂移。** 臂掛了、超出範圍、輸出是空的，都照實回報「沒掃完」和原因，不當成零漂移。
4. **只提供資訊，不擋路。** 能不能放行由 `/sle:review` 決定。模型席算在呼叫方當輪裡（在題目裡寫明同一變更和輪次），不是額外一輪。這次改動造成的，主代理修掉或寫進 tasks；以前就有的記下來就好。
5. **報告只代表掃描當下。** 東西改了就過期；重跑另開新檔，不覆寫舊的。

## 怎麼跑

1. 以 [`prompts/drift_hunt.md`](../../prompts/drift_hunt.md) 為範本組出給掃描席的 prompt，填 `{{TARGET_LABEL}}`（change 名）、`{{USER_FOCUS}}`、`{{REVIEW_INPUT}}`（改動檔絕對路徑＋改動摘要＋讀取範圍目錄，不貼全文）。範本裡的 `${CLAUDE_PLUGIN_ROOT}` 派發前換成 plugin 根絕對路徑。

   `REVIEW_INPUT` 另附 `.rsx/` 完整機械清單檔的絕對路徑：用 `python ${CLAUDE_PLUGIN_ROOT}/scripts/drift_inventory.py --cwd <專案根>` 產生，內容是原始 metadata，不由 LLM 摘要或挑重點；以唯一檔名放在 `<cwd>/.rsx/run/review/`，寫完才派工，所有席位結束前不得移除或覆寫，並把 `<cwd>` 列入讀取範圍。清單記錄 `path`、`type`、`bytes`、`mtime_ns`，連結只列本身、不展開目標；依[清單讀取邊界](../../prompts/drift_hunt.md)限制讀取。完整核對的席位共用同一清單，生成失敗時不派工。網頁席不傳本機清單，僅採信已取得材料的部分結論，清單由可讀取的本機席補查，無人可查即標未完成。
2. 依[派席手冊](../about/references/seats.md)以 `--kind drift` 派出。核實後照 [`templates/drift-hunt.md`](../../templates/drift-hunt.md) 落檔 `.rsx/drift-hunts/<change>.md`（獨立呼叫用 `adhoc-<YYYYMMDD-HHMM>.md`），重跑用 `<change>-2.md`、`-3.md`。
3. 高層漂移（使命、架構、策略、研究方向、證據層級、契約）以席位回程的 `strategic_findings`／`findings` 為線索；重大漂移不因 drift-hunt 不擋放行就忽略，交回呼叫方處置。
4. 回給呼叫方：各席實際由誰執行、沒掃完的原因（例如清單讀不到）、報告路徑、這次改動造成且還沒修的條目。
