#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sle_init.py — 自帶 `.rsx/` 初始化（共享契約 + srsx 認養；純 stdlib、零 srsx import）。

對標 srsx rsx_init.py，但只產出「sle↔srsx 交換契約 v0」的最小骨架（design.md C1–C7）：
砍掉 _STANDARDS / config.yaml / standards_hash / magnet / AGENTS.md 等 srsx 內部機械——
那些由 srsx 認養路徑（companion change）首次接觸時補。模板全內聯、無 init-assets 目錄。

用法：
    python sle_init.py [--with-opsx] [--force] [--no-input] [--project-name N]
                       [--skip-gitignore] [--no-bootstrap]
    python sle_init.py --self-check
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

CONTRACT = "sle-rsx-exchange-v0"  # 交換契約版本（sle 自己擁有；不冒用 srsx schema major）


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


# ───── 內聯模板（契約 C3/C4/C6/C7）─────────────────────────────────

def _latest_md(date: str) -> str:
    return f"""# 最近進度（sle 工作日誌）

> 每次工作結束時更新。新對話從這裡恢復 context。
> Zone A（狀態快照）整段覆寫；Zone B（工作日誌）追加、由新到舊。

---

<!-- ZONE_A_START -->
> **Zone A 最後更新：{date}**（初次部署，尚無進度）

## 現在在做什麼

（尚未開始任何 change。下一步：`/sle:explore <主題>` 想清楚 → `/sle:plan` 定計劃）

## 進行中的 Changes（未 ship）

（無）
<!-- ZONE_A_END -->

---

## Zone B — 工作日誌（追加，由新到舊）

### {date} project initialized

- **已完成**：`/sle:init` 建立 `.rsx/` 骨架（合 sle↔srsx 交換契約 v0）
- **卡關**：無
- **下次優先**：`/sle:explore <主題>` 開始第一個 change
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
- 過程精簡：無機械 gate、無雙向 crossref 回填；靠 LLM 判斷 + 雙臂審。
- 待辦走 `.rsx/notes/BACKLOG.md`（含 48hr-followup）。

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
"""


# ───── CLAUDE.md awareness（sle:awareness marker + 4-case FSM）──────

_BEGIN_RE = re.compile(r"<!--\s*sle:awareness:begin(?:\s+v=[^\s>]+)?\s*-->")
_END_RE = re.compile(r"<!--\s*sle:awareness:end\s*-->")


