#!/usr/bin/env python
"""hooks/pre_tool_use.py 的 self-check（17 場景）。

從 pre_tool_use.py 拆出（cap-hook-and-migration-split 2026-06-30）；
原 hook 只剩 production 路徑 + main()，瘦身 645→~405 行。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

# 把 hooks/ 加到 sys.path 才 import 得到 pre_tool_use
sys.path.insert(0, str(Path(__file__).resolve().parent))

from pre_tool_use import evaluate, _sle_guard_py  # noqa: E402


def _self_check() -> int:
    """自測 17 個場景。tempdir 模擬 cwd + .rsx/sle.lock（v0.6.0 root marker）。"""
    fails: list[str] = []

    def _test(name: str, payload: dict, cwd: Path, expect: str, expect_change: str | None = None):
        tool_name = payload.get("tool_name", "")
        tool_input = payload.get("tool_input", {})
        d = evaluate(tool_name, tool_input, cwd)
        # Claude Code 2.1.x: permissionDecision 在 hookSpecificOutput 內、"allow" = 缺鍵（pass-through）
        nested = d.get("hookSpecificOutput", {})
        got = nested.get("permissionDecision", "allow")
        if got != expect:
            fails.append(f"{name}: expect {expect} got {got} ({d})")

    with tempfile.TemporaryDirectory() as td:
        cwd = Path(td)
        (cwd / ".rsx").mkdir()
        (cwd / ".rsx" / "sle.lock").write_text("contract: sle-rsx-exchange-v0.1\n", encoding="utf-8")

        # 1. 非 Bash tool → allow
        _test("1", {"tool_name": "Write", "tool_input": {}}, cwd, "allow")

        # 2. wip commit → allow
        _test(
            "2",
            {"tool_name": "Bash", "tool_input": {"command": 'git commit -m "wip"'}},
            cwd,
            "allow",
        )

        # 3. ship commit 缺事件 → deny
        _test(
            "3",
            {
                "tool_name": "Bash",
                "tool_input": {"command": 'git commit -m "sle ship: foo"'},
            },
            cwd,
            "deny",
        )

        # 4. chained command ship commit → deny
        _test(
            "4",
            {
                "tool_name": "Bash",
                "tool_input": {
                    "command": 'git add -A && git commit -m "sle ship: foo"'
                },
            },
            cwd,
            "deny",
        )

        # 4b. `;` no-space chain → deny (ship review C-2)
        _test(
            "4b",
            {
                "tool_name": "Bash",
                "tool_input": {
                    "command": 'git add -A; git commit -m "sle ship: foo"'
                },
            },
            cwd,
            "deny",
        )

        # 5. git -C global option → 仍識別 commit
        _test(
            "5",
            {
                "tool_name": "Bash",
                "tool_input": {
                    "command": f'git -C {cwd} commit -m "sle ship: foo"'
                },
            },
            cwd,
            "deny",
        )

        # 6. 互動式 commit（無 -m/-F）→ deny in sle proj
        _test(
            "6",
            {"tool_name": "Bash", "tool_input": {"command": "git commit"}},
            cwd,
            "deny",
        )

        # 7. change name 含 dash → 不被截斷
        _test(
            "7",
            {
                "tool_name": "Bash",
                "tool_input": {
                    "command": 'git commit -m "sle ship: add-review-event-gate"'
                },
            },
            cwd,
            "deny",
        )

        # 8. -F file → 讀檔
        msgfile = cwd / "msg.txt"
        msgfile.write_text("sle ship: foo\n\ndetails", encoding="utf-8")
        _test(
            "8",
            {
                "tool_name": "Bash",
                "tool_input": {"command": f"git commit -F {msgfile}"},
            },
            cwd,
            "deny",
        )

        # 9. push 不擋
        _test(
            "9",
            {
                "tool_name": "Bash",
                "tool_input": {"command": "git push origin main"},
            },
            cwd,
            "allow",
        )

        # 10. 非 SLE 專案 ship commit → allow + warn
        with tempfile.TemporaryDirectory() as td2:
            cwd2 = Path(td2)
            _test(
                "10",
                {
                    "tool_name": "Bash",
                    "tool_input": {"command": 'git commit -m "sle ship: foo"'},
                },
                cwd2,
                "allow",
            )

            # 11. 非 SLE 專案 互動式 commit → allow
            _test(
                "11",
                {"tool_name": "Bash", "tool_input": {"command": "git commit"}},
                cwd2,
                "allow",
            )

        # 12. 雙事件齊 → allow
        import subprocess

        sle_guard = _sle_guard_py()
        for event in ("review_done", "drift_hunt_done"):
            subprocess.run(
                [
                    sys.executable,
                    str(sle_guard),
                    "append",
                    json.dumps({"event": event, "phase": "ship", "change": "foo"}),
                ],
                cwd=str(cwd),
                check=True,
                capture_output=True,
            )
        _test(
            "12",
            {
                "tool_name": "Bash",
                "tool_input": {"command": 'git commit -m "sle ship: foo"'},
            },
            cwd,
            "allow",
        )

        # 13. 子目錄 commit 仍走守門（v3 gemini C-1 致命、向上遞迴）
        subdir = cwd / "openspec" / "changes" / "foo"
        subdir.mkdir(parents=True)
        _test(
            "13_subdir_ship_with_events",
            {"tool_name": "Bash", "tool_input": {"command": 'git commit -m "sle ship: foo"'}},
            subdir,
            "allow",  # case 12 已 append 兩事件、子目錄向上遞迴也找得到
        )

        # 14. 子目錄互動式 commit 也 deny（v3 gemini C-1）
        _test(
            "14_subdir_interactive_deny",
            {"tool_name": "Bash", "tool_input": {"command": "git commit"}},
            subdir,
            "deny",
        )

        # 15. SLE_BYPASS_GUARD scope-to-change 匹配 → allow（switch-review-to-file-path-mode）
        with tempfile.TemporaryDirectory() as td3:
            cwd3 = Path(td3)
            (cwd3 / ".rsx").mkdir()
            (cwd3 / ".rsx" / "sle.lock").write_text("contract: sle-rsx-exchange-v0.1\n", encoding="utf-8")
            os.environ["SLE_BYPASS_GUARD"] = "bar"
            try:
                _test(
                    "15_bypass_matched",
                    {"tool_name": "Bash", "tool_input": {"command": 'git commit -m "sle ship: bar"'}},
                    cwd3,
                    "allow",  # 缺事件、但 bypass 匹配放行
                )
                # 16. SLE_BYPASS_GUARD=1 拒絕（不可全域 bypass）
                os.environ["SLE_BYPASS_GUARD"] = "1"
                _test(
                    "16_bypass_1_rejected",
                    {"tool_name": "Bash", "tool_input": {"command": 'git commit -m "sle ship: bar"'}},
                    cwd3,
                    "deny",  # =1 拒絕、走原邏輯、缺事件 deny
                )
            finally:
                os.environ.pop("SLE_BYPASS_GUARD", None)

        # 17. 子目錄 ship commit 缺事件 → deny（ship review Explore M-4 採納；補 case 13 反向）
        with tempfile.TemporaryDirectory() as td4:
            cwd4 = Path(td4)
            (cwd4 / ".rsx").mkdir()
            (cwd4 / ".rsx" / "sle.lock").write_text("contract: sle-rsx-exchange-v0.1\n", encoding="utf-8")
            subdir4 = cwd4 / "openspec" / "changes" / "missing-events"
            subdir4.mkdir(parents=True)
            _test(
                "17_subdir_missing_events_deny",
                {"tool_name": "Bash", "tool_input": {"command": 'git commit -m "sle ship: missing-events"'}},
                subdir4,
                "deny",
            )

    if fails:
        print(f"[hook self_check] FAIL: {fails}", file=sys.stderr)
        return 1
    print("pre_tool_use.py self_check OK (17 cases passed)")
    return 0


if __name__ == "__main__":
    sys.exit(_self_check())
