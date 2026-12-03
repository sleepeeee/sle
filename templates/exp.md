<!--
sle EXP 卡模板（/sle:exp 開卡規格 SSOT；卡＋config.yaml 合一檔，沿 lit.md 模板慣例）
只定 schema；流程、紀律與探針規則見 skills/exp/SKILL.md。
三層定位：EXP = 過程層（可多、可失敗、永不刪）｜ Finding = 決策層（supports_findings 直接指 F-NNN）。
-->

# EXP 卡 — 實驗記錄（一實驗一卡，陪它走完一生）

## 批次探針 `probe-<slug>/README.md`

實驗目錄根的白名單、探針升級與 `Reviewed` 的寫回規則見 `skills/exp/SKILL.md` 第 0 步；這裡只定 README 格式。

```markdown
Trigger: <為何開這一批的具體觸發事件>
Status: active | concluded | promoted-to-EXP-<NN>   # `<NN>` 是占位符；升級時 MUST 替換為實際 EXP 編號，例如 `promoted-to-EXP-01`，不可留字面 `<NN>`
Reviewed: no | yes                 # Status 首次變為 concluded/promoted 時加；active 不需要
```

### 正式 EXP 卡

（複製後替換 `<>`；存於實驗目錄的 `EXP-NN_<slug>/`）

### `EXP-NN.md`

