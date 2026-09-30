---
name: about
description: SLE 的設計動機、契約與職責分界參考，外加雙臂的操作 runbook。需要知道 sle 為什麼這樣設計、審查工具怎麼分工、知識產出落在哪個階段、跟 srsx 怎麼相容時查閱；**外部審查臂（codex／gemini／claude）跑起來看不到進度、掛住、逾時、exit 非 0 時，失敗分診表也在這裡**（`references/council.md` 第一節）。本 skill 不動任何檔案。
---

# sle / about — 設計與契約參考

跨切設計參考，本 skill 自己不動檔案。**但 [references/council.md](references/council.md) 的第一節是雙臂的操作 runbook**——監看指令、live log 檔名規則、九條失敗分診、`turn_failed_reason` 與 `LADDER-SUMMARY` 怎麼讀。各 skill 的 SKILL.md 只內嵌最小操作段，完整分診表只有那一份。

**正在跑 review／drift-hunt／muse 而臂沒有回應、逾時或 exit 非 0 → 直接跳那一節，不用讀完本檔。**

## 理念：保留靈魂、砍掉儀式

留：釐清需求、找現成方案、異質模型對抗審查、漂移掃描、可追溯（產出兼容 `.rsx`）。
砍：Tier 分流、checkbox 階段、機械 gate、ledger／enum、`check_*` 關卡、crossref 回填。

**時間分配理想：80% 想清楚 / 探索邊界 / 建計劃，20% 做。**

## 房規：打不通就留空值，不冒充過關

打不通就誠實記為未知：檢查、探測、審查遇到工具不可用、逾時或無法判定時，SHALL 記錄為未知／未查證，MUST NOT 用預設值或樂觀假設冒充已過關。

## 流程哲學：review 阻擋、drift-hunt 提供資訊

| 工具 | 在幹嘛 | 在流程裡的地位 |
|---|---|---|
| `/sle:review` | 異質模型各持反方挑毛病；plan 審計劃、ship 審實作，也可獨立呼叫 | 唯一阻擋點 |
| `/sle:drift-hunt` | 只讀列出連帶影響與漂移，主代理核實後落檔 `.rsx/drift-hunts/<id>.md` | 提供資訊，不阻擋 |

審查席位一律是主代理以外的 agent。同一個模型審自己剛寫的東西，會原封不動複製自己的盲點，所以臂集合依主駕駛路由：Claude Code 開車召 codex ‖ gemini、Codex 開車召 claude ‖ gemini。

外部臂失敗時維持席位數量，降級階梯見 [references/council.md](references/council.md)。

機械關卡只有一個：`openspec validate --strict`（archive 前；openspec 不在則人工對齊，不死鎖）。另有提示層停點：花錢／長跑計算在第 4 步後等使用者看過起跑單點頭才開跑。其餘靠 skill 契約與既有 log／trace 回溯，不新增 workflow runner、狀態機或 ledger。

council.py 的呼叫參數、各臂差異、exit code 與背景索引 hook → 見 [references/council.md](references/council.md)。

## 研究情境協調入口

研究交接見 [`/sle:research-goal`](../research-goal/SKILL.md) 與 [`/sle:research-run`](../research-run/SKILL.md)。只有使用者明示在本對話執行時，核准的 goal 正文才經 plan 放入 OpenSpec `design.md`、步驟放 `tasks.md`；本機精確 scope 提交、完成後歸檔、不自動 push，仍受宿主權限與專案更嚴格的 asset／RAG／資料規則限制。假設未成立、工具故障、流程完成與索引健康分開記。

[`/sle:rigor`](../rigor/SKILL.md) 與 [`/sle:research-run`](../research-run/SKILL.md) 是**被載入的技能**，不列入下方工具型 skill 表：rigor 是跨情境的思考素養正本（防錨定、找方法、五問、分析習慣、證據與誠實），由 explore 攤方案前、plan 修正計畫前、debug 寫根因假設與第二次修復失敗時、exp 過設計站時與研究 goal 載入，只改變那一刻怎麼想，不改任何流程或輪次；research-run 是研究 goal 接收者與 execute 模式的流程記帳（SLE 路由、審查輪次、票根、沉澱、總表）。

## 工具型 skill（不參與 ship 收尾）

