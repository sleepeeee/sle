# 整合候選接手清單（額度用完時中斷）

整合分支 redesign/autonomous-explore-integration，HEAD 以 `git rev-parse` 為準（寫此檔時基於 7095109d20f1dccdddf7de535dcf6dc16a2050fb）。

已有證據：
- 宿主實測：redesign-evidence/integration/host/（Claude 通過；Codex 按名派工兩次失敗，fallback 未證實）。
- 基準／GPT／Claude 三版 × P1–P3 實跑（9 次，n=1）：發現 GPT／Claude 候選對「使用者點名要查的外部事實」用背景知識代答（基準版有查）→ 已在整合版 explore 補強（7095109）。實跑原檔在 scratchpad `runs/`，尚未複製進 repo。

不可信、必須重跑：
- integ-P1..P4、base/gpt/claude-P4、rp-*（歷史案例重放）：這批在額度緊繃時啟動，integ-P2/P3/P4 回報 1 回合、exit=1，P4 三版的統計數字互相雷同，原因未確認。不要引用，重跑。

待辦：整合版 P1–P4 重跑並比對派工；歷史案例 A–D 首段重放；council 首次自檢失敗（Windows 暫存目錄清理被占用，重現不了）；最終 SHA 重跑全套自檢；寫交付報告（十五項決策對應、兩版取捨）。
未做：合併 main、發布、安裝到正式宿主，均未動。
