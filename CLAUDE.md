# CLAUDE.md

## 專案定位

sle（Simple Lazy Engineering）是 rsx 的極簡 Claude Code plugin，以 OpenSpec（`opsx:*`）為底層。核心只有三件事：

- `explore → plan → ship`：想清楚、定計劃、實作收尾。
- `review` 與 `drift-hunt`：非瑣碎變更的對抗審查與連帶影響掃描。
- `sle_guard.py` + PreToolUse hook：ship commit 前的 review／drift-hunt 事件閘門。

完整設計動機、交換契約、流程細節與各 skill 職責請讀 `/sle:about` 及對應 `skills/*/SKILL.md`。不要把本檔當 SOP。

## 目錄與工作邊界

- `skills/`：可分發的 plugin skills。
- `scripts/`：初始化、migration、council dispatch、guard、index 輔助程式。
- `hooks/`：Claude Code hook 與 self-check。
- `prompts/`、`templates/`：可分發的 prompt／產出模板。
- `.claude-plugin/`：`plugin.json` 與 `marketplace.json`。

`C:\sle` 只放 plugin 源碼。SLE 自己的 dogfood artifacts（`.rsx/`、`openspec/changes/`、實驗紀錄）放在 `C:\sle_speace`；不要在本 repo 執行 `/sle:init` 或 `openspec new` 產生治理檔。改動 plugin 源碼時才寫回 `C:\sle`。

## 修改 plugin 的必要同步

改動會分發的 skill、script、template、prompt 或 hook 時，檢查：

1. `plugin.json` version + description。
2. `marketplace.json` description。
3. `hooks/hooks.json`（hook 註冊 SSOT，不是 `plugin.json`）。
4. `README.md` 結構與 `/sle:about` 職責說明。
5. 本檔只在常駐規則真的改變時更新；詳細規格放對應 skill。

每次 ship 版本只增加 patch `+0.0.1`。directory-source plugin 會複製到 cache；改完必須 bump `plugin.json` version，之後 `/plugin update sle@sle`、`/reload-plugins`。

分發檔（skills、prompts、templates）不要留下只對 sle 開發史有意義的 `F-NNN`、`ADR-NN`、`SLE-NN`、change 名或內部節代號；把規則寫成可獨立理解的文字。

## 必須遵守的安全邊界

- review／drift-hunt 是獨立守門；缺審查席位時要 fail-safe `PAUSE`，不可假裝自審或假造雙視角。完整 routing／輸出契約在對應 skill。
- `review`／`drift-hunt` 完成後才可 append 對應 guard event；ship commit（commit message 含 `sle ship:`）由 `hooks/pre_tool_use.py` 檢查事件。不要修改 hook 來繞過流程。
- 所有 SLE runtime state 寫到目標專案 `.rsx/run/`，不要寫 `.sle/`；`.rsx/run/` 是 ignored 工作狀態。
- 產出專案知識資產放目標專案 `.rsx/` 對應子目錄；EXP 過程卡例外放目標專案根 `experiments/`，依 `skills/exp/SKILL.md` 白名單。
- `status.md` 是交接唯一入口；handoff 不改 MISSION，內容要自足，不用只在前文才有意義的代稱。歷史查 `log.md`，待辦查 `BACKLOG.md`。
- 互動式多分支拍板使用 `AskUserQuestion`；選項寫明後果，推薦選項排第一並標「（推薦）」。常規技術細節依預設最大自主權推進，不要把每個選擇都變成阻斷式提問。

## 工具與審查

council dispatch 的實作細節、exit code、env vars、log／trace 路徑以 `scripts/council.py`、README 與 `skills/{review,drift-hunt,muse}/SKILL.md` 為準。雙 repo 呼叫時，`--cwd` 指向有 `.rsx/` 的治理 repo；要審查源碼 repo，prompt 列絕對路徑，必要時用 `SLE_GEMINI_EXTRA_DIRS`。

常用檢查：

```bash
python scripts/council.py --self-check
python scripts/sle_init.py --self-check
python hooks/test_pre_tool_use.py
python hooks/test_post_tool_use_index.py
python scripts/lit_openalex.py --selfcheck
```

非瑣碎變更完成後，依序使用 `/sle:review`、`/sle:drift-hunt`，再由 `/sle:ship` 收尾。self-check 綠只代表被測路徑綠；新增 CLI／hook／plugin 入口仍要親跑一次真實 invocation。
