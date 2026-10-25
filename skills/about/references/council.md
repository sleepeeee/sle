# 審查臂操作手冊：council.py 怎麼叫、怎麼看、壞了怎麼辦

review、drift-hunt、muse、plan、autopilot 叫外部審查臂（codex／gemini／claude）時，監看、故障分診、降級補位都只看這一份；各技能只留一句指過來。改行為或新增失敗模式時只改這裡。council.py 的內部實作看程式檔頭 docstring，不在此重抄。

## 目錄

- 第一節：跑起來之後怎麼看、掛了怎麼分診（排障先看這節）
- 臂路由與 exit code
- 外部臂失敗的降級階梯
- 拿到健康探針證據後怎麼分流
- file-path mode 的掃描邊界
- muse 的例外參數
- log 與 trace 位置

## 第一節：跑起來之後怎麼看、掛了怎麼分診

### 監看：唯一的 mid-run 觀察窗口是 live log

```bash
tail -f "<cwd>/.rsx/run/council/live.<arm>.log"
```

檔名規則 `live.[<command>.]<arm>.log`：`--command review`（預設值，也是 drift-hunt 與 autopilot 實際傳的值）不帶前綴 → `live.codex.log`；`--command muse` → `live.muse.codex.log`。三臂（codex／gemini／claude）都有。例外：研究 goal 接收模式的 drift-hunt 帶 `--command drift_hunt`（`check_goal_ledger.py` 靠它分類），live 檔是 `live.drift_hunt.<arm>.log`。

紀律（每一條都曾造成誤判）：

1. **背景指令 MUST NOT 接 `| tail -N`。** `tail` 要吃完全部輸入才吐，被監看的任務輸出檔會全程 0 bytes，看起來像掛了，其實 live log 正在長。
2. **council.py 的 stdout 不是觀察窗口**，verdict 要等臂結束才出來。判斷「還活著嗎」看 live log 的 mtime 有沒有前進，不看輸出檔大小。
3. **log 暫時不長不代表掛了，不得提早 `TaskStop`。** 三臂都沒有總時長上限：不要外層包固定秒數的 `timeout`、也不要看跑很久就手動停，那會切掉還在產出的臂。唯一的時間型截斷是閒置 watchdog：距最後一次新輸出超過 `SLE_IDLE_TIMEOUT_S`（預設 600 秒）council 自己中止（exit 7，`[ARM-IDLE: <arm>]`）。
4. **結束用 `TaskOutput(block=true)` 收結果**，不輪詢猜進度。

live log 檔名固定、每次 run 會被蓋掉，**下一次 run 會蓋掉失敗現場**。事後驗屍看 traces（見最後一節）。

### 派工前先確認生效的環境覆寫

```bash
env | grep ^SLE_ | sort
```

`SLE_*` 覆寫會靜默改變行為而呼叫端看不到。時間相關只剩 `SLE_IDLE_TIMEOUT_S`（預設 600；設 0＝完全不截斷）。`--timeout`、`SLE_CODEX_TIMEOUT_S`、`SLE_CODEX_MIN_RUNG_S` 仍接受但不生效，傳了或設了會印一行 `[TIMEOUT-DEPRECATED]`，看到就清掉。`SLE_CODEX_MODEL`（pin 單一模型）會停用自動階梯，MUST NOT 常駐。

### 九條失敗分診表

按「先查什麼」排序。照錯的型態處置，最貴的一次是每輪空燒等待 × N 個席位，先花 60 秒分診。

