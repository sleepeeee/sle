---
name: review
description: 非瑣碎改動完成後可主動取用（召雙臂前告知）— 對抗審查，異質雙臂挑毛病
argument-hint: '[--arm {auto|codex|gemini|claude|both}] [--prompt-limit N]  預設 auto（=both 雙臂並行，臂集合依主駕駛）'
---

# sle / review — 雙臂對抗審查（核心守門）

> 核心命題：**動搖對這次變更的信心，不是驗證它**。兩個獨立 LLM 視角 + 主代理整合。
> 獨立可用，或被 `/sle:plan`（審計劃）/ `/sle:ship`（審實作）內部呼叫。
> 哲學：寧一強發現勝多弱發現；mid-run 可觀察、必 `TaskOutput(block=true)` 收尾；衝突攤牌、不機械整合。繁中溝通、識別符英文。

> **動手前告知**：雙臂並行審查為重成本動作（2 個 CLI 呼叫、分鐘級 token 開銷），發出前 SHALL 一句話告知 user 即將召雙臂。

## ARGUMENTS

- `--arm auto`（**預設**）：語意同 `--arm both`，雙臂並行（臂集合依主駕駛路由、見下段）。
- `--arm codex` / `--arm gemini` / `--arm claude`：強制單臂。**壞了 fail loud**（不降級補位、user 顯式指定 = 信任該臂）。
- `--arm both`：顯式雙臂並行（同 auto）。

## 主駕駛偵測 → 臂集合（依 `council-arm-routing` spec，防自審）

召臂前 SHALL 先偵測主駕駛、據此決定臂集合，**MUST NOT 召與主駕駛同源的臂**（防自審）。三態（單一 SSOT = `council-arm-routing` spec，此處不重述臂集合字串）：

| 主駕駛偵測 | 臂集合 | 降級末端 fallback |
|---|---|---|
| 有 `CLAUDECODE` env（Claude Code 開車） | **codex ‖ gemini** | `Agent(subagent_type="Explore")`（Claude 專屬構造） |
| 無 `CLAUDECODE` 且確認 Codex（有 `CODEX_THREAD_ID` env、`CODEX_MANAGED_*` 佐證） | **claude ‖ gemini** | **無 Explore 構造**、雙 CLI 均失效 SHALL fail-safe `PAUSE`（`required-review-seats-unavailable`）、不假裝自審 |
| 兩者都不確認（CI / 純 shell / 其他 harness） | — | **fail loud**、要求 user 顯式 `--arm`，MUST NOT 靜默當 Codex 召 claude‖gemini |

> **偵測用確切變數 `CLAUDECODE`**（Claude Code 設 `=1`、Codex 環境無此變數）——MUST NOT 用 `CLAUDE_CODE_*` 前綴鬆散匹配判「Claude 開車」（Codex 環境本身也帶 `CLAUDE_CODE_*` 變數、前綴匹配會誤判、Codex 側實測確認）。
>
> 下方派發步驟的臂名 `codex`/`gemini` 為 **Claude 開車預設寫法**；**Codex 開車時 `codex` 位一律換成 claude 臂**（`python … --arm claude … --timeout 180`——claude json 非串流、180s 短兜底防死鎖、無 mid-run live log），`gemini` 位不變。

## 主代理執行步驟

### 1. 解析上下文 + 構建 prompt

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換，如 Codex 環境）：plugin 根 = 本 SKILL.md 所在目錄的上上層（`<plugin根>/skills/<name>/SKILL.md`）；本機安裝下即 `C:/sle`（分發到他機時以實際安裝根為準）。MUST NOT 把含未替換變數的命令原樣丟進 shell——先組出絕對路徑再執行。

