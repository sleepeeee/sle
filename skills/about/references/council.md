# 審查基建：council.py 與背景索引

## 目錄

- **跑起來之後怎麼看、掛了怎麼分診**（操作 runbook，排障先看這節）
- 路徑解析
- council.py 內部機制
- 臂路由與 exit code
- claude 臂
- muse 的例外參數
- 背景自動化：auto-index hook

## 跑起來之後怎麼看、掛了怎麼分診

這節是**操作 runbook**，不是設計說明。`review`／`drift-hunt`／`muse`／`autopilot` 的 SKILL.md 只內嵌最小操作段（監看指令＋三條紀律），完整分診表只有這一份，改行為或新增失敗模式時只改這裡。

### 監看：唯一的 mid-run 觀察窗口是 live log

```bash
tail -f "<cwd>/.rsx/run/council/live.<arm>.log"
```

檔名規則 `live.[<command>.]<arm>.log`：`--command review`（預設值，也是 drift-hunt 與 autopilot 實際傳的值）不帶前綴 → `live.codex.log`；`--command muse` → `live.muse.codex.log`。

三條會直接造成誤判的紀律：

1. **背景指令 MUST NOT 接 `| tail -N`。** `tail` 要吃完全部輸入才吐，於是被監看的任務輸出檔全程 0 bytes，看起來像「掛了」，而 live log 正在逐行累積。（2026-08-28 實測踩過，並據此寫下一個錯誤的根因。）
2. **council.py 的 stdout 不是觀察窗口**——verdict 要等臂結束才會出來。判斷「還活著嗎」看 live log 的 mtime 有沒有前進，不看輸出檔大小。
3. **沒有總時長上限（2026-09-29 起，三臂都一樣）。** live log 還在長就讓它跑，不要外層包固定秒數的 `timeout`、也不要看跑很久就手動停——那會把還在產出的臂切掉。唯一的時間型截斷是閒置 watchdog：距最後一次新輸出超過 `SLE_IDLE_TIMEOUT_S`（預設 600 秒）council 會自己中止（exit 7，`[ARM-IDLE: <arm>]`）。claude 臂也改成串流，同樣有 live log。

live log 檔名固定、每次 run 以 `"w"` truncate（同一 command 的階梯第二級起才 append），**下一次 run 會蓋掉失敗現場**。事後驗屍改看 `.rsx/run/council/traces/<ts>-<command>-<arm>.log`（JSONL，逐行 `json.loads`）。

### 派工前先確認生效的環境覆寫

```bash
env | grep ^SLE_ | sort
```

`SLE_*` 覆寫會靜默改變行為而呼叫端看不到。時間相關只剩一個會生效：`SLE_IDLE_TIMEOUT_S`（預設 600；設 0＝完全不截斷）。`--timeout`、`SLE_CODEX_TIMEOUT_S`、`SLE_CODEX_MIN_RUNG_S` 已退役（2026-09-29）：仍接受、不生效，傳了或設了會印一行 `[TIMEOUT-DEPRECATED]`——看到這行就是還有地方殘留舊設定，順手清掉。

### 失敗分診表

按「先查什麼」排序。**照錯的型態處置最貴的一次是每輪空燒 timeout ×N 個席位，先花 60 秒分診。**

