---
name: lit
description: 需要深探文獻入庫時可用（批量下載前 SHALL 告知）— 建三層 LIT 卡＋RAG 索引
argument-hint: '<主題（可多個、對話中已討論出的）>'
---

# sle / lit — 文獻深探（搜 → 讀 → 建卡 → 入庫）

> **工具型 skill**：獨立可呼叫、不參與 ship 收尾守門；正式承接已退役的獨立 research exploration 職責，作為 SLE 內建文獻研究能力的一環。
> 前提：專案已 `/sle:init`（產物落 `.rsx/literature/`）。aero 入口 = `C:/aeroscholar-cli/.venv/Scripts/aero.exe`（本機安裝；**不存在 → fail loud 提示「需安裝 aeroscholar-cli」**、不猜替代路徑）。
> 架構：**主代理序列 IO、子代理並行認知**——凡碰共享資源（網路、既有卡、檔名空間）歸主代理序列；讀 PDF 建新卡歸子代理並行。

## 開頭紅線（L2/L3，防範疇漂移）

- **卡片＝交付物**：整理文獻＝讀全文建卡、**到卡片為止**；產出全文 md（含圖資產）是管線的一部分，是否灌進 chunk-RAG 由專案的 profile 契約決定（2026-08-09 使用者已知情拍板，取代舊「❌ 禁整批 PDF 灌全文 chunk-RAG」紅線）。
- **分層取細節**：之後要卡片以下的細節 → 卡片搜尋 → 讀候選 PDF（秒級）→ 單篇 PaddleOCR-VL 轉檔＋cache → 跨論文 chunk Q&A 是例外非預設。
- **禁直接餵 PDF 進對話**（G2）：主代理只讀卡的常駐層。
- **識別碼誠實**：卡片、run log 與對話裡出現的 DOI／arXiv id／標題 SHALL 來自工具實際回傳（`aero search`／`aero download`／`lit_openalex.py`）或 `.rsx/literature/` 既有卡，MUST NOT 憑記憶或推測重建；查不到就寫查不到，MUST NOT 補一個格式正確、看起來合理的 id——那種假 id 比沒有 id 更難被抓到。與下方「SEARCH_FAILED 判定」互補：那條管查不到時不准當成文獻不存在，這條管查不到時不准自己生一個。

## 管線（八步）

### 1. 主題 → 搜尋（誠實留痕）

- 解析 args 主題（多個可）；無 args → 從對話脈絡收斂主題、跟 user 確認一句。
- 每主題跑 aero search、**至少兩種措辭**（L6 防同義詞漏召回；主題詞組卡單一學科視角時可模擬 2-3 個領域 persona 各提 1 問合併去重——L13 選配）：
  ```
  C:/aeroscholar-cli/.venv/Scripts/aero.exe search "<措辭>" --limit 10 --full --format json
  ```
  （`--full` 才有摘要；JSON 結構 `{total, data[]}`；`--limit 10` 為建議值非硬上限）
- **留痕票根**（L1、每次搜尋一筆記入第 6 步 run log）：query / sources / hits 數。
- **SEARCH_FAILED 判定**（精神：工具故障 ≠ 文獻缺口）：aero 非零退出／超時／回傳結構異常 = 標 `SEARCH_FAILED`、對話中明示工具故障、**MUST NOT 當零命中或據以下缺口結論**；成功但 `data[]` 空 = 真零命中（可談缺口）。**失敗後管線行為**：單一主題 SEARCH_FAILED → 該主題標記後**其他主題照常繼續**；全部主題皆 SEARCH_FAILED → 產出只含票根與故障記錄的 run log、明示 user、正常結束（不 fail-loud 中斷、不建任何卡）。
- **SI DOI 正規化**：DOI 尾綴 `.s001`/`.s002`… = Crossref 補充材料記錄 → 剝尾綴回正文 DOI 再與其他候選去重；run log 記正規化篇數。

### 2. 缺摘要補值（走 helper、防轉義地獄）

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換，如 Codex 環境）：plugin 根 = 本 SKILL.md 所在目錄的上上層（`<plugin根>/skills/<name>/SKILL.md`）；本機安裝下即 `C:/sle`（分發到他機時以實際安裝根為準）。MUST NOT 把含未替換變數的命令原樣丟進 shell——先組出絕對路徑再執行。

