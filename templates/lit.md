<!--
sle LIT 卡模板（/sle:lit 建卡規格 SSOT；lit_ingest 子代理與手動建卡皆照此）
改造自 srsx research pack lit_card_template.md（砍 subitems/prisma 細項儀式）。
上下文紀律：搜尋命中 → 預設只讀常駐層；需要才讀按需層；查公式/圖才開指標層（pdf/fulltext_md/figures）。
**禁直接餵 PDF 進對話。**
-->

# LIT 卡 — 三層文獻知識卡（漸進揭露）

## 模板（複製後替換 `<>`）

```markdown
---
id: LIT-<FirstAuthor><Year>-<TopicSlug>
title: <完整標題>
authors: [<作者清單，aero metadata 原樣>]
year: <YYYY>
doi: <DOI 或 "">
venue: <期刊/會議>
status: full-text | abstract-only
evidence_tier: peer-reviewed | preprint | vendor | blog
pdf: <.rsx/literature/pdfs/<檔名>.pdf 或 "">
fulltext_md: <全文 md 指標路徑或 "">
figures: <.rsx/literature/figures/<cid>/manifest.json 指標路徑或 "">
topics: [<本卡服務的主題（/sle:lit 當輪主題字串）；跨輪命中時追加>]
source: <aero provider，如 Crossref/OpenAlex>
query_phrase: "<命中的搜尋詞組>"
references_to: []
referenced_by: []
created: <YYYY-MM-DD>
---
# <id>：<短題>

## 一分鐘結論
<本論文做了什麼、關鍵數字/方法一句話、為何可信——≤10 行>

## 與本專案的關聯
<對哪個主題/問題有用，一兩句——與上段合計約 ≤15 非空白行>

## 方法與知識點細節（全知識點層）
<論文**所有能整理成知識點的內容**全放這——方法/架構/資料/實驗設定/關鍵數據/公式/限制，
不只當下關注點（未來探索其他方向時才不會知識空缺）。超長開 fulltext_md 指標、不塞卡>
```

## 規則

1. **ID 生成**：FirstAuthor = aero `authors[0]` 姓氏 romanized 原樣（不自行音譯）；TopicSlug = 標題 2-4 個實詞 kebab-case（剔停用詞）；**id 整體僅允許 `[A-Za-z0-9-]`**（撇號/空格/變音符一律剔除或轉寫，如 O'Connor → OConnor——防檔名進 shell/python 字串時引號炸裂）；撞名尾碼優先序：DOI 末 6 碼 → 年月日。**card_path 由主代理於序列階段唯一化後傳入，子代理不改檔名。**
2. **層數精神**（不機械計數行數）：常駐層（結論＋關聯）要短、一分鐘讀完；按需層放全知識點；引述 fulltext 片段 ≤10 行、其餘以 `fulltext_md:` 指標代替；圖表同理不內嵌、以 `figures:` 指標指向 `manifest.json`，查公式/圖才展開讀取。
3. **abstract-only 誠實分級**：`status: abstract-only` + 正文首行加
   `> [!WARNING] 此卡基於 abstract，所有細節待全文確認（建立日 YYYY-MM-DD）`
   + `pdf:` / `fulltext_md:` 留空。內容三級紀律：摘要明說的可直寫；由摘要推論的**標「推測」**；摘要沒提的**禁寫**。
4. **DOI 去重＋升級例外**（主代理於過濾階段執行）：以 DOI 查 `.rsx/literature/`——已存在 full-text 卡 → 不重建、既有卡 `topics:` 追加本輪主題、計 duplicate；已存在 **abstract-only** 卡且本次可下載 → **不當 duplicate**、進下載，成功後重建為 full-text 覆寫原卡（保留原 `created:`、frontmatter 加 `upgraded: <YYYY-MM-DD>`）。
5. **crossref**：`references_to` 填卡間關係（同主題先行工作等）；被引方 `referenced_by` 由**主代理**收齊回報後序列回填（子代理 MUST NOT 動既有卡）。
