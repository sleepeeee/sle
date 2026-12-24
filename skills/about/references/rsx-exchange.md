# sle ↔ srsx 交換契約

## 目錄

- init 產出什麼
- Trust 筆記交接
- notes 結構與預算（舊約）
- 與 SRSX 的已知分歧
- Handoff 流程
- `.rsx/` 根目錄白名單
- 追溯落點

## init 產出什麼

`/sle:init` 產出 `.rsx/` 最小骨架：

- `{knowledge,decisions,findings,notes,drift-hunts,user-decisions}/` + 資產 schema
- `notes/{status,log,BACKLOG}.md` + 空的 `notes/backlog/`（待辦明細的去處；`notes/archive/` 不預建，由驗證器溢出時才建）
- `notes/{INDEX,ASSETS,DECISIONS}.md`（`kb_index.py` 機械生成；之後知識鉤子觸發時依來源變動自動更新）
- 新建的 AGENTS.md 帶一句知識入口。升級保留既有檔案，若 SessionStart 沒有提示，按需查現況及相關原件。
- REF-001
- 專案 CLAUDE.md 的 `sle:awareness` 區塊
- `.rsx/sle.lock`（`contract: sle-rsx-exchange-v0.1` / `generator: sle@ver`）

`drift-hunts/` 是每次 `/sle:drift-hunt` 一檔的稽核落點。

**刻意不產出** srsx 的內部機械：`_STANDARDS*`、`config.yaml`、`standards_hash`、`init_magnet`、`AGENTS.md`。

**用 `sle.lock` 而非 `rsx.lock`**：srsx 視它「未初始化」，`rsx init` 會乾淨認養（補上機械、保留 sle 資產）。

## Trust 筆記交接

接手先分清目前作業與報告所指的版本。摘要、待辦或連結過時，依原件直接修正授權內可編輯的來源，衍生索引由原工具重建，從接手入口回讀確認。保留他人修改，凍結判準、原始結果、審查原文和歷史快照另附更正。無法辨明時在現有筆記指出衝突與影響，先推進不受影響的工作。

只用於已確認採本版 Trust 的新任務。先從 `.rsx/notes/status.md` 接手，按需查待辦、看板、原卡與相關日誌。提醒缺席時，直接查原件。舊種子的固定小節、全表讀取、整段覆寫與容量限制只供參考，不跑整批修復、不按字數拆檔。

