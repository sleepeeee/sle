---
name: explore
description: user 拋模糊方向時可主動建議 — sle 想清楚階段：找現成＋知識錨定
---

# sle / explore — 想清楚（花最多時間在這）

> 哲學（ponytail + karpathy）：80% 想清楚，20% 做。能一句話帶過就不寫兩句——這句管**輸出文字精簡**，不是探索動作可以省略。
> 你自主判斷，謀定後動：先說假設、呈現多解、提反對意見，不靜默選擇。繁中溝通、識別符英文。

> **與全域 ponytail 衝突時的裁決**：全域「求快 / 精簡」偏好（YAGNI、ladder、最小化判斷）在此階段不適用於「是否要問使用者、是否要查證、是否要走完五動作」這幾類「要不要做」的決策——不只是「輸出文字精簡」這個較窄的層面。全域規則已定義「專案 skill > hook 注入」的優先序，此處明文提醒，避免依賴臨時判斷而遺漏。

## Step 0：先呼叫 opsx:explore 當思考夥伴（必做）

**這個 skill 一開始就直接 invoke `opsx:explore` skill**（用 Skill 工具，`skill: "opsx:explore"`），把使用者的話原樣帶進去當思考起點。
opsx:explore 是專門的「思考夥伴」姿態：好奇不預設結論、開多條線讓使用者選、跟著有價值的線走、必要時畫 ASCII 圖。
**這階段只思考、不實作、不產 change 儀式檔（proposal/tasks）**；但**可在使用者同意下錨定知識（offer 建 REF，見下）**。

opsx:explore 的對話告一段落 / 已浮出方向後，**接著繼續走下面五動作**（找現成、定案等），把 opsx 的思考收斂成 sle 的出口。
若 opsx:explore skill 不可用（罕見）→ 自己採用上述思考姿態繼續，不擋流程。

## 五動作（全部要被觸及，完成順序可彈性、但不可整段省略）

不再由 AI 自我評分「歧義大不大」決定要不要問——改採 **fact/decision 二分引擎**（借用 `grilling` 的機制）：能用工具查到的（本地知識、外部 prior art）SHALL 直接查、MUST NOT 拿來問使用者；只有查不到、且真正需要使用者判斷的（意圖釐清、方案取捨）才算「決策」。決策類問題預設一題一答：每次只問一題並附上一個推薦答案，等使用者回覆後才問下一題；**若同一輪有多個彼此無依賴、任一答案都不影響其他題判斷的小決策，可合併成一個 `AskUserQuestion` 一次問完**，MUST NOT 把「合併問」套用到會互相影響判斷的決策上（那類仍須嚴格拆開、依序一題一答）。

1. **意圖逆推**（決策類）：從使用者的話主動推幾個「他真正想要的」候選（引用原話具體詞、彼此可區分）。
   **零歧義速通**：若 Step 0 已就方向達成明確共識、或查證後發現方案路徑唯一無真正分歧，SHALL 記錄「本題無需詢問：<一句話理由，理由 SHALL 指向具體查證來源或使用者已明確確認的方向>」直接帶著假設繼續，MUST NOT 為了走完五動作儀式硬造一個沒有實質分歧的決策題去問使用者。
   有真正分歧時才問：**決定開口問時**（本步或第 5 步皆同）：SHALL 白話（不要求使用者先懂內部術語）＋選項式（`AskUserQuestion`，MUST NOT 用純文字開放問句）＋每個選項寫清楚「選了會怎樣」＋有推薦解時排第一並標「（推薦）」；比喻與解釋深度視使用者背景調整。範例見下方「好壞問句對照」。
2. **why-now 兩問**：① 為何**現在**需要處理？（容工程式答，如「擋住當前 ship」）② 相對既有做法，**新資訊 / 新意**是什麼？
3. **盤本地知識**（事實類，工具查、不問使用者；避免重複造輪 / 重建 REF；順序 RAG→grep→外部）：
   - `mcall doctor` 通 → `mcall vec query --source-type rsx_ref "<語義查詢>" --top-k 8`
     （語義搜既有 `.rsx` 知識；`rsx_ref` 是 **catch-all** 含 REF + ADR + Finding + drift-hunt + openspec archive 過去 change artifacts + main specs；結果按 id 前綴 **REF- / ADR- / F-** 分組看）
   - 再 grep `.rsx/knowledge/` 補關鍵字（**grep = keyword-only、非語義**，別誤當等價）
   - 專案有 `.rsx/literature/` → 補一輪 `mcall vec query --source-type literature "<語義查詢>"`（≥2 種措辭；
     LIT 文獻卡住獨立 collection，只查 rsx_ref 永遠看不到它們）
   - `mcall` 不在 / doctor FAIL → 純 grep（標明只做關鍵字匹配）
   - mcall stdout 透傳 OK、不必降級直呼 venv
   - 專案有 `experiments/` → grep 一輪既有 EXP 卡（標題／`primary_metric`），命中則列出供參考（資訊面向、不強制決策——供 user 判斷是否與本次探索相關，非機械 skip）
