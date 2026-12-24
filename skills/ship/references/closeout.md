# Ship 收尾操作

## 6. 產出捕捉 + commit


沿用[筆記交接](../../about/references/rsx-exchange.md#trust-筆記交接)，略過下方三項舊格式筆記操作，仍須核對卡片、實驗及版本。共用筆記先依[共享寫入](../../about/references/rsx-exchange.md#共享寫入)協調。

- **Finding**（有門檻）：限「失敗根因 / 驗證缺口 / 設計債 / 使用者決策 / 可重現缺陷」，普通完成摘要不入 Finding。符合就照 `${CLAUDE_PLUGIN_ROOT}/templates/finding.md` 寫 `.rsx/findings/F-NNN-<topic>.md`；推翻原假設標 `status: disproved`，被取代的 ADR 標 `superseded`。寫卡門檻與卡型以 explore「知識錨定」為準。
- **過程中寫的卡收尾判定**：`status: tentative` 的 Finding 依實測改 `confirmed` 或 `disproved`；`source: inferred` 的 REF 驗證後改寫 source，驗證不了標 `deprecated`。已判定的不重寫。
- **ADR / REF 兜底**：plan 階段沒記的架構級決策、實作中才學到的可重用知識，在這裡補（`templates/adr.md`、`templates/ref.md`）。ID 接該專案 `.rsx` 既有流水（max+1），不回填雙向 crossref。沒有符合門檻的發現就不寫檔。
- **實驗彙整**（實驗目錄存在才做）：掃本 change 的卡，加上 `change: ad-hoc` 且 `integrated_in` 為空或等於當前 change 的無主卡，產出死路清單（`failed`／`aborted`，或 `done` 但沒有 Finding 或 `next` 引用）＋原因、升級評估（「具體數據＋影響決策」才建 Finding 並引用 EXP id，沒有就明示「無升級」）、done 卡比較摘要（≤1 張就明示「量不足、略過」）。彙整完回寫各卡 `integrated_in: <change-name>`。結果落對話總結＋`log*.md`（含月檔）＋達門檻的 Finding，不另建檔、不改 EXP 卡的結果欄。
- 舊格式覆寫前依[筆記預算](../../about/references/rsx-exchange.md)跑 `sle_upgrade.py --check-notes <root>`，非零不得寫回。
- **舊格式 BACKLOG**：照[工作理念](../../about/references/principles.md#看到的都算這次的)留下來的項目 → `.rsx/notes/BACKLOG.md` 的 `48hr-followup` 區（一格一句話；超長明細落 `notes/backlog/<來源 ID>.md`，格式與預算見 rsx-exchange.md）。
- **舊格式 status.md**：切 MISSION 與 TACTICAL 段（marker、預算與自足要求見 rsx-exchange.md；MISSION 原樣回寫）。**覆寫前先逐條 `grep -rn --include="log*.md" "<要被覆寫的那句>" .rsx/notes`（含所有月檔）**：查得到的才刪，查不到先補進 log 再刪，驗證不過就不刪。
- **舊格式 `log*.md`**：本次工作日誌段（`## YYYY-MM-DD <change>` + 內容）用 `prepend_log.py` prepend，不 Read 整檔再拼接寫回（用法見 rsx-exchange.md）。
- **版本**：專案含 `plugin.json`／`package.json`／`pyproject.toml`／`Cargo.toml` 這類 manifest → commit 前確認版本已 bump，依目標專案的版號規則（沒有規則就在 HEAD 版號上加最小一號）；sle 自身見該 repo 的 AGENTS.md（`release.py bump`，pre-commit 會擋未升版）。版號在 commit 當下讀 `git show HEAD:<manifest>` 再決定，不沿用 plan 或實作時記下的號碼（他線可能已先用掉）。
- **整合（SLE 自身）**：多線並行時，審查前用 `python scripts/review_pin.py pin --out <檔> --scope <路徑…>` 固定審查對象。依來源庫 AGENTS.md 和 RELEASE.md 升版與提交。末輪後的必要修正按 RELEASE.md「審後修補」保留原釘並驗收最終版本。整合時在來源端使用 `python scripts/release.py land --source <分支> --review-pin <釘住檔>`（它要的全套自檢見 RELEASE.md「可跑的 self-check」），exit 3 表示分發分支已前進，先對齊新版再重驗。
- 提交與推送前各自查[生效政策](../../about/references/policy.md)，未放行先核對 `git.push_review_snapshots`，禁推快照仍可做已授權的本機驗收。只提交本 change 明確路徑。以 `git add -- <路徑…>` 後接 `git commit --only -m "sle ship: <change>" -- <路徑…>`，不得混入其他對話的修改。
- **commit 落點**（commit 後必跑，結果要進出口那一句）：先取分發分支的**實名**再驗，不要寫死 `main`（本機預設可能叫 `master`）：

  ```bash
  git remote get-url origin                          # 缺 origin 時另查 git remote
  git symbolic-ref --short refs/remotes/origin/HEAD  # 例：origin/main → 分發分支就是 main
  git rev-parse --verify origin/main                 # 印出 SHA = 本機知道遠端分支在哪（main 換成取到的實名）
  git merge-base --is-ancestor HEAD origin/main      # exit 0 = 遠端分發分支已拿到這次改動（同上換實名）
  ```

  第四行 exit 0 才算分發分支包含此次提交。直接讀退出碼，別讓後續命令蓋掉失敗。不能用工作分支的 upstream 代替分發分支。
  拿不到綠燈時：
  - 先用 `git remote` 確認確實沒有遠端，才驗本機主要分支並註明「本 repo 無遠端」。只有 origin 不存在時要先辨識實際遠端，不得當成本地專案。
  - 有 origin 但第二行 `not a symbolic ref`（exit 128）→ 依次試 `origin/main`、`origin/master` 取實名；都取不到就 fail loud，出口寫「取不到分發分支」，不憑印象猜。
  - 有 origin 卻在第三行 `Needed a single revision`（exit 128）＝這分支從沒推過或沒 fetch，**不是通過**，不得套用「本 repo 無遠端」。
  - 第四行 exit 1＝遠端還沒拿到（未合併或未推）；desktop app 的 worktree 分支上多半如此 → 先走 app 的同步／合併流程併回 main 再重驗，不自己硬 merge，仍不過就 fail loud。exit 128＝ref 不存在，走上面的降級。detached HEAD 不影響（`--is-ancestor` 比的是 commit）。

  只按專案授權的發行流程更新分發分支；推同名工作分支只算快照。分支包含修改不代表宿主已載入。發布另依專案 RELEASE.md 驗證各宿主的快取雜湊、實際載入與回滾條件。

## 7. 兜底索引

先看專案的查詢、建索引與寫入權限。用本次新增或修訂的卡（含 `integrated_in` 回填）在現行工作樹核對目錄。SLE 管理的目錄可用 `python "${CLAUDE_PLUGIN_ROOT}/scripts/kb_index.py" check --root <專案根>` 查差異，獲准後用 `build` 更新。共用檔照原歸屬處理。目錄有列、內容可搜、其他工作樹也能讀，是三件事。目錄受版控而這一步重建出差異時，併入本次提交或補一個提交。

**專案指定後端或限制寫入時**依其契約處理。只准查詢就不重建。不適用的通用 helper 不跑。索引落後或無權更新，從既有現況指到原件並說清缺口。

**未另指定且獲准時**，向量鉤子預設未註冊。收尾在專案根前景執行，共用原鎖。已裝的 `mcall` 不健康時 `rsx_ref` 那段會失敗並記入 log，文獻段照跑。

```bash
python "${CLAUDE_PLUGIN_ROOT}/hooks/_run_index.py"
```

`rsx_ref` 走可用的 `mcall`。文獻有 `.rsx/literature/` 和 `scripts/rag_profiles.py` 契約就獨立索引 `literature_cards`、`literature_fulltext`、`project`，無契約略過，不回退 `mcall`。exit 3 表示撞鎖，等 60–90 秒重試一次。exit 1 表示索引失敗。exit 0 也可能略過或部分失敗，依本次輸出及 `.rsx/run/index.log` 分辨各路結果，缺一路不擋其他路。
