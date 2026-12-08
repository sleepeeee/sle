# 審查臂故障分診與設定（council.py 壞了怎麼辦）

> 從 [council.md](council.md) 拆出的條件讀取檔：**只在 exit 非 0、掛住、看不到進度、要查環境覆寫或設定時讀**。派發與結果處置、選難度、降級補位階梯、網頁席位流程仍在 council.md；本檔不重抄。

0.8.85 起程式碼分三檔：`scripts/council.py` 是薄入口與 self-check；三臂的協作函式
（`_claude_argv`／`_claude_env`／`_run_claude`，以及 codex／gemini 兩臂的對應函式、退出碼與
`SCAN_ROOTS` 解析）住在 `scripts/council_arms.py`；掃描根目錄與私有暫存目錄的守門、
以及 claude 臂 API key 的取得（`_claude_arm_key_from_registry`）住在 `scripts/council_shared.py`。

## 目錄

- 第一節：監看、環境覆寫、十條失敗分診表、三個最有用的欄位
- 政策閘門三類拒絕（exit 2／3／PAUSE）
- 額度探測 `--quota` 細節
- claude 臂：席位規格、錢包、`--live-arm`、成本
- Headroom route SSOT 與 `--route-ssot`
- 拿到健康探針證據後怎麼分流
- 唯讀席位的實作細節
- 環境變數與 CLI 覆寫
- log 與 trace 位置

## 第一節：跑起來之後怎麼看、掛了怎麼分診

### 監看：唯一的 mid-run 觀察窗口是 live log

```bash
tail -f "<cwd>/.rsx/run/council/live.<arm>.log"
```

檔名規則 `live.[<command>.]<arm>.log`：`--command review`（預設值；autopilot 目前使用）不帶前綴 → `live.codex.log`；`--command muse` → `live.muse.codex.log`。drift-hunt 一律帶 `--command drift_hunt`，live 檔是 `live.drift_hunt.<arm>.log`；研究帳本也依此分類。三臂（codex／gemini／claude）都有。

紀律（每一條都曾造成誤判）：

1. **背景指令 MUST NOT 接 `| tail -N`。** `tail` 要吃完全部輸入才吐，被監看的任務輸出檔會全程 0 bytes，看起來像掛了，其實 live log 正在長。
2. **council.py 的 stdout 不是觀察窗口**，verdict 要等臂結束才出來。判斷「還活著嗎」看 live log 的 mtime 有沒有前進，不看輸出檔大小。
3. **log 暫時不長不代表掛了，不得提早 `TaskStop`。** 三臂都沒有總時長上限：不要外層包固定秒數的 `timeout`、也不要看跑很久就手動停，那會切掉還在產出的臂。唯一的時間型截斷是閒置 watchdog：距最後一次新輸出超過 `SLE_IDLE_TIMEOUT_S`（預設 600 秒）council 自己中止（exit 7，`[ARM-IDLE: <arm>]`）。
4. **結束用 `TaskOutput(block=true)` 收結果**，不輪詢猜進度。

live log 檔名固定、每次 run 會被蓋掉，**下一次 run 會蓋掉失敗現場**。事後驗屍看 traces（見本檔「log 與 trace 位置」）。

### 派工前先確認生效的環境覆寫

```bash
env | grep ^SLE_ | sort
```

`SLE_*` 覆寫會靜默改變行為而呼叫端看不到。時間相關只剩 `SLE_IDLE_TIMEOUT_S`（預設 600；設 0＝完全不截斷）。`--timeout`、`SLE_CODEX_TIMEOUT_S`、`SLE_CODEX_MIN_RUNG_S` 仍接受但不生效，傳非零的 `--timeout`、或把環境變數設成非空且非 `0` 才印一行 `[TIMEOUT-DEPRECATED]`（傳 `0`、設 `0` 或空值都不印，別以為設 0 就收到警告）；看到提示就清掉。`SLE_CODEX_MODEL`（pin 單一模型）會停用自動階梯，MUST NOT 常駐。

### 十條失敗分診表

按「先查什麼」排序。照錯的型態處置，最貴的一次是每輪空燒等待 × N 個席位，先花 60 秒分診。

