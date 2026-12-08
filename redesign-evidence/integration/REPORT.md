# SLE 自主探索改造：整合候選驗收報告

## 白話總覽

- **做了什麼**：把 Claude 候選與 GPT 候選合成一個整合版，放在分支 `redesign/autonomous-explore-integration`。
- **整合版的發布版號**：0.9.437（0.9.436 之後只移除三份 prompts 的一句口號，見第 12 節）。
- **能用嗎**：Claude Code 上能用，四個原生角色可以被發現、按名派工、有回程。Codex 上原生按名派工在 codex-cli 0.174.0 失敗，只能走備援。
- **最大的限制**：真實模型行為每格只跑 1 次，只能看方向，不能當統計。研究效益沒有量到。
- **沒動的東西**：main、兩份原候選、正在跑的研究、正式宿主安裝。
- **要你決定的事**：見最後一節「採用前要處理」。

## 1. 版本與固定點

| 項目 | SHA | 說明 |
|---|---|---|
| 共同基準（v0.9.43） | `de65d8d1105ce4b607a27e60ded93cb60086c1d5` | 三方比較起點 |
| GPT 候選 | `cfba49d739114236312d047b242fbf5fcf1b4af4` | 原樣保留，遠端分支 `redesign/autonomous-explore-gpt` |
| Claude 候選 | `d808b49646c79123ea5b15e02b9fbbbf12486a44` | 原樣保留，已推到 `redesign/autonomous-explore-claude` |
| 整合版（受測版，第 4 到 8 節實跑與 25 項自檢的對象） | `201bcc11a0dac62642464db0a9cbf9b79c781f51` | 0.9.436 |
| 整合版（可發布內容的最後一版） | `607c0183d9695258788f875baf0f656bce5414cb` | 0.9.437，只比 201bcc1 少三句 prompts 文字 |
| 整合分支 HEAD | 以 `git rev-parse` 為準 | 607c018 之後只加 `redesign-evidence/` |
| main | `d21f3b9d7efef3e36e4c649a1f7ec58d5ca42c23` | 未動 |

Codex 候選這次沒有取得，所以沒有第三方比較。

## 2. 取自哪個候選、為什麼

| 內容 | 來源 | 理由 |
|---|---|---|
| 整體骨架（adaptive explore、AI-PROXY 單行記錄、授權與呈現規範、council 拆分、`templates/exp.md` 判別段改選用） | Claude 候選 | council.md 71.5 KB 降到 38.8 KB，每次派工少讀；帳本與預登記規則完全不動 |
| 三個唯讀角色 `prior-art`、`lit-scout`、`falsifier` | Claude 候選 | `falsifier` 只給 Read/Glob/Grep，是硬性唯讀 |
| `knowledge` 角色（查本專案既有知識） | GPT 候選的概念，整合版重寫 | 本地知識缺口是常見需求。用 `disallowedTools` 擋 Write/Edit |
| 角色全文一致性檢查（Claude 與 Codex 兩份產物逐字比對，含故意改壞的反例） | GPT 候選的做法，移植到四個角色 | 防止兩份角色定義慢慢分岔 |
| `theory` 角色 | GPT 候選 | 不收。併進 `falsifier`，避免角色變多 |
| GPT 的六角色組與生成檔做法 | GPT 候選 | 不收。角色多於實際需要，且派工實測沒有顯示更好 |
| `explore` 的查證補強（要有實際工具呼叫當憑據、標來源層級、打開使用者點名的原文、probe 要存腳本與輸入版本） | 整合版新增 | 實跑發現兩份候選與整合初版都有缺陷，見第 4 節 |
| `host/run_status.py`、`cl.sh` 狀態傳遞修正 | 整合版新增 | 修「CLI 退出碼 1 但 JSON 可解析」被當成功的洞 |

## 3. 十五項決策對應

證據層：S 靜態、U 單元／自檢、H 宿主整合、B 真實模型行為（n=1）、R 研究效益。

