"""建立只含檔案中繼資料的唯一漂移清單。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import uuid


_NAME = re.compile(r"drift-inventory-[0-9a-f]{32}\.jsonl")
_TYPES = {"directory", "file", "link", "reparse", "other"}
MAX_METADATA_BYTES = 128 * 1024 * 1024


def _link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _directory(path: Path) -> None:
    info = path.lstat()
    if _link(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"清單目錄不是實體目錄：{path}")


def build(project: Path, protected: set[Path]) -> Path:
    """保持全量 metadata。對已登記的他席原稿代換檔名，保留所在目錄、副檔名及唯一 ID。"""
    project = project.absolute()
    root = project / ".rsx"
    output = root / "run" / "review"
    for p in (project, root):
        _directory(p)
    for p in (output.parent, output):
        p.mkdir(exist_ok=True)
        _directory(p)

    def fail(error: OSError) -> None:
        raise error

    def redact(path: Path) -> str:
        if path not in protected:
            return str(path)
        label = hashlib.sha256(os.fsencode(path)).hexdigest()[:20]
        return str(path.with_name(f"[盲審保護]_{label}{path.suffix}"))

    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=output, prefix=".inventory-", encoding="utf-8", newline="\n", delete=False) as stream:
            temp_path = Path(stream.name)
            for directory, dirs, files in os.walk(root, onerror=fail, followlinks=False):
                for name in dirs + files:
                    path = Path(directory) / name
                    if path == temp_path:
                        continue
                    info = path.lstat()
                    if _link(info):
                        kind = "link" if stat.S_ISLNK(info.st_mode) else "reparse"
                        if name in dirs:
                            dirs.remove(name)
                    else:
                        kind = "directory" if stat.S_ISDIR(info.st_mode) else "file" if stat.S_ISREG(info.st_mode) else "other"
                    row = {"path": redact(path), "type": kind, "bytes": info.st_size, "mtime_ns": info.st_mtime_ns}
                    if kind in ("link", "reparse"):
                        try:
                            target = Path(os.readlink(path))
                            absolute = Path(os.path.abspath(path.parent / target))
                            row["target"] = redact(absolute) if absolute in protected else str(target)
                        except OSError:
                            if kind == "link":
                                raise
                            row["target_error"] = "無法讀取目標"
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        target = output / f"drift-inventory-{uuid.uuid4().hex}.jsonl"
        os.link(temp_path, target)
        return target
    finally:
        if temp_path is not None:
            temp_path.unlink()


def is_inventory(path: Path) -> bool:
    return bool(_NAME.fullmatch(path.name) and path.parent.name == "review" and path.parent.parent.name == "run"
                and path.parent.parent.parent.name == ".rsx")


def read_metadata(path: Path, data: bytes | None = None) -> str:
    """大型清單和一般證據分開限額，完整驗證每列，內容仍須做曝光比對。
    `data`＝已驗證的封存位元組：給了就只拿 `path` 當邏輯來源（歸屬檢查），不再 stat／讀它。"""
    if not is_inventory(path):
        raise ValueError(f"清單檔位置或檔名不合：{path}")
    root = path.parent.parent.parent
    if root.name != ".rsx" or (len(data) if data is not None else path.stat().st_size) > MAX_METADATA_BYTES:
        raise ValueError(f"清單範圍或大小不合：{path}")
    text = path.read_text(encoding="utf-8") if data is None else data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    rows = text.removesuffix("\n").split("\n") if text else []
    if not rows:
        raise ValueError("機械清單無資料")
    for i, line in enumerate(rows, 1):
        row = json.loads(line)
        name = row.get("path") if isinstance(row, dict) else None
        if (not isinstance(name, str) or root not in Path(name).parents or ".." in Path(name).parts
                or not isinstance(row.get("type"), str) or row["type"] not in _TYPES or type(row.get("bytes")) is not int
                or type(row.get("mtime_ns")) is not int or row.keys() - {"path", "type", "bytes", "mtime_ns", "target", "target_error"}
                or any(k in row and not isinstance(row[k], str) for k in ("target", "target_error"))):
            raise ValueError(f"清單第 {i} 列不是合法 .rsx 中繼資料：{path}")
    return text


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cwd", type=Path, required=True)
    args = parser.parse_args()
    print(build(args.cwd, set()))
