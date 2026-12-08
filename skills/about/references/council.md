# 審查臂操作手冊：council.py 怎麼叫、怎麼看、壞了怎麼辦

review、drift-hunt、muse、plan、autopilot 叫外部審查臂（codex／gemini／claude）時，監看、故障分診、降級補位都只看這一份；各技能只留一句指過來。改行為或新增失敗模式時只改這裡。council.py 的內部實作看程式檔頭 docstring，不在此重抄。
0.8.85 起程式碼分三檔：`scripts/council.py` 是薄入口與 self-check；三臂的協作函式
（`_claude_argv`／`_claude_env`／`_run_claude`，以及 codex／gemini 兩臂的對應函式、退出碼與
`SCAN_ROOTS` 解析）住在 `scripts/council_arms.py`；掃描根目錄與私有暫存目錄的守門、
以及 claude 臂 API key 的取得（`_claude_arm_key_from_registry`）住在 `scripts/council_shared.py`。

## 目錄

- 第一節：跑起來之後怎麼看、掛了怎麼分診（排障先看這節）
- 臂路由與 exit code
- 第三席：網頁席位（ChatGPT；**預設派發、非必要席，是否派與形態由 `sle_policy.py dispatch-plan` 決定**）
- 外部臂失敗的降級階梯
- 拿到健康探針證據後怎麼分流
- file-path mode 的掃描邊界
- muse 的例外參數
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

live log 檔名固定、每次 run 會被蓋掉，**下一次 run 會蓋掉失敗現場**。事後驗屍看 traces（見最後一節）。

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

## 臂路由與 exit code

`council-arm-routing` spec 是路由的唯一 SSOT，review／drift-hunt／muse／autopilot 都以「依 council-arm-routing」引用它。council.py 本身只管「能不能跑這個臂」，不偵測主駕駛；防自審的路由判斷住在技能層。

**主駕駛偵測**：看 `CLAUDECODE` env 三態——有 ＝ Claude Code 開車（召 codex＋gemini）；無且確認是 Codex ＝ Codex 開車（召 claude＋gemini）；都無法確認則 fail loud，要求顯式 `--arm`。**只認 `CLAUDECODE` 這個確切變數，不用 `CLAUDE_CODE_*` 前綴判斷**，Codex 環境也帶那些變數，會誤判成同源而自審。

codex 臂未 pin 模型時走自動降級階梯（依 `--tier`，各級模型與 effort 見 `--quota` 的 `tiers`、權威在 `sle_policy.py` 解析的 `council.models`（預設檔 `sle_policy_defaults.json`，可由全域／專案層覆寫）；使用者 2026-11-07 定案依難度分級，取代 9/19「一律 Luna」，第一級閒置、不可用、限流或完全沒答出東西就換第二級，Headroom 造成的 PAUSE 不換級）；claude 臂會載入完整 sle plugin，獨立性不如不載 sle 的 codex／gemini，靠 `prompts/adversarial_review.md` 的中立聲明補強。

**claude 臂的席位規格由 council 釘死**：`_claude_argv()` 預設（`--tier normal`）固定帶 `sle_policy.py` 解析的 `council.models`（預設檔 `sle_policy_defaults.json`，可由全域／專案層覆寫） 的 `claude_default`（`CLAUDE_ARM_MODEL`／`CLAUDE_ARM_EFFORT`），`--tier easy|hard|saver` 或 `--model`／`--effort` 時換成明指或 `tiers` 的值（見下段）。不釘就會吃駕駛 `~/.claude/settings.json` 的 model（本機是 opus）——席位該花多少、想多深，不能跟著駕駛自己的偏好漂移。用別名 `sonnet` 而非寫死型號，CLI 永遠解析成該家族最新版（實測解析為 `claude-sonnet-5-5`）；要降成本改政策：`sle_policy.py set council.models.claude_default '["sonnet","medium"]' --scope project|global`（effort 合法值 low/medium/high/xhigh/max，亂填會被 CLI 忽略並用預設；不要改 Python 常數）。

**選難度（帶 `--difficulty easy|normal|hard`）**：只報題目難度；額度政策由 `council.py` 套用（codex 或 Gemini 剩餘低於 saver 門檻且非 easy → saver，印 `[TIER-AUTO]`；claude 額度腳本查不到＝照難度，要省時自己改帶 `--tier saver`）。門檻只在 `sle_policy.py` 解析的 `council.models`（預設檔 `sle_policy_defaults.json`，可由全域／專案層覆寫） 的 `quota`，skills 與本檔其他段落不抄數字。下面的 `--tier` 是明指模式（不自動調整）。

**難度分級 `--tier easy|normal|hard|saver`（主代理自己判斷；依難度選的值兩臂同值，`saver` 依各臂剩餘額度分別帶）**：不帶會在 stderr 印 `[TIER-DEFAULTED]` 提醒、再用 `normal`。各 tier 實際派哪個模型**只寫在 `sle_policy.py` 解析的 `council.models`（預設檔 `sle_policy_defaults.json`，可由全域／專案層覆寫）**；要看就跑 `council.py --quota`，輸出的 `tiers` 欄由 `TIERS` 直接算出（本文件刻意不抄模型名：2026-11-26 一次換模型要同步約 20 處）。原則：hard 用最強模型與較高思考，easy／saver 用便宜模型（codex 開滿思考），claude 四級同模型、只調思考程度。

gemini 依題目難度明指模型。所有 `gemini-*` 共用 Gemini Models 一池；Gemini 池低於 saver 門檻且非 easy 時自動轉 saver（低於提醒門檻另印警告），池耗盡或撞額度牆才換池，而同池的 gemini 不互為後備，唯一後備是 `GEMINI_FALLBACK`（claude 家族，同源席位）。
- `hard`：設計取捨、跨多檔或跨模組、安全／資料遺失／不可逆操作、同一 change 前一輪被打回。
- `easy`：單檔小改、文件或文案、機械式重構、純確認事實，省額度。
- 其餘或拿不準：`normal`。判斷的是**題目**難度，不是你有多累；不為省錢把設計題降成 `easy`。
- 優先序（單一函式 `resolve_model()`，`[PLAN]` 行顯示來源 `--model`／`tier`／`fallback` 與 fallback 原因）：`--model`／`--effort`（主代理明指）＞ tier 表。環境變數 `SLE_GEMINI_MODEL`／`SLE_CODEX_MODEL` **已退役**：不影響路由，偵測到印 `[ENV-IGNORED]`、log 記 `ignored_env`、不傳給臂子程序；請從 shell／settings／使用者環境變數移除。`SLE_CODEX_REASONING_EFFORT` 同樣已退役（要改 effort 用 `--effort`）。

**依剩餘額度選模型（派臂前先跑一次）**：

```bash
python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --quota
```

唯讀、不花推論額度，印 JSON。agy 額度與模型清單探測各自最多等 8 秒，超時回 unknown／未確認，不以舊快取代替。每臂（agy 是每個額度群組）一筆 `remaining`（0–1）與 `suggest`：
- `by-difficulty`：照上面的難度選 `--tier easy|normal|hard`。Gemini 池低於 saver 門檻時此建議變 `saver`。
- `saver`（codex／gemini 剩餘低於 saver 門檻；claude 額度腳本查不到，要省時自己判斷）：帶 `--tier saver`（各臂實際值見 `--quota` 的 `tiers`）。**題目是 `easy` 就維持 `easy`**。Gemini 的 Gemini Models 池低於 saver 門檻時，用 `--difficulty` 派的非 easy 題由程式自動轉 saver（Claude and GPT models 池低不算）。
- `exhausted`（≈0%）：這一組別用，換同臂別的群組（見下）。
- `unknown`（查不到，claude 目前一律如此）：照難度，不當成沒額度。claude 臂的額度主代理可用 `get_usage` 工具自己查。

來源與限制：codex 讀本機最新 session 的快照，取 primary／secondary 兩個視窗較緊的，視窗的 `resets_at` 已過就視為已重置；快照年齡超過 5 分鐘或時間異常回 unknown。agy 用 `agy -p "/quota" --output-format json`（在 **Git Bash 手打要加 `MSYS_NO_PATHCONV=1`**，否則 `/quota` 被改成 `C:/Program Files/Git/quota` 當一般文字送給模型）。

