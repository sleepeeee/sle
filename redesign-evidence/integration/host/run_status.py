#!/usr/bin/env python3
"""分類一次 `claude -p` 實跑的結果：CLI 真實退出碼、輸出是否可解析、JSON 的 is_error、結束原因分開記。

用法：python run_status.py <cli_exit_code> <輸出檔>   （--output-format json 或 stream-json 皆可）
      python run_status.py --self-check

輸出一行 JSON 到 stdout，同時寫 <輸出檔>.status.json；整體 ok 才 exit 0。
規則：CLI 退出碼非 0 ＝失敗，即使輸出可以正常解析（這正是舊 cl.sh 漏掉的情況）。
"""
import json
import sys
from pathlib import Path


def _final_result(text):
    """回傳最後一個 result 物件；解析不到回 None。"""
    i = text.find("{")
    if i >= 0:
        try:
            d = json.loads(text[i:])
            if isinstance(d, dict) and d.get("type", "result") == "result":
                return d
        except ValueError:
            pass
    last = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("type") == "result":
                last = d
    return last


def classify(cli_exit, text):
    d = _final_result(text)
    st = {"cli_exit": cli_exit, "parse_ok": d is not None, "is_error": None, "stop": None, "num_turns": None}
    reasons = []
    if d is not None:
        st["is_error"] = d.get("is_error")
        st["stop"] = d.get("terminal_reason") or d.get("subtype")
        st["num_turns"] = d.get("num_turns")
    if cli_exit != 0:
        reasons.append(f"CLI 退出碼 {cli_exit}")
    if d is None:
        reasons.append("輸出解析不到 result")
    elif st["is_error"] is not False:
        reasons.append(f"JSON is_error={st['is_error']!r}")
    if d is not None and st["stop"] not in ("success", "completed"):
        reasons.append(f"結束原因 {st['stop']!r}")
    st["reasons"] = reasons
    st["ok"] = not reasons
    return st


def self_check():
    ok_json = json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 3, "result": "x"})
    err_json = json.dumps({"type": "result", "subtype": "success", "is_error": True, "num_turns": 1, "result": "limit"})
    stream_ok = '{"type":"system"}\n{"type":"assistant"}\n' + ok_json + "\n"
    cases = [
        ("全正常", 0, "Warning: stdin\n" + ok_json, True),
        ("串流正常", 0, stream_ok, True),
        ("CLI exit 1 但 JSON 可正常解析 → 必須記失敗", 1, ok_json, False),
        ("exit 0 但 is_error=true → 失敗", 0, err_json, False),
        ("exit 0 但輸出不可解析 → 失敗", 0, "not json", False),
        ("exit 0 但沒有 result → 失敗", 0, '{"type":"system"}', False),
        ("結束原因不是 success → 失敗", 0, json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": False}), False),
    ]
    for name, code, text, want in cases:
        st = classify(code, text)
        assert st["ok"] is want, (name, st)
        if code != 0:
            assert st["cli_exit"] == code and any("退出碼" in r for r in st["reasons"]), (name, st)
    # 分開記錄：exit 1 的案例 parse_ok 仍為 True、is_error 仍為 False，不被混成一個布林
    st = classify(1, ok_json)
    assert st["parse_ok"] is True and st["is_error"] is False and st["cli_exit"] == 1, st
    print("run_status self-check OK（%d 案例）" % len(cases))


def main():
    if sys.argv[1:] == ["--self-check"]:
        return self_check()
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    code, path = int(sys.argv[1]), Path(sys.argv[2])
    text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    st = classify(code, text)
    Path(str(path) + ".status.json").write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(st, ensure_ascii=False))
    sys.exit(0 if st["ok"] else 1)


if __name__ == "__main__":
    main()
