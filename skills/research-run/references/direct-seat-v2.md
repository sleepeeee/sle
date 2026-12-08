# v2 帳：direct seat 流程與信任邊界

v2 帳（`check_goal_ledger.py start --ledger-schema v2`）的席位用 direct seat 計入：子代理與 Web 席都能直接計席，不必先派一個已知耗盡的 CLI 去湊失敗紀錄。

## 流程

工具路徑從本文件所在的外掛副本解析。Windows 可執行 `powershell.exe -File <外掛>/scripts/research_run.ps1 direct-seat|ledger|wait|policy ...`，已安裝 PowerShell 7 也可用 `pwsh -File`。啟動器使用原生 Python 並保留專案目錄。其他 shell 用 `python3 <外掛>/scripts/<工具>.py`。

1. `direct_seat.py admit --cwd <專案根> --run-id R --policy-digest D --profile school-agent --profile chatgpt-web …`：依登記表做非推論探測，只把探測過的 profile 寫進 admission 合格清單（`start --admission-artifact` 用它）。
2. 獨立子代理：`direct_seat.py run --cwd … --run <帳本目錄> --profile school-agent --kind muse|review|drift --stage design|conclusion|close --prompt-file P --evidence F…`。真的跑一次獨立進程（學校 LLM `cc-sh -p`，唯讀工具）；prompt 會被強制附上「報告尾端必須有結構化 findings JSON」；finding 只從報告本身解析，沒有任何旗標可宣告「沒有 finding」。
3. Web 回程：`direct_seat.py from-log --profile chatgpt-web|gemini-web --dispatch-id ID --kind … --report <回程原文> --evidence F…`。派發時要帶 `--policy-run-id <帳本 run-id>`；`--evidence` 必須是派發當時送出的檔（state 記有 `input_digests`）；只轉 status=ok、outcome=COMPLETE 的來源列。
4. `check_goal_ledger.py record-seat --run <帳本目錄> --artifact <路徑>` 登記。第二關（stage=conclusion，只收 review）與第三關（stage=close，只收 drift）的因果 parent 由產生端依帳本的 freeze／conclusion 事件自動帶上。

派席前用 `direct_seat.py preflight --cwd … --run … --profile … --kind … --stage … --prompt-file P --evidence F…` 核對起帳、admission、階段、硬煞車、定版證據與已知他席曝光。新 v2 run 要求 `cas-v1`；preflight 回傳 `dispatch_id`、`context_file`、`transport_evidence` 與內容 SHA-256 定址物件。宿主自行派席時必須逐 byte 使用這些路徑，並把同一 `dispatch_id` 傳給 `from-host-agent`；直接使用可變原路徑的舊式派法，不得補造歷史快照或登記成合格席。學校席 `run` 自動預檢；網頁席的 `web-dispatch` 沿用 `web_seat.py` 政策閘門，自動由帳本 `--stage` 和 `--kind` 映射網頁參數。漂移席用 `inventory --cwd … --run …` 建立同一份盲審清單，連同證據傳入；網頁用 `--inventory-file`。宿主子代理能力以宿主實際提供的工具為準。預檢通過只表示可嘗試派席，回程仍須驗證、登記。

### 快照修復、批次收尾與 successor

新 v2 起帳可帶 `--goal-id`、`--route-id`、`--dependency-manifest`。manifest 用 `sle-goal-dependency-manifest/v1`，內容含穩定 Goal ID、遞增 revision、route IDs、`depends_on` 與逐項 evidence SHA-256；起帳會將原 bytes 放入 create-only CAS。`restore-evidence --run … --cwd … --source-path … --sha256 …` 只還原到工具回報的 `restored_path`，保留原來源與雜湊，不改共享研究檔、席位資格或舊帳本。歷史完整性、席位是否仍合格、證據目前是否適用是不同判定。

`gap-plan` 機器輸出 blocker、affected scope、evidence recovery、owner scan 與 `next_legal_operations`。`RECOVERABLE`、`HARD_PAUSE`、owner scan 不完整或未結算外部派送都不能收尾。只有 batch 已 `LOCAL_UNRECOVERABLE`、兩個政策合格且盲審獨立的 close review 同意，且帳本/owner scan 在收尾期間未變，才可用 `close-incomplete --run … --cwd … --proof <reviewed-proof.json>` 建立 append-only `CLOSED_INCOMPLETE` 收據；它不追加 PASS、不重設 Goal 計時或累計席位事件。中斷後只能以 `--resume` 接手 CLOSING fence 並重新掃描。

