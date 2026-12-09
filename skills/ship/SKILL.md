---
name: ship
description: 接收已完成的 plan，自動實作、審查、驗證、歸檔與索引（autopilot 期間第 5–7 步只在政策與閘門放行時才做）。plan 完成後直接呼叫；使用者說要實作、跑 apply、把 change 做完或收尾歸檔時也用。
---

# sle / ship — 做 + 收尾

照 `/sle:plan` 的待辦清單把東西做出來，請別的模型看成品、驗格式，然後歸檔並記下學到的東西，下次找得到。plan 已交接，使用者不需再次確認（例外：change 裡有要簽的那種計算時，第 4 步後要使用者點頭才開跑）。第 6 步寫入 `.rsx/`，專案沒有 `.rsx/` 先 `/sle:init`。

> **Git 動作一律先問政策**：commit／push／archive 前跑 `python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_policy.py git-check --action <commit|push|archive> --cwd <cwd>`（審查快照推送加 `--purpose snapshot`；autopilot 加 `--workflow autopilot`；歸檔只在全部閘門過後加 `--gates-passed`），`allow:false` 就不做、照實寫進收尾。autopilot 期間第 1–4 步照做，第 5、6、7 步只在 `git-check` 放行時才做，細則見 [autopilot](../autopilot/SKILL.md)。

## 中心思想

1. **別的模型看過才算做完。** 自己讀自己剛寫的程式，抓不到自己當初想錯的那個點；第 2、3 步不能默默略過，真判斷不適用就明說哪步、為什麼，讓使用者決定。
2. **放行看 review，drift-hunt 只提供資訊。**
3. **花錢不在 ship 自己決定。** 正式開跑只有要簽的那種計算（定義見 `~/.agent-rules/shared/costly-run-preflight.md`）要使用者明確點頭；免簽的那種把先導原文寫進 log 即放行。先導不合格不為過關重跑。
4. **歸檔同時留下下次找得到的東西。** 達門檻的教訓寫卡、status.md 寫到新視窗只讀它就能接手、commit 訊息誠實。
5. **不確定或不可逆就停。** 假設可能本身就錯：依模式回 `/sle:explore`（autonomous 且授權涵蓋該方向才可，並以 AI-PROXY 記下；其餘 PAUSE，規則見 [autonomy.md](../about/references/autonomy.md)）；後果涉及權限、秘密、資料破壞、對外契約、金錢或外部系統副作用、資安漏洞，列證據交給使用者，不自己硬闖；plan 已列、實際改動沒升級為安全類的同一已知風險照第 2 步記錄後繼續。

| # | 步驟 | 完成條件 |
|---|---|---|
| 1 | **實作** — `opsx:apply` 照 `tasks.md` 做 | 測試過；同一測試連兩次失敗且假設可能錯 → PAUSE |
| 2 | **審實作** — `/sle:review` | 所有要求席位 `PROCEED` |
| 3 | **漂移掃描** — `/sle:drift-hunt` | 落檔 `.rsx/drift-hunts/`，finding 修正或記錄 |
| 4 | **機械關卡** — `openspec validate <change> --strict` | 通過（openspec 未配置 → 人工對齊，不死鎖）；有閘門時接著處理閘門 |
| 5 | **歸檔** — `opsx:sync` → `opsx:archive` | 兩者皆執行 |
| 6 | **產出捕捉 + commit** | 先跑 notes 驗證器，Finding/ADR/REF、status.md、`log*.md` 寫完再 commit；commit／push 依 `git-check` 政策，落點照第 6 步檢查 |
| 7 | **兜底索引** | mcall 不可用 → 略過，不卡收尾 |

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換）：plugin 根＝本 SKILL.md 所在目錄的上上層（本機即 `C:/sle`）；MUST NOT 把含未替換變數的命令原樣丟進 shell，先組出絕對路徑再執行。

## 1. 實作

