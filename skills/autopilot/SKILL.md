---
name: autopilot
disable-model-invocation: true
description: 僅使用者顯式呼叫。離場接管 plan/ship，岔路改問異質雙臂，只改檔不存檔。
---

# sle / autopilot — 離場託管（只改檔，不存檔）

使用者要離開電腦、但手上的 change 還沒做完時用。它接管剩下的流程，原本要問使用者的岔路改去問另外兩個模型，主代理自己拍板。

> **僅支援 Claude Code。** 動手前先確認環境變數 `CLAUDECODE` 是否為 `1`；不是就停下來說明，MUST NOT 改任何檔案。MUST NOT 用 `CLAUDE_CODE_*` 前綴匹配代替——Codex 環境本身也帶那個前綴的變數，會誤判。

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換）：plugin 根 = 本 SKILL.md 所在目錄的上上層（`<plugin根>/skills/<name>/SKILL.md`），本機安裝下即 `C:/sle`（分發到他機時以實際安裝根為準）。MUST NOT 把含未替換變數的命令原樣丟進 shell，先組出絕對路徑再執行。

## 1. 啟動（使用者還在場時做完）

1. **宿主檢查**：`CLAUDECODE != "1"` → 停。
2. **列待辦給使用者確認**：從當前 change 的 `tasks.md` 撈未完成項，攤出來，等他直接回覆「開始」才動手。離場前的一般對話不算確認。
3. **寫交接補充**（`.rsx/notes/status.md` 的「交接補充」子段，不另建檔）：change 絕對路徑 / 待辦與明確不做項 / 使用者這次的紅線與偏好 / 已經否決過的死路 / 權限邊界。保留既有 4 個 marker 各出現一次且順序不變，MUST NOT 動 MISSION 段。內容要自足——引用的問題、結論、待辦、警告寫全文，不要用「有 N 個問題」這種代稱。
4. **告知已知限制**：終端機開著不等於 session 活著——睡眠、斷網、配額用完、CLI 子程序崩潰都會讓它停在半路，**沒有自動復活能力**。

**這三種情況直接拒絕啟動**，不要自己補：

- 沒有 active change，或 `tasks.md` 不存在／全部做完
- 核心方案還沒經使用者拍板（需要 `/sle:explore` 定案的，等他回來）
- 不在 Claude Code

## 2. 接管範圍

**只接 `plan` 續跑與 `ship`。MUST NOT 接 `explore`。**

待辦來自 `tasks.md`；explore 階段那個檔還不存在，方向本來就是要使用者拍板的。中途發現需要 explore 定案 → 停手，寫進收尾報告等他回來。

`plan` 的席位補位與 `ship` 的實作派工（`subagent_type` 為 `verifier` / `executor`）維持原行為，autopilot 不覆寫——「同一 session」指的是不開新對話、不用定時器接棒，不是禁止派子代理。

## 3. 卡住時去問 Codex / Gemini

命中下列任一就問，其餘自己決定：

- 同一根因連續 2 次修正仍失敗
- 改動範圍明顯超出預期（本來估 1 個檔、實際要動 3 個以上）
- 要做不可逆或高影響的動作
- 既有 spec / ADR / 測試與工作樹互相矛盾，且現有證據裁不出來
- 看起來需要改動使用者拍板的範圍、不做項或權限邊界

**不要問**：既有測試就能唯一判定的；低風險可逆的內部命名；同一題已經問過只是想多聽幾句。

呼叫方式（`council.py` 沒有 `--arm both`，要呼叫兩次單臂）：

```
python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --arm codex  --prompt-file <cwd>/.rsx/run/tmp/autopilot-ask.md --cwd <目標專案> --command review
python ${CLAUDE_PLUGIN_ROOT}/scripts/council.py --arm gemini --prompt-file <cwd>/.rsx/run/tmp/autopilot-ask.md --cwd <目標專案> --command review
```

prompt 開頭加一行 `autopilot acceptance` 之外的識別字串沒有機械效力——`--command` 目前沿用 `review`，**已知限制是 autopilot 的諮詢與一般 review 在 log／trace 混在同一個 caller identity**。

**兩臂是顧問，不綁定。** 它們的作用是多給候選與反例，不是審查閘門。主代理自己拍板，並記三欄：採納哪一方 / 依據什麼證據 / 另一方的異議是什麼。

- 兩臂都叫不起來 → 照既有降級階梯補位；補位也不行就記「本次無外部視角」自己決定，**MUST NOT 寫成「已取得雙模型確認」**。
- 顧問建議改動使用者拍板的目標、不做項或權限邊界 → 記下來，維持原拍板，等他回來裁。

