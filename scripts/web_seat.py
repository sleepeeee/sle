#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""web_seat.py — 網頁席位的共同入口（只剩探測、派發、轉發）。

席位名單的唯一正本是 council_shared.WEB_SEATS（順序即派發順序）；新增、替換或移除網頁席位＝改登記表一行加一支
scripts/<seat>_seat.py。

用法：
  web_seat.py list                    列出登記的網頁席位、腳本是否存在、橋接是否可用（ready）
  web_seat.py <seat> dispatch [參數…]  在本行程內以自然語言回程呼叫 adapter（--dispatch-id 由呼叫端傳入，沒傳才自己產生）
  web_seat.py <seat> <其他子指令> […]  collect／supplement／status／probe 原樣轉給 adapter
                                      （輸出一行 JSON，outcome 與退出碼照 chatgpt_seat.py 檔頭契約）
授權：送出前的外送邊界由 adapter 自己核對（派發權杖環境變數、consent.web_transfer、席位啟用），本入口不做政策閘門。
退出碼：照席位腳本原樣轉出（0／2／3／4，定義見 chatgpt_seat.py 檔頭）；入口自己的錯誤（席位未登記、腳本不存在）回 4；沒給參數印用法回 2。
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
    seat, rest = argv[0], argv[1:]
    if seat not in council_shared.WEB_SEATS:
        print(json.dumps({"outcome": "ERROR", "error": f"{seat} 不是登記的網頁席位（{list(council_shared.WEB_SEATS)}）"}, ensure_ascii=False))
        return 4
    if not _script(seat).is_file():
        print(json.dumps({"outcome": "ERROR", "error": f"缺少 {_script(seat).name}"}, ensure_ascii=False))
        return 4
    if rest and rest[0] == "dispatch":
        import argparse
        import importlib
        sp = argparse.ArgumentParser(add_help=False, exit_on_error=False)  # 與 adapter 同一套解析（含 --flag=value 與縮寫）
        sp.add_argument("--command", default=None)
        sp.add_argument("--dispatch-id", default=None)
        try:
            d, _ = sp.parse_known_args(rest[1:])
        except (argparse.ArgumentError, SystemExit) as e:
            print(json.dumps({"outcome": "ERROR", "error": f"參數錯誤：旗標解析失敗：{e}"}, ensure_ascii=False))
            return 4
        if not d.dispatch_id:
            rest = [*rest, "--dispatch-id", new_dispatch_id(d.command)]
        with web_seat_core.gateway_dispatch_context(natural=True):  # 自然語言回程只在這個行程內開
            return importlib.import_module(f"{seat}_seat").main(rest)
    return subprocess.call([sys.executable, str(_script(seat)), *rest])