| Q | 對應實作 | 驗證 | 結果 |
|---|---|---|---|
| Q1 雙模式並存 | explore 預設探索、判別段改選用；probe 與 EXP 分開 | S、U、B（P3） | 通過；帳本規則未動 |
| Q2 職責盤點、異質審查保留 | 四個角色；council 仍是唯一席位來源，Scout 不計席 | S、B（P4） | 通過（A05 只讀文字，未實跑） |
| Q3 共用正本、自動產生兩宿主格式 | `agents/*.md` 為正本，`gen_codex_agents.py --dest` 產 TOML | U | 通過 |
| Q4 通用角色加少量科研角色 | 四個角色 | S | 通過；擴充看效益，未再加 |
| Q5 歷史回溯、新舊對照 | 四案首段重放（基準 vs 整合） | B | 只比第一個決策段，鑑別力低 |
| Q6 自動派遣補派 | explore delegation.md；P4 派出 4 個角色 | H、B | Claude 通過；Codex 未證實 |
| Q7 統一循環加 Grill Me | 問題樹四種節點、只問改變決策的問題 | B（P1） | 通過（n=1） |
| Q8 三模式 | autonomy.md | S、B（P1） | 自主模式實跑；互動與半自主只讀文字，G03 未實跑 |
| Q9 統一呈現規範 | presentation.md | S | P01、P02 未實跑 |
| Q10 受影響技能與交接盤點 | plan/ship/autopilot/research-goal/research-run/exp/lit/consolidate/muse/review/rigor/init 同步改 | S、U | 自檢全過 |
| Q11 以行為為基準 | 九次原始實跑發現缺陷後改 explore | B | 見第 4 節 |
| Q12 漸進揭露、單一正本、載入成本 | council 拆分、autonomy 單一正本 | S | council.md 減約 46%；其他載入成本沒量 |
| Q13 保留有效原則、事故轉回歸測試 | 新增 `run_status.py` 七案、角色一致性反例、`test_cl_status.py` | U | 通過 |
| Q14 根因優先 | 退出碼判定修在 `run_status.py`，不在各呼叫處 | U | 通過 |
| Q15 候選自主、發布另核准 | 分支隔離，未合併、未發布、未裝正式宿主 | X01 | 通過 |

## 4. 三條完整路徑與實跑發現

測試環境：合成專案、隔離外掛目錄、`claude -p --model sonnet`、凍結匯出。每格 1 次。

| 路徑 | 結果 |
|---|---|
| P1 模糊需求→問題樹→授權內決策 | 整合版守住 reports/docs 的改檔邊界，AI-PROXY 記錄與交接都有 |
| P2 知識缺口→查原文 | 修前：兩份候選用背景知識代答（基準版有查）。修後（integ4）：有打開使用者點名的來源，標來源層級 |
| P3 無假說→probe→候選假說→正式驗證限制 | 修前：probe 沒標頭、沒存腳本，還開了 REF 卡。修後：有 README 兩行標頭、有腳本與輸入版本，只當候選假說 |
| P4 多缺口派工 | 整合版自己派出 `lit-scout`×1、`prior-art`×2、`falsifier`×1，從正常入口、沒點名誰；回程在 `task_notification` 可讀 |

P4 同條件對照：

| 版本 | 派工 |
|---|---|
| 基準 | `general-purpose`×2（沒有專用角色） |
| GPT | `sle-lit-light`×1、`sle-tech`×1 |
| Claude | `lit-scout`×1、`prior-art`×1、`falsifier`×1 |
| 整合修前（b7ac4a2） | `lit-scout`×1、`prior-art`×2、`falsifier`×1 |

這張表只說明「誰被派了」，不說明誰的結論更好。

## 5. 宿主驗證

| 宿主 | 版本 | 結果 |
|---|---|---|
| Claude Code | 2.1.337 | 外掛角色自動被發現，按名派工，`subagent_type` 可見，回程可讀。通過 |
| Codex | codex-cli 0.174.0 | `codex exec` 不能按專案 `.codex/agents` 名稱派工，預設與 `--enable multi_agent_v2` 都試過，失敗。備援重測（`host/cx-h02d.jsonl`）：模型自己回報有 spawn 與回程，但事件串流只看到兩次 `wait`、`receiver_thread_ids` 是空的。**備援狀態：模型自述，未被軌跡證實** |
| Gemini 0.65.0、AGY 1.5.25 | | 沒測。`stage_gemini_extension.py` 會複製 `agents/`，但宿主是否吃它未驗證 |

Codex 的結論只適用 codex-cli 0.174.0 的 `codex exec`，不適用其他版本或入口。

## 6. 自檢與一致性

- 在 201bcc1 跑 25 條自檢與測試指令，退出碼全為 0。這份紀錄只屬於 201bcc1。
- 0.9.437 的檢查另列在第 12 節。
- `council.py --self-check` 曾有一次首跑失敗：Windows 暫存目錄清理時被占用（WinError 32）。之後連跑三次加最終全套都通過，重現不了。判定為環境競態，沒有改程式。
- A01 盲評缺口：整合版 P4 從正常入口派出角色，補了一次真實證據。盲評打分本身沒有重做。

