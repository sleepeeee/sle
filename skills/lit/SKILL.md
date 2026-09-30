---
name: lit
description: 需要深探文獻入庫時可用（批量下載前 SHALL 告知）— 建三層 LIT 卡＋RAG 索引
argument-hint: '<主題（可多個、對話中已討論出的）>'
---

# sle / lit — 文獻深探（搜 → 讀 → 建卡 → 入庫）

給主題，AI 去搜論文、下載、讀全文，做成知識卡；之後查資料先查卡，不用重讀原文（像借書做筆記卡）。前提：專案已 `/sle:init`，產物落 `.rsx/literature/`。

## 原則

1. **到卡片為止。** 交付物是卡片；全文 md 與圖資產是管線的一部分，要不要灌進 chunk-RAG 由專案的 profile 契約決定，不是本技能擅自決定。之後要卡片以下的細節，先搜卡、再讀候選 PDF，不重跑本技能。
2. **PDF 不餵進對話。** 主代理只讀卡的常駐層（一分鐘結論＋關聯）。
3. **識別碼誠實。** DOI、標題、作者只能來自工具回傳或既有卡，查不到就寫查不到，不准自己組。
4. **搜尋故障不等於沒文獻。** 工具掛了要明說「搜尋失敗」，不能當成零命中去下缺口結論；只有搜尋成功但結果為空，才叫真零命中。
5. **寧多收不漏。** 只剔除「摘要明講不相關」的；看不出來就下載。
6. **共享資源歸主代理序列做，讀全文建卡歸子代理並行。** 網路、既有卡、檔名空間由主代理一篇一篇處理（並行會搶瀏覽器連線、撞檔名）；讀一篇論文建一張新卡互不相干，才派 Sonnet 並行。
7. **每一步都對得上帳。** 派幾篇收幾篇，run log 的每個候選都有下場、加總等於候選數。

## 怎麼做

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換）：plugin 根＝本 SKILL.md 所在目錄的上上層（本機即 `C:/sle`）；MUST NOT 把含未替換變數的命令原樣丟進 shell，先組出絕對路徑再執行。

aero 入口 `C:/aeroscholar-cli/.venv/Scripts/aero.exe`（本機安裝；不存在就明說「需安裝 aeroscholar-cli」，不猜替代路徑）。首跑先 `mkdir -p <cwd>/.rsx/literature/pdfs <cwd>/.rsx/run/tmp`。

### 1. 搜尋
- 解析 args 主題（可多個）；沒有 args 就從對話收斂主題、跟使用者確認一句。
- 每個主題至少用兩種措辭搜（同義詞會漏召回）：
  ```
  C:/aeroscholar-cli/.venv/Scripts/aero.exe search "<措辭>" --limit 10 --full --format json
  ```
  `--full` 才有摘要；回傳 `{total, data[]}`。每次搜尋留一筆票根（query／sources／hits 數）進 run log。
- aero 非零退出、超時或回傳結構異常 = `SEARCH_FAILED`：對話中明說工具故障。某主題失敗，其他主題照常；全部失敗就只產出含票根與故障記錄的 run log、告知使用者、不建卡。

### 2. 補摘要、過濾、去重
- `abstract` 為空的候選，批次補摘要（每個 DOI 必加引號，DOI 可含 `<>()&` 等 shell 特殊字元）：
  ```
  python ${CLAUDE_PLUGIN_ROOT}/scripts/lit_openalex.py "<doi1>" "<doi2>" ...
  ```
  補不到就照原則 5 處理（標題明顯無關才剔，其餘進下載）。
- 有摘要且摘要明講不相關 → 剔，記 irrelevant＋一句理由。
- DOI 帶 `.s001`／`.s002` 這類尾綴是 Crossref 的補充材料紀錄：先剝掉尾綴回正文 DOI 再去重，run log 記正規化了幾篇。
- 以 DOI 查 `.rsx/literature/` 既有卡：已有 full-text 卡 → 跳過、既有卡 `topics:` 追加本輪主題、記 duplicate（搜尋結果內部重複也算）；既有 **abstract-only** 卡 → 不算 duplicate，進下載，成功後重建為 full-text（沿用舊卡的 `card_path`，派工標 `upgrade: true`，由子代理讀舊卡保留 `created:` 與 `referenced_by`、加 `upgraded:` 後覆寫；子代理失敗時舊卡原封不動）。

### 3. 序列下載＋驗檔
- **下載前先告知使用者**篇數與預估時間；待建卡超過 10 篇（每篇約一個 Sonnet 呼叫）先攤篇數與分幾批、問使用者點頭，不靜默砍量。
- 一篇一篇下載，**必帶 `--auto-browser`**：
  ```
  C:/aeroscholar-cli/.venv/Scripts/aero.exe download "<doi>" --auto-browser -o "<cwd>/.rsx/literature/pdfs"
  ```
  DOI 與路徑必加引號；無 DOI 的候選傳它有的識別碼（arXiv id 或原始 URL）。`--auto-browser` 走瀏覽器通道，需要 debug Chrome 在 :9222：先 `curl -s http://localhost:9222/json/version`，不通就照全域瀏覽器規則啟動（`chrome.exe --remote-debugging-port=9222 --user-data-dir="D:\ChromeDebug" ...`）。單篇給 90 秒；連續 3 篇失敗就停（多半斷網），剩下的有摘要走 abstract-only、沒摘要計 failed。每篇降級都記理由：拿不到全文記 `paywall`，超時或驗壞記 `extract-failed`。