- 收集 `abstract` 為空的候選 DOI，一行批次補值（**每個 DOI 必加引號**——DOI 可含 `<>()&` 等 shell 特殊字元）：
  ```
  python ${CLAUDE_PLUGIN_ROOT}/scripts/lit_openalex.py "<doi1>" "<doi2>" ...
  ```
  （3s timeout／篇；連續 3 次 transient（403/429/timeout）自動熔斷剩餘、輸出 `_meta.circuit_broken`）
- 補到摘要（`ok`）→ 回步驟 3 摘要判斷；**其餘一切**（`no-abstract`／`not-found`／`transient-fail`／`skipped-circuit-break`／無 DOI）→ 統一走「**標題明顯無關才剔、其餘進下載**」——不給任何失敗原因「跳過過濾直接下載」特權、也不讓熔斷變隱性篩選器。run log 記補值失敗篇數＋熔斷點。

### 3. recall-first 過濾（負向、寧多收不漏）

- **唯一主動剔除路徑**：有摘要且**摘要明示不相關** → 剔（記 irrelevant＋一句理由）。無法判斷 → 下載。
- **庫內去重＋升級例外**（模板規則 5）：以 DOI 查 `.rsx/literature/` 既有卡——已有 full-text 卡 → 跳過、既有卡 `topics:` 追加本輪主題、記 duplicate（duplicate 同時涵蓋搜尋結果內去重與庫內去重）；既有 **abstract-only** 卡 → **不當 duplicate**、進下載，成功後重建為 full-text 覆寫（保留 `created:`、加 `upgraded:`）。
- **條件海選**（L9 費用分層）：過濾後候選 **>15 篇**才派 haiku 海選剔明顯離題（負向判準同上）；量小主代理直接濾。
- **成本閘**（L12）：待建卡 **>10 篇** → 先攤「篇數＋分批批次數」問 user 確認（每篇全文建卡 ≈ 一個 Sonnet 子代理呼叫）；**MUST NOT 靜默砍量**替代確認。

### 4. 序列下載＋驗檔（主代理、防共享資源衝突）

- **批量下載前 SHALL 先告知 user**（篇數＋預估時間），MUST NOT 靜默開跑——本 skill 開放模型自動取用後，這句是重成本動作的唯一告知紅線。
- 逐篇（**序列、不並行**——防搶 CDP :9222／來源 rate limit）：
  ```
  C:/aeroscholar-cli/.venv/Scripts/aero.exe download "<doi>" --auto-browser -o "<cwd>/.rsx/literature/pdfs"
  ```
  （DOI 與輸出路徑**必加引號**——DOI 可含 `&` 等 shell 字元、cwd 可含空格。**無 DOI 的候選**傳它原本有的識別碼即可——arXiv id 或原始 URL——MUST NOT 為了套進這個指令範例而組裝一個假 DOI，見開頭「識別碼誠實」紅線。）
  **`--auto-browser` 必帶**（完整 chain httpx→CDP→Playwright；預設只走 httpx、出版商反爬 403 幾乎全滅——2026-07-02 dogfood 實測 MDPI OA 都 403、加旗標後 CDP Fetch 攔截成功）。CDP 需 debug Chrome :9222——先 `curl -s http://localhost:9222/json/version`，不通照全域瀏覽器路由規則自行啟動 debug Chrome（`chrome.exe --remote-debugging-port=9222 --user-data-dir="D:\ChromeDebug" ...`）。
  單篇 **90s 超時**（Bash timeout 前綴；完整 chain 比純 httpx 慢、60s 偶爾不夠）；超時／失敗計 paywall 或 extract-failed。
- **下載熔斷**：連續 3 篇失敗／超時 → 停剩餘下載（此時多半斷網）、剩餘候選有摘要走 abstract-only／無摘要計 failed、run log 標下載熔斷點。
- **PDF 驗檔**（G1、用 aero venv 的 pypdf——本機無 fitz、2026-07-02 dogfood 實測）：下載成功後驗頁數與文字（placeholder 與 lit_ingest.md 一致用 `<pdf_path>`）：
  ```
  C:/aeroscholar-cli/.venv/Scripts/python.exe -c "import sys; sys.stdout.reconfigure(encoding='utf-8'); from pypdf import PdfReader; r=PdfReader(r'<pdf_path>'); has_text=any(len(p.extract_text() or '')>100 for p in r.pages[:3]); print(len(r.pages), has_text)"
  ```
  （`reconfigure(encoding='utf-8')` 必帶——Windows cp950 對學術符號會炸 UnicodeEncodeError 假降級。has_text 驗**前 3 頁 any** 而非只驗首頁——IEEE/Springer 全文常見純圖形封面頁、只驗首頁會把完好 PDF 假降級。）
  壞檔分流——HTML 錯誤頁 → 重下 1 次、掃描檔（有頁無字）→ 標記待 OCR、驗壞 → abstract-only 續走（fail-open 不中斷管線）。
