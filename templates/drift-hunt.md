<!--
sle drift-hunt 落檔模板（每 hunt 一檔，落 .rsx/drift-hunts/<id>.md）

id 格式：
  - change 內部呼叫（/sle:plan 或 /sle:ship） → <change-name>.md
  - 同 change 重跑 → <change-name>-2.md / <change-name>-3.md（加序號）
  - ad-hoc 獨立呼叫 → adhoc-<YYYYMMDD-HHMM>.md（時間戳）

主代理職責：
  1. 派 hunter 臂跑出 findings 表（首臂依主駕駛：Claude 開車 codex 首發、Codex 開車 claude 首發；或末端補位 subagent）
  2. 依 type 分流驗證（literal → grep / contract → 讀邏輯）刷掉湊數
  3. 寫入本模板對應欄位、verdict 段紀錄驗證結果 + 已修清單
-->

---
id: <change-name>                    # change-name 或 adhoc-YYYYMMDD-HHMM
title: <一句話標題>                   # 索引器要求欄位，缺此欄該卡片不會進 RAG；例：「add-dark-mode 連帶影響掃描」
date: 2026-MM-DD                     # ISO 日期
scope: <change 名 或 ad-hoc 描述>     # 報告 frontmatter 的 scope；與下方 finding 表逐條的 finding scope（current-change|unrelated|unknown）不同
hunter: codex                        # 實際執行掃描的臂（含降級後、MUST NOT 只在正文敘述降級而欄位留首發臂）——**依組合規則產生、MUST NOT 用固定列舉**：單席為 `<席位>`，雙席為 `<席位1>+<席位2>`（依派發順序）；每個 `<席位>` 為該席位實際執行者——外部臂成功時填原臂名（codex／gemini／claude），由補位 subagent 承接時填 `<原席位名>-subagent-fallback`。**前綴依被替換的原席位而非執行者**：Claude driver 的兩席是 codex／gemini，故 Codex 席位補位為 `codex-subagent-fallback`（不是 `claude-`）。例：codex+gemini、codex-subagent-fallback+gemini、codex-subagent-fallback+gemini-subagent-fallback（雙臂並行、臂集合依主駕駛）
raw_count: 0                         # 送交主代理驗證的條數：單臂＝hunter 原始回報數；雙臂＝同輪 file+line 初篩後以語意鍵（同 type＋同 file＋old_ref/failure scenario 語意相同）覆核之條數——語意同而行號異可合併並保留雙臂 evidence、無法可靠判定同一時 MUST NOT 合併而各自計數（fail 朝多計）；若驗證後群組內 evidence outcome 不一致而拆分，SHALL 重算為最終驗證列/群組數
new_true_count: 0                    # 驗證表 outcome=new-true 的列數（真實且非與本 invocation 既往輪次重複）；由 outcome 對帳產生、MUST NOT 自由心證填數；與 raw_count 語意 MUST NOT 互換
---

# Drift Hunt: <scope 摘要>

## Hunter 原始清單（高 recall，沒有最低數量；寧多報、由主代理驗證刷掉湊數）

| file | line | old_ref | why（≥15 字，含建議去處） | type | scope |
|---|---|---|---|---|---|
| <path/to/file> | <行號 或 區段> | <舊引用字面 或 問題描述> | <為何這是漂移、scope 歸因、建議搬去哪> | literal \| contract | current-change \| unrelated \| unknown |
| experiments/notes.txt | 1 | 根目錄散落資產 | 實驗目錄（`.rsx/sle.lock` 的 `experiments_dir`，未設定時為專案根 `experiments/`）白名單違規；本次 change 新產生，建議移入其 `shared/` | contract | current-change |
| experiments/harness.py | 12 | 根目錄散落共用腳本 | 實驗目錄白名單違規；共用腳本應搬入其 `shared/` | contract | current-change |

