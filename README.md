# sle — Simple Lazy Engineering（極簡研發流）

rsx 的極簡替身，做成可分發的 Claude Code plugin。以 OpenSpec（`opsx:*`）為底層、
砍掉繁重儀式——**異質模型對抗審查**（`review`，唯一阻擋點）配上**漂移掃描**（`drift-hunt`，只提供資訊），其餘交給 LLM 判斷。**80% 想清楚，20% 做。**
知識卡寫入即自動向量索引（`post_tool_use_index.py`，引擎選配——不裝一切照常、grep 兜底）。

設計理念與中心思想 / sle↔srsx 交換契約 / 產出時機地圖 → `/sle:about`（跨切設計參考；sle 無中央 SOP 檔，各 skill 自包含）。

## 技能入口（plugin skill，手動＋模型雙觸發；**`autopilot` 例外＝僅使用者顯式呼叫、僅 Claude Code**）

| skill | 階段 | 做什麼 |
|---|---|---|
| `/sle:init` | 初始化 | 自帶 `.rsx/` 初始化（無 srsx 依賴）。**新專案先跑這個。** |
| `/sle:research-goal` | 研究情境協調（生成者） | 從研究交接完整盤點 RAG／圖譜／實驗／外部證據，白話總結＋雙臂比較三方案（使用者沒指定題目時，可由 AI 從既有工具反推候選題、使用者挑或改題）；**預設先討論後只交付一段可複製、可貼入新 Claude 對話的單一 `/goal` 文字，只有使用者明示在本對話執行才接 plan／ship**。goal 正文只放問題、什麼答案算數、不准碰什麼，外加使用者核准的工作時間目標（不含硬體計算，超過不停）與長跑計算的條件式起跑單，執行中要問的事交付前先問完、臨時的改問雙臂；交付時附一行建議對話名稱，再加研究專屬固定句（含 rigor 七步一行；rigor 全文由接收者開工時載入）；condition 全文 ≤4000 字元且完成條件先行，交付前只做生成者自檢。接收者逐關執行：審查分三關（開跑前 muse＋review＋drift-hunt、結果後 review、收尾 drift-hunt＋全新子代理終驗），**每一關加起來兩席**、各指令分別計數不得互相抵銷，優先兩個不同來源，臂壞了由主代理派子代理補位並在報告標明同源；任何主張被採用前 review、最後貼 `check_goal_ledger.py` 原始輸出（FAIL 能補就補，補不了列缺口、流程報未完成，不擋 goal 結束）——它只證四類機器旁證（派發與回程、凍結檔 sha256、終驗報告 sha256 與時間、終驗後交付檔未再改），**不判終驗結論、不判報告寫得好不好**；持續查 RAG 與圖譜、積極建卡，細則在 `/sle:research-run`。題目可標成「範圍型」：使用者核准範圍，接收者做完一批子題就在範圍內自選下一批續攻，每批一本帳。不是 autopilot；只讀或只要提示詞時不啟動執行。 |
| `/sle:explore` | 想清楚 | 六動作全跑、無快速通道：意圖逆推 → why-now → 盤本地知識(RAG→grep) → **scout pool router**（tech / lit-light / community / video）找現成 → `/sle:muse` 召異質視角 → 定案。出口列出這次實際查了什麼、問了什麼（對話為主；達門檻的知識當下寫卡）|
| `/sle:plan` | 定計劃 | 先用 `opsx:propose` 建立／接續相符的 OpenSpec change（不得跳過）→ 每輪 `drift-hunt`（只提供資訊）→ 對抗式 `review`（唯一阻擋點）；全席 `PROCEED` 可提前結束，同一 change 累計最多三輪、重開不歸零（**autopilot 期間輪數上限不適用**）。三輪用完（autopilot 期間改為達降級門檻時）仍沒過就照計畫接 `/sle:ship`，沒解的問題寫成 tasks 的「已知風險」、研究結果標 exploratory；只有權限或秘密、資料破壞、不可逆、對外契約、金錢或外部系統副作用、資安漏洞、缺使用者資訊才 `PAUSE`，不逐輪詢問使用者。|
| `/sle:ship` | 做+收尾 | 七步序列建立在 OpenSpec 生命週期上：`opsx:apply`（debug 根因順序 / FAIL→PAUSE，含 `/sle:exp` 路由、預設派便宜模型 executor）→ `/sle:review` 審實作（最多兩輪，用完直接往下歸檔，仍有 FAIL／Critical／Major／高風險項才 `PAUSE`，plan 已列為已知風險的同一問題除外（實際改動升級為安全類仍 `PAUSE`）；autopilot 期間不適用）→ `/sle:drift-hunt` 掃漂移 → `openspec validate --strict` → `opsx:sync`/`archive` → 產出捕捉（含實驗彙整、manifest 版本核對）→ commit → RAG 索引（**autopilot 期間只跑到第 4 步 `validate` 為止（有閘門時含閘門處理），不 sync／archive／commit／索引**）。觸發起跑單的花錢／長跑計算不在第 1 步開跑：第 4 步後把起跑單（含先導原文）給你看，**你點頭才正式開跑**，沉默不算|
| `/sle:drift-hunt` | 影響掃描（獨立） | 派 agent 掃連帶影響、只列不改、落檔 `.rsx/drift-hunts/<id>.md`；plan 內不阻擋流程。|
| `/sle:review` | 審查（獨立、唯一阻擋點） | 異質模型對抗審查（臂集合依主駕駛防自審路由）；外部臂本次 invocation 失敗時由等權 subagent 補位。預設 `--arm auto = both`；衝突攤牌、不機械整合 |
| `/sle:muse` | 發想（explore 第 5 動作固定跑，也可獨立喊） | 召異質雙臂當發想夥伴補角度（臂集合依主駕駛路由；早喊深挖問題 / 晚喊檢查方案）。**非阻擋**——不出 verdict、不擋流程；產出當線索、分 idea/fact-claim，user 過濾 |
| `/sle:lit` | 研究工具（獨立、純手動） | 多主題批量文獻深探：aero 搜尋 → recall-first 過濾 → 主代理序列下載+驗檔 → 並行 Sonnet 子代理建三層 LIT 卡 → literature RAG 索引。產物落 `.rsx/literature/`（LIT 卡+RUN log）。不參與 ship 收尾（序列 IO/並行認知） |
| `/sle:autopilot` | 離場託管（**僅使用者顯式呼叫、僅 Claude Code**） | 使用者要去睡覺／離開，但手上的 change 還沒做完時喊。接管 `plan` 續跑與 `ship`（**不接 `explore`**——待辦來自 `tasks.md`，方向仍由使用者拍板）；原本要問使用者的岔路改呼叫 `council.py` 取兩個異質臂的**顧問**意見後主代理自己拍板並記錄採納方／證據／異議。卡住時同一項目連 3 輪無實質改善才降級（換路徑 → 換項目 → 全部窮盡才停手）。**權限止於改工作樹檔案**：不 commit、不寫 git index、不 archive、不 push；`ship` 只跑到第 4 步 `openspec validate`（有閘門時含閘門處理）；**花錢計算只在你出發前簽好的條件式起跑單內開跑**，先導不是明顯過、或簽核後改過程式就停在閘門等你。收尾給「做了什麼／卡在哪／替你做過哪些決定／改了哪些檔／未存檔」。**沒有防謊報機制**——早上靠 diff 對帳，不是讀它的敘述 |
| `/sle:fig` | 研究工具（獨立、非守門） | 要把結果畫成圖或放進報告前先讀：五條中心思想（數字追得到出處、畫不確定度或明說單一 seed、圖與腳本同住、caption 先講結論、不誤導）；尺寸、輸出格式、圖上標題這類排版慣例依場景放寬、三個落點（實驗圖進實驗目錄——`.rsx/sle.lock` 的 `experiments_dir`，未設定時為專案根 `experiments/`——的 `EXP-NN_<slug>/figures/`、知識卡的圖跟著卡走、正式報告走專案既有慣例）、腳本與圖同置、caption 先講結論。零腳本、不附樣式模組 |
| `/sle:exp` | 研究工具（change 內外皆可、非守門） | 陪一個實驗走完一生：正式 EXP 走設計站六問(mode 分級) → 開卡 → 跑 → 收卡；批次探針 `probe-<slug>/` 只需 Trigger/Status、跳過 prereg，需 confirmatory 結論時升級正式 EXP。根目錄白名單限 EXP/probe/shared/README，同功能程式寫第二份前先複製進 shared/ 測過；`concluded`/`promoted` 需 `Reviewed`，三入口抽查整個 probe，已 `Reviewed: yes` 且被本 change 觸及仍須重掃。runs 全記、prereg 先行、baseline 對照靠紀律，`/sle:review` 抽查兜底。產物落實驗目錄。不參與 ship 收尾 |
| `/sle:debug` | 研究工具（change 內外皆可、非守門） | 原因不明或重複出現的 bug 結構化排解：重現 → 最小化 → 看中間輸出 → 對照文件，根因未確認不准提修法；連續三次修復失敗轉懷疑架構。與 ship 的 FAIL→PAUSE、exp 的失敗處理分工，不重疊。不落檔、不參與 ship 收尾 |
| `/sle:rigor` | 思考素養（被其他技能載入） | 跨情境的科研思考循環正本：先定義問題（主張要到哪一層：觀察→相關→預測→因果→機制）、攤開問題空間（挑視角、畫量測鏈）、至少兩個競爭解釋與其關係、先用已知排除、挑最能區分的檢驗、攻擊自己、結論只到證據允許的那一層，加上證據與誠實；視角清單與量測鏈、因果結構、尺度、異常、模型與現實、分析習慣等展開在 `references/lenses.md`。explore 攤方案前、plan 修正計畫前、debug 寫根因假設與第二次修復失敗時、exp 過設計站時與研究 goal 接收者開工時載入（goal 固定句只放七步一行）。不改任何流程或輪次 |
| `/sle:research-run` | 研究執行流程記帳（被 goal 載入） | 研究 goal 接收者與 execute 模式的流程細則：SLE 路由（改程式走 plan／ship、實驗走 exp、文獻 lit、除錯 debug、出圖 fig、卡住找 muse）、三關審查與上限、`check_goal_ledger` 審查帳、卡點證據、RAG／圖譜票根、積極沉澱、結果區塊與總表、範圍型題的續攻（以批工作、一批一本帳、每批的 muse 先於判定標準） |