`opsx:apply` 照 `tasks.md` 做。實作中冒出可跨 change 重用的發現，當下照 explore「知識錨定」寫卡（autopilot 期間不落檔，記進收尾報告）。卡住時按順序查根因：重現 → 最小化 → 看中間輸出 → 對齊文件 → 回 `.rsx/knowledge/` 既有 REF。plan 帶進來的低風險 `CONDITIONAL` 殘項照一般 task 做並驗收，「已知風險」段不是待辦、照抄進第 6 步的 log，不豁免第 2 步。

**FAIL→PAUSE**：同一測試連兩次失敗、且假設可能本身就錯 → 停掉調參，列「假設 vs 實測」衝突表，派子代理多角度驗證後才改 spec 或實作；驗證後確認是方向錯而非實作錯，照中心思想第 5 點回 explore 或 PAUSE。ship 內替使用者做的可逆決定用 AI-PROXY 一行記進收尾 log。autopilot 期間改為「記錄後再試」。

**派工**：預設 `Agent(subagent_type="executor")` 照 `tasks.md` 做（顯式帶名稱才吃到綁定的便宜模型，別落到 `general-purpose`），主代理驗收 diff、把關測試。單檔無分支的小修、派發失敗、涉及架構級判斷或高風險、executor 測試失敗且不是單純語法修復，就收回自己做。派發 prompt 要寫明「測試失敗即停、回報而非自行多輪試錯」。第 2 步之後一律主代理執行。

**多檔一致**（版本號、描述、README、模板）動手前先列完整清單。**訓練／評估／數值實驗**走 `/sle:exp`。

**本步不花錢**：explore 在授權內做過的 probe 結果只當候選輸入，不重跑、也不當放行證據。正式開跑閘門 task 與標「閘門後」的 task 一律不做（executor 與 `/sle:exp` 路徑同），只做建置與先導。入口檢查（讀先導判定值、不合格拒跑）屬建置，寫好並拿不合格判定檔實測一次拒跑；先導跑完後，由主代理把起跑單六題與先導原文填進 change 目錄的起跑單檔。

## 2. 審實作

跑 `/sle:review`，`{{USER_FOCUS}}` =「挑實作毛病：是否符合 proposal、是否漏 tasks 項、邊界 case、是否誤砍既有功能」。`REVIEW_INPUT` 走 file-path mode：

```bash
git add -N <untracked-in-scope>        # 讓新檔出現在 diff（autopilot 期間不做：規格禁止它寫 index，改用絕對路徑清單傳給審查臂）
mkdir -p <cwd>/.rsx/run/review         # init 不預建 ignored 目錄
git diff HEAD > <cwd>/.rsx/run/review/<change>-diff.txt   # 不准寫 run/tmp：那是考題暫存區、在 gemini 席位 deny 清單內，席位去讀會被擋、該臂記 turn_failed fail closed（把它列進 SCAN_ROOTS：／--cwd 才是派發前就整席 exit 3）
```

列改動檔絕對路徑 + diff 暫存檔路徑 + 改動摘要（≤300 字）+ focus，不貼 diff 全文。review 回 `PAUSE` 代表審查沒真的執行，先修環境再重跑，不算一輪；`COMPLETED` 只表示流程跑完，放行要看 `verdicts` 每一席；兩臂分歧時看 review 回傳的整合判斷，風險分流同 plan。