**agy 的額度分兩個互相獨立的群組**：Gemini Models（所有 `gemini-*`）／Claude and GPT models（agy 內的 `claude-*`、`gpt-oss-*`）。一組用完不影響別組；同一群組內的模型共用額度，所以同池換模型沒有意義。Gemini 席位先依難度選首選，已耗盡或撞額度牆才換其他群組；需要明指時用 `--model <代號>`（代號用 `agy models` 查）。**使用者 2026-11-06 定案：gemini 席位其他群組用完時可以用 `claude-*`，不可以用 `gpt-*`**（`council.py` 對 `--arm gemini --model gpt-*` 直接拒絕、exit 3 不派臂）。用了 `claude-*` 就是同源席位：回報要標明「gemini 席由 agy 的 claude 模型執行」。**兩種開車情形都同源**：Claude 開車時它與主駕駛同源、不算獨立視角，不得當作異質席位放行依據；Codex 開車時另一席本來就是 claude 臂（sonnet），gemini 席退到 claude 後備就成了**雙席皆 Claude 家族**，同樣須標明「雙席同源」、不得宣稱異質雙臂，並做共享盲點自問、在交接揭露。

**派臂時 `council.py` 會在 stderr 主動印出（不必記得先跑 `--quota`）**：`[TIER-DEFAULTED]`（你沒帶 `--tier`，附判斷準則）、`[PLAN: <arm> tier=…]`（這次實際會用的模型階梯）、`[QUOTA: …]`（該臂剩餘額度）、`[QUOTA-LOW]`（codex 低於 saver 門檻且 tier 不是 saver／easy 時建議 saver；gemini 同理，另在更低的提醒門檻印池名與百分比）、`[MODEL-STALE]`（同系列有更新版模型，請更新 `TIERS`）、`[MODEL-OLDGEN]`（同廠牌有更新一代；用在 saver 是刻意的）、`[MODEL-UNAVAILABLE]`（僅 Gemini 臂：tier 表或後備引用的模型已不在 `agy models` 清單，請更新 `TIERS`；codex 清單只含互動選單可見的模型，不判）。`--quota` 的 `models` 欄一次列出所有寫死模型的世代檢查（對照 `agy models` 與 `~/.codex/models_cache.json`）。**看到這些行就照做：`[TIER-DEFAULTED]` 要補判斷難度重派，`[MODEL-STALE]`、`[MODEL-UNAVAILABLE]` 要回報給使用者。**

**gemini 臂自動換額度群組（2026-11-07 起寫在程式裡）**：`council.py --arm gemini` 派出前自動 `/quota`，跳過剩餘 ≤1% 的群組，撞額度牆（訊息含 `quota`／`429`／`rate limit`／`usage_limit`／`credits balance`／`RESOURCE_EXHAUSTED`）時自動換下一個**不同額度群組**的模型（順序：首選 → `GEMINI_FALLBACK`（唯一後備，不含 gpt；同池 gemini 不互為後備）；`--model gpt-*` 或環境變數 pin gpt 一律拒絕），stderr 會印 `[QUOTA-SWITCH: gemini]`；`SLE_GEMINI_AUTO_SWITCH=0` 可關（gpt 禁令不受影響）。起因：實測 agent 跑了 `--quota` 卻沒帶 `--model`、撞牆直接派子代理，文字規則不可靠。codex／claude 臂沒有自動換（codex 兩級共用同一個額度），仍照下段處置。

**撞額度牆時的處置**：臂回 429／`quota reached`／`credits balance too low`／`usage_limit`／`RESOURCE_EXHAUSTED` 等失敗診斷時，不原樣重跑同一支指令。Gemini 預設已自動跳過耗盡的池並在撞牆時換池；檢查逐級摘要，若允許的候選已試完，不要再手動重派那些已撞牆的池，依席位規則補位。若 `SLE_GEMINI_AUTO_SWITCH=0` 或另有未嘗試的允許池，先查 `--quota`，確認其他池仍可用或額度未知，再以 `--model` 明指該池；不得重試已撞牆的池。Gemini 改用 agy 的 `claude-*` 須標明同源，禁止 `gpt-*`。Codex／Claude 沒有同臂自動換池；Codex 階梯共用帳號額度，撞牆不靠換模型解決，依席位規則補位。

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

| exit code | 意義 |
|---|---|
| 0 | ok |
| 3 | CLI／runtime 不可用（含 prompt 超過上限、輸出整體命中已知錯誤哨兵、transport fail、codex 收到 `turn.failed`） |
| 4 | 已停用（2026-09-29 移除總時長上限後不再產生，碼位保留不重用） |
| 5 | weak（rc 0 但輸出過短） |
| 6 | rate-limit（retry 一次後仍命中） |
| 7 | silent-arm：早夭（60 秒 0 event），或啟動後閒置超過 `SLE_IDLE_TIMEOUT_S`；閒置三臂都適用、早夭不套 claude 臂，是唯一的時間型截斷 |
| 8 | PAUSE（`EXIT_PAUSE`）：`phase == "PAUSE"` 是 Headroom preflight／repair 或 dispatcher 自身例外，換模型也沒用；`orphan_reap_failed`（owned process tree 無法證明已收回）也是 PAUSE。這幾類同次 invocation 禁止換級或 fallback。`phase != "PAUSE"` 是未分類異常，codex 臂會換下一級 |

**CLI 派發前的政策閘門（`council.py`）三類拒絕，退出碼與帳本記錄各自不同**：①用法／政策錯誤（階段與命令不符、缺 `--policy-host`、政策關閉該席）→ exit 2，不記帳、不補位；②資源不可用（`dispatch-plan 未選擇`：額度耗盡或探測明確不可用）→ exit 3（臂故障碼，照下面補位流程），並記 `unavailable` 讓同 run 規劃補位；③硬煞車（`Council 派發暫停`：同 run 已存在的 pause／blocked／orphan_reap_failed、log 無法確認、required Web 席不可用）→ `EXIT_PAUSE`，並記 `gate_paused`（只留痕；硬煞車本身來自已存在的列，不新寫，所以資源恢復後不會被自己的紀錄永久卡住）。三類留痕都帶 `--change`／`--round`（v1 補位配對靠它），且 ②③ 的政策閘門留痕不算「嘗試過」，不佔重試次數。同 run 同臂最多嘗試 2 次（首次＋原樣重試一次），額度牆（rate_limit）不重試，之後走補位。硬煞車按 command 各自記憶，只有「同 command 後續 status=ok」才解除，別的 command 的成功、同 command 的失敗或 dispatch_start 都蓋不掉；log 只容忍檔尾沒換行、還沒寫完的最後一行，已換行的壞行一律 fail-closed。探測不到（`unknown`，例如 Claude 沒有非推論額度探測）不等於耗盡：顯式派發放行，派發本身就是探測；同 run 該臂自己的舊失敗也不擋它的有限重試。Web 派發同樣：任何帶 `--policy-run-id` 的派發（含一般 optional 席）都查硬煞車，取得鎖之後、送出之前再查一次。

prompt 上限：`--prompt-file` 預設 8000 字元（`SLE_PROMPT_LIMIT` 或 `--prompt-limit` 調整），超過回 exit 3；gemini 臂另有 16000 字元預檢（prompt 走命令列參數，撞作業系統長度限制），muse 不放寬這一條。

## 網頁席位（ChatGPT／Gemini Web，依政策派）

Web dispatch 由 `web_seat.py` 完成政策檢查後，在同一個程序內呼叫 provider adapter；adapter 只接受此共同入口建立的授權 context，直接執行 adapter CLI 即使自填政策環境變數也會在任何外部操作前拒絕。授權重驗核對政策 SHA、階段、命令與必要資源觀測。