`abandon-effect --run … --dispatch-id … [--effect-id …] --reason … --actor …` 是操作者授權的唯一「放棄」終態：give-up 之後仍無法結清的派發、卡住的 cross_review／補證嘗試、崩潰留下的孤兒 reservation，用它收掉；它只改 Goal authority 並追加一列 `abandon-effect` 帳本事件，不呼叫任何 provider。語意是「放棄這次嘗試、不採用其結果」：外部效果可能存在，所以永不重送，`abandoned` 也不是 receipt，不能變成 recorded，已 recorded／finished_unrecorded 的不可放棄。
它不放行任何審查：被放棄的嘗試從未被驗證，`close-incomplete` 的收據會在 `abandoned_unverified` 列出，批次仍是不完整收尾。只給 `--effect-id` 時只收那個補證嘗試；派發本身沒有 receipt 時仍須不帶 `--effect-id` 放棄整個派發。已結清（CLOSED_INCOMPLETE）的前批不再接受任何帳本列；只有它的後繼審查窗口內、永不回覆的派發／補證可以收：設 `SLE_SUCCESSOR_REVIEW_CLOSURE=<前批 closure receipt>` 再下同一個命令，不追加前批帳本列，決定（理由、操作者、原狀態、receipt 摘要、時間）寫進 `evidence/closures/<run>/window-abandons.jsonl`；非窗口的 reservation 一律拒絕，其他在途效果仍擋後繼 `start`。

後續 route 須經 `successor-admit --closure … --dependency-manifest … --route-id … --authorization-artifact … --review-artifact <seat.json> --review-artifact <seat.json> --cwd …`。依賴前批或依賴未知時不放行；獨立 route 仍須有當前授權、append-only manifest extension、可驗證 evidence 及兩個符合目前 Policy 的盲審 runtime artifact。successor 起帳沿用同一 `--goal-id` 與原始計時/累計事件。legacy run 或缺少已釘選 dependency manifest 時，不接受呼叫端自行宣稱獨立。

`freeze` 前自動檢查第一關三類（muse／review／drift）各要有 **2 個合格的獨立席位**（以 context_id 計；seat_id 可以相同，例如兩個各自獨立 context 的 claude 子代理），不足就拒絕凍結（先補席，不要先凍結）。**首選配置**＝宿主子代理＋異質 Web 席（GPT 或 Gemini）。

**異質是標示，不是硬閘門**（使用者 2026-12-01 取捨：不可因為湊不出異質就把研究擋死）：兩席家族不同標「異質」，相同標「同源」（降級放行）。`check`／`freeze` 的輸出一律印每關的多樣性與各席家族（例：`第一關 muse：同源 2 席（claude×2）`），結果區塊必須照寫，**不得把同源寫成異質**。硬擋同 context／同報告／重複派發、席位不在登記表或 admission 清單、證據變更或缺失、席位回程時授權或資源失效、撤銷、未解 blocking finding、接觸過他席報告、source 與 run 綁定錯。

席位的 `expires_at` 與 `fresh_until` 按該席回程時間核對。合法回程後即使等待超過觀測有效期，原席仍依報告、證據雜湊與因果順序核驗。新的派發依當下的資源與派發政策，後續研究操作另查當前授權。起帳只鎖不變的證據。`status.md`、索引、Council 日誌等工作中的正本需先擷取有來源的定版副本，日常指標更新不應牽動席位證據。

舊帳起點已鎖工作中的正本時，可將該時版本逐位元組存成 `.rsx/evidence/initial-snapshots/<原 SHA-256><原副檔名>` 並記錄來源。起帳核驗僅承認與原帳完全相同的檔案。需要引用該版本的派發應直接附定版副本，原始帳本與現況檔保留。派發、回程、既有憑據登記與查帳都會比對起帳已鎖的同一路徑版本。

恢復或首次凍結前可用 `check_goal_ledger.py pre-freeze --run … [判準檔…]` 一次列出席位、證據及判準路徑缺口。它不寫入帳本。乾淨舊席的證據發生修改時，合格差分審查須覆蓋每份已改的原件，其他原件必須逐檔對回舊雜湊。此規則只消除舊席證據過期，席數下限與 blocking finding 的取代條件照舊。