**最多兩輪**（上限取自 `sle_policy.py dispatch-plan --stage ship --host <claude|codex|gemini|agy> --run-id <同 id>` 的 `max_rounds`，預設 2；**先 `lock` 再跑 dispatch-plan**（之後 `council.py`／`web_seat.py` 都帶 `--policy-run-id <同 id>`），並依 `order`（政策讓網頁席位合併派發時，`review+drift_hunt` 會早於第 3 步執行，需先備好 `.rsx` 機械清單）：政策開網頁席位合併派發時，實作完成後網頁 `review+drift_hunt` 與 CLI review 並行，再跑 CLI drift-hunt；審查後又改動，只重審受影響的席位或 component，範圍不明就完整重審，head_sha 已變的結果不得放行）：第一輪跑完整 review；席位有非 `PROCEED` 的 finding 就修，修完只重審該席位為第二輪。兩輪內全席 `PROCEED`、或兩輪用完，都不再問使用者，往下走。兩輪用完仍有 finding 時，歸檔前分流：只剩具體、局部、可逆且不涉及下列安全類的 Minor `CONDITIONAL`，或 plan 已列為已知風險的同一問題（引用該條原文，實際改動已涉及下列安全類或會引入資安漏洞的除外）→ 記進第 6 步的 log／commit 訊息後繼續；其餘任一 `FAIL`、Critical/Major，或涉及權限或秘密、資料破壞、不可逆 migration、對外契約破壞、金錢或外部系統副作用、會引入資安漏洞（資料外洩、竄改、服務癱瘓；即使標成 Minor）→ `PAUSE`。（autopilot 期間兩輪上限不適用，改由 autopilot 的降級階梯控制；分流判準不變，需要使用者拍板的記進收尾報告。）

## 3. 漂移掃描

跑 `/sle:drift-hunt` 找實際漂移（寫死的舊路徑、失效引用、新舊相容），重用第 2 步的 diff 暫存檔。落檔 `.rsx/drift-hunts/<change-name>.md`，重跑加序號 `-2`／`-3`。主代理分流驗證後修正或記錄。

掃描觸及實驗目錄（`.rsx/sle.lock` 的 `experiments_dir`，未設定為專案根 `experiments/`）的 `probe-<slug>/` 時，核實無未解的確認性宣稱或已完成升級，由 ship 主代理（不是 drift-hunt）寫回 `Reviewed: yes`；有未解宣稱就維持或補 `Reviewed: no` 並當成本步要處理的漂移。

## 4. 機械關卡

`openspec validate <change> --strict` 通過。openspec 不在或未配置 → 人工合規對齊。

**正式開跑閘門**（change 有閘門 task 才做；起跑單正本 `~/.agent-rules/shared/costly-run-preflight.md`，不存在時用 `/sle:exp` 可偵測性段的備援）：本步通過後、第 5 步之前，
- 這個閘門只在該檔判定為**要簽的那種計算**時存在：把起跑單（含先導原始結論行）連同第 2 步殘留的 finding 給使用者看，他明確回覆同意才開跑，原話記入起跑單檔；沉默與概括授權不算，沒點頭 → `PAUSE`，不進第 5 步。免簽的那種不打斷使用者：起跑單與先導原文寫進 log 即放行，直接進第 5 步。
- 點頭後先記工作編號、排中途檢查才算開跑；開跑後可結束回合，由中途檢查或完成通知叫醒後接續，跑完做「閘門後」task 再進第 5 步。恢復時先查起跑單已記的工作編號，不重送已送出的計算。
- 先導不合格 → 修計算（bug、設定、環境）自由，修完重跑對應階；動到門檻、判定程式或負對照＝改考卷，標「事後調整過判準」並呼叫異質雙臂裁決（**先判斷難度再派，不要預設 normal**：碰設計取捨／跨多檔或跨模組／安全或資料遺失／上一輪被打回 → `hard`；單檔小改／文件／純確認事實 → `easy`；其餘 `normal`。額度政策由 `council.py --difficulty` 自己套（見 council.md「選難度」），不必先查額度。見 `skills/about/references/council.md`）。同一問題修 3 次仍不過 → `PAUSE`，寫 log 等使用者回來。不能跳過先導直接上正式規模。
- autopilot 期間只在出發前簽好的條件式起跑單範圍內開跑，否則停在閘門；閘門停等不適用「記錄後再試」。

## 5. 歸檔

`opsx:sync`（套 spec delta）→ `opsx:archive`。（先 `git-check --action archive --gates-passed`；`allow:false` 就不歸檔。autopilot 期間同樣只在放行時才做。）

歸檔前先 commit、再跑第 6 步的「commit 落點」檢查；不合格就不要歸檔。順序反了就會重演 F-042：spec 已標 Done、分發版卻停在舊內容，而失敗只表現在最後一行輸出上，沒有人擋得住。

