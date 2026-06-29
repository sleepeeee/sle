#!/usr/bin/env python
"""hooks/pre_tool_use.py 的 self-check（28 場景）。

從 pre_tool_use.py 拆出（cap-hook-and-migration-split 2026-06-30）；
原 hook 只剩 production 路徑 + main()。harden-commit-guard 擴到 28 case
（18-28：多 change / heredoc / 換行 / chained / -F regression / dash delimiter）。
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
    """自測 28 個場景。tempdir 模擬 cwd + .rsx/sle.lock（v0.6.0 root marker）。"""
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

        # 18. SLE-25 多 change：foo 有票 bar 無票 → deny（不可只驗第一個）
        _test(
            "18_multi_change_partial_deny",
            {
                "tool_name": "Bash",
                "tool_input": {
                    "command": 'git commit -m "sle ship: foo" -m "sle ship: bar"'
                },
            },
            cwd,  # foo 在 case 12 已 append 雙事件、bar 沒有
            "deny",
        )

        # 19. SLE-23 heredoc body 內假 commit → allow（不誤擋）
        _test(
            "19_heredoc_body_fake_commit_allow",
            {
                "tool_name": "Bash",
                "tool_input": {
                    "command": "cat <<'EOF' | python prepend_log.py log.md\n"
                    'git commit -m "sle ship: nope"\n'
                    "EOF"
                },
            },
            cwd,
            "allow",
        )

        # 20. SLE-23 heredoc 閉合後接真 ship commit 缺事件 → deny
        _test(
            "20_real_commit_after_heredoc_deny",
            {
                "tool_name": "Bash",
                "tool_input": {
                    "command": "cat <<'EOF'\nhello\nEOF\n"
                    'git commit -m "sle ship: bar"'
                },
            },
            cwd,  # bar 無事件
            "deny",
        )

        # 21. 雙臂 C-1 regression：-F 不可讀在 sle root → deny（非靜默放行）
        _test(
            "21_unreadable_F_deny",
            {
                "tool_name": "Bash",
                "tool_input": {"command": "git commit -F /nonexistent-xyz.txt"},
            },
            cwd,
            "deny",
        )

        # 22. ship review gemini C-1：換行分隔的 ship commit（非 &&）不可繞過
        _test(
            "22_newline_separated_commit_deny",
            {
                "tool_name": "Bash",
                "tool_input": {
                    "command": 'git add -A\ngit commit -m "sle ship: bar"'
                },
            },
            cwd,  # bar 無事件
            "deny",
        )

        # 23. ship review codex C-1：quoted "<<EOF" 不被當 heredoc、後面真 commit 仍擋
        _test(
            "23_quoted_heredoc_marker_deny",
            {
                "tool_name": "Bash",
                "tool_input": {
                    "command": 'echo "<<EOF"\ngit commit -m "sle ship: bar"\nEOF'
                },
            },
            cwd,
            "deny",
        )

        # 24. ship review gemini C-2：comment 內 # <<EOF 不被當 heredoc、後面真 commit 仍擋
        _test(
            "24_commented_heredoc_marker_deny",
            {
                "tool_name": "Bash",
                "tool_input": {
                    "command": 'echo hi\n# <<EOF\ngit commit -m "sle ship: bar"\nEOF'
                },
            },
            cwd,
            "deny",
        )

        # 25. ship review codex C-2：chained 兩個 ship commit，foo 過 bar 缺 → 不可只驗第一個
        _test(
            "25_chained_two_commits_second_missing_deny",
            {
                "tool_name": "Bash",
                "tool_input": {
                    "command": 'git commit -m "sle ship: foo" && git commit -m "sle ship: bar"'
                },
            },
            cwd,  # foo 雙事件齊（case 12）、bar 缺
            "deny",
        )

        # 26. ship review gemini M-2：<<EOF-TAG dash delimiter heredoc body 假 commit → allow（dash delim 仍被剝）
        _test(
            "26_dash_delimiter_heredoc_allow",
            {
                "tool_name": "Bash",
                "tool_input": {
                    "command": "cat <<EOF-TAG\ngit commit -m \"sle ship: nope\"\nEOF-TAG"
                },
            },
            cwd,
            "allow",
        )

        # 27. ship review gemini m-1：-F<file> 緊貼讀檔（msg.txt 含 foo、case 12 已有事件）→ allow
        _test(
            "27_F_attached_reads_file_allow",
            {"tool_name": "Bash", "tool_input": {"command": f"git commit -F{msgfile}"}},
            cwd,
            "allow",  # 緊貼 -F 讀到 foo + 雙事件齊 → 放行（若 m-1 沒接會被誤判互動式 deny）
        )

        # 28. attached -am"sle ship:..." 含空白：posix=False 切碎 → 互動式 fail-safe deny（非 FN 繞過、SLE-29）
        _test(
            "28_am_attached_spaces_failsafe_deny",
            {"tool_name": "Bash", "tool_input": {"command": 'git commit -am"sle ship: bar"'}},
            cwd,
            "deny",
        )

    if fails:
        print(f"[hook self_check] FAIL: {fails}", file=sys.stderr)
        return 1
    print("pre_tool_use.py self_check OK (28 cases passed)")
    return 0


if __name__ == "__main__":
    sys.exit(_self_check())
