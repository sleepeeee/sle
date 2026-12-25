# SLE companion plugins — 通用分發候選版

各外掛的版號看它的 `plugin.json` 或 `exports/` 的檔名。提示詞架構師由 SLE 的 `skills/prompt` 與 `skills/research-goal` 產生，沒有另一份正本。生產力外掛以維護者私人版 0.1.4 為底，去掉私人內容，歷史規則改用使用者自己的 `history.doc_url`。

## 安裝與使用

**先解壓總分發包，不要把總 ZIP 上傳為一個外掛。**

- ChatGPT/Codex：選 `exports/*-chatgpt-codex.zip`；這是 Agent Plugins 1.0 檔案格式，另有 Codex compatibility manifest。若帳號不提供 ZIP 匯入，可由有權限的維護者使用 Plugin Creator/現有原生匯出流程。未實機驗證匯入。
- Claude：選 `exports/*-claude.zip`，在 Claude Plugins/Customize 使用自訂外掛上傳。含原生 `.claude-plugin/plugin.json` 與技能。未實機驗證匯入。
- Gemini：在 Skills 新增或上傳，從 `exports/` 選 `gemini-<skill>-<version>.zip`；一次只能上傳一個 Skill。每包 SKILL.md 位於根目錄，所有包內相對 Markdown 引用遞迴內嵌，不依賴其他技能。router 只在符合原觸發規則時使用內嵌專家。原本需顯式呼叫的技能仍在指令中保持顯式觸發。平台限制（2026-12-11 查官方文件）：Gemini Apps 上傳總量 ≤100 MB、Gemini Enterprise 每 ZIP ≤100 檔、SKILL.md 本體 ≤500,000 字元、description 1–1024 字元；build.py 會檢查後兩項。實際觸發行為尚未實機驗證。

安裝後建立自己的私人 Google Docs，套用 https://github.com/sleepeeee/sle/blob/main/docs/history-template.md 。將**自己的網址**交給 Agent，使用宿主提供的連接器及授權；對應 `history.doc_url` 與 `history.write`（ask / auto / never）。網頁技能沒有跨會話持久設定保證：如果宿主無法取得先前設定，需重新提供網址／授權，不能猜測。無網址、無授權、連接器不可用或回讀失敗，明示未保存並繼續合法討論。正式 UD、權限、SLE 執行資格不由 Google Docs 決定。

## 一份原始碼，三種分發

`source/productivity-toolkit`、`source/sle-council-reviewer` 是那兩個外掛的正本。`source/prompt-architect` 只有外掛描述檔，技能取自 SLE 的 `skills/`。歷史規則與假說契約也直接取 SLE 那一份，對照表是 `build.py` 的 `FROM_SLE`。`build.py` 產生平台 manifest，內嵌 Gemini 引用並驗證各包。`exports/FILE-LIST.md` 是實際 ZIP 檔案清單與 SHA-256，`exports/MANIFEST.json` 是機械可讀清單。

重建：Python 3.11+，先 `python -m pip install pyyaml`，再 `python build.py`。PyYAML 只為維護者的建包驗證，不是普通技能使用者依賴。先在與來源同磁碟的系統暫存區驗證，再替換清單管理的成品。跨磁碟時請指定同磁碟 TMPDIR，避免並行發布。由 source 重建，勿手改產物。改了 `skills/` 裡會進包的檔也要重建並升外掛版號，`tests/check-build.py` 會擋下忘了做的；這樣不必維護三套平台規則。

發布時會逐檔搬移，遇到例外會嘗試依反序還原。強制終止或斷電時無法保證整批更新具有原子性。先暫停發布，保留現有 `exports/` 和系統暫存區內本次建包的 `companions-*/`。依執行時間找出對應批次，檢查其 `previous/` 中已移出的舊檔與暫存 `exports/` 中尚未移入的新檔。對照舊版 `MANIFEST.json` 的檔名與 SHA-256 核對舊包是否齊全，再還原同版 ZIP 和兩份清單，保留清單外的檔案。

## 變更與邊界

- 提示詞架構師有 `prompt` 和 `research-goal` 兩個技能。私人專案檔、固定文件 ID、聯絡資訊不進公開包，自己帳號用的那份照 `docs/PLUGINS.md` 另外產生。
- 生產力外掛保留 7 個專家與 1 個 router；手動觸發、訪談確認、權限與紀錄規則保留。MIT 原始作者 attribution 保留。未重新發布個人章程或添加新的使用者功能。
- 兩包共用同一份[歷史規則](../skills/prompt/references/history.md)。
- Council Reviewer 依派發實際使用的 SLE 契約回程（結構格式或自然語言報告），ChatGPT 與 Gemini 皆可；技能 description 收窄為「SLE Council 派發或使用者明確要求審查時才用」。上傳、`@` 選用與 SLE Gemini 席實機往返**未實測**。
- `tests/` 是兩支檢查程式。實際宿主上傳與觸發仍需在真實平台驗證。

## 已執行／未執行

已執行：JSON/YAML 解析、技能名稱與數量、manifest 版本、相對 Markdown 引用存在與包內界線、已知樣式的私人 ID/路徑/憑證（只認得常見寫法，不保證沒有漏）、ZIP 安全路徑及 CRC、Gemini 單根技能與全引用內嵌檢查。

未執行：GPT/Claude/Gemini 真實上傳、宿主實際觸發、Google Docs Connector 真實讀寫與跨回合設定保存、舊版全部行為回歸、正式 SLE Goal 實呼、第三方公開商店提交、遠端發布、私人設定遷移。此為通用分發候選版與靜態驗證，不是已證所有平台可用的正式發布。

官方格式參考：
- https://support.google.com/gemini/answer/18977944
- https://support.claude.com/en/articles/12512180-use-skills-in-claude