## 結構

```
.claude-plugin/  plugin.json + marketplace.json     Claude manifest；hooks 指向 hooks/claude-codex-hooks.json
.codex-plugin/   plugin.json                        Codex manifest；hooks 指向 hooks/claude-codex-hooks.json
gemini-extension.json + stage_gemini_extension.py  Gemini 專用 staging
plugin.json + hooks.json                            AGY manifest 與 hook
skills/          init/explore/plan/ship + drift-hunt/review/muse/lit/exp/fig/debug/autopilot/research-goal/research-run/rigor/SKILL.md + about/SKILL.md
                                                    既有三階段、審查/工具/託管與研究情境協調入口；about 為跨切設計參考
                 explore/references/scout-pool.md   scout pool 執行協定（SKILL.md 按需載入）
                 about/references/{council,rsx-exchange,claude-shaped-science}.md  council 基建、.rsx 交換契約細節、外部科研 harness 對照
scripts/         sle_init.py sle_upgrade.py council.py council_shared.py council_arms.py prepend_log.py lit_openalex.py check_goal_ledger.py
                                                    .rsx 初始化（sle_init）+ 契約合規檢查與 awareness 同步（sle_upgrade，靠 late import 取 sle_init 的符式；唯讀 `--check-notes`／明確 `--fix-notes`）
                                                    + 三臂 CLI dispatch（codex/gemini/claude、review/drift-hunt/muse/autopilot 四個 caller、主駕駛防自審路由住 skill 層；
                                                    掃描根與私有暫存目錄守門住 council_shared，三臂 argv／env、退出碼與 SCAN_ROOTS 解析住 council_arms，council.py 只剩薄入口與 self-check）
                                                    + log.md 安全 prepend 後自動執行三層輪替 + OpenAlex 批次摘要補值（stdlib、熔斷、--selfcheck）
hooks/           pre_tool_use_notes_guard.py post_tool_use_index.py _run_index.py
                 test_pre_tool_use_notes_guard.py test_post_tool_use_index.py README.md hooks.json
                                                    Hook manifest 依宿主分流；source 的 hooks/hooks.json 刻意為空，避免不同事件 schema 互撞。
                                                    Claude Read notes guard + PostToolUse auto-index hook（知識卡寫入即向量索引、12 group self-check）
prompts/         adversarial_review.md drift_hunt.md muse.md lit_ingest.md  council.py 餵四個 caller 的 prompt（review/drift-hunt 各 3 placeholder、muse 2 placeholder；autopilot 沿用 review prompt 與 --command review，已知限制＝trace 身分與一般 review 混用）+ lit 建卡子代理 prompt（2 placeholder、Sonnet）
prompts/scouts/  tech.md lit-light.md community.md video.md  sle:explore stage 4 scout pool 模板（child-ctx 蒸餾）
templates/       finding.md adr.md ref.md drift-hunt.md lit.md exp.md  .rsx 兼容的輕量追溯模板 + drift-hunt 落檔模板 + 三層 LIT 文獻卡模板 + EXP 卡+config.yaml 合一模板
README.md  CLAUDE.md                                （無 SOP.md——跨切內容收進 /sle:about；實驗目錄與 .rsx/ 根目錄白名單由 drift-hunt 契約掃描）
```

