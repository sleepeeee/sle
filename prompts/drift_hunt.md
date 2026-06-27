<!--
sle 漂移獵人 prompt
精神 / 句式承襲 SRSX L-009（user 2026-06-27 設計、v6、dogfood 4x recall）。
council.py 餵入；雙臂並行（codex + gemini）或單臂、由主代理依 --arm 配置決定。
3 placeholder：{{TARGET_LABEL}} / {{USER_FOCUS}} / {{REVIEW_INPUT}}
-->

# 漂移獵人

欸，我們這次改動 **{{TARGET_LABEL}}** 完成之後，**至少有 10 處漂移**——也包含過去累積、沒被注意到的。**請利用所有工具找出來，但不要動手修改任何檔案**。

User 額外關注：{{USER_FOCUS}}

漂移分兩類（**請在每條標註**，主代理會依此分流驗證）：
- `literal`：舊路徑、檔名、函式名寫死，grep 抓得到
- `contract`：契約 / 邏輯漂移，grep 抓不到、要讀邏輯才知不一致

每條給：`file / line（或區段）/ old_ref / why（這次哪個改動讓它過時、≥15 字）/ type`。

寧多報、找不到 10 條就誠實說「我只找到 N」——別湊數。主代理事後會驗證刷掉造假。

---

## Change Context

{{REVIEW_INPUT}}