網頁席位**是否派、派哪種形態由政策決定**（`council.seats.<seat>.enabled`、`council.dispatch.<seat>.<stage>`；review／drift-hunt／muse 都適用）。它們**不是 council.py 的子行程**：主代理經共同入口 `scripts/web_seat.py` 派發、收回，底層各用 `scripts/<seat>_seat.py`。目前登記 ChatGPT（`chatgpt_seat.py`，協議 `sle-council-web/v1`，經 `chatgpt-web-consult` 橋接操作已登入的 chatgpt.com）及 Gemini Web（`gemini_web_seat.py`，經 Ego Lite 操作 Gemini Web UI）；兩席各自保存並驗證派發、回程和報告。Gemini Web 預設採政策 `fallback` 模式：`dispatch-plan` 每輪讀最新可得的 Codex／Gemini CLI 額度和網頁橋接狀態，只有非自審 CLI 明確耗盡／本輪失敗、ChatGPT 橋接明確不可用，且 Gemini Web bridge probe ready 時才列入；unknown 不當成 available 或 exhausted。CLI 派發失敗後，必須用相同 `--policy-run-id` 重跑 `dispatch-plan` 才能讓它讀到本輪 log 並更新備援名單。`web_seat.py dispatch` 再按同一階段、政策鎖、宿主及即時資源觀測重驗，並把觀測與觸發原因寫入派發狀態和 Council log；若同 run 有 `PAUSE`／`blocked` 或無已知可用席位就停下，不得以 fallback 繞過。這只核實 bridge probe，不代表已登入成功或模型異質資格；真實派發仍可能回報登入／真人驗證需求。席位名單唯一正本是 `council_shared.py` 的 `CLI_ARMS`／`WEB_SEATS`，順序是多席同派的順序；`--arm`、`--merge-log`、`wait_council.py`、`check_goal_ledger.py`、`council_stats.py` 都讀此表。欄位契約只在 [council-web-v1.md](council-web-v1.md)。

**席位地位**：與 codex／gemini／claude 席同等效力，Critical 未解一樣擋放行；`COMPLETE` 只代表它做完，放行仍看 `score` 照 review 的三值規則歸類。不同對話即構成獨立席，**不保證模型家族異質**；模型名取回程 `reviewer.model`，log 標 `model_source=self-reported`，回報照實寫，不宣稱異質。網頁席位純唯讀，只讀得到 GitHub 上已推送的固定 SHA，看不到本機未推送的檔案、本機指令輸出與完整本機清單，這些要由主代理以補證遞過去。

**何時派、何時不派**：先跑 `sle_policy.py dispatch-plan --stage <階段> --host <宿主>`，`web` 有該席位就派、在 `off` 就不派，**不是必要席**（`required` 預設 false）——既有的席位要求（review 的兩席、研究帳本的每關兩席）不變；它出席時與其他席同等效力，缺席時照實揭露，不阻塞也不冒充。政策開啟但下列情況**仍不派**，並在回報寫明「第三席未派：<原因>」：①`git-check --action push --purpose snapshot --cwd <被審專案>` 回 `allow:false`（政策或專案 Git 策略不允許推送）——**不得繞過政策替使用者 commit 或 push**；②被審 head 沒有可推送的已提交快照（只有未提交的工作樹，請先依 Git 政策 commit 並 push 審查快照）；③使用者顯式指定其他單臂。`web_seat.py list` 同時輸出舊欄位 `ready` 及 `resource_status=ready|unavailable|unknown`：`ready` 只代表本機橋接可回應，不代表已登入或實際模型可派；timeout、壞回應或探測異常是 `unknown`，不得當成耗盡或可用，重試/重新探測後再決策。`unavailable` 只表示席位探測明確回報未就緒或 adapter 缺失。

**前置**：被審 repo 的 head（與 base）已依專案 Git 策略 commit 並 push，`--sle-sha` 是已推送的 SLE 契約 commit（與 `--head-sha` 可以不同；審 SLE 自己時要分開，免得待審版本替自己放行）。`dispatch` 會對指向 `--target-repo` 的 remote 做 fetch 後驗證，沒推或 remote 不是該倉庫都直接拒絕。`--cwd` 的鐵則不變（dogfood 指 `C:/sle_speace`；指到 plugin 本體或長得像 plugin 原始碼的目錄都會被拒）。

```
python ${CLAUDE_PLUGIN_ROOT}/scripts/web_seat.py <seat> dispatch --policy-stage <plan|ship|review|drift_hunt|muse> --policy-host <claude|codex|gemini|agy> [--policy-run-id <id>] --cwd <cwd> --repo-dir <被審 repo 本機目錄> \
  --command review|drift_hunt|review+drift_hunt|muse [--continue-from <前一個 dispatch_id> [--ack-human]] --target-repo <owner/name> --head-sha <40碼> [--base-sha <40碼>] --sle-sha <40碼> \
  --mission "<原始使命>" --task "<本次任務>" --stage "<階段>" --change <名> --round <N> --focus "<關注方向，不設限>" \
  [--authorized-repo owner/name@sha] [--context-file <補充說明檔>] [--inventory-file <.rsx 機械清單>] [--attach <原始證據檔…>]
python ${CLAUDE_PLUGIN_ROOT}/scripts/web_seat.py <seat> collect --cwd <cwd> --dispatch-id <id>   # PENDING 就再呼叫一次
python ${CLAUDE_PLUGIN_ROOT}/scripts/web_seat.py <seat> status --cwd <cwd>                         # 還有哪些派發沒收完
```

CLI 派發一律帶 `--policy-host`。當有效政策將任一 Web 席設為 `fallback` 或 `required` 時，Web 派發須帶 `--policy-host` 與 `--policy-run-id`；共同入口會以該鎖定 run 的即時資源觀測授權 CLI 與 Web 派發。`off`／一般 `optional` Web 席不需 run-id；`required` 的 run-id 義務只適用 plan／ship／review／drift_hunt，muse 不適用（muse 恆為新對話，不計入本輪放行）。

每次獨立審查預設是新對話、新 `dispatch_id`（不可重用；同一變更的後續輪可用 `--continue-from` 接續同一個對話，見下方「接續同一個對話」）；派發可與其他席位並行，各自 `collect`。`wait_council.py` **只等 CLI 臂**（網頁席位的終態列在 `collect` 時才寫，等它只會等到逾時）。`collect` 最多等 8 分鐘；每次派發或補證各有 90 分鐘收集期限（`--timeout-min` 可調）：逾期仍 pending 記 `unavailable`（冷卻中例外：冷卻優先、期限不延長，冷卻中一律 `PENDING`＋`retry_at`，冷卻結束後那一次讀取才依逾期規則處理），逾期才讀到的完整回程照收並標 `late`（log 與回報都有）。drift-hunt 要用 `--inventory-file` 附上本輪的 `.rsx` 機械清單（與其他臂同一份；網頁席位讀不到本機，所以整個原檔以**附件**上傳，訊息內只留筆數與 sha256；附件不可用時加 `--inventory-inline`，改內嵌 `.rsx/run/` 以外的列、`run/` 以下只給各目錄筆數）；其他大型原始證據用 `--attach`。