中斷時 `wait_council.py --cwd … --dispatch-id ID --status-only` 讀一次具名席位的狀態，按原等待器或宿主通知續接。`council_stats.py <專案根> --run-id R` 列同因重複失敗與重複派發。`pre-freeze` 的 20 分鐘提示只量帳本事件空窗，應先對照實際計算或審查狀態及科研進展再診斷。

## 產生端與 gate 分別守什麼

- 席位身分（seat_id／source／model_family）只來自 `check_goal_ledger.SEAT_PROFILES` 登記表；gate 也只承認登記表內、且 admission 以 runtime_attested 宣告的 (source, model_family)。新增宿主或模型來源在登記表加一列。
- 學校代理實際回報的模型必須在 profile 的允許清單內，否則整個拒絕；宿主子代理沒有外部進程可核，模型名是宿主回報值（`host-reported`），只擋占位值。重審取代舊 blocker 的條件：同階段同 kind、在被擋席位完成之後才開始、證據清單涵蓋原檔、且被擋席的 blocking finding 點名的每個檔案（以檔名出現在 finding 內容為準）在重審裡是修正後的版本（雜湊不同，或已刪除且確實不存在；每一條 blocking finding 都要各自點名檔案，任何一條沒點名＝無法連結修正，整席不取代，要開新 run；review、muse、drift 三種席位的指令都要求填 file 欄位；重審至少要看到被擋席看過的一個檔案）（同一份內容、後席沒提到問題只是意見不同，不算解決）；並行席位與報告自稱已解決都不算。被取代席位看過的檔案後來被修正（manifest 過期）也不再阻擋，該席報告與憑據原樣留在帳上。run 起點 initial manifest 內的檔案整個 run 不可改，要改就開新 run。已知上限：盲審曝光比對是啟發式（解析後 JSON 物件相等＋長行比對），證據檔超過 200 萬字元直接拒絕。
- `from-log` 核對來源列、起帳政策鎖、派發時間、模型及該 `reply_id` 的原文，逐份檢查首次送件與每次補件的訊息和證據雜湊。實際送過的證據全部計入 manifest，訊息雜湊另記在憑據。缺原文、含未記錄網頁插話或補件重送覆蓋紀錄的舊派發，不能新登記為盲審席。接續對話與 cross-review 也不算盲審。使用 `web-dispatch` 的研究派發，補件送出前也會核對原帳及已知他席曝光。
- 新 v2 起帳、Direct Seat、freeze、final-check 及 Web 最終送件本文均保存至 `.rsx/evidence/cas-v1/`；席位帳項綁定送件本文、附件、來源路徑、顯示檔名、SHA-256、dispatch 身分與因果 parent。物件缺失時，`gap-plan` 輸出可執行的本地來源復原動作；也可用 `check_goal_ledger.py restore-evidence --run <run> --cwd <project> --source-path <原件或固定快照> --sha256 <digest> [--git-commit <40位SHA> --git-path <repo相對路徑>]` 從精確 CAS、現行原件或指定 Git blob 還原到新路徑。命令不改來源或 ledger；雜湊不符或 bytes 不存在時拒絕。CAS 完整性證明歷史輸入可回讀，不代表它仍適用於後續研究結果，恢復後仍須重跑資格與目前適用性核對。
- finding 一律從報告解析（頂層 `findings`＝單 command、`analysis.findings`＝Gemini、`results.*.findings`＝合併派發；fence 語言標記不分大小寫、無 fence 的 JSON 也收；Web 格式回程只認同一個派發的區塊）；找不到結構化 findings 或格式不明就整個拒絕。review／muse 的 finding 用 severity（Critical／Major／Blocking 視為未解 blocking）；**Drift Hunt 的 finding 沒有 severity，用 `scope`**（只有 `current-change` 且查證不是「假：…」才視為未解；`unrelated`、`unknown`〔依主規格 drift-hunt 不阻擋〕與查證寫「假：理由」的不擋）。報告自稱 resolved／fixed 不算解決。別的 dispatch_id 或缺 dispatch_id、卻帶 findings 的區塊一律整份拒絕，不靜默丟掉。報告只在「狀態宣告」位置（行首或 status 欄位）寫 incomplete-verification 才算驗證不完整。
- **解除語意**：含未解 blocking finding 的席位被同階段同 kind 之後的合格重審（新報告不再有該 finding）取代後，不再擋住整個 run；其他硬問題（偽造、重複、曝光、過期；唯一例外是上一點：被取代席位看過的檔案後來被修正造成的 manifest 過期）永遠擋。未綁 run 的硬煞車列在其後同 command 出現成功列就視為解除。
- gate 不信任產生端寫的 `unresolved_blocking_findings`：`_v2_seat_problems` 另外用同一支 `parse_report_findings` 直接重解析報告原文，解析不了或含 Critical／Major／Blocking 就擋（第二道，與產生端宣告無關）。
- 盲審曝光（`prior_seat_exposure`）：prompt、request、證據檔裡出現已登記席位報告的路徑、檔名、sha256，或報告內文的長句（≥40 字），都算已接觸他席結果。
- 產生前先查同 run 的 Council 硬煞車；本 run 開始後出現的**未綁 run** 的硬煞車列也視為有（派發時漏帶 `--policy-run-id` 的後果）。

