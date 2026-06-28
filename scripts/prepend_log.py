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
    """把 new_content prepend 到 log_path 開頭；不存在則建檔 + header。"""
    new_content = new_content.rstrip() + "\n"

    if not log_path.exists():
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(HEADER + "\n" + new_content + "\n", encoding="utf-8")
        return

    text = log_path.read_text(encoding="utf-8")
    # 分離 header（首行）與 body
    first_nl = text.find("\n")
    if first_nl == -1:
        header_line, body = text, ""
    else:
        header_line, body = text[:first_nl], text[first_nl + 1 :]

    log_path.write_text(
        header_line + "\n\n" + new_content + "\n" + body.lstrip("\n"),
        encoding="utf-8",
    )


def _self_check() -> int:
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        log = Path(td) / "log.md"

        # 1) 不存在自動建 + header
        prepend(log, "## 2026-06-29 test-1\n- a")
        text = log.read_text(encoding="utf-8")
        assert HEADER in text, "header 缺失"
        assert "## 2026-06-29 test-1" in text, "新段缺失"

        # 2) 既有檔 prepend 不丟尾
        prepend(log, "## 2026-06-29 test-2\n- b")
        text = log.read_text(encoding="utf-8")
        assert "## 2026-06-29 test-2" in text, "新段缺失"
        assert "## 2026-06-29 test-1" in text, "舊段被丟"
        # 順序：test-2 在 test-1 之前
        assert text.find("test-2") < text.find("test-1"), "順序錯：新應在上"

        # 3) 多次 prepend 全保留
        for i in range(3, 6):
            prepend(log, f"## 2026-06-29 test-{i}\n- entry")
        text = log.read_text(encoding="utf-8")
        for i in range(1, 6):
            assert f"test-{i}" in text, f"test-{i} 不見了"

        # 4) 空 input 不接受
        try:
            prepend(log, "")
        except Exception:
            pass  # 空 input 應該被 main() 攔；prepend() 本身容忍

    print("prepend_log.py self-check OK")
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
