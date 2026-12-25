# 在電腦上讀寫設計歷史

何時存、存什麼、怎麼核對，看[設計歷史](../../prompt/references/history.md)。這裡只寫電腦上的操作。由正在主持訪談或設計的代理寫，不分 Claude、Codex、AGY。

`${CLAUDE_PLUGIN_ROOT}` 沒有值時，換成本檔往上三層的 SLE 根目錄。網址和授權用 `python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_policy.py get history.doc_url` 和 `get history.write` 查，能不能存照設計歷史的「先看能不能存」。

## 讀

1. 看 `~/.sle/history-pending/` 有沒有上次沒存成的，有就先補存。
2. 用 Google Docs 連接器讀整份，存成 JSON 檔。讀回內容會直接進對話的宿主，只取文末和相關標題，自己追加並核對。
3. `python ${CLAUDE_PLUGIN_ROOT}/scripts/design_history.py list --dump <讀回檔>` 列出標題，再用 `show --dump <讀回檔> --title <標題>` 展開同一條研究線的。

## 存

1. 正文寫成暫存檔，重讀文件。每次寫入前都要用新的讀回檔，舊檔算出的位置會錯。
2. `python ${CLAUDE_PLUGIN_ROOT}/scripts/design_history.py plan --dump <讀回檔> --entry "<標題>" <正文檔>`
3. 輸出的 `requests` 與 `writeControl` 原樣填進連接器的批次更新工具。
4. 再重讀一次，把 `plan` 換成 `verify` 跑，全部是 `saved` 才算存好。連接器說版本衝突，就從第 1 步重來，不重送舊的 `requests`。
5. 新稿取代舊稿時，等新稿存好再重讀一次，用連接器在舊標題那一行的尾端插入「｜已被取代→新題名」，只動那一行。

沒存成時，在 `~/.sle/history-pending/` 新增一個檔（不覆蓋既有的），檔名 `年月日-時分秒.txt`，第一行寫標題，第二行寫要存去的文件網址，其餘是正文，並告訴使用者。補存前核對還是同一份文件，不是就留著問他。補存後用 trash 移走。
