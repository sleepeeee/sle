# 審查臂操作手冊（派發版）：council.py 怎麼叫、結果怎麼收

研究三關的派收依[研究派席](../../research-run/references/research-seats.md)。Trust 新研究沿用本檔的政策、資源、快照及硬停限制，跳過一般派發範本、網頁外掛欄位驗證及評分規則。

Trust 遇到輸入失誤或已有原文，先依[回程判讀](policy.md#trust-回程判讀)。以本版 Trust 鎖新開的工程 Web 獨立對話直接讀取原文。收件不代表審查通過，仍核對派件、附件、獨立性及判定。續談、原約與舊派件沿用送出時契約，只有要求固定格式時才讀格式補件操作。

- 本檔：派發卡、選難度與額度牆處置、exit code、網頁席位的派發與結果處置、降級補位階梯、派發閘門。
- [council-triage.md](council-triage.md)：**exit 非 0、掛住、看不到進度才讀**——監看 live log、十條失敗分診表、環境覆寫與環境變數表、claude 臂席位規格／錢包／成本、健康探針、唯讀席位實作細節、log 與 trace 位置。
- [council-web-ops.md](council-web-ops.md)：用到那一項才讀——網頁席位的驗證與保存、暫時性錯誤、交叉辯論、`RESULT_LOST`、冷卻、接續同一對話、橋接限制。

改行為或新增失敗模式時只改對應那一檔。council.py 的內部實作看程式檔頭 docstring，不在此重抄。

## 目錄

- 派發卡（每輪必讀）
- 臂路由與 exit code（含「選難度」「撞額度牆時的處置」）
- 網頁席位（ChatGPT／Gemini Web，依政策派；**預設派發、非必要席，是否派與形態由 `sle_policy.py dispatch-plan` 決定**）
- 外部臂失敗的降級階梯
- file-path mode 的掃描邊界
- 派發閘門
- muse 的例外參數
- 已移到 council-triage.md 的節：第一節（監看與失敗分診）、環境變數與 CLI 覆寫、log 與 trace 位置、健康探針

## 派發卡

所有宿主原生審查席（含單席與補位）派發前及收件時核對[評估席資格](delegation.md#評估席資格)。

一輪審查／掃描／發想的派發順序（review、drift-hunt、muse 都照這張，技能不再各抄一份）：

1. **鎖與計畫。** 本輪由 plan／ship 呼叫就沿用它們的 run-id；獨立呼叫依[建鎖範例](policy.md#常用命令輸出皆-json無效政策退出碼-2不默默忽略)指定目前宿主，續輪帶原任務 ID，同輪重試沿用原鎖。再跑 `sle_policy.py dispatch-plan --stage <plan|ship|review|drift_hunt|muse> --host <claude|codex|gemini|agy> --cwd <cwd> --run-id <同一個>`（`--host` 填目前主駕駛，輸出已排除同源 CLI 臂以免自審），照輸出的 `cli`／`web`／`order`／`max_rounds`／`fallback`／`actions` 做（`actions[]` 含 `HOST_TOOL_PROBE` 時照下「網頁席位」節「`INVALID`／逾時後」段的恢復鏈）；輪數與輪次上限一律以政策值為準，技能不自己記數字（[policy.md](policy.md)「審查輪數的唯一語意」）。**沒有 change 的獨立審查也要有輪數上限**：審計畫或設計的 `dispatch-plan` 帶 `--stage plan`，審已做完的實作帶 `--stage ship`，不要用 `--stage review`（它沒有上限）；用完的出口同 policy.md，風險分流照 plan「收斂時的風險分流」。輸出 `PAUSE` 或 `pause-no-eligible-resource` 先核對原因與範圍，保留現場，不得硬派。研究按[研究持續原則](../../research-run/SKILL.md#研究持續原則)處理，不因缺席停止整個 Goal。`pause-no-eligible-resource` 而某個非自審臂只是 unknown（列在 `resource_unknown`）或同 run 還有重試次數時，先用 `council.py --arm <該臂>` 顯式派一次（派發即探測／原樣重試），再用同一 run-id 重跑 `dispatch-plan`；`fallback-only`（每個非自審 CLI 臂都明確失效且沒有重試次數、沒有直派席位）照下方降級階梯補位。 **`dispatch_status=subagent-only`**（無啟用的對等 CLI 且沒有可直派的網頁席，`order`／`cli`／`web` 為空是正常）：由主代理派**一個**宿主原生同源獨立子代理做這個階段的 review／drift-hunt（新對話、唯讀、不看主代理結論），帳本與報告照實標「同源、非異質」；`subagent-only` 不需要先探測子代理能力（各宿主的基本能力）；派不出去才 `PAUSE`，不得改由主代理自審。`muse` 在 subagent-only 下不補單席（發想不放行、不阻塞）：照實寫「未派：無異質席」。**研究不套單席保底**，每關各動作含 muse 依研究席數。
2. **難度。** 先判斷題目難度，派 CLI 臂帶 `--difficulty easy|normal|hard`（準則見下「選難度」）；額度門檻與 saver 由 `council.py` 自己套，不必先跑 `--quota`、不必記門檻。gemini 撞額度牆的處置與同源揭露只看下「撞額度牆時的處置」，不重抄、不為此改派子代理。
3. **CLI 臂。** `council.py --arm <臂> --prompt-file <絕對路徑> --cwd <絕對路徑> --command review|drift_hunt|muse --policy-stage <plan|ship|review|drift_hunt|muse，與 dispatch-plan 同一個> --policy-host <目前宿主> --policy-run-id <本輪 run-id> --change <名> --round <N>`；`review`／`drift_hunt` 另必給 `--scan-root <絕對目錄>`（可重複；`muse` 不需要）。所有路徑一律絕對（Bash 工作目錄跨呼叫延續，相對路徑會漂）。多臂並行各發一個單臂呼叫（`council.py` 沒有 `--arm both`；`auto`／`both` 是技能層的雙臂意思）；當前景指令、工具參數 `run_in_background:true`，完成由 harness 通知，不 `nohup … &`、背景指令不接 `| tail`、不外層包 `timeout`。
4. **網頁席位。** `dispatch-plan` 的 `web` 有席位才派，流程與結果處置見下「網頁席位」；已建鎖的輪次照樣帶同一個 `--policy-run-id`；它與 CLI 臂並行，各自收回。
5. **等待。** `python ${CLAUDE_PLUGIN_ROOT}/scripts/wait_council.py --cwd <cwd> --since <派發前時間或 15m> --command <review|drift_hunt|muse> --arms <本次實際派出的 CLI 臂，空白分隔，例如 codex gemini>`（只認本對話、本 command 的紀錄，只等 CLI 臂；`--arms` 不帶會等預設的 codex＋gemini，沒派的臂會被等到逾時；沒派任何 CLI 臂就不要啟動它；網頁席位用 `web_seat.py <seat> collect`，收尾前 `status` 確認沒有已派未收的）。不手寫 sleep 迴圈、不 fire-and-forget。
6. **合併紀錄。** `python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --merge-log --cwd <cwd>`，不手動組 JSON。所有 log、trace、暫存 prompt 放目標專案 `.rsx/run/`。
7. **出事了。** exit 非 0、掛住、沒進度 → [council-triage.md](council-triage.md) 的失敗分診表；要補位 → 下「外部臂失敗的降級階梯」；`exit=8`、`phase=PAUSE` 或 `orphan_reap_failed` 一律 `PAUSE`、不補位，也不計輪（[policy.md](policy.md)「審查輪數的唯一語意」）。
8. **`${CLAUDE_PLUGIN_ROOT}` 沒被替換時**（字面出現）：plugin 根＝該 SKILL.md 所在目錄的上上層；MUST NOT 把含未替換變數的命令原樣丟進 shell，先組出絕對路徑再執行。宿主只替換 SKILL.md、**不替換 `prompts/*.md` 範本**：範本裡的 `${CLAUDE_PLUGIN_ROOT}` 由主代理在派發前換成 plugin 根的絕對路徑，留字面進派發單等於給席位一條讀不到正本的斷頭路。
9. **muse 與 review 的差別只有**：`--command muse`、不需 `--scan-root`、不接續對話，純發想重用相符遠端版本，缺版本依下方「準備審查快照」處理；其餘照上。

## 臂路由與 exit code

`council-arm-routing` spec 是路由的唯一 SSOT，review／drift-hunt／muse 都以「依 council-arm-routing」引用它。council.py 本身只管「能不能跑這個臂」，不偵測主駕駛；防自審的路由判斷住在技能層。

**主駕駛偵測**：看 `CLAUDECODE` env 三態——有 ＝ Claude Code 開車（召 codex＋gemini）；無且確認是 Codex ＝ Codex 開車（召 claude＋gemini）；AGY 開車由技能層帶 `--policy-host agy`（召 claude＋codex）；都無法確認則 fail loud，要求顯式 `--arm`。**只認 `CLAUDECODE` 這個確切變數，不用 `CLAUDE_CODE_*` 前綴判斷**，Codex 環境也帶那些變數，會誤判成同源而自審。

**席位規格與錢包不在這裡抄**：codex 自動降級階梯與模型來源、claude 臂的席位釘死規格（`CLAUDE_ARM_MODEL`／`CLAUDE_ARM_EFFORT`）、claude 臂錢包與成本，見 [council-triage.md](council-triage.md)「claude 臂」。獨立性提醒：claude 臂會載入完整 sle plugin，獨立性不如不載 sle 的 codex／gemini，靠 `prompts/adversarial_review.md` 的中立聲明補強。

**選難度（帶 `--difficulty easy|normal|hard`）**：只報題目難度；額度政策由 `council.py` 套用（codex 或 Gemini 剩餘低於 saver 門檻且非 easy → saver；Gemini 席只看 Gemini Models 池，agy 的 Claude and GPT models 池見底不觸發 saver，印 `[TIER-AUTO]`；claude 額度腳本查不到＝照難度，要省時自己改帶 `--tier saver`）。門檻只在 `sle_policy.py` 解析的 `council.models`（預設檔 `sle_policy_defaults.json`，可由全域／專案層覆寫） 的 `quota`，skills 與本檔其他段落不抄數字。下面的 `--tier` 是明指模式（不自動調整）。

**難度分級 `--tier easy|normal|hard|saver`（主代理自己判斷；依難度選的值兩臂同值，`saver` 依各臂剩餘額度分別帶）**：不帶會在 stderr 印 `[TIER-DEFAULTED]` 提醒、再用 `normal`。各 tier 實際派哪個模型**只寫在 `sle_policy.py` 解析的 `council.models`（預設檔 `sle_policy_defaults.json`，可由全域／專案層覆寫）**；要看就跑 `council.py --quota`，輸出的 `tiers` 欄由 `TIERS` 直接算出（本文件刻意不抄模型名：2026-11-26 一次換模型要同步約 20 處）。原則：hard 用最強模型與較高思考，easy／saver 用便宜模型（codex 開滿思考），claude 四級同模型、只調思考程度。

gemini 依題目難度明指模型；所有 `gemini-*` 共用 Gemini Models 一池，同池換模型沒有意義，換池與後備見「撞額度牆時的處置」。
- `hard`：設計取捨、跨多檔或跨模組、安全／資料遺失／不可逆操作、同一 change 前一輪被打回。
- `easy`：單檔小改、文件或文案、機械式重構、純確認事實，省額度。
- 其餘或拿不準：`normal`。判斷的是**題目**難度，不是你有多累；不為省錢把設計題降成 `easy`。
- 優先序（單一函式 `resolve_model()`，`[PLAN]` 行顯示來源 `--model`／`tier`／`fallback` 與 fallback 原因）：`--model`／`--effort`（主代理明指）＞ tier 表。已退役的環境變數見 [council-triage.md](council-triage.md)「環境變數與 CLI 覆寫」表。

**額度探測（選用）**：`python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --quota` 唯讀、不花推論額度，印各臂（agy 為各額度群組）剩餘額度、`suggest` 與生效的 `tiers`；`council.py` 派臂時會自己依額度套 saver，所以不是派臂前的必要步驟。`suggest` 各值的解讀（`by-difficulty`／`saver`／`exhausted`／`unknown`）與探測來源，見 [council-triage.md](council-triage.md)「額度探測」。

**agy 的額度分兩個互相獨立的群組**：Gemini Models（所有 `gemini-*`）／Claude and GPT models（agy 內的 `claude-*`、`gpt-oss-*`）。一組用完不影響別組；需要明指時用 `--model <代號>`（代號用 `agy models` 查）。換群組、`gpt-*` 禁令與同源揭露只看下「撞額度牆時的處置」。

**派臂時 `council.py` 會在 stderr 主動印出（不必記得先跑 `--quota`）**：`[TIER-DEFAULTED]`（你沒帶 `--tier`，附判斷準則）、`[PLAN: <arm> tier=…]`（這次實際會用的模型階梯）、`[QUOTA: …]`（該臂剩餘額度）、`[QUOTA-LOW]`（codex 低於 saver 門檻且 tier 不是 saver／easy 時建議 saver；gemini 同理，另在更低的提醒門檻印池名與百分比）、`[MODEL-STALE]`（同系列有更新版模型，請更新 `TIERS`）、`[MODEL-OLDGEN]`（同廠牌有更新一代；用在 saver 是刻意的）、`[MODEL-UNAVAILABLE]`（僅 Gemini 臂：tier 表或後備引用的模型已不在 `agy models` 清單，請更新 `TIERS`；codex 清單只含互動選單可見的模型，不判）。`--quota` 的 `models` 欄一次列出所有寫死模型的世代檢查（對照 `agy models` 與 `~/.codex/models_cache.json`）。**看到這些行就照做：`[TIER-DEFAULTED]` 要補判斷難度重派，`[MODEL-STALE]`、`[MODEL-UNAVAILABLE]` 要回報給使用者。**

**gemini 臂自動換額度群組**：`council.py --arm gemini` 派出前自動 `/quota`，跳過剩餘 ≤1% 的群組，撞額度牆（訊息含 `quota`／`429`／`rate limit`／`usage_limit`／`credits balance`／`RESOURCE_EXHAUSTED`）時自動換下一個**不同額度群組**的模型（首選 → `GEMINI_FALLBACK`），stderr 印 `[QUOTA-SWITCH: gemini]`；`SLE_GEMINI_AUTO_SWITCH=0` 可關。codex／claude 臂沒有自動換（codex 兩級共用同一個額度），照下段處置。

**撞額度牆時的處置**（換群組、`gpt-*` 禁令與同源揭露的唯一正本）：臂回 429／`quota reached`／`credits balance too low`／`usage_limit`／`RESOURCE_EXHAUSTED` 等失敗診斷時，不原樣重跑同一支指令。Gemini 預設已自動跳過耗盡的池並在撞牆時換池；檢查逐級摘要，若允許的候選已試完，不要再手動重派已撞牆的池，依席位規則補位。若 `SLE_GEMINI_AUTO_SWITCH=0` 或另有未嘗試的允許池，先查 `--quota`，確認其他池仍可用或額度未知，再以 `--model` 明指該池。**gemini 席位其他群組用完時可以用 agy 的 `claude-*`，不可以用 `gpt-*`**（`--arm gemini --model gpt-*` 或環境變數 pin gpt，`council.py` 直接拒絕、exit 3 不派臂）。用了 `claude-*` 就是同源席位：回報標明「gemini 席由 agy 的 claude 模型執行」（以 log 的 `model_family` 為準），Claude 開車時它不算獨立視角、不得當異質放行依據；Codex 開車時另一席本來就是 claude 臂，退到 claude 後備就成**雙席皆 Claude 家族**，須標明「雙席同源」、不得宣稱異質雙臂，並做共享盲點自問、在交接揭露。Codex／Claude 沒有同臂自動換池；Codex 階梯共用帳號額度，撞牆不靠換模型解決，依席位規則補位。


| exit code | 意義 |
|---|---|
| 0 | ok |
| 3 | CLI／runtime 不可用（含 prompt 超過上限、輸出整體命中已知錯誤哨兵、transport fail、codex 收到 `turn.failed`） |
| 4 | 已停用（2026-09-29 移除總時長上限後不再產生，碼位保留不重用） |
| 5 | weak（空答、部分回覆或未達字數。Trust 預設不設字數門檻，先讀原文） |
| 6 | rate-limit（retry 一次後仍命中） |
| 7 | silent-arm：早夭（60 秒 0 event），或啟動後閒置超過 `SLE_IDLE_TIMEOUT_S`；閒置三臂都適用、早夭不套 claude 臂，是唯一的時間型截斷 |
| 8 | PAUSE（`EXIT_PAUSE`）：`phase == "PAUSE"` 是送件前授權失效或 dispatcher 自身例外，換模型也沒用；`orphan_reap_failed`（owned process tree 無法證明已收回）也是 PAUSE。這幾類同次 invocation 禁止換級或 fallback。`phase != "PAUSE"` 是未分類異常，codex 臂會換下一級 |

另有輪數上限 `[ROUND-CAP]`（exit 2，不記 council 帳、不補位；輪數帳壞是 `EXIT_PAUSE`），規則只在 [policy.md](policy.md)「審查輪數的唯一語意」。**CLI 派發前的政策閘門（`council.py`）三類拒絕，退出碼與帳本記錄各自不同**：①用法／政策錯誤（階段與命令不符、缺 `--policy-host`、政策關閉該席）→ exit 2，不記帳、不補位；②資源不可用（`dispatch-plan 未選擇`：額度耗盡或探測明確不可用）→ exit 3（臂故障碼，照下面補位流程），並記 `unavailable` 讓同 run 規劃補位；③硬煞車（`Council 派發暫停`：同 run 已存在的 pause／blocked／orphan_reap_failed、log 無法確認、required Web 席不可用）→ `EXIT_PAUSE`，並記 `gate_paused`（只留痕；硬煞車本身來自已存在的列，不新寫，所以資源恢復後不會被自己的紀錄永久卡住）。三類留痕都帶 `--change`／`--round`（v1 補位配對靠它），且 ②③ 的政策閘門留痕不算「嘗試過」，不佔重試次數。同 run 同臂最多嘗試 2 次（首次＋原樣重試一次），額度牆（rate_limit）不重試，之後走補位。硬煞車按 command 各自記憶，只有「同 command 後續 status=ok」才解除，別的 command 的成功、同 command 的失敗或 dispatch_start 都蓋不掉；log 只容忍檔尾沒換行、還沒寫完的最後一行，已換行的壞行一律 fail-closed。探測不到（`unknown`，例如 Claude 沒有非推論額度探測）不等於耗盡：顯式派發放行，派發本身就是探測；同 run 該臂自己的舊失敗也不擋它的有限重試。Web 派發同樣：任何帶 `--policy-run-id` 的派發（含一般 optional 席）都查硬煞車，取得鎖之後、送出之前再查一次。

提示詞盡量短，清單用路徑。參見[各模式與傳輸限制](council-triage.md)。
## 網頁席位（ChatGPT／Gemini Web，依政策派）

Web dispatch 由 `web_seat.py` 完成政策檢查後，在同一個程序內呼叫 provider adapter；adapter 只接受此共同入口建立的授權 context，直接執行 adapter CLI 即使自填政策環境變數也會在任何外部操作前拒絕。授權重驗核對政策 SHA、階段、命令與必要資源觀測。

網頁席位**是否派、派哪種形態由政策決定**（`council.seats.<seat>.enabled`、`council.dispatch.<seat>.<stage>`；review／drift-hunt／muse 都適用）。它們**不是 council.py 的子行程**：主代理經共同入口 `scripts/web_seat.py` 派發、收回，底層各用 `scripts/<seat>_seat.py`。目前登記 ChatGPT（`chatgpt_seat.py`，協議 `sle-council-web/v1`，經 `web-consult`（原 `chatgpt-web-consult`）橋接操作已登入的 chatgpt.com）及 Gemini Web（`gemini_web_seat.py`，經 Ego Lite 操作 Gemini Web UI）；兩席各自保存並驗證派發、回程和報告。預設 Gemini Web 優先，只有主席明確不可用且 ChatGPT 橋接 ready 才列入 ChatGPT；CLI 額度與失敗不牽動 Web（另列 `cli_degraded`）；unknown 不當成 available 或 exhausted。`web_seat.py dispatch` 再按同一階段、政策鎖、宿主及即時資源觀測重驗，並把觀測與觸發原因寫入派發狀態和 Council log；若同 run 有 `PAUSE`／`blocked` 或無已知可用席位就停下，不得以 fallback 繞過。這只核實 bridge probe，不代表已登入成功或模型異質資格；真實派發仍可能回報登入／真人驗證需求。席位名單唯一正本是 `council_shared.py` 的 `CLI_ARMS`／`WEB_SEATS`，順序是多席同派的順序；`--arm`、`--merge-log`、`wait_council.py`、`check_goal_ledger.py`、`council_stats.py` 都讀此表。欄位契約只在 [council-web-v1.md](council-web-v1.md)。

**一般審查的席位地位**：與 codex／gemini／claude 席同等效力，Critical 未解一樣擋放行；`COMPLETE` 只代表它做完，放行仍看 `score` 照 review 的三值規則歸類。不同對話即構成獨立席，**不保證模型家族異質**；模型名取回程 `reviewer.model`，log 標 `model_source=self-reported`，回報照實寫，不宣稱異質。網頁席位純唯讀，只讀得到 GitHub 上已推送的固定 SHA，看不到本機未推送的檔案、本機指令輸出與完整本機清單，這些要由主代理以補證遞過去。

**首次同意（程式強制）**：`consent.web_transfer` 不是 `allow`（沒問過是 `unasked`，拒絕是 `deny`）時，`dispatch-plan` 不排網頁席，`web_seat.py dispatch` 與補件（supplement）也都拒送（`policy_denied`）。要用網頁席：先問使用者「可以把審查內容送到網頁 GPT／Gemini 嗎」，同意才設 `consent.web_transfer=allow`。全域層的 `deny` 不能被專案層改成 `allow`。`consent.cli_fallback` 不是 `allow` 時，不得降級改派同源子代理（單臂失效、網頁席降級、全數耗盡都一樣）；`consent.paid_resources` 目前是技能層級的約定（程式未強制），付費動作前仍要照它問。

**何時派**。Guarded 與 Trust 共用同一套授權、派發、降級及快照流程。核對原任務鎖和當前權限，照 `sle_policy.py dispatch-plan --stage <階段> --host <宿主>` 的 `web` 主動派，`off` 不派。使用者指定單臂時遵守該限制。非必要席仍按計畫送件，未派要記原因，必要席未齊不得放行。維持原席數、獨立性、輪次和正式放行條件。

**準備審查快照**。主持者先核對被審專案、遠端、分享範圍及版本。已有符合本輪材料的遠端 SHA 就重用。尚未提交或推送時，主動依下列步驟補齊，不直接略過網頁席。

1. 先查 `sle_policy.py git-check --cwd <被審專案> --action push --purpose snapshot`，需要提交再查同入口的 `--action commit`。只在授權內執行。`allow:true` 自主處理，`ask_user:true` 依政策取得該次許可，其餘拒絕不得繞過。缺少授權或無法安全隔離就記錄阻礙，保留其他合規工作。
2. 核對待送差異和未推送歷史，排除秘密、未授權資料與他人工作。有混雜時從已核對的遠端基底以獨立工作樹只帶自有變更。按專案入口明列路徑提交，只普通快轉推送獲准的審查分支。不得強推或借快照發布。
3. 讀回指定遠端 ref，核對完整 SHA、審查材料及契約版本。遠端前進先處理分歧。派發前再核對有效授權與未決操作。若送達不明，先按原編號對帳，不得換編號或換版本重送同一席。選配網頁的對帳及備援與 CLI 派遣及[研究補位](../../research-run/references/seat-recovery.md#選配網頁失敗)並行，無須等網頁逾時。

**網頁模型與思考程度**。個人檔 `~/.sle/web-models.json` 可按席指定，例如 `{"gemini_web":{"model":"4 Neon","effort":"high"},"chatgpt":{"model":"GPT-6.2 Sol","effort":"medium"}}`。模型填網頁完整名稱，強度支援 `low`、`medium`、`high`。省略席位就沿用網站選項。指定後每次傳送前核對繁中介面；選不到或核對不了就不送，席位回原因，由呼叫端依下一段處置，不是整輪停下。選取會沿用到網站：Gemini 網頁的模式選擇在之後的新對話仍有效，席位不還原（還原可能蓋掉使用者期間自己的改動），使用者日常開網頁會看到被改過的模式。ChatGPT 需要支援 `--web-model` 和 `--web-effort` 的 web-consult。網頁顯示只證明選單設定，不能證明後端實際推論模型。

**Gemini 網頁席出問題（原則正本）**。目標是讓這一輪拿到可用的獨立審查，不是讓席位照劇本失敗。Gemini 網頁席出任何問題，呼叫的 agent 看原件判斷，自己選修法：重試、修正輸入或附件、派發時給候選模式清單、在重派額度內換同帳號其他可用模式重派，或走既有備援。`dispatch` 可重複帶 `--web-model "<網頁完整模式名>"`（候選清單，依序嘗試）與選填 `--web-effort low|medium|high`，只有 `gemini_web` 支援，ChatGPT 席不收；清單取代偏好檔，要保留偏好模式就把它列第一個，沒帶就只用偏好檔，偏好檔也沒有就不選模式；`--web-effort` 要有模式來源，該模式沒有這個強度就換下一個候選。席位送出前依序試：選單找不到、有鎖頭、或點下去才跳出含「升級」的付費解鎖對話框，都算該候選不可用，席位關掉對話框（絕不按「升級」）換下一個；全部不可用才拒送、記 `web_model_unavailable`，照既有規則排除 Gemini、啟用備援或 PAUSE。點選後核對不到、或對話框關不掉，回 `web_model_unverified`，不試下一個。因為一記 UNAVAILABLE 整個 Gemini 席就被排除，事後才想換模式不支援，所以派發範例一律帶備援候選。偏好檔不會被改；`supplement` 只沿用派發時核對成功的那個模式與強度，不收這兩個參數。非法值回 `invalid_web_model_arg`（確定未送，不是模式不可用）。

**預期外就開瀏覽器看（兜底原則）**。上面與下表列的是常見情況，不是全部。收件回 `INSPECT` 時先看結果：帶 `reply_file` 表示原文已存檔、只是本機結清失敗，讀該檔判斷並修本機問題後再 `collect`，不必開網頁；沒有 `reply_file`、等待明顯超過預期、或遇到任何沒列到的狀況，主代理用瀏覽器工具（如 ego）打開該對話看實況再決定：還在寫就稍後再 `collect`；已寫完就讀頁面內容判斷；額度或錯誤頁照上一段自行找路。不要只是重複 `collect` 等下去；等待迴圈以「outcome 不是 `PENDING` 或 exit 非 0」為停止條件。Gemini 工程審查的收件只看對話網址與第一則回覆是否寫完，不比對題目或回覆內容；對話有多輪或送達曾未確認時結果帶 `notes` 與 `check_before_use`，採用前照它開原對話核對。研究派發的收件判斷照舊。只在瀏覽器讀到、收件程式沒存檔的原文：工程審查只能當參考並標「瀏覽器親讀＋對話網址」；研究不得因此計席，照[研究補位](../../research-run/references/seat-recovery.md)處理。

**看回覆怎麼判**。只有整則原文都沒有任何針對題目、證據、可審範圍或放行的實質判斷（例如只有「我只是文字型 AI，這件事無法幫忙」），才視同未審、不計席。幾種邊界：純拒答是未審；開頭說「我無法完整審查」、後面指出具體反例，是有回覆，保留並處置反例；回覆說「未附某檔、無法審查」，是有缺口的回覆，用既有 `supplement` 補附件，不是拒答；只有一句「證據不足，不能放行」是實質否決，照有回覆處置，不得以拒答為由重派洗掉。判定未審後，可在 `invalid_redispatch` 與同輪上限內換 Gemini 模式或實質修正輸入重派：同席同 command 同輪最多派 2 次（`check_round_budget`；送出前失敗會作廢、不佔額度），已送出的拒答佔 1 次，所以重派不得原樣重試。報告逐字附上那句拒答、原派發編號與原模式，處置紀錄寫判定理由與重派編號，原回覆留在 log。不得因為收到反對意見、保守結論或語氣嚴苛而換模式或降級重派。

**這條原則的範圍**。拒答視同未審、換模式重派只用於工程審查（plan／ship／review／drift_hunt／muse）；工程 Trust 審查沒有程式計席，由主代理照原則只計有效的一筆。研究任務的席位與帳本照 [research-seats.md](../../research-run/references/research-seats.md)、[seat-recovery.md](../../research-run/references/seat-recovery.md)，不套拒答重派。已收件的拒答不是 UNAVAILABLE，不會啟動 ChatGPT 備援；可走的路是在同輪上限內換 Gemini 模式重派，或照下方「降級」補位；Guarded 的拒答照既有 `NEED_FORMAT`／`INVALID` 路徑，進到 `INVALID` 重派時同樣可帶 `--web-model`。原則不越過既有狀態：PAUSE 與硬煞車、`policy_denied`、`HUMAN_INPUT`（使用者插話優先）、`send_unconfirmed`（送達未知先對帳，不重派）、`consent` 未同意，都照原規則。實際用到的模式與降級照實寫進報告與帳本：席位記 `web_model_preferred`、`web_model_request`、選單核對到的 `model`／`effort` 與 `model_deviation`（`override`＝呼叫端帶了參數且與偏好不同，`fallback_candidate`＝用到的不是清單第一個），報告寫「網頁選單核對到的模式」，降級模式的審查品質較低也要揭露。底線不變：不付費或升級、不解真人驗證、登入與帳號驗證交使用者、不重複計席、不改寫失敗回覆。

**可用性**。`web_seat.py list` 的 `ready` 只代表橋接可回應，登入與模型可用性仍待派發確認。依[政策](policy.md#機械強制到哪裡誠實揭露)的 `dispatch-plan.order` 派遣。主席確認不可用後以同一 run 重取備援計畫。`unknown` 先查證，CLI 額度耗盡不觸發網頁備援。

**前置**：被審 repo 的 head（與 base）已依專案 Git 策略 commit 並 push，`--sle-sha` 是已推送的 SLE 契約 commit（與 `--head-sha` 可以不同；審 SLE 自己時要分開，免得待審版本替自己放行）。`dispatch` 會對指向 `--target-repo` 的 remote 做 fetch 後驗證，沒推或 remote 不是該倉庫都直接拒絕。`--cwd` 的鐵則不變（dogfood 指 `C:/sle_speace`；指到 plugin 本體或長得像 plugin 原始碼的目錄都會被拒）。

```
python ${CLAUDE_PLUGIN_ROOT}/scripts/web_seat.py <seat> dispatch --policy-stage <plan|ship|review|drift_hunt|muse> --policy-host <claude|codex|gemini|agy> [--policy-run-id <id>（已建鎖的輪次必帶）] --cwd <cwd> --repo-dir <被審 repo 本機目錄> \
  --command review|drift_hunt|review+drift_hunt|muse [--continue-from <前一個 dispatch_id> [--ack-human]] --target-repo <owner/name> --head-sha <40碼> [--base-sha <40碼>] --sle-sha <40碼> \
  --mission "<原始使命>" --task "<本次任務>" --stage "<階段>" --change <名> --round <N> --focus "<關注方向，不設限>" \
  [--authorized-repo owner/name@sha] [--context-file <補充說明檔>] [--inventory-file <.rsx 機械清單>] [--attach <原始證據檔…>] \
  [--web-model "<偏好模式>" --web-model "4 Hydrogen"] [--web-effort low|medium|high]   # 只有 gemini_web 支援（chatgpt 會拒絕，不要帶）；gemini_web 一律帶備援候選，偏好模式列第一個
python ${CLAUDE_PLUGIN_ROOT}/scripts/web_seat.py <seat> collect --cwd <cwd> --dispatch-id <id>   # PENDING 稍後再收；INSPECT 先開瀏覽器看（見上方兜底原則）
python ${CLAUDE_PLUGIN_ROOT}/scripts/web_seat.py <seat> status --cwd <cwd>                         # 還有哪些派發沒收完
```

CLI 派發一律帶 `--policy-host`。當有效政策將任一 Web 席設為 `fallback` 或 `required` 時，Web 派發須帶 `--policy-host` 與 `--policy-run-id`；共同入口會以該鎖定 run 的即時資源觀測授權 CLI 與 Web 派發。已建立政策鎖的輪次（派發卡第 1 點）所有 Web 派發（含一般 `optional` 席）一律帶同一個 `--policy-run-id`，否則送出前最後一次硬煞車檢查讀不到本輪事件；只有沒建鎖的獨立呼叫、且席位是 `off`／一般 `optional` 時可省略；`required` 的 run-id 義務只適用 plan／ship／review／drift_hunt，muse 不適用（muse 恆為新對話，不計入本輪放行）。

每次獨立審查預設是新對話、新 `dispatch_id`（不可重用；同一變更的後續輪可用 `--continue-from` 接續同一個對話，見下方「接續同一個對話」）；派發可與其他席位並行，各自 `collect`。`wait_council.py` **只等 CLI 臂**（網頁席位的終態列在 `collect` 時才寫，等它只會等到逾時）。每次 `collect` 的等待：Gemini 最多 120 秒，ChatGPT 依其 `--wait-min`（預設 8 分鐘）；每次派發或補證各有 90 分鐘收集期限（`--timeout-min` 可調）：逾期仍 pending 記 `unavailable`（冷卻中例外：冷卻優先、期限不延長，冷卻中一律 `PENDING`＋`retry_at`，冷卻結束後那一次讀取才依逾期規則處理），逾期才讀到的完整回程照收並標 `late`（log 與回報都有）。drift-hunt 要用 `--inventory-file` 附上本輪的 `.rsx` 機械清單（與其他臂同一份；網頁席位讀不到本機，所以整個原檔以**附件**上傳，訊息內只留筆數與 sha256；`--inventory-inline` 的目錄筆數不能代替完整清單。含 Gemini Web 內嵌上限在內，超限時不截短冒充完成。確知未送才依政策補足可讀全件的來源，指定必要席不可替換）；其他大型原始證據用 `--attach`。

**Trust 原件路徑**。新研究直接讀 `collect` 回傳路徑的原話，依[回程判讀](policy.md#trust-回程判讀)核實。工程對照原問題及封存附件記原件與處置，再看下表。舊派發或收件有疑義才查[舊案與異常](council-web-ops.md#舊案與異常)。

| outcome | 意思 | 主代理動作 |
|---|---|---|
| `SENT` | 已送出（`send_unconfirmed` 表示送達未確認：橋接帶 `conv_url` 的錯誤，或逾時、無輸出這類送出狀態未知的錯誤；補證中途被殺時重跑 `supplement` 預設視同已送出未確認，不會自動重送） | 接著 `collect`；送達未確認時直接 `collect` 對帳，**不要重派** |
| `OK_PARTIAL` | Trust 已核實收件 | 按原紀錄續作，原解析失敗不觸發重送，不代替計席或放行；Gemini 整則沒有實質判斷的拒答見上方「Gemini 網頁席出問題」 |
| `PENDING` | 尚未確認收件 | 有原件先核對，否則稍後再 `collect`，不重派 |
| `INSPECT`（exit 3，僅 Gemini 原生收件） | 達門檻後的下一次 `collect` 仍未收下（門檻＝距派發或上次提醒超過 20 分鐘，期限較短時取期限一半、最少 5 分鐘；期限更短時可能先逾時終結而沒有提醒）；非終態，原 `reason` 保留；期限內遇登入或真人驗證回 `HUMAN_INPUT`、不轉 INSPECT（逾期仍無回覆則照常逾時終結） | 照 `action` 做：帶 `reply_file` 就讀該檔並修本機結清問題；否則用瀏覽器打開 `conv_url`（沒有就到 `taskspace_id`／`page` 找原頁）看實況再決定，見上方兜底原則；送達不明時不得重送原席 |
| `COMPLETE`（exit 0） | 驗證合格的完成回程 | `score`／`findings`／`strategic_findings`／`report_markdown`／`extra_fields` 當該席結果；`score` 照 review 規則歸三值；`warnings`（如 `late_reply`、`supplement_id_not_echoed`）要在回報揭露 |
| `NEED_EVIDENCE`（exit 0） | 缺證據；附 `evidence_requests` 與 `preliminary_*`（**暫定、不得進 verdict**） | 備**原始證據檔**（不是摘要；大檔用 `--attach`），`supplement --evidence-file`，再 `collect`；同一派發補證最多兩次，第三次還要證據時 `collect` 自動終結成 `INCOMPLETE`（`evidence_rounds_exhausted`）走降級；主代理也可用 `collect --give-up` 主動放棄。一次把它要的證據備齊，補證額度很有限 |
| `NEED_FORMAT`（exit 0） | 回覆身分對得上，但格式不合（白名單內：缺 `results` 包裝、ECHO 與 `status` 以外的欄位缺漏、行號格式等；Gemini Web 只對應少數碼）；附 `format_problems`，非終態、不計席、不進 verdict | Trust 讀原文。Guarded 跑 `supplement --format-repair`（不需證據檔），在同一對話請它照原內容重排格式；再 `collect`。每派發 1 次，不佔補證額度、不算新一輪；修正後仍不合格或改了 status／verdict／score／finding 數就 `INVALID`。研究派發（direct seat）不進格式修正，照舊 `INVALID` |
| `HUMAN_INPUT`（exit 2） | 使用者在網頁插話 | 先把插話納入，再帶 `--ack-human` 重跑 `collect`（或 `supplement`）；使用者的話優先；只有真正由網頁使用者發的才算，我方自己送出但橋接沒記到的訊息，靠「開頭短短外掛提及＋我方標記行＋本次 dispatch_id」認出並濾掉（ChatGPT 網頁會改寫縮排、網址與外掛前綴，所以不比整則內容） |
| `INCOMPLETE`／`INVALID`／`UNAVAILABLE`（exit 3） | 未機械驗過（無法完成、回程不合格或串錯對話、橋接壞／額度／驗證／逾時） | 先核實原文，仍有缺口用 Recovery plan 分類；只有有界、Policy 允許且 admission／帳本可接受的替代路線才補位。**不得**當通過或把殘缺回程的 findings 當 verdict |
| `ACK_PENDING`（exit 3） | 結果已落地但向橋接 ack 失敗 | 再 `collect`：會補 ack 並重播原結論，不重複採計 |
| `RESULT_LOST`（exit 3） | 席位其實做完，但中斷後報告原文重建不了（`SLE_COUNCIL_TRACE=0` 且橋接已不回該則） | 無可用結論，依[收件核對](council-web-ops.md)確認結算及補位資格 |
| `RETRY_LATER`（exit 3） | 冷卻期內的 `dispatch`／`supplement`（什麼都沒送出也沒建立，附 `retry_at`）；或補證送出遇 HTTP 429／5xx（發生在橋接送出之前），什麼都沒送出，轉移已退回（逾時、無輸出這類「送出狀態未知」的錯誤改視同已送出未確認，回 `SENT`＋`send_unconfirmed`，不會要你原樣重跑） | 到 `retry_at` 之後把同一個 `dispatch`（用同一組參數與新的 dispatch_id）或 `supplement` 原樣重跑；派發沒有終結 |
| `BUSY`（exit 3） | 同一派發另一個 `collect`／`supplement` 正在跑（dispatch／collect／supplement 共用一把作業系統管理的跨行程鎖，鎖綁在持有者行程上：持有者怎麼死，作業系統都會立刻釋放，沒有過期接手或 pid 判定；上次被強殺留下的橋接孤兒行程是另一種 BUSY，見 [council-web-ops.md](council-web-ops.md)「橋接限制」） | 等它做完再跑，不要並行；強殺後這把鎖馬上就能重跑（橋接孤兒行程另有守門，見「橋接限制」）。`holder_pid` 是持有者的 pid（診斷用）；持有者卡住不放時，確認那個行程是不是真在做事再 kill，鎖會立刻釋放 |
| `ERROR`（exit 4） | **呼叫端**參數或前置條件錯誤（沒推送、cwd 不對、dispatch_id 重複、席位未登記…），不是席位故障 | 修好重跑；**不降級、不補位** |
| `ENV_ERROR`（exit 3） | 環境故障（fetch 逾時、檔案或 state 損毀） | 當席位不可用走降級；state 損毀要先看是不是殘檔 |
| `DUPLICATE` | 這則回覆已處理過／派發已終結 | 不重複採計；結論取不到（上次輸出前被中斷）時加 `collect --replay` 重播 |
**退出碼只用來分三類**（參數錯誤、參數檔讀不到也走 4，輸出 JSON `ERROR`）：0＝可以往下走；3＝要處理（`INCOMPLETE`／`INVALID`／`UNAVAILABLE`／`ENV_ERROR` 有實質缺口再走降級；`RETRY_LATER`／`BUSY`／`ACK_PENDING` 是重跑，不是降級——以 `outcome` 為準，別只看退出碼）；4＝呼叫端自己的錯；2＝`HUMAN_INPUT`（或沒給參數印用法）。

**收尾前**：跑 `status`（壞掉或空的 state 檔列為 `corrupt`、終態已存但 log／ack 沒補完列為 `unsettled`，都算 open），已派的第三席必須都有結果（`finished:*`）或明確揭露「缺席／補位」；還在 `pending` 或 `need_evidence` 的席位不是缺席，不能當它不存在。

**降級**：第三席失敗**不阻塞整輪**。`web.<seat>.required` 為 `true` 時保留 `PAUSE`／`required-review-seats-unavailable`，不得用 fallback 繞過。研究先依[研究補位](../../research-run/references/seat-recovery.md#選配網頁失敗)補足原訂獨立席。一般工程的可選席位依 `dispatch-plan` 的 `web.<seat>.fallback` 處理，`subagent` 才可走下一節補位並標明來源，`absent` 則回報缺席與原因。橋接找不到、`handoff`（登入／真人驗證／額度用盡）、`selector_missing`（網頁改版）不原樣重派；Gemini 席換同帳號其他模式不算原樣重派（見「Gemini 網頁席出問題」），登入與真人驗證仍交使用者。`INVALID` 不自動計席。只有實質缺口且 Policy 允許時，才可開新 dispatch，次數受 `dispatch-plan` 的 `invalid_redispatch` 限制（預設 1）。不得改寫失敗回覆、盲審身分或帳本來湊席。

接手、壓縮恢復或遇到 `INVALID`／等待異常時，先依[治理與接續](policy.md#治理與接續)核對原件及在途狀態。無機械帳時用下段的 CLI／Web 入口查實際派遣，不建帳補查。Guarded 研究執行唯讀 `sle_recovery.py resume --cwd <目標專案> --ledger-run <ledger run> --policy-run-id <政策鎖 ID> --host <主駕駛>`；多個政策鎖可重複帶 `--policy-run-id`。依 `event_plans`、`actions`、`ledger_gap_plan` 與 `stage_gaps` 接續，不把 `UNKNOWN` 當成無路，也不把只列出的 Policy replan 當成已派出補位。舊版 `--run-id` 僅在 ledger run 與 policy lock ID 相同時相容使用。

等待與 Web 回收分開走：`wait_council.py --cwd <cwd> --dispatch-id <id> --status-only` 只讀 CLI Council dispatch；Web dispatch 一律用 `sle_recovery.py watch --cwd <cwd> --target-type web --target-id <dispatch_id> --deadline <epoch> --timeout <秒> [--run-id <policy-run-id>]` 做有期限的 status-only 觀察。`--deadline` 填本次監看的未來截止時間，與原派遣期限分開。若回 `COLLECT_DUE`，立即按原編號正常 `collect`。若回 `COLLECT_REQUIRED`，依輸出的 owner action 呼叫該席 `collect --replay`；送達、ack 或 log 對帳不得重新派發同一 dispatch。一般 Web `status` 也只讀 owner 狀態，`unsettled` 且沒有待確認的人類插話時才可 replay；`pending`／`need_evidence` 繼續收集或補證，不算缺席。

確需補位才依原鎖重查 `dispatch-plan`。明確 `--no-subagent-available` 停用本次降級，自述可用不能替代收據。若要求 `HOST_TOOL_PROBE`，由 `sle_recovery.py execute` 保留意圖，宿主依指定工具探測並將同 run、action ID、host、capability、tool、status、`observed_at_epoch` 存入 `recovery/<run-id>/receipts/<action-id>.json`。`finish-host-action` 一併核實能力（效期最多五分鐘），再查原計畫。中斷時先核原收據，必要時用 `capability-observe` 接續。明確 `failed` receipt 最多允許第二次探測；狀態不明的 intent 不重播，兩次均失敗標 probe budget exhausted、維持 UNKNOWN。其他未驗證宿主保留 unknown；required named provider 義務優先。`REPLAN_DISPATCH` 只更新允許的候選與下一步，不代表 replacement 已送出。補位仍要核對當前政策、席位義務、盲審與順序，保留硬停、指定席及重試上限；Guarded 研究另核准入、凍結與帳本。不得把 INVALID 當成功、重派已完成 dispatch，或改寫失敗回覆與帳本。

Guarded 歷史帳的席位名與計數見 [ledger-ops](../../research-run/references/ledger-ops.md)，v2 操作見 [direct-seat-v2](../../research-run/references/direct-seat-v2.md)。

**單席重審**：只想重審網頁席位、不重派已通過的 CLI 席時，用 `--arm chatgpt`（review／drift-hunt／muse 通用；多個網頁席位時指名要重審的那個）；它不可用就回 `PAUSE`（`required-review-seats-unavailable`），因為使用者指定的就是它。

**合併派發（`--command review+drift_hunt`）**：一則訊息要兩份結果；欄位、兩項都 `COMPLETE` 才算 `COMPLETE`、部分完成與補證規則只在 [council-web-v1.md](council-web-v1.md)「合併派發」。log 起訖列按 component 各寫一筆（`command` 為 `review`、`drift_hunt`，都帶真實耗時），第二筆標 `shared_row`，`council_stats` 只計一次。**使用時機由政策決定**：預設 plan 與 ship 階段合併派發（`council.dispatch.<seat>.plan|ship=merged`），獨立呼叫 review／drift-hunt 只跑指定技能（`split`）。合併的是派發行為，不是職責：不得把同一次呼叫當成兩個獨立席位。plan 階段合併派發與 CLI drift-hunt 並行，收集可用的漂移結果後再跑 CLI review（review 讀 CLI 這份 drift 報告）；ship 階段在實作完成後派發，與 CLI review 並行，之後才跑 CLI drift-hunt（網頁合併派發早於 ship 第 3 步，需先備好 `.rsx` 機械清單）。

**接續同一個對話（`--continue-from`）＝延續審查，不是盲審**：算同一席、照常擋放行與記分，但主代理寫報告時必須明寫「這一席是延續審查（看過上一輪結論）」，且不得當作獨立證據；要同一版本的獨立意見就不帶 `--continue-from`、另開新對話；`muse` 永不接續。資格檢查與退回開新對話的規則見 [council-web-ops.md](council-web-ops.md)「接續同一個對話」。

**已知限制**：自動操作訂閱帳號網頁，使用者已知情接受；網頁改版會讓橋接回 `selector_missing`；橋接綁定檔一次只讓一個 agent 寫；網頁席位的 JSON 不保證合法，所以一律過 `<seat>_seat.py` 的驗證；本輪該派哪些席位由 `sle_policy.py dispatch-plan --stage <階段> --host <宿主>` 算出（含依宿主排除主駕駛自己的 CLI 臂）；明確 `--no-subagent-available` 使本次 fallback unavailable 並阻止 probe，但不建立新鮮能力 receipt；其他未有同 run 新鮮 host receipt 的情況照 Registry `HOST_TOOL_PROBE` 執行探測；派發仍是主代理照本節程序呼叫 `web_seat.py` 與各席位，`web_seat.py dispatch` 必須帶 `--policy-stage <階段>`。

**其餘操作細節**（驗證與資料保存、暫時性橋接錯誤、交叉辯論、`RESULT_LOST` 與研究派發、查網頁席位有沒有真的交付、讀取節流與冷卻、橋接限制）在 [council-web-ops.md](council-web-ops.md)，用到才讀。

## 外部臂失敗的降級階梯

一般工程審查按下列階梯補足獨立席。研究另依 [研究派席順序](../../research-run/references/research-seats.md) 核對，不能用一般補位取代研究派前檢查。

**下面每一步補位都先要 `consent.cli_fallback=allow`**：未獲同意就不執行該降級，繼續授權內的排障與獨立工作。只有需要新增授權才詢問。

使用者顯式指定單臂（例如 `--arm codex`）時不走本階梯：那臂壞了就回 `PAUSE`（`pause_reason: required-review-seats-unavailable`）並說明，建議改用 `--arm auto`。

1. **一臂失敗** → 若是額度牆，照上「撞額度牆時的處置」補位，不重派已撞牆的池；Codex／Claude 沒有同臂自動換池。其他可重試且已對帳的傳輸失敗，主代理**先對該臂補跑一次真 CLI**，再考慮換人：真 CLI 才是這個席位原本要的獨立視角，subagent 是替代品不是首選。重試**只一次**、不計入 review 輪次，也不能因為「再試一次也許就好」反覆重跑。claude 臂在桌面 app 的 session 裡失敗時尤其要跑這一次：宿主把自己的 `CLAUDE_CODE_*` 傳下來會讓子 claude 假稱未登入，council.py 已在 `_claude_env()` 剝掉那組變數，重試就是驗證它真的剝乾淨了。仍失敗才照 `dispatch-plan` 的 `fallback_ladder` 補同一席位（空清單先查同意、能力和失敗原因，只限制該補位）。階梯第一項是 `host-subagent` 時：優先 `Agent(subagent_type="verifier")`；該角色不可用則 `Agent(subagent_type="general-purpose", model="sonnet")`。一律顯式帶 `model`，不依賴預設繼承主代理當下的模型。此路徑不經 `direct_seat.py from-host-agent`，由主代理核實[評估席資格](delegation.md#評估席資格)。權限與職責等同外部臂，結果就是該席位的結果，不標記為次等。
2. **兩臂都失敗** → 逐席依上一條判斷能否重試或補位。送達未明先對帳。補幾席：失效幾臂就補幾席，每席獨立 context。補位來源照 `dispatch-plan` 的 `fallback_ladder` 依序取（無其他直派席時為 `fallback-only`，可派網頁不阻擋 CLI 補位）：`host-subagent`＝宿主原生子代理（同上規格），是每個宿主都有的基本能力；其他項目是使用者在 `council.fallback.custom_backends` 自己登記的後端。沒登記的後端不探測、不呼叫，也不要求使用者安裝。`fallback_ladder` 為空就保留該審查缺口，排障時續做獨立工作，不湊數。每席的模型家族照實標，同源就寫同源。不縮成單一視角、不用「只剩一臂」當理由降低結論的份量。

   **自訂後端 `school-agent`（只在已登記時適用）**：研究須通過研究備援檢查，僅登記不足以派發。一般審查照 `direct_seat.py` 的同一種唯讀呼叫，prompt 走環境變數不放命令列：在 PowerShell 先 `$env:SLE_SUBAGENT_PROMPT = Get-Content -Raw '<prompt 檔>'; $env:SLE_COUNCIL_NESTED = '1'`，再 `pwsh -Command 'cc-sh -p $env:SLE_SUBAGENT_PROMPT --permission-mode plan --allowedTools "Read Grep Glob" --output-format json'`（不要從 Git Bash 下這行）。它不可用就取階梯的下一項。
3. **subagent 機制本身也失敗** → 先查是什麼原因叫不起來、修好執行環境，再補回席位，回到原任務。這類修復不計入 review 輪次，也不是任務結束的理由，不能因為工具壞掉就把沒審過的東西當成審過。
4. **當前宿主沒有可用的子代理工具** → `fallback_ladder` 不會有 `host-subagent`，只剩使用者登記的自訂後端；有就用它們補（同源照實標），仍不足就保留該審查的 `PAUSE`，同時排障並推進其他已授權工作。確認工具已提供的宿主使用當前工具及其回報的身分，例如 Codex 的 `spawn_agent`，並標明同源或補位。

5. **第三席（網頁席位）失敗** → 按上面「網頁席位」節的降級規則處理。

補位只在本次 invocation 有效，下一次重新嘗試原本的外部臂，不保存失效狀態。補位過的席位要在回報中標明「由 subagent 補位」，**補位不冒充外部臂**，讓使用者知道這一輪獨立性的來源。

## file-path mode 的掃描邊界

`review` 與 `drift-hunt` 採 file-path mode：`REVIEW_INPUT` 是路徑清單＋摘要＋focus，審查者自己讀檔，不貼全文進 prompt。它 SHALL 明列本次需要讀取的**絕對路徑根目錄**與每個根的用途（說明用），並以 `--scan-root` 傳給 council.py（唯一生效的傳法，見「派發閘門」）。審查臂以這些根為任務範圍（讀取不強制隔離，見 [council-triage.md](council-triage.md)「唯讀席位的實作細節」）；根目錄不存在、清單缺失或需要越界才能判斷時，回報 `incomplete-verification`／`PAUSE`，不得把「全機掃描」當補救。

`review`、`drift_hunt`（接受 `drift-hunt`）與 `muse` 是唯一有效的 council caller。CLI 會先正規化命令並拒絕未知值，避免拼錯後落入可寫分支。三種 caller 的 Codex 使用 `--sandbox read-only`，Claude Code 使用 `--permission-mode plan`；`plan` 與 `ship` 是主代理工作流程，不是 council 的 caller。新增或調整 argv 時，必須同步更新 `council.py --self-check`。

禁止 `find /`、`find C:\`、`Get-ChildItem C:\ -Recurse`、從磁碟根開始的遞迴 glob，或任何未以 `SCAN_ROOTS` 限定的等價命令。這是**讀取紀律與資源上限，不是隔離牆**（席位技術上仍可讀到範圍外的檔，見 [council-triage.md](council-triage.md)「唯讀席位的實作細節」）；需要更多範圍時由主代理擴充 `SCAN_ROOTS` 後重新派發。

## 派發閘門

- 用 `--scan-root` 逐一指定允許讀取的絕對目錄，審查及漂移不可省略。文字不會擴大權限。Trust 送前參數遭拒時自行修正，守住原範圍。Guarded 仍依原契約處理。log 另有 `prompt_hash`（sha256 前 16 碼，不存原文）、`change`／`round`（`--change`／`--round`）、`scan_roots`＋`scope_enforced:false`、`isolation`（`write_restriction_requested` 只證明 argv 要求了唯讀，不證明宿主真擋住；`read_confined` 恆 false）、`ignored_env`。成本基線用 `python scripts/council_stats.py <cwd>…`（唯一的「呼叫」口徑，缺 token 不補 0、不估價）。

同屬 `.rsx/run/` 但**不是 council 寫的**兩個目錄：`run/tmp/` 放考題與各席暫存 prompt（席位對它這條是 deny，讀到就破壞獨立性）、`run/review/` 放 `/sle:ship` 的 diff 與 `/sle:drift-hunt` 的機械清單暫存檔（席位照 prompt 要讀它，所以**不能**放 `run/tmp`，見 `skills/ship/SKILL.md`）。

## muse 的例外參數

`/sle:muse` 是發想型 caller，不走 file-path mode，`CURRENT_THINKING` 直接帶 context 餵進去。呼叫時傳 `--command muse`，council.py 自動放寬 review 專用的三個機制（等同 `--prompt-limit 0 --min-chars 0 --early-fail-s 0`，顯式傳值仍優先）。另有輸出保全：非 0 退出碼但 verdict 非空時不降級（閒置中止的 exit 7 不保全）；`exit == 0` 但 verdict 完全為空仍判 weak 並換級。muse 的 live log 是 `live.muse.<arm>.log`。

## 第一節：跑起來之後怎麼看、掛了怎麼分診

已移到 [council-triage.md](council-triage.md)：監看 live log、派工前確認環境覆寫、十條失敗分診表、三個最有用的欄位。

## 環境變數與 CLI 覆寫

已移到 [council-triage.md](council-triage.md)「環境變數與 CLI 覆寫」（表與 CLI 覆寫清單；模型與額度門檻的權威仍是 `scripts/sle_policy_defaults.json`）。

## log 與 trace 位置

已移到 [council-triage.md](council-triage.md)「log 與 trace 位置」；`--scan-root`、被擋下的派發與 `status=blocked` 見上「派發閘門」。健康探針分流也在 triage 檔。