| # | 症狀 | 真因 | 處置 |
|---|---|---|---|
| 1 | 輸出檔 0 bytes，但 live log 還在長 | 沒掛。監看看錯檔案，或背景指令接了 `\| tail -N` | 改 `tail -f` live log；拿掉管線 |
| 2 | 輸出檔 0 bytes ＋ traceback 有 `FileNotFoundError` | 呼叫端路徑錯（Bash 工作目錄跨呼叫延續，相對路徑會漂） | `--prompt-file`／`--cwd` 一律絕對路徑 |
| 3 | CLI 臂的舊 log 出現 exit 4、`[ARM-TIMEOUT]`、rung2 `budget_exhausted`、`[LADDER-BUDGET]` | 已停用：現行 council.py 不再產生；看到代表跑的是舊版 | 更新 plugin |
| 4 | exit 3，但 `log.<arm>.jsonl` 最後一筆 `chars` 是大數字 | 有產出、只是傳輸失敗 | 去 trace 撈 `event=="result"` 的 `result.response` 再判斷，不要當它沒回 |
| 5 | exit 7 | 早夭（60 秒 0 event）**或**啟動後閒置超過 `SLE_IDLE_TIMEOUT_S`，兩者同碼；閒置三臂都適用，60 秒早夭不套 claude 臂 | 看 live log 最後一次輸出時間分辨；確係啟動慢用 `--early-fail-s 0`；確係臂在跑長時間不出聲的工具，當次調大 `SLE_IDLE_TIMEOUT_S` |
| 6 | 完全無輸出、連 live log 都沒建立、掛很久 | spawn 前卡死（binary resolver／Headroom preflight），閒置 watchdog 還沒開始計時 | 超過 `SLE_IDLE_TIMEOUT_S` 仍沒有 live log，就停掉該背景任務走降級；不要外層包固定秒數的 `timeout` |
| 7 | 大面積 403/503、多席位同時掛 | 上游渠道熔斷，不是本機設定壞掉 | 照階梯退到第二級；同因連敗 ≥3 次直接換臂並在回報揭露獨立性偏差 |
| 8 | 症狀像站方熔斷，但只有 codex 臂中招 | 設定檔殘留 `SLE_CODEX_MODEL` pin 打到已下線模型（pin 一設就停用階梯，沒有備援） | 查各層設定清掉殘留 |
| 9 | exit 8／`phase=PAUSE`／`status=orphan_reap_failed` | 不是可安全補位的普通 CLI failure；Headroom 類的 exit 8 代表 council 已自動修復＋複檢過一次仍不健康 | 回 `PAUSE` ＋ evidence，同次 invocation 不派替代臂、不換級；照 stderr「下一步」那行的指令修，回 `status=ok` 後原指令原樣重跑 |
| 10 | gemini 席 exit 3、輸出檔 0 bytes，stderr 是 `jetski: no output produced — a tool required the "read_file" permission that headless mode cannot prompt for` | 席位（agy，非 Gemini CLI）讀了 allow 規則以外的檔，headless 無人可答自動拒，整輪作廢；2026-11-02 起 allow 為 `read_file(*)`，不該再出現 | 若又出現，先看 `.rsx/run/council/traces/` 最後的 `read_file` 路徑；`council_arms._gemini_readonly_settings` 的 allow 是否被改窄、或命中 `.rsx/run/council`／`tmp` 的明確 deny（那條是 `turn_failed`，不是這個訊息）。**不要**用兜底 `read_file(*)` deny，deny 優先會連清單內一起擋 |

### 三個最有用的欄位

- **`tool_errors`／`tool_error_count`**：gemini 席位**中途**的工具錯誤只記進這兩個欄位，不再讓整席位失敗；只有「最終 `result` 自己是錯誤」或「讀取類工具被拒」（`read_file`／`view_file`／`grep_search`／`find_by_name`／`list_dir`，含 `display_name` 別名如 `ReadFile`）才判 exit 3。`tool_error_count` 很大但 `status=ok` 是正常現象，不是故障。
- **`turn_failed_reason`**：臂被判失敗時優先記錄上游回報的實際錯誤訊息（codex 讀 `error.message`、gemini 讀 `result.error`），不是空泛的 status 列舉值。出現在失敗時的 stderr 與結構化 log，排障第一手線索。
- **`LADDER-SUMMARY`**：stderr 的逐級摘要（model／effort／死法／耗時）。兩級死法相同 ⇒ 路由或站方問題；第二級通過 ⇒ 是第一級模型的單一渠道問題。
- **`dispatch_id`／`council_pid`**（2026-12-03 起）：一個 council.py 行程寫的每一列共用 `dispatch_id`（stderr 開頭印 `[DISPATCH] dispatch_id=…`），`council_pid` 是 council.py 自己的行程（模型子行程 pid 仍在 `dispatch_start.pid`）。`wait_council.py` 用它精確配對：有 id 的最新 `dispatch_start` 只能由同 id 終態結清（較早派發晚到的終態不算；例外：沒有自己 `dispatch_start` 的終態〔blocked／unavailable…，派發在 start 前就被擋〕若寫在該 start **之後**，算更新的一次派發，寫在之前的不算）；`--dispatch-id <ID>` 只等那一次；沒有終態時印行程存活判斷（running／orphan／unknown），council 與模型行程都確認不在才判孤兒並 exit 3（不代表可補位，照上表分診；pid 有記但查不出一律 unknown）。舊紀錄（沒有 id）走原本的時間窗配對。**派臂請把 council.py 當前景指令、工具參數 `run_in_background:true`，完成由 harness 通知；不要 `nohup … &` 再自寫輪詢**（專案可用 PreToolUse hook 擋，見碩班專案 `council_dispatch_guard.py`）。
## 額度探測 `--quota` 細節

