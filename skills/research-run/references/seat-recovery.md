# 研究席位中斷與交接

- 恢復沿用原鎖識別及 `--reuse`，舊派發和補件依送出時的契約。先按派發 ID 查原服務與回程。CLI 用 `wait_council.py --status-only`，Web 用原席 `status`／`collect`，必要時查[舊案與異常](../../about/references/council-web-ops.md#舊案與異常)。未決、送達未知或主持權不明時不退額度、不重送、不宣告關閉。只在確知未送且政策允許時原樣重試。已結清但失效的席位按原政策另派，保留前次操作與剩餘預算。
- 已確認無在途且獲准永久放棄無法核實的操作才用 `check_goal_ledger.py abandon-effect --run <原批目錄> --dispatch-id <原編號> --actor <操作者> --reason <依據>`，補件另帶 `--effect-id`。不重送、不採計、不退額度，也不放行缺席的研究。獨立工作可續。
- Trust 續批若需要另鎖，使用新批識別及 `--task-id <首次鎖識別>`，保留首次時間及政策。另鎖時，由原主持者停送、對帳並和接手者核對同一份工作紀錄後，執行 `direct_seat.py handoff --run <原目錄> --to-run <新目錄> --work-log <原件> --sha256 <雙方已核對摘要>`。成功才交接，前任失去送件權。此步驗證共用紀錄版本，不證明人的身分或授權。