- **card_path 唯一化**：此階段主代理按模板規則 1 算好每篇 card_path（含撞名尾碼避讓）——**雙重去重**：對照磁碟既有檔 + **當輪已分配集合**（同批兩篇 slug 相同時磁碟檢查抓不到、必須記住本輪已發出的名字）；子代理不自行決定檔名。
- 下載失敗／壞檔篇：**主代理直接照 `${CLAUDE_PLUGIN_ROOT}/templates/lit.md` 建 abstract-only 卡**（首行 WARNING＋三級紀律），不派子代理（省 token）。
- 首跑 lazy mkdir（一次建齊）：`mkdir -p <cwd>/.rsx/literature/pdfs <cwd>/.rsx/run/tmp`——**run/tmp 必建**（v0.7.0 init 不預建 ignored 目錄；轉檔／建卡過程的暫存產物會 FileNotFoundError 全滅假降級）。

### 5. 全文轉檔（PaddleOCR-VL）

- 引擎：PaddleOCR-VL 1.6（venv `C:/aeroscholar-cli/.venv-paddleocr/`），取代舊「圖表才單篇 MinerU＋cache」敘述——現在全文轉檔＋圖資產抽取是主線步驟，非例外。
- 有 `scripts/rag_profiles.py` 契約的專案：呼叫該專案既有的轉檔腳本，例如：
  ```
  <PaddleOCR-VL venv python> .rsx/scripts/convert_pdf_to_fulltext.py <cid>
  ```
  無此契約的專案：仍可產出全文 md 與 `figures/<cid>/` + `manifest.json`，但索引行為見步驟 8（無 profile 契約時略過索引，MUST NOT 回退呼叫 `mcall`）。
- **原子安裝**：md 與圖同一工作單元落地——不得先寫 md、圖片留到之後補；任一半失敗，本篇轉檔視為未完成。
- 落點：`.rsx/literature/pdfs-md/<cid>.md` ＋ `.rsx/literature/figures/<cid>/fig-<NNN>.png` ＋ 同目錄 `manifest.json`（欄位：`cid`/`pdf_sha256`/`engine`/`engine_backend`/`engine_options`/`extracted_at`/`derived_caption_accuracy`/`figures[]`/`filtered_out[]`；`figures[]` 每筆含 `file`/`asset_sha256`/`page`/`bbox`/`label`/`caption`/`caption_source`）。
- 轉檔完成後**回填卡片 frontmatter** `fulltext_md:` 與 `figures:`（schema 見 `templates/lit.md`）——只落檔不回填 = 未完成。

管線總覽：

```
下載 PDF ─┬─→ 驗檔（既有）
          └─→ PaddleOCR-VL 轉檔 ─→ md + figures/<cid>/ + manifest.json
                              ↓
                     原子安裝：md 與圖同一工作單元落地
                              ↓
                     回填 fulltext_md: 與 figures:
                              ↓
                     建卡代理人讀 md + 開圖 ─→ 卡片 + graph fragment
                              ↓
                     rag_profiles.py index（三個 profile）
```

### 6. 並行建卡（Sonnet 子代理、≤3 分批）

