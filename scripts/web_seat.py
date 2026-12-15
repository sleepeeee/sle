#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""web_seat.py — council 網頁席位的共同入口。

席位名單的唯一正本是 council_shared.WEB_SEATS（順序即多個席位被同時指定時的派發順序）。技能與 council.md 只說
「對每個可用的網頁席位走這個入口」，不點名 provider；新增、替換或移除網頁席位＝改登記表一行
加一支 scripts/<seat>_seat.py，不必改技能。

用法：
  web_seat.py list                    列出登記的網頁席位、腳本是否存在、橋接是否可用（ready）
  web_seat.py <seat> <子指令> [參數…]  dispatch 在本程序內授權後呼叫 adapter；collect／supplement／status／probe 轉給 provider CLI
                                      （輸出一行 JSON，outcome 與退出碼照 chatgpt_seat.py 檔頭契約）
政策檢查：dispatch 前依 sle_policy 檢查（席位啟閉、--command 形態、--continue-from）；不符回 4（policy_denied），必須帶 --policy-stage <plan|ship|review|drift_hunt|muse>，可帶 --policy-run-id 用該輪鎖定值。
退出碼：照席位腳本原樣轉出（0／2／3／4，定義見 chatgpt_seat.py 檔頭）；入口自己的錯誤（席位未登記、腳本不存在）回 4（呼叫端錯，不降級）；沒給參數印用法回 2。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import council_shared
import sle_policy
import web_seat_core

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


def new_dispatch_id(command: str | None) -> str:
    """與 chatgpt_seat._prep 同一規則：合併派發 review-drift-<12 hex>，否則 <command>-<12 hex>。
    Gemini 原本自產 gemini-<12 hex>；經閘門統一用 command 前綴（gemini_web_seat 的 DID 只驗 [A-Za-z0-9_.-]{8,64}，兩種都收）。"""
    cmd = (command or "").strip().replace("-", "_")
    return f"{'review-drift' if cmd == 'review+drift_hunt' else (cmd or 'dispatch')}-{uuid.uuid4().hex[:12]}"


def state_exists(cwd, did) -> bool:
    """派發前先拍：同一 dispatch_id 已有狀態檔（重用舊 id）時，之後讀到的狀態不是這次派發的，不得據以作廢。"""
    try:
        return bool(did) and web_seat_core.state_path(Path(cwd), did, ValueError).exists()
    except (ValueError, OSError):
        return True


def _pre_send_refusal(rc: int, out: str, did: str | None = None) -> bool:
    """只接受當次 adapter 在提交前回傳的單一拒絕結果。一般 ERROR 也可能發生在送出後。"""
    try:
        reply = json.loads(out)
    except (ValueError, TypeError):
        return False
    if (not isinstance(reply, dict) or reply.get("dispatch_id", did) != did
            or reply.get("send_uncertain", False) is not False or reply.get("send_state", "not_sent") != "not_sent"):
        return False
    if rc == 3:
        return reply.get("outcome") in ("RETRY_LATER", "BUSY")
    # 兩個 adapter 的解析器、派發授權與輸入驗證只在送出前產生這些診斷。
    error = reply.get("error")
    return rc == 4 and reply.get("outcome") == "ERROR" and isinstance(error, str) and error.startswith((
        "policy_denied: ", "參數錯誤：", "--cwd 必須是絕對路徑", "--cwd 不可指向 plugin 本體",
        "--head-sha 必須是完整", "--sle-sha 必須是完整", "--base-sha 必須是完整",
        "--continue-from 必須是", "--authorized-repo 格式", "head_sha 與 sle_sha 必須是完整",
        "base_sha 必須是完整", "authorized repo 格式錯誤：", "invalid_web_model_arg: ", "invalid_web_model_config: ",
    ))


def not_sent(cwd, seat: str, did: str, rc: int, out: str, existed_before: bool = False) -> bool:
    """優先核對本次派發原件。缺檔本身、讀取失敗與送達不明都不能退次數。"""
    if existed_before:
        return False
    try:
        path = web_seat_core.state_path(Path(cwd), did, ValueError)
        try:
            path.lstat()
        except FileNotFoundError:
            return _pre_send_refusal(rc, out, did)
        st = web_seat_core.read_state(Path(cwd), did, ValueError, expected_seat=seat)
        return st.get("send_state") == "not_sent" and st.get("send_uncertain") is False
    except (ValueError, OSError, TypeError, AttributeError):
        return False


class _Cap(io.StringIO):
    def reconfigure(self, **_):
        pass


