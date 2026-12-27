# SLE source 發布驗收

從頭到尾的順序看 `AGENTS.md`「更新 SLE 怎麼做」，本檔只放各步的細節，做到那一步再讀。改動邊界與升版規則也以 `AGENTS.md` 為準。

## 驗收看 hash 不看版本號

發布後的驗收不是看版本號、是比檔案 hash——`md5sum C:/sle/skills/<改過的>/SKILL.md` 對上該宿主 cache 裡的同一支。

## ChatGPT 網頁版 SLE 同步部署

每次 SLE 升版都要更新維護者私人帳號的 `@SLE`，包含只改腳本或 hooks 的版本。只改根目錄說明文件沿用免升版例外。`release.py verify --level all` 只驗三個本機宿主，網頁版另驗。執行發布的宿主缺 Plugin Creator 或登入權限時，把已推送的 SHA 和待辦交給有權限的宿主，標明網頁待部署。`codex exec` 能讀回核對，但更新要人按同意，背景執行按不了，所以改用互動的 Codex。

1. **認清目標。** 用 Plugin Creator 查本人私人外掛，核對 `name=sle`、顯示名稱 SLE、範圍 USER 和上次保存的外掛 ID。讀回檔案和 current_release_id，對照上次發布的包。若有線上獨有修改，先保全並核對來源。不要覆蓋其他外掛、重建同名外掛或變更分享範圍。
2. **從已推送的乾淨版本建包。** 取 `.codex-plugin/plugin.json` 的名稱、版本與描述，根目錄使用 Agent Plugins 1.0 的 `plugin.json`，保留線上介面欄位。取 `git ls-files skills` 的全部檔案，原路徑映射給 `companions/build.py` 的 `from_sle`，不改公開配套包清單。`build.py --web` 只產生提示詞架構師。網頁 SLE 要包含所有技能與參考檔，註明來源版號和本機執行限制，排除本機 hooks、私有設定和工作資料。將範例中的本機路徑與研究線名稱泛化，連結檢查區分 `backlog/<ID>.md` 和 `figures/<slug>/x.svg` 兩個語法示例與真實連結。用現有 `validate_text`、`zipdir` 驗證並建包，留在倉庫外的 `~/.sle/web-sle/<版號>/`。
3. **更新原外掛。** 已同版同內容就直接驗收。否則用 `update_plugin` 帶上讀回的 expected_release_id。更新採覆蓋方式，另核對移除或改名的舊檔，只列出確認已退役的受管路徑。版本衝突或送達不明先回讀，不盲目重送。
4. **驗收。** 重新讀取雲端版號與完整清單，逐檔比對技能和支援檔，核對網頁技能數。從外掛頁「在對話中試用」開新對話，確認選中 SLE，要求唯讀回答來源版號、本次相關技能及另一份包內參考檔的具體內容，逐項對照原文。禁用真實派席或專案寫入做冒煙測試。私人發布紀錄保留來源 SHA、ZIP 雜湊、外掛及 release ID、回讀結果和對話連結。分報已更新、已回讀、已實呼，任一缺證都不能宣稱四端驗收通過。

## 三宿主部署方式不同