**依剩餘額度選模型（派臂前先跑一次）**：

```bash
python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --quota
```

唯讀、不花推論額度，印 JSON。agy 額度與模型清單探測各自最多等 8 秒，超時回 unknown／未確認，不以舊快取代替。每臂（agy 是每個額度群組）一筆 `remaining`（0–1）與 `suggest`：
- `by-difficulty`：照上面的難度選 `--tier easy|normal|hard`。Gemini 池低於 saver 門檻時此建議變 `saver`。
- `saver`（codex／gemini 剩餘低於 saver 門檻；claude 額度腳本查不到，要省時自己判斷）：帶 `--tier saver`（各臂實際值見 `--quota` 的 `tiers`）。**題目是 `easy` 就維持 `easy`**。Gemini 的 Gemini Models 池低於 saver 門檻時，用 `--difficulty` 派的非 easy 題由程式自動轉 saver（Claude and GPT models 池低不算）。
- `exhausted`（≈0%）：這一組別用，換同臂別的群組（見 [council.md](council.md)「選難度」節的 agy 額度群組段）。
- `unknown`（查不到，claude 目前一律如此）：照難度，不當成沒額度。claude 臂的額度主代理可用 `get_usage` 工具自己查。

來源與限制：codex 讀本機最新 session 的快照，取 primary／secondary 兩個視窗較緊的，視窗的 `resets_at` 已過就視為已重置；快照年齡超過 5 分鐘或時間異常回 unknown。agy 用 `agy -p "/quota" --output-format json`（在 **Git Bash 手打要加 `MSYS_NO_PATHCONV=1`**，否則 `/quota` 被改成 `C:/Program Files/Git/quota` 當一般文字送給模型）。
## claude 臂：席位規格、錢包、`--live-arm`、成本

codex 臂未 pin 模型時走自動降級階梯（依 `--tier`，各級模型與 effort 見 `--quota` 的 `tiers`、權威在 `sle_policy.py` 解析的 `council.models`（預設檔 `sle_policy_defaults.json`，可由全域／專案層覆寫）；使用者 2026-11-07 定案依難度分級，取代 9/19「一律 Luna」，第一級閒置、不可用、限流或完全沒答出東西就換第二級，Headroom 造成的 PAUSE 不換級）；claude 臂會載入完整 sle plugin，獨立性不如不載 sle 的 codex／gemini，靠 `prompts/adversarial_review.md` 的中立聲明補強。

**claude 臂的席位規格由 council 釘死**：`_claude_argv()` 預設（`--tier normal`）固定帶 `sle_policy.py` 解析的 `council.models`（預設檔 `sle_policy_defaults.json`，可由全域／專案層覆寫） 的 `claude_default`（`CLAUDE_ARM_MODEL`／`CLAUDE_ARM_EFFORT`），`--tier easy|hard|saver` 或 `--model`／`--effort` 時換成明指或 `tiers` 的值（見 [council.md](council.md)「選難度」與難度分級段）。不釘就會吃駕駛 `~/.claude/settings.json` 的 model（本機是 opus）——席位該花多少、想多深，不能跟著駕駛自己的偏好漂移。用別名 `sonnet` 而非寫死型號，CLI 永遠解析成該家族最新版（實測解析為 `claude-sonnet-5-5`）；要降成本改政策：`sle_policy.py set council.models.claude_default '["sonnet","medium"]' --scope project|global`（effort 合法值 low/medium/high/xhigh/max，亂填會被 CLI 忽略並用預設；不要改 Python 常數）。

