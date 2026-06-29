"""sle SSOT pointer minimal 健康檢查（SLE-9、harden-rag-infrastructure 2026-06-28）。

目的：檢查 SSOT 端 agent-reach pointer 跟 upstream 介面是否有結構性壞掉。
**不做** string diff（會被排版/空行誤判 → 假陽性洪水、見雙臂 plan review M-2）。

只驗 3 件最小可驗事：
  1. upstream `~/.claude/skills/agent-reach/SKILL.md` 檔案存在
  2. YAML frontmatter `name: agent-reach`（防 file 還在但內容已被替換）
  3. `agent-reach doctor --json` exit 0 + JSON 可解析（驗 CLI 還活著）

exit codes:
  0  全通過、pointer 對齊 + upstream 健康
  1  upstream SKILL.md 檔案不存在（agent-reach 沒裝 / 安裝損壞）
  2  YAML frontmatter `name` 不是 `agent-reach`（檔案被替換 / 格式漂移）
  3  `agent-reach doctor --json` rc 非 0 或 JSON 解析失敗（CLI 壞或介面改）

使用：`python C:/sle/scripts/pointer_check.py`（或從任何 cwd）

不做花俏比對的理由：
  - upstream SKILL.md 是 markdown 路由表、無 machine-readable 格式
  - string diff 會被排版/空行誤判 exit 0 失敗 → 假陽性洪水
  - 改 upstream SKILL.md 加 machine-readable block 超出 scope、依賴 upstream 節奏

對應 ADR-04 sister concern：SLE-9 minimal check 哲學跟「保留 rsx_ref 不改名」同——
ponytail、避免引入跨 repo 同步成本。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


UPSTREAM_SKILL = Path.home() / ".claude" / "skills" / "agent-reach" / "SKILL.md"


def _check_file_exists() -> int:
    if not UPSTREAM_SKILL.exists():
        print(f"[FAIL] upstream SKILL.md 不存在：{UPSTREAM_SKILL}", file=sys.stderr)
        print("  → agent-reach 沒裝 / 安裝損壞", file=sys.stderr)
        print(f"  修法：pipx install git+https://github.com/Panniantong/agent-reach.git"
              f" && agent-reach install --env=auto", file=sys.stderr)
        return 1
    return 0


def _check_frontmatter_name() -> int:
    try:
        # utf-8-sig：自動移除 Notepad 等編輯器存檔加的 BOM（SLE-13）；無 BOM 時等同 utf-8
        content = UPSTREAM_SKILL.read_text(encoding="utf-8-sig", errors="replace")
    except Exception as exc:
        print(f"[FAIL] 讀 SKILL.md 失敗：{exc}", file=sys.stderr)
        return 2

    # YAML frontmatter 區段 `---\n...\n---`
    if not content.startswith("---"):
        print("[FAIL] SKILL.md 沒有 YAML frontmatter（缺開頭 ---）", file=sys.stderr)
        print("  → upstream 格式漂移、需手動審查", file=sys.stderr)
        return 2

    end = content.find("\n---", 4)
    if end < 0:
        print("[FAIL] SKILL.md frontmatter 沒有結束 ---", file=sys.stderr)
        return 2

    fm = content[4:end]
    # 純字串搜尋 name: agent-reach（不引入 PyYAML 依賴）
    for line in fm.splitlines():
        s = line.strip()
        if s.startswith("name:"):
            value = s.split(":", 1)[1].strip().strip("\"'")
            if value == "agent-reach":
                return 0
            print(f"[FAIL] SKILL.md frontmatter name={value!r}、期望 'agent-reach'",
                  file=sys.stderr)
            return 2

    print("[FAIL] SKILL.md frontmatter 缺 `name:` 欄位", file=sys.stderr)
    return 2


def _check_doctor_runs() -> int:
    # 環境清理：避免 caller env 把 PYTHONHOME 等漏進去搞亂 CLI（mcall 同套機制）
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTHONHOME", "PYTHONPATH")}
    _no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    # Windows 防 .cmd/.exe 副檔名找不到（雙臂 ship review M-1）：shutil.which 自動處理
    # PATHEXT；找不到時 fallback 用裸名（POSIX / 已在 PATH 的 EXE）。
    cli = shutil.which("agent-reach") or "agent-reach"
    try:
        result = subprocess.run(
            [cli, "doctor", "--json"],
            env=env, creationflags=_no_window,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=120,
        )
    except FileNotFoundError:
        print("[FAIL] `agent-reach` CLI 不在 PATH", file=sys.stderr)
        print("  修法：pipx install git+https://github.com/Panniantong/agent-reach.git",
              file=sys.stderr)
        return 3
    except subprocess.TimeoutExpired:
        print("[FAIL] `agent-reach doctor --json` 120s timeout", file=sys.stderr)
        print("  → upstream 健康檢查 stall、可能 cookie/網路問題；先手動跑 doctor 看細節",
              file=sys.stderr)
        return 3
    except Exception as exc:
        print(f"[FAIL] `agent-reach doctor --json` 執行異常：{exc}", file=sys.stderr)
        return 3

    if result.returncode != 0:
        print(f"[FAIL] `agent-reach doctor --json` rc={result.returncode}",
              file=sys.stderr)
        if result.stderr:
            head = result.stderr[:500]
            print(f"  stderr 前 500 字：{head}", file=sys.stderr)
        return 3

    # 驗 JSON 可解析（doctor --json 可能格式漂移）
    if not result.stdout.strip():
        print("[FAIL] `agent-reach doctor --json` stdout 空", file=sys.stderr)
        return 3
    try:
        json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        print(f"[FAIL] `agent-reach doctor --json` 輸出非 JSON：{exc}",
              file=sys.stderr)
        head = result.stdout[:300]
        print(f"  stdout 前 300 字：{head}", file=sys.stderr)
        return 3

    return 0


def main() -> int:
    rc = _check_file_exists()
    if rc != 0:
        return rc

    rc = _check_frontmatter_name()
    if rc != 0:
        return rc

    rc = _check_doctor_runs()
    if rc != 0:
        return rc

    print("[OK] pointer 對齊 + upstream agent-reach 健康")
    print(f"  - upstream SKILL.md: {UPSTREAM_SKILL}")
    print("  - frontmatter name=agent-reach ✓")
    print("  - doctor --json exit 0 + JSON 解析成功 ✓")
    return 0


if __name__ == "__main__":
    sys.exit(main())
