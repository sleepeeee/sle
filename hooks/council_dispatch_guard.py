#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PreToolUse（Bash）hook：擋派 council 臂與等 council 臂的已知壞模式。

起因（2026-12-03，EXP-363 批 3 收尾後對話空轉約 45 分鐘）：
`nohup python council.py … &` 把臂二次背景化 → harness 的背景任務立刻「完成」、通知失去意義 →
主代理另寫輪詢等待器 → 等待條件比對全機行程名稱（把他線的 codex 算進來）、無逾時、報告交出後沒停掉 →
goal 評估器看到背景工作就延後評估。技能教訓第 b 條早就寫了「不要手寫 sleep 迴圈」，仍重犯，所以改成機械擋。

擋四種（只看真正的 shell 指令；heredoc 內容、引號內的字串不算）：
  R1 council.py 搭配 nohup／setsid／Start-Process／start /b／disown／結尾 `&`（二次背景化）
     → 正確：直接前景執行並設 run_in_background:true，臂結束時 harness 會通知；要等多個臂就各派一個。
  R2 council.py 的輸出接 `| tail`／`| head`（背景任務輸出檔會全程 0 bytes，看起來像掛了；見 council.md）
  R3 until／while＋sleep 的迴圈裡用 pgrep／ps／tasklist／Get-Process／Get-CimInstance 判斷 codex／gemini／council
     （全機行程名稱會把別的對話的臂算進來）→ 正確：`python <SLE 外掛>/scripts/wait_council.py --cwd <專案根> --since <派發前> --command <指令> --timeout <秒>`
  R4 until／while＋sleep 的迴圈提到 codex／gemini／council 且沒有任何逾時（timeout／SECONDS／deadline／seq 等）
放行標記：指令裡含 `council-guard:allow` 就放行（要寫理由；會被你自己看到，不是為了日常繞過）。

限制（不是安全邊界）：這是正規式檢查，擋「正常 agent 無意重犯」，擋不了刻意繞過、經由腳本檔間接執行、
或編碼過的指令；`bash -c "…"`／`powershell -Command "…"` 的字串內容會另外檢查一層。
fail-safe：任何例外一律放行（exit 0、無輸出）。不 spawn 子行程。
測試：python hooks/test_council_dispatch_guard.py（2026-12-09 自研究專案專案整合進 SLE，change sle-native-knowledge-index）
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ALLOW_MARK = "council-guard:allow"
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

MSG_NEST = ("[council 派發守門] 不要用 nohup／setsid／Start-Process／結尾 & 派 council。二次背景化會讓 harness 的背景任務立刻「完成」，"
            "之後只能自己寫輪詢等待器（2026-12-03 事故）。正確：把 council.py 當前景指令直接下，工具參數設 run_in_background:true；"
            "臂結束時 harness 會通知你，輸出用 `> 檔 2> 檔` 導向即可。要等的話用 `python <SLE 外掛>/scripts/wait_council.py --cwd <專案根> --since <派發前> --command <指令> --timeout <秒>`。"
            f"真要例外，在指令裡加註解 `# {ALLOW_MARK}: <理由>`（理由不可空白）。")
MSG_TAIL = ("[council 派發守門] council.py 的輸出不要接 `| tail`／`| head`：背景任務輸出檔會全程 0 bytes，看起來像掛了（council.md 第一節）。"
            "改用 `> 檔 2> 檔` 導向，要看進度用 `tail -f <cwd>/.rsx/run/council/live.<arm>.log`。")
MSG_PROC = ("[council 等待守門] 不要用全機行程名稱（pgrep／ps／Get-Process／Get-CimInstance）判斷 codex／gemini／council 臂是否結束：別的對話的臂也會被算進來，"
            "你的等待會被他線卡住（2026-12-03 事故）。改用 `python <SLE 外掛>/scripts/wait_council.py --cwd <專案根> --since <派發前> --command <指令> --timeout <秒>`"
            "（只認本對話標記）；只想知道他線有沒有臂在跑用 `--foreign`。")
MSG_LOOP = ("[council 等待守門] 手寫 until／while＋sleep 等 codex／gemini／council 且沒有逾時。這種迴圈忘了停會讓整個 goal 被評估器延後。"
            "改用 `python C:/sle/scripts/wait_council.py … --timeout <秒>`；或直接把臂當 run_in_background 前景任務，結束時 harness 會通知。")


# 訊息裡的等待器路徑指向本外掛自己的 scripts/（原本在研究專案專案寫死 C:/sle）
_WAIT = (Path(__file__).resolve().parents[1] / "scripts" / "wait_council.py").as_posix()
MSG_NEST, MSG_PROC, MSG_LOOP = (m.replace("<SLE 外掛>/scripts/wait_council.py", _WAIT).replace("C:/sle/scripts/wait_council.py", _WAIT) for m in (MSG_NEST, MSG_PROC, MSG_LOOP))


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
    cmd = (payload.get("tool_input") or {}).get("command") or ""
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
