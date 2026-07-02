<!--
sle EXP 卡模板（/sle:exp 開卡規格 SSOT；卡＋config.yaml 合一檔，沿 lit.md 模板慣例）
改造自 srsx research pack exp_record_template.md ＋ exp_config_template.yaml（add-sle-exp-command 2026-07-02；
砍 template_version／prereg_confirmed／repro.content_hash 旗標等機械 gate 專屬欄——sle 誠實紅線改走純紀律 A，
見 commands/exp.md「三紅線」段；review 抽查兜底、不建機械驗證器）。
三層定位：EXP = 過程層（可多、可失敗、永不刪）｜ Finding = 決策層（sle 無 claims 層，supports_findings 直接指 F-NNN）。
上下文紀律：主代理讀卡本體，MUST NOT 讀 results/ 原始大檔取結論（G2）。
-->

# EXP 卡 — 實驗記錄（一實驗一卡，陪它走完一生）

## 模板（複製後替換 `<>`；存於 `experiments/EXP-NN_<slug>/`）

### `EXP-NN.md`

```markdown
---
id: EXP-<NN>                      # 全域流水號；主代理串行分配（掃 experiments/ 現有卡含 status: running 者，取最大號 +1）
change: <openspec change name>    # ad-hoc 呼叫填 "ad-hoc"；升級為正式 change 後此欄 MUST NOT 改（歷史誠實）
status: pending                   # pending | running | done | failed | aborted | interrupted
                                   # 狀態機：pending→running→done|failed|aborted；running→interrupted→（恢復）running
mode: exploratory                 # exploratory | confirmatory —— 深度分級（六問全過或僅①②）見 commands/exp.md 設計站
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
next: ""                          # optional：後續 EXP id 或建議文字；死路彙整的豁免信號
created: <YYYY-MM-DD>
---
# EXP-<NN>：<短題>

## 目的（一句、可偽證形式）
<本實驗要回答什麼問題>

## 設定（與 baseline 的 diff）
<只寫差異；全 config 在同資料夾 config.yaml>

## 結果（關鍵數字表）
<mean±std（n≥3）+ confidence 標籤；引用 prereg 外指標必標 exploratory>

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
2. **一實驗一資料夾**：`experiments/EXP-NN_<slug>/`（`EXP-NN.md` + `config.yaml` + `results/`）；`results/` 為重產物（checkpoint／曲線／env.txt）SHALL gitignore，卡本體進 git 可追溯。
3. **n 分級與 Finding 門檻**：n<3 標 `tentative`、`supports_findings` SHALL 為空、MUST NOT 在對話中當確認性結論陳述；exploratory 結果 MUST NOT 升格為確認性主張。
4. **repro 零人工**：四欄由 AI 跑實驗當下代填；`data_version` 依資料量級選對 hash 策略（見欄位註解），MUST NOT 事後補。
5. **prereg 時序誠實**：confirmatory 卡 SHALL 先 commit（開卡＋prereg）再跑，使 prereg 與結果分屬不同 commit（時序證據）；完整跑前檢查步驟見 `commands/exp.md` 第 3 步。
6. **完整慣例在 command**：設計站六問 → 開卡 → 跑（含背景生命週期）→ 收卡的完整流程與三紅線，見 `${CLAUDE_PLUGIN_ROOT}/commands/exp.md`；本檔只定 schema。
