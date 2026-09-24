---
name: init
description: user 想在專案啟用 SLE 時可主動建議 — 初始化 .rsx/ 知識資產骨架
---

# sle / init — 初始化（建出 .rsx/）

> 何時用：在**還沒有 `.rsx/`** 的專案開始用 sle。產出合「sle↔srsx 交換契約 v0.1」（notes 拆檔、與 SRSX known divergence）的 `.rsx/` 骨架，
> 全自帶、**不依賴 srsx**。已有 `.rsx/sle.lock` 則跳過（除非 `--force`）。
> 哲學：最少檔案、最少儀式。產出相容 rsx，過程精簡。繁中溝通、識別符英文。

## 一步

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換，如 Codex 環境）：plugin 根 = 本 SKILL.md 所在目錄的上上層（`<plugin根>/skills/<name>/SKILL.md`）；本機安裝下即 `C:/sle`（分發到他機時以實際安裝根為準）。MUST NOT 把含未替換變數的命令原樣丟進 shell——先組出絕對路徑再執行。

跑自包含腳本（純 stdlib、零 srsx import、模板內聯）：

```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/sle_init.py" --no-input --with-opsx
```

- `--with-opsx`：專案無 `openspec/` 時順手 `openspec init`，達成「只裝 sle + opsx 就能單獨用」。
- `--force`：覆寫既有 `.rsx/`（既有 status / log / BACKLOG / REF 仍 skip-if-exists 保護）。
- `--project-name N` / `--skip-gitignore` / `--no-bootstrap`：見 `sle_init.py --help`。
- 互動模式（要逐項確認）拿掉 `--no-input`。

## 產出（契約 v0.1）

```
.rsx/
├── knowledge/REF-001-why-sle.md          # 歷史錨點
├── decisions/  findings/  drift-hunts/   # 空，待 ADR / Finding / drift hunt
├── notes/status.md                       # 當前狀態（MISSION + TACTICAL marker）、AI 主動載入
├── notes/log.md                          # 工作日誌段（prepend、不主動載入、按需 grep）
├── notes/BACKLOG.md                      # 待辦 SSOT（5 區，srsx 相容）
└── sle.lock                              # contract: sle-rsx-exchange-v0.1、generator: sle@ver
AGENTS.md   # Codex 原生共同規則入口（既有檔保留）
CLAUDE.md   # 匯入 @AGENTS.md，另有 sle:awareness 區塊
.gitignore  # .rsx/ 刻意不 ignore；latest.md.bak-* / .rsx/run/ / experiments/*/results/ 已 ignore（migration 備份 / runtime state / 實驗重產物；init 當下 sle.lock 未設 experiments_dir，故落預設 experiments/，設定後 `/sle:init` 重跑會依 experiments_dir 改補對應路徑）
```

> **既有 sle v0 專案升級**：對既有 `latest.md` 的專案重跑 `/sle:init`、`ensure_upgrade_structure()` 會 atomic migration 自動拆成 `status.md` + `log.md` + timestamped `latest.md.bak-YYYYMMDD-HHMMSS`；awareness block 完好時同步更新 project CLAUDE.md awareness directive，殘缺（無 block／marker 損毀）時維持 WARN fail-loud＋手動修復指引、不自動補寫。失敗 fail-loud 印手動指令。
>
> **log.md 由 ship 觸發**：本檔由 `/sle:ship` 第 6 步用 `scripts/prepend_log.py` 寫入新段、init 預先建空 log.md 含 header。

`AGENTS.md` 是 Codex 的原生入口：不存在時建立、既有時保留。`CLAUDE.md` 匯入它，讓兩個
宿主共用同一份專案規則。`.rsx/` 僅保留 SLE 的狀態與知識資產；不提供第二套工作流程。

## 出口

- 印出產出清單給使用者掃一眼。
- 接著 `/sle:explore <主題>` 進第一階段。
- commit：`git add -A && git commit -m "sle init: scaffold .rsx/"`。
