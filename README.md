# sle — Simple Lazy Engineering（極簡研發流）

rsx 的極簡替身，做成可分發的 Claude Code plugin。以 OpenSpec（`opsx:*`）為底層、
砍掉繁重儀式——**異質模型對抗審查**（`review`，唯一阻擋點）配上**漂移掃描**（`drift-hunt`，只提供資訊），其餘交給 LLM 判斷。**80% 想清楚，20% 做。**
知識卡寫入即自動向量索引（`post_tool_use_index.py`，引擎選配——不裝一切照常、grep 兜底）。

設計理念與中心思想 / sle↔srsx 交換契約 / 產出時機地圖 → `/sle:about`（跨切設計參考；sle 無中央 SOP 檔，各 skill 自包含）。

## 技能入口（plugin skill，手動＋模型雙觸發；**`autopilot` 例外＝僅使用者顯式呼叫、僅 Claude Code**）

技能清單與用途以各 `skills/<名>/SKILL.md` 的 `description` 為準（宿主自己會列出，不在這裡抄一份）。常用主線：`/sle:init`（新專案先跑）→ `/sle:explore`（依缺口走的循環：事實自己查、只問會改變決策的題；自主程度分 interactive／assisted／autonomous，預設 interactive，見 `skills/about/references/autonomy.md`）→ `/sle:plan` → `/sle:ship`；`/sle:review` 是阻擋式審查，`/sle:drift-hunt` 只列影響，`/sle:muse` 發想不放行；`/sle:autopilot` 僅使用者顯式呼叫、僅 Claude Code。

## 結構

`skills/`（技能）、`scripts/`、`hooks/`、`prompts/`、`templates/`，四宿主 manifest（`.claude-plugin/`、`.codex-plugin/`、`gemini-extension.json`、根 `plugin.json`），以及 Claude/Codex marketplace catalog（`.claude-plugin/marketplace.json`、`.agents/plugins/marketplace.json`）。檔案清單看檔案系統，不在這裡抄。

`/sle:init` 會建立/保留 `AGENTS.md`，並讓 `CLAUDE.md` 匯入 `@AGENTS.md`；兩個宿主因此共用同一份專案規則。它也會建 `.rsx/` 5 個子目錄：`knowledge/` `decisions/` `findings/` `notes/` + `drift-hunts/`（每次漂移盤點一檔）。`notes/` 拆三檔（**契約 v0.1**）：`status.md`（當前狀態 marker、AI 主動載入）+ `log.md`（工作日誌 prepend、不主動載入、按需 grep）+ `BACKLOG.md`（5 區待辦）。Handoff（換視窗交接）= AI 把當下 session 精華塞 status.md「交接補充」段，MUST NOT 寫入 MISSION；內容依性質分流，不另建交接資料夾；交接內容 SHALL 自足（引用問題／結論／待辦／警告寫全文，MUST NOT 只寫「有 N 個問題」類代稱）；新視窗讀 status.md 即接續。drift-hunt 同一 change 多輪報告另寫 `.rsx/drift-hunts/<change-name>-INDEX.md`，只增不改。實驗目錄根目錄只允許正式 EXP、`probe-<slug>`、`shared/`、README 與工具鏈豁免；`.rsx/` 根目錄白名單由 drift-hunt 契約掃描。

## 安裝

研究交接可呼叫 `/sle:research-goal <交接內容或檔案>`。預設先討論後只交付一段可複製、可貼入新 Claude 對話的單一 `/goal` 文字；只有使用者明示在本對話執行才接 plan／ship。Claude 的 condition 正文長度 ≤4000 字元（不含 `/goal` 前綴），且完成條件先行。分工：[research-goal](skills/research-goal/SKILL.md) 生成 goal，[rigor](skills/rigor/SKILL.md) 是思考素養正本（接收者開工時載入，goal 固定句只放七步一行），[research-run](skills/research-run/SKILL.md) 是接收者的流程記帳（三關審查、SLE 路由、票根、沉澱）。原生 `/goal` 由宿主實際能力決定，不支援時明示使用 Markdown 契約。技能是提示層契約，不是自動復活服務；另有 `scripts/check_goal_ledger.py` 讀 council log 與登記檔、比對凍結檔／終驗報告／交付檔的 sha256、再重驗交付卡片的假說回報後印 `LEDGER PASS`／`FAIL`（五類機器旁證，不判終驗結論、不判報告寫得好不好）；它是 ship 放行的必要條件之一，缺件即 `LEDGER FAIL`，但不是宿主層的硬擋——不跑它就等於自己放棄這層證據。研究 goal 只在每題都有結論時完成（範圍型題的「有結論」指交付：工作時間達目標、沒有合格候選且 muse 也提不出、或新一批的審查席位湊不齊）：做不到只關閉那條路線、換方法續攻，帳本 FAIL 能補就補，補不了列缺口、流程報未完成。

```bash
/plugin marketplace add C:/sle
/plugin install sle@sle
```

Codex CLI（GitHub 儲存庫安裝）：

```bash
codex plugin marketplace add sleepeeee/sle
codex plugin add sle@sle
```

既有安裝的更新方式（GitHub 或本機 marketplace）見 [RELEASE.md](RELEASE.md)。首次註冊非預設 GitHub 分支時，marketplace add 使用 `--ref <分支>`；後續 upgrade 沿用已註冊的 ref。

