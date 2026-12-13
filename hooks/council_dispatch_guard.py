#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""攔截容易失聯的 Council 派發與等待，僅限共用 shell hook 能辨認的模式。

背景脫離、截斷輸出、跨對話誤判完成和無期限等待都可能丟失本次結果。
一般用法見 hooks/README.md。此處不解析專案模式，不判斷研究回覆。
僅檢查一層內嵌命令，不是安全邊界。無法判定時不干預。
測試見 test_council_dispatch_guard.py。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

_ALLOW_RE = re.compile(r"#\s*council-guard:allow:\s*\S")      # 只認註解形式（指令字串或 commit 訊息裡出現不算）

_HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n[ \t]*\2[ \t]*(?:\n|$)", re.S)
_DQ = re.compile(r'"(?:\\.|[^"\\])*"', re.S)
_SQ = re.compile(r"'[^']*'", re.S)
_C_PAYLOAD = re.compile(r"(?:\b(?:ba)?sh\s+-l?c|\bcmd(?:\.exe)?\s+/c|\bpowershell(?:\.exe)?\b[^\n|;]*?-Command|\bpwsh(?:\.exe)?\b[^\n|;]*?-Command)\s+(\"(?:\\.|[^\"\\])*\"|'[^']*')", re.I | re.S)

_COUNCIL = re.compile(r"(?<![\w.])(?:python3?|py)(?:\.exe)?\b[^\n|;&]*?council\.py\b", re.I)  # 真的執行 council.py；grep／cat／讀它不算
_INTERP = re.compile(r"(?<![\w.])(?:python3?|py)(?:\.exe)?(?=\s)", re.I)


def _runs_council(seg: str) -> bool:
    """這一段指令是不是「直譯器直接跑 council.py」：直譯器後第一個不是 `-` 開頭的字，若是 .py 檔就必須是 council.py
    （`python review_pin.py … council.py` 只是把它當參數，不算；Start-Process 的 -ArgumentList 'council.py' 算）。"""
    for m in _INTERP.finditer(seg):
        rest = seg[m.end():]
        if not _COUNCIL.search(m.group(0) + rest):
            continue
        toks = [t.strip("'" + chr(34)) for t in rest.split() if not t.startswith("-")]
        first = toks[0] if toks else ""
        if first.lower().endswith(".py"):
            if first.replace(chr(92), "/").rsplit("/", 1)[-1] == "council.py":
                return True
            continue
        return True   # 不是 .py（python -c／模組…）：保守沿用寬鬆判斷（council.py 出現在同一段）
    return False


_NOT_DISPATCH = re.compile(r"council\.py\b[^\n|;&]*?\s--(?:self-check|selfcheck|quota|help|merge-log)\b|council\.py\b[^\n|;&]*?\s-h\b")   # 自檢／查額度／說明不是派臂，可接管線
_SEG = re.compile(r"&&|\|\||;|\n")   # 指令分段（單一 | 管線與單一 & 不切）
_DETACH = re.compile(r"\b(nohup|setsid|disown)\b|\bStart-Process\b|\bstart\s+/b\b", re.I)
_PS_CALL = re.compile(r"^\s*&\s+")                   # PowerShell 呼叫運算子 `& python …`（段首的 &）不是背景化
_AMP = re.compile(r"(?<![&>|<0-9])&(?![&>0-9])")      # 單獨的背景符號；排除 &&、2>&1、>&、|&
_PIPE_TAIL = re.compile(r"\|\s*(?:tail|head|Select-Object\s+-(?:First|Last))\b", re.I)
_LOOPS = re.compile(r"\b(?:until|while)\b.*?\bdone\b", re.S)
_LOOP = re.compile(r"\b(until|while)\b")
_SLEEP = re.compile(r"\bsleep\b|\bStart-Sleep\b", re.I)
_PROCLIST = re.compile(r"\b(pgrep|tasklist|wmic)\b|\bps\s+(?:-?[a-z]*[ae][a-z]*)\b|\bGet-Process\b|\bGet-CimInstance\b", re.I)
_ARMNAME = re.compile(r"codex|gemini|council", re.I)
_BOUND = re.compile(r"\btimeout\b|--timeout|\bSECONDS\b|\bdeadline\b|\bseq\b|\bmax_wait\b|\bfor\s+\w+\s+in\b|\bdate\s+\+%s\b|Get-Date", re.I)

