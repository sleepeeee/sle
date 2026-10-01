# scout pool — 第 4 步「站在巨人肩膀」怎麼派 scout

出門找別人做過沒有，雜訊留在 scout，主 context 只進結論。主代理幾個工具呼叫就能做完的單點查證不必派 scout，自己查就好（那是換掉委派方式，不是省掉外部查證）。

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換）：plugin 根＝explore 的 SKILL.md 所在目錄的上上層（本機即 `C:/sle`）；MUST NOT 把含未替換變數的命令原樣丟進 shell，先組出絕對路徑再執行。

## 中心思想（範本裡都已寫成給 scout 的話）

1. 替問題取名字，用多組同義詞與相鄰領域的用語搜；搜不到不等於沒人做過。
2. 先找專業的人怎麼做、有沒有人解過類似的問題，再談自己發明。
3. 報回來的事實都附出處；沒親眼讀過的標明，不假裝讀過。
4. scout 只客觀呈現，價值判斷由主代理跟使用者攤。

## 4 個 scout

| Scout | 通道 | 何時派 | 範本 |
|---|---|---|---|
| **tech** | Exa／GitHub／Jina／WebSearch | 預設 | `${CLAUDE_PLUGIN_ROOT}/prompts/scouts/tech.md` |
| **lit-light** | `aero search --limit 8` 挑 3–5 篇（不下載、不入庫） | 預設 | `${CLAUDE_PLUGIN_ROOT}/prompts/scouts/lit-light.md` |
| **community** | Reddit／Twitter／V2EX／WebSearch | 使用者明說要口碑或 gotcha | `${CLAUDE_PLUGIN_ROOT}/prompts/scouts/community.md` |
| **video** | 首選 `video-summarizer` skill，不可用降級 agent-reach | 使用者明說要影片或 talk | `${CLAUDE_PLUGIN_ROOT}/prompts/scouts/video.md` |

| 問題形狀 | 派誰 |
|---|---|
| 工程方向、要候選比較 | tech |
| 學術／方法論相關 | tech + lit-light |
| 純文獻問題 | lit-light |
| 「口碑怎樣／有什麼坑」 | tech + community（換掉 lit-light） |
| 「有沒有 talk／教學影片」 | tech + video（換掉 lit-light） |
| 「徹底盤一遍 prior art」 | fan-out ≥ 3，先攤預估 token 成本給使用者拍板才派 |
| 單點查證、範圍窄 | 主代理用 WebSearch＋agent-reach 自己查 |

預設最多 2 個並行，同一則訊息內一起 dispatch（它們之間沒有依賴）。lit-light 命中強訊號、使用者又想往深做時，由主代理判斷要不要 offer 升級 `/sle:lit`（scout 看不到主對話，不寫升級建議）。

## 派工信封

派之前填好四格，範本裡的 placeholder 名稱照用：`{{ONE_LINE_WHAT}}` 一句話要找什麼、`{{WHY_NOW}}` 為何現在、`{{DECISION_CRITERIA}}` 決策準則（免費？license？能 self-host？）、`{{LOCAL_KNOWLEDGE}}` 本機已盤過的（避免重找）。

`{{ONE_LINE_WHAT}}` 或 `{{DECISION_CRITERIA}}` 空白就不要派：scout 沒有判準只會帶回一堆通用結果，先補假設或問使用者。漏了 scout 端也會回 `INVALID_BRIEF` 拒收。

通道優先試 `agent-reach doctor` 列出的活通道，Exa 語意搜尋命中率比 WebSearch 高。各 scout 的通道細節在自己的範本裡。
