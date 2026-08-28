---
name: muse
description: 借兩個異質模型的腦袋想同一題：早喊拆問題挑假設、晚喊補替代路徑與盲區。/sle:explore 第 5 動作固定跑一次；其餘時候卡關、想確認方向有沒有更好走法時也可以喊。產出當線索、不出 verdict、不擋流程。
---

# sle / muse — 發想（非阻擋、非 verdict）

> 跟 `/sle:review`（批判、出 verdict、擋放行）不同：muse 是 **brainstorm**——借異質模型的腦袋換角度，
> 產出當線索、user 過濾，不擋任何流程。`/sle:explore` 第 5 動作固定跑一次（拍板前），其他階段隨時可獨立呼叫。
> 一個 skill 兩用法（靠喊的時機自分）：**早喊**＝思考還模糊、拆問題挑假設；
> **晚喊**＝已有方案、補漏的替代路 / 盲區。哲學：ponytail、繁中溝通、識別符英文。

> **動手前告知**：muse 為重成本動作（雙臂 CLI 呼叫），發起前 SHALL 一句話告知 user 即將召雙臂。

## 0. 主駕駛偵測 → 臂集合（依 `council-arm-routing` spec，防自審）

召臂前 SHALL 先偵測主駕駛、據此決定臂集合，**MUST NOT 召與主駕駛同源的臂**（防自審）——臂集合與降級補位依 `council-arm-routing` spec（單一 SSOT，此處不重述臂集合字串）。

> **偵測用確切變數 `CLAUDECODE`**（Claude Code 設 `=1`、Codex 環境無此變數）——MUST NOT 用 `CLAUDE_CODE_*` 前綴鬆散匹配判「Claude 開車」（Codex 環境本身也帶 `CLAUDE_CODE_*` 變數、前綴匹配會誤判、Codex 側實測確認）。
>
> 下方 step 3 code block 的臂名 `codex`/`gemini` 為 **Claude 開車預設寫法**；**Codex 開車時 `codex` 位一律換成 claude 臂**（`--arm claude … --timeout 180`——claude json 非串流、180s 短兜底、無 live log；muse 既有的 `--prompt-limit 0 --min-chars 0 --early-fail-s 0 --command muse` 照帶，claude 臂本就不套早夭、`--early-fail-s 0` 無害對齊），`gemini` 位不變。

## 1. 主代理濃縮 → 兩個 placeholder

- `{{PROBLEM_AND_GOAL}}`：一句話大局——現在想解決什麼、目的是什麼。
- `{{CURRENT_THINKING}}`：現在卡在哪 / 目前的方案。**內容自然帶場景**（早喊凸顯困境與未質疑的假設、
  晚喊完整保留方案核心特徵），不加 mode 標籤（守 `prompts/muse.md` 極簡定案）。
  可帶**相關檔案絕對路徑**供雙臂參考錨定（對話提及過的路徑 / `git status` 未 commit 的檔，上限約 5 個，
  非強制自讀）。
- **長度**：`CURRENT_THINKING` 先濃縮過再帶入。整份 prompt 上限 14000 字元，比 council.py 對 gemini 臂的 16000 預檢再留一段餘裕；那個預檢不是模型讀不下，是 gemini 臂把整份 prompt 當命令列參數傳、撞作業系統的命令列長度限制。
> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換，如 Codex 環境）：plugin 根 = 本 SKILL.md 所在目錄的上上層（`<plugin根>/skills/<name>/SKILL.md`）；本機安裝下即 `C:/sle`（分發到他機時以實際安裝根為準）。MUST NOT 把含未替換變數的命令原樣丟進 shell——先組出絕對路徑再執行。

- 替換進 `${CLAUDE_PLUGIN_ROOT}/prompts/muse.md`，寫入 `<cwd>/.rsx/run/tmp/muse-prompt.md`。寫出後量一次字元數；超過 14000 就把 `CURRENT_THINKING` 再濃縮、重寫此檔，再往下走。


## 2. 不改檔紅線機械化

