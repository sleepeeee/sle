# SLE plugin source 專案規則

## Source / spec 分界

- `C:\sle` 是可分發 plugin 的 source SSOT：`skills/`、`scripts/`、`hooks/`、`prompts/`、`templates/` 與四宿主 manifest 都在此維護。
- `C:\sle_speace` 才是 SLE dogfood 的規格、變更與研究資料 SSOT；不要把 spec/change 或目標專案的 runtime 產物寫回本 repo。
- 本 repo **不應該存在 `.rsx/`**。它一旦出現，代表某次呼叫把治理/執行期狀態寫錯地方了（見下方 `--cwd` 鐵則），應直接 `trash C:/sle/.rsx` 清掉，而不是留著或提交。`.gitignore` 只保證它不進 git，不代表它可以存在。
- 同理，`.claude/`、`.agents/`、`.codex/`、`.playwright-mcp/`、`__pycache__/` 是本機 agent 與執行環境的殘留，不屬於本體（**清之前照下方收尾鐵則先查 `git worktree list`**，有活動 worktree 就整個留著）；本體只維護 `.claude-plugin/`、`.codex-plugin/`、`gemini-extension.json`、根 `plugin.json` 四份 manifest。

## dogfood 呼叫 council.py 的 `--cwd` 鐵則

在本 repo 改東西、要跑 `/sle:review`、`/sle:drift-hunt`、`/sle:muse`（底層都是 `scripts/council.py`）時：

- `--cwd` **一律指 `C:/sle_speace`**，絕不指 `C:/sle`。council.py 的 `log`/`live`/`traces`/`tmp` 落點綁定 `--cwd`，指到本體就會生出 `C:/sle/.rsx/run/`。
- 這不只是弄髒目錄：審查臂拿到的 `git diff HEAD` 也在 `--cwd` 底下跑，指錯 repo 等於整輪審查看的是錯的變更、結論不可信。
- 要讓審查臂讀到本體的源碼檔案，靠 prompt 內列**絕對路徑**（file-path mode 本來就這樣用），不要為此改 `--cwd`。
- gemini/agy 臂要跨 root，**兩種 caller 分開講**：**唯讀席位**（`review`／`drift-hunt`／`muse`）只吃派發單裡逐條宣告的 `SCAN_ROOTS：`（全形冒號；`muse` 慣例上不宣告根目錄，此時席位只讀得到 `--cwd`，要它讀本體就得照樣寫進 `SCAN_ROOTS`），要跨根就把該根寫進 `SCAN_ROOTS` 走同一道守門——`SLE_GEMINI_EXTRA_DIRS` 在唯讀分支**根本不進 argv**，照它做會得到「以為跨到了、其實席位讀不到」的假綠。**只有可寫入的 agy caller**（走 `--dangerously-skip-permissions` 那條，不是審查路徑）才吃 `SLE_GEMINI_EXTRA_DIRS=C:/sle`。
- 這條已在 2026-07-02、2026-08-06、2026-08-09 各漏一次，是本 repo 最常踩的坑；已決定不在 council.py 加程式守門，只能靠呼叫前自己確認。

## 唯一工作流程與改動邊界

本專案唯一研發流程是 SLE：`/sle:explore` → `/sle:plan` → `/sle:ship`；`/sle:review` 是阻擋式審查，`/sle:drift-hunt` 僅提供連帶影響資訊，`/sle:muse` 不放行變更。`/sle:autopilot` 是使用者離場時的託管入口（僅使用者顯式呼叫、僅 Claude Code、只改工作樹檔案不 commit／archive，花錢計算只在出發前簽好的條件式起跑單內），不改變上述流程本身。不要在 source repo 直接啟動目標專案的治理流程，也不要提供底層替代命令。

