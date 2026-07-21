---
name: ship
description: 實作要收尾歸檔時可主動建議 — 審查＋驗掃＋歸檔＋索引
---

# sle / ship — 做 + 收尾（盡量自主）

> 前提：`/sle:plan` 已拍板。哲學：外科手術式修改、只動該動的。繁中溝通、識別符英文。
> **追溯前提**：第 6 步寫入 `.rsx/`——若專案無 `.rsx/`，先 `/sle:init`（否則追溯寫入會失敗）。

## 0. 完整流程總覽（進來先讀完這段，別急著動手）

ship = 固定 7 步序列 + 出口，順序不可調、**沒有一步能因「這次改動小」被自行跳過**。
先讀懂整張圖，每步細節在對應章節按需展開（§N），做完一步回來打 [x]。

| # | 步驟 → 這步在做什麼 | 完成條件 / 紅線 | 打勾 | 細節 |
|---|---|---|---|---|
| 1 | **實作** → `opsx:apply` 照 tasks.md 做；debug 按根因順序；含訓練/評估 → 走 `/sle:exp` | 測試過；FAIL 連兩次且假設可能錯 → PAUSE 問 user | [ ] | §1 |
| 2 | **雙臂審實作** → `/sle:review`（異質雙臂並行、臂集合依主駕駛）挑實作毛病 | 衝突攤牌 → 修；跑完 append `review_done` | [ ] | §2 |
| 3 | **漂移獵人驗掃** → `/sle:drift-hunt` 找寫死舊路徑/失效引用/相容 | 落檔 `.rsx/drift-hunts/`；跑完 append `drift_hunt_done` | [ ] | §3 |
| 4 | **機械關卡** → `openspec validate <change> --strict` | 通過（未配置 → 人工對齊、不死鎖） | [ ] | §4 |
| 5 | **歸檔** → `opsx:sync` → `opsx:archive` | 兩者皆執行 | [ ] | §5 |
| 6 | **產出捕捉 + commit** → Finding/ADR/REF（有門檻）、status.md、log.md | 寫完 → `git commit -m "sle ship: <change>"` | [ ] | §6 |
| 7 | **Post-ship 兜底索引** → 前景呼叫 auto-index helper（standalone、與 hook 同鎖互斥） | mcall 不可用 → 略過、不卡收尾 | [ ] | §7 |
| ✔ | **出口** → 一句話（做了什麼/結果/踩坑/追溯）+ 一句 retro | — | [ ] | 出口 |

> 🔴 **不可跳過紅線**：step 2（review）、step 3（drift-hunt）是硬紅線，MUST NOT 因
> 「改動小 / 有把握 / 趕時間」自行判斷可略——這兩步跑完各自 append 的 guard 事件，是
> commit（step 6）能過機械閘門的前提，省了它們 commit 會被擋。**若真判斷某步不適用**：
> SHALL 明說哪步、為什麼、徵得 user 同意才跳，不得默默省略。沒真跑卻 append 事件視同違反契約。
>
> **打勾語義**：打勾 = 每完成一步在對話內明文報告（如「✅ 第 2 步 review 完成」）、非改檔、`[ ]` 僅視覺參考。
> **定位**：本表是**提示層第一道防線**（治判斷失誤/偷懶）；不宣稱能防謊報或目標專案 hook 失效（那屬機械/版本層）。
> step 2/3 打勾**有既有 commit hook 機械兜底**（打勾＝guard 事件＝commit 時被驗）、非純裝飾。

## 1. 實作（Apply 紀律）

`opsx:apply` 照 `tasks.md` 做。**debug 卡住按順序查根因**，不憑感覺亂調參：
重現 → 最小化 → 看中間輸出 → 對齊 prior work / 文件 → 回 `.rsx/knowledge/` 既有 REF。

**FAIL→PAUSE**：同一測試**連兩次失敗且假設可能本身就錯** → **停掉調參 loop**、交還控制：
列「假設 vs 實測」衝突表 → 派子代理多角度驗證（理論 / 參考實作 / 替代策略）→ 整合後才改 spec/實作。不要無限試。

> FAIL→PAUSE 卡關時，也可手動 `/sle:muse` 召異質雙臂補盲點（純選用、不改本流程）。