- 下載後驗檔（用 aero venv 的 pypdf，`<pdf_path>` 與 `prompts/lit_ingest.md` 同名）：
  ```
  C:/aeroscholar-cli/.venv/Scripts/python.exe -c "import sys; sys.stdout.reconfigure(encoding='utf-8'); from pypdf import PdfReader; r=PdfReader(r'<pdf_path>'); has_text=any(len(p.extract_text() or '')>100 for p in r.pages[:3]); print(len(r.pages), has_text)"
  ```
  HTML 錯誤頁重下 1 次；有頁無字（掃描檔）標待 OCR；驗壞就降級 abstract-only，不中斷整批。
- **主代理統一發檔名**：按 `templates/lit.md` 規則 1 為每篇算好 `card_path`，撞名要同時避開磁碟既有檔和**本輪已發出的名字**；子代理不自己決定檔名。
- 下載失敗或壞檔的篇：主代理直接照 `${CLAUDE_PLUGIN_ROOT}/templates/lit.md` 建 abstract-only 卡，不派子代理。

### 4. 全文轉檔
- 引擎 PaddleOCR-VL 1.6（venv `C:/aeroscholar-cli/.venv-paddleocr/`）。專案有 `scripts/rag_profiles.py` 契約時，呼叫該專案既有的轉檔腳本，例如：
  ```
  <PaddleOCR-VL venv python> .rsx/scripts/convert_pdf_to_fulltext.py <cid>
  ```
  沒有這份契約的專案，仍產出全文 md 與 `figures/<cid>/`＋`manifest.json`。
- 落點：`.rsx/literature/pdfs-md/<cid>.md`、`.rsx/literature/figures/<cid>/fig-<NNN>.png`、同目錄 `manifest.json`（欄位：`cid`／`pdf_sha256`／`engine`／`engine_backend`／`engine_options`／`extracted_at`／`derived_caption_accuracy`／`figures[]`／`filtered_out[]`；`figures[]` 每筆含 `file`／`asset_sha256`／`page`／`bbox`／`label`／`caption`／`caption_source`）。md 與圖同一工作單元落地，任一半失敗就算本篇轉檔未完成。
- 轉檔後回填卡片 frontmatter 的 `fulltext_md:` 與 `figures:`；只落檔不回填等於沒做完。

### 5. 並行建卡
- 每篇一個 **Sonnet** 子代理（內容性工作不下放 haiku），同訊息並行、每批 ≤3、批間序列。
- Prompt = 讀 `${CLAUDE_PLUGIN_ROOT}/prompts/lit_ingest.md`，替換 `{{DISPATCH_JSON}}`（D9 格式：`{doi, title, abstract, fulltext_md, figures, card_path, topics}`；升級舊卡時加 `upgrade: true`）與 `{{TOPICS_CONTEXT}}`。
- **派幾收幾**：逐篇收結構化回報，不准有靜默消失的篇。`failed` 的重派 1 次；仍失敗有摘要就由主代理建 abstract-only 卡，無任何內容計 failed。`reason: card_path-exists` 是撞名，先換新尾碼的 `card_path` 再重派。

### 6. 收帳
- **crossref 回填**（主代理單線）：收齊各篇回報的 `cites`，以 DOI（次以精確標題）對庫內卡，回填被引卡的 `referenced_by`（已有就跳過）；對不到就跳過並在 run log 記一行。
- **run log** 落 `.rsx/literature/RUN-<YYYYMMDD>-<slug>.md`：
  ```markdown
  ---
  id: RUN-<YYYYMMDD>-<slug>
  title: RUN <日期> — <主題摘要>（流水帳）
  date: <YYYY-MM-DD>
  topics: [<主題們>]
  counts: {candidates: N, fulltext: F, abstract_only: A, failed: E, irrelevant: X, duplicate: D}
  ---
  # RUN <日期> <slug>
  ## 主題一：<主題>
  - 票根：query="<措辭1>" sources=<...> hits=<n>；query="<措辭2>" ...
  - 候選處置表：| DOI/title | 處置 (fulltext/abstract-only/failed/irrelevant/duplicate/upgraded) | 理由 |
  ## 異常記錄
  - SEARCH_FAILED／補摘要失敗篇數與是否熔斷／降級理由分佈（paywall／extract-failed 各幾篇）／下載中止／回填跳過（有才寫）
  ## 零命中方向
  - <主題>：兩措辭均成功且零命中（票根見上）（無則寫「無」）
  ```
  **對帳等式**：`N = F + A + E + irrelevant + duplicate`。

### 7. 索引與總結
- 專案有 `scripts/rag_profiles.py`（如碩班主題研究）就索引三個 profile：
  ```
  python scripts/rag_profiles.py index literature_cards
  python scripts/rag_profiles.py index literature_fulltext
  python scripts/rag_profiles.py index project
  ```
  沒有就不索引，run log 記一行「本專案無 RAG profile 契約，已略過索引」；不要回退呼叫 `mcall vec index --source-type literature`（會把資產寫進和專案契約無關的 collection）。
- 主代理**只讀新卡的常駐層**，回對話總結：各主題讀到什麼、對使用者問題的意義、卡片清單、對帳數字。之後查詢：`python scripts/rag_profiles.py query <profile> "<問題>"`，無此契約的專案用卡片搜尋／grep。
- 文獻支持的假設要驗證時，下一步指向 `/sle:exp`；多主題匯總要判斷研究方向時指向 `/sle:research-goal`。
