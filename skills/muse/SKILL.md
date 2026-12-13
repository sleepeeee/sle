---
name: muse
description: 借兩個異質模型的腦袋想同一題：早喊拆問題挑假設、晚喊補替代路徑與盲區。/sle:explore 只在有競爭方向、且多一個異質視角值得其成本時才叫；卡關、想確認方向有沒有更好走法時也可以喊。產出當線索、不出 verdict、不擋流程。
---

# sle / muse — 發想

借兩個不同來源的 AI 換角度想同一題。早喊（還模糊時）拆問題、挑假設；晚喊（已有方案時）補替代路和盲區。`/sle:explore` 只在有競爭方向、且多一個異質視角值得其成本時才叫（會花額度與時間，單點查證或方向已清楚就不叫），其他時候卡關也可以喊；研究 goal 第一關的 muse 規則照 `sle:research-run`，不受此影響。它跟 `/sle:review` 不同：不下判決、不擋流程。

Trust 新研究三關依[研究派席](../research-run/references/research-seats.md)。先給同版中立問題與限制，請各席提出其他解釋和區分方法。略過下方一般範本與派發指令。

## 原則

1. **找兩個不同來源的 AI，不找自己。** 同源的模型盲點一樣，換不到角度。臂的選法依 `council-arm-routing`：Claude 開車用 codex＋gemini，Codex 開車把 codex 換成 claude（誰在開車的判斷見 council.md）。
2. **它們只聊天，不動檔案。** 工單裡寫明；結果只當線索，不直接寫進任何決策文件。
3. **想法和事實分開。** 點子交給使用者參考；它們提到的具體事實（某工具能做、某論文說過）另列「待驗證」並附驗證方法，沒驗證不進決策。驗證過、值得留的，照 explore 的寫卡規則寫 REF。
4. **不擋流程，誠實標品質。** 任一臂 exit ≥ 3 就照 council.md「降級階梯」補位；最後一句說明這次是雙臂、單臂降級，還是補位 subagent。
5. **呼叫與監看交給 council.md。** 派發照 [council.md](../about/references/council.md)「派發卡」（muse 與 review 的差別見卡第 9 點），臂掛了怎麼補位看「降級階梯」，掛住或看不到進度看 [council-triage.md](../about/references/council-triage.md)，這裡不重抄。

## 怎麼做

1. 告訴使用者要召各席（兩個 CLI 臂，加上政策開啟的網頁席位；`dispatch-plan --stage muse` 照派發卡；要花額度和時間）。
2. 濃縮兩格：`{{PROBLEM_AND_GOAL}}` 一句話講想解決什麼、目的是什麼；`{{CURRENT_THINKING}}` 講卡在哪或目前的方案——早喊凸顯困境與沒被質疑的假設，晚喊保留方案的核心特徵。整份不超過 14000 字（gemini 臂的命令列上限是 16000）。
3. 填進 [`prompts/muse.md`](../../prompts/muse.md)，寫到 `<cwd>/.rsx/run/tmp/muse-prompt.md`。
4. 只對 `dispatch-plan` 的 `cli` 表內的臂（已排除政策關閉與主駕駛同源者；Codex 開車時 `codex` 換成 `claude`）同時在背景跑；`council.py` 也會拒絕被政策關掉的臂（exit 2、`[POLICY-DENIED]`）：

   `${CLAUDE_PLUGIN_ROOT}` 字面未替換時照派發卡第 8 點先組出絕對路徑。

   ```
   python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --arm codex  --prompt-file <cwd>/.rsx/run/tmp/muse-prompt.md --cwd <cwd> --command muse --policy-host <目前宿主> --policy-run-id <本輪 run-id> --difficulty <easy|normal|hard>
   python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --arm gemini --prompt-file <cwd>/.rsx/run/tmp/muse-prompt.md --cwd <cwd> --command muse --policy-host <目前宿主> --policy-run-id <本輪 run-id> --difficulty <easy|normal|hard>
   ```

   先判斷難度再派，帶 `--difficulty easy|normal|hard`（準則、額度政策、撞額度牆的處置與同源揭露只在 [council.md](../about/references/council.md)「選難度」「撞額度牆時的處置」；不要因此改派子代理）。
   `--command muse` 讓 council.py 自動放寬審查專用的檢查；進度看 `live.muse.<arm>.log`。結果讀背景任務的輸出，被截斷時讀 `.rsx/run/council/log.<arm>.jsonl` 最新一筆 `command=="muse"` 的 `trace_path`。
   網頁席位依政策召（`dispatch-plan --stage muse` 的 `web`；一般派 ChatGPT，ChatGPT 不可用才改派 Gemini Web；一律新對話、不接續）：`web_seat.py <seat> dispatch --policy-stage muse --policy-host <目前宿主> --command muse`（已建鎖的輪次一律另帶 `--policy-run-id <本輪 run-id>`，送出前的硬煞車檢查才讀得到本輪事件），流程與降級只在 [council.md](../about/references/council.md)「網頁席位」一節；它的假說與替代方案一樣只當線索，事實另列待驗證。
5. 把各席的角度分成「想法」與「待驗證的事實」攤給使用者，最後一句標明視角完整度。