| # | 症狀 | 真因 | 處置 |
|---|---|---|---|
| 1 | 輸出檔 0 bytes，但 live log 還在長 | 沒掛。監看看錯檔案，或背景指令接了 `\| tail -N` | 改 `tail -f` live log；拿掉管線 |
| 2 | 輸出檔 0 bytes ＋ traceback 有 `FileNotFoundError` | 呼叫端路徑錯（Bash 工作目錄跨呼叫延續，相對路徑會漂） | `--prompt-file`／`--cwd` 一律絕對路徑 |
| 3 | 舊 log 出現 exit 4、`[ARM-TIMEOUT]`、rung2 `budget_exhausted`、`[LADDER-BUDGET]` | 已停用：現行 council.py 不再產生；看到代表跑的是舊版 | 更新 plugin |
| 4 | exit 3，但 `log.<arm>.jsonl` 最後一筆 `chars` 是大數字 | 有產出、只是傳輸失敗 | 去 trace 撈 `event=="result"` 的 `result.response` 再判斷，不要當它沒回 |
| 5 | exit 7 | 早夭（60 秒 0 event）**或**啟動後閒置超過 `SLE_IDLE_TIMEOUT_S`，兩者同碼；閒置三臂都適用，60 秒早夭不套 claude 臂 | 看 live log 最後一次輸出時間分辨；確係啟動慢用 `--early-fail-s 0`；確係臂在跑長時間不出聲的工具，當次調大 `SLE_IDLE_TIMEOUT_S` |
| 6 | 完全無輸出、連 live log 都沒建立、掛很久 | spawn 前卡死（binary resolver／Headroom preflight），閒置 watchdog 還沒開始計時 | 超過 `SLE_IDLE_TIMEOUT_S` 仍沒有 live log，就停掉該背景任務走降級；不要外層包固定秒數的 `timeout` |
| 7 | 大面積 403/503、多席位同時掛 | 上游渠道熔斷，不是本機設定壞掉 | 照階梯退到第二級；同因連敗 ≥3 次直接換臂並在回報揭露獨立性偏差 |
| 8 | 症狀像站方熔斷，但只有 codex 臂中招 | 設定檔殘留 `SLE_CODEX_MODEL` pin 打到已下線模型（pin 一設就停用階梯，沒有備援） | 查各層設定清掉殘留 |
| 9 | exit 8／`phase=PAUSE`／`status=orphan_reap_failed` | 不是可安全補位的普通 CLI failure；Headroom 類的 exit 8 代表 council 已自動修復＋複檢過一次仍不健康 | 回 `PAUSE` ＋ evidence，同次 invocation 不派替代臂、不換級；照 stderr「下一步」那行的指令修，回 `status=ok` 後原指令原樣重跑 |

### 兩個最有用的欄位

- **`turn_failed_reason`**：臂被判失敗時優先記錄上游回報的實際錯誤訊息（codex 讀 `error.message`、gemini 讀 `result.error`），不是空泛的 status 列舉值。出現在失敗時的 stderr 與結構化 log，排障第一手線索。
- **`LADDER-SUMMARY`**：stderr 的逐級摘要（model／effort／死法／耗時）。兩級死法相同 ⇒ 路由或站方問題；第二級通過 ⇒ 是第一級模型的單一渠道問題。

## 臂路由與 exit code

`council-arm-routing` spec 是路由的唯一 SSOT，review／drift-hunt／muse／autopilot 都以「依 council-arm-routing」引用它。council.py 本身只管「能不能跑這個臂」，不偵測主駕駛；防自審的路由判斷住在技能層。

**主駕駛偵測**：看 `CLAUDECODE` env 三態——有 ＝ Claude Code 開車（召 codex＋gemini）；無且確認是 Codex ＝ Codex 開車（召 claude＋gemini）；都無法確認則 fail loud，要求顯式 `--arm`。**只認 `CLAUDECODE` 這個確切變數，不用 `CLAUDE_CODE_*` 前綴判斷**，Codex 環境也帶那些變數，會誤判成同源而自審。

codex 臂未 pin 模型時走自動降級階梯（gpt-6-luna → Terra，第一級閒置、不可用、限流或完全沒答出東西就換第二級，Headroom 造成的 PAUSE 不換級）；claude 臂會載入完整 sle plugin，獨立性不如不載 sle 的 codex／gemini，靠 `prompts/adversarial_review.md` 的中立聲明補強。

