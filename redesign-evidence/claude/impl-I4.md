# impl-I4：審查類技能載入成本與規則清理

基準 `de65d8d`（v0.9.43），工作樹 `C:/sle-redesign-claude`。未 commit、未 bump、未動 scripts/、未派任何臂。

## 1. 改動表

| 檔 | 舊 | 新 | 理由 | 保留的保護 |
|---|---|---|---|---|
| `skills/about/references/council.md` | 71,547 B 單檔，目錄＋第一節分診表在最前，派發細節散在各處 | 38.8 KB「派發版」：新增**派發卡**（鎖、dispatch-plan、難度、CLI 臂參數、網頁席位、等待、merge-log、出事指向、`${CLAUDE_PLUGIN_ROOT}` 未替換處理、muse 差異）＋臂路由／選難度／撞額度牆處置／exit code／政策閘門三類拒絕／網頁席位（何時派、前置、指令、outcome 表、席位計數單位、合併派發、降級）／降級階梯／file-path mode／**派發閘門**／muse 例外。保留舊節名 stub：「第一節」「環境變數與 CLI 覆寫」「log 與 trace 位置」 | review／drift-hunt／muse 每次派發都被指去讀整份 71 KB；故障分診實際只在出事時需要 | 席位計數單位、required 席 PAUSE、補位不冒充、同源揭露、gemini 不得 gpt、exit 8 不補位、`--scan-root` 契約、延續審查非盲審 全部原文保留 |
| `skills/about/references/council-triage.md`（新） | — | 31 KB：原第一節（live log 紀律、環境覆寫、十條分診表、三欄位）、額度探測細節、claude 臂席位規格／錢包／`--live-arm`／成本、Headroom、健康探針、唯讀席位實作細節、環境變數表、log 與 trace 位置 | 「exit 非 0、掛住才讀」的條件檔 | 原文逐字搬移（只改數處內部相對指引：「見下」→指到實際檔／節） |
| `skills/about/references/council-web-ops.md`（新） | — | 9.8 KB：網頁席位的驗證與保存、暫時性橋接錯誤、交叉辯論、RESULT_LOST 與帳本取捨、查是否真交付、冷卻、接續同一對話、橋接限制 | 用到才讀 | 原文逐字搬移；主檔留「延續審查須標明、不當獨立證據」一段 |
| `skills/review/SKILL.md` | 9,058 B；1a 單 bullet 約 1.3 KB、步驟 2 約 1.5 KB 重抄派發流程、補位段重抄手冊 | 7,074 B；1a／1b／步驟 2／補位改指「派發卡」「撞額度牆時的處置」「降級階梯」；`PLUGIN_ROOT` 字面段刪（正本在派發卡第 8 點） | 派發流程只留一份正本 | 不自審、required 席 PAUSE、延續審查須標明、單臂壞了直接 PAUSE、補位不冒充、`orphan_reap_failed` 固定 PAUSE、六欄位結果區塊、抽一條 finding 回 grep、各席一致 PROCEED 的共享盲點自問、SCAN_ROOTS 不得缺 |
| 同上（衝突） | 「不要求固定標題」vs `adversarial_review.md` 固定格式；「plan 累計三輪」寫死 | 改成「prompt 格式是便於歸類的建議、不是通過條件，體例不同不判未產出」；輪數改「以政策 `max_rounds` 為準」 | inv-core 衝突 4、2 | 三值 ≥7／5–6／<5 不變 |
| `skills/drift-hunt/SKILL.md` | 6,145 B；步驟 2 重抄難度＋換池＋政策鎖＋dispatch-plan 指令 | 5,660 B；改指派發卡；`PLUGIN_ROOT` 句改指派發卡第 8 點；修 1 個簡體字（「对」） | 同上 | `.rsx` 機械清單規則、連結不展開、run/council／run/tmp 只看 metadata、重大漂移納入 review 裁決、不擋路 全保留 |
| `skills/muse/SKILL.md` | 4,610 B；description 與內文「explore 第 5 動作固定跑一次」 | 4,585 B；改「explore 只在有競爭方向、且多一個異質視角值得其成本時才叫（單點查證或方向已清楚就不叫）；research-run 第一關 muse 規則不受影響」；難度／換池／`PLUGIN_ROOT`／dispatch-plan 指令改指派發卡與 council.md | 任務第 2 點 | 找不同來源、只聊天不動檔、想法與事實分開、先告知花額度、降級揭露、結果只當線索不出 verdict 全保留 |
| `skills/about/references/policy.md` | 7,820 B | 7,893 B：「技能怎麼用」第一條加指向派發卡 | 單一入口互指 | 全不變 |
| `skills/init/SKILL.md` | 3,288 B；0.8.85 版本史式段落、`PLUGIN_ROOT` 帶 `C:/sle` | 3,045 B；舊 latest.md 段濃縮成一句手動步驟（四個 marker、log 首行規則保留）；`PLUGIN_ROOT` 句去掉機器路徑 | 歷史可歸檔、📍硬編碼 | marker 與 log 首行規則、commit 只提交明確路徑 |
| `skills/rigor/SKILL.md` + `references/lenses.md` | rigor 5,327 B；含 600 B 出處清單；「同一路線連兩次沒進展」 | rigor 4,819 B；出處清單搬到 lenses.md 末「出處」節；「連兩次」→「沒進展」（換路線門檻本來就寫「依情境技能」，不再與 ship 的兩次、debug 的三次打架） | 歷史可歸檔、衝突 3 | 核心七步、證據與誠實段、第十二節強制讀 |
| `prompts/adversarial_review.md`、`prompts/drift_hunt.md` | 事故句帶日期 `2026-10-25` | 規則不變，去日期（「曾有…」）；**佔位符、固定字串、「至少 10 處」、ponytail 句皆未動** | 歷史理由 | 唯讀禁令、禁 commit／push |
| `prompts/muse.md`、`prompts/lit_ingest.md` | — | 未改 | muse.md 是自足 prompt；lit_ingest 的 `C:/sle/templates/lit.md` 要 I3 的 lit SKILL 配合才能換，見第 5 節 | — |

