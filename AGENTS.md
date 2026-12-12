# SLE plugin source 專案規則

## Source / spec 分界

- `C:\sle` 是可分發 plugin 的 source SSOT：`skills/`、`scripts/`、`hooks/`、`prompts/`、`templates/` 與三宿主 manifest 都在此維護。
- `C:\sle_speace` 才是 SLE dogfood 的規格、變更與研究資料 SSOT；不要把 spec/change 或目標專案的 runtime 產物寫回本 repo。
- 本 repo **不應該存在 `.rsx/`**。它一旦出現，代表某次呼叫把治理/執行期狀態寫錯地方了（見下方 `--cwd` 鐵則），應直接 `trash C:/sle/.rsx` 清掉，而不是留著或提交。`.gitignore` 只保證它不進 git，不代表它可以存在。
- 同理，`.claude/`、`.agents/`（只允許追蹤 Codex marketplace 正本 `.agents/plugins/marketplace.json`）、`.codex/`、`.playwright-mcp/`、`__pycache__/` 是本機 agent 與執行環境的殘留，不屬於本體（**清之前照下方收尾鐵則先查 `git worktree list`**，有活動 worktree 就整個留著）；本體維護三份宿主 manifest 與 Claude/Codex marketplace catalog。

## dogfood 呼叫 council.py 的 `--cwd` 鐵則

在本 repo 改東西、要跑 `/sle:review`、`/sle:drift-hunt`、`/sle:muse`（底層都是 `scripts/council.py`）時：

- `--cwd` **一律指 `C:/sle_speace`**，絕不指 `C:/sle`。council.py 的 `log`/`live`/`traces`/`tmp` 落點綁定 `--cwd`，指到本體就會生出 `C:/sle/.rsx/run/`。
- 這不只是弄髒目錄：審查臂拿到的 `git diff HEAD` 也在 `--cwd` 底下跑，指錯 repo 等於整輪審查看的是錯的變更、結論不可信。
- 要讓審查臂讀到本體的源碼檔案，靠 prompt 內列**絕對路徑**（file-path mode 本來就這樣用），不要為此改 `--cwd`。
- 讀取範圍：`--scan-root <絕對目錄>`（可重複；`review`／`drift-hunt` 必給，`muse` 可省，省略時席位只讀得到 `--cwd`）。prompt 裡的 `SCAN_ROOTS` 文字不再解析。**只有可寫入的 agy caller**（走 `--dangerously-skip-permissions` 那條，不是審查路徑）才吃 `SLE_GEMINI_EXTRA_DIRS`；唯讀分支根本不進 argv。範圍不是隔離：隔離看 log 的 `isolation`，兩者分開。
- 這條已在 2026-07-02、2026-08-06、2026-08-09 各漏一次，是本 repo 最常踩的坑；已決定不在 council.py 加程式守門，只能靠呼叫前自己確認。

## 唯一工作流程與改動邊界

本專案唯一研發流程是 SLE：`/sle:explore` → `/sle:plan` → `/sle:ship`；`/sle:review` 是阻擋式審查，`/sle:drift-hunt` 僅提供連帶影響資訊，`/sle:muse` 不放行變更。自主執行是各階段原生能力（autonomy 模式＋Recovery），沒有另外的託管技能；Git 動作依 `sle_policy.py git-check`，歸檔只在驗收與放行閘門過後。審查輪數全專案統一：設計／計畫最多 3 輪、實作／成果最多 2 輪（政策 `max_rounds`）。不要在 source repo 直接啟動目標專案的治理流程，也不要提供底層替代命令。

修改任何會分發的 skill、script、template、prompt、hook 或 `docs/dependencies.json` 時，**版本號必須往上 bump**：跑 `python scripts/release.py bump`（讀 HEAD 版號 +1，一次寫齊三份 `version` 與五處 description；要指定更高的版號用 `bump --to X.Y.Z`，例如 0.8.x → 0.9.0；**使用者 2026-12-03 規定：之後每次只加最小刻度（0.9.3 → 0.9.31 → 0.9.32），不要用預設的 +1（會跳到 0.9.4），一律 `bump --to`**；`install-hook` 裝的 pre-commit 會擋「改了可分發檔卻沒升版」）。**沒 bump 等於沒發布**：Codex 與 AGY 拿版本號當快取鍵，版本號沒動就判定「已是最新」。不要手改 manifest；變更內容寫在 git log，不寫進 description。