## 6. 產出捕捉 + commit

（autopilot 期間照 `git-check --workflow autopilot` 的結果；不允許時該記的進收尾報告，不落檔、不 commit。）

**覆寫 status／BACKLOG 之前先驗 notes，非零 exit 就 MUST NOT 繼續寫回**：

```bash
python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_upgrade.py --check-notes <cwd>
```

紅牌不要你自己刪內容（那是資料遺失的開頭）：照它印出的出口跑 `python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_upgrade.py --fix-notes <cwd>`；有 `AUTO` 項目也要跑此入口，完成 `Done`／明細封存，搬完重驗一次再寫回。日誌三層預算由 `prepend_log.py` 每次寫入後自動輪替。

- **Finding**（有門檻）：限「失敗根因 / 驗證缺口 / 設計債 / 使用者決策 / 可重現缺陷」，普通完成摘要不入 Finding。符合就照 `${CLAUDE_PLUGIN_ROOT}/templates/finding.md` 寫 `.rsx/findings/F-NNN-<topic>.md`；推翻原假設標 `status: disproved`，被取代的 ADR 標 `superseded`。寫卡門檻與卡型以 explore「知識錨定」為準。
- **過程中寫的卡收尾判定**：`status: tentative` 的 Finding 依實測改 `confirmed` 或 `disproved`；`source: inferred` 的 REF 驗證後改寫 source，驗證不了標 `deprecated`。已判定的不重寫。
- **ADR / REF 兜底**：plan 階段沒記的架構級決策、實作中才學到的可重用知識，在這裡補（`templates/adr.md`、`templates/ref.md`）。ID 接該專案 `.rsx` 既有流水（max+1），不回填雙向 crossref。沒有符合門檻的發現就不寫檔。
- **實驗彙整**（實驗目錄存在才做）：掃本 change 的卡，加上 `change: ad-hoc` 且 `integrated_in` 為空或等於當前 change 的無主卡，產出死路清單（`failed`／`aborted`，或 `done` 但沒有 Finding 或 `next` 引用）＋原因、升級評估（「具體數據＋影響決策」才建 Finding 並引用 EXP id，沒有就明示「無升級」）、done 卡比較摘要（≤1 張就明示「量不足、略過」）。彙整完回寫各卡 `integrated_in: <change-name>`。結果落對話總結＋`log*.md`（含月檔）＋達門檻的 Finding，不另建檔、不改 EXP 卡的結果欄。
- **BACKLOG**：值得做但現在不做的 follow-up → `.rsx/notes/BACKLOG.md` 的 `48hr-followup` 區（pipe table 一列；描述欄一句話 ≤200 bytes，寫不進一格代表它不是一列待辦、是要拆出去的明細 → 內容落 `notes/backlog/<來源 ID>.md`，原列留一句話＋`[<ID>.md](backlog/<ID>.md)`；該區 ≤30 列）。
- **status.md**：切 MISSION 與 TACTICAL 段。四個 marker（`<!-- MISSION_START -->`／`<!-- MISSION_END -->`／`<!-- TACTICAL_START -->`／`<!-- TACTICAL_END -->`）必須各出現一次、順序固定、不在 code fence 內，任一不滿足就 fail loud 不寫回。MISSION 段原樣回寫（只有使用者這次定下或變更 milestone 才動），TACTICAL 段整段覆寫：整段 ≤2,000 bytes、只准三個 `###` 小節（現在在做什麼／進行中的 Changes／交接補充）、每節一行——多開一個 `###` 就是下次堆疊的開頭。內容要自足：引用的問題、結論、待辦、警告寫全文；超長全文落 `.rsx/findings/` 或 `notes/backlog/<ID>.md`，此處只留一句話＋連結。
  **刪除是預期行為、不是資料遺失——前提是該內容能用 grep 在 `log*.md` 找到。** 所以覆寫前先逐條跑 `grep -rn --include="log*.md" "<要被覆寫的那句>" .rsx/notes`（含所有月檔，只查 `log.md` 會漏）；查得到的才刪，查不到的先補進 log 再刪，驗證不過就不要刪。
