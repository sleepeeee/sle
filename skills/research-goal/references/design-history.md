# 在電腦上讀寫設計歷史

使用者的 Google 歷史文件是下一輪設計的背景。何時存、存什麼、標題與欄位、去重與核對，都照提示詞架構師 `sle-goal-designer/references/` 的三個檔，本檔不另寫：

- `interview-history.md`：Grill Me 訪談與設計討論，每輪收到回答就存，最後確認再存定案。
- `goal-history.md`：Goal 定稿，先存再交付。
- `history-policy.md`：共用的寫法與界線。

位置是 `~/.codex/plugins/cache/*/prompt-architect/<最高版>/skills/sle-goal-designer/references/`。沒有副本時照 [通用規則](../../../companions/source/shared/history-policy.md)。訪談或設計一開始就讀，收尾才讀會漏掉前面幾輪。

那三個檔是照網頁 GPT 寫的，在電腦上這樣對應。下面的 `${CLAUDE_PLUGIN_ROOT}` 沒有值時，換成本檔往上三層的 SLE 根目錄。

- **誰寫**：正在主持訪談或設計的代理，不分 Claude、Codex、AGY。
- **網址與授權**：以 `python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_policy.py get history.doc_url` 與 `get history.write` 的結果為準，外掛寫死的網址只給網頁用。`auto` 直接存，`ask` 先問一次，`never` 或沒有網址就不存並告訴使用者。

## 讀

1. 看 `~/.sle/history-pending/` 有沒有上次沒存成的正文，有就先補存。
2. 用宿主的 Google Docs 連接器讀整份文件，存成 JSON 檔。Claude 讀大文件時會自動存檔並回報路徑。讀回內容會直接進對話、不能存檔的宿主，不要整份讀，改照 `history-policy.md` 只取文末與相關標題，自己追加並核對。
3. `python ${CLAUDE_PLUGIN_ROOT}/scripts/design_history.py list --dump <讀回檔>` 列出全部標題。先照最前面的查找說明篩，再用 `show --dump <讀回檔> --title <標題>` 只展開同一研究線。

## 存

插入位置、去重與逐字核對交給程式，不手算。

1. 正文寫成暫存檔，用連接器重讀文件。每次寫入前都要用新的讀回檔，舊檔算出的位置會錯。
2. `python ${CLAUDE_PLUGIN_ROOT}/scripts/design_history.py plan --dump <讀回檔> --entry "<標題>" <正文檔>`
3. 輸出的 `requests` 與 `writeControl` 內容不改，填進連接器批次更新工具的對應參數，參數名稱照該工具。
4. 再重讀一次，把 `plan` 換成 `verify` 跑，全部是 `saved` 才算存好。

沒存成時，在 `~/.sle/history-pending/` 新增一個檔，檔名用 `年月日-時分秒.txt`，第一行寫標題，其餘是正文，不覆蓋既有檔，並告訴使用者。補存後用 trash 移走。