- **上下文 frame**（注入 `{{USER_FOCUS}}` placeholder）：
  - **plan 審計劃**：「挑計劃毛病——未列風險、漏案例、是否最小化、有無過度設計、scope 是否合理」
  - **ship 審實作**：「挑實作毛病——是否符合 proposal、是否漏 tasks 項、邊界 case、是否誤砍既有功能」
  - **ad-hoc**：user 引導確認審什麼、套對應 frame；或自由聚焦
  - **出口驗證（`/sle:plan` (e) 候選的只讀稽核輪）**：`{{TARGET_LABEL}}` 標「出口驗證」，`{{REVIEW_INPUT}}` 是 review finding ledger／trace 對帳包（含候選兩輪 ledger、原始 review trace 與 source_ref，以 `round/seat/role/source_ref` mapping 標籤組織）；審查臂依 `adversarial_review.md` 的出口驗證條件句逐席逐條核對、MUST NOT 因無程式碼可審而直接 PROCEED。ledger 的建立與「不注入尚未產生的本輪 ledger」由 `/sle:plan` caller 負責、review 只消費 caller 傳入的 REVIEW_INPUT，本 skill MUST NOT 套用 drift-hunt 的 `raw_count`／`validated_scope`／三類 Verdict 或六欄落檔 schema
  - **審查對象含 EXP 卡或實驗相關改動時**（`/sle:exp` 三紅線純紀律 A 的抽查防線落點），`{{USER_FOCUS}}` SHALL 追加抽查句**與查法**（審查臂為 agentic CLI、需明示去哪查）：① 讀卡 frontmatter 核對 `runs` 與 `repro.seeds`：每個宣告 seed 至少有對應結果，且同一 seed+metric/run 維度不可重複、結果欄位完整（多個 metric 可使同一 seed 合法出現多筆，不只比較條數）② `mode: confirmatory` → prereg 三欄非空 ③ 新 `primary_metric` 首個非-baseline 的 confirmatory → 掃 `experiments/*/config.yaml` 確認同 metric 且 `baseline: true` 且 `status: done` 的卡存在 ④ `git log --follow <卡>` 核對 prereg commit 早於結果 commit——**由 `probe-<slug>` 升級的 EXP 卡不豁免此檢查**：升級動作本身不構成確認性證據，`EXP-NN.md` 自己的 prereg commit 仍須早於自己的結果 commit；MUST NOT 把 probe 內既有的探索性結果直接當成該 EXP 卡的確認性結果回填，發現「先有結果、後補 prereg」的時序倒置一律標 Critical，即使目的段已註明「由 probe-<slug> 升級」。
  - **同時抽查整個 `probe-<slug>/` 資料夾，不限 README**：逐一檢查可讀文字檔（含 Markdown、JSON、CSV、HTML、程式碼與其註解）；二進位、超出 prompt 安全上限或疑似 secret 的檔案不得送入 council，主代理 SHALL 記錄 `incomplete-verification`／警告並在本地核實。任一可讀檔若同時出現明確 `primary_metric`、baseline 比較、支撐決策三特徵，而尚未完成升級，標為 **Critical**，並維持或補寫 `Reviewed: no`。只有同時核實 `README` 的 `Status: promoted-to-EXP-<NN>`、對應 `EXP-NN.md` 存在、該卡反向引用原 `probe-<slug>`，且依既有 EXP 抽查核對 `runs`/seed+metric、confirmatory prereg、baseline（如適用）與 prereg/result commit 時序均合規，才視為**該 `EXP-NN` 承接的內容**已解決、不再判 Critical——若探針同時探索多個獨立指標/假設而只有其中一個升級，豁免範圍僅限該 `EXP-NN` 承接的部分，其餘未被任何 EXP 承接的獨立 confirmatory 宣稱仍須標 Critical，MUST NOT 因資料夾內存在任一有效 promotion 就對整份內容一概豁免。`Status: concluded` 或 `promoted-to-EXP-<NN>` 的 probe 若 `Reviewed: no` 或整行缺失，這輪抽查後僅在確認沒有未解宣稱或已完成升級時，由呼叫端主代理寫回 `Reviewed: yes`；若本次 change scope 涉及已標 `Reviewed: yes` 的 probe 任一檔案，仍須完整重掃，且先改回 `Reviewed: no`；hunter 子代理只讀。**若由 `/sle:plan` 自動迴圈內部呼叫，本輪 MUST NOT 寫回 `Reviewed`**（比照本檔其他出口語意的既有排除 pattern）——只記錄判斷（乾淨或未清宣稱）與清單，暫緩寫入 README，留待 `/sle:ship` 或後續 ad-hoc `/sle:review` 出口核實後執行，避免實作展開前就側寫工作樹、混入 `sle plan:` commit。
