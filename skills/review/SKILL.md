---
name: review
description: 對計畫或實作做異質對抗式審查；所有要求席位通過才可提前放行，供 plan 自動迴圈使用。
argument-hint: '[--arm {auto|codex|gemini|claude|<網頁席位名>|both}] [--prompt-limit N]'
---

# sle / review

請兩個不同來源的 AI 各自專門挑這次變更的毛病，有嚴重疑慮就擋住。自己的作業自己批看不到盲點，所以要外人；外人的立場是動搖信心，不是替變更背書。

## 中心思想

1. **不自審**：審查臂必須是主代理以外的兩個不同來源（依 `council-arm-routing` 選）。`auto`／`both` 是雙臂，主代理並行發兩個單臂 `council.py` 呼叫；`council.py` 本身沒有 `--arm both`，兩者同名不同義。
1a. **網頁席位（ChatGPT 等）由政策決定**：派不派、派哪種形態（單派 `review`／合併 `review+drift_hunt`）、是否接續同一對話，一律先跑 `python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_policy.py dispatch-plan --stage <plan|ship|review|drift_hunt|muse> --host <claude|codex|gemini|agy> --cwd <cwd>`（`--host` 填目前主駕駛，輸出已排除同源 CLI 臂以免自審），照輸出的 `web`／`cli`／`order`／`fallback`／`actions` 做，技能不自己判斷預設（政策入口與覆寫見 [policy.md](../about/references/policy.md)）。若 `actions[]` 含 `HOST_TOOL_PROBE`，先用 `sle_recovery.py execute` 記錄同 run intent，再由 host adapter 依 action 探測並回存 action ID 綁定的 receipt；執行 `finish-host-action` 對帳，接著用 `capability-observe --probe-receipt` 登記並重跑 `dispatch-plan`。沒有新鮮 receipt 且未明確宣告 unavailable 時執行列出的 probe，否則維持 `unknown`；明確 `--no-subagent-available` 優先停用 fallback 並回 `DECLARED_UNAVAILABLE`，不冒充新鮮 receipt。網頁席位入口 `web_seat.py`（派發前它會依同一份政策再檢查，不符回 `policy_denied`），派發、`outcome`、補證與降級只在 [council.md](../about/references/council.md)「第三席」一節，這裡不重抄、不點名 provider。它是追加席位、不是必要席（`council.seats.<seat>.required` 預設 false）；`dispatch-plan` 回的 `required:true` 席位失敗時回 `PAUSE`（`required-review-seats-unavailable`），不降級；`required:false`（預設）失敗走降級。出席時與其他席同等效力：Critical 一樣擋放行，失敗走降級、補位標明、不冒充；`verdicts` 多一列該席位名。延續同一對話（`--continue-from`）是延續審查，不是盲審，必須在回報標明。顯式指定單臂時不派網頁席位（`--arm <網頁席位名>` 例外：只派該席，做單席重審）。autopilot 呼叫照同一份政策。
1b. **依額度與難度選模型**：先判斷難度再派（準則與額度政策只在 [council.md](../about/references/council.md)「選難度」一節），帶 `--difficulty easy|normal|hard`；`council.py` 自己依額度套 saver，不必先跑 `--quota`、不必記門檻。gemini 自動換池的失敗處置見 [council.md](../about/references/council.md)，不可重派已嘗試且撞牆的群組；不帶 tier＝`normal`。
2. **讓審查者自己讀檔**：給絕對路徑清單、改動摘要與 focus，不貼全文；每席附 Critical／Major／Minor 與可查證 `file:line`（每個 Critical／Major 至少一個）與「整體」評分。不要求席位覆誦固定標題或 `Verdict:` 行，報告體例自由，主代理與腳本都不得因體例差異判該席未產出；**三值由主代理照該席「整體」評分歸類**：≥7 `PROCEED`、5–6 `CONDITIONAL`、<5 `FAIL`（評分缺失時讀「一句話理由」自己判並在回報標明是推斷）。要查該席有沒有真讀檔，抽一條 finding 自己 `grep -n` 回原文。
3. **任何席位的嚴重疑慮未解就不放行**：單臂 Critical 也擋（plan 累計三輪用完的例外照 plan「收斂時的風險分流」）；`COMPLETED` 只代表流程跑完，放行要看 `verdicts` 每一席。
4. **各席意見不同，把分歧攤給使用者**：不取平均、不挑比較寬鬆的那席。被 plan／ship 呼叫時，把分歧與整合判斷寫進回傳結果，由呼叫方決定怎麼處理。
5. **使用者顯式指定單臂而那臂壞了，直接報錯**：回 `status: PAUSE`、`pause_reason: required-review-seats-unavailable`，附該臂的 exit 與錯誤訊息，建議改用 `--arm auto`；不自動降級、不換人，指定就是信任那一臂。
6. **補位不冒充**：`auto`／`both` 時外部臂掛了：**若是額度牆，不原樣重跑**。Gemini 預設已自動嘗試允許的其他池；只有自動切換關閉或有尚未嘗試的其他池時，查 `--quota` 並依 [council.md](../about/references/council.md) 處置，不重試已撞牆的池；無可用候選就補位。Gemini 用 agy 的 `claude-*` 須標明同源（Claude 開車時與主駕駛同源；Codex 開車時另一席本為 claude 臂，雙席皆 Claude 家族，須標「雙席同源」、不宣稱異質雙臂），不可用 `gpt-*`。Codex／Claude 沒有同臂自動換池，額度牆依手冊補位。其他失敗先照手冊對該臂補跑一次真 CLI，仍失敗才派 subagent 補該席位（優先 `subagent_type="verifier"`，不可用則 `general-purpose` 並顯式帶 `model="sonnet"`）。回報中標明補位；不假造外部席位、不把補位說成原 CLI 成功、不寫未產生的 trace 路徑。

