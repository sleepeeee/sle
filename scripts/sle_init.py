#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sle_init.py — 自帶 `.rsx/` 初始化（共享契約 + srsx 認養；純 stdlib、零 srsx import）。

對標 srsx rsx_init.py，但只產出「sle↔srsx 交換契約 v0.1」的最小骨架：
砍掉 _STANDARDS / config.yaml / standards_hash / magnet / AGENTS.md 等 srsx 內部機械——
那些由 srsx 認養路徑（companion change）首次接觸時補。模板全內聯、無 init-assets 目錄。

v0.1（cap-latest-md-zone-b）：notes/ 從單檔 latest.md 拆成 status.md + log.md 三檔結構。
既有 latest.md 由 ensure_upgrade_structure() 自動 atomic migration（status + log + timestamped bak）。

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
from datetime import datetime, timezone
from pathlib import Path

CONTRACT = "sle-rsx-exchange-v0.1"  # cap-latest-md-zone-b：notes 拆檔（status+log+BACKLOG）


def _sle_version() -> str:
    """從 plugin.json 讀真實版本，避免 generator 版本與 plugin 漂移。"""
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

def detect_project_root(start: Path | None = None, bootstrap: bool = True) -> Path:
    """往上找 .git / package.json / pyproject.toml；找不到且 cwd 空 → git init bootstrap。"""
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


