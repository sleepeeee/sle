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
