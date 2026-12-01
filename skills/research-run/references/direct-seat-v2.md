# v2 帳：direct seat 流程與信任邊界

適用 `check_goal_ledger.py start --ledger-schema v2`。子代理與 Web 席都能直接計席，不必先派一個已知耗盡的 CLI 去湊失敗紀錄。舊 v1 帳語意不變，仍照 SKILL 的補位規則。

## 流程

1. `direct_seat.py admit --cwd <專案> --run-id R --policy-digest <sha256> --profile school-agent --profile chatgpt-web …`：非推論探測（不花模型額度），只把探測過的 profile 寫進 admission 合格清單；`start --admission-artifact` 用它。
2. 獨立子代理：`direct_seat.py run --cwd <專案> --run <帳本目錄> --profile school-agent --kind muse|review|drift --stage design|conclusion|close --prompt-file P.md --evidence F…`。真的跑一次獨立進程（學校 LLM `cc-sh -p`，唯讀工具）。
3. Web 回程：`direct_seat.py from-log --cwd <專案> --run <帳本目錄> --profile chatgpt-web|gemini-web --dispatch-id ID --kind … --stage … --report <回程原文檔>`。派發時要帶 `--policy-run-id <帳本 run-id>`。
4. `check_goal_ledger.py record-seat --run <帳本目錄> --artifact <路徑>` 登記。第二關（conclusion，只收 review）與第三關（close，只收 drift）的因果 parent 由產生端依帳本的 freeze／conclusion 事件自動帶上。

`freeze` 前自動檢查第一關三類（muse／review／drift）各要有 2 個合格且**不同模型家族**的席位，不足就拒絕凍結（先補席，不要先凍結）。最低放行配置＝1 個獨立子代理＋1 個異質 Web 席。

## 信任邊界（為什麼這樣設計）

- 席位身分（seat_id／source／model_family）只能來自登記表 `check_goal_ledger.SEAT_PROFILES`，沒有旗標可自填；gate 也只承認登記表內的 (source, model_family)，且必須在 admission 合格清單內。
- findings 只來自實際報告：`run` 要求子代理報告末尾附 findings JSON 區塊，`from-log` 解析回程 JSON（頂層、`results.*`、`analysis` 任何位置的 `findings`）；解析不了或沒有 findings 欄位就拒絕（未知不等於沒有 blocker）；未知 severity 一律算阻塞。
- `from-log` 只轉 status=ok、outcome=COMPLETE 的來源列，並核對：來源列 source 與登記表一致、`policy_run_id` 等於帳本 run-id、發生在 run 開始之後、報告原文 sha256 等於該來源列 `reply_id` 對應的那一則回程（同派發的其他回程不行）、證據 manifest 取自派發當下記在 state 的 `evidence_manifest`（舊派發沒有就不轉）、非接續對話。
- 盲審：證據檔或 prompt 含他席報告的路徑、sha256 或特徵行（複製貼上也算）就標接觸；gate 擋接觸過的席位。
- 同 run 有硬煞車（Council log）或階段／kind 不符時，產生端不產生憑據。
- 限制：產生端與 gate 在同一個本機信任域，防的是錯配與誤用，不防同一 OS 帳號的惡意程序；子代理的唯讀靠 `cc-sh` 的工具限制，沒有獨立沙箱；沒綁 run 的 Council 列查不到硬煞車（派發要帶 `--policy-run-id`）。
