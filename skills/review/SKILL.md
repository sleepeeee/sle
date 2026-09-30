---
name: review
description: 對計畫或實作做異質對抗式審查；所有要求席位通過才可提前放行，供 plan 自動迴圈使用。
argument-hint: '[--arm {auto|codex|gemini|claude|both}] [--prompt-limit N]'
---

# sle / review

目標是動搖對變更的信心，不是替變更背書。先告知即將呼叫審查臂，再以 file-path mode 讓審查者自行讀檔。

## 路由

依 `council-arm-routing` 選擇主代理以外的兩個 agent，禁止主代理自審。`auto`/`both` 是雙臂；顯式單臂只在使用者要求時使用。**注意**：這裡的 `both` 是本 skill 的旗標——主代理據此並行發兩個**單臂** `council.py` 呼叫，`council.py` 本身沒有 `--arm both` 選項；兩者同名不同義，不要當成同一個機制。

外部臂失敗時照降級階梯補位：一臂掛 → 派一個 subagent 補該席位（優先 `subagent_type="verifier"`，不可用則 `general-purpose` 並顯式帶 `model="sonnet"`）；兩臂都掛 → 同規格派兩個補兩個席位，不縮成單一視角；subagent 也叫不起來 → 先修執行環境，修好再補回席位。補位只在本次 invocation 有效，結果沿用原席位並在回報中標明。若 stderr 出現 `[HEALTH-PROBE: <arm>]` 診斷，先依風險分級分流再決定要不要補位。完整階梯、九條失敗分診表與健康探針分流準則見 [../about/references/council.md](../about/references/council.md)。

例外：若 council 回報 `status=orphan_reap_failed`、`exit=8` 或 `phase=PAUSE` 且 recovery cleanup failed，這不是可安全補位的普通 CLI failure。立即回傳 `status: PAUSE`、`failed_arm`、root PID／trace evidence 與 `pause_reason: required-review-seats-unavailable`；同一次 invocation 不得派替代臂、不產生該席 `PROCEED`，也不得把它計入 plan 輪次。

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換，如 Codex 環境）：plugin 根 = 本 SKILL.md 所在目錄的上上層（`<plugin根>/skills/<name>/SKILL.md`）；本機安裝下即 `C:/sle`（分發到他機時以實際安裝根為準）。MUST NOT 把含未替換變數的命令原樣丟進 shell——先組出絕對路徑再執行。

## 執行

1. 建立 `{{TARGET_LABEL}}`、`{{USER_FOCUS}}` 與 `{{REVIEW_INPUT}}`。`REVIEW_INPUT` 必須列 `SCAN_ROOTS`（絕對路徑根目錄＋用途）、檔案絕對路徑、改動摘要與 focus；沒有 `SCAN_ROOTS` 不得派發。
2. 派工前跑一次 `env | grep ^SLE_ | sort`：`SLE_*` 覆寫會靜默改變行為。時間相關只有 `SLE_IDLE_TIMEOUT_S` 生效（閒置多久才截斷，預設 600 秒）；三臂**沒有總時長上限**，`--timeout`／`SLE_CODEX_TIMEOUT_S` 已退役、不必傳。
3. 依主駕駛並行呼叫要求席位；等待所有已發出的工作完成，不使用 fire-and-forget。`--prompt-file` 與 `--cwd` 一律給絕對路徑（Bash 工作目錄跨呼叫延續，相對路徑會漂成 `FileNotFoundError`）。
4. **監看**：外部臂唯一的 mid-run 觀察窗口是 live log，不是 council.py 的 stdout（verdict 要等臂結束才出來）。

   ```bash
   tail -f "<cwd>/.rsx/run/council/live.<arm>.log"
   ```

   背景執行的 council 指令 **MUST NOT 接 `| tail -N`**——`tail` 要吃完全部輸入才吐，會讓被監看的輸出檔全程 0 bytes，看起來像掛了。**輸出檔 0 bytes 而 live log 還在長 ＝ 沒掛**；判斷死活看 live log 的 mtime 有沒有前進，還在長就讓它跑，不要外層包固定秒數的 `timeout`。三臂（含 claude）都有 live log。
5. exit 非 0、或完全沒回應時，**先分診再決定重試或補位**——完整九條表在 [about/references/council.md 第一節](../about/references/council.md)。最常誤判的三條：exit 7 是閒置超過 `SLE_IDLE_TIMEOUT_S`（或 60 秒早夭），不是跑太久；exit 3 但 `log.<arm>.jsonl` 的 `chars` 很大代表有產出只是傳輸失敗，去 trace 撈；連 live log 都沒建立又掛很久是 spawn 前卡死，超過閒置門檻就停掉那個背景任務走降級。
6. 每席回報 `PROCEED`、`CONDITIONAL` 或 `FAIL`，並附 Critical/Major/Minor、具體 `file:line` 與已讀證據。
7. 回傳唯一固定結果 block：`status / failed_arm / evidence / replaces_arm / pause_reason / verdicts`。`status` 只能是 `COMPLETED` 或 `PAUSE`，結構不完整就 `PAUSE`；`orphan_reap_failed` 固定走 `PAUSE`，不得填 `replaces_arm` 來掩蓋未收回的 process tree。
8. 用 `python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --merge-log --cwd <cwd>` 合併 per-arm log；不要手動組 JSON。

## 被 plan 或 ship 呼叫時

只負責回傳這一輪的結果。輪次計算、要不要重審某席位、第三輪風險分流與是否接 ship，全由 caller 判斷——plan 的規則寫在 [../plan/SKILL.md](../plan/SKILL.md)、ship 第 2 步的兩輪上限寫在 [../ship/SKILL.md](../ship/SKILL.md)，各一份就夠，兩邊各寫一份遲早會漂移成兩套。

review 本身不逐輪詢問使用者。

審查臂只能在 `SCAN_ROOTS` 下讀取／搜尋。禁止 `find /`、`find C:\`、`Get-ChildItem C:\ -Recurse` 或未限定根目錄的等價全機掃描；根目錄不存在或需要越界時回 `incomplete-verification`，由主代理補根目錄後重派，不把空結果當成「沒有問題」。

獨立呼叫時把嚴重疑慮攤給使用者。`COMPLETED` 只代表流程跑完，不代表全席通過，放行要看 `verdicts` 的每一席。

雙臂一致給 `PROCEED` 時，MUST NOT 不經思考就直接放行——主代理額外自問一句：這次一致是不是因為兩臂剛好共享同一個盲點（同一份 prompt 框架定錨、都沒被要求看同一個關鍵檔案、都只做靜態文字推論沒人實際跑過測試）。理由站得住腳（兩臂各自獨立讀了完整證據、理由不重疊）就正常放行、簡短記下這個自問的結論；懷疑真有共同盲點時，迴圈仍依既有規則正常收斂結束，但在收斂之後的最終拍板／向使用者交接這一步，SHALL 把懷疑點顯式攤給使用者，由使用者決定是否要求補審——這是主代理內部判斷，不是本 skill 新增的回傳狀態，`status` 仍只有 `COMPLETED`／`PAUSE` 兩種。

## 追溯與安全

所有 log、trace 與暫存 prompt 放目標專案 `.rsx/run/`。不得假造外部席位、不得把 subagent 補位冒充原始 CLI 成功，也不得把未產生的 trace 路徑寫進回報。