- **構建 prompt 檔（file-path mode）**：Read `${CLAUDE_PLUGIN_ROOT}/prompts/adversarial_review.md` → 替換 placeholder：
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
  - 若有 git diff 要審：先 `git add -N <untracked-in-scope>`（intent-to-add、讓未 track 新檔出現在 diff）→ `mkdir -p <cwd>/.rsx/run/tmp && git diff HEAD > <cwd>/.rsx/run/tmp/<change>-diff.txt`（mkdir 前綴必加、shell `>` 不自建 parent、init 不預建 ignored 目錄）→ 把暫存檔絕對路徑列入；新檔（add -N 後仍無對照）改列原檔路徑標註「新檔 / 全文即 diff」
  - **ad-hoc 場景**：user 描述 / 貼 context、主代理 SHALL **自動寫進 `<cwd>/.rsx/run/tmp/adhoc-<ts>.md`**、把路徑列入；user 明說不要落檔則 fail loud 告知需路徑；ad-hoc review 結束 SHALL 刪除該暫存檔（user 指定 `--keep` 才保留）
- 替換後寫入 `<cwd>/.rsx/run/tmp/review-prompt.md`
- **active prompt limit**：解析 `--prompt-limit N` > `SLE_PROMPT_LIMIT` > 8000；空值、非整數、負值或 1–400 直接 `status: PAUSE`、`pause_reason: prompt-limit-too-small`，不得靜默回退。安全目標為 `active_limit=0` 時 7600，否則 `min(7600, active_limit - 400)`；替換後全文必須嚴格小於安全目標，否則 `prompt-exceeds-safety-target`，不得交給 council 才以 exit 3 停止。解析後同一 active limit 傳給 council `--prompt-limit`。

### 2. 依 `--arm` 派發

#### auto / both（預設、雙臂並行）

- 同訊息發 2 個 Bash tool call、各 `run_in_background=True`：
  - `Bash python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --arm codex --prompt-file <cwd>/.rsx/run/tmp/review-prompt.md --cwd <cwd>`
  - `Bash python ... --arm gemini ...`
- **mid-run 觀察**：發出後**至少 1 次** `TaskOutput(block=false)` 看 `.rsx/run/council/live.<arm>.log` 進度（30-60s 間隔）；若看到 `[REPORT60s: <arm>]` 顯示 0 event/chunk、或 live log 停止成長 → 可提早 TaskStop 介入而非空等 timeout
- 用 `TaskOutput(block=true)` **收尾等**兩臂完成回覆。`run_in_background=True` + `block=true` **收尾紀律保留**（不是 fire-and-forget 假成功、規則「不准不等結果」）
- 任一臂 exit ≥ 3（含 6=rate-limit retry 後失敗、7=silent-arm）→ **降級補位依主駕駛**（見上「主駕駛偵測」段）：**Claude 開車**派 1 個 `Agent(subagent_type="Explore")` 補位、餵同份 prompt 跑、合併 verdict、Explore log 主代理 append（見 step 4）；**Codex 開車無 Explore 構造** → 僅餘臂單獨出 verdict（誠實標明單視角），若餘臂也 ≥ 3 見下條
- **兩臂均 exit ≥ 3** → **依主駕駛**：**Claude 開車**派 **1 個** Explore + **明文跟 user 攤牌**「雙臂均失敗、只有 Claude 自審、verdict 可信度降」、**不假裝雙視角**；**Codex 開車無 Explore 構造** → **fail-safe `PAUSE`**（`required-review-seats-unavailable`）、不假裝有第三 floor 自審。**若由 `/sle:plan` 自動迴圈內部呼叫，「跟 user 攤牌」的實際發問動作 MUST NOT 在此執行**——只記錄「雙臂均失敗、信心降」這個事實，交回 `/sle:plan` 態 1(c) 統一向使用者發問