| # | 症狀 | 真因 | 處置 |
|---|---|---|---|
| 1 | 輸出檔 0 bytes，但 live log 還在長 | 沒掛。監看看錯檔案，或背景指令接了 `\| tail -N` | 改 `tail -f` live log；拿掉管線 |
| 2 | 輸出檔 0 bytes ＋ traceback 有 `FileNotFoundError` | 呼叫端路徑錯（Bash 工作目錄跨呼叫延續，相對路徑會漂） | `--prompt-file`／`--cwd` 一律絕對路徑 |
| 3 | 舊 log 出現 exit 4、`[ARM-TIMEOUT]`、rung2 `budget_exhausted`、`[LADDER-BUDGET]` | 2026-09-29 以前的總時長上限：第一級吃光時間預算，第二級連派工都沒有（F116）。與 API 額度／站方限流**無關** | 新版已移除，不會再出現；還看到就是跑到舊版 plugin 快取，更新 plugin |
| 4 | exit 3，但 `log.<arm>.jsonl` 最後一筆 `chars` 是大數字 | 有產出、只是傳輸失敗 | 去 trace 撈 `event=="result"` 的 `result.response` 再判斷，不要當它沒回 |
| 5 | exit 7 | 早夭（60 秒 0 event）**或**啟動後閒置超過 `SLE_IDLE_TIMEOUT_S`（預設 600 秒），兩者同碼；三臂都適用 | 看 live log 最後一次輸出時間分辨；確係啟動慢用 `--early-fail-s 0`；確係臂在跑長時間不出聲的工具，當次調大 `SLE_IDLE_TIMEOUT_S` |
| 6 | 完全無輸出、連 live log 都沒建立、掛很久 | spawn 前卡死（binary resolver／Headroom preflight），閒置 watchdog 還沒開始計時 | 超過 `SLE_IDLE_TIMEOUT_S` 仍沒有 live log，就停掉該背景任務走降級；不要外層包固定秒數的 `timeout`（會切掉正常在產出的臂） |
| 7 | 大面積 403/503、多席位同時掛 | 上游渠道熔斷，不是本機設定壞掉 | 照階梯退到第二級；同因連敗 ≥3 次直接換臂並在回報揭露獨立性偏差 |
| 8 | 症狀像站方熔斷，但只有 codex 臂中招 | 設定檔殘留 `SLE_CODEX_MODEL` pin 打到已下線模型（pin 一設就停用階梯，沒有備援） | 查各層設定清掉殘留；`SLE_CODEX_MODEL` MUST NOT 常駐 |
| 9 | exit 8／`phase=PAUSE`／`status=orphan_reap_failed` | 不是可安全補位的普通 CLI failure | 回 `PAUSE` ＋ evidence，同次 invocation 不派替代臂、不換級 |

### 兩個最有用的欄位

- **`turn_failed_reason`**：臂被判失敗時優先記錄**上游回報的實際錯誤訊息**（codex 讀 `error.message`、gemini 讀 `result.error`），不是空泛的 status 列舉值。出現在失敗時的 stderr 與結構化 log，**排障第一手線索**。
- **`LADDER-SUMMARY`**：stderr 的逐級摘要（model／effort／死法／耗時）。兩級都具名（gpt-6-luna/xhigh → Terra/xhigh），摘要直接看得到打的是哪個模型。兩級死法相同 ⇒ 路由或站方問題；第二級通過 ⇒ 是 luna 的單一渠道問題。每級附 `elapsed`，第一級閒置中止後第二級一定會跑。

## 路徑解析

若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換，例如 Codex 環境）：plugin 根 = SKILL.md 所在目錄的上上層（`<plugin根>/skills/<name>/SKILL.md`），本機安裝下即 `C:/sle`，分發到他機時以實際安裝根為準。先組出絕對路徑再執行，含未替換變數的命令丟進 shell 會直接失敗。

## council.py 內部機制

穩定路徑走 `${CLAUDE_PLUGIN_ROOT}/scripts/council.py`。

- **執行檔解析**：codex、agy、claude、pwsh 一律先查已知的本機 shim／安裝候選；候選未命中時，
  只把絕對本機 PATH 項目交給 `shutil.which`，UNC、相對路徑與空項目先丟棄。這是為了避免
  Windows 的 PATH 掃描在 spawn 前對網路或失效路徑無界卡住；解析失敗要在派工前回報 unavailable／PAUSE。
- **nested council guard**：送給外部 CLI 臂的子程序會繼承 `SLE_COUNCIL_NESTED=1`；council.py
  在解析參數前看到此 marker 就快速回 `EXIT_UNAVAILABLE`，因此外部臂即使自行再呼叫 council.py，
  也不會遞迴佔用席位、建立第二輪 Headroom／binary 探測或留下孤兒。這是 process boundary guard，
  不是對外部 CLI 行為的 sandbox。
- **可觀測性邊界**：`log.<arm>.jsonl`、trace 與 merge-log 只記錄我方直接啟動的 council invocation。
  外部 codex／gemini／claude 臂若在自己的工具權限內自主呼叫 council.py 或其他子程序，該次呼叫的
  parent session、決策理由與未進入我方 dispatcher 的過程不會自動出現在這些結構化記錄；遇到此模式時
  要把外部 session trace、精確 PID／parent PID 與 process tree 當成額外 evidence，不能宣稱 council log
  已完整涵蓋整個 process tree。

