#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""web_seat.py — council 網頁席位的共同入口。

席位名單的唯一正本是 council_shared.WEB_SEATS（順序即多個席位被同時指定時的派發順序）。技能與 council.md 只說
「對每個可用的網頁席位走這個入口」，不點名 provider；新增、替換或移除網頁席位＝改登記表一行
加一支 scripts/<seat>_seat.py，不必改技能。

用法：
  web_seat.py list                    列出登記的網頁席位、腳本是否存在、橋接是否可用（ready）
  web_seat.py <seat> <子指令> [參數…]  轉給 scripts/<seat>_seat.py（約定子指令 dispatch／collect／supplement／
                                      status／probe；輸出一行 JSON，outcome 與退出碼照 chatgpt_seat.py 檔頭契約）
政策檢查：dispatch 前依 sle_policy 檢查（席位啟閉、--command 形態、--continue-from）；不符回 4（policy_denied），可帶 --policy-run-id 用該輪鎖定值。
退出碼：照席位腳本原樣轉出（0／2／3／4，定義見 chatgpt_seat.py 檔頭）；入口自己的錯誤（席位未登記、腳本不存在）回 4（呼叫端錯，不降級）；沒給參數印用法回 2。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import council_shared
import sle_policy

HERE = Path(__file__).resolve().parent


def _script(seat: str) -> Path:
    return HERE / f"{seat}_seat.py"


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    if argv[0] == "list":
        seats = []
        for seat in council_shared.WEB_SEATS:
            script, ready = _script(seat), False
            if script.is_file():
                try:  # 一個席位的探測壞掉（崩潰、逾時、輸出不是 JSON）不能拖垮整份清單
                    p = subprocess.run([sys.executable, str(script), "probe"], capture_output=True, text=True,
                                       encoding="utf-8", errors="replace", timeout=60)
                    ready = bool(json.loads(p.stdout.strip().splitlines()[-1]).get("ready"))
                except (ValueError, IndexError, OSError, subprocess.TimeoutExpired, AttributeError):
                    ready = False
            seats.append({"seat": seat, "script": script.is_file(), "ready": ready})
        print(json.dumps({"seats": seats}, ensure_ascii=False))
        return 0
    seat = argv[0]
    if seat not in council_shared.WEB_SEATS:
        print(json.dumps({"outcome": "ERROR", "error": f"{seat} 不是登記的網頁席位（{list(council_shared.WEB_SEATS)}）"}, ensure_ascii=False))
        return 4
    if not _script(seat).is_file():
        print(json.dumps({"outcome": "ERROR", "error": f"缺少 {_script(seat).name}"}, ensure_ascii=False))
        return 4
    rest = list(argv[1:])
    run_id = None
    if "--policy-run-id" in rest:  # 本入口專用旗標：用該輪鎖定的政策檢查，不轉給席位腳本
        i = rest.index("--policy-run-id")
        run_id = rest[i + 1] if i + 1 < len(rest) else ""
        del rest[i:i + 2]
    if rest and rest[0] == "dispatch":
        def _opt(n):
            return rest[rest.index(n) + 1] if n in rest and rest.index(n) + 1 < len(rest) else None
        try:
            pol = sle_policy.resolve(_opt("--cwd") or ".", run_id=run_id)["policy"]
            why = sle_policy.check_web_dispatch(pol, seat, _opt("--command") or "", "--continue-from" in rest)
        except sle_policy.PolicyError as e:
            why = f"政策無法解析：{e}"
        if why:
            print(json.dumps({"outcome": "ERROR", "error": f"policy_denied: {why}"}, ensure_ascii=False))
            return 4
    return subprocess.call([sys.executable, str(_script(seat)), *rest])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
