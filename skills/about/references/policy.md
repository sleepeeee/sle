# SLE 政策（唯一入口）

SLE 的可調行為（council 席位與模型、派發形態、對話接續、審查輪數、Git 自主度）**只有一個權威**：`scripts/sle_policy.py` 解析出的生效政策。技能、腳本、宿主都問它，不各自記預設值。改行為＝改設定，不改程式、不改技能文字、不重新發布外掛。

## 層級（後蓋前，逐鍵合併）

| 層 | 檔案 | 誰改 |
|---|---|---|
| defaults | `scripts/sle_policy_defaults.json` | 隨 plugin 發布；改預設要走 spec＋bump |
| global | `~/.sle/policy.json`（`SLE_POLICY_GLOBAL` 可換路徑） | 使用者；外掛更新不碰 |
| project | `<專案根>/.rsx/policy.json` | 專案；專案根＝`--cwd` 往上找到 `.rsx` 或 `openspec` |
| run | `--set key=JSON`（可重複）／`SLE_POLICY_SET` | 單次；不落檔 |

`dogfood` 的 `--cwd` 鐵則照 AGENTS.md：政策檔與鎖落在 `--cwd` 的專案根，不是 plugin 本體。

## 常用命令（輸出皆 JSON；無效政策退出碼 2，不默默忽略）

```
python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_policy.py show|get <key>|explain <key> --cwd <cwd>
python .../sle_policy.py set <key> <JSON> --scope global|project [--cwd <cwd>]   # 寫入前驗證整份生效政策
python .../sle_policy.py unset <key> --scope ...      restore --scope ...（回上一版）   wizard --scope ...（互動）
python .../sle_policy.py validate|migrate --cwd <cwd>
python .../sle_policy.py lock --cwd <cwd> --run-id <id> [--reuse]     # 每輪開始鎖定；設定中途改，到下一次 lock 才生效；同輪重試加 --reuse 沿用原鎖
python .../sle_policy.py dispatch-plan --stage plan|ship|review|drift_hunt|muse --host claude|codex|gemini|agy --cwd <cwd> [--run-id <id>]   # --host 必填，輸出排除主駕駛同源臂（不自審）
python .../sle_policy.py git-check --action commit|push|archive [--gates-passed] [--purpose snapshot|release] --cwd <cwd>   # push 必帶 --purpose；snapshot＝未放行的審查快照，受 git.push_review_snapshots 約束
```

## 技能怎麼用

- 派審查席前跑 `dispatch-plan`（完整派發順序只寫在 [council.md](council.md)「派發卡」），照輸出的 `web`（網頁席位與命令形態）、`cli`、`order`、`max_rounds`、`fallback` 做；技能不自己判斷「預設派不派」。
- `--host` 負責排除同源 CLI。CLI 保留 `--subagent-available`／`--no-subagent-available` 向下相容；這些舊式旗標只記錄呼叫端聲明，不構成觀測。沒有新鮮、同 run 的 host receipt 時，正向聲明仍回 `fallback: unknown` 與 `HOST_TOOL_PROBE` typed action；明確 `--no-subagent-available` 則優先停用該 fallback 並回 `DECLARED_UNAVAILABLE`，但不冒充新鮮 host receipt。Codex adapter 依 action 的 tool／host 執行探測；先用 `sle_recovery.py execute` 持久化 intent，再把同 run、action ID、host、capability、tool、status、`observed_at_epoch` 寫入 `recovery/<run-id>/receipts/<action-id>.json`，跑 `finish-host-action` 對帳，最後跑 `capability-observe --cwd <cwd> --run-id <同 id> --host codex --probe-receipt <receipt>` 建立不超過 5 分鐘的 receipt，再重跑 `dispatch-plan`。明確 `failed` receipt 最多允許第二次探測；狀態不明的 intent 不重播，兩次均失敗則標 probe budget exhausted 並維持 UNKNOWN。其他未驗證宿主保留 unknown；required named provider 義務優先。Direct Seat admission 仍是席位資格來源；host receipt 只證明當下工具清冊探測。
- commit／push／archive 前跑 `git-check`；`allow:false` 就不做。`hard_limits` 永遠適用（強推、改寫歷史、刪遠端分支、提交範圍外檔案或秘密、繞過 review／release land／研究帳本／放行、未授權遠端），**不是政策鍵，任何層都放寬不了**。
- 每輪（plan 的一輪審查、ship 的審查階段）開始 `lock`，之後用 `--run-id` 讀；`git-check` 與 `hard_limits` 永遠讀即時政策（不吃鎖）：撤回授權要立刻生效；其他鍵才依輪鎖定。外掛升級後舊鎖若不再通過新版驗證會被拒（重新 `lock` 開新一輪即可）。鎖在 `.rsx/run/policy/<id>.json`，帶來源與 sha，回報與 log 引用這個 sha。
- 看實際生效值與來源：`explain <key>`；看哪些鍵由程式機械強制：`enforced`。