**實作預設派便宜模型 executor**：本步預設派便宜模型（Sonnet 級）executor 子代理照 `tasks.md` 執行；主代理任指揮官——給 tasks、驗收 diff、把關測試。四條收回主代理條件：(a) 微小改動（單檔、無邏輯分支的小修訂）——派工開銷大於節省，主代理直接做；(b) 派發失敗或環境不支援子代理——fallback 主代理、不停擺；(c) 涉架構級判斷、高風險操作、或需權限互動；(d) executor 測試失敗且非單純語法修復——主代理接管，防便宜模型盲目調參迴圈。**派發紀律**：子代理在獨立 context 工作、主代理無法中途攔截，派發時 SHALL 把退回條件（特別是 (d)：測試失敗即停、回報而非自行多輪試錯）明文寫進派發 prompt。第 2 步之後（review/drift-hunt/歸檔/產出捕捉）一律主代理執行。

**多檔同步先列清單**：實作涉及多檔同步一致（版本號、描述、README、awareness、模板等）→ SHALL 動手前先列出完整同步清單——change 內落 `tasks.md`（追加 task 項）、ad-hoc 則動手前在對話明文列出——做完逐項核對，MUST NOT 邊做邊補。

**子流程結果契約（step 2/3 打勾前 SHALL 核對，非事後補查）**：消費 `/sle:review` 與 `/sle:drift-hunt` 的固定六欄結果 block 前，先驗證欄位順序、唯一性、合法 `status/pause_reason` 與要求席位完整性。收到 `status: PAUSE`、結果結構無法解析、`COMPLETED` 缺 evidence/verdicts，或 event marker 讀回不吻合時，立即停止；ship 不得自行補寫 event、降級、繼續或把 `COMPLETED` 當審查通過。**step 2 打勾前**另 SHALL 檢查 review `verdicts`——任一席非 PROCEED 仍依既有 FAIL→PAUSE 紀律，MUST NOT 把 `COMPLETED` 當審查通過。**step 3 打勾前**另 SHALL 檢查 drift-hunt `evidence` 阻擋數並開落檔核對內容——阻擋數非零或落檔仍列未修阻擋也停止，MUST NOT 把 `COMPLETED` 當無阻擋。**兩步打勾前均 SHALL 核對 evidence 內 event 讀回行確為本次寫入**（比對 marker 值與本次呼叫識別串），不得以舊票根充數。

**task 含訓練 / 評估 / 數值實驗** → SHALL 以 `/sle:exp` 慣例執行（設計站 → 開卡 → 跑 → 收卡，細節見該 skill）。

## 2. 雙臂審實作（SHALL、不可省）

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換，如 Codex 環境）：plugin 根 = 本 SKILL.md 所在目錄的上上層（`<plugin根>/skills/<name>/SKILL.md`）；本機安裝下即 `C:/sle`（分發到他機時以實際安裝根為準）。MUST NOT 把含未替換變數的命令原樣丟進 shell——先組出絕對路徑再執行。

跑 `/sle:review`（內部呼叫等同 `--arm auto = both`），frame = 審實作（注入 `{{USER_FOCUS}}` = 「挑實作毛病：是否符合 proposal、是否漏 tasks 項、邊界 case、是否誤砍既有功能」）。
**REVIEW_INPUT 走 file-path mode**：先 `git add -N <untracked-in-scope>`（intent-to-add、讓未 track 新檔出現在 diff）→ `mkdir -p <cwd>/.rsx/run/tmp && git diff HEAD > <cwd>/.rsx/run/tmp/<change>-diff.txt`（mkdir 前綴必加、init 不預建 ignored 目錄）→ REVIEW_INPUT 列改動檔絕對路徑 + diff 暫存檔路徑 + 改動摘要（≤300 字）+ focus、不貼 diff 全文。
`/sle:review` 內部已含 mid-run 觀察 + `TaskOutput(block=true)` 收尾紀律，ship 不重複描述。雙臂 verdict 衝突攤牌、整合 → 修。

**SHALL append guard event**：review 完成 SHALL `python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_guard.py append '{"event":"review_done","phase":"ship","change":"<name>"}'`；否則第 6 步 commit 會被 PreToolUse hook 擋。

## 3. 漂移獵人驗掃（SHALL、不可省）