def make_asker(no_input: bool):
    machine = no_input or not sys.stdin.isatty()

    def ask(question: str, default: bool) -> bool:
        if machine:
            return default
        suffix = "(Y/n)" if default else "(y/N)"
        try:
            reply = input(f"[sle-init] {question} {suffix} ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return default
        return default if reply == "" else reply in ("y", "yes")

    return ask


# ───── 內聯模板（契約 v0.1：notes 三檔拆檔）─────────────────────────

LOG_HEADER = "# sle 工作日誌（最新在最上、按需 grep、不主動載入）\n"


def _status_md(date: str) -> str:
    """status.md：MISSION 段（milestone-scope、ship 不洗）+ TACTICAL 段（ship 整段覆寫）。"""
    return f"""# sle 狀態（status.md）

> 新視窗讀完此檔即懂當前現況。MISSION 段 ship 不洗、TACTICAL 段 ship 整段覆寫。
> 歷史問 `log.md`、待辦問 `BACKLOG.md`、其他不來此攬。

<!-- MISSION_START -->
## 大方向（milestone-scope、ship 不洗、由 explore 階段 offer 寫入）

- **目標**：未設定 milestone；長期方向可用 `/sle:explore` 浮出後決定、或暫看 BACKLOG / log.md 推測
- **為什麼**：—
- **完成判準**：—
- **開始於**：—
<!-- MISSION_END -->

---

<!-- TACTICAL_START -->
## 當前狀態（ship 整段覆寫；可獨立理解、新視窗讀完就懂）

> 最後更新：{date}

### 現在在做什麼

剛 init、尚無內容。下一步：`/sle:explore <主題>` 開始第一個 change。

### 進行中的 Changes（未 ship）

（無）

### 交接補充（user 喊「換視窗 / 寫交接到 status」時主代理塞當下 session 精華；ship 收尾自動清空）

（空）
<!-- TACTICAL_END -->
"""


def _log_md(date: str) -> str:
    """log.md：工作日誌、最新在最上、prepend、不主動載入。"""
    return f"""{LOG_HEADER}
## {date} project initialized

- 已完成：`/sle:init` 建立 `.rsx/` 骨架（契約 sle-rsx-exchange-v0.1、notes 拆檔結構）
- 卡關：無
- 下次優先：`/sle:explore <主題>` 開始第一個 change
"""


def _backlog_md(date: str) -> str:
    # 5 區、pipe table、精確區名（srsx render_advice_ledger.py 相容）
    return f"""# BACKLOG — sle 待辦 SSOT

> 建議 / follow-up 追蹤 SSOT。`/sle:ship` 收尾把衍生 follow-up parking 進 `48hr-followup`。
> 格式鐵則（srsx render_advice_ledger.py 相容）：四/五區 head 用精確名
> `Active` / `48hr-followup` / `Done` / `Closed-candidate` / `Blocked-on-user`；各區為 pipe table。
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
OpenSpec 為底、砍掉 schema/gate/checkbox 儀式，只靠雙臂對抗審查 + 漂移獵人守門，
explore → plan → ship 三階段、80% 想清楚 20% 做。

## 內容

- 知識資產（`.rsx/`）相容 rsx：REF/ADR/Finding 接該專案流水、能被 rsx RAG 掃到。
- notes 拆檔（契約 v0.1）：`status.md` 當前狀態 + `log.md` 歷史日誌 + `BACKLOG.md` 待辦；歷史問 log、待辦問 BACKLOG、其他不來 status 攬。
- 過程精簡：無機械 gate、無雙向 crossref 回填；靠 LLM 判斷 + 雙臂審。

## 來源

sle plugin（`/sle:init`）。本 REF 為初始化歷史錨點，後續 ADR/Finding/REF 的 referenced_by 鏈始於此。
"""


def _gitignore() -> str:
    return """# sle baseline gitignore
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

# 歷史 bak（v0.6.0 `.sle/` 純工作 + v0.7.0 retire bak、手動清理）
.sle/
.sle.bak-*/
"""


# ───── CLAUDE.md awareness（sle:awareness marker + 4-case FSM）──────

_BEGIN_RE = re.compile(r"<!--\s*sle:awareness:begin(?:\s+v=[^\s>]+)?\s*-->")
_END_RE = re.compile(r"<!--\s*sle:awareness:end\s*-->")


def _awareness_block(ver: str) -> str:
    begin = f"<!-- sle:awareness:begin v={ver} -->"
    inner = """
## sle 工作流程

> 本專案用 sle（極簡研發流）。新對話載入順序：本檔 → `.rsx/notes/status.md` → `.rsx/notes/BACKLOG.md`。
> （`.rsx/notes/log.md` 為歷史日誌、不主動載入、按需 grep。）
> sle 設計/守門哲學/交換契約/產出時機 → `/sle:about`（跨切設計參考）。

| 階段 | 指令（需 sle plugin）| 等價（裝 srsx 後可用）|
|---|---|---|
| 初始化 | `/sle:init`（已完成）| `/rsx:init` |
| explore | `/sle:explore` | `/rsx:explore` |
| plan | `/sle:plan` | `/rsx:propose` |
| ship | `/sle:ship` | `/rsx:apply` + `/rsx:archive` |

> 只裝 sle → 用左欄。裝了 srsx（且已 `rsx init` 認養本專案）→ 右欄亦可。兩套指令對應同一套 `.rsx/` 資產。

## 知識資產（`.rsx/`，相容 rsx）

- REF 知識點 → `.rsx/knowledge/`；ADR → `.rsx/decisions/`；Finding → `.rsx/findings/`
- 當前狀態 → `.rsx/notes/status.md`；工作日誌 → `.rsx/notes/log.md`（不主動載、grep）
- 待辦追蹤 → `.rsx/notes/BACKLOG.md`（5 區）；`/sle:ship` 收尾把 follow-up 記入 `48hr-followup`，
  `/sle:plan` 開場掃該區、提醒逾期項（無排程，靠進工作流時 review）

## Handoff（換視窗交接）

User 喊「換視窗 / 寫交接 / 存狀態」或 explicit phrase「**寫交接到 status**」→ 主代理塞當下 session 精華到
`.rsx/notes/status.md` 的「交接補充」段 + 更新 TACTICAL「現在在做什麼 / 進行中 Changes」；MUST NOT 動
MISSION 段。新視窗讀 `.rsx/notes/status.md` 即接續。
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


def _write_awareness(claude: Path, block: str, project_name: str | None) -> None:
    """寫 CLAUDE.md awareness block（共用：init 新檔 / ensure_upgrade 更新既有）。"""
    if not claude.exists():
        header = f"# {project_name or 'project'} — Claude 專案指令\n\n> sle 已初始化於 `.rsx/`；本檔為工作流程入口。\n"
        claude.write_text(header + block, encoding="utf-8")
        phase("  + CLAUDE.md")
        return
    existing = claude.read_text(encoding="utf-8")
    state = _classify(existing)
    if state in ("C", "D"):
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
        backup = claude.with_name(f"CLAUDE.md.sle-bak-{ts}")
        shutil.copy2(claude, backup)
        fail(f"CLAUDE.md sle:awareness marker 殘缺（Case {state}）；已備份 {backup.name}，原檔未改。手動修復後重跑。")
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
    backup = claude.with_name(f"CLAUDE.md.sle-bak-{ts}")
    shutil.copy2(claude, backup)
    if state == "B":
        pattern = re.compile(r"\n?" + _BEGIN_RE.pattern + r".*?" + _END_RE.pattern + r"\n?", re.DOTALL)
        updated = pattern.sub("\n" + block.strip("\n") + "\n", existing, count=1)
        claude.write_text(updated, encoding="utf-8")
        phase(f"  ~ CLAUDE.md（awareness 替換；backup {backup.name}）")
    else:  # A
        claude.write_text(existing.rstrip() + block, encoding="utf-8")
        phase(f"  ~ CLAUDE.md（追加 awareness；backup {backup.name}）")


def write_claude_md(root: Path, project_name: str, ver: str) -> None:
    _write_awareness(root / "CLAUDE.md", _awareness_block(ver), project_name)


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
    needs = [
        (".rsx/notes/latest.md.bak-*", "# sle notes migration bak（手動清理）"),
        (".rsx/run/", "# sle v0.7.0 functional state（全 ignored；ADR-08 supersede ADR-07）"),
        (".sle/", "# 歷史：v0.6.0 純工作目錄（v0.7.0 已 retire；bak 仍 ignore）"),
        (".sle.bak-*/", "# sle retire bak（v0.6.0 + v0.7.0 migration；手動清理）"),
    ]
    if not gi.exists():
        gi.write_text(_gitignore(), encoding="utf-8")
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

def maybe_init_opsx(root: Path, with_opsx: bool) -> None:
    if (root / "openspec").exists():
        phase("偵測到 openspec/，與既有 opsx 整合（不重複 init）")
        return
    if not with_opsx:
        phase("  [提示] 後續 /sle:plan / /sle:ship 內部用 opsx；補裝：`openspec init` 或重跑 --with-opsx")
        return
    exe = shutil.which("openspec")
    if exe is None:
        phase("  WARN: openspec CLI 不在 PATH；跳過自動 init（手動 `openspec init`）")
        return
    phase("Running: openspec init --tools claude ...")
    try:
        r = subprocess.run([exe, "init", "--tools", "claude"], cwd=str(root),
                           capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        phase(f"  WARN: openspec init 失敗（{exc}）；手動 `openspec init`")
        return
    phase("openspec init 完成" if r.returncode == 0 else f"  WARN: openspec init exit {r.returncode}")


# ───── 主流程 ─────────────────────────────────────────────────────

def _write_if_absent(path: Path, content: str, label: str) -> None:
    """冪等：既有檔不覆寫（保護 user 內容），缺則建。"""
    if path.exists():
        phase(f"  ~ {label}（existing, skipped）")
        return
    path.write_text(content, encoding="utf-8")
    phase(f"  + {label}")


# ───── ensure_upgrade：補建缺失目錄 + latest.md → status/log atomic migration ─────

_STATUS_MARKERS = (
    re.compile(r"<!--\s*MISSION_START\s*-->"),
    re.compile(r"<!--\s*MISSION_END\s*-->"),
    re.compile(r"<!--\s*TACTICAL_START\s*-->"),
    re.compile(r"<!--\s*TACTICAL_END\s*-->"),
)
# Zone B 段界（容忍 ### 或 ## 兩格式）
_ZONE_B_HEAD = re.compile(r"^(#{2,3})\s+(\d{4}-\d{2}-\d{2}.*)$", re.MULTILINE)


_FENCE_RE = re.compile(r"^```", re.MULTILINE)


def _fenced_ranges(text: str) -> list[tuple[int, int]]:
    """回 fenced code block 的 (start, end) 範圍清單。

    K-4 修法（ship review 雙臂 M-1 共識）：marker 在 fenced code 內不算數。
    用 ^``` 配對切 ranges；奇數個 fence → 最後一個視為到 EOF。
    """
    fences = [m.start() for m in _FENCE_RE.finditer(text)]
    ranges = []
    for i in range(0, len(fences), 2):
        start = fences[i]
        end = fences[i + 1] if i + 1 < len(fences) else len(text)
        ranges.append((start, end))
    return ranges


def _in_fence(pos: int, ranges: list[tuple[int, int]]) -> bool:
    return any(s <= pos <= e for s, e in ranges)


def _status_md_valid(path: Path) -> bool:
    """檢查 status.md 是否含 4 marker（exactly-once、順序正確、非 fenced code 內）。

    K-4 修法：過濾 fenced code block 內的 marker matches。
    """
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    fences = _fenced_ranges(text)
    positions = []
    for rx in _STATUS_MARKERS:
        # 只計非 fence 內的 matches
        matches = [m for m in rx.finditer(text) if not _in_fence(m.start(), fences)]
        if len(matches) != 1:
            return False
        positions.append(matches[0].start())
    return positions == sorted(positions)


def _log_md_valid(path: Path) -> bool:
    """檢查 log.md 是否含 header 行。"""
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    return text.startswith("# sle 工作日誌")


def _split_latest_md(text: str, date: str) -> tuple[str, str]:
    """把 latest.md 拆成 (status_md_content, log_md_content)。

    Zone A → status.md TACTICAL「現在在做什麼」段；MISSION 空 placeholder。
    Zone B 所有段（容忍 ## / ###）→ log.md，統一轉 ## 段格式、最新在最上。
    """
    # 抽 Zone A 內容（<!-- ZONE_A_START --> 至 <!-- ZONE_A_END --> 之間）
    zone_a_match = re.search(
        r"<!--\s*ZONE_A_START\s*-->(.*?)<!--\s*ZONE_A_END\s*-->",
        text, re.DOTALL
    )
    zone_a_raw = zone_a_match.group(1).strip() if zone_a_match else "（未找到 Zone A 內容）"
    # K-5 修法（ship review gemini M-2）：剝掉 Zone A 內 `## 現在在做什麼` / `## 進行中的 Changes` 等子標題
    # 避免跟新模板 TACTICAL 子段標題重疊；只保留實質條目內容。
    zone_a_content = re.sub(
        r"^#{1,3}\s+(現在在做什麼|進行中的\s*Changes[^\n]*|Zone A[^\n]*)\s*\n",
        "",
        zone_a_raw,
        flags=re.MULTILINE,
    ).strip()

    # 抽所有 Zone B 段（## 或 ### 開頭 + YYYY-MM-DD）
    segments = []
    for m in _ZONE_B_HEAD.finditer(text):
        start = m.start()
        # 找下一段的開始
        next_m = _ZONE_B_HEAD.search(text, m.end())
        end = next_m.start() if next_m else len(text)
        # 統一轉 ## 格式
        seg = "## " + m.group(2) + text[m.end():end]
        segments.append(seg.rstrip())

    # 過濾掉 Zone B 段中誤抽到的 Zone A 段（Zone A 內可能有日期 ## 但在 marker 之間）
    if zone_a_match:
        za_start, za_end = zone_a_match.start(), zone_a_match.end()
        segments = [
            seg for seg, m in zip(segments, _ZONE_B_HEAD.finditer(text))
            if not (za_start <= m.start() <= za_end)
        ]

    status_content = f"""# sle 狀態（status.md）

> 新視窗讀完此檔即懂當前現況。MISSION 段 ship 不洗、TACTICAL 段 ship 整段覆寫。
> 歷史問 `log.md`、待辦問 `BACKLOG.md`、其他不來此攬。

<!-- MISSION_START -->
## 大方向（milestone-scope、ship 不洗、由 explore 階段 offer 寫入）

- **目標**：未設定 milestone；長期方向可用 `/sle:explore` 浮出後決定、或暫看 BACKLOG / log.md 推測
- **為什麼**：—
- **完成判準**：—
- **開始於**：—
<!-- MISSION_END -->

---

<!-- TACTICAL_START -->
## 當前狀態（ship 整段覆寫；可獨立理解、新視窗讀完就懂）

> 最後更新：{date}（migration from latest.md）

### 現在在做什麼

（從 latest.md Zone A 承接）

{zone_a_content}

### 進行中的 Changes（未 ship）

（從 latest.md Zone A 已含、見上）

### 交接補充（user 喊「換視窗 / 寫交接到 status」時主代理塞當下 session 精華；ship 收尾自動清空）

（空）
<!-- TACTICAL_END -->
"""

    if segments:
        log_content = LOG_HEADER + "\n" + "\n\n".join(segments) + "\n"
    else:
        log_content = LOG_HEADER + f"\n## {date} migration\n\n- 從 latest.md 拆出、原 Zone B 無段或無法解析\n"

    return status_content, log_content


def _migrate_latest_to_status_log(rsx: Path, date: str) -> None:
    """atomic transaction：拆 latest.md → status.md + log.md + timestamped bak。

    流程：
      1. 寫 status.md.tmp + log.md.tmp
      2. 備份 latest.md → latest.md.bak-YYYYMMDD-HHMMSS（timestamped、永不覆寫）
      3. os.replace（cross-platform atomic）：tmp → 正式
      4. os.unlink 刪原 latest.md（bak 已備份）
    任何 step 失敗 → 清 .tmp、印手動指令、exit non-zero。
    """
    notes = rsx / "notes"
    latest = notes / "latest.md"
    status = notes / "status.md"
    log = notes / "log.md"
    status_tmp = notes / "status.md.tmp"
    log_tmp = notes / "log.md.tmp"

    if not latest.exists():
        return

    # K-3 修法（ship review 雙臂共識）：rollback support。
    # 既有 status/log 若已存在、先搬 .pre 暫存；後續任一步驟失敗時 rollback。
    status_pre = notes / "status.md.pre-migration"
    log_pre = notes / "log.md.pre-migration"
    bak_created: Path | None = None
    status_replaced = False
    log_replaced = False

    try:
        text = latest.read_text(encoding="utf-8")
        status_content, log_content = _split_latest_md(text, date)

        # Step 0: 既有 status/log 先搬 .pre 暫存（防覆寫無 rollback）
        if status.exists():
            os.replace(str(status), str(status_pre))
        if log.exists():
            os.replace(str(log), str(log_pre))

        # Step 1: 寫 tmp
        status_tmp.write_text(status_content, encoding="utf-8")
        log_tmp.write_text(log_content, encoding="utf-8")

        # Step 2: timestamped bak（K-7 修法：collision-loop 處理同秒重跑/既有同名）
        ts_base = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        bak = notes / f"latest.md.bak-{ts_base}"
        suffix = 0
        while bak.exists():
            suffix += 1
            bak = notes / f"latest.md.bak-{ts_base}-{suffix}"
        shutil.copy2(latest, bak)
        bak_created = bak
        phase(f"  + {bak.name}（backup）")

        # Step 3: atomic rename（K-3：失敗時 rollback 已 replace 的）
        os.replace(str(status_tmp), str(status))
        status_replaced = True
        os.replace(str(log_tmp), str(log))
        log_replaced = True
        phase("  + .rsx/notes/status.md（從 latest.md 拆出）")
        phase("  + .rsx/notes/log.md（從 latest.md 拆出）")

        # Step 4: 刪原 latest.md（bak 已備份）
        os.unlink(str(latest))
        phase("  - .rsx/notes/latest.md（已刪、bak 保留）")

        # 成功：清 .pre 暫存
        for pre in (status_pre, log_pre):
            if pre.exists():
                try:
                    pre.unlink()
                except OSError:
                    pass
    except Exception as exc:
        # K-3 修法：rollback 順序 = 還原 status/log → 清 tmp → 刪剛建的 bak（不留半成品）
        # 先還原 status/log（若已 replace）
        if status_replaced and status_pre.exists():
            try:
                os.replace(str(status_pre), str(status))
            except OSError:
                pass
        if log_replaced and log_pre.exists():
            try:
                os.replace(str(log_pre), str(log))
            except OSError:
                pass
        # 若 status/log 沒 replace 但 .pre 已建（step 0 完成）→ 還原
        if status_pre.exists():
            try:
                os.replace(str(status_pre), str(status))
            except OSError:
                pass
        if log_pre.exists():
            try:
                os.replace(str(log_pre), str(log))
            except OSError:
                pass
        # 清 tmp
        for tmp in (status_tmp, log_tmp):
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        # 清剛建的 bak（若 step 0/1 後失敗、bak 已建但 migration 沒完成、bak 屬於半成品）
        if bak_created and bak_created.exists():
            try:
                bak_created.unlink()
            except OSError:
                pass
        fail(
            f"latest.md migration 失敗：{exc}\n"
            f"  已 rollback 既有 status/log（如有）、清 tmp/bak。\n"
            f"  手動 migration：(a) 備份 {latest.as_posix()} → latest.md.bak-MANUAL\n"
            f"                  (b) 把 Zone A 內容剪到新檔 status.md（套 sle:init 模板）\n"
            f"                  (c) 把 Zone B 段（## YYYY-MM-DD ...）prepend 到新檔 log.md\n"
            f"                  (d) 刪原 latest.md"
        )


def _update_existing_claude_awareness(root: Path, ver: str) -> None:
    """更新既有 CLAUDE.md awareness block 指向 status.md（migration scenario）。

    重用既有 _BEGIN_RE / _END_RE / _classify FSM。
    """
    claude = root / "CLAUDE.md"
    if not claude.exists():
        return
    text = claude.read_text(encoding="utf-8")
    state = _classify(text)
    if state == "A":
        # K-2 修法（ship review gemini C-2）：state A 不可靜默 return、SHALL fail-loud
        # 警告 user CLAUDE.md 無 sle:awareness block、awareness directive 沒進來 → handoff 入口失效。
        # 仍 print 範例引導手動加入；不擋 migration 完成（status/log 已寫好）。
        phase("  WARN: CLAUDE.md 無 sle:awareness block（state A）；directive 未自動加入")
        phase("  範例：手動把以下加到 CLAUDE.md 末尾：")
        phase("    <!-- sle:awareness:begin v=" + ver + " -->")
        phase("    > 本專案用 sle。新對話載入：本檔 → .rsx/notes/status.md → .rsx/notes/BACKLOG.md")
        phase("    <!-- sle:awareness:end -->")
        return
    if state in ("C", "D"):
        # marker 殘缺、fail-loud 提示但不擋整個 migration（status/log 已寫成功）
        phase(f"  WARN: CLAUDE.md sle:awareness marker 殘缺（Case {state}）；directive 未更新、請手動修")
        return
    # state == "B"：合法 awareness block，替換成新版指 status.md
    block = _awareness_block(ver)
    pattern = re.compile(r"\n?" + _BEGIN_RE.pattern + r".*?" + _END_RE.pattern + r"\n?", re.DOTALL)
    updated = pattern.sub("\n" + block.strip("\n") + "\n", text, count=1)
    if updated != text:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
        backup = claude.with_name(f"CLAUDE.md.sle-bak-{ts}")
        shutil.copy2(claude, backup)
        claude.write_text(updated, encoding="utf-8")
        phase(f"  ~ CLAUDE.md（awareness directive 更新 latest→status；backup {backup.name}）")


def _next_bak_name(parent: Path, base: str) -> Path:
    """產生 `<parent>/<base>-N`、N 從 1 起、找第一個不存在的；防同秒重跑同名衝突
    （plan review Gemini C1 採納、functional-state-no-git v0.7.0）。"""
    n = 1
    while True:
        candidate = parent / f"{base}-{n}"
        if not candidate.exists():
            return candidate
        n += 1
        if n > 9999:  # 極端保險
            raise SystemExit(f"_next_bak_name: 找不到可用 bak 後綴（{parent}/{base}-1..9999 全占）")


def _migrate_to_run(root: Path) -> bool:
    """functional-state-no-git v0.7.0（ADR-08 supersede ADR-07）：

    把 v0.6.0 functional state 搬出 git：
      Step A：`.rsx/guard/` + `.rsx/council/` 下實檔 → `.rsx/run/`（git 自動 mark deleted、
              不需 `git rm --cached` subprocess、plan review 雙臂共識）
      Step B：若 `.sle/` 存在 → live/tmp 搬 `.rsx/run/`、`.sle/` rename `.sle.bak-<ts>-retired-N/`
              （collision loop 後綴防同秒重跑）

    idempotent：`.rsx/run/guard.jsonl` 已存在 + 舊路徑都不存在 → skip。
    失敗 fail-loud + rollback（bak.exists() 條件化 rmtree、防誤刪）。

    回 True 代表執行了遷移、False 代表 skip。
    """
    import shutil

    rsx = root / ".rsx"
    sle = root / ".sle"
    old_guard = rsx / "guard"  # v0.6.0
    old_council = rsx / "council"  # v0.6.0
    run = rsx / "run"
    run_council = run / "council"
    run_tmp = run / "tmp"
    run_guard_jsonl = run / "guard.jsonl"

    # 偵測：是否有東西要搬？
    # 加 .gitkeep 殘留也算（plan review v2 drift verify 共識：v0.6.0 init 過但沒跑過 review 的專案、
    # 只剩 .gitkeep、應該被 retire 清掉、不能 silently skip）
    has_v06_state = (
        (old_guard / "guard.jsonl").exists()
        or (old_guard / ".gitkeep").exists()
        or any(old_council.glob("log*.jsonl") if old_council.is_dir() else [])
        or (old_council / "traces").is_dir()
        or (old_council / ".gitkeep").exists()
    )
    has_sle = sle.is_dir()

    if not has_v06_state and not has_sle:
        if run_guard_jsonl.exists():
            # 已完整遷移、skip
            return False
        return False  # 全新專案、無事可做

    phase("跑 functional-state-no-git migration（搬 functional state 出 git → .rsx/run/）")

    # 確保目標 run 子目錄存在
    run_council.mkdir(parents=True, exist_ok=True)
    run_tmp.mkdir(parents=True, exist_ok=True)

    moved: list[tuple[Path, Path]] = []  # (src, dst) for rollback

    try:
        # === Step A：搬 v0.6.0 路徑（.rsx/guard/ + .rsx/council/）===
        if (old_guard / "guard.jsonl").exists():
            src = old_guard / "guard.jsonl"
            dst = run_guard_jsonl
            if dst.exists():
                # 已遷移過、不覆蓋；保留兩份等 user 自決
                ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
                dst = run / f"guard.jsonl.from-v06-{ts}"
            shutil.move(str(src), str(dst))
            moved.append((src, dst))
            phase(f"  + 搬 .rsx/guard/guard.jsonl → {dst.relative_to(root).as_posix()}")
        if old_council.is_dir():
            # 只搬 log*.jsonl（plan review Codex Major #2 採納：spec/task 明寫 log*.jsonl + traces）
            for f in old_council.glob("log*.jsonl"):
                if not f.is_file():
                    continue
                dst = run_council / f.name
                if dst.exists():
                    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
                    dst = dst.with_name(f"{dst.stem}.from-v06-{ts}{dst.suffix}")
                shutil.move(str(f), str(dst))
                moved.append((f, dst))
            # 搬 traces/（跳過 .gitkeep、ignored dir 不留 .gitkeep）
            old_traces = old_council / "traces"
            new_traces = run_council / "traces"
            if old_traces.is_dir():
                new_traces.mkdir(parents=True, exist_ok=True)
                for f in old_traces.iterdir():
                    if f.is_file() and f.name != ".gitkeep":
                        dst = new_traces / f.name
                        if dst.exists():
                            ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
                            dst = dst.with_name(f"{dst.stem}.from-v06-{ts}{dst.suffix}")
                        shutil.move(str(f), str(dst))
                        moved.append((f, dst))
            phase("  + 搬 .rsx/council/ → .rsx/run/council/")
            # 整個清舊 .rsx/council/（含遺留 .gitkeep / 空 traces；rmtree 不靠 rmdir 對非空 silent fail；
            # plan review Major 共識）
            try: shutil.rmtree(old_council)
            except OSError: pass
        # 整個清舊 .rsx/guard/（含遺留 .gitkeep）
        if old_guard.is_dir():
            try: shutil.rmtree(old_guard)
            except OSError: pass

        # === Step B：.sle/ retire（live/tmp 搬走、整個 rename 為 bak）===
        if has_sle:
            ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            bak = _next_bak_name(root, f".sle.bak-{ts}-retired")
            # 先搬 functional-ish 的 live/tmp 到 run/、保留歷史可查
            for live in sle.glob("live.*"):
                if live.is_file():
                    dst = run_council / live.name
                    if dst.exists():
                        dst = dst.with_name(f"{dst.stem}.from-sle-{ts}{dst.suffix}")
                    shutil.move(str(live), str(dst))
                    moved.append((live, dst))
            tmp_src = sle / "tmp"
            if tmp_src.is_dir():
                for f in tmp_src.iterdir():
                    if f.is_file():
                        dst = run_tmp / f.name
                        if dst.exists():
                            dst = dst.with_name(f"{dst.stem}.from-sle-{ts}{dst.suffix}")
                        shutil.move(str(f), str(dst))
                        moved.append((f, dst))
            # 整個 rename 為 bak（collision loop）
            sle.rename(bak)
            phase(f"  ~ .sle/ retire → {bak.name}（user 自審刪）")
        return True
    except Exception as exc:  # rollback
        phase(f"  ! migration 失敗：{exc!r}、跑 rollback")
        # 把搬走的檔搬回原位
        for src, dst in reversed(moved):
            try:
                if dst.exists() and not src.exists():
                    src.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(dst), str(src))
            except OSError:
                pass
        raise SystemExit(
            f"sle_init _migrate_to_run 失敗：{exc!r}\n"
            f"手動 migration 指令：mv .rsx/guard/guard.jsonl .rsx/run/ && "
            f"mv .rsx/council/* .rsx/run/council/ && mv .sle .sle.bak-manual"
        )