```markdown
---
id: EXP-<NN>                      # 全域流水號；主代理串行分配（掃實驗目錄現有卡含 status: running 者，取最大號 +1）
change: <openspec change name>    # ad-hoc 呼叫填 "ad-hoc"；升級為正式 change 後此欄 MUST NOT 改（歷史誠實）
status: pending                   # pending | running | done | failed | aborted
                                   # 狀態機：pending→running→done|failed|aborted；沒答到的 run 卡維持 running、runs 記「無效：原因」
mode: exploratory                 # exploratory | confirmatory —— 深度分級（六問全過或僅①②）見 skills/exp/SKILL.md 設計站
references_to: []                 # 基於哪些 LIT-/REF-/EXP-
supports_findings: []             # 佐證哪些 F-NNN；本專案沒有獨立的斷言層，Finding 即決策層；n<3（tentative）SHALL 為空
hypothesis_refs: []               # 重要科學假說適用時 SHALL 填，每筆三欄（見下）；缺任欄或缺 prereg_matrix_ref → validator 回 unknown。validator 只回報資格（exit 0 合格／1 宣稱與實況不符／2 缺件或無法判斷），是否放行由呼叫端與審查席決定——本範本不宣稱它會阻止任何事（帳本第四關會重驗它並要求回報檔存在，但放行與否仍由第四關連同交付集合一起判）。沿用該專案**實際存在並被使用**的假說紀錄類型，MUST NOT 新建平行庫；專案標準文件定義了某層不代表它可用——目錄、實例、驗證器三者都實測存在才算，缺任一就改用實際承載假說的紀錄並在卡上寫明缺口。一般工程、只比較方法效能、未驗重要科學假說且不主張機制／因果的確認性實驗及純探索 SHALL 留空，並連同卡內「## 事前判別對照」段一起刪掉（該段只對重要科學假說適用；留著它等於宣稱有判別預測）（validator 回 not_applicable、exit 0；留空卻同時留著「## 事前判別對照」段或填了 prereg_matrix_ref → unknown，那代表你有判別預測卻沒有假說）。「該不該填」由審查席判，不是 validator 判。
  # - record_id: ""               # 上層紀錄的 ID（≤96 字元，無 / . 空白）：validator 找紀錄的目錄清單以 `skills/research-run/references/hypothesis-lifecycle-ops.md`「證據追溯與失效傳播」段為正本，本範本不重複那份清單（從前重複寫過一次，就漂移成「本專案沒有那層」與「去那層找」並存）。放在那些目錄之外的紀錄，預檢要帶 `hypothesis-check --record-dir <目錄>`（可重複）才找得到；這個旗標**只動預檢入口**，帳本第四關不認它，紀錄放三目錄外照樣判缺件不放行。與實際格式不符或查無此紀錄 → validator 回 unknown，等於自創平行編號
  #   revision_ref: ""            # 不可變快照：<完整 commit SHA>/<repo-relative path>#<blob SHA-256>；須能 checkout 回讀；填分支名或 HEAD 視為可變 → unknown
  #   status_ref: ""              # 同快照狀態：<與 revision_ref 同一 commit>/<同 path>#<blob SHA-256>/status；commit 不同即狀態與判讀不同源 → validator 回 mismatch（exit 1，不是 unknown）；快照還必須就是 record_id 那份紀錄本身，指到別的檔案會被擋
  #   historical_only: ""         # optional：填 true＝這筆只作歷史 as-run 佐證，不撐當前主張。快照與現行狀態不同時，只有填 true 才不擋（yes／1 不算，值域不比範本寬）；不填而狀態已變 → validator 回 mismatch（填了 hypothesis_refs 就是當前依賴）。不擋不等於合格：該筆的 current_dependency_eligible 仍是 false——歷史可重現與現行依賴合格是兩件事，別把 exit 0 讀成可以拿去撐當前主張。誰有資格這樣宣稱由審查席判定，validator 不驗其真偽（本機無可信時序來源可查），但它 SHALL 照常輸出兩個狀態讓審查者看得見。validator 也不判斷 status 本身是不是能支撐結論的狀態（各專案狀態詞表不同，無機械依據）——引用一個已反駁的假說對不對，屬審查席判定
prereg_matrix_ref: ""             # 上方「事前判別對照」內嵌本卡時留空；另存於等效正式紀錄時引用其固定快照，格式同 revision_ref
integrated_in: ""                 # optional：ship 收尾實驗彙整的幂等標記（AI 回寫，回填目標 change name；user 不用管）
prereg:                           # mode: confirmatory 開卡時 SHALL 填齊三欄；缺任一 → 自動降 exploratory 並明示
  primary_metric: ""              # SHALL == 同資料夾 config.yaml 的 primary_metric
  success_threshold: ""
  stop_rule: ""
repro:                            # 跑實驗時 AI 順手擷取代填，人零成本；MUST NOT 留白待事後補
  code_commit: ""                 # git rev-parse HEAD（跑實驗當下）
  data_version: ""                # 資料識別碼。填什麼由 data_version_kind 決定，兩欄一起讀才有意義
  data_version_kind: ""           # synthetic-params｜per-file-sha256｜name-size-manifest｜unknown
                                   # synthetic-params ＝ hash(生成參數+seed)：只證明「宣稱生成的是哪一份」，同 seed 不等於內容逐字相同（取決於生成器版本與實作），MUST NOT 當可信內容校驗
                                   # name-size-manifest ＝ 檔名+size 聚合（≥1GB 用）：只證明資料組成，改一個位元組看不出來，MUST NOT 當可信內容校驗
                                   # per-file-sha256 ＝ 逐檔內容雜湈聚合（<1GB 用）：唯一可作為內容校驗的 kind；要宣稱資料未被篡改或跨機可重現，只有這條夠
                                   # 舊卡兩欄皆缺失 ＝ unknown：MUST NOT 追溯補標成任一 kind（那等於替歷史資料偽造校驗資格），需要校驗就重取
  seeds: []                       # 清單，與 runs 一一對應
  env_lock: results/env.txt       # pip freeze + CUDA 版本；指標路徑，不內嵌內容
runs: []                          # 每 run 一項：{seed, primary_metric 值, 其他 metrics}；SHALL 全記（長度 ≥ seeds 長度，禁挑 seed）
                                   # confidence 依 n：n<3 → tentative｜3≤n<5 → low｜n≥5 → standard（DRL 類從嚴 n≥10）
                                   # 報 std 時註明 ddof（0=母體／1=樣本），同一份產出全程用同一個；混用在小 n 下系統性偏差且不報錯
next: ""                          # optional：後續 EXP id 或建議文字；死路彙整的豁免信號
created: <YYYY-MM-DD>
---
# EXP-<NN>：<短題>

## 目的（一句、可偽證形式）
<本實驗要回答什麼問題>

## 設定（與 baseline 的 diff）
<只寫差異；全 config 在同資料夾 config.yaml>

## 事前判別對照（重要科學假說的確認性驗證或重要機制／因果驗證適用）
<看結果前記在此處，或引用固定版本的等效正式紀錄；保留各假說在條件下的可測方向／範圍及假說關係、觀測與不確定度、最有辨識力的觀測、反例與負控制、結果→決策。列量測鏈、精度／噪聲、隨機與共同系統誤差、獨立單位／樣本數、檢定力及混淆；未知標 unknown。列實驗選擇的決策影響、資訊價值、可行性、成本／風險；所有規劃觀測均同預測或完整設計下不可測的差異標不可區分，另定實驗或保留邊界。看過結果才形成的預測標 exploratory，另立事前確認，不回填；本對照或引用隨 prereg 在**看結果前**固定並 commit（固定的是事前性，不是凍結欄位）；卡被回答後的凍結範圍以 `openspec/specs/sle-exp/spec.md`「已回答的卡凍結」為唯一正本，該正本列的是 `prereg` 三欄、同資料夾 `config.yaml` 與結果欄，**未列本判別段**，本範本不自加凍結欄位。看過結果才改寫判別預測屬回填問題，由本段「看過結果才形成的預測標 exploratory，不回填」那條管；固定版本與 commit 順序不單獨證明實際事前未看結果，須有可信時序證據，缺證標 unknown。一般工程、只比較方法效能、未檢驗重要科學假說且不主張機制／因果的確認性實驗及純探索可不填；不得用探索標籤規避重要機制／因果主張適用 gate；參見 sle:exp 設計站。>

## 結果（關鍵數字表）
<mean±std（n≥3）+ confidence 標籤，**std 要註明 ddof=0 或 1**；引用 prereg 外指標必標 exploratory；n≤5 做成對比較時另列兩組原始點列與逐 seed 差值>

## 觀察（誠實記錄，含失敗）
<失敗與異常照寫；訓練失敗照 `/sle:debug` 查根因，禁直覺調參>

## 下一步（建議，可空）
```

