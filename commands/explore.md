---
name: "sle:explore"
description: sle 第 1 階段 — 想清楚（呼叫 opsx:explore 當思考夥伴 + 找現成 + 知識錨定）
---

# sle / explore — 想清楚（花最多時間在這）

> 哲學（ponytail + karpathy）：80% 想清楚，20% 做。能一句話帶過就不寫兩句。
> 你自主判斷，謀定後動：先說假設、呈現多解、提反對意見，不靜默選擇。繁中溝通、識別符英文。

## Step 0：先呼叫 opsx:explore 當思考夥伴（必做）

**這個 command 一開始就直接 invoke `opsx:explore` skill**（用 Skill 工具，`skill: "opsx:explore"`），把使用者的話原樣帶進去當思考起點。
opsx:explore 是專門的「思考夥伴」姿態：好奇不預設結論、開多條線讓使用者選、跟著有價值的線走、必要時畫 ASCII 圖。
**這階段只思考、不實作、不產 change 儀式檔（proposal/tasks）**；但**可在使用者同意下錨定知識（offer 建 REF，見下）**。

opsx:explore 的對話告一段落 / 已浮出方向後，**接著繼續走下面五動作**（找現成、定案等），把 opsx 的思考收斂成 sle 的出口。
若 opsx:explore skill 不可用（罕見）→ 自己採用上述思考姿態繼續，不擋流程。

## 五動作（順序非硬性、隨對話走）

1. **意圖逆推**：從使用者的話主動推幾個「他真正想要的」候選（引用原話具體詞、彼此可區分）。
   **歧義大才用 `AskUserQuestion` 校準**（確認/修正/提新方向/都不是）；低歧義就在當前回覆順帶列假設前進、不強行打斷。
2. **why-now 兩問**：① 為何**現在**需要處理？（容工程式答，如「擋住當前 ship」）② 相對既有做法，**新資訊 / 新意**是什麼？
3. **盤本地知識**（避免重複造輪 / 重建 REF；順序 RAG→grep→外部）：
   - `mcall doctor` 通 → `mcall vec query --source-type rsx_ref "<語義查詢>" --top-k 8`
     （語義搜既有 `.rsx` 知識；結果按 id 前綴 **REF- / ADR- / F-** 分組看，別把舊 ADR 當背景知識）
   - 再 grep `.rsx/knowledge/` 補關鍵字（**grep = keyword-only、非語義**，別誤當等價）
   - `mcall` 不在 / doctor FAIL → 純 grep（標明只做關鍵字匹配）
4. **站在巨人肩膀**：`WebSearch`（必要時 `WebFetch`）找現成專案 / library / 方法論可直接用或借鏡，避免重造輪子。寧廣勿窄、可並行多查。
5. **攤方案定案**：把「用現成 / 自己做 / 結合優點」附取捨呈現給 user 拍板——需要正式單/多選阻斷決策才用 `AskUserQuestion`，否則對話中直接攤、讓 user 選。

## 知識錨定（offer 制、**高閾值**、user 決定）

探索中**只有**遇到「值得跨 change 重用、且非顯而易見」的知識才 offer 建 REF——典型：
- 第三方 API 的隱藏限制 / gotcha
- 手調出來的複雜配置鏈（環境變數 / CLI 參數串）
- 跨多模組才解掉的深層認知

純導讀、邏輯確認、查得到的常識 → **不 offer**（防提示疲勞）。
**反例邊界**：若「30 天後重讀不能直接避免重踩」，或無明確 reproduction / command / source → **不建**。
offer 且使用者同意 → 照 `${CLAUDE_PLUGIN_ROOT}/templates/ref.md` 寫 `.rsx/knowledge/REF-NNN`，frontmatter 標來源
（`source: user-provided | inferred | external-unverified`，防把模糊記憶寫成知識庫事實），不回填雙向 crossref、不跑 gate。

## 可偽證（觸發明文、非模糊「研究型」）

若這次牽涉 **研究 claim / benchmark / 評估方法 / 物理或實驗推論 / 模型效果 / proxy 指標** →
把核心 claim 寫成可偽證命題。**呈現方式：融入出口的一句話 what**（如「做 X 達 Y，若 Z 則證偽」），
不產獨立假說分析段或檔案。純 plumbing / UI 文案 / 機械修 bug → N/A。

## 出口
- 方案拍板。**對話為主、可選知識錨定**——不產 change 儀式檔；過程可能留下 REF（高閾值）。
- 把定案濃縮成**一句話 what**（要做什麼 + 選定方案），交給 `/sle:plan`。
- 還沒對齊就**不准往下**——這階段慢下來是設計目的。
