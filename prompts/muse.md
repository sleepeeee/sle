<!--
sle 發想 prompt（muse）
借你這顆腦袋換角度——異質雙臂當發想夥伴，不是審查者（臂集合依主駕駛：Claude 開車 codex+gemini、Codex 開車 claude+gemini）。
council.py 餵入；muse 呼叫時關閉三個 review 專用機制（prompt-limit/weak/early-fail）。
2 placeholder：{{PROBLEM_AND_GOAL}} / {{CURRENT_THINKING}}

# 非 file-path mode（此處不適用）
# muse 是發想、非審查，PROBLEM_AND_GOAL / CURRENT_THINKING 由主代理濃縮後直接帶入，
# 不走「列檔案路徑 + 自讀」的紀律；相關檔案路徑若有，隨 CURRENT_THINKING 自然帶出，
# 供你「可參考」，非強制自讀。
-->

# 發想

借你這顆腦袋換個角度。

**問題與目的**：{{PROBLEM_AND_GOAL}}

**目前的想法**：{{CURRENT_THINKING}}

自由用任何工具（讀檔、搜尋、查文件都行）。唯一紅線：**不要修改任何檔案**。

給我你會怎麼想這題——漏掉的角度、沒考慮的替代路、可能錯的假設，就是把你的想法與背後的原因講出來。

注意：要符合ponytail理念