| outcome | 意思 | 主代理動作 |
|---|---|---|
| `SENT` | 已送出（`send_unconfirmed` 表示送達未確認：橋接帶 `conv_url` 的錯誤，或逾時、無輸出這類送出狀態未知的錯誤；補證中途被殺時重跑 `supplement` 預設視同已送出未確認，不會自動重送） | 接著 `collect`；送達未確認時直接 `collect` 對帳，**不要重派** |
| `PENDING` | 還在想 | 再 `collect`，不重派 |
| `COMPLETE`（exit 0） | 驗證合格的完成回程 | `score`／`findings`／`strategic_findings`／`report_markdown`／`extra_fields` 當該席結果；`score` 照 review 規則歸三值；`warnings`（如 `late_reply`、`supplement_id_not_echoed`）要在回報揭露 |
| `NEED_EVIDENCE`（exit 0） | 缺證據；附 `evidence_requests` 與 `preliminary_*`（**暫定、不得進 verdict**） | 備**原始證據檔**（不是摘要；大檔用 `--attach`），`supplement --evidence-file`，再 `collect`；同一派發補證最多兩次，第三次還要證據時 `collect` 自動終結成 `INCOMPLETE`（`evidence_rounds_exhausted`）走降級；主代理也可用 `collect --give-up` 主動放棄。一次把它要的證據備齊，補證額度很有限 |
| `HUMAN_INPUT`（exit 2） | 使用者在網頁插話 | 先把插話納入，再帶 `--ack-human` 重跑 `collect`（或 `supplement`）；使用者的話優先；只有真正由網頁使用者發的才算，我方自己送出但橋接沒記到的訊息，靠「開頭短短外掛提及＋我方標記行＋本次 dispatch_id」認出並濾掉（ChatGPT 網頁會改寫縮排、網址與外掛前綴，所以不比整則內容） |
| `INCOMPLETE`／`INVALID`／`UNAVAILABLE`（exit 3） | 席位沒給出可用結果（無法完成、回程不合格或串錯對話、橋接壞／額度／驗證／逾時） | 先用 Recovery plan 分類；只有有界、Policy 允許且 admission／帳本可接受的替代路線才補位。**不得**當通過或把殘缺回程的 findings 當 verdict |
| `ACK_PENDING`（exit 3） | 結果已落地但向橋接 ack 失敗 | 再 `collect`：會補 ack 並重播原結論，不重複採計 |
| `RESULT_LOST`（exit 3） | 席位其實做完，但中斷後報告原文重建不了（`SLE_COUNCIL_TRACE=0` 且橋接已不回該則） | 當作第三席失敗，走降級或重派新對話；log 有終態紀錄但沒有可用結論 |
| `RETRY_LATER`（exit 3） | 冷卻期內的 `dispatch`／`supplement`（什麼都沒送出也沒建立，附 `retry_at`）；或補證送出遇 HTTP 429／5xx（發生在橋接送出之前），什麼都沒送出，轉移已退回（逾時、無輸出這類「送出狀態未知」的錯誤改視同已送出未確認，回 `SENT`＋`send_unconfirmed`，不會要你原樣重跑） | 到 `retry_at` 之後把同一個 `dispatch`（用同一組參數與新的 dispatch_id）或 `supplement` 原樣重跑；派發沒有終結 |
| `BUSY`（exit 3） | 同一派發另一個 `collect`／`supplement` 正在跑（dispatch／collect／supplement 共用一把作業系統管理的跨行程鎖，鎖綁在持有者行程上：持有者怎麼死，作業系統都會立刻釋放，沒有過期接手或 pid 判定；上次被強殺留下的橋接孤兒行程是另一種 BUSY，見下方「橋接限制」） | 等它做完再跑，不要並行；強殺後這把鎖馬上就能重跑（橋接孤兒行程另有守門，見「橋接限制」）。`holder_pid` 是持有者的 pid（診斷用）；持有者卡住不放時，確認那個行程是不是真在做事再 kill，鎖會立刻釋放 |
| `ERROR`（exit 4） | **呼叫端**參數或前置條件錯誤（沒推送、cwd 不對、dispatch_id 重複、席位未登記…），不是席位故障 | 修好重跑；**不降級、不補位** |
| `ENV_ERROR`（exit 3） | 環境故障（fetch 逾時、檔案或 state 損毀） | 當席位不可用走降級；state 損毀要先看是不是殘檔 |
| `DUPLICATE` | 這則回覆已處理過／派發已終結 | 不重複採計；結論取不到（上次輸出前被中斷）時加 `collect --replay` 重播 |

驗證與資料保存：只認 `dispatch_id` 相符、身分欄位回顯正確、引用都在授權的 (repo, SHA) 內且查得到（被審倉庫與本機有 git 的契約倉庫：path 必須是 blob、行號不得超過檔案行數；本機查不到的倉庫，回報的 `warnings` 帶 `refs_unverified:<數量>`，主代理不可把這些引用當成已核實）的合格回程（逐條規則只在 council-web-v1.md；合格只證明有結構、引用查得到，不證明席位真的讀懂，抽查仍是主代理的事）；回覆原文、終態、待 ack、待寫的 log 列**同一次存檔**，之後才寫 log、才向橋接 ack；任何一步被中斷，下次 `collect` 補寫 log、補 ack 並重播（log 以 `ts` 去重，所以補寫是冪等的）；`SLE_COUNCIL_TRACE=0` 時不留原文與 trace，只留 sha256（補 ack 時改重讀同一則並核對雜湊）。log 每列的 `ts` 與 CLI 臂同義＝派發時間（`ts + elapsed_s` ＝完成時間，研究帳本靠它），同派發各列的 `ts` 以微秒錯開避免被 `--merge-log` 去重吃掉；`started`／`finished_at` 另給明確時間。

**暫時性橋接錯誤**：ChatGPT 後端回 `http_429`／5xx、橋接逾時這類暫時性錯誤，`collect` 先回 `PENDING`（連續 3 次才記 `unavailable`）；已記 `unavailable` 的派發，回覆其實可能早就好了，用 `collect --retry` 重新收回。補證送出遇 429／5xx 同理回 `RETRY_LATER`，不終結（逾時、無輸出這類送出狀態未知的錯誤例外，回 `SENT`＋`send_unconfirmed`，見上表）；所有暫時性錯誤都會寫入冷卻檔並附 `retry_at`，`--retry` 先過冷卻、不重設期限。

**交叉辯論**：獨立首輪回程固定（`COMPLETE`）之後才可進行，且只能開一次、不可倒退：`supplement --phase cross_review --evidence-file <對方席位的結論>`。辯論的 log 列記成 `cross_review_ok`／`cross_review_failed`，不算成第二筆席位成功；辯論的結果另存 `cross_final`，**首輪終態與 `status` 顯示都不被辯論失敗改寫**；辯論送不出去只回 `UNAVAILABLE`。補證送出途中被殺（意圖已落地、橋接回覆沒記下）時，重跑 `supplement` **預設視同已送出未確認**（橋接沒有以 `supplement_id` 去重，貿然重送會產生兩則補證）：先 `collect` 對帳。研究派發（綁 Goal 帳）改由 Goal authority 判斷：authority 沒發出送出權（無 attempt、`reserved`、`not_sent`）才可證明沒送出、自動退回重來；已發出送出權就只能 `collect`，`--resend` 一律不再送。非研究派發沒有 authority，操作者確定沒送達才加 `--resend`。只有橋接在按下送出鈕之前就回報的結果（插話、`selector_missing`、`submit_not_enabled`、無 conv_url 的 429／5xx）算沒送出，其他一律未確認；Gemini 未確認也回 `SENT`＋`send_unconfirmed`。`_presend` 的判定同樣套用在非研究派發（比舊版嚴格、刻意保留）：只有上述白名單結果才算沒送出，過去被當成可重試的未知錯誤現在一律視同可能已送達、回 `SENT`＋`send_unconfirmed`，不會要你原樣重跑。Gemini 改看 `_run_ego` 回傳的型別化失敗階段 `stage: pre_input`（ego 行程起不來、登入／人機驗證／UI 不可用、taskspace 或新對話確認失敗、`Input.insertText` 失敗）才算沒送出，逾時、ego 結束碼與未知例外一律未確認。研究派發的初次送出另有 Goal 送出權：預檢當下的帳本前綴仍成立才發出，預檢之後的 freeze／final-check／收尾會讓送出被拒（`UNAVAILABLE`＋`dispatch_reservation_refused`，沒呼叫 provider），其他席位的 direct-seat 追加不影響。回程必須能證明屬於本派發（`dispatch_id` 相符，補證另需回顯 `supplement_id`）才能結清 `finished_unrecorded`；串錯、過期或沒有 JSON 的回覆一律留待。補證收據寫進 Goal authority 失敗時，`collect` 回 `PENDING`（`goal_receipt_pending`），下次 `collect`（含 DUPLICATE／recovery 路徑）先冪等重送。研究派發的補證回程回顯 `supplement_id` 才是該補證的 receipt；沒有 receipt 的補證不能被登帳或結清。補證與辯論送出前若使用者在網頁插話，`supplement` 回 `HUMAN_INPUT`，讀過再帶 `--ack-human`；沒有明確送出就整個轉移退回、不計補證次數；送達未確認則視同已補證（次數、世代、期限都已轉移），直接 `collect` 對帳。補證回程必須回顯 `supplement_id`，不符判 `INVALID`。