裝完重啟 session（或 `/reload-plugins`）。**新專案先 `/sle:init`** 建 `.rsx/`，再 `/sle:explore`。
（已有 `.rsx/`——例如 srsx 建的——可直接 `/sle:explore`。）

## 更新（改了 plugin 後）

directory-source plugin 會把內容複製到各宿主 cache，且以 manifest 的 `version` 為更新開關——光改檔不升版，cache 不會換。版號與 description 由 `python scripts/release.py bump` 一次寫齊，不要手改；發布、四宿主部署與驗收步驟見 [RELEASE.md](RELEASE.md)。

## 前置（選配）

- **向量索引引擎**（`post_tool_use_index.py` 自動索引 + `/sle:ship` 第 7 步兜底）：
  不裝一切照常——知識仍可 grep，ship 收尾的索引步驟自動略過、不卡收尾。要開語意搜尋，
  推薦裝法：PATH 上放一支 `mcall`（或設 `RSX_MCALL_PATH` env 指到它），底層需要
  Python venv + `sentence-transformers` + `chromadb` + `BAAI/bge-m3` 權重（約 2GB）。
  引擎本身尚未打包成獨立 repo，這段先寫需求綱要，
  獨立 repo 就緒後補安裝連結。`~/.local/bin/mcall` 只是 mcall 解析的 fallback 路徑之一，
  不是推薦安裝位置。**POSIX 平台的自動索引 detach/鎖行為尚未真機驗證**（本機僅 Windows）。
  另需 `python` 在 PATH（hooks 與 `council.py` 皆同前提）。
- **對抗審查**（`/sle:review`）：臂集合依主駕駛防自審路由，網頁席位 ChatGPT 由政策決定（預設派發、非必要席；入口 `scripts/sle_policy.py`，見 `skills/about/references/policy.md` 與 `council.md`「第三席」）。Gemini 臂走 `agy --output-format stream-json` + Python stdlib `subprocess`，不需要 `pywinpty`。外部臂失敗時維持席位數量——一臂掛先處置（額度牆時 Gemini 自動換池，其他處置見 council.md；其他失敗補跑一次真 CLI）、仍失敗才派一個 subagent 補位、兩臂都掛派兩個、subagent 也壞就先修執行環境再補回。三臂都沒有總時長上限，唯一的時間型截斷是閒置 watchdog（`SLE_IDLE_TIMEOUT_S`）。Claude 臂走 stream-json 串流並用 owned process lifecycle；閒置中止時無法證明收回則 `orphan_reap_failed`／`PAUSE`，不得同次 fallback。四種執行檔先走 bounded local resolver；外部臂子程序繼承 `SLE_COUNCIL_NESTED=1`，再呼叫 council.py 會快速回 unavailable。主駕駛偵測、完整降級階梯與 exit code 分類以 `council-arm-routing` 與 `skills/about/references/council.md` 為準。
- **漂移掃描**（`/sle:drift-hunt`）：依主駕駛序列選擇掃描臂，外部臂失敗時依 `council.md` 處置（額度牆時 Gemini 自動換池，其他處置見 council.md；其他失敗先補跑一次真 CLI），仍失敗才由等權 subagent 補位；只讀提供資訊、不阻擋 plan 或 ship。`REVIEW_INPUT` 必須列 `SCAN_ROOTS` 絕對路徑根目錄與用途；審查臂不得 `find /` 或從磁碟根遞迴掃描，缺根目錄就回 `incomplete-verification`／`PAUSE`。`--arm both` 是 skill 層旗標（主代理並行發兩個**單臂** `council.py` 呼叫），與 `council.py` 本身無 `--arm both` 選項是兩回事，不要混淆。
- **底層**：`openspec` CLI（`opsx:*` 依賴）。
- **`/sle:explore` 的外部查證角色（`prior-art`／`lit-scout`／`falsifier`，依缺口才派，見 `skills/explore/references/delegation.md`）**：
  - **Agent-Reach**（多平台搜尋路由）：`pipx install git+https://github.com/Panniantong/agent-reach.git` → `agent-reach install --env=auto`。提供 `prior-art` 的 tech / community / video 通道（Exa 語意 / GitHub / Jina / Reddit / Twitter / YouTube / B站 等）。`agent-reach doctor` 查當前通道後端。Cookie 配置 **user 自做、agent 不接觸**（嚴禁貼進對話 transcript）。
  - **aero**（學術文獻多源搜尋）：`lit-scout` 與 `/sle:lit` 的通道；本機入口 `C:/aeroscholar-cli/.venv/Scripts/aero.exe`（裸 `aero` 不在 PATH）。`/sle:lit` 另用 OpenAlex 免費 API 補摘要（`scripts/lit_openalex.py`、免 key）。
  - **video-summarizer skill**（YouTube/B站 + 字幕 + 留言）：`prior-art` 的 video 通道首選；不可用時降級 agent-reach。

## council.py 進階

環境變數、CLI 覆寫、exit code、log／trace 位置、故障分診在 [skills/about/references/council-triage.md](skills/about/references/council-triage.md)，派發在 [council.md](skills/about/references/council.md)（唯一正本；模型與額度門檻在 `scripts/sle_policy_defaults.json`）。這裡不抄，抄了就會漂移。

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
