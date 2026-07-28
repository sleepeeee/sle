# scout pool — 第 4 步「站在巨人肩膀」執行協定

## 目錄

- 為什麼派 scout
- 4 個 scout
- 觸發啟發式
- 成本上限與 fan-out
- dispatch 前自檢
- 外部搜尋通道

## 為什麼派 scout

主代理 inline 跑 WebSearch / WebFetch / 各通道，原始雜訊（HTML、清單、低訊號 hits）會直接污染主 context。改由 child scout 蒸餾後，主 context 只進入結論（每份報告 500-1500 token），雜訊留在 child。

判準：「這個工具輸出我之後還會再用到，還是只要結論？」只要結論 → 委派。

外部搜尋是少數真正值得委派的工作——範圍大、彼此獨立、產出可壓縮。反過來說，主代理幾個工具呼叫就能做完的單點查證不要派 scout，開銷大於節省。

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換，如 Codex 環境）：plugin 根 = SKILL.md 所在目錄的上上層；先組出絕對路徑再執行。

## 4 個 scout

| Scout | 通道 | 預設/啟用 | prompt 模板 |
|---|---|---|---|
| **tech** | Exa / GitHub / Jina / WebSearch | 預設候選 | `${CLAUDE_PLUGIN_ROOT}/prompts/scouts/tech.md` |
| **lit-light** | `aero search --limit 8` 挑 3-5 篇（不下載、不抽圖、不入庫）| 預設候選 | `${CLAUDE_PLUGIN_ROOT}/prompts/scouts/lit-light.md` |
| **community** | Reddit / Twitter / V2EX / WebSearch | 啟用候選（使用者明說要看口碑或 gotcha 才派）| `${CLAUDE_PLUGIN_ROOT}/prompts/scouts/community.md` |
| **video** | 首選 `video-summarizer` skill；不可用則降級 agent-reach YouTube/B站 | 啟用候選（使用者明說要影片或 talk 才派）| `${CLAUDE_PLUGIN_ROOT}/prompts/scouts/video.md` |

沒有 code-scout：盤本地知識在第 3 步由主代理做完了，第 4 步再派一個 code-scout 是重複勞動。

## 觸發啟發式

| 問題形狀 | 派誰 |
|---|---|
| 範圍廣 + 要候選比較（工程方向）| tech（單）|
| 學術 / 方法論相關 | tech + lit-light（並行 2）|
| 純文獻問題 | lit-light（單）|
| 使用者明說「網路上口碑怎樣 / 有什麼坑」| tech + community（swap 掉 lit-light，保持 2）|
| 使用者明說「有沒有 talk / 教學影片」| tech + video（swap 掉 lit-light，保持 2）|
| 使用者明說「徹底盤一遍 prior art」| fan-out 升級，見下 |
| 單點查證 / 範圍窄 / 只要一個答案 | 主代理 inline 用 WebSearch + agent-reach 自己查——是換掉委派機制，不是省掉這次外部查證 |

啟用 community / video 時用 swap 而不是疊加，避免靜默繞過成本上限。

## 成本上限與 fan-out

- 預設最多 2 個 scout 並行。絕大多數 explore 用 tech 或 tech + lit-light 就夠。
- fan-out ≥ 3 要先攤預估 token 成本給使用者拍板才派。典型觸發：使用者明說「徹底盤一遍 / 360 度看」。
- 挑出 ≥ 2 個 scout 時在同一則訊息內並行 dispatch（多個 Agent tool call 放同一個 message block）。它們之間沒有依賴，序列等回應是純粹的等待。
- fan-out 後若 lit-light 命中強訊號、且使用者顯然要往深做 → 主代理結合主 context 判斷要不要 offer 升級 `/sle:lit`（下載全文 → 建 LIT 卡 → 入庫，使用者拍板才升）。scout 自己不要加「建議升級」段——child context 看不到主對話，沒有資訊做這個判斷。

## dispatch 前自檢

派 scout 前主代理自檢共同信封：

- 一句話 what：`{{ONE_LINE_WHAT}}`
- why-now：`{{WHY_NOW}}`
- 決策準則：`{{DECISION_CRITERIA}}`
- 本機已盤過的知識：`{{LOCAL_KNOWLEDGE}}`

`一句話 what` 或 `決策準則` 空白就不要派——scout 拿不到判準會帶回一堆通用結果。先補假設或向使用者校準。scout prompt 開頭有 `INVALID_BRIEF` 兜底，主代理漏自檢時 scout 端會拒收。

## 外部搜尋通道

優先試 `agent-reach doctor` 列出的活通道，特別是 Exa 語意搜尋（命中率比 WebSearch 高）。各 scout 的通道路由寫在自己的 prompt 裡，主代理不必逐通道指揮。