def _awareness_block(ver: str) -> str:
    begin = f"<!-- sle:awareness:begin v={ver} -->"
    inner = """
## sle 工作流程

> 本專案用 sle（極簡研發流）。新對話載入順序：本檔 → `.rsx/notes/latest.md` → `.rsx/notes/BACKLOG.md`。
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
- 待辦追蹤 → `.rsx/notes/BACKLOG.md`（5 區）；`/sle:ship` 收尾把 follow-up 記入 `48hr-followup`，
  `/sle:plan` 開場掃該區、提醒逾期項（無排程，靠進工作流時 review）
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


def write_claude_md(root: Path, project_name: str, ver: str) -> None:
    claude = root / "CLAUDE.md"
    block = _awareness_block(ver)
    if not claude.exists():
        claude.write_text(
            f"# {project_name} — Claude 專案指令\n\n> sle 已初始化於 `.rsx/`；本檔為工作流程入口。\n{block}",
            encoding="utf-8")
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


# ───── sle.lock（契約 C5；刻意非 rsx.lock）─────────────────────────
# 用 .rsx/sle.lock 而非 .rsx/rsx.lock：srsx `rsx_skeleton_initialized` 認 config.yaml OR rsx.lock，
# 二者皆無 → srsx 視為「未初始化」→ 裝 srsx 後直接 `rsx init` 即乾淨補骨架（認養 = 重跑 init、
# 保留 sle 既有資產），不會把 sle 專案當「壞掉的 rsx 專案」誤判 / --force 抹除。

def write_lock(root: Path, ver: str) -> None:
    dst = root / ".rsx" / "sle.lock"
    if dst.exists():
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
    phase("  + .rsx/sle.lock（contract: sle-rsx-exchange-v0）")


def update_gitignore(root: Path, skip: bool) -> None:
    if skip:
        phase("  - 跳過 .gitignore（--skip-gitignore）")
        return
    gi = root / ".gitignore"
    if gi.exists():
        phase("  - .gitignore 已存在，未修改")
        return
    gi.write_text(_gitignore(), encoding="utf-8")
    phase("  + .gitignore（基礎範本；.rsx/ 不 ignore）")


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


def ensure_upgrade_structure(root: Path) -> None:
    """補建缺失的目錄契約 v0 元素（無 --force 升級場景用，不碰既有資產）。

    add-drift-hunt-and-review-commands 雙臂審 codex C-2 抓到：
    既有 sle 專案重跑 init 時、line 422 sle.lock 存在無 --force 直接 return 0，
    導致本 change 新增的 .rsx/drift-hunts/ 補建 spec 不可達。
    本函式無條件在早退前跑、只補缺失目錄 + .gitkeep、不碰 REF / notes / BACKLOG / decisions / findings 內容。
    """
    rsx = root / ".rsx"
    # 契約 v0 目錄 + 本 change 新增的 drift-hunts/
    for sub in ("knowledge", "decisions", "findings", "notes", "drift-hunts"):
        d = rsx / sub
        if not d.exists():
            d.mkdir(parents=True, exist_ok=True)
            phase(f"  + .rsx/{sub}/ (升級補建)")
        # 預期一開始為空的目錄都加 .gitkeep（knowledge/notes 有初始檔不需要）
        if sub in ("decisions", "findings", "drift-hunts"):
            gk = d / ".gitkeep"
            if not gk.exists():
                gk.write_text("", encoding="utf-8")
                phase(f"  + .rsx/{sub}/.gitkeep")


def create_structure(root: Path, project_name: str, ver: str, skip_gitignore: bool) -> None:
    rsx = root / ".rsx"
    phase("建立 .rsx/ 結構...")
    for sub in ("knowledge", "decisions", "findings", "notes", "drift-hunts"):
        (rsx / sub).mkdir(parents=True, exist_ok=True)
    # 預期一開始為空的目錄都加 .gitkeep；knowledge 有 REF-001、notes 有 latest+BACKLOG 不需要
    for sub in ("decisions", "findings", "drift-hunts"):
        gk = rsx / sub / ".gitkeep"
        if not gk.exists():
            gk.write_text("", encoding="utf-8")
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    _write_if_absent(rsx / "knowledge" / "REF-001-why-sle.md", _ref_001(date, ver), ".rsx/knowledge/REF-001-why-sle.md")
    _write_if_absent(rsx / "notes" / "latest.md", _latest_md(date), ".rsx/notes/latest.md")
    _write_if_absent(rsx / "notes" / "BACKLOG.md", _backlog_md(date), ".rsx/notes/BACKLOG.md")
    phase("  + .rsx/decisions/ (空)  + .rsx/findings/ (空)  + .rsx/drift-hunts/ (空)")
    write_lock(root, ver)
    phase("寫 CLAUDE.md...")
    write_claude_md(root, project_name, ver)
    update_gitignore(root, skip_gitignore)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sle_init", description="初始化 sle .rsx/ 骨架（共享契約 v0）。")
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
        # 升級補建：在早退前無條件補缺失目錄（add-drift-hunt-and-review-commands 雙臂審 codex C-2）。
        # 不碰既有 REF / notes / BACKLOG / decisions / findings 內容、只補目錄與 .gitkeep。
        ensure_upgrade_structure(root)
        phase("已偵測既有 .rsx/ 初始化（sle.lock 存在）。--force 才覆寫；升級補建已執行。")
        return 0

    project_name = detect_project_name(root, a.project_name)
    phase(f"專案名：{project_name}")

    create_structure(root, project_name, ver, a.skip_gitignore)
    maybe_init_opsx(root, a.with_opsx)

    phase(f"Done. sle {ver} 初始化於 {(root / '.rsx').as_posix()}")
    phase("下一步：`/sle:explore <主題>` 開始第一個 change。")
    return 0


# ───── self-check ─────────────────────────────────────────────────

def _self_check() -> int:
    import tempfile

    # 0) 零 srsx 依賴：只掃真正的 import 行（避開本檢查清單自身的字串字面）
    src = Path(__file__).read_text(encoding="utf-8")
    imported = re.findall(r"^\s*(?:import|from)\s+([\w.]+)", src, re.MULTILINE)
    for mod in imported:
        top = mod.split(".")[0]
        assert top not in ("srsx", "workflow_cli", "packs", "maintain_core"), f"零 srsx 依賴違反：import {mod}"

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / ".git").mkdir()
        create_structure(root, "selfcheck", "0.0.0-test", skip_gitignore=True)

        # 1) 契約檔 C1–C7 齊全
        must = [".rsx/knowledge/REF-001-why-sle.md", ".rsx/notes/latest.md",
                ".rsx/notes/BACKLOG.md", ".rsx/sle.lock", "CLAUDE.md"]
        for rel in must:
            assert (root / rel).exists(), f"契約檔缺失: {rel}"
        for d in ("knowledge", "decisions", "findings", "notes"):
            assert (root / ".rsx" / d).is_dir(), f"契約目錄缺失: {d}"

        # 2) lock：sle.lock + contract，不冒用 srsx 內部欄位
        lock = (root / ".rsx" / "sle.lock").read_text(encoding="utf-8")
        assert 'generator: "sle@' in lock and f'contract: "{CONTRACT}"' in lock
        assert "standards_hash" not in lock and "magnet" not in lock and "schema_version" not in lock
        assert not (root / ".rsx" / "rsx.lock").exists(), "不得寫 rsx.lock（避免舊 srsx 誤判）"

        # 3) BACKLOG 5 區（srsx render 相容）
        backlog = (root / ".rsx" / "notes" / "BACKLOG.md").read_text(encoding="utf-8")
        for zone in ("## Active", "## 48hr-followup", "## Done", "## Closed-candidate", "## Blocked-on-user"):
            assert zone in backlog, f"BACKLOG 缺區: {zone}"

        # 4) CLAUDE.md：sle marker + 指令雙列（含能力標註）
        claude = (root / "CLAUDE.md").read_text(encoding="utf-8")
        assert "sle:awareness:begin" in claude and "/rsx:explore" in claude
        assert "rsx:awareness" not in claude, "marker 不得撞 srsx rsx:awareness namespace"

        # 5) 冪等：再跑一次不覆寫 user 內容
        (root / ".rsx" / "notes" / "latest.md").write_text("USER-EDIT", encoding="utf-8")
        create_structure(root, "selfcheck", "0.0.0-test", skip_gitignore=True)
        assert (root / ".rsx" / "notes" / "latest.md").read_text(encoding="utf-8") == "USER-EDIT", "非冪等：覆寫了既有 latest.md"

    print("sle_init.py self-check OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
