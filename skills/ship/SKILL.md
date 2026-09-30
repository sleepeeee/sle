---
name: ship
description: 接收已完成的 plan，自動實作、審查、驗證、歸檔與索引（autopilot 期間只跑到第 4 步，有閘門時含閘門處理）。plan 完成後直接呼叫；使用者說要實作、跑 apply、把 change 做完或收尾歸檔時也用。
---

# sle / ship — 做 + 收尾

前提：`/sle:plan` 已完成並交接，使用者不需再次確認（例外：有正式開跑閘門時，第 4 步後要使用者點頭才開跑）。第 6 步寫入 `.rsx/`，專案沒有 `.rsx/` 先跑 `/sle:init`。

> **autopilot 期間只跑第 1–4 步**（第 4 步 `openspec validate` 通過後，有閘門時含閘門處理，即停手產出收尾報告）——下方七步表的第 5、6、7 步各自帶就地警語，MUST NOT 執行。細則見 `skills/autopilot/SKILL.md`。

七步順序建立在 OpenSpec 的生命週期上。順序調換的後果是具體的：spec delta 會套用在還沒被審過的實作上，或是沒過 `validate` 的 change 被歸檔進 archive。

| # | 步驟 | 完成條件 |
|---|---|---|
| 1 | **實作** — `opsx:apply` 照 `tasks.md` 做 | 測試過；同一測試連兩次失敗且假設可能錯 → PAUSE |
| 2 | **審實作** — `/sle:review` | 所有要求席位 `PROCEED` |
| 3 | **漂移掃描** — `/sle:drift-hunt` | 落檔 `.rsx/drift-hunts/`，finding 修正或記錄 |
| 4 | **機械關卡** — `openspec validate <change> --strict` | 通過（openspec 未配置 → 人工對齊，不死鎖）；有閘門時接著處理閘門 |
| 5 | **歸檔** — `opsx:sync` → `opsx:archive` | 兩者皆執行 |
| 6 | **產出捕捉 + commit** | Finding/ADR/REF、status.md、log.md 寫完再 commit |
| 7 | **兜底索引** | mcall 不可用 → 略過，不卡收尾 |

> 上表第 5、6、7 步在 **autopilot 期間 MUST NOT 執行**（見各步就地警語）。

第 2、3 步是讓別的模型來看這次的 diff。跳過它們，這份改動就沒有任何外部視角看過——自己讀自己剛寫的程式碼，抓不到自己當初想錯的那個點。若真判斷某步不適用，明說是哪步、為什麼，讓使用者決定，不要默默略過。

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換，如 Codex 環境）：plugin 根 = 本 SKILL.md 所在目錄的上上層；先組出絕對路徑再執行，不要把含未替換變數的命令丟進 shell。

## 1. 實作

`opsx:apply` 照 `tasks.md` 做。實作中冒出可跨 change 重用的發現，當下照 explore「知識錨定」的門檻與卡型寫卡，不等第 6 步（autopilot 期間不落檔，改記進收尾報告）。debug 卡住時按順序查根因，不憑感覺調參：重現 → 最小化 → 看中間輸出 → 對齊 prior work / 文件 → 回 `.rsx/knowledge/` 既有 REF。

plan 若在第三輪把低風險 `CONDITIONAL` 殘項寫進 `tasks.md`，照一般 task 完成並驗收。那不是豁免第 2 步的實作 review。

**FAIL→PAUSE**：同一測試連兩次失敗、且假設可能本身就錯 → 停掉調參 loop，列「假設 vs 實測」衝突表，派子代理從理論／參考實作／替代策略多角度驗證，整合後才改 spec 或實作。無限試下去只會把錯誤假設埋得更深。

**autopilot 分流**：非 autopilot 期間本節行為不變。autopilot 生效期間 FAIL→PAUSE 改為「記錄後再試」而非終止，且**整個 ship 只跑到第 4 步 `openspec validate` 為止（有閘門時含閘門處理）**——MUST NOT 進第 5 步 `opsx:sync`／`archive`，MUST NOT 執行下方第 2 步的 `git add -N` 或任何 index 寫入；閘門的 `PAUSE` 不適用「記錄後再試」（見第 4 步後閘門段）。細則見 `skills/autopilot/SKILL.md`。

