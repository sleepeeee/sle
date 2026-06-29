---
name: "sle:review"
description: sle 雙臂對抗審查 — codex ‖ gemini 並行（council.py 為主、Agent Explore 為降級補位）
argument-hint: '[--arm {auto|codex|gemini|both}]  預設 auto（=both 雙臂並行）'
---

# sle / review — 雙臂對抗審查（核心守門）

> 核心命題：**動搖對這次變更的信心，不是驗證它**。兩個獨立 LLM 視角 + 主代理整合。
> 獨立可用，或被 `/sle:plan`（審計劃）/ `/sle:ship`（審實作）內部呼叫。
> 哲學：寧一強發現勝多弱發現；mid-run 可觀察、必 `TaskOutput(block=true)` 收尾（ADR-01）；衝突攤牌、不機械整合。繁中溝通、識別符英文。

## ARGUMENTS

- `--arm auto`（**預設**）：語意同 `--arm both`，雙臂並行。
- `--arm codex` / `--arm gemini`：強制單臂。**壞了 fail loud**（不降級補位、user 顯式指定 = 信任該臂）。
- `--arm both`：顯式雙臂並行（同 auto）。

## 主代理執行步驟

### 1. 解析上下文 + 構建 prompt

- **上下文 frame**（注入 `{{USER_FOCUS}}` placeholder）：
  - **plan 審計劃**：「挑計劃毛病——未列風險、漏案例、是否最小化、有無過度設計、scope 是否合理」
  - **ship 審實作**：「挑實作毛病——是否符合 proposal、是否漏 tasks 項、邊界 case、是否誤砍既有功能」
  - **ad-hoc**：user 引導確認審什麼、套對應 frame；或自由聚焦
- **構建 prompt 檔（file-path mode、switch-review-to-file-path-mode）**：Read `${CLAUDE_PLUGIN_ROOT}/prompts/adversarial_review.md` → 替換 placeholder：
  - `{{TARGET_LABEL}}` = change 名（內部呼叫）或 user 描述
  - `{{USER_FOCUS}}` = 對應 frame 文字
  - `{{REVIEW_INPUT}}` = **檔案絕對路徑清單 + 改動摘要（≤300 字）+ 待審 focus**（MUST NOT 貼 proposal/spec/diff 全文）。範本：
    ```
    請先 Read 以下檔案、再依下方 focus 給 verdict：
      1. <絕對路徑 1>
      2. <絕對路徑 2>
      ...
    改動摘要（≤300 字）：<...>
    ```
  - 若有 git diff 要審：先 `git add -N <untracked-in-scope>`（intent-to-add、讓未 track 新檔出現在 diff、v3 gemini C-4）→ `mkdir -p <cwd>/.rsx/run/tmp && git diff HEAD > <cwd>/.rsx/run/tmp/<change>-diff.txt`（mkdir 前綴必加、shell `>` 不自建 parent；v0.7.0 functional-state-no-git、init 不預建 ignored 目錄）→ 把暫存檔絕對路徑列入；新檔（add -N 後仍無對照）改列原檔路徑標註「新檔 / 全文即 diff」
  - **ad-hoc 場景**：user 描述 / 貼 context、主代理 SHALL **自動寫進 `<cwd>/.rsx/run/tmp/adhoc-<ts>.md`**、把路徑列入；user 明說不要落檔則 fail loud 告知需路徑；ad-hoc review 結束 SHALL 刪除該暫存檔（user 指定 `--keep` 才保留）
- 替換後寫入 `<cwd>/.rsx/run/tmp/review-prompt.md`
- **prompt 字元數 SHALL ≤ 8000**（CLI `--prompt-limit N` > env `SLE_PROMPT_LIMIT` > 預設 8000）；council.py 機械預檢、超 → exit 3 fail loud、不重組

### 2. 依 `--arm` 派發

#### auto / both（預設、雙臂並行）

- 同訊息發 2 個 Bash tool call、各 `run_in_background=True`：
  - `Bash python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --arm codex --prompt-file <cwd>/.rsx/run/tmp/review-prompt.md --cwd <cwd>`
  - `Bash python ... --arm gemini ...`
