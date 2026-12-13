# 網頁席位操作細節（驗證保存、冷卻、接續、橋接限制）

> 從 [council.md](council.md)「網頁席位」節拆出的條件讀取檔：**只在用到下列項目時讀**。何時派、前置、派發指令、`outcome` 對照表、降級、收尾前 `status`、席位計數單位、單席重審、合併派發仍在 council.md；欄位契約只在 [council-web-v1.md](council-web-v1.md)。本檔各段是原文搬移，行為與數字不變。

## 舊案與異常

舊派發與補件沿用送出時的契約，依原請求封存辨識，缺新標記按舊約。核對 `.rsx/run/council/web/<派發編號>.json` 中 replies 或 reply_hashes 指向的原件、原問題、附件及同一對話的事件。生成未完、插話、舊答、來源或順序有疑義時只查原件，不重送、不重複計席。

Trust 研究已結清就讀原文。新派件有疑義時只用原對話收回，不重送。僅舊派件未結清且能唯一核實時，才用同席 `collect --cwd <專案> --dispatch-id <原編號> --confirm-reply <收件時的 reply_sha256>` 對帳。保留原解析狀態及失敗歷史，不呼叫供應者或補送橋接確認。中斷後用同一原件接續。

以下回顯、格式驗證及 `from-log` 登記依原契約適用，不套用到 [Trust 新研究](../../research-run/references/research-seats.md#trust-研究)。送達與授權限制仍適用。

## 驗證與資料保存

驗證與資料保存：只認 `dispatch_id` 相符、身分欄位回顯正確、引用都在授權的 (repo, SHA) 內且查得到（被審倉庫與本機有 git 的契約倉庫：path 必須是 blob、行號不得超過檔案行數；本機查不到的倉庫，回報的 `warnings` 帶 `refs_unverified:<數量>`，主代理不可把這些引用當成已核實）的合格回程（逐條規則只在 council-web-v1.md；合格只證明有結構、引用查得到，不證明席位真的讀懂，抽查仍是主代理的事）；回覆原文、終態、待 ack、待寫的 log 列**同一次存檔**，之後才寫 log、才向橋接 ack；任何一步被中斷，下次 `collect` 補寫 log、補 ack 並重播（log 以 `ts` 去重，所以補寫是冪等的）；`SLE_COUNCIL_TRACE=0` 時不留原文與 trace，只留 sha256（補 ack 時改重讀同一則並核對雜湊）。log 每列的 `ts` 與 CLI 臂同義＝派發時間（`ts + elapsed_s` ＝完成時間，研究帳本靠它），同派發各列的 `ts` 以微秒錯開避免被 `--merge-log` 去重吃掉；`started`／`finished_at` 另給明確時間。

## 暫時性橋接錯誤

**暫時性橋接錯誤**：ChatGPT 後端回 `http_429`／5xx、橋接逾時這類暫時性錯誤，`collect` 先回 `PENDING`（連續 3 次才記 `unavailable`）；已記 `unavailable` 的派發，回覆其實可能早就好了，用 `collect --retry` 重新收回。補證送出遇 429／5xx 同理回 `RETRY_LATER`，不終結（逾時、無輸出這類送出狀態未知的錯誤例外，回 `SENT`＋`send_unconfirmed`，見上表）；所有暫時性錯誤都會寫入冷卻檔並附 `retry_at`，`--retry` 先過冷卻、不重設期限。

## 交叉辯論

**舊契約交叉辯論**：獨立首輪回程固定（`COMPLETE`）之後才可進行，且只能開一次、不可倒退：`supplement --phase cross_review --evidence-file <對方席位的結論>`。辯論的 log 列記成 `cross_review_ok`／`cross_review_failed`，不算成第二筆席位成功；辯論的結果另存 `cross_final`，**首輪終態與 `status` 顯示都不被辯論失敗改寫**；辯論送不出去只回 `UNAVAILABLE`。補證送出途中被殺（意圖已落地、橋接回覆沒記下）時，重跑 `supplement` **預設視同已送出未確認**（橋接沒有以 `supplement_id` 去重，貿然重送會產生兩則補證）：先 `collect` 對帳。研究派發改由共用操作鎖判斷。未發出送出權（無 attempt、`reserved`、`not_sent`）才可證明沒送出、自動退回重來；已發出送出權就只能 `collect`，`--resend` 一律不再送。非研究派發沒有 authority，操作者確定沒送達才加 `--resend`。只有橋接在按下送出鈕之前就回報的結果（插話、`selector_missing`、`submit_not_enabled`、無 conv_url 的 429／5xx）算沒送出，其他一律未確認；Gemini 未確認也回 `SENT`＋`send_unconfirmed`。非研究派發的 `_presend` 會將更多錯誤歸為不可用，仍須核對有無送達，不能因錯誤碼直接重送。Gemini 改看 `_run_ego` 回傳的型別化失敗階段 `stage: pre_input`（ego 行程起不來、登入／人機驗證／UI 不可用、taskspace 或新對話確認失敗、`Input.insertText` 失敗）才算沒送出，逾時、ego 結束碼與未知例外一律未確認。研究初次送出由共用操作鎖認領。Trust 核對原任務 `task_digest` 及主持權。Guarded 核對預檢時的帳本前綴，後續 freeze／final-check／收尾會讓送出被拒（`UNAVAILABLE`＋`dispatch_reservation_refused`，沒呼叫 provider），其他席位的 direct-seat 追加不影響。自動結清須核對派發與補件身分。串錯或過期不能採用。缺 JSON 見下方⑤。補證收據寫進 Goal authority 失敗時，`collect` 回 `PENDING`（`goal_receipt_pending`），下次 `collect`（含 DUPLICATE／recovery 路徑）先冪等重送。研究派發的補證回程回顯 `supplement_id` 才是該補證的 receipt；沒有 receipt 的補證不能被登帳或結清。補證與辯論送出前若使用者在網頁插話，`supplement` 回 `HUMAN_INPUT`，讀過再帶 `--ack-human`；沒有明確送出就整個轉移退回、不計補證次數；送達未確認則視同已補證（次數、世代、期限都已轉移），直接 `collect` 對帳。補證回程必須回顯 `supplement_id`，不符判 `INVALID`。

**舊契約研究派發的送出邊界**：①Gemini `_run_ego` 只有「暫存模組寫不出、行程起不來」才標 `pre_input`；行程啟動後的任何狀況（含暫存目錄清理失敗）一律視同可能已送出，只能 `collect` 對帳；頁面輸入失敗的換頁重試只認 JS 自己證明「按 Enter 之前」失敗（`page_input_failed`），不再比對錯誤文字。②初次與補證的送出權（`claim_dispatch_send`／`claim_supplement_send`）在 Goal 鎖前後各重評一次 Council 硬煞車（與 `direct_seat._hard_pause` 同一推導），有就拒絕（`SendRefused: hard_pause`）；Council log 的寫入不在 Goal 鎖內，殘餘窗口是「一次讀取」的寬度，不是零。③確定沒送出（證據改變、reservation 或送出權被拒、輸入框前失敗）的研究派發，在同一次狀態轉換寫下 `not_sent` 終態列（事件 id＝`<dispatch_id>:not_sent`，冪等），之後任何 `collect`／`--give-up` 都會補寫缺的那一列；否則 `dispatch_start` 會被 owner 掃描永遠當成未結清。④`cross_review` 是獨立的補證效果：它的請求位元組與回程 receipt 自成一體、不進獨立席的證據封包，所以首輪回覆照常 `from-log`＋`record-seat`；先登記席位再開辯論會被 Goal 拒絕（reservation 已結清）而不是送出後卡死；辯論回程不是盲審席位，不能登記。⑤下述為原解析狀態。Trust 舊案可先走[原件核對](#舊案與異常)，不用等逾期。研究派發收到身分（dispatch_id＋補證世代）對不上的回覆，只留一份未驗證稽核紀錄、`collect` 回 `PENDING`，保持唯讀對帳開著，過了期限才判 `INVALID`；身分對得上但報告格式不合（Gemini 報告過短等）則先記送達 receipt 再判 `INVALID`。

## `RESULT_LOST` 與研究派發（已決定的取捨）

`RESULT_LOST` 時舊帳可能仍有 `ok`，不能據此引用未取得的結論。先查原件及收件狀態，確認已結清且合法可重派才按預算另開新對話；未決不得重送。新結論以實際取得且合格的回程為準。

## 查網頁席位有沒有真的交付

**核對交付**。從原派發狀態找對應版本的全文，依[回程判讀](policy.md#trust-回程判讀)逐項核實。檔案大小無法證明完整性。

## 讀取節流與冷卻

**讀取節流與冷卻**：網頁席位被 ChatGPT 限流（`http_429`）時，席位把「下次可讀時間」寫進橋接家目錄的冷卻檔（`~/.chatgpt-consult/sle-cooldown.chatgpt.json`；範圍＝一份橋接設定、一個帳號，跨專案、跨派發共用；`SLE_WEB_COOLDOWN_DIR` 可覆寫；要手動解除就刪這個檔）。冷卻中：`collect` 回 `PENDING`＋`reason=cooldown`＋`retry_at`，`supplement`／`dispatch` 回 `RETRY_LATER`（exit 3、什麼都沒送出也沒建立），都不碰橋接；純本地操作（ack、`--give-up`、已終結派發的查詢、有已存回覆的 `--replay`）不受影響；沒有已存回覆（`SLE_COUNCIL_TRACE=0`）的 `--replay` 要重讀橋接，會走冷卻與暫時性錯誤處理：回 `PENDING` 並記 `replay_pending`，下一次普通 `collect` 自動續播，只有讀到內容卻確定不符才回 `RESULT_LOST`；冷卻檔鎖被占住時回 `reason=cooldown_lock`，寫不進去時輸出 `warnings: ["cooldown_write_failed"]`。暫時性錯誤（429、5xx、逾時、無輸出）的退避＝`min(600s, 60s×2^(n-1))`×0.75–1.25 的隨機係數，進橋接前另預約 30 秒最小間隔。**冷卻優先、期限不延長**：冷卻中一律 `PENDING`，冷卻結束後那一次讀取才依逾期規則處理；`--retry` 保留原期限、冷卻中不重開。**排程建議**：兩次 `collect` 間隔至少 8 分鐘（`--wait-min` 預設已是 8，一次長等待），不要每幾分鐘輪詢；`status` 會列出 `read_stats` 與冷卻狀態，429 比例用 log 的 `reads`／`r429` 事後計算（2026-11-26 基準：66 次 read 中 12 次 429）。這些常數（60／600／30 秒）都是未驗證的暫定值。

## 接續同一個對話（`--continue-from`）

**接續同一個對話（`--continue-from`）**：同一個 change、同一個 target_repo 的後續輪（修完再審、再掃、`/sle:plan` 迴圈裡 drift-hunt 之後的 review）可以用 `dispatch --continue-from <前一個 dispatch_id>` 接續同一個 ChatGPT 對話，少開對話；`muse` 永不接續。席位在前一個派發的鎖之下檢查資格（命令限 review／drift_hunt／review+drift_hunt、前一個終態為 ok 且已收尾、有 `conv_url` 且橋接有 topic 綁定、無存活的孤兒橋接行程、無有效 successor、累計位元組未超限）；**任一不成立就自動退回開新對話並在 `warnings` 寫原因**，所以呼叫端可以放心帶。網頁上有使用者插話時回 `HUMAN_INPUT`（exit 2，什麼都沒送出）；納入後以**新的 dispatch_id** 重派並帶 `--ack-human`。已有後續派發的前一個派發不能再 `collect --retry` 或 `supplement`。**延續輪是「延續審查」**：ChatGPT 看過上一輪結論，不是盲審；算同一席、照常擋放行與記分，但主代理寫報告時必須明寫「這一席是延續審查（看過上一輪結論）」，且不得當作獨立證據；要同一版本的獨立意見就不帶 `--continue-from`、另開新對話。延續輪每一次回覆（含補證與辯論）都必須回顯 `continuation: true` 且 `reviewer.independence` 為 `continued-conversation`（見 `council-web-v1.md`）。對話上限只用累計位元組估計（暫定 600000，未驗證，不掃回覆文字找 context-full 字串）。`check_goal_ledger.py` 不區分延續輪與盲審輪。**共用對話不保證減少 429**：沒有資料比較開新對話與接續對話，節流才是主要槓桿。

## 橋接限制

**橋接限制**：橋接的 `threads.json`（綁定檔）寫入已加作業系統鎖，多個派發同時寫不會互蓋；但「父行程被強殺後，已經啟動的 ego-browser 子行程仍可能繼續執行」是橋接層本質限制，鎖釋放不等於上一個邏輯操作已結束——強殺後先 `collect` 對帳，不要假設上一則送出沒發生。SLE 把每次橋接呼叫的行程 pid 記在 `<id>.bridge`：`collect`（含 `--retry`）與 `supplement` 這類會呼叫橋接的操作，會先看上次留下的橋接行程還活不活，還活著就回 `BUSY`（`reason=orphan_bridge_still_running`，附 `holder_pid`；`holder_pid=-1` 表示橋接啟動中就被殺、pid 沒落地，30 分鐘內保守擋著），確認它結束再重跑；`status` 只讀本地狀態，不受影響；BUSY 時不會覆蓋或刪掉孤兒的標記。橋接的 `threads.json` 寫入採 patch 語意：每個操作只寫它自己改的欄位（`seen` 取聯集），在作業系統鎖內與最新紀錄合併，所以別的程序剛記下的 `last_done_id` 不會被舊快照蓋回；新對話綁定（含 `--rebind`）整筆取代、不繼承舊對話的紀錄；取鎖等不到 30 秒就失敗，不無鎖寫入；`done`／`read`／`send` 寫綁定時帶對話世代條件（`expect_conv`），對話已被改綁就拒絕寫入，舊操作污染不了新綁定；Windows 上讀檔與換檔互相被拒時短暫重試。若 `send` 已送出、卻因此沒能寫下 topic 綁定，橋接回 `error` 並帶 `conv_url`（`binding_not_saved`）：席位視同「送達未確認」，之後改用 `--conv <conv_url>` 讀取、ack 與補證（首讀帶 `--baseline-id <我方送出那則的 message_id>`，只把它之前的訊息當已讀，之後的使用者插話照常回 `HUMAN_INPUT`；送出未確認但綁定也寫不進去時同樣把 conv_url 交還），不會判死、不會留孤兒對話。
