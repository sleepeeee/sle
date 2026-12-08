# impl-I2：探索循環、三模式、呈現（Claude 候選）

工作樹 `C:/sle-redesign-claude`，未 commit、未 bump。依 design.md §1、§2、§5、§6。

## 改動表（舊規則 → 新規則 → 為何安全）

| 檔 | 舊 | 新 | 保留的保護 |
|---|---|---|---|
| `skills/explore/SKILL.md` description | 「六動作全跑、沒有快速通道」「先前討論過不算數」 | 觸發條件導向（模糊方向、未定案、plan/ship 發現方向可能錯） | 觸發面反而變寬（含回流入口） |
| explore 中心思想 | 慢在這裡、每次從頭走完 | 限制「怎麼宣稱自己對」不限制「怎麼找答案」；只問會改變決策的題；不靜默替選；工具壞要講 | 工具壞要講、不靜默替選（interactive 保持）、未驗證標候選 |
| explore 流程 | 六固定動作（意圖逆推必問、why-now、盤本地、scout 必派、muse 必跑、攤方案） | 問題樹（事實／偏好／授權／需實測）→ 前沿 → 答後重算 → 挑戰假設 → 出口；無固定問數步數 | 本地盤點（mcall→grep→EXP 卡）保留為事實節點查法並寫明「不拿印象代替」精神（降級要標只做關鍵字）；muse 仍「先告知花額度」；「想法／待驗證事實分開、未驗證事實不進決策」保留；muse 不採納路線要列 |
| explore probe | explore 不能試算 | 授權內開 `probe-<slug>/`，結果只當候選假說，確認要新預登記與新資料 | 不得當確認證據；超授權或花錢＝硬停；算力依專案規則 |
| explore 代決 | 決策題沒明確回覆就不進 plan | 依模式（autonomy.md）：interactive 偏好取捨仍必問；assisted／autonomous 僅授權範圍內代決並留 AI-PROXY | interactive 行為不變；硬停清單任何模式不可代決 |
| 提問紀律、Milestone 錨定、知識錨定 | 原文 | 原文（Milestone 僅加一句「改使命屬硬停」） | 知識錨定語意未動（plan/ship/muse/debug 指向不斷） |
| explore 出口 | 一句 what＋簡列做了什麼 | 共享理解摘要（已解／未解／風險／授權／AI-PROXY）＋一句可偽證 what＋實際做了什麼（含角色回程與 `fallback`）；呈現依 presentation.md | 研究 claim 可偽證句保留；誠實揭露降級保留 |
| `about/references/autonomy.md`（新） | 無統一模式；代決三處各寫（plan:14、autopilot:66、research-run） | design §2 全部：模式表、切換規則、硬停清單、AI-PROXY 格式與否決回寫、回 explore 的邊 | 硬停含付費、不可逆、判準改動、實體實驗、使命、憑證／權限／資安；AI 不自升級、沒回應不是同意 |
| `about/references/presentation.md`（新） | 無 | design §5 | 示意圖標「示意」；標示觀察／推論／候選等防來源混淆 |
| `plan/SKILL.md` | 代決「記進處置摘要」；核心目標不可改；入口只讀 status/BACKLOG | 代決改 AI-PROXY 格式；入口先讀 explore 出口摘要與 AI-PROXY（授權沒涵蓋的不預設放行）；核心目標不自行改，方向可能錯時回 explore（依模式問／AI-PROXY／PAUSE）；出口引用 presentation | PAUSE 風險清單、三輪、審查機制全未動 |
| `ship/SKILL.md` | 假設錯 PAUSE；「本步不花錢」 | 假設錯依模式回 explore 或 PAUSE；FAIL→PAUSE 補「確認是方向錯就回 explore」；ship 內代決用 AI-PROXY；explore probe 結果只當候選輸入，不重跑也不當放行證據 | 審查、land、Git、閘門、起跑單規則全未動；「本步不花錢」未放寬 |
| `autopilot/SKILL.md` | MUST NOT 接 explore；顧問採納記三欄 | autopilot 本身仍只跑 tasks；「開始」不是探索授權，要使用者另外明示探索範圍才可回 explore（AI-PROXY、目標清單仍凍結）；三欄改 AI-PROXY（欄位等價） | 起跑單、花錢、Git、凍結目標清單、僅 Claude Code 全未動 |
| `about/SKILL.md` | 無 explore 模式說明（原文無「六動作」字樣） | 中心思想加第 7 點：explore 依缺口、模式與 AI-PROXY 指向 autonomy.md、呈現指向 presentation.md、probe 只是候選來源 | 其餘不動 |
| `consolidate/SKILL.md` | agentsview 絕對路徑 `C:/Users/a2519/...`；F099、F532、F127；2026-12-02 實測；碩班專案、`~/.agent-rules` | 路徑改 `AV=agentsview`（附找不到的指引）；事故編號與日期敘事刪，規則保留（換兩種說法查、快照檢索不能驗新卡、靠工具訊號不靠文字規則）；專案專屬措辭改通用 | 增量、三種收錄物、來源分級、不擴權、游標、先查再寫、可被找到檢查全保留 |
| `README.md` | 「第 4 步 scout pool」、tech/community/video scout、lit-scout-light | 改 `prior-art`／`lit-scout`／`falsifier`（依缺口派）；主線描述補三模式一句 | 安裝與前置不動（README:59 aero 硬編碼路徑非本任務範圍，未動） |

