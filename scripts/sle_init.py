#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sle_init.py — 自帶 `.rsx/` 初始化（共享契約 + srsx 認養；純 stdlib、零 srsx import）。

建立 SLE 專案的最小 `.rsx/` 狀態骨架與跨 agent 指令入口。
`.rsx/` 僅是 SLE 的資料目錄；本工具不提供或宣告任何 RSX 工作流程。模板全內聯、
無 init-assets 目錄。

v0.1（cap-latest-md-zone-b）：notes/ 為 status.md + log.md + BACKLOG.md 三檔結構。
0.8.85（refactor-python-side）起拔除自動遷移：舊版單檔 notes 的專案不再被自動拆檔，
其 status.md 與 log.md 由使用者手動建立（plan 已知風險 R-1，代價已獲使用者接受）。

用法：
    python sle_init.py [--with-opsx] [--force] [--no-input] [--project-name N]
                       [--skip-gitignore] [--no-bootstrap]
    python sle_init.py --self-check
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

CONTRACT = "sle-rsx-exchange-v0.1"  # cap-latest-md-zone-b：notes 拆檔（status+log+BACKLOG）

_EXPERIMENTS_DIR_RE = re.compile(r'^experiments_dir:\s*"?([^"\n]+?)"?\s*$', re.MULTILINE)


def _experiments_dir(root: Path) -> str:
    """讀 `.rsx/sle.lock` 的 `experiments_dir`（relocate-experiments-into-rsx D7）；
    未設定或解析失敗一律回退 `"experiments"`（改版前唯一行為），不拋例外。"""
    lock = root / ".rsx" / "sle.lock"
    try:
        text = lock.read_text(encoding="utf-8")
    except OSError:
        return "experiments"
    m = _EXPERIMENTS_DIR_RE.search(text)
    return m.group(1).strip() if m else "experiments"


def _sle_version() -> str:
    """從 Claude 宿主 manifest 讀真實版本，避免 generator 版本與 plugin 漂移。
    sle 另有三份宿主 manifest（Codex/Gemini/Antigravity），version 依約定與此份同步；
    此函式只取 Claude 那份當代表值。"""
    pj = Path(__file__).resolve().parent.parent / ".claude-plugin" / "plugin.json"
    try:
        return str(json.loads(pj.read_text(encoding="utf-8")).get("version", "unknown"))
    except (OSError, json.JSONDecodeError, AttributeError):
        return "unknown"


# ───── progress ──────────────────────────────────────────────────

def phase(msg: str) -> None:
    print(f"[sle-init] {msg}", flush=True)


def fail(msg: str, code: int = 1) -> None:
    print(f"[sle-init] ERROR: {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


# ───── 偵測（移植 rsx_init，保留 proven 行為）───────────────────────

def ensure_project_root(start: Path | None = None, bootstrap: bool = True) -> Path:
    """往上找 .git / package.json / pyproject.toml；找不到且 cwd 空 → **會跑 `git init` 改動工作樹**。

    名字用 ensure 不用 detect：它不只是讀，空目錄那條分支會真的建 repo（見下方 `git init`），
    叫 detect 會讓呼叫者以為它是唯讀。
    """
    cwd = (start or Path.cwd()).resolve()
    markers = (".git", "package.json", "pyproject.toml")
    for parent in [cwd, *cwd.parents]:
        if any((parent / m).exists() for m in markers):
            return parent
    if bootstrap and cwd.exists():
        visible = [p for p in cwd.iterdir() if not p.name.startswith(".")]
        if not visible:
            phase(f"  空目錄 {cwd.as_posix()} — 跑 `git init` bootstrap。")
            try:
                subprocess.run(["git", "init", "-q"], cwd=str(cwd), check=True, timeout=10)
                return cwd
            except (OSError, subprocess.SubprocessError) as exc:
                fail(f"自動 `git init` 失敗（{exc}）。請手動 `git init` 後重試，或加 --no-bootstrap。")
    fail(
        f"當前目錄 {cwd.as_posix()} 不在專案根（找不到 .git / package.json / pyproject.toml）。\n"
        "  ↳ 新專案：先 `git init`，或保持空目錄讓 sle 自動 bootstrap。"
    )
    return Path()


def detect_project_name(root: Path, override: str | None) -> str:
    if override:
        return override
    pyproj = root / "pyproject.toml"
    if pyproj.exists():
        try:
            m = re.search(r"\[project\][^\[]*?\bname\s*=\s*[\"']([^\"']+)[\"']",
                          pyproj.read_text(encoding="utf-8"), flags=re.DOTALL)
            if m:
                return m.group(1)
        except OSError:
            pass
    pkg = root / "package.json"
    if pkg.exists():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("name"), str):
                return data["name"]
        except (OSError, json.JSONDecodeError):
            pass
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", root.name.strip()).strip("-")
    return safe or "untitled-project"


# ───── 內聯模板（契約 v0.1：notes 三檔拆檔）─────────────────────────

LOG_HEADER = "# sle 工作日誌（最新在最上、按需 grep、不主動載入）\n"


def _status_md(date: str) -> str:
    """status.md：共用種子保留舊標記，依本次任務交接。"""
    return f"""# sle 狀態（status.md）

> 保留使命與其他工作線。依當前任務採用 SLE 的筆記交接方式。
> 歷史問 `log*.md`（含月檔，按需 grep、不整檔讀）、待辦問 `BACKLOG.md`、其他不來此攬。

<!-- MISSION_START -->
## 大方向（milestone-scope、ship 不洗、由 explore 階段 offer 寫入）

- **目標**：未設定 milestone；長期方向可用 `/sle:explore` 浮出後決定、或暫看 BACKLOG / `grep .rsx/notes/log*.md` 推測
- **為什麼**：—
- **完成判準**：—
- **開始於**：—
<!-- MISSION_END -->

---

<!-- TACTICAL_START -->
## 當前狀態

> 最後更新：{date}

### 現在在做什麼

剛 init、尚無內容。下一步：`/sle:explore <主題>` 開始第一個 change。

### 進行中的 Changes（未 ship）

（無）

### 交接補充

> {HANDOFF_SELF_SUFFICIENCY}
<!-- TACTICAL_END -->
"""


def _log_md(date: str) -> str:
    """log.md：工作日誌、最新在最上、prepend、不主動載入。"""
    return f"""{LOG_HEADER}
## {date} project initialized

- 已完成：`/sle:init` 建立 `.rsx/` 骨架（契約 sle-rsx-exchange-v0.1、notes 拆檔結構）
- 卡關：無
"""


def _backlog_md(date: str) -> str:
    # 5 區、pipe table、精確區名（srsx render_advice_ledger.py 相容）
    return f"""# BACKLOG — sle 待辦 SSOT

> 新 Trust 按需查找、只更新自己的待辦，長度本身不要求拆檔。以下格式與預算適用於 Guarded 與舊約。
> 格式鐵則（srsx render_advice_ledger.py 相容）：四/五區 head 用精確名
> `Active` / `48hr-followup` / `Done` / `Closed-candidate` / `Blocked-on-user`；各區為 pipe table。
> 各區欄數以該區表頭為準，MUST NOT 統一欄數或新增欄位。
> 體積鐵則：每區 ≤30 列、單格 ≤200 bytes。超出的內容落 `backlog/<來源 ID>.md`，原列只留一句話＋連結，
> 例：`| F-001 | 高 | 後點紀律落地 | 見 [F-001.md](backlog/F-001.md) |`。一次只開一個 `backlog/<ID>.md`。
> 初始化於 {date}（sle init 空殼種子）。

## Active

> 進行中 / 待處理。新建議加此區。

| 來源 ID | 優先級 | 主題 | 一行現況證據 |
|---|---|---|---|

## 48hr-followup

> apply / ship 衍生項目，**下次進工作流時** review 升級為 change 或轉 closed-candidate（sle 無排程/daemon，
> 不會自動 48hr 提醒；靠 `/sle:plan` 開場掃此區）。**不計入 Active blocker。**
> 區名沿用 srsx 慣例以相容其 render_advice_ledger.py。

| 來源 ID | 主題 | 觸發升級條件 |
|---|---|---|

## Done

> 已完成並 ship 的建議。

| 來源 ID | 一行說明 |
|---|---|

## Closed-candidate

> 評估後決定不做（wontfix 候選）。

| 來源 ID | 主題 | 一行說明 |
|---|---|---|

## Blocked-on-user

> 受外部 / user 決策阻塞。

| 來源 ID | 主題 | 一行現況證據 |
|---|---|---|
"""