審查席位怎麼選、怎麼計席的現行契約：`skills/about/references/policy.md`（資源調度與降級）、`skills/research-run/references/research-seats.md`（共用派席與原件核對）及 `skills/research-run/references/direct-seat-v2.md`（Guarded v2 計席與帳本）；設計與驗收證據在 `C:/sle_speace/openspec/changes/archive/2026-12-01-adaptive-council-research-continuity/`（先讀 `evidence/final-matrix-0.9.0.md`：情境矩陣、效能數據、殘餘風險）。

要真的發布到三宿主時讀 `RELEASE.md`（比 hash、各宿主快取與 staging、hook schema 分流都在那邊；本檔只留必須常駐的邊界）。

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
python hooks/test_openspec_scaffold_guard.py
python hooks/test_post_tool_use_index.py
python hooks/test_pre_tool_use_notes_guard.py
python hooks/test_qualification_guard.py
python scripts/kb_index.py --self-check
python hooks/test_kb_hooks.py
python hooks/test_council_dispatch_guard.py
```

雙模式與派發變更可在已安裝 pytest 的環境逐組跑下列低負載離線回歸。Goal 格式檢查未帶 `--mode` 時會依序驗 Guarded 和 Trust，涵蓋跨模式錯用及 CRLF UTF-16 字數上限。

```powershell
python -B -m pytest -q -p no:cacheprovider tests/test_governance_mode.py tests/test_consent_gates.py
python -B -m pytest -q -p no:cacheprovider tests/test_cli_send_permission.py tests/test_headroom_preflight.py tests/test_web_not_sent_proof.py
python -B -m pytest -q -p no:cacheprovider tests/test_direct_send_once.py tests/test_direct_return.py
python -B -m pytest -q -p no:cacheprovider tests/test_trust_transport.py tests/test_trust_web.py
python -B companions/tests/check-goal-format.py skills/research-goal/SKILL.md
```

Notes 預算入口：`python scripts/sle_upgrade.py --check-notes <root>` 唯讀檢查；只有輸出 `AUTO` 項目或紅牌需修復時，才執行明確變更入口 `--fix-notes <root>`，然後重跑唯讀檢查。一般 `prepend_log.py <log.md>` 寫入後會自動執行日誌三層輪替。

只有改動 pointer/routing 才追加 `python scripts/pointer_check.py`；它需要外部 `agent-reach`。self-check 只涵蓋被測分支，不代表每個宿主載入或外部服務 runtime 都已通過。

只有動到 claude 臂的 spawn／憑證／plugin 載入才追加（**會花錢，2026-10-25 實測 `total_cost_usd=0.4315`、促銷額度實扣約 US$0.44**，離線 self-check 不含它）：`python scripts/council.py --live-arm --cwd C:/sle_speace`。`--cwd` 照上方鐵則指 `C:/sle_speace`，指到本體一樣會生出 `C:/sle/.rsx/run/`。

## 資料、秘密與工作樹

- 不提交 plugin cache、`.env`、token、hook log、`.rsx/run/` 或其他生成物；AGY 的 source 不可直接 link，必須依 `hooks/README.md` 的 staging 邊界驗證。
- 開始前查看 `git status --short`，保留他人 dirty-tree 變更；完成前重讀修改檔並執行 `git diff --check`。
- 收尾另外掃一次頂層 `ls -a`：`.rsx/`、`.claude/`、`.codex/`、`__pycache__/` 都已被 ignore，**`git status` 乾淨不代表工作樹乾淨**——這幾個目錄只有肉眼掃頂層才看得到，發現就 `trash` 掉。`.agents/` 是例外：保留來源檔 `.agents/plugins/marketplace.json`，其他殘留仍照清理規則處理。**`trash` 前一律先跑 `git worktree list`**：`C:/sle/.claude/worktrees/` 底下掛著活動 worktree（`git branch -vv` 帶 `+` 前綴的分支就是）時，整個 `.claude/` 要留著，刪了會連那個 session 的工作一起毀掉（2026-10-25 實測）。