def _self_check() -> int:
    """入口整合：真的走 main()→adapter→authorize_dispatch；只替換 adapter 的準備／冷卻／傳輸當觀察點（模擬，非真實派發）。"""
    import tempfile
    from unittest.mock import patch
    import chatgpt_seat
    import gemini_web_seat

    class _Out(io.StringIO):
        def reconfigure(self, **_):
            pass

    calls: list[str] = []
    seen_natural: list[bool] = []
    seen_ids: list[str] = []
    gemini_kw: list[dict] = []
    read_inputs = gemini_web_seat._input_files

    def chatgpt_send(a, prep):
        seen_natural.append(web_seat_core.natural_review())
        calls.append("send")
        return {"outcome": "SENT"}, 0

    patched = [(chatgpt_seat, "_prep", lambda a: calls.append("prep") or seen_ids.append(a.dispatch_id) or {}),
               (chatgpt_seat, "cooldown_gate", lambda: calls.append("cool") or None),
               (chatgpt_seat, "_send", chatgpt_send),
               (gemini_web_seat, "_dispatch_with_page_recovery",
                lambda *a, **kw: calls.append("send") or gemini_kw.append(kw) or {"status": "sent", "conv_url": "https://gemini.google.com/app/selfcheck"}),
               (gemini_web_seat, "_input_files", lambda *a, **kw: calls.append("inputs") or read_inputs(*a, **kw))]
    saved = [(m, n, getattr(m, n)) for m, n, _ in patched]
    saved_env = {k: os.environ.pop(k, None) for k in ("SLE_POLICY_SET", "SLE_POLICY_GLOBAL", web_seat_core.WEB_TOKEN_ENV)}
    fixture_policy = council_shared.selfcheck_global_policy()
    os.environ["SLE_POLICY_GLOBAL"] = fixture_policy
    base = ["--target-repo", "o/r", "--head-sha", "a" * 40, "--sle-sha", "b" * 40,
            "--mission", "m", "--task", "t", "--focus", "f"]
    token = "selfcheck-token-0123456789"
    try:
        for m, n, v in patched:
            setattr(m, n, v)
        with tempfile.TemporaryDirectory(prefix="sle-web-entry-") as t:
            (Path(t) / ".rsx").mkdir()  # 固定自檢根目錄，避免沿使用者暫存路徑向上讀寫真實政策。

            def go(seat, *extra, with_token=True, stage="review", command="review", did="seat-0001"):
                calls.clear()
                out = _Out()
                if with_token:
                    os.environ[web_seat_core.WEB_TOKEN_ENV] = token
                else:
                    os.environ.pop(web_seat_core.WEB_TOKEN_ENV, None)
                dispatch_id = ["--dispatch-id", did] if did else []
                with contextlib.redirect_stdout(out):
                    rc = main([seat, "dispatch", "--cwd", t, "--command", command, "--stage", stage, "--change", did or "auto",
                               *dispatch_id, *base, *extra])  # change 各異：同一工作尚待對帳的防重送只管同 change
                return rc, list(calls), out.getvalue()

            # 權杖＋同意＋席位啟用：走完 adapter；自然語言回程只在派發行程內開，離開後還原
            rc, seen, _ = go("chatgpt")
            assert rc == 0 and seen == ["prep", "cool", "send"], f"合法入口派發必須走完 adapter 與真實 run_dispatch（正例）：{rc} {seen}"
            assert seen_natural == [True] and not web_seat_core.natural_review(), "自然語言回程只能在 dispatch 行程內開、離開即還原"
            assert web_seat_core.WEB_TOKEN_ENV not in os.environ, "權杖讀完要從環境移除"
            # 沒帶 --dispatch-id 時入口自己產生並傳給 adapter
            rc, seen, _ = go("chatgpt", did=None)
            assert rc == 0 and seen_ids[-1].startswith("review-"), f"沒傳 id 時要自己產生：{seen_ids}"
            # 沒有權杖（例如審查臂環境直接呼叫）：任何副作用之前就拒絕
            rc, seen, out = go("chatgpt", with_token=False)
            assert rc == 4 and "policy_denied" in out and not seen, f"無權杖不得有任何副作用：{rc} {seen} {out[:120]}"
            evidence = Path(t) / "review.md"
            evidence.write_text("測試材料", encoding="utf-8")
            rc, seen, out = go("gemini_web", "--attach", str(evidence), did="gemini-0001")
            assert rc == 0 and seen == ["inputs", "send"], f"gemini_web 合法入口正例：{rc} {seen} {out[:120]}"
            # 可重複的 --web-model 經入口原樣轉送、順序不變（Path.home 換成空目錄：不讀使用者的偏好檔）
            with patch.object(Path, "home", return_value=Path(t) / "nohome"):
                rc, seen, out = go("gemini_web", "--attach", str(evidence), "--web-model", "4 Neon", "--web-model", "4 Hydrogen",
                                   "--web-effort", "low", did="gemini-0003")
            assert rc == 0 and gemini_kw[-1]["select"]["models"] == ["4 Neon", "4 Hydrogen"] and gemini_kw[-1]["select"]["effort"] == "low", \
                f"多個 --web-model 必須轉送到席位且不遺失：{rc} {gemini_kw[-1]} {out[:160]}"
            with patch.object(Path, "home", return_value=Path(t) / "nohome"):
                rc, seen, out = go("gemini_web", "--attach", str(evidence), "--web-model", "bad;name", did="gemini-0004")
            assert rc == 4 and "invalid_web_model_arg" in out and "send" not in seen, f"非法 --web-model 要在送出前被擋：{rc} {seen} {out[:160]}"
            try:
                go("chatgpt", "--web-model", "4 Neon")
                raise AssertionError("chatgpt 不支援 --web-model，必須拒絕")
            except SystemExit as exc:
                assert exc.code == 4 and not calls, f"chatgpt 不支援 --web-model，必須乾淨拒絕：{exc.code} {calls}"
            # 未同意外送／席位停用：權杖正確也不送，橋接不被呼叫
            for label, layer in (("未同意外送", {"consent": {"web_transfer": "deny"}}),
                                 ("席位停用", {"council": {"seats": {"chatgpt": {"enabled": False}}}})):
                with patch.dict(os.environ, {"SLE_POLICY_SET": json.dumps(layer)}):
                    rc, seen, out = go("chatgpt")
                assert rc == 4 and "policy_denied" in out and not seen, f"{label}：不得送出：{rc} {seen} {out[:120]}"
            # 其他子指令原樣轉給 adapter 腳本
            with patch.object(subprocess, "call", return_value=0) as call:
                assert main(["chatgpt", "collect", "--cwd", t, "--dispatch-id", "x"]) == 0
            assert call.call_args.args[0][1:] == [str(_script("chatgpt")), "collect", "--cwd", t, "--dispatch-id", "x"], call.call_args
            assert main(["nope", "dispatch"]) == 4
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
