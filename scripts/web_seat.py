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
政策檢查：dispatch 前依 sle_policy 檢查（席位啟閉、--command 形態、--continue-from）；不符回 4（policy_denied），必須帶 --policy-stage <plan|ship|review|drift_hunt|muse>，可帶 --policy-run-id 用該輪鎖定值。
退出碼：照席位腳本原樣轉出（0／2／3／4，定義見 chatgpt_seat.py 檔頭）；入口自己的錯誤（席位未登記、腳本不存在）回 4（呼叫端錯，不降級）；沒給參數印用法回 2。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import council_shared
import sle_policy

HERE = Path(__file__).resolve().parent
PROBE_TIMEOUT_S = 8


def _script(seat: str) -> Path:
    return HERE / f"{seat}_seat.py"


def _probe(script: Path) -> dict:
    started = time.perf_counter()
    try:
        p = subprocess.run([sys.executable, str(script), "probe"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=PROBE_TIMEOUT_S)
        data = json.loads(p.stdout.strip().splitlines()[-1])
        if p.returncode == 0 and isinstance(data, dict) and data.get("ready") is True:
            status, reason = "ready", None
        elif p.returncode in (0, 3) and isinstance(data, dict) and data.get("ready") is False:
            status, reason = "unavailable", data.get("reason") or "probe_not_ready"
        else:
            status, reason = "unknown", "probe_exit_or_payload_invalid"
    except subprocess.TimeoutExpired:
        status, reason = "unknown", "probe_timeout"
    except (ValueError, IndexError, OSError, AttributeError):
        status, reason = "unknown", "probe_error"
    return {"status": status, "reason": reason,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1)}


def _ready(script: Path) -> bool:
    return _probe(script)["status"] == "ready"


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    if argv[0] == "list":
        seats = []
        for seat in council_shared.WEB_SEATS:
            script = _script(seat)
            probe = _probe(script) if script.is_file() else {
                "status": "unavailable", "reason": "adapter_missing", "elapsed_ms": 0}
            seats.append({"seat": seat, "script": script.is_file(), "ready": probe["status"] == "ready",
                          "resource_status": probe["status"], "probe_reason": probe["reason"],
                          "probe_elapsed_ms": probe["elapsed_ms"]})
        print(json.dumps({"seats": seats}, ensure_ascii=False))
        return 0
    seat = argv[0]
    if seat not in council_shared.WEB_SEATS:
        print(json.dumps({"outcome": "ERROR", "error": f"{seat} 不是登記的網頁席位（{list(council_shared.WEB_SEATS)}）"}, ensure_ascii=False))
        return 4
    if not _script(seat).is_file():
        print(json.dumps({"outcome": "ERROR", "error": f"缺少 {_script(seat).name}"}, ensure_ascii=False))
        return 4
    # 本入口自己的旗標（--policy-run-id／--policy-stage）不轉給席位腳本；其餘照原樣轉。用 argparse（同席位腳本的解析規則，
    # 含 --flag=value 與縮寫），不手掃 argv：手掃會被 `--continue-from=x` 之類寫法繞過。
    import argparse
    own = argparse.ArgumentParser(add_help=False, exit_on_error=False)
    own.add_argument("--policy-run-id", default=None)
    own.add_argument("--policy-stage", default=None)
    own.add_argument("--policy-host", choices=("claude", "codex", "gemini", "agy"), default=None)
    try:
        o, rest = own.parse_known_args(argv[1:])
    except (argparse.ArgumentError, SystemExit) as e:
        print(json.dumps({"outcome": "ERROR", "error": f"policy_denied: 旗標解析失敗：{e}"}, ensure_ascii=False))
        return 4
    if rest and rest[0] == "dispatch":
        sp = argparse.ArgumentParser(add_help=False, exit_on_error=False)
        for f in ("--cwd", "--command", "--continue-from"):
            sp.add_argument(f, default=None)
        try:
            d, _ = sp.parse_known_args(rest[1:])
        except (argparse.ArgumentError, SystemExit) as e:
            print(json.dumps({"outcome": "ERROR", "error": f"policy_denied: 旗標解析失敗：{e}"}, ensure_ascii=False))
            return 4
        why = None
        _res = None
        _resources = None
        if seat in sle_policy.WEB_PROVIDERS:
            if o.policy_run_id is not None and not o.policy_run_id.strip():
                why = "--policy-run-id 不可為空（要用鎖定值就給 run-id，不要用就整個不帶）"
            elif not d.cwd:
                why = "受政策管制的席位 dispatch 必須帶 --cwd"
        if not why:
            try:
                _res = sle_policy.resolve(d.cwd or ".", run_id=o.policy_run_id or None)  # 只解析一次：授權檢查與記進 log 的 sha 同一份
                pol = _res["policy"]
                fallback_mode = (o.policy_stage in sle_policy.STAGES
                                 and pol["council"]["dispatch"][seat][o.policy_stage] == "fallback")
                required_guard = (o.policy_stage in ("plan", "ship", "review", "drift_hunt")
                                  and any(pol["council"]["seats"][p]["required"]
                                          for p in sle_policy.WEB_PROVIDERS))
                if fallback_mode and not o.policy_host:
                    why = "條件式 fallback 派發必須帶 --policy-host，依該宿主排除自審席"
                if required_guard and not o.policy_host:
                    why = "required Web 席位派發必須帶 --policy-host，以 run-bound 資源觀測檢查整輪資格"
                if not why and (fallback_mode or required_guard):
                    _resources = sle_policy.live_resource_observation(d.cwd, o.policy_run_id, o.policy_stage)
                    _resources["decision"] = {"host": o.policy_host, "stage": o.policy_stage,
                                               "policy_sha": _res["sha"], "policy_run_id": o.policy_run_id,
                                               "fallback_reasons": sle_policy._fallback_trigger(_resources, o.policy_host)}
                if not why:
                    why = sle_policy.check_web_dispatch(pol, seat, d.command or "", d.continue_from is not None,
                                                        o.policy_stage, host=o.policy_host or "claude",
                                                        resource_observation=_resources, run_id=o.policy_run_id,
                                                        cwd=d.cwd)
            except sle_policy.PolicyError as e:
                why = f"政策無法解析：{e}"
        if why:
            print(json.dumps({"outcome": "ERROR", "error": f"policy_denied: {why}"}, ensure_ascii=False))
            return 4
    env = dict(os.environ)
    if rest and rest[0] == "dispatch" and seat in sle_policy.WEB_PROVIDERS:  # 政策身分交給席位腳本，派發時存進 state；後續 collect／supplement 讀 state
        env["SLE_POLICY_SHA"] = _res["sha"]
        env.pop("SLE_POLICY_RUN_ID", None)  # 不繼承父行程殘留的 run-id；只記這次實際用的
        env["SLE_POLICY_STAGE"] = o.policy_stage or ""
        env["SLE_POLICY_COMMAND"] = d.command or ""
        env["SLE_POLICY_HOST"] = o.policy_host or "claude"
        env.pop("SLE_RESOURCE_OBSERVATION", None)
        if o.policy_run_id:
            env["SLE_POLICY_RUN_ID"] = o.policy_run_id
        if _resources is not None:
            env["SLE_RESOURCE_OBSERVATION"] = json.dumps(_resources, ensure_ascii=False)
    return subprocess.call([sys.executable, str(_script(seat)), *rest], env=env)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
