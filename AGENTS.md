# SLE plugin source 專案規則

## 目前凍結（2026-12-23 起，使用者決定）

凍結到使用者說論文初稿完成。期間只修會擋住工作的錯誤，例如流程跑不下去、會弄丟或弄錯資料、花錢或安全問題。修到能繼續就好，不順便改別的。其他想法、優化與新功能記進規格庫的 BACKLOG，不開 change。使用者明說要改時照使用者的。

## Source / spec 分界

- `C:\sle` 是可分發 plugin 的 source SSOT：`skills/`、`scripts/`、`hooks/`、`prompts/`、`templates/` 與三宿主 manifest 都在此維護。
- `C:\sle_speace` 才是 SLE dogfood 的規格、變更與研究資料 SSOT；不要把 spec/change 或目標專案的 runtime 產物寫回本 repo。
- 本 repo 禁放 `.rsx/`。發現時先查誤寫來源與資料歸屬，保全未交付證據，再依下方清理規則處理，不得提交。
- 本體維護三份宿主 manifest 與 Claude/Codex marketplace catalog，`.agents/` 只追蹤 `.agents/plugins/marketplace.json`。

## dogfood 派席的 `--cwd` 鐵則

在本 repo 改東西、要跑 `/sle:review`、`/sle:drift-hunt`、`/sle:muse`（底層都是 `scripts/seats.py`）時：

- 一律用 `seats.py run --cwd C:/sle_speace --read C:/sle ...`。
- `--cwd` **一律指 `C:/sle_speace`**，絕不指 `C:/sle`。回程與暫存落點綁定 `--cwd`，指到本體就會生出 `C:/sle/.rsx/run/`。
- 這不只是弄髒目錄：審查席拿到的 `git diff HEAD` 也在 `--cwd` 底下跑，指錯 repo 等於整輪審查看的是錯的變更、結論不可信。
- 要讓審查席讀到本體的源碼，用 `--read C:/sle` 加 prompt 內列**絕對路徑**，不要為此改 `--cwd`。
- `seats.py run` 會拒絕將工作或回程目錄指入本體。派席前仍要核對差異確實取自來源庫。`--live-arm` 沒有這項保護，同樣須明指定規格庫。

## 唯一工作流程與改動邊界

本專案唯一研發流程是 SLE：`/sle:explore` → `/sle:plan` → `/sle:ship`；`/sle:review` 是阻擋式審查，`/sle:drift-hunt` 僅提供連帶影響資訊，`/sle:muse` 不放行變更。自主執行是各階段原生能力（autonomy 模式），沒有另外的託管技能；歸檔只在驗收與放行閘門過後。審查輪數見 `skills/about/references/seats.md`。不要在 source repo 直接啟動目標專案的治理流程，也不要提供底層替代命令。

修改可分發的 skill、script、template、prompt、hook 或 `docs/dependencies.json` 必須升版。只用 `python scripts/release.py bump` 在 HEAD 上加一號（0.9.30 → 0.9.31，0.9.99 → 0.10.0，後兩段各最多兩位數），同步三份 version 和五處 description。禁止手改 manifest。走 `release.py land` 的獨立整合分支則依 RELEASE.md 自動配置，勿重複升版。Codex、AGY 依版本辨識快取，未升版不算發布。變更記 git log，不寫進 description。

審查席位怎麼選、怎麼降級、輪數：`skills/about/references/seats.md`（唯一手冊）。

要真的發布到三宿主時讀 `RELEASE.md`（比 hash、各宿主快取與 staging、hook schema 分流都在那邊；本檔只留必須常駐的邊界）。

## 驗證

修改前依 [RELEASE.md 的驗證清單](RELEASE.md#可跑的-self-check) 選取所有相關 self-check、Hook／模式回歸與發布驗收。Notes、pointer、Claude 臂各有適用條件。付費實呼須有授權，離線結果不得當作宿主實際載入證據。

## 資料、秘密與工作樹

- 不提交 plugin cache、`.env`、token、hook log、`.rsx/run/` 或其他生成物；AGY 的 source 不可直接 link，必須依 `hooks/README.md` 的 staging 邊界驗證。
- 開始前查看 `git status --short`，保留他人 dirty-tree 變更；完成前重讀修改檔並執行 `git diff --check`。
- 收尾掃頂層含隱藏檔。Git ignore 不代表可丟棄。清理 `.rsx/`、`.claude/`、`.codex/`、`.agents/`、`.playwright-mcp/` 或 `__pycache__/` 前先跑 `git worktree list`，保留上述 marketplace 和所有活動工作樹（含其整個上層 `.claude/`）。核實所有權、保全資料並依 deletion-policy 取得所需授權後才用 `trash`，確認原路徑消失。
