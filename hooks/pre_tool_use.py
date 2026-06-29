#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sle PreToolUse hook — ship 階段 commit 事件閘門（add-review-event-gate v3）。

職責：攔截 Claude Code PreToolUse event、若 Bash command 為 ship 階段 git commit
（msg 含 `sle ship: <change>`）→ 查 `.rsx/run/guard.jsonl` 是否有對應 review_done +
drift_hunt_done 事件、缺則 deny + actionable msg。

v0.7.0（functional-state-no-git、ADR-08 supersede ADR-07）：guard 路徑改 `.rsx/run/guard.jsonl`（不進 git）；
root marker 仍 `.rsx/sle.lock`（不動）。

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
# heredoc 起始：`<<DELIM` / `<< DELIM` / `<<'DELIM'` / `<<"DELIM"` / `<<-DELIM`（SLE-23）
# delimiter 用 [\w-]+ 容忍 dash（如 <<EOF-TAG、gemini M-2），否則該 heredoc 不被剝、body 內字面 commit 誤擋
_HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)([\w-]+)\1")


def _plugin_root() -> Path:
    """plugin root = hooks/pre_tool_use.py 上兩層。"""
    return Path(__file__).resolve().parent.parent


def _sle_guard_py() -> Path:
    return _plugin_root() / "scripts" / "sle_guard.py"


def _find_sle_root(cwd: Path) -> Path | None:
    """relocate-sle-state-to-rsx 改 root marker：向上遞迴找 `.rsx/sle.lock` 檔案（非目錄）。
    `.rsx/sle.lock` 是 `/sle:init` 寫入的 canonical marker、比 `.sle/`（runtime 自建、可能不存在）穩定。
    用 cur.parent == cur 自然終止；棄用 max_depth 人工硬限。
    """
    cur = cwd.resolve()
    while True:
        if (cur / ".rsx" / "sle.lock").is_file():
            return cur
        if cur.parent == cur:
            return None
        cur = cur.parent


def _bypass_matches(change: str) -> tuple[bool, str]:
    """檢查 SLE_BYPASS_GUARD env（switch-review-to-file-path-mode、scope-to-change）。
    回 (matched, reason)：
    - env 未設 / 空 → (False, "")
    - env == "1" → (False, "reject_global")（拒絕全域 bypass、v3 共識）
    - env == change → (True, "matched")
    - env 其他 → (False, "mismatch:{env_value}")
    """
    env = os.environ.get("SLE_BYPASS_GUARD", "").strip()
    if not env:
        return False, ""
    if env == "1":
        return False, "reject_global"
    if env == change:
        return True, "matched"
    return False, f"mismatch:{env}"


def _bypass_log(change: str, root: Path) -> None:
    """best-effort append `bypass_used` event 至 guard.jsonl（v3 gemini C-3 Catch-22 採納：
    不可 raise、guard.jsonl 損壞時也不阻 commit）。"""
    import subprocess
    from datetime import datetime, timezone

    payload = json.dumps({
        "event": "bypass_used",
        "phase": "ship",
        "change": change,
        "ts": datetime.now(timezone.utc).isoformat(),
    })
    try:
        cp = subprocess.run(
            [sys.executable, str(_sle_guard_py()), "append", payload],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=5,
        )
        # ship review codex M-1：rc != 0 也要透明 warning（不只是 exception）
        if cp.returncode != 0:
            stderr_head = (cp.stderr or "").strip()[:200]
            print(
                f"[sle-guard hook] bypass_used append rc={cp.returncode} (best-effort skipped) stderr={stderr_head!r}",
                file=sys.stderr,
            )
    except Exception as e:  # noqa: BLE001
        print(f"[sle-guard hook] bypass_used append best-effort failed: {e!r}", file=sys.stderr)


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
        # 緊貼 -m"x" / 分隔 -am "x"。緊貼 -am"x" 刻意不接：posix=False 對含空白的緊貼引號會切碎
        # （-am"sle ship: bar" → -am"sle / ship: / bar"），勉強接會把「互動式 fail-safe deny」變 FN 繞過、
        # 對 trust boundary 是錯方向。維持 fall-through → 互動式 deny（fail-safe）。緊貼引號含空白屬 SLE-29 park。
        if tok == "-am" or tok.startswith("-am") or tok.startswith("-m"):
            if tok.startswith("-m") and len(tok) > 2:
                msgs.append(_strip_quotes(tok[2:]))
                has_arg = True
                i += 1
                continue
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
        # -F 緊貼 value（-Fmsg.txt）— gemini m-1
        if tok.startswith("-F") and len(tok) > 2:
            try:
                file_msg = Path(tok[2:]).read_text(encoding="utf-8")
                msgs.append(file_msg)
                has_arg = True
            except OSError:
                pass
            i += 1
            continue
        i += 1
    msg = "\n\n".join(msgs) if msgs else None
    return True, msg, has_arg


