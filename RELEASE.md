# SLE source 發布驗收

從 `AGENTS.md` 搬來（該檔只留一行指標，這段不必每次開 session 都常駐）。
改動邊界與「要 bump 哪些版本號」仍以 `AGENTS.md` 為準，本檔只講發布與驗收。

## 驗收看 hash 不看版本號

發布後的驗收不是看版本號、是比檔案 hash——`md5sum C:/sle/skills/<改過的>/SKILL.md` 對上該宿主 cache 裡的同一支。

## 三宿主部署方式不同

- **Claude Code**：走 directory marketplace（`C:\sle`），跑 `claude plugin marketplace update sle` 再 `claude plugin update sle@sle` 建新版本快取（已開的 session 要重啟才換）。
- **Codex**：
  - 首次從 GitHub 安裝：`codex plugin marketplace add sleepeeee/sle`，再跑 `codex plugin add sle@sle`。首次註冊非預設分支時，marketplace add 加 `--ref <分支>`。
  - 已註冊 GitHub marketplace：先跑 `codex plugin marketplace upgrade sle` 刷新遠端 catalog，再跑 `codex plugin add sle@sle` 更新快取；upgrade 沿用已註冊的 ref。
  - 本機 directory marketplace（`C:\sle`）：跑 `codex plugin add sle@sle` 建立新版本快取。
  - 更新後以 `codex plugin list --json` 核對版本與安裝目錄，再跑本文件下方的 L1／L2 驗證。
