# delegation：第 4 步「站在巨人肩膀」怎麼派角色

出門找別人做過沒有，雜訊留在子代理，主 context 只進結論。主代理幾個工具呼叫就能做完的單點查證自己做（那是換掉委派方式，不是省掉外部查證）。

> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換）：plugin 根＝explore 的 SKILL.md 所在目錄的上上層（本機即 `C:/sle`）；MUST NOT 把含未替換變數的命令原樣丟進 shell，先組出絕對路徑再執行。

## 角色與選法

角色正本在 `agents/<role>.md`（本文含信封、INVALID_BRIEF、回程格式、通道探測）。依缺口選，不固定派工數：

| 缺口 | 角色 |
|---|---|
| 有沒有現成的 library／工具／服務（預設） | `prior-art`（tech） |
| 口碑、踩坑 | `prior-art`（信封通道填 community） |
| 教學影片、talk | `prior-art`（信封通道填 video，首選 `video-summarizer`） |
| 學界做過沒、用什麼方法 | `lit-scout`（不下載不入庫；要深探走 `/sle:lit`，由主代理判斷是否提議） |
| 主張或方案有沒有被忽略的致命傷（量綱、極限、守恆、競爭解釋） | `falsifier`（唯讀，只讀得到授權的路徑） |
| 專案以前做過沒、舊結論還算不算數，且檢索結果量大 | `knowledge`（唯讀查 RAG／圖譜／卡片，回原件與版本；單筆查詢自己做） |
| 單點查證、範圍窄 | 不派，主代理自己查 |

沒有缺口就不派。同一則訊息內可並行派互不依賴的角色。interactive 模式下一次要派 ≥3 個，先講預估成本再派。

## 信封

派之前填六欄：問題｜why-now｜決策準則｜已知（本機已盤過、不要重找）｜授權邊界｜來源版本。`問題` 或 `決策準則` 空白不要派（角色會回 `INVALID_BRIEF`），先補或問使用者。

## 宿主可用性

- **Claude Code**：plugin 自動發現，呼叫名 `sle:prior-art`、`sle:lit-scout`、`sle:falsifier`、`sle:knowledge`（v2.1.337 實測：角色可發現、可按名派工、回程帶回、`falsifier` 無寫檔工具、`knowledge` 的 Write 被擋；證據歸檔在 sle_speace 的 `openspec/changes/archive/2026-12-09-autonomous-explore-native-agents/evidence/`）。
- **Codex**：plugin 不攜帶角色，需先用 `python scripts/gen_codex_agents.py --dest <目錄>` 安裝成 `sle-<role>.toml`（安裝方式見 `RELEASE.md`）；未安裝視為不可用。**codex-cli 0.174.0 的 `codex exec` 實測無法按專案 `.codex/agents` 名稱派工**（預設與 `multi_agent_v2` 兩次都只有通用角色），所以 Codex 上一律走下面的 fallback，不要宣稱原生派工成功。
- **其他宿主**：fallback，讀 `agents/<role>.md` 本文當提示詞，交給宿主通用子代理，用同一信封，回報標 `fallback`。
- **完全不可用**：主代理自己查，並說明少了哪一層（例如沒有獨立 context 的唯讀攻擊）。

## 回程怎麼用

- 回程格式：結論｜證據（出處＋版本／日期）｜實際用的工具與通道｜失效通道｜限制｜影響哪個決定。失效通道與限制要原樣帶進 explore 出口，不丟。
- 回程是線索，**不計入任何 Council 席位**；muse／review／drift-hunt 只經 council.py／direct seat。
- **fallback 不繼承 tools 限制**：通用子代理只拿到角色本文，沒有 `falsifier` 的 `Read, Glob, Grep` 白名單；本文寫「不能寫檔」只是紀律。任務要求硬唯讀時，只用 Claude 原生 `sle:falsifier`；其他宿主由主代理在信封寫明禁止寫檔；`git status` 只當變更觀測、不是寫入隔離證明，探索出口一律標「唯讀未由工具保證」。
- 唯讀是工作紀律：`prior-art`、`lit-scout`、`knowledge` 有 Bash，技術上能寫檔（`knowledge` 只擋 Write／Edit／NotebookEdit）；只有 `falsifier` 是 tools 硬唯讀。若要派會寫入的子代理，必須分到互不重疊的路徑或序列化。

## 記錄

explore 出口記：派了哪些角色、各自的信封（問題與決策準則即可）、實際回程摘要（含失效通道與限制）；fallback 或自己查要標明。