def _ref_001(date: str, ver: str) -> str:
    return f"""---
id: REF-001
type: docs
title: 為什麼引入 sle
url: n/a
status: active
last_updated: {date}
references_to: []
referenced_by: []
---

## 重點

本專案於 {date} 經 `/sle:init`（sle {ver}）初始化。sle = rsx 的極簡研發流替身：
OpenSpec 為底、砍掉 schema/gate/checkbox 儀式，靠異質模型對抗審查（`review`，唯一阻擋點）
與漂移掃描（`drift-hunt`，只提供資訊），explore → plan → ship 三階段、80% 想清楚 20% 做。

## 內容

- 知識資產（`.rsx/`）相容 rsx：REF/ADR/Finding 接該專案流水、能被 rsx RAG 掃到。
- notes 拆檔（契約 v0.1）：`status.md` 當前狀態 + `log*.md` 歷史日誌（按月分檔）+ `BACKLOG.md` 待辦（明細在 `backlog/<ID>.md`）；歷史問 log、待辦問 BACKLOG、其他不來 status 攬。
- 過程精簡：無機械 gate、無雙向 crossref 回填；靠 LLM 判斷 + 雙臂審。

## 來源

sle plugin（`/sle:init`）。本 REF 為初始化歷史錨點，後續 ADR/Finding/REF 的 referenced_by 鏈始於此。
"""


def _gitignore(exp_dir: str = "experiments") -> str:
    # 未設定（預設 experiments）時輸出與改版前逐字相同；有設定才附註路徑來源。
    gi_note = "" if exp_dir == "experiments" else "；路徑依 .rsx/sle.lock 的 experiments_dir"
    return f"""# sle baseline gitignore
# .rsx/ 為知識資產，必 commit；其他常見產物已 ignore。

__pycache__/
*.py[cod]
.venv/
venv/
.pytest_cache/
.mypy_cache/
.ruff_cache/
*.egg-info/
node_modules/
.DS_Store
Thumbs.db
.idea/
logs/
*.log
data/

# sle notes migration bak（手動清理；確認新結構穩定後可刪）
.rsx/notes/latest.md.bak-*

# sle v0.7.0：functional state 全 ignored 落 .rsx/run/（ADR-08 supersede ADR-07）
.rsx/run/

# sle lit 全文 PDF 快取（/sle:lit 下載、輪後保留；不進 repo）
.rsx/literature/pdfs/

# sle exp 實驗重產物（checkpoint/曲線/env.txt；/sle:exp 產、卡本體進 git、results/ 不進{gi_note}）
{exp_dir}/*/results/

# 歷史 bak（v0.6.0 `.sle/` 純工作 + v0.7.0 retire bak、手動清理）
.sle/
.sle.bak-*/
"""


# ───── CLAUDE.md awareness（sle:awareness marker + 4-case FSM）──────

_BEGIN_RE = re.compile(r"<!--\s*sle:awareness:begin(?:\s+v=[^\s>]+)?\s*-->")
_END_RE = re.compile(r"<!--\s*sle:awareness:end\s*-->")

# 交接自足句（本檔 status.md 模板與 awareness 段兩處共用，架構上杜絕雙模板措辭漂移
# ——add-question-style-discipline。原第三個讀者 sle_upgrade._split_latest_md 隨自動遷移
# 一起於 0.8.85 拔除）。
HANDOFF_SELF_SUFFICIENCY = (
    "交接內容 SHALL 自足，讓接手者不靠前次對話也能繼續。"
    "新 Trust 只更新自己的判斷、下一步與原件連結。"
    "Guarded 與舊約交接的問題、結論、待辦和警告寫全文，MUST NOT 只寫「有 N 個問題」「已分析完」這類代稱。過長時保留可獨立理解的摘要與全文連結。"
)


def _awareness_block(ver: str, exp_dir: str = "experiments") -> str:
    # 未設定（預設 experiments）時輸出與改版前逐字相同；有設定才加 experiments_dir 說明。
    if exp_dir == "experiments":
        exp_where = "專案根\n`experiments/`"
        exp_card = "專案根 `experiments/`"
    else:
        exp_where = (f"實驗目錄\n（`.rsx/sle.lock` 的 `experiments_dir`，未設定時為專案根 `experiments/`；"
                     f"本專案：`{exp_dir}/`）。\n`{exp_dir}/`")
        exp_card = f"實驗目錄 `{exp_dir}/`"
    begin = f"<!-- sle:awareness:begin v={ver} -->"
    inner = f"""
@AGENTS.md

## SLE 工作流程

> Trust 從 `.rsx/notes/status.md` 接手，按需查原件。Guarded 與舊約依序讀取：本檔 → .rsx/notes/status.md → .rsx/notes/BACKLOG.md
> （`.rsx/notes/log*.md` 為歷史日誌、按月分檔、不主動載入、要查歷史就 grep 所有月檔，MUST NOT 整檔讀。）
> SLE 設計/流程哲學/資料目錄契約/產出時機 → SLE 外掛的 `skills/about/`（跨切設計參考，使用者可用 `/sle:about` 打開）。

| 階段 | 指令 |
|---|---|
| 初始化 | `/sle:init`（已完成） |
| explore | `/sle:explore` |
| plan | `/sle:plan` |
| ship | `/sle:ship` |

## 發想

`/sle:muse`：召異質雙臂當發想夥伴補角度（臂集合依主駕駛路由；早喊深挖問題 / 晚喊檢查方案），不是阻擋點、
不出 verdict、不擋任何流程。`/sle:explore` 第 5 動作固定跑一次（拍板前），其他階段隨時可獨立喊。

## 文獻深探（ad-hoc、非階段）

`/sle:lit <主題們>`：多主題批量文獻深探——aero 搜尋 → 下載全文 → Sonnet 子代理建三層 LIT 卡 →
literature RAG 索引。產物落 `.rsx/literature/`（LIT 卡 + RUN log）。工具型 skill、不參與 ship 收尾守門。

## 實驗記錄（ad-hoc、非階段）

`/sle:exp <想跑什麼>`：陪一個實驗走完一生——設計站七問（mode 分級）→ 開卡 → 跑（含背景長訓練生命週期）→
收卡。change 內（ship 執行含訓練/評估/數值實驗的 task）與 ad-hoc 獨立呼叫共用一個入口。產物落{exp_where} 根目錄只允許 `EXP-NN_<slug>/`、`probe-<slug>/`、`shared/`、`README.md`；probe 需 Trigger/Status，confirmatory 三特徵升級正式 EXP，`Reviewed: yes` 且被本 change 觸及仍須重掃。工具型 skill、
不參與 ship 收尾守門；EXP 卡過程層、永不刪。

## SLE 知識資產（`.rsx/`）

- REF 知識點 → `.rsx/knowledge/`；ADR → `.rsx/decisions/`；Finding → `.rsx/findings/`
- LIT 文獻卡 + RUN log → `.rsx/literature/`（`/sle:lit` 產；PDF 快取在其 `pdfs/`、gitignore）
- EXP 實驗卡 → {exp_card}（`/sle:exp` 產；`results/` 重產物 gitignore、卡本體進 git）
- 知識目錄（機械生成、可重建）→ `.rsx/notes/INDEX.md`（知識）、`ASSETS.md`（可重用工具與文件）、`DECISIONS.md`（使用者定案，來源 `.rsx/user-decisions/`）；按需 grep 再讀原件，不整份載入
- 當前狀態 → `.rsx/notes/status.md`；工作日誌 → `.rsx/notes/log*.md`（按月分檔、不主動載、要查就 grep）
- 待辦追蹤 → `.rsx/notes/BACKLOG.md`。沿用原任務契約，筆記交接見 SLE 的 `rsx-exchange.md`。

## 提問紀律（向使用者提問時）

SHALL：不要求先懂內部術語／開發史代號；多岔路要使用者拍板時用 `AskUserQuestion` 選項式、
每個選項寫清楚「選了會怎樣」、有推薦解排第一標「（推薦）」；比喻與解釋深度視使用者背景調整。
MUST NOT 用純文字開放問句要求使用者自己解碼術語。**邊界**：只管真正阻斷點（方案方向／
破壞性或不可逆操作／正式決策）；常規實作細節依「預設最大自主權」直接推進、事後說明，
MUST NOT 把一般技術選擇擴大為阻斷式提問。

## Handoff（換視窗交接）

使用者要求「換視窗 / 寫交接 / 存狀態」或「寫交接到 status」時，交接內容依性質分流，handoff 動作本身不動 MISSION。
{HANDOFF_SELF_SUFFICIENCY}
""".rstrip("\n")
    return f"\n{begin}\n{inner}\n<!-- sle:awareness:end -->\n"


