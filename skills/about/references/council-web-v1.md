# 網頁席位契約 sle-council-web/v1

ChatGPT「SLE Council Reviewer」外掛與 `scripts/chatgpt_seat.py` 之間的線上契約（wire contract）。**這份是 SLE 側的唯一正本**；外掛在每次派發時從 `sle_sha` 指定的版本動態讀它，不另存第二份業務規則。`chatgpt_seat.py` 的 `ECHO`／`REQUIRED` 常數與本檔逐欄對應，自檢會做欄位存在性檢查（語意由它的突變測試守）。流程與降級見 [council.md](council.md)「第三席」一節。

## 請求（主代理 → 席位）

首行 `SLE_COUNCIL_REQUEST`，其後一個 JSON 物件，欄位如下；之後可附非契約的補充資料、`.rsx` 機械清單（drift-hunt，整檔以附件上傳）與其他原始證據附件。

| 欄位 | 說明 |
|---|---|
| `protocol` | 固定 `sle-council-web/v1` |
| `dispatch_id` | 唯一、不可重用 |
| `command` | `review`／`drift_hunt`／`muse`／`review+drift_hunt`（合併派發：一則訊息要兩份結果，見下方「合併派發」） |
| `target_repo` | 被審 GitHub 倉庫 `owner/name` |
| `head_sha` | 40 位完整 SHA，必須已推送 |
| `base_sha` | 比較基準 SHA；無則 null |
| `sle_repo`、`sle_sha` | 契約來源倉庫與固定 SHA（必須已推送）；審 SLE 自己時與 head 分開揭露 |
| `mission`、`task`、`stage`、`change`、`round`、`focus` | 使命、任務、階段、change 名、輪次、關注方向（不設限） |
| `authorized_repos` | 額外授權讀取的倉庫與各自 SHA（`repo`、`sha`） |
| `phase` | 首輪一律 `independent`；`cross_review` 只能用補充訊息在首輪 COMPLETE 之後開一次 |
| `prior_response_id` | 同派發續審時關聯前一則回覆 |
| `continuation` | 只在延續輪出現且為 `true`（接續同一個對話的後續輪，見下方「延續輪」）；非延續輪的請求沒有這欄 |
| `prior_dispatch_id` | 延續輪才有：前一個派發的 `dispatch_id`；與 `prior_response_id`（同派發補證）分工不同 |

**授權配對**：席位引用的證據與契約，其 `(repo, sha)` 必須落在 {`target_repo`@`head_sha`、`target_repo`@`base_sha`、`sle_repo`@`sle_sha`、`authorized_repos` 各項} 之內。

補證與交叉辯論用 `SLE_COUNCIL_SUPPLEMENT`，同 `dispatch_id`、同 SHA，另帶 `supplement_id`（`<dispatch_id>-s<序號>`）與 `phase`；席位必須在回程原值回顯 `supplement_id`。head 或契約 SHA 變了一律新 `dispatch_id`。

## 延續輪（continuation）

請求帶 `continuation: true` 與 `prior_dispatch_id` 時，這則請求是同一個 ChatGPT 對話裡**同一變更的後續輪**（同 `change`、同 `target_repo`；`dispatch_id` 是新的，`head_sha` 可以不同）。你已經看過上一輪的結論，這一輪**不是盲審**，也不當獨立證據。回覆規則：

- 回程頂層（合併派發時也是頂層 envelope）要有 `continuation: true`，且 `reviewer.independence` 必須是 `continued-conversation`；**這一派發的每一次回覆都一樣**，含補證與 `cross_review`。缺或不符＝`INVALID`。
- 沒有 `continuation` 的請求（非延續輪）：回程不得自稱 `continuation: true`，也不新增任何必填欄位（`independence` 照原樣自報）。
- 其餘驗證（SHA 回顯、授權配對、證據行號）與首輪完全相同；不得把上一輪已回覆過的內容重貼當作本輪回程（`dispatch_id` 對不上一律不收）。

## 合併派發（`command` 為 `review+drift_hunt`）

一則訊息要兩份結果。回程是共同 envelope（身分欄位原值回顯，`command` 回顯 `review+drift_hunt`；`status`、`reviewer`，以及延續輪的 `continuation` 放這裡）加 `results`：

- `results.review`：與單獨 `review` 的回程相同的 component 欄位（`status`、`contracts_read`、`coverage`、`evidence_requests`、`report_markdown`、`score`、`verdict`、`findings`）。
- `results.drift_hunt`：與單獨 `drift_hunt` 的回程相同（`score`、`verdict` 為 null，COMPLETE 的 `strategic_findings` 必填）。