**claude 臂的席位規格由 council 釘死**：`_claude_argv()` 固定帶 `--model sonnet --effort xhigh`（`CLAUDE_ARM_MODEL`／`CLAUDE_ARM_EFFORT`）。不釘就會吃駕駛 `~/.claude/settings.json` 的 model（本機是 opus）——席位該花多少、想多深，不能跟著駕駛自己的偏好漂移。用別名 `sonnet` 而非寫死型號，CLI 永遠解析成該家族最新版（實測解析為 `claude-sonnet-5-5`）；要降成本先降 `CLAUDE_ARM_EFFORT`（合法值 low/medium/high/xhigh/max，亂填會被 CLI 忽略並用預設）。

**claude 臂的錢包**：預設走 shim＋訂閱 OAuth。設 `SLE_CLAUDE_ARM_API_KEY=<官方 key>` 就改吃訂閱附的 Claude Platform API 額度（Max 5x 每月 US$100 促銷額度，2026-10-25 實測）：council 注入 `ANTHROPIC_API_KEY`、把 `~/.local/shims` 從 PATH 與已知候選兩處都摘掉（程式不寫死 claude 路徑，改由過濾後的 PATH 用 `shutil.which` 找真 CLI）、跳過 claude 的 Headroom preflight 與修復，並在 log 記一筆 `status=billing_mode, billing=api_key` 當錢包證據——看到 `shim_oauth` 就是還在扣訂閱。**只認這個專屬變數，不直接放行 `ANTHROPIC_API_KEY`**：本機那個可能是駕駛自己的 proxy 憑證，放行等於把審查臂接回駕駛的後端＝自審。process env 查無該變數時仍會回查 User 層註冊表（下段；設成空字串是明言關掉、不回查），且 argv 照樣帶 `--model/--effort`——兩條路只差錢包與 PATH，argv 相同。

**key 讀哪裡**：先看 process env，查無再讀 User 層註冊表 `HKCU\Environment`（`_claude_arm_key_from_registry`）。這一步是必需的：桌面 app（Code tab）在金鑰建立前就開著了，User 層環境變數進不到它、也進不到它之後開的每個 session，只讀 env 會判 `billing=shim_oauth` 照扣訂閱＝假綠。想暫時切回訂閱：把該變數設成**空字串**（明言關掉，此時不回查註冊表），不必重開 app。注意 cmd 的 `set X=` 是「刪除」而非設空字串，會落到註冊表——要關就在 PowerShell 用 `$env:X=""` 或乾脆把註冊表那條值刪掉。

**錢包怎麼驗**：log 那筆 `billing=api_key` 只證明 council 自認在用 key（它是 spawn 前用自己的狀態算的，PATH 過濾壞了照樣寫 api_key）。第二筆 `status=arm_selfreport` 才是 CLI 自己的說法（init 事件裡的 `apiKeySource` 與 `model`）：宣告用 key 卻自報 `none`、或自報的 model 不含 pin 的家族名，stderr 會打 `[ARM-SELFREPORT-MISMATCH: claude]`。兩筆都不等於錢包真相——真正扣到哪個錢包要看 `platform.claude.com/settings/billing` 的餘額變化。`settings/usage` 那頁遲幾小時才更新（實測跑完仍顯示 0），不要用它判定。還有一個更早期的假綠來源：桌面 app 注入 `ANTHROPIC_BASE_URL=http://127.0.0.1:15722/claude-desktop`，臂會被送去 `~/Scripts/claude-school-relay.py`（校務 LiteLLM，模型一律改寫成 `edu-main`，你帶的 key 它看都不看——實測假 key 照樣 exit 0）；`_claude_env()` 剝 `ANTHROPIC_*`（含 `ANTHROPIC_BASE_URL`）就是在擋這個，而 **`arm_selfreport` 抓不到它**：那筆比對的是 CLI 自己 init 事件裡本地解析 `--model` 的結果，中繼站改的是送出去的 body，CLI 端沒有任何管道看得見——實測走中繼時自報仍是 `claude-sonnet-5-5`、`mismatch: null`。所以漏剝是**完全靜默的假綠**，唯一可靠的防線是剝乾淨，外加拿假鑰探一次（被退＝真的在用你的 key）。四個本地 port 的身分與這招驗法見 `~/.agent-rules/shared/agent-cli-headroom-routing.md` 的「錢包與本地中繼」段。實測 2026-10-25（桌面 app 內走正式臂路徑跑一句話）促銷額度 US$100.00 → 99.56、Console 把該筆記在金鑰名下 → **官方 FAQ 那句「桌面 app 發起的 Runs 也算 Claude Code 用量、even with `-p` 吃不到 API 額度」在帶 key 時不成立**；產出物只有當日 `claude -p --chrome` 讀 `platform.claude.com/settings/billing` 的目視記錄（未存圖、repo 內無 log），要重驗就重讀那頁——`total_cost_usd` 是 CLI 自估，不能當計費證據。