- **codex 臂**：`--json` JSONL 串流（`thread.started` 0.5 秒即時 liveness）+ Popen 兩條並行 reader thread（防 stderr deadlock）+ 60 秒報告卡 + 60 秒 0 event 早夭（exit 7）+ **閒置 watchdog**（`SLE_IDLE_TIMEOUT_S`，預設 600 秒，距最後一次新輸出超過此值即中止、同碼 exit 7；設 0 關閉）+ rate-limit 重試一次（exit 6）。**沒有總時長上限**：有輸出就一直跑到做完。 可選 `SLE_CODEX_MODEL` / `SLE_CODEX_REASONING_EFFORT` / `SLE_CODEX_PROFILE` 只覆寫 Codex 臂；未設定時走下面的自動階梯（gpt-6-luna/xhigh → Terra/xhigh），不讀使用者的 `~/.codex/config.toml`。
- **codex 臂模型降級階梯**：自動路由固定「第一級 gpt-6-luna/xhigh →
  第二級 Terra/xhigh」（`max` = luna 支援清單裡的最高 reasoning effort，2026-09-19 起、2026-09-23 第一級改為 gpt-6-luna；在此之前第一級是沿用 `~/.codex/config.toml`）；命中「換級失敗類別」（exit
  3／6／7 一律換級；exit 5 只在 verdict 為空時換；exit 8 只在 `phase != "PAUSE"` 時換——分界
  是「這一級有沒有產出答案」，不是 exit code 本身）就一定改用 Terra。兩級**不共用時間預算**
  （2026-09-29 起）：舊設計讓第一級可吃光整臂預算，「第一級跑太久」正好保證第二級永遠跑不到（F116）。`SLE_CODEX_MODEL`
  （pin）非空時停用自動階梯，只跑使用者指定的單一模型；舊 `SLE_CODEX_MODEL_LADDER` 值會被提示
  後忽略，不能靜默改用 Sol 或其他模型。
- **gemini 臂**：`agy --output-format stream-json` 走 Python stdlib `subprocess.Popen`，不依賴 `pywinpty`；JSONL events 提供即時 liveness，最終 `result.response` 作 verdict。同時做 prompt 長度預檢，超過 16k 字元先降級而不是讓它炸在半路。這個門檻的成因是 gemini 臂把整份 prompt 當命令列參數傳、撞作業系統的命令列長度限制，不是模型讀不下——codex 與 claude 兩臂走 stdin 就沒有這條限制。同樣套用閒置 watchdog（機制與 codex 臂一致）。不傳 `--print-timeout`：agy 預設 0＝等到 turn 結束，傳了就是 agy 自己的總時長上限。臂被判定失敗（`turn.failed`／`result.status` 命中失敗值）時，`turn_failed_reason` 會優先記錄上游回報的實際錯誤訊息（codex 讀 `error.message`、gemini 讀 `result.error`），不是只記一個空泛的 status 列舉值——這個欄位會出現在失敗時的 stderr 輸出與結構化 log，是排障第一手線索。
- **prompt 上限**：`SLE_PROMPT_LIMIT=8000`，優先序 CLI `--prompt-limit` > env > 預設 8000，超過回 exit 3。
- **Codex 臂覆寫**：`SLE_CODEX_MODEL=""`、`SLE_CODEX_REASONING_EFFORT=""`、`SLE_CODEX_PROFILE=""` 預設皆不傳。階梯兩級都自帶 model 與 effort（gpt-6-luna/xhigh → Terra/xhigh，2026-09-19 起），所以未 pin 時 `SLE_CODEX_REASONING_EFFORT` **不會生效**——「該級自帶 effort 優先」的優先序使然。要當次調低強度只能同時設 `SLE_CODEX_MODEL`（pin），代價是停用階梯、失去 Terra 備援。
- **live tee**：`.rsx/run/council/live.<arm>.log`（三臂都有），mid-run 可 `tail -f`。
- **structured trace**：`.rsx/run/council/traces/<ts>-<arm>.log`，含 token usage。`SLE_COUNCIL_TRACE=0` 是隱私逃生口。
- **per-arm log**：`.rsx/run/council/log.<arm>.jsonl`，避免雙臂並行寫入 race。`council.py --merge-log` 原生合併寫主 `.rsx/run/council/log.jsonl`（固定枚舉 codex/gemini/claude、排除 muse 行、以 ts 去重），不要主代理手動讀寫合併。
- **Claude owned lifecycle**：Claude root 與其 descendants 由 Windows Job Object（`KILL_ON_JOB_CLOSE`）或 POSIX process group 擁有；正常結束與閒置中止都先收回 owned scope，再由父程序 bounded reap。閒置中止若已收回，exit 7、`status=silent`、`recovery.cleanup=reaped`；若無法證明收回，`status=orphan_reap_failed`、`phase=PAUSE`、exit 8，禁止沿同一次 invocation fallback。binary resolver 必須在建立 lease 前完成；若 resolver／Headroom preflight 卡住，lease 尚未存在，不能假裝 owned lifecycle 已接管。不得用未限定 PID 的 `taskkill`、`Stop-Process` 或 `kill` 代替 ownership。