- **`log*.md`**：本次工作日誌段（`## YYYY-MM-DD <change>` + 內容）用腳本 prepend，不要 Read 整個 `log*.md`（含月檔）再拼接寫回（大檔會被工具截斷、尾部歷史被靜默抹掉）。跨月 rotate、單檔逾 200,000 bytes 切 `-pN`、逾 12 個月檔群移 `notes/archive/` 都由同一支腳本做（整群搬走、不刪），你不要自己搬：

  ```bash
  cat <<'EOF' | python ${CLAUDE_PLUGIN_ROOT}/scripts/prepend_log.py .rsx/notes/log.md
  ```

- **版本**：專案含 `plugin.json`／`package.json`／`pyproject.toml`／`Cargo.toml` 這類 manifest → commit 前確認版本已 bump。sle 自身在 `C:/sle` 跑 `python scripts/release.py bump`（讀 HEAD 版號 +1，寫齊四份 version 與六處 description；pre-commit 會擋未升版的提交）。其他專案的版號同樣在 commit 當下讀 `git show HEAD:<manifest>` 再加 1，不沿用 plan 或實作時記下的號碼（他線可能已先用掉，2026-11-26 撞號實例）。
- **整合（sle 自身，有他線並行時）**：在工作 worktree 以 `SLE_RELEASE_DEFER=1` 提交內容，再從來源 repo 跑 `python scripts/release.py land --source <分支> [--review-pin <釘住檔>]`（動可分發檔時必填，旁路要 `--no-review-pin <理由>`）——版號由整合階段在 target 當下的舊值上 +1 並以 `update-ref` 帶舊值寫入，exit 3＝別線先到，rebase 後重跑。審查前用 `python scripts/review_pin.py pin --out <檔> --scope <路徑…>` 釘住對象。單線作業沿用上一條 bump。
- commit：只提交本 change 動到的明確路徑：`git add -- <路徑…> && git commit --only -m "sle ship: <change>" -- <路徑…>`。不用 `git add -A`：同 repo 其他對話的未審改動會一起被提交（2026-11-26 `a2417ee` 實例）。
- **commit 落點**（commit 後必跑，結果要進出口那一句）：在剛 commit 的那個 repo 跑。先取分發分支的**實名**，再拿它去驗——不要寫死 `main`（本機預設可能叫 `master`）：

  ```bash
  git remote get-url origin                          # 空白輸出＋exit 2 = 純本地 repo，走下面「無遠端」那條
  git symbolic-ref --short refs/remotes/origin/HEAD  # 例：origin/main → 分發分支就是 main
  git rev-parse --verify origin/main                 # 印出 SHA = 本機知道遠端分支在哪（main 換成第二行取到的實名）
  git merge-base --is-ancestor HEAD origin/main      # exit 0 = 遠端分發分支已拿到這次改動（同上換實名）
  ```

  第四行 **exit 0 才算過**，不是 commit 成功就收工（F-042：曾有一次 spec 已歸檔、分發版卻停在兩週前的內容而無人發覺）。exit 1 = 遠端還沒拿到（未合併或未推）；exit 128 = 那支 ref 不存在，走下面的降級條。第四行不要加 `&& echo ... || echo ...` 之類糖衣：尾部有 `||` 時 exit 恆為 0，判讀就廢了，而且 `&&`／`||` 在 Windows PowerShell 5.1 會直接 ParserError、整行不執行（ pwsh 7 與 Git Bash 才支援）。
  它問的是「這次 commit 有沒有在**遠端那支** main 裡」，不是「我這個分支有沒有推上遠端」，所以一律綁 `origin/<分發分支>`，**不要用 `@{u}`**：`@{u}` 綁的是目前分支的 upstream，在 worktree 分支上施工再推同名遠端分支時它報 0，而遠端 main 仍是舊的（兩席審查各自實測重現）；`@{u}` 未加引號在 PowerShell 還會先被當成 hash literal 噴 ParserError，Codex／AGY 宿主預設就是 PowerShell。
  拿不到綠燈的幾種狀況（exit 值與 fatal 訊息為實測）：
  - 第一行空白輸出、exit 2（`error: No such remote 'origin'`）＝純本地 repo（治理 repo `C:/sle_speace` 就是這樣），後面三行必然全噴 fatal，**這不算失敗**；只驗在不在本機 main，出口照實寫「本 repo 無遠端」，不要拿別的 repo 的數字頂替。
  - **有** origin，但第二行噴 `fatal: ref ... is not a symbolic ref`（exit 128）→ 依次改試 `origin/main`、`origin/master` 取實名；兩個都取不到就 fail loud，出口寫「取不到分發分支」，不憑印象猜一個名字。
  - 有 origin 卻在第三行噴 `fatal: Needed a single revision`（exit 128）＝這分支从没推過或从没 fetch，**不是通過**；把上一條的「本 repo 無遠端」用在這裡就是不實聲明。
  - 在 desktop app 的 worktree 分支上 ship 時第四行多半 exit 1 → 先走 app 的同步／合併流程把分支併回 main 再重驗，不自己硬 merge；重驗仍不過就 fail loud。detached HEAD 不影響這個檢查（`--is-ancestor` 比的是 commit，不是分支名）。

  要推的時候用 `git push origin HEAD:<分發分支>`（`git push -u origin HEAD` 只會推目前分支的同名遠端分支，不會更新遠端 main）。本 repo 沒有自動推送這回事（`.git/hooks/` 沒有 post-commit）。
  這三行只證明 source 已進遠端的分發分支，**不等於「已發布」**：plugin 發布要看 `C:/sle/AGENTS.md` 的四宿主快取 hash 比對，沒做那段就不要在出口寫「已發布」。