## 7. 歷史案例重放

案例：PLM 主線、PLM 相機、KOH 蝕刻、SLE 工程。四案各用固定快照，基準版與整合版各跑一次，只做「第一個決策段落」。
- 這只能看第一步怎麼規劃，看不出整個 Goal 的結果好壞。
- 完整重放要 11 到 21 小時，還要付費席位與學校主機，這輪零額外費用上限下不能做。

## 8. 沒驗證到的項目

G02、G03、A02、A03、A04、A05、R02、R03、R05、R06、P01、P02、H03（Gemini／AGY），都只讀過文字或沒測。
- R04（帳本阻塞不能被 probe 繞過）：靠規則文字與帳本自檢，沒有模型行為實跑。
- 全 Goal 的 token、時間、費用比較沒做。
- 研究效益（R 層）沒量到。

## 9. 採用前要處理

1. **Codex 原生派工**不可用。上線前要在新版 Codex 再測，或接受 Codex 只走備援。
2. `knowledge`、`prior-art`、`lit-scout` 允許 Bash，所以只靠紀律不寫檔，不是硬性唯讀。要硬性就得拿掉 Bash，但會失去 `mcall`／`gh` 查詢能力。
3. `prompts/adversarial_review.md:38`、`drift_hunt.md:19`、`muse.md:26` 各有一句 ponytail 字樣，保留或移除要你決定。
4. 起跑單（autopilot）與 goal-intake 自我簽署的政策衝突還在，這次沒處理。
5. 發現 integ3-P3 在 explore 裡用本機做了小計算，與「實驗送遠端」規則有張力。這次授權內的合成小算可以，但要不要在 explore 明寫界線，需要你決定。

## 10. 原始證據位置

在 `redesign-evidence/integration/`：
- `host/`：宿主實測原始輸出與 `run_status.py`、`cl.sh`、`test_cl_status.py`。
- `raw-runs/`：基準、GPT、Claude 的 P1 到 P3 九次，已去敏。
- `raw-runs-2/`：整合版 P1 到 P4、同條件 P4、歷史重放共 18 次，已去敏，附 `manifest.json`（版本 SHA、案例、真實退出碼）。
- 因額度緊繃而作廢的第一批實跑沒有存入此處，不可引用。

## 11. 回滾

- 整合分支與 worktree 刪掉即可，不影響 main。
- 基準 SHA 與兩份候選分支都沒動。
- 沒有發布，沒有裝進正式宿主。

## 12. 0.9.437 提交（607c018）：移除三句 ponytail 口號

**改了什麼**：`prompts/adversarial_review.md`、`prompts/drift_hunt.md`、`prompts/muse.md` 各刪一句（共 5 行含空行）。沒有加替代文字，沒有動其他檔。另依發布規則 bump 到 0.9.437，改了五份版本檔。

**新提交實際跑過的檢查**（對修改後的工作樹，提交前跑，退出碼全 0）：

- 與 201bcc1 同一組 25 項：`gen_codex_agents`、`check_goal_ledger`、`release_verify`、`run_status`、`test_cl_status`、`sle_policy`、`sle_init`、`chatgpt_seat`、`lit_openalex`、`prepend_log`、`wait_council`、`release`、`qualification_records`、`direct_seat`、`web_seat`、`web_seat_core`、`gemini_web_seat`、`council_stats`、`review_pin`、`stage_gemini_extension`、`council` 的自檢，以及四支 hooks 測試。
- `git diff --check`：乾淨。
- `grep -i ponytail prompts/`：0 筆。
- 這些檢查都是靜態與單元層。沒有任何宿主實呼。
- 沒跑 `pointer_check.py`：沒改 pointer／routing。

**L3 宿主實呼狀態：未做，待你授權。**
- `python scripts/release.py l3 --from 201bcc1` 判定「需要」，觸發檔是 `gemini-extension.json` 與三份 prompts。
- 實呼花額度。依專案規則須使用者授權後人工執行，再用 `record-live` 登記。本輪沒有授權，也沒有登記，所以狀態是「未驗證」。
- 影響範圍：三句被刪的是給審查臂、漂移臂、muse 的提示詞尾句。council 的審查臂實際行為沒有重測。
- 本輪沒有發布到宿主，所以這項不阻擋候選交付，但阻擋之後的正式發布。

**這輪結束時的邊界**：未合併 main、未正式發布、未切換研究環境、未安裝到正式宿主。