- 每篇一個 **Sonnet** 子代理（內容性工作不下放 haiku）、**同訊息並行、≤3 一批**、批間序列。
- Prompt = Read `${CLAUDE_PLUGIN_ROOT}/prompts/lit_ingest.md` 替換 `{{DISPATCH_JSON}}`（D9 格式：`{doi, title, abstract, fulltext_md, figures, card_path, topics}`）＋`{{TOPICS_CONTEXT}}`。
- **回報對帳**（D9）：逐篇收結構化回報（派發數 = 回報數、無靜默消失篇）；`failed` 篇**以原 dispatch（含 abstract）重派 1 次**——但 `reason: card_path-exists` 例外：SHALL 先重算撞名尾碼換新 card_path 再重派（原路徑重派必再炸、白燒 token）→ 再失敗：有摘要 → 主代理直建 abstract-only 卡（計降級）、無任何內容 → 計 failed 類 E。
- **graph fragment 存在性檢查（fail-closed）**：每篇收報後檢查 `.rsx/run/graph-fragments/<cid>.json` 是否存在；缺 → 對該篇重派 1 次（同原 dispatch）；重派後仍缺 → 記為 `fragment-missing` 降級，寫進 run log 與 `.rsx/notes/BACKLOG.md` 待補，MUST NOT 無限重試、MUST NOT 因此卡住整批其他篇。

### 7. 收帳（回填 ＋ run log）

- **crossref 序列回填**（G3、主代理單線）：收齊各篇 `cites`（DOI 優先／精確標題次之）→ 建庫內卡 `DOI → card` / `title-slug → card` 對照表 → 逐條匹配回填被引卡 `referenced_by`；已含該 id 跳過（去重）；**匹配不到或 target 卡不存在 → 靜默跳過＋run log 記一行**、不中斷收尾。
- **run log 落檔** `.rsx/literature/RUN-<YYYYMMDD>-<slug>.md`（D10 格式）：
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
  - SEARCH_FAILED / OpenAlex 熔斷點 / 下載熔斷點 / SI 正規化篇數 / 回填跳過（有才寫）
  ## 零命中方向
  - <主題>：兩措辭均成功且零命中（票根見上）——真缺口候選（無則寫「無」）
  ```
  **對帳等式**：`N = F + A + E + irrelevant + duplicate`（降級類 paywall/extract-failed 計數 = A 的理由分佈）。
- **缺口卡 offer**（L5、高閾值）：真零命中方向預設只記 run log；**值得建缺口卡才 offer user**（建則 SHALL 附三件套：文獻空白證據含票根＋自製推導依據＋補搜計畫，缺一不建）。

### 8. 索引 ＋ 總結

- **索引指令為專案感知分派**（MUST NOT 在無 profile 契約時回退呼叫 `mcall`）：
  - 專案有 `scripts/rag_profiles.py`（如碩班主題研究）→ 用它索引三個 profile：
    ```
    python scripts/rag_profiles.py index literature_cards
    python scripts/rag_profiles.py index literature_fulltext
    python scripts/rag_profiles.py index project
    ```
  - 專案沒有 `scripts/rag_profiles.py` → 產出 md 與圖資產但不索引，run log 記一行「本專案無 RAG profile 契約，已略過索引」；MUST NOT 回退呼叫 `mcall vec index --source-type literature`（那會把資產寫進與專案契約無關的 collection）。
  - 舊有 `mcall vec index --source-type literature` 指令僅為無 `rag_profiles.py` 契約專案的歷史行為說明，非本 skill 現行預設路徑。
- 輪末清暫存：轉檔與建卡過程若留有一次性暫存檔（非 `.rsx/literature/` 卡片目錄、非 `pdfs-md/`／`figures/` 正式產物），落 `.rsx/run/tmp/` 者清除（回收筒）。
- **主代理讀新卡的常駐層**（G2：不讀全文）→ 回對話總結：各主題讀到什麼、對 user 問題的意義、卡片清單。
- **有方向補搜**（L10）：總結時發現證據缺口（強假設沒反例／弱證據 <2 篇直接支持）→ 定向補搜一輪（回步驟 1、單主題），非空泛「再查查」。

## 出口

- 卡片＋run log 落 `.rsx/literature/`（含 `figures/<cid>/` 與 `manifest.json`）；有 `scripts/rag_profiles.py` 契約的專案可查詢：`python scripts/rag_profiles.py query <profile> "<問題>"`；無此契約的專案索引已於步驟 8 略過，改以卡片搜尋／grep 取代。
- 總結＋對帳數字攤給 user。之後同主題細節 → 先卡片搜尋再按需讀 PDF（L3），不重跑本 command。
- **提示下一步**：文獻支持的假設要驗證時，SHALL 指向 `/sle:exp`；多主題文獻要匯總判斷方向時，SHALL 指向 `/sle:research-goal`。純入庫、暫無後續判斷需求的呼叫不強迫接續。