`/sle:init` 會建立/保留 `AGENTS.md`，並讓 `CLAUDE.md` 匯入 `@AGENTS.md`；兩個宿主因此共用同一份專案規則。它也會建 `.rsx/` 5 個子目錄：`knowledge/` `decisions/` `findings/` `notes/` + `drift-hunts/`（每次漂移盤點一檔）。`notes/` 拆三檔（**契約 v0.1**）：`status.md`（當前狀態 marker、AI 主動載入）+ `log.md`（工作日誌 prepend、不主動載入、按需 grep）+ `BACKLOG.md`（5 區待辦）。Handoff（換視窗交接）= AI 把當下 session 精華塞 status.md「交接補充」段，MUST NOT 寫入 MISSION；內容依性質分流，不另建交接資料夾；交接內容 SHALL 自足（引用問題／結論／待辦／警告寫全文，MUST NOT 只寫「有 N 個問題」類代稱）；新視窗讀 status.md 即接續。drift-hunt 同一 change 多輪報告另寫 `.rsx/drift-hunts/<change-name>-INDEX.md`，只增不改。實驗目錄根目錄只允許正式 EXP、`probe-<slug>`、`shared/`、README 與工具鏈豁免；`.rsx/` 根目錄白名單由 drift-hunt 契約掃描。