def _classify(text: str) -> str:
    begins = list(_BEGIN_RE.finditer(text))
    ends = list(_END_RE.finditer(text))
    if not begins and not ends:
        return "A"
    if not begins and ends:
        return "D"
    if len(begins) == 1 and len(ends) == 1 and ends[0].start() > begins[0].start():
        return "B"
    return "C"


def _write_awareness(claude_md: Path, block: str, project_name: str | None) -> None:
    """寫 CLAUDE.md awareness block（共用：init 新檔 / ensure_upgrade 更新既有）。

    參數叫 `claude_md` 不叫 `claude`：它是 CLAUDE.md 的**檔案路徑**，不是 claude CLI 也不是 claude 臂。
    """
    if not claude_md.exists():
        header = f"# {project_name or 'project'} — Claude 專案指令\n\n@AGENTS.md\n\n> SLE 已初始化於 `.rsx/`；本檔匯入共同規則並補充 SLE 流程。\n"
        claude_md.write_text(header + block, encoding="utf-8")
        phase("  + CLAUDE.md")
        return
    existing = claude_md.read_text(encoding="utf-8")
    state = _classify(existing)
    if state in ("C", "D"):
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
        backup = claude_md.with_name(f"CLAUDE.md.sle-bak-{ts}")
        shutil.copy2(claude_md, backup)
        fail(f"CLAUDE.md sle:awareness marker 殘缺（Case {state}）；已備份 {backup.name}，原檔未改。手動修復後重跑。")
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
    backup = claude_md.with_name(f"CLAUDE.md.sle-bak-{ts}")
    shutil.copy2(claude_md, backup)
    if state == "B":
        pattern = re.compile(r"\n?" + _BEGIN_RE.pattern + r".*?" + _END_RE.pattern + r"\n?", re.DOTALL)
        updated = pattern.sub("\n" + block.strip("\n") + "\n", existing, count=1)
        claude_md.write_text(updated, encoding="utf-8")
        phase(f"  ~ CLAUDE.md（awareness 替換；backup {backup.name}）")
    else:  # A
        claude_md.write_text(existing.rstrip() + block, encoding="utf-8")
        phase(f"  ~ CLAUDE.md（追加 awareness；backup {backup.name}）")


def write_claude_md(root: Path, project_name: str, ver: str) -> None:
    _write_awareness(root / "CLAUDE.md", _awareness_block(ver, _experiments_dir(root)), project_name)


def _kb_entry() -> str:
    """知識入口一句話，正本在 kb_index.KB_ENTRY（hooks/kb_hooks.py 在舊專案缺這句時也用同一句補注）。"""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import kb_index
    return kb_index.KB_ENTRY


def _append_kb_entry(agents: Path) -> None:
    """既有 AGENTS.md 缺知識入口句時在檔尾補一句；原文逐位元組不動、換行沿用原檔、有標記就不再補。"""
    import kb_index  # _kb_entry() 已把 scripts/ 放進 sys.path
    entry = _kb_entry()
    root = agents.parent
    if not kb_index.inside(root, agents) or not kb_index.inside(root, root / kb_index.RUN):
        phase("  ! AGENTS.md 或 .rsx/run 連到專案外，不補知識入口句")
        return
    fd = kb_index._acquire(root / kb_index.RUN / "agents.lock")
    if fd is None:
        phase("  ~ AGENTS.md（別的升級正在寫，這次不補）")
        return
    try:
        data = agents.read_bytes()  # 鎖內重讀再判斷：兩個升級同時跑也只補一次
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            phase("  ! AGENTS.md 不是 UTF-8，不補知識入口句")
            return
        if kb_index.has_kb_entry(text):
            phase("  ~ AGENTS.md（existing, 已有知識入口句）")
            return
        nl = b"\r\n" if b"\r\n" in data else b"\n"
        lead = b"" if not data or data.endswith(b"\n") else nl  # 檔尾沒換行先補一個
        target = agents.resolve()  # 符號連結：替換它指向的真檔（已確認在專案內），連結本身保留
        if not os.access(target, os.W_OK) or target.stat().st_nlink > 1:
            phase("  ! AGENTS.md 唯讀或是硬連結，不補知識入口句")  # POSIX 的 replace 不看原檔權限；硬連結替換會切斷
            return
        tmp = None
        try:  # 同目錄唯一暫存檔（排他建立）再整檔替換：寫到一半中斷也不會截斷使用者原檔
            fd_t, name = tempfile.mkstemp(prefix=".AGENTS.", suffix=".sle-tmp", dir=target.parent)
            tmp = Path(name)
            with os.fdopen(fd_t, "wb") as fh:
                fh.write(data + lead + (nl if data else b"") + entry.encode("utf-8") + nl)
            shutil.copymode(target, tmp)
            os.replace(tmp, target)
        except OSError as e:
            if tmp is not None:
                try:  # copymode 可能已把暫存檔設成唯讀，先解開才刪得掉
                    os.chmod(tmp, 0o644)
                    tmp.unlink()
                except OSError:
                    pass
            phase(f"  ! AGENTS.md 寫不進去（{e.__class__.__name__}），略過知識入口句")
            return
        phase("  ~ AGENTS.md（existing, 補上知識入口句）")
    finally:
        kb_index._release(fd)


def write_agents_md(root: Path, project_name: str) -> None:
    """建立 Codex 原生入口；既有專案規則不覆寫，只在缺知識入口句時於檔尾補一句。"""
    agents = root / "AGENTS.md"
    if agents.exists():
        if agents.is_file():
            _append_kb_entry(agents)
        return
    agents.write_text(
        f"# {project_name} — 專案指令\n\n"
        "## SLE 工作流程\n\n"
        "本專案唯一研發流程是 SLE：`/sle:init` → `/sle:explore` → `/sle:plan` → `/sle:ship`；"
        "獨立守門使用 `/sle:review`、`/sle:drift-hunt`；自主執行是各階段原生能力，不需另喊技能。"
        "`.rsx/` 是 SLE 狀態與知識資料目錄，"
        "不是另一套工作流程入口。\n\n"
        "新對話先讀 `AGENTS.md`，再從 `.rsx/notes/status.md` 接手，依本次 SLE 任務查 `BACKLOG.md`。"
        "筆記交接見 SLE 的 `rsx-exchange.md`。"
        "歷史日誌 `.rsx/notes/log*.md`（按月分檔）僅按需 grep，MUST NOT 整檔讀。\n\n"
        f"{_kb_entry()}\n",
        encoding="utf-8",
    )
    phase("  + AGENTS.md")


# ───── sle.lock（契約 v0.1）─────────────────────────────────────────

def write_lock(root: Path, ver: str) -> None:
    dst = root / ".rsx" / "sle.lock"
    if dst.exists():
        # 既有 lock：若 contract 還是 v0、升至 v0.1（migration 觸發）
        text = dst.read_text(encoding="utf-8")
        if "sle-rsx-exchange-v0.1" in text:
            phase("  ~ .rsx/sle.lock（existing v0.1, skipped）")
            return
        if "sle-rsx-exchange-v0" in text:
            new_text = text.replace("sle-rsx-exchange-v0\"", f"{CONTRACT}\"")
            new_text = new_text.replace('contract: "sle-rsx-exchange-v0"', f'contract: "{CONTRACT}"')
            dst.write_text(new_text, encoding="utf-8")
            phase(f"  ~ .rsx/sle.lock（contract 升至 {CONTRACT}）")
            return
        phase("  ~ .rsx/sle.lock（existing, skipped）")
        return
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    content = (
        f'contract: "{CONTRACT}"\n'
        f'generator: "sle@{ver}"\n'
        f'init_timestamp: "{ts}"\n'
        f'source: "sle-plugin"\n'
    )
    dst.write_text(content, encoding="utf-8")
    phase(f"  + .rsx/sle.lock（contract: {CONTRACT}）")


