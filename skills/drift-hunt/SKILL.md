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
- **白名單掃描（每次呼叫固定注入，不依賴 `{{USER_FOCUS}}`）**：要求 hunter 同時掃描 `experiments/` 根目錄（只允許 `EXP-NN_<slug>`、`probe-<slug>` 且 slug 非空、`shared/`、`README.md`，另豁免 `.gitkeep`／`.gitignore`）與 `.rsx/` 根目錄（允許 `knowledge/`、`decisions/`、`findings/`、`notes/`、`drift-hunts/`、`run/`、`literature/`、`sle.lock`，以及 SRSX 認養後的 `rsx.lock`／`config.yaml`／`_STANDARDS*`／`init_magnet`）。`.rsx/` 只管 AI 產出的知識資產，根目錄合法工具／設定檔與使用者個人檔案排除；產出者不明回非阻擋 warning。每個佈局類 finding 除 `file/line/old_ref/why/type` 外 SHALL 輸出 `scope: current-change | unrelated | unknown`；`why` 必須說明違規成立理由、scope 歸因證據與建議搬去哪裡。scope 判斷交給 hunter 的 LLM 契約判讀：SHALL 對照 `REVIEW_INPUT` 的當前 change proposal/tasks 敘事；若違規檔案無法明確鏈接至當前 change，不得僅因未 commit 即判 `current-change`，應標 `unknown`。主代理再依 type 分流核實，不使用 git status/diff 或靜態清單機械比對。`unknown` 是證據不足的誠實 warning，不得被用來掩蓋已知高風險；主代理若在必要 verification roots 內無法完成核實，改標 `incomplete-verification` 並 PAUSE。
- **專案根目錄 AI 資產掃描（每次呼叫固定注入）**：除 `.rsx/` 白名單外，亦 SHALL 掃描專案根目錄層的 ADR、Finding、REF、診斷報告等 AI 產出知識資產；若應歸位至 `.rsx/` 但散落根目錄，依既有 type/scope 規則回報去處建議。若高風險散落資產的 scope 無法核實，不得只留 non-blocking unknown，主代理須補查必要 roots，仍無法完成則 `incomplete-verification` / PAUSE。
- **檔案內容邊界（每次呼叫固定注入）**：probe 需掃整個資料夾，但送入 council 的只限可讀文字檔（Markdown、JSON、CSV、HTML、程式碼與註解）；二進位、超出 prompt 安全上限或疑似 secret 的檔案不得外送，主代理 SHALL 在本地核實並記錄 warning／`incomplete-verification`，不得為湊 prompt 靜默截斷。
- **probe schema 與抽查責任（每次呼叫固定注入）**：要求 hunter 檢查每個 `probe-<slug>/` 至少有 README、第一行是非空 `Trigger: ...`、第二行 `Status` 只可為 `active|concluded|promoted-to-EXP-<實際編號>`（字面 `<NN>` 未替換視為格式違規）；結束狀態的 `Reviewed` 缺行或為 `no` 都視為未查。**幽靈升級檢測**：`Status` 為 `promoted-to-EXP-<NN>` 時，hunter SHALL 核對 `experiments/EXP-<NN>_*/EXP-<NN>.md` 是否實際存在；不存在即回報 `type=contract` 違規（幽靈升級），不得因 `Status` 字面合法就放行。**不論 `Status` 是否曾轉換**（`active` 亦同，防止探針永遠不轉 `concluded` 而躲開內容檢查），主代理（不是只讀 hunter）每次呼叫都 SHALL 掃整個資料夾內容是否已出現未升級的 confirmatory 三特徵宣稱；發現即列 Critical。只有 `Status` 已轉為 concluded/promoted 且確認無未升級宣稱、或已核實升級三條件，才可寫／補 `Reviewed: yes`；`active` 探針發現三特徵宣稱只列 Critical 建議升級，不涉及 `Reviewed` 欄位（該欄本就只在轉換後才存在）。但 ad-hoc `/sle:drift-hunt` 只列建議、MUST NOT 改檔，`/sle:review` 或 `/sle:ship` 通過其既有出口後才可由主代理寫回 `Reviewed: yes`；否則維持／補 `Reviewed: no`。此責任涵蓋 `/sle:ship` 內部呼叫與 ad-hoc drift-hunt。**若由 `/sle:plan` 自動收斂迴圈內部呼叫，本輪 MUST NOT 寫回 `Reviewed`**（比照 `/sle:review` 同一排除 pattern）——只記錄判斷與清單，留待 `/sle:ship` 或後續 ad-hoc `/sle:drift-hunt`／`/sle:review` 出口核實後執行，避免實作展開前就側寫工作樹。
- **構建 prompt 檔（file-path mode）**：Read `${CLAUDE_PLUGIN_ROOT}/prompts/drift_hunt.md` → 替換 placeholder；主代理 SHALL 將本節固定注入的白名單、probe schema、scope 必填、可讀檔外送邊界與 `unknown` 補查規則實際 prepend/append 到最終 prompt（不得只留在本 skill 說明、也不得假設 `{{USER_FOCUS}}` 一定非空），確保 hunter 看到同一份操作契約：
  - `{{TARGET_LABEL}}` = change 名（內部呼叫）或 user 描述（ad-hoc），且 **SHALL 明文標註本次階段**（`plan 預掃`／`ship 驗掃`／`ad-hoc`）——讓獨立 context 的 hunter 有依據判斷 prompt 內「plan 階段適用」的 apply 前落差排除句；未標註階段時 hunter 視為非 plan 階段、不套用排除（fail 朝多報方向）
  - `{{USER_FOCUS}}` = 主代理或 user 提供的聚焦提示，並包含上述固定規則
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
- 兩臂 findings 先 file+line 初篩合併（同 file + 同 line 視為候選同條、保留兩臂的 `why` 文字），主代理再以語意鍵（同 type＋同 file＋old_ref/failure scenario 語意相同）覆核形成候選群組並記 `merged_from`；無法可靠判定同一時 MUST NOT 合併而各自計數（fail 朝多計）。`raw_count` 記覆核後條數；若驗證後群組內 evidence outcome 不一致而拆分，SHALL 重算為最終驗證列/群組數。
- frontmatter `hunter: codex+gemini`；若首發 Codex 臂失效、由 Explore 補位而 Gemini 成功，兩席均完成時填 `claude-explore-fallback+gemini`、`replaces_arm` 記被替換臂（Codex 開車雙臂為 `claude+gemini`、依主駕駛路由）。
- 若需要讀 per-arm log（`.rsx/run/council/log.<arm>.jsonl`）核對本次結果，**SHALL 排除 `rec.get("command") == "muse"` 的行**（`/sle:muse` 若並行跑會寫入同一份 per-arm 檔）。