#### codex / gemini（強制單臂）

- 只發 1 個 Bash council.py、單臂跑。
- exit 0 → 拿單臂 verdict 進 step 3。
- exit ≥ 3 → **fail loud**、回報「<arm> 臂 exit=N、user 顯式指定不降級」+ 附 council.py 印的 `[ARM-*]` 訊息（含 stderr_head 前 500 字）、結束。

> **exit code 完整對照**：3=CLI/runtime 不可用、4=timeout、5=weak verdict、6=rate-limit（retry 一次仍失敗）、7=silent-arm（60s 0 event/chunk）。所有 ≥ 3 皆走降級鏈；精準分類訊息已包在 council.py `[ARM-*]` stderr_head 中可靠拿到。

### 3. 主代理整合 verdict

- **格式檢查（防偷懶）**：兩臂 verdict SHALL 含「已讀證據」段、列 2-5 個非 prompt 檔案的 `file:line`；每個 Critical/Major SHALL 至少引用 1 個檔案行號。**主代理只檢格式（regex），不驗內容真偽**；格式不符 → 視同 weak verdict、要求重跑
- **基本整合**：兩方一致 PROCEED → 通過；任一臂 Critical → 阻擋下一階段（plan→ship / ship→archive）、要求修到通過
- **衝突攤牌**：兩臂 verdict 不一致時（**一 PROCEED、另一非 PROCEED**——即 CONDITIONAL 或 FAIL，不論評分差多少；兩臂皆 PROCEED 或皆非 PROCEED 都不算不一致，前者直接放行、後者視為「還沒好」共識自動修正），主代理 SHALL：
  1. 列出兩方分歧的具體 finding
  2. 提出自己的整合判斷與理由
  3. 詢問 user 是否接受整合判斷或回工修改。**若由 `/sle:plan` 自動迴圈內部呼叫，本步驟 3 的實際發問動作 MUST NOT 在此執行**——只做步驟 1、2（產出分歧清單 + 整合判斷），交回 `/sle:plan` 態 1 統一向使用者發問一次，避免同一個衝突被問兩次
- **MUST NOT** 機械取平均、不可取較寬鬆者放行
- **單臂 Critical 也擋**（非「雙臂共識才擋」）——任何嚴重疑慮未解都不准放行

### 4. verdict 記錄（per-arm log 防並行 race + Explore fallback log）