跑 `/sle:drift-hunt`（內部呼叫等同 `--arm auto`），找實際漂移（寫死的舊路徑 / 失效引用 / 新舊相容問題）。
**走 file-path mode**：REVIEW_INPUT 列改動檔絕對路徑 + diff 暫存檔（重用第 2 步的 `<cwd>/.rsx/run/tmp/<change>-diff.txt`、或重新生成；重新生成需先 `mkdir -p <cwd>/.rsx/run/tmp`）+ 摘要，不貼 diff 全文。
落檔 `.rsx/drift-hunts/<change-name>.md`（同 change 重跑加序號 `-2` / `-3`）。主代理依 type 分流驗證後修。

**probe `Reviewed` 寫回責任**：本步是 drift-hunt 的合法內部呼叫（非 ad-hoc），若掃描觸及 `experiments/probe-<slug>/` 且核實無未解 confirmatory 宣稱或已完成升級，SHALL 由 ship 主代理（非 drift-hunt 的 hunter 子代理）依既有規則寫回 `Reviewed: yes`；發現未解宣稱則維持/補 `Reviewed: no` 並視為本步驟需處理的漂移項。

**SHALL append guard event**：drift-hunt 完成 SHALL append `drift_hunt_done` ship 事件；否則第 6 步 commit 會被 PreToolUse hook 擋。

## 4. 唯一機械關卡

`openspec validate <change> --strict` 通過。（openspec 不在 / 未配置 → LLM 人工合規對齊，**不死鎖 ship**。）

## 5. 歸檔

`opsx:sync`（套 spec delta）→ `opsx:archive`。

## 6. 產出捕捉（兼容 .rsx、自然寫、零儀式）

- **Finding**（有門檻，**不是什麼都記**）：限「失敗根因 / 驗證缺口 / 設計債 / 使用者決策 / 可重現缺陷」。
  普通完成摘要**不入** Finding（防 RAG 噪音）。符合 → 照 `${CLAUDE_PLUGIN_ROOT}/templates/finding.md` 寫 `.rsx/findings/F-NNN-<topic>.md`。
- **Negative Result / pivot**：發現**推翻了原假設**或方向轉向 → Finding 標 `status: disproved`、被取代的 ADR 標 `status: superseded`，誠實記，不藏。
- **ADR catch-all**：架構級決策若 plan 階段沒記 → 這裡補（照 `templates/adr.md` 寫 `.rsx/decisions/ADR-NN`）。
- **REF catch-all**：explore 沒留、實作中才學到的可重用知識 → 補（照 `templates/ref.md`）。
- **實驗彙整（CONDITIONAL，`experiments/` 存在才做，幂等）**：掃「本 change 的卡」＋「無主卡」（`change: ad-hoc` 且（無 `integrated_in` 欄 OR `integrated_in` 等於當前 change-name——後者保 ship 中途失敗重跑不漏卡）者）：
  ① **死路彙整**：failed/aborted＋done-但無 Finding/next 引用者列清單＋原因
  ② **升級評估**：「具體數據＋影響決策」→ 建 Finding（frontmatter 引用 EXP id）；無卡達門檻 → 明示「無升級」
  ③ **比較摘要表**：done 卡橫向（id/mode/primary_metric mean±std/confidence）；done 卡 ≤1 → 明示「量不足、略過比較表」不強行產表
  彙整完成 SHALL 回寫各卡 `integrated_in: <change-name>`（防之後每次 ship 重複彙整）；產出落既有捕捉載體（對話總結＋log.md＋達門檻 Finding），不另建彙整檔；EXP 卡 MUST NOT 因彙整被刪除或改寫結果欄。**幂等性運作方式**：`integrated_in` 已等於「其他」change-name 的卡不落入掃描條件（不重複彙整）；同一 change 內重跑（ship 中途失敗修復後續跑）掃到 `integrated_in` 已是**當前** change-name 的卡屬正常重新納入（每次都是重新掃描＋重新計算，非累加，同一批卡重算結果一致，不會產生重複列項）。
