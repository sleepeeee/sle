#!/usr/bin/env python3
"""離線回歸：cl.sh 遇到「CLI exit 1 但 JSON 可正常解析」必須記成失敗，且保留真實退出碼。
不呼叫真的 claude：用假的 claude 腳本放在 PATH 最前面。"""
import json
import os
import sys
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Windows 上 PATH 裡的 bash 可能是 WSL（路徑與反斜線規則不同）；cl.sh 實際用 Git Bash 跑，所以測試也指定它
_GIT_BASH = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git" / "bin" / "bash.exe"
BASH = str(_GIT_BASH) if _GIT_BASH.exists() else "bash"
OK_JSON = json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 2, "result": "ok"})


def run(fake_exit, fake_stdout):
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        fake = d / "claude"
        fake.write_text("#!/bin/bash\ncat <<'EOF'\n%s\nEOF\nexit %d\n" % (fake_stdout, fake_exit), encoding="utf-8", newline="\n")
        fake.chmod(0o755)
        out = d / "out.json"
        env = dict(os.environ, PATH=str(d) + os.pathsep + os.environ["PATH"], PYTHON=sys.executable)
        p = subprocess.run([BASH, (HERE / "cl.sh").as_posix(), "plugin-dir", "haiku", "1", out.as_posix(), "hi"],
                           env=env, capture_output=True, text=True, timeout=60)
        st = json.loads((Path(str(out) + ".status.json")).read_text(encoding="utf-8"))
        return p.returncode, st


def main():
    rc, st = run(0, OK_JSON)
    assert rc == 0 and st["ok"] and st["cli_exit"] == 0, (rc, st)
    rc, st = run(1, OK_JSON)   # 舊版 cl.sh 會漏掉的情況
    assert rc != 0, "CLI exit 1 但 JSON 正常，整體必須失敗"
    assert st["cli_exit"] == 1 and st["parse_ok"] is True and st["is_error"] is False and not st["ok"], st
    rc, st = run(0, json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": "limit"}))
    assert rc != 0 and st["is_error"] is True and st["cli_exit"] == 0, (rc, st)
    rc, st = run(0, "garbage")
    assert rc != 0 and st["parse_ok"] is False, (rc, st)
    print("test_cl_status OK（4 案例）")


if __name__ == "__main__":
    main()
