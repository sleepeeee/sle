# SLE plugin source 專案規則

## Source / spec 分界

- `C:\sle` 是可分發 plugin 的 source SSOT：`skills/`、`scripts/`、`hooks/`、`prompts/`、`templates/` 與四宿主 manifest 都在此維護。
- `C:\sle_speace` 才是 SLE dogfood 的規格、變更與研究資料 SSOT；不要把 spec/change 或目標專案的 runtime 產物寫回本 repo。
- 本 repo 的 `.rsx/` 只作被忽略的 SLE 狀態/資料；不得把它當另一套命令入口或提交執行期檔案。

## 唯一工作流程與改動邊界

本專案唯一研發流程是 SLE：`/sle:explore` → `/sle:plan` → `/sle:ship`；`/sle:review` 是阻擋式審查，`/sle:drift-hunt` 僅提供連帶影響資訊，`/sle:muse` 不放行變更。不要在 source repo 直接啟動目標專案的治理流程，也不要提供底層替代命令。

修改任何會分發的 skill、script、template、prompt 或 hook 時，四份版本必須同步檢查：`.claude-plugin/plugin.json`、`.codex-plugin/plugin.json`、`gemini-extension.json`、根 `plugin.json`。hook schema 依宿主分流：Claude/Codex 使用 `hooks/claude-codex-hooks.json`，Gemini 先由 `scripts/stage_gemini_extension.py` staging，AGY 使用根 `hooks.json`；不要直接改 plugin cache 或把不同宿主 schema 混用。

## 可跑的 self-check

在 `C:\sle` 根目錄執行：

```powershell
python scripts/council.py --self-check
python scripts/sle_init.py --self-check
python scripts/lit_openalex.py --selfcheck
python scripts/prepend_log.py --self-check
python scripts/stage_gemini_extension.py --self-check
python hooks/test_openspec_scaffold_guard.py
python hooks/test_post_tool_use_index.py
```

只有改動 pointer/routing 才追加 `python scripts/pointer_check.py`；它需要外部 `agent-reach`。self-check 只涵蓋被測分支，不代表每個宿主載入或外部服務 runtime 都已通過。

## 資料、秘密與工作樹

- 不提交 plugin cache、`.env`、token、hook log、`.rsx/run/` 或其他生成物；Gemini 的 source 不可直接 link，必須依 `hooks/README.md` 的 staging 邊界驗證。
- 開始前查看 `git status --short`，保留他人 dirty-tree 變更；完成前重讀修改檔並執行 `git diff --check`。
