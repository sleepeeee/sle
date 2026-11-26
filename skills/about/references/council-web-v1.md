# 網頁席位契約 sle-council-web/v1

ChatGPT「SLE Council Reviewer」外掛與 `scripts/chatgpt_seat.py` 之間的線上契約（wire contract）。**這份是 SLE 側的唯一正本**；外掛在每次派發時從 `sle_sha` 指定的版本動態讀它，不另存第二份業務規則。`chatgpt_seat.py` 的 `ECHO`／`REQUIRED` 常數與本檔逐欄對應，自檢會做欄位存在性檢查（語意由它的突變測試守）。流程與降級見 [council.md](council.md)「第三席」一節。

## 請求（主代理 → 席位）

首行 `SLE_COUNCIL_REQUEST`，其後一個 JSON 物件，欄位如下；之後可附非契約的補充資料、`.rsx` 機械清單（drift-hunt，整檔以附件上傳）與其他原始證據附件。

| 欄位 | 說明 |
|---|---|
| `protocol` | 固定 `sle-council-web/v1` |
| `dispatch_id` | 唯一、不可重用 |
| `command` | `review`／`drift_hunt`／`muse` |
| `target_repo` | 被審 GitHub 倉庫 `owner/name` |
| `head_sha` | 40 位完整 SHA，必須已推送 |
| `base_sha` | 比較基準 SHA；無則 null |
| `sle_repo`、`sle_sha` | 契約來源倉庫與固定 SHA（必須已推送）；審 SLE 自己時與 head 分開揭露 |
| `mission`、`task`、`stage`、`change`、`round`、`focus` | 使命、任務、階段、change 名、輪次、關注方向（不設限） |
| `authorized_repos` | 額外授權讀取的倉庫與各自 SHA（`repo`、`sha`） |
| `phase` | 首輪一律 `independent`；`cross_review` 只能用補充訊息在首輪 COMPLETE 之後開一次 |
| `prior_response_id` | 同派發續審時關聯前一則回覆 |

**授權配對**：席位引用的證據與契約，其 `(repo, sha)` 必須落在 {`target_repo`@`head_sha`、`target_repo`@`base_sha`、`sle_repo`@`sle_sha`、`authorized_repos` 各項} 之內。

補證與交叉辯論用 `SLE_COUNCIL_SUPPLEMENT`，同 `dispatch_id`、同 SHA，另帶 `supplement_id`（`<dispatch_id>-s<序號>`）與 `phase`；席位必須在回程原值回顯 `supplement_id`。head 或契約 SHA 變了一律新 `dispatch_id`。

## 回程（席位 → 主代理）

一個 fenced JSON 區塊。解析只認 `dispatch_id` 與本次派發相符的區塊；其他 `dispatch_id` 的區塊（例如範例）視為雜訊忽略，只有它們則記過期；同一 `dispatch_id` 出現兩個以上＝重複，一律不收。不得有註解或尾逗號。身分欄位原值回顯：`protocol`、`dispatch_id`、`command`、`target_repo`、`base_sha`、`head_sha`、`sle_repo`、`sle_sha`、`phase`；其餘欄位：

| 欄位 | 說明 |
|---|---|
| `status` | `COMPLETE`／`NEED_EVIDENCE`／`INCOMPLETE`；只代表席位做完與否，不代表放行 |
| `reviewer` | `host`、`model`（非空字串，自報）、`independence` |
| `contracts_read` | 實際讀取的契約引用物件陣列（`repo`、`sha`、`path`）；COMPLETE 必填，且必須含 `sle_repo`@`sle_sha` 的引用 |
| `coverage` | COMPLETE 必填：`checked`（非空字串陣列，每項不得是占位值：空白、純標點、同字元重複、`N/A`／`TBD`／`none`／`無`／`暫無資料`／`待補`…，或整串都由占位值組成如 `N/A / N/A`；短但有意義的 `src`、`契約` 可以）、`not_checked`、`limitations`（字串陣列，可空） |
| `evidence_requests` | NEED_EVIDENCE 時必填非空，列出要什麼與為什麼 |
| `report_markdown` | 完整繁體中文報告（COMPLETE 至少 30 個文字字元〔不含標點與空白〕，且不得幾乎只有重複字元） |
| `score`、`verdict` | review 的 COMPLETE 必須有 0–10 的 `score`；drift_hunt／muse 的 `score`、`verdict` 必須是 null |
| `findings` | 已核實發現陣列；每條有 `title`、`evidence`；review 另要 `severity`（`Critical`／`Major`／`Minor`，不分大小寫與前後空白） |
| `strategic_findings` | drift_hunt 的高層漂移（使命、架構、策略、研究方向、證據層級）；COMPLETE 必須是 list |
| `supplement_id` | 補證回程原值回顯；**不符判 `INVALID`；沒回顯不拒收，但回報的 `warnings` 必須帶 `supplement_id_not_echoed`**（無法證明它讀的是最新補證，由主代理判斷採信與否） |

`findings[].evidence` 是單一物件，或一條 finding 多處證據時的物件陣列；每個物件有 `repo`、`sha`、`path`（都是非空字串，且 `(repo, sha)` 在授權配對內，被審倉庫與本機有 git 的契約倉庫，`path` 要在該 SHA 是 blob，`lines` 不得超過檔案行數；查不到本機倉庫的標為未驗證），Critical／Major 另要 `lines`（行號或範圍，例如 `12-30`、`44`、`12-30、44`；整數也接受）。`contracts_read` 的 `path` 同樣要查得到。NEED_EVIDENCE／INCOMPLETE 的 findings 是暫定的，不進 verdict，不套這些證據規則。

muse 的假說、替代方案等其他欄位不在驗證範圍，原樣經 `extra_fields` 交給主代理。

## caller 側的驗證（chatgpt_seat.py 負責，不信席位自報）

回程不合格＝`INVALID`，不進 verdict：沒有或有重複的合法 JSON 區塊、`dispatch_id` 不符（串錯對話或過期回覆）、身分欄位回顯不符、`status` 不合法、COMPLETE 卻缺契約引用或覆蓋範圍、引用不在授權配對內或 `path` 查不到、review 的 `severity` 不合法或 Critical／Major 缺合法行號、review 的 `score`≥7 卻列了 Critical、非 review 帶了 `score` 或 `verdict`、`supplement_id` 不符。**這證明的是回程有結構、引用查得到，不是席位真的讀懂**；抽查引用是否支持結論仍是主代理的事。完成與否、補證次數上限（2）、收集期限（逾期仍 pending 才記 `unavailable`，逾期才讀到的完整回程照收並標 `late`）與重複回覆都由 caller 判斷，席位只負責回報。