MSG_NEST = "二次背景化會丟失完成通知。請直接執行 council.py，讓宿主管理背景任務。"
MSG_TAIL = "管線可能遮蔽進度或截斷回覆。請先保存完整輸出，再從檔案查看片段。"
_WAIT = (Path(__file__).resolve().parents[1] / "scripts" / "wait_council.py").as_posix()
_WAIT_HINT = f'請用 python "{_WAIT}" --cwd <專案根> --dispatch-id <原派發編號> --timeout <秒>。'
MSG_PROC = "按行程名稱等待會混入其他對話。" + _WAIT_HINT
MSG_LOOP = "這個等待迴圈沒有期限。" + _WAIT_HINT


def _strip(cmd: str) -> str:
    """去掉 heredoc 內容與引號內字串，只留真正的 shell 結構。"""
    t = _HEREDOC.sub("\n", cmd)
    t = _DQ.sub('""', t)
    return _SQ.sub("''", t)


def _parts(cmd: str) -> tuple[str, list[str]]:
    """回傳（外層：去 heredoc 與引號的 shell 結構，`bash -c "…"`／`powershell -Command "…"` 內層字串原文）。"""
    base = _HEREDOC.sub("\n", cmd)
    inners = [m.group(1)[1:-1] for m in _C_PAYLOAD.finditer(base)]
    return _strip(cmd), inners


def decide(payload: dict) -> str | None:
    if payload.get("tool_name") not in ("Bash", "PowerShell", "shell", "exec_command"):  # 後兩者是 Codex 的 shell 工具
        return None
    ti = payload.get("tool_input") or {}
    cmd = ti.get("command") or ti.get("cmd") or ti.get("CommandLine") or ""
    if not isinstance(cmd, str):
        return None
    if not cmd or len(cmd) > 20000 or _ALLOW_RE.search(cmd):   # 超長指令直接放行（正規式回溯風險；fail-open）
        return None
    outer, inners = _parts(cmd)
    for t in [outer] + inners + [_strip(i) for i in inners]:   # R1／R2：外層與內層各看一遍
        for seg in _SEG.split(t):                              # 以 ; && || 換行切段：管線 tail 只算接在 council.py 同一段的
            if _runs_council(seg) and not _NOT_DISPATCH.search(seg):
                if _DETACH.search(seg) or _AMP.search(_PS_CALL.sub("", seg)):
                    return MSG_NEST
                if _PIPE_TAIL.search(seg):
                    return MSG_TAIL
    blob = chr(10).join([outer] + inners)                       # R3／R4：迴圈在外層、判斷條件可能在內層字串
    loops = _LOOPS.findall(blob) or ([blob] if _LOOP.search(blob) else [])   # 逐個迴圈看（到 done 為止）；沒有 done 的（PowerShell）看整段
    for lp in loops:
        lp = lp + chr(10) + chr(10).join(inners)           # 迴圈條件常寫在 bash -c／powershell -Command 的字串裡
        if _SLEEP.search(lp) and _ARMNAME.search(lp) and "wait_council.py" not in lp:
            if _PROCLIST.search(lp):
                return MSG_PROC
            if not _BOUND.search(lp):
                return MSG_LOOP
    return None


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        reason = decide(payload)
        if not reason:
            return 0
        sys.stdout.buffer.write(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                                    "permissionDecisionReason": reason}}, ensure_ascii=False).encode("utf-8"))
        return 0
    except Exception:
        return 0  # fail-safe：hook 壞掉只是回到沒有守門


if __name__ == "__main__":
    sys.exit(main())
