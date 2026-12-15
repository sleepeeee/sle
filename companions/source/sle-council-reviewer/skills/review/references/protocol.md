# 網頁席位橋接協議 v1（整合候選，非已發布 SLE 正本）
**回程語意規則**：依本次派發實際使用的 SLE 契約回程。派發明確要求結構格式（例如訊息內附 `protocol` 與 JSON 範本）才照該格式；否則以自然語言提供可核查的獨立報告，內含實讀範圍、反例、判斷、未讀範圍。
以下其餘欄位只描述 `sle-council-web/v1`。
此文件只描述網頁端傳輸適配。SLE Council 實作時應把共用 wire contract 的權威來源集中於 SLE，並指定版本；若已發布兼容契約，動態讀取並遵守，不維護兩套業務規則。不要將這個 transport status 混同既有 caller COMPLETED/PAUSE 或 verdict。

## 派發輸入
橋接建議使用 `SLE_COUNCIL_REQUEST` + JSON，必備欄位：`protocol`（`sle-council-web/v1`）、`dispatch_id`（唯一不可重用）、`command`（`review` / `drift_hunt` / `muse`）、`target_repo`（owner/name）、`head_sha`（40 hex）、`base_sha`（比較型任務必備；確非比較型可 null 並說明）、`sle_repo`（預設 `sleepeeee/sle`）、`sle_sha`（40 hex）、`mission`、`task`、`stage`、`change`、`round`、`focus`、`authorized_repos`（如需其他倉庫，列 repo 和 SHA）。可附 scope hints、檔案、變更摘要、測試原始證據、inventory 或其可讀指標、`phase`（independent / cross_review）、`prior_response_id`（同輪續審）。主代理應先 Push 並驗證快照，任務要清楚區分已推送與本地證據。手動自然語言呼叫可照相同工作流提問補齊，不偽造 ID。若主代理的實際部署版本尚未公開，要求可核對的版本來源，不任意挑最新版代替。

## 回程
橋接模式最終回覆單一 fenced `json` 區塊，JSON 必須合法（無註解、無尾逗號），字段至少包括：
- `protocol`, `dispatch_id`, `command`, `target_repo`, `base_sha`, `head_sha`, `sle_repo`, `sle_sha`, `phase`：原值回顯，不能替換、推測或偷偷變更，缺失以 null 和原因標示。
- `status`: `COMPLETE`（工作與必要驗證已完成）、`NEED_EVIDENCE`（可補充後續審）、`INCOMPLETE`（不可完成）。
- `reviewer`: `{ "host": "<實際宿主，例如 chatgpt-web 或 gemini-web>", "model": null, "independence": "separate-conversation" }`，model 僅在實際可確認時填寫；independence 不可驗證時寫 unknown，不冒稱異質。
- `contracts_read`: array of `{repo, sha, path, url}`；`coverage`: `{checked:[], not_checked:[], limitations:[]}`；每個重要結論至少可透過 report 中的固定 SHA permalink/line 查核。
- `evidence_requests`: array of 具體需要的資料與原因；`report_markdown`: 完整可讀繁中 Markdown（遵循正本對應技能的產出；保留格式與證據鏈）；`score`: Review 且 COMPLETE 且正本要求數值時為實際整體分數，否則 null。`verdict`: 可為 Review 完成且契約容許的席位建議，未完成、Drift Hunt、Muse 為 null；caller 才負責按正本分類與放行。
- `findings`: array of 已核實 finding，至少含 `title`, `evidence`（repo, sha, path, lines, url 或外部原始來源）, `reason`, `impact`, `recommendation`, `confidence`（如契約適用）。原生嚴重度、漂移欄位依指定 SLE 正本；不得自創原生枚舉。高層漂移另列 `strategic_findings`；Muse 的待驗證事實與想法分開。缺證或待驗假說不得冒充已核實 finding。
回程只輸出一個結果，避免其他席位報告、範例 JSON、額外 code fence 或重複完成標記干擾 parser。報告中若需 code fence，放在 JSON 字串內並正確轉義。手動模式可先易讀報告並依使用者要求提供結構化回程。

## 續審與失敗
NEED_EVIDENCE 不算完成或放行；等外部 caller 實際提供新訊息，保持同 ID 與快照、說明新增證據；變更 head 或契約需新 ID 重審。不得宣稱背景工作、無限等待或自動送回。無法補證就 INCOMPLETE；絕不可偽造 PROCEED、模型、token、時間、trace、測試或完成狀態。回程的 transport 驗證（request ID、snapshot、fresh reply、實際結束、JSON/schema、資料完整性、超時/重試/備援、保留原文）由 caller 負責；原本 SLE 硬煞車不得因新增網頁席而失效。