def _find_heredoc_start(line: str) -> tuple[str, bool] | None:
    """找 line 中第一個**未在 quote 內、未被 `#` 註解**的 heredoc 起點 `<<DELIM` / `<<-DELIM`。
    回 (delim, is_dash) 或 None。

    quote/comment aware（雙臂 ship review codex C-1 + gemini C-2）：`echo "<<EOF"`、`# <<EOF`
    內的 `<<` MUST NOT 被當 heredoc operator（否則誤剝後面真 commit → false-negative 繞過）。
    `<<<`（here-string）不是 heredoc：`_HEREDOC_RE.match` 因 delimiter 非 `\\w` 自然不命中。
    """
    quote = None
    i = 0
    n = len(line)
    while i < n:
        c = line[i]
        if quote:
            if c == quote:
                quote = None
            i += 1
            continue
        if c in ("'", '"'):
            quote = c
            i += 1
            continue
        if c == "#" and (i == 0 or line[i - 1].isspace()):
            break  # 行內註解、其後不算命令
        if c == "<" and i + 1 < n and line[i + 1] == "<":
            m = _HEREDOC_RE.match(line, i)
            if m:
                return m.group(2), m.group(0).startswith("<<-")
            i += 2
            continue
        i += 1
    return None


def _strip_heredocs(command: str) -> str:
    """剝除**已閉合** heredoc body（`<<DELIM ... DELIM`），避免 body 內字面 `git commit`
    被 tokenize 當真命令誤擋（SLE-23）。

    line scanner（非大 regex、雙臂共識）：相容 `\\r?\\n`、`<<-` 容忍前置 tab 結束行；起點偵測
    走 quote/comment-aware `_find_heredoc_start`（防 `echo "<<EOF"` / `# <<EOF` 誤剝）。
    **只剝找得到閉合 delimiter 的 heredoc**；未閉合不剝（避免吃掉後續真命令、false-negative）。
    含 `<<DELIM` 的起始行**保留**（其前的真 token 如 `git add -A &&` 要留著被 parse）。
    ponytail: 一行單 heredoc 的 99.9% 情境；不處理一行多 heredoc。
    """
    lines = command.splitlines(keepends=True)
    out: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        hd = _find_heredoc_start(line.rstrip("\r\n"))
        if hd is None:
            out.append(line)
            i += 1
            continue
        delim, dash = hd
        j = i + 1
        found = False
        while j < n:
            body = lines[j].rstrip("\r\n")
            check = body.lstrip("\t") if dash else body
            if check == delim:
                found = True
                break
            j += 1
        out.append(line)  # 保留起始行
        i = j + 1 if found else i + 1  # 閉合：跳 body+結束行；未閉合：只前進一行
    return "".join(out)


def _normalize_newlines(command: str) -> str:
    """把**不在 quote 內**的換行轉成 `;`，讓多行命令被當獨立 segment（gemini C-1）；
    同時丟棄**未在 quote 內**的 `#` 行內註解（gemini C-2：否則換行轉 `;` 後註解範圍會延長、
    把後面真 commit 一起吃掉）。

    Why：`_split_chained` 只切 `&&`/`||`/`;`/`|`、不切 `\\n`；`git add -A\\ngit commit -m "sle ship: x"`
    會融成一段、parser 只看第一個 git（=add）→ 真 commit 繞過。先把裸換行轉 `;` 即修。
    `#` 註解到**行尾**（非到 `;`）；故必須在此處按行尾語意丟棄、不能交給 shlex commenter（會吃過頭）。
    ponytail: quote 追蹤不處理 `\\"` 跳脫（罕見、誤判方向保守＝多切多查、不產生繞過）；
    `#` 僅在 word boundary（前一字元為空白 / `;` / 行首）視為註解、避免誤砍 `foo#bar`。
    """
    out: list[str] = []
    quote = None
    in_comment = False
    for c in command:
        if c in ("\n", "\r"):
            in_comment = False
            out.append(";")
            continue
        if in_comment:
            continue
        if quote:
            out.append(c)
            if c == quote:
                quote = None
            continue
        if c in ("'", '"'):
            quote = c
            out.append(c)
            continue
        if c == "#":
            prev = out[-1] if out else ""
            if prev == "" or prev.isspace() or prev == ";":
                in_comment = True
                continue
        out.append(c)
    return "".join(out)