**claude 臂的錢包**：預設走 shim＋訂閱 OAuth。設 `SLE_CLAUDE_ARM_API_KEY=<官方 key>` 就改吃訂閱附的 Claude Platform API 額度（Max 5x 每月 US$100 促銷額度，2026-10-25 實測）：council 注入 `ANTHROPIC_API_KEY`、把 `~/.local/shims` 從 PATH 與已知候選兩處都摘掉（程式不寫死 claude 路徑，改由過濾後的 PATH 用 `shutil.which` 找真 CLI）、跳過 claude 的 Headroom preflight 與修復，並在 log 記一筆 `status=billing_mode, billing=api_key` 當錢包證據——看到 `shim_oauth` 就是還在扣訂閱。**只認這個專屬變數，不直接放行 `ANTHROPIC_API_KEY`**：本機那個可能是駕駛自己的 proxy 憑證，放行等於把審查臂接回駕駛的後端＝自審。process env 查無該變數時仍會回查 User 層註冊表（下段；設成空字串是明言關掉、不回查），且 argv 照樣帶 `--model/--effort`——兩條路只差錢包與 PATH，argv 相同。

**key 讀哪裡**：先看 process env，查無再讀 User 層註冊表 `HKCU\Environment`（`_claude_arm_key_from_registry`）。這一步是必需的：桌面 app（Code tab）在金鑰建立前就開著了，User 層環境變數進不到它、也進不到它之後開的每個 session，只讀 env 會判 `billing=shim_oauth` 照扣訂閱＝假綠。想暫時切回訂閱：把該變數設成**空字串**（明言關掉，此時不回查註冊表），不必重開 app。注意 cmd 的 `set X=` 是「刪除」而非設空字串，會落到註冊表——要關就在 PowerShell 用 `$env:X=""` 或乾脆把註冊表那條值刪掉。

**錢包怎麼驗**：log 那筆 `billing=api_key` 只證明 council 自認在用 key（它是 spawn 前用自己的狀態算的，PATH 過濾壞了照樣寫 api_key）。第二筆 `status=arm_selfreport` 才是 CLI 自己的說法（init 事件裡的 `apiKeySource` 與 `model`）：宣告用 key 卻自報 `none`、或自報的 model 不含 pin 的家族名，stderr 會打 `[ARM-SELFREPORT-MISMATCH: claude]`。兩筆都不等於錢包真相——真正扣到哪個錢包要看 `platform.claude.com/settings/billing` 的餘額變化。`settings/usage` 那頁遲幾小時才更新（實測跑完仍顯示 0），不要用它判定。還有一個更早期的假綠來源：桌面 app 注入 `ANTHROPIC_BASE_URL=http://127.0.0.1:15722/claude-desktop`，臂會被送去 `~/Scripts/claude-school-relay.py`（校務 LiteLLM，模型一律改寫成 `edu-main`，你帶的 key 它看都不看——實測假 key 照樣 exit 0）；`_claude_env()` 剝 `ANTHROPIC_*`（含 `ANTHROPIC_BASE_URL`）就是在擋這個，而 **`arm_selfreport` 抓不到它**：那筆比對的是 CLI 自己 init 事件裡本地解析 `--model` 的結果，中繼站改的是送出去的 body，CLI 端沒有任何管道看得見——實測走中繼時自報仍是 `claude-sonnet-5-5`、`mismatch: null`。所以漏剝是**完全靜默的假綠**，唯一可靠的防線是剝乾淨，外加拿假鑰探一次（被退＝真的在用你的 key）。四個本地 port 的身分與這招驗法見 `~/.agent-rules/shared/agent-cli-headroom-routing.md` 的「錢包與本地中繼」段。實測 2026-10-25（桌面 app 內走正式臂路徑跑一句話）促銷額度 US$100.00 → 99.56、Console 把該筆記在金鑰名下 → **官方 FAQ 那句「桌面 app 發起的 Runs 也算 Claude Code 用量、even with `-p` 吃不到 API 額度」在帶 key 時不成立**；產出物只有當日 `claude -p --chrome` 讀 `platform.claude.com/settings/billing` 的目視記錄（未存圖、repo 內無 log），要重驗就重讀那頁——`total_cost_usd` 是 CLI 自估，不能當計費證據。

