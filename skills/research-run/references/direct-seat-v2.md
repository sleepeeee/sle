# v2 帳：direct seat 流程與信任邊界

v2 帳（`check_goal_ledger.py start --ledger-schema v2`）透過 Direct Seat 登記外部 CLI、宿主子代理、使用者登記的自備後端和 Web 席。先看下方「研究派席順序」。已知額度耗盡的來源不必重派。

## 流程

工具路徑從本文件所在的外掛副本解析。Windows 可執行 `powershell.exe -File <外掛>/scripts/research_run.ps1 direct-seat|ledger|wait|policy ...`，已安裝 PowerShell 7 也可用 `pwsh -File`。啟動器使用原生 Python 並保留專案目錄。其他 shell 用 `python3 <外掛>/scripts/<工具>.py`。

1. `direct_seat.py admit --cwd <專案根> --run-id R --policy-digest D --host <codex|claude|agy> --profile <宿主子代理 profile> [--profile <其他來源> …]`。用實際主持者和本輪政策鎖，列齊可用的非自審 CLI、宿主子代理、獲准的 Web 與已登記備援。起帳前核對 qualified 清單，將產物交給 `start --admission-artifact`。非推論探測只確認候選資格。舊帳不補簽、不增列新來源。
2. 外部 CLI 或學校備援用 `direct_seat.py run --cwd … --run <帳本目錄> --profile <claude-cli|codex-cli|gemini-cli|school-agent> --kind muse|review|drift --stage design|conclusion|close --round N --prompt-file P --evidence F…`。用本關實際輪號。工具派發獨立唯讀進程，從回程解析結構化 findings。Claude 由本次原生初始化事件核對模型與 session。Codex 和 gemini 臂核對受控程序指定模型及獨立派發 ID，沒有模型服務端的 session 證明。一般 CLI 文字回覆、手填模型名或單獨的 council log 都不足以計席。宿主子代理另走下方 `from-host-agent`。
3. Web 回程：`direct_seat.py from-log --profile chatgpt-web|gemini-web --dispatch-id ID --kind … --report <回程原文> --evidence F…`。派發時要帶 `--policy-run-id <帳本 run-id>`；`--evidence` 必須是派發當時送出的檔（state 記有 `input_digests`）；只轉 status=ok、outcome=COMPLETE 的來源列。
4. `check_goal_ledger.py record-seat --run <帳本目錄> --artifact <路徑>` 登記。第二關（stage=conclusion，只收 review）與第三關（stage=close，只收 drift）的因果 parent 由產生端依帳本的 freeze／conclusion 事件自動帶上。

派席前用 `direct_seat.py preflight --cwd … --run … --profile … --kind … --stage … --prompt-file P --evidence F…` 核對起帳、admission、階段、硬煞車、定版證據與已知他席曝光。新 v2 run 要求 `cas-v1`；preflight 回傳 `dispatch_id`、`context_file`、`transport_evidence` 與內容 SHA-256 定址物件。宿主自行派席時必須逐 byte 使用這些路徑，並把同一 `dispatch_id` 傳給 `from-host-agent`；直接使用可變原路徑的舊式派法，不得補造歷史快照或登記成合格席。外部 CLI 和學校席的 `run` 自動預檢；網頁席的 `web-dispatch` 沿用 `web_seat.py` 政策閘門，自動由帳本 `--stage` 和 `--kind` 映射網頁參數。漂移席用 `inventory --cwd … --run …` 建立同一份盲審清單，連同證據傳入；網頁用 `--inventory-file`。宿主子代理能力以宿主實際提供的工具為準。預檢通過只表示可嘗試派席，回程仍須驗證、登記。

### 快照修復、批次收尾與 successor

新 v2 起帳可帶 `--goal-id`、`--route-id`、`--dependency-manifest`。manifest 用 `sle-goal-dependency-manifest/v1`，內容含穩定 Goal ID、遞增 revision、route IDs、`depends_on` 與逐項 evidence SHA-256；起帳會將原 bytes 放入 create-only CAS。`restore-evidence --run … --cwd … --source-path … --sha256 …` 只還原到工具回報的 `restored_path`，保留原來源與雜湊，不改共享研究檔、席位資格或舊帳本。歷史完整性、席位是否仍合格、證據目前是否適用是不同判定。

