---
name: ship
description: 接收已完成的 plan，自動實作、審查、驗證、歸檔與索引。plan 完成後直接呼叫；使用者說要實作、跑 apply、把 change 做完或收尾歸檔時也用。
---

# sle / ship — 做 + 收尾

接續已定案的 Plan，不重新訪談。先按[治理與接續](../about/references/policy.md#治理與接續)核對原任務、授權、輪次與未決操作。目標專案沒有 `.rsx/` 先 `/sle:init`。

> commit／push／archive 前依 [Git 政策](../about/references/policy.md) 跑 `sle_policy.py git-check`，拒絕就停該操作；全部閘門通過後才可帶 `--gates-passed` 歸檔。

輪數與上限用完的出口見 [policy.md](../about/references/policy.md)「審查輪數的唯一語意」；沒有走 plan 的可逆小修不必跑本流程。

## 中心思想

1. 第 2、3 步須由獨立席執行。判斷不適用時，說明理由讓使用者決定。
2. **放行看 review，drift-hunt 只提供資訊。**
3. **花錢不在 ship 自己決定。** 要簽的那種計算要使用者明確點頭、免簽的把先導原文寫進 log 即放行（定義見 [exp](../exp/SKILL.md)「可偵測性」）。先導不合格不為過關重跑。
4. 達門檻就寫卡，留下足以接手的 status 與可核對的提交。
5. **不確定或不可逆就停。** 假設可能本身就錯：依模式回 `/sle:explore`（[autonomy.md](../about/references/autonomy.md)「回 explore 的邊」）；後果屬 plan「收斂時的風險分流」`PAUSE` 清單的，列證據交給使用者，不自己硬闖；plan 已列、實際改動沒升級為安全類的同一已知風險照第 2 步記錄後繼續。

| # | 步驟 | 完成條件 |
|---|---|---|
| 1 | **實作** — `opsx:apply` 照 `tasks.md` 做 | 測試過；同一測試連兩次失敗且假設可能錯 → PAUSE |
| 2 | **審實作** — `/sle:review` | 全部必要席 `PROCEED`，或依第 2 步處置用完輪數的風險 |
| 3 | **漂移掃描** — `/sle:drift-hunt` | 落檔 `.rsx/drift-hunts/`，finding 修正或記錄 |
| 4 | **機械關卡** — `openspec validate <change> --strict` | 通過（openspec 未配置 → 人工對齊，不死鎖）；有閘門時接著處理閘門 |
| 5 | **歸檔** — `opsx:sync` → `opsx:archive` | 先完成第 6 步並核對實際提交落點，再歸檔 |
| 6 | **產出捕捉 + commit** | 驗 notes、留知識與交接、核對版號、提交及分發落點 |
| 7 | **兜底索引** | 索引全部新卡；mcall 不可用則揭露並略過 |

> `${CLAUDE_PLUGIN_ROOT}` 未替換時先組絕對路徑（見 [council.md](../about/references/council.md)「派發卡」第 8 點）。

## 1. 實作

`opsx:apply` 照 `tasks.md` 做。實作中冒出可跨 change 重用的發現，當下照 explore「知識錨定」寫卡。卡住時按順序查根因：重現 → 最小化 → 看中間輸出 → 對齊文件 → 回 `.rsx/knowledge/` 既有 REF。plan 帶進來的低風險 `CONDITIONAL` 殘項照一般 task 做並驗收，「已知風險」段不是待辦、照抄進第 6 步的 log，不豁免第 2 步。

**FAIL→PAUSE**：同一測試連兩次失敗、且假設可能本身就錯 → 停掉調參，列「假設 vs 實測」衝突表，派子代理多角度驗證後才改 spec 或實作；驗證後確認是方向錯而非實作錯，照中心思想第 5 點回 explore 或 PAUSE。ship 內替使用者做的可逆決定用 AI-PROXY 一行記進收尾 log。

**派工**：預設 `Agent(subagent_type="executor")` 照 `tasks.md` 做（顯式帶名稱才吃到綁定的便宜模型，別落到 `general-purpose`），主代理驗收 diff、把關測試。單檔無分支的小修、派發失敗、涉及架構級判斷或高風險、executor 測試失敗且不是單純語法修復，就收回自己做。派發 prompt 要寫明「測試失敗即停、回報而非自行多輪試錯」。第 2 步之後一律主代理執行。

**多檔一致**（版本號、描述、README、模板）先列清單。SLE 並行整合須在審查前照[版本與整合](references/closeout.md)釘住範圍。訓練、評估、數值實驗走 `/sle:exp`。

**本步不花錢**：explore 在授權內做過的 probe 結果只當候選輸入，不重跑、也不當放行證據。正式開跑閘門 task 與標「閘門後」的 task 一律不做（executor 與 `/sle:exp` 路徑同），只做建置與先導（起跑單與先導照 [exp](../exp/SKILL.md)「可偵測性」段，入口檢查拒跑實測照 plan 第 2 步）。

## 2. 審實作

跑 `/sle:review`，`{{USER_FOCUS}}` =「挑實作毛病：是否符合 proposal、是否漏 tasks 項、邊界 case、是否誤砍既有功能」。`REVIEW_INPUT` 走 file-path mode：

```bash
git add -N <untracked-in-scope>        # 讓新檔出現在 diff
mkdir -p <cwd>/.rsx/run/review         # init 不預建 ignored 目錄
git diff HEAD > <cwd>/.rsx/run/review/<change>-diff.txt   # 不准寫 run/tmp：那是考題暫存區、在 gemini 席位 deny 清單內，席位去讀會被擋、該臂記 turn_failed fail closed（把它列進 SCAN_ROOTS：／--cwd 才是派發前就整席 exit 3）
```

列改動檔絕對路徑 + diff 暫存檔路徑 + 改動摘要（≤300 字）+ focus，不貼 diff 全文。review 回 `PAUSE` 先查派發及原件，依 [policy.md](../about/references/policy.md) 判讀與計輪，只有確定未執行才按故障恢復；`COMPLETED` 只表示流程跑完，放行要看 `verdicts` 每一席；兩臂分歧時看 review 回傳的整合判斷，風險分流同 plan §4。

**輪數**：上限取自 `sle_policy.py dispatch-plan --stage ship` 的 `max_rounds`（run-id 用同一個，鎖與 `--policy-run-id` 照 [council.md](../about/references/council.md)「派發卡」；`order` 讓網頁席位合併派發時，`review+drift_hunt` 會早於第 3 步執行，需先備好 `.rsx` 機械清單）。第一輪跑完整 review；席位有非 `PROCEED` 的 finding 就修，修完只重審該席位為下一輪；審查後又改動，只重審受影響的席位或 component，範圍不明就完整重審，head_sha 已變的結果不得放行；重審算在上限內，用完後再改動只做測試與機械驗收、不再派實質審查。全席 `PROCEED` 或輪數用完都不再問使用者，往下走。用完仍有 finding 時，歸檔前分流同 plan「收斂時的風險分流」：只剩 Minor `CONDITIONAL`，或 plan 已列為已知風險的同一問題（引用該條原文；實際改動已涉及安全類或會引入資安漏洞的除外）→ 記進第 6 步的 log／commit 訊息後繼續；其餘修不掉的寫成已知風險（研究成果標 exploratory／未確認）後照常做第 3–4 步，不再開實質審查；`PAUSE` 清單的事只停受影響的操作。

## 3. 漂移掃描

跑 `/sle:drift-hunt` 找實際漂移（寫死的舊路徑、失效引用、新舊相容），重用第 2 步的 diff 暫存檔。模型席帶第 2 步最後一輪的 `--round`，算同一輪，不另開一輪；所以它要排在該輪處置完之前派。若最後一輪已處置完才想到要掃，只跑確定性檢查（`drift_inventory.py`、grep、hash），不派模型席（policy.md「審查輪數的唯一語意」）。重大漂移：輪數還有剩就回第 2 步當下一輪審；已用完就由主代理處置，能修就修並重跑測試，修不掉的寫已知風險，碰硬底線的只停受影響操作。落檔 `.rsx/drift-hunts/<change-name>.md`，重跑加序號 `-2`／`-3`。主代理分流驗證後修正或記錄。

掃描觸及實驗目錄（`.rsx/sle.lock` 的 `experiments_dir`，未設定為專案根 `experiments/`）的 `probe-<slug>/` 時，核實無未解的確認性宣稱或已完成升級，由 ship 主代理（不是 drift-hunt）寫回 `Reviewed: yes`；有未解宣稱就維持或補 `Reviewed: no` 並當成本步要處理的漂移。

## 4. 機械關卡

`openspec validate <change> --strict` 通過。openspec 不在或未配置 → 人工合規對齊。

**正式開跑閘門**（change 有閘門 task 才做；起跑單與簽核定義見 [exp](../exp/SKILL.md)「可偵測性」及其引用的正本）：本步通過後、第 5 步之前，
- 要簽的那種計算：把起跑單（含先導原始結論行）連同第 2 步殘留的 finding 給使用者看，**他明確回覆同意才開跑**，原話記入起跑單檔；沉默與概括授權不算，沒點頭 → `PAUSE`，不進第 5 步。免簽的那種不打斷使用者：起跑單與先導原文寫進 log 即放行，直接進第 5 步。
- 開跑（點頭或免簽）後先記工作編號、排中途檢查才算開跑；開跑後可結束回合，由中途檢查或完成通知叫醒後接續，跑完做「閘門後」task 再進第 5 步。恢復時先查起跑單已記的工作編號，不重送已送出的計算。
- 先導不合格 → 修計算（bug、設定、環境）自由，修完重跑對應階；動到門檻、判定程式或負對照＝改考卷，標「事後調整過判準」並呼叫異質雙臂裁決（先判斷難度再帶 `--difficulty`，準則見 council.md「選難度」）。同一問題修 3 次仍不過 → `PAUSE`，寫 log 等使用者回來。不能跳過先導直接上正式規模。

## 5. 歸檔

驗收和風險分流允許時，先完成第 6 步。提交落點未通過不得歸檔。再跑 `git-check --action archive --gates-passed`，通過才 `opsx:sync` 套 spec delta，接著 `opsx:archive`。

## 6. 產出捕捉 + commit

依[收尾操作第 6 步](references/closeout.md)驗 notes、核對知識卡和實驗紀錄、更新交接、檢查版號、依政策提交並驗證落點。

## 7. 兜底索引

依[收尾操作第 7 步](references/closeout.md)執行索引。文獻索引另按專案路由處理。

## 出口

簡報結果、缺口、追溯位置與實際提交落點。區分工作分支、分發分支、遠端及宿主驗證。另記一項下次可改進處。

提交或歸檔受阻時分別列原因和 `git-check` 結果，不用舊 HEAD 冒充。