**實作派便宜模型 executor**：本步預設 `Agent(subagent_type="executor")` 照 `tasks.md` 執行——`executor` 角色已固定 `model: sonnet`，顯式帶 `subagent_type` 名稱才會吃到這個綁定，不要落到沒綁模型的 `general-purpose` 而默默繼承主代理當下的模型。主代理給 tasks、驗收 diff、把關測試。四種情況收回主代理自己做：

- 單檔、無邏輯分支的小修訂——派工開銷大於節省
- 派發失敗或環境不支援子代理
- 涉及架構級判斷、高風險操作，或需要權限互動
- executor 測試失敗且不是單純語法修復——防便宜模型盲目調參

子代理在獨立 context 工作、主代理無法中途攔截，所以派發 prompt 要寫明退回條件，特別是「測試失敗即停、回報而非自行多輪試錯」。第 2 步之後一律主代理執行。

**多檔同步先列清單**：改動涉及多檔一致（版本號、描述、README、模板等）→ 動手前先列完整清單，change 內追加成 task、ad-hoc 則在對話列出。邊做邊補一定會漏掉最後一兩個檔。

**含訓練 / 評估 / 數值實驗的 task** → 走 `/sle:exp` 慣例（設計站 → 開卡 → 跑 → 收卡）。

**本步不花錢，不執行閘門與閘門後 task**：正式開跑閘門 task 與標「閘門後」的 task 在本步一律不做（executor 派工與 `/sle:exp` 路徑同）；只做建置與先導，閘門留到第 4 步之後。開跑腳本的入口檢查（讀先導判定值、不合格拒跑）屬建置，本步寫好並拿不合格判定檔實測一次拒跑（不會真的送出）；先導跑完後由主代理把起跑單六題與先導原文填進 change 目錄的起跑單檔。

## 2. 審實作

跑 `/sle:review`，`{{USER_FOCUS}}` = 「挑實作毛病：是否符合 proposal、是否漏 tasks 項、邊界 case、是否誤砍既有功能」。

`REVIEW_INPUT` 走 file-path mode：

```bash
git add -N <untracked-in-scope>        # intent-to-add，讓新檔出現在 diff（autopilot 期間 MUST NOT 執行，改用絕對路徑清單傳給審查臂）
mkdir -p <cwd>/.rsx/run/tmp            # init 不預建 ignored 目錄
git diff HEAD > <cwd>/.rsx/run/tmp/<change>-diff.txt
```

`REVIEW_INPUT` 列改動檔絕對路徑 + 上面的 diff 暫存檔路徑 + 改動摘要（≤300 字）+ focus，不貼 diff 全文。

review 回 `PAUSE` 代表審查沒有真的執行（環境或席位故障），先修執行環境再重跑，這不算審查輪；`COMPLETED` 只表示流程跑完，放行要看 `verdicts` 每一席。

**最多兩輪**：第一輪跑完整 review；席位有非 `PROCEED` 的 finding 就修，修完只重審該席位＝第二輪（第一輪計入，只計本次 invocation 實跑的輪數）。兩輪內全席 `PROCEED`、或兩輪用完，都不再詢問使用者，往下走到歸檔。兩輪用完仍有 finding 時，歸檔前先分流，判準同 plan 第 4 步：只剩具體、局部、可逆的 Minor `CONDITIONAL` → 記進第 6 步的 log／commit 訊息後繼續；任一 `FAIL`、Critical/Major，或涉及權限或秘密、資料破壞、不可逆 migration、對外契約破壞、金錢或外部系統副作用 → `PAUSE`，列證據與所需決策。autopilot 期間本上限不適用，改由 autopilot 的降級階梯控制。

## 3. 漂移掃描

跑 `/sle:drift-hunt` 找實際漂移：寫死的舊路徑、失效引用、新舊相容問題。同樣 file-path mode，重用第 2 步的 diff 暫存檔（或重新生成，記得先 `mkdir -p`）。

落檔 `.rsx/drift-hunts/<change-name>.md`，同 change 重跑加序號 `-2` / `-3`。主代理依 type 分流驗證後修正或記錄。drift-hunt 提供資訊，放行判定在第 2 步。

**probe `Reviewed` 寫回**：掃描觸及實驗目錄（`.rsx/sle.lock` 的 `experiments_dir`，未設定時為專案根 `experiments/`）的 `probe-<slug>/` 時，若核實無未解 confirmatory 宣稱或已完成升級，由 ship 主代理（不是 drift-hunt 的子代理）寫回 `Reviewed: yes`；發現未解宣稱則維持或補 `Reviewed: no`，並當成本步要處理的漂移項。

## 4. 機械關卡