- council.py 自動寫 per-arm 檔（`.rsx/run/council/log.codex.jsonl` / `.rsx/run/council/log.gemini.jsonl`）防雙臂並行行交錯（所有 runtime state 全 ignored 落 `.rsx/run/`）
- 每筆 log rec 含：`arm` / `status` / `exit` / `elapsed_s` / `chars` / `retry_count`（rate-limit retry 過幾次）/ `stderr_head`（前 500 字）/ `trace_path`（指向 `.rsx/run/council/traces/<ts>-<arm>.log`，**只保存 prompt head 而非完整 prompt**（同 council.py trace size cap 與 active prompt limit 紀律一致）——PAUSE 後新對話 session 若需重建「之前卡在哪」的細節，SHALL 讀取歷史輪次 log rec 的 `trace_path` 取得可用片段，不需另建新的持久化機制）/ `token_usage`（codex --json 拿到的 input/output/reasoning/cached）/ `report60s_chars`（60s snapshot 字數）/ `unknown_event_lines`（JSONL parse fail 行數）
- 主代理整合階段 SHALL 讀兩 per-arm 檔合併 append 主 `.rsx/run/council/log.jsonl`、單線寫無 race。**per-arm 檔為專案全域累積檔**（跨所有 change / 所有呼叫持續 append，且 `/sle:muse` 也寫同一份 per-arm 檔），故不論本次是獨立呼叫、`/sle:ship` 呼叫、或 `/sle:plan` 自動迴圈的某一輪，一律 SHALL **只合併本次執行新增的行、且 SHALL 排除 `rec.get("command") == "muse"` 的行**（muse 若與本次 review 並行跑，行數差合併法可能誤併 muse 的行、污染 verdict/gate；每筆 rec 皆含 `command` 欄位，council.py 預設寫 `"review"`）（呼叫前先記下各 per-arm 檔的行數 / 最後一筆 `ts`，呼叫後只取新增部分），MUST NOT 重複合併呼叫前就已存在的舊行。**若某臂本次呼叫提早 exit（如 prompt 超限）而未寫入新行**，該臂本次無新行可合併，MUST NOT 誤把呼叫前就存在的舊行當成本次結果，改由主代理 append 一筆簡化記錄（單行合法 JSON，`json.dumps` 或等效方式產生，MUST NOT 帶 Markdown code fence 或跨行格式化；欄位 `exit` 對齊 council.py 自動寫入記錄的命名，非 `exit_code`；**SHALL 帶 `"command": "review"`**，否則後續按 command 過濾時會被誤篩除），格式：`{"ts": "<當前 ISO 時間戳>", "arm": "<arm>", "command": "review", "change": "<change-name，ad-hoc 呼叫則填描述>", "status": "early_exit", "exit": <council.py 印出的 exit 碼>, "stderr_head": "<[ARM-*] 訊息前 500 字>"}`
- Explore fallback verdict（council.py 沒寫）主代理 SHALL 先把 Explore 回覆的 verdict 全文寫入 `.rsx/run/council/traces/<ts>-explore-fallback.log`（純文字，同 council.py trace 檔的角色，供事後或新 session 重建細節），再 append 主 log（**單行合法 JSON**，`json.dumps` 或等效方式產生，MUST NOT 帶 Markdown code fence 或跨行格式化，避免破壞 `log.jsonl` 的 JSONL 格式；**SHALL 帶 `"command": "review"`**，同上理由），格式：`{"ts": "<當前 ISO 時間戳>", "arm": "explore-fallback", "command": "review", "change": "<change-name，ad-hoc 呼叫則填描述>", "exit": null, "verdict_chars": <len>, "trace_path": "<剛寫入的 trace 檔路徑>", "fallback_reason": "<arm-failed reason 含對應 stderr_head>"}`

### 固定結果與 invocation 斷路器