| skill | 幹嘛 | 產出 |
|---|---|---|
| `/sle:muse` | 借異質模型換角度：早喊拆問題挑假設、晚喊補替代路徑與盲區。explore 第 5 動作固定跑一次，其餘時候手動喊 | 不落檔；真洞經驗證後才依當下寫卡規則寫 REF |
| `/sle:lit` | 多主題批量文獻深探：搜尋 → recall-first 過濾 → 主代理序列下載驗檔 → PaddleOCR-VL 轉檔（md＋圖）→ 子代理並行建三層卡 + graph fragment → RAG 索引 | `.rsx/literature/` LIT 卡 + RUN log + `figures/<cid>/manifest.json` + 圖檔 + `.rsx/run/graph-fragments/<cid>.json` |
| `/sle:exp` | 陪一個實驗走完一生：設計站六問 → 開卡 → 跑 → 收卡 | 實驗目錄（`.rsx/sle.lock` 的 `experiments_dir`，未設定時為專案根 `experiments/`） |
| `/sle:fig` | 把結果畫成圖、或把圖放進報告／知識卡之前的八條鐵則、落點與 caption 寫法 | 圖（PDF＋SVG）＋產生它的腳本，落實驗目錄的 `EXP-NN_<slug>/figures/` 或 `.rsx/knowledge/figures/<slug>/` |
| `/sle:autopilot` | 使用者離場時接管 `plan` 續跑與 `ship`（**不接 `explore`**）；岔路改呼叫 `council.py` 取兩個異質臂的顧問意見後主代理拍板。**僅使用者顯式呼叫、僅 Claude Code** | 只改工作樹檔案，不 commit／archive／push；唯一例外是出發前簽好的條件式起跑單範圍內的花錢計算；收尾報告列做了什麼／卡點／決策／改動檔 |
| `/sle:debug` | 原因不明或重複出現的 bug 結構化排解：重現 → 最小化 → 看中間輸出 → 對照文件，根因未確認不准提修法；連續三次修復失敗轉懷疑架構 | 不落檔；值得記的教訓照一般門檻寫 Finding/REF |

## 產出時機地圖

| 資產 | 誕生於 | 機制 |
|---|---|---|
| REF | explore／plan／ship 任一階段 | 達門檻當下寫、`source:` 標確定程度（official-docs／experiment／inferred），ship 判定 |
| ADR | `/sle:plan` 架構級拍板當下（ship 兜底） | 判斷觸發 |
| Finding | explore／plan／ship 任一階段 | 有門檻；當下寫 `status: tentative`，ship 第 6 步判定 confirmed／disproved |
| LIT 卡 + RUN log | `/sle:lit` | 批量入庫是該 skill 本職，非 offer 制 |
| EXP 卡 | `/sle:exp` | 開實驗就開卡，過程層永不刪 |
| 圖與產生它的腳本 | `/sle:fig` | 要畫圖才產；不是 offer 制，但也不自動產——有東西要畫才畫 |
| 研究goal契約與核准分支 | 預設 `/sle:research-goal` 只交付單一 `/goal`；明示本對話執行時 → `/sle:plan` | 接收者執行期即積極沉澱：結論、失敗經驗與附證據的卡點都建卡或更新舊卡（依 `sle:research-run`），status/log 保存題目進度與分支 |

各資產的 schema 與寫法在 explore / plan / ship / lit 各自檔內。

## sle ↔ srsx 交換契約

原則：架構、功能、產出的「種類與相容性」一樣（非逐字相同）；過程可重設計，srsx 也可為配合 sle 而改。

`/sle:init` 產出 `.rsx/` 最小骨架，刻意不產出 srsx 內部機械，並用 `sle.lock` 而非 `rsx.lock`——這樣裝了 srsx 之後 `rsx init` 會乾淨認養，不誤判成壞掉的 rsx 專案。

完整契約、notes 三檔結構、handoff 流程、`.rsx/` 根目錄白名單與追溯落點 → 見 [references/rsx-exchange.md](references/rsx-exchange.md)。`.rsx/` 是 SLE 資料目錄，不是可切換的工作流程。

## 全域規範

繁體中文溝通 / 文件 / 註解；程式識別符英文。UTF-8 無 BOM。
