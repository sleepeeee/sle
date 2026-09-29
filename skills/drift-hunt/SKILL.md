---
name: drift-hunt
description: 掃描變更的連帶影響與漂移，只列不改；plan 先跑它取得資訊，但它不是阻擋閘門。
argument-hint: '[--arm {auto|codex|gemini|claude|both}] [--prompt-limit N]'
---

# sle / drift-hunt

回答「改了 X，誰會跟著漂？」只讀掃描，不修改檔案。可獨立使用，也可由 `/sle:plan` 預掃或 `/sle:ship` 驗掃呼叫。

## 執行

1. 讀取 `{{REVIEW_INPUT}}` 列出的絕對路徑與 `SCAN_ROOTS`（絕對路徑根目錄＋用途），再建立 drift-hunt prompt；缺 `SCAN_ROOTS` 不得派發。
2. 依 `council-arm-routing` 使用可用掃描臂。外部臂失敗時照降級階梯補位：一臂掛派一個 subagent（優先 `subagent_type="verifier"`，不可用則 `general-purpose` 並顯式帶 `model="sonnet"`）、兩臂都掛派兩個、subagent 也壞就先修執行環境再補回；若拿到 `[HEALTH-PROBE]` 診斷先依風險分級分流。完整階梯、九條失敗分診表與健康探針分流準則見 [../about/references/council.md](../about/references/council.md)。
   - 例外：`status=orphan_reap_failed`、`exit=8`、`phase=PAUSE` 且 recovery cleanup failed 時，立即回 `status: PAUSE`、`pause_reason: required-review-seats-unavailable` 與 root PID／trace evidence；同次 invocation 不派替代臂，不把空輸出當成零漂移。
3. **監看與分診**：派工前跑 `env | grep ^SLE_ | sort`（時間相關只有 `SLE_IDLE_TIMEOUT_S` 生效；三臂沒有總時長上限，`--timeout`／`SLE_CODEX_TIMEOUT_S` 已退役）。`--prompt-file`／`--cwd` 一律絕對路徑。外部臂唯一的 mid-run 觀察窗口是 live log：

   ```bash
   tail -f "<cwd>/.rsx/run/council/live.<arm>.log"
   ```

   背景指令 **MUST NOT 接 `| tail -N`**（`tail` 吃完全部輸入才吐，輸出檔會全程 0 bytes、被誤判成掛掉）。**輸出檔 0 bytes 而 live log 還在長 ＝ 沒掛**，讓它跑、不要外層包固定秒數的 `timeout`。檔名是 `live.[<command>.]<arm>.log`，`--command` 預設 `review` 時不帶前綴；不確定看哪個就 `ls -t <cwd>/.rsx/run/council/live.*.log | head -3`。live log 每次 run 會被覆寫，事後驗屍改看 `.rsx/run/council/traces/`。exit 非 0 時先讀 [九條失敗分診表](../about/references/council.md) 再決定重試或補位。
4. 每條 finding 記 `file / line / old_ref / why / type / scope`；`type` 為 `literal` 或 `contract`，`scope` 為 `current-change`、`unrelated` 或 `unknown`。
5. 主代理核實 finding 後，依既有模板落檔 `.rsx/drift-hunts/<change>.md`；同 change 重跑使用新檔名 `<change>-N.md`（N 從 2 起算，例：`<change>-2.md`、`<change>-3.md`），不得覆寫或 append 歷史報告。
6. 回傳固定 block：`status / failed_arm / evidence / replaces_arm / pause_reason / verdicts`；`orphan_reap_failed` 不得填 `replaces_arm` 或產生成功 verdict。

## Plan 語意

plan 每輪先跑 drift-hunt，再跑 review。drift-hunt 的 finding、阻擋數或 `COMPLETED` 狀態都只提供資訊，**不得單獨停止 plan、跳過 review 或要求使用者裁決**——但仍必跑：它與 review 的偵測面不重疊，跳過就可能讓計畫審到全席 PROCEED、同時與既有資產互相矛盾而無人發現。主代理可把已核實的資訊納入計畫修正；放行只由 review 決定，輪次計入則需同時具備 drift-hunt 報告與 review verdict（定義見 `plan/SKILL.md`）。

**報告有時效**：它反映的是掃描當下的計畫檔狀態，不是「這個 change」這件事本身。計畫檔一被修正，上一份報告就過期——修正後的再審是新的一輪，要重跑，不能引用舊報告當本輪產物。

plan 階段若 finding 只是 tasks 已列明、尚未 apply 的預期落差，可略過並引用精確 task；tasks 未涵蓋的缺口仍要列出。

漂移獵人只能在 `SCAN_ROOTS` 下讀取／搜尋。禁止 `find /`、`find C:\`、`Get-ChildItem C:\ -Recurse` 或未限定根目錄的等價全機掃描；根目錄不存在或需要越界時回 `incomplete-verification`／`PAUSE`，不得把空結果當成零漂移。

## 獨立或 ship 呼叫

獨立呼叫攤出完整報告；ship 呼叫則把結果交給 ship 主代理驗證與修正。drift-hunt 永遠只列不改，不負責 commit、archive 或修改 `Reviewed` 欄位。

## 追溯

log、trace、暫存 prompt 與報告落在既有 `.rsx/run/`、`.rsx/drift-hunts/` 路徑。若執行環境失敗，誠實回傳 `PAUSE` 與 evidence，不把空輸出當成零漂移。
