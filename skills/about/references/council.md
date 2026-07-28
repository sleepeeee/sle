# 審查基建：council.py 與背景索引

## 目錄

- 路徑解析
- council.py 內部機制
- 臂路由與 exit code
- claude 臂
- muse 的例外參數
- 背景自動化：auto-index hook

## 路徑解析

若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換，例如 Codex 環境）：plugin 根 = SKILL.md 所在目錄的上上層（`<plugin根>/skills/<name>/SKILL.md`），本機安裝下即 `C:/sle`，分發到他機時以實際安裝根為準。先組出絕對路徑再執行，含未替換變數的命令丟進 shell 會直接失敗。

## council.py 內部機制

穩定路徑走 `${CLAUDE_PLUGIN_ROOT}/scripts/council.py`。

- **codex 臂**：`--json` JSONL 串流（`thread.started` 0.5 秒即時 liveness）+ Popen 兩條並行 reader thread（防 stderr deadlock）+ 60 秒報告卡 + 60 秒 0 event 早夭（exit 7）+ rate-limit 重試一次（exit 6）。
- **gemini 臂**：prompt 長度預檢，超過 16k 字元先降級而不是讓它炸在半路。這個門檻的成因是 gemini 臂把整份 prompt 當命令列參數傳、撞作業系統的命令列長度限制，不是模型讀不下——codex 與 claude 兩臂走 stdin 就沒有這條限制。
- **prompt 上限**：`SLE_PROMPT_LIMIT=8000`，優先序 CLI `--prompt-limit` > env > 預設 8000，超過回 exit 3。
- **live tee**：`.rsx/run/council/live.<arm>.log`，mid-run 可 `tail -f`。
- **structured trace**：`.rsx/run/council/traces/<ts>-<arm>.log`，含 token usage。`SLE_COUNCIL_TRACE=0` 是隱私逃生口。
- **per-arm log**：`.rsx/run/council/log.<arm>.jsonl`，避免雙臂並行寫入 race。`council.py --merge-log` 原生合併寫主 `.rsx/run/council/log.jsonl`（固定枚舉 codex/gemini/claude、排除 muse 行、以 ts 去重），不要主代理手動讀寫合併。

所有 runtime state 落 `.rsx/run/`，該目錄 ignored。

**review / drift-hunt 採 file-path mode**：`REVIEW_INPUT` 是路徑清單 + 摘要 + focus，審查者自己讀檔，不貼全文進 prompt。

## 臂路由與 exit code

`council-arm-routing` spec 是路由的唯一 SSOT，review / drift-hunt / muse 三個 skill 都以「依 council-arm-routing」引用它。

主駕駛偵測 = `CLAUDECODE` env 三態：有 = Claude Code 開車、無且確認 Codex = Codex 開車、都無法確認則 fail loud 要求顯式 `--arm`。

| exit code | 意義 |
|---|---|
| 0 | ok |
| 3 | CLI 不可用（含超過 prompt 上限） |
| 4 | timeout |
| 5 | weak（輸出過短） |
| 6 | rate-limit |
| 7 | silent-arm（無 event 早夭） |

council.py 本身是 dumb dispatcher：只負責「能不能跑這個臂」，不偵測主駕駛。防自審的路由判斷全住在 skill 層。

## 外部臂失敗的降級階梯

這是所有 caller（review、drift-hunt、muse、plan、ship）共用的規則。目標始終是**維持席位數量與獨立視角**，不是減少工作量。

1. **一臂失敗** → 主代理立刻派一個 subagent 補做同一席位。權限與職責等同外部臂，結果就是該席位的結果，不標記為次等。
2. **兩臂都失敗** → 派**兩個**獨立 subagent 補兩個席位。不縮成單一視角、不用「只剩一臂」當理由降低結論的份量。
3. **subagent 機制本身也失敗** → 先修復執行環境（查是什麼原因叫不起來、修掉），修好後補回席位，再回到原本的任務繼續。這類修復不計入 review 輪次，也不是任務結束的理由——不能因為工具壞掉就把沒審過的東西當成審過。
4. **平台沒有 subagent 構造**（Codex 開車時）→ 這是環境限制不是故障，沒得修。雙 CLI 均失效就 fail-safe `PAUSE`，不假裝自審。

補位只在本次 invocation 有效。下一次 invocation 重新嘗試原本的外部臂，不保存失效狀態。

補位過的席位要在回報中標明「由 subagent 補位」，讓使用者知道這一輪的獨立性來源。

## claude 臂

`--arm claude` = headless `claude -p --output-format json --no-session-persistence`，只在 Codex 開車時被召，與 codex/gemini CLI 臂對稱。

- json 非串流，不套 60 秒早夭（等效 `--early-fail-s 0`），靠 skill 傳短 `--timeout 180` 兜底，沒有 mid-run live log。
- `_claude_env` 剝掉全部 `ANTHROPIC_*`：防路由回主駕駛自己的後端變成自審，也防殘留 proxy token 覆蓋 OAuth 打官方 401。
- **已知限制**：claude 臂會載入完整 sle plugin，獨立性不如不載 sle 的 codex/gemini，靠 `prompts/adversarial_review.md` 的中立聲明補強。

## muse 的例外參數

`/sle:muse` 是 council.py 的第三個 caller，不是審查、不走 file-path mode——`CURRENT_THINKING` 直接帶 context 餵進去。

呼叫顯式傳 `--prompt-limit 0 --min-chars 0 --early-fail-s 0 --command muse`，放寬三個 review 專用機制。council.py 對 `command==muse` 有輸出保全分支：timeout 或非 0 退出碼但有內容時不降級。

## 背景自動化：auto-index hook

`hooks/post_tool_use_index.py` + `hooks/_run_index.py`：知識卡（`.rsx/{knowledge,decisions,findings,literature,drift-hunts}` + openspec archive/specs）寫入當下嘗試觸發 best-effort 增量向量索引，讓 explore 中 ad-hoc 建的 REF 通常不必等到 `/sle:ship` 才進索引。

三重 guard 都滿足才 spawn 背景 helper：Write/Edit/MultiEdit 工具 + 知識卡路徑 + 專案有 `.rsx/sle.lock`。引擎（mcall/RAG）未裝 → WARNING + exit 0，不阻擋寫入，知識仍可 grep。

索引語意誠實定位：hook 是 best-effort 即時層（撞鎖即讓、不排隊，非每次必達），`/sle:ship` 第 7 步的前景呼叫才是完整性兜底。兩者共用同一把鎖、天然互斥。背景永不搶 stale 鎖，殘留鎖最遲一個 ship 週期由前景清理。

**已知限制**：若某專案同時有其他 rsx 相容工具的 root marker（例如 `.rsx/config.yaml`）與本 plugin 的 `.rsx/sle.lock`，這類雙棲專案可能雙寫入。只有 `sle.lock` 的純 sle 專案不受影響。

`.rsx/run/index.log` 是 auto-index 唯一的可觀測窗口，背景失敗查這裡。
