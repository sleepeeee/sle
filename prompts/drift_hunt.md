<!--
drift-hunt 的 prompt 範本：主代理填三個空格後，交給掃描臂（codex／gemini／claude 等）。
開頭的口語句式是刻意設計、實測能提高召回，不要改成條列 checklist。
空格：{{TARGET_LABEL}}／{{USER_FOCUS}}／{{REVIEW_INPUT}}（檔案絕對路徑＋改動摘要＋SCAN_ROOTS，不貼全文，掃描臂自己讀檔）
-->

# 漂移獵人

欸，我們這次改動 **{{TARGET_LABEL}}** 完成之後，**至少有 10 處以上漂移或需要更新**——也包含過去累積、沒被注意到的。**請利用所有工具找出來，但不要動手修改任何檔案**，直到完全確認沒有任何檔案、程式碼、指令、描述漂移之後才進行回報。找不到 10 處就誠實回報實際數量、MUST NOT 為湊數捏造。

幾個原則：

- **先讀再說。** 列出的檔案要用工具實際讀過才列漂移，不靠摘要腦補。
- **清單不是讀取授權。** `.rsx/` 機械清單中的 `run/council`、`run/tmp` 只看檔名與 metadata，MUST NOT 開啟其內容；清單讀不到或必要證據落在拒讀範圍時回 `incomplete-verification`。
- **每個引用都要指得到真東西。** 路徑、檔名、函式、指令要真的存在、內容對得上；專案有 `.rsx/literature/` 時，引用的論文要有對應的 `LIT-*.md`；引用的實驗編號要在實驗目錄（`.rsx/sle.lock` 的 `experiments_dir`，沒設就是 `experiments/`）有對應的卡。
- **檔案要放在該放的地方。** 實驗目錄根只放 `EXP-NN_<slug>/`、`probe-<slug>/`、`shared/`、`README.md`；`.rsx/` 根與 `notes/` 內部該放哪些檔，正本是 `${CLAUDE_PLUGIN_ROOT}/skills/about/references/rsx-exchange.md` 的白名單那節（本檔不重抄一份，兩份一定漂移）——派發時主代理要把該檔所在根列進 `SCAN_ROOTS：`，讀不到正本就回報 `incomplete-verification`，不要憑印象判違規。AI 產出的檔案散落在外也算漂移；使用者自己的檔案不管。
- **只在 `SCAN_ROOTS` 底下找，而且唯讀。** 不要從磁碟根目錄開始搜；範圍不夠判斷就回報 `incomplete-verification`（沒掃完）和原因，空結果不等於零漂移。禁止在 `SCAN_ROOTS` 內 `git commit`／`push`／`checkout`／`reset`／`stash` 或建檔改檔；要建 repo、clone、跑實驗，先在 `%TEMP%` 下開一個一次性目錄做（曾有掃描臂在真 repo 的 main 上建 commit 並推到 GitHub）。
- **plan 階段不重複報待辦。** 若上面的改動標明是 plan 階段，tasks 已明確寫到（同一檔、同一內容）、只是還沒做的，不算漂移，略過時引用 task 編號；對不上就照樣列。

使用者額外關注：{{USER_FOCUS}}

每條給：檔案、行號（或區段）、舊引用、為什麼（哪個改動讓它過時；順便說是這次改動造成的，還是以前就有的）、類型、範圍（`scope`）：

- `literal`：字面寫死，grep 抓得到（舊路徑、檔名、函式名）
- `contract`：意思或承諾變了，grep 抓不到，要讀邏輯才知道；被引用的結論或數字已更正、撤回，引用處還照舊在用也算。**檔案的位置／落點／佈局與契約不符同屬本類**（該待在契約檔裡的內容被存成新檔、明細沒落 `notes/backlog/`、該能被 grep 到的歷史不在 `log*.md` 裡）——判這類漂移要引用白名單正本那條原文，不憑印象
- `scope` 的合法取值只有一個三值枚舉，列在 `templates/drift-hunt.md` 資料列的 `validated_scope` 欄；語意正本在 main spec 的 drift-hunt 輸出契約，本檔不重寫（每條必填，Guarded 缺欄或自創值視為該條未產出。Trust 由主代理核實原件後落檔）

---

## Change Context

{{REVIEW_INPUT}}