## 安裝

研究交接可呼叫 `/sle:research-goal <交接內容或檔案>`。預設先討論後只交付一段可複製、可貼入新 Claude 對話的單一 `/goal` 文字；只有使用者明示在本對話執行才接 plan／ship。Claude 的 condition 正文長度 ≤4000 字元（不含 `/goal` 前綴），且完成條件先行。分工：[research-goal](skills/research-goal/SKILL.md) 生成 goal，[rigor](skills/rigor/SKILL.md) 是思考素養正本（接收者開工時載入，goal 固定句只放七步一行），[research-run](skills/research-run/SKILL.md) 是接收者的流程記帳（三關審查、SLE 路由、票根、沉澱）。原生 `/goal` 由宿主實際能力決定，不支援時明示使用 Markdown 契約。技能是提示層契約，不是自動復活服務；另有 `scripts/check_goal_ledger.py` 讀 council log 與登記檔、比對凍結檔／終驗報告／交付檔的 sha256 後印 `LEDGER PASS`／`FAIL`（四類機器旁證，不判終驗結論、不判報告寫得好不好），不是關卡、不會擋住對話。研究 goal 只在每題都有結論時完成（範圍型題的「有結論」指交付：工作時間達目標、沒有合格候選且 muse 也提不出、或新一批的審查席位湊不齊）：做不到只關閉那條路線、換方法續攻，帳本 FAIL 能補就補，補不了列缺口、流程報未完成。

```bash
/plugin marketplace add C:/sle
/plugin install sle@sle
```

裝完重啟 session（或 `/reload-plugins`）。**新專案先 `/sle:init`** 建 `.rsx/`，再 `/sle:explore`。
（已有 `.rsx/`——例如 srsx 建的——可直接 `/sle:explore`。）

## 更新（改了 plugin 後）

directory-source plugin 會把內容**複製**到 cache、跑的是 cache 那份，且各宿主 manifest 的 `version`
是更新開關——**光改檔不 bump version，cache 不會更新**。要動的一共**五份檔、六處**：四份有 `version` 欄的
宿主 manifest（`.claude-plugin/plugin.json`、`.codex-plugin/plugin.json`、`gemini-extension.json`、
根目錄 `plugin.json`）version 要一起 bump 到同一版號，漏一份該宿主就繼續跑舊版；
另外 `.claude-plugin/marketplace.json` 沒有 `version` 欄（所以它不是第五份 version 來源），
但它的**頂層 `description` 與 `plugins[0].description` 兩欄**都掛著版本字串，
不同步會讓 `codex plugin list` 講出錯的版號。改完跑：

