<!--
sle drift-hunt 落檔模板（每 hunt 一檔，落 .rsx/drift-hunts/<id>.md）

id 格式：
  - change 內部呼叫（/sle:plan 或 /sle:ship） → <change-name>.md
  - 同 change 重跑 → <change-name>-2.md / <change-name>-3.md（加序號）
  - ad-hoc 獨立呼叫 → adhoc-<YYYYMMDD-HHMM>.md（時間戳）

主代理職責：
  1. 派 hunter 臂跑出 findings 表（首臂依主駕駛：Claude 開車 codex 首發、Codex 開車 claude 首發；或末端 Explore fallback）
  2. 依 type 分流驗證（literal → grep / contract → 讀邏輯）刷掉湊數
  3. 寫入本模板對應欄位、verdict 段紀錄驗證結果 + 已修清單
-->

---
id: <change-name>                    # change-name 或 adhoc-YYYYMMDD-HHMM
title: <一句話標題>                   # 索引器要求欄位，缺此欄該卡片不會進 RAG；例：「add-dark-mode 連帶影響掃描」
date: 2026-MM-DD                     # ISO 日期
scope: <change 名 或 ad-hoc 描述>     # 報告 frontmatter 的 scope；與下方 finding 表逐條的 finding scope（current-change|unrelated|unknown）不同
hunter: codex                        # codex | gemini | claude | claude-explore-fallback | codex+gemini | claude+gemini（雙臂並行、臂集合依主駕駛）
findings_count: 0                    # 主代理驗證後的「真實漂移數」（非 hunter 原報數）
---

# Drift Hunt: <scope 摘要>

## Hunter 原始清單（高 recall，沒有最低數量；寧多報、由主代理驗證刷掉湊數）

| file | line | old_ref | why（≥15 字，含建議去處） | type | scope |
|---|---|---|---|---|---|
| <path/to/file> | <行號 或 區段> | <舊引用字面 或 問題描述> | <為何這是漂移、scope 歸因、建議搬去哪> | literal \| contract | current-change \| unrelated \| unknown |
| experiments/notes.txt | 1 | 根目錄散落資產 | `experiments/` 白名單違規；本次 change 新產生，建議移入 `experiments/shared/` | contract | current-change |
| experiments/harness.py | 12 | 根目錄散落共用腳本 | `experiments/` 白名單違規；共用腳本應搬入 `experiments/shared/` | contract | current-change |

> **type 兩值定義**：
> - `literal`：字面引用過時——舊路徑、檔名、函式名、token 寫死、**grep 抓得到**。例：把 `skills/explore/SKILL.md` 改名 `think/SKILL.md`，但 `README.md` 結構圖還寫 `explore`。
> - `contract`：契約 / 邏輯漂移——承諾或語意變了，但說明 / 上游 / 下游沒跟上、**grep 抓不到、要讀邏輯**才知不一致。例：把 `/sle:plan` 改成不再呼叫 `opsx:propose`，但 `CLAUDE.md` 還寫「plan 進入 opsx:propose」。

## 主代理驗證（依 type 分流）

| 原條目 | 驗證手段 | 結果 |
|---|---|---|
| <條目 ref，如 file:line> | literal → `grep "<old_ref>" <path>` / contract → 讀 <相關區段> | 真實 ✅ / 湊數刷掉 ❌（理由：...） |

## Verdict

- **真實漂移**：N 條
- **湊數刷掉**：M 條
- **阻擋 N 項**：阻擋只指「驗證表屬實且仍未修」；對白名單佈局違規還必須是 `scope: current-change`。`scope: unrelated|unknown`、已修、駁回、預期落差不算阻擋
- **主代理已修**：
  - `<file:line>`：<一句話描述修了什麼>
  - `<file:line>`：<...>
- **未修留待**：
  - `<file:line>`：<原因，例「等下一個 change」、「已開 BACKLOG 追蹤」>
- **是否阻擋下一階段**：否（全已修 / 留待非關鍵）/ 是（嚴重 contract 漂移未解，回 plan 重評）

<!-- 若是 plan 預掃 → 附進 proposal.md 給雙臂審查看到；若是 ship 驗掃 → ship 出口前 user review。 -->
