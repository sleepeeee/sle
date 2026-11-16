"""Block whole-file Reads of oversized SLE notes files (Claude Code only).

The guarded set is exactly two classes, plus their archive copies:

* ``.rsx/notes/log*.md`` — the live monthly file ``log.md`` included (a glob that
  requires a ``-`` would never match it, which is the bug this guard exists for),
  plus ``log-YYYY-MM[-pN].md`` and ``notes/archive/log*.md``.
* ``.rsx/notes/backlog/<ID>.md`` — per-item detail files.

``status.md`` and ``BACKLOG.md`` are deliberately NOT guarded: the write-side budget
already caps them (a fully legal BACKLOG is ~90 KB), and blocking a file the writer
just approved would make the two gates contradict each other. Only ``Read`` is
inspected; ``Write``/``Edit`` are never blocked here. Partial reads (offset/limit)
are the intended escape hatch, so they pass.

Host coverage is honest: this guard is registered in ``claude-codex-hooks.json``.
Claude Code loads that file, so it is the only host with a green test. Codex points
its own manifest (``.codex-plugin/plugin.json`` → ``hooks``) at the *same* file, so
it is expected to load this guard too, but that has never been measured — do not
claim Codex coverage until someone runs the check in hooks/README.md. AGY and Gemini
read their own manifests (root ``hooks.json`` and ``hooks/gemini-hooks.json``),
which deliberately do not list this guard.
"""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any

# 與 scripts/sle_upgrade.py 的 DETAIL_MAX 同數；動一邊必須連另一邊一起動。
MAX_BYTES = 30_000
_READ_TOOLS = {"read", "read_file", "view_file"}
# 有這些參數代表取段讀，不是整檔讀 → 放行。
_RANGE_KEYS = ("offset", "limit", "start_line", "end_line", "startLine", "endLine", "pages")
_PATH_KEYS = ("file_path", "path", "target_file", "targetFile", "filename")

_GUARDED_RE = re.compile(
    r"(?:^|[/\\])\.rsx[/\\]notes[/\\](?:archive[/\\])?log[^/\\]*\.md$"
    r"|(?:^|[/\\])\.rsx[/\\]notes[/\\](?:archive[/\\])?backlog[/\\][^/\\]+\.md$",
    re.IGNORECASE,
)
# 明確不守衛的兩檔（寫入端已封頂）。測試用這個常數斷言兩側集合交集為空。
NOT_GUARDED = ("status.md", "BACKLOG.md")


def _warn(message: str) -> None:
    print(f"[sle-notes-guard] WARNING: {message}", file=sys.stderr)


def _tool_name(payload: dict[str, Any]) -> str:
    return str(payload.get("tool_name") or "").strip()


def _tool_input(payload: dict[str, Any]) -> dict[str, Any]:
    value = payload.get("tool_input")
    return value if isinstance(value, dict) else {}


def _candidate_paths(tool_input: dict[str, Any]) -> list[str]:
    out = []
    for key in _PATH_KEYS:
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            out.append(value.strip().strip('"\''))
    return out


def _is_partial_read(tool_input: dict[str, Any]) -> bool:
    return any(tool_input.get(key) not in (None, "", 0) for key in _RANGE_KEYS)


def evaluate(payload: dict[str, Any]) -> str | None:
    """Return a deny reason, or ``None`` when the tool call is allowed."""

    if _tool_name(payload).lower() not in _READ_TOOLS:
        return None  # 只守 Read；Write/Edit 一律放行
    tool_input = _tool_input(payload)
    if _is_partial_read(tool_input):
        return None
    for raw in _candidate_paths(tool_input):
        if not raw or "\x00" in raw or not _GUARDED_RE.search(raw):
            continue
        try:
            size = os.path.getsize(raw)
        except OSError:
            continue  # 讀不到的檔 Read 自己會報錯，不是本 guard 的範圍
        if size <= MAX_BYTES:
            continue
        parent = os.path.dirname(raw) or "."
        notes_dir = parent
        while os.path.basename(notes_dir).lower() in ("backlog", "archive"):
            notes_dir = os.path.dirname(notes_dir) or "."
        return (
            f"拒絕整檔讀取 {raw}（{size:,} bytes > {MAX_BYTES:,}）："
            "這類檔是越寫越長的流水帳，整檔讀會把整個 context 換成舊帳。改用：\n"
            f"  grep -rn --include=\"log*.md\" \"<關鍵字>\" \"{notes_dir}\"   # 包含歸檔月檔\n"
            "  或 Read 帶 offset/limit 取段（例：offset=1, limit=120）\n"
            "要整份翻閱請用 `python scripts/sle_upgrade.py --check-notes <專案根>` 先看清單。"
        )
    return None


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