- ID 接該專案 `.rsx` 既有流水（max+1）；填模板必要欄即可，**不回填雙向 crossref、不跑 gate**。
- 沒符合門檻的發現 / 決策 → 只留誠實 commit message + 一句話，**不硬湊檔案**。
- **BACKLOG parking**：冒出「值得做但現在不做」的 follow-up → 記 `.rsx/notes/BACKLOG.md` 的 `48hr-followup` 區（pipe table 一列）。沒有就跳過。
- **status.md**（雙 marker 結構、契約 v0.1）：
  - 讀 `.rsx/notes/status.md` → 切分 MISSION 段 / TACTICAL 段
  - **驗 4 marker 強格式**：`<!-- MISSION_START -->` / `<!-- MISSION_END -->` / `<!-- TACTICAL_START -->` / `<!-- TACTICAL_END -->` 各 exactly-once、順序固定（MISSION_START < MISSION_END < TACTICAL_START < TACTICAL_END）、不在 fenced code 內；任一不滿足 → **fail-loud、不寫回**
  - **MISSION 段原樣回寫**（MUST NOT 改動內容；除非 user 此次定下/變更 milestone 才動）
  - **TACTICAL 段整段覆寫**為新內容（3 子段：「現在在做什麼」「進行中的 Changes（未 ship）」「交接補充」清空）
  - **覆寫內容 SHALL 自足**：引用的問題／結論／待辦／警告寫全文，MUST NOT 只寫「有 N 個問題」「已分析完」這類需要前一場對話 context 才能解讀的代稱
- **log.md**（用腳本 prepend、避免 silent data loss）：
  - 本次工作日誌段（`## YYYY-MM-DD <change>` + 內容）透過腳本 prepend
  - `cat <<'EOF' | python ${CLAUDE_PLUGIN_ROOT}/scripts/prepend_log.py .rsx/notes/log.md` heredoc 餵入新段
  - **MUST NOT** 由 AI 直接 Read 整 log.md 再 context 內拼接寫回（log.md 大時會踩 tool truncate silent 抹除尾部歷史）
  - prepend 的「卡關／下次優先」等交接屬性內容同樣 SHALL 自足（同上禁代稱要求）
- **版本化分發產物核對**（commit 前）：專案含 manifest 類版本化分發產物（如 `plugin.json` / `package.json` / `pyproject.toml` / `Cargo.toml`）→ SHALL 核對版本已 bump、且該 manifest **所有** description 欄已同步本次改動——否則分發快取不會更新、改動不生效。
- commit：`git add -A && git commit -m "sle ship: <change>"`。

## 7. Post-ship 兜底索引（前景呼叫 auto-index helper、與 hook 同鎖互斥）

`hooks/post_tool_use_index.py` 已在知識卡寫入當下背景做 best-effort 增量索引；
本步是**完整性兜底**——確保這次 ship 產出的所有卡（含彙整回填 `integrated_in` 等批次改動）都進索引：

- `mcall doctor` 通 → 前景呼叫同一支 helper（standalone 模式，與 hook 共用同一把鎖、天然互斥、無需人工判斷順序）：
  `python "${CLAUDE_PLUGIN_ROOT}/hooks/_run_index.py"`
  helper 內建靜態 scan dirs（`.rsx/knowledge` + `.rsx/decisions` + `.rsx/findings` + `.rsx/drift-hunts` +
  `openspec/changes/archive` + `openspec/specs` → `rsx_ref`；`.rsx/literature/` 存在則另跑 `literature`），
  平台分隔符（Windows `;` / POSIX `:`）由 helper 內部 `os.pathsep` 處理，不需手拼 `RSX_RAG_SCAN_DIRS`。
  **exit 3** = 撞上 hook 背景索引正在跑（helper 內部已每秒輪詢最多 60 次仍撞才回此碼、非機率性失敗）→
  等 60-90 秒重試一次；**exit 0/1** = 已執行完成（1 = rsx_ref 與 literature 兩者皆失敗，查 `.rsx/run/index.log`）。
  indexer **內建 VRAM 餘裕守**（`RSX_INDEXER_MIN_FREE_VRAM_GB`）會自己「調用前偵測硬體 + 資源吃緊自降」，
  滿足全域資源規則、不卡前景遊戲。
- `mcall` 不在 / doctor FAIL → **略過**，印一行：`[RAG 索引略過：mcall 不可用，知識仍可 grep；要建手動跑上面指令]`
- sle 不直接碰 GPU / bge-m3 / ChromaDB（全交 mcall）。

## 出口
- 一句話：做了什麼、結果、有沒踩坑、留了哪些追溯。
- **一句 retro**（自省，誠實）：這次哪裡做不好 / 下次怎麼改 / 哪段可自動化。