呼叫前：`git status --porcelain=v1`（cwd = 目標專案）記一份快照（排除 `.rsx/run/`）。

## 3. 雙臂呼叫（複用 council.py、顯式關三機制）

同訊息發 2 個 Bash tool call，各 `run_in_background=True`：

```
python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --arm codex  --prompt-file <cwd>/.rsx/run/tmp/muse-prompt.md --cwd <cwd> --prompt-limit 0 --min-chars 0 --early-fail-s 0 --command muse
python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --arm gemini --prompt-file <cwd>/.rsx/run/tmp/muse-prompt.md --cwd <cwd> --prompt-limit 0 --min-chars 0 --early-fail-s 0 --command muse
```

不再顯式傳 `--timeout`，落回 council.py argparse 的 1200 秒預設——閒置 watchdog（`SLE_IDLE_TIMEOUT_S`，預設 600）才是有效閘門，硬上限只當防跑飛的最後一道。若使用者明確把 Codex 臂固定到慢模型，可用 `SLE_CODEX_TIMEOUT_S` 只拉高 Codex 臂硬上限，不影響 gemini/claude。未 pin 時 Codex 臂按兩級階梯自動重試——第一級**不指定模型**（沿用 `~/.codex/config.toml` 當下的 `model` 與 `model_reasoning_effort`，log 與 `LADDER-SUMMARY` 記成 `model=(default)`）→ 第二級 Terra/high（`council.py` 的 `DEFAULT_MODEL_LADDER`，2026-08-22 起；在此之前才是硬編 Luna/high）——兩級共用一個硬上限；剩餘預算低於 `SLE_CODEX_MIN_RUNG_S`（預設 60 秒）時提早結束而非硬撐開新的一級。

**監看**：兩臂唯一的 mid-run 觀察窗口是 live log，不是 council.py 的 stdout。muse 顯式傳 `--command muse`，所以檔名帶前綴：

```bash
tail -f "<cwd>/.rsx/run/council/live.muse.codex.log"
tail -f "<cwd>/.rsx/run/council/live.muse.gemini.log"
```

上面兩個背景 council 指令 **MUST NOT 接 `| tail -N`**——`tail` 要吃完全部輸入才吐，會讓被監看的輸出檔全程 0 bytes、看起來像掛了。**輸出檔 0 bytes 而 live log 還在長 ＝ 沒掛。** Codex 開車時的 claude 臂非串流、無 live log，只有 180 秒 `--timeout` 兜底。派工前跑 `env | grep ^SLE_ | sort` 確認有沒有覆寫在改行為（`SLE_CODEX_TIMEOUT_S` 非 0 會取代呼叫端的 `--timeout`，不會警告）。

`TaskOutput(block=true)` 收尾等兩臂完成（同 review/drift-hunt 紀律）。

- 拿發想成果：讀 `TaskOutput` stdout 為主；顯示層截斷時讀 `.rsx/run/council/log.<arm>.jsonl`
  最新一筆（`command=="muse"`）的 `trace_path` 是穩健 fallback。
- 任一臂 exit ≥ 3 → 照降級階梯維持席位數量：一臂掛派一個補位 subagent 補該席位（優先 `Agent(subagent_type="verifier")`，該角色不可用則 `Agent(subagent_type="general-purpose", model="sonnet")`——一律顯式帶 `model`，不依賴預設繼承主代理當下的模型；**權限與職責等同外部臂，結果就是該席位的結果，不標記為次等**）、兩臂都掛派兩個獨立補位 subagent，不縮成單一視角；Codex 開車沒有 subagent 構造，雙 CLI 均失效即 fail-safe `PAUSE`、不假裝雙視角。完整階梯、九條失敗分診表與健康探針分流準則見 [../about/references/council.md](../about/references/council.md)。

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

- 把雙臂角度（idea + 待驗證 fact-claim）攤給 user，一句話標明視角完整度（雙臂 / 單臂降級 / 全降級補位 subagent）。
- 不擋任何流程（非 review/drift-hunt，ship 收尾不檢查 muse 產出）。
