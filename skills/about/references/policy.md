# SLE 政策（唯一入口）

可調行為以 `scripts/sle_policy.py` 解析結果為準。改偏好用設定，不在技能或宿主重抄預設值。

## 層級（後蓋前，逐鍵合併）

| 層 | 檔案 | 誰改 |
|---|---|---|
| defaults | `scripts/sle_policy_defaults.json` | 隨 plugin 發布；改預設要走 spec＋bump |
| global | `~/.sle/policy.json`（`SLE_POLICY_GLOBAL` 可換路徑） | 使用者；外掛更新不碰 |
| project | `<專案根>/.rsx/policy.json` | 專案；專案根＝`--cwd` 往上找到 `.rsx` 或 `openspec` |
| run | `--set key=JSON`（可重複）／`SLE_POLICY_SET` | 單次；不落檔 |

## 治理與接續

- 新任務用 `governance.mode`，依單次、專案、全域、公開預設 `guarded` 取最優先者，可選 `trust`。以 `explain governance.mode` 查設定來源。治理決定如何舉證，不增加自主權、費用或外送授權。活動任務每次提交都與現行明示限制取交集，包括未同意、停用、必要席與自訂後端清單。全域未同意也不能以專案許可覆蓋。
- 開始與恢復先對照原工作紀錄、首次任務鎖與在途操作。沿用原模式，舊鎖及歷史帳本維持 Guarded；缺帳不推定 Trust。鎖損壞、識別衝突或版本不相容，暫停受影響操作，不重鎖解套。
- 只有使用者明示才可在交接點切換。先停止舊主持者發送，核實無未決操作、原批已收尾且新端相容，再於下一批啟用。原紀錄保留授權、工時、席次、預算、判準版本、證據與資格。換宿主、改名、換派發 ID 不得重置或追溯改判。
- 新派發、重試與補件取原許可和當前許可交集；候鎖後及交給傳輸端前重驗主持權、同意、席位、階段、備援登記、額度與資源。撤權或停用不可冒充故障。已送回程可收取，完成時另驗授權與資格才計席；既有有效回程保留。未決或送達未知時先對帳，禁止換 ID 重送同席。Trust 研究的[跨來源補位](../../research-run/references/seat-recovery.md#選配網頁失敗)不會解除原席限制。

`dogfood` 的 `--cwd` 鐵則照 AGENTS.md：政策檔與鎖落在 `--cwd` 的專案根，不是 plugin 本體。

## Trust 回程判讀

Trust 的工程與研究由主持者調度。先讀問題、證據和各席原話。工具提供可驗事實，主持者判斷下一步。沿用同一工作紀錄，不為例行調整填表。Guarded 依原契約。

- **有回覆**。用原對話、時間、來源、題目及附件版本互證。缺編號或格式不整齊仍可唯一對應時，核實完成時授權、獨立性、實讀範圍及判斷依據。派送和收件時皆允許，仍無法排除期間撤權。發現權限變動時查原始時序，撤權前合法完成者保留，撤權後完成或先後不明只留原件。合併派發分項判讀，同一來源只算一席。工程交接保留足以回查的理由與缺口。中斷時對照原件接續，別重送。不要為了格式重送、補問或請使用者決定。解析失敗不表示沒有發現。Gemini 網頁席整則沒有實質判斷的拒答，判法與重派限制見 [council.md](council.md)「Gemini 網頁席出問題」。
- **研究判讀**。主代理對照當輪問題、原始證據與全文，分清讀過哪些材料、檢驗了哪些說法、提出什麼反例，以及是否確實同意這一版主張。收件、沉默或含糊其詞都不代表同意。只審部分就只算該部分。把影響判斷的理由、處置與未決問題留在既有研究成果，無須逐席填表或另寫採認紀錄。
- **有缺口**。保留能核實的建議與反例。明示矛盾、只讀部分、未完成或未經授權的內容不能補成通過。必要項目不足才在原預算內補問或依原政策補位。非必要項目缺失不擋其他工作。不得換席洗掉反對意見、把同一回覆重複計席或代替發布放行。
- **沒收到**。在原授權內自行修正路徑、輸入、附件與工具用法。收件回 `INSPECT` 或等待明顯超過預期時，照 [council.md](council.md)「預期外就開瀏覽器看」與結果的 `action` 處理（有 `reply_file` 讀存檔原文，否則開對話看實況），不要只重複收件。確知未送，按原輪和重試限制接續，別因一般操作失誤停其他席、改算補位或要求使用者裁決。識別用於對帳，換號不能消除歷史。送達未知、原件互相矛盾或有未決補件，先查原派發，只停相依操作。確認已結束仍無可用結果再依政策處理。Gemini 網頁席的模式不可用、拒答等問題，可由呼叫端依 [council.md](council.md)「Gemini 網頁席出問題」換模式修復。永久放棄、越權、加費或不可逆操作依原授權規則處置。

## 常用命令（輸出皆 JSON；無效政策退出碼 2，不默默忽略）

```
python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_policy.py show|get <key>|explain <key> --cwd <cwd>
python .../sle_policy.py set <key> <JSON> --scope global|project [--cwd <cwd>]   # 寫入前驗證整份生效政策
python .../sle_policy.py unset <key> --scope ...      restore --scope ...（回上一版）   wizard --scope ...（互動）
python .../sle_policy.py validate|migrate --cwd <cwd>
python .../sle_policy.py lock --cwd <cwd> --host <目前宿主> --run-id <本輪> [--task-id <首次任務鎖ID>] [--reuse]
python .../sle_policy.py dispatch-plan --stage plan|ship|review|drift_hunt|muse --host claude|codex|gemini|agy --cwd <cwd> [--run-id <id>]   # --host 必填，輸出排除主駕駛同源臂（不自審）
python .../sle_policy.py git-check --action commit|push|archive [--gates-passed] [--purpose snapshot|release] --cwd <cwd>   # 回 allow／ask_user（ask_user=true 才可問使用者）；push 必帶 --purpose；snapshot＝未放行的審查快照，受 git.push_review_snapshots 約束
```

## 技能怎麼用

- 派審查席前跑 `dispatch-plan`（完整派發順序只寫在 [council.md](council.md)「派發卡」），照輸出的 `web`（網頁席位與命令形態）、`cli`、`order`、`max_rounds`、`fallback` 做；技能不自己判斷「預設派不派」。
- **降級階梯 `fallback_ladder`**：`dispatch-plan` 輸出失效席位的補位來源，依序試。`consent.cli_fallback` 不是 `allow` 就不列補位來源。空清單只表示目前無可派的降級來源。研究按[研究持續原則](../../research-run/SKILL.md#研究持續原則)排障並續做獨立工作。`host-subagent`（宿主子代理）是各宿主的基本能力；其他項目只來自使用者在 `council.fallback.custom_backends` 登記的自備後端（如 `school-agent`），沒登記的不探測、不呼叫。補位只補回失效的席位，不降低已鎖定的席數。
- **研究派席**以 [共用研究順序](../../research-run/references/research-seats.md) 核對。一般 `fallback_ladder` 不授予研究資格。已鎖定的 `dispatch-plan` 遇到資源限制時可附 `research_continuity`，供研究主持者安排排障和獨立工作，不更改派遣權或 Goal 狀態。
- **單一訂閱保底**：沒有啟用的對等 CLI 且沒有可直派的網頁席時，選配網頁狀態未知不阻擋宿主保底。具名必要席及硬停優先。符合保底時 `dispatch-plan` 回 `dispatch_status: subagent-only` 與 `baseline_seat`（`origin: same-host`、`heterogeneous: false`）：派一個同源獨立子代理審查，結論與帳本照實標「同源」。子代理能力明確不可用才維持暫停，不偽造席位、不拿主代理自審冒充。
- `--host` 負責排除同源 CLI。CLI 保留 `--subagent-available`／`--no-subagent-available` 向下相容；這些舊式旗標只記錄呼叫端聲明，不構成觀測。沒有新鮮、同 run 的 host receipt 時，正向聲明仍回 `fallback: unknown` 與 `HOST_TOOL_PROBE` typed action（恢復鏈只在 [council.md](council.md)「INVALID／逾時後…」段）；明確 `--no-subagent-available` 則優先停用該 fallback 並回 `DECLARED_UNAVAILABLE`，但不冒充新鮮 host receipt。host receipt 僅證明當下工具清冊，不能單獨證明席位資格。
- commit／push／archive 前跑 `git-check`；`allow:false` 且 `ask_user:true`（政策 ask）就問使用者，同意才做（只限這一次）；其他 `allow:false` 就不做。`hard_limits` 永遠適用（強推、改寫歷史、刪遠端分支、提交範圍外檔案或秘密、繞過 review／release land／科研放行要求（含 Guarded 研究帳本）、未授權遠端），**不是政策鍵，任何層都放寬不了**。
- 首輪 `lock`，續輪在新 `--run-id` 加 `--task-id` 引用首次鎖，同輪重試只用原 ID 加 `--reuse`。舊鎖按原識別續用。鎖位於 `.rsx/run/policy/<id>.json`，保留來源與 sha，回報與 log 引用原 sha。鎖定模型偏好與輪次，不覆蓋即時限制。Git 始終看即時政策。
- 看實際生效值與來源：`explain <key>`；看哪些鍵由程式機械強制：`enforced`。

## 機械強制到哪裡（誠實揭露）

- `governance.mode` 由 `sle_policy.py lock` 固定，續輪沿用首次鎖。研究入口核對任務身分與原帳，舊帳和既有 Guarded 義務不能改綁 Trust。Trust 的原件是否足以支持科研結論仍須語意核對。
- 有鎖的派發取原鎖與當前許可的交集。任一端停用席位、關閉該階段或不允許所需操作，另一端都不能放行。未鎖定的操作依當次生效政策核對。
  - `consent.web_transfer` 須為 `allow` 才能發出網頁請求或補件。撤權後仍可收回原件，正式計席另核對完成時的許可。
  - `consent.cli_fallback` 未同意時，`fallback_ladder` 不列補位來源。研究席位順序檢查在 CLI 失效且沒有可派 CLI 時要求雙方同意降級。原先停用 CLI 時，宿主原生席補足席次不因此視為降級。
  - `council.fallback.custom_backends` 限雙方都登記的自備後端。`direct_seat.py` 在准入及研究補位時核對，呼叫學校代理前再查現行登記。

- `dispatch-plan`：每次即時觀測 Codex/Gemini CLI quota、ChatGPT/Gemini Web bridge，以及同一 `--run-id` 的本輪 CLI failure／PAUSE 記錄；quota/bridge 探測錯誤保留 `unknown`。派發依 `dispatch-plan.order`。兩個網頁席都設為 `split` 且符合派發條件時可並行等回覆。先確認首席已送達再送另一席，送達不明先對帳。Web 與 CLI 各自降級。設為 `fallback` 的備援網頁席只在主席 bridge 明確 unavailable、或同 run、同階段命令的主席最新結清結果是 UNAVAILABLE（送出後失敗、Gemini 建立分頁時確認額滿，或全部候選模式都不可用（含付費解鎖對話框、呼叫端明確要求的強度不支援）。選單逾時、強度無法核對、其他 `not_sent`、設定檔錯誤、cross_review 失敗不算，後續成功即清除；ENV_ERROR／RESULT_LOST 不寫 log 列，目前偵測不到），且備援席 bridge ready 時列入（`fallback_reasons`），同時把該主席移出可派清單；CLI 耗盡或失敗只進 `cli_degraded`、不牽動 Web；每個非自審 CLI 臂都明確失效且沒有重試次數時回 `fallback-only`，交給降級階梯。Codex／Gemini 的 unknown 是探測失敗，不列入計畫；Claude 臂天生沒有非推論探測，unknown 列入計畫、派發即探測，所以三種主代理都派得到另外兩家（`council.py` 直接派發用同一規則），失敗留下的 log 成為下一輪的 recent failure。CLI 派發途中失敗後的重跑與停止規則照 council.md「派發卡」第 1 點（同一 `--run-id` 重跑更新 `cli_degraded` 與補位）。派發端再即時重驗，觀測與觸發原因會存進 fallback 派發 state／Council log。
- `web_seat.py dispatch`：必須帶 `--policy-stage <階段>`；fallback／required Web 席另必須帶 `--policy-host` 與同輪 `--policy-run-id`，即時資源觀測需符合 schema、新鮮度及 host／stage／policy SHA／run-id。CLI `council.py` 一律帶 `--policy-host`；它用同一份 host-aware `dispatch-plan` 檢查 CLI 席位、階段與命令矩陣、資源狀態及 required Web 停止條件。不符回 `policy_denied`（exit 4）；同 run 硬煞車另依 council.md 的三類拒絕分流。`review`／`drift_hunt` 階段不可設 `merged`（合併派發只屬於 plan／ship）。入口解析使用 argparse（`--flag=value`、縮寫都擋得住）。
- `council.py`：派 CLI 臂前依政策檢查席位啟閉與階段 dispatch=off（`--policy-stage` 沒給就以 `--command` 當階段），不符分三類拒絕（exit 2／exit 3 記 `unavailable`／`EXIT_PAUSE` 記 `gate_paused`，區分與重試上限 `CLI_RETRY_LIMIT`＝2 見 council.md「CLI 派發前的政策閘門」）；`[POLICY-DENIED]`；`--cwd`／`--policy-run-id` 在載入前預掃，模型表讀鎖定值或專案層；`--self-check` 一律用隔離預設政策。
- `bypass_review_release_land_or_ledger` 在兩模式都禁止繞過審查、發布與科研放行。Guarded 必驗原帳，Trust 核對原件，不得補造機械 PASS。
- `sle_policy.py` 所有寫入（lock／set／unset／restore／migrate）最後都經 `_guard_dest` 拒絕落在 plugin 本體內的目的檔（含 `SLE_POLICY_GLOBAL` 指過去）。
- 已知限制：merged 階段允許單項 `review`／`drift_hunt` 補派（缺項重派），`web_seat.py` 不驗前次派發狀態，「確實是缺項」屬技能層規則；`policy_sha`（及有鎖時的 `policy_run_id`）會寫進 CLI 臂 log 與網頁席位 dispatch state／dispatch 起始列，後續的 collect／supplement 列沿用 state 裡的值。
- `council_arms.py`：模型、思考強度、額度門檻、備援讀 `council.models`（含專案層）。
- **審查輪數的唯一語意**（plan、ship、research-run、自身改造、有沒有開 change 都一樣）：設計／計畫審查最多 `max_rounds.plan`（3）輪，實作／成果審查最多 `max_rounds.ship`（2）輪；是上限不是下限，全席 `PROCEED` 就停。Trust 研究依上方原文判讀認定同意，不要求席位回這個詞。
  - **看工作內容不看名稱**：要模型開放式挑錯、重新評估設計、研究主張、策略或成果有效性的呼叫，不論叫 review、drift-hunt、verifier、muse、delta review 或補充審查，都算在當前階段的某一輪裡。同一輪可以有多席，也可以有 review＋drift-hunt（drift-hunt 帶同一個 `--round`）。改名、重開 change／invocation、換代理角色、拆子題都不重置也不另計。
  - **不算一輪的**：補位、傳輸恢復、重試原席位（同席同輪最多 2 次）、核對既有 finding 是否照改、核對數字與原始輸出、跑測試、確定性漂移檢查（`drift_inventory.py`、grep、hash 比對）、機械驗收、v2 帳的 close-incomplete／successor-admit 收尾席（不放行任何主張）。審查回 `PAUSE`、`incomplete-verification`、`orphan_reap_failed` 是產物不完整，不得據以修正或當成 `PROCEED`。
  - **末輪收斂**。到上限就停止開放式挑錯。主代理逐項對照原反例、修正差異與驗收結果，判斷是否已修復、還缺什麼證據及哪些操作可繼續。版本改變要查差異，不能把舊判定移給新版，也不因改版重開整輪。修正若新增具體安全風險，僅請獨立人員核對該風險能否重現及防護是否有效，不重新評整案。不能排除的授權、資安、重送、預算或不可逆風險，只停相依操作。
  - **交付範圍**。保留原判與殘餘風險。修正驗收可結清原問題，不能替未審的新主張、缺失的研究資格或正式發布背書。研究證據不足只作探索性結果。整合與部署按目標環境的既有授權及發布要求分別判定。
  - **不必審的事**：低風險探索、文獻、既有資料分析、可逆小修與一般除錯不必啟動正式審查或開 change。
  - **加輪**：只認使用者手簽檔 `~/.sle/qualification/grants/rounds-<任意名>.json`，內容 `{"project": "<專案根絕對路徑>", "change": "<工作單位>", "phase": "plan|ship", "extra": <正整數>, "user_quote": "<使用者原話>"}`；同一句原話只算一次（數字不同取大的）；`project` 必須是絕對路徑。政策各層的 `max_rounds` 取最小值：任一層調低都生效、沒有一層能調高；`set` 調高會寫入但回 `warning` 說明不生效。`dispatch-plan` 的 `max_rounds` 不含加輪，加輪後以閘門回應為準。
  - **在途 Goal／change** 沿用已記的輪數；已超過上限的不再派實質審查，直接處置收尾；歷史輪數查不到就照實寫「無法核實」，不歸零也不補造。新帳只從 0.9.70 起記，舊輪數不會自動算進去，所以在途工作續派時 `--round` 要填實際的輪號（例如已審兩輪就從 3 起），程式才擋得準。
  - **程式強制範圍**（`sle_policy.check_round_budget`，帳在 `<專案根>/.rsx/run/review_rounds.jsonl`，讀判寫在同一把跨程序鎖裡）：`council.py`（拒絕 exit 2，帳壞 `EXIT_PAUSE`）、`web_seat.py dispatch`（`policy_denied` exit 4）、`direct_seat.py run／web-dispatch／from-host-agent`（`SystemExit` exit 1，訊息含 `[ROUND-CAP]`）派發或登記前檢查。
    - plan／ship 階段必須帶 `--change`；輪號超過上限，或同席同 command 同輪已派 2 次（合併派發 `review+drift_hunt` 拆成兩項各自計），就拒絕。
    - **輪號單向推進**：帳上已有該階段紀錄時，`--round` 只能是目前輪（帳上最大輪號，供同輪多席、補位、重試）或下一輪，倒退或跳號都拒絕，訊息寫出目前輪號。不帶 `--round` 就當目前輪（帳上沒紀錄則第 1 輪），所以第三關收尾 drift-hunt、muse 漏帶輪號會落在當前輪。帳上還沒紀錄時接受上限內任一輪號（在途工作填實際輪號用），大於 1 會在 stderr 警示。
    - **嘗試與審查分開計**。已登記後，只有可核實的提交前失敗才可由入口追加作廢列。缺狀態、讀取失敗、已送、送達未知或作廢前中斷均照計。
    - change 大小寫不分；帳上已有 ship 就不能再以 plan 派。帶了已有紀錄的 `--change` 時，review／drift_hunt／muse 有 ship 紀錄就算 ship、否則算 plan，換技能名繞不過。
    - 研究輪數：第一關（muse／review／drift）記 plan、第二關 review 與第三關收尾 drift 記 ship，工作單位＝`--run` 目錄；同一 run 多個命題各自計輪時加 `--unit <命題代號>`。關帳／後繼依賴席（closure）不計。
  - **仍靠模型遵守的範圍**（程式擋不到，照實列出）：
    - 不帶 `--change` 的獨立 review／muse，或第一次就用 review／drift_hunt 階段派一個新 change 名。
    - 換新 change 名或新 `--unit` 審同一件事。
    - 主代理直接開、沒經 `direct_seat.py from-host-agent` 登記的原生子代理。
    - 網頁席 `supplement` 的 `cross_review`（讓席位讀他席意見再評估）不經閘門。
    - 作廢會讓目前輪號退回；並行時另一個派發可能在作廢前被較高的目前輪號擋下，重試即可。
    - 知識目錄的 gitignore 過濾在 git 工作樹內查不到答案時改為不重建、不提示（失敗關閉）；宿主 hook 環境 PATH 沒有 git 就會一直靜默，程式擋不到、只靠 `kb_index.py check` 的說明。
    - 帳上還沒紀錄時第一次就填錯輪號（例如新工作直接填 3），之後只能停在那輪或往下，第 1、2 輪回不去；stderr 有警示。
    - 手簽檔的守門 hook（`pre_tool_use_qualification_guard`）只在 Claude Code 實測；Codex 指向同一份但未實測；AGY／Gemini 沒掛。任何宿主都擋不住 shell 重定向偽造，所以手簽檔防的是誤操作，不是蓄意偽造。
    - `--cwd` 指到沒有 `.rsx`／`openspec` 的目錄時，專案根會往上找到祖先，帳記到那裡。
    - 宿主原生子代理（`direct_seat.py from-host-agent`）是跑完才登記：閘門擋得住「登記成席」，擋不住已花掉的那次模型呼叫。
    - 閘門取原任務上限與即時各層限制的最小值，舊流程確無原鎖時用現行各層。中途調低會立刻變嚴。`dispatch-plan` 顯示的是解析後的值，兩者不同時以閘門為準。
- `enforced` 列出各程式實際檢查的範圍。其他順序與補位選擇由技能依 `dispatch-plan` 執行，Git 動作由技能先查 `git-check`。`consent.paid_resources` 沒有跨工具的扣費攔截，仍須逐項核對費用與授權。
- 不支援的組合會被拒絕並說明（例如 CLI 席位設 `merged`：只有網頁席位能合併派發；muse 沒有可合併的對象）。

## 宿主差異

政策檔與解析程式由三個 plugin 宿主（Claude Code、Codex、Antigravity）共用；`--host gemini` 指 council 的 gemini 審查後端，不是 plugin 宿主（Gemini CLI 宿主已於 2026-12-10 退役）。`--host` 只排除同源 CLI，不當作工具能力證據；只有新鮮 host-adapter receipt 才能把 subagent fallback 標為可用。未註冊或未觀測的宿主輸出 `unknown` 和 probe action，不能被採計為可用或不存在。plugin 載入方式與快取見 `RELEASE.md`。

## 預設值（改前先 `show` 看生效值，這裡不抄）

預設意圖：Gemini Web 優先，ChatGPT 備援，兩者皆非必要席。若只啟用 ChatGPT 或指定其必到，未明訂的 ChatGPT 派發沿用原形態。兩席都明訂待命時沿用舊約，只有 ChatGPT 看 CLI 降級。plan／ship 的 Gemini Web 分開派 review 與 drift_hunt，ChatGPT 補位時可合併。獨立 review／drift-hunt 只跑指定技能。muse 開新對話；同一 change 預設接續同一對話（延續審查不是盲審）；Git 預設是 commit／push 都先問（`ask`）；要自主就在自己的全域政策設 `auto`。網頁席位另需 `consent.web_transfer=allow` 才派；降級補位另需 `consent.cli_fallback=allow`。