以下為機械驗證。Trust 另依[回程判讀](policy.md#trust-回程判讀)分項核實原文。caller 以 envelope 的身分欄位為底，對兩個 component 各自套用單獨命令的規則；envelope 上的 `score`、`verdict`、`report_markdown` 不會被當成任何 component 的內容。**兩個 component 都 `COMPLETE` 才算 `COMPLETE`**；任一驗證不合格＝`INVALID`（`reason` 寫明是哪個 component，且不保留任何 component）。兩項各自驗證、各自補證，不會把同一次呼叫當成兩個獨立席位。

**部分完成與補證**（以 component 為單位）：

- 沒有任何 component 是 `INCOMPLETE`／不合格、且至少一項是 `NEED_EVIDENCE`（可兩項都是）：整份走 `NEED_EVIDENCE`。已 `COMPLETE` 的 component caller 完整保留（輸出的 `retained_results`；那是有效結果，不是 preliminary，兩項都要補證時為空），`missing_components` 列出所有 `NEED_EVIDENCE` 的 component，`component_evidence_requests` 依 component 分開列各自的 `evidence_requests`；`preliminary_*`、`not_for_verdict` 只指這些未完成項。補證額度（2 次）整份共用。
- 補證訊息（`SLE_COUNCIL_SUPPLEMENT`）多帶 `components`（這次要補的 component，可一項或多項，一次補證算 1 次額度）與 `retained_components`（已收到有效結果、不需重做的項）；內文逐項列出要求的 `results.<component>`，並聲明已收到的項不需重做、沒被指定的未完成項本次不處理。你的回程仍須是完整 envelope（身分欄位、`status`、`reviewer`、`supplement_id`，延續輪另有 `continuation`），但 **`results` 只需含被指定的 component**；沒被指定的項不必再出現，帶了也不驗、不採用。
- 補證回程中被指定的每個 component 都必須出現且合格（缺任一項＝`INVALID`）：新 `COMPLETE` 的併入保留結果，仍 `NEED_EVIDENCE` 的繼續缺、額度未用盡可再補；全部 `COMPLETE` 時 caller 與保留結果合併成整份 `COMPLETE`。補證用盡（`evidence_rounds_exhausted`）、放棄或其他終態仍是 `INCOMPLETE`，但輸出保留 `retained_results` 與 `missing_components`。補證回程不合格＝`INVALID`，不外露 retained。
- 任一項 `INCOMPLETE`／不合格：整份非 `COMPLETE`（`INCOMPLETE`／`INVALID`）、不能補證；`INCOMPLETE` 時若有項合格 `COMPLETE`，輸出仍附 `retained_results` 供主代理參考（可單項重派 `--command <missing component>`），`INVALID` 不附。
- 合併派發不支援 `cross_review`。

## 回程（席位 → 主代理）

一個 fenced JSON 區塊。解析只認 `dispatch_id` 與本次派發相符的區塊；其他 `dispatch_id` 的區塊（例如範例）視為雜訊忽略，只有它們則記過期；同一 `dispatch_id` 出現兩個以上＝重複，一律不收。不得有註解或尾逗號。身分欄位原值回顯：`protocol`、`dispatch_id`、`command`、`target_repo`、`base_sha`、`head_sha`、`sle_repo`、`sle_sha`、`phase`；其餘欄位：

| 欄位 | 說明 |
|---|---|
| `status` | `COMPLETE`／`NEED_EVIDENCE`／`INCOMPLETE`；只代表席位做完與否，不代表放行 |
| `reviewer` | `host`、`model`（非空字串，自報）、`independence`（延續輪必須是 `continued-conversation`） |
| `continuation` | 延續輪每次回覆都必須是 `true`；非延續輪不得是 `true` |
| `results` | 只有合併派發：`results.review`、`results.drift_hunt` 兩個 component（見上方「合併派發」） |
| `contracts_read` | 實際讀取的契約引用物件陣列（`repo`、`sha`、`path`）；COMPLETE 必填，且必須含 `sle_repo`@`sle_sha` 的引用 |
| `coverage` | COMPLETE 必填：`checked`（非空字串陣列，每項不得是占位值：空白、純標點、同字元重複、`N/A`／`TBD`／`none`／`無`／`暫無資料`／`待補`…，或整串都由占位值組成如 `N/A / N/A`；短但有意義的 `src`、`契約` 可以）、`not_checked`、`limitations`（字串陣列，可空） |
| `evidence_requests` | NEED_EVIDENCE 時必填非空，列出要什麼與為什麼 |
| `report_markdown` | 完整繁體中文報告（COMPLETE 至少 30 個文字字元〔不含標點與空白〕，且不得幾乎只有重複字元） |
| `score`、`verdict` | review 的 COMPLETE 必須有 0–10 的 `score`；drift_hunt／muse 的 `score`、`verdict` 必須是 null |
| `findings` | 已核實發現陣列；每條有 `title`、`evidence`；review 另要 `severity`（`Critical`／`Major`／`Minor`，不分大小寫與前後空白） |
| `strategic_findings` | drift_hunt 的高層漂移（使命、架構、策略、研究方向、證據層級）；COMPLETE 必須是 list |
| `supplement_id` | 補證回程原值回顯；**不符判 `INVALID`；沒回顯不拒收，但回報的 `warnings` 必須帶 `supplement_id_not_echoed`**（無法證明它讀的是最新補證，由主代理判斷採信與否）；**採本契約的 ChatGPT 研究派發缺 `supplement_id` 時視為無法歸屬，於期限內保存稽核資料並回 PENDING，不走此 warning 分支**，僅一般派發走 warning |

`findings[].evidence` 是單一物件，或一條 finding 多處證據時的物件陣列；每個物件有 `repo`、`sha`、`path`（都是非空字串，且 `(repo, sha)` 在授權配對內，被審倉庫與本機有 git 的契約倉庫，`path` 要在該 SHA 是 blob，`lines` 不得超過檔案行數；查不到本機倉庫的標為未驗證），Critical／Major 另要 `lines`（行號或範圍，例如 `12-30`、`44`、`12-30、44`；整數也接受）。`contracts_read` 的 `path` 同樣要查得到。NEED_EVIDENCE／INCOMPLETE 的 findings 是暫定的，不進 verdict，不套這些證據規則。

muse 的假說、替代方案等其他欄位不在驗證範圍，原樣經 `extra_fields` 交給主代理。

## caller 側的驗證（chatgpt_seat.py 負責，不信席位自報）

機械回程不合格＝`INVALID`，不自動進 verdict：沒有或有重複的合法 JSON 區塊、`dispatch_id` 不符（串錯對話或過期回覆）、身分欄位回顯不符、`status` 不合法、COMPLETE 卻缺契約引用或覆蓋範圍、引用不在授權配對內或 `path` 查不到、review 的 `severity` 不合法或 Critical／Major 缺合法行號、review 的 `score`≥7 卻列了 Critical、非 review 帶了 `score` 或 `verdict`、`supplement_id` 不符、延續輪缺 `continuation: true` 或 `reviewer.independence` 不是 `continued-conversation`（每次回覆都驗）、非延續輪自稱 `continuation: true`、合併派發缺 `results` 或任一 component 不合格（`reason` 寫 component 名；補證回程只驗缺的那項）。**格式容錯**：身分欄位（ECHO、`dispatch_id`、補證世代、延續資格）先驗，過了之後若只剩白名單內的格式問題（`missing:results`、`<component>:missing_component`、ECHO 與 `status` 以外的欄位缺漏、Critical／Major 行號格式、drift 缺 `strategic_findings`、`need_evidence_without_requests`、`reviewer_model_missing`；不合法 severity 與 score／Critical 衝突不給修正，因為修了必然改到結論），第一次回 `NEED_FORMAT` 而不是 `INVALID`；Guarded caller 送一次 `SLE_COUNCIL_SUPPLEMENT` 格式修正訊息，修正回程照完整規則驗證，且 status／verdict／score／各 component finding 數不得與修正前不同（否則 `INVALID repair_changed_content`）；白名單正本在 `chatgpt_seat.py` 的 `FORMAT_CODES`；Gemini Web 的解析器一次只回一個失敗碼，只有對應得上白名單的少數碼（例如缺分析、缺 findings、缺 evidence_requests）能進修正，其餘照舊 `INVALID`。研究派發不進格式修正。**這證明的是回程有結構、引用查得到，不是席位真的讀懂**；抽查引用是否支持結論仍是主代理的事。完成與否、補證次數上限（2）、收集期限（逾期仍 pending 才記 `unavailable`，逾期才讀到的完整回程照收並標 `late`）與重複回覆都由 caller 判斷，席位只負責回報。