## 怎麼做

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換）：plugin 根＝本 SKILL.md 所在目錄的上上層（本機即 `C:/sle`）；MUST NOT 把含未替換變數的命令原樣丟進 shell，先組出絕對路徑再執行。

1. 先告知即將呼叫審查臂。建立 `{{TARGET_LABEL}}`、`{{USER_FOCUS}}`、`{{REVIEW_INPUT}}`；`REVIEW_INPUT` 必須列 `SCAN_ROOTS`（絕對路徑根目錄＋用途）、檔案絕對路徑、改動摘要與 focus，沒有 `SCAN_ROOTS` 不得派發；呼叫 council.py 時每個根用 `--scan-root <絕對目錄>` 傳（可重複，必給；另可帶 `--change <名> --round <N>` 供成本量測），prompt 內的 SCAN_ROOTS 文字不再被解析。審查臂只能在 `SCAN_ROOTS` 下讀取／搜尋，禁止全機掃描；根目錄缺失或需越界時回 `incomplete-verification`，由主代理補根目錄重派，不把空結果當沒問題。
2. 並行發要求席位（`council.py`、`web_seat.py dispatch`（及 `sle_policy.py dispatch-plan`）一律帶同一個 `--policy-run-id <本輪 run-id>`（本輪沒有鎖就先 `sle_policy.py lock --cwd <cwd> --run-id <change>-<階段>-<輪>`），讓整輪讀同一份鎖定政策；含政策開啟的網頁席位：先跑 `git-check --action push --purpose snapshot --cwd <被審專案>` 確認允許，head 已 commit 並 push 後再 `web_seat.py <seat> dispatch --policy-stage <階段> --policy-host <目前宿主>`，見 council.md。CLI 呼叫也帶 `council.py --policy-host <目前宿主>`；required Web 政策用它排除主駕駛同源 CLI，並與 run-bound 資源觀測共用一個停止決策。`dispatch-plan` 會依最新可得資源輸出名單，CLI 席位失敗後用相同 run-id 重跑以更新 fallback，web 入口在真正派發時再重驗。若輸出 `PAUSE` 或 `pause-no-eligible-resource`，保存現場並停止，不得硬派），等所有已發出的工作完成（網頁席位用 `web_seat.py <seat> collect` 收回，收尾前 `status` 確認沒有已派未收的），不 fire-and-forget；等待用 `python ${CLAUDE_PLUGIN_ROOT}/scripts/wait_council.py --cwd <cwd> --since <派發前時間或 15m> --command review`（只認本對話、本 command 的紀錄，並提醒他線臂在跑），不要手寫 sleep 迴圈讀 log。`--prompt-file` 與 `--cwd` 一律給絕對路徑。
3. 監看、exit 非 0 的失敗分診、降級補位階梯、健康探針分流，全在 [../about/references/council.md](../about/references/council.md)，照那份做。
4. 例外：council 回報 `status=orphan_reap_failed`、`exit=8`，或 `phase=PAUSE` 且 recovery cleanup failed，不是可補位的普通故障。立即回 `status: PAUSE`、`failed_arm`、root PID／trace evidence 與 `pause_reason: required-review-seats-unavailable`；不派替代臂、不產生該席 `PROCEED`、不計入 plan 輪次。
5. 回傳唯一固定結果區塊：`status / failed_arm / evidence / replaces_arm / pause_reason / verdicts`。`status` 只能是 `COMPLETED` 或 `PAUSE`，結構不完整就 `PAUSE`；`orphan_reap_failed` 固定走 `PAUSE`，不得填 `replaces_arm` 掩蓋未收回的 process tree。
6. 用 `python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --merge-log --cwd <cwd>` 合併 per-arm log，不手動組 JSON。所有 log、trace、暫存 prompt 放目標專案 `.rsx/run/`。

## 被 plan 或 ship 呼叫時

只回傳這一輪的結果；輪次與放行全由 caller 判斷（[../plan/SKILL.md](../plan/SKILL.md)、[../ship/SKILL.md](../ship/SKILL.md)），review 本身不逐輪問使用者。獨立呼叫時把嚴重疑慮攤給使用者。

各席一致 `PROCEED` 時（或任一席因額度牆退到同源後備時），主代理多自問一句：是不是各席共享同一個盲點（同一份 prompt 定錨、都沒讀同一個關鍵檔、都只做靜態推論沒人跑過）。站得住腳就正常放行並簡短記下；懷疑真有盲點，就在最終向使用者交接時把懷疑點攤出來，由使用者決定要不要補審。這是主代理的內部判斷，`status` 仍只有 `COMPLETED`／`PAUSE`。