## 宿主自己的子代理（優先於學校模型）

派工優先序：**宿主自己的子代理 ＞ 學校 edu-main**（學校模型能力較弱，只當最後備援）。Claude 宿主＝Claude 的 Agent 工具；Codex／Antigravity 當主駕駛時＝各自宿主的子代理。登記表有 `claude-subagent`（family=claude）、`codex-subagent`（openai）、`agy-subagent`（gemini）。優先序是派工指引，不進 gate；gate 只看資格與異質。

- 宿主主代理用 Agent 工具跑完子代理後：`direct_seat.py from-host-agent --profile claude-subagent --kind … --stage … --prompt-file P --evidence F… --report <子代理報告檔> --agent-id <Agent 工具回報的 id> --model <回報的模型名> --started <開始時間 ISO>`。報告尾端要附結構化 findings JSON（同學校代理的規則），沒有就整個拒絕。完成時間取報告檔的實際 mtime，不自填。
- **attestation 較弱**：沒有外部進程可核 model／session，artifact 與 Council 列都標 `host-reported`（`notes.attestation` 寫明可信度低於學校代理）；context_id 用 Agent 工具回報的 agent id。
- **異質看家族，不看有沒有 context 獨立**：宿主子代理 family 隨宿主（Claude→claude、Codex→openai、Antigravity→gemini）。想要異質：Codex 宿主的子代理配 Gemini Web、Claude 宿主的子代理配 ChatGPT 或 Gemini Web。配成同源（例如 Codex 子代理＋ChatGPT Web）也放行，但會標「同源」。
- 驗收（模擬，用真實的 freeze／三關 gate／final-check／check）：claude 子代理＋Gemini Web、claude 子代理＋ChatGPT Web 完整生命週期 LEDGER PASS 且標異質；兩個 claude 子代理完整生命週期 PASS 且標同源；同 context 的兩席被擋。

## 實跑教訓（2026-12-01，SiC 隔離實跑揭露，皆已修並有回歸測試）

### 故障恢復入口

Direct Seat admission 與 v2 Ledger 是資格、盲審、因果與完整性的唯一裁決者。開工、壓縮或中斷後用 `research_run.ps1 recovery resume --cwd <project> --ledger-run <run> --policy-run-id <id> --host <host>` 重建狀態；多個鎖可重複傳 `--policy-run-id`，舊 `--run-id` 僅在兩者相同時相容。單一 event 可用 `sle_recovery.py plan --cwd <project> --event-id <event_id> --run-id <policy_run_id> --host <host>`。沒有宿主入口時用 `sle_recovery.py resume --cwd <project> --ledger-run <run> --policy-run-id <id> --host <host>`。event_plans[] 是局部路線，actions[] 是候選步驟，closure_receipt 只關閉所列 event。UNKNOWN 表示未核對，HARD_BLOCKED 只停受影響範圍；兩者都不能推論整個 Goal 無路。`hard_pauses[]` 優先停止受影響範圍。Recovery 不判科研目標相依性，也不自動派席或執行 action。Web dispatch 用 `sle_recovery.py watch --cwd <project> --target-type web --target-id <dispatch_id> --deadline <epoch> --timeout <seconds> --run-id <policy_run_id>` 做有期限 status-only 探測，不用 CLI waiter。唯讀 `check_goal_ledger.py gap-plan --run <run> --cwd <project>` 的 `closure: UNKNOWN` 表示資格或能力未核對；依 Policy/Direct Seat 查證。INVALID 不計席，補位必須重新通過既有 Policy、admission 與 Ledger gate。v2 start 錨定 admission artifact 與 SHA 後不得改寫、補簽或重算；外部 action 先記 intent、再以綁定 receipt 對帳，未明結果不得重播。

