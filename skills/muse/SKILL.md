---
name: muse
description: 卡關、需要異質視角時可主動召（召雙臂前告知成本）— 發想夥伴，補角度不出 verdict
---

# sle / muse — 發想（非守門、非 verdict）

> 跟 `/sle:review`（批判、出 verdict、擋放行）不同：muse 是 **brainstorm**——借異質模型的腦袋換角度，
> 產出當線索、user 過濾，不擋任何流程。純手動、獨立可呼叫，任何階段都能喊。
> 一個 skill 兩用法（靠喊的時機自分）：**早喊**＝思考還模糊、拆問題挑假設；
> **晚喊**＝已有方案、補漏的替代路 / 盲區。哲學：ponytail、繁中溝通、識別符英文。

> **動手前告知**：muse 為重成本動作（雙臂 CLI 呼叫），發起前 SHALL 一句話告知 user 即將召雙臂。

## 0. 主駕駛偵測 → 臂集合（依 `council-arm-routing` spec，防自審）

召臂前 SHALL 先偵測主駕駛、據此決定臂集合，**MUST NOT 召與主駕駛同源的臂**（防自審）。三態（單一 SSOT = `council-arm-routing` spec，此處不重述臂集合字串）：

| 主駕駛偵測 | 臂集合 | 降級補位 |
|---|---|---|
| 有 `CLAUDECODE` env（Claude Code 開車） | **codex ‖ gemini** | 任一臂 exit ≥ 3 補 1 個 `Agent(subagent_type="Explore")`（Claude 專屬構造）、誠實標明視角減少 |
| 無 `CLAUDECODE` 且確認 Codex（有 `CODEX_THREAD_ID` env、`CODEX_MANAGED_*` 佐證） | **claude ‖ gemini** | **無 Explore 構造**、單臂降級或雙 CLI 均失效則 fail-safe `PAUSE`、不假裝雙視角 |
| 兩者都不確認（CI / 純 shell / 其他 harness） | — | **fail loud**、要求 user 顯式指定臂，MUST NOT 靜默當 Codex |

> **偵測用確切變數 `CLAUDECODE`**（Claude Code 設 `=1`、Codex 環境無此變數）——MUST NOT 用 `CLAUDE_CODE_*` 前綴鬆散匹配判「Claude 開車」（Codex 環境本身也帶 `CLAUDE_CODE_*` 變數、前綴匹配會誤判、Codex 側實測確認）。
>
> 下方 step 3 code block 的臂名 `codex`/`gemini` 為 **Claude 開車預設寫法**；**Codex 開車時 `codex` 位一律換成 claude 臂**（`--arm claude … --timeout 180`——claude json 非串流、180s 短兜底、無 live log；muse 既有的 `--prompt-limit 0 --min-chars 0 --early-fail-s 0 --command muse` 照帶，claude 臂本就不套早夭、`--early-fail-s 0` 無害對齊），`gemini` 位不變。

## 1. 主代理濃縮 → 兩個 placeholder

- `{{PROBLEM_AND_GOAL}}`：一句話大局——現在想解決什麼、目的是什麼。
- `{{CURRENT_THINKING}}`：現在卡在哪 / 目前的方案。**內容自然帶場景**（早喊凸顯困境與未質疑的假設、
  晚喊完整保留方案核心特徵），不加 mode 標籤（守 `prompts/muse.md` 極簡定案）。
  可帶**相關檔案絕對路徑**供雙臂參考錨定（對話提及過的路徑 / `git status` 未 commit 的檔，上限約 5 個，
  非強制自讀）。