`gap-plan` 機器輸出 blocker、affected scope、evidence recovery、owner scan 與 `next_legal_operations`。`RECOVERABLE`、`HARD_PAUSE`、owner scan 不完整或未結算外部派送都不能收尾。只有 batch 已 `LOCAL_UNRECOVERABLE`、帳本鎖定席數（N，舊帳本 2）的政策合格且盲審獨立 close review 同意，且帳本/owner scan 在收尾期間未變，才可用 `close-incomplete --run … --cwd … --proof <reviewed-proof.json>` 建立 append-only `CLOSED_INCOMPLETE` 收據；它不追加 PASS、不重設 Goal 計時或累計席位事件。中斷後只能以 `--resume` 接手 CLOSING fence 並重新掃描。

首次凍結前查 `gap-plan` 的 `design_recovery`，分開處理缺席、引用無法對照、方案待修訂與待重審。先核對硬煞車、未結派發及剩餘輪數，再照資格補席或重審。舊帳若只有不可改的歷史，不改原件或回填新版方案。記下受阻範圍，保留獨立題原有資格。單獨的 `UNKNOWN`、空操作清單或 `NO_SNAPSHOT` 都不能證明 Goal 應終止，也不授權新開後繼批。

`abandon-effect --run … --dispatch-id … [--effect-id …] --reason … --actor …` 是操作者授權的唯一「放棄」終態：give-up 之後仍無法結清的派發、卡住的 cross_review／補證嘗試、崩潰留下的孤兒 reservation，用它收掉；它只改 Goal authority 並追加一列 `abandon-effect` 帳本事件，不呼叫任何 provider。語意是「放棄這次嘗試、不採用其結果」：外部效果可能存在，所以永不重送，`abandoned` 也不是 receipt，不能變成 recorded，已 recorded／finished_unrecorded 的不可放棄。
它不放行任何審查：被放棄的嘗試從未被驗證，`close-incomplete` 的收據會在 `abandoned_unverified` 列出，批次仍是不完整收尾。只給 `--effect-id` 時只收那個補證嘗試；派發本身沒有 receipt 時仍須不帶 `--effect-id` 放棄整個派發。已結清（CLOSED_INCOMPLETE）的前批不再接受任何帳本列；只有它的後繼審查窗口內、永不回覆的派發／補證可以收：設 `SLE_SUCCESSOR_REVIEW_CLOSURE=<前批 closure receipt>` 再下同一個命令，不追加前批帳本列，決定（理由、操作者、原狀態、receipt 摘要、時間）寫進 `evidence/closures/<run>/window-abandons.jsonl`；非窗口的 reservation 一律拒絕，其他在途效果仍擋後繼 `start`。

後續 route 須經 `successor-admit --closure … --dependency-manifest … --route-id … --authorization-artifact … --review-artifact <seat.json>（重複 N 次，N＝前批帳本鎖定的席數，各自獨立 context） --cwd …`。依賴前批或依賴未知時不放行；獨立 route 仍須有當前授權、append-only manifest extension、可驗證 evidence 及符合帳本席數（N）、符合目前 Policy 的盲審 runtime artifact。successor 起帳沿用同一 `--goal-id` 與原始計時/累計事件。legacy run 或缺少已釘選 dependency manifest 時，不接受呼叫端自行宣稱獨立。

`freeze` 前自動檢查第一關三類（muse／review／drift）各要有 **N 個合格的獨立席位**（N＝帳本鎖定的席數，見 ledger-ops「席位數」；舊帳本 2。以 context_id 計；seat_id 可以相同，例如兩個各自獨立 context 的 claude 子代理），不足就拒絕凍結（先補席，不要先凍結）。依研究派席順序補足。只有一種資源的使用者用多個獨立 context 的宿主子代理，照實標同源。

**異質是標示，不是硬閘門**（使用者取捨：不因湊不出異質就把研究擋死）：各席家族不同標「異質」，相同標「同源」（降級放行）。`check`／`freeze` 的輸出一律印每關的多樣性與各席家族（例：`第一關 muse：同源 2 席（claude×2）`），結果區塊必須照寫，**不得把同源寫成異質**。硬擋同 context／同報告／重複派發、席位不在登記表或 admission 清單、證據變更或缺失、席位回程時授權或資源失效、撤銷、未解 blocking finding、接觸過他席報告、source 與 run 綁定錯。

席位的 `expires_at` 與 `fresh_until` 按該席回程時間核對。合法回程後即使等待超過觀測有效期，原席仍依報告、證據雜湊與因果順序核驗。新的派發依當下的資源與派發政策，後續研究操作另查當前授權。起帳只鎖不變的證據。`status.md`、索引、Council 日誌等工作中的正本需先擷取有來源的定版副本，日常指標更新不應牽動席位證據。