def call_captured(fn) -> tuple[int, str]:
    """保留 adapter 原始輸出。只收回已確認的參數拒絕，其餘例外原樣傳出。"""
    cap = _Cap()
    try:
        with contextlib.redirect_stdout(cap):
            rc = fn()
    except SystemExit as exc:
        if exc.code != 4 or not _pre_send_refusal(4, cap.getvalue()):
            raise
        rc = 4
    finally:
        sys.stdout.write(cap.getvalue())
    return int(rc), cap.getvalue()


def main(argv: list[str], *, research_run: str | None = None, ledger_anchor: dict | None = None) -> int:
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
        sp.add_argument("--change", default=None)
        sp.add_argument("--dispatch-id", default=None)
        sp.add_argument("--round", type=int, default=None)
        try:
            d, _ = sp.parse_known_args(rest[1:])
        except (argparse.ArgumentError, SystemExit) as e:
            print(json.dumps({"outcome": "ERROR", "error": f"policy_denied: 旗標解析失敗：{e}"}, ensure_ascii=False))
            return 4
        why = None
        _res = None
        _resources = None
        admitted: list = []
        if seat in sle_policy.WEB_PROVIDERS and not research_run and not d.dispatch_id:
            d.dispatch_id = new_dispatch_id(d.command)  # 先定 id：登記後要靠它讀 adapter 狀態檔判斷有沒有送出
            rest = [*rest, "--dispatch-id", d.dispatch_id]
        if seat in sle_policy.WEB_PROVIDERS:
            if o.policy_run_id is not None and not o.policy_run_id.strip():
                why = "--policy-run-id 不可為空（要用鎖定值就給 run-id，不要用就整個不帶）"
            elif not d.cwd:
                why = "受政策管制的席位 dispatch 必須帶 --cwd"
        if not why:
            try:
                _res = sle_policy.resolve(d.cwd or ".", run_id=o.policy_run_id or None)  # 只解析一次：授權檢查與記進 log 的 sha 同一份
                sle_policy.require_dispatch_host(_res, o.policy_host or "claude")
                pol = _res["policy"]
                policies = sle_policy.dispatch_policies(pol, d.cwd, o.policy_run_id)
                fallback_mode, required_guard = sle_policy.web_dispatch_guards(policies, seat, o.policy_stage)
                if fallback_mode and not o.policy_host:
                    why = "條件式 fallback 派發必須帶 --policy-host，依該宿主排除自審席"
                if fallback_mode and not o.policy_run_id:
                    why = "條件式 fallback 派發必須帶 --policy-run-id，以綁定本輪資源觀測"
                if required_guard and not o.policy_host:
                    why = "required Web 席位派發必須帶 --policy-host，以 run-bound 資源觀測檢查整輪資格"
                if not why and (fallback_mode or required_guard):
                    # a research run reads unbound brakes from its persisted start, exactly like direct_seat and closure
                    import check_goal_ledger
                    since = check_goal_ledger._run_start_ts(Path(research_run)) if research_run else None
                    _resources = sle_policy.web_observation(policies, d.cwd, o.policy_run_id, o.policy_stage, unbound_since=since)
                    _resources["decision"] = {"host": o.policy_host, "stage": o.policy_stage,
                                               "policy_sha": _res["sha"], "policy_run_id": o.policy_run_id,
                                               "fallback_reasons": sle_policy._fallback_trigger(_resources, pol["council"], o.policy_stage),
                                               "cli_degraded": sle_policy._cli_degraded(_resources, o.policy_host)}
                if not why:
                    why = sle_policy.check_web_dispatch(pol, seat, d.command or "", d.continue_from is not None,
                                                        o.policy_stage, host=o.policy_host or "claude",
                                                        resource_observation=_resources, run_id=o.policy_run_id,
                                                        cwd=d.cwd, allow_probe=False)
                if not why and seat in sle_policy.WEB_PROVIDERS and not research_run:  # 輪數上限（研究走 direct_seat，已在那裡記過一次）與 CLI 同一套（同 change、同實質階段、每席每輪有界）
                    resolved: dict = {}
                    why = sle_policy.check_round_budget(pol, d.cwd, o.policy_stage, d.change, d.round, seat, d.command or "",
                                                     admitted=admitted, resolved=resolved)
                    if not why and d.round is None and "round" in resolved:  # adapter 預設第 1 輪：閘門解析出的輪號要明確傳下去，log 才與輪數帳一致
                        rest = [*rest, "--round", str(resolved["round"])]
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
    if rest and rest[0] == "dispatch" and seat in sle_policy.WEB_PROVIDERS:
        import importlib
        keys = ("SLE_POLICY_SHA", "SLE_POLICY_RUN_ID", "SLE_POLICY_STAGE", "SLE_POLICY_COMMAND",
                "SLE_POLICY_HOST", "SLE_RESOURCE_OBSERVATION")
        previous = {key: os.environ.get(key) for key in keys}
        try:
            for key in keys:
                if key in env:
                    os.environ[key] = env[key]
                else:
                    os.environ.pop(key, None)
            with web_seat_core.gateway_dispatch_context(
                    research_run, ledger_anchor, natural=(_res.get("natural_review") is True and pol["governance"]["mode"] == "trust")):
                adapter = importlib.import_module(f"{seat}_seat")
                if not admitted:
                    return adapter.main(rest)
                pre = state_exists(d.cwd, d.dispatch_id)
                rc, out = call_captured(lambda: adapter.main(rest))  # 例外＝進了 adapter 之後的失敗，登記照計
                if not_sent(d.cwd, seat, d.dispatch_id, rc, out, existed_before=pre):
                    sle_policy.void_round_admission(d.cwd, admitted)
                return rc
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
    return subprocess.call([sys.executable, str(_script(seat)), *rest], env=env)