- **Claude Code**：
  - 本機 directory marketplace（`C:\sle`）：Claude 直接讀 `C:\sle` 的檔案，不讀快取（[官方說明](https://code.claude.com/docs/en/plugins/loading.md)，2026-12 的實際載入位置也是這裡）。主線的檔案一改，重開 session 或跑 `/reload-plugins` 就用新的，未提交的也算。已開的 session 也可能提早讀到新的技能內文，所以進行中的工作放獨立工作樹。
  - 仍要跑 `claude plugin marketplace update sle` 再 `claude plugin update sle@sle`，讓安裝紀錄與快取跟上。`release.py verify` 比對的是快取，它通過不代表 Claude 讀的是那份。
  - 從 GitHub 安裝的人讀自己電腦的快取副本。
  - 桌面版對話另外會讀 claude.ai 帳號裡自己上傳的同名副本（My Uploads），而且優先於本機這份。2026-12-27 實測，本機已是 0.10.14，桌面版的代理載到的還是帳號裡的 0.10.8。每次升版都直接更新它，使用者 2026-12-27 說「以後也直接換」，不必再問。直接指 `C:/sle` 會被判成不是外掛，所以先做一份乾淨的：`O=~/.sle/claude-account/<版號>/sle; mkdir -p $O; git archive HEAD .claude-plugin/plugin.json LICENSE THIRD_PARTY.md agents companions docs hooks prompts scripts skills templates | tar -x -C $O`，刪掉 `$O/companions/exports/` 裡的 zip，`claude plugin validate $O` 過了再用 SavePlugin 指它的 Windows 路徑。帳號那份若有本機沒有的修改，先保全再換。工具自己可能會跳確認，讓使用者按。`claude plugin list` 和 `release.py verify` 都看不出這個差異。開新對話用 Skill 載入一個這次改過的技能，核對它回報的位置和內容才算數。
- **Codex**：
  - 首次從 GitHub 安裝：`codex plugin marketplace add sleepeeee/sle`，再跑 `codex plugin add sle@sle`。首次註冊非預設分支時，marketplace add 加 `--ref <分支>`。
  - 已註冊 GitHub marketplace：先跑 `codex plugin marketplace upgrade sle` 刷新遠端 catalog，再跑 `codex plugin add sle@sle` 更新快取；upgrade 沿用已註冊的 ref。
  - 本機 directory marketplace（`C:\sle`）：跑 `codex plugin add sle@sle` 建立新版本快取。
  - 更新後用 `python scripts/release.py verify` 核對。`codex plugin list --json` 曾經卡住不動，結束它不影響安裝。
- **AGY**：先在旁邊備好新版並核驗，通過才跟舊版對調。在 `C:/sle` 用 bash 跑：

  ```bash
  G=~/.gemini; S=$G/sle-stage-<新版號>; B=$G/sle-prev-<舊版號>      # 兩個都要是還不存在的名字
  mkdir -p $S/.gemini/config/plugins
  python scripts/stage_gemini_extension.py $S/.gemini/config/plugins/sle
  python scripts/release.py verify --level all --host agy --home $S   # 沒過就停在這裡，舊版還在用
  mv $G/config/plugins/sle $B && mv $S/.gemini/config/plugins/sle $G/config/plugins/sle
  agy plugin list                                                     # 只能有一個 sle
  python scripts/release.py verify --level all
  ```

  暫存只取已提交的 HEAD。對調後複驗失敗，就把失敗版移出、備份移回再複驗。中途停住、安裝位置是空的，先還原備份。備份不要放在 `plugins/` 裡面，複驗通過後連同 `$S` 送回收筒。

## Codex 角色安裝

Claude 的原生角色（`agents/*.md`，呼叫名 `sle:<role>`）隨 plugin 自動載入。Codex plugin 不攜帶 agents，需另裝：

```powershell
python scripts/gen_codex_agents.py --dest <明確目錄>   # 產出 sle-<role>.toml；--dry-run 只印
```

`--dest` 必填，腳本不預設寫 `~/.codex/agents`（那是使用者全域設定，要寫須使用者當次授權；測試或專案用可指向專案的 `.codex/agents/` 或臨時目錄）。TOML 不含 `sandbox_mode`（Codex 不採用 agent 檔內的值）；要硬唯讀請以 `codex exec -s read-only` 啟動父 session。生成物不提交，改 `agents/*.md` 後重跑即可。

## hook schema 分流

Claude/Codex 使用 `hooks/claude-codex-hooks.json`，AGY 使用根 `hooks.json`（部署時由 `scripts/stage_gemini_extension.py` staging 複製）；不要直接改 plugin cache 或把不同宿主 schema 混用。staging 的細部步驟見 `hooks/README.md`。

## 並行工作與整合發布（release.py land／verify／status）

版號的正式配置在整合階段，不在各 worktree：

1. 工作 worktree 只管內容。想延後版號就設 `SLE_RELEASE_DEFER=1`（pre-commit 對「未升版」只警告）；不設則維持原本的擋法。pre-commit 可被 `--no-verify` 繞過，只是早期防錯。
2. 整合：`python scripts/release.py land --source <分支或提交> [--review-pin <釘住檔>]`（動了可分發檔時必填；旁路須明寫 `--no-review-pin <理由>`；只改根目錄的 `AGENTS.md`、`README.md`、`RELEASE.md` 不用釘，也不升版）。條件：source 必須是 target（預設 `refs/heads/main`）的後代；動了可分發檔而版號沒高於 target 時，由 land 在 target 當下的舊值上 +1 並產生一個 release 提交；最後以 `git update-ref <ref> <new> <old>` 帶舊值寫入（別線先到就失敗、什麼都不寫，exit 3，先 rebase 再重跑）。寫入前的順序：先試跑同步（不動檔），再當場跑全套自檢（見「可跑的 self-check」的「發布前」），跑完重新找哪個 worktree 檢出 target（兩個以上就拒絕）並再試跑一次，然後寫入 target、緊接著同步那個 worktree（它若已切走就不同步並說明；同步途中才切走會回 4 並附還原指令），最後寫留痕。有衝突變更就拒絕，target 不動。整個 `land` 期間不理會本機的 `git replace` 與 grafts。
3. 發布後驗證（免費）：`python scripts/release.py verify`。L1 逐檔比對三宿主安裝副本（hash／版本／缺檔／殘留）；L2 查安裝結構（技能有沒有被發現、hook 有沒有註冊）；兩者都不代表宿主真的載入完成，那屬 L3。另有 `source length`：量**要發布的那個 commit** 的技能長度契約，判準只有一份（`release_verify.length_contract_problems`）。`verify` 紅＝exit 1；`land` 用同一判準，技能超標、關鍵段缺失或讀不到技能檔就 exit 2 拒絕整合。它不寫狀態檔，`--host` 與 `--retry-failed` 也不跳過它。安裝處檔案的讀取判準只有一份（`release.read_install_file`：根以下拒絕 symlink／junction、有大小上限、失敗分類成 `missing`／`outside_root`／`link`／`too_big`／`unreadable`）。發布前想先驗還沒 land 的候補：`verify --rev <完整 SHA>`，輸出會提示「這不是 HEAD」。壞的宿主修好後 `verify --host <h>` 或 `--retry-failed` 只重跑它。`status` 看各段狀態；`python scripts/release.py l3 --from <整合前 target SHA>` 判斷這次變更要不要實呼（必須明確指定基準，避免漏掉較早提交的必要實呼），實呼花額度、須使用者授權，做完用 `record-live` 登記證據（證據 JSON 必須有 `scope`：`council-route`＝路由與政策載入實呼、`host-skill-load`＝宿主載入 plugin 後技能被發現、`host-workflow`＝宿主內實際跑工作流；沒有 scope 一律顯示「scope 未知」；另須 `host`、`commit`＝當前 HEAD、`result:"pass"`，過期或失敗的拒收），否則一律顯示「未驗證」。
4. 推送守門：`land` 會在整合後的提交上留 `refs/notes/sle-land` 留痕（pin 摘要或旁路理由）；`python scripts/release.py install-hook` 另裝 pre-push，推 main 且動了可分發檔卻沒有留痕就擋（緊急旁路 `SLE_ALLOW_UNLANDED_PUSH=<理由>`，理由會印出）。pre-push 要使用者同意後才安裝（它改本機 git 設定）。留痕記 `base`（land 前的 target 位置），pre-push 沿 base 鏈往回接到遠端已有的祖先，鏈上每一段動了可分發檔都要有留痕（舊版只驗 tip，疊一個文件提交就能遮住前面的未審提交；改名搬檔也用 `--no-renames` 計入）。**限制要看清楚**：note 不隨一般 push 走（要另外推 `refs/notes/sle-land`）、任何人可手動補（含手寫 base）；`--no-verify` 可繞過 hook；rebase 會讓舊 note 丟失（保守誤擋）。所以它防的是 Agent「忘了走 land」這類誤操作，不是蓄意繞過或惡意繞過；蓄意繞過只能靠遠端強制（方案見 sle_speace 的 backlog 筆記，需使用者核准才設），真正的強制要在遠端（分支保護）做。
5. 審查對象：審查前 `python scripts/review_pin.py pin --out <檔> --scope <本線路徑…>`，要在提交之前跑，它只收還沒提交的改動。先提交再釘會得到空釘（`files` 是空的），`land` 會回「掃入未審查路徑」。重建過安裝包時 `--scope` 要含 `companions`。提交後用 `verify <原釘> --rev <受審提交>` 核對。一般 land 仍拒絕任何快照差異。發現差異先看下節，工具不裁決審查輪次。

### 審後修補

依[工程輪滿後](skills/about/references/seats.md#工程輪滿後)處置。尚有預算、需要實質重審時，只送受影響範圍。輪滿後由主持者在原授權內驗收，無須請示加輪。以下用於落實既有意見，和審後才查到的舊問題。

1. 保留原釘、受審提交及原始意見。核對原釘基準與整合目標，查清新增歷史。目標之後只接一筆受審提交、再接一筆必要修補與回歸。原線有其他歷史時保留原線，在乾淨線重放受審差異，核對原釘並記下重放前後版本。可多步修測。限原釘內普通檔、模式不變。額外測試可在隔離目錄跑。
2. 逐段核對 `git diff --no-ext-diff --no-textconv --no-renames --binary <受審SHA> <修補SHA>`，包括同檔其他功能。從乾淨修補版重現原反例的修復，執行相關回歸與發布驗收。記下兩個完整 SHA、原釘摘要、意見、差異依據、測試及殘餘風險。工具不能認定用途或測試結果。
3. 確認上述條件後在來源庫執行 `python scripts/release.py land --review-pin <原釘> --repair-of <受審完整SHA> --source <已驗修補完整SHA> --target <目標分支>`。沿用原釘查受審版，另核修補邊界並在既有 note 區分兩版。無修正時照常 land。

審後才查到的舊問題，要改原釘外的檔或新增檔案時：受審版先照常整合，接著在同一個任務馬上另做一筆，自己釘住、審過再整合。那一筆是獨立的改動，只審它自己的差異，輪次另計，原來的意見不重送。不留到以後，也不走旁路。

有額外功能、未解安全問題、缺證或測試失敗，只停相關交付，先隔離、修復、重驗。不能只看末版淨差異、換釘或用旁路消除失敗。目標前進時先查新基準，保留原線，先以原釘核對原受審版，再於乾淨線重放受審差異。用 `python scripts/review_pin.py verify <原釘> --rev <重放提交> --since <新目標完整SHA>` 對齊 land 的基準。通過後再套用修補重測。別人也改到同一個檔時，就算 git 自動合得起來，整檔內容也變了，原釘一定通不過。兩條線都重建過安裝包更會直接衝突，因為每次重建都會改寫 `companions/exports/` 整批檔。這時照順序做：

1. `git rebase main`。`companions/exports/` 衝突就先 `git rm -rqf companions/exports`，再 `git checkout main -- companions/exports`（少了前一個，主線沒有的安裝包會一直卡在衝突）。其他檔照內容合，再 `git rebase --continue`，做到 rebase 結束。
2. `git reset --soft main`，退回還沒提交的狀態。
3. 外掛版號別人已經用掉就再升一格，跑 `python companions/build.py` 和 `release.py checks`。
4. 重釘，只重審受影響的檔，再提交。

無法對應時不放行。

## 可跑的 self-check

在要檢查的那棵工作樹根目錄執行 `python scripts/release.py checks`（它只檢查自己所在的那一份）：前景只跑這一個指令，要跑很久就放背景等通知。它照下面的清單跑。

- **日常沿用**：只限 `release.py` 的 `CHECK_INPUTS` 列出的支（輸入都在本庫、純離線）。它讀的檔、Python 版本與直譯器路徑、git 版本與設定、`SLE_*`／`PYTHON*` 環境變數都沒變，且通過紀錄還在期限內（`check_reuse.HOURS`），就沿用。`--all` 改看整個庫（任何改動都重跑），`--no-cache` 不沿用。
- **不沿用、每次實跑**：沒列在 `CHECK_INPUTS` 的支（新加的支預設如此）。要列進去先核實它只讀本庫、不讀使用者設定；讀政策的自檢用 `sle_policy.isolated_global()` 隔開。
- **時限**：每支超過 `release.py` 的 `CHECK_TIMEOUT` 就停掉整串子程序、算沒過。
- **讀檔稽核**只用來找漏宣告，不能證明清單完整：`exists()`、被忽略的檔、子程序換掉 `PYTHONPATH` 都看不到。
- **發布前**：`land` 不論改了哪個檔，一律開一棵乾淨工作樹，對整合後的提交當場全跑，紅了拒絕。跑的途中受測內容變了也算沒過。清單比目標分支少的指令會逐條印「這次拿掉：…」，不擋。

```powershell
python scripts/check_reuse.py --self-check
python scripts/sle_policy.py --self-check
python scripts/sle_init.py --self-check
python scripts/lit_openalex.py --selfcheck
python scripts/prepend_log.py --self-check
python scripts/release.py --self-check
python scripts/sle_doctor.py --self-check
python scripts/release_verify.py --self-check
python scripts/design_history.py --self-check
python scripts/design_reads.py --self-check
python scripts/review_pin.py --self-check
python scripts/stage_gemini_extension.py --self-check
python scripts/gen_codex_agents.py --self-check
python hooks/test_post_tool_use_index.py
python hooks/test_pre_tool_use_notes_guard.py
python scripts/kb_index.py --self-check
python hooks/test_kb_hooks.py
python scripts/seats.py --self-check
python companions/tests/check-goal-format.py skills/research-goal/SKILL.md
python companions/tests/check-build.py
```

每次推送，GitHub 會在 Linux 與 Windows 主機各跑一次上面這份清單（`.github/workflows/self-check.yml` 呼叫 `release.py checks --all --no-cache`）。結果是公開的，所以清單只放離線檢查。要登入、會送出內容或會花錢的驗收寫在下面，不要放進清單。

網頁席的出題、同意與收件在 `seats.py --self-check` 內（離線，用假的 web-consult）。它也會擋「`run_web` 以外的地方自己去問網頁」。Goal 格式的檢查對照現行範本。

先問誰、換誰、怎麼認出拒答、怎麼操作網頁都不在本庫，在技能庫 `web-consult/scripts/`，測試也在那裡。改到兩邊的參數或欄位時，先把技能庫併入主線，再發布本庫。發布前跑一次收發驗收（只送隨機碼）：

```powershell
python scripts/seats.py run --kind muse --web-check gemini_web --cwd C:/sle_speace --out C:/sle_speace/.rsx/run/seats/<新名稱>
```

Notes 預算入口：`python scripts/sle_upgrade.py --check-notes <root>` 唯讀檢查；只有輸出 `AUTO` 項目或紅牌需修復時，才執行明確變更入口 `--fix-notes <root>`，然後重跑唯讀檢查。一般 `prepend_log.py <log.md>` 寫入後會自動執行日誌三層輪替。

只有改動 pointer/routing 才追加 `python scripts/pointer_check.py`；它需要外部 `agent-reach`。self-check 只涵蓋被測分支，不代表每個宿主載入或外部服務 runtime 都已通過。

只有動到 claude 臂的 spawn／憑證／plugin 載入才追加（**會花錢，2026-10-25 實測 `total_cost_usd=0.4315`、促銷額度實扣約 US$0.44**，離線 self-check 不含它）：`python scripts/seats.py --live-arm --cwd C:/sle_speace`。`--cwd` 照 AGENTS.md 的工作目錄鐵則指 `C:/sle_speace`，指到本體一樣會生出 `C:/sle/.rsx/run/`。
