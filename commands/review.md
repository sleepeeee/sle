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
  - **審查對象含 EXP 卡或實驗相關改動時**（`/sle:exp` 三紅線純紀律 A 的抽查防線落點），`{{USER_FOCUS}}` SHALL 追加抽查句**與查法**（審查臂為 agentic CLI、需明示去哪查）：① 讀卡 frontmatter 核對 `runs` 條數 ≥ `repro.seeds` 條數 ② `mode: confirmatory` → prereg 三欄非空 ③ 新 `primary_metric` 首個非-baseline 的 confirmatory → 掃 `experiments/*/config.yaml` 確認同 metric 且 `baseline: true` 且 `status: done` 的卡存在 ④ `git log --follow <卡>` 核對 prereg commit 早於結果 commit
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
- **兩臂均 exit ≥ 3** → 派 **1 個** Explore + **明文跟 user 攤牌**：「雙臂均失敗、只有 Claude 自審、verdict 可信度降」、**不假裝雙視角**。**若由 `/sle:plan` 自動迴圈內部呼叫，「跟 user 攤牌」的實際發問動作 MUST NOT 在此執行**——只記錄「雙臂均失敗、信心降」這個事實，交回 `/sle:plan` 態 1(b) 統一向使用者發問（ADR-09）

#### codex / gemini（強制單臂）

- 只發 1 個 Bash council.py、單臂跑。
- exit 0 → 拿單臂 verdict 進 step 3。
- exit ≥ 3 → **fail loud**、回報「<arm> 臂 exit=N、user 顯式指定不降級」+ 附 council.py 印的 `[ARM-*]` 訊息（含 stderr_head 前 500 字）、結束。

> **exit code 完整對照**：3=CLI/runtime 不可用、4=timeout、5=weak verdict、6=rate-limit（retry 一次仍失敗）、7=silent-arm（60s 0 event/chunk）。所有 ≥ 3 皆走降級鏈；精準分類訊息已包在 council.py `[ARM-*]` stderr_head（gemini m-2 修法後可可靠拿到）。

### 3. 主代理整合 verdict

- **格式檢查（防偷懶、switch-review-to-file-path-mode 加）**：兩臂 verdict SHALL 含「已讀證據」段、列 2-5 個非 prompt 檔案的 `file:line`；每個 Critical/Major SHALL 至少引用 1 個檔案行號。**主代理只檢格式（regex），不驗內容真偽**；格式不符 → 視同 weak verdict、要求重跑
- **基本整合**：兩方一致 PROCEED → 通過；任一臂 Critical → 阻擋下一階段（plan→ship / ship→archive）、要求修到通過
- **衝突攤牌**：兩臂 verdict 不一致時（**一 PROCEED、另一非 PROCEED**——即 CONDITIONAL 或 FAIL，不論評分差多少；兩臂皆 PROCEED 或皆非 PROCEED 都不算不一致，前者直接放行、後者視為「還沒好」共識自動修正），主代理 SHALL：
  1. 列出兩方分歧的具體 finding
  2. 提出自己的整合判斷與理由
  3. 詢問 user 是否接受整合判斷或回工修改。**若由 `/sle:plan` 自動迴圈內部呼叫，本步驟 3 的實際發問動作 MUST NOT 在此執行**——只做步驟 1、2（產出分歧清單 + 整合判斷），交回 `/sle:plan` 態 1 統一向使用者發問一次，避免同一個衝突被問兩次（ADR-09）
- **MUST NOT** 機械取平均、不可取較寬鬆者放行
- **單臂 Critical 也擋**（非「雙臂共識才擋」）——任何嚴重疑慮未解都不准放行

### 4. verdict 記錄（per-arm log 防並行 race + Explore fallback log）

