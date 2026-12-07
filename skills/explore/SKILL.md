---
name: explore
description: 釐清需求、查證既有知識、探索問題空間、動態委派專業 Agent，透過適應式 Grill Me 收斂到已授權方向；互動、半自主、全自主皆可。
---

# sle / explore — 發現問題，再收斂決策

讀 [探索與決策契約](references/decision-loop.md)；專業 Agent 派法見 [Scout Pool](references/scout-pool.md)。正式研究的證據與交付仍由 [research-run](../research-run/SKILL.md) 管；本技能不擴權、不放行正式主張。

## 迴圈

1. 辨識使命、授權、既定決策與真正未知；能查證的自己查，不把事實問題交給使用者。可用 opsx:explore 作思考夥伴，不能用就據實說明。
2. 建立依賴關係的問題樹。每輪只問當前可回答、彼此不依賴且會改變決策的問題；給推薦及取捨，答覆後重算前沿。查本地知識、外部 prior art，按缺口動態委派；不等使用者點名。查證與訪談可交錯，不以固定輪數或派工數判完整。
3. 比較實質不同的解釋或方案，呼叫 /sle:muse 取得異質觀點（正式 gate 的席位與時序仍依原契約）；載入 /sle:rigor，提出推翻推薦的證據。授權內可用 probe / exploratory EXP 探索，不預先假裝知道答案。
4. 依新證據重新分支，直到重要未知已回答、可有界試驗或明示阻塞。將可逆探索與正式變更分開；正式變更走 plan，未獲執行授權只討論。依 [呈現規範](references/presentation.md) 交付適合資訊的圖文。
5. 互動模式需共享理解確認；半自主與全自主只在明確授權內代決，記 AI-proxy，不冒稱人類批准。需新增授權時關閉／暫停該路線而非自批。

## 提問紀律

用使用者能理解的情境說明選項差別、好處、代價與風險；推薦一個，允許反對或自由回答。無實質選擇不發問。已有可核實決定不重問。只有獨立問題可合併一輪；下游問題待上游答案。只能靠實驗回答的問題先設探索或原型，不無限訪談。AskUserQuestion 可用時用它；不可用則文字提問。

## Milestone 錨定（先問、高閾值）

跟「知識錨定」不同，milestone 要先問：它會改寫 `.rsx/notes/status.md` 的 MISSION 段，影響之後所有 change 的方向。收尾若浮出跨多個 change、活幾週的大方向，offer 使用者寫入 MISSION（目標／為什麼／完成判準／開始於）；他說要才覆寫，說不要就不寫、不重複問。ship 收尾不動 MISSION。單一 change 範圍的不要 offer，offer 疲勞會讓真正該問的那次被忽略。
Milestone 結束由使用者喊「milestone X 完成」清空，或由新的 explore 定下新的 milestone 取代。

## 知識錨定（當下寫、高閾值）

這是全 SLE 寫卡的唯一門檻（plan、ship、muse、debug 都指向這裡）。探索中遇到「值得跨 change 重用、且非顯而易見」的知識，**達門檻就當下寫、不先問**，寫完一句話告訴使用者寫了哪張、為什麼；他說不要就移到回收筒。等到收尾才回想，中途一斷就沒了。

只有這些值得寫：
- 第三方 API 的隱藏限制或 gotcha
- 手調出來的複雜配置鏈（環境變數、CLI 參數串）
- 跨多模組才解掉的深層認知
- 失敗根因、驗證缺口、設計債、可重現缺陷

純導讀、邏輯確認、查得到的常識不寫。邊界：「30 天後重讀不能直接避免重踩」，或沒有明確的 reproduction／command／source，就不寫。

卡型：
- 工具／API／設定的限制與做法 → 照 `${CLAUDE_PLUGIN_ROOT}/templates/ref.md` 寫 `.rsx/knowledge/REF-NNN`，frontmatter `source:` 標確定程度：`official-docs`（查過官方並附 URL）、`experiment`（實測重現過）、`inferred`（只是推論），外部來源未驗證的標 `external-unverified`。
- 失敗根因、驗證缺口 → 照 `templates/finding.md` 寫 `.rsx/findings/F-NNN`，標 `status: tentative`，等 ship 判定。

不回填雙向 crossref、不跑 gate。自己剛寫的卡是線索不是證據，之後引用前回原始來源核對。


## 出口

交付核准使命／範圍、未解歧義、採納與否決方向、證據路徑與降級、決策來源及可推翻條件；不得偽造已查或已批准。重要未知未解，標探索或阻塞，不強制進 plan。交給 plan 的 what 描述目標與限制，不預寫所有方法；科研主張須具可偽證形式。僅討論模式不產 change。符合既有知識錨定門檻才寫卡，保留 ID 與來源。
