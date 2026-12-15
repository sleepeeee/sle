"""合成 Guarded 回程，僅走本機鎖、原件與登記流程，不呼叫模型。"""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_goal_ledger as ledger
import direct_seat as seat
import sle_policy as policy
import web_seat_core as web


def permission(root, allow=True):
    settings = {"setup": {"confirmed": True}, "consent": {"web_transfer": "allow" if allow else "deny",
                "cli_fallback": "allow", "paid_resources": "allow"},
                "council": {"fallback": {"custom_backends": ["school-agent"] if allow else []}}}
    (root / "global.json").write_text(json.dumps(settings), encoding="utf-8")


@pytest.fixture
def guarded(tmp_path, monkeypatch):
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(tmp_path / "global.json"))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    permission(tmp_path)
    run = tmp_path / ".rsx/run/topic"
    run.mkdir(parents=True)
    for name in ("evidence", "prompt"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    digest = policy.lock(tmp_path, run.name)["sha"]
    parse = seat._parser().parse_args
    adm = seat.admit(parse(["admit", "--cwd", str(tmp_path), "--run-id", run.name, "--policy-digest", digest,
                           "--profile", "school-agent", "--profile", "chatgpt-web"]), probe=lambda _: (True, "離線替身"))
    assert ledger.main(["start", "--run", str(run), "--ledger-schema", "v2", "--run-id", run.name,
                        "--project-id", str(tmp_path.resolve()), "--contract-floor-digest", "c" * 64,
                        "--policy-digest", digest, "--initial-evidence", str(tmp_path / "evidence"),
                        "--admission-artifact", adm["admission"]]) == 0
    return run


@pytest.mark.parametrize("when", ["before", "after", "missing"])
def test_web_completion_permission(guarded, when):
    run, root = guarded, guarded.parents[2]
    start = ledger._ledger(run)[0]
    did = "dispatch-001"
    sent = ledger._cas_capture(run, root / "evidence", dispatch_id=did, parents=[start["event_id"]])
    ledger._cas_write_packet(run, did, [sent])
    digests = {sent["object_path"]: sent["sha256"]}
    with web.gateway_dispatch_context(str(run)):
        transport = web.capture_transport(did, "核對證據", digests, "chatgpt-web")
        web.reserve_research_dispatch(did, "chatgpt-web", transport)
        web.settle_research_dispatch(did, "send_uncertain")
    council = run.parent / "council"
    (council / "web").mkdir(exist_ok=True)
    report = council / "web" / f"{did}.reply1.txt"
    report.write_bytes(json.dumps({"dispatch_id": did, "findings": []}).encode())
    state = {"research_run": str(run), "policy_run_id": run.name, "policy_sha": start["policy_digest"],
             "request": {"dispatch_id": did, "command": "review", "change": "offline", "round": 1},
             "started": ledger._now(), "expected_phase": "independent", "request_sha256": transport[0]["sha256"],
             "input_digests": digests, "transport_evidence_objects": transport,
             "replies": [{"reply_id": "reply1", "sha256": ledger._sha(report)}]}
    if when == "before":
        permission(root, False)
    row = web.build_log_row(state, seat="chatgpt", source="chatgpt-web", now=ledger._now(),
                            status="ok", outcome="COMPLETE", reply_id="reply1",
                            reviewer={"context_id": "ctx-001", "model": "GPT-6.2"})
    if when == "missing":
        del row["completion_authorization"]
    if when == "after":
        permission(root, False)
    if when == "before":
        permission(root, True)  # 撤權後才完成的回程，重新同意也不能追認。
    (council / "web" / f"{did}.json").write_text(json.dumps(state), encoding="utf-8")
    (council / "log.chatgpt.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    result = seat.from_log(seat._parser().parse_args([
        "from-log", "--cwd", str(root), "--run", str(run), "--profile", "chatgpt-web", "--kind", "review",
        "--dispatch-id", did, "--report", str(report), "--evidence", sent["object_path"]]))
    artifact = json.loads(Path(result["artifact"]).read_bytes())
    assert artifact["report_sha256"] == ledger._sha(report)
    assert artifact["authorization"]["status"] == {"before": "denied", "after": "ok", "missing": "unknown"}[when]
    assert ledger.main(["record-seat", "--run", str(run), "--artifact", result["artifact"]]) == (0 if when == "after" else 2)
    with ledger._ledger_lock(run) as authority:
        assert authority["reservations"][did]["state"] == ("recorded" if when == "after" else "finished_unrecorded")