**研究派發的送出邊界（Phase 2 round 4A）**：①Gemini `_run_ego` 只有「暫存模組寫不出、行程起不來」才標 `pre_input`；行程啟動後的任何狀況（含暫存目錄清理失敗）一律視同可能已送出，只能 `collect` 對帳；頁面輸入失敗的換頁重試只認 JS 自己證明「按 Enter 之前」失敗（`page_input_failed`），不再比對錯誤文字。②初次與補證的送出權（`claim_dispatch_send`／`claim_supplement_send`）在 Goal 鎖前後各重評一次 Council 硬煞車（與 `direct_seat._hard_pause` 同一推導），有就拒絕（`SendRefused: hard_pause`）；Council log 的寫入不在 Goal 鎖內，殘餘窗口是「一次讀取」的寬度，不是零。③確定沒送出（證據改變、reservation 或送出權被拒、輸入框前失敗）的研究派發，在同一次狀態轉換寫下 `not_sent` 終態列（事件 id＝`<dispatch_id>:not_sent`，冪等），之後任何 `collect`／`--give-up` 都會補寫缺的那一列；否則 `dispatch_start` 會被 owner 掃描永遠當成未結清。④`cross_review` 是獨立的補證效果：它的請求位元組與回程 receipt 自成一體、不進獨立席的證據封包，所以首輪回覆照常 `from-log`＋`record-seat`；先登記席位再開辯論會被 Goal 拒絕（reservation 已結清）而不是送出後卡死；辯論回程不是盲審席位，不能登記。⑤研究派發收到身分（dispatch_id＋補證世代）對不上的回覆，只留一份未驗證稽核紀錄、`collect` 回 `PENDING`，保持唯讀對帳開著，過了期限才判 `INVALID`；身分對得上但報告格式不合（Gemini 報告過短等）則先記送達 receipt 再判 `INVALID`。

**退出碼只用來分三類**（參數錯誤、參數檔讀不到也走 4，輸出 JSON `ERROR`）：0＝可以往下走；3＝要處理（`INCOMPLETE`／`INVALID`／`UNAVAILABLE`／`ENV_ERROR` 走降級；`RETRY_LATER`／`BUSY`／`ACK_PENDING` 是重跑，不是降級——以 `outcome` 為準，別只看退出碼）；4＝呼叫端自己的錯；2＝`HUMAN_INPUT`（或沒給參數印用法）。

**`RESULT_LOST` 與研究帳本（已決定的取捨）**：此時 log 仍有該派發的 `ok` 列，帳本照「席位完成」計；這是正式接受的語意（帳本只做機器旁證，不讀報告）。結論必須實際取得由主代理負責：收到 `RESULT_LOST` 就要重派新對話，新派發自己的 `ok` 列才是可用結論，不得拿舊派發的結論或把它當已有可用結論。

**收尾前**：跑 `status`（壞掉或空的 state 檔列為 `corrupt`、終態已存但 log／ack 沒補完列為 `unsettled`，都算 open），已派的第三席必須都有結果（`finished:*`）或明確揭露「缺席／補位」；還在 `pending` 或 `need_evidence` 的席位不是缺席，不能當它不存在。

**降級**：第三席失敗**不阻塞整輪**。`web.<seat>.required` 為 `true` 時保留 `PAUSE`／`required-review-seats-unavailable`，不得用 fallback 繞過。可選席位依 `dispatch-plan` 的 `web.<seat>.fallback` 處理，`subagent` 才可走下一節補位並標明來源，`absent` 則回報缺席與原因。橋接找不到、`handoff`（登入／真人驗證／額度用盡）、`selector_missing`（網頁改版）不原樣重派。`INVALID` 不計席；只有 Policy 允許時，才可開新 dispatch，次數受 `dispatch-plan` 的 `invalid_redispatch` 限制（預設 1）。不得改寫失敗回覆、盲審身分或帳本來湊席。

接手、壓縮恢復或遇到 `INVALID`／等待異常時，先執行唯讀 `sle_recovery.py resume --cwd <目標專案> --ledger-run <ledger run> --policy-run-id <政策鎖 ID> --host <主駕駛>`；多個政策鎖可重複帶 `--policy-run-id`。依 `event_plans`、`actions`、`ledger_gap_plan` 與 `stage_gaps` 接續，不把 `UNKNOWN` 當成無路，也不把只列出的 Policy replan 當成已派出補位。舊版 `--run-id` 僅在 ledger run 與 policy lock ID 相同時相容使用。

等待與 Web 回收分開走：`wait_council.py --cwd <cwd> --dispatch-id <id> --status-only` 只讀 CLI Council dispatch；Web dispatch 一律用 `sle_recovery.py watch --cwd <cwd> --target-type web --target-id <dispatch_id> --deadline <epoch> --timeout <秒> [--run-id <policy-run-id>]` 做有期限的 status-only 觀察。若回 `COLLECT_REQUIRED`，依輸出的 owner action 呼叫該席 `collect --replay`；送達、ack 或 log 對帳不得重新派發同一 dispatch。一般 Web `status` 也只讀 owner 狀態，`unsettled` 且沒有待確認的人類插話時才可 replay；`pending`／`need_evidence` 繼續收集或補證，不算缺席。

`INVALID`／逾時後只依 Recovery 的失敗分類與同一 policy lock 重新跑 `sle_policy.py dispatch-plan`。舊式 capability flags 只記錄呼叫端聲明；正向聲明不證明能力可用，明確 `--no-subagent-available` 則優先停用該次 fallback 並回 `DECLARED_UNAVAILABLE`，不代表取得新鮮 host receipt。沒有新鮮 receipt 且未明確宣告 unavailable 時，按 Registry 的 `HOST_TOOL_PROBE` action 執行探測。`REPLAN_DISPATCH` 只更新允許的候選與下一步，不代表 replacement 已送出。任何 CLI／Web／Direct Seat replacement 都要再通過現有 Policy、必要的席位 admission、盲審獨立性、因果順序與 `check_goal_ledger.py`；硬煞車、required provider、retry 上限或 Ledger freeze 不可繞過。不得把 INVALID 當成功、重派已完成 dispatch，或改寫失敗回覆與帳本。

**研究帳本**：`check_goal_ledger.py` 把網頁席位當一個席位，每關下限仍是兩席；它是追加席位，不提高下限。

**席位計數單位（查帳前先讀這段，2026-11-28 實測）**：帳本認的席位名取自 council log 的**檔名**（`log.<arm>.jsonl` 的 `<arm>`），計數走 set——同一個名字派一百次仍只算一席；補位要與**同名**的失敗紀錄配對才算那個臂。因此「我派過三個 agent」在帳本裡是 0 席：子代理不寫 council log，只有經 `council.py`／`web_seat.py` 真正落 log 的派發才計數。MUST NOT 以重派、多派或補位宣稱湊齊兩席。本機可取的席位名要實查，不要照範本假設：`ls <cwd>/.rsx/run/council/log.*.jsonl` 逐檔 `grep -c '"change": "<run 目錄名>"'`，實測某一輪只有 `chatgpt` 有列（16 列），`claude`／`codex`／`gemini` 各 0 列 → 可用席位名只有 1 個，該輪各關 2 席不可達，帳本不會 `LEDGER PASS`。這屬環境事實，不是補派就能解的缺口。

**查網頁席位有沒有真的交付**（別只看 `collect` 的 verdict）：報告原文落在 `<cwd>/.rsx/run/council/web/<dispatch_id>.reply1.txt`，先看它的**位元組數**；有 bytes 代表席位回話了。它被判 `weak`（頂層缺 `results` 鍵）時內容仍在那個檔裡，是人讀得懂、機器收不進——此時照實寫「席位有交付但回程協定不合」，並把該輪標 `incomplete-verification`，不得把有 bytes 的回覆當 0 丟掉，也不得因它丟掉就宣稱該席沒出席。

**單席重審**：只想重審網頁席位、不重派已通過的 CLI 席時，用 `--arm chatgpt`（review／drift-hunt／muse 通用；多個網頁席位時指名要重審的那個）；它不可用就回 `PAUSE`（`required-review-seats-unavailable`），因為使用者指定的就是它。

