# CLAUDE.md

## 專案定位

sle（Simple Lazy Engineering）是 rsx 的極簡 Claude Code plugin，以 OpenSpec（`opsx:*`）為底層。核心只有三件事：

- `explore → plan → ship`：想清楚、定計劃、實作收尾。
- `review` 與 `drift-hunt`：非瑣碎變更的對抗審查與連帶影響掃描。

完整設計動機、交換契約、流程細節與各 skill 職責請讀 `/sle:about` 及對應 `skills/*/SKILL.md`。不要把本檔當 SOP。

## 目錄與工作邊界

- `skills/`：可分發的 plugin skills。SKILL.md 是主代理進來就讀的流程本體，寫給它看；細節放 `skills/<name>/references/*.md` 按需載入，引用只做一層深（從 SKILL.md 直接連到 reference，reference 不再往下轉），否則模型只會 head 前幾行。
- `scripts/`：初始化、migration、council dispatch、index 輔助程式。
- `hooks/`：Claude Code hook 與 self-check。
- `prompts/`、`templates/`：可分發的 prompt／產出模板。
- `.claude-plugin/`：`plugin.json` 與 `marketplace.json`。

`C:\sle` 只放 plugin 源碼。SLE 自己的 dogfood artifacts（`.rsx/`、`openspec/changes/`、實驗紀錄）放在 `C:\sle_speace`；不要在本 repo 執行 `/sle:init` 或 `openspec new` 產生治理檔。改動 plugin 源碼時才寫回 `C:\sle`。

## 修改 plugin 的必要同步

改動會分發的 skill、script、template、prompt 或 hook 時，檢查：

1. 四份宿主 manifest 的 version 必須同時 bump 到同一個版本，漏一份該宿主就載到舊版：`.claude-plugin/plugin.json`（Claude Code）、`.codex-plugin/plugin.json`（Codex）、`gemini-extension.json`（Gemini CLI）、根目錄 `plugin.json`（Antigravity）。description 各宿主自行維護，不必逐字相同。
2. `marketplace.json` description。
3. hook 註冊依宿主分流，沒有單一 SSOT：Claude 與 Codex 走 `hooks/claude-codex-hooks.json`（由各自 manifest 的 `hooks` 欄位指向）、Gemini 走 `hooks/gemini-hooks.json`、Antigravity 走根目錄 `hooks.json`。`hooks/hooks.json` 已是空殼，不要往裡面加註冊。
4. `README.md` 結構與 `/sle:about` 職責說明。
5. 本檔只在常駐規則真的改變時更新；詳細規格放對應 skill。

每次 ship 版本只增加 patch `+0.0.1`。directory-source plugin 會複製到 cache；改完必須把四份 manifest 的 version 一起 bump，之後 `/plugin update sle@sle`、`/reload-plugins`。

分發檔（skills、prompts、templates）不要留下只對 sle 開發史有意義的 `F-NNN`、`ADR-NN`、`SLE-NN`、change 名或內部節代號；把規則寫成可獨立理解的文字。

## 必須遵守的安全邊界

- review 是唯一阻擋點；drift-hunt 只讀提供連帶影響資訊，不單獨阻擋 plan 或 ship。
- 外部審查臂失敗時維持席位數量：一臂掛派一個 subagent 補位、兩臂都掛派兩個、subagent 機制本身壞掉就先修執行環境再補回席位再繼續原任務。下一次 invocation 重新嘗試原臂。若拿到 `SLE_HEALTH_PROBE_CMD` 診斷證據，先依風險分級（auto/confirm/manual）分流再決定要不要補位。完整階梯與分流準則是 `skills/about/references/council.md`，改動要同步 review／drift-hunt／muse／plan 的引用句。
- 所有 SLE runtime state 寫到目標專案 `.rsx/run/`，不要寫 `.sle/`；`.rsx/run/` 是 ignored 工作狀態。
- 產出專案知識資產放目標專案 `.rsx/` 對應子目錄；EXP 過程卡例外放目標專案根 `experiments/`，依 `skills/exp/SKILL.md` 白名單。
- `status.md` 是交接唯一入口；handoff 不改 MISSION，內容要自足，不用只在前文才有意義的代稱。歷史查 `log.md`，待辦查 `BACKLOG.md`。
- 互動式多分支拍板使用 `AskUserQuestion`；選項寫明後果，推薦選項排第一並標「（推薦）」。常規技術細節依預設最大自主權推進，不要把每個選擇都變成阻斷式提問。

## 工具與審查

council dispatch 的實作細節、env vars、log／trace 路徑以 `scripts/council.py`、README 與 `skills/{review,drift-hunt,muse}/SKILL.md` 為準；exit code 完整分類的唯一權威版在 `skills/about/references/council.md`。雙 repo 呼叫時，`--cwd` 指向有 `.rsx/` 的治理 repo；要審查源碼 repo，prompt 列絕對路徑，必要時用 `SLE_GEMINI_EXTRA_DIRS`。

常用檢查：

```bash
python scripts/council.py --self-check
python scripts/sle_init.py --self-check
python hooks/test_post_tool_use_index.py
python scripts/lit_openalex.py --selfcheck
```

`/sle:explore` 沒有快速通道：六動作全跑，本地知識盤點、外部搜尋與 `/sle:muse` 異質視角一律實際執行，只有工具故障才降級且要在出口明說。不要為它加回任何「已達成共識就跳過」的條款。

`/sle:plan` 必須先以 `opsx:propose` 建立／接續相符的 OpenSpec change，再固定跑 `/sle:drift-hunt`、`/sle:review`；最多五輪是收斂預算，不是無條件放行：只把可驗收的 Minor `CONDITIONAL` 殘項寫入 tasks 後交 `/sle:ship`，其餘高風險、方向衝突或資訊不足一律 `PAUSE`。self-check 綠只代表被測路徑綠；新增 CLI／hook／plugin 入口仍要親跑一次真實 invocation。