**能不能 spawn、憑證哪來、plugin 有沒有載起來——這三項由 `--live-arm` 探針驗**：離線 `--self-check` 的 20b–20g 把 spawn 層 stub 掉了，這三項照樣綠不代表臂起得來。真呼要顯式喊：`python scripts/council.py --live-arm --cwd <cwd>`（**會花錢**，2026-10-25 實測 `total_cost_usd=0.4315`；促銷額度實扣約 US$0.44，8.4 秒）。它走派工時同一支 `_run_claude`（測的就是真路），拿 CLI 自報的 init 事件對帳三件事：設了 key 卻自報 `apiKeySource` 不是 `ANTHROPIC_API_KEY`、自報 `model` 不含 pin 的家族名、`plugins` 不是 list——任一命中就 exit 3，並在 log 記一筆 `status=live_arm_probe` 連實測數字。首次實跑：`apiKeySource=ANTHROPIC_API_KEY`、`model=claude-sonnet-5-5`、plugins 13 個含 `sle`、claude 2.1.310；同一支 CLI 在 v0.8.55 註冊表修正前的 log 是自報 `none`，兩相對照就是那筆修正生效的證據。探針的判斷層另有突變測試驗過（八種好壞情境該紅的都紅），spawn 層只能靠實跑——所以它需要一個不會被忘的顯式開關，而不是變成離線檢查。

**一輪真審查落在 US$0.8–1.1，與回合數關係不大**（實測 2026-10-25 同機同設定，`sonnet`＋`xhigh`，trace 在 `<cwd>/.rsx/run/council/traces/`）：

| 臂的工作量 | 回合 | `total_cost_usd` | 耗時 | thinking token |
|---|---|---|---|---|
| 一句話探針（讀 2 個檔） | 3 | US$0.29 | 11s | 0 |
| 真審查（讀完 council.py 全檔＋跑實驗） | 32 | US$1.00 | 621s | 25,407 |
| 飄移掃描（掃兩 repo 十幾個檔） | 51 | US$1.09 | 228s | 11,225 |

32 輪 $1.00 與 51 輪 $1.09 只差 9%，所以**不是按回合數計價**：用實測單價反推的構成是輸出（含 thinking）佔 27–57%、快取重讀只佔 6–31%，主因是固定啟動成本＋輸出量。這個拆解沒有逐項計價的對照實驗，只能當方向參考。**簽起跑單時用「一輪真審查 ≈US$1、三輪 ≈US$3」估**，別拿單輪探針那筆 $0.3 當基準（輸出只有 10 token 的極端值）。`xhigh` 的 thinking token 已含在上述數字內。**想省錢先自行量**：把 `CLAUDE_ARM_EFFORT` 暫時改成 `medium` 跑一輪同範圍的審查再決定——目前沒有任何不同 effort 的實測，「降 effort 比較省」是推論、不是事實。外部臂子程序繼承 `SLE_COUNCIL_NESTED=1`，再呼叫 council.py 會快速回 exit 3，不會遞迴佔席位。
## Headroom route SSOT 與 `--route-ssot`

Headroom 是本機的路由層（把臂送出去的請求轉到對應 port）。council 派工前要先問它「這個 port 健康嗎」，不健康就請它修、修完複檢。問與修都要靠一支 PowerShell SSOT 腳本，`--route-ssot <絕對路徑>` 與環境變數 `SLE_HEADROOM_ROUTE_SSOT` 是同一件事的兩個入口，**CLI 直接覆寫 env**（`council.py` 的 `if a.route_ssot is not None:` 把值寫進 `council_shared.ROUTE_SSOT`）。

三種狀態的語意不同，不要混（判定点在 `council_arms.py` 的 `_preflight_arm` 與 `_repair_headroom`）：

| 狀態 | 行為 |
|---|---|
| 兩者都沒設 | 完全不進 preflight／repair，也不報錯——`main()` 傳的是 `enforce_recovery=bool(ROUTE_SSOT)`，False 就整個跳過 |
| 設了，但給相對路徑或該檔不存在 | `_route_ssot_path()` 回 None → `phase=PAUSE`、`reason=route_ssot_missing_or_invalid`、exit 8。**不是靜默忽略**，同次 invocation 不換級、不補位。（主 spec 舊文曾把這種值也算成「不執行預檢」，與實作相反；0.8.85 `refactor-python-side` 已把該 Scenario 改成與此表一致，並由 self-check 案例 5.17⑤ 固化。沿革見 change 目錄 `spec-drift-route-ssot-invalid.md`） |
| 設了且有效 | preflight 呼叫 `Get-HeadroomPortStatus <port>`；不健康時叫 `Invoke-HeadroomPortRepair <port>` 再複檢一次，仍不健康 → 一樣 exit 8 |

port 對照：claude `18787`、codex `18788`（`_headroom_port`）。preflight 與 repair 都要找得到 `pwsh`，找不到是 `reason=pwsh_not_found`。claude 臂設了 `SLE_CLAUDE_ARM_API_KEY` 時整條 Headroom 路徑跳過——api-key 直打官方，沒有本地路由可繞。看到 Headroom 類的 exit 8 時照 stderr「下一步」那行修，修好原指令原樣重跑，同次 invocation 內不要派替代臂或換模型（換了也沒用，卡點不在模型）。

