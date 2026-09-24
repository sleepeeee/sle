<!--
sle 漂移獵人 prompt
對話式句式為刻意設計（非結構化 checklist），沿用既有 dogfood 驗證過的高 recall 句法、勿改成結構化。
council.py 餵入；異質雙臂並行或單臂、由主代理依 --arm 配置決定（臂集合依主駕駛防自審路由：Claude 開車 codex+gemini、Codex 開車 claude+gemini）。
3 placeholder：{{TARGET_LABEL}} / {{USER_FOCUS}} / {{REVIEW_INPUT}}

# file-path mode
# REVIEW_INPUT SHALL 為「檔案絕對路徑清單 + 改動摘要（≤300 字）+ focus」、
# MUST NOT 為 proposal / spec / diff 全文。drift hunter 是 agentic CLI、自讀檔。
# REVIEW_INPUT 另 SHALL 列 `SCAN_ROOTS`（絕對路徑根目錄＋用途）；它是搜尋邊界。
-->

# 漂移獵人

欸，我們這次改動 **{{TARGET_LABEL}}** 完成之後，**至少有 10 處以上漂移或需要更新**——也包含過去累積、沒被注意到的。**請利用所有工具找出來，但不要動手修改任何檔案**，直到完全確認沒有任何檔案、程式碼、指令、描述漂移之後才進行回報。找不到 10 處就誠實回報實際數量、MUST NOT 為湊數捏造。

**若本次為 plan 階段**（見開頭 {{TARGET_LABEL}} 的階段標註），change 的 tasks 已列明、僅因尚未 apply 而存在的落差 **MUST NOT 列為漂移**；只列 tasks 未涵蓋的缺口。略過某條時 SHALL 引用對應 `tasks.md` 的精確 task 編號、且該 task 的驗收文字須覆蓋同一檔案與同一契約內容；無法一一對應（task 過於寬泛、未指明該檔案或該契約）時 MUST NOT 略過、仍列為 finding。**未標註階段時視為非 plan 階段、不套用本排除**（fail 朝多報方向）。

**SHALL Read the listed files before listing drifts; do not respond from inference.**
列出的檔案 SHALL 用你的工具實際讀取後才能列漂移、不可靠 prompt 摘要腦補。

`SCAN_ROOTS` 是硬性資源邊界：只能在列出的絕對根目錄下讀取或搜尋。禁止 `find /`、`find C:\`、
`Get-ChildItem C:\ -Recurse`、從磁碟根開始的遞迴 glob，或任何未以 `SCAN_ROOTS` 限定的等價命令。
根目錄不存在、清單缺失或需要越界才能判斷時，回報 `incomplete-verification`／`PAUSE`，不要把空結果當成零漂移。

注意：要符合ponytail理念

User 額外關注：{{USER_FOCUS}}

漂移分兩類（**請在每條標註**，主代理會依此分流驗證）：
- `literal`：舊路徑、檔名、函式名寫死，grep 抓得到
- `contract`：契約 / 邏輯漂移，grep 抓不到、要讀邏輯才知不一致

每條給：`file / line（或區段）/ old_ref / why（這次哪個改動讓它過時、≥15 字）/ type / scope`（**全條目一律必填 `scope: current-change | unrelated | unknown`**）。scope 三值判定：`current-change`＝可鏈接至本次 change 敘事；`unrelated`＝違規成立但屬既有／他因；`unknown`＝違規成立但歸因證據不足——不得僅因未 commit 就判 `current-change`。

**固定加查一條（L14 孤兒引用）**：若專案存在 `.rsx/literature/`——本次改動中引用的論文（DOI / LIT-id）是否都有對應 LIT 卡（該目錄下 `LIT-*.md`）？缺卡的引用列為漂移（type: `contract`）。**專案無此目錄 → 本條直接跳過、不算漂移**（尚未跑過 `/sle:lit` 的專案沒有文獻庫是正常態）。同理：本次改動檔案中引用的 EXP-NN（**語境判斷是實質引用**、非機械 grep——排除舉例／反例等非引用語境；判斷提示：「基於 EXP-N」「EXP-N 顯示」「參考 EXP-N 結果」多為實質引用，「例如 EXP-N」「類似 EXP-N 的情況」需視上下文再判斷）是否都有實驗目錄（`.rsx/sle.lock` 的 `experiments_dir`，未設定時為專案根 `experiments/`）對應卡；**專案無此目錄 → 本項跳過**。

---

## 已讀證據（防偷懶）

清單最後 SHALL 加一段「已讀證據」、列 2-5 個你實際 Read 過的 `file:line`（非 prompt 內列出的、是你工具讀的）。

---

## Change Context

{{REVIEW_INPUT}}