- **mid-run 觀察**（ADR-01 新允許）：發出後**至少 1 次** `TaskOutput(block=false)` 看 `.rsx/run/council/live.<arm>.log` 進度（30-60s 間隔）；若看到 `[REPORT60s: <arm>]` 顯示 0 event/chunk、或 live log 停止成長 → 可提早 TaskStop 介入而非空等 timeout
- 用 `TaskOutput(block=true)` **收尾等**兩臂完成回覆。`run_in_background=True` + `block=true` **收尾紀律保留**（不是 fire-and-forget 假成功；ADR-01 規則「不准不等結果」）
- 任一臂 exit ≥ 3（含 6=rate-limit retry 後失敗、7=silent-arm）→ 派 1 個 `Agent(subagent_type="Explore")` 補位、餵同份 prompt 跑、合併 verdict、Explore log 主代理 append（見 step 4）
- **兩臂均 exit ≥ 3** → 派 **1 個** Explore + **明文跟 user 攤牌**：「雙臂均失敗、只有 Claude 自審、verdict 可信度降」、**不假裝雙視角**

#### codex / gemini（強制單臂）

- 只發 1 個 Bash council.py、單臂跑。
- exit 0 → 拿單臂 verdict 進 step 3。
- exit ≥ 3 → **fail loud**、回報「<arm> 臂 exit=N、user 顯式指定不降級」+ 附 council.py 印的 `[ARM-*]` 訊息（含 stderr_head 前 500 字）、結束。

> **exit code 完整對照**：3=CLI/runtime 不可用、4=timeout、5=weak verdict、6=rate-limit（retry 一次仍失敗）、7=silent-arm（60s 0 event/chunk）。所有 ≥ 3 皆走降級鏈；精準分類訊息已包在 council.py `[ARM-*]` stderr_head（gemini m-2 修法後可可靠拿到）。

### 3. 主代理整合 verdict

- **格式檢查（防偷懶、switch-review-to-file-path-mode 加）**：兩臂 verdict SHALL 含「已讀證據」段、列 2-5 個非 prompt 檔案的 `file:line`；每個 Critical/Major SHALL 至少引用 1 個檔案行號。**主代理只檢格式（regex），不驗內容真偽**；格式不符 → 視同 weak verdict、要求重跑
- **基本整合**：兩方一致 PROCEED → 通過；任一臂 Critical → 阻擋下一階段（plan→ship / ship→archive）、要求修到通過
- **衝突攤牌**：兩臂 verdict 不一致時（**一 PROCEED / 一 FAIL** 或 **評分差 ≥ 3 分**），主代理 SHALL：
  1. 列出兩方分歧的具體 finding
  2. 提出自己的整合判斷與理由
  3. 詢問 user 是否接受整合判斷或回工修改
- **MUST NOT** 機械取平均、不可取較寬鬆者放行
- **單臂 Critical 也擋**（非「雙臂共識才擋」）——任何嚴重疑慮未解都不准放行

### 4. verdict 記錄（per-arm log 防並行 race + Explore fallback log）

- council.py 自動寫 per-arm 檔（`.rsx/run/council/log.codex.jsonl` / `.rsx/run/council/log.gemini.jsonl`）防雙臂並行行交錯（v0.7.0 起所有 runtime state 全 ignored 落 `.rsx/run/`、ADR-08 supersede ADR-07）
- 每筆 log rec 含：`arm` / `status` / `exit` / `elapsed_s` / `chars` / `retry_count`（rate-limit retry 過幾次）/ `stderr_head`（前 500 字）/ `trace_path`（指向 `.rsx/run/council/traces/<ts>-<arm>.log`）/ `token_usage`（codex --json 拿到的 input/output/reasoning/cached）/ `report60s_chars`（60s snapshot 字數）/ `unknown_event_lines`（JSONL parse fail 行數）
- 主代理整合階段 SHALL 讀兩 per-arm 檔合併 append 主 `.rsx/run/council/log.jsonl`、單線寫無 race
- Explore fallback verdict（council.py 沒寫）由主代理 append 主 log：欄位 `arm=explore-fallback / exit_code=null / verdict_chars=<len> / fallback_reason=<arm-failed reason 含對應 stderr_head>`

## 約束

- **允許 background + 必收尾**（ADR-01）：Bash `run_in_background=True` + mid-run `TaskOutput(block=false)` 看 live log + 最後 `TaskOutput(block=true)` 收尾——避免 fire-and-forget 假成功
- `--arm auto` 為預設 = `both`、不要 silently 改 default
- 嚴重疑慮未解擋下一階段（spec review verdict 衝突 Requirement）

## 出口

- 整合 verdict 攤給 user
- jsonl 紀錄完整
- 無嚴重疑慮 → 進下一階段（plan→ship 或 ship→archive）
- 有嚴重疑慮 → 回工修改、再跑一輪
- **SHALL append guard event**（add-review-event-gate 後紀律）：跑完 review SHALL `python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_guard.py append '{"event":"review_done","phase":"<plan|ship|adhoc>","change":"<name>"}'`、讓 ship 階段 PreToolUse hook 能查到（缺則 ship commit 被擋）