- **非盲審的席位在登記門口就拒絕**（`record-seat` 零寫入）。帳本只增不改，寫進一張非盲審的席位，它的硬問題會永遠毒死整個 run。補救是重派一席沒看過他席結果的審查。
- **drift 席的 `scope` 要用對**：觀察與風格意見不要放進 findings；標 `current-change` 且查證為真的會被機械規則當成阻擋項。派給席位的 prompt 要寫明（本實跑的第一個 drift 席就用錯了，改派新席，未登記）。
- **Gemini Web**：每次派發都開新對話（網址不是裸 `/app` 就導回）；網址還沒變成對話 id 時 context_id 改用 dispatch_id；`--attach` 是 `nargs="*"`，多個檔要寫在同一個 `--attach` 後面。已知限制：長回覆時分頁可能卡住，卡死分頁恢復會換頁，此時若對話網址尚未解析，該對話找不回來——Gemini 派發請一次一席、收完再派下一席。
- **ChatGPT Web**：附件證據必須寫 `source_type: uploaded_attachment`，否則協議判 INVALID；回程回顯的附件清單（name／sha256）不算他席內容。

## 設計增補（Phase 2 round 4A，使用者看得到的行為變更）

- **送出的位元組就是被檢查的位元組**：`preflight` 先把證據與 prompt 封存進 CAS，再用封存後的同一批位元組做初始版本檢查、盲審曝光掃描、組 prompt 與預派送 reservation；封存之後工作檔被改只會讓 manifest 如實描述被送出的版本，不會讓檢查看到別的內容。
- **送出權會重看硬煞車**：初次與補證的送出權在 Goal 鎖前後各查一次 Council 硬煞車，有就以 `hard_pause` 拒絕（reservation／補證 attempt 結成 `not_sent`）。Council log 寫入不在 Goal 鎖內，殘餘窗口是一次讀取的寬度。
- **確定沒送出一定留終態列**：研究派發的 `not_sent` 結果同時寫下事件 id＝`<dispatch_id>:not_sent` 的 owner log 列，`collect`／`collect --give-up` 會補寫缺的列；不再有「只剩 `dispatch_start`、批次永遠無法收尾」的派發。
- **`collect --give-up` 不改寫已終結的派發**：Gemini 與 ChatGPT 一致，已 `COMPLETE` 的派發回 `DUPLICATE`，原回覆、owner log 與 reservation 都不動。
- **身分對不上的回覆不再終結派發**：dispatch_id 或補證世代對不上時只留未驗證稽核紀錄、`collect` 回 `PENDING`，過期限才判 `INVALID`；身分對得上但格式不合的回覆先記送達 receipt 再判 `INVALID`。
- **`cross_review` 是獨立效果**：不進獨立席證據封包；先 `cross_review` 再登記首輪席位可行，先登記再開辯論被拒（不送出）。辯論回程不能登記為席位。
- **訊息原文以 CAS 描述為準**：`record-seat` 與 gate 用送出當時的 CAS transport 描述驗證 `request`／`supplementN` 的雜湊；之後工作檔被改寫（CRLF、編輯器）不影響已送達席位，CAS 物件損毀仍一律拒絕。
- **CAS 只認該 run 自己的內容定址倉**：名為 `cas-v1` 的普通資料夾不再被當成 CAS 而擋下非研究派發。

## 邊界（誠實揭露）

產生端與 gate 在同一個本機信任域：它防的是錯配與誤用，不防同一 OS 帳號的惡意程序。子代理的唯讀仰賴 `cc-sh` 的 allowedTools，沒有獨立沙箱。Web 席位的模型名是席位自報，只有 family 由渠道決定。
