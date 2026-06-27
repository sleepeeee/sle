---
name: "sle:init"
description: sle 第 0 階段 — 初始化 .rsx/ 知識資產骨架（自帶、不需先裝 srsx）
---

# sle / init — 初始化（建出 .rsx/）

> 何時用：在**還沒有 `.rsx/`** 的專案開始用 sle。產出合「sle↔srsx 交換契約 v0」的 `.rsx/` 骨架，
> 全自帶、**不依賴 srsx**。已有 `.rsx/sle.lock` 則跳過（除非 `--force`）。
> 哲學：最少檔案、最少儀式。產出相容 rsx，過程精簡。繁中溝通、識別符英文。

## 一步

跑自包含腳本（純 stdlib、零 srsx import、模板內聯）：

```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/sle_init.py" --no-input --with-opsx
```

- `--with-opsx`：專案無 `openspec/` 時順手 `openspec init`，達成「只裝 sle + opsx 就能單獨用」。
- `--force`：覆寫既有 `.rsx/`（既有 latest.md / BACKLOG / REF 仍 skip-if-exists 保護）。
- `--project-name N` / `--skip-gitignore` / `--no-bootstrap`：見 `sle_init.py --help`。
- 互動模式（要逐項確認）拿掉 `--no-input`。

## 產出（契約 C1–C7）

```
.rsx/
├── knowledge/REF-001-why-sle.md      # 歷史錨點
├── decisions/  findings/             # 空，待 ADR / Finding
├── notes/{latest.md, BACKLOG.md}     # 進度入口 + 待辦 SSOT（5 區，srsx 相容）
└── sle.lock                          # contract: sle-rsx-exchange-v0、generator: sle@ver
CLAUDE.md   # sle:awareness 區塊、指令雙列（/sle + 裝 srsx 後 /rsx）
.gitignore  # .rsx/ 刻意不 ignore（知識資產要 commit）
```

**刻意不產出** `_STANDARDS` / `config.yaml` / `standards_hash` / `magnet` / `AGENTS.md`／`rsx.lock`——
那些是 srsx 內部機械。日後裝 srsx → 跑 `rsx init` 即「認養」本專案（補那些、保留 sle 既有資產）。

## 出口

- 印出產出清單給使用者掃一眼。
- 接著 `/sle:explore <主題>` 進第一階段。
- commit：`git add -A && git commit -m "sle init: scaffold .rsx/"`。
