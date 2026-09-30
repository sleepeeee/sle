# sle ↔ srsx 交換契約

## 目錄

- init 產出什麼
- notes 三檔結構
- 與 SRSX 的已知分歧
- Handoff 流程
- `.rsx/` 根目錄白名單
- 追溯落點

## init 產出什麼

`/sle:init` 產出 `.rsx/` 最小骨架：

- `{knowledge,decisions,findings,notes,drift-hunts}/` + 資產 schema
- `notes/{status,log,BACKLOG}.md`
- REF-001
- 專案 CLAUDE.md 的 `sle:awareness` 區塊
- `.rsx/sle.lock`（`contract: sle-rsx-exchange-v0.1` / `generator: sle@ver`）

`drift-hunts/` 是每次 `/sle:drift-hunt` 一檔的稽核落點。

**刻意不產出** srsx 的內部機械：`_STANDARDS*`、`config.yaml`、`standards_hash`、`init_magnet`、`AGENTS.md`。

**用 `sle.lock` 而非 `rsx.lock`**：srsx 因此視這個專案「未初始化」，裝了 srsx 之後 `rsx init` 會乾淨認養（補上機械、保留 sle 資產），而不是把它誤判成壞掉的 rsx 專案。

## notes 三檔結構

sle 的 notes 從單檔 `latest.md`（Zone A + Zone B）拆成三檔：

| 檔 | 在幹嘛 | 載入策略 | 寫入時機 |
|---|---|---|---|
| `status.md` | 當前狀態（大方向 + 戰術 + 交接補充），新視窗讀完就懂 | AI 主動載入 | ship 收尾覆寫 TACTICAL 段；使用者喊換視窗時即時更新 |
| `log.md` | 工作日誌段，prepend、最新在最上、append-only | 不主動載入、按需 grep | ship 收尾 prepend 一段 |
| `BACKLOG.md` | 待辦追蹤 SSOT（5 區，srsx 相容） | 按需讀 | ship parking + 使用者自己編 |

`status.md` 內含 MISSION 與 TACTICAL 兩個 marker 區：ship 收尾不洗 MISSION、只覆寫 TACTICAL。

**職責分界**：歷史問 `log.md`、待辦問 `BACKLOG.md`，其他不要來 status 攬。

## 與 SRSX 的已知分歧

SRSX 仍用單檔 `latest.md` + `notes/archive/YYYY-MM.md` 按月歸檔。SRSX 端工具（`packs/common/checks/notes_checks.py:check_latest_sync`、`context_checks.py`、`packs/rsx/scripts/rotate_zone_b.py`）不認 `status.md` / `log.md`。

後果：裝了 SRSX 的使用者在 sle 專案內跑 SRSX 工作流（例如 `rsx:archive` 觸發 `maintain_checks`）會中斷。要在 sle 專案用 SRSX 工具，需要 SRSX 端先對齊。

這份文件不對 SRSX 的行為做承諾——分歧怎麼收（SRSX 端跟著拆、加識別、或兩者皆做）由使用者決定。

## Handoff 流程（換視窗交接）

> **與 `/sle:autopilot` 的分界（同樣寫「交接補充」，做的事完全不同）**：
> handoff 是**輕動作**——寫完交接補充就結束，不執行任何後續工作。
> autopilot 是**重動作**——寫完交接補充之後**才開始自動執行**（接管 `plan` 續跑與 `ship`，不接 `explore`）。
> 使用者說「寫交接到 status」時 **MUST NOT 啟動 autopilot**；autopilot 必須由他顯式呼叫 `/sle:autopilot`
> 並確認待辦清單，且 **SHALL 先完成等同 handoff 的落檔再開始執行**。
> autopilot 權限止於改工作樹檔案（不 commit／archive／push；唯一例外是出發前簽好的條件式起跑單範圍內的花錢計算），細則見 `skills/autopilot/SKILL.md`。

使用者喊「換視窗 / 寫交接 / 存狀態」等自然語觸發詞，或說「寫交接到 status」這個備援句（一律觸發 handoff，不做意圖判讀）→ 主代理：

- 當下進度歸 TACTICAL 的「現在在做什麼」；本 session 結論、下一步、warning 歸「交接補充」
- 已沉澱的長期結論歸 `.rsx/findings/` 或 `log.md`，不要一直堆在交接補充裡
- 交接補充是交接內容的唯一入口，不另建 `.rsx/handoffs/` 或其他交接檔案
- 不動 MISSION 段
- 浮出 milestone 級目標／門檻／安全邊界時，先留在交接補充並提醒走 `/sle:explore` 的 milestone offer，handoff 本身仍不寫 MISSION
- **內容要自足**：引用的問題、結論、待辦、警告寫全文。只寫「有 N 個問題」「已分析完」這種代稱，新視窗讀不出來是什麼，交接就斷了
- 寫完告知使用者：新視窗讀 `.rsx/notes/status.md` 即可接續

## `.rsx/` 根目錄白名單

只允許：`knowledge/`、`decisions/`、`findings/`、`notes/`、`drift-hunts/`、`run/`、存在即代表有在用的 `literature/`、`sle.lock`，以及 SRSX 認養後合法產生的 `rsx.lock` / `config.yaml` / `_STANDARDS*` / `init_magnet` 等機械資產。

AI 產出的 ADR、Finding、REF、診斷或交接等知識資產放到對應子目錄，不散落專案根，也不另創 `.rsx/` 子目錄。這條是 AI-only 規則：使用者個人檔案與專案既有工具／設定檔不在管轄範圍；產出者不明時只列非阻擋 warning。

## 追溯落點

| 落點 | 內容 | 進 git？ |
|---|---|---|
| openspec change artifacts | proposal / tasks / spec | 是 |
| `.rsx/run/` | council log 與 trace、live log、index 鎖與 log | 否（ignored） |
| `.rsx/` findings / decisions / knowledge / literature | Finding、ADR、REF、LIT 卡 + RUN log | 是（`literature/pdfs/` 除外） |
| 實驗目錄（`.rsx/sle.lock` 的 `experiments_dir`，未設定時為專案根 `experiments/`） | EXP 卡 + config.yaml | 是（`results/` 除外） |
| `.rsx/notes/log.md` | 工作日誌歸檔 | 是（不入 RAG，grep 可達） |
| git commit | 每階段收尾 | — |