```bash
# 四份 manifest 的 version ＋ marketplace 的兩個 description 欄（頂層與 plugins[0]）都同步好 → 再：
/plugin update sle@sle && /reload-plugins
# 或最確實：
/plugin uninstall sle@sle && /plugin install sle@sle   # 然後完全重啟
```

Gemini CLI 不可直接 link `C:/sle`：source 的 `hooks/hooks.json` 刻意為空，直連雖會通過 validator，runtime 不會載入 guard。請先建立版本化 staging 再 link：

```powershell
$version = (Get-Content -Raw C:\sle\gemini-extension.json | ConvertFrom-Json).version
$stage = Join-Path $env:LOCALAPPDATA "sle\gemini\$version"
python C:\sle\scripts\stage_gemini_extension.py $stage
gemini extensions link $stage
```

## 前置（選配）

- **向量索引引擎**（`post_tool_use_index.py` 自動索引 + `/sle:ship` 第 7 步兜底）：
  不裝一切照常——知識仍可 grep，ship 收尾的索引步驟自動略過、不卡收尾。要開語意搜尋，
  推薦裝法：PATH 上放一支 `mcall`（或設 `RSX_MCALL_PATH` env 指到它），底層需要
  Python venv + `sentence-transformers` + `chromadb` + `BAAI/bge-m3` 權重（約 2GB）。
  引擎本身尚未打包成獨立 repo，這段先寫需求綱要，
  獨立 repo 就緒後補安裝連結。`~/.local/bin/mcall` 只是 mcall 解析的 fallback 路徑之一，
  不是推薦安裝位置。**POSIX 平台的自動索引 detach/鎖行為尚未真機驗證**（本機僅 Windows）。
  另需 `python` 在 PATH（hooks 與 `council.py` 皆同前提）。
- **對抗審查**（`/sle:review`）：臂集合依主駕駛防自審路由。Gemini 臂走 `agy --output-format stream-json` + Python stdlib `subprocess`，不需要 `pywinpty`。外部臂失敗時維持席位數量——一臂掛先處置（額度牆時 Gemini 自動換池，其他處置見 council.md；其他失敗補跑一次真 CLI）、仍失敗才派一個 subagent 補位、兩臂都掛派兩個、subagent 也壞就先修執行環境再補回。三臂都沒有總時長上限，唯一的時間型截斷是閒置 watchdog（`SLE_IDLE_TIMEOUT_S`）。Claude 臂走 stream-json 串流並用 owned process lifecycle；閒置中止時無法證明收回則 `orphan_reap_failed`／`PAUSE`，不得同次 fallback。四種執行檔先走 bounded local resolver；外部臂子程序繼承 `SLE_COUNCIL_NESTED=1`，再呼叫 council.py 會快速回 unavailable。主駕駛偵測、完整降級階梯與 exit code 分類以 `council-arm-routing` 與 `skills/about/references/council.md` 為準。
- **漂移掃描**（`/sle:drift-hunt`）：依主駕駛序列選擇掃描臂，外部臂失敗時依 `council.md` 處置（額度牆時 Gemini 自動換池，其他處置見 council.md；其他失敗先補跑一次真 CLI），仍失敗才由等權 subagent 補位；只讀提供資訊、不阻擋 plan 或 ship。`REVIEW_INPUT` 必須列 `SCAN_ROOTS` 絕對路徑根目錄與用途；審查臂不得 `find /` 或從磁碟根遞迴掃描，缺根目錄就回 `incomplete-verification`／`PAUSE`。`--arm both` 是 skill 層旗標（主代理並行發兩個**單臂** `council.py` 呼叫），與 `council.py` 本身無 `--arm both` 選項是兩回事，不要混淆。
- **底層**：`openspec` CLI（`opsx:*` 依賴）。
- **`/sle:explore` 第 4 步 scout pool**：
  - **Agent-Reach**（多平台搜尋路由）：`pipx install git+https://github.com/Panniantong/agent-reach.git` → `agent-reach install --env=auto`。提供 tech / community / video scout 的通道（Exa 語意 / GitHub / Jina / Reddit / Twitter / YouTube / B站 等）。`agent-reach doctor` 查當前通道後端。Cookie 配置 **user 自做、agent 不接觸**（嚴禁貼進對話 transcript）。
  - **aero**（學術文獻多源搜尋）：lit-scout-light 與 `/sle:lit` 的通道；本機入口 `C:/aeroscholar-cli/.venv/Scripts/aero.exe`（裸 `aero` 不在 PATH）。`/sle:lit` 另用 OpenAlex 免費 API 補摘要（`scripts/lit_openalex.py`、免 key）。
  - **video-summarizer skill**（YouTube/B站 + 字幕 + 留言）：video-scout 首選；不可用時降級 agent-reach。