## 拿到健康探針證據後怎麼分流

臂失敗（exit ≥ 3；Headroom 造成的 exit 8 不觸發）且部署環境設定了 `SLE_HEALTH_PROBE_CMD` 時，stderr 會出現 `[HEALTH-PROBE: <arm>]` 區塊、log 也帶 `health_probe` 欄位。council.py 只攤出純文字，不自動執行任何修法。主代理依風險分級：

- **`auto`**：可自行套用該修法後重試該臂，不需先問使用者。
- **`confirm`**：攤給使用者，MUST NOT 自動動手。
- **`manual`**：只當診斷方向，併入本次 `PAUSE` 或降級證據。
- **查無匹配**（未設定、無輸出、或沒對應到本次失敗）：照降級階梯補位，MUST NOT 因為診斷機制存在就無限期重試或卡住流程。

## 唯讀席位的實作細節

Gemini 唯讀席位**就地讀真實目錄**，且**不限制讀取範圍**（2026-11-02 user 決定：agent 夠強，不做隱私隔離）。`SCAN_ROOTS` 只當 agy 的 workspace 根（`--add-dir`）與任務範圍提示，不是權限邊界。設定是 `agentMode: plan`＋`enableTerminalSandbox`＋`toolPermission: request-review`＋`allowNonWorkspaceAccess: true`，`permissions.allow` 是 `read_file(*)`；deny 寫檔／命令／MCP／讀網址，另對每個工作區 deny `.rsx/run/council` 與 `.rsx/run/tmp`——那邊放考題與各席 verdict，讀到會破壞席位獨立性（這是獨立性，不是隱私；`/sle:ship` 的 diff 暫存檔因此放 `.rsx/run/review/`）。

**為什麼不能收窄 allow（2026-11-02 根因，實測）**：Gemini 席走的是 Antigravity CLI（`agy`，內部代號 jetski），不是 Gemini CLI。agy 在 headless 下遇到「不在 allow 也不在 deny」的 `read_file`，會想問使用者、無人可答而自動拒，**整輪直接結束、零輸出**（`stderr` 為 `jetski: no output produced — a tool required the "read_file" permission…`），之前讀過的全部白費。明確的 deny 則只是一次可存活的工具錯誤。席位常會順手讀上一層的 `AGENTS.md` 或自己的 `settings.json`，白名單因此幾乎必然踩到。加兜底 `read_file(*)` deny 也不行：deny 優先於 allow，清單內的讀取一起被擋。council 另有自己的規則：被 deny 的讀取會讓該席 `turn_failed`（fail closed），所以 deny 越少越好。

