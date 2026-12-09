"""Self-check OpenSpec scaffold guard."""

from __future__ import annotations

import io
import json
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from openspec_scaffold_guard import evaluate, main


def _payload(
    root: Path,
    tool_name: str,
    relative_path: str,
    event: str = "PreToolUse",
) -> dict[str, object]:
    return {
        "hook_event_name": event,
        "tool_name": tool_name,
        "cwd": str(root),
        "tool_input": {"file_path": str(root / relative_path)},
    }


def _run(payload: object) -> tuple[str, str, int]:
    stdin = io.StringIO(json.dumps(payload))
    stdout = io.StringIO()
    stderr = io.StringIO()
    original = sys.stdin
    sys.stdin = stdin
    try:
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main()
    finally:
        sys.stdin = original
    return stdout.getvalue(), stderr.getvalue(), code


def self_check() -> None:
    with tempfile.TemporaryDirectory() as raw_root:
        root = Path(raw_root)
        active = root / "openspec" / "changes" / "demo"
        proposal = active / "proposal.md"
        assert evaluate(_payload(root, "Write", str(proposal.relative_to(root))))

        active.mkdir(parents=True)
        (active / ".openspec.yaml").write_text(
            "schema: spec-driven\ncreated: 2026-07-31\n",
            encoding="utf-8",
        )
        assert evaluate(_payload(root, "Write", str(proposal.relative_to(root)))) is None

        archive = root / "openspec" / "changes" / "archive" / "old" / "proposal.md"
        assert evaluate(_payload(root, "Edit", str(archive.relative_to(root)))) is None
        spec = root / "openspec" / "specs" / "new" / "spec.md"
        assert evaluate(_payload(root, "Write", str(spec.relative_to(root)))) is None

        read = _payload(root, "Read", str(proposal.relative_to(root)))
        assert evaluate(read) is None
        _, stderr, code = _run(read)
        assert code == 0 and not stderr

        patch_payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "apply_patch",
            "cwd": str(root),
            "tool_input": {
                "command": "*** Begin Patch\n*** Add File: openspec/changes/patch/proposal.md\n*** End Patch"
            },
        }
        assert evaluate(patch_payload)

        # AGY 的 matcher 含 write_file：巢狀 toolCall 的 write_file 同樣擋非法 change、放行合法 change
        def agy_write_file(rel: str) -> dict[str, object]:
            return {
                "common": {"workspacePaths": [str(root)]},
                "preToolHookArgs": {"toolCall": {"name": "write_file", "args": {"path": rel}}},
            }

        stdout, _, code = _run(agy_write_file("openspec/changes/bare/proposal.md"))
        assert code == 0 and json.loads(stdout)["decision"] == "deny"
        stdout, stderr, code = _run(agy_write_file("openspec/changes/demo/proposal.md"))
        assert code == 0 and not stdout and not stderr

        agy = {
            "common": {"workspacePaths": [str(root)]},
            "preToolHookArgs": {
                "toolCall": {
                    "name": "write_to_file",
                    "args": {"TargetFile": "openspec/changes/agy/proposal.md"},
                }
            },
        }
        reason = evaluate(agy)
        assert reason and "缺少 .openspec.yaml" in reason
        stdout, stderr, code = _run(agy)
        assert code == 0 and not stderr
        assert json.loads(stdout) == {"decision": "deny", "reason": reason}

        stdout, stderr, code = _run({"unexpected": True})
        assert code == 0 and not stdout and "allowing" in stderr


if __name__ == "__main__":
    self_check()
    print("openspec scaffold guard self-check: ok")
