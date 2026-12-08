# I3 實作報告：研究面（Probe／EXP 邊界、研究技能清理）

工作樹 `C:/sle-redesign-claude`，未 commit、未 bump。只動 I3 擁有的檔；`scripts/check_goal_ledger.py` 與 `scientific-hypothesis-lifecycle-v1.md` 未動。

## 0. 需要主代理決定的一件事（阻擋項）

**範本移除預設判別段後，`check_goal_ledger.py --self-check` 在工作樹上會紅**（已實跑確認）：

```
check_goal_ledger.py line 4209: AssertionError: 範本的佔位原文過了非空檢查：['範本判別段 不存在或只有標題——…']
```

原因：`scripts/check_goal_ledger.py:4205-4210` 從 `templates/exp.md` 第一個 ```markdown 卡片 fence 抽「## 事前判別對照」段，斷言它是占位符。預設卡不再帶該段，抽不到。這不是帳本判定邏輯的問題（hypothesis-check 與 `_exploratory_lane` 都正確，見 §3），純屬 self-check 抽樣位置寫死。

提案補丁（4 行，已在暫存副本上套用並跑完整 `--self-check`，exit 0「全部情境通過」）：`redesign-evidence/claude/i3-selfcheck-patch.diff`。內容：(1) 加一條斷言「預設範本卡不得帶判別段」（這是新預設的回歸保護）；(2) 占位符斷言改抽範本新增的「選用段」fence（第一行以 `## 事前判別對照` 開頭）。需要的話由有權限改該腳本的一方套用（版本號另 bump）。

## 1. 改動表

| 檔 | 舊 | 新 | 理由 | 保留的保護 |
|---|---|---|---|---|
| `templates/exp.md` | 卡片預設帶「## 事前判別對照」段（與 exp:47 近乎逐字重複，且引用跨 repo spec） | 卡片不帶；新增「選用段：事前判別對照」獨立 fence，說明「只有重要科學假說確認性驗證或重要機制／因果驗證才加，加了就是確認級、須同時填 `hypothesis_refs` 或 `prereg_matrix_ref`」，內容規則指向 exp 設計站 | 解除最強早鎖（inv-research §3.5-1） | 帳本規則不變（有該段即確認級）；第 34 行 hypothesis_refs 說明改成「預設卡不帶該段」並保留「留空卻帶該段 → unknown」 |
| `skills/exp/SKILL.md` | :47 凍結範圍指向 spec 為唯一正本；:108 「照範本開的卡預設就帶該段所以預設要跑」 | :47 改指第 4 步「卡凍結」，並明寫「本段只在加上該節時適用」；機械旁證只在有 refs／prereg_matrix_ref／該段時才跑，預設卡不必跑（回 not_applicable） | 單一凍結正本；同步範本 | 順序（先寫觀察行再跑、跑完不改卡）、exit 2＝unknown、第四關說明全保留 |
| 同上 | probe 只能無結論 | 新增「探索通道」：probe／exploratory 結果可列為候選假說來源（標 exploratory＋路徑），可改方向／選題／提新假說；explore 可在授權內開 probe；永不當確認證據、不回填，確認要新預登記＋新資料 | 需求 2、B3 第 1、2 列 | exp:31 升級不豁免 prereg、不回填那條原樣保留 |
| 同上 | :76-83 起跑單備援整段在熱路徑 | 移 `skills/exp/references/preflight-fallback.md`（逐字搬），熱路徑留一句指標 | 條件才讀 | 觸發、六題、四欄、拒跑、開跑後全保留 |
| 同上 | :94 難度判斷與 council.md 重複、寫死 `CronCreate`；:97 兩次門檻與 debug 三次門檻並存；:111 抽查物證 | 難度指 council.md「選難度」；排程不寫工具名；:97 明寫「實驗檢驗連兩次失敗走本條、程式 bug 三次門檻在 /sle:debug」；:111 刪（內容被 :101-102 涵蓋） | 單一正本、消衝突 | 停損走雙臂裁決、超出授權走 autonomy.md |
| `skills/research-goal/SKILL.md` | :14「一次問完」；:20「載入並遵循 explore 的六動作」；固定句「使用者不在場，不向他提問，要問的改問雙臂」 | 中心思想 3 改為「先問會改變範圍或授權的題，其餘在 goal 內授權 AI 代決」；盤點改走 explore 循環（interactive 討論定案）；goal＝autonomous 授權載體並引用 `autonomy.md`；背景段加「寫明可代決類別，沒寫的不代決」；固定句改「岔路代決並記 AI-PROXY（依 sle:research-run）」（1195 碼元，上限 1200） | 需求 3 | 固定句仍逐字貼入、四段格式、判準事先定義的不可判定、不對最終文字跑審查 |
| 同上 | :32 審查等待分鐘數（日誌式實測）、:35 簽核語句與 :49 重複、:41 事故敘事、:43 GPT 互動長段、:83 `claude -p` 版本與日期 | 時長改「以當次 council log 為準」；:35 保留一句並指 preflight 備援檔；:41 刪事故敘述；:43 縮成指標（細節只留 ops 與 v1）；:83 刪日期版本 | 日誌式、重複 | 簽核語句仍在 goal 本文（:49）一次；GPT 互動不改固定句的聲明保留 |
| `skills/research-run/SKILL.md` | 23022 B；審查帳 :45-59 約 6.4K 行為說明；:25 跨 repo 絕對路徑；:40、:41 日誌數據與特定模型觀察；:43 時點性後備描述；:81 自家代決格式 | 18713 B；審查帳熱路徑只留原則＋入口（start／check 命令、獨立檔再凍結、post-hoc 不可撤銷、不換 run 目錄、FAIL 處置、記帳非防偽），其餘整段移 `references/ledger-ops.md`；:25 改「依目標專案的審查判別紀錄」；:40/:41 去數據與模型名；:43 指 council.md；「使用者不在場」改 autonomous／AI-PROXY（引用 autonomy.md，硬停改關路線）；新增「新路線先 probe 再決定是否正式化」；新增 Scout／原生角色不計任何席位一句；:34-36 補丁段壓成一條 | 需求 4、5、6 | 見 §2 |
| `references/ledger-ops.md`（新） | — | 原 :46-58 命令、時序、參數、輸出讀法，逐字搬移（僅去 `${CLAUDE_PLUGIN_ROOT}` 重複說明） | 登記／查帳才讀 | 全部帳本行為說明保留 |
| `references/execution-and-delivery.md` | :19 起跑單說明含日期與簽核重述 | 指向 preflight 正本與備援檔，開跑條件保留；:17 硬停措辭對齊 | 去重 | 先導「明顯過」、單外不開跑、關閉路線 |
| `references/hypothesis-lifecycle-ops.md` | 契約核對段含事故敘述；:27 案例敘事 | 規則全留，事故改一行回歸線索（`case-21.md`）；並註明該節「範本預設不帶，加了才是確認級」 | 日誌式 | 六種狀態語義、exit 語義正本、剝奪降級看欄位不看標籤 |
| `references/direct-seat-v2.md` | 「使用者 2026-12-01 取捨」「實跑教訓（日期、SiC 隔離）」 | 去日期與案例敘述，規則保留 | 日誌式 | 全部席位規則 |
| `skills/lit/SKILL.md` | 寫死 `C:/aeroscholar-cli/...`、debug Chrome :9222、PaddleOCR-VL、Sonnet | aero 先探測、`aero` 代稱；瀏覽器通道依專案／全域規則；轉檔引擎「依專案規則、不自選 OCR」；新增「專案規則優先（專案已規定文獻入口或禁用本技能則不執行）」；模型名改「中階模型」 | 消除與碩班規則的衝突（inv §2.13-4） | 識別碼誠實、搜尋故障不等於零命中、對帳等式、下載前告知 |
| `skills/debug`、`skills/fig` | — | 未動 | 逐行核過：無日誌式、無衝突；debug 三次門檻與 exp 的優先關係已由 exp 側明寫 | — |

