---
name: muse
description: 借兩個異質模型的腦袋想同一題：早喊拆問題挑假設、晚喊補替代路徑與盲區。/sle:explore 第 5 動作固定跑一次；其餘時候卡關、想確認方向有沒有更好走法時也可以喊。產出當線索、不出 verdict、不擋流程。
---

# sle / muse — 發想

借兩個不同來源的 AI 換角度想同一題。早喊（還模糊時）拆問題、挑假設；晚喊（已有方案時）補替代路和盲區。`/sle:explore` 第 5 動作固定跑一次，其他時候卡關也可以喊。它跟 `/sle:review` 不同：不下判決、不擋流程。

## 原則

1. **找兩個不同來源的 AI，不找自己。** 同源的模型盲點一樣，換不到角度。臂的選法依 `council-arm-routing`：Claude 開車用 codex＋gemini，Codex 開車把 codex 換成 claude（誰在開車的判斷見 council.md）。
2. **它們只聊天，不動檔案。** 工單裡寫明；結果只當線索，不直接寫進任何決策文件。
3. **想法和事實分開。** 點子交給使用者參考；它們提到的具體事實（某工具能做、某論文說過）另列「待驗證」並附驗證方法，沒驗證不進決策。驗證過、值得留的，照 explore 的寫卡規則寫 REF。
4. **不擋流程，誠實標品質。** 任一臂 exit ≥ 3 就照 council.md 的降級階梯補位；最後一句說明這次是雙臂、單臂降級，還是補位 subagent。
5. **呼叫與監看交給 council.md。** 怎麼等、看哪個 log、臂掛了怎麼補位，都照 [council.md](../about/references/council.md)，這裡不重抄。

## 怎麼做

1. 告訴使用者要召各席（兩個 CLI 臂，加上政策開啟的網頁席位；先跑 `python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_policy.py dispatch-plan --stage muse --host <claude|codex|gemini|agy> --cwd <cwd>`；要花額度和時間）。
2. 濃縮兩格：`{{PROBLEM_AND_GOAL}}` 一句話講想解決什麼、目的是什麼；`{{CURRENT_THINKING}}` 講卡在哪或目前的方案——早喊凸顯困境與沒被質疑的假設，晚喊保留方案的核心特徵。整份不超過 14000 字（gemini 臂的命令列上限是 16000）。
3. 填進 [`prompts/muse.md`](../../prompts/muse.md)，寫到 `<cwd>/.rsx/run/tmp/muse-prompt.md`。
4. 只對 `dispatch-plan` 的 `cli` 表內的臂（已排除政策關閉與主駕駛同源者；Codex 開車時 `codex` 換成 `claude`）同時在背景跑；`council.py` 也會拒絕被政策關掉的臂（exit 2、`[POLICY-DENIED]`）：

   > 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換）：plugin 根＝本 SKILL.md 所在目錄的上上層（本機即 `C:/sle`）；MUST NOT 把含未替換變數的命令原樣丟進 shell，先組出絕對路徑再執行。

   ```
   python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --arm codex  --prompt-file <cwd>/.rsx/run/tmp/muse-prompt.md --cwd <cwd> --command muse --policy-host <目前宿主> --difficulty <easy|normal|hard>
   python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --arm gemini --prompt-file <cwd>/.rsx/run/tmp/muse-prompt.md --cwd <cwd> --command muse --policy-host <目前宿主> --difficulty <easy|normal|hard>
   ```

   先判斷難度再派（準則與額度政策只在 [council.md](../about/references/council.md)「選難度」一節），帶 `--difficulty easy|normal|hard`；`council.py` 自己依額度套 saver，不必先跑 `--quota`、不必記門檻。gemini 臂撞額度牆時 `council.py` 會自動換下一個額度群組的模型（不含 gpt；現在後備只剩 claude 家族＝同源席位，回報須標明（Codex 開車時為雙席同源）），不必手動，也不要因此改派子代理。
   `--command muse` 讓 council.py 自動放寬審查專用的檢查；進度看 `live.muse.<arm>.log`。結果讀背景任務的輸出，被截斷時讀 `.rsx/run/council/log.<arm>.jsonl` 最新一筆 `command=="muse"` 的 `trace_path`。
   網頁席位依政策召（`dispatch-plan --stage muse` 的 `web`；一般派 ChatGPT，資源不足才納入 Gemini Web；一律新對話、不接續）：`web_seat.py <seat> dispatch --policy-stage muse --policy-host <目前宿主> --command muse`（Gemini Web 在 muse 為 `fallback` 時另帶 `--policy-run-id <本輪 run-id>`，資源觀測才綁得上本輪），流程與降級只在 [council.md](../about/references/council.md)「網頁席位」一節；它的假說與替代方案一樣只當線索，事實另列待驗證。
5. 把各席的角度分成「想法」與「待驗證的事實」攤給使用者，最後一句標明視角完整度。