**讀取節流與冷卻**：網頁席位被 ChatGPT 限流（`http_429`）時，席位把「下次可讀時間」寫進橋接家目錄的冷卻檔（`~/.chatgpt-consult/sle-cooldown.chatgpt.json`；範圍＝一份橋接設定、一個帳號，跨專案、跨派發共用；`SLE_WEB_COOLDOWN_DIR` 可覆寫；要手動解除就刪這個檔）。冷卻中：`collect` 回 `PENDING`＋`reason=cooldown`＋`retry_at`，`supplement`／`dispatch` 回 `RETRY_LATER`（exit 3、什麼都沒送出也沒建立），都不碰橋接；純本地操作（ack、`--give-up`、已終結派發的查詢、有已存回覆的 `--replay`）不受影響；沒有已存回覆（`SLE_COUNCIL_TRACE=0`）的 `--replay` 要重讀橋接，會走冷卻與暫時性錯誤處理：回 `PENDING` 並記 `replay_pending`，下一次普通 `collect` 自動續播，只有讀到內容卻確定不符才回 `RESULT_LOST`；冷卻檔鎖被占住時回 `reason=cooldown_lock`，寫不進去時輸出 `warnings: ["cooldown_write_failed"]`。暫時性錯誤（429、5xx、逾時、無輸出）的退避＝`min(600s, 60s×2^(n-1))`×0.75–1.25 的隨機係數，進橋接前另預約 30 秒最小間隔。**冷卻優先、期限不延長**：冷卻中一律 `PENDING`，冷卻結束後那一次讀取才依逾期規則處理；`--retry` 保留原期限、冷卻中不重開。**排程建議**：兩次 `collect` 間隔至少 8 分鐘（`--wait-min` 預設已是 8，一次長等待），不要每幾分鐘輪詢；`status` 會列出 `read_stats` 與冷卻狀態，429 比例用 log 的 `reads`／`r429` 事後計算（2026-11-26 基準：66 次 read 中 12 次 429）。這些常數（60／600／30 秒）都是未驗證的暫定值。

**接續同一個對話（`--continue-from`）**：同一個 change、同一個 target_repo 的後續輪（修完再審、再掃、`/sle:plan` 迴圈裡 drift-hunt 之後的 review）可以用 `dispatch --continue-from <前一個 dispatch_id>` 接續同一個 ChatGPT 對話，少開對話；`muse` 永不接續。席位在前一個派發的鎖之下檢查資格（命令限 review／drift_hunt／review+drift_hunt、前一個終態為 ok 且已收尾、有 `conv_url` 且橋接有 topic 綁定、無存活的孤兒橋接行程、無有效 successor、累計位元組未超限）；**任一不成立就自動退回開新對話並在 `warnings` 寫原因**，所以呼叫端可以放心帶。網頁上有使用者插話時回 `HUMAN_INPUT`（exit 2，什麼都沒送出）；納入後以**新的 dispatch_id** 重派並帶 `--ack-human`。已有後續派發的前一個派發不能再 `collect --retry` 或 `supplement`。**延續輪是「延續審查」**：ChatGPT 看過上一輪結論，不是盲審；算同一席、照常擋放行與記分，但主代理寫報告時必須明寫「這一席是延續審查（看過上一輪結論）」，且不得當作獨立證據；要同一版本的獨立意見就不帶 `--continue-from`、另開新對話。延續輪每一次回覆（含補證與辯論）都必須回顯 `continuation: true` 且 `reviewer.independence` 為 `continued-conversation`（見 `council-web-v1.md`）。對話上限只用累計位元組估計（暫定 600000，未驗證，不掃回覆文字找 context-full 字串）。`check_goal_ledger.py` 不區分延續輪與盲審輪。**共用對話不保證減少 429**：沒有資料比較開新對話與接續對話，節流才是主要槓桿。

**合併派發（`--command review+drift_hunt`）**：一則訊息要求兩份結果（`results.review`、`results.drift_hunt`），兩個都 `COMPLETE` 才算 `COMPLETE`；任一項缺、不合格或 `INCOMPLETE` 就整份非 `COMPLETE`（`reason` 寫 component 名）；有項目 `NEED_EVIDENCE` 而其餘合格時，整份走 `NEED_EVIDENCE`：已完成項的有效結果保留（回程 `retained_results`），只對缺證據的項用 `supplement --component <名>` 補證，補齊才 `COMPLETE`（細節見 council-web-v1.md）。log 起訖列按 component 各寫一筆（`command` 為 `review`、`drift_hunt`，都帶真實耗時），第二筆標 `shared_row`，`council_stats` 只計一次。**使用時機由政策決定**：預設 plan 與 ship 階段用合併派發（`council.dispatch.<seat>.plan|ship=merged`），獨立呼叫 review／drift-hunt 只跑指定技能（`split`）。合併的是派發行為，不是職責：兩份結果各自驗證、記錄、補證，不得把同一次呼叫當成兩個獨立席位。plan 階段合併派發與 CLI drift-hunt 並行，收集可用的漂移結果後再跑 CLI review；ship 階段在實作完成後派發。

**橋接限制**：橋接的 `threads.json`（綁定檔）寫入已加作業系統鎖，多個派發同時寫不會互蓋；但「父行程被強殺後，已經啟動的 ego-browser 子行程仍可能繼續執行」是橋接層本質限制，鎖釋放不等於上一個邏輯操作已結束——強殺後先 `collect` 對帳，不要假設上一則送出沒發生。SLE 把每次橋接呼叫的行程 pid 記在 `<id>.bridge`：`collect`（含 `--retry`）與 `supplement` 這類會呼叫橋接的操作，會先看上次留下的橋接行程還活不活，還活著就回 `BUSY`（`reason=orphan_bridge_still_running`，附 `holder_pid`；`holder_pid=-1` 表示橋接啟動中就被殺、pid 沒落地，30 分鐘內保守擋著），確認它結束再重跑；`status` 只讀本地狀態，不受影響；BUSY 時不會覆蓋或刪掉孤兒的標記。橋接的 `threads.json` 寫入採 patch 語意：每個操作只寫它自己改的欄位（`seen` 取聯集），在作業系統鎖內與最新紀錄合併，所以別的程序剛記下的 `last_done_id` 不會被舊快照蓋回；新對話綁定（含 `--rebind`）整筆取代、不繼承舊對話的紀錄；取鎖等不到 30 秒就失敗，不無鎖寫入；`done`／`read`／`send` 寫綁定時帶對話世代條件（`expect_conv`），對話已被改綁就拒絕寫入，舊操作污染不了新綁定；Windows 上讀檔與換檔互相被拒時短暫重試。若 `send` 已送出、卻因此沒能寫下 topic 綁定，橋接回 `error` 並帶 `conv_url`（`binding_not_saved`）：席位視同「送達未確認」，之後改用 `--conv <conv_url>` 讀取、ack 與補證（首讀帶 `--baseline-id <我方送出那則的 message_id>`，只把它之前的訊息當已讀，之後的使用者插話照常回 `HUMAN_INPUT`；送出未確認但綁定也寫不進去時同樣把 conv_url 交還），不會判死、不會留孤兒對話。

**已知限制**：自動操作訂閱帳號網頁，使用者已知情接受；網頁改版會讓橋接回 `selector_missing`；橋接綁定檔一次只讓一個 agent 寫；網頁席位的 JSON 不保證合法，所以一律過 `<seat>_seat.py` 的驗證；本輪該派哪些席位由 `sle_policy.py dispatch-plan --stage <階段> --host <宿主>` 算出（含依宿主排除主駕駛自己的 CLI 臂）；明確 `--no-subagent-available` 使本次 fallback unavailable 並阻止 probe，但不建立新鮮能力 receipt；其他未有同 run 新鮮 host receipt 的情況照 Registry `HOST_TOOL_PROBE` 執行探測；派發仍是主代理照本節程序呼叫 `web_seat.py` 與各席位，`web_seat.py dispatch` 必須帶 `--policy-stage <階段>`。

## 外部臂失敗的降級階梯

所有 caller（review、drift-hunt、muse、autopilot、plan、ship）共用。目標是**維持席位數量與獨立視角**，不是減少工作量。

使用者顯式指定單臂（例如 `--arm codex`）時不走本階梯：那臂壞了就回 `PAUSE`（`pause_reason: required-review-seats-unavailable`）並說明，建議改用 `--arm auto`。