### `config.yaml`（實驗執行參數；與 EXP-NN.md 分工——config 管參數、卡管記錄與紀律）

```yaml
# ── required ──────────────────────────────────
primary_metric: ""            # 如 per-class-F1 / mAP；mode: confirmatory 時 SHALL == EXP-NN.md 的 prereg.primary_metric
baseline: false               # 本 EXP 是否為 baseline 組；新 metric 首個非-baseline 的 confirmatory 前 SHALL 有同 metric baseline:true+done 卡
split_strategy: ""            # by-wafer | by-image | by-region | n/a（涉 train/test 切分不得填 n/a）
split_reason: ""              # ≥10 字；為什麼這樣切（防同 wafer/樣本進 train 又進 test 的假高分）
vram_budget_gb: 10            # 依實際執行設備填（學校 RTX PRO 6000 96 GB／Colab GPU；本機 3080 只有 10 GB 且不跑實驗）；申報用欄位，不機械驗、跑前 nvidia-smi 量測
data_source: ""               # synthetic | real（決定 data_version hash 策略）

# ── 訓練骨架（optional、依實驗自行增刪）──────
checkpoint_dir: results/ckpt  # 續跑用
model: ""
dataset_path: ""
epochs: 0
batch_size: 0
lr: 0.0
notes: ""
```

## 規則

1. **永不刪、答完凍結**：放棄的實驗標 `aborted`，MUST NOT 刪檔。卡被回答後（`done`／`failed`／`aborted`）准凍結的欄位與例外，**以 `skills/exp/SKILL.md` 第 4 步「卡凍結」為唯一正本**，本範本不重列（兩處曾各寫一份並已分岔：這裡多凍結「觀察」、SKILL 沒列）。
2. **一實驗一資料夾**：`EXP-NN_<slug>/`（`EXP-NN.md`＋`config.yaml`＋`results/`）；`results/` 是重產物（checkpoint／曲線／env.txt）SHALL gitignore，卡本體進 git。
3. **n<3 標 `tentative`**：`supports_findings` SHALL 為空、MUST NOT 在對話中當確認性結論陳述；exploratory 結果 MUST NOT 升格為確認性主張。
4. **repro 由 AI 跑實驗當下代填**，MUST NOT 事後補；`data_version` 依資料量級選 hash 策略（見欄位註解）。
5. **prereg 先 commit 再跑**，使 prereg 與結果分屬不同 commit；完整流程見 `skills/exp/SKILL.md` 第 3 步。
