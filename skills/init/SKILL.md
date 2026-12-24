---
name: init
description: user 想在專案啟用 SLE 時可主動建議 — 初始化 .rsx/ 知識資產骨架
---

# sle / init — 初始化（建出 .rsx/）

在還沒有 `.rsx/` 的專案一鍵建好知識與狀態的骨架，產出符合「sle↔srsx 交換契約 v0.1」，全自帶、不依賴 srsx。已有 `.rsx/sle.lock` 時預設保留原件，補缺失結構、入口和忽略規則，仍會核對 OpenSpec。結束碼 0 不保證 OpenSpec 已完成，遇到「未完成」或「未確認」須核對既有目錄、上次結果及工具整合。執行時照[工作理念](../about/references/principles.md)。

## 怎麼做

以下 `${CLAUDE_PLUGIN_ROOT}` 代表目前宿主的 SLE 安裝目錄。PowerShell 用 `$env:CLAUDE_PLUGIN_ROOT`，沒有此變數時直接填入該宿主的實際安裝路徑。

```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/sle_init.py" --no-input --with-opsx
```

- `--with-opsx`：專案無 `openspec/` 時順手 `openspec init`，讓「只裝 sle + opsx」就能單獨用。
- `--force`：覆寫既有 `.rsx/`（既有 status／log／BACKLOG／REF 仍 skip-if-exists 保護）。
- `--project-name N`／`--skip-gitignore`／`--no-bootstrap`：見 `sle_init.py --help`；要逐項確認就拿掉 `--no-input`。
- 一般升級保留既有專案指示。舊 `latest.md`（notes 單檔）專案不會自動搬家，重跑只印一行提醒：自己建 `.rsx/notes/status.md`（四個 marker `MISSION_START`／`MISSION_END`／`TACTICAL_START`／`TACTICAL_END` 各一次、照序、不在 code fence 內）與 `.rsx/notes/log.md`（活檔首行 `# sle 工作日誌`），或把單檔備份後刪掉、重跑 init 讓它種標準檔。CLAUDE.md 的 awareness directive 指向 `status.md`，這兩檔不建，新對話就找不到狀態檔。

## 產出

完整清單與白名單正本是 [rsx-exchange.md](../about/references/rsx-exchange.md)「init 產出什麼」；下面是速覽。

```
.rsx/
├── knowledge/REF-001-why-sle.md          # 歷史錨點
├── decisions/  findings/  drift-hunts/  user-decisions/   # 空，待 ADR／Finding／drift hunt／使用者定案卡
├── notes/status.md                       # 當前狀態（MISSION + TACTICAL marker），AI 主動載入
├── notes/log*.md                         # 工作日誌（prepend，不主動載入、按需 grep；從單檔起步，跨月自動 rotate 出 log-YYYY-MM.md 月檔）
├── notes/BACKLOG.md                      # 待辦正本，舊格式的分區與上限見 rsx-exchange.md
├── notes/backlog/                        # 舊格式長待辦明細，新 Trust 依研究問題按需讀取
├── notes/{INDEX,ASSETS,DECISIONS}.md      # 知識／工具／使用者定案三份目錄（kb_index.py 機械生成，按需 grep，列只是指針）
└── sle.lock                              # contract: sle-rsx-exchange-v0.1、generator: sle@ver
AGENTS.md   # Codex 原生共同規則入口（不存在時建立並帶一句知識入口；既有 AGENTS.md 保留原文，缺知識入口句時只在檔尾補一句）
CLAUDE.md   # 匯入 @AGENTS.md，另有 sle:awareness 區塊
.gitignore  # .rsx/ 刻意不 ignore；latest.md.bak-* 與 `.rsx/run/` 等已 ignore
```

## 政策確認（init 的一部分，不可省）

`sle_init.py` 結尾會印 `[CONFIRM-POLICY]`：此專案繼承全域後的有效設定與 `[待確認]` 的授權。你要：

1. 把那段原樣展示給使用者，問「沿用還是調整」：審查席位來源與數量、git commit／push、自主程度、網頁資料傳輸、付費資源。一次用可點選的問題集中問，附後果與建議。
2. 使用者選的用 `sle_policy.py set <鍵> <JSON> --scope project --cwd <專案>` 存進專案層；沿用全域的不重複寫。已經是 `allow`／`deny` 的授權不再重問。
3. 使用者沒回答的項目維持 `unasked`，相關動作（送網頁、付費）一律不做，並在收尾寫「待確認」。
4. 非互動（`--no-input`）或升級路徑：只印不問，同樣列待確認，不阻擋初始化。

## 出口

- 印出產出清單給使用者掃一眼。
- 接著 `/sle:explore <主題>` 進第一階段。
- commit：依使用者的 Git 授權才 commit，沒授權就不 commit、照實寫進收尾。只提交 init 這次產出或改動、且實際存在的路徑（對照上面「產出」清單，例：`git add -- .rsx AGENTS.md CLAUDE.md .gitignore && git commit --only -m "sle init: scaffold .rsx/" -- .rsx AGENTS.md CLAUDE.md .gitignore`；有跑 `--with-opsx` 再加 `openspec`）。不用 `git add -A`：同 repo 其他對話的未提交改動會一起被提交。