> **強度**：這些觸發條件沒有任何計數器在背後跑，是靠自律遵守的，**不是可機械判斷的**。失敗次數與根因判定要寫進收尾報告，不要只留在對話裡。文件裡 MUST NOT 把這個機制講成「三個模型把關」——最終決定權始終在主代理。

## 4. 權限：只改工作樹檔案

MUST NOT `git commit`、`git push`、`openspec archive`，也 MUST NOT 執行**任何寫 git index 的命令**（含 `git add`、`git add -N`、`git stage`）。

**`ship` 的截止點是第 4 步 `openspec validate` 之後**，不是 commit 之前——既有 ship 在 commit 前就有 §2 的 `git add -N` 與 §5 的 archive 兩個被禁止的副作用。所以 autopilot 期間 ship 只跑：

§1 `opsx:apply` → §2 實作 review → §3 drift-hunt 驗掃 → §4 `openspec validate --strict` → **停**

§2 要讓審查臂看到新增的檔案，用**絕對路徑清單**傳給它們（file-path mode 本來就這樣用），不要靠 `git add -N` 讓它進 diff。

**MUST NOT 在 `tasks.md` 打勾。** 它不宣稱完成，只記錄做了什麼；完成與否由使用者早上看 diff 判定。

> **這條邊界的實際強度**：本 change 不建 hook、不建 gate、不改 `council.py` 執行邏輯——所以上面每一條 MUST NOT 都是**提示詞層的自律**，沒有任何機制會在執行前攔下 `git add` 或 `opsx:archive`。`skills/ship/SKILL.md` 第 2／5／6／7 步各自帶了就地警語（減少「照順序讀下去就做了」的機率），但那仍然是文字。MUST NOT 把它描述成「擋住了」——真正的機械閘門屬後續 change 的範圍。早上請看 `git status`：**應該是全部未 staged、未 commit**；若不是，就是這條紀律被穿透了，請落一張 Finding。

## 5. 卡住不停手，但沒事可試就停

**降級門檻只有一個：同一項目連續 3 個完整輪次無實質改善。** 門檻之前在同一路徑正常重試，不要一卡住就換路徑（每條路只試一次等於沒試）。

> 計數單位是**項目**不是根因——以根因計數時每輪冒出的往往是不同根因、計數每輪歸零、門檻永遠達不到。

「無實質改善」沿用 `ADR-21`：要有問題消除或 failure scenario 實質緩解的新證據；單純改個 severity、挪個證據定位、調一下範圍措辭不算。

達門檻後依序降級，MUST NOT 在同一層原地重試：

1. **換路徑**（同項目、不同做法）→ 計數歸零
2. 該項目路徑窮盡 → **換項目**，原項目記「路徑已窮盡」
3. 待辦全部處理完或窮盡 → **停手，產出收尾報告**

第 3 層不違反「不設嘗試上限」：沒事可試時繼續呼叫模型不是嘗試，是燒錢。

`plan` 的「最多五輪」與態 1、`ship` 的 FAIL→PAUSE，在 autopilot 期間都解讀為「記錄後再試」，不是終止。

**每次換階段或換項目之前，先重讀 `status.md` 的交接補充，以磁碟內容為準。** 對話被自動壓縮之後，記憶裡的紅線、死路、目標都可能已經走樣。

## 6. 收尾報告

使用者回來時先給這五項：

1. 每個項目**做了什麼**（不是「完成了什麼」）
2. 卡在哪、根因判定、試了幾次
3. 替使用者做過的全部決策（採納方 / 證據 / 另一方異議）
4. **被改動的檔案路徑，逐一列出**
5. 未存檔說明——沒有 commit、沒有 archive、沒有 push

## 已知限制（分發時一併讀）

- **僅 Claude Code**：`disable-model-invocation` 在 Codex／Gemini 宿主是否被尊重未經驗證，故用 `CLAUDECODE` 檢查 fail-closed。其他宿主的支援需各自完成 user-only smoke test。
- **沒有防謊報機制**：它不宣稱完成、不打勾、不存檔，所以早上要靠 diff 對帳而不是讀它的敘述。完成憑證與獨立驗收是後續 change 的範圍。
- **session 死了就停在半路**：沒有自動復活。
- **交接補充會在你自己跑完 `ship` 之後被清空**：`ship` 第 6 步整段覆寫 status.md 的 TACTICAL 段。autopilot 停在第 4 步、不會清掉它，但你早上接手把 ship 跑完時它就沒了——收尾報告的內容要自己留一份，別只依賴交接補充。