# alias 保留 backward-compat（v0.6.0 名稱）
_migrate_sle_to_rsx = _migrate_to_run


def ensure_upgrade_structure(root: Path) -> None:
    """補建缺失的契約 v0.1 元素：目錄 + latest.md → status/log atomic migration。

    cap-latest-md-zone-b：
    - 既有 sle 專案有 latest.md → atomic migration 拆成 status.md + log.md + timestamped bak
    - 同步更新既有 CLAUDE.md awareness directive（latest → status）
    - 升 sle.lock contract v0 → v0.1
    - idempotent 雙重判定：latest 不存在 AND status 4-marker 合規 AND log header 在 → skip
    """
    rsx = root / ".rsx"
    notes = rsx / "notes"

    # 0) 補建缺失目錄（v0.7.0：移除 guard/council、不建 run/——run 由 writer mkdir-safe 自舉；
    # functional-state-no-git、ADR-08）
    for sub in ("knowledge", "decisions", "findings", "notes", "drift-hunts"):
        d = rsx / sub
        if not d.exists():
            d.mkdir(parents=True, exist_ok=True)
            phase(f"  + .rsx/{sub}/ (升級補建)")
        if sub in ("decisions", "findings", "drift-hunts"):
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
        phase("  - notes 拆檔已完成（latest 不存在 + status 4-marker + log header 合規）、skip migration")
    elif latest.exists():
        # 2) atomic migration
        phase("偵測既有 latest.md，跑 atomic migration 拆成 status.md + log.md...")
        _migrate_latest_to_status_log(rsx, date)
        # 3) 同步更新既有 CLAUDE.md awareness directive
        _update_existing_claude_awareness(root, _sle_version())
    elif not status.exists():
        # 既有專案無 latest 也無 status（罕見：v0 init 後 notes 被刪）→ 補種子
        _write_if_absent(status, _status_md(date), ".rsx/notes/status.md")
        _write_if_absent(log, _log_md(date), ".rsx/notes/log.md")

    # 4) 升 sle.lock contract（v0 → v0.1）
    write_lock(root, _sle_version())


