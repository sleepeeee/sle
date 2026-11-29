"""Block agent-side writes to the qualification records directory (Claude Code only).

``~/.sle/qualification/`` holds the two records that ``check_goal_ledger.py contract-check`` reads to
judge the receiver-support and authorization dimensions. Their whole value is that the agent does not
write them: support records come from ``scripts/qualification_records.py`` (which only writes after the
host's L1 and L2 actually pass), authorization records are hand-signed by the user. This guard keeps
the host's own write tools out of that directory.

Honest limits (do not over-claim this in docs):

* It guards tool-call payloads only. A shell redirect (``echo ... > ~/.sle/...``) is not a Write/Edit
  tool call and is not blocked here; the real anchor is that ``record_support`` refuses to write when
  L1/L2 fail, not this hook.
* ``QUAL_ROOT`` is duplicated from ``scripts/qualification_records.py`` on purpose — importing that
  module here would spawn git at hook start-up (5s hook budget). ``hooks/test_qualification_guard.py``
  asserts the two copies agree, so drift fails a test instead of silently opening the directory.

Host coverage mirrors ``pre_tool_use_notes_guard.py``: registered in ``claude-codex-hooks.json``, so
Claude Code is the only measured host. Codex points at the same file and is expected to load it, but
that has never been measured; AGY/Gemini read their own manifests and deliberately do not list it.
"""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any

# 與 scripts/qualification_records.py 的 QUAL_ROOT 同數；動一邊必須連另一邊一起動（測試會擋住不同步）。
QUAL_ROOT = os.path.join(os.path.expanduser("~"), ".sle", "qualification")
_WRITE_TOOLS = {"write", "edit", "multiedit", "apply_patch", "write_file", "create_file",
                "edit_file", "replace", "search_replace", "str_replace_editor"}
_PATH_KEYS = ("file_path", "path", "target_file", "targetFile", "filename")
# 像 apply_patch 這類工具的路徑在 patch 本文裡：照它的語法把目標抓出來（含 Move to 的目的地），
# 抓不到目標時才退成「本文提到就警告」。
_PATCHISH = ("apply_patch", "patch")
_PATCH_TARGET = re.compile(r"^\s*\*\*\*\s*(?:(?:Add|Update|Delete) File|Move to)\s*:\s*(.+?)\s*$",
                           re.MULTILINE | re.IGNORECASE)


def _warn(message: str) -> None:
    print(f"[sle-qualification-guard] WARNING: {message}", file=sys.stderr)


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p.replace("\\", "/"))).replace("\\", "/")


def _under_qualification(raw: str) -> bool:
    """這條路徑寫的是不是受保護目錄裡的檔（是→要擋）。

    未解析與已解析兩種形態都比，任一落在目錄下就擋。只比 abspath/normpath 會被 symlink 繞過：
    在目錄旁邊放一個指向它的連結、用連結路徑寫檔，守門看到的是「外面的路徑」而放行，
    讀取端（用 resolve() 認落點）卻把那份檔當成受保護目錄裡的紀錄——那座 hook 就變成裝飾
    （2026-11-29 第 3 輪網頁席 M-6，本機用目錄 symlink 實測可重現）。
    """
    if not raw or "\x00" in raw:
        return False
    raw_path = os.path.expanduser(raw.strip().strip('"\''))
    roots = {_norm(QUAL_ROOT), _norm(os.path.realpath(QUAL_ROOT))}
    for cand in (raw_path, os.path.realpath(raw_path)):
        target = _norm(os.path.abspath(cand))
        if any(target == r or target.startswith(r + "/") for r in roots):
            return True
    return False


def evaluate(payload: dict[str, Any]) -> str | None:
    """Return a deny reason, or ``None`` when the tool call is allowed."""

    tool = str(payload.get("tool_name") or "").strip()
    if tool.lower() not in _WRITE_TOOLS:
        return None  # 讀取一律放行：判定本來就靠讀
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    hit = None
    for key in _PATH_KEYS:
        raw = tool_input.get(key)
        if isinstance(raw, str) and _under_qualification(raw):
            hit = raw
            break
    if hit is None and any(k in tool.lower() for k in _PATCHISH):
        # patch 類工具的路徑在本文裡（*** Update File: ...），沒有獨立的 path 參數可查。
        # 先照語法把目標路徑抓出來走同一條正規化（大小寫、`..`、多餘分隔符都折疊後才比得準），
        # 這比子串比對嚴：`~/.SLE/../SLE/qualification` 那種寫法子串掃不到，正規化掃得到。
        body = ""
        for v in tool_input.values():
            if isinstance(v, str):
                body += v + "\n"
        for cand in _PATCH_TARGET.findall(body):
            raw = cand.strip().strip('"\'')
            if _under_qualification(raw):
                hit = raw
                break
        if hit is None and ".sle" in body.casefold() and "qualification" in body.casefold():
            # 本文只是「提到」那個目錄（改文件、刪掉一舊行）不是要寫它：擋下來會把正常文件工作一起鎖死。
            # 保留可見度就夠——發一條警告，不 deny。真正的防線仍是「驗不過就寫不出來」。
            _warn("patch 本文提到 .sle/qualification，但目標路徑不在該目錄內；放行")
    if hit is None:
        return None
    return (
        f"拒絕寫入資格紀錄目錄 {QUAL_ROOT}（碰到的參數：{str(hit)[:120]}）。\n"
        "這兩類紀錄是資格四維的外部錨點，代理寫進去就等於自報資格：\n"
        "  · 支援紀錄 → 由產生者跑 `python -B scripts/qualification_records.py`（該宿主的 L1∧L2 真的過才寫得出來）\n"
        "  · 授權紀錄 → 由使用者本人手簽到 grants/ 下，代理只有讀權\n"
        "要查現況請讀該目錄下的檔（讀取不受限），或跑 `python -B scripts/check_goal_ledger.py contract-check --help`。"
    )


def _uses_decision_output(payload: dict[str, Any]) -> bool:
    return str(payload.get("hook_event_name", "")).lower() == "beforetool"


def _emit_deny(payload: dict[str, Any], reason: str) -> None:
    if _uses_decision_output(payload):
        print(json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False))
        return
    event = str(payload.get("hook_event_name") or "PreToolUse")
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": event,
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason,
                }
            },
            ensure_ascii=False,
        )
    )


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict):
            _warn("payload is not a JSON object; allowing")
            return 0
        reason = evaluate(payload)
        if reason:
            _emit_deny(payload, reason)
        return 0
    except Exception as exc:  # pragma: no cover - defensive hook boundary
        _warn(f"unexpected error ({exc}); allowing")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