所有 runtime state 落 `.rsx/run/`，該目錄 ignored。

**review / drift-hunt 採 file-path mode**：`REVIEW_INPUT` 是路徑清單 + 摘要 + focus，審查者自己讀檔，不貼全文進 prompt。

## 臂路由與 exit code

`council-arm-routing` spec 是路由的唯一 SSOT，review / drift-hunt / muse / autopilot 四個 skill 都以「依 council-arm-routing」引用它。

主駕駛偵測 = `CLAUDECODE` env 三態：有 = Claude Code 開車、無且確認 Codex = Codex 開車、都無法確認則 fail loud 要求顯式 `--arm`。

| exit code | 意義 |
|---|---|
| 0 | ok |
| 3 | CLI 不可用（含超過 prompt 上限、輸出整體命中已知錯誤哨兵） |
| 4 | 已停用：2026-09-29 移除總時長上限後不再產生（舊 log 的 4＝當時的總時長逾時），碼位保留不重用 |
| 5 | weak（輸出過短） |
| 6 | rate-limit |
| 7 | silent-arm（無 event 早夭，**或啟動後跑到一半停止產出**——閒置超過 `SLE_IDLE_TIMEOUT_S` 同樣映射到這一碼，對呼叫端而言兩者是同一種「臂沒東西出來」的狀況）。三臂都適用，也是唯一的時間型截斷 |
| 8 | PAUSE（`EXIT_PAUSE`）。除既有的 Headroom／dispatcher PAUSE 外，owned process tree 無法證明已收回時標 `status=orphan_reap_failed`、`phase=PAUSE`；這三類都禁止同一次 invocation 換級或 fallback。 |

council.py 本身是 dumb dispatcher：只負責「能不能跑這個臂」，不偵測主駕駛。防自審的路由判斷全住在 skill 層。

**Headroom 路由預檢與修復**（`SLE_HEADROOM_ROUTE_SSOT`）：設定為一份 PowerShell route SSOT
的絕對路徑時，`run_arm` 在整個階梯迴圈**外**只執行一次 preflight（`Get-HeadroomPortStatus`），
確認 codex／claude 臂各自的 Headroom port 健康；不健康且可修時呼叫 `Invoke-HeadroomPortRepair`
修一次再重驗，重驗仍不健康才判定失敗。preflight 檢查的是 port 健康、與這一級要用哪個模型無
關，放進階梯迴圈只會讓每一級多付一次 PowerShell 子程序成本，還可能把模型層問題誤判成基建層
PAUSE。preflight／repair 判定失敗時回 `EXIT_PAUSE`（`phase == "PAUSE"`），不觸發階梯換級、也
不觸發健康探針——那不是這一級模型的問題，換模型沒有用。未設定 `SLE_HEADROOM_ROUTE_SSOT`
時完全不執行這段、行為與此機制引入前相同。

**臂輸出的錯誤哨兵**：`run_arm` 在判定成功之前，先檢查輸出本身是否整體即為已知錯誤樣式（如 `Error: Agent execution terminated due to error.`），命中即改判 exit 3，不受 `--min-chars` 影響，也不被任何「非零退出但有輸出即保全」的邏輯繞過。哨兵清單只收實測觀察過的樣式，寧漏不誤。

**閒置 watchdog 與 SLE-72 的相鄰關係**：`SLE_IDLE_TIMEOUT_S` 讓 dispatcher 自己會在臂閒置超時時中止它，這給了「log 停止成長時要不要提早 `TaskStop`」這類主代理判斷一個機械依據——但 idle watchdog 本身不解決 `skills/review/SKILL.md` 內 mid-run TaskStop 的既有敘述張力，那是獨立問題。