席位跑在每次執行獨立的 Antigravity CLI profile：子行程的 `HOME`／`USERPROFILE`／`APPDATA`／`LOCALAPPDATA`／`TEMP` 指向本次 run 的私有暫存根（Windows `%TEMP%\claude\sle-council-<SID>\council-readonly\<command>-<random>\`；POSIX `<canonical-temp>/claude/sle-council-<uid>/council-readonly/<command>-<random>/`），不讀也不複製使用者全域 agy settings。Windows private root 用 protected DACL 並以 owner／pinned handle 驗證，POSIX 驗 owner 與 0700 mode——這隔離其他帳號，**不隔離同一帳號的程序、SYSTEM 或管理員**。

`--cwd` 與 `SCAN_ROOTS` 過 `_check_scan_root`，現在只擋**結構**問題：UNC／裝置路徑、磁碟根、非絕對路徑、reparse point、非目錄，以及 `.rsx/run/council`、`.rsx/run/tmp`。敏感目錄名（`.claude`、`.ssh`…）與家目錄不再被擋。三臂（codex／gemini／claude）與 `--merge-log`／`--live-arm` 的 `--cwd` 都從 `main()` 的 `_checked_cwd_arg` 過這道守門；被擋時印 `[CWD-REFUSED]` 並以 exit 3 收尾——那是呼叫端參數錯，不算輪、不是臂故障、不補位。codex 臂用 `--sandbox read-only`、claude 臂用 `--permission-mode plan`，本來就能讀範圍外的檔。唯讀席位不吃 `SLE_GEMINI_EXTRA_DIRS`（有設就印一行 `[EXTRA-DIRS-IGNORED: gemini]`）。席位讀的是**即時檔**：派發後到回收前不要改動 `SCAN_ROOTS` 內的檔案，否則審過的與交出去的不是同一份。Gemini 只用最終 `result.response` 作 verdict，空白 final 不得用串流片段補成成功。禁寫檔／禁命令是 caller 自己設的規則，所以席位被擋下 `write_file`（agy 照 plan mode 一定想寫自己 brain 目錄的 plan 檔）是**預期行為**，不判該席失敗；只有被擋**讀取**才讓整席 exit 3。

本次 run 的隔離 profile、per-run settings 與子行程的暫存目錄都位於上述私有暫存根的子目錄；正常結束時清理本次 run。Windows 殘留留在 `%TEMP%\claude`，由既有暫存排程按保留期限回收；POSIX 殘留依作業系統 temp 清理機制處理。暫存根驗證失敗就停止，不啟動子程序、不退回一般 `%TEMP%`。清理錯誤只記警告並保留已取得的 Gemini verdict，不把成功結果改判 unavailable。不要把這些輸出寫進 repo。

## 環境變數與 CLI 覆寫

可選 env vars（設 0 通常為「關閉」逃生口）：

| Env | 預設 | 說明 |
|---|---|---|
| `SLE_EARLY_FAIL_S` | `60` | 60s 0 event/chunk 就提早 fail（exit 7 silent-arm）；設 0 只關掉「從頭無產出」的早夭判定，**閒置 watchdog（`SLE_IDLE_TIMEOUT_S`）仍會攔截啟動後卡住的臂**，不是完全等到 timeout |
| `SLE_RATE_LIMIT_RETRY_S` | `30` | 偵測到 rate-limit 時 sleep 多久 retry 1 次；設 0 關閉 retry、直接回 exit 6 |
| `SLE_COUNCIL_TRACE` | `1` | 是否寫 structured trace；設 0 為**隱私逃生口**（trace 可能含 prompt 回顯 / model 內部訊息），非僅省 disk |
| `SLE_GEMINI_PROMPT_LIMIT` | `16000` | gemini prompt 字元數物理 fail-safe（防 Windows ARG_MAX）；設 0 關預檢（spawn fail 仍走 exit 3） |
| `SLE_GEMINI_MODEL` | 已退役 | 不再讀取、不影響路由；偵測到印 `[ENV-IGNORED]`，並從臂子程序 env 剝除。模型由 `--model`／`--tier` 決定 |
| `SLE_PROMPT_LIMIT` | `8000` | sle 紀律 mechanical gate（file-path mode 後 prompt 該 ≤ 8000）；CLI `--prompt-limit N` 優先 > env > 8000；超 → exit 3 fail loud。**muse 例外**：`--command muse` 時自動關閉（非 file-path mode、`CURRENT_THINKING` 帶 context 易撞 8000） |
| `SLE_GEMINI_EXTRA_DIRS` | `""` | agy 跨 root workspace：用 `os.pathsep` 分隔多個額外 dir、council.py 自動 `agy --add-dir <each>`。**只有可寫入的 agy 分支吃它**，而該分支（`WRITABLE_COMMANDS = {"ship"}`）目前不在 CLI `--command` 的 choices（只有 review／drift_hunt／muse）裡 → 現行没有任何 caller 拿得到它，留作保留介面。唯讀席位（review／drift-hunt／muse）一律忽略並印 `[EXTRA-DIRS-IGNORED: gemini]`，讀取範圍由派發單裡的 `SCAN_ROOTS：` 管——那是**讀取紀律、不是隔離牆**（agy 的 `permissions.allow` 只授權、不畫界；`permissions.deny` 真的會擋它點名的路徑，被擋的讀取直接讓席位 exit 3。見本檔「唯讀席位的實作細節」） |
| `SLE_IDLE_TIMEOUT_S` | `600` | 距最後一次新輸出多久判定臂閒置卡死（exit 7 silent-arm，與 0-event 早夭同碼）；三臂都適用，是**唯一**的時間型截斷——有輸出就不截斷、沒有總時長上限。設 0 關閉＝完全不截斷 |
| `SLE_HEALTH_PROBE_CMD` | `""`（未設） | 臂失敗（exit ≥ 3）時執行的健康探針指令，輸出攤到 stderr 的 `[HEALTH-PROBE: <arm>]` 區塊與 log。預設未設＝完全不執行，plugin 不假設任何機器特有工具存在。**必須是可直接執行的指令，不能是 shell 函式或 alias**（例如本機的 `hh` 是 bash 函式，要設成它底層的可執行檔） 。**參數不支援帶空格的引號化值**（如 `--config="C:/a b/x.json"` 會被切壞；整個路徑加引號可以） |
| `SLE_HEALTH_PROBE_TIMEOUT_S` | `10` | 健康探針執行逾時 |
| `SLE_CODEX_MODEL` | 已退役 | 同上；單模型驗證改用 `--model` |
| `SLE_CODEX_PROFILE` | `""` | Codex 臂 profile 覆寫，會以 `codex exec --profile <值>` 傳入；空字串不傳，避免分發 plugin 綁死本機 profile |
| `SLE_CODEX_REASONING_EFFORT` | 已退役 | 不讀；殘留會印 `[ENV-IGNORED]` 並從臂子程序 env 剝除。要改 effort 用 `--effort`，各 tier 的值在 `sle_policy.py` 解析的 `council.models`（預設檔 `sle_policy_defaults.json`，可由全域／專案層覆寫）。 |
| `SLE_CODEX_MODEL_LADDER` | 已退役 | 0.8.85 起不再讀取，設了無效、也不提示。模型、思考強度、額度門檻、備援的唯一權威是 `scripts/sle_policy_defaults.json`；實際生效值用 `council.py --quota` 的 `tiers` 看，這裡不抄值（抄了就會漂移）。 |
| `SLE_CODEX_TIMEOUT_S`／`SLE_CODEX_MIN_RUNG_S` | 已退役 | 2026-09-29 隨總時長上限與階梯預算一起移除；設了（非空且非 `0`）只印 `[TIMEOUT-DEPRECATED]`、不生效。CLI `--timeout` 同樣退役 |
| `SLE_CLAUDE_ARM_API_KEY` | `""`（未設） | claude 臂改吃**訂閱附的 Claude Platform API 額度**：設了才注入 `ANTHROPIC_API_KEY`、把 shim 從 PATH 與已知候選摘掉、跳過 claude 臂的 Headroom 預檢（codex 臂不受影響）。process env 查無會回查 User 層註冊表（桌面 app 的 session 繼承不到 User 層 env，只設 env 會判成未設＝照扣訂閱）；設成**空字串**是明言關掉、不回查。未設時走訂閱 OAuth。席位用的模型與思考深度不吃這裡，由 council pin（見本檔「claude 臂」） |
| `SLE_HEADROOM_ROUTE_SSOT` | `""` | Headroom route 的 PowerShell SSOT 絕對路徑；CLI `--route-ssot <絕對路徑>` 直接覆寫本變數。設定時 `run_arm` 在階梯迴圈外執行一次 preflight／必要時 repair，確認 codex／claude 臂的 Headroom port 健康（claude 臂設了 `SLE_CLAUDE_ARM_API_KEY` 時跳過——那條路根本沒有 Headroom 可繞）；判定失敗回 `EXIT_PAUSE`（不觸發階梯換級、不觸發健康探針）。未設定時完全不執行 |

CLI 覆寫：`--command`／`--min-chars`／`--early-fail-s`／`--tier`／`--difficulty`／`--model`／`--effort`；`--quota` 唯讀列各臂剩餘額度與生效的 `tiers`。

## log 與 trace 位置

council 自己的產物全部在 `<cwd>/.rsx/run/council/`（`.rsx/run/` 是 ignored）：

- `live.[<command>.]<arm>.log`：mid-run 即時輸出。
- `traces/<ts>-<command>-<arm>.log`：結構化 JSONL（逐行 `json.loads`），含 token usage，事後驗屍用。`SLE_COUNCIL_TRACE=0` 是隱私逃生口。
- `log.<arm>.jsonl`：每臂一檔，避免雙臂並行寫入 race；`council.py --merge-log` 合併成 `log.jsonl`，不要手動讀寫合併。每筆另記 `rungs`（降級階梯各級的 `model`／`status`／`exit`）、`tool_error_count`／`tool_errors`（gemini 席位中途的工具錯誤明細，只觀測不判死）、`turn_failed_reason`（判死原因，空字串代表不是 turn 自己掛），給研究 goal 的 `check_goal_ledger.py` 與事後驗屍用。該帳本（範圍型題每批一本，「終驗後交付檔不得再改」作用到該批查完帳為止，見 `research-run`）只判五類機器旁證（派發與回程、凍結檔 sha256、終驗報告 sha256 與登記時間、終驗後交付檔不得再改、交付卡片的假說回報 `hypothesis-check.txt` 在且不過期且同源），席位按「關」逐類各要兩席，並把每席實際跑的模型名照 log 印出來（取 `rungs` 中 `exit` 小於 3 的最後一級）；它不讀席位報告的文字，兩席是不是同一個模型由讀的人自己比對。
