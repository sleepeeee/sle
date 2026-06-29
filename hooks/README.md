# sle hooks 註冊

ARS scope-guard hook 保護 `.claude-plugin/plugin.json`（也擋 `hooks/hooks.json`）、agent 不能寫、**user 手改最直接**。Hook 註冊 SSOT 統一用 `plugin.json` 一個來源、不用 `hooks/hooks.json`。

**user 手改 `C:/sle/.claude-plugin/plugin.json`** 加入下列 `hooks` 段（version 同時 bump 到 `0.5.0`）：

```json
{
  "name": "sle",
  "version": "0.5.0",
  "description": "sle：Simple Lazy Engineering — 雙臂審 + 漂移獵人 + ship 階段事件閘門（unattended 守門第 1 步）。哲學 = ponytail 極簡、80% 想清楚 20% 做。",
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "command": "python ${CLAUDE_PLUGIN_ROOT}/hooks/pre_tool_use.py"
          }
        ]
      }
    ]
  }
}
```

也同步改 `marketplace.json` description。

完成後跑 `/plugin update sle@sle && /reload-plugins`（或重啟 session）。

驗證 hook 真的有載入：

```bash
# 進 sle_speace 工作區、開個 dummy change、嘗試 sle ship: commit、看是否被擋
cd C:/sle_speace
mkdir -p openspec/changes/dummy-test
echo > openspec/changes/dummy-test/proposal.md
git commit -m "sle ship: dummy-test" 2>&1
# 預期：被擋、訊息含 "sle ship gate: change=dummy-test ship 階段缺事件 ['review_done', 'drift_hunt_done']"
```