## 外部臂失敗的降級階梯

這是所有 caller（review、drift-hunt、muse、autopilot、plan、ship）共用的規則。目標始終是**維持席位數量與獨立視角**，不是減少工作量。

1. **一臂失敗** → 主代理立刻派一個 subagent 補做同一席位：優先 `Agent(subagent_type="verifier")`；該角色不可用則 `Agent(subagent_type="general-purpose", model="sonnet")`——一律顯式帶 `model`，不依賴預設繼承主代理當下的模型。權限與職責等同外部臂，結果就是該席位的結果，不標記為次等。
2. **兩臂都失敗** → 同規格派**兩個**獨立 subagent 補兩個席位。不縮成單一視角、不用「只剩一臂」當理由降低結論的份量。
3. **subagent 機制本身也失敗** → 先修復執行環境（查是什麼原因叫不起來、修掉），修好後補回席位，再回到原本的任務繼續。這類修復不計入 review 輪次，也不是任務結束的理由——不能因為工具壞掉就把沒審過的東西當成審過。
4. **平台沒有 subagent 構造**（Codex 開車時）→ 這是環境限制不是故障，沒得修。雙 CLI 均失效就 fail-safe `PAUSE`，不假裝自審。

補位只在本次 invocation 有效。下一次 invocation 重新嘗試原本的外部臂，不保存失效狀態。

補位過的席位要在回報中標明「由 subagent 補位」，讓使用者知道這一輪的獨立性來源。

## 拿到健康探針證據後怎麼分流

臂失敗（exit ≥ 3，**Headroom preflight/repair 機制本身判定的 exit 8／`EXIT_PAUSE` 除外**——那不是臂本身的健康問題，探針查的是同一層基礎設施，不重觸發；其他原因導致的 exit 8〔例如未命中任何已知失敗標記的 in-flight 失敗〕仍會觸發探針，那正是探針要診斷的未分類狀況）且部署環境設定了 `SLE_HEALTH_PROBE_CMD` 時，stderr 會出現 `[HEALTH-PROBE: <arm>]` 具名區塊、log rec 也帶 `health_probe` 欄位——council.py 只攤出純文字，不解析、不自動執行任何修法。讀到證據的主代理依風險分級分流：

- **`auto`**：可自行套用該修法後重試該臂，不需先問使用者。
- **`confirm`**：攤給使用者，MUST NOT 自動動手。
- **`manual`**：只當診斷方向使用，併入本次的 `PAUSE` 或降級證據。
- **查無匹配**（探針未設定、無輸出、或輸出沒有對應到本次失敗的已知病）：照既有降級階梯補位，MUST NOT 因為診斷機制存在就無限期重試或卡住流程。

## claude 臂

`--arm claude` = headless `claude -p --output-format stream-json --verbose --no-session-persistence`，只在 Codex 開車時被召，與 codex/gemini CLI 臂對稱。

- stream-json 串流（`-p` 下必須搭 `--verbose`），事件即時 tee 到 `live.[<command>.]claude.log`，與另兩臂共用閒置 watchdog：有輸出就不截斷，閒置超過 `SLE_IDLE_TIMEOUT_S` 才中止（exit 7）。verdict 取最後一行 result envelope。維持不套 60 秒早夭（等效 `--early-fail-s 0`）。2026-09-29 以前是非串流 json＋`--timeout 180` 硬上限，已移除。
- `subprocess.run(timeout=...)` 不足以處理子孫程序，因此實作使用 owned process lease：Windows Job Object／POSIX process group；閒置中止先收回 lease，收得回＝exit 7（`recovery.cleanup=reaped`），收不回＝`orphan_reap_failed`／PAUSE。
- `_claude_env` 剝掉全部 `ANTHROPIC_*`：防路由回主駕駛自己的後端變成自審，也防殘留 proxy token 覆蓋 OAuth 打官方 401。
- **已知限制**：claude 臂會載入完整 sle plugin，獨立性不如不載 sle 的 codex/gemini，靠 `prompts/adversarial_review.md` 的中立聲明補強。

## file-path mode 的掃描邊界