### 3. 主代理依 type 分流驗證

收到 hunter 清單後：

- `literal` 類 → 跑 Grep 驗證舊字串確實存在；找不到 → **先當可能的 `contract` 重判、不直接刷掉**（防 hunter 策略性誤標）；仍是字面 grep 抓不到才刷掉
- `contract` 類 → Read 邏輯 / 追 code path 確認語意不一致
- 白名單類（`type=contract` 且描述 `experiments/` 或 `.rsx/` 佈局）→ 除違規成立外，讀上下文核實 hunter 的 `scope`；只有 `scope: current-change` 且本次未修才計入阻擋，`unrelated`／`unknown` 只列 warning。`.rsx/` 產出者不明優先視為非阻擋 warning，無論 scope 值為何。缺 `scope` 或值不在 `current-change|unrelated|unknown` → 結果完整性不符，fail-safe 視同 weak verdict。
- 所有 Hunter 原始清單條目一律輸出 `scope: current-change|unrelated|unknown`；非佈局條目也不得省略，主代理仍只用 scope 計算白名單佈局阻擋數。
- `scope: unknown` 只表示「違規事實已確認，但無法確認是否由本次 change 造成」；仍無法證實違規事實本身（路徑不存在、必要 root 缺失、檔案不可讀）才用既有 `incomplete-verification` 並 PAUSE，兩者不得混用。
- probe 抽查若發現本次 change 的 `scope: current-change` 涉及已標 `Reviewed: yes` 的 `probe-<slug>/` 任一檔案，仍 SHALL 掃整個資料夾；視同封存旗標失效，未完成 confirmatory 升級者列 Critical，確認乾淨或已升級後由主代理把 README 改回 `Reviewed: no` 再核實寫回 `yes`。