**能不能 spawn、憑證哪來、plugin 有沒有載起來——這三項由 `--live-arm` 探針驗**：離線 `--self-check` 的 20b–20g 把 spawn 層 stub 掉了，這三項照樣綠不代表臂起得來。真呼要顯式喊：`python scripts/council.py --live-arm --cwd <cwd>`（**會花錢**，實測 2026-10-25 單次 US$0.216、8.4 秒）。它走派工時同一支 `_run_claude`（測的就是真路），拿 CLI 自報的 init 事件對帳三件事：設了 key 卻自報 `apiKeySource` 不是 `ANTHROPIC_API_KEY`、自報 `model` 不含 pin 的家族名、`plugins` 不是 list——任一命中就 exit 3，並在 log 記一筆 `status=live_arm_probe` 連實測數字。首次實跑：`apiKeySource=ANTHROPIC_API_KEY`、`model=claude-sonnet-5-5`、plugins 13 個含 `sle`、claude 2.1.310；同一支 CLI 在 v0.8.55 註冊表修正前的 log 是自報 `none`，兩相對照就是那筆修正生效的證據。探針的判斷層另有突變測試驗過（八種好壞情境該紅的都紅），spawn 層只能靠實跑——所以它需要一個不會被忘的顯式開關，而不是變成離線檢查。

**一輪真審查落在 US$0.8–1.1，與回合數關係不大**（實測 2026-10-25 同機同設定，`sonnet`＋`xhigh`，trace 在 `<cwd>/.rsx/run/council/traces/`）：

| 臂的工作量 | 回合 | `total_cost_usd` | 耗時 | thinking token |
|---|---|---|---|---|
| 一句話探針（讀 2 個檔） | 3 | US$0.29 | 11s | 0 |
| 真審查（讀完 council.py 全檔＋跑實驗） | 32 | US$1.00 | 621s | 25,407 |
| 飄移掃描（掃兩 repo 十幾個檔） | 51 | US$1.09 | 228s | 11,225 |

32 輪 $1.00 與 51 輪 $1.09 只差 9%，所以**不是按回合數計價**：用實測單價反推的構成是輸出（含 thinking）佔 27–57%、快取重讀只佔 6–31%，主因是固定啟動成本＋輸出量。這個拆解沒有逐項計價的對照實驗，只能當方向參考。**簽起跑單時用「一輪真審查 ≈US$1、三輪 ≈US$3」估**，別拿單輪探針那筆 $0.3 當基準（輸出只有 10 token 的極端值）。`xhigh` 的 thinking token 已含在上述數字內。**想省錢先自行量**：把 `CLAUDE_ARM_EFFORT` 暫時改成 `medium` 跑一輪同範圍的審查再決定——目前沒有任何不同 effort 的實測，「降 effort 比較省」是推論、不是事實。外部臂子程序繼承 `SLE_COUNCIL_NESTED=1`，再呼叫 council.py 會快速回 exit 3，不會遞迴佔席位。