## council.py 進階：env vars + exit codes + log/trace 位置

可選 env vars（設 0 通常為「關閉」逃生口）：

| Env | 預設 | 說明 |
|---|---|---|
| `SLE_EARLY_FAIL_S` | `60` | 60s 0 event/chunk 就提早 fail（exit 7 silent-arm）；設 0 只關掉「從頭無產出」的早夭判定，**閒置 watchdog（`SLE_IDLE_TIMEOUT_S`）仍會攔截啟動後卡住的臂**，不是完全等到 timeout |
| `SLE_RATE_LIMIT_RETRY_S` | `30` | 偵測到 rate-limit 時 sleep 多久 retry 1 次；設 0 關閉 retry、直接回 exit 6 |
| `SLE_COUNCIL_TRACE` | `1` | 是否寫 structured trace；設 0 為**隱私逃生口**（trace 可能含 prompt 回顯 / model 內部訊息），非僅省 disk |
| `SLE_GEMINI_PROMPT_LIMIT` | `16000` | gemini prompt 字元數物理 fail-safe（防 Windows ARG_MAX）；設 0 關預檢（spawn fail 仍走 exit 3） |
| `SLE_GEMINI_MODEL` | `""` | agy 模型 pin，**僅供臨時測試、MUST NOT 常駐**（`setx` 寫進使用者環境變數會讓每個新程式都被固定）。非空時顯式傳入 `--model`，**蓋過 `--tier` 的 gemini 首選模型（分級失效）**；撞額度牆時仍會換到後備（只剩 `claude-*`，同源席位）。未設時 `--tier` 一律明指模型，不交給 agy 服務端挑。已開啟的行程不會因刪登錄檔而丟掉舊值，須重啟或在命令前顯式清空。代號用 `agy models` 查；固定的代號下架會直接報錯 |
| `SLE_PROMPT_LIMIT` | `8000` | sle 紀律 mechanical gate（file-path mode 後 prompt 該 ≤ 8000）；CLI `--prompt-limit N` 優先 > env > 8000；超 → exit 3 fail loud。**muse 例外**：`--command muse` 時自動關閉（非 file-path mode、`CURRENT_THINKING` 帶 context 易撞 8000） |
| `SLE_GEMINI_EXTRA_DIRS` | `""` | agy 跨 root workspace：用 `os.pathsep` 分隔多個額外 dir、council.py 自動 `agy --add-dir <each>`。**只有可寫入的 agy 分支吃它**，而該分支（`WRITABLE_COMMANDS = {"ship"}`）目前不在 CLI `--command` 的 choices（只有 review／drift_hunt／muse）裡 → 現行没有任何 caller 拿得到它，留作保留介面。唯讀席位（review／drift-hunt／muse）一律忽略並印 `[EXTRA-DIRS-IGNORED: gemini]`，讀取範圍由派發單裡的 `SCAN_ROOTS：` 管——那是**讀取紀律、不是隔離牆**（agy 的 `permissions.allow` 只授權、不畫界；`permissions.deny` 真的會擋它點名的路徑，被擋的讀取直接讓席位 exit 3。見 `skills/about/references/council.md` 的誠實邊界） |
| `SLE_IDLE_TIMEOUT_S` | `600` | 距最後一次新輸出多久判定臂閒置卡死（exit 7 silent-arm，與 0-event 早夭同碼）；三臂都適用，是**唯一**的時間型截斷——有輸出就不截斷、沒有總時長上限。設 0 關閉＝完全不截斷 |
| `SLE_HEALTH_PROBE_CMD` | `""`（未設） | 臂失敗（exit ≥ 3）時執行的健康探針指令，輸出攤到 stderr 的 `[HEALTH-PROBE: <arm>]` 區塊與 log。預設未設＝完全不執行，plugin 不假設任何機器特有工具存在。**必須是可直接執行的指令，不能是 shell 函式或 alias**（例如本機的 `hh` 是 bash 函式，要設成它底層的可執行檔） 。**參數不支援帶空格的引號化值**（如 `--config="C:/a b/x.json"` 會被切壞；整個路徑加引號可以） |
| `SLE_HEALTH_PROBE_TIMEOUT_S` | `10` | 健康探針執行逾時 |
| `SLE_CODEX_MODEL` | `""` | Codex 臂**單一模型 pin**；非空時停用自動階梯、只跑該模型一次。它是使用者明確驗證特定模型時的例外，**僅供臨時使用、MUST NOT 常駐** |
| `SLE_CODEX_REASONING_EFFORT` | `""` | Codex 臂推理強度覆寫，會以 `codex exec -c model_reasoning_effort="<值>"` 傳入；例：`xhigh`。pin 生效時直接採用；階梯生效時：`--tier normal` 作為某級未寫 effort 的回退值（階梯自帶 effort 優先），`--tier easy|hard|saver` 則環境變數優先於該級自帶 effort |
| `SLE_CODEX_PROFILE` | `""` | Codex 臂 profile 覆寫，會以 `codex exec --profile <值>` 傳入；空字串不傳，避免分發 plugin 綁死本機 profile |
| `SLE_CODEX_MODEL_LADDER` | 已退役 | 0.8.85 起不再讀取，設了無效、也不提示；自動路由依 `--tier` 分級（2026-11-07 起）：normal（預設）「`gpt-6.1-terra:high` → `gpt-6-luna:max`」、easy／saver「`gpt-6-luna:max` → `gpt-6.1-terra:high`」、hard「`gpt-6.1-sol:xhigh` → `gpt-6.1-terra:high`」。gemini 臂依難度明指 easy／saver hydrogen-high、normal hydrogen-xhigh、hard neon-high；所有 `gemini-*` 同屬 Gemini Models 一池，低於 30% 僅提醒，耗盡或撞額度牆只退 `claude-sonnet-5-5-high`（同源席位）；派臂時 stderr 會印 `[TIER-DEFAULTED]`／`[PLAN]`／`[QUOTA]`／`[QUOTA-LOW]`／`[MODEL-STALE]`／`[MODEL-OLDGEN]`／`[MODEL-UNAVAILABLE]`，`council.py --quota` 可手動查額度與模型世代。`SLE_CODEX_MODEL` 非空時整段停用。兩級不共用時間預算：第一級閒置或失敗就一定進第二級 |
| `SLE_CODEX_TIMEOUT_S`／`SLE_CODEX_MIN_RUNG_S` | 已退役 | 2026-09-29 隨總時長上限與階梯預算一起移除；設了（非空且非 `0`）只印 `[TIMEOUT-DEPRECATED]`、不生效。CLI `--timeout` 同樣退役 |
| `SLE_CLAUDE_ARM_API_KEY` | `""`（未設） | claude 臂改吃**訂閱附的 Claude Platform API 額度**：設了才注入 `ANTHROPIC_API_KEY`、把 shim 從 PATH 與已知候選摘掉、跳過 claude 臂的 Headroom 預檢（codex 臂不受影響）。process env 查無會回查 User 層註冊表（桌面 app 的 session 繼承不到 User 層 env，只設 env 會判成未設＝照扣訂閱）；設成**空字串**是明言關掉、不回查。未設時走訂閱 OAuth。席位用的模型與思考深度不吃這裡，由 council pin（見 `skills/about/references/council.md`） |
| `SLE_HEADROOM_ROUTE_SSOT` | `""` | Headroom route 的 PowerShell SSOT 絕對路徑；CLI `--route-ssot <絕對路徑>` 直接覆寫本變數。設定時 `run_arm` 在階梯迴圈外執行一次 preflight／必要時 repair，確認 codex／claude 臂的 Headroom port 健康（claude 臂設了 `SLE_CLAUDE_ARM_API_KEY` 時跳過——那條路根本沒有 Headroom 可繞）；判定失敗回 `EXIT_PAUSE`（不觸發階梯換級、不觸發健康探針）。未設定時完全不執行 |