刷掉湊數造假者；保留真實漂移。

### 4. 寫落檔 `.rsx/drift-hunts/<id>.md`

- **id 命名**：
  - 內部呼叫（有 change 名）→ `<change-name>`
  - ad-hoc → `adhoc-<YYYYMMDD-HHMM>`
- **防蓋檔**：寫檔前 `ls .rsx/drift-hunts/` 確認；若 `<id>.md` 存在 → 序號遞增 `<id>-2.md` / `<id>-3.md`、不覆蓋
- **frontmatter `id` 欄必跟檔名 stem 完全一致**（防 id/檔名漂移）
- **frontmatter `title` 欄 SHALL 填一句話標題**（缺此欄 RAG 索引器會 skip 整份卡片、SLE-60 教訓）
- 照 `${CLAUDE_PLUGIN_ROOT}/templates/drift-hunt.md` 填欄：frontmatter `raw_count`／`new_true_count`（送驗條數／`outcome=new-true` 列數，兩欄語意 MUST NOT 互換）＋`hunter` 填降級後實際執行臂（MUST NOT 只在正文敘述降級而欄位留首發臂）；Hunter 原始清單（每條六欄 `file/line/old_ref/why/type/scope`）＋主代理驗證表（每列記 `arm`／`source_ref`／獨立的 `validated_scope: current-change|unrelated|unknown` 與 `outcome: new-true|repeat|rejected`，合併群組另記 `merged_from`＋合併理由、群組內 evidence 結果不一致 MUST 拆分後重算 raw_count）＋Verdict 段（raw_count 三類細目：新真 a＝new_true_count／重複 b〔附既往輪次比對證據〕／駁回 c，三者合計＝raw_count；已修／未修留待／是否阻擋下一階段）
- **同 change 多輪索引（只增不改）**：若 change 名為 `<change-name>`，第一輪同時建立 `.rsx/drift-hunts/<change-name>-INDEX.md`；每輪報告完成後只在索引檔尾端 append 一行 `- <輪次>（<檔名>）：<為何再查>`，禁止 prepend、改寫或刪除既有行。重跑同一輪次時不得重複 append 同一 filename；filename-set 核對排除 INDEX 檔本身。**核對報告檔清單時 MUST NOT 用寬鬆前綴（如 `<change-name>*`）掃描**——`<change-name>-bar` 這類共用字首的另一個 change 也會被誤採集；SHALL 用精確匹配 `<change-name>.md` 或 `<change-name>-<純數字>.md`（不含 INDEX 檔）圈定屬於本 change 的報告集合。
- append 失敗時 SHALL fail-loud，禁止自動重試或假裝完成。下次接觸該 change 時，先對報告檔清單與索引中的 filename set 做雙向核對：缺行可補寫並附本輪摘要依據；索引指向不存在報告或有重複行一律 fail-loud，禁止靜默刪改。

### 5. 攤 verdict 給 user

- 列數字摘要（raw_count N 條＝新真 a〔new_true_count〕/ 重複 b / 駁回 c；已修 X 條 / 未修 Y 條；阻擋數 = 經主代理核實屬實〔outcome≠rejected〕仍未修者，其中白名單佈局違規另需 `validated_scope: current-change` 才計入、`unrelated`／`unknown` 不算）
- 列 `.rsx/drift-hunts/<id>.md` 路徑讓 user 點開
- 若有「未修留待」或「contract 漂移嚴重」→ 攤給 user 決定是否進下一階段。**若由 `/sle:plan` 自動迴圈內部呼叫，本出口的「攤給 user」語意，交回 `/sle:plan` 自身定義的停止條件決定，不在此獨立觸發停點**