## 2. §3.6 不可降級保護核對表

| 保護 | 現在在哪 | 狀態 |
|---|---|---|
| 預登記與凍結（exp:18/42/61/107；rr:38/56） | exp 原則 2、設計站 prereg 三欄、跑前 commit、「卡凍結」；rr 第 38 行、熱路徑「獨立檔再凍結／post-hoc 不可撤銷」＋ ledger-ops | 保留 |
| 不可回填（exp:31/47/106；ops:25；v1） | exp 升級不豁免 prereg、:47「探索後形成的預測只能標 exploratory」、「假設不回頭改」；新探索通道明寫不回填；ops:25 未動；v1 未動 | 保留（新增一處明文） |
| 保留測試只用一次 | exp「保留測試」＋ stats.md | 保留 |
| 負控制與基線 | exp 問③；stats.md；e-and-d 沉澱段 | 保留 |
| n 與多重比較 | exp 問④；stats.md | 保留 |
| runs 全記、誠實記錄、讀產物才收卡 | exp 原則 3/4、收卡四條 | 保留 |
| 不可判定只限一種 | rr 第 5 條（原文未動） | 保留 |
| 預算用完後不得免審交卷 | rr 同題預算用完條（原文保留，補「這時的探索就是 probe」） | 保留 |
| 審查席數、盲審、終驗 | rr 三關表、席位≠輪數條、終驗條（去日誌數據，四項任務保留）；direct-seat-v2 規則全留 | 保留 |
| 起跑單與先導 | exp 可偵測性＋速度體檢、備援移條件 ref；e-and-d 開跑條件 | 保留（備援移位） |
| 來源分級／識別碼誠實 | lit 原則 3（未動）；consolidate 非我擁有 | 保留 |
| L1／L2／L3 分級，探索不得規避更嚴三關 | ops:25 未動；rr 新增 probe 條明寫「升正式子題才適用三關、以新預登記確認」 | 保留 |
| 剝奪降級看欄位實質不看標籤 | ops:27（加「範本預設不帶，加了才是確認級」）；帳本程式未動 | 保留 |

## 3. 範本改動與帳本判定的相容性（先讀程式再改）

