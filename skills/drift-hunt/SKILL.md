---
name: drift-hunt
description: 掃描變更的連帶影響與漂移，只列不改；plan 先跑它取得資訊，但它不是阻擋閘門。
argument-hint: '[--arm {auto|codex|gemini|claude|both}] [--prompt-limit N]'
---

# sle / drift-hunt

回答「改了 X，誰會跟著漂？」只讀掃描，不修改檔案。可獨立使用，也可由 `/sle:plan` 預掃或 `/sle:ship` 驗掃呼叫。

## 執行

1. 讀取 `{{REVIEW_INPUT}}` 列出的絕對路徑，再建立 drift-hunt prompt。
2. 依 `council-arm-routing` 使用可用掃描臂。外部臂失敗時照降級階梯補位：一臂掛派一個 subagent（優先 `subagent_type="verifier"`，不可用則 `general-purpose` 並顯式帶 `model="sonnet"`）、兩臂都掛派兩個、subagent 也壞就先修執行環境再補回；若拿到 `[HEALTH-PROBE]` 診斷先依風險分級分流。完整階梯與健康探針分流準則見 [../about/references/council.md](../about/references/council.md)。
3. 每條 finding 記 `file / line / old_ref / why / type / scope`；`type` 為 `literal` 或 `contract`，`scope` 為 `current-change`、`unrelated` 或 `unknown`。
4. 主代理核實 finding 後，依既有模板落檔 `.rsx/drift-hunts/<change>.md`；同 change 重跑使用新檔名，不覆寫歷史。
5. 回傳固定 block：`status / failed_arm / evidence / replaces_arm / pause_reason / verdicts`。

## Plan 語意

plan 每輪先跑 drift-hunt，再跑 review。drift-hunt 的 finding、阻擋數或 `COMPLETED` 狀態都只提供資訊，**不得單獨停止 plan、跳過 review 或要求使用者裁決**。主代理可把已核實的資訊納入計畫修正，但放行與輪次只由 review 決定。

plan 階段若 finding 只是 tasks 已列明、尚未 apply 的預期落差，可略過並引用精確 task；tasks 未涵蓋的缺口仍要列出。

## 獨立或 ship 呼叫

獨立呼叫攤出完整報告；ship 呼叫則把結果交給 ship 主代理驗證與修正。drift-hunt 永遠只列不改，不負責 commit、archive 或修改 `Reviewed` 欄位。

## 追溯

log、trace、暫存 prompt 與報告落在既有 `.rsx/run/`、`.rsx/drift-hunts/` 路徑。若執行環境失敗，誠實回傳 `PAUSE` 與 evidence，不把空輸出當成零漂移。
