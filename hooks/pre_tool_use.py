#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sle PreToolUse hook — ship 階段 commit 事件閘門（add-review-event-gate v3）。

職責：攔截 Claude Code PreToolUse event、若 Bash command 為 ship 階段 git commit
（msg 含 `sle ship: <change>`）→ 查 `.sle/guard.jsonl` 是否有對應 review_done +
drift_hunt_done 事件、缺則 deny + actionable msg。

設計要點（plan review v3 雙臂吸收）：
- **shlex.split argv parse**（非 regex 字串掃）：防 chained command / shell quoting /
  alias 繞過。處理 chained `&&` / `||` / `;`、跳過 git 全域選項 `-C` / `-c` /
  `--git-dir` / `--work-tree`、識別 `commit` / `ci` subcommand
- **commit msg 多來源**：`-m` / `-am` / `--message` 多 -m 拼接 + `-F` / `--file` 讀檔
- **change name regex `\S+`**：支援 dash（gemini M-1）
- **互動式 commit deny**：sle 專案 cwd 內 git commit 無 -m/-F → deny
- **exception 統一**：非 SLE / 一般 commit + exception → safe pass；ship commit +
  guard 缺/損壞/exception → safe deny
- **動態路徑解析**：`__file__` → plugin root → sle_guard.py；subprocess list args
- **不擋 push**：commit 已前置擋

PreToolUse hook stdin: JSON 含 tool_name / tool_input。stdout: 回 JSON 含
permissionDecision（"allow" / "deny"）+ 訊息。
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path

CHANGE_RE = re.compile(r"sle ship:\s*(\S+)")
GIT_GLOBAL_KW = {"-C", "--git-dir", "--work-tree", "--namespace", "-c"}


def _plugin_root() -> Path:
    """plugin root = hooks/pre_tool_use.py 上兩層。"""
    return Path(__file__).resolve().parent.parent


def _sle_guard_py() -> Path:
    return _plugin_root() / "scripts" / "sle_guard.py"


def _has_dot_sle(cwd: Path) -> bool:
    return (cwd / ".sle").is_dir()


def _is_git(token: str) -> bool:
    """token 是否為 git/git.exe（可含路徑前綴 / .exe）。"""
    base = os.path.basename(token).lower()
    return base in {"git", "git.exe"}


def _strip_quotes(s: str) -> str:
    if len(s) >= 2 and s[0] == s[-1] and s[0] in {'"', "'"}:
        return s[1:-1]
    return s


def _parse_commit_argv(argv: list[str]) -> tuple[bool, str | None, bool]:
    """parse 一段 argv：(is_commit, msg or None, has_msg_arg)。

    has_msg_arg = 是否有 -m/-F/--message/--file（區分互動式 commit）。
    msg = 拼接後的 commit message（多 -m 用 \n\n 串、-F 讀檔）；無則 None。
    """
    # find "git" token
    i = 0
    while i < len(argv) and not _is_git(argv[i]):
        i += 1
    if i >= len(argv):
        return False, None, False
    i += 1  # past 'git'
    # skip git global options
    while i < len(argv):
        tok = argv[i]
        if tok in GIT_GLOBAL_KW:
            i += 2  # consume value
            continue
        if tok.startswith("--git-dir=") or tok.startswith("--work-tree=") or tok.startswith("--namespace="):
            i += 1
            continue
        break
    if i >= len(argv):
        return False, None, False
    subcmd = argv[i]
    if subcmd not in {"commit", "ci"}:
        return False, None, False
    i += 1
    # parse -m / -am / --message / -F / --file
    msgs: list[str] = []
    has_arg = False
    while i < len(argv):
        tok = argv[i]
        if tok in {"-m", "--message"}:
            if i + 1 < len(argv):
                msgs.append(_strip_quotes(argv[i + 1]))
                has_arg = True
                i += 2
                continue
        if tok == "-am" or tok.startswith("-am") or tok.startswith("-m"):
            # combined short form: -m"msg" / -am... — simpler: if -m<value>
            if tok.startswith("-m") and len(tok) > 2:
                msgs.append(_strip_quotes(tok[2:]))
                has_arg = True
                i += 1
                continue
            # bare -am followed by value
            if tok == "-am" and i + 1 < len(argv):
                msgs.append(_strip_quotes(argv[i + 1]))
                has_arg = True
                i += 2
                continue
        if tok.startswith("--message="):
            msgs.append(_strip_quotes(tok.split("=", 1)[1]))
            has_arg = True
            i += 1
            continue
        if tok in {"-F", "--file"}:
            if i + 1 < len(argv):
                try:
                    file_msg = Path(argv[i + 1]).read_text(encoding="utf-8")
                    msgs.append(file_msg)
                    has_arg = True
                except OSError:
                    pass
                i += 2
                continue
        if tok.startswith("--file="):
            try:
                file_msg = Path(tok.split("=", 1)[1]).read_text(encoding="utf-8")
                msgs.append(file_msg)
                has_arg = True
            except OSError:
                pass
            i += 1
            continue
        i += 1
    msg = "\n\n".join(msgs) if msgs else None
    return True, msg, has_arg


