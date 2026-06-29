#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sle_guard.py — ship 階段事件閘門 CLI（add-review-event-gate v3 + relocate-sle-state-to-rsx）。

職責：append-only `.rsx/run/guard.jsonl` 寫入 + 查詢 API。本 change 不做 hash chain /
schema_version / monotonic seq / 檔案鎖（並行寫入屬 SLE-21 未來範圍）。

路徑：v0.7.0 起 functional state 全 ignored、落 `.rsx/run/`（ADR-08 supersede ADR-07）。

每筆事件 schema（最小）：
    {"event": "review_done|drift_hunt_done",
     "phase": "plan|ship|adhoc",
     "change": "<change-name>",
     "ts": "<iso8601, 選填>"}

CLI：
    python sle_guard.py append '<event-json>'         # 寫一筆事件、driver 走 fsync
    python sle_guard.py has_event <change> <phase> <event>
        # exit 0 找到 / 1 缺 / 2 corrupt (fail-loud、v3 ship review M-1)
    python sle_guard.py self_check                    # 跑自測 7 case

防偽：本 change **不**做 SSOT 防偽（spec 已述、踩到再開新 change）。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

GUARD_PATH = Path(".rsx/run/guard.jsonl")
REQUIRED_FIELDS = {"event", "phase", "change"}


def _guard_path(cwd: Path | None = None) -> Path:
    base = cwd if cwd is not None else Path.cwd()
    return base / GUARD_PATH


def cmd_append(event_json: str, *, cwd: Path | None = None) -> int:
    try:
        rec = json.loads(event_json)
    except json.JSONDecodeError as e:
        print(f"[sle_guard] append: JSON parse error: {e}", file=sys.stderr)
        return 2
    if not isinstance(rec, dict):
        print("[sle_guard] append: event must be JSON object", file=sys.stderr)
        return 2
    missing = REQUIRED_FIELDS - set(rec.keys())
    if missing:
        print(f"[sle_guard] append: missing required fields {missing}", file=sys.stderr)
        return 2
    p = _guard_path(cwd)
    p.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(rec, ensure_ascii=False, sort_keys=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(line + "\n")
        f.flush()
        os.fsync(f.fileno())
    return 0


def cmd_has_event(change: str, phase: str, event: str, *, cwd: Path | None = None) -> int:
    """查事件存在。返回：0 找到 / 1 缺 / 2 corrupt（v3 ship review M-1：corrupt 不 silently skip、必須 fail-loud）。"""
    p = _guard_path(cwd)
    if not p.exists():
        return 1
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError as e:
                # ship review M-1：corrupt line → fail-loud rc=2、hook 必 safe deny
                print(
                    f"[sle_guard] has_event: corrupt JSON line: {e} (line={line[:80]!r})",
                    file=sys.stderr,
                )
                return 2
            if (
                rec.get("change") == change
                and rec.get("phase") == phase
                and rec.get("event") == event
            ):
                return 0
    except OSError as e:
        print(f"[sle_guard] has_event: read error: {e}", file=sys.stderr)
        return 2
    return 1


def cmd_self_check() -> int:
    import tempfile

    fails: list[str] = []
    with tempfile.TemporaryDirectory() as td:
        cwd = Path(td)
        # 1. append + has_event happy path
        rc = cmd_append('{"event":"review_done","phase":"ship","change":"foo"}', cwd=cwd)
        assert rc == 0, "case 1.1 append rc"
        rc = cmd_has_event("foo", "ship", "review_done", cwd=cwd)
        if rc != 0:
            fails.append("case 1.2 has_event PROCEED")

        # 2. has_event miss change
        rc = cmd_has_event("bar", "ship", "review_done", cwd=cwd)
        if rc != 1:
            fails.append("case 2 wrong change")

        # 3. has_event miss phase
        rc = cmd_has_event("foo", "plan", "review_done", cwd=cwd)
        if rc != 1:
            fails.append("case 3 wrong phase")

        # 4. has_event miss event
        rc = cmd_has_event("foo", "ship", "drift_hunt_done", cwd=cwd)
        if rc != 1:
            fails.append("case 4 wrong event")

        # 5. append missing required field
        rc = cmd_append('{"event":"review_done"}', cwd=cwd)
        if rc != 2:
            fails.append("case 5 missing field should rc=2")

        # 6. append second event then has_event both
        rc = cmd_append(
            '{"event":"drift_hunt_done","phase":"ship","change":"foo"}', cwd=cwd
        )
        assert rc == 0
        if cmd_has_event("foo", "ship", "drift_hunt_done", cwd=cwd) != 0:
            fails.append("case 6 second event")

        # 7. malformed JSON line → rc=2 corrupt（v3 ship review M-1、fail-loud）
        # 查不存在的事件、確保 loop 必須掃到 corrupt 行
        p = _guard_path(cwd)
        with p.open("a", encoding="utf-8") as f:
            f.write("not json\n")
        if cmd_has_event("nonexistent", "ship", "review_done", cwd=cwd) != 2:
            fails.append("case 7 corrupt should rc=2 (fail-loud)")

    if fails:
        print(f"[sle_guard] self_check FAIL: {fails}", file=sys.stderr)
        return 1
    print("sle_guard.py self_check OK (7 cases passed)")
    return 0


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    cmd = sys.argv[1]
    if cmd == "append":
        if len(sys.argv) < 3:
            print("usage: append <event-json>", file=sys.stderr)
            return 2
        return cmd_append(sys.argv[2])
    if cmd == "has_event":
        if len(sys.argv) < 5:
            print("usage: has_event <change> <phase> <event>", file=sys.stderr)
            return 2
        return cmd_has_event(sys.argv[2], sys.argv[3], sys.argv[4])
    if cmd == "self_check":
        return cmd_self_check()
    print(f"unknown command: {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