- council.py 自動寫 per-arm 檔（`.rsx/run/council/log.codex.jsonl` / `.rsx/run/council/log.gemini.jsonl`）防雙臂並行行交錯（v0.7.0 起所有 runtime state 全 ignored 落 `.rsx/run/`、ADR-08 supersede ADR-07）
- 每筆 log rec 含：`arm` / `status` / `exit` / `elapsed_s` / `chars` / `retry_count`（rate-limit retry 過幾次）/ `stderr_head`（前 500 字）/ `trace_path`（指向 `.rsx/run/council/traces/<ts>-<arm>.log`，**含完整 prompt + verdict 全文，非只有 metadata**——PAUSE 後新對話 session 若需重建「之前卡在哪」的細節，SHALL 讀取歷史輪次 log rec 的 `trace_path` 取得原文，不需另建新的持久化機制）/ `token_usage`（codex --json 拿到的 input/output/reasoning/cached）/ `report60s_chars`（60s snapshot 字數）/ `unknown_event_lines`（JSONL parse fail 行數）
- 主代理整合階段 SHALL 讀兩 per-arm 檔合併 append 主 `.rsx/run/council/log.jsonl`、單線寫無 race。**per-arm 檔為專案全域累積檔**（跨所有 change / 所有呼叫持續 append，且 `/sle:muse` 也寫同一份 per-arm 檔），故不論本次是獨立呼叫、`/sle:ship` 呼叫、或 `/sle:plan` 自動迴圈的某一輪，一律 SHALL **只合併本次執行新增的行、且 SHALL 排除 `rec.get("command") == "muse"` 的行**（add-muse-command：muse 若與本次 review 並行跑，行數差合併法可能誤併 muse 的行、污染 verdict/gate；每筆 rec 皆含 `command` 欄位，council.py 預設寫 `"review"`）（呼叫前先記下各 per-arm 檔的行數 / 最後一筆 `ts`，呼叫後只取新增部分），MUST NOT 重複合併呼叫前就已存在的舊行。**若某臂本次呼叫提早 exit（如 prompt 超限）而未寫入新行**，該臂本次無新行可合併，MUST NOT 誤把呼叫前就存在的舊行當成本次結果，改由主代理 append 一筆簡化記錄（單行合法 JSON，`json.dumps` 或等效方式產生，MUST NOT 帶 Markdown code fence 或跨行格式化；欄位 `exit` 對齊 council.py 自動寫入記錄的命名，非 `exit_code`；**SHALL 帶 `"command": "review"`**，否則後續按 command 過濾時會被誤篩除），格式：`{"ts": "<當前 ISO 時間戳>", "arm": "<arm>", "command": "review", "change": "<change-name，ad-hoc 呼叫則填描述>", "status": "early_exit", "exit": <council.py 印出的 exit 碼>, "stderr_head": "<[ARM-*] 訊息前 500 字>"}`
- Explore fallback verdict（council.py 沒寫）主代理 SHALL 先把 Explore 回覆的 verdict 全文寫入 `.rsx/run/council/traces/<ts>-explore-fallback.log`（純文字，同 council.py trace 檔的角色，供事後或新 session 重建細節），再 append 主 log（**單行合法 JSON**，`json.dumps` 或等效方式產生，MUST NOT 帶 Markdown code fence 或跨行格式化，避免破壞 `log.jsonl` 的 JSONL 格式；**SHALL 帶 `"command": "review"`**，同上理由），格式：`{"ts": "<當前 ISO 時間戳>", "arm": "explore-fallback", "command": "review", "change": "<change-name，ad-hoc 呼叫則填描述>", "exit": null, "verdict_chars": <len>, "trace_path": "<剛寫入的 trace 檔路徑>", "fallback_reason": "<arm-failed reason 含對應 stderr_head>"}`

## 約束

- **允許 background + 必收尾**（ADR-01）：Bash `run_in_background=True` + mid-run `TaskOutput(block=false)` 看 live log + 最後 `TaskOutput(block=true)` 收尾——避免 fire-and-forget 假成功
- `--arm auto` 為預設 = `both`、不要 silently 改 default
- 嚴重疑慮未解擋下一階段（spec review verdict 衝突 Requirement）

## 出口

- 整合 verdict 攤給 user。**若由 `/sle:plan` 自動迴圈內部呼叫，本條「攤給 user」語意，交回 `/sle:plan` 自身定義的停止條件決定，不在此獨立呈現**（ADR-09）
- jsonl 紀錄完整
- 無嚴重疑慮 → 進下一階段（plan→ship 或 ship→archive）
- 有嚴重疑慮 → 回工修改、再跑一輪。**若由 `/sle:plan` 自動迴圈內部呼叫，本出口的「攤給 user / 回工修改再跑一輪」語意，交回 `/sle:plan` 自身定義的停止條件決定，不在此獨立觸發停點**（ADR-09）
- **SHALL append guard event**（add-review-event-gate 後紀律）：跑完 review SHALL `python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_guard.py append '{"event":"review_done","phase":"<plan|ship|adhoc>","change":"<name>"}'`、讓 ship 階段 PreToolUse hook 能查到（缺則 ship commit 被擋）