### 固定結果、查證與失效臂集合

- 每個出口都必須依序回傳唯一的 `status / failed_arm / evidence / replaces_arm / pause_reason / verdicts` block；`status` 只可為 `PAUSE` 或 `COMPLETED`，`PAUSE` 時 `pause_reason` 不得為 `none`。派發前或預掃未完成時，阻擋數與落檔路徑寫 `none`；已取得的結果不得因 PAUSE 清空。`pause_reason` 為封閉枚舉，僅可為六值之一：`prompt-limit-too-small` / `prompt-exceeds-safety-target` / `required-review-seats-unavailable` / `direction-conflict` / `incomplete-verification` / `guard-event-write-failed`，MUST NOT 自造新值，caller 收到列表外值一律 fail-safe `PAUSE`。
- drift-hunt 屬預掃非裁決，`verdicts` 欄放實際產出席位的結果標識，格式 `<席位名>: scan-complete（N 項）`（席位名為實際執行者 codex／gemini／claude／explore，依主駕駛路由——Claude 開車雙臂為 codex+gemini、Codex 開車雙臂為 claude+gemini；Explore 承接時另以 `replaces_arm` 表達佔位關係）；席位完整性對 drift-hunt 指本輪唯一要求席位有此結果標識。
- active limit 與 review 相同；block 結構解析失敗、探索結果缺 `file/line/old_ref/why/type/scope` 六欄任一、空輸出或要求席位缺失，回 `required-review-seats-unavailable` 並不得寫 done event。任何 finding 的 `scope` 非 `current-change|unrelated|unknown` 時，視同格式不符、fail-safe 依既有 weak-verdict 紀律處理。`--arm` 顯式單臂失敗時 fail-loud，不降級。
- auto 序列遵守主駕駛路由的序列（Claude 開車 codex→gemini→Explore、Codex 開車 claude→gemini→fail-safe PAUSE；見上「主駕駛偵測」段）；若本 invocation 的失效臂集合已含某臂，直接跳過並在 evidence 列前置跳過臂。若剩餘 CLI 本輪失敗，末端 fallback 依主駕駛：Claude 開車 Explore 的 `replaces_arm` 記實際失敗臂、雙 CLI 預先失效只派一個 Explore（`replaces_arm` 記原序列本輪首選但被跳過的臂、不可假裝完整雙臂）；Codex 開車無 Explore 構造、剩餘 CLI 均失效即回 `required-review-seats-unavailable` 的 `PAUSE`，不假裝有第三 floor。
- literal finding 先 Grep，contract finding 讀邏輯；環境規則／不存在類 finding 必須記 `roots / patterns / result / classification`。構建 prompt 前把 cwd repo root、session active workspace roots、proposal Impact 絕對路徑所屬 repo root、`REVIEW_INPUT` 列出的檔案所屬 repo root、user 明列的 workspace roots、呼叫前既有 `SLE_GEMINI_EXTRA_DIRS` 的可觀察聯集分成「本輪必要 verification roots」與「已知但未被 finding 精確引用的其他 roots」；只有前者需搜尋或授權，後者僅供臂指出應補查、不得無條件遞迴搜尋（Gemini `--add-dir` 只接受目錄，授權轉最小可讀父目錄、只以子程序環境一次性傳入；路徑分隔用 `os.pathsep`）。`classification` 僅可為 `confirmed`（原文＋來源層級/適用範圍吻合）、`claim-refuted`（原文存在但適用範圍不吻合，或不存在類找到既有實體）、`unsupported-claim`（完整必要 roots 查無原文）、`not-yet-created`（proposal/tasks 明列將於實作階段建立）、`confirmed-absent`（完整必要 roots 搜尋後確認不存在）、`incomplete-verification`（必要 roots 無法解析或補不齊，先補齊重查仍不完整立即 PAUSE）。必要修法指向唯讀 target、明確不動項或 user 底線時回 `direction-conflict`，不得靜默駁回。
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
