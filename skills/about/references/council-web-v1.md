# 網頁席位契約 sle-council-web/v1

ChatGPT「SLE Council Reviewer」外掛與 `scripts/chatgpt_seat.py` 之間的線上契約（wire contract）。**這份是 SLE 側的唯一正本**；外掛在每次派發時從 `sle_sha` 指定的版本動態讀它，不另存第二份業務規則。`chatgpt_seat.py` 的 `ECHO`／`REQUIRED` 常數與本檔逐欄對應，自檢會比對，改一邊沒改另一邊會紅。流程與降級見 [council.md](council.md)「第三席」一節。

## 請求（主代理 → 席位）

首行 `SLE_COUNCIL_REQUEST`，其後一個 JSON 物件，欄位如下；之後可附非契約的補充資料與 `.rsx` 機械清單（drift-hunt）。

| 欄位 | 說明 |
|---|---|
| `protocol` | 固定 `sle-council-web/v1` |
| `dispatch_id` | 唯一、不可重用 |
| `command` | `review`／`drift_hunt`／`muse` |
| `target_repo` | 被審 GitHub 倉庫 `owner/name` |
| `head_sha` | 40 位完整 SHA，必須已推送 |
| `base_sha` | 比較基準 SHA；無則 null |
| `sle_repo`、`sle_sha` | 契約來源倉庫與固定 SHA；審 SLE 自己時與 head 分開揭露 |
| `mission`、`task`、`stage`、`change`、`round`、`focus` | 使命、任務、階段、change 名、輪次、關注方向（不設限） |
| `authorized_repos` | 額外授權讀取的倉庫與各自 SHA |
| `phase` | `independent`（預設）或 `cross_review` |
| `prior_response_id` | 同派發續審時關聯前一則回覆 |

補證與交叉辯論用 `SLE_COUNCIL_SUPPLEMENT`，同 `dispatch_id`、同 SHA；head 或契約 SHA 變了一律新 `dispatch_id`。

## 回程（席位 → 主代理）

單一 fenced JSON 區塊，不得有註解、尾逗號或重複區塊。身分欄位原值回顯：`protocol`、`dispatch_id`、`command`、`target_repo`、`base_sha`、`head_sha`、`sle_repo`、`sle_sha`、`phase`；其餘欄位：

| 欄位 | 說明 |
|---|---|
| `status` | `COMPLETE`／`NEED_EVIDENCE`／`INCOMPLETE`；只代表席位做完與否，不代表放行 |
| `reviewer` | `host`、`model`（自報）、`independence` |
| `contracts_read` | 實際讀取的契約（repo、sha、path）；COMPLETE 不得為空 |
| `coverage` | `checked`（COMPLETE 不得為空）、`not_checked`、`limitations` |
| `evidence_requests` | NEED_EVIDENCE 時必填，列出要什麼與為什麼 |
| `report_markdown` | 完整繁體中文報告 |
| `score`、`verdict` | review 的 COMPLETE 必須有 0–10 的 `score`；drift_hunt／muse 為 null |
| `findings` | 已核實發現；每條有 `title`、`evidence`（單一物件，或一條 finding 多處證據時為物件陣列；每個物件有 repo、sha、path，Critical／Major 另要 `lines`），每個 `evidence.sha` 必須是本次請求鎖定的 SHA |
| `strategic_findings` | drift_hunt 的高層漂移（使命、架構、策略、研究方向、證據層級）；COMPLETE 必須是 list |

muse 的假說、替代方案等其他欄位不在驗證範圍，原樣經 `extra_fields` 交給主代理。

## caller 側的驗證（chatgpt_seat.py 負責，不信席位自報）

回程不合格＝`INVALID`，不進 verdict：沒有或有重複的合法 JSON 區塊、`dispatch_id` 不符（串錯對話或過期回覆）、身分欄位回顯不符、`status` 不合法、COMPLETE 卻沒有契約證明與覆蓋範圍、finding 的證據不完整或指向未鎖定的 SHA、review 的 `score`≥7 卻列了 Critical。完成與否、補證次數上限（2）、期限與重複回覆都由 caller 判斷，席位只負責回報。
