"""Block high-level writes into OpenSpec changes that lack CLI metadata.

The guard is deliberately narrow: shell commands remain outside its scope, while
Write/Edit-style tools must operate on a change created by ``openspec new``.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

_PATH_KEYS = (
    "file_path",
    "path",
    "target_file",
    "targetFile",
    "TargetFile",
    "filename",
)
_PATCH_PATH_RE = re.compile(
    r"^\*\*\*\s+(?:Add|Update|Delete)\s+File:\s*(.+?)\s*$", re.MULTILINE
)
_CHANGE_RE = re.compile(
    r"(?:^|[\\/])openspec[\\/]changes[\\/]([^\\/]+)(?:[\\/](.*))?$",
    re.IGNORECASE,
)
_WRITE_TOOLS = {
    "write",
    "edit",
    "multiedit",
    "apply_patch",
    "write_file",
    "write_to_file",
    "replace",
    "replace_file_content",
    "multi_replace_file_content",
}
_READ_TOOLS = {
    "read",
    "read_file",
    "grep",
    "grep_search",
    "glob",
    "list",
    "list_directory",
    "search",
    "search_code",
    "search_graph",
    "trace_path",
}


def _warn(message: str) -> None:
    print(f"[sle-openspec-guard] WARNING: {message}", file=sys.stderr)


def _tool_input(payload: dict[str, Any]) -> dict[str, Any]:
    value = payload.get("tool_input")
    if isinstance(value, dict):
        return value
    value = _agy_tool_call(payload).get("args")
    return value if isinstance(value, dict) else {}


def _tool_name(payload: dict[str, Any]) -> str:
    value = payload.get("tool_name")
    if value is None:
        value = _agy_tool_call(payload).get("name", "")
    return str(value).strip()


def _agy_tool_call(payload: dict[str, Any]) -> dict[str, Any]:
    """Return Antigravity's nested tool call, accepting protobuf JSON casing."""

    candidates = [payload.get("toolCall"), payload.get("tool_call")]
    for key in ("preToolHookArgs", "pre_tool_hook_args"):
        hook_args = payload.get(key)
        if isinstance(hook_args, dict):
            candidates.extend((hook_args.get("toolCall"), hook_args.get("tool_call")))
    return next((value for value in candidates if isinstance(value, dict)), {})


def _is_write_tool(payload: dict[str, Any]) -> bool:
    return _tool_name(payload).lower() in _WRITE_TOOLS


def _candidate_paths(payload: dict[str, Any]) -> list[str]:
    tool_input = _tool_input(payload)
    paths: list[str] = []
    for key in _PATH_KEYS:
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            paths.append(value.strip())

    command = tool_input.get("command")
    if isinstance(command, str):
        paths.extend(match.group(1).strip() for match in _PATCH_PATH_RE.finditer(command))
    return paths


def _resolve_path(raw_path: str, payload: dict[str, Any]) -> Path | None:
    cleaned = raw_path.strip().strip('"\'')
    if not cleaned or "\x00" in cleaned:
        return None
    candidate = Path(cleaned)
    if not candidate.is_absolute():
        common = payload.get("common")
        common = common if isinstance(common, dict) else {}
        workspace_paths = common.get("workspacePaths") or common.get("workspace_paths") or []
        workspace_root = workspace_paths[0] if isinstance(workspace_paths, list) and workspace_paths else ""
        base = (
            payload.get("cwd")
            or workspace_root
            or os.environ.get("GEMINI_PROJECT_DIR")
            or os.getcwd()
        )
        candidate = Path(str(base)) / candidate
    try:
        return candidate.resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _change_metadata(path: Path) -> tuple[Path, str] | None:
    match = _CHANGE_RE.search(str(path))
    if not match or not match.group(2):
        return None
    artifact = match.group(2).replace("/", "\\")
    change_dir = path
    for _ in artifact.split("\\"):
        change_dir = change_dir.parent
    return change_dir, match.group(1).lower()


def evaluate(payload: dict[str, Any]) -> str | None:
    """Return a deny reason, or ``None`` when the tool call is allowed."""

    if not _is_write_tool(payload):
        tool_name = _tool_name(payload).lower()
        if tool_name not in _READ_TOOLS:
            _warn(f"unknown or non-write tool {tool_name or '<missing>'!r}; allowing")
        return None

    paths = _candidate_paths(payload)
    if not paths:
        # ponytail: path extraction is intentionally fail-open; shell policy is a
        # separate layer and this hook must not block unrelated file writes.
        _warn(f"cannot extract a target path for {_tool_name(payload)!r}; allowing")
        return None

    for raw_path in paths:
        path = _resolve_path(raw_path, payload)
        if path is None:
            _warn(f"cannot resolve target path {raw_path!r}; allowing")
            continue
        change_info = _change_metadata(path)
        if change_info is None:
            continue
        change_dir, change_name = change_info
        if change_name == "archive":
            continue
        metadata = change_dir / ".openspec.yaml"
        if metadata.is_file():
            continue
        return (
            f"拒絕寫入 OpenSpec active change：{change_dir} 缺少 .openspec.yaml。"
            "請先執行 `openspec new change \"<name>\"`，再寫入 proposal/design/spec/tasks。"
        )
    return None


def _uses_decision_output(payload: dict[str, Any]) -> bool:
    event = str(payload.get("hook_event_name", "")).lower()
    return (
        event == "beforetool"
        or bool(_agy_tool_call(payload))
        or _tool_name(payload).lower()
        in {
            "write_file",
            "write_to_file",
            "replace",
            "replace_file_content",
            "multi_replace_file_content",
        }
    )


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
        raw = sys.stdin.read()
        payload = json.loads(raw)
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