- **AGY**：先 `trash ~/.gemini/config/plugins/sle` 再 `python scripts/stage_gemini_extension.py <你的使用者目錄>/.gemini/config/plugins/sle`（staging 腳本要求 destination 不存在）。**備份不能留在 `~/.gemini/config/plugins/` 底下**：AGY 把該目錄裡每個子目錄都當外掛啟用（2026-12-01 L3 實呼實測：15 個 `_bak-*` 舊 SLE 備份各帶 16 技能＋1 hook，與新版並存，模型還挑到舊備份的技能路徑）。要備份就放到 `~/.gemini/config/` 的別的資料夾，部署後用 `agy plugin list` 確認只有一個 sle。Gemini CLI 宿主已於 2026-12-10 退役（客戶端停用），SLE 不再提供其擴充。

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
2. 整合：`python scripts/release.py land --source <分支或提交> [--review-pin <釘住檔>]`（動了可分發檔時必填；旁路須明寫 `--no-review-pin <理由>`）。條件：source 必須是 target（預設 `refs/heads/main`）的後代；動了可分發檔而版號沒高於 target 時，由 land 在 target 當下的舊值上 +1 並產生一個 release 提交；最後以 `git update-ref <ref> <new> <old>` 帶舊值寫入（別線先到就失敗、什麼都不寫，exit 3，先 rebase 再重跑）。target 若被某 worktree 檢出，會先把該 worktree 同步前進，有衝突變更就拒絕。
3. 發布後驗證（免費）：`python scripts/release.py verify`（L1 三宿主逐檔 hash／版本／缺檔／殘留；L2 是**安裝目錄的結構檢查**（技能檔有沒有被發現、hook 有沒有註冊），不是宿主真的載入完成的實測——要講「宿主內載入」只能引用 `record-live` 登記的 L3 證據；另有第五個出口 `source length`——技能長度契約，量**要發布的那個 commit**，與 L1／L2 同一個 rev，不是本機工作樹、也不是各宿主安裝副本）。`source length` 不是宿主：它不寫進狀態檔（`status` 看不到它），`--host` 與 `--retry-failed` 也不會跳過它，紅一樣讓 verify exit 1。**這條的邊界要看清楚**（2026-11-30 更正，之前這段寫的是舊行為）：三個入口都看它，判準只有一份（`release_verify.length_contract_problems`）。`verify` 紅＝exit 1；`land` 的整合閘門也擋——候選 commit 的技能**超標、關鍵段缺失、讀不到該技能檔（被刪或改名）全部 exit 2 拒絕整合**，不看你有沒有記得先跑 verify（2026-11-30 第 4 輪審查 R4-C01 查證：以前 land 用「讀不到」字串把缺檔放掉，註解宣稱由 `tree_problems` 兜底，而那道兜底只查版號與 description，等於刪掉契約技能就能出貨；現在三道閘門共用同一份判準、一律 fail-closed）；**支援紀錄產生者**也看它——來源長度紅時 `scripts/qualification_records.py` 不寫 ok 紀錄，並把該宿主那份**同一個 `plugin_version`** 的舊紀錄標 `revoked_at`（撤別的版等於用無關候補的失敗打掉仍合法的研究交接）。核驗結果連來源維都沒回報（缺 `source.length`）時判「缺證」：不簽發，也**一張紀錄都不動**——沒證據不等於有證據。**這兩份紀錄防的是「誤填」，不是「同權限代理蓄意偽造」**（2026-11-30 第 5 輪審查 R5-C01 要求明示的邊界）：`~/.sle/qualification/support/` 與 `grants/` 住在本機帳號目錄，`hooks/pre_tool_use_qualification_guard.py` 只擋得住代理的寫檔工具，擋不住同帳號的直接寫檔；`_meta` 與各欄 sha 只能抓出身分錯配與內容漂移，識不出「寫紀錄的人就是跑核驗的人」。所以：要把它們當成**不可自簽**的資格證明，前提是把產生者搬到代理寫不進去的信任邊界（或由獨立持有金鑰的一方簽署）——那個決定在 `openspec/changes/research-qualification-producers` 的 task 0.1，還沒拍。在那之前，本 repo 任何說明檔與 `status` 輸出、研究帳本都**不得**把 `receiver_support_status`／`authorization_status` 講成「不可偽造」，只能講「與本機這份基準一致」。**支援紀錄是「點時核驗」，不是原子一致**（2026-11-30 第 6 輪審查 R6-M02 要求明示）：產生者在取樣與簽發那一刻比對安裝處的隨版契約與 manifest，也偵測「核驗期間被換檔」；但「換掉再換回同樣位元組」這種 ABA，前後兩次取樣都看不出來——要更强的承諾需要安裝層的交易鎖，不在這支腳本的承諾範圍，`qualification_records.write()` 的 docstring 與 self-check ⑨b 都以這個上限為準（ABA 那條斷言的是「照樣放行」，把上限釘成測試而不是口頭承諾）。安裝處檔案的讀取判準只有一份（`release.read_install_file`：認邏輯路徑的安裝根、根以下拒絕 symlink／junction、有大小上限、I/O 失敗分類成 `missing`／`outside_root`／`link`／`too_big`／`unreadable`），產生端與讀取端共用，不得各寫一套。發布前想先驗還沒 land 的候補：`verify --rev <完整 SHA>`，出口與正式 verify 同一個，輸出會標明核驗對象並提示「這不是 HEAD」。即便如此，支援紀錄本體仍只證明 L1／L2（統稱**安裝副本與安裝結構核驗**：L1 逐檔比對安裝副本、L2 查安裝結構，都不含「宿主真的載入完成」，那屬 L3），不要把「紀錄 ok」讀成「verify 全綠」，讀的是那段 `verify_command` 的 exit。壞的宿主修好後 `verify --host <h>` 或 `--retry-failed` 只重跑它。`status` 看五段狀態；`python scripts/release.py l3 --from <整合前 target SHA>` 判斷這次變更要不要實呼（必須明確指定基準，避免漏掉較早提交的必要實呼），實呼花額度、須使用者授權，做完用 `record-live` 登記證據（證據 JSON 必須有 `scope`：`council-route`＝council 路由與政策載入實呼、`host-skill-load`＝宿主載入 plugin 後技能被發現、`host-workflow`＝宿主內實際跑工作流；舊證據沒有 scope 一律顯示「scope 未知」，不得當成宿主內實呼）（證據檔須為 JSON：`host`、`commit`＝當前 HEAD、`result:"pass"`，過期或失敗的拒收），否則一律顯示「未驗證」。
4. 推送守門：`land` 會在整合後的提交上留 `refs/notes/sle-land` 留痕（pin 摘要或旁路理由）；`python scripts/release.py install-hook` 另裝 pre-push，推 main 且動了可分發檔卻沒有留痕就擋（緊急旁路 `SLE_ALLOW_UNLANDED_PUSH=<理由>`，理由會印出）。pre-push 要使用者同意後才安裝（它改本機 git 設定）。留痕記 `base`（land 前的 target 位置），pre-push 沿 base 鏈往回接到遠端已有的祖先，鏈上每一段動了可分發檔都要有留痕（舊版只驗 tip，疊一個文件提交就能遮住前面的未審提交；改名搬檔也用 `--no-renames` 計入）。**限制要看清楚**：note 只存在本機、不隨 push 走、任何人可手動補（含手寫 base）；`--no-verify` 可繞過 hook；rebase 會讓舊 note 丟失（保守誤擋）。所以它防的是 Agent 的誤操作，不是蓄意繞過；蓄意繞過只能靠遠端強制（方案見 sle_speace 的 backlog 筆記，需使用者核准才設）。所以它防的是「忘了走 land」的誤操作，不是惡意繞過；真正的強制要在遠端（分支保護）做。
5. 審查對象：審查前 `python scripts/review_pin.py pin --out <檔> --scope <本線路徑…>`；提交前或 land 時 `verify`／`--review-pin` 比對，掃入未審路徑或審後內容變更都會擋，可分發檔的變更要求增量審查。