def _self_check() -> int:
    """入口整合：真的走 main()→adapter→authorize_dispatch；只替換 adapter 的準備／冷卻／傳輸當觀察點（模擬，非真實派發）。"""
    import contextlib
    import io
    import tempfile
    import chatgpt_seat
    import gemini_web_seat

    class _Out(io.StringIO):
        def reconfigure(self, **_):
            pass

    calls: list[str] = []
    gemini_kw: list[dict] = []
    read_inputs = gemini_web_seat._input_files
    patched = [(chatgpt_seat, "_prep", lambda a: calls.append("prep") or {}),
               (chatgpt_seat, "cooldown_gate", lambda: calls.append("cool") or None),
               (chatgpt_seat, "_send", lambda a, prep: calls.append("send") or ({"outcome": "SENT"}, 0)),
               (gemini_web_seat, "_dispatch_with_page_recovery",
                lambda *a, **kw: calls.append("send") or gemini_kw.append(kw) or {"status": "sent", "conv_url": "https://gemini.google.com/app/selfcheck"}),
               (gemini_web_seat, "_input_files", lambda *a, **kw: calls.append("inputs") or read_inputs(*a, **kw))]
    saved = [(m, n, getattr(m, n)) for m, n, _ in patched]
    env_keys = ("SLE_POLICY_SHA", "SLE_POLICY_STAGE", "SLE_POLICY_COMMAND", "SLE_POLICY_HOST",
                "SLE_POLICY_RUN_ID", "SLE_RESOURCE_OBSERVATION", "SLE_POLICY_SET", "SLE_POLICY_GLOBAL")
    saved_env = {k: os.environ.pop(k, None) for k in env_keys}  # 不吃使用者的政策覆寫
    fixture_policy = __import__("council_shared").selfcheck_global_policy()
    os.environ["SLE_POLICY_GLOBAL"] = fixture_policy
    base = ["--target-repo", "o/r", "--head-sha", "a" * 40, "--sle-sha", "b" * 40,
            "--mission", "m", "--task", "t", "--focus", "f"]
    try:
        for m, n, v in patched:
            setattr(m, n, v)
        with tempfile.TemporaryDirectory(prefix="sle-web-entry-") as t:
            (Path(t) / ".rsx").mkdir()  # 固定自檢根目錄，避免沿使用者暫存路徑向上讀寫真實政策與輪次。
            def go(seat, *extra, stage="review", command="review"):
                calls.clear()
                out = _Out()
                with contextlib.redirect_stdout(out):
                    rc = main([seat, "dispatch", "--cwd", t, "--command", command, "--stage", stage,
                               "--dispatch-id", "seat-0001", *base, *extra])
                return rc, list(calls), out.getvalue()

            rc, seen, _ = go("chatgpt", "--policy-stage", "review")
            assert rc == 0 and seen == ["prep", "cool", "send"], f"合法入口派發必須走完 adapter 與真實 run_dispatch（正例）：{rc} {seen}"
            os.environ["SLE_POLICY_SET"] = json.dumps({"council": {"dispatch": {"gemini_web": {"review": "split"}}}})
            evidence = Path(t) / "review.md"
            evidence.write_text("測試材料", encoding="utf-8")
            rc, seen, out = go("gemini_web", "--policy-stage", "review", "--dispatch-id", "gemini-0001", "--attach", str(evidence))
            assert rc == 0 and seen == ["inputs", "send"], f"gemini_web 合法入口正例：{rc} {seen} {out[:120]}"
            # 可重複的 --web-model 經入口原樣轉送、順序不變（Path.home 換成空目錄：不讀使用者的偏好檔）
            from unittest.mock import patch
            with patch.object(Path, "home", return_value=Path(t) / "nohome"):
                rc, seen, out = go("gemini_web", "--policy-stage", "review", "--dispatch-id", "gemini-0003", "--attach", str(evidence),
                                   "--web-model", "4 Neon", "--web-model", "4 Hydrogen", "--web-effort", "low")
            assert rc == 0 and gemini_kw[-1]["select"]["models"] == ["4 Neon", "4 Hydrogen"] and gemini_kw[-1]["select"]["effort"] == "low", \
                f"多個 --web-model 必須轉送到席位且不遺失：{rc} {gemini_kw[-1]} {out[:160]}"
            # 非法候選：入口回 invalid_web_model_arg，沒送出（作廢登記的判斷見 gemini_web_seat self-check）
            with patch.object(Path, "home", return_value=Path(t) / "nohome"):
                rc, seen, out = go("gemini_web", "--policy-stage", "review", "--dispatch-id", "gemini-0004", "--attach", str(evidence), "--web-model", "bad;name")
            assert rc == 4 and "invalid_web_model_arg" in out and "send" not in seen, f"非法 --web-model 要在送出前被擋：{rc} {seen} {out[:160]}"
            # 偏好檔壞掉也在建 state 前拒絕，入口要判成確定未送（才會作廢登記）
            assert _pre_send_refusal(4, json.dumps({"outcome": "ERROR", "error": "invalid_web_model_config: ~/.sle/web-models.json"})), "invalid_web_model_config 要算送前拒絕"
            # 誤傳給 chatgpt：該席不支援，乾淨拒絕（參數錯誤，沒有 prep／送出副作用）
            try:
                go("chatgpt", "--policy-stage", "review", "--web-model", "4 Neon")
                raise AssertionError("chatgpt 不支援 --web-model，必須拒絕")
            except SystemExit as exc:  # 未登記輪數的派發沒經過 call_captured，解析器直接以 4 結束（印一行參數錯誤 JSON）
                assert exc.code == 4 and not calls, f"chatgpt 不支援 --web-model，必須乾淨拒絕（無 prep／送出副作用）：{exc.code} {calls}"
            os.environ.pop("SLE_POLICY_SET")
            for label, args, kw in (("政策階段與請求階段不符", ("--policy-stage", "ship"), {}),
                                    ("缺 --policy-stage", (), {}),
                                    ("請求階段與政策階段不符", ("--policy-stage", "review"), {"stage": "ship"}),
                                    ("command 與政策不符", ("--policy-stage", "review"), {"command": "muse"})):
                rc, seen, out = go("chatgpt", *args, **kw)
                assert rc == 4 and "policy_denied" in out and not seen, f"{label}：授權拒絕前不得有 git／冷卻／鎖／傳輸副作用：{rc} {seen} {out[:120]}"
            # 直接呼叫 adapter + 自設環境變數（沒經過 gateway）：同樣要在任何副作用前被拒
            os.environ.update({"SLE_POLICY_SHA": "x", "SLE_POLICY_STAGE": "review", "SLE_POLICY_COMMAND": "review",
                               "SLE_POLICY_HOST": "claude"})
            calls.clear()
            direct = chatgpt_seat.main(["dispatch", "--cwd", t, "--command", "review", "--stage", "review",
                                        "--dispatch-id", "seat-0002", *base])
            assert not calls, f"自設環境變數的直接呼叫不得觸發任何副作用：{calls}"
            for k in ("SLE_POLICY_SHA", "SLE_POLICY_STAGE", "SLE_POLICY_COMMAND", "SLE_POLICY_HOST"):
                os.environ.pop(k, None)
            rc, seen, out = go("gemini_web", "--policy-stage", "review", stage="ship")
            assert rc == 4 and not seen, f"gemini_web 同樣要擋階段不符：{rc} {seen} {out[:120]}"

            # 輪數登記回歸：沒送出的派發不佔額度；已送出的照計
            def eff() -> int:
                p = Path(t) / sle_policy.ROUND_LEDGER
                rows = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.is_file() else []
                voided = {r["void"] for r in rows if "void" in r}
                return sum(1 for r in rows if "void" not in r and r.get("id") not in voided)

            rnd = ("--policy-stage", "plan", "--change", "c-void", "--round", "1")
            for i in range(3):  # 請求階段與政策階段不符：adapter 回 policy_denied exit 4，沒建狀態檔
                rc, seen, out = go("chatgpt", *rnd, stage="ship")
                assert rc == 4 and "policy_denied" in out and eff() == 0, f"未送出的派發不得佔額度（第 {i + 1} 次）：{rc} {eff()} {out[:160]}"
            for i in range(2):  # 同席同輪仍可成功派 2 次
                rc, seen, out = go("chatgpt", *rnd, "--dispatch-id", f"ok-void-000{i}", stage="plan")
                assert rc == 0 and seen[-1] == "send" and eff() == i + 1, f"void 後仍要能成功派發：{rc} {seen} {eff()} {out[:160]}"
            rc, seen, out = go("chatgpt", *rnd, "--dispatch-id", "ok-void-0009", stage="plan")
            assert rc == 4 and "ROUND-CAP" in out and eff() == 2, f"第 3 次成功派發應被上限擋下：{rc} {out[:160]}"

            # 已送出後回程無效（adapter 狀態 send_state=sent）不作廢；send_state=not_sent 才作廢
            real_main, saved_main = chatgpt_seat.main, chatgpt_seat.main

            def fake_main(state_value, exit_code):
                def _m(argv):
                    did = argv[len(argv) - 1 - argv[::-1].index("--dispatch-id") + 1]  # go() 已先帶一個，後者生效
                    sp_ = web_seat_core.state_path(Path(t), did, ValueError)
                    sp_.parent.mkdir(parents=True, exist_ok=True)
                    sp_.write_text(json.dumps({"provider": "chatgpt", "request": {"dispatch_id": did}, "send_state": state_value}), encoding="utf-8")
                    print(json.dumps({"outcome": "INVALID"}))
                    return exit_code
                return _m
            try:
                rnd2 = ("--policy-stage", "plan", "--change", "c-sent", "--round", "1")
                chatgpt_seat.main = fake_main("sent", 3)
                rc, seen, out = go("chatgpt", *rnd2, "--dispatch-id", "sent-state-0001")
                assert rc == 3 and eff() == 3 and '"INVALID"' in out, f"已送出後回程無效不得作廢，且 stdout 原樣印回：{rc} {eff()} {out!r}"
                chatgpt_seat.main = fake_main("not_sent", 3)
                rc, seen, out = go("chatgpt", *rnd2, "--dispatch-id", "unsent-state-001")
                assert rc == 3 and eff() == 3, f"狀態檔 not_sent 要作廢：{rc} {eff()}"
                chatgpt_seat.main = fake_main("intent", 3)
                rc, seen, out = go("chatgpt", *rnd2, "--dispatch-id", "intent-state-001")
                assert eff() == 4, f"intent 照計：{eff()}"
                # 輪號回顯：帳上第 2 輪、未帶 --round，adapter 收到的必須是 2（否則 adapter 預設第 1 輪、log 與輪數帳不一致）
                sle_policy.check_round_budget(sle_policy.resolve(t)["policy"], t, "plan", "c-rnd", 2, "chatgpt", "review")
                got_argv: list = []
                chatgpt_seat.main = lambda argv: got_argv.append(list(argv)) or 0
                rc, seen, out = go("chatgpt", "--policy-stage", "plan", "--change", "c-rnd", "--dispatch-id", "round-echo-001", stage="plan")
                assert rc == 0 and got_argv and got_argv[0][got_argv[0].index("--round") + 1] == "2", f"未帶 --round 時要傳解析後的輪號：{rc} {got_argv}"
            finally:
                chatgpt_seat.main = saved_main
            assert not_sent(t, "chatgpt", "none-such-0001", 4, "{}", existed_before=True) is False, "重用舊 dispatch_id：派發前已有狀態檔就不作廢"
            assert not_sent(t, "chatgpt", "none-such-0001", 0, "{}") is False and not_sent(t, "chatgpt", "none-such-0001", 3, '{"outcome": "RETRY_LATER"}') is True \
                and not_sent(t, "chatgpt", "none-such-0001", 3, '{"outcome": "UNAVAILABLE"}') is False, "只退明確未送出的派發"
            assert not not_sent(t, "chatgpt", "none-such-0001", 4, "{}"), "缺檔和退出碼 4 不能證明沒送出"
    finally:
        for m, n, v in saved:
            setattr(m, n, v)
        Path(fixture_policy).unlink(missing_ok=True)
        for k, v in saved_env.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v
    print("web_seat self-check OK")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--self-check"]:
        sys.exit(_self_check())
    sys.exit(main(sys.argv[1:]))