def _split_chained(command: str) -> list[list[str]]:
    """切 `&&` / `||` / `;` 各段、shlex 解析每段。

    v3 修 ship review C-2：shlex.split() 對 `;` 無空白（如 `git add -A; git commit ...`）
    不會切 token。用 shlex.shlex(punctuation_chars=True) 才能讓 punctuation 即使貼著
    token 也分離。
    """
    # switch-review-to-file-path-mode ship gemini C-1（信心 1.0、致命）：
    # Windows posix=True 會把 `git commit -F C:\path\msg.txt` 的反斜線當 escape 吞掉、
    # Path.read_text 失敗 → msg=None+has_arg=True → 走 _allow() 繞過守門。
    # Windows 用 posix=False（保留反斜線字面）；其他平台保留 posix=True。
    is_posix = (os.name != "nt")
    try:
        lexer = shlex.shlex(command, posix=is_posix, punctuation_chars=True)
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
    # 解析管線（順序關鍵）：剝已閉合 heredoc body（SLE-23）→ 裸換行轉 ;（gemini C-1）→ 切段
    try:
        segments = _split_chained(_normalize_newlines(_strip_heredocs(command)))
    except Exception as e:
        # parser 自身壞 → safe pass + log
        print(f"[sle-guard hook] parse error: {e}", file=sys.stderr)
        return _allow()
    # 跨**所有** segment 累積缺事件（codex C-2：不可第一段過就 return allow、後段未審繞過）
    missing_report: list[str] = []
    for argv in segments:
        if not argv or not any(_is_git(t) for t in argv):
            continue
        is_commit, msg, has_arg = _parse_commit_argv(argv)
        if not is_commit:
            continue
        # 一般 commit（msg 不含 sle ship:）→ 略過此段、續查其他段
        if msg is not None and not CHANGE_RE.search(msg):
            continue
        # 互動式 commit（無 -m/-F）：sle 專案內 deny（_find_sle_root 向上遞迴）
        if not has_arg:
            if _find_sle_root(cwd) is not None:
                return _deny(
                    "sle 專案 commit 請用 -m 顯式 message 以供機械審查"
                    "（範例：git commit -m 'sle ship: <change>' 或 'wip'）"
                )
            continue
        # 有 msg + 含 sle ship: → ship gate
        # SLE-25：抽**所有** change name、逐一查（防 `-m x -m y` 夾帶未審 change）
        changes = CHANGE_RE.findall(msg or "")
        if not changes:
            continue
        # 非 SLE 專案 → safe pass + warn（向上遞迴找 root；同 cwd 故所有段共用、可直接 return）
        root = _find_sle_root(cwd)
        if root is None:
            print(
                f"[sle-guard hook] cwd={cwd} 與祖先目錄無 .rsx/sle.lock、skip ship gate（changes={changes}）",
                file=sys.stderr,
            )
            return _allow()
        for change in changes:
            # switch-review-to-file-path-mode：SLE_BYPASS_GUARD scope-to-change 救援
            bypass_ok, bypass_reason = _bypass_matches(change)
            if bypass_ok:
                _bypass_log(change, root)
                print(
                    f"\033[1;33m[SLE_BYPASS_GUARD]\033[0m change={change} bypass 放行；"
                    f"bypass 為 dogfood / 救援用、勿習慣性啟用、ship 完 SHALL `unset SLE_BYPASS_GUARD`",
                    file=sys.stderr,
                )
                continue
            if bypass_reason == "reject_global":
                print(
                    "[sle-guard hook] \033[1;31mSLE_BYPASS_GUARD=1 已棄用\033[0m、"
                    "必須等於 commit msg 中的 change name（scope-to-change），仍走原 guard.jsonl 機制",
                    file=sys.stderr,
                )
            elif bypass_reason.startswith("mismatch:"):
                env_val = bypass_reason.split(":", 1)[1]
                print(
                    f"[sle-guard hook] SLE_BYPASS_GUARD={env_val!r} 與 commit change={change!r} 不符、忽略",
                    file=sys.stderr,
                )
            # ship gate：查兩個事件（ship review M-1：distinguish corrupt vs missing）
            rc_review = _check_event(change, "ship", "review_done", root)
            rc_drift = _check_event(change, "ship", "drift_hunt_done", root)
            # corrupt（rc=2）優先 fail-fast：safe deny
            if rc_review == 2 or rc_drift == 2:
                return _deny(
                    f"sle ship gate: change={change} guard.jsonl corrupt 或讀取失敗（rc_review={rc_review}, rc_drift={rc_drift}）。"
                    f"檢查 .rsx/run/guard.jsonl 內容、或刪除後重跑 /sle:review + /sle:drift-hunt"
                )
            if rc_review == 0 and rc_drift == 0:
                continue
            miss = []
            if rc_review != 0:
                miss.append("review_done")
            if rc_drift != 0:
                miss.append("drift_hunt_done")
            missing_report.append(f"{change}: 缺 {miss}")
    # 所有 segment / change 掃完才裁決（codex C-2：不可提早 return allow、否則後段 commit 繞過）
    if missing_report:
        sle_guard = _sle_guard_py()
        detail = "; ".join(missing_report)
        return _deny(
            f"sle ship gate: ship 階段缺事件 [{detail}]。"
            f"修法：跑 /sle:review + /sle:drift-hunt（建議）、"
            f"或手動 `python {sle_guard} append "
            f"'{{\"event\":\"<missing>\",\"phase\":\"ship\",\"change\":\"<change>\"}}'`"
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


if __name__ == "__main__":
    sys.exit(main())
