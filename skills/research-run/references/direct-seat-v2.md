# v2 帳：direct seat 流程與信任邊界

v2 帳（`check_goal_ledger.py start --ledger-schema v2`）的席位用 direct seat 計入：子代理與 Web 席都能直接計席，不必先派一個已知耗盡的 CLI 去湊失敗紀錄。

## 流程

1. `direct_seat.py admit --cwd <專案根> --run-id R --policy-digest D --profile school-agent --profile chatgpt-web …`：依登記表做非推論探測，只把探測過的 profile 寫進 admission 合格清單（`start --admission-artifact` 用它）。
2. 獨立子代理：`direct_seat.py run --cwd … --run <帳本目錄> --profile school-agent --kind muse|review|drift --stage design|conclusion|close --prompt-file P --evidence F…`。真的跑一次獨立進程（學校 LLM `cc-sh -p`，唯讀工具）；prompt 會被強制附上「報告尾端必須有結構化 findings JSON」；finding 只從報告本身解析，沒有任何旗標可宣告「沒有 finding」。
3. Web 回程：`direct_seat.py from-log --profile chatgpt-web|gemini-web --dispatch-id ID --kind … --report <回程原文> --evidence F…`。派發時要帶 `--policy-run-id <帳本 run-id>`；`--evidence` 必須是派發當時送出的檔（state 記有 `input_digests`）；只轉 status=ok、outcome=COMPLETE 的來源列。
4. `check_goal_ledger.py record-seat --run <帳本目錄> --artifact <路徑>` 登記。第二關（stage=conclusion，只收 review）與第三關（stage=close，只收 drift）的因果 parent 由產生端依帳本的 freeze／conclusion 事件自動帶上。

`freeze` 前自動檢查第一關三類（muse／review／drift）各要有 2 個合格且**不同模型家族**的席位，不足就拒絕凍結（先補席，不要先凍結）。最低放行配置＝1 個獨立子代理＋1 個異質 Web 席。

## 產生端與 gate 分別守什麼

- 席位身分（seat_id／source／model_family）只來自 `check_goal_ledger.SEAT_PROFILES` 登記表；gate 也只承認登記表內、且 admission 以 runtime_attested 宣告的 (source, model_family)。新增宿主或模型來源在登記表加一列。
- 子代理實際回報的模型必須在 profile 的允許清單內，否則整個拒絕。
- `from-log` 核對：來源列 source 與 profile 一致、`policy_run_id` 等於帳本 run_id、發生在 run 開始之後、`--report` 是**來源列那個 reply_id** 的回程原文（同一派發的其他回程不算）、證據雜湊與派發當時送出的一致、model 不是占位值、非接續對話才算盲審。
- finding 一律從報告解析（頂層 `findings`＝單 command、`analysis.findings`＝Gemini、`results.*.findings`＝合併派發；fence 語言標記不分大小寫、無 fence 的 JSON 也收）；找不到結構化 findings 或有未知 severity 就整個拒絕。Critical／Major／Blocking 視為未解 blocking finding，gate 會擋。
- gate 不信任產生端寫的 `unresolved_blocking_findings`：`_v2_seat_problems` 另外用同一支 `parse_report_findings` 直接重解析報告原文，解析不了或含 Critical／Major／Blocking 就擋（第二道，與產生端宣告無關）。
- 盲審曝光（`prior_seat_exposure`）：prompt、request、證據檔裡出現已登記席位報告的路徑、檔名、sha256，或報告內文的長句（≥40 字），都算已接觸他席結果。
- 產生前先查同 run 的 Council 硬煞車；本 run 開始後出現的**未綁 run** 的硬煞車列也視為有（派發時漏帶 `--policy-run-id` 的後果）。

## 邊界（誠實揭露）

產生端與 gate 在同一個本機信任域：它防的是錯配與誤用，不防同一 OS 帳號的惡意程序。子代理的唯讀仰賴 `cc-sh` 的 allowedTools，沒有獨立沙箱。Web 席位的模型名是席位自報，只有 family 由渠道決定。