舊帳起點已鎖工作中的正本時，可將該時版本逐位元組存成 `.rsx/evidence/initial-snapshots/<原 SHA-256><原副檔名>` 並記錄來源。起帳核驗僅承認與原帳完全相同的檔案。需要引用該版本的派發應直接附定版副本，原始帳本與現況檔保留。派發、回程、既有憑據登記與查帳都會比對起帳已鎖的同一路徑版本。

恢復或首次凍結前可用 `check_goal_ledger.py pre-freeze --run … [判準檔…]` 一次列出席位、證據及判準路徑缺口。它不寫入帳本。乾淨舊席的證據發生修改時，合格差分審查須覆蓋每份已改的原件，其他原件必須逐檔對回舊雜湊。此規則只消除舊席證據過期，席數下限與 blocking finding 的取代條件照舊。

中斷時 `wait_council.py --cwd … --dispatch-id ID --status-only` 讀一次具名席位的狀態，按原等待器或宿主通知續接。`council_stats.py <專案根> --run-id R` 列同因重複失敗與重複派發。`pre-freeze` 的 20 分鐘提示只量帳本事件空窗，應先對照實際計算或審查狀態及科研進展再診斷。

## 產生端與 gate 分別守什麼

- 席位身分（seat_id／source／model_family）只來自 `check_goal_ledger.SEAT_PROFILES` 登記表；gate 也只承認登記表內、且 admission 以 runtime_attested 宣告的 (source, model_family)。新增宿主或模型來源在登記表加一列。
- 外部 CLI 由受控派發核對本次模型、回程、報告與證據，缺少執行憑據不得採計。學校代理回報的模型必須在 profile 允許清單內。宿主子代理的模型名由宿主回報（`host-reported`），只擋占位值。
- 每條阻擋意見在 `file` 點名該席實際審查的檔案。引用唯讀快照時，用該席封存物件對回原路徑和 SHA-256。來源不唯一、未點名或對不上時保留阻擋。同階段同類別的合格重審須在原席完成後才開始，涵蓋原證據，且逐一確認所指檔案版本變更。既有允許刪檔的情境須核實原件已不存在，重審仍須涵蓋至少一份原證據。新帳第一關 Muse 方案禁止靠刪檔解除。並行盲審、只換席或自稱已解決均不算。保留原報告與憑據，起帳鎖定的原件整個 run 不可改。盲審曝光比對採解析後 JSON 與長行比對，證據檔超過 200 萬字元直接拒絕。
- **第一關 Muse**（新帳）：`--evidence` 只附一份可修訂的中立發想問題與限制，例如 `question.muse.md`。不得列入起帳清單，亦不得以歷史總表作標的。必要歷史背景放在封存的 `--prompt-file`。各席須看同一路徑同一版本，不合併不同問題或版本的席數。收到重大意見後，主代理在處置表逐條回答，依意見實質修訂原路徑方案，再以新快照獨立重審，補齊同版席數。不要把處置表或前席報告交給盲審。摘要變更只證明內容有變，無法證明科學疑慮已排除。選題時機見 [scope-batches.md](scope-batches.md)。
- `from-log` 核對來源列、起帳政策鎖、派發時間、模型及該 `reply_id` 的原文，逐份檢查首次送件與每次補件的訊息和證據雜湊。實際送過的證據全部計入 manifest，訊息雜湊另記在憑據。缺原文、含未記錄網頁插話或補件重送覆蓋紀錄的舊派發，不能新登記為盲審席。接續對話與 cross-review 也不算盲審。使用 `web-dispatch` 的研究派發，補件送出前也會核對原帳及已知他席曝光。
- 新 v2 起帳、Direct Seat、freeze、final-check 及 Web 最終送件本文均保存至 `.rsx/evidence/cas-v1/`；席位帳項綁定送件本文、附件、來源路徑、顯示檔名、SHA-256、dispatch 身分與因果 parent。物件缺失時，`gap-plan` 輸出可執行的本地來源復原動作；也可用 `check_goal_ledger.py restore-evidence --run <run> --cwd <project> --source-path <原件或固定快照> --sha256 <digest> [--git-commit <40位SHA> --git-path <repo相對路徑>]` 從精確 CAS、現行原件或指定 Git blob 還原到新路徑。命令不改來源或 ledger；雜湊不符或 bytes 不存在時拒絕。CAS 完整性證明歷史輸入可回讀，不代表它仍適用於後續研究結果，恢復後仍須重跑資格與目前適用性核對。
- finding 一律從報告解析（頂層 `findings`＝單 command、`analysis.findings`＝Gemini、`results.*.findings`＝合併派發；fence 語言標記不分大小寫、無 fence 的 JSON 也收；Web 格式回程只認同一個派發的區塊）；找不到結構化 findings 或格式不明就整個拒絕。review／muse 的 finding 用 severity（Critical／Major／Blocking 視為未解 blocking）；**Drift Hunt 的 finding 沒有 severity，用 `scope`**（只有 `current-change` 且查證不是「假：…」才視為未解；`unrelated`、`unknown`〔依主規格 drift-hunt 不阻擋〕與查證寫「假：理由」的不擋）。報告自稱 resolved／fixed 不算解決。別的 dispatch_id 或缺 dispatch_id、卻帶 findings 的區塊一律整份拒絕，不靜默丟掉。報告只在「狀態宣告」位置（行首或 status 欄位）寫 incomplete-verification 才算驗證不完整。
- **解除語意**：含未解 blocking finding 的席位被同階段同 kind 之後的合格重審（新報告不再有該 finding）取代後，不再擋住整個 run；其他硬問題（偽造、重複、曝光、過期；唯一例外為被取代席位看過的檔案後來被修正造成的 manifest 過期）永遠擋。未綁 run 的硬煞車列在其後同 command 出現成功列就視為解除。
- gate 不信任產生端寫的 `unresolved_blocking_findings`：`_v2_seat_problems` 另外用同一支 `parse_report_findings` 直接重解析報告原文，解析不了或含 Critical／Major／Blocking 就擋（第二道，與產生端宣告無關）。
- 盲審曝光（`prior_seat_exposure`）：prompt、request、證據檔裡出現已登記席位報告的路徑、檔名、sha256，或報告內文的長句（≥40 字），都算已接觸他席結果。
- 產生前先查同 run 的 Council 硬煞車；本 run 開始後出現的**未綁 run** 的硬煞車列也視為有（派發時漏帶 `--policy-run-id` 的後果）。

