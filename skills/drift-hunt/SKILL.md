---
name: drift-hunt
description: 改動可能有連帶影響／文件計數引用變動時可主動掃 — 派子代理找連帶影響，只列不改
argument-hint: '[--arm {auto|codex|gemini|claude|both}] [--prompt-limit N]  預設 auto（單臂序列降級、首臂依主駕駛）'
---

# sle / drift-hunt — 連帶影響盤點（高 recall、寧多報）

> 「我們改了 X、誰會跟著漂？」獨立可用，或被 `/sle:plan` 預掃 / `/sle:ship` 驗掃內部呼叫。
> 哲學：寧多報、誠實揭露；只列不改；type 分流。繁中溝通、識別符英文。

## ARGUMENTS

- `--arm auto`（**預設**）：單臂**序列降級鏈** `首臂 → gemini → 末端 fallback`（首臂與末端依主駕駛路由、見下段）。一步等回覆、`exit ≥ 3` 才進下一步、不並行 race。
- `--arm codex` / `--arm gemini` / `--arm claude`：強制單臂。**壞了 fail loud**（不降級、user 顯式指定 = 信任該臂）。
- `--arm both`：強制雙臂並行（臂集合依主駕駛）。**user「特別提」才用**——recall 翻倍但 token 翻倍；plan/ship 內部呼叫等同 `--arm auto`、不強制 both。

## 主駕駛偵測 → 臂集合（依 `council-arm-routing` spec，防自審）

召臂前 SHALL 先偵測主駕駛、據此決定臂集合，**MUST NOT 以與主駕駛同源的臂當首發**（防自審）。三態（單一 SSOT = `council-arm-routing` spec，此處不重述臂集合字串）：

| 主駕駛偵測 | 序列首臂 / 次臂 | 末端 fallback |
|---|---|---|
| 有 `CLAUDECODE` env（Claude Code 開車） | **codex → gemini** | `Agent(subagent_type="Explore")`（Claude 專屬構造） |
| 無 `CLAUDECODE` 且確認 Codex（有 `CODEX_THREAD_ID` env、`CODEX_MANAGED_*` 佐證） | **claude → gemini** | **無 Explore 構造**、雙 CLI 均失效 SHALL fail-safe `PAUSE`（`required-review-seats-unavailable`）、不假裝自審 |
| 兩者都不確認（CI / 純 shell / 其他 harness） | — | **fail loud**、要求 user 顯式 `--arm`，MUST NOT 靜默當 Codex |

> **偵測用確切變數 `CLAUDECODE`**（Claude Code 設 `=1`、Codex 環境無此變數）——MUST NOT 用 `CLAUDE_CODE_*` 前綴鬆散匹配判「Claude 開車」（Codex 環境本身也帶 `CLAUDE_CODE_*` 變數、前綴匹配會誤判、Codex 側實測確認）。
>
> 下方派發步驟的臂名 `codex`/`gemini` 為 **Claude 開車預設寫法**；**Codex 開車時 `codex` 位一律換成 claude 臂**（`python … --arm claude … --timeout 180 --command drift_hunt`——claude json 非串流、180s 短兜底、無 live log），`gemini` 位不變、末端 Explore 換 fail-safe `PAUSE`。

## 主代理執行步驟

### 1. 解析上下文 + 構建 prompt

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換，如 Codex 環境）：plugin 根 = 本 SKILL.md 所在目錄的上上層（`<plugin根>/skills/<name>/SKILL.md`）；本機安裝下即 `C:/sle`（分發到他機時以實際安裝根為準）。MUST NOT 把含未替換變數的命令原樣丟進 shell——先組出絕對路徑再執行。

- **上下文來源**：
  - `/sle:plan` 內部呼叫 → 上下文 = 當前 change 的 proposal/design/tasks + 受影響檔清單
  - `/sle:ship` 內部呼叫 → 上下文 = git diff + ship 中改的檔
  - user 直打 → user 描述「打算改 X / 新增 Y」+ 自選聚焦範圍
