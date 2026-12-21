"""在暫存副本驗證整批建包、重建與失敗保護。"""
import hashlib
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

base = Path(__file__).resolve().parents[1]
copy = Path(tempfile.mkdtemp(prefix="companions-test-"))
shutil.copytree(base / "source", copy / "source")
shutil.copy2(base / "build.py", copy)
out = copy / "exports"


def build() -> subprocess.CompletedProcess[bytes]:
    return subprocess.run([sys.executable, "build.py"], cwd=copy, capture_output=True)


def snapshot() -> dict[Path, bytes]:
    return {p: hashlib.sha256(p.read_bytes()).digest() for p in out.iterdir()}


for directory in (out, copy / "staging"):
    directory.mkdir()
    (directory / "keep.txt").write_bytes(b"keep")
for _ in range(2):
    build().check_returncode()
    rows = json.loads((out / "MANIFEST.json").read_bytes())
    hashes = snapshot()
    assert len(rows) == len(list(out.glob("*.zip"))) == 21
    assert all(hashes[out / r["file"]].hex() == r["sha256"] for r in rows)
    assert all((d / "keep.txt").read_bytes() == b"keep" for d in (out, copy / "staging"))

builder = runpy.run_path(str(copy / "build.py"))
work = copy / "retry"
batch = work / "exports"
work.mkdir()
builder["build"](work, batch)
rename = Path.rename
failure = OSError("模擬搬移清單失敗")
injected = False


def fail_once(src: Path, dest: Path) -> Path:
    global injected
    if src == batch / "MANIFEST.json" and not injected:
        injected = True
        assert (work / "previous/MANIFEST.json").is_file()
        assert len(list(out.glob("*.zip"))) == 21
        raise failure
    return rename(src, dest)


with patch.object(Path, "rename", fail_once):
    try:
        builder["publish"](batch, out)
    except OSError as exc:
        assert exc is failure
    else:
        raise AssertionError("發布應回報搬移失敗")
assert snapshot() == hashes
assert not any((work / "previous").iterdir())
assert len(list(batch.glob("*.zip"))) == 21

bad = copy / "source/productivity-toolkit/bad.md"
bad.write_bytes(b"[missing](missing.md)")
assert b"missing packaged reference" in build().stderr
assert snapshot() == hashes
assert (copy / "staging/keep.txt").read_bytes() == b"keep"
print("PASS", copy)
