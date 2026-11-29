# SLE source 發布驗收

從 `AGENTS.md` 搬來（該檔只留一行指標，這段不必每次開 session 都常駐）。
改動邊界與「要 bump 哪五份版本號」仍以 `AGENTS.md` 為準，本檔只講發布與驗收。

## 驗收看 hash 不看版本號

發布後的驗收不是看版本號、是比檔案 hash——`md5sum C:/sle/skills/<改過的>/SKILL.md` 對上該宿主 cache 裡的同一支。

## 四宿主部署方式不同

- **Claude Code**：走 directory marketplace（`C:\sle`），跑 `claude plugin marketplace update sle` 再 `claude plugin update sle@sle` 建新版本快取（已開的 session 要重啟才換）。
- **Gemini CLI**：連的是 `%LOCALAPPDATA%\sle\gemini\<version>` 的 staging 副本、不是本體（2026-10-24 發現一直停在 0.8.10）。照 `hooks/README.md` staging 後，先把舊的 `~/.gemini/extensions/sle` 移走，再 `gemini extensions link <stage> --consent`。
- **Codex**：跑 `codex plugin add sle@sle`。
- **AGY**：先 `trash ~/.gemini/config/plugins/sle` 再 `python scripts/stage_gemini_extension.py C:/Users/a2519/.gemini/config/plugins/sle`（staging 腳本要求 destination 不存在）。

## hook schema 分流

Claude/Codex 使用 `hooks/claude-codex-hooks.json`，Gemini 先由 `scripts/stage_gemini_extension.py` staging，AGY 使用根 `hooks.json`；不要直接改 plugin cache 或把不同宿主 schema 混用。staging 的細部步驟見 `hooks/README.md`。

## 並行工作與整合發布（release.py land／verify／status）

版號的正式配置在整合階段，不在各 worktree：

1. 工作 worktree 只管內容。想延後版號就設 `SLE_RELEASE_DEFER=1`（pre-commit 對「未升版」只警告）；不設則維持原本的擋法。pre-commit 可被 `--no-verify` 繞過，只是早期防錯。
2. 整合：`python scripts/release.py land --source <分支或提交> [--review-pin <釘住檔>]`（動了可分發檔時必填；旁路須明寫 `--no-review-pin <理由>`）。條件：source 必須是 target（預設 `refs/heads/main`）的後代；動了可分發檔而版號沒高於 target 時，由 land 在 target 當下的舊值上 +1 並產生一個 release 提交；最後以 `git update-ref <ref> <new> <old>` 帶舊值寫入（別線先到就失敗、什麼都不寫，exit 3，先 rebase 再重跑）。target 若被某 worktree 檢出，會先把該 worktree 同步前進，有衝突變更就拒絕。
3. 發布後驗證（免費）：`python scripts/release.py verify`（L1 四宿主逐檔 hash／版本／缺檔／殘留；L2 技能發現與 hook 註冊；另有第五個出口 `source length`——技能長度契約，量**要發布的那個 commit**，與 L1／L2 同一個 rev，不是本機工作樹、也不是各宿主安裝副本）。`source length` 不是宿主：它不寫進狀態檔（`status` 看不到它），`--host` 與 `--retry-failed` 也不會跳過它，紅一樣讓 verify exit 1。**這條的邊界要看清楚**（2026-11-30 更正，之前這段寫的是舊行為）：三個入口都看它，判準只有一份（`release_verify.length_contract_problems`）。`verify` 紅＝exit 1；`land` 的整合閘門也擋——候選 commit 的技能超標就 exit 2 拒絕整合，不看你有没有記得先跑 verify（「這個 commit 讀不到該技能檔」仍只有 verify 報，land 故意不複製那份判準）；**支援紀錄產生者**也看它——來源長度紅時 `scripts/qualification_records.py` 不寫 ok 紀錄，並把該宿主那份**同一個 `plugin_version`** 的舊紀錄標 `revoked_at`（撤別的版等於用無關候補的失敗打掉仍合法的研究交接）。核驗結果連來源維都沒回報（缺 `source.length`）時判「缺證」：不簽發，也**一張紀錄都不動**——沒證據不等於有證據。發布前想先驗還沒 land 的候補：`verify --rev <完整 SHA>`，出口與正式 verify 同一個，輸出會標明核驗對象並提示「這不是 HEAD」。即便如此，支援紀錄本體仍只證明 L1／L2（它記的是安裝副本與載入），不要把「紀錄 ok」讀成「verify 全綠」，讀的是那段 `verify_command` 的 exit。壞的宿主修好後 `verify --host <h>` 或 `--retry-failed` 只重跑它。`status` 看五段狀態；`l3` 判斷這次變更要不要實呼，實呼花額度、須使用者授權，做完用 `record-live` 登記證據（證據 JSON 必須有 `scope`：`council-route`＝council 路由與政策載入實呼、`host-skill-load`＝宿主載入 plugin 後技能被發現、`host-workflow`＝宿主內實際跑工作流；舊證據沒有 scope 一律顯示「scope 未知」，不得當成宿主內實呼）（證據檔須為 JSON：`host`、`commit`＝當前 HEAD、`result:"pass"`，過期或失敗的拒收），否則一律顯示「未驗證」。
4. 推送守門：`land` 會在整合後的提交上留 `refs/notes/sle-land` 留痕（pin 摘要或旁路理由）；`python scripts/release.py install-hook` 另裝 pre-push，推 main 且動了可分發檔卻沒有留痕就擋（緊急旁路 `SLE_ALLOW_UNLANDED_PUSH=<理由>`，理由會印出）。pre-push 要使用者同意後才安裝（它改本機 git 設定）。留痕記 `base`（land 前的 target 位置），pre-push 沿 base 鏈往回接到遠端已有的祖先，鏈上每一段動了可分發檔都要有留痕（舊版只驗 tip，疊一個文件提交就能遮住前面的未審提交；改名搬檔也用 `--no-renames` 計入）。**限制要看清楚**：note 只存在本機、不隨 push 走、任何人可手動補（含手寫 base）；`--no-verify` 可繞過 hook；rebase 會讓舊 note 丟失（保守誤擋）。所以它防的是 Agent 的誤操作，不是蓄意繞過；蓄意繞過只能靠遠端強制（方案見 sle_speace 的 backlog 筆記，需使用者核准才設）。所以它防的是「忘了走 land」的誤操作，不是惡意繞過；真正的強制要在遠端（分支保護）做。
5. 審查對象：審查前 `python scripts/review_pin.py pin --out <檔> --scope <本線路徑…>`；提交前或 land 時 `verify`／`--review-pin` 比對，掃入未審路徑或審後內容變更都會擋，可分發檔的變更要求增量審查。