1. **一臂失敗** → 若是 Gemini 額度牆，預設由 `council.py` 自動切到尚未耗盡的不同額度池；候選都已嘗試時依額度牆規則補位，不重派已撞牆的池。只有關閉自動切換或尚有未嘗試候選時，才查 `--quota` 並明指候選模型。Codex／Claude 沒有同臂自動換池，依額度牆規則補位。其他失敗：主代理**先對該臂補跑一次真 CLI**（同一支指令原樣重跑），再考慮換人：真 CLI 才是這個席位原本要的獨立視角，subagent 是替代品不是首選。重試**只一次**、不計入 review 輪次，也不能因為「再試一次也許就好」反覆重跑。claude 臂在桌面 app 的 session 裡失敗時尤其要跑這一次：宿主把自己的 `CLAUDE_CODE_*` 傳下來會讓子 claude 假稱未登入，council.py 已在 `_claude_env()` 剝掉那組變數，重試就是驗證它真的剝乾淨了。仍失敗才派一個 subagent 補做同一席位：優先 `Agent(subagent_type="verifier")`；該角色不可用則 `Agent(subagent_type="general-purpose", model="sonnet")`。一律顯式帶 `model`，不依賴預設繼承主代理當下的模型。權限與職責等同外部臂，結果就是該席位的結果，不標記為次等。
2. **兩臂都失敗** → 兩臂**各自**先補跑一次真 CLI，仍失敗才同規格派**兩個**獨立 subagent 補兩個席位。不縮成單一視角、不用「只剩一臂」當理由降低結論的份量。
3. **subagent 機制本身也失敗** → 先查是什麼原因叫不起來、修好執行環境，再補回席位，回到原任務。這類修復不計入 review 輪次，也不是任務結束的理由，不能因為工具壞掉就把沒審過的東西當成審過。
4. **當前宿主沒有可用的子代理工具** → 雙 CLI 均失效時回 `PAUSE`。確認工具已提供的宿主使用當前工具及其回報的身分，例如 Codex 的 `spawn_agent`，並標明同源或補位。

5. **第三席（網頁席位）失敗** → 按上一節「第三席」的降級規則處理。

補位只在本次 invocation 有效，下一次重新嘗試原本的外部臂，不保存失效狀態。補位過的席位要在回報中標明「由 subagent 補位」，**補位不冒充外部臂**，讓使用者知道這一輪獨立性的來源。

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

## file-path mode 的掃描邊界

`review` 與 `drift-hunt` 採 file-path mode：`REVIEW_INPUT` 是路徑清單＋摘要＋focus，審查者自己讀檔，不貼全文進 prompt。它 SHALL 明列本次需要讀取的**絕對路徑根目錄**與每個根的用途，並以 `--scan-root` 傳給 council.py（見「派發閘門」）；多根建議以分號分隔，逗號只在說明文字開始前分根，說明開始後的逗號視為說明內容。說明用 em dash、en dash 或 `|`，路徑本身含空格、括號或空格連字號時可保留原樣。審查臂以這些根為任務範圍（讀取不強制隔離，見下）；根目錄不存在、清單缺失或需要越界才能判斷時，回報 `incomplete-verification`／`PAUSE`，不得把「全機掃描」當補救。

### 唯讀 caller 的執行模式

`review`、`drift_hunt`（接受 `drift-hunt`）與 `muse` 是唯一有效的 council caller。CLI 會先正規化命令並拒絕未知值，避免拼錯後落入可寫分支。三種 caller 的 Codex 使用 `--sandbox read-only`，Claude Code 使用 `--permission-mode plan`；`plan`、`autopilot` 與 `ship` 是主代理工作流程，不是 council 的 caller。`autopilot` 目前以 `--command review` 呼叫 council，因此該次呼叫走 review 唯讀分支。新增或調整 argv 時，必須同步更新 `council.py --self-check`。

Gemini 唯讀席位**就地讀真實目錄**，且**不限制讀取範圍**（2026-11-02 user 決定：agent 夠強，不做隱私隔離）。`SCAN_ROOTS` 只當 agy 的 workspace 根（`--add-dir`）與任務範圍提示，不是權限邊界。設定是 `agentMode: plan`＋`enableTerminalSandbox`＋`toolPermission: request-review`＋`allowNonWorkspaceAccess: true`，`permissions.allow` 是 `read_file(*)`；deny 寫檔／命令／MCP／讀網址，另對每個工作區 deny `.rsx/run/council` 與 `.rsx/run/tmp`——那邊放考題與各席 verdict，讀到會破壞席位獨立性（這是獨立性，不是隱私；`/sle:ship` 的 diff 暫存檔因此放 `.rsx/run/review/`）。

**為什麼不能收窄 allow（2026-11-02 根因，實測）**：Gemini 席走的是 Antigravity CLI（`agy`，內部代號 jetski），不是 Gemini CLI。agy 在 headless 下遇到「不在 allow 也不在 deny」的 `read_file`，會想問使用者、無人可答而自動拒，**整輪直接結束、零輸出**（`stderr` 為 `jetski: no output produced — a tool required the "read_file" permission…`），之前讀過的全部白費。明確的 deny 則只是一次可存活的工具錯誤。席位常會順手讀上一層的 `AGENTS.md` 或自己的 `settings.json`，白名單因此幾乎必然踩到。加兜底 `read_file(*)` deny 也不行：deny 優先於 allow，清單內的讀取一起被擋。council 另有自己的規則：被 deny 的讀取會讓該席 `turn_failed`（fail closed），所以 deny 越少越好。