def create_structure(root: Path, project_name: str, ver: str, skip_gitignore: bool) -> None:
    rsx = root / ".rsx"
    phase("建立 .rsx/ 結構...")
    # v0.7.0：只建知識 + 工作流目錄；run/ 由 writer mkdir-safe 自舉（functional-state-no-git）
    for sub in ("knowledge", "decisions", "findings", "notes", "drift-hunts"):
        (rsx / sub).mkdir(parents=True, exist_ok=True)
    for sub in ("decisions", "findings", "drift-hunts"):
        gk = rsx / sub / ".gitkeep"
        if not gk.exists():
            gk.write_text("", encoding="utf-8")
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    _write_if_absent(rsx / "knowledge" / "REF-001-why-sle.md", _ref_001(date, ver), ".rsx/knowledge/REF-001-why-sle.md")
    _write_if_absent(rsx / "notes" / "status.md", _status_md(date), ".rsx/notes/status.md")
    _write_if_absent(rsx / "notes" / "log.md", _log_md(date), ".rsx/notes/log.md")
    _write_if_absent(rsx / "notes" / "BACKLOG.md", _backlog_md(date), ".rsx/notes/BACKLOG.md")
    phase("  + .rsx/decisions/ (空)  + .rsx/findings/ (空)  + .rsx/drift-hunts/ (空)")
    write_lock(root, ver)
    phase("寫 CLAUDE.md...")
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
        return _self_check()

    ver = _sle_version()
    phase(f"sle {ver} — 檢查專案根...")
    root = detect_project_root(bootstrap=not a.no_bootstrap)
    phase(f"專案根：{root.as_posix()}")

    if (root / ".rsx" / "sle.lock").exists() and not a.force:
        # 升級補建：含 latest.md → status/log atomic migration（v0 → v0.1）。
        ensure_upgrade_structure(root)
        # v0.6.0：.sle/ → .rsx/ functional state 搬遷（relocate-sle-state-to-rsx、plan review v1 Gemini M-2）
        _migrate_to_run(root)
        # ship drift verify Drift 1 採納：升級路徑也須觸發 update_gitignore、否則 .sle/ + .sle.bak-*/ 補不到
        update_gitignore(root, a.skip_gitignore)
        phase("已偵測既有 .rsx/ 初始化（sle.lock 存在）。--force 才覆寫；升級補建已執行。")
        return 0

    project_name = detect_project_name(root, a.project_name)
    phase(f"專案名：{project_name}")

    create_structure(root, project_name, ver, a.skip_gitignore)
    maybe_init_opsx(root, a.with_opsx)
    # v0.6.0：首次 init 也跑 migration（防 user 先跑 council.py 留下 .sle/ 後才跑 init、Gemini M-2）
    _migrate_to_run(root)

    phase(f"Done. sle {ver} 初始化於 {(root / '.rsx').as_posix()}")
    phase("下一步：`/sle:explore <主題>` 開始第一個 change。")
    return 0