CLI 覆寫（`--command`/`--min-chars`/`--early-fail-s`/`--tier`/`--model`/`--effort`；`--quota` 唯讀列各臂剩餘額度）：muse 是發想（非審查），
`/sle:muse` 只要傳 `--command muse`，council.py 就自動等同 `--prompt-limit 0`＋`--min-chars 0`（免 weak verdict 降級）＋`--early-fail-s 0`（muse 會呼叫工具深挖、
期間無 stdout、免 60s 早夭誤殺）；`--command muse` 也讓 live/trace 檔名帶前綴、log rec 帶 `command` 欄位，供
`/sle:review`/`/sle:drift-hunt` 合併時過濾掉並行跑的 muse 行。`--command` 預設 `review`（向後相容，
不影響既有 live/trace 檔名）。

Exit codes（council.py → 主代理降級判斷）：exit ≥ 3 = 該臂失敗、走降級鏈；exit 4 已停用（2026-09-29 移除總時長上限後不再產生）。Claude 臂閒置中止若 owned tree 已收回，exit 7、`recovery.cleanup=reaped`；若無法證明收回，`status=orphan_reap_failed`、`phase=PAUSE`、exit 8，同次 invocation 不換級。其餘 `8`＝`EXIT_PAUSE`，`phase` 欄位區分 Headroom preflight/repair 或 controller 自身例外判定的「換模型也沒用」；muse 呼叫（`--command muse`）自動對 weak/silent-arm 判斷免疫。silent-arm（exit 7）現涵蓋兩種情況：從頭無產出的早夭，以及啟動後閒置超過 `SLE_IDLE_TIMEOUT_S` 停止產出——對呼叫端而言都是「臂沒東西出來」。自動階梯啟用時（未設 `SLE_CODEX_MODEL` pin），codex 臂在階梯耗盡後才視為該臂最終失敗；健康探針同步改為階梯耗盡後執行一次（而非每次臂失敗都跑），失敗時若設定了 `SLE_HEALTH_PROBE_CMD`，stderr 會多一個 `[HEALTH-PROBE: <arm>]` 診斷區塊供分流判斷。完整分類的唯一參考版在 `skills/about/references/council.md`。

