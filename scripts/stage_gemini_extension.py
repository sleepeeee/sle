"""Stage the SLE package for Antigravity (AGY): package the committed Git tree.

AGY reads the root hooks.json; source hooks/hooks.json stays the empty placeholder.
(File name kept for deploy scripts; the Gemini CLI host was retired 2026-12-10.)
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent

JUNK_DIRS = (".claude", ".vscode", ".codex", ".agents", ".playwright-mcp", ".rsx", ".sle", "__pycache__", ".git")


def excluded(name: str) -> bool:
    name = name.lower()
    return (name in JUNK_DIRS or name in (".env", "backup", "backups")
            or name.startswith((".env.", ".sle.bak-")) or name.endswith((".pyc", ".bak", ".backup", ".old", ".orig", "~")))


def stage(destination: Path, source: Path | None = None) -> Path:
    source = (PLUGIN_ROOT if source is None else source).resolve()
    resolved = destination.resolve()
    if any(root == resolved or root in resolved.parents for root in (PLUGIN_ROOT, source)):
        raise ValueError("destination must be outside the plugin source")
    if destination.exists():
        raise FileExistsError(destination)
    # 只取提交內容，不跟隨工作樹連結，也不複製未提交的本機設定。
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["git", "archive", "--format=tar", "HEAD"], cwd=source, stdout=archive, check=True)
        archive.seek(0)
        destination.mkdir(parents=True)
        with tarfile.open(fileobj=archive) as tree:
            for entry in tree:
                path = Path(entry.name)
                if path.anchor or ".." in path.parts or not (entry.isfile() or entry.isdir()):
                    raise ValueError(f"不安全的發布路徑：{entry.name}")
                if entry.isdir() or any(excluded(part) for part in path.parts):
                    continue
                target = destination / path
                target.parent.mkdir(parents=True, exist_ok=True)
                with tree.extractfile(entry) as src, target.open("xb") as out:
                    shutil.copyfileobj(src, out)
                target.chmod(entry.mode & 0o755)
    return resolved


def self_check() -> None:
    with tempfile.TemporaryDirectory() as raw_temp:
        temp = Path(raw_temp)
        destination = temp / "sle-agy"
        staged = stage(destination)
        for rel in ("hooks.json", "skills/explore/SKILL.md", "hooks/hooks.json"):
            assert (staged / rel).read_bytes() == subprocess.check_output(
                ["git", "show", f"HEAD:{rel}"], cwd=PLUGIN_ROOT)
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
            if junk == ".git":
                continue
            (fake_src / junk).mkdir()
            (fake_src / junk / "leftover.txt").write_text("session residue", encoding="utf-8")
        for junk in (".env", "scripts/.env.local", "scripts/test.bak", "scripts/file~"):
            (fake_src / junk).write_text("fixture", encoding="utf-8")
        for args in (["init", "-q"], ["add", "-f", "."],
                     ["-c", "user.name=test", "-c", "user.email=test@example.invalid",
                      "commit", "-qm", "fixture", "--no-verify", "--no-gpg-sign"]):
            subprocess.run(["git", *args], cwd=fake_src, check=True)
        (fake_src / "scripts/local.txt").write_text("fixture", encoding="utf-8")
        (fake_src / "hooks.json").write_text("dirty", encoding="utf-8")
        fake_staged = stage(temp / "fake-staged", source=fake_src)
        assert not (fake_staged / ".env").exists() and not (fake_staged / "scripts").exists()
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
