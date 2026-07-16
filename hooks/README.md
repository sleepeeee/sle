# sle hooks 註冊

**Hook 註冊 SSOT = `hooks/hooks.json`**（與本檔同層的 `hooks.json`，非本 README 自身），不是 `.claude-plugin/plugin.json`——
Claude Code 實際載入的是 `hooks.json`；既有 `PreToolUse` commit guard 即由它註冊且
runtime 驗證有效。`plugin.json` 只承載 `name`/`version`/`description` 等 manifest 欄位，
不含 `hooks` 段。

`hooks/hooks.json` 是 ARS scope-guard 保護的 enforcement infrastructure 路徑，agent
用 Write/Edit/MultiEdit 直接改動可能被擋——若被擋，走已授權的替代路徑（主代理 Bash
heredoc 寫入，或 user 手改）。

## 現有 hook

| Hook | matcher | 做什麼 |
|---|---|---|
| `pre_tool_use.py` | `Bash`（PreToolUse） | ship 階段 commit 事件閘門——攔 `sle ship: <change>` commit，缺 `review_done`/`drift_hunt_done` 事件則 deny |
| `post_tool_use_index.py` | `Edit\|Write\|MultiEdit`（PostToolUse） | 知識卡寫入即自動向量索引（best-effort 即時增量）——三重 guard（工具名 / 知識卡路徑 / sle 專案）皆滿足才 spawn `_run_index.py` 背景執行；引擎（mcall）未裝 → WARNING + exit 0、不阻擋寫入 |

`post_tool_use_index.py` 的背景索引邏輯（鎖協定、collection 範圍、standalone 模式供
`/sle:ship` 第 7 步前景呼叫）全在 `_run_index.py`；細節見該檔 docstring。

## 改動後生效

改了 `hooks.json` 或任一 hook 腳本後：

```bash
/plugin update sle@sle && /reload-plugins
```

（或重啟 session）。同時記得 bump `.claude-plugin/plugin.json` 的 `version`（directory-source
plugin 靠 version 變化才更新 cache）。

## 驗證 hook 真的有載入

```bash
# PreToolUse commit guard：進任一 sle 專案工作區（有 .rsx/sle.lock 的專案根）、開個 dummy change、嘗試 ship commit、看是否被擋
cd <你的-sle-專案根>
mkdir -p openspec/changes/dummy-test
echo > openspec/changes/dummy-test/proposal.md
git commit -m "sle ship: dummy-test" 2>&1
# 預期：被擋、訊息含 "sle ship gate: change=dummy-test ship 階段缺事件 ['review_done', 'drift_hunt_done']"

# PostToolUse auto-index：用 Claude/Codex 的 Write 或 Edit 工具（不是 shell echo/redirect——
# hook matcher 只認 Write/Edit/MultiEdit 這三個工具事件，echo 不會觸發）在 sle 專案寫一張知識卡，
# 例如請 AI「在 .rsx/knowledge/REF-test.md 寫一行測試文字」，稍等幾秒（背景執行）後檢查：
cat .rsx/run/index.log

# 手動 stdin payload 模擬（不需真的觸發 Write 事件、直接測 hook 本體是否運作）：
# file_path SHALL 給絕對路徑（guard 從 file_path 自身目錄找專案根、與 payload 的 cwd 無關，
# 也與呼叫時的實際 process cwd 無關——這是 review 修過的跨專案 bug 修正，見 CLAUDE.md）
echo '{"tool_name":"Write","tool_input":{"file_path":"<你的-sle-專案根>/.rsx/knowledge/REF-test.md"}}' \
  | python "${CLAUDE_PLUGIN_ROOT}/hooks/post_tool_use_index.py"
```