def _split_chained(command: str) -> list[list[str]]:
    """切 `&&` / `||` / `;` 各段、shlex 解析每段。

    v3 修 ship review C-2：shlex.split() 對 `;` 無空白（如 `git add -A; git commit ...`）
    不會切 token。用 shlex.shlex(punctuation_chars=True) 才能讓 punctuation 即使貼著
    token 也分離。
    """
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        tokens = command.split()
    segments: list[list[str]] = []
    cur: list[str] = []
    for tok in tokens:
        if tok in {"&&", "||", ";", "|"}:
            if cur:
                segments.append(cur)
            cur = []
            continue
        cur.append(tok)
    if cur:
        segments.append(cur)
    return segments


def _check_event(change: str, phase: str, event: str, cwd: Path) -> int:
    """呼 sle_guard.py has_event subprocess、回 rc：0 找到 / 1 缺 / 2 corrupt or error。

    v3 ship review M-1：corrupt 不能跟 missing 合併（hook 必 safe deny corrupt 而非 deny missing
    可 actionable）。
    """
    import subprocess

    sle_guard = _sle_guard_py()
    if not sle_guard.is_file():
        return 2
    try:
        proc = subprocess.run(
            [sys.executable, str(sle_guard), "has_event", change, phase, event],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=10,
        )
        return proc.returncode
    except (subprocess.TimeoutExpired, OSError):
        return 2


def _allow(reason: str = "") -> dict:
    """Claude Code 2.1.x: pass-through 不寫 permissionDecision（避免 explicit allow 跳過其他 permission check、ARS spec §3.2）。"""
    out: dict = {"hookSpecificOutput": {"hookEventName": "PreToolUse"}}
    if reason:
        out["systemMessage"] = reason
    return out


def _deny(msg: str) -> dict:
    """Claude Code 2.1.x: deny 必須包在 hookSpecificOutput 內、否則被忽略（F-007 教訓）。"""
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": msg,
        }
    }


