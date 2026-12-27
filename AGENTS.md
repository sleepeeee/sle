# SLE plugin source 專案規則

Claude、Codex、AGY 讀同一份。`CLAUDE.md` 只有一行指到這裡，要改規則只改本檔。

## Source / spec 分界

- `C:\sle` 是可分發 plugin 的 source SSOT：`skills/`、`scripts/`、`hooks/`、`prompts/`、`templates/` 與三宿主 manifest 都在此維護。
- `C:\sle_speace` 才是 SLE dogfood 的規格、變更與研究資料 SSOT；不要把 spec/change 或目標專案的 runtime 產物寫回本 repo。
- 本 repo 禁放 `.rsx/`。發現時先查誤寫來源與資料歸屬，保全未交付證據，再依下方清理規則處理，不得提交。
- 本體維護三份宿主 manifest 與 Claude/Codex marketplace catalog，`.agents/` 只追蹤 `.agents/plugins/marketplace.json`。

## 更新 SLE 怎麼做

不管對話開在哪個專案，改 SLE 都照這個順序，前一步沒過不往下做。這裡只寫順序和最容易出事的地方，細節做到那一步再讀 [RELEASE.md](RELEASE.md)。

**只改根目錄的 `AGENTS.md`、`README.md`、`RELEASE.md`**（`hooks/README.md` 這種放在可分發資料夾裡的不算）：它們不影響平台怎麼運作，所以不升版、不釘住、不派審，只做第 1、2、4、6、7 步的「改、檢查、提交、整合、推送」，再收掉工作樹。第 6 步不帶 `--review-pin`，第 7 步推完看 GitHub 自檢就好，Codex 和 AGY 裡的那幾份等下次升版才會跟著更新。

1. **先看有沒有人在改。** 跑 `git -C C:/sle fetch`、`git -C C:/sle status --short`、`git -C C:/sle worktree list`。主資料夾有沒提交的東西，或別條線在改同一個檔，先弄清楚是誰的再動。本機主線落後就先 `git -C C:/sle merge --ff-only origin/main`，不然做到第 7 步會推不上去。
2. **開獨立工作樹。** `git -C C:/sle worktree add -b <分支> C:/wt/sle-<名稱> main`，之後都在裡面改。從本機的 `main` 開，因為第 6 步比的是它，別條線可能已經整合但還沒推。不要直接改 `C:/sle`，Claude 直接讀那個資料夾，改到一半的內容會馬上被其他對話用到。
3. **決定要不要開規格變更。** 改了流程、規則或程式行為，走 `/sle:explore` → `/sle:plan` → `/sle:ship`，change 開在 `C:/sle_speace`（先 `cd` 過去再跑 `openspec new change <名稱>`），下面第 4 到第 9 步是 ship 在本庫的具體指令，ship 的漂移追查、`openspec validate --strict` 和歸檔照做。使用者已經定案的不重問。錯字、說明文字和可逆小修不用開 change，也不用派外部席，找一個沒參與的代理看過差異就好，第 5 步的釘住照做。
4. **改內容，不碰版號。** 先找舊句改寫或刪掉，真的沒有才新增。
   - 改到會包進配套外掛的檔（清單是 `companions/build.py` 的 `FROM_SLE`），把用到它的外掛 `companions/source/<外掛>/plugin.json` 升一格，再跑 `python companions/build.py`。
   - 跑 `python scripts/release.py checks`。輸入沒變、先前通過的會沿用，其餘實跑。
5. **釘住，送審，才提交。**
   - 派審前先釘：`mkdir -p C:/sle_speace/.rsx/run/<名稱>`，再 `python scripts/review_pin.py pin --out C:/sle_speace/.rsx/run/<名稱>/pin.json --scope <改到的每個路徑>`。它只收還沒提交的改動，先提交再釘會釘到空的，整合時被拒。改過再送審就重釘。
   - 派席照下一節。最後一輪釘好後，把那份內容原樣提交成一筆。審完還要修的另外提交第二筆，照 RELEASE.md「審後修補」。
   - 每次提交都帶 `SLE_RELEASE_DEFER=1`（寫在 `git commit` 前面），不然會因為還沒升版被擋。