`openspec validate <change> --strict` 通過。openspec 不在或未配置 → 人工合規對齊，不讓 ship 死鎖。

**正式開跑閘門**（change 有閘門 task 才做；起跑單（正本 `~/.agent-rules/shared/costly-run-preflight.md`；不存在時用 `/sle:exp` 可偵測性段的備援））：本步通過後、第 5 步之前——

- 把起跑單（含先導原始結論行）連同第 2 步殘留的 finding 給使用者看。使用者明確回覆同意才開跑，原話記入起跑單檔；沉默與概括授權不算，沒點頭 → `PAUSE`，MUST NOT 進第 5 步。
- 點頭後先記下工作編號、排中途檢查，才算開跑；開跑後可結束回合，由中途檢查或完成通知叫醒後接續，跑完做「閘門後」task，再進第 5 步。
- 恢復時先查起跑單已記的工作編號，MUST NOT 重送已送出的計算。
- 先導不合格 → `PAUSE`，MUST NOT 為過關重跑先導或改判準（程式崩潰沒產出判定屬一般除錯；先導判出不合格之後的任何重跑，都要使用者同意）。
- autopilot 期間只在使用者啟動時簽好的條件式起跑單範圍內開跑，否則停在閘門；閘門停等不適用「記錄後再試」，細則見 `skills/autopilot/SKILL.md`。

## 5. 歸檔

`opsx:sync`（套 spec delta）→ `opsx:archive`。

**autopilot 期間 MUST NOT 進入本步**——第 4 步 `openspec validate` 通過後（有閘門時含閘門處理）即停手、產出收尾報告（見 `skills/autopilot/SKILL.md`）。

## 6. 產出捕捉 + commit

> **autopilot 期間 MUST NOT 進入本步。** 第 4 步 `openspec validate` 通過後（有閘門時含閘門處理）即停手、產出收尾報告。
> 本步的 `git add` / `git commit` 與 Finding／log 落檔都超出 autopilot 的權限邊界
> （只改工作樹檔案、不寫 git index、不 commit）——該記的東西全部進收尾報告，不落檔。
> 見 `skills/autopilot/SKILL.md`。

- **判定過程中寫的卡**：列出本次 change 從 explore 到現在當下寫的 REF／Finding，逐張判定——`status: tentative` 的 Finding 依實測改為 `confirmed` 或 `disproved`；`source: inferred` 的 REF 驗證後改寫 source，驗證不了就標 `status: deprecated`。已判定的卡照原狀保留，不重寫內容。
- **Finding**（有門檻）：限「失敗根因 / 驗證缺口 / 設計債 / 使用者決策 / 可重現缺陷」。普通完成摘要不入 Finding，那會變成 RAG 噪音。符合就照 `${CLAUDE_PLUGIN_ROOT}/templates/finding.md` 寫 `.rsx/findings/F-NNN-<topic>.md`。
- **推翻原假設或方向轉向**：Finding 標 `status: disproved`、被取代的 ADR 標 `status: superseded`。誠實記，不藏。
- **ADR / REF 兜底**：架構級決策 plan 階段沒記、或實作中才學到的可重用知識，在這裡補（照 `templates/adr.md`、`templates/ref.md`）。
- **實驗彙整**（實驗目錄存在才做）：掃本 change 的卡，加上 `change: ad-hoc` 且 `integrated_in` 為空或等於當前 change 的無主卡，產出三項——死路清單（failed/aborted，或 done 但無 Finding/next 引用**且沒有任何卡以它為 `parent`**——有子卡或 `decision: promote` 就不是死路，MUST NOT 因為贏家卡自己的 `next` 沒回填就把它列進去）＋原因、升級評估（「具體數據＋影響決策」才建 Finding 並引用 EXP id，沒有就明示「無升級」）、done 卡比較摘要表（≤1 張就明示「量不足、略過」）。彙整完回寫各卡 `integrated_in: <change-name>`，之後的 ship 才不會重複彙整。結果落既有載體（對話總結＋log.md＋達門檻的 Finding），不另建彙整檔，也不改 EXP 卡的結果欄。
- ID 接該專案 `.rsx` 既有流水（max+1），填模板必要欄即可，不回填雙向 crossref。
- 沒有符合門檻的發現就不寫檔，留誠實的 commit message 與一句話即可。
- **BACKLOG parking**：冒出「值得做但現在不做」的 follow-up → 記 `.rsx/notes/BACKLOG.md` 的 `48hr-followup` 區（pipe table 一列）。
- **status.md**：讀 `.rsx/notes/status.md`，切 MISSION 段與 TACTICAL 段。四個 marker（`<!-- MISSION_START -->` / `<!-- MISSION_END -->` / `<!-- TACTICAL_START -->` / `<!-- TACTICAL_END -->`）必須各出現一次、順序固定、不在 code fence 內；任一不滿足就 fail loud 不寫回，寫壞了交接就斷了。MISSION 段原樣回寫（只有使用者這次定下或變更 milestone 才動），TACTICAL 段整段覆寫。內容要自足：引用的問題、結論、待辦、警告寫全文，新視窗只讀 status.md 就能接手。
- **log.md**：本次工作日誌段（`## YYYY-MM-DD <change>` + 內容）用腳本 prepend：

  ```bash
  cat <<'EOF' | python ${CLAUDE_PLUGIN_ROOT}/scripts/prepend_log.py .rsx/notes/log.md
  ```

  不要 Read 整個 log.md 再拼接寫回——log.md 大的時候會踩到工具截斷，尾部歷史被靜默抹掉。