## 研究派席順序

新帳依 `sle_policy.research_order` 核對研究派發。先套用授權、政策與資格限制。Web 仍依 `dispatch-plan` 獨立執行，必要 Web 席不得拿別席頂替。

1. 先用可派的其他 CLI（`claude-cli`、`codex-cli`、`gemini-cli`）。排除主持者自己的 CLI。AGY 主持時排除的是 `gemini` 臂。Claude 無非推論額度探針，依政策以派發查明，不可把「未知」當成額度耗盡。
2. 尚缺席次再用主持者的獨立子代理（`claude-subagent`、`codex-subagent` 或 `agy-subagent`）。例如 Codex 主持、gemini 臂關閉且需兩席時，先派原生 `claude-cli`，再由 `codex-subagent` 補足。
3. 只有本版已登記席數不足、政策允許補位、優先 CLI 皆已用完或確定不能派、宿主子代理有有效不可用收據，且 `school-agent` 已列入 `council.fallback.custom_backends` 與本帳 admission，才可用學校席。能力未知先按 [council.md](../../about/references/council.md) 執行 `HOST_TOOL_PROBE`。學校的 `cc-sh` 使用 Claude Code 介面，模型家族按 `edu-main` 記錄。

### 宿主子代理回程

- 宿主主代理用 Agent 工具跑完子代理後：`direct_seat.py from-host-agent --profile claude-subagent --kind … --stage … --prompt-file P --evidence F… --report <子代理報告檔> --agent-id <Agent 工具回報的 id> --agent-type <派子代理時用的型別，例如 verifier> --model <回報的模型名> --started <開始時間 ISO>`。報告尾端要附結構化 findings JSON（同學校代理的規則），沒有就整個拒絕。完成時間取報告檔的實際 mtime，不自填。`--agent-type` 為空、`fork`，或在 `scripts/kb_index.py` 的 `WORK_AGENTS`（會注入知識的工作代理）內，就拒絕登記：審查席必須是全新 context 的評估型代理。型別是主代理自報，程式證明不了子代理沒有繼承父對話，這道檢查只攔誤派、不防偽造。
- **attestation 較弱**：沒有外部進程可核 model／session，artifact 與 Council 列都標 `host-reported`（`notes.attestation` 寫明可信度低於學校代理）；context_id 用 Agent 工具回報的 agent id。
- **異質看家族，不看有沒有 context 獨立**：宿主子代理 family 隨宿主（Claude→claude、Codex→openai、Antigravity→gemini）。想要異質：Codex 宿主的子代理配 Gemini Web、Claude 宿主的子代理配 ChatGPT 或 Gemini Web。配成同源（例如 Codex 子代理＋ChatGPT Web）也放行，但會標「同源」。
- 驗收（模擬，用真實的 freeze／三關 gate／final-check／check）：claude 子代理＋Gemini Web、claude 子代理＋ChatGPT Web 完整生命週期 LEDGER PASS 且標異質；兩個 claude 子代理完整生命週期 PASS 且標同源；同 context 的兩席被擋。

