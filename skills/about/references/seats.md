# 派席手冊

派審查、漂移追查、發想或終驗的外部席位時，只看這一份。其他技能遇到派席只會連到這裡。

## 何時派

| 動作 | 何時 |
|---|---|
| review（`--kind review`） | plan 定版前；ship 實作完；研究主張被依賴或寫卡前 |
| drift-hunt（`--kind drift`） | plan 與 ship 各一次；研究收尾 |
| muse（`--kind muse`） | 有競爭方向、卡關、想要異質視角時；只給線索，不放行 |
| 終驗 | 研究交付前，你自己派**全新 context**的子代理（優先 `verifier`，不得 fork）；不經 seats.py、不用外部席 |

輪數上限：plan 3 輪、ship 2 輪；研究按命題計，同題拆題、改名、重開不重置。用完就把未解意見寫進已知風險繼續，不加輪。

## 指令

```bash
python ${CLAUDE_PLUGIN_ROOT}/scripts/seats.py quota            # 只想看額度時
python ${CLAUDE_PLUGIN_ROOT}/scripts/seats.py run --kind review --prompt <prompt檔> [--read <目錄>]... [--cwd <專案>]
```

- `${CLAUDE_PLUGIN_ROOT}` 是 SLE 安裝目錄；Codex／agy 用各自的 SLE 安裝路徑，PowerShell 寫法相同。
- 用宿主的**背景執行**跑 `run`，等完成通知，不要前景等。整次預設最多 40 分鐘（`--deadline`）。
- `--read` 是交給審查席的閱讀範圍，可重複；省略時只有 `--cwd`。這是寫進 prompt 的任務範圍，不是沙箱。跨 repo 審查要明給。
- Codex 或 agy 當主持者時加 `--host codex|agy`；Claude Code 會自動辨識。
- 其他選項：`--only codex,agy,cc-sh` 限定可派的外部席（不想用 cc-sh 就不列它），`--no-web` 不派網頁席，`--include-untracked`／`--exclude-untracked` 調整網頁席是否附未追蹤檔（見下），`--difficulty hard` 用較強模型，`--out <目錄>` 指定回程目錄。
- 中斷後用同一個 `--out`、同一份 prompt 再跑一次就是續接：已有回程或已送出的席位不重派；任務不同會被拒絕。
- 政策檔讀不到時工具會停下並告訴你怎麼修。

## 路由（工具自動照做）

主持者以外的兩家 CLI 叫「異質臂」（Claude 主持時是 Codex 與 agy）。

1. 兩家額度都夠：派兩家。
2. 其中一家 0%：宿主子代理＋剩下那家。
3. 兩家都 0%：宿主子代理＋cc-sh（學校模型）。
4. cc-sh 也叫不到：只派一個宿主子代理。

網頁席另外預設加派 1 席：Gemini 網頁優先，確認沒送出（額度用盡、需登入、分頁額滿、冷卻、附件放不下）才換 GPT 網頁；兩家都派不成照常繼續。要同意外送（政策 `consent.web_transfer=allow`）且席位沒被停用才派。

網頁席怎麼拿到材料（工具自動做，不推送任何東西到 GitHub）：
- 讀取範圍（`--read`，沒給才是 `--cwd`）內每個 GitHub 倉庫，取「已推送的最近祖先 SHA」當固定版本，再把讀取範圍內從該 SHA 到工作樹的差異當附件送出。範圍外的修改不外送。
- 未追蹤的新檔：明給 `--read` 時預設送，預設範圍（`--cwd`）時預設不送；`.env*`、`*.pem`、`*secret*`、`*credential*`、`*token*`、`settings.local*`、`*.bak*` 這類檔名永遠略過。輸出會列出送了哪些、略過哪些、因預設排除哪些。
- GPT 網頁能讀 GitHub 上的固定版本，也看得到附件；Gemini 網頁**沒有** GitHub 通道，只看得到附件，沒改動的檔它看不到，所以它的結論只涵蓋附件。附件為空或放不下時不派 Gemini。私有倉庫（如 sle_speace）的固定版本 GPT 網頁是否讀得到未驗證，覆蓋以附件為準。
- 差異是對讀取範圍內全部內容取的，審查對象只是少數檔時請縮小 `--read`。
- 符號連結與 junction 指到讀取範圍外的未追蹤檔不送；硬連結偵測不到，範圍內若有指向敏感檔的硬連結請先移開。外送同意（`consent.web_transfer=allow`）只認全域層與本次 `--set`，專案層 `.rsx/policy.json` 寫了也不生效。

- 額度查不到時照可用派，派了撞牆才換。
- 確認沒送出才換席；已送出但沒回來的不改派，回原派發位置核對。參數或前置錯誤是工具錯誤（回程目錄裡的 `<席>.error`），不換席，照原文修好後換新的 `--out` 重跑；`web_seat.py <席> status --cwd <專案>` 可列出待收的派發。
- 被政策 `council.seats.<席>.enabled=false` 停用的 CLI 席不派（席名 claude、codex、gemini；gemini 就是 agy）。

## 宿主子代理

輸出寫「宿主子代理：輪到你派」時，由你自己派一個子代理，用同一份 prompt（輸出給的路徑），把回覆存到輸出給的 `subagent.md`。

| 主持者 | 怎麼派 |
|---|---|
| Claude Code | Agent 工具：要跑 git diff 或指令的實作審查用 `general-purpose`（交代只讀）；只讀檔的計畫審查或物理主張證偽用 `sle:falsifier` |
| Codex | 開子代理或另一個 `codex exec --sandbox read-only` 對話 |
| agy | 它自己的子代理機制 |

子代理的回覆由你寫進 `subagent.md`，跟其他席放在一起。同源子代理不是獨立視角，交付時要寫明。

## 寫 prompt

範本：審查 `prompts/adversarial_review.md`、漂移 `prompts/drift_hunt.md`、發想 `prompts/muse.md`。prompt 寫審查對象的路徑讓席位自己讀，不要貼全文。席位只讀不改。

## 讀回程與處置

- 回程目錄裡：`<席>.md` 是回覆（逾時結束的可能只有半截，讀時留意）；`<席>.pending` 是已送出但結果沒回來，去 `<席>.log` 看派到哪、回原處核對，不要重派；`<席>.failed` 是確認沒送出，工具已照路由補席；`<席>.error` 是工具錯誤，不補席。網頁席檔名是 `gemini_web`、`chatgpt`。
- 讀每席原文，不靠摘要。每條意見都要處置：採納並修改，或附證據否決。這是判斷，不是格式。
- 各席意見衝突時，回原件查證，不投票。
- 交付時照實寫：派了誰、誰沒派成與原因、同源情形、未解分歧。

## 研究的三關

| 關 | 時點 | 派什麼 |
|---|---|---|
| 一、設計 | 開跑前 | muse、review、drift 各一次，判準先存檔再跑 |
| 二、結論 | 有結果、被依賴或寫卡前 | review；實質改假設或方法時再 muse 一次 |
| 三、收尾 | 卡片與文件完成後 | drift，處置完再終驗 |

- 審查席只拿題目、判準與原始資料；不給主代理的結論草稿或偏好的答案（盲審）。
- 降級到只有同源子代理時，結論照常交付，但標明「同源、單席」，並說這對結論資格的影響。
- 終驗只核對既定事項：採納項是否落實、數字是否符合原件、有哪些沒審過的新宣稱。最多重驗一次，仍不符就寫成已知風險，並撤下確認性資格。

## 遇到意外

依當下情況與過去經驗判斷。
