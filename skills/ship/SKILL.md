---
name: ship
description: 接收已完成的 plan，自動實作、審查、驗證、歸檔與索引。plan 完成後直接呼叫；使用者說要跑 apply、把 change 做完或收尾歸檔時也用。要有 OpenSpec change，只是提交推送不用。
---

# sle / ship — 做 + 收尾

接續已定案的 Plan，不重新訪談。先按[治理與接續](../about/references/policy.md#治理與接續)核對原任務、授權、輪次與未決操作。目標專案沒有 `.rsx/` 先 `/sle:init`。

輪數與上限用完的出口見[派席手冊](../about/references/seats.md)；沒有走 plan 的可逆小修不必跑本流程。

## 中心思想

1. 第 2、3 步按派席手冊安排獨立席。接續時先核對已用輪次與原件，已達上限直接處置。
2. **放行看 review，drift-hunt 只提供資訊。**
3. **昂貴計算先過先導。** 先導原文寫進 log 就開跑，何時要先問使用者見 [exp](../exp/SKILL.md)「可偵測性」。先導不合格不原樣重跑碰運氣。
4. 達門檻就寫卡，留下足以接手的 status 與可核對的提交。
5. **按後果分流。** 假設可能本身就錯：依模式回 `/sle:explore`（[autonomy.md](../about/references/autonomy.md)「回 explore 的邊」）；後果屬 plan「收斂時的風險分流」`PAUSE` 清單的，只停受影響的操作，授權內先排障；plan 已列、實際改動沒升級為安全類的同一已知風險照第 1、2 步處置後繼續。

| # | 步驟 | 完成條件 |
|---|---|---|
| 1 | **實作** — `opsx:apply` 照 `tasks.md` 做 | 測試過；同一測試連兩次失敗且假設可能錯 → PAUSE |
| 2 | **先掃再審** — 自己掃一次漂移並修完，再 `/sle:review` | 送審前能修的都修完；全部必要席 `PROCEED`，或依第 2 步處置用完輪數的風險 |
| 3 | **漂移掃描** — `/sle:drift-hunt` | 落檔 `.rsx/drift-hunts/`，查到的照[工作理念](../about/references/principles.md#看到的都算這次的)處置完 |
| 4 | **機械關卡** — `openspec validate <change> --strict` | 通過（openspec 未配置 → 人工對齊，不死鎖）；有閘門時接著處理閘門 |
| 5 | **歸檔** — `opsx:sync` → `opsx:archive` | 依第 5 步核對政策，先完成第 6 步與落點驗證 |
| 6 | **產出捕捉 + commit** | 依任務交接與沉澱知識、核對版號、提交及分發落點 |
| 7 | **兜底索引** | 依專案入口核對新卡可見性，分清本地目錄與內容索引，說明缺口 |

## 1. 實作

`opsx:apply` 照 `tasks.md` 做。實作中冒出可跨 change 重用的發現，當下照 explore「知識錨定」寫卡。卡住時按順序查根因：重現 → 最小化 → 看中間輸出 → 對齊文件 → 回 `.rsx/knowledge/` 既有 REF。plan 帶進來的低風險 `CONDITIONAL` 殘項照一般 task 做並驗收，「已知風險」段逐條再看一次，授權內修得掉的就修好並驗過，修不掉的寫明原因、抄進第 6 步的 log，都不豁免第 2 步。

**FAIL→PAUSE**：同一測試連兩次失敗、且假設可能本身就錯 → 停掉調參，列「假設 vs 實測」衝突表，派子代理多角度驗證後才改 spec 或實作；驗證後確認是方向錯而非實作錯，照中心思想第 5 點回 explore 或 PAUSE。ship 內替使用者做的可逆決定用 AI-PROXY 一行記進收尾 log。

**派工**依[工作分派與驗收](../about/references/delegation.md)。按 tasks 找可獨立查證的瓶頸，主代理整合並驗收。第 2 步起由主代理主持，另派獨立評估席。

**多檔一致**（版本號、描述、README、模板）先列清單。SLE 本體須在審查前照[版本與整合](references/closeout.md)釘住範圍。訓練、評估、數值實驗走 `/sle:exp`。

**本步不花錢**：explore 在授權內做過的 probe 結果只當候選輸入，不重跑、也不當放行證據。正式開跑閘門 task 與標「閘門後」的 task 一律不做（工作代理與 `/sle:exp` 路徑同），只做建置與先導（起跑單與先導照 [exp](../exp/SKILL.md)「可偵測性」段，入口檢查拒跑實測照 plan 第 2 步）。

## 2. 審實作

送審前主代理先照 [drift-hunt](../drift-hunt/SKILL.md) 自己掃一次，不派席也還不落檔，能修的修完才固定受審版本。[第 3 步](#3-漂移掃描)的首輪可能就是最後一輪，模型漂移席要在當輪處置前安排。SLE 本體先依[收尾操作](references/closeout.md)固定受審版本。把待審來源庫與回程工作目錄分開核對，一般專案兩者相同。SLE 自審依來源庫 AGENTS.md，差異取自來源庫，回程與清單一律留在規格庫。先用 `git -C <來源庫> rev-parse --show-toplevel` 核對實際根目錄。

跑 `/sle:review`，`{{USER_FOCUS}}` =「挑實作毛病：是否符合 proposal、是否漏 tasks 項、邊界 case、是否誤砍既有功能」。`REVIEW_INPUT` 走 file-path mode：

```bash
git -C <來源庫> add -N <untracked-in-scope>        # 讓新檔出現在 diff
mkdir -p <cwd>/.rsx/run/review         # init 不預建 ignored 目錄
git -C <來源庫> diff HEAD > <cwd>/.rsx/run/review/<change>-diff.txt   # 寫 run/review，不寫 run/tmp（考題暫存區，審查席不該讀）
```

列改動檔絕對路徑 + diff 暫存檔路徑 + 改動摘要+ focus，不貼 diff 全文。席位沒回或回程不完整，先回原派發位置核對，確定沒送出才重派；放行看每一席的原文；各席分歧時看 review 回傳的整合判斷，硬停依 plan §4，工程修補依下段。

**輪數**依[派席手冊](../about/references/seats.md)。第一輪完整審查。仍有預算時只重審受修正影響的席位與範圍，無法界定時才完整重審。輪滿直接按[工程輪滿後](../about/references/seats.md#工程輪滿後)修正、驗收並繼續交付。核對原意見與修復證據，不再徵求新判決。

## 3. 漂移掃描

跑 `/sle:drift-hunt` 核實連帶影響與散落，查到後照它的表處置，送審前那次掃到的一起落檔。模型席重用第 2 步的 diff 暫存檔，算第 2 步最後一輪，不另開一輪；所以它要排在該輪處置完之前派。若最後一輪已處置完才想到要掃，只跑確定性檢查（`drift_inventory.py`、grep、hash），散落由主代理自己照 `prompts/drift_hunt.md` 找，不派模型席。重大漂移，或審後又改了程式：輪數還有剩就回第 2 步當下一輪審；已用完照第 2 步處置。落檔 `.rsx/drift-hunts/<change-name>.md`，重跑加序號 `-2`／`-3`。

掃描觸及實驗目錄（`.rsx/sle.lock` 的 `experiments_dir`，未設定為專案根 `experiments/`）的 `probe-<slug>/` 時，核實無未解的確認性宣稱或已完成升級，由 ship 主代理（不是 drift-hunt）寫回 `Reviewed: yes`；有未解宣稱就維持或補 `Reviewed: no` 並當成本步要處理的漂移。

## 4. 機械關卡

`openspec validate <change> --strict` 通過。openspec 不在或未配置 → 人工合規對齊。

**正式開跑閘門**（change 有閘門 task 才做；起跑單與何時要問見 [exp](../exp/SKILL.md)「可偵測性」及其引用的正本）：本步通過後、第 5 步之前，
- 起跑單與先導原文寫進 log 就開跑，不打斷使用者。屬於要先問的情形，把起跑單（含先導原始結論行）和第 2 步殘留的 finding 給使用者看，針對這件事明確同意才開跑，原話記入起跑單檔。沉默和籠統授權不算，未獲同意就 `PAUSE`，不進第 5 步。
- 開跑後先記工作編號、排中途檢查才算開跑；開跑後可結束回合，由中途檢查或完成通知叫醒後接續，跑完做「閘門後」task 再進第 5 步。恢復時先查起跑單已記的工作編號，不重送已送出的計算。
- 先導沒過照 [exp](../exp/SKILL.md)「可偵測性」處置；動到已定版的門檻、判定程式或負對照＝改考卷，屬[硬停](../about/references/autonomy.md#硬停清單任何模式都停)，取得使用者原話才改，標「事後調整過判準」並依[派席手冊](../about/references/seats.md)派審。同一問題修 3 次仍不過 → `PAUSE`，寫 log 等使用者回來。不能跳過先導直接上正式規模。

## 5. 歸檔

驗收和風險分流允許時，先完成第 6 步。提交落點未通過不得歸檔，研究 Goal 中途記「待收場併回」的例外見收尾操作。依[專案政策](../about/references/policy.md)核對 `git.archive_after_release`，關閉就保留 change，繼續其他收尾。允許且全部閘門通過才 `opsx:sync` 套 spec delta，接著 `opsx:archive`。

## 6. 產出捕捉 + commit

依[收尾操作第 6 步](references/closeout.md)核對知識卡和實驗紀錄、按原任務更新交接、檢查版號、依政策提交並驗證落點。

## 7. 兜底索引

依[收尾操作第 7 步](references/closeout.md)執行索引。文獻索引另按專案路由處理。

## 出口

簡報結果、缺口、追溯位置與實際提交落點。區分工作分支、分發分支、遠端及宿主驗證。過程中看到流程可以改進的，這次就改，改不了的說明原因。審查和漂移沒修的，說是哪幾件和原因。

提交或歸檔受阻時分別列原因，不用舊 HEAD 冒充。