## 機械強制到哪裡（誠實揭露）

- `dispatch-plan`：每次即時觀測 Codex/Gemini CLI quota、ChatGPT/Gemini Web bridge，以及同一 `--run-id` 的本輪 CLI failure／PAUSE 記錄；quota/bridge 探測錯誤保留 `unknown`。Web 與 CLI 各自降級：Gemini Web 只在 ChatGPT bridge 明確 unavailable、或同 run、同階段命令的 ChatGPT 最新結清結果是 UNAVAILABLE（真的送出後失敗；`not_sent`、cross_review 失敗不算，後續成功即清除；ENV_ERROR／RESULT_LOST 不寫 log 列，目前偵測不到），且 Gemini Web bridge ready 時列入（`fallback_reasons`），同時把該 ChatGPT 席移出可派清單；CLI 耗盡或失敗只進 `cli_degraded`、不牽動 Web；每個非自審 CLI 臂都明確失效且沒有重試次數時回 `fallback-only`，交給降級階梯。Codex／Gemini 的 unknown 是探測失敗，不列入計畫；Claude 臂天生沒有非推論探測，unknown 列入計畫、派發即探測，所以三種主代理都派得到另外兩家（`council.py` 直接派發用同一規則），失敗留下的 log 成為下一輪的 recent failure。CLI 在派發途中失敗後，用**同一** `--run-id` 重跑 `dispatch-plan` 更新 `cli_degraded` 與補位；發現 `PAUSE`／`blocked` 或 `dispatch_status=pause-no-eligible-resource` 必須保存現場並停止，不可改走 fallback。派發端再即時重驗，觀測與觸發原因會存進 fallback 派發 state／Council log。
- `web_seat.py dispatch`：必須帶 `--policy-stage <階段>`；fallback／required Web 席另必須帶 `--policy-host` 與同輪 `--policy-run-id`，即時資源觀測需符合 schema、新鮮度及 host／stage／policy SHA／run-id。CLI `council.py` 一律帶 `--policy-host`；它用同一份 host-aware `dispatch-plan` 檢查 CLI 席位、階段與命令矩陣、資源狀態及 required Web 停止條件。不符回 `policy_denied`（exit 4）；同 run 硬煞車另依 council.md 的三類拒絕分流。`review`／`drift_hunt` 階段不可設 `merged`（合併派發只屬於 plan／ship）。入口解析使用 argparse（`--flag=value`、縮寫都擋得住）。帶 `--policy-run-id <id>` 時只使用該輪鎖定政策。
- `council.py`：派 CLI 臂前依政策檢查席位啟閉與階段 dispatch=off（`--policy-stage` 沒給就以 `--command` 當階段），不符分三類：用法／政策錯誤 exit 2；該臂資源不可用或同 run 重試達上限（`CLI_RETRY_LIMIT`＝2，額度牆 rate_limit 不重試）exit 3 並記 `unavailable`；同 run 硬煞車或 required Web 不可用 `EXIT_PAUSE` 並記 `gate_paused`（細節見 council.md）；`[POLICY-DENIED]`；`--cwd`／`--policy-run-id` 在載入前預掃，模型表讀鎖定值或專案層；`--self-check` 一律用隔離預設政策。
- 研究帳本 v2 gate（`check_goal_ledger.py`）：第一／二／三關各要 ≥2 個**獨立席位**（以 context 計）；模型家族不同標「異質」、相同標「同源」，**異質只是標示、不是硬閘門**（使用者取捨：不因湊不出異質就擋死研究），輸出照實寫每關多樣性。細節與信任邊界見 research-run 的 `references/direct-seat-v2.md`。
- `sle_policy.py` 所有寫入（lock／set／unset／restore／migrate）最後都經 `_guard_dest` 拒絕落在 plugin 本體內的目的檔（含 `SLE_POLICY_GLOBAL` 指過去）。
- 已知限制：merged 階段允許單項 `review`／`drift_hunt` 補派（缺項重派），`web_seat.py` 不驗前次派發狀態，「確實是缺項」屬技能層規則；`policy_sha`（及有鎖時的 `policy_run_id`）會寫進 CLI 臂 log 與網頁席位 dispatch state／dispatch 起始列，後續的 collect／supplement 列沿用 state 裡的值。
- `council_arms.py`：模型、思考強度、額度門檻、備援讀 `council.models`（含專案層）。
- **審查輪數的唯一語意**（plan、ship、research-run、自身改造、有沒有開 change 都一樣）：設計／計畫審查最多 `max_rounds.plan`（3）輪，實作／成果審查最多 `max_rounds.ship`（2）輪；是上限不是下限，全席 `PROCEED` 就停。按「實質審查階段」計：同輪可含多席、review、drift-hunt；補位、傳輸恢復、終驗、核對原始資料、重跑測試、v2 帳的 close-incomplete／successor-admit 收尾席（不放行任何主張）不算一輪；delta review、補充審查、改名、重開 change／invocation、換代理角色都不重置也不另計。上限用完：處置最後一批有效 finding，修不掉的寫已知風險後繼續（設計）或驗收收尾（成果）；研究資格不足就關閉該正式路線、成果標 exploratory；碰授權、資安、資料破壞、預算、不可逆副作用只停受影響的操作。用完不是 PASS。低風險探索、文獻、既有資料分析、可逆小修與一般除錯不必啟動正式審查或開 change。只有使用者明說才可加輪；`max_rounds` 設定歸使用者，agent 不得自行調高。在途 Goal／change 沿用已記的輪數，已超過新上限的不再派實質審查、直接進處置收尾；歷史輪數查不到就照實寫「無法核實」，不歸零也不補造。
- 其餘鍵（輪數、順序、fallback、Git）由技能照 `dispatch-plan`／`git-check` 輸出執行，沒有程式替它擋；`enforced` 子命令列出哪些有。
- 不支援的組合會被拒絕並說明（例如 CLI 席位設 `merged`：只有網頁席位能合併派發；muse 沒有可合併的對象）。

## 宿主差異

政策檔與解析程式四宿主共用（Claude Code、Codex、Gemini、Antigravity）。`--host` 只排除同源 CLI，不當作工具能力證據；只有新鮮 host-adapter receipt 才能把 subagent fallback 標為可用。未註冊或未觀測的宿主輸出 `unknown` 和 probe action，不能被採計為可用或不存在。plugin 載入方式與快取見 `RELEASE.md`。

## 預設值（改前先 `show` 看生效值，這裡不抄）

預設意圖：ChatGPT 網頁席位預設派發（非必要席）；plan／ship 合併派發 review＋drift_hunt、獨立 review／drift-hunt 只跑指定技能；muse 派 GPT 並開新對話；同一 change 預設接續同一對話（延續審查不是盲審）；Git 預設允許自主 commit／push。
