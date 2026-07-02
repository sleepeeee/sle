<!--
sle 漂移獵人 prompt
精神 / 句式承襲 SRSX L-009（user 2026-06-27 設計、v6、dogfood 4x recall）。
council.py 餵入；雙臂並行（codex + gemini）或單臂、由主代理依 --arm 配置決定。
3 placeholder：{{TARGET_LABEL}} / {{USER_FOCUS}} / {{REVIEW_INPUT}}

# file-path mode（switch-review-to-file-path-mode 2026-06-29）
# REVIEW_INPUT SHALL 為「檔案絕對路徑清單 + 改動摘要（≤300 字）+ focus」、
# MUST NOT 為 proposal / spec / diff 全文。drift hunter 是 agentic CLI、自讀檔。
-->

# 漂移獵人

欸，我們這次改動 **{{TARGET_LABEL}}** 完成之後，**至少有 10 處以上漂移或需要更新**——也包含過去累積、沒被注意到的。**請利用所有工具找出來，但不要動手修改任何檔案**。

**SHALL Read the listed files before listing drifts; do not respond from inference.**
列出的檔案 SHALL 用你的工具實際讀取後才能列漂移、不可靠 prompt 摘要腦補。

注意：要符合ponytail理念

User 額外關注：{{USER_FOCUS}}

漂移分兩類（**請在每條標註**，主代理會依此分流驗證）：
- `literal`：舊路徑、檔名、函式名寫死，grep 抓得到
- `contract`：契約 / 邏輯漂移，grep 抓不到、要讀邏輯才知不一致

每條給：`file / line（或區段）/ old_ref / why（這次哪個改動讓它過時、≥15 字）/ type`。

**固定加查一條（L14 孤兒引用）**：若專案存在 `.rsx/literature/`——本次改動中引用的論文（DOI / LIT-id）是否都有對應 LIT 卡（該目錄下 `LIT-*.md`）？缺卡的引用列為漂移（type: `contract`）。**專案無此目錄 → 本條直接跳過、不算漂移**（尚未跑過 `/sle:lit` 的專案沒有文獻庫是正常態）。同理：本次改動檔案中引用的 EXP-NN（**語境判斷是實質引用**、非機械 grep——排除舉例／反例等非引用語境；判斷提示：「基於 EXP-N」「EXP-N 顯示」「參考 EXP-N 結果」多為實質引用，「例如 EXP-N」「類似 EXP-N 的情況」需視上下文再判斷）是否都有 `experiments/` 對應卡；**專案無 `experiments/` 目錄 → 本項跳過**。

---

## 已讀證據（防偷懶、switch-review-to-file-path-mode v2 共識）

清單最後 SHALL 加一段「已讀證據」、列 2-5 個你實際 Read 過的 `file:line`（非 prompt 內列出的、是你工具讀的）。

---

## Change Context

{{REVIEW_INPUT}}