4. **站在巨人肩膀**（事實類，工具查、不問使用者）：主代理 router + scout pool 模式找現成 / prior art（**不再 inline WebSearch 拉雜訊進主 ctx**，詳見下方 § scout pool）。
5. **攤方案定案**（決策類）：把「用現成 / 自己做 / 結合優點」附取捨呈現給 user 拍板——需要正式單/多選阻斷決策時 SHALL 用 `AskUserQuestion`（同上白話＋選項式＋寫後果＋推薦排第一），否則對話中直接攤、讓 user 選。**未達共識前 MUST NOT 進入本步**（「共識」指使用者已明確回覆決策題，非 AI 自行判定「應該夠清楚了」）。

### 好壞問句對照（提問紀律範例）

- ❌ 壞：「這裡要不要考慮 crossref 雙向回填的 schema 相容性？」（術語堆疊、純文字開放式、要使用者自己解碼）
- ✅ 好（`AskUserQuestion`）：「這個東西之後如果要跟別的資料互相對照，你想現在就先把底打好、還是先做一個能用的版本、以後真的需要再補？」
  選項：「先打底（推薦，之後改起來省力）」／「先做能用的（現在快、以後可能要重工）」——每個選項都寫清楚選了會怎樣。

## scout pool — 第 4 步「站在巨人肩膀」執行協定

**為什麼**：主代理 inline 跑 WebSearch / WebFetch / 各通道 → 原始 noise（HTML、清單、低訊號 hits）直接污染主 ctx。改 router 派 child scout 蒸餾後，主 ctx 只進入結論（500-1500 token / 報告），原始 noise 留 child ctx。Anthropic 心智模型：「Will I need this tool output again, or just the conclusion?」只要結論 → 委派。

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換，如 Codex 環境）：plugin 根 = 本 SKILL.md 所在目錄的上上層（`<plugin根>/skills/<name>/SKILL.md`）；本機安裝下即 `C:/sle`（分發到他機時以實際安裝根為準）。MUST NOT 把含未替換變數的命令原樣丟進 shell——先組出絕對路徑再執行。

### 4 個 scout（v1）

| Scout | 通道 | 預設/啟用 | prompt 模板 |
|---|---|---|---|
| **tech** | Exa / GitHub / Jina / WebSearch | 預設候選 | `${CLAUDE_PLUGIN_ROOT}/prompts/scouts/tech.md` |
| **lit-light** | aero search --limit 8 挑 3-5 篇（不下載、不抽圖、不入庫）| 預設候選 | `${CLAUDE_PLUGIN_ROOT}/prompts/scouts/lit-light.md` |
| **community** | Reddit / Twitter / V2EX / WebSearch | 啟用候選（user 明說口碑 / gotcha 才派）| `${CLAUDE_PLUGIN_ROOT}/prompts/scouts/community.md` |
| **video** | 首選 `video-summarizer` skill；skill 不可用降級 agent-reach YouTube/B站 | 啟用候選（user 明說影片 / talk 才派）| `${CLAUDE_PLUGIN_ROOT}/prompts/scouts/video.md` |

> ⚠️ **不再有 code-scout**——盤本地知識在第 3 步主代理本體做完了，第 4 步再派 code-scout 是重複勞動（第 3 步 mcall 走 stdout 透傳，無需降級鏈）。

### 觸發啟發式

| 問題形狀 | 派誰 |
|---|---|
| 範圍**廣** + 要候選比較（工程方向）| tech（單）|
| 學術 / 方法論相關 | tech + lit-light（並行 2）|
| 純文獻問題 | lit-light（單）|
| user 明說「網路上口碑怎樣 / 有什麼坑」| tech + community（**swap lit-light，保持 2**）|
| user 明說「有沒有 talk / 教學影片」| tech + video（**swap lit-light，保持 2**）|
| user 明說「徹底盤一遍 prior art」| **fan-out 升級**（見下方紀律）|