- 每個出口都必須依序回傳唯一的 `status / failed_arm / evidence / replaces_arm / pause_reason / verdicts` block；`status` 只可為 `PAUSE` 或 `COMPLETED`，`PAUSE` 時 `pause_reason` 不得為 `none`，且已取得的 verdict 不得清空。
- `pause_reason` 為封閉枚舉，僅可為六值之一：`prompt-limit-too-small` / `prompt-exceeds-safety-target` / `required-review-seats-unavailable` / `direction-conflict` / `incomplete-verification` / `guard-event-write-failed`。出現無法歸類的新停止情境屬規格缺口、SHALL 先補規格，MUST NOT 自造新值；caller 收到列表外值一律 fail-safe `PAUSE`。
- `verdicts` 必須與本輪要求席位一一對應、每席最多一筆。Explore 佔外部席位時標 `via-explore`；降信心自審標 `explore-self-review`，不得冒充外部席位。block 結構或席位驗證失敗時 fail-safe `PAUSE`，不得採信 event 或補寫 event。
- `evidence` 每筆都記來源臂、exit code、訊號類型與匹配原文出處；只有 exit 7 或可分離的 quota/rate-limit/429 diagnostic 才能加入本次 invocation 的失效臂集合。一般失敗照實記錄，不斷路。
- **verification roots 分組**：構建 prompt 前把 cwd repo root、session active workspace roots、proposal Impact 絕對路徑所屬 repo root、`REVIEW_INPUT` 列出的檔案所屬 repo root、user 明列的 workspace roots、呼叫前既有 `SLE_GEMINI_EXTRA_DIRS` 的可觀察聯集分成「本輪必要 verification roots」與「已知但未被 finding 精確引用的其他 roots」；只有前者需搜尋或授權，後者僅供臂指出應補查、不得無條件遞迴搜尋。Gemini `--add-dir` 只接受目錄，授權一律轉最小可讀父目錄、不得傳檔案路徑；本輪新增授權只以子程序環境一次性傳入，MUST NOT 寫回 session/user 持久環境；跨平台路徑分隔一律用 `os.pathsep`（Windows 為 `;`）。無法解析必要 root 分類 `incomplete-verification`。
- **特殊 finding 查證**：審查臂提出「環境規則存在」或「檔案／實體不存在」類 finding 時，主代理 SHALL 先在本輪必要 verification roots 內以 Grep/Glob/Read/ls 查證、confidence 分數不算證據，再分類六種之一：`confirmed`（查到原文且來源層級/適用範圍吻合）、`claim-refuted`（查到原文但適用層級/agent/workspace/範圍不吻合，或不存在類找到既有實體）、`unsupported-claim`（完整必要 roots 查無原文）、`not-yet-created`（不存在類但 proposal/tasks 明列將於實作階段建立）、`confirmed-absent`（完整必要 roots 搜尋後確認不存在、記錄 patterns）、`incomplete-verification`（必要 roots 無法解析或補不齊，先補齊重查、仍不完整立即 PAUSE，不得空轉下一輪）。
- auto/both 中已在集合的臂不得再次呼叫；只用 Explore 補原席位。兩 CLI 預先均失效時只派一個 Explore，`replaces_arm: none` 並回 `PAUSE`；一席補位後另一席再失敗不得派第二個 Explore。
- 只有審查工作、暫存清理與 event 讀回核對全部成功，且 append 行含主代理生成的唯一 `marker` 並由 caller Grep 讀回吻合，才回 `COMPLETED`。完成側任一寫入（append `review_done`、暫存清理）或 marker 讀回失敗時，回 `PAUSE` 與 `pause_reason: guard-event-write-failed`、evidence 記實際失敗對象，MUST NOT 宣稱完成或留下可被 hook 採信的完成票根。不修改 `sle_guard.py`，機械驗證限制須在 evidence 誠實揭露。
- mid-run 只觀察進度；不得因 log 暫停成長提前 TaskStop。所有背景呼叫都必須 `TaskOutput(block=true)` 收尾。

## 約束

- **允許 background + 必收尾**：Bash `run_in_background=True` + mid-run `TaskOutput(block=false)` 看 live log + 最後 `TaskOutput(block=true)` 收尾——避免 fire-and-forget 假成功
- `--arm auto` 為預設 = `both`、不要 silently 改 default
- 嚴重疑慮未解擋下一階段（spec review verdict 衝突 Requirement）

## 出口

- 整合 verdict 攤給 user。**若由 `/sle:plan` 自動迴圈內部呼叫，本條「攤給 user」語意，交回 `/sle:plan` 自身定義的停止條件決定，不在此獨立呈現**
- jsonl 紀錄完整
- 無嚴重疑慮 → 進下一階段（plan→ship 或 ship→archive）
- 有嚴重疑慮 → 回工修改、再跑一輪。**若由 `/sle:plan` 自動迴圈內部呼叫，本出口的「攤給 user / 回工修改再跑一輪」語意，交回 `/sle:plan` 自身定義的停止條件決定，不在此獨立觸發停點**
- **SHALL append guard event**：跑完 review SHALL `python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_guard.py append '{"event":"review_done","phase":"<plan|ship|adhoc>","change":"<name>"}'`；hook 只查 `phase="ship"` 的事件（缺則 ship commit 被擋）