- **版本化分發產物**：專案含 `plugin.json` / `package.json` / `pyproject.toml` / `Cargo.toml` 這類 manifest → commit 前確認版本已 bump。sle 自身有四份宿主 manifest（`.claude-plugin/plugin.json`、`.codex-plugin/plugin.json`、`gemini-extension.json`、根目錄 `plugin.json`），version 須同時 bump 到同一版號，缺一份該宿主就載到舊版。**description 也 SHALL 四份同步**（外加 `.claude-plugin/marketplace.json`）——它是各宿主唯一對外可見的變更說明，不同步就會對外宣告這一版其實沒有的東西（2026-09-19 實測踩過：規則刪掉了，五份 description 還在宣告它存在，兩席審查同時抓到）。**description 內容 SHALL 與最終實作核對過**，不能只驗五份彼此相同。沒 bump 的話分發快取不會更新，改動不會生效。
- commit：`git add -A && git commit -m "sle ship: <change>"`。

## 7. 兜底索引

> **autopilot 期間 MUST NOT 進入本步**（同第 5、6 步：第 4 步通過後，有閘門時含閘門處理，即停手）。

`hooks/post_tool_use_index.py` 已在知識卡寫入當下背景做增量索引；本步確保這次 ship 的所有卡（含批次回填 `integrated_in`）都進索引。

`mcall doctor` 通 → 前景呼叫同一支 helper（與 hook 共用同一把鎖）：

```bash
python "${CLAUDE_PLUGIN_ROOT}/hooks/_run_index.py"
```

helper 內建 scan dirs 與平台分隔符處理，不需手拼 `RSX_RAG_SCAN_DIRS`。exit 3 = 撞上 hook 背景索引（helper 已輪詢 60 次仍撞才回此碼），等 60-90 秒重試一次；exit 0/1 = 已執行完成（1 = rsx_ref 與 literature 皆失敗，查 `.rsx/run/index.log`）。indexer 自帶 VRAM 餘裕守（`RSX_INDEXER_MIN_FREE_VRAM_GB`），不會吃滿顯卡。

**文獻索引為專案感知分派**：專案有 `scripts/rag_profiles.py` 契約 → 文獻索引走該腳本的三個 profile（`literature_cards`／`literature_fulltext`／`project`），與 mcall 無關；MUST NOT 回退呼叫 `mcall vec index --source-type literature`。無此契約 → 文獻索引略過，`.rsx/run/index.log` 記一行「本專案無 RAG profile 契約，已略過索引」。rsx_ref（規則／決策／Finding）索引仍走 mcall，兩段互不阻擋——`mcall` 缺席只讓 rsx_ref 那段略過，有 `rag_profiles.py` 契約的專案文獻索引照常執行。

`mcall` 不在或 doctor FAIL → rsx_ref 索引略過，印一行：`[RAG 索引略過：mcall 不可用，知識仍可 grep；要建手動跑上面指令]`；若專案有 `rag_profiles.py` 契約仍照常跑文獻索引那三個 profile。sle 不直接碰 GPU / bge-m3 / ChromaDB，全交 mcall 或該專案自己的 rag_profiles 契約。

## 出口

- 一句話：做了什麼、結果、有沒踩坑、留了哪些追溯。
- 一句 retro：這次哪裡做不好 / 下次怎麼改 / 哪段可自動化。