- **構建 prompt 檔（file-path mode）**：Read `${CLAUDE_PLUGIN_ROOT}/prompts/drift_hunt.md` → 替換 placeholder：
  - `{{TARGET_LABEL}}` = change 名（內部呼叫）或 user 描述（ad-hoc）
  - `{{USER_FOCUS}}` = 主代理或 user 提供的聚焦提示（無則空字串）
  - `{{REVIEW_INPUT}}` = **檔案絕對路徑清單 + 改動摘要（≤300 字）+ focus**（MUST NOT 貼 proposal/design/diff 全文；hunter 自讀）。git diff 場景同 review 處理（git add -N + 寫暫存檔列路徑）
- 替換後寫入 `<cwd>/.rsx/run/tmp/drift-prompt.md`（Python Write/Bash heredoc mkdir-safe；shell `>` redirect 須先 `mkdir -p <cwd>/.rsx/run/tmp`、init 不預建 ignored 目錄）
- **active prompt limit**：解析 `--prompt-limit N` > `SLE_PROMPT_LIMIT` > 8000；空值、非整數、負值或 1–400 直接 `status: PAUSE`、`pause_reason: prompt-limit-too-small`，不得靜默回退。安全目標為 `active_limit=0` 時 7600，否則 `min(7600, active_limit - 400)`；替換後全文必須嚴格小於安全目標，否則 `prompt-exceeds-safety-target`，不得交給 council 才以 exit 3 停止。解析後同一 active limit 傳給 council `--prompt-limit`。

### 2. 依 `--arm` 派發

#### auto（預設、序列降級）

依序嘗試，**任一臂 exit 0 即停**、進 step 3：

1. `Bash python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --arm codex --prompt-file <cwd>/.rsx/run/tmp/drift-prompt.md --cwd <cwd> --command drift_hunt`
   - exit 0 → 拿 codex verdict、frontmatter `hunter: codex`
   - exit ≥ 3 → 印「codex 臂 exit=N、降級到 gemini」給 user、進下一步
2. `Bash python ... --arm gemini ... --command drift_hunt`（Codex 開車時首臂已是 claude、此步 gemini 位不變）
   - exit 0 → 拿 gemini verdict、frontmatter `hunter: gemini`
   - exit ≥ 3 → 進末端 fallback（步驟 3）
3. **末端 fallback 依主駕駛**（見上「主駕駛偵測」段）：
   - **Claude 開車** → `Agent(subagent_type="Explore")` 餵同份 prompt（已替換 placeholder 的內容）跑、frontmatter `hunter: claude-explore-fallback`
   - **Codex 開車無 Explore 構造** → **fail-safe `PAUSE`**（`required-review-seats-unavailable`）、不假裝有第三 floor

> **exit code 完整對照**：3=CLI/runtime 不可用、4=timeout、5=weak verdict、6=rate-limit（retry 一次仍失敗）、7=silent-arm（60s 0 event/chunk）。降級觸發 = exit ≥ 3；精準分類訊息已包在 council.py 印的 `[ARM-*]` stderr_head（含 stderr 前 500 字）、主代理 SHALL 用該訊息給 user 看根因、不另猜。

#### codex / gemini（強制單臂）

- 只發 1 個 Bash council.py、單臂跑。
- exit 0 → 拿 verdict 進 step 3。
- exit ≥ 3 → **fail loud**、回報「<arm> 臂 exit=N、user 顯式指定不降級」+ 附 council.py 印的 `[ARM-*]` 訊息（含 stderr_head 前 500 字、含 rate-limit / silent-arm / spawn fail 等根因）、結束。

#### both（強制雙臂）