- **動態尾部截斷**：先算模板 + `PROBLEM_AND_GOAL` + 檔案路徑的長度，餘額 = `max(0, 14000 − 該長度)`
  （**SHALL 用 `max(0, ...)` 夾下限**——若模板開銷本身就 ≥ 14000，餘額算出負數時
  `[-餘額:]` 在切片語意上會變成從正索引往後取、等於「幾乎不截斷」，反而讓總 prompt 大幅超出 gemini
  16k 物理上限、被 council.py 預檢擋下 `_ArmUnavailable`、直接癱瘓 muse）；留 2000 buffer 防 Windows
  argv 膨脹、對齊 gemini 16k 物理上限。`CURRENT_THINKING` 取 `[-餘額:]`（餘額 > 0 時，尾部對齊到最近的
  換行）——保留**最新**思考，不是最前面；餘額 == 0 → `CURRENT_THINKING` 直接留空字串（極端情況下模板 +
  路徑本身已逼近上限，寧可犧牲 thinking 內容也不讓呼叫直接失敗）。**餘額 == 0 時 SHALL 顯式判斷、不可
  直接套用 `[-餘額:]` 切片公式**（`[-0:]` 在 Python 語意上等於全文、非空字串，是切片陷阱，需獨立分支
  處理）。
> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換，如 Codex 環境）：plugin 根 = 本 SKILL.md 所在目錄的上上層（`<plugin根>/skills/<name>/SKILL.md`）；本機安裝下即 `C:/sle`（分發到他機時以實際安裝根為準）。MUST NOT 把含未替換變數的命令原樣丟進 shell——先組出絕對路徑再執行。

- 替換進 `${CLAUDE_PLUGIN_ROOT}/prompts/muse.md`，寫入 `<cwd>/.rsx/run/tmp/muse-prompt.md`。


## 2. 不改檔紅線機械化

呼叫前：`git status --porcelain=v1`（cwd = 目標專案）記一份快照（排除 `.rsx/run/`）。

## 3. 雙臂呼叫（複用 council.py、顯式關三機制）

同訊息發 2 個 Bash tool call，各 `run_in_background=True`：

```
python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --arm codex  --prompt-file <cwd>/.rsx/run/tmp/muse-prompt.md --cwd <cwd> --prompt-limit 0 --min-chars 0 --early-fail-s 0 --timeout 300 --command muse
python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --arm gemini --prompt-file <cwd>/.rsx/run/tmp/muse-prompt.md --cwd <cwd> --prompt-limit 0 --min-chars 0 --early-fail-s 0 --timeout 300 --command muse
```

`TaskOutput(block=true)` 收尾等兩臂完成（同 review/drift-hunt 紀律）。

- 拿發想成果：讀 `TaskOutput` stdout 為主；Windows ConPTY 偶有截斷風險時，`.rsx/run/council/log.<arm>.jsonl`
  最新一筆（`command=="muse"`）的 `trace_path` 是穩健 fallback。
- 任一臂 exit ≥ 3 → **降級補位依主駕駛**（見 §0）：**Claude 開車**補 1 個 `Agent(subagent_type="Explore")`、誠實標明視角減少；**Codex 開車無 Explore 構造** → 單臂降級或雙 CLI 均失效則 fail-safe `PAUSE`、不假裝雙視角。

呼叫後再跑一次 `git status --porcelain=v1`（排除 `.rsx/run/`），與呼叫前快照比對：出現新增/修改路徑
→ **fail loud 列出路徑、不蒸餾輸出**（gemini 臂 `--dangerously-skip-permissions` 物理能改檔，
prompt 約束非 adversary-proof）。

## 4. 產出蒸餾（分 idea / fact-claim）

雙臂角度分兩類呈現：

- **idea**：發想線索，交還 user 參考，MUST NOT 自動寫入 proposal/decision/REF。
- **fact-claim**（含 idea 依賴的具體事實假設）：獨立「待驗證」段列出，每條附建議驗證命令
  （`grep`/Read）；未經驗證 MUST NOT 進決策資產。

不寫入任何決策資產（runtime trace 仍留 `.rsx/run/council/`、可 `SLE_COUNCIL_TRACE=0` 關）；
真的浮出的洞見，走既有 `.rsx/knowledge/` REF offer 流程。

## 出口

- 把雙臂角度（idea + 待驗證 fact-claim）攤給 user，一句話標明視角完整度（雙臂 / 單臂降級 / 全降級 Explore）。
- 不擋任何流程、不寫 guard event（非 review/drift-hunt，ship commit gate 不查 muse）。
