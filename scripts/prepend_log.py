#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""prepend_log.py — 把 stdin 內容 prepend 到 .rsx/notes/log.md 開頭。

Why：AI 主代理直接 Read 整 log.md 再寫回有 context truncate 上限（~3200 行）、
大 log.md 反寫會 silent 抹除尾部歷史（cap-latest-md-zone-b review v2 gemini C-1）。
本腳本在 Python 層做檔案 IO、不經 LLM context、不受 truncate 限制。

用法：
    echo "## 2026-06-29 my-change\\n- 已完成：..." | python prepend_log.py .rsx/notes/log.md

    或 heredoc：
    cat <<'EOF' | python prepend_log.py .rsx/notes/log.md
    ## 2026-06-29 my-change
    - 已完成：...
    EOF

    self-check：
    python prepend_log.py --self-check
"""
from __future__ import annotations

import sys
from pathlib import Path

HEADER = "# sle 工作日誌（最新在最上、按需 grep、不主動載入）\n"


def prepend(log_path: Path, new_content: str) -> None:
    """在標準 header 後插入新段，原正文 bytes 完整保留；非標準首段不切掉。"""
    original = log_path.read_bytes() if log_path.exists() else b""
    original.decode("utf-8")  # 無效 UTF-8 必須在寫入前報錯，不能修壞原檔。
    first_line, separator, body = original.partition(b"\n")
    newline = b"\r\n" if separator and first_line.endswith(b"\r") else b"\n"
    header = HEADER.rstrip("\n").encode("utf-8")
    if first_line.removesuffix(b"\r") != header:
        body = original  # 非標準 header：原首段也屬於歷史，不可切掉。
    entry = new_content.rstrip().replace("\r\n", "\n").replace("\r", "\n")
    entry_bytes = entry.encode("utf-8").replace(b"\n", newline)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_bytes(header + newline * 2 + entry_bytes + newline * 2 + body)


def _self_check() -> int:
    import io
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        log = Path(td) / "log.md"
        header = HEADER.rstrip("\n").encode("utf-8")

        # 新檔固定 LF，中文與多次插入的原始歷史均保留。
        prepend(log, "## 2026-06-29 test-1\n- 中文內容")
        assert log.read_bytes() == header + "\n\n## 2026-06-29 test-1\n- 中文內容\n\n".encode("utf-8")
        for i in range(2, 6):
            before = log.read_bytes()
            prepend(log, f"## 2026-06-29 test-{i}\n- entry")
            expected = header + f"\n\n## 2026-06-29 test-{i}\n- entry\n\n".encode("utf-8") + before.partition(b"\n")[2]
            assert log.read_bytes() == expected, "多次 prepend 遺失或改寫原正文"

        # LF／CRLF／混合正文：只依 header 行結尾格式化新增段落。
        entry = "## 新段落🙂\r\n- 第一行\r- 第二行\n"
        for name, newline, body in (
            ("lf", b"\n", "\n## 舊段落\n- 保留尾部\n".encode("utf-8")),
            ("crlf", b"\r\n", "\r\n## 舊段落\r\n- 保留尾部\r\n".encode("utf-8")),
            ("mixed", b"\r\n", "\n## 舊段落\r\n- 混合\n- 單獨CR\r尾部".encode("utf-8")),
        ):
            fixture = Path(td) / f"{name}.md"
            fixture.write_bytes(header + newline + body)
            prepend(fixture, entry)
            normalized = "## 新段落🙂\n- 第一行\n- 第二行".encode("utf-8").replace(b"\n", newline)
            assert fixture.read_bytes() == header + newline * 2 + normalized + newline * 2 + body, name

        # 非標準首行完整保留；標準 header 的文字前綴不算精確匹配。
        for name, body in (
            ("nonstandard", b"## first-section\r\n- some content\n"),
            ("header-prefix", header + b" extra\n- old content\n"),
        ):
            fixture = Path(td) / f"{name}.md"
            fixture.write_bytes(body)
            prepend(fixture, "## new-section\n- new content")
            newline = b"\r\n" if body.partition(b"\n")[0].endswith(b"\r") else b"\n"
            expected_entry = b"## new-section" + newline + b"- new content"
            assert fixture.read_bytes() == header + newline * 2 + expected_entry + newline * 2 + body, name

        # 超過 LLM 讀取上限的正文，連末尾無換行標記也必須逐 byte 保留。
        large_body = ("\n" + "歷史記錄\r\n" * 4205 + "尾部哨兵🙂").encode("utf-8")
        large = Path(td) / "large.md"
        large.write_bytes(header + b"\n" + large_body)
        prepend(large, "## newest")
        assert large.read_bytes() == header + b"\n\n## newest\n\n" + large_body

        # 無效 UTF-8 不得覆寫原檔。
        invalid = Path(td) / "invalid.md"
        invalid_bytes = header + b"\n\xff\xfe\n"
        invalid.write_bytes(invalid_bytes)
        before_mtime = invalid.stat().st_mtime_ns
        try:
            prepend(invalid, "## newest")
        except UnicodeDecodeError:
            pass
        else:
            raise AssertionError("無效 UTF-8 應拒絕寫入")
        assert invalid.read_bytes() == invalid_bytes
        assert invalid.stat().st_mtime_ns == before_mtime

        # 空 stdin 由真正 main 入口拒絕；既有檔不寫、新檔不建立。
        original_stdin = sys.stdin
        try:
            for target in (log, Path(td) / "missing.md"):
                before = target.read_bytes() if target.exists() else None
                before_mtime = target.stat().st_mtime_ns if target.exists() else None
                for empty in ("", " \n\t"):
                    sys.stdin = io.StringIO(empty)
                    assert main([str(target)]) == 2, "空 stdin 應 rc=2"
                    assert (target.read_bytes() if target.exists() else None) == before
                    assert (target.stat().st_mtime_ns if target.exists() else None) == before_mtime
        finally:
            sys.stdin = original_stdin

    print("prepend_log.py self-check OK（原始 bytes／換行／大檔／UTF-8／空輸入）")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if args and args[0] == "--self-check":
        return _self_check()
    if len(args) != 1:
        print("Usage: prepend_log.py <log-file>  (content via stdin)", file=sys.stderr)
        print("       prepend_log.py --self-check", file=sys.stderr)
        return 2

    new_content = sys.stdin.read()
    if not new_content.strip():
        print("ERROR: empty stdin、不寫", file=sys.stderr)
        return 2

    log_path = Path(args[0])
    prepend(log_path, new_content)
    print(f"prepended to {log_path} ({len(new_content)} chars)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