Log / trace 位置：所有 runtime state 落 `.rsx/run/`、整個 `.gitignore`、不進 git——避免並行 append 的 merge conflict、git diff 雜訊與假稽核。

| 檔 | 用途 |
|---|---|
| `.rsx/run/council/log.<arm>.jsonl` | 各臂 per-arm 結構化 log |
| `.rsx/run/council/log.jsonl` | master log（`council.py --merge-log` 原生合併，非主代理手動整合） |
| `.rsx/run/council/traces/<ts>-<arm>.log`（muse：`<ts>-muse-<arm>.log`） | structured trace（prompt head + stdout + stderr + token usage、size cap 1MB） |
| `.rsx/run/council/live.<arm>.log` + `live.codex.err.log`（muse：`live.muse.<arm>.log`） | mid-run live tee（`tail -f` 看進度） |
| `.rsx/run/tmp/*` | 各臂 prompt 暫存（考題區，在 gemini 席位 deny 清單內） |
| `.rsx/run/review/*` | `/sle:ship` 的 `git diff HEAD` 與 `/sle:drift-hunt` 的完整機械清單暫存檔（**不能放 `run/tmp`**：那是考題暫存區、在 gemini 席位 deny 清單內，席位去讀會被擋、該臂記 `turn_failed` fail closed；把該目錄列進 `SCAN_ROOTS：` 或 `--cwd` 才是派發前就整席 `exit 3`） |

## 與 rsx 的關係

- **不需先裝 srsx**：`/sle:init` 自帶 `.rsx/` 初始化（引擎 `scripts/sle_init.py`，零 srsx import）。只裝 sle + opsx 就能單獨用。
- **過程**：sle 簡化——只留 `openspec validate --strict` 一道機械關卡，其餘靠 skill 契約與對抗審查。
- **產出**：架構/功能/產出與 rsx 同種且相容——findings/ADR/REF 寫進 `.rsx/`、能被 rsx RAG 掃到。
- **協同演化（非位元相同）**：sle 產出合「sle↔srsx 交換契約 v0.1」（見 `/sle:about`、含 notes 拆檔 known divergence）。刻意不寫 srsx 內部機械
  （`_STANDARDS`/`config.yaml`/`standards_hash`/`magnet`），改用 `.rsx/sle.lock` 標記來源。日後裝 srsx →
  跑 `rsx init` 即「認養」本專案（補那些、保留 sle 既有資產）。
- 兩者共存：同一專案可用 rsx 跑重型 change、用 sle 跑輕量需求。
## OpenSpec change 建立規則

`/sle:plan` 建立新 change 固定走官方 CLI：`openspec new change "<name>"`、`openspec status --change "<name>" --json`、`openspec instructions <artifact> --change "<name>" --json`。不要照舊 change 目錄手刻；Claude、Codex、Gemini CLI、AGY 的寫入 hook 會擋下缺少 `.openspec.yaml` 的 active change。
