---
name: "sle:plan"
description: sle 第 2 階段 — 定計劃（opsx:propose + 漂移獵人預掃 + 雙臂對抗審）
---

# sle / plan — 定計劃（最貴、要審）

> 前提：`/sle:explore` 已定案，手上有一句話 what。沒有就先回 explore。
> 哲學：最少檔案、最少儀式。靠雙臂對抗審查 + 漂移獵人守門，不靠機械 gate。繁中溝通、識別符英文。
> **開場**：若專案有 `.rsx/notes/BACKLOG.md`，先掃 `48hr-followup` 區、提醒逾期未處理項（sle 無排程，
> 靠進工作流時 review）。若專案無 `.rsx/`，本 change 的追溯收尾需先 `/sle:init`。

## 三步

1. **寫一頁計劃**：進入 `opsx:propose`，產出精簡 artifacts：
   - `proposal.md`：why + what + 選定方案（一頁，不灌水）
   - `tasks.md`：可逐項勾的任務
   - 最小 `specs/<cap>/spec.md` delta（openspec 硬性要 ≥1 delta，保持最小）
   - `design.md` **只在真的複雜時才寫**（多決策 / 不可逆 / 跨模組）
   - 專案無 `openspec/` → 先 `openspec init`

2. **漂移獵人預掃連帶影響**：跑 `/sle:drift-hunt`（內部呼叫等同 `--arm auto`、單臂 codex 優先序列降級），
   把當前 change 範圍（proposal/design/tasks + 受影響檔清單）帶入。漂移獵人 `.rsx/drift-hunts/<change-name>.md` 落檔。
   主代理依 type 分流驗證後、verdict 附進 `proposal.md` 連帶影響段、讓你和雙臂審查都看到。**用判斷力、不跑機械 gate。**

3. **雙臂對抗審計劃**：跑 `/sle:review`（內部呼叫等同 `--arm auto = both`、雙臂並行），
   frame = 審計劃（注入 `{{USER_FOCUS}}` placeholder = 「挑計劃毛病：未列風險、漏案例、是否最小化、有無過度設計、scope 是否合理」），
   **REVIEW_INPUT 列檔案絕對路徑 + 改動摘要（≤300 字）+ focus**（switch-review-to-file-path-mode、不貼 proposal/design/spec 全文、reviewer 自讀檔）。
   `/sle:review` 內部已含 mid-run 觀察 + `TaskOutput(block=true)` 收尾紀律（ADR-01）。
   雙臂 verdict 衝突時主代理 SHALL 攤牌（列分歧 + 整合判斷 + 詢問 user），**MUST NOT** 機械取平均放行。
   嚴重疑慮未解不准進 ship。

4. **拍板若是架構級決策 → 當下記 ADR**：使用者拍板的方案若屬**架構級**（多決策 / 不可逆 / 跨模組——同 `design.md` 門檻），
   照 `${CLAUDE_PLUGIN_ROOT}/templates/adr.md` 寫 `.rsx/decisions/ADR-NN-<topic>.md`（記選什麼、否決什麼、為什麼）。
   ID 接 `.rsx` 既有流水；填必要欄即可、不回填雙向 crossref。一般小改不必。**ADR 的主場在這（決策當下）**，ship 只兜底補漏。

> 職責界定：**plan 開場掃 BACKLOG `48hr-followup` + 連帶影響**；**explore 掃 prior-work / 既有 REF / RAG**（避免重疊）。

## 出口
- 計劃 + 連帶影響清單攤給使用者，**看一眼拍板**才進 `/sle:ship`。
- commit：`git add -A && git commit -m "sle plan: <change>"`。