- 同訊息發 2 個 Bash council.py（codex ‖ gemini）、各 `run_in_background=True`。
- **mid-run 觀察**：發出後**至少 1 次** `TaskOutput(block=false)` 看 `.rsx/run/council/live.<arm>.log` 進度；偵測異常可提早 TaskStop 介入。
- 最後 `TaskOutput(block=true)` 收尾阻塞等。
- 兩臂 findings 合併去重（同 file + 同 line 視為同條、保留兩臂的 `why` 文字）。
- frontmatter `hunter: codex+gemini`。
- 若需要讀 per-arm log（`.rsx/run/council/log.<arm>.jsonl`）核對本次結果，**SHALL 排除 `rec.get("command") == "muse"` 的行**（`/sle:muse` 若並行跑會寫入同一份 per-arm 檔）。

### 3. 主代理依 type 分流驗證

收到 hunter 清單後：

- `literal` 類 → 跑 Grep 驗證舊字串確實存在；找不到 → **先當可能的 `contract` 重判、不直接刷掉**（防 hunter 策略性誤標）；仍是字面 grep 抓不到才刷掉
- `contract` 類 → Read 邏輯 / 追 code path 確認語意不一致

刷掉湊數造假者；保留真實漂移。

### 4. 寫落檔 `.rsx/drift-hunts/<id>.md`

- **id 命名**：
  - 內部呼叫（有 change 名）→ `<change-name>`
  - ad-hoc → `adhoc-<YYYYMMDD-HHMM>`
- **防蓋檔**：寫檔前 `ls .rsx/drift-hunts/` 確認；若 `<id>.md` 存在 → 序號遞增 `<id>-2.md` / `<id>-3.md`、不覆蓋
- **frontmatter `id` 欄必跟檔名 stem 完全一致**（防 id/檔名漂移）
- **frontmatter `title` 欄 SHALL 填一句話標題**（缺此欄 RAG 索引器會 skip 整份卡片、SLE-60 教訓）
- 照 `${CLAUDE_PLUGIN_ROOT}/templates/drift-hunt.md` 填欄：Hunter 原始清單 + 主代理驗證表 + Verdict 段（真實 N / 湊數 M / 已修 / 未修留待 / 是否阻擋下一階段）

### 5. 攤 verdict 給 user

- 列數字摘要（N 真實 / M 湊數 / 已修 X 條 / 未修 Y 條）
- 列 `.rsx/drift-hunts/<id>.md` 路徑讓 user 點開
- 若有「未修留待」或「contract 漂移嚴重」→ 攤給 user 決定是否進下一階段。**若由 `/sle:plan` 自動迴圈內部呼叫，本出口的「攤給 user」語意，交回 `/sle:plan` 自身定義的停止條件決定，不在此獨立觸發停點**

### 固定結果、查證與失效臂集合