修改任何會分發的 skill、script、template、prompt 或 hook 時，**版本號必須往上 bump**，五份檔案一起改：`.claude-plugin/plugin.json`、`.codex-plugin/plugin.json`、`gemini-extension.json`、根 `plugin.json`（四份帶 `version` 欄位）與 `.claude-plugin/marketplace.json`（無 `version` 欄位，但 description 掛著版本字串，不同步會誤導 `codex plugin list`）。「四份彼此一致」不等於做完——**沒 bump 等於沒發布**：Codex 與 AGY 拿版本號當 cache key（`~/.codex/plugins/cache/sle/sle/<version>/`），版本號沒動就判定「已是最新」直接跳過，內容改了也永遠拉不到。2026-08-28 的 F117（`89d9e89`，把雙臂監看與分診內嵌進四個 caller skill）只改 skill 內容沒 bump，Codex 與 AGY 一路停在 8/23 的 `26f8b9b`，隔天才發現。

發布後的驗收不是看版本號、是比檔案 hash——`md5sum C:/sle/skills/<改過的>/SKILL.md` 對上該宿主 cache 裡的同一支。四宿主部署方式不同：Claude 走 directory marketplace（`C:\sle`），跑 `claude plugin marketplace update sle` 再 `claude plugin update sle@sle` 建新版本快取（已開的 session 要重啟才換）；Gemini CLI 連的是 `%LOCALAPPDATA%\sle\gemini\<version>` 的 staging 副本、不是本體（2026-10-24 發現一直停在 0.8.10）：照 `hooks/README.md` staging 後，先把舊的 `~/.gemini/extensions/sle` 移走，再 `gemini extensions link <stage> --consent`；Codex 跑 `codex plugin add sle@sle`；AGY 先 `trash ~/.gemini/config/plugins/sle` 再 `python scripts/stage_gemini_extension.py C:/Users/a2519/.gemini/config/plugins/sle`（staging 腳本要求 destination 不存在）。

hook schema 依宿主分流：Claude/Codex 使用 `hooks/claude-codex-hooks.json`，Gemini 先由 `scripts/stage_gemini_extension.py` staging，AGY 使用根 `hooks.json`；不要直接改 plugin cache 或把不同宿主 schema 混用。

## 可跑的 self-check

在 `C:\sle` 根目錄執行：

```powershell
python scripts/council.py --self-check
python scripts/sle_init.py --self-check
python scripts/lit_openalex.py --selfcheck
python scripts/prepend_log.py --self-check
python scripts/check_goal_ledger.py --self-check
python scripts/stage_gemini_extension.py --self-check
python hooks/test_openspec_scaffold_guard.py
python hooks/test_post_tool_use_index.py
```

只有改動 pointer/routing 才追加 `python scripts/pointer_check.py`；它需要外部 `agent-reach`。self-check 只涵蓋被測分支，不代表每個宿主載入或外部服務 runtime 都已通過。

只有動到 claude 臂的 spawn／憑證／plugin 載入才追加（**會花錢，實測單次約 US$0.22**，離線 self-check 不含它）：`python scripts/council.py --live-arm --cwd C:/sle_speace`。`--cwd` 照上方鐵則指 `C:/sle_speace`，指到本體一樣會生出 `C:/sle/.rsx/run/`。

## 資料、秘密與工作樹

- 不提交 plugin cache、`.env`、token、hook log、`.rsx/run/` 或其他生成物；Gemini 的 source 不可直接 link，必須依 `hooks/README.md` 的 staging 邊界驗證。
- 開始前查看 `git status --short`，保留他人 dirty-tree 變更；完成前重讀修改檔並執行 `git diff --check`。
- 收尾另外掃一次頂層 `ls -a`：`.rsx/`、`.claude/`、`.agents/`、`.codex/`、`__pycache__/` 都已被 ignore，**`git status` 乾淨不代表工作樹乾淨**——這幾個目錄只有肉眼掃頂層才看得到，發現就 `trash` 掉。**`trash` 前一律先跑 `git worktree list`**：`C:/sle/.claude/worktrees/` 底下掛著活動 worktree（`git branch -vv` 帶 `+` 前綴的分支就是）時，整個 `.claude/` 要留著，刪了會連那個 session 的工作一起毀掉（2026-10-25 實測）。
