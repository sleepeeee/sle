# 研究派席操作

## 研究派發

確認核准的新任務確實採 Trust 才用 `sle_policy.py lock --cwd <專案根> --run-id <任務識別> --host <codex|claude|agy> --set governance.mode=trust`。`direct_seat.py` 使用 `--cwd <專案根> --run <專案根>/.rsx/run/<本批鎖識別>`。首批用原 Goal 名，其後同層加 `-b2`、`-b3`，已建立的任務沿用其原位置。按本關傳 `--profile`、`--stage design|conclusion|close`、`--kind muse|review|drift` 和 `--evidence`。派發用封存前的 `--prompt-file`，`--round` 取原命題的實際輪號。多題用原 `--unit`，證據須能識別命題。改寫、換檔或換輪不重置預算，科學上是否同題由主代理核對。

交給研究者時在同一處列出原題、各席受審版本、可開啟的原話與證據，引用原話說明哪些分歧或缺口會影響採認。由主代理核實實讀、獨立性、論證及放行。區分同一家族的不同對話，揭露同源，必要席不能替換。勿把其他席的回覆帶入盲審提示。

- CLI 或學校席用 `run`，直接讀原話。宿主預約時已計輪，收回原件不另扣；授權不明先留原話。
- 宿主即將派席才做 `preflight`，只把 `reviewer_prompt` 內容交給全新獨立子代理。主代理對照宿主實際派件與回程事件核實發話者、時序和原文，以同一 `--dispatch-id`、實際身分及原報告用 `from-host-agent` 保存對帳。手填模型、檔名或修改時間不能證明來源。多席的 `--seat-index` 各自沿用預檢序號（1 至原訂席數，預設 1），預檢成功即保留送出權，不能換序號補送或據此認定獨立。
- Web 依 [Council](../../about/references/council.md) 核實分享許可與快照，直接用 `web-dispatch` 一次完成預檢與派送，勿先占用同一編號。仍傳原研究階段與動作，由工具將設計映射到 plan，結論與收尾漂移映射到 ship，發想仍用 muse。漂移附 `--inventory-file`，契約庫另置時帶 `--sle-repo-dir`。用 `web_seat.py <席位> collect --cwd <專案根> --dispatch-id <原編號>` 取得原件路徑，直接讀取。查 `status` 對照原編號、階段、輪次與已收件數。回件數包含未採認的原話。研究封存清單按派件與補件列傳輸名、可核對的原名和版本，不能證明送達或實讀。工程另查原派件及輸入摘要。pending 可能已有部分原話，先查原件。送達不明不換號重派，收尾前確認沒有未決操作。

`finished_unrecorded` 配 `not-parsed` 只表示沒抽取結構化意見。原文與授權齊備時直接閱讀，不補格式、不重派、不自動計席。恢復時從原派遣查報告與封存版，比對現行版本。缺件、版本不符、授權撤銷或時序不明要列明檔名、原件及未決影響。限流無完整報告不計席。

## 選配網頁失敗

Trust 研究分開核對原派遣是否送達、缺少幾個合格獨立席。依[研究派席順序](research-seats.md#席數與順序)獨立派發 CLI，保留已完成席。CLI 確實失效時依授權用全新獨立宿主子代理補缺，全部失效也可逐席補足。選配網頁仍在等待或有備援可派，都不延後這些工作。具名必要席、硬停與撤權依原規則處理。

1. 建立分頁時確認額滿會回 `web_page_budget_exhausted` 和 `not_sent`，直接重查派席計畫。不要關閉其他人的分頁。單憑舊錯誤文字不能推定未送。
2. `SENT` 伴隨 `send_unconfirmed` 時，立即用原編號收件。Gemini Trust 原對話無法定位時，讓 `web_seat.py gemini_web collect --cwd <專案根> --dispatch-id <原編號> --until-deadline` 與獨立工作並行。它會在原期限正式回收，中斷可沿用同一指令；久候時會提前回 `INSPECT`，這時照 [council.md](../../about/references/council.md)「預期外就開瀏覽器看」與結果的 `action` 處理（有 `reply_file` 讀存檔原文並修本機結清，否則開原對話看實況），再依本頁處理，不得重送原席。一般待答繼續正常收件。`status` 的 `collect_due` 或監看的 `COLLECT_DUE` 提醒主持者立即正常收件，讀狀態不會自動結清。
3. 已回收為 `UNAVAILABLE / timeout` 且沒有回覆時，核對 `status` 或 `dispatch-plan` 的 `research_recovery`。若為 `reconcile_original`，先對帳。若為 `replan_missing_seat`，按原 run、宿主和階段重取 `dispatch-plan`，只補同題、同版、同輪的缺席。網頁備援只適用於網頁派遣。獨立席已足額時不為補數重派。計畫只是候選，仍須實際派遣及核對回覆。工作代理或既有回覆不得重複計席。
4. 原鎖的 `send_uncertain` 繼續禁止原席重送。不同來源補位不需先放棄原件，不退額度、不新增輪次。找回遲到原件時保留異議，不能重複計席。仍有未決操作不可交接或聲稱已結清。缺席只暫停相依決策，不能據此判定整個 Goal 受阻。

## 中斷與交接

- 恢復沿用原鎖識別及 `--reuse`，舊派發和補件依送出時的契約。先按派發 ID 查原服務與回程。CLI 用 `wait_council.py --status-only`，Web 用原席 `status`／`collect`，必要時查[舊案與異常](../../about/references/council-web-ops.md#舊案與異常)。未決、送達未知或主持權不明時不退額度、不重送、不宣告關閉。修正與接續依[回程判讀](../../about/references/policy.md#trust-回程判讀)。已結清但失效的席位按原政策另派，保留前次操作與剩餘預算。
- 已確認無在途且獲准永久放棄無法核實的操作才用 `check_goal_ledger.py abandon-effect --run <原批目錄> --dispatch-id <原編號> --actor <操作者> --reason <依據>`，補件另帶 `--effect-id`。不重送、不採計、不退額度，也不放行缺席的研究。獨立工作可續。
- Trust 續批若需要另鎖，依[政策建鎖範例](../../about/references/policy.md)指定接手宿主、新批識別及 `--task-id <首次鎖識別>`，保留首次時間及政策。另鎖時，由原主持者停送、對帳並和接手者核對同一份工作紀錄後，執行 `direct_seat.py handoff --run <原目錄> --to-run <新目錄> --work-log <原件> --sha256 <雙方已核對摘要>`。成功才交接，前任失去送件權。此步驗證共用紀錄版本，不證明人的身分或授權。