席位跑在每次執行獨立的 Antigravity CLI profile：子行程的 `HOME`／`USERPROFILE`／`APPDATA`／`LOCALAPPDATA`／`TEMP` 指向本次 run 的私有暫存根（Windows `%TEMP%\claude\sle-council-<SID>\council-readonly\<command>-<random>\`；POSIX `<canonical-temp>/claude/sle-council-<uid>/council-readonly/<command>-<random>/`），不讀也不複製使用者全域 agy settings。Windows private root 用 protected DACL 並以 owner／pinned handle 驗證，POSIX 驗 owner 與 0700 mode——這隔離其他帳號，**不隔離同一帳號的程序、SYSTEM 或管理員**。

`--cwd` 與 `SCAN_ROOTS` 過 `_check_scan_root`，現在只擋**結構**問題：UNC／裝置路徑、磁碟根、非絕對路徑、reparse point、非目錄，以及 `.rsx/run/council`、`.rsx/run/tmp`。敏感目錄名（`.claude`、`.ssh`…）與家目錄不再被擋。三臂（codex／gemini／claude）與 `--merge-log`／`--live-arm` 的 `--cwd` 都從 `main()` 的 `_checked_cwd_arg` 過這道守門；被擋時印 `[CWD-REFUSED]` 並以 exit 3 收尾——那是呼叫端參數錯，不算輪、不是臂故障、不補位。codex 臂用 `--sandbox read-only`、claude 臂用 `--permission-mode plan`，本來就能讀範圍外的檔。唯讀席位不吃 `SLE_GEMINI_EXTRA_DIRS`（有設就印一行 `[EXTRA-DIRS-IGNORED: gemini]`）。席位讀的是**即時檔**：派發後到回收前不要改動 `SCAN_ROOTS` 內的檔案，否則審過的與交出去的不是同一份。Gemini 只用最終 `result.response` 作 verdict，空白 final 不得用串流片段補成成功。禁寫檔／禁命令是 caller 自己設的規則，所以席位被擋下 `write_file`（agy 照 plan mode 一定想寫自己 brain 目錄的 plan 檔）是**預期行為**，不判該席失敗；只有被擋**讀取**才讓整席 exit 3。

本次 run 的隔離 profile、per-run settings 與子行程的暫存目錄都位於上述私有暫存根的子目錄；正常結束時清理本次 run。Windows 殘留留在 `%TEMP%\claude`，由既有暫存排程按保留期限回收；POSIX 殘留依作業系統 temp 清理機制處理。暫存根驗證失敗就停止，不啟動子程序、不退回一般 `%TEMP%`。清理錯誤只記警告並保留已取得的 Gemini verdict，不把成功結果改判 unavailable。不要把這些輸出寫進 repo。

禁止 `find /`、`find C:\`、`Get-ChildItem C:\ -Recurse`、從磁碟根開始的遞迴 glob，或任何未以 `SCAN_ROOTS` 限定的等價命令。這是**讀取紀律與資源上限，不是隔離牆**（席位技術上仍可讀到範圍外的檔，見上方誠實邊界）；需要更多範圍時由主代理擴充 `SCAN_ROOTS` 後重新派發。



## muse 的例外參數

`/sle:muse` 是發想型 caller，不走 file-path mode，`CURRENT_THINKING` 直接帶 context 餵進去。呼叫時傳 `--command muse`，council.py 自動放寬 review 專用的三個機制（等同 `--prompt-limit 0 --min-chars 0 --early-fail-s 0`，顯式傳值仍優先）。另有輸出保全：非 0 退出碼但 verdict 非空時不降級（閒置中止的 exit 7 不保全）；`exit == 0` 但 verdict 完全為空仍判 weak 並換級。muse 的 live log 是 `live.muse.<arm>.log`。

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
| `SLE_GEMINI_EXTRA_DIRS` | `""` | agy 跨 root workspace：用 `os.pathsep` 分隔多個額外 dir、council.py 自動 `agy --add-dir <each>`。**只有可寫入的 agy 分支吃它**，而該分支（`WRITABLE_COMMANDS = {"ship"}`）目前不在 CLI `--command` 的 choices（只有 review／drift_hunt／muse）裡 → 現行没有任何 caller 拿得到它，留作保留介面。唯讀席位（review／drift-hunt／muse）一律忽略並印 `[EXTRA-DIRS-IGNORED: gemini]`，讀取範圍由派發單裡的 `SCAN_ROOTS：` 管——那是**讀取紀律、不是隔離牆**（agy 的 `permissions.allow` 只授權、不畫界；`permissions.deny` 真的會擋它點名的路徑，被擋的讀取直接讓席位 exit 3。見 `skills/about/references/council.md` 的誠實邊界） |
| `SLE_IDLE_TIMEOUT_S` | `600` | 距最後一次新輸出多久判定臂閒置卡死（exit 7 silent-arm，與 0-event 早夭同碼）；三臂都適用，是**唯一**的時間型截斷——有輸出就不截斷、沒有總時長上限。設 0 關閉＝完全不截斷 |
| `SLE_HEALTH_PROBE_CMD` | `""`（未設） | 臂失敗（exit ≥ 3）時執行的健康探針指令，輸出攤到 stderr 的 `[HEALTH-PROBE: <arm>]` 區塊與 log。預設未設＝完全不執行，plugin 不假設任何機器特有工具存在。**必須是可直接執行的指令，不能是 shell 函式或 alias**（例如本機的 `hh` 是 bash 函式，要設成它底層的可執行檔） 。**參數不支援帶空格的引號化值**（如 `--config="C:/a b/x.json"` 會被切壞；整個路徑加引號可以） |
| `SLE_HEALTH_PROBE_TIMEOUT_S` | `10` | 健康探針執行逾時 |
| `SLE_CODEX_MODEL` | 已退役 | 同上；單模型驗證改用 `--model` |
| `SLE_CODEX_PROFILE` | `""` | Codex 臂 profile 覆寫，會以 `codex exec --profile <值>` 傳入；空字串不傳，避免分發 plugin 綁死本機 profile |
| `SLE_CODEX_REASONING_EFFORT` | 已退役 | 不讀；殘留會印 `[ENV-IGNORED]` 並從臂子程序 env 剝除。要改 effort 用 `--effort`，各 tier 的值在 `sle_policy.py` 解析的 `council.models`（預設檔 `sle_policy_defaults.json`，可由全域／專案層覆寫）。 |
| `SLE_CODEX_MODEL_LADDER` | 已退役 | 0.8.85 起不再讀取，設了無效、也不提示。模型、思考強度、額度門檻、備援的唯一權威是 `scripts/sle_policy_defaults.json`；實際生效值用 `council.py --quota` 的 `tiers` 看，這裡不抄值（抄了就會漂移）。 |
| `SLE_CODEX_TIMEOUT_S`／`SLE_CODEX_MIN_RUNG_S` | 已退役 | 2026-09-29 隨總時長上限與階梯預算一起移除；設了（非空且非 `0`）只印 `[TIMEOUT-DEPRECATED]`、不生效。CLI `--timeout` 同樣退役 |
| `SLE_CLAUDE_ARM_API_KEY` | `""`（未設） | claude 臂改吃**訂閱附的 Claude Platform API 額度**：設了才注入 `ANTHROPIC_API_KEY`、把 shim 從 PATH 與已知候選摘掉、跳過 claude 臂的 Headroom 預檢（codex 臂不受影響）。process env 查無會回查 User 層註冊表（桌面 app 的 session 繼承不到 User 層 env，只設 env 會判成未設＝照扣訂閱）；設成**空字串**是明言關掉、不回查。未設時走訂閱 OAuth。席位用的模型與思考深度不吃這裡，由 council pin（見 `skills/about/references/council.md`） |
| `SLE_HEADROOM_ROUTE_SSOT` | `""` | Headroom route 的 PowerShell SSOT 絕對路徑；CLI `--route-ssot <絕對路徑>` 直接覆寫本變數。設定時 `run_arm` 在階梯迴圈外執行一次 preflight／必要時 repair，確認 codex／claude 臂的 Headroom port 健康（claude 臂設了 `SLE_CLAUDE_ARM_API_KEY` 時跳過——那條路根本沒有 Headroom 可繞）；判定失敗回 `EXIT_PAUSE`（不觸發階梯換級、不觸發健康探針）。未設定時完全不執行 |

CLI 覆寫：`--command`／`--min-chars`／`--early-fail-s`／`--tier`／`--difficulty`／`--model`／`--effort`；`--quota` 唯讀列各臂剩餘額度與生效的 `tiers`。

## log 與 trace 位置

council 自己的產物全部在 `<cwd>/.rsx/run/council/`（`.rsx/run/` 是 ignored）：

- `live.[<command>.]<arm>.log`：mid-run 即時輸出。
- `traces/<ts>-<command>-<arm>.log`：結構化 JSONL（逐行 `json.loads`），含 token usage，事後驗屍用。`SLE_COUNCIL_TRACE=0` 是隱私逃生口。
- `log.<arm>.jsonl`：每臂一檔，避免雙臂並行寫入 race；`council.py --merge-log` 合併成 `log.jsonl`，不要手動讀寫合併。每筆另記 `rungs`（降級階梯各級的 `model`／`status`／`exit`）、`tool_error_count`／`tool_errors`（gemini 席位中途的工具錯誤明細，只觀測不判死）、`turn_failed_reason`（判死原因，空字串代表不是 turn 自己掛），給研究 goal 的 `check_goal_ledger.py` 與事後驗屍用。該帳本（範圍型題每批一本，「終驗後交付檔不得再改」作用到該批查完帳為止，見 `research-run`）只判五類機器旁證（派發與回程、凍結檔 sha256、終驗報告 sha256 與登記時間、終驗後交付檔不得再改、交付卡片的假說回報 `hypothesis-check.txt` 在且不過期且同源），席位按「關」逐類各要兩席，並把每席實際跑的模型名照 log 印出來（取 `rungs` 中 `exit` 小於 3 的最後一級）；它不讀席位報告的文字，兩席是不是同一個模型由讀的人自己比對。
- 派發閘門（change `council-structured-dispatch-interface`）：council.py 一律用 `--scan-root <絕對目錄>`（可重複，review／drift_hunt 必給）傳讀取範圍；council 驗證後自動把範圍前置進席位 prompt，prompt 內的 `SCAN_ROOTS` 文字只是說明、**不再被解析**（沒給就 `[SCAN-ROOTS-MISSING]` 不派臂並寫 blocked log）。`--scan-root` 不是存在的目錄／被 `_check_scan_root` 擋（結構問題）→ `[SCAN-ROOT-REFUSED]` exit 3（參數錯，不算輪）；prompt 殘留 `{{…}}` → `[PLACEHOLDER-LEFT]` exit 8；超長 → exit 3。**所有被擋下的派發都寫一筆 `status=blocked`（含 `blocked_reason`、`prompt_hash`）**，`wait_council.py` 視為終態並 exit 1。`muse` 不需要 `--scan-root`。log 另有 `prompt_hash`（sha256 前 16 碼，不存原文）、`change`／`round`（`--change`／`--round`）、`scan_roots`＋`scope_enforced:false`、`isolation`（`write_restriction_requested` 只證明 argv 要求了唯讀，不證明宿主真擋住；`read_confined` 恆 false）、`ignored_env`。成本基線用 `python scripts/council_stats.py <cwd>…`（唯一的「呼叫」口徑，缺 token 不補 0、不估價）。

同屬 `.rsx/run/` 但**不是 council 寫的**兩個目錄：`run/tmp/` 放考題與各席暫存 prompt（席位對它這條是 deny，讀到就破壞獨立性）、`run/review/` 放 `/sle:ship` 的 diff 與 `/sle:drift-hunt` 的機械清單暫存檔（席位照 prompt 要讀它，所以**不能**放 `run/tmp`，見 `skills/ship/SKILL.md`）。

若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換）：plugin 根＝SKILL.md 所在目錄的上上層（本機即 `C:/sle`），先組出絕對路徑再執行。
