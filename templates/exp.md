<!--
sle EXP 卡模板（/sle:exp 開卡規格 SSOT；卡＋config.yaml 合一檔，沿 lit.md 模板慣例）
改造自 srsx research pack exp_record_template.md ＋ exp_config_template.yaml（
砍 template_version／prereg_confirmed／repro.content_hash 旗標等機械 gate 專屬欄——sle 誠實紅線改走純紀律 A，
見 skills/exp/SKILL.md「三紅線」段；review 抽查兜底、不建機械驗證器）。
三層定位：EXP = 過程層（可多、可失敗、永不刪）｜ Finding = 決策層（sle 無 claims 層，supports_findings 直接指 F-NNN）。
上下文紀律：主代理讀卡本體，MUST NOT 讀 results/ 原始大檔取結論（G2）。
-->

# EXP 卡 — 實驗記錄（一實驗一卡，陪它走完一生）

## 根目錄白名單與批次探針

實驗目錄（`.rsx/sle.lock` 的 `experiments_dir`，未設定時為專案根 `experiments/`）根目錄只允許 `EXP-NN_<slug>/`、`probe-<slug>/`（`<slug>` 不可為空）、`shared/`、一份 `README.md`，另豁免 `.gitkeep`／`.gitignore` 等版本控制工具鏈檔案。白名單只管根目錄層級；`probe-<slug>/` 內除 README 外可自由保存 log、截圖、暫存資料等過程檔，不延伸管控內部結構。

### `probe-<slug>/README.md`

```markdown
Trigger: <為何開這一批的具體觸發事件>
Status: active | concluded | promoted-to-EXP-<NN>   # `<NN>` 是占位符；升級時 MUST 替換為實際 EXP 編號，例如 `promoted-to-EXP-01`，不可留字面 `<NN>`
Reviewed: no | yes                 # Status 首次變為 concluded/promoted 時加；active 不需要
```

批次探針是連續 live probe／敘事型除錯的輕量容器，不走 EXP 六問設計站或 prereg 三欄。`probe-<slug>/` 一旦建立不可用同名 slug 重開或覆寫 Trigger；新一輪要開新 slug。探針不得承載同時具備 `primary_metric`、baseline 比較、支撐決策三特徵的 confirmatory 結論；出現時必須升級正式 `EXP-NN_<slug>/`，將 Status 改為 `promoted-to-EXP-<NN>`，並在新卡目的或 notes 寫明「由 `probe-<slug>` 升級」。原探針不刪，升級時先寫 `Reviewed: no`；由 `/sle:review` 或 `/sle:ship` 核實乾淨/已升級後才寫 `Reviewed: yes`。續添實質內容要開新 slug，訂正舊內容則先維持 `Reviewed: no`。

`Reviewed` 預設為 `no`，由 `/sle:ship` 或 `/sle:review` 抽查後，確認沒有未升級的 confirmatory 宣稱才由呼叫端主代理寫回 `yes`；ad-hoc `/sle:drift-hunt` 只列建議、MUST NOT 改檔；`/sle:plan` 自動審查迴圈內部呼叫（drift-hunt 或 review）本輪同樣 MUST NOT 寫回；hunter 子代理維持只讀。

### 正式 EXP 卡

（複製後替換 `<>`；存於實驗目錄的 `EXP-NN_<slug>/`）

### `EXP-NN.md`

```markdown
---
id: EXP-<NN>                      # 全域流水號；主代理串行分配（掃實驗目錄現有卡含 status: running 者，取最大號 +1）
parent: ""                        # 血緣：上一輪 decision: promote 的 EXP id；根卡／baseline 與 ad-hoc 單張卡留空
                                   # 同 parent ＝同一個決策的互斥選項（兄弟、同一輪）；某輪出現 promote 贏家後，
                                   # 下一輪 SHALL 掛在那張贏家底下，MUST NOT 跳過它指回更早的根卡
                                   # 消融／網格／平行比對本來就是一整排同 parent 的兄弟，不必也 MUST NOT 硬掛成父子
change: <openspec change name>    # ad-hoc 呼叫填 "ad-hoc"；升級為正式 change 後此欄 MUST NOT 改（歷史誠實）
status: pending                   # pending | running | done | failed | aborted | interrupted
                                   # 狀態機：pending→running→done|failed|aborted；running→interrupted→（恢復）running
decision: ""                      # 收卡（status 轉 done／failed／aborted 任一）時填終態三選一：promote | refill | stop
                                   # promote=這張勝出、成為下一輪的 parent
                                   # refill=答到了但沒明顯贏家、開同 parent 的下一張兄弟卡
                                   # stop=達標、觸發 stop_rule、放棄（aborted），或沒有後續延續意圖（隨手單張實驗屬此）
                                   # 「這次 run 什麼都沒答到」不是終態決策：走 status: interrupted 修好重跑，
                                   # 每次修復重跑 SHALL 在觀察欄記一行（第幾次、為什麼沒答到），連兩次沒答到 SHALL 停下問 user
mode: exploratory                 # exploratory | confirmatory —— 深度分級（六問全過或僅①②）見 skills/exp/SKILL.md 設計站
gpu_hours: 0.0
references_to: []                 # 基於哪些 LIT-/REF-/EXP-
supports_findings: []             # 佐證哪些 F-NNN；sle 無 claims 層，Finding 即決策層；n<3（tentative）SHALL 為空
integrated_in: ""                 # optional：ship 收尾實驗彙整的幂等標記（AI 回寫，回填目標 change name；user 不用管）
task_id: ""                       # optional：長訓練背景任務 id，多實驗並行時對應完成通知用
prereg:                           # mode: confirmatory 開卡時 SHALL 填齊三欄；缺任一 → 自動降 exploratory 並明示
  primary_metric: ""              # SHALL == 同資料夾 config.yaml 的 primary_metric
  success_threshold: ""
  stop_rule: ""
repro:                            # 跑實驗時 AI 順手擷取代填，人零成本；MUST NOT 留白待事後補
  code_commit: ""                 # git rev-parse HEAD（跑實驗當下）
  data_version: ""                # hash 策略：合成 = hash(生成參數+seed)；真實 <1GB = 逐檔 sha256 聚合；≥1GB = 檔名+size manifest hash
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

## 結果（關鍵數字表）
<mean±std（n≥3）+ confidence 標籤，**std 要註明 ddof=0 或 1**；引用 prereg 外指標必標 exploratory；n≤5 做成對比較時另列兩組原始點列與逐 seed 差值>

## 觀察（誠實記錄，含失敗）
<失敗與異常照寫；訓練失敗走 debug 5 步：dataset→比值→collapse→物理對齊→prior work，禁直覺調參>

## 下一步（建議，可空）
```

