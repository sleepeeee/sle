# 提示詞架構師、生產力外掛與 Council Reviewer：分發

原始碼與建包都在本倉庫 [companions/](../companions/)：`source/` 是唯一可編輯來源，`python companions/build.py` 產生 `companions/exports/`（ChatGPT／Codex、Claude 各一包，Gemini 每技能一包，共 21 個 ZIP，清單與 SHA-256 見 `exports/FILE-LIST.md`）。

## 與維護者私人原版的關係（2026-12-11 逐檔比對）

- SKILL.md 以私人原版（提示詞架構師 0.14.1、生產力外掛 0.1.4、Council Reviewer 0.1.0）為底，15 個技能中 11 個與原版**完全相同**，其餘只差 4–6 行去私人化文字。
- 移除：兩個研究章程技能、研究專屬參考、固定文件 ID、聯絡資訊。通用行為案例保留在 `companions/tests/`（17 檔，已去私人化）。
- 歷史規則改為使用者自己的 `history.doc_url`（共用規則 `source/shared/history-policy.md`）。
- 私人原版未被改動，也不會被覆蓋。

## Council Reviewer 的限制

它是 ChatGPT 網頁席的審查端，回程格式是 `chatgpt-web` 協議。Gemini 包的回程格式不同（SLE 的 Gemini 串接要求 `analysis` 結構），本包的參考沒有涵蓋，所以 **Gemini 版 Reviewer 只供閱讀，不要當作 SLE 審查席使用**。ChatGPT 席另需本機的橋接程式（`chatgpt-web-consult`，不在本倉庫），沒有它 SLE 送不出去。

## 使用者要做的（需要網頁操作）

| 平台 | 檔案 | 步驟 |
|---|---|---|
| ChatGPT／Codex | `exports/*-chatgpt-codex.zip` | 先解壓總包，匯入對應外掛 ZIP；帳號不支援匯入時由有權限者用原生匯出 |
| Claude | `exports/*-claude.zip` | Plugins／Customize 上傳自訂外掛 |
| Gemini | `exports/gemini-<技能>-<版本>.zip` | Skills 新增，一次一個 |

平台限制（2026-12-11 查官方文件）：Gemini Enterprise 每 ZIP ≤100 檔、SKILL.md ≤500,000 字元。以上**尚未在真實平台上傳驗證**。

## 歷史紀錄

安裝後建自己的 Google Docs（[history-template.md](history-template.md)），把網址交給 Agent；對應 `history.doc_url`、`history.write`。網頁外掛沒有跨會話持久設定，要重新提供網址，不得猜。無網址、無授權或回讀失敗時，明說「未保存」並繼續。