> **type 兩值定義**：
> - `literal`：字面引用過時——舊路徑、檔名、函式名、token 寫死、**grep 抓得到**。例：把 `skills/explore/SKILL.md` 改名 `think/SKILL.md`，但 `README.md` 結構圖還寫 `explore`。
> - `contract`：契約 / 邏輯漂移——承諾或語意變了，但說明 / 上游 / 下游沒跟上、**grep 抓不到、要讀邏輯**才知不一致。例：把 `/sle:plan` 改成不再呼叫 `opsx:propose`，但 `CLAUDE.md` 還寫「plan 進入 opsx:propose」。

## 主代理驗證（依 type 分流）

| 原條目 | arm | source_ref | 驗證手段 | 結果（證據摘要） | validated_scope | outcome | merged_from |
|---|---|---|---|---|---|---|---|
| <條目 ref，如 file:line> | codex/gemini/claude（該條原始來源席位；由補位 subagent 承接時仍填**原席位名**並註 `via-subagent`） | <該臂原始輸出/trace 的定位> | literal → `grep "<old_ref>" <path>` / contract → 讀 <相關區段> | 真實 ✅（證據摘要）/ 湊數 ❌（理由：...） | current-change / unrelated / unknown | new-true / repeat / rejected | <合併時逐筆 `被併入原條目 ref（arm:source_ref）— 理由`（見下方欄位規則）；未合併留空> |

> **欄位規則**：
> - `validated_scope`（真實漂移的歸因）與 `outcome`（分類計數）是**兩個獨立維度**，語意 MUST NOT 互換；真實但 `unrelated`／`unknown` 的條目**不得**以 `rejected` 取代其 scope。
> - `outcome` 三值：`new-true`＝真實且非與本 invocation 既往輪次重複；`repeat`＝重複，SHALL 在 `結果` 或本列附既往輪次報告檔名＋條目比對證據，無證據 MUST 填 `new-true`；`rejected`＝湊數／誤報，附理由。
> - **雙臂可重算 raw_count**（一列＝一個語意群組＝一個真實 finding；`raw_count`＝群組總數）：主列的 `arm`／`source_ref` 記該群組**主 evidence** 的來源臂與定位；先 file+line 初篩、再語意鍵（同 type＋同 file＋old_ref/failure scenario 語意相同）形成候選群組。合併群組時，`merged_from` **SHALL 用結構化格式逐筆列出每條被併入的原始 evidence**：`<被併入原條目 ref>（<arm>:<source_ref>）— <語意鍵/合併理由>`，使讀者能由「主列 arm/source_ref ＋ merged_from 各筆 arm/source_ref」還原**每條原始 evidence** 的來源臂與定位（對齊 spec「為每條原始 evidence 記錄 arm/source_ref」）。合併群組內若任一原始 evidence 的驗證結果不同（一條成立、另一條湊數／誤報），MUST 拆分為獨立列與 outcome、`raw_count` 於拆分完成後重算為最終群組數；只有所有成員結果一致才可合併計一群組（避免真 finding 掩護 rejected evidence）。

## Verdict

- **raw_count**：N 條（送驗條數；下方三類細目合計 SHALL 等於此數）
  - **新真（outcome=new-true）**：a 條 ＝ `new_true_count`
  - **重複（outcome=repeat）**：b 條（每條附既往輪次報告檔名＋條目比對證據）
  - **駁回（outcome=rejected）**：c 條（湊數／誤報，附理由）
- **阻擋 N 項**：阻擋只指「驗證表屬實（outcome≠rejected）且仍未修」；對白名單佈局違規還必須是 `validated_scope: current-change`。`validated_scope: unrelated|unknown`、已修、駁回、plan 階段 apply 前預期落差不算阻擋
- **主代理已修**：
  - `<file:line>`：<一句話描述修了什麼>
  - `<file:line>`：<...>
- **未修留待**：
  - `<file:line>`：<原因，例「等下一個 change」、「已開 BACKLOG 追蹤」>
- **是否阻擋下一階段**：否（全已修 / 留待非關鍵）/ 是（嚴重 contract 漂移未解，回 plan 重評）

<!-- 若是 plan 預掃 → 附進 proposal.md 給雙臂審查看到；若是 ship 驗掃 → ship 出口前 user review。 -->