## 可跑的 self-check

在 `C:\sle` 根目錄執行：

```powershell
python scripts/council.py --self-check
python scripts/sle_policy.py --self-check
python scripts/sle_init.py --self-check
python scripts/chatgpt_seat.py --self-check
python scripts/lit_openalex.py --selfcheck
python scripts/prepend_log.py --self-check
python scripts/check_goal_ledger.py --self-check
python scripts/wait_council.py --self-check
python scripts/release.py --self-check
python scripts/sle_doctor.py --self-check
python scripts/release_verify.py --self-check
python scripts/qualification_records.py --self-check
python scripts/direct_seat.py --self-check
python scripts/research_cli.py --self-check
python scripts/web_seat.py --self-check
python scripts/web_seat_core.py --self-check
python scripts/gemini_web_seat.py --self-check
python scripts/council_stats.py --self-check
python scripts/review_pin.py --self-check
python scripts/stage_gemini_extension.py --self-check
python scripts/gen_codex_agents.py --self-check
python hooks/test_post_tool_use_index.py
python hooks/test_pre_tool_use_notes_guard.py
python hooks/test_qualification_guard.py
python scripts/kb_index.py --self-check
python hooks/test_kb_hooks.py
python scripts/seats.py --self-check
```

雙模式與派發變更可在已安裝 pytest 的環境逐組跑下列低負載離線回歸。Goal 格式檢查未帶 `--mode` 時會依序驗 Guarded 和 Trust，涵蓋跨模式錯用及 CRLF UTF-16 字數上限。

```powershell
python -B -m pytest -q -p no:cacheprovider tests/test_governance_mode.py tests/test_consent_gates.py
python -B -m pytest -q -p no:cacheprovider tests/test_cli_send_permission.py tests/test_web_not_sent_proof.py
python -B -m pytest -q -p no:cacheprovider tests/test_direct_send_once.py tests/test_direct_return.py
python -B -m pytest -q -p no:cacheprovider tests/test_trust_transport.py tests/test_trust_web.py
python -B companions/tests/check-goal-format.py skills/research-goal/SKILL.md
```

Notes 預算入口：`python scripts/sle_upgrade.py --check-notes <root>` 唯讀檢查；只有輸出 `AUTO` 項目或紅牌需修復時，才執行明確變更入口 `--fix-notes <root>`，然後重跑唯讀檢查。一般 `prepend_log.py <log.md>` 寫入後會自動執行日誌三層輪替。

只有改動 pointer/routing 才追加 `python scripts/pointer_check.py`；它需要外部 `agent-reach`。self-check 只涵蓋被測分支，不代表每個宿主載入或外部服務 runtime 都已通過。

只有動到 claude 臂的 spawn／憑證／plugin 載入才追加（**會花錢，2026-10-25 實測 `total_cost_usd=0.4315`、促銷額度實扣約 US$0.44**，離線 self-check 不含它）：`python scripts/council.py --live-arm --cwd C:/sle_speace`。`--cwd` 照 AGENTS.md 的工作目錄鐵則指 `C:/sle_speace`，指到本體一樣會生出 `C:/sle/.rsx/run/`。