交接時只更新自己的判斷、依據與下一步，細節連回原件。待辦留在 `BACKLOG.md`。值得複用的發現、負結果、適用範圍及改判理由更新原卡或依既有方法建卡。保留使命、其他工作線與唯一原文，勿另建平行進度或自動清空。研究報告與專用材料見[研究文件讀寫](../../research-run/references/execution-and-delivery.md#研究文件怎麼讀寫)。

### 跨隊複用

兩個主代理可各自開工。任務、工時、審查輪次按各自原約分開，換名與引用不重置。共用額度只算一次。

- **送件前**，從雙方核准且可讀的共同現況查定版輸入、產物、負責人、在途作業與全局可用餘額。已有合用產物先核對原件再引用。只有涵蓋該版本與額度的有效排他指派或共同服務的原子保留回執才足以送件。由唯一產出者臨送重查授權、在途與餘額，另一隊不另送。跨工作樹的本機鎖、單方留言或一度查無在途都不能排他。無法確認時只停爭用操作。
- **送達不明**，保留額度占用，由原負責人按原作業、回執及服務紀錄對帳。依[共享寫入](#共享寫入)在受保護的自有段留下版本、時間、原始錯誤及未決影響。不能安全共享時先留自己的原件，明示尚未通知。離線或逾時不移轉產出權。核實未送或確切終態後才結清，後續仍按原授權與剩餘預算處理。
- **交會或恢復時**，先查共同現況，再回查它指向的定版原件。重要反例、改版、阻塞及可複用結果，在現況或所連的研究卡寫明固定提交或雜湊、原件、適用限制與受影響決定，確認對方確實可讀。僅分享獲准範圍，未審只作線索。舊索引與可變路徑不能證明版本。沿依賴追到下游，只重驗受影響部分，未知先按相依處理；保留舊版結論與無關成果。重驗前不得據以推進，獨立工作照原約繼續。

### 共享寫入

各模式都要保留其他工作線。只在可信目錄與所有寫者共用同一保護時更新。句子可能移到另一線時，先回原段確認歸屬，不能只依文字唯一就替換。只選原句本身足以辨明所屬工作線的完整行，像「待確認」這種通用文字即使唯一也先不改。現況與待辦可用 `prepend_log.py --replace-line <筆記路徑> <自有完整舊行> <新內容>`。工具重讀全文、合併唯一相符的整行，與日誌前插輪替、明確維護使用同一把鎖。衝突就重讀，無法確認寫者、原文、路徑或連結安全時只暫緩該項。不要憑節錄覆寫整檔。

凍結引用保留路徑和行號。活動日誌用原版本，或日期、主題及原句跨 `log*.md` 和封存檔回查。會破壞唯一引用就先不動該檔。日誌仍用 `prepend_log.py .rsx/notes/log.md` 從標準輸入前插，避免整檔經過對話。

## notes 結構與預算

以下是舊約的維護方式。共用專案仍須保護其他工作線，無法安全寫入時只暫緩該項。

sle 的 notes 從單檔 `latest.md`（Zone A + Zone B）拆成三檔，另加一個明細目錄與一個溢出去處：

| 檔 | 在幹嘛 | 載入策略 | 寫入時機 | 預算與溢出出口 |
|---|---|---|---|---|
| `status.md` | 當前狀態（大方向 + 戰術 + 交接補充），新視窗讀完就懂 | AI 主動載入（目標 ≤2KB，它是每個新對話都要付的開場稅） | ship 收尾覆寫 TACTICAL 段；使用者喊換視窗時即時更新 | TACTICAL 整段 ≤2,000 bytes、只准三個 `###` 小節（結構不符判紅）；每節以一行非空正文為目標，空白行不計，舊內容超過一行目前僅提示、不擋寫回：主代理自己 grep，確認原文能從 `log*.md` 或 `findings/` 找回，就濃縮並保留連結。MISSION 逾 4,000 bytes 只提示不擋（只有 explore 與使用者能縮它，ship MUST NOT 動）。超長內容落 `findings/`，這裡只留一句話＋連結 |
| `log*.md` | 工作日誌段，prepend、最新在最上、append-only；跨月自動分檔 | 不主動載入；要查歷史就 `grep` **所有月檔**，MUST NOT 整檔讀 | ship 收尾 prepend 一段 | 單檔 >200,000 bytes 且至少兩段時切 `-pN`；單段或無段落超量則工具保留原檔並提示，主代理按日期補段落標題、不改內文；跨月 rotate 出 `log-YYYY-MM.md`；活區逾 12 個月檔群整群移 `notes/archive/`（搬不刪，按檔名日期序、不按 mtime） |
| `BACKLOG.md` | 待辦追蹤 SSOT（5 區，srsx 相容），角色是**索引** | 按需讀；`/sle:plan` 開場必讀，所以一格必須短 | ship parking + 使用者自己編 | 待辦三區 >30 列＝黃牌（照常寫回，把最舊 10 列攤給使用者看）；單格 >200 bytes＝紅牌，出口是拆明細檔、不是叫執行者刪內容；`Done`／`Closed-candidate` >30 列時，無明細關聯的列可自動搬 `log*.md` 並留佔位列；有明細或引用時工具保留原列與檔案並輸出 SKIP，主代理核對歸屬後處理，查不出歸屬才問使用者；不同資料列的 ID 映射到同一明細檔、其他列引用同一檔，或目標明細已存在而歸屬無法確認時保留並提示，避免混寫 |
| `notes/backlog/<ID>.md` | 一條待辦的全文明細 | **一次只開一個**，要明細才開 | 從 BACKLOG 那一格溢出 | 單檔 >30,000 bytes 且索引引用明確時，在 `notes/archive/backlog/` 建立逐 byte 相同的獨立快照並更新索引；原路徑保留作外部連結相容入口。活檔仍受整檔 Read guard 保護；引用不明或快照權限無法驗證時保留原狀並輸出 SKIP |

`status.md` 內含 MISSION 與 TACTICAL 兩個 marker 區：ship 收尾不洗 MISSION、只覆寫 TACTICAL。四個 marker（`<!-- MISSION_START -->`／`<!-- MISSION_END -->`／`<!-- TACTICAL_START -->`／`<!-- TACTICAL_END -->`）必須各出現一次、順序固定、不在 code fence 內，任一不滿足 fail loud 不寫回；TACTICAL 內容要自足（引用的問題、結論、待辦、警告寫全文，超長落 `findings/` 或 `backlog/<ID>.md`，此處只留一句話＋連結）。覆寫前該內容要能在 `log*.md` 裡 grep 到（含所有月檔：`grep -rn --include="log*.md" "<要被覆寫的那句>" .rsx/notes`），查不到先補進 log 再刪、驗證不過就不刪（這是刪除安全閘，不是客套）。

**讀取規則（索引→明細）**：`BACKLOG.md` 主檔只放一行式索引，一格一句話；細節寫進 `notes/backlog/<來源 ID>.md`，原列留 `[<ID>.md](backlog/<ID>.md)`。超過 30,000 bytes 的明細會在 `archive/backlog/` 留完整獨立快照，索引改指快照，舊路徑保留相容外部連結；兩份內容獨立，修改舊路徑不會改動快照。查歷史一律 `grep -rn --include="log*.md" "<關鍵字>" .rsx/notes` 跨所有月檔——只查 `log.md` 會漏掉月檔，把做過的事重做一遍。

**職責分界**：歷史問 `log*.md`、待辦問 `BACKLOG.md`（它的明細問 `notes/backlog/`），其他不要來 status 攬。

**這些數字誰當真**：`scripts/sle_upgrade.py --check-notes <root>`（唯讀）與 `--fix-notes <root>`（只做上表定義好的搬移，冪等、不收刪除參數與萬用字元）。紅牌 fail loud 不寫回，但每條紅牌自帶出口，執行者不需要自己刪內容；工具訊息寫「人工確認」「人工拆段」的，主代理先自己核對處理，查不出來才問使用者；執法點是 `/sle:plan` 開場、`/sle:ship` 第 6 步覆寫前兩處。有 `AUTO` 項目就執行 `--fix-notes` 並重驗（避免 `Done`／明細封存只報不做）；非零 exit 不得繼續寫回 status／BACKLOG。**黃牌清單（哪區逾 30 列、最舊 10 列）SHALL 原帖在使用者可見的輸出裡**：上限靠攤出來才有效，默默跳過等於沒有。日誌三層預算由 `prepend_log.py` 每次寫入後自動輪替；寫 `log*.md` 一律用該腳本 prepend（`cat <<'EOF' | python ${CLAUDE_PLUGIN_ROOT}/scripts/prepend_log.py .rsx/notes/log.md`），不 Read 整檔再拼接寫回（大檔會被截斷、尾部歷史被靜默抹掉）。

## 與 SRSX 的已知分歧

SRSX 仍用單檔 `latest.md` + `notes/archive/YYYY-MM.md` 按月歸檔，它的工具（`notes_checks.py:check_latest_sync`、`context_checks.py`、`rotate_zone_b.py`）不認 `status.md` / `log*.md`。

**月檔格式兩邊不同、相容性未驗證**：sle 的月檔是 `notes/log-YYYY-MM.md`（跟活檔同層、帶 `log-` 前綴，單檔逾量再切 `log-YYYY-MM-pN.md`，整群逾 12 群才移 `notes/archive/`），SRSX 的是 `notes/archive/YYYY-MM.md`（深一層、無前綴）。層級與檔名都不同——本契約**不是照 SRSX 的月檔格式做的**，也沒有讀過 SRSX 本體的 `rotate_zone_b.py` 確認兩邊能不能共存；把它寫成相容是沒驗證過的宣稱（design D-4）。裝了 SRSX 的使用者在 sle 專案內跑 SRSX 工作流（例如 `rsx:archive`）會中斷；要用得先由 SRSX 端對齊，怎麼收由使用者決定。

## Handoff 流程（換視窗交接）

新任務依[Trust 筆記交接](#trust-筆記交接)判斷適用範圍。下列步驟適用於舊約。


使用者喊「換視窗 / 寫交接 / 存狀態」等自然語觸發詞，或說「寫交接到 status」這個備援句（一律觸發 handoff，不做意圖判讀）→ 主代理：

- 當下進度歸 TACTICAL 的「現在在做什麼」；本 session 結論、下一步、warning 歸「交接補充」
- 已沉澱的長期結論歸 `.rsx/findings/` 或 `log*.md`，不要一直堆在交接補充裡
- 交接補充是交接內容的唯一入口，不另建 `.rsx/handoffs/` 或其他交接檔案
- 不動 MISSION 段
- 浮出 milestone 級目標／門檻／安全邊界時，先留在交接補充並提醒走 `/sle:explore` 的 milestone offer，handoff 本身仍不寫 MISSION
- **內容要自足**：引用的問題、結論、待辦、警告寫全文。只寫「有 N 個問題」「已分析完」這種代稱，新視窗讀不出來是什麼，交接就斷了
- 寫完告知使用者：新視窗讀 `.rsx/notes/status.md` 即可接續

## `.rsx/` 根目錄白名單

只允許：`knowledge/`、`decisions/`、`findings/`、`notes/`、`drift-hunts/`、`run/`、`evidence/`（正式證據原件與快照，保留引用，不當暫存清理）、`user-decisions/`（使用者定案卡，模板 `templates/user-decision.md`，DECISIONS.md 的來源）、存在即代表有在用的 `literature/`、`sle.lock`、`policy.json`（專案政策覆寫，機器設定檔、非知識資產，由 `scripts/sle_policy.py` 寫入；它的上一版備份放 `run/policy/`），以及 SRSX 認養後合法產生的 `rsx.lock` / `config.yaml` / `_STANDARDS*` / `init_magnet` 等機械資產。舊的 `reviews/` 原地保留，不搬、不刪、不再新增。審查原文要留底就放 `evidence/<任務名>/`。

AI 產出的 ADR、Finding、REF、診斷或交接等知識資產放到對應子目錄，不散落專案根，也不另創 `.rsx/` 子目錄。這條是 AI-only 規則：使用者個人檔案與專案既有工具／設定檔不在管轄範圍；產出者不明的先不搬，列成非阻擋 warning 並問使用者。

### `notes/` 內部白名單（本節是唯一正本）

`notes/` 底下只准：`status.md`、`scripts/kb_index.py` 機械生成的三份知識目錄 `INDEX.md`／`ASSETS.md`／`DECISIONS.md`（可重建的衍生物，列只是指針）、活檔 `log.md`、月檔 `log-YYYY-MM.md`（單檔逾量另切 `log-YYYY-MM-pN.md`）、`BACKLOG.md`、`sediment-cursor.md`（僅相容舊版游標，現行收尾不再產生）、`backlog/<ID>.md`（該目錄的 `.gitkeep` 與 `README.md` 兩個**確切檔名**豁免）、`archive/log*.md`、`archive/backlog/<ID>.md`。舊約將其他檔案及缺索引的明細標紅。新 Trust 保留既存位置與引用，不能只因檔名或索引缺漏搬移、刪除或阻擋其他安全更新。

`scripts/sle_upgrade.py` 的通用維護命令照原約檢查佈局，不從專案預設猜測任務模式。

## 追溯落點

| 落點 | 內容 | 進 git？ |
|---|---|---|
| openspec change artifacts | proposal / tasks / spec | 是 |
| `.rsx/run/` | council log 與 trace、live log、index 鎖與 log | 否（ignored） |
| `.rsx/` findings / decisions / knowledge / literature | Finding、ADR、REF、LIT 卡 + RUN log | 是（`literature/pdfs/` 除外） |
| 實驗目錄（`.rsx/sle.lock` 的 `experiments_dir`，未設定時為專案根 `experiments/`） | EXP 卡 + config.yaml | 是（`results/` 除外） |
| `.rsx/notes/log*.md`（活檔＋月檔）與 `.rsx/notes/archive/` | 工作日誌與被搬走的舊明細 | 是（不入 RAG，grep 可達；`archive/` 只有搬進去的份，無刪除） |
| git commit | 每階段收尾 | — |

notes 的自動搬移與日誌寫入要求可信資料目錄及單寫者；原子替換不保證兩個程序同時讀改寫時不互蓋。