> ⚠️ **派 ≥ 3 scout 必觸發 fan-out cost gate**（見下方「v1 cost 上限」段）。啟用 community / video 預設 swap 而非疊加，避免靜默繞 cost gate。若 user 想要 3 個（如 tech + lit-light + community）→ 必須先攤 cost 拍板。
| 單點查證 / 範圍窄 / 只要一個答案 | **不派 scout**，主代理 inline 用 WebSearch + agent-reach 即可 |

### 並行 dispatch 紀律（Opus 4.8 反惰性）

挑出 **≥ 2 個 scout** 時 SHALL **同一訊息內並行 dispatch**（多個 Agent tool call 同 message block），MUST NOT 序列等回應再派下一個。
（Opus 4.8 預設較少自動開 subagent + 傾向序列；不明寫會浪費並行紅利。）

### v1 cost 上限 + fan-out 升級

- **v1 預設最多 2 scout 並行**——絕大多數 explore 用 tech 或 tech+lit-light 已夠
- **fan-out ≥ 3** SHALL 先攤預估 token cost 給 user 拍板才派；觸發場景 = user 明說「徹底盤一遍 / 360 度看」
- 若 fan-out 後 lit-light 命中強訊號 + user 顯然要往深做 → **主代理結合主 ctx 判斷**是否 offer 升級 `/sle:lit`（文獻深探：下載全文→建 LIT 卡→入庫；user 拍板才升）；scout 端 MUST NOT 自己加「建議升級」段（child ctx 看不到主對話、無資訊判斷）

### dispatch 前自檢（共同信封強制欄）

派 scout 前主代理 SHALL **自檢共同信封**：
- 一句話 what：{{ONE_LINE_WHAT}}
- why-now：{{WHY_NOW}}
- 決策準則：{{DECISION_CRITERIA}}
- 本機已盤過的知識：{{LOCAL_KNOWLEDGE}}

**`一句話 what` 或 `決策準則` 空白 → MUST NOT 派 scout**，改先補假設或向 user 校準。
（scout prompt 開頭已加 `INVALID_BRIEF` 兜底，主代理漏自檢時 scout 端拒收。）

### hint：外部搜尋通道

外部搜尋優先試 `agent-reach doctor` 列出的活通道，特別是 **Exa 語意搜尋**（取代部分 WebSearch、命中率高）。tech-scout / community-scout / video-scout 的通道路由已寫在各自 prompt，主代理不必逐通道指揮。

## Milestone 錨定（offer 制、**高閾值**、user 決定）

探索收尾若浮出 **milestone-level 大方向**（跨多 change、幾週生命週期、非單一 change 內 task）→ offer user 寫入 `.rsx/notes/status.md` 的 MISSION 段（4 欄位：目標 / 為什麼 / 完成判準 / 開始於）。對標 REF offer 模式：高閾值（值得跨 change 持有的方向才 offer）、user 拍板才寫、非 gate 非強制。純單一 change scope / 無跨 change 戰略意涵 → **MUST NOT** offer（防 offer 疲勞）。

User 拍板「是」→ AI 覆寫 MISSION 段（ship 收尾 MUST NOT 動 MISSION、需手動 explore offer 才覆寫）。
User 拍板「否」/「暫不寫」→ 不寫、不重複 offer。
Milestone 結束 → user 顯式喊「milestone X 完成」清空 MISSION 段 / 或 explore 定下新 milestone 取代。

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
- 還沒對齊就**不准往下**——這階段慢下來是設計目的。**決策類問題未達共識（使用者已明確回覆，非 AI 自行判定「應該夠清楚了」）前 MUST NOT 進入第 5 動作「攤方案定案」、MUST NOT 交給 `/sle:plan`。**

> 想不清楚時可手動 `/sle:muse`（借異質雙臂換角度、深挖問題或方向 divergence check），純選用、不改本流程。
> 決定點多、彼此有依賴、需要逐題逼問式收斂時，若已裝 `mattpocock-skills` 可手動 `/grill-me`（裸指令、不帶 plugin 前綴）
> （跟 muse 不同：muse 補角度不下判斷，grilling 每題給推薦答案、逼你確認到收斂），純選用、不改本流程。