`review` 與 `drift-hunt` 的 `REVIEW_INPUT` SHALL 明列 `SCAN_ROOTS`：本次 change 需要讀取的**絕對路徑根目錄**，以及每個根的用途。審查臂只能在這些根下讀取或搜尋；根目錄不存在、清單缺失或需要越界才能完成判斷時，回報 `incomplete-verification`／`PAUSE`，不得把「全機掃描」當成補救。

禁止 `find /`、`find C:\`、`Get-ChildItem C:\ -Recurse`、從磁碟根開始的遞迴 glob，或任何未以 `SCAN_ROOTS` 限定的等價命令。這是安全與資源邊界，不是建議；需要更多範圍時由主代理擴充 `SCAN_ROOTS` 後重新派發。

## muse 的例外參數

`/sle:muse` 是 council.py 的發想型 caller，不是審查、不走 file-path mode——`CURRENT_THINKING` 直接帶 context 餵進去。

呼叫顯式傳 `--prompt-limit 0 --min-chars 0 --early-fail-s 0 --command muse`，放寬三個 review 專用機制。council.py 對 `command==muse` 有輸出保全分支：非 0 退出碼但 **verdict 本身非空**時不降級（閒置中止 exit 7 不保全）（stdout 有雜訊但 verdict 為空不算保全對象，仍判失敗）。`exit == 0`（`--min-chars 0` 使長度閘門形同關閉）但 verdict 完全為空時同樣不算成功，轉判 weak 並依模型降級階梯換級——空答案不能因為 rc 乾淨就被當成產出。

## autopilot 的 caller 身分（已知限制）

`/sle:autopilot` 在使用者離場期間拿 council.py 當**決策顧問**——原本要問使用者的岔路改問兩個異質臂，兩臂不綁定、主代理自己拍板並記錄採納方／證據／異議。它沿用 `--command review`（沒有專屬 command identity），因此 **autopilot 的諮詢與一般 review 在 `log.<arm>.jsonl` 與 trace 混在同一個 caller identity**；要區分只能靠 prompt 內容與時間戳。新增 `--command autopilot` 屬執行邏輯改動，留待後續 change 與憑證機制一起做。

## 背景自動化：auto-index hook

`hooks/post_tool_use_index.py` + `hooks/_run_index.py`：知識卡（`.rsx/{knowledge,decisions,findings,literature,drift-hunts}` + openspec archive/specs）寫入當下嘗試觸發 best-effort 增量向量索引，讓 explore 中 ad-hoc 建的 REF 通常不必等到 `/sle:ship` 才進索引。

三重 guard 都滿足才 spawn 背景 helper：Write/Edit/MultiEdit 工具 + 知識卡路徑 + 專案有 `.rsx/sle.lock`。引擎（mcall/RAG）未裝 → WARNING + exit 0，不阻擋寫入，知識仍可 grep。

**索引指令為專案感知分派**（`hooks/_run_index.py`）：rsx_ref（規則／決策／Finding）一律走 `mcall vec index --source-type rsx_ref`，mcall 缺席該段自行略過並記警告、不影響文獻索引。文獻索引改看專案是否有 `scripts/rag_profiles.py` 契約——有 → 呼叫該腳本索引三個 profile（`literature_cards`／`literature_fulltext`／`project`），與 mcall 無關；無 → 略過、`.rsx/run/index.log` 記一行「本專案無 RAG profile 契約，已略過索引」，MUST NOT 回退呼叫 `mcall vec index --source-type literature`（那會把資產寫進與專案契約無關的 collection）。因此 `post_tool_use_index.py` 的整段略過判斷改成「mcall 缺席**且**無 `rag_profiles.py` 契約」才整段不 spawn；只缺 mcall、有 `rag_profiles.py` 契約時仍會 spawn（rsx_ref 那段自行略過）。

索引語意誠實定位：hook 是 best-effort 即時層（撞鎖即讓、不排隊，非每次必達），`/sle:ship` 第 7 步的前景呼叫才是完整性兜底。兩者共用同一把鎖、天然互斥。背景永不搶 stale 鎖，殘留鎖最遲一個 ship 週期由前景清理。

**已知限制**：若某專案同時有其他 rsx 相容工具的 root marker（例如 `.rsx/config.yaml`）與本 plugin 的 `.rsx/sle.lock`，這類雙棲專案可能雙寫入。只有 `sle.lock` 的純 sle 專案不受影響。

`.rsx/run/index.log` 是 auto-index 唯一的可觀測窗口，背景失敗查這裡。