# ───── self-check ─────────────────────────────────────────────────

def _self_check() -> int:
    import tempfile

    # 0) 零 srsx 依賴
    src = Path(__file__).read_text(encoding="utf-8")
    imported = re.findall(r"^\s*(?:import|from)\s+([\w.]+)", src, re.MULTILINE)
    for mod in imported:
        top = mod.split(".")[0]
        assert top not in ("srsx", "workflow_cli", "packs", "maintain_core"), f"零 srsx 依賴違反：import {mod}"

    # 1) 新專案 init 部署三檔結構
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / ".git").mkdir()
        create_structure(root, "selfcheck", "0.0.0-test", skip_gitignore=True)

        must = [".rsx/knowledge/REF-001-why-sle.md",
                ".rsx/notes/status.md", ".rsx/notes/log.md",
                ".rsx/notes/BACKLOG.md", ".rsx/sle.lock", "CLAUDE.md"]
        for rel in must:
            assert (root / rel).exists(), f"契約檔缺失: {rel}"
        # latest.md MUST NOT 存在
        assert not (root / ".rsx" / "notes" / "latest.md").exists(), "新 init 不應建 latest.md"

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
        assert "/rsx:explore" in claude
        assert "rsx:awareness" not in claude, "marker 不得撞 srsx rsx:awareness"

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

    # 2) ensure_upgrade：既有 latest.md → 自動拆 + bak + awareness 同步
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / ".git").mkdir()
        # 建 v0 結構（latest.md 單檔）
        rsx = root / ".rsx"
        for sub in ("knowledge", "decisions", "findings", "notes"):
            (rsx / sub).mkdir(parents=True, exist_ok=True)
        latest_content = """# 最近進度

<!-- ZONE_A_START -->
## 現在在做什麼
測試 migration
<!-- ZONE_A_END -->

## Zone B

### 2026-06-28 test-change-1
- 已完成：something
- 卡關：無

### 2026-06-27 test-change-2
- 已完成：other
"""
        (rsx / "notes" / "latest.md").write_text(latest_content, encoding="utf-8")
        # 寫 v0 sle.lock
        (rsx / "sle.lock").write_text('contract: "sle-rsx-exchange-v0"\ngenerator: "sle@0.0.0-test"\n', encoding="utf-8")
        # 寫含 v0 awareness 的 CLAUDE.md（state B）
        (root / "CLAUDE.md").write_text(
            "# test project\n<!-- sle:awareness:begin v=0.0.0 -->\n指向 .rsx/notes/latest.md\n<!-- sle:awareness:end -->\n",
            encoding="utf-8"
        )

        # 跑 ensure_upgrade
        ensure_upgrade_structure(root)

        # 驗證：latest.md 不存在、status.md + log.md 合規、bak 在、sle.lock 升 v0.1、awareness directive 指 status.md
        assert not (rsx / "notes" / "latest.md").exists(), "latest.md 應被刪"
        assert _status_md_valid(rsx / "notes" / "status.md"), "status.md 不合規"
        assert _log_md_valid(rsx / "notes" / "log.md"), "log.md 不合規"
        baks = list((rsx / "notes").glob("latest.md.bak-*"))
        assert len(baks) == 1, f"bak 數量錯：{len(baks)}"
        lock_text = (rsx / "sle.lock").read_text(encoding="utf-8")
        assert CONTRACT in lock_text, f"sle.lock 沒升至 {CONTRACT}"
        claude_text = (root / "CLAUDE.md").read_text(encoding="utf-8")
        assert ".rsx/notes/status.md" in claude_text, "CLAUDE.md awareness 未指 status.md"
        # log.md 含 Zone B 段
        log_text = (rsx / "notes" / "log.md").read_text(encoding="utf-8")
        assert "test-change-1" in log_text, "Zone B 段未進 log.md"
        assert "test-change-2" in log_text, "Zone B 段未進 log.md"
        # K-5: status.md 不含 Zone A 重複標題（_split 已剝）
        status_text = (rsx / "notes" / "status.md").read_text(encoding="utf-8")
        # 「現在在做什麼」應只出現一次（新模板自帶的 ### 子段）
        assert status_text.count("現在在做什麼") == 1, "K-5: Zone A 子標題未剝、重複了"

        # 3) idempotent：再跑 ensure_upgrade、skip 不重做
        ensure_upgrade_structure(root)
        baks2 = list((rsx / "notes").glob("latest.md.bak-*"))
        assert len(baks2) == 1, "idempotent skip 失敗、bak 增加了"

    # 4) K-7: timestamped bak collision-loop
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / ".git").mkdir()
        rsx = root / ".rsx"
        for sub in ("knowledge", "decisions", "findings", "notes"):
            (rsx / sub).mkdir(parents=True, exist_ok=True)
        (rsx / "notes" / "latest.md").write_text(
            "<!-- ZONE_A_START -->\n## 現在在做什麼\nx\n<!-- ZONE_A_END -->\n## Zone B\n## 2026-06-29 x\n",
            encoding="utf-8"
        )
        (rsx / "sle.lock").write_text('contract: "sle-rsx-exchange-v0"\n', encoding="utf-8")
        # 預先放一個同秒 timestamp bak、模擬 collision
        ts_now = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        existing_bak = rsx / "notes" / f"latest.md.bak-{ts_now}"
        existing_bak.write_text("OLD-BAK-CONTENT", encoding="utf-8")
        ensure_upgrade_structure(root)
        # 既有 bak 應未被覆寫、新 bak 用 -1 後綴
        assert existing_bak.read_text(encoding="utf-8") == "OLD-BAK-CONTENT", "K-7: 既有 bak 被覆寫"
        new_baks = [b for b in (rsx / "notes").glob("latest.md.bak-*") if b != existing_bak]
        assert len(new_baks) == 1, f"K-7: 新 bak 應 1 個、得 {len(new_baks)}"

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

    print("sle_init.py self-check OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