@pytest.mark.parametrize("case", ["incomplete", "malformed", "model", "revoked", "interrupted"])
def test_school_terminal_return(guarded, case):
    run, root = guarded, guarded.parents[2]
    args = seat._parser().parse_args(["run", "--cwd", str(root), "--run", str(run), "--profile", "school-agent",
                                     "--kind", "review", "--prompt-file", str(root / "prompt"),
                                     "--evidence", str(root / "evidence")])
    result = {"incomplete": "status: incomplete-verification", "malformed": "沒有結構化回程"}.get(case, '{"findings":[]}')
    obj = {"terminal_reason": "completed", "result": result, "modelUsage": {"other" if case == "model" else "edu-main": {}},
           "session_id": "ctx-001", "usage": {"output_tokens": 7}}

    def agent(*_):
        if case == "interrupted":
            raise TimeoutError("未收件")
        if case == "revoked":
            permission(root, False)
        return obj

    if case == "revoked":
        assert seat.run(args, agent=agent)["status"] == "finished_unrecorded"
    else:
        with pytest.raises({"interrupted": TimeoutError, "model": RuntimeError}.get(case, SystemExit)):
            seat.run(args, agent=agent)
    assert seat._effective_rounds(root) == 1
    with ledger._ledger_lock(run) as authority:
        receipt = authority["reservations"][args.dispatch_id]
        assert receipt["state"] == ("send_uncertain" if case == "interrupted" else "finished_unrecorded")
    assert not any(item["event"] == "direct-seat" for item in ledger._ledger(run))
    if case != "interrupted":
        raw = run.parent / "council/direct-seat" / f"{args.dispatch_id}.report.json"
        assert json.loads(raw.read_bytes())["response"] == obj
        assert raw.with_suffix(".md").read_text(encoding="utf-8") == result
        if case != "revoked":
            assert receipt["receipt_sha256"] == ledger._sha(raw)


@pytest.mark.parametrize("stage,expected", [("plan", "denied"), ("ship", "ok"), ("drift_hunt", "ok"), (None, "unknown"), ("muse", "unknown")])
def test_web_phase_revocation_and_legacy_return(guarded, stage, expected):
    config = guarded.parents[2] / "global.json"
    doc = json.loads(config.read_text())
    doc["council"]["dispatch"] = {"chatgpt": {"plan": "off"}}
    config.write_text(json.dumps(doc))
    record = {}
    request = {"command": "drift_hunt", "dispatch_id": "phase-check"}
    context = {"role": "context"}
    if stage in ("plan", "ship"):
        context["policy_stage"] = stage
    ledger._cas_write_packet(guarded, request["dispatch_id"], [context],
                             {"stage": "close" if stage == "ship" else "design", "kind": "drift"})
    if stage:
        request["stage"] = stage
    web.capture_authorization({"research_run": str(guarded), "request": request},
                              record, "chatgpt-web", ledger._now(), "drift_hunt")
    assert record["completion_authorization"]["status"] == expected


@pytest.mark.parametrize("stage", [None, "review", "ship"])
def test_phase_damage_cannot_restore_authority(guarded, stage):
    ledger._cas_write_packet(guarded, "bad-stage", [{"role": "context", "policy_stage": "plan"}],
                             {"stage": "design", "kind": "review"})
    state = {"research_run": str(guarded), "provider": "chatgpt",
             "request": {"command": "review", "stage": stage, "dispatch_id": "bad-stage"},
             "resource_observation": {"decision": {"stage": "plan", "command": "review"}},
             "policy_run_id": guarded.name}
    with pytest.raises(ValueError, match="階段"):
        web._check_send_permission(state, cwd=guarded.parents[2])
    record = {}
    web.capture_authorization(state, record, "chatgpt-web", ledger._now(), "review")
    assert record["completion_authorization"]["status"] == "unknown"
