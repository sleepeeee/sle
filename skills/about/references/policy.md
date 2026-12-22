# SLE 政策（唯一入口）

可調行為以 `scripts/sle_policy.py` 解析結果為準。改偏好用設定，不在技能或宿主重抄預設值。派席怎麼做只看 [seats.md](seats.md)。

## 層級（後蓋前，逐鍵合併）

| 層 | 檔案 | 誰改 |
|---|---|---|
| defaults | `scripts/sle_policy_defaults.json` | 隨 plugin 發布；改預設要走 spec＋bump |
| global | `~/.sle/policy.json`（`SLE_POLICY_GLOBAL` 可換路徑） | 使用者；外掛更新不碰 |
| project | `<專案根>/.rsx/policy.json` | 專案；專案根＝`--cwd` 往上找到 `.rsx` 或 `openspec` |
| run | `--set key=JSON`（可重複）／`SLE_POLICY_SET` | 單次；不落檔 |

## 治理與接續

只剩 Trust：主代理讀原件與各席原話判斷，工具只提供可驗事實。治理不增加自主權、費用或外送授權。舊任務若標 `guarded`，依 Trust 繼續。接續時先對照原工作紀錄與在途操作；已送出未回的回原派發位置核對，不換 ID 重送。

`dogfood` 的 `--cwd` 鐵則照 AGENTS.md：政策檔落在 `--cwd` 的專案根，不是 plugin 本體。

## 常用命令（輸出皆 JSON；無效政策退出碼 2）

```
python ${CLAUDE_PLUGIN_ROOT}/scripts/sle_policy.py show|get <key>|explain <key> --cwd <cwd>
python .../sle_policy.py set <key> <JSON> --scope global|project [--cwd <cwd>]   # 寫入前驗證整份生效政策
python .../sle_policy.py unset <key> --scope ...      restore --scope ...（回上一版）   wizard --scope ...（互動）
python .../sle_policy.py validate|migrate --cwd <cwd>
```

## 已退役的鍵

`governance.*`（舊治理模式）、`research.*`（舊席數下限）、`consent` 底下的 CLI 降級同意項、`council.dispatch.*`、`council.review.*`、`council.retry.*`、`council.conversation.*`、`council.fallback.*`、`council.seats.<席>.required`／`fallback` 已沒有讀者。舊設定檔（全域、專案或 `--set`）仍帶著它們時，`resolve`／`get`／`validate`／`show` 照常成功並在 `retired_keys` 提示「已退役、無作用，可刪」；不報錯、不改你的檔案。其餘未知鍵仍退出碼 2。

## 仍有效的設定

- `council.seats.<席>.enabled`：設 `false` 停用該席，`seats.py` 不派。
- `consent.web_transfer`：須為 `allow` 才會把內容送到網頁席。
- `git.*`、`history.*`：只給宿主規則讀的偏好，沒有機械讀者。`git.commit`、`git.push` 預設 `ask`（先問使用者）；執行前用 `explain` 核對專案生效值。`ask` 核對本次同一操作是否已明確獲准，缺授權才問。`never` 不做，`auto` 仍限授權範圍。
- 未放行的工作分支或草稿 PR 也算快照。`git.push_review_snapshots=false` 時即使推送為 `auto` 也只留本機，不問一次同意來繞過。正式放行後依 `git.push` 和專案規則發布。
- `git.archive_after_release=false` 時保留開放中的變更，不自動同步規格或歸檔。允許歸檔仍須先驗收並核對交付落點。
- `consent.paid_resources`：技能層級約定，程式未強制，花錢前 Agent 照它問，使用者給過額度的不重問，`deny` 時一律不花錢。
- 模型與思考強度偏好讀 `council.models`。

看實際生效值與來源用 `explain <key>`；預設值改前先 `show`，這裡不抄。
