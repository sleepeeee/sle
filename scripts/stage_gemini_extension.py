"""Stage a Gemini-specific SLE package without cross-host hook events."""

from __future__ import annotations

import argparse
import shutil
import tempfile
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent


def stage(destination: Path) -> Path:
    destination = destination.resolve()
    if destination == PLUGIN_ROOT or PLUGIN_ROOT in destination.parents:
        raise ValueError("destination must be outside the plugin source")
    if destination.exists():
        raise FileExistsError(destination)
    shutil.copytree(
        PLUGIN_ROOT,
        destination,
        ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"),
    )
    shutil.copy2(
        PLUGIN_ROOT / "hooks" / "gemini-hooks.json",
        destination / "hooks" / "hooks.json",
    )
    return destination


def self_check() -> None:
    with tempfile.TemporaryDirectory() as raw_temp:
        destination = Path(raw_temp) / "sle-gemini"
        staged = stage(destination)
        assert (staged / "gemini-extension.json").is_file()
        assert (staged / "skills" / "explore" / "SKILL.md").is_file()
        assert (staged / "hooks" / "hooks.json").read_bytes() == (
            PLUGIN_ROOT / "hooks" / "gemini-hooks.json"
        ).read_bytes()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("destination", nargs="?", type=Path)
    parser.add_argument("--self-check", action="store_true")
    args = parser.parse_args()
    if args.self_check:
        self_check()
        print("stage_gemini_extension.py self-check: ok")
        return 0
    if args.destination is None:
        parser.error("destination is required unless --self-check is used")
    print(stage(args.destination))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
