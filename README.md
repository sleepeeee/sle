# SLE — Simple Lazy Engineering

讓 AI Agent 先想清楚再動手，做完有人（另一個 AI）獨立檢查，經驗越用越累積。

**支援**：Windows 上的 Claude Code、Codex、Antigravity（AGY）。授權：MIT。

## 它解決什麼

| 一般 AI Agent | 用 SLE |
|---|---|
| 一句話就開工，做錯才發現 | 先 `explore` 想清楚，只問會改變決策的題 |
| 自己做、自己說沒問題 | `review`：獨立席位挑錯，沒過不放行 |
| 換個對話就失憶 | 決策、發現、交接寫進專案，下次自動接續 |
| 改一處漏另一處，同一件事東一點西一點 | `drift-hunt` 每次都列出連帶影響，把散落的收成一份正本 |

## 主線（四步）

`/sle:init`（新專案一次）→ `/sle:explore` 想清楚 → `/sle:plan` 定計畫 → `/sle:ship` 做完、驗收、歸檔。
`/sle:review` 擋關；`/sle:drift-hunt` 查連帶影響、把散落的收成一份，不擋關；`/sle:muse` 發想不放行。

## 安裝：交給你的 Agent

把下面整段貼給你的 Claude Code／Codex／AGY：

```text
請讀 https://github.com/sleepeeee/sle 的 docs/INSTALL.md，照裡面的步驟幫我安裝 SLE。
每一步先告訴我做什麼；要裝東西、要授權、要花錢的事先問我，不要替我決定。
```

Agent 會探測你的電腦、補缺的核心工具、問你設定偏好，最後驗證能用。

手動安裝（Claude Code）：

```text
/plugin marketplace add sleepeeee/sle
/plugin install sle@sle
```

Codex：`codex plugin marketplace add sleepeeee/sle`，再 `codex plugin add sle@sle`。

## 只有一種 AI 訂閱也能用

審查至少要一個**獨立**席位。只有 Claude？主 Agent 工作，另開一個 Claude 子代理審查——報告會標「同源、非異質」，不會假裝是別家模型。有 Codex、AGY 或學校模型（cc-sh），`seats.py` 會照額度自動選席，規則見 [派席手冊](skills/about/references/seats.md)。設定見 [docs/INSTALL.md](docs/INSTALL.md) 第 4 步。

## 必要與選配

核心必要：git、Python ≥ 3.11、一個宿主、OpenSpec。完整首次安裝另需：Ego Browser、Google Docs 歷史與生產力外掛（`companions/` 有各平台安裝包）；缺了不擋核心，但 `sle_doctor.py` 會標「完整設定未完成」。Agent-Reach、RAG 等為選配。完整分級：[docs/dependencies.json](docs/dependencies.json)；探測：`python scripts/sle_doctor.py`。

## 安裝配套外掛

三個外掛的各平台安裝包都在本倉庫的 [`companions/`](companions/)：

| 外掛 | 做什麼 |
|---|---|
| 提示詞架構師 | SLE 的 `prompt` 與 `research-goal` 兩個技能，包成網頁版能用的樣子。只有要在網頁上設計時才裝 |
| 生產力外掛 | 訪談、交接、教學、寫給 Agent 看的文件等一組工作流 |
| Council Reviewer | ChatGPT 網頁版的獨立審查席（Review、Drift Hunt、Muse） |

1. 打開 [`companions/exports/`](companions/exports/)，依平台選 ZIP：ChatGPT／Codex 選 `*-chatgpt-codex.zip`，Claude 選 `*-claude.zip`，Gemini 選 `gemini-<技能>-<版本>.zip`（一次只能上傳一個）。
2. 照 [docs/PLUGINS.md](docs/PLUGINS.md) 的步驟上傳。
3. 建自己的 Google Docs 歷史文件，網址交給 Agent（見 [history-template.md](docs/history-template.md)）。

完整首次安裝依 [安裝手冊](docs/INSTALL.md) 與 `docs/dependencies.json` 的 `full_install` 判定。Council Reviewer 為選配，平台支援及限制見[外掛手冊](docs/PLUGINS.md)。這些 ZIP 尚未在真實平台上傳驗證。

## 個人化累積

[Google Docs 歷史紀錄範本](docs/history-template.md)：你的訪談、設計討論與 Goal 只追加不覆寫；AI 的建議不會被當成你的決定，歷史偏好也不會自動擴大權限。

## 更多文件

| 想知道 | 看 |
|---|---|
| 設計理念、審查與漂移分工 | `/sle:about` |
| 工作理念（全部技能都照做） | [skills/about/references/principles.md](skills/about/references/principles.md) |
| 審查席位、降級 | [skills/about/references/seats.md](skills/about/references/seats.md) |
| 政策 | [skills/about/references/policy.md](skills/about/references/policy.md) |
| 發布與升級 | [RELEASE.md](RELEASE.md) |
| 第三方工具與授權 | [THIRD_PARTY.md](THIRD_PARTY.md) |
| 維護者規則 | [AGENTS.md](AGENTS.md) |