def update_gitignore(root: Path, skip: bool) -> None:
    """逐項冪等補各條 ignore pattern；既有 gitignore 也補新增條目。

    v0.7.0 修法（functional-state-no-git、plan review Gemini M4 採納）：
    - 改用 strip 後**逐行精確匹配**（原本 `pat not in text` 包含檢查、`# .rsx/run/` 註解或
      `.rsx/run/abc/` 子目錄都會誤判 True → 漏補本條）
    - needs list：新增 `.rsx/run/`（v0.7.0 主目錄）、保留 `.sle/` + `.sle.bak-*/`
    """
    if skip:
        phase("  - 跳過 .gitignore（--skip-gitignore）")
        return
    gi = root / ".gitignore"
    exp_dir = _experiments_dir(root)
    needs = [
        (".rsx/notes/latest.md.bak-*", "# sle notes migration bak（手動清理）"),
        (".rsx/run/", "# sle v0.7.0 functional state（全 ignored；ADR-08 supersede ADR-07）"),
        (".rsx/literature/pdfs/", "# sle lit 全文 PDF 快取（/sle:lit 下載、輪後保留；不進 repo）"),
        (f"{exp_dir}/*/results/", "# sle exp 實驗重產物（checkpoint/曲線/env.txt；/sle:exp 產、卡本體進 git、results/ 不進"
         + ("" if exp_dir == "experiments" else "；路徑依 .rsx/sle.lock 的 experiments_dir") + "）"),
        (".sle/", "# 歷史：v0.6.0 純工作目錄（v0.7.0 已 retire；bak 仍 ignore）"),
        (".sle.bak-*/", "# sle retire bak（v0.6.0 + v0.7.0 migration；手動清理）"),
    ]
    if not gi.exists():
        gi.write_text(_gitignore(exp_dir), encoding="utf-8")
        phase("  + .gitignore（基礎範本；.rsx/run/ + .sle/ + bak 已 ignore）")
        return
    text = gi.read_text(encoding="utf-8")
    # 精準行匹配：strip 後逐行比對、防註解 / 子目錄誤判
    existing_lines = {ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")}
    appended: list[str] = []
    for pat, comment in needs:
        if pat not in existing_lines:
            text = text.rstrip() + f"\n\n{comment}\n{pat}\n"
            existing_lines.add(pat)
            appended.append(pat)
    if appended:
        gi.write_text(text, encoding="utf-8")
        phase(f"  ~ .gitignore（補 {len(appended)} 條：{', '.join(appended)}）")
    else:
        phase("  - .gitignore 已含所有 pattern，未修改")


# ───── opsx 整合（--with-opsx）─────────────────────────────────────

def opsx_ready(root: Path) -> bool:
    return all((root / "openspec" / name).is_dir() for name in ("changes", "specs"))


def maybe_init_opsx(root: Path, with_opsx: bool) -> bool | None:
    if (root / "openspec").exists():
        if not opsx_ready(root):
            phase("  WARN: openspec/ 缺少 changes 或 specs，請先檢查既有內容，未自動覆寫")
            return False
        phase("偵測到既有 OpenSpec 目錄，僅核對結構，不重複 init")
        return None
    if not with_opsx:
        phase("  [提示] 後續 /sle:plan / /sle:ship 內部用 opsx；補裝：`openspec init` 或重跑 --with-opsx")
        return False
    exe = shutil.which("openspec")
    if exe is None:
        phase("  WARN: openspec CLI 不在 PATH；跳過自動 init（手動 `openspec init`）")
        return False
    tools = _opsx_tools(exe)
    phase(f"Running: openspec init --tools {tools} ...")
    r = None
    for t in (tools, "none") if tools != "none" else ("none",):  # 宿主整合不支援時退回 none：init 本身仍要成功
        try:
            r = subprocess.run([exe, "init", "--tools", t], cwd=str(root), capture_output=True, text=True, timeout=60, check=False)
        except (OSError, subprocess.SubprocessError) as exc:  # 逾時可能留下半成品：不盲目重試，請使用者檢查 openspec/ 後手動補
            phase(f"  WARN: openspec init 失敗（{exc}）；檢查 openspec/ 是否有半成品，再手動 `openspec init`，或重跑本入口 --with-opsx")
            return False
        if r.returncode == 0:
            phase("openspec init 已執行")
            return opsx_ready(root)
        phase(f"  WARN: openspec init --tools {t} exit {r.returncode}")
        if (root / "openspec").exists():
            break
    return False


_OPSX_HOSTS = {"claude": "claude", "codex": "codex", "agy": "antigravity"}  # 宿主執行檔 → OpenSpec 的工具名


def _parse_opsx_supported(help_text: str) -> set:
    m = re.search(r"list of:(.*?)(?:Also accepted|\n\s*--)", help_text, re.S)
    return set(re.findall(r"[a-z0-9-]+", m.group(1))) if m else set()


def _opsx_tools(exe: str) -> str:
    """依本機實際裝了哪些宿主，且 OpenSpec 自己的 --help 列得出的工具名，組出 --tools 參數；對不上就是 none。"""
    try:
        h = subprocess.run([exe, "init", "--help"], capture_output=True, text=True, timeout=30, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return "none"
    supported = _parse_opsx_supported(h)
    picked = [t for exe_name, t in _OPSX_HOSTS.items() if shutil.which(exe_name) and t in supported]
    return ",".join(picked) or "none"


def policy_confirm_summary(root: Path) -> list[str]:
    """init 的原生確認步：列出此專案的有效審查配置與尚未問過的授權，並給存檔指令；實際詢問由 /sle:init 技能做。"""
    try:
        import sle_policy
        pol = sle_policy.resolve(str(root))["policy"]
    except Exception as exc:  # noqa: BLE001  政策讀不到不擋初始化，但要明說
        return [f"[CONFIRM-POLICY] 無法讀取政策（{exc}）；請手動跑 sle_policy.py show --cwd {root}"]
    web_ok = pol["consent"]["web_transfer"] == "allow"
    seats = [k + ("（網頁席，尚未獲傳輸同意，目前不會派）" if k in ("chatgpt", "gemini_web") and not web_ok else "")
             for k, v in pol["council"]["seats"].items() if v["enabled"]]
    out = ["[CONFIRM-POLICY] 此專案的有效設定（繼承全域；請向使用者展示並確認，可覆寫）：",
           f"  審查席位（啟用）：{', '.join(seats) or '無（只有同源子代理保底）'}",
           f"  git：commit={pol['git']['commit']}、push={pol['git']['push']}；自主程度：{pol['autonomy']['mode']}"]
    out.append("  授權：" + "、".join(f"{k}={v}" for k, v in pol["consent"].items()))
    unasked = [k for k, v in pol["consent"].items() if v == "unasked"]
    if unasked:
        out.append("  [待確認] 尚未問過使用者：" + "、".join(f"consent.{k}" for k in unasked) + "（未確認前相關動作一律不做）")
    out.append(f"  存檔：python <plugin>/scripts/sle_policy.py set <鍵> <JSON> --scope project --cwd \"{root.as_posix()}\"")
    return out


# ───── 主流程 ─────────────────────────────────────────────────────

def _write_if_absent(path: Path, content: str, label: str) -> None:
    """冪等：既有檔不覆寫（保護 user 內容），缺則建。"""
    try:
        with path.open("x", encoding="utf-8") as seed:
            seed.write(content)
    except FileExistsError:
        phase(f"  ~ {label}（existing, skipped）")
        return
    phase(f"  + {label}")


# ───── migration helpers 抽到 sle_upgrade（cap-hook-and-migration-split 2026-06-30）─────

from sle_upgrade import (
    _status_md_valid,
    _log_md_valid,
    _check_existing_claude_awareness,
)




# 偵測到 notes 單檔時唯一的提示句，ensure_upgrade_structure 與 create_structure 共用
# （6.5 實測發現無 sle.lock 的舊專案走 create_structure，原本完全不會看到這句話）。
_LEGACY_LATEST_HINT = (
    "  ! 偵測到既有 notes 單檔：自動拆檔已於 0.8.85 退役，請手動建 .rsx/notes/ 的 status.md 與 "
    "log.md 兩檔（模板見 sle:init；不想手刻就走「先備份再刪除該單檔後重跑 init 讓它種種子」那條）。"
    "BACKLOG.md 不用你刻：本腳本在下面的分支之外無條件補種五區表頭（自己刻很容易錯欄數）。"
    "原專案規則沿用，待辦依任務交接規則查閱。"
    "status.md 與 log.md 不建，新對話就找不到狀態檔"
)
# 0.8.85 連同拔掉的還有兩支自動搬遷（.sle/ 與 .rsx/council/ → .rsx/run/）。拔了之後對舊安裝者
# 唯一的防護就是讓它看得見（2026-10-27 codex 審查臂第 2 輪 Major）。指令照 change 已知風險段原文。
_LEGACY_COUNCIL_HINT = (
    "  ! 偵測到 .rsx/council/：自動搬遷已於 0.8.85 退役，舊 council 記錄不會自己出現在新位置。"
    "要保留請手動搬：mv .rsx/council/* .rsx/run/council/"
)
_LEGACY_SLE_HINT = (
    "  ! 偵測到 .sle/：自動搬遷已於 0.8.85 退役，這個目錄不會被自動搬走或改名。"
    "確認內容後手動處理：mv .sle .sle.bak-manual"
)


def _warn_legacy_paths(root: Path) -> None:
    """舊路徑遺留提示：一律不動檔案，搬不搬是使用者的決定。

    掛在兩條 init 路徑的共同進入點（升級走 ensure_upgrade_structure、
    全新但已有 notes 走 create_structure，見 :683 那次呼叫）——只掛一邊時，無 sle.lock 的舊安裝者會看不到提示
    （2026-10-27 probe_65 乙態實測抓到的）。
    """
    if (root / ".rsx" / "council").exists():
        phase(_LEGACY_COUNCIL_HINT)
    if (root / ".sle").exists():
        phase(_LEGACY_SLE_HINT)


def ensure_upgrade_structure(root: Path) -> None:
    """補建缺失的契約 v0.1 元素：缺失目錄、缺檔種子、檢查既有入口、lock 升級。

    0.8.85（refactor-python-side）拔除自動拆檔遷移：舊版 notes 單檔存在的專案
    **不再**被自動拆成 status.md + log.md，也不再產生 timestamped bak；該專案的
    status.md／log.md 由使用者手動建立（plan 已知風險 R-1）。本函式對那種專案
    不動 notes 兩檔，只補目錄、檢查入口、升 lock。

    - 保留既有專案規則，指出過時入口
    - 升 sle.lock contract v0 → v0.1
    - idempotent 雙重判定：notes 單檔不存在 AND status 4-marker 合規 AND log header 在 → skip
    """
    rsx = root / ".rsx"
    notes = rsx / "notes"

    # 0) 補建缺失目錄（v0.7.0：移除 guard/council、不建 run/——run 由 writer mkdir-safe 自舉；
    # functional-state-no-git、ADR-08）
    # archive/ 由 sle_upgrade --fix-notes 需要時才建，init MUST NOT 預建（預建＝承諾一個不會有的去處）
    for sub in ("knowledge", "decisions", "findings", "notes", "notes/backlog", "drift-hunts", "user-decisions"):
        d = rsx / sub
        if not d.exists():
            d.mkdir(parents=True, exist_ok=True)
            phase(f"  + .rsx/{sub}/ (升級補建)")
        if sub in ("decisions", "findings", "drift-hunts", "notes/backlog", "user-decisions"):
            gk = d / ".gitkeep"
            if not gk.exists():
                gk.write_text("", encoding="utf-8")
                phase(f"  + .rsx/{sub}/.gitkeep")

    # 1) idempotent 雙重判定：已拆過 → skip
    latest = notes / "latest.md"
    status = notes / "status.md"
    log = notes / "log.md"
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    already_migrated = (
        not latest.exists()
        and _status_md_valid(status)
        and _log_md_valid(log)
    )
    if already_migrated:
        # 只報本分支真的驗過的两項；BACKLOG.md 由下面 1b 無條件補，不寫進這裡的「已就緒」
        phase("  - notes 骨架已就緒（notes 單檔不存在 + status 4-marker + log header 合規）、skip；"
              "BACKLOG.md 交下面 1b 無條件補種")
    elif latest.exists():
        # 0.8.85 起不再自動拆檔（refactor-python-side、plan 已知風險 R-1）：
        # 這種專案照原樣留著它的 notes 單檔，只補目錄／awareness／lock，不動 status.md 與 log.md。
        phase(_LEGACY_LATEST_HINT)
    elif not status.exists():
        # 既有專案無 notes 單檔也無 status（罕見：v0 init 後 notes 被刪）→ 補種子
        _write_if_absent(status, _status_md(date), ".rsx/notes/status.md")
        _write_if_absent(log, _log_md(date), ".rsx/notes/log.md")

    # 1b) BACKLOG.md 缺檔一律補種子，**不受上面三分支限制**。
    #     實測指紋：升級路徑原本只在 `not status.exists()` 那支補檔，status.md 與 log.md 都在、
    #     唯獨 BACKLOG.md 被刪的專案走 `already_migrated` 分支 → 永不補 → `--check-notes`
    #     永久紅「BACKLOG.md 不存在」、`--fix-notes` 回 []、照 :577 的手動指示也建不到五區表頭
    #     ＝紅牌沒有出口（連「去跑 init」這條路都是假的）。_write_if_absent 冪等，照常跳過。
    _write_if_absent(notes / "BACKLOG.md", _backlog_md(date), ".rsx/notes/BACKLOG.md")

    # 2b) 舊路徑遺留提示（與 create_structure:683 同一支，避免只掛一條路徑）
    _warn_legacy_paths(root)

    # 既有專案可同時承載不同版本任務。
    _check_existing_claude_awareness(root, _sle_version())

    # 4) 升 sle.lock contract（v0 → v0.1）
    write_lock(root, _sle_version())

    # 5) 三份知識目錄（INDEX／ASSETS／DECISIONS）：冪等、內容沒變不寫檔
    _build_kb(root)



def _build_kb(root: Path) -> None:
    """生成 `.rsx/notes/` 的三份機械目錄；失敗只提示，不擋 init（知識鉤子第一次觸發時也會補建）。"""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import kb_index
        phase(f"  ~ 知識目錄 INDEX／ASSETS／DECISIONS：{kb_index.ensure(root)}")
    except Exception as exc:  # noqa: BLE001 — init 不因目錄生成失敗而中斷
        phase(f"  ! 知識目錄生成失敗（{type(exc).__name__}: {exc}）；之後任一知識鉤子觸發時會再試")


def create_structure(root: Path, project_name: str, ver: str, skip_gitignore: bool) -> None:
    rsx = root / ".rsx"
    phase("建立 .rsx/ 結構...")
    # v0.7.0：只建知識 + 工作流目錄；run/ 由 writer mkdir-safe 自舉（functional-state-no-git）
    # archive/ 不預建：它是 --fix-notes 溢出時才出現的去處（同 ensure_upgrade_structure）
    for sub in ("knowledge", "decisions", "findings", "notes", "notes/backlog", "drift-hunts", "user-decisions"):
        (rsx / sub).mkdir(parents=True, exist_ok=True)
    for sub in ("decisions", "findings", "drift-hunts", "notes/backlog", "user-decisions"):
        gk = rsx / sub / ".gitkeep"
        if not gk.exists():
            gk.write_text("", encoding="utf-8")
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    _write_if_absent(rsx / "knowledge" / "REF-001-why-sle.md", _ref_001(date, ver), ".rsx/knowledge/REF-001-why-sle.md")
    # 種子防呆（與 ensure_upgrade_structure 同一條件、refactor-python-side 6.1）：
    # 有 notes 單檔（例：先跑派席生出 notes 才跑 init）代表這是舊結構專案，
    # 種入模板會被當成遷移結果、跟「手動建 status.md／log.md」的宣稱打臉 → 兩檔都不種。
    if not (rsx / "notes" / "latest.md").exists() and not (rsx / "notes" / "status.md").exists():
        _write_if_absent(rsx / "notes" / "status.md", _status_md(date), ".rsx/notes/status.md")
        _write_if_absent(rsx / "notes" / "log.md", _log_md(date), ".rsx/notes/log.md")
    elif (rsx / "notes" / "latest.md").exists():
        # 走這條的代表 init 前就已有 notes（例：先跑過派席或 v0 舊安裝者沒有 sle.lock）。
        # 不種模板也要讓安裝者知道要自己建檔，否則 awareness directive 會指向不存在的 status.md。
        phase(_LEGACY_LATEST_HINT)
    _warn_legacy_paths(root)
    _write_if_absent(rsx / "notes" / "BACKLOG.md", _backlog_md(date), ".rsx/notes/BACKLOG.md")
    phase("  + .rsx/decisions/ (空)  + .rsx/findings/ (空)  + .rsx/drift-hunts/ (空)")
    write_lock(root, ver)
    _build_kb(root)
    phase("寫 AGENTS.md 與 CLAUDE.md...")
    write_agents_md(root, project_name)
    write_claude_md(root, project_name, ver)
    update_gitignore(root, skip_gitignore)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sle_init", description="初始化 sle .rsx/ 骨架（共享契約 v0.1）。")
    ap.add_argument("--project-name")
    ap.add_argument("--no-input", action="store_true")
    ap.add_argument("--skip-gitignore", action="store_true")
    ap.add_argument("--force", action="store_true", help="覆寫既有 .rsx/")
    ap.add_argument("--with-opsx", action="store_true", help="專案無 openspec/ 時自動 `openspec init`")
    ap.add_argument("--no-bootstrap", action="store_true", help="找不到專案 marker 時不自動 git init")
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args(argv)

    if a.self_check:
        import sle_policy
        with sle_policy.isolated_global():
            return _self_check()

    ver = _sle_version()
    phase(f"sle {ver} — 檢查專案根...")
    root = ensure_project_root(bootstrap=not a.no_bootstrap)
    phase(f"專案根：{root.as_posix()}")

    if (root / ".rsx" / "sle.lock").exists() and not a.force:
        # 升級補建：缺失目錄、缺檔種子、檢查既有入口、lock v0 → v0.1。
        ensure_upgrade_structure(root)
        if not (root / "AGENTS.md").exists():
            write_agents_md(root, detect_project_name(root, a.project_name))
        # ship drift verify Drift 1 採納：升級路徑也須觸發 update_gitignore、否則 .sle/ + .sle.bak-*/ 補不到
        update_gitignore(root, a.skip_gitignore)
        phase("已偵測既有 .rsx/ 初始化（sle.lock 存在）。--force 才覆寫；升級補建已執行。")
    else:
        project_name = detect_project_name(root, a.project_name)
        create_structure(root, project_name, ver, a.skip_gitignore)
        phase(f"sle {ver} 骨架已建於 {(root / '.rsx').as_posix()}")

    ready = maybe_init_opsx(root, a.with_opsx)
    for line in policy_confirm_summary(root):
        phase(line)
    if a.with_opsx and ready is None:
        phase("[未確認] 既有目錄無法證明上次 OpenSpec 初始化成功。請核對上次結果與所需工具整合，勿覆寫原件。")
        return 0
    if a.with_opsx and not ready:
        phase("[未完成] SLE 骨架已就緒，OpenSpec 未確認完成。檢查半成品與上方警告後再執行 openspec init。")
        return 0
    phase("下一步：先確認上面的政策，再 `/sle:explore <主題>` 開始第一個 change。")
    return 0


# ───── self-check ─────────────────────────────────────────────────

def _self_check() -> int:
    import sle_policy
    sle_policy.assert_isolated()
    assert _parse_opsx_supported("--tools <tools>  list of: amazon-q,\n  claude, codex, antigravity.\n  Also accepted: windsurf") == {"amazon-q", "claude", "codex", "antigravity"}, "從 OpenSpec help 解析支援的工具名"
    assert _parse_opsx_supported("沒有這段") == set(), "解析不到就空集合（呼叫端退回 none）"
    import tempfile

    # 0) 零 srsx 依賴
    src = Path(__file__).read_text(encoding="utf-8")
    imported = re.findall(r"^\s*(?:import|from)\s+([\w.]+)", src, re.MULTILINE)
    for mod in imported:
        top = mod.split(".")[0]
        assert top not in ("srsx", "workflow_cli", "packs", "maintain_core"), f"零 srsx 依賴違反：import {mod}"

    from unittest.mock import patch
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        with patch.object(shutil, "which", return_value=None):
            assert not maybe_init_opsx(root, True)
        (root / "openspec").mkdir()
        assert not maybe_init_opsx(root, True)
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        def failed_init(*args, **kwargs):
            for sub in ("changes", "specs"):
                (root / "openspec" / sub).mkdir(parents=True)
            return subprocess.CompletedProcess([], 1)
        with patch.dict(globals(), _opsx_tools=lambda _: "none"), patch.object(shutil, "which", return_value="openspec"), patch.object(subprocess, "run", failed_init):
            assert maybe_init_opsx(root, True) is False
        with patch.dict(globals(), ensure_project_root=lambda **kw: root, phase=lambda msg: messages.append(msg)):
            messages = []
            assert main(["--no-input", "--with-opsx", "--skip-gitignore"]) == 0
            assert any("[未確認]" in msg for msg in messages) and not any("下一步：" in msg for msg in messages)

    # 1) 新專案 init 部署三檔結構
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / ".git").mkdir()
        create_structure(root, "selfcheck", "0.0.0-test", skip_gitignore=True)

        must = [".rsx/knowledge/REF-001-why-sle.md",
                ".rsx/notes/status.md", ".rsx/notes/log.md",
                ".rsx/notes/BACKLOG.md", ".rsx/sle.lock", "AGENTS.md", "CLAUDE.md",
                ".rsx/user-decisions/.gitkeep",
                ".rsx/notes/INDEX.md", ".rsx/notes/ASSETS.md", ".rsx/notes/DECISIONS.md"]
        for rel in must:
            assert (root / rel).exists(), f"契約檔缺失: {rel}"
        import kb_index
        for rel in (".rsx/notes/INDEX.md", ".rsx/notes/ASSETS.md", ".rsx/notes/DECISIONS.md"):
            assert (root / rel).read_text(encoding="utf-8").splitlines()[0] == kb_index.MARK, f"{rel} 缺 SLE 所有權標記"
        assert kb_index.ensure(root) == "fresh", "init 後第二次 ensure 應為 fresh"
        assert kb_index.KB_ENTRY in (root / "AGENTS.md").read_text(encoding="utf-8"), "新建 AGENTS.md 缺知識入口句"
        # 既有 AGENTS.md：一般升級不變，明確補入時只加一句、原文逐位元組保留、CRLF 沿用、兩次升級只出現一次
        _orig = (root / "AGENTS.md").read_bytes()
        _old = b"# legacy\r\n\r\nrule one\r\n"
        (root / "AGENTS.md").write_bytes(_old)
        ensure_upgrade_structure(root)
        assert (root / "AGENTS.md").read_bytes() == _old
        _append_kb_entry(root / "AGENTS.md")
        _append_kb_entry(root / "AGENTS.md")
        _new = (root / "AGENTS.md").read_bytes()
        assert _new.startswith(_old), "升級改動了 AGENTS.md 原文"
        assert _new.count(kb_index.KB_ENTRY_MARK.encode("utf-8")) == 1, "兩次明確補入後入口句不是剛好一次"
        assert b"\n" not in _new.replace(b"\r\n", b""), "補句沒有沿用 CRLF"
        assert _new == _old + b"\r\n" + kb_index.KB_ENTRY.encode("utf-8") + b"\r\n", "補句格式：原文＋空行＋入口句"
        _bom = b"\xef\xbb\xbf# x\nno newline at end"  # BOM＋檔尾沒換行
        (root / "AGENTS.md").write_bytes(_bom)
        _append_kb_entry(root / "AGENTS.md")
        assert (root / "AGENTS.md").read_bytes() == _bom + b"\n\n" + kb_index.KB_ENTRY.encode("utf-8") + b"\n", "BOM／檔尾無換行處理錯"
        _bad = b"# \xff\xfe not utf-8\n"
        (root / "AGENTS.md").write_bytes(_bad)
        _append_kb_entry(root / "AGENTS.md")
        assert (root / "AGENTS.md").read_bytes() == _bad, "非 UTF-8 的 AGENTS.md 不該被改"
        (root / "AGENTS.md").write_bytes(_old)
        os.chmod(root / "AGENTS.md", 0o444)  # 唯讀：升級不可崩潰、原檔不變
        try:
            _append_kb_entry(root / "AGENTS.md")
            assert (root / "AGENTS.md").read_bytes() == _old, "唯讀 AGENTS.md 被改了"
            assert not list(root.glob(".AGENTS.*.sle-tmp")), "暫存檔沒清掉"
        finally:
            os.chmod(root / "AGENTS.md", 0o644)
        # 硬連結：替換會切斷，跳過不寫
        (root / "AGENTS.md").unlink()
        (root / "SHARED.md").write_bytes(_old)
        try:
            os.link(root / "SHARED.md", root / "AGENTS.md")
            _append_kb_entry(root / "AGENTS.md")
            assert os.path.samefile(root / "SHARED.md", root / "AGENTS.md") and (root / "AGENTS.md").read_bytes() == _old, "硬連結被切斷或被改"
        except (OSError, NotImplementedError):
            pass  # 檔案系統不支援硬連結
        (root / "AGENTS.md").unlink(missing_ok=True)
        # 符號連結（指向專案內真檔）：補在真檔，連結保留
        try:
            os.symlink(root / "SHARED.md", root / "AGENTS.md")
        except OSError:
            (root / "AGENTS.md").write_bytes(_old)  # Windows 沒有建連結權限：略過這項
        else:
            _append_kb_entry(root / "AGENTS.md")
            assert (root / "AGENTS.md").is_symlink() and kb_index.KB_ENTRY.encode("utf-8") in (root / "SHARED.md").read_bytes(), "符號連結被換成一般檔"
            (root / "AGENTS.md").unlink()
            (root / "AGENTS.md").write_bytes(_old)
        (root / "SHARED.md").unlink(missing_ok=True)
        _held = kb_index._acquire(root / kb_index.RUN / "agents.lock")
        try:
            _append_kb_entry(root / "AGENTS.md")
            assert (root / "AGENTS.md").read_bytes() == _old, "鎖被占用時不該寫"
        finally:
            kb_index._release(_held)
        (root / "AGENTS.md").write_bytes(_orig)
        # latest.md MUST NOT 存在
        assert not (root / ".rsx" / "notes" / "latest.md").exists(), "新 init 不應建 latest.md"
        # add-rsx-record-budget-and-lifecycle 7.2：建明細檔去處，但不預建溢出去處
        assert (root / ".rsx" / "notes" / "backlog").is_dir(), "init 未建 .rsx/notes/backlog/"
        assert (root / ".rsx" / "notes" / "backlog" / ".gitkeep").exists(), "backlog/ 缺 .gitkeep（空目錄進不了 git）"
        assert not (root / ".rsx" / "notes" / "archive").exists(), "init MUST NOT 預建 notes/archive/"
        # 7.1：種子自己要講得出預算與溢出出口，否則下一個 AI 只能自己發明一套
        _bl = (root / ".rsx" / "notes" / "BACKLOG.md").read_text(encoding="utf-8")
        for _k in ("backlog/<來源 ID>.md", "一次只開一個", "≤30 列", "≤200 bytes"):
            assert _k in _bl, f"BACKLOG 種子缺規則句：{_k}"
        assert "下次優先" not in (root / ".rsx" / "notes" / "log.md").read_text(encoding="utf-8"), \
            "log 種子不得寫「下次優先」（待辦一律歸 BACKLOG）"

        # contract v0.1
        lock = (root / ".rsx" / "sle.lock").read_text(encoding="utf-8")
        assert f'contract: "{CONTRACT}"' in lock, f"sle.lock contract 不是 {CONTRACT}"

        # status.md 4-marker 強格式
        assert _status_md_valid(root / ".rsx" / "notes" / "status.md"), "status.md 4-marker 不合規"
        # log.md header
        assert _log_md_valid(root / ".rsx" / "notes" / "log.md"), "log.md header 不合規"

        # awareness directive 指 status.md（非 latest.md）
        claude = (root / "CLAUDE.md").read_text(encoding="utf-8")
        assert "sle:awareness:begin" in claude
        assert ".rsx/notes/status.md" in claude, "awareness directive 沒指 status.md"
        assert ".rsx/notes/latest.md" not in claude, "awareness directive 仍指 latest.md"
        assert "交接內容依性質分流" in claude, "awareness 缺 handoff 內容分流提示"
        assert "handoff 動作本身不動 MISSION" in claude, "awareness 缺 MISSION 不變提示"
        assert "experiments/" in claude and "probe-<slug>/" in claude, "awareness 缺 experiments/ 根目錄白名單提示"
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        assert "唯一研發流程是 SLE" in agents, "AGENTS.md 缺 SLE 唯一流程宣告"
        assert "@AGENTS.md" in claude, "CLAUDE.md 必須匯入共同 AGENTS.md"
        assert not re.search(r"/(?:rsx):|/(?:rsx)-", agents + "\n" + claude), "新專案入口不得輸出 RSX 指令"

        # 提問紀律五項＋適用邊界（add-question-style-discipline）
        # scoped 到 marker 區塊內斷言、非全檔面 substring（防假陽性——review codex M-1）
        _aw_begin = _BEGIN_RE.search(claude)
        _aw_end = _END_RE.search(claude)
        assert _aw_begin and _aw_end, "CLAUDE.md 缺 sle:awareness 起訖 marker、無法 scoped 驗證提問紀律"
        awareness_content = claude[_aw_begin.end():_aw_end.start()]
        assert "AskUserQuestion" in awareness_content and "選項式" in awareness_content, "awareness 缺提問紀律：AskUserQuestion 選項式"
        assert "選了會怎樣" in awareness_content, "awareness 缺提問紀律：選項寫後果"
        assert "（推薦）" in awareness_content, "awareness 缺提問紀律：推薦排第一標記"
        assert "視使用者背景調整" in awareness_content, "awareness 缺提問紀律：比喻視背景"
        assert "不要求先懂內部術語" in awareness_content, "awareness 缺提問紀律：禁術語前提"
        # 7.5：開場必讀的兩份檔不得再寫裸 `log.md`——那會教 AI 去整檔讀一個會分月的檔
        for _tag, _txt in (("awareness", awareness_content), ("AGENTS.md", agents)):
            assert "log.md" not in _txt, f"{_tag} 仍含裸 log.md（該寫 log*.md）"
        assert "常規實作細節" in awareness_content and "預設最大自主權" in awareness_content, "awareness 缺提問紀律：適用邊界"
        assert "交接內容 SHALL 自足" in awareness_content, "awareness Handoff 段缺交接自足句"

        # status.md 模板交接補充段含同一交接自足句（HANDOFF_SELF_SUFFICIENCY 常數）
        status_text_init = (root / ".rsx" / "notes" / "status.md").read_text(encoding="utf-8")
        assert "交接內容 SHALL 自足" in status_text_init, "status.md 模板缺交接自足句"

        for text in (status_text_init, awareness_content, _bl):
            assert "新 Trust" in text and "Guarded" in text
            assert "整段覆寫" not in text and "收尾自動清空" not in text

        # BACKLOG 5 區
        backlog = (root / ".rsx" / "notes" / "BACKLOG.md").read_text(encoding="utf-8")
        for zone in ("## Active", "## 48hr-followup", "## Done", "## Closed-candidate", "## Blocked-on-user"):
            assert zone in backlog, f"BACKLOG 缺區: {zone}"

        # 冪等：再跑一次 status.md 不被覆寫
        (root / ".rsx" / "notes" / "status.md").write_text("USER-EDIT-STATUS", encoding="utf-8")
        create_structure(root, "selfcheck", "0.0.0-test", skip_gitignore=True)
        assert (root / ".rsx" / "notes" / "status.md").read_text(encoding="utf-8") == "USER-EDIT-STATUS", "非冪等：覆寫了既有 status.md"

        # K-8: skip-if-exists log/BACKLOG（補 self-check）
        (root / ".rsx" / "notes" / "log.md").write_text("USER-EDIT-LOG", encoding="utf-8")
        (root / ".rsx" / "notes" / "BACKLOG.md").write_text("USER-EDIT-BACKLOG", encoding="utf-8")
        create_structure(root, "selfcheck", "0.0.0-test", skip_gitignore=True)
        assert (root / ".rsx" / "notes" / "log.md").read_text(encoding="utf-8") == "USER-EDIT-LOG", "非冪等：覆寫了既有 log.md"
        assert (root / ".rsx" / "notes" / "BACKLOG.md").read_text(encoding="utf-8") == "USER-EDIT-BACKLOG", "非冪等：覆寫了既有 BACKLOG.md"

    # 1b) K-4 fenced code 內 marker 不算數
    import tempfile as _tf
    with _tf.TemporaryDirectory() as td:
        bad_status = Path(td) / "status_in_fence.md"
        bad_status.write_text("""# bad
```markdown
<!-- MISSION_START -->
<!-- MISSION_END -->
<!-- TACTICAL_START -->
<!-- TACTICAL_END -->
```
""", encoding="utf-8")
        assert not _status_md_valid(bad_status), "K-4: marker 在 fenced code 內應視為不合規"

    # 2) ensure_upgrade：既有專案（無 notes 單檔）→ 補種子 + lock 升級 + awareness 同步
    #    （原為「有 latest.md → 自動拆 + bak」測資；0.8.85 拔除自動遷移後改為種子路徑，
    #     拔遷移的代價守門在下方 2b，兩者都留、不整段刪。）
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / ".git").mkdir()
        rsx = root / ".rsx"
        for sub in ("knowledge", "decisions", "findings", "notes"):
            (rsx / sub).mkdir(parents=True, exist_ok=True)
        # 既有 v0 專案：notes 空（v0 init 後被刪）、無 notes 單檔
        (rsx / "sle.lock").write_text('contract: "sle-rsx-exchange-v0"\ngenerator: "sle@0.0.0-test"\n', encoding="utf-8")
        # 寫含 v0 awareness 的 CLAUDE.md（state B）
        (root / "CLAUDE.md").write_text(
            "# test project\n<!-- sle:awareness:begin v=0.0.0 -->\n指向 .rsx/notes/latest.md\n<!-- sle:awareness:end -->\n",
            encoding="utf-8"
        )

        before_upgrade = (root / "CLAUDE.md").read_bytes()
        ensure_upgrade_structure(root)

        # 補種子、升 lock、保留現有規則
        assert _status_md_valid(rsx / "notes" / "status.md"), "種子 status.md 4-marker 不合規"
        assert _log_md_valid(rsx / "notes" / "log.md"), "種子 log.md header 不合規"
        seed_status = (rsx / "notes" / "status.md").read_text(encoding="utf-8")
        assert "交接內容 SHALL 自足" in seed_status, "種子 status.md 模板缺交接自足句（HANDOFF_SELF_SUFFICIENCY）"
        lock_text = (rsx / "sle.lock").read_text(encoding="utf-8")
        assert CONTRACT in lock_text, f"sle.lock 沒升至 {CONTRACT}"
        claude_text = (root / "CLAUDE.md").read_text(encoding="utf-8")
        assert (root / "CLAUDE.md").read_bytes() == before_upgrade
        # 遷移工已拔：不該再生出任何 timestamped bak
        assert not list((rsx / "notes").glob("latest.md.bak-*")), "自動遷移已拔除、仍生出 latest.md.bak-*"

        # 3) idempotent：再跑一次不覆寫既有 status.md、也不生 bak
        (rsx / "notes" / "status.md").write_text("USER-EDIT-STATUS", encoding="utf-8")
        ensure_upgrade_structure(root)
        assert (rsx / "notes" / "status.md").read_text(encoding="utf-8") == "USER-EDIT-STATUS", "冪等失敗：覆寫既有 status.md"
        assert not list((rsx / "notes").glob("latest.md.bak-*")), "冪等路徑生出 latest.md.bak-*"

    # 2b) R-1 代價守門：有 notes 單檔的舊專案，升級與首次 init 都不得種模板、不得自動拆
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / ".git").mkdir()
        rsx = root / ".rsx"
        for sub in ("knowledge", "decisions", "findings", "notes"):
            (rsx / sub).mkdir(parents=True, exist_ok=True)
        single = """# 最近進度

<!-- ZONE_A_START -->
## 現在在做什麼
測試舊專案手動搬遷
<!-- ZONE_A_END -->

## Zone B

### 2026-06-28 test-change-1
- 已完成：something
"""
        (rsx / "notes" / "latest.md").write_text(single, encoding="utf-8")
        (rsx / "sle.lock").write_text('contract: "sle-rsx-exchange-v0"\ngenerator: "sle@0.0.0-test"\n', encoding="utf-8")
        (root / "CLAUDE.md").write_text(
            "# test project\n<!-- sle:awareness:begin v=0.0.0 -->\n指向 .rsx/notes/latest.md\n<!-- sle:awareness:end -->\n",
            encoding="utf-8"
        )

        import contextlib
        import io
        _buf = io.StringIO()
        with contextlib.redirect_stdout(_buf):
            ensure_upgrade_structure(root)
        assert (rsx / "notes" / "latest.md").read_text(encoding="utf-8") == single, "升級動到既有 notes 單檔內容"
        assert not (rsx / "notes" / "status.md").exists(), "舊專案被種入 status.md 模板（與 R-1「手動建檔」宣稱打臉）"
        assert not (rsx / "notes" / "log.md").exists(), "舊專案被種入 log.md 模板（與 R-1「手動建檔」宣稱打臉）"
        assert not list((rsx / "notes").glob("latest.md.bak-*")), "自動拆檔殘留：生出 latest.md.bak-*"
        assert CONTRACT in (rsx / "sle.lock").read_text(encoding="utf-8"), "該補的 lock 升級沒做"
        # 提示斷言排在最後：突變測試要每個突變各打中一條不同斷言，提示放前面會讓「偷偷種檔」
        # 那個突變先死在提示上、種子防呆等於沒被驗過（mutate_61_guards.py M1／M2 實測順序敏感）。
        assert _LEGACY_LATEST_HINT.strip() in _buf.getvalue(), "升級路徑沒告知舊專案要手動建 status.md／log.md"

        # 同一防呆的第二條路徑：首次 init（create_structure）也不準繞過去種
        _buf2 = io.StringIO()
        with contextlib.redirect_stdout(_buf2):
            create_structure(root, "selfcheck", "0.0.0-test", skip_gitignore=True)
        assert not (rsx / "notes" / "status.md").exists(), "create_structure 繞過種子防呆種入 status.md"
        assert not (rsx / "notes" / "log.md").exists(), "create_structure 繞過種子防呆種入 log.md"
        assert (rsx / "notes" / "BACKLOG.md").exists(), "防呆做過頭：BACKLOG.md 不該被一起擋掉"
        # 6.5 實測補的守門：無 sle.lock 的舊專案走的是這條路，原本一句提示都不印
        assert _LEGACY_LATEST_HINT.strip() in _buf2.getvalue(), "首次 init 路徑沒告知舊專案要手動建 status.md／log.md"

    # 5) K-2: ensure_upgrade 對 state=A CLAUDE.md fail-loud（不 silent return）
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / ".git").mkdir()
        rsx = root / ".rsx"
        for sub in ("knowledge", "decisions", "findings", "notes"):
            (rsx / sub).mkdir(parents=True, exist_ok=True)
        (rsx / "notes" / "latest.md").write_text(
            "<!-- ZONE_A_START -->\nx\n<!-- ZONE_A_END -->\n",
            encoding="utf-8"
        )
        (rsx / "sle.lock").write_text('contract: "sle-rsx-exchange-v0"\n', encoding="utf-8")
        # state A：CLAUDE.md 存在但無 sle:awareness block
        (root / "CLAUDE.md").write_text("# proj\n沒有 awareness block\n", encoding="utf-8")
        # 跑 ensure_upgrade、應印 WARN（不 fail 整個 migration、不靜默）
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            ensure_upgrade_structure(root)
        output = buf.getvalue()
        assert "WARN: CLAUDE.md 無 sle:awareness block" in output, "K-2: state A 應 WARN"
        assert "<!-- sle:awareness:begin" in output, "K-2: 應印範例引導手動加入"

    # 6) relocate-experiments-into-rsx D7：未設定 experiments_dir 時行為與改版前完全相同
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / ".git").mkdir()
        create_structure(root, "selfcheck", "0.0.0-test", skip_gitignore=False)
        assert _experiments_dir(root) == "experiments", "未設定 experiments_dir 時應回退 'experiments'"
        gi_text = (root / ".gitignore").read_text(encoding="utf-8")
        assert "experiments/*/results/" in gi_text, ".gitignore 應含改版前的 experiments/*/results/ 條目"
        assert ".rsx/experiments" not in gi_text, ".gitignore 不該冒出未設定過的 .rsx/experiments 路徑"
        claude_text = (root / "CLAUDE.md").read_text(encoding="utf-8")
        assert "`experiments/` 根目錄只允許" in claude_text, "awareness 應維持改版前的 experiments/ 措辭"
        assert ".rsx/experiments" not in claude_text, "awareness 不該冒出未設定過的 .rsx/experiments 路徑"

    # 7) relocate-experiments-into-rsx D7：設定 experiments_dir 後讀到該值並反映到 .gitignore / CLAUDE.md
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / ".git").mkdir()
        create_structure(root, "selfcheck", "0.0.0-test", skip_gitignore=True)
        lock = root / ".rsx" / "sle.lock"
        lock_text = lock.read_text(encoding="utf-8") + 'experiments_dir: ".rsx/experiments"\n'
        lock.write_text(lock_text, encoding="utf-8")
        assert _experiments_dir(root) == ".rsx/experiments", "設定後應讀到 .rsx/experiments"
        update_gitignore(root, skip=False)
        gi_text = (root / ".gitignore").read_text(encoding="utf-8")
        assert ".rsx/experiments/*/results/" in gi_text, ".gitignore 應依 experiments_dir 換成 .rsx/experiments/*/results/"
        assert "\nexperiments/*/results/" not in gi_text, ".gitignore 不該再補舊路徑 experiments/*/results/"
        write_claude_md(root, "selfcheck", "0.0.0-test")
        claude_text = (root / "CLAUDE.md").read_text(encoding="utf-8")
        assert "`.rsx/experiments/` 根目錄只允許" in claude_text, "awareness 應反映設定後的 .rsx/experiments/"

    # notes 預算驗證器的自我測試掛在本檔入口（契約 D-10：不為測試另開第二個入口，
    # AGENTS.md 的可跑清單就是這一條）。它驗的是寫入端預算，跟種子模板同命——
    # 種子改了卻讓驗證器判紅，會當場在這裡紅掉，不會等到某個專案 init 才炸。
    from sle_upgrade import self_check as _notes_self_check
    _notes_self_check()

    print("sle_init.py self-check OK（含 notes 預算驗證器）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