## 席位實務規則

### 故障恢復入口

Direct Seat admission 與 v2 Ledger 是資格、盲審、因果與完整性的唯一裁決者。開工、壓縮或中斷後用 `research_run.ps1 recovery resume --cwd <project> --ledger-run <run> --policy-run-id <id> --host <host>` 重建狀態；多個鎖可重複傳 `--policy-run-id`，舊 `--run-id` 僅在兩者相同時相容。單一 event 可用 `sle_recovery.py plan --cwd <project> --event-id <event_id> --run-id <policy_run_id> --host <host>`。沒有宿主入口時用 `sle_recovery.py resume --cwd <project> --ledger-run <run> --policy-run-id <id> --host <host>`。event_plans[] 是局部路線，actions[] 是候選步驟，closure_receipt 只關閉所列 event。UNKNOWN 表示未核對，HARD_BLOCKED 只停受影響範圍；兩者都不能推論整個 Goal 無路。`hard_pauses[]` 優先停止受影響範圍。Recovery 不判科研目標相依性，也不自動派席或執行 action。Web dispatch 用 `sle_recovery.py watch --cwd <project> --target-type web --target-id <dispatch_id> --deadline <epoch> --timeout <seconds> --run-id <policy_run_id>` 做有期限 status-only 探測，不用 CLI waiter。唯讀 `check_goal_ledger.py gap-plan --run <run> --cwd <project>` 的 `closure: UNKNOWN` 表示資格或能力未核對；依 Policy/Direct Seat 查證。INVALID 不計席，補位必須重新通過既有 Policy、admission 與 Ledger gate。v2 start 錨定 admission artifact 與 SHA 後不得改寫、補簽或重算；外部 action 先記 intent、再以綁定 receipt 對帳，未明結果不得重播。

- **非盲審的席位在登記門口就拒絕**（`record-seat` 零寫入）。帳本只增不改，寫進一張非盲審的席位，它的硬問題會永遠毒死整個 run。補救是重派一席沒看過他席結果的審查。
- **drift 席的 `scope` 要用對**：觀察與風格意見不要放進 findings；標 `current-change` 且查證為真的會被機械規則當成阻擋項。派給席位的 prompt 要寫明。
- **Gemini Web**：每次派發都開新對話（網址不是裸 `/app` 就導回）；網址還沒變成對話 id 時 context_id 改用 dispatch_id；`--attach` 是 `nargs="*"`，多個檔要寫在同一個 `--attach` 後面。已知限制：長回覆時分頁可能卡住，卡死分頁恢復會換頁，此時若對話網址尚未解析，該對話找不回來——Gemini 派發請一次一席、收完再派下一席。
- **ChatGPT Web**：附件證據必須寫 `source_type: uploaded_attachment`，否則協議判 INVALID；回程回顯的附件清單（name／sha256）不算他席內容。

## 研究派發行為規則（送出權、`not_sent`、`cross_review` 與身分對不上的回覆見 [council-web-ops.md](../../about/references/council-web-ops.md)「研究派發的送出邊界」）

- **送出的位元組就是被檢查的位元組**：`preflight` 先把證據與 prompt 封存進 CAS，再用封存後的同一批位元組做初始版本檢查、盲審曝光掃描、組 prompt 與預派送 reservation；封存之後工作檔被改只會讓 manifest 如實描述被送出的版本，不會讓檢查看到別的內容。
- **`collect --give-up` 不改寫已終結的派發**：Gemini 與 ChatGPT 一致，已 `COMPLETE` 的派發回 `DUPLICATE`，原回覆、owner log 與 reservation 都不動。
- **訊息原文以 CAS 描述為準**：`record-seat` 與 gate 用送出當時的 CAS transport 描述驗證 `request`／`supplementN` 的雜湊；之後工作檔被改寫（CRLF、編輯器）不影響已送達席位，CAS 物件損毀仍一律拒絕。
- **CAS 只認該 run 自己的內容定址倉**：名為 `cas-v1` 的普通資料夾不再被當成 CAS 而擋下非研究派發。

## 邊界（誠實揭露）

產生端與 gate 在同一個本機信任域：它防的是錯配與誤用，不防同一 OS 帳號的惡意程序。子代理的唯讀仰賴 `cc-sh` 的 allowedTools，沒有獨立沙箱。Web 席位的模型名是席位自報，只有 family 由渠道決定。