| exit code | 意義 |
|---|---|
| 0 | ok |
| 3 | CLI／runtime 不可用（含 prompt 超過上限、輸出整體命中已知錯誤哨兵、transport fail、codex 收到 `turn.failed`） |
| 4 | 已停用（2026-09-29 移除總時長上限後不再產生，碼位保留不重用） |
| 5 | weak（rc 0 但輸出過短） |
| 6 | rate-limit（retry 一次後仍命中） |
| 7 | silent-arm：早夭（60 秒 0 event），或啟動後閒置超過 `SLE_IDLE_TIMEOUT_S`；閒置三臂都適用、早夭不套 claude 臂，是唯一的時間型截斷 |
| 8 | PAUSE（`EXIT_PAUSE`）：`phase == "PAUSE"` 是 Headroom preflight／repair 或 dispatcher 自身例外，換模型也沒用；`orphan_reap_failed`（owned process tree 無法證明已收回）也是 PAUSE。這幾類同次 invocation 禁止換級或 fallback。`phase != "PAUSE"` 是未分類異常，codex 臂會換下一級 |

prompt 上限：`--prompt-file` 預設 8000 字元（`SLE_PROMPT_LIMIT` 或 `--prompt-limit` 調整），超過回 exit 3；gemini 臂另有 16000 字元預檢（prompt 走命令列參數，撞作業系統長度限制），muse 不放寬這一條。

## 外部臂失敗的降級階梯

所有 caller（review、drift-hunt、muse、autopilot、plan、ship）共用。目標是**維持席位數量與獨立視角**，不是減少工作量。

使用者顯式指定單臂（例如 `--arm codex`）時不走本階梯：那臂壞了就回 `PAUSE`（`pause_reason: required-review-seats-unavailable`）並說明，建議改用 `--arm auto`。

1. **一臂失敗** → 主代理**先對該臂補跑一次真 CLI**（同一支指令原樣重跑），再考慮換人：真 CLI 才是這個席位原本要的獨立視角，subagent 是替代品不是首選。重試**只一次**、不計入 review 輪次，也不能因為「再試一次也許就好」反覆重跑。claude 臂在桌面 app 的 session 裡失敗時尤其要跑這一次：宿主把自己的 `CLAUDE_CODE_*` 傳下來會讓子 claude 假稱未登入，council.py 已在 `_claude_env()` 剝掉那組變數，重試就是驗證它真的剝乾淨了。仍失敗才派一個 subagent 補做同一席位：優先 `Agent(subagent_type="verifier")`；該角色不可用則 `Agent(subagent_type="general-purpose", model="sonnet")`。一律顯式帶 `model`，不依賴預設繼承主代理當下的模型。權限與職責等同外部臂，結果就是該席位的結果，不標記為次等。
2. **兩臂都失敗** → 兩臂**各自**先補跑一次真 CLI，仍失敗才同規格派**兩個**獨立 subagent 補兩個席位。不縮成單一視角、不用「只剩一臂」當理由降低結論的份量。
3. **subagent 機制本身也失敗** → 先查是什麼原因叫不起來、修好執行環境，再補回席位，回到原任務。這類修復不計入 review 輪次，也不是任務結束的理由，不能因為工具壞掉就把沒審過的東西當成審過。
4. **Codex 開車時沒有 subagent 構造** → 這是環境限制不是故障，沒得修。雙 CLI 均失效就 fail-safe `PAUSE`，不假裝自審。

補位只在本次 invocation 有效，下一次重新嘗試原本的外部臂，不保存失效狀態。補位過的席位要在回報中標明「由 subagent 補位」，**補位不冒充外部臂**，讓使用者知道這一輪獨立性的來源。

## 拿到健康探針證據後怎麼分流

臂失敗（exit ≥ 3；Headroom 造成的 exit 8 不觸發）且部署環境設定了 `SLE_HEALTH_PROBE_CMD` 時，stderr 會出現 `[HEALTH-PROBE: <arm>]` 區塊、log 也帶 `health_probe` 欄位。council.py 只攤出純文字，不自動執行任何修法。主代理依風險分級：

- **`auto`**：可自行套用該修法後重試該臂，不需先問使用者。
- **`confirm`**：攤給使用者，MUST NOT 自動動手。
- **`manual`**：只當診斷方向，併入本次 `PAUSE` 或降級證據。
- **查無匹配**（未設定、無輸出、或沒對應到本次失敗）：照降級階梯補位，MUST NOT 因為診斷機制存在就無限期重試或卡住流程。

