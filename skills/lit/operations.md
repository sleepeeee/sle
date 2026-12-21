# 通用批量操作

僅在專案沒有更具體規定時採用。路徑相對於外掛根。先核實使用中的版本、來源權限和平台資源。共享瀏覽器和檔名由主持人序列處理。

1. 先查 `aero --help`，確認支援後用 `aero search "<措辭>" --limit 10 --full --format json`。檢查結束碼、total 和 data[]，依覆蓋需要翻頁。用參數陣列傳工具回傳值，不把題名或 DOI 拼成 shell 指令。合法時用 `python scripts/lit_openalex.py "<doi>"` 補摘要，聯絡信箱只由使用者選填。
2. 既有可讀版本不足才下載。依現行 CLI 核實 `aero download "<doi>" --auto-browser -o "<目錄>"`、識別核對參數及授權瀏覽器。單篇預設 90 秒，連續三篇工具錯誤先停該通道。查實際識別、頁數和文字層，錯誤 HTML 不當 PDF。掃描件僅交核准環境。無合規轉檔入口時停在合法閱讀層。
3. 全文轉檔保留來源指紋、引擎和參數、頁碼、公式、表格與圖的來源對應。預設 `.rsx/literature/pdfs-md/<cid>.md` 和 `figures/<cid>/manifest.json`。後者含 cid、pdf_sha256、engine、engine_backend、engine_options、extracted_at、derived_caption_accuracy、figures、filtered_out。逐圖核對 file、asset_sha256、page、bbox、label、caption、caption_source。缺件時不得聲稱完整。
4. 主持人依 `templates/lit.md` 預留唯一 card_path，避開既有與本批檔名。按資源可並行派獨立篇目，用 `prompts/lit_ingest.md` 的 DISPATCH_JSON 和 TOPICS_CONTEXT 傳 doi、title、abstract、fulltext_md、figures、card_path、topics。全文缺件有摘要且值得留卡才用 abstract-only，附警告及理由。升級先另寫草稿，保留舊檔、created、referenced_by 和批准版本，查核與審查後依專案流程整合。
5. 逐篇核對 paper、status、card_path、cites、reason 和磁碟實況。子代理寫卡後失聯先核對檔案和派送，不重寫。交叉引用核對版本和精確身分，按權限單線回填，無權改卡只留 RUN 線索。索引按專案契約，舊 rag_profiles.py 僅在仍指定時使用，不能自行啟用其他後端。