- 每個出口都必須依序回傳唯一的 `status / failed_arm / evidence / replaces_arm / pause_reason / verdicts` block；`status` 只可為 `PAUSE` 或 `COMPLETED`，`PAUSE` 時 `pause_reason` 不得為 `none`。派發前或預掃未完成時，阻擋數與落檔路徑寫 `none`；已取得的結果不得因 PAUSE 清空。`pause_reason` 為封閉枚舉，僅可為六值之一：`prompt-limit-too-small` / `prompt-exceeds-safety-target` / `required-review-seats-unavailable` / `direction-conflict` / `incomplete-verification` / `guard-event-write-failed`，MUST NOT 自造新值，caller 收到列表外值一律 fail-safe `PAUSE`。
- drift-hunt 屬預掃非裁決，`verdicts` 欄放實際產出席位的結果標識，格式 `<席位名>: scan-complete（N 項）`（席位名為實際執行者 codex／gemini／explore；Explore 承接時另以 `replaces_arm` 表達佔位關係）；席位完整性對 drift-hunt 指本輪唯一要求席位有此結果標識。
- active limit 與 review 相同；block 結構解析失敗、探索結果缺 `file/line/old_ref/why/type` 五欄、空輸出或要求席位缺失，回 `required-review-seats-unavailable` 並不得寫 done event。`--arm` 顯式單臂失敗時 fail-loud，不降級。
- auto 序列遵守主駕駛路由的序列（Claude 開車 codex→gemini→Explore、Codex 開車 claude→gemini→fail-safe PAUSE；見上「主駕駛偵測」段）；若本 invocation 的失效臂集合已含某臂，直接跳過並在 evidence 列前置跳過臂。若剩餘 CLI 本輪失敗，末端 fallback 依主駕駛：Claude 開車 Explore 的 `replaces_arm` 記實際失敗臂、雙 CLI 預先失效只派一個 Explore（`replaces_arm: none`、不可假裝完整雙臂）；Codex 開車無 Explore 構造、剩餘 CLI 均失效即回 `required-review-seats-unavailable` 的 `PAUSE`，不假裝有第三 floor。
- literal finding 先 Grep，contract finding 讀邏輯；環境規則／不存在類 finding 必須記 `roots / patterns / result / classification`。構建 prompt 前把已知 roots 分成「本輪必要 verification roots」（proposal Impact 絕對路徑所屬 repo root、`REVIEW_INPUT` 列出的檔案所屬 repo root、user 明列的 workspace roots、呼叫前既有 `SLE_GEMINI_EXTRA_DIRS`）與「已知但未被 finding 精確引用的其他 roots」；只有前者需搜尋或授權，後者僅供臂指出應補查、不得無條件遞迴搜尋（Gemini `--add-dir` 只接受目錄，授權轉最小可讀父目錄、只以子程序環境一次性傳入；路徑分隔用 `os.pathsep`）。`classification` 僅可為 `confirmed`（原文＋來源層級/適用範圍吻合）、`claim-refuted`（原文存在但適用範圍不吻合，或不存在類找到既有實體）、`unsupported-claim`（完整必要 roots 查無原文）、`not-yet-created`（proposal/tasks 明列將於實作階段建立）、`confirmed-absent`（完整必要 roots 搜尋後確認不存在）、`incomplete-verification`（必要 roots 無法解析或補不齊，先補齊重查仍不完整立即 PAUSE）。必要修法指向唯讀 target、明確不動項或 user 底線時回 `direction-conflict`，不得靜默駁回。
- 只有落檔驗證表與 Verdict 段的阻擋數都可解析時才判定阻擋；兩者矛盾以落檔為準。落檔、暫存清理、append `drift_hunt_done` 事件、marker 讀回核對全成功才回 `COMPLETED`；任一完成側寫入或 marker 讀回失敗時回 `PAUSE` 與 `pause_reason: guard-event-write-failed`、evidence 記實際失敗對象；不修改 `sle_guard.py`。

## 約束

- 子代理 SHALL NOT 動手修改任何檔案（prompt 已明文「只列不改、禁止寫入」；Explore fallback 預設無 Edit/Write/NotebookEdit 工具、天然對齊）
- 落檔路徑硬編 `.rsx/drift-hunts/`、不接受其他位置
- `--arm auto` 為預設、不要 silently 改 default

## 出口

- drift-hunts/<id>.md 寫入完成
- verdict 攤給 user。**若由 `/sle:plan` 自動迴圈內部呼叫，本條「攤給 user」語意，交回 `/sle:plan` 自身定義的停止條件決定，不在此獨立觸發停點**
- 若是 `/sle:plan` 預掃 → verdict 寫入 `proposal.md` 連帶影響段；**在 `/sle:plan` 自動迴圈內每輪重跑時，SHALL 只反映本輪最新結果（覆寫，非累加），歷史細節查對應編號的 `.rsx/drift-hunts/` 檔**（單次預掃/ad-hoc 呼叫則正常寫入一次，無覆寫問題）
- 若是 `/sle:ship` 驗掃 → 寫 guard event + 主代理依 type 分流驗證後修
- **SHALL append guard event**：跑完 SHALL `python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_guard.py append '{"event":"drift_hunt_done","phase":"<plan|ship|adhoc>","change":"<name>"}'`；hook 只查 `phase="ship"` 的事件（缺則 ship commit 被擋）
