# 研究派席順序與原件核對

適用 Trust 與 Guarded v2。舊 v1 僅沿用 [v1 計數](ledger-ops.md)。先核准研究與外送範圍，確認原任務、批次、主持者、題目、階段、輪次和版本。操作使用目標專案的工作目錄。

## 席數與順序

N 取原鎖 `research.min_seats`（1–3，預設 2），既有帳取實際鎖定的更高要求，舊帳未標為 2。各關每個必做動作均要 N 個合格獨立 context。需要多樣性時優先不同家族。同源獨立席可依政策補足，照實說明每席模型、家族及同源或異質情形；不以降級降低 N 或替掉具名必備席。

派發由主代理執行，席位不得再派席。共用 `sle_policy.research_order` 與 [Council](../../about/references/council.md) 的模型、額度、難度和降級規則。Web 依 `dispatch-plan` 獨立處理，合格席計入 N。非 Web 依序如下。

1. 用有效政策允許且可派的其他 CLI，排除主持者自己的臂。AGY 主持時排除 `gemini`，該名稱是後端識別，不啟用已退役的 Gemini CLI 宿主。無非推論探測的來源按政策以派發查明。未知不等於耗盡，已撞額度牆不原樣重跑。
2. 依政策用宿主全新獨立子代理補足。禁止繼承對話或使用已注入研究背景的工作代理。宿主提供的識別與模型標為宿主回報，不能宣稱服務端證明。
3. 只有缺席、允許故障補位、優先來源已用完或確實不可派、宿主具有效不可用證據，而且 `school-agent` 仍在 `council.fallback.custom_backends`，才可用學校席。能力未知按 Council 的 `HOST_TOOL_PROBE` 核實。介面 `cc-sh` 的模型家族記 `edu-main`。

## 派發

- 用支援原模式的 `direct_seat.py`。Guarded v2 依[起帳、派發與登記規則](direct-seat-v2.md)。入口不相容只停受影響的送件，不能改走一般 CLI 充作正式席。
- 派發、重試、補件均依[治理與接續](../../about/references/policy.md#治理與接續)核實現行主持權、授權、資源及硬停。共用操作鎖按原任務、批次、命題、關、輪、動作和席位比對未決操作。不同獨立席可讀同一份材料，換編號或改內容不能重送同一席。
- 第一關 muse 給同版中立問題與限制。各席只讀履行本關所需的規則與核准的原始證據，封存後按同版派送，保留實際送件與回覆。排除其他席的報告、摘要及誘導答案，漂移席共用 `inventory` 產生的同版盲審清單，檔名也不能洩題。Scout、prior-art、lit-scout、falsifier、knowledge 只提供線索。

## Trust 研究

用自然語言問研究問題，例如「哪項觀測能排除另一個解釋？現有數據夠嗎？」不要指定欄位、字數、分數、裁決詞或要求回填識別碼。工具保存來源與原件，席位只看問題和必要材料。

確認核准的新任務確實採 Trust 才用 `sle_policy.py lock --cwd <專案根> --run-id <任務識別> --host <codex|claude|agy> --set governance.mode=trust`。`direct_seat.py` 使用 `--cwd <專案根> --run <專案根>/.rsx/run/<本批鎖識別>`。按本關傳 `--profile`、`--stage design|conclusion|close`、`--kind muse|review|drift` 和 `--evidence`。派發用封存前的 `--prompt-file`，`--round` 取原命題的實際輪號。多題用原 `--unit`，證據須能識別命題。改寫、換檔或換輪不重置預算，科學上是否同題由主代理核對。

- CLI 或學校席用 `run`，直接讀原話。
- 宿主即將派席才做 `preflight`，只把 `reviewer_prompt` 內容交給全新獨立子代理。主代理對照宿主實際派件與回程事件核實發話者、時序和原文，以同一 `--dispatch-id`、實際身分及原報告用 `from-host-agent` 保存對帳。手填模型、檔名或修改時間不能證明來源。多席的 `--seat-index` 各自沿用預檢序號（1 至原訂席數，預設 1），預檢成功即保留送出權，不能換序號補送或據此認定獨立。
- Web 依 [Council](../../about/references/council.md) 核實分享許可與快照，經 `web-dispatch` 派送，漂移附 `--inventory-file`。用 `web_seat.py <席位> collect --cwd <專案根> --dispatch-id <原編號>` 取得原件路徑，直接讀取。收尾前查 `status` 確認沒有未決操作。

## 回程與資格

- 依完成當時的授權、撤銷及資源效期（含 `expires_at`、`fresh_until`）核對來源、模型、獨立對話、原件雜湊、版本與時序。撤權後完成者存原件但不計席，合法完成後撤權不追溯取消。不同版本只沿用未受影響部分，改動處用剩餘預算另審。
- 同一對話、同一報告、重複派發、非盲審、來源不符、無效或未核實的回覆不得湊席。Trust 依[回程判讀](../../about/references/policy.md#trust-回程判讀)核對實讀與意見。Guarded 依原契約驗證裁決、登記及判定失效。逐項採納或以證據否決，交代補位來源，未解阻擋項不得放行。

中斷或交接才讀[研究席位恢復](seat-recovery.md)。未決或送達不明只查原派發，不重送。
