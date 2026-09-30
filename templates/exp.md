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
supports_findings: []             # 佐證哪些 F-NNN；sle 無 claims 層，Finding 即決策層；n<3（tentative）SHALL 為空
integrated_in: ""                 # optional：ship 收尾實驗彙整的幂等標記（AI 回寫，回填目標 change name；user 不用管）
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
checkpoint_dir: results/ckpt  # 續跑用
model: ""
dataset_path: ""
epochs: 0
batch_size: 0
lr: 0.0
notes: ""
```

## 規則

1. **永不刪、答完凍結**：放棄的實驗標 `aborted`，MUST NOT 刪檔。卡被回答後（`done`／`failed`／`aborted`）`prereg`、`config.yaml`、結果欄（`runs`／結果表／觀察）MUST NOT 再改，要試新變體開新卡；例外是 `integrated_in`、`supports_findings`／`next` 引用回填、純錯字訂正。
2. **一實驗一資料夾**：`EXP-NN_<slug>/`（`EXP-NN.md`＋`config.yaml`＋`results/`）；`results/` 是重產物（checkpoint／曲線／env.txt）SHALL gitignore，卡本體進 git。
3. **n<3 標 `tentative`**：`supports_findings` SHALL 為空、MUST NOT 在對話中當確認性結論陳述；exploratory 結果 MUST NOT 升格為確認性主張。
4. **repro 由 AI 跑實驗當下代填**，MUST NOT 事後補；`data_version` 依資料量級選 hash 策略（見欄位註解）。
5. **prereg 先 commit 再跑**，使 prereg 與結果分屬不同 commit；完整流程見 `skills/exp/SKILL.md` 第 3 步。
