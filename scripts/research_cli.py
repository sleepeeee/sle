"""研究席透過既有唯讀 Council 執行。只採計原生進程終態和封存輸入都能重驗的回程。"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from council_arms import EXIT_PAUSE, EXIT_WEAK
import sle_policy


class FinishedError(RuntimeError):
    """已取得本次終態，允許帳本結清未採計派發。"""

    def __init__(self, message, row):
        super().__init__(message)
        self.receipt_sha256 = _digest(row)


def _digest(row):
    return hashlib.sha256(json.dumps(row, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _events(project, arm, dispatch_id):
    if arm not in sle_policy.CLI_PROVIDERS or not dispatch_id:
        raise ValueError("研究 CLI 身分缺失")
    with (project / ".rsx/run/council" / f"log.{arm}.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            if dispatch_id not in line:
                continue
            row = json.loads(line)
            if row.get("research", {}).get("dispatch_id") == dispatch_id and row.get("arm") == arm:
                yield row


def _terminal(project, arm, dispatch_id):
    """同一研究派發只接受一筆原生終態，拒絕以合併日誌或最近一筆替代。"""
    rows = [r for r in _events(project, arm, dispatch_id)
            if "exit" in r and r.get("status") not in ("preflight_done", "repair_done", "repair_failed", "preflight_failed")]
    if len(rows) != 1:
        raise ValueError("研究 CLI 終態缺失或不唯一")
    return rows[0]


def started(project, start, order, operation, pending):
    """只證明同題優先 CLI 已啟動，不能替代送達、可用性或獨立審查。"""
    import direct_seat as seat
    import check_goal_ledger as ledger
    run = project / ".rsx/run" / start["run_id"]
    for did, item in pending:
        op = item["operation"]
        if op[:5] != operation[:5] or op[6:7] != operation[6:7] or item.get("task_digest") != start["task_digest"]:
            continue
        arm = op[5].removesuffix("-cli")
        if arm not in order["cli"]:
            continue
        try:
            rows = list(_events(project, arm, did))
            launch, = [r for r in rows if r.get("status") == "dispatch_start"]
            if (any("exit" in r and r.get("status") not in ("preflight_done", "repair_done") for r in rows)
                    or not launch.get("dispatch_id") or not launch.get("pid")
                    or launch.get("policy_run_id") != start["run_id"] or launch.get("policy_sha") != start["policy_digest"]
                    or launch.get("command") != {"drift": "drift_hunt"}.get(op[3], op[3])):
                continue
            objects = json.loads(ledger._cas_packet_path(run, did).read_bytes())["objects"]
            context, = [o for o in objects if o.get("role") == "context"]
            inputs = [o for o in objects if o is not context]
            manifest = {o["source_path"]: o["sha256"] for o in inputs}
            if (ledger._seat_packet_digest(seat._reservation_packet(manifest, objects)) != item["packet_sha256"]
                    or any(not ledger._cas_verify(run, obj) for obj in objects)):
                continue
            prompt = seat.reviewer_prompt(start, op[3], Path(context["object_path"]).read_text(encoding="utf-8"), inputs, context)
            if launch["research"] == {"host": order["host"], "dispatch_id": did, "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()}:
                return True
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return False


def _settleable(row):
    return row.get("exit") != EXIT_PAUSE and row.get("status") in {
        "ok", "weak", "ok_partial", "unavailable", "transport_fail", "silent", "rate_limit"}


def rejected_returns(run, stage, kind, manifest, round_key):
    """只採計本版已結清、能回溯至原生終態的拒收。未結清絕不作失敗依據。"""
    import check_goal_ledger as ledger
    # 可能已持有登記鎖。只讀原子發布的權威檔，不重入、也不改帳。
    state = ledger._ledger_lock_path(run).with_suffix(".json")
    authority = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
    # Trust 已保存原件也用 finished_unrecorded，只有未形成原件的原生終態能作為拒收證據。
    closed = {did: item["receipt_sha256"] for did, item in authority.get("reservations", {}).items()
              if item.get("state") == "finished_unrecorded" and item.get("receipt_sha256") and not item.get("artifact")}
    failed = {}
    for did, digest in closed.items():
        try:
            packet = json.loads(ledger._cas_packet_path(run, did).read_text(encoding="utf-8"))
            if packet.get("purpose") != {"stage": stage, "kind": kind}:
                continue
            objects = packet["objects"]
            if {o["source_path"]: o["sha256"] for o in objects if o.get("role") != "context"} != manifest:
                continue
            ctx, = [o for o in objects if o.get("role") == "context"]
            if not round_key or ctx.get("research_round") != round_key:
                continue
            arm = ctx.get("research_profile", "").removesuffix("-cli")
            if arm not in sle_policy.CLI_PROVIDERS:
                continue
            row = _terminal(run.parent.parent.parent, arm, did)
            if _settleable(row) and _digest(row) == digest:
                failed.setdefault(arm, []).append(did)
        except (KeyError, OSError, ValueError, TypeError, AttributeError):
            continue
    return failed


def _validate(row, event, arm, host, prompt):
    model = row.get("native_model")
    family = {"claude": r"claude-(?:sonnet|opus|haiku)[\w.-]*", "codex": r"(?:gpt-|o[34])[\w.-]+",
              "gemini": r"gemini-[\w.-]+"}
    terminal = (row.get("status"), row.get("exit"))
    partial = event.get("governance") == "trust" and terminal in (("weak", EXIT_WEAK), ("ok_partial", 0))
    if (host not in ("codex", "claude", "agy") or arm == sle_policy.HOST_SELF_ARM[host]
            or not isinstance(model, str) or not re.fullmatch(family[arm], model)
            or (terminal != ("ok", 0) and not partial)
            or not row.get("isolation", {}).get("write_restriction_requested")
            or not row.get("dispatch_id") or not row.get("event_id") or not row.get("native_context")
            or row.get("policy_run_id") != event["run_id"] or row.get("policy_sha") != event["policy_digest"]
            or row.get("command") != {"drift": "drift_hunt"}.get(event["kind"], event["kind"])
            or row.get("native_context") != event["context_id"] or model != event["model_id"]
            or row.get("native_report_sha256") != event["report_sha256"]
            or row.get("research") != {"host": host, "dispatch_id": event["dispatch_id"],
                                       "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()}):
        raise ValueError("外部 CLI 執行來源、模型、派發輸入或回程不符")


def problem(receipt, event, arm):
    """閘門重讀原生終態及封存的題目，不信任 caller 傳來的模型名稱或報告。"""
    import direct_seat
    try:
        project = Path(event["project_id"])
        row = _terminal(project, arm, event["dispatch_id"])
        if receipt != _receipt(row, event):
            return "外部 CLI 終態憑據不符"
        objects = event["evidence_objects"]
        context, = [o for o in objects if o.get("role") == "context"]
        path = Path(context["object_path"])
        data = path.read_bytes()
        if (hashlib.sha256(data).hexdigest() != context["sha256"]
                or path != project / ".rsx/evidence/cas-v1" / context["sha256"][:2] / context["sha256"]):
            return "外部 CLI 題目快照不符"
        inputs = [o for o in objects if o.get("role") != "context"]
        if {o["source_path"]: o["sha256"] for o in inputs} != event["evidence_manifest"]:
            return "外部 CLI 證據不符"
        question = data.decode().replace("\r\n", "\n").replace("\r", "\n")
        prompt = direct_seat.reviewer_prompt(event, event["kind"], question, inputs, context)
        _validate(row, event, arm, context["research_order"]["host"], prompt)
    except (AttributeError, KeyError, TypeError, ValueError, OSError) as exc:
        return f"外部 CLI 無法核實：{exc}"
    return None


def _receipt(row, event=None):
    native = {"status": row["status"], "exit": row["exit"]} if (event or {}).get("governance") == "trust" else {}
    return {**native, "event_id": row["event_id"], "sha256": _digest(row),
            "basis": "process-init" if row["arm"] == "claude" else "process-model-argument"}


def invoke(arm, prompt, project, start, a):
    """Direct Seat 已登記實質輪次，Council 以對應命令重驗本輪政策與即時資源。"""
    host = a.research_host
    if arm not in sle_policy.CLI_PROVIDERS or host not in ("codex", "claude", "agy") or arm == sle_policy.HOST_SELF_ARM[host]:
        raise ValueError("不可派發同宿主或未知 CLI")
    command = "drift_hunt" if a.kind == "drift" else a.kind
    with tempfile.TemporaryDirectory(prefix="sle-native-") as temp:
        path = Path(temp) / "prompt.md"
        path.write_bytes(prompt.encode())
        args = [sys.executable, str(Path(__file__).with_name("council.py")), "--cwd", str(project),
                "--arm", arm, "--policy-host", host, "--policy-run-id", start["run_id"], "--command", command,
                "--policy-stage", command, "--prompt-file", str(path), "--scan-root", str(project / ".rsx/evidence/cas-v1")]
        done = subprocess.run(args, cwd=project, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env={**os.environ, "PYTHONIOENCODING": "utf-8", "SLE_RESEARCH_DISPATCH_ID": a.dispatch_id})
    row = _terminal(project, arm, a.dispatch_id)
    if not _settleable(row) or done.returncode != row.get("exit"):
        raise RuntimeError("CLI 暫停或狀態不明，不可自動重派")
    text = done.stdout.strip()
    model, context_id = row.get("native_model"), row.get("native_context")
    try:
        _validate(row, {**start, "kind": a.kind, "dispatch_id": a.dispatch_id, "model_id": model,
                        "context_id": context_id, "report_sha256": hashlib.sha256(text.encode()).hexdigest()},
                  arm, host, prompt)
    except ValueError as exc:
        raise FinishedError(f"{arm} 終態 {row.get('status')} 未計席：{exc}", row) from exc
    return {"result": text, "session_id": context_id, "modelUsage": {model: {}}, "cli_receipt": _receipt(row, start),
            "usage": row.get("token_usage"), "partial": row["status"] != "ok"}


def _self_check():
    """離線回放原生日誌，核對錯誤來源、跨次重播、錯誤模型及封存內容。"""
    import direct_seat
    from types import SimpleNamespace
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp)
        root = project / ".rsx/run/council"
        root.mkdir(parents=True)
        digest = hashlib.sha256(b"prompt").hexdigest()
        context = project / ".rsx/evidence/cas-v1" / digest[:2] / digest
        context.parent.mkdir(parents=True)
        context.write_bytes(b"prompt")
        objects = [{"source_path": "a", "sha256": "h", "object_path": "sealed"},
                   {"role": "context", "research_order": {"host": "codex"},
                    "object_path": str(context), "sha256": digest}]
        prompt = "prompt\n\n證據檔（唯讀）：\nsealed" + direct_seat.FINDINGS_INSTRUCTION
        a = SimpleNamespace(research_host="codex", dispatch_id="dispatch-1", kind="muse")
        start = {"run_id": "r", "policy_digest": "policy"}
        event = {**start, "kind": "muse", "dispatch_id": a.dispatch_id, "project_id": str(project),
                 "evidence_objects": objects, "evidence_manifest": {"a": "h"}, "model_id": "claude-sonnet-5-5",
                 "context_id": "independent", "report_sha256": hashlib.sha256(b"response").hexdigest()}
        row = {"status": "ok", "exit": 0, "arm": "claude", "command": "muse", "event_id": "e", "dispatch_id": "c",
               "policy_run_id": "r", "policy_sha": "policy", "native_context": "independent",
               "native_model": event["model_id"], "native_report_sha256": event["report_sha256"],
               "research": {"host": "codex", "dispatch_id": a.dispatch_id,
                            "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()},
               "isolation": {"write_restriction_requested": True}}
        path = root / "log.claude.jsonl"
        path.write_text("\n".join(json.dumps({**row, "status": status})
                                  for status in ("preflight_done", "repair_done", "ok")))
        with patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="response\n")):
            obj = invoke("claude", prompt, project, start, a)
        receipt = obj["cli_receipt"]
        assert problem(receipt, event, "claude") is None
        old_text = "prompt\n\n證據檔（唯讀）：\nsealed\n\n請明示實讀範圍、證據、判斷、問題及限制。可用自然語言，未完成的部分請註明。"
        old = {**row, "research": {**row["research"], "prompt_sha256": hashlib.sha256(old_text.encode()).hexdigest()}}
        old_event = {**event, "governance": "trust"}
        path.write_text(json.dumps(old))
        assert problem(_receipt(old, old_event), old_event, "claude") is None
        path.write_text(json.dumps(row))
        for key in ("dispatch_id", "run_id", "model_id", "policy_digest", "context_id", "report_sha256"):
            assert problem(receipt, {**event, key: "wrong"}, "claude")
        for arm, host, model in (("codex", "agy", "gpt-5.5"), ("gemini", "claude", "gemini-3-pro")):
            native = {**row, "arm": arm, "native_model": model, "research": {**row["research"], "host": host}}
            _validate(native, {**event, "model_id": model}, arm, host, prompt)
        for invalid in ({"native_model": "edu-main"}, {"status": "ok_partial"}, {"isolation": {}}):
            bad = {**row, **invalid}
            path.write_text(json.dumps(bad))
            assert problem(_receipt(bad), {**event, "model_id": bad["native_model"]}, "claude")
        path.write_text(json.dumps(row))
        context.write_bytes(b"changed")
        assert problem(receipt, event, "claude")

    # 真實的政策鎖、派發預約與帳本。只替代外部程式可見性、資源觀測及原生進程回程。
    import contextlib
    import io
    import check_goal_ledger as ledger
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
        "SLE_POLICY_GLOBAL": str(Path(tmp) / "global.json"), "SLE_POLICY_SET": ""
    }):
        project = Path(tmp).resolve()
        (project / ".rsx/run/council").mkdir(parents=True)
        run = project / ".rsx/run/goal-native"
        parse = direct_seat._parser().parse_args
        # 後段要驗證 CLI 兩次拒收後的合法補位，僅對這個臨時專案明示許可。
        policy_file = Path(tmp) / "global.json"
        allow = json.dumps({"consent": {"cli_fallback": "allow"}})
        policy_file.write_text(allow, encoding="utf-8")
        policy_sha = sle_policy.lock(project, run.name)["sha"]
        admission = direct_seat.admit(parse([
            "admit", "--host", "codex", "--cwd", str(project), "--run-id", run.name,
            "--policy-digest", policy_sha, "--profile", "claude-cli", "--profile", "codex-subagent",
        ]), probe=lambda _: (True, "離線可見性"))
        initial, question, prompt_file = (project / n for n in ("initial.md", "neutral.muse.md", "prompt.md"))
        for p in (initial, question, prompt_file):
            p.write_text(p.name, encoding="utf-8")
        assert ledger.main(["start", "--run", str(run), "--ledger-schema", "v2", "--run-id", run.name,
                            "--project-id", str(project), "--policy-digest", policy_sha,
                            "--contract-floor-digest", "a" * 64, "--initial-evidence", str(initial),
                            "--admission-artifact", admission["admission"]]) == 0
        obs = {"cli": {key: {"status": "unknown" if key == "claude" else "exhausted"}
                        for key in sle_policy.CLI_PROVIDERS}, "web": {}, "hard_pauses": [], "recent_cli_failures": {}}

        malformed = False

        def fake_cli(argv, **kw):
            assert Path(argv[1]).name == "council.py" and argv[argv.index("--arm") + 1] == "claude"
            assert argv[argv.index("--policy-run-id") + 1] == run.name
            body = Path(argv[argv.index("--prompt-file") + 1]).read_bytes()
            reply = '候選方案可進一步檢驗。\n' + chr(96)*3 + 'json\n{"findings": []}\n' + chr(96)*3
            if malformed:
                reply = "未附結構化意見"
            native = {**row, "policy_run_id": run.name, "policy_sha": policy_sha,
                      "native_report_sha256": hashlib.sha256(reply.encode()).hexdigest(), "research": {
                          "host": argv[argv.index("--policy-host") + 1],
                          "dispatch_id": kw["env"]["SLE_RESEARCH_DISPATCH_ID"],
                          "prompt_sha256": hashlib.sha256(body).hexdigest()}}
            with (project / ".rsx/run/council/log.claude.jsonl").open("a", encoding="utf-8") as stream:
                for status in ("preflight_done", "repair_done", "ok"):
                    stream.write(json.dumps({**native, "status": status}) + "\n")
            return SimpleNamespace(returncode=0, stdout=reply + "\n")

        with patch.object(sle_policy, "live_resource_observation", return_value=obs), \
                patch.object(subprocess, "run", side_effect=fake_cli):
            out = direct_seat.run(parse(["run", "--cwd", str(project), "--run", str(run), "--kind", "muse",
                                         "--profile", "claude-cli", "--evidence", str(question),
                                         "--prompt-file", str(prompt_file)]))
        assert ledger.main(["record-seat", "--run", str(run), "--artifact", out["artifact"]]) == 0
        with contextlib.redirect_stdout(io.StringIO()) as output:
            assert ledger.main(["pre-freeze", "--run", str(run)]) == 2
        state = json.loads(output.getvalue())
        assert not state["ready"] and "1 席（claude×1）" in state["seats"]["第一關 muse"], state
        print("研究 CLI 離線整合核對：", state["seats"])
        malformed = True
        question.write_text("另一版問題", encoding="utf-8")
        args = ["--cwd", str(project), "--run", str(run), "--round", "2", "--kind", "muse",
                "--evidence", str(question), "--prompt-file", str(prompt_file)]
        with patch.object(sle_policy, "live_resource_observation", return_value=obs), patch.object(
                subprocess, "run", side_effect=fake_cli):
            for _ in range(sle_policy.CLI_RETRY_LIMIT):
                try:
                    direct_seat.run(parse(["run", "--profile", "claude-cli", *args]))
                except (SystemExit, ValueError):
                    pass
                else:
                    raise AssertionError("錯誤格式不可計席")
            policy_file.write_text(json.dumps({"consent": {"cli_fallback": "deny"}}), encoding="utf-8")
            try:
                direct_seat.preflight(parse(["preflight", "--profile", "codex-subagent", *args]))
            except sle_policy.PolicyError as exc:
                assert "consent.cli_fallback" in str(exc), exc
            else:
                raise AssertionError("鎖後已撤銷降級授權，不能再派補位")
            policy_file.write_text(allow, encoding="utf-8")
            probe = direct_seat.preflight(parse(["preflight", "--profile", "codex-subagent", *args]))
            order = probe["evidence_objects"][-1]["research_order"]
            assert order["failures"]["claude"]["status"] == "finished_unrecorded"
            assert not order["school_allowed"]
            skipped = sle_policy.research_order(project, run.name, "codex", "muse", [], 2, admitted=set())
            assert not skipped["cli"] and not skipped["school_allowed"]
    for status in ("watchdog_fired", "orphan_reap_failed", "pause", "other"):
        assert not _settleable({"status": status, "exit": EXIT_PAUSE})
    assert not _settleable({"status": "weak", "exit": EXIT_PAUSE})
    print("research_cli self-check OK")


if __name__ == "__main__" and sys.argv[1:] == ["--self-check"]:
    _self_check()