- `_has_causal_section`（正規化標題行比對）：預設卡無該標題 → 非 causal；`_card_lane`：`mode: exploratory` ＋無 refs／prereg_matrix_ref／該節 → `exploratory`。
- `hypothesis-check`：refs 為空且卡內文不含「## 事前判別對照」→ `NOT_APPLICABLE`、exit 0；帶該節卻無 refs → exit 2（unknown，符合範本說明）。
- 範本 frontmatter 的 hypothesis_refs 說明行仍含該標題字串，但判定只看內文（`_body_start` 之後），與改動前相同。
- 唯一受影響：`--self-check` 的範本抽樣（§0）。其餘 self-check 路徑（TPL_ACT 啟用範本 refs、`PREREG_SECTION` 綠燈案例）只讀 frontmatter 或自帶判別段，不受影響。

## 4. 量測（研究 goal 開工常駐，口徑＝inv-research §1：research-run＋execution-and-delivery＋hypothesis-lifecycle-ops＋exp，UTF-8 位元組）

| 檔 | 改前 | 改後 |
|---|---|---|
| research-run/SKILL.md | 23022 | 18713 |
| execution-and-delivery.md | 5134 | 5117 |
| hypothesis-lifecycle-ops.md | 15592 | 15307 |
| exp/SKILL.md | 20292 | 18748 |
| **合計** | **64040** | **57885（−6155，約 −9.6%）** |

其他：research-goal 16381→16612（+231，新增 autonomous／探索循環說明）；templates/exp.md 12137→11451；lit 9347→9353；新增條件參考 ledger-ops.md 6315 B、preflight-fallback.md 1713 B（只在登記查帳／備援時讀）。research-run 全檔 UTF-16 碼元 10342→（見下，遠低於 12500 上限）；research-goal 固定句 1195／1200。`release_verify.length_contract_problems` 回 `[]`。

## 5. 測試與輸出

```
python scripts/sle_init.py --self-check          → sle_init.py self-check OK
python hooks/test_qualification_guard.py         → self_check OK（9 組）
python scripts/check_goal_ledger.py --self-check（工作樹原腳本）
                                                 → 紅，AssertionError line 4209（§0，預期，已證實）
python scripts/check_goal_ledger.py --self-check（暫存副本套 i3-selfcheck-patch.diff，含最終範本與技能）
                                                 → 全部情境通過，exit 0（結果見檔尾）
python redesign-evidence/claude/i3-template-test.py
                                                 → OK: 預設卡 NOT_APPLICABLE/exploratory；加選用段 → causal 且 hypothesis-check exit 2
python -c "release_verify.length_contract_problems(...)" → []
```

離線測試 `redesign-evidence/claude/i3-template-test.py`：從範本抽預設卡 → 斷言無判別段、`_card_lane`＝exploratory、`hypothesis-check` CLI exit 0／NOT_APPLICABLE；再把選用段貼上 → 斷言變 causal、exit 2。臨時檔寫系統暫存。

## 6. 未完成／交給別人

1. §0 的 self-check 補丁需有權者套用，並與範本改動同一個提交（否則 main 上 self-check 紅）。
2. 起跑單政策分歧（inv §2.13-7）：`skills/autopilot/SKILL.md:45` 仍要簽四欄，research-goal／e-and-d 說遠端算力自證。這是 I2 的檔，也需使用者確認哪邊為準；我這邊的檔已統一成「指向正本、goal 內寫一次」。
3. `${CLAUDE_PLUGIN_ROOT}` 未替換說明：我擁有的 exp／research-run／lit 各縮成一句（已去 `C:/sle`），沒收斂成一份——技能各自獨立載入，指標無法證明安全。若 I2 在 about 提供一份，三處可再改成一行引用。autopilot 那份屬 I2。
4. 三關摘要仍在 research-goal 固定句與 research-run 三關表兩處：固定句要逐字貼進 goal、受 1200 碼元限制，無法只留指標；已讓固定句只放「分三關＋指令見 research-run」，風險＝兩處漂移，靠 research-run 為正本。
5. 沒做：execution-and-delivery 的 RAG／圖譜票根六觸發點降頻（是否為硬 gate 未知，inv 也建議不擅自降級）；:4000／:1200 碼元驗長、EXP 編號、repro 四欄程式化（需改腳本）。
6. 版本號、manifest、commit 由主代理統一做；改了可分發技能，pre-commit 會要求 bump。

## 7. 收尾補記

- 暫存副本（套 i3-selfcheck-patch.diff＋最終範本與技能）`check_goal_ledger.py --self-check`：「全部情境通過」，exit 0。工作樹原腳本仍紅（§0）。
- lit 已無任何 `C:/aeroscholar-cli`、:9222、PaddleOCR、Sonnet 字面（`grep` 僅剩「需安裝 aeroscholar-cli」提示語）；`prompts/lit_ingest.md` 未動。
- 換行：exp、lit 原為 CRLF（保留），其餘 LF；`git diff --stat` 僅顯示實質改動，`git diff --check` 無問題。
- research-run 全檔 8331 碼元（上限 12500）。
