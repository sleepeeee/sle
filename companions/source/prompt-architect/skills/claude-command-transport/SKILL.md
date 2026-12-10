---
name: claude-command-transport
description: "Validate the shared strict plain-text format for SLE research Goals, or fix an actual Claude slash-command paste/transport issue."
---

# Goal 輸出與傳輸正本

2026-12-07 定案：所有宿主預設採 Claude 較嚴格格式。只管容器、字元與傳輸，不批准研究、開工或成果資格。

- 一行「建議對話名稱：…」（≤20 字）＋唯一 `text` fenced code block。已核實 native 契約時首行唯一 `/goal ...`；非 native 按有效 SLE 合法 Markdown/等效契約或明示條件 brief。候選也採同一容器，外部標待放行。不用富文字寫作區塊、不拆段、不靠前文或短指令指代全文。
- 正文（不含 `/goal ` 前綴，非 native 同一預算）≤4000 UTF-16 碼元，CRLF 計；適用正本更嚴則遵守。固定句、資源句及其預算按同一有效 SLE SHA 實取、逐字核對。使用 `len(text.replace('\r\n','\n').replace('\n','\r\n').encode('utf-16-le'))//2` 實際驗長（text 是正文）。不能驗長不宣稱通過；超限先刪冗餘、引用既有證據，仍超限回討論拆題，不削減使命、授權或固定句。
- 自由段避免無用 @、URL、連結、反引號及 slash；必要字元和固定句逐字保留，不能全形化、插零寬字元或改寫以求貼入。只有實際 Claude 貼入問題才提醒純文字貼上（支援時 Ctrl+Shift+V 或先貼記事本）與 token 格式。UI 拒絕僅證當次未送出，不證所有版本不支援。

設計完成、文字相容、接收端實際接受和成果資格是不同判定。失敗只修對應層：保留原意與授權，重新交完整修正稿；入口仍不支援按有效正本提供合法替代，不自行啟動、清除、替換 active Goal 或重複提交。回歸見 `../../tests/command-transport-cases.md`。