def evaluate(tool_name: str, tool_input: dict, cwd: Path) -> dict:
    """核心 hook 邏輯。回 PreToolUse response dict。"""
    if tool_name != "Bash":
        return _allow()
    command = tool_input.get("command", "")
    if not isinstance(command, str) or not command.strip():
        return _allow()
    # 切 chained command 各段、依序檢查
    try:
        segments = _split_chained(command)
    except Exception as e:
        # parser 自身壞 → safe pass + log
        print(f"[sle-guard hook] parse error: {e}", file=sys.stderr)
        return _allow()
    for argv in segments:
        if not argv or not any(_is_git(t) for t in argv):
            continue
        is_commit, msg, has_arg = _parse_commit_argv(argv)
        if not is_commit:
            continue
        # 一般 commit（msg 不含 sle ship:）→ safe pass
        if msg is not None and not CHANGE_RE.search(msg):
            continue
        # 互動式 commit（無 -m/-F）：sle 專案內 deny
        if not has_arg:
            if _has_dot_sle(cwd):
                return _deny(
                    "sle 專案 commit 請用 -m 顯式 message 以供機械審查"
                    "（範例：git commit -m 'sle ship: <change>' 或 'wip'）"
                )
            return _allow()
        # 有 msg + 含 sle ship: → ship gate
        m = CHANGE_RE.search(msg or "")
        if not m:
            return _allow()
        change = m.group(1)
        # 非 SLE 專案 → safe pass + warn
        if not _has_dot_sle(cwd):
            print(
                f"[sle-guard hook] cwd={cwd} 無 .sle/、skip ship gate（change={change}）",
                file=sys.stderr,
            )
            return _allow()
        # ship gate：查兩個事件（v3 ship review M-1：distinguish corrupt vs missing）
        rc_review = _check_event(change, "ship", "review_done", cwd)
        rc_drift = _check_event(change, "ship", "drift_hunt_done", cwd)
        # corrupt（rc=2）優先：spec 寫 corrupt → safe deny + msg「檢查或刪重建」
        if rc_review == 2 or rc_drift == 2:
            return _deny(
                f"sle ship gate: change={change} guard.jsonl corrupt 或讀取失敗（rc_review={rc_review}, rc_drift={rc_drift}）。"
                f"檢查 .sle/guard.jsonl 內容、或刪除後重跑 /sle:review + /sle:drift-hunt"
            )
        if rc_review == 0 and rc_drift == 0:
            return _allow(f"sle ship gate: {change} 雙事件齊、放行")
        missing = []
        if rc_review != 0:
            missing.append("review_done")
        if rc_drift != 0:
            missing.append("drift_hunt_done")
        sle_guard = _sle_guard_py()
        return _deny(
            f"sle ship gate: change={change} ship 階段缺事件 {missing}。"
            f"修法：跑 /sle:review + /sle:drift-hunt（建議）、"
            f"或手動 `python {sle_guard} append "
            f"'{{\"event\":\"<missing>\",\"phase\":\"ship\",\"change\":\"{change}\"}}'`"
        )
    return _allow()


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError as e:
        print(f"[sle-guard hook] stdin parse error: {e}", file=sys.stderr)
        # 收到爛 payload → safe pass（不擋）
        print(json.dumps(_allow()))
        return 0
    tool_name = payload.get("tool_name", "")
    tool_input = payload.get("tool_input", {}) or {}
    cwd = Path(payload.get("cwd") or os.getcwd()).resolve()
    try:
        decision = evaluate(tool_name, tool_input, cwd)
    except Exception as e:
        # 未預期 exception：核心原則 — ship commit 偏謹慎、一般 commit 偏寬鬆
        cmd = tool_input.get("command", "") if isinstance(tool_input, dict) else ""
        is_ship_cmd = isinstance(cmd, str) and "sle ship:" in cmd
        print(
            f"[sle-guard hook] unexpected exception: {e!r}（is_ship_cmd={is_ship_cmd}）",
            file=sys.stderr,
        )
        if is_ship_cmd:
            decision = _deny(
                f"sle ship gate: hook 內部錯誤 {e!r}、ship commit 偏謹慎 deny（檢查 hook log）"
            )
        else:
            decision = _allow()
    print(json.dumps(decision, ensure_ascii=False))
    return 0


def _self_check() -> int:
    """自測 12 個場景。tempdir 模擬 cwd + .sle/。"""
    import tempfile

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
        (cwd / ".sle").mkdir()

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

    if fails:
        print(f"[hook self_check] FAIL: {fails}", file=sys.stderr)
        return 1
    print("pre_tool_use.py self_check OK (12 cases passed)")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--self-check":
        sys.exit(_self_check())
    sys.exit(main())
