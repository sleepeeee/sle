---
name: init
description: user 想在專案啟用 SLE 時可主動建議 — 初始化 .rsx/ 知識資產骨架
---

# sle / init — 初始化（建出 .rsx/）

在還沒有 `.rsx/` 的專案一鍵建好知識與狀態的骨架，產出符合「sle↔srsx 交換契約 v0.1」，全自帶、不依賴 srsx。已有 `.rsx/sle.lock` 則跳過（除非 `--force`）。

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換）：plugin 根＝本 SKILL.md 所在目錄的上上層（本機即 `C:/sle`）；MUST NOT 把含未替換變數的命令原樣丟進 shell，先組出絕對路徑再執行。

## 怎麼做

```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/sle_init.py" --no-input --with-opsx
```

- `--with-opsx`：專案無 `openspec/` 時順手 `openspec init`，讓「只裝 sle + opsx」就能單獨用。
- `--force`：覆寫既有 `.rsx/`（既有 status／log／BACKLOG／REF 仍 skip-if-exists 保護）。
- `--project-name N`／`--skip-gitignore`／`--no-bootstrap`：見 `sle_init.py --help`；要逐項確認就拿掉 `--no-input`。
- 舊 `latest.md`（notes 單檔）專案**不會再自動搬家**（0.8.85 起拔除自動遷移）。重跑只会印一行提醒，
  只有 `status.md` 與 `log.md` 兩檔要你自己建（`BACKLOG.md` 由 init 無條件補種，不用你刻五區表頭）：`.rsx/notes/status.md` 需要四個 marker 各一次且照序（`MISSION_START`／`MISSION_END`／
  `TACTICAL_START`／`TACTICAL_END`，不能放在 code fence 內），`.rsx/notes/log*.md` 的活檔首行要寫
  `# sle 工作日誌`。不想手刻就把那份單檔備份後刪掉、重跑 init 讓它種標準檔。
  CLAUDE.md 的 awareness directive 已指向 `status.md`，所以這兩檔不建，新對話就找不到狀態檔。

## 產出

```
.rsx/
├── knowledge/REF-001-why-sle.md          # 歷史錨點
├── decisions/  findings/  drift-hunts/   # 空，待 ADR／Finding／drift hunt
├── notes/status.md                       # 當前狀態（MISSION + TACTICAL marker），AI 主動載入
├── notes/log*.md                         # 工作日誌（prepend，不主動載入、按需 grep；從單檔起步，跨月自動 rotate 出 log-YYYY-MM.md 月檔）
├── notes/BACKLOG.md                      # 待辦 SSOT（5 區、每區 ≤30 列，srsx 相容）
├── notes/backlog/                        # 待辦明細（單格 >200 bytes 的內容落這裡，一次只開一個 <ID>.md）
└── sle.lock                              # contract: sle-rsx-exchange-v0.1、generator: sle@ver
AGENTS.md   # Codex 原生共同規則入口（不存在時建立、既有保留）
CLAUDE.md   # 匯入 @AGENTS.md，另有 sle:awareness 區塊
.gitignore  # .rsx/ 刻意不 ignore；latest.md.bak-* 與 `.rsx/run/` 等已 ignore
```

## 出口

- 印出產出清單給使用者掃一眼。
- 接著 `/sle:explore <主題>` 進第一階段。
- commit：只提交 init 這次產出或改動、且實際存在的路徑（對照上面「產出」清單，例：`git add -- .rsx AGENTS.md CLAUDE.md .gitignore && git commit --only -m "sle init: scaffold .rsx/" -- .rsx AGENTS.md CLAUDE.md .gitignore`；有跑 `--with-opsx` 再加 `openspec`）。不用 `git add -A`：同 repo 其他對話的未提交改動會一起被提交。