### `config.yaml`（實驗執行參數；與 EXP-NN.md 分工——config 管參數、卡管記錄與紀律）

```yaml
# ── required ──────────────────────────────────
primary_metric: ""            # 如 per-class-F1 / mAP；mode: confirmatory 時 SHALL == EXP-NN.md 的 prereg.primary_metric
baseline: false               # 本 EXP 是否為 baseline 組；新 metric 首個非-baseline 的 confirmatory 前 SHALL 有同 metric baseline:true+done 卡
split_strategy: ""            # by-wafer | by-image | by-region | n/a（涉 train/test 切分不得填 n/a）
split_reason: ""              # ≥10 字；為什麼這樣切（防同 wafer/樣本進 train 又進 test 的假高分）
vram_budget_gb: 10            # ≤10（RTX 3080）；申報用欄位，不機械驗、資源感知照全域規則跑前 nvidia-smi 量測
data_source: ""               # synthetic | real（決定 data_version hash 策略）

# ── 訓練骨架（optional、依實驗自行增刪）──────
checkpoint_dir: results/ckpt  # interrupted 恢復依賴
model: ""
dataset_path: ""
epochs: 0
batch_size: 0
lr: 0.0
notes: ""
```

## 規則

1. **狀態機與永不刪**：`pending → running → done|failed|aborted`；`running → interrupted →（恢復）running`。放棄的實驗改 `status: aborted`，**MUST NOT 刪檔**。
2. **已回答的卡凍結**（永不刪的另一半：永不刪管不准消失、凍結管不准竄改）：卡被 run 回答後（`status` 轉 `done`／`failed`／`aborted`），`prereg` 三欄、`config.yaml`、結果欄（`runs`／結果表／觀察）**MUST NOT 再改**；要試新變體 SHALL 開 child 卡（`parent` 指向被凍結那張）。被回答**前**（`pending`／`running`／`interrupted`）可自由改，含資源重評後改參數沿用同卡續跑。例外（metadata 回寫、非結果改寫）：`integrated_in` 的 ship 幂等回寫、`supports_findings`／`next` 引用回填、純錯字訂正。
3. **變體落點（差異必須留得住）**：卡與卡的差異 SHALL 全部可從卡本身重建——落在進 git 的 `config.yaml`／程式碼，或**原樣抄進卡的「設定」段的完整執行指令**（argparse 型專案用 `--lr 3e-4` 這種顯式參數傳超參是可以的）。MUST NOT 用環境變數前綴（`LR=3e-4 python train.py`）或任何沒被抄進卡的臨時參數——那些值不在 `repro.code_commit`、不在 `config.yaml`、也不在卡上，這張卡就重現不了、跟兄弟卡也不能比。換 entrypoint／框架／資料管線這種結構性改動＝換一條實驗線，開新根卡。
4. **一實驗一資料夾**：實驗目錄的 `EXP-NN_<slug>/`（`EXP-NN.md` + `config.yaml` + `results/`）；`results/` 為重產物（checkpoint／曲線／env.txt）SHALL gitignore，卡本體進 git 可追溯。
5. **n 分級與 Finding 門檻**：n<3 標 `tentative`、`supports_findings` SHALL 為空、MUST NOT 在對話中當確認性結論陳述；exploratory 結果 MUST NOT 升格為確認性主張。
6. **repro 零人工**：四欄由 AI 跑實驗當下代填；`data_version` 依資料量級選對 hash 策略（見欄位註解），MUST NOT 事後補。
7. **prereg 時序誠實**：confirmatory 卡 SHALL 先 commit（開卡＋prereg）再跑，使 prereg 與結果分屬不同 commit（時序證據）；完整跑前檢查步驟見 `skills/exp/SKILL.md` 第 3 步。
8. **完整慣例在 skill**：設計站六問 → 開卡 → 跑（含背景生命週期）→ 收卡的完整流程與三紅線，見 `${CLAUDE_PLUGIN_ROOT}/skills/exp/SKILL.md`；本檔只定 schema。