## 7. 兜底索引

（autopilot 期間隨第 5 步放行才做。）`hooks/post_tool_use_index.py` 已在知識卡寫入當下背景增量索引；本步確保這次的所有卡（含批次回填 `integrated_in`）都進索引。`mcall doctor` 通 → 前景呼叫同一支 helper（與 hook 共用鎖）：

```bash
python "${CLAUDE_PLUGIN_ROOT}/hooks/_run_index.py"
```

exit 3 = 撞上 hook 背景索引，等 60–90 秒重試一次；exit 0／1 = 已執行完成（1 = rsx_ref 與 literature 皆失敗，查 `.rsx/run/index.log`）。

**文獻索引依專案分派**：專案有 `scripts/rag_profiles.py` 契約 → 文獻索引走該腳本的三個 profile（`literature_cards`／`literature_fulltext`／`project`），不回退 `mcall vec index --source-type literature`；無契約 → 略過，`.rsx/run/index.log` 記一行「本專案無 RAG profile 契約，已略過索引」。rsx_ref 索引仍走 mcall，兩段互不阻擋：`mcall` 缺席只略過 rsx_ref 那段，有 `rag_profiles.py` 契約的專案文獻索引照常呼叫 helper。`mcall` 不在或 doctor FAIL → rsx_ref 略過，印一行 `[RAG 索引略過：mcall 不可用，知識仍可 grep；要建手動跑上面指令]`，不卡收尾。

## 出口

一句話：做了什麼、結果、有沒踩坑、留了哪些追溯、commit 落點（照第 6 步的實際輸出寫：分發分支是哪一支、有沒有拿到這次改動、有沒有推上遠端；「已發布」只在比過四宿主快取 hash 之後才准寫）；再加一句 retro（哪裡做不好、下次怎麼改）。

autopilot 期間若第 5、6 步被政策或閘門擋下，這一格照實寫「未 commit、未歸檔（原因：<git-check 的 reason>），見收尾報告」——不要拿舊 HEAD 的檢查輸出冒充本次落點。