規則清冊處置摘要：合併＝難度＋gemini 換池句（4 檔→council.md 一處）、dispatch-plan／policy-run-id／等待／merge-log 流程（review／drift／muse 3 份→派發卡）、`PLUGIN_ROOT` 字面段（review／muse／drift／init 4 處→派發卡第 8 點，init 留一行因它不讀 council）；移條件 reference＝council 故障分診／claude 臂錢包／環境變數表／Headroom／健康探針／唯讀席位細節→triage，網頁席位維運細節→web-ops，rigor 出處→lenses；歷史歸檔＝init 版本史、事故日期；**刪除：無**（沒有哪條我能證明安全，故只搬不刪）。

## 2. 載入量測（口徑：整檔位元組；沿用 inv-core）

| 情境 | 改前 | 改後 | 降幅 |
|---|---|---|---|
| plan 一輪審查（review＋drift-hunt SKILL＋兩 prompt＋council.md＋policy.md） | 102,398 | 67,242 | 34.3% |
| 加上 plan SKILL.md 10,793（I2 的檔，未動） | 113,191 | 78,035 | 31.1% |
| 單獨 muse（SKILL＋prompt＋council.md） | 77,644 | 44,881 | 42.2% |
| 單獨 drift-hunt（SKILL＋prompt＋council.md＋policy.md） | 89,269 | 56,111 | 37.1% |

若只按節讀（派發卡到降級階梯）council.md 約 32.6 KB。誠實限制：預設政策每輪都派 ChatGPT 網頁席位，所以「網頁席位」節與 outcome 表仍是每輪必讀，council.md 難降到比 ~39 KB 更低；再降要把 outcome 表也條件化，但那會讓每輪多一次讀檔，我沒做。出故障時才多讀 triage 31 KB。

## 3. 佔位符與固定字串

