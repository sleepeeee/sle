# 提示詞架構師、生產力外掛與 Council Reviewer：分發

建包都在本倉庫 [companions/](../companions/)。提示詞架構師的內容直接取自 SLE 的 `skills/prompt` 與 `skills/research-goal`，另外兩個外掛的正本在 `source/`。`python companions/build.py` 產生 `companions/exports/`（ChatGPT／Codex、Claude 各一包，Gemini 每技能一包，共 19 個 ZIP，清單與 SHA-256 見 `exports/FILE-LIST.md`）。遇到私人內容會停下來，不產生。

## 自己帳號用的提示詞架構師

想讓網頁版知道你的歷史文件和專案，在 `~/.sle/web-pack.json` 寫：

```json
{"out": "倉庫外的資料夾", "log": "設計成效紀錄的路徑", "files": [{"path": "私人檔路徑", "name": "包內檔名.md", "when": "什麼時候要讀"}]}
```

再跑 `python companions/build.py --web`。本庫維護者更新自己那份不用手動跑，見 [部署](../RELEASE.md#部署)。歷史文件網址取自 `~/.sle/policy.json`。產出只能放在倉庫外，更新自己的外掛用，不要公開分享。

## 與維護者私人原版的關係

- 生產力外掛（0.1.4）與 Council Reviewer（0.1.0）以私人原版為底，只差去私人化文字。
- 提示詞架構師從 0.29.0 起由 SLE 產生，正本就是 SLE 的技能，不再另存一份。
- 移除：固定文件 ID、聯絡資訊、研究專屬參考。
- 歷史規則改為使用者自己的 `history.doc_url`，內容取自 `skills/prompt/references/history.md`。

## Council Reviewer 的相容說明

審查員依 SLE 派發實際使用的契約回程：派發明確要求結構格式（例如附 `protocol` 與 JSON 範本）才照該格式，否則以自然語言提供可核查的獨立報告（實讀範圍、反例、判斷、未讀範圍）。因此同一份審查員可用在 ChatGPT 與 Gemini；`reviewer.host` 填實際宿主。三個技能的 description 已收窄成「SLE Council 派發或使用者明確要求審查時」才用。

驗證狀態：
- 離線：結構格式與自然語言兩種回程的規則已寫入 `core.md`／`protocol.md`，build 與引用檢查通過。
- 未實測：Gemini 技能上傳、`@` 選用審查員、SLE Gemini 席與 Gemini 審查員的實機往返。
- 兩個網頁席都由 `web-consult` 技能（不在本倉庫）的 `ask` 去問，SLE 只用平常口吻出題、收答案。結構格式（`sle-council-web/v1`）SLE 已不再派發，審查員保留它只為相容別的派發端。

## 使用者要做的（需要網頁操作）

| 平台 | 檔案 | 步驟 |
|---|---|---|
| ChatGPT／Codex | `exports/*-chatgpt-codex.zip` | 先解壓總包，匯入對應外掛 ZIP；帳號不支援匯入時由有權限者用原生匯出 |
| Claude | `exports/*-claude.zip` | Plugins／Customize 上傳自訂外掛 |
| Gemini | `exports/gemini-<技能>-<版本>.zip` | Skills 新增，一次一個 |

平台限制（2026-12-11 查官方文件）：Gemini Enterprise 每 ZIP ≤100 檔、SKILL.md ≤500,000 字元。以上**尚未在真實平台上傳驗證**。

## 歷史紀錄

安裝後建自己的 Google Docs（[history-template.md](history-template.md)），把網址交給 Agent；對應 `history.doc_url`、`history.write`。網頁外掛沒有跨會話持久設定，要重新提供網址，不得猜。無網址、無授權或回讀失敗時，明說「未保存」並繼續。
