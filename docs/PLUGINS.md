# 提示詞架構師與生產力外掛：分發現況與交接

## 事實（2026-12-11 核實）

- 本倉庫（SLE）是 SLE 外掛的唯一正本，已有 Claude／Codex／AGY 三份 manifest。
- 提示詞架構師與生產力外掛**不在本倉庫**，本機也沒找到它們的原始碼目錄；它們目前是 ChatGPT／Claude 網頁版的外掛。因此本批**沒有改動、打包或匯出它們**，也不宣稱已發布。
- 網頁 GPT 呼叫技能（`chatgpt-web-consult`）在使用者另一個 skills 倉庫，尚未併入 SLE。

## 交接（需要使用者在網頁操作的部分）

| 平台 | 做法 | 誰做 |
|---|---|---|
| ChatGPT | 用 ChatGPT 網站原生的外掛匯出功能產生可分享形式 | 使用者 |
| Claude 網頁 | 用 Claude 網頁版的外掛／技能上傳或分享 | 使用者 |
| Gemini | 把技能打成 Skill ZIP；注意 Gemini 技能不能跨技能引用，需把引用的參考文件內嵌 | 先指定正本目錄，再由 Agent 打包 |

## 通用化規則（交給外掛正本維護者）

- 通用版不得強制讀取個人研究章程、私人 Google Docs 或專案授權。這些改成「個人配置」：Google Docs 網址走 `history.doc_url`（見 [history-template.md](history-template.md)），專案專屬內容放專案層技能。
- 外掛要讀歷史紀錄時，只讀使用者設定的那份文件；沒設定就跳過並說明。

## 下一步（需要使用者提供）

告訴 Agent 兩個外掛原始碼所在的目錄，才能做引用完整性檢查與 Gemini ZIP 打包。