council.py 本身不讀 `prompts/*.md`（範本由主代理填，council 只在派發後檢查殘留 `{{…}}` → `PLACEHOLDER-LEFT`，scripts/council.py:4682）。比對改前（HEAD）與改後的佔位符集合：

```
adversarial_review  {{REVIEW_INPUT}}×2 {{TARGET_LABEL}}×2 {{USER_FOCUS}}×2  一致
drift_hunt          同上                                                       一致
muse                {{CURRENT_THINKING}}×2 {{PROBLEM_AND_GOAL}}×2              一致
lit_ingest          {{DISPATCH_JSON}}×2 {{TOPICS_CONTEXT}}×2                   一致
git diff --stat -- prompts scripts → 僅 adversarial_review.md、drift_hunt.md 各 1 行（去日期），scripts/ 0 變動
```

council.py:67 引用的 council.md「環境變數與 CLI 覆寫」仍存在（stub 指向 triage）；research-run 引用的「派發閘門」、各技能引用的「選難度」「第三席」「網頁席位」「降級階梯」節名仍在 council.md。所有 .md 相對連結檢查 0 斷。

## 4. ponytail 句位置（未刪，留給使用者決定）

- `prompts/adversarial_review.md:38` 「注意：要符合ponytail理念」
- `prompts/drift_hunt.md:19` 「- 要符合 ponytail 理念。」
- `prompts/muse.md:26` 「注意：要符合ponytail理念」

三處都是使用者個人偏好進了會分發的 prompt。處置選項：(a) 刪；(b) 改成 plugin 設定可插入的選用片段；(c) 保留。我沒動。

## 5. 測試

```
python scripts/council.py --self-check      → "council.py self-check OK"（exit 0，約 3 分鐘）
python scripts/sle_policy.py --self-check   → "sle_policy self-check OK"
python scripts/review_pin.py --self-check   → "[review_pin] self-check OK（含 T-R8-03 …／T-R8-05 …）"
python scripts/council_stats.py --self-check→ "council_stats.py self-check OK"
python scripts/release_verify.py --self-check → 已啟動，我結束前未見完成輸出，**結果未確認**（此項不在要求清單，是我額外為 rigor 長度契約與 L3 分類加跑的）
```

這些 self-check 不讀技能或 reference 文字，所以只證明沒碰 scripts；技能文字本身的驗證是上一節的佔位符與連結比對，不是程式級保證。

## 6. 未完成／要別線或使用者處理

1. **I2 擁有的檔仍指舊結構**：`skills/about/SKILL.md`（description 與第 10 行「council.md 第一節」→ 應改 `council-triage.md`）、`README.md:64`（環境變數、故障分診、log 位置在 triage）。stub 讓舊指引不致斷，但會多一跳。about SKILL description 把失敗分診表寫進去，可順手縮。
2. **explore／about 的「第 5 動作固定跑 muse」措辭**在 I2 的檔，我只改了 muse 端；兩端要一致。
3. **`prompts/lit_ingest.md` 兩處 `C:/sle/templates/lit.md` 硬編碼**未動：換成 `${CLAUDE_PLUGIN_ROOT}` 在子代理端不會被替換，要 I3 的 lit SKILL 派發時把絕對路徑帶進派發單才能改。
4. **`scripts/release_verify.py:37` 的 L3 判定正則只列 `council\.md`**：新增的 `council-triage.md`／`council-web-ops.md` 不會被判需要實呼證據（`council-web-v1.md` 本來就也不在）。是否要納入屬 scripts 範圍，我沒碰。
5. **rigor 的固定數字**（至少三個視角、至少兩個競爭解釋）未改「依題」：它是研究面強制載入的核心，沒有證據證明放寬安全；留給主代理與使用者。
6. **研究帳本席位計數規則**文字原樣搬進新 council.md（未改一字），但 `research-run` 若有人只讀 triage 會讀不到——它在主檔「網頁席位」節，不在 triage。
7. 工作樹同時有其他線在改（`git status` 可見 plan／ship／scouts 刪除等），我只動了第 1 節表列的檔。