6. **整合進主線。** 在 `C:/sle` 跑 `python scripts/release.py land --source <完整 SHA> --review-pin <釘住檔>`，有審後修補再加 `--repair-of <受審完整 SHA>`。它會配版號、跑全套自檢、更新主線，放背景等通知。結束碼 3 是別人先進了主線：回工作樹 `git rebase main` 再跑一次，釘住檔照用，`--source` 和 `--repair-of` 換成新的 SHA。別人也改到同一個檔，或兩邊都重建過安裝包，原釘就作廢，照 RELEASE.md「審後修補」最後一段重釘。
7. **推送，裝到三個平台。** 留痕要一起推：`git push origin main refs/notes/sle-land`。被拒就先查遠端多了誰的提交，不強推。接著照 RELEASE.md「三宿主部署方式不同」裝 Claude、Codex、AGY（這台電腦的 Claude 和 Codex 都是從 `C:\sle` 資料夾裝的，看「本機 directory marketplace」那條。Claude 桌面版另讀帳號裡的副本，要一起更新），最後 `python scripts/release.py verify --level all` 三個都過後繼續第 8 步。推送後 GitHub 會再跑一次自檢，在 `C:/sle` 用 `gh run list -L 1` 看到這次的提交是 success 才算完，紅了就查原因。
8. **同步部署 ChatGPT 網頁版 SLE。** 每次 SLE 升版都要照 [網頁版部署與驗收](RELEASE.md#chatgpt-網頁版-sle-同步部署) 更新同一個私人 `@SLE`，回讀並開新對話實呼。四端都驗過才算發布完成。若第 4 步另升過提示詞架構師的版號，還要照 [improve-design-method](skills/research-goal/references/improve-design-method.md) 第 5 步。
9. **收尾。** `C:/sle_speace` 的規格條文、`.rsx/notes/log.md` 和 `status.md` 跟上這一版，寫明哪裡沒驗證。改的是設計提示詞的方法，另記設計成效紀錄。然後收掉自己的工作樹、分支和 AGY 備份。回報時把「已推送」「已安裝」「實際用過」分開講。

**版號**：可分發的檔（`skills/`、`scripts/`、`hooks/`、`prompts/`、`templates/`、`agents/`、`hooks.json`、`docs/dependencies.json`、宿主 manifest）有改就要升，因為 Codex 和 AGY 靠版號認快取，沒升就拿不到新版。平常由第 6 步自動加最小一格（0.9.30 → 0.9.31，0.9.99 → 0.10.0），不要自己先升，也不手改 manifest。不走 `land` 時才用 `python scripts/release.py bump`。改了什麼寫在 git 提交裡，不寫進 description。

**暫存夾不要換位置**：不要改 `TEMP`、`TMP`、`TMPDIR`。換到別的硬碟，會有自檢因為資料夾權限不同而誤報失敗。建包也要求暫存和來源在同一顆硬碟，所以工作樹開在 C 槽。

## 派審查席時指哪個資料夾

`/sle:review`、`/sle:drift-hunt`、`/sle:muse` 底層都是 `scripts/seats.py`。審 SLE 自己時：

- 一律 `python C:/sle/scripts/seats.py run --kind <review|drift|muse> --prompt <題目檔> --cwd C:/sle_speace --read <放材料的資料夾>`。`--cwd` 絕不指本庫或它的工作樹，回程會寫在那裡，審查席跑的 `git diff HEAD` 也會看錯庫。`seats.py run` 會擋，`--live-arm` 不會擋。
- 要審的是工作樹裡改好的內容，不是 `C:/sle` 的舊版。`--read` 指你的工作樹，題目裡用絕對路徑列出要讀的檔和差異檔。
- `--read` 只收資料夾，不收單一檔案。題目、差異檔和釘住檔都放 `C:/sle_speace/.rsx/run/<名稱>/`，不要放系統暫存夾，agy 讀不到。

選誰、怎麼降級、審幾輪只看 `skills/about/references/seats.md`。

## 流程邊界

本專案唯一研發流程是 SLE。`/sle:review` 會擋，`/sle:drift-hunt` 查連帶影響與散落，和 `/sle:muse` 一樣不放行變更。自主執行是各階段原生能力（autonomy 模式），沒有另外的託管技能。歸檔只在驗收與放行閘門過後。不要在本庫直接啟動目標專案的治理流程，也不要提供底層替代命令。

## 驗證

自檢清單與發布驗收見 [RELEASE.md](RELEASE.md#可跑的-self-check)。Notes、pointer、Claude 臂各有適用條件。付費實呼須有授權，離線結果不得當作宿主實際載入證據。

## 資料、秘密與工作樹

- 不提交 plugin cache、`.env`、token、hook log、`.rsx/run/` 或其他生成物；AGY 的 source 不可直接 link，必須依 `hooks/README.md` 的 staging 邊界驗證。
- 保留他人沒提交的變更。完成前重讀修改檔並執行 `git diff --check`。
- 收尾掃頂層含隱藏檔。Git ignore 不代表可丟棄。清理 `.rsx/`、`.claude/`、`.codex/`、`.agents/`、`.playwright-mcp/` 或 `__pycache__/` 前先跑 `git worktree list`，保留上述 marketplace 和所有活動工作樹（含其整個上層 `.claude/`）。核實所有權、保全資料並依 deletion-policy 取得所需授權後才用 `trash`，確認原路徑消失。
