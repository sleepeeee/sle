<!--
drift-hunt 報告範本：主代理核實後填寫，落 .rsx/drift-hunts/<id>.md。
檔名：change 內 <change>.md，重跑 <change>-2.md、-3.md；獨立呼叫 adhoc-<YYYYMMDD-HHMM>.md
-->

---
id: <change-name>          # 與檔名一致
title: <一句話標題>         # 索引器必填，缺了不會進 RAG
date: 2026-MM-DD
hunter: codex+gemini       # 各席實際執行者（Codex 開車時是 claude+gemini；有派第三席網頁席位就加 +<席位名>，缺席不寫）；替補的寫 <原席位>-subagent-fallback
---

# Drift Hunt: <標題>

| 檔案 | 行 | 舊引用 | 為什麼（含：這次造成／以前就有） | 類型 | 範圍 | 核實結果 |
|---|---|---|---|---|---|---|
| <path> | <行號或區段> | <舊字面或問題> | <為何過時、建議怎麼改> | literal／contract | <current-change／unrelated／unknown> | 真：<證據>／假：<理由> |

## 結論

- **已修**：`<file:line>` — <一句話>
- **留待**：`<file:line>` — <原因，例：已寫進 tasks、以前就有、已開 BACKLOG>
- **沒掃完**：<無／原因>
