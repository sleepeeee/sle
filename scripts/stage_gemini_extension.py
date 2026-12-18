"""Stage the SLE package for Antigravity (AGY): copy the source tree minus local residue.

AGY reads the root hooks.json; source hooks/hooks.json stays the empty placeholder.
(File name kept for deploy scripts; the Gemini CLI host was retired 2026-12-10.)
"""

from __future__ import annotations

import argparse
import shutil
import tempfile
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent

# 分發包不得夾帶的本機殘留（SLE-143）：這些目錄只被 .gitignore 擋住，不會自己從源碼
# 目錄消失，照單全收就會把 session 排程與 worktree 快照一起部署到宿主上。
# ignore_patterns 比的是路徑段的完整名稱，所以 ".claude" 不會連 ".claude-plugin"
# 一起擋掉（後者是必要的 manifest 目錄）；self_check 用假源碼把這條鎖住。
PACKAGE_IGNORES = (
    ".git",
    "__pycache__",
    "*.pyc",
    ".claude",
    ".vscode",
    ".codex",
    ".agents",
    ".playwright-mcp",
    ".rsx",
    ".sle",
)


def stage(destination: Path, source: Path | None = None) -> Path:
    source = (PLUGIN_ROOT if source is None else source).resolve()
    destination = destination.resolve()
    if destination == PLUGIN_ROOT or PLUGIN_ROOT in destination.parents:
        raise ValueError("destination must be outside the plugin source")
    if destination.exists():
        raise FileExistsError(destination)
    shutil.copytree(
        source,
        destination,
        ignore=shutil.ignore_patterns(*PACKAGE_IGNORES),
    )
    return destination


JUNK_DIRS = (".claude", ".vscode", ".codex", ".agents", ".playwright-mcp", ".rsx", ".sle", "__pycache__")


def self_check() -> None:
    with tempfile.TemporaryDirectory() as raw_temp:
        temp = Path(raw_temp)
        destination = temp / "sle-agy"
        staged = stage(destination)
        assert (staged / "hooks.json").read_bytes() == (PLUGIN_ROOT / "hooks.json").read_bytes()
        assert (staged / "skills" / "explore" / "SKILL.md").is_file()
        assert (staged / "hooks" / "hooks.json").read_bytes() == (
            PLUGIN_ROOT / "hooks" / "hooks.json"
        ).read_bytes()
        # 真源碼這一輪確實存在 .claude/ 與 .vscode/，所以這幾條不是空轉；
        # 但源碼一旦被清乾淨它們就會變成恆真，所以下面另用假源碼做非空轉的檢查。
        for junk in JUNK_DIRS:
            assert not (staged / junk).exists(), f"分發包夾帶了本機殘留 {junk}（SLE-143）"
        assert not list(staged.rglob("*.pyc")), "不該帶編譯產物 .pyc"

        fake_src = temp / "fake-src"
        for keep in (".claude-plugin", ".codex-plugin", "hooks", "scripts", "skills"):
            (fake_src / keep).mkdir(parents=True)
        (fake_src / ".claude-plugin" / "plugin.json").write_text(
            '{"version": "0.0.0-test"}', encoding="utf-8"
        )
        (fake_src / ".codex-plugin" / "plugin.json").write_text(
            '{"version": "0.0.0-test"}', encoding="utf-8"
        )
        (fake_src / "hooks" / "hooks.json").write_text('{"hooks": {}}', encoding="utf-8")
        (fake_src / "hooks.json").write_text('{"agy": 1}', encoding="utf-8")
        for junk in JUNK_DIRS:
            (fake_src / junk).mkdir()
            (fake_src / junk / "leftover.txt").write_text("session residue", encoding="utf-8")
        fake_staged = stage(temp / "fake-staged", source=fake_src)
        assert (fake_staged / ".claude-plugin" / "plugin.json").is_file(), (
            ".claude-plugin 是必要 manifest 目錄，不能被 .claude 的 ignore 誤擋"
        )
        assert (fake_staged / ".codex-plugin" / "plugin.json").is_file(), (
            ".codex-plugin 與 .codex 只差一個後綴，同理不能被誤擋"
        )
        assert (fake_staged / "hooks" / "hooks.json").read_bytes() == (
            fake_src / "hooks" / "hooks.json"
        ).read_bytes()
        assert (fake_staged / "hooks.json").read_bytes() == b'{"agy": 1}'
        for junk in JUNK_DIRS:
            assert not (fake_staged / junk).exists(), (
                f"假源碼放了 {junk} 卻被帶進分發包，ignore 清單失效（SLE-143）"
            )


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