## 量測（bytes，`wc -c`）

| 項目 | 改前 | 改後 |
|---|---|---|
| explore SKILL.md | 8,567 | 7,975 |
| explore description 行（含前綴與換行） | 455 | 350 |
| 觸發 explore 預設必讀（interactive、不派工） | SKILL 8,567＋scout-pool 2,996＝11,563 | SKILL 7,975＋presentation 1,078（出口才讀）＝9,053 |
| 條件讀 | scout 範本 tech 2,724＋lit-light 3,704（預設派）、rigor 5,327、muse 4,610 | delegation.md 3,027（要派角色才讀）、autonomy.md 2,319（模式非 interactive 或要 AI-PROXY 才讀）、rigor、muse 同前 |
| about/SKILL.md | 5,586 | 6,074（每次載入的 about 僅加 +488） |
| plan／ship／autopilot／consolidate／README | 10,793／21,086／13,634／6,772／10,272 | 11,306／21,527／13,913／6,752／10,596 |

說明：explore 熱路徑縮短靠的是「拿掉必讀的 scout-pool／scout 範本」與刪掉固定儀式，不是把文字搬進必讀 reference。下游各檔略增（共約 +1.8 KB），都是 AI-PROXY／回 explore 的邊，換來單一正本；delegation.md 為 I1 檔，尺寸取目前工作樹。

## 未完成與風險

- 未驗證：只做了靜態檢查與位元組量測，沒有實際跑 explore 循環的行為測試（沒有可執行 harness，也不花錢）。
- `skills/research-goal/**`、`research-run/**`（I3）仍含「載入 explore 六動作」與「使用者不在場不得提問」的舊語；需 I3 改成引用 autonomy.md，否則出現兩套代決說法。`muse/SKILL.md`（I4）的「explore 第 5 動作固定跑一次」同理，以及 `prompts/muse.md`。
- explore 引用 `references/delegation.md` 的角色名與信封是依 design §3；若 I1 最終檔改名需對一次。
- assisted 的「類別」由使用者原話決定，沒有機器可讀授權紀錄（design 未要求，維持文字契約）。
- plan 的「三輪」、ship 的「兩輪」數字重複等其他 inv-core 問題不在本線範圍，未動。
- 未 bump 版號、未 commit；本線改的是會分發的 skill，主代理統一 bump。