## file-path mode 的掃描邊界

`review` 與 `drift-hunt` 採 file-path mode：`REVIEW_INPUT` 是路徑清單＋摘要＋focus，審查者自己讀檔，不貼全文進 prompt。它 SHALL 明列 `SCAN_ROOTS`：本次需要讀取的**絕對路徑根目錄**與每個根的用途。審查臂只能在這些根下讀取或搜尋；根目錄不存在、清單缺失或需要越界才能判斷時，回報 `incomplete-verification`／`PAUSE`，不得把「全機掃描」當補救。

禁止 `find /`、`find C:\`、`Get-ChildItem C:\ -Recurse`、從磁碟根開始的遞迴 glob，或任何未以 `SCAN_ROOTS` 限定的等價命令。這是安全與資源邊界；需要更多範圍時由主代理擴充 `SCAN_ROOTS` 後重新派發。

## muse 的例外參數

`/sle:muse` 是發想型 caller，不走 file-path mode，`CURRENT_THINKING` 直接帶 context 餵進去。呼叫時傳 `--command muse`，council.py 自動放寬 review 專用的三個機制（等同 `--prompt-limit 0 --min-chars 0 --early-fail-s 0`，顯式傳值仍優先）。另有輸出保全：非 0 退出碼但 verdict 非空時不降級（閒置中止的 exit 7 不保全）；`exit == 0` 但 verdict 完全為空仍判 weak 並換級。muse 的 live log 是 `live.muse.<arm>.log`。

## log 與 trace 位置

全部在 `<cwd>/.rsx/run/council/`（`.rsx/run/` 是 ignored）：

- `live.[<command>.]<arm>.log`：mid-run 即時輸出。
- `traces/<ts>-<command>-<arm>.log`：結構化 JSONL（逐行 `json.loads`），含 token usage，事後驗屍用。`SLE_COUNCIL_TRACE=0` 是隱私逃生口。
- `log.<arm>.jsonl`：每臂一檔，避免雙臂並行寫入 race；`council.py --merge-log` 合併成 `log.jsonl`，不要手動讀寫合併。每筆另記 `questions`（prompt 最後一個「本輪題號：」行）、`has_verdict`／`verdict`（輸出的 verdict 原值）、`has_evidence`（有無「已讀證據」段），給研究 goal 的 `check_goal_ledger.py` 用。
- 派臂前檢查 prompt 的 `SCAN_ROOTS` 標籤行（`## SCAN_ROOTS`、`> SCAN_ROOTS：`、裸行都認；含緊接的條列行，**標題與條列之間留空行也算同一段**）：有控制字元（反斜線在字串裡被吃成 `\f`、`\r`、`\t`）→ 印 `[SCAN-ROOTS-BROKEN: <arm>]`、exit PAUSE、不派臂、不寫 log，改正斜線重派，不是臂故障、不補位；列的絕對路徑找不到 → 只印 `[SCAN-ROOTS-WARN: <arm>]`，照樣派；`review`／`drift-hunt` 完全沒有宣告（無標籤行，或有那行卻抓不到任何以絕對路徑開頭的條列）→ 印 `[SCAN-ROOTS-MISSING: <arm>]`、exit PAUSE、**不派臂**（`skills/review/SKILL.md` 白紙黑字寫「沒有 SCAN_ROOTS 不得派發」，2026-10-25 前只警告照樣派＝閘門是裝飾）。`muse` 不受 MISSING 限制（它本來不需要邊界）。條列行要**以絕對路徑開頭**才算宣告，說明句（`- 嚴禁越界讀取 C:/Windows`）不算。2026-10-24 以原始位元組掃過去 1103 份含 SCAN_ROOTS 的真實 prompt：擋下 5 份，都是真的被吃掉（含 10/17 事故），沒有誤擋。抓不到的：`\n` 被吃成換行（路徑斷成兩行）、`\260` 變成 `°`（只會 WARN）。

若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換）：plugin 根＝SKILL.md 所在目錄的上上層（本機即 `C:/sle`），先組出絕對路徑再執行。
