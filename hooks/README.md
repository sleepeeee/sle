# sle hooks 註冊

Hook 腳本共用，但事件 manifest 依宿主分開：Claude 與 Codex 由各自 plugin manifest 指向
`hooks/claude-codex-hooks.json`；Gemini source 是 `hooks/gemini-hooks.json`，以
`scripts/stage_gemini_extension.py` 產生其固定要求的 `hooks/hooks.json`；AGY 讀 plugin 根目錄的 `hooks.json`。

source 的 `hooks/hooks.json` 刻意保持 `{"hooks":{}}`，避免 Claude/Codex/Gemini 的事件 schema 互撞。Gemini 不可直接 `gemini extensions link C:/sle`；validator 會通過，但 runtime 不會載入 guard。必須先 staging：

```powershell
$version = (Get-Content -Raw C:\sle\gemini-extension.json | ConvertFrom-Json).version
$stage = Join-Path $env:LOCALAPPDATA "sle\gemini\$version"
python C:\sle\scripts\stage_gemini_extension.py $stage
gemini extensions link $stage
```

## 現有 hook

| Hook | matcher | 做什麼 |
|---|---|---|
| `post_tool_use_index.py` | `Edit\|Write\|MultiEdit`（PostToolUse） | 知識卡寫入即自動向量索引（best-effort 即時增量）——三重 guard（工具名 / 知識卡路徑 / sle 專案）皆滿足才 spawn `_run_index.py` 背景執行；引擎（mcall）未裝 → WARNING + exit 0、不阻擋寫入 |

`post_tool_use_index.py` 的背景索引邏輯（鎖協定、collection 範圍、standalone 模式供
`/sle:ship` 第 7 步前景呼叫）全在 `_run_index.py`；細節見該檔 docstring。

## 改動後生效

改了 `hooks.json` 或任一 hook 腳本後：

```bash
/plugin update sle@sle && /reload-plugins
```

（或重啟 session）。發布一個版本要動**五份檔、六處**：四份有 `version` 欄的宿主 manifest
（`.claude-plugin/plugin.json`、`.codex-plugin/plugin.json`、`gemini-extension.json`、根目錄 `plugin.json`）
一起 bump 到同一版號，加上 `.claude-plugin/marketplace.json` 的**兩個 description 欄**
（頂層 `description` 與 `plugins[0].description`；那檔沒有 `version` 欄，不是第五份版號來源）。
directory-source plugin 靠 version 變化才更新 cache，漏一份該宿主就繼續跑舊版；marketplace 那兩欄沒同步，
`codex plugin list` 就會講出錯的版號。正本見根目錄 `AGENTS.md`。

## 驗證 hook 真的有載入

```bash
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
## OpenSpec scaffold guard

`openspec_scaffold_guard.py` 以相同 path policy 配接四個宿主：Claude/Codex/AGY 的 `PreToolUse`，以及 Gemini CLI 的 `BeforeTool`。高階寫入工具若目標是沒有 `.openspec.yaml` 的 active change（包含手寫 metadata 本身）會被拒絕；先跑 `openspec new change "<name>"`。已有 metadata 的 artifact、`openspec/specs/**`、`openspec/changes/archive/**` 放行。

限制：這個 hook 不攔 Shell 重導向或 Python/sed/awk 直接寫檔；它是防止 agent 誠實但偷懶手刻 change 的窄 guard，不是完整安全邊界。Gemini/Claude/Codex 的輸出 JSON 由腳本依事件自動切換。

手動 self-check：

```powershell
py -3.11 C:/sle/hooks/test_openspec_scaffold_guard.py
```
