"""隔離的收送測試。使用合成回程，無外部服務，不能取代科研資格核對。"""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_goal_ledger as ledger
import direct_seat as seat
import sle_policy as policy
import web_seat_core as web


@pytest.fixture
def research(tmp_path, monkeypatch):
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(tmp_path / "global.json"))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    run = tmp_path / ".rsx/run/topic"
    run.mkdir(parents=True)
    def offline(*args, **kwargs):
        assert not kwargs.get("probe_cli") and not kwargs.get("probe_web")
        return {"policy_run_id": run.name, "cli": {}, "web": {}, "hard_pauses": {}}
    monkeypatch.setattr(policy, "live_resource_observation", offline)
    policy.lock(tmp_path, run.name, ["governance.mode=trust", "council.seats.claude.enabled=false",
                                    "council.seats.gemini.enabled=false", "consent.web_transfer=allow"], host="codex")
    for name in ("evidence", "prompt"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    return run


def test_three_stages_without_mechanical_qualification(research):
    run = research
    cwd = run.parents[2]
    parse = seat._parser().parse_args
    scope = ["--cwd", str(cwd), "--run", str(run)]
    evidence = cwd / "evidence"
    for stage, kind in [("design", "muse"), ("design", "review"), ("design", "drift"),
                        ("conclusion", "review"), ("close", "drift")]:
        inputs = [str(evidence)]
        if kind == "drift":
            inputs.append(seat.inventory(parse(["inventory", *scope]))["inventory_file"])
        for i in range(2):
            did = f"{stage}-{kind}-{i}"
            args = [*scope, "--profile", "codex-subagent", "--kind", kind, "--stage", stage,
                    "--prompt-file", str(cwd / "prompt"), "--dispatch-id", did, "--evidence", *inputs]
            item = seat.preflight(parse(["preflight", *args]))
            assert item["reservation"]["state"] == "send_uncertain"
            assert not (run / "ledger.jsonl").exists()
            report = cwd / (did + ".md")
            start = datetime.now(timezone.utc).isoformat()
            report.write_text("重大問題，請修正。" if i else '合成報告 ' + did + '\n```json\n{"findings": []}\n```\n', encoding="utf-8")
            answer = parse(["from-host-agent", *args, "--report", str(report), "--agent-type", "verifier",
                            "--model", "test-model", "--agent-id", did, "--started", start])
            out = seat.from_host_agent(answer)
            assert out["governance"] == "trust" and "record-seat" not in out["next"]
            artifact = json.loads(Path(out["artifact"]).read_bytes())
            if i:
                assert artifact["unresolved_blocking_findings"] is None
            assert "causation_ids" not in artifact and artifact["authorization"]["status"] == "requires_review"
            with pytest.raises(SystemExit, match="reservation"):
                seat.from_host_agent(answer)
    with ledger._ledger_lock(run) as state:
        assert len(state["reservations"]) == 10
        for did, row in state["reservations"].items():
            assert row["state"] == ("finished_unrecorded" if did.endswith("-1") else "recorded")
            assert "ledger_sha256" not in row
    assert not (run / "ledger.jsonl").exists()
    report.write_text("已改", encoding="utf-8")
    with pytest.raises(SystemExit, match="改變"):
        seat.inventory(parse(["inventory", *scope]))


def test_task_handoff_reuses_authority_and_rejects_old_host(research):
    original = research
    following = original.parent / "next"
    following.mkdir()
    policy.lock(original.parents[2], following.name, task_id=original.name, host="claude")
    assert ledger._ledger_lock_path(original) == ledger._ledger_lock_path(following)

    def reserve(run, did):
        ctx = ledger.trust_context(run)
        return ledger.reserve_dispatch(run, dispatch_id=did, ledger_sha256=None, task_digest=ctx["task_digest"],
            policy_digest=ctx["policy_digest"], packet_sha256="2" * 64,
            operation=[run.name, "one", "design", "review", 1, "codex-cli"])

    reserve(original, "first")
    log = original / "work.md"
    log.write_text("核對前任結果及未決派發", encoding="utf-8")
    digest = ledger._sha(log)
    with pytest.raises(ValueError, match="主持權"):
        reserve(following, "second")
    with pytest.raises(ValueError, match="未決"):
        ledger.handoff_dispatch(original, following, log, digest)
    ledger.settle_dispatch(original, dispatch_id="first", state="not_sent")
    with pytest.raises(ValueError, match="主持權"):
        reserve(following, "second")
    with pytest.raises(ValueError, match="交接紀錄"):
        ledger.handoff_dispatch(original, following, log, "0" * 64)
    assert seat.main(["handoff", "--run", str(original), "--to-run", str(following),
                      "--work-log", str(log), "--sha256", digest]) == 0
    with pytest.raises(ValueError, match="主持權"):
        reserve(original, "preempt")
    assert reserve(following, "second")["generation"] == 1
    with pytest.raises(ValueError, match="主持權"):
        reserve(original, "late")
    with pytest.raises(ValueError):
        ledger.claim_dispatch_send(original, dispatch_id="first", recheck=True)


def test_trust_cannot_create_guarded_records(research):
    from types import SimpleNamespace
    args = SimpleNamespace(run=research, cwd=research.parents[2], run_id=research.name, required_seats=None,
                           policy_digest=ledger.trust_context(research)["policy_digest"])
    with pytest.raises(SystemExit, match="Trust"):
        seat.admit(args)
    assert ledger._start_seats(args, research.name, args.policy_digest) is None
    assert not (research / "ledger.jsonl").exists()


def test_missing_or_guarded_lock_is_not_trust(research):
    run = research
    cwd = run.parents[2]
    for key in ("missing", "guarded"):
        if key == "guarded":
            policy.lock(cwd, key, host="codex")
        with pytest.raises(ValueError):
            ledger.trust_context(run.parent / key)


@pytest.mark.parametrize("status,code", [("ok", 0), ("weak", 5), ("ok_partial", 0)])
def test_cli_receipt_without_ledger(research, monkeypatch, status, code):
    import hashlib
    from types import SimpleNamespace
    import research_cli
    project = research.parents[2]
    run = research.parent / "cli"
    run.mkdir()
    (run.parent / "council").mkdir()
    locked = policy.lock(project, run.name, ["governance.mode=trust", "council.seats.gemini.enabled=false"], host="codex")
    obs = {"cli": {"claude": {"status": "unknown"}}, "web": {}, "hard_pauses": [], "recent_cli_failures": {}}
    monkeypatch.setattr(policy, "live_resource_observation", lambda *a, **kw: obs)
    calls = []

    def fake_cli(argv, **kw):
        assert Path(argv[1]).name == "council.py" and argv[argv.index("--arm") + 1] == "claude"
        body = Path(argv[argv.index("--prompt-file") + 1]).read_bytes()
        did = kw["env"]["SLE_RESEARCH_DISPATCH_ID"]
        calls.append(did)
        reply = '判準未涵蓋零值，不予通過。'
        row = {"status": status, "exit": code, "arm": "claude", "command": "muse", "event_id": "e", "dispatch_id": "c",
               "policy_run_id": run.name, "policy_sha": locked["sha"], "native_context": "independent",
               "native_model": "claude-sonnet-5-5", "native_report_sha256": hashlib.sha256(reply.encode()).hexdigest(),
               "research": {"host": "codex", "dispatch_id": did, "prompt_sha256": hashlib.sha256(body).hexdigest()},
               "isolation": {"write_restriction_requested": True}}
        (run.parent / "council/log.claude.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
        return SimpleNamespace(returncode=code, stdout=reply + "\n")

    monkeypatch.setattr(research_cli.subprocess, "run", fake_cli)
    args = seat._parser().parse_args(["run", "--cwd", str(project), "--run", str(run), "--kind", "muse",
                                      "--profile", "claude-cli", "--evidence", str(project / "evidence"),
                                      "--prompt-file", str(project / "prompt")])
    result = seat.run(args)
    item = json.loads(Path(result["artifact"]).read_bytes())
    assert item["unresolved_blocking_findings"] is None and "不予通過" in Path(item["report"]).read_text(encoding="utf-8")
    assert item["cli_receipt"]["sha256"] and calls == [item["dispatch_id"]]
    native = json.loads((run.parent / "council/log.claude-cli.jsonl").read_bytes())
    assert (native["status"], native["exit"], native["outcome"]) == (status, code, "OK_PARTIAL")
    assert (item["cli_receipt"]["status"], item["cli_receipt"]["exit"]) == (status, code)
    with ledger._ledger_lock(run) as authority:
        assert authority["reservations"][calls[0]]["state"] == "finished_unrecorded"
    assert not (run / "ledger.jsonl").exists()


def test_abandon_unknown_allows_only_independent_work(research):
    from types import SimpleNamespace
    run = research
    next_run = run.parent / "next"
    next_run.mkdir()
    policy.lock(run.parents[2], next_run.name, task_id=run.name, host="claude")

    def reserve(root, did, unit):
        ctx = ledger.trust_context(root)
        args = SimpleNamespace(unit=unit, stage="design", kind="review", profile="claude-cli")
        return ledger.reserve_dispatch(root, dispatch_id=did, ledger_sha256=None, task_digest=ctx["task_digest"],
                                       policy_digest=ctx["policy_digest"], packet_sha256="2" * 64,
                                       operation=seat._operation(ctx, args))

    reserve(run, "one", "A")
    with pytest.raises(ValueError, match="現任"):
        ledger.abandon_effect(next_run, dispatch_id="one", actor="fixture", reason="fixture")
    assert ledger.main(["abandon-effect", "--run", str(run), "--dispatch-id", "one",
                        "--actor", "fixture", "--reason", "離線中斷"]) == 0
    assert not (run / "ledger.jsonl").exists()
    log = run.parents[2] / "evidence"
    ledger.handoff_dispatch(run, next_run, log, ledger._sha(log))
    with pytest.raises(ValueError, match="放棄"):
        reserve(next_run, "other-id", "ａ")
    assert reserve(next_run, "independent", "B")["generation"] == 1


@pytest.mark.parametrize("same_id", [True, False])
def test_parallel_owner_claims_once_and_restart_cannot_resend(research, same_id):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    run = research
    first = ledger.trust_context(run)
    barrier = Barrier(2)

    def claim(index):
        barrier.wait(timeout=15)
        did = "same" if same_id else f"id-{index}"
        try:
            return ledger.reserve_dispatch(run, dispatch_id=did, ledger_sha256=None, task_digest=first["task_digest"],
                    policy_digest=first["policy_digest"], packet_sha256="2" * 64,
                    operation=[run.name, "one", "design", "review", 1, "claude-cli"])["state"]
        except ValueError as exc:
            assert "未決" in str(exc)
            return "denied"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(claim, range(2))) == ["denied", "send_uncertain"]
    with ledger._ledger_lock(run) as state:
        did, = state["reservations"]
    with pytest.raises(ValueError, match="claimed"):
        ledger.claim_dispatch_send(run, dispatch_id=did)


def test_bound_hard_pause_survives_handoff(research):
    old = research
    new = old.parent / "second"
    new.mkdir()
    project = old.parents[2]
    policy.lock(project, new.name, task_id=old.name, host="claude")
    log = project / "evidence"
    ledger.handoff_dispatch(old, new, log, ledger._sha(log))
    start = ledger.trust_context(new)
    path = old.parent / "council/log.claude.jsonl"
    path.parent.mkdir()
    row = {"command": "review", "policy_run_id": old.name, "status": "pause"}
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="硬煞車"):
        seat._hard_pause(project, start, "review")
    seat._hard_pause(project, start, "muse")
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(dict(row, status="ok")) + "\n")
    seat._hard_pause(project, start, "review")


def test_unsettled_operation_cannot_change_id(research):
    run = research
    ctx = ledger.trust_context(run)
    args = dict(ledger_sha256=None, task_digest=ctx["task_digest"], policy_digest=ctx["policy_digest"],
                packet_sha256="2" * 64, operation=[run.name, "one", "design", "review", 1, "claude-cli"])
    ledger.reserve_dispatch(run, dispatch_id="one", **args)
    with pytest.raises(ValueError, match="未決"):
        ledger.reserve_dispatch(run, dispatch_id="two", **args)
    with pytest.raises(ValueError):
        ledger.claim_dispatch_send(run, dispatch_id="one")
    assert not (run / "ledger.jsonl").exists()

def test_same_evidence_cannot_reset_unit_after_abandonment(research):
    run = research
    cwd = run.parents[2]
    parse = seat._parser().parse_args
    def submit(did, unit, evidence, round_no=1):
        return seat.preflight(parse(["preflight", "--cwd", str(cwd), "--run", str(run),
                        "--kind", "review", "--profile", "codex-subagent", "--unit", unit,
                        "--round", str(round_no), "--dispatch-id", did, "--prompt-file", str(cwd / "prompt"),
                        "--evidence", str(evidence)]))
    evidence = cwd / "evidence"
    submit("case-r2-first", "A", evidence)
    renamed = cwd / "renamed"
    renamed.write_bytes(evidence.read_bytes())
    with pytest.raises((ValueError, SystemExit), match="未決|放棄|命題"):
        submit("case-r2-second", "A2", renamed)
    ledger.abandon_effect(run, dispatch_id="case-r2-first", actor="fixture", reason="中斷且確認無在途，未知送達")
    with pytest.raises((ValueError, SystemExit), match="未決|放棄|命題"):
        submit("case-r2-after", "A2", renamed, 2)
    renamed.write_text("另一命題的獨立判準", encoding="utf-8")
    assert submit("independent", "B", renamed)["status"] == "preflight_pass"


def test_host_parallel_slots_cannot_expand_seat_count(research):
    run = research
    cwd = run.parents[2]
    def prepare(did, slot):
        return seat.preflight(seat._parser().parse_args(["preflight", "--cwd", str(cwd), "--run", str(run),
               "--kind", "muse", "--profile", "codex-subagent", "--seat-index", str(slot),
               "--dispatch-id", did, "--prompt-file", str(cwd / "prompt"), "--evidence", str(cwd / "evidence")]))
    for index in (1, 2):
        assert prepare("parallel-" + str(index), index)["status"] == "preflight_pass"
    with pytest.raises((ValueError, SystemExit), match="未決"):
        prepare("case-r2-duplicate", 2)
    with pytest.raises(SystemExit, match="席"):
        prepare("case-r2-extra", 3)


def test_closure_uses_generation_not_caller_round():
    key = ["origin", "A", "closure", "review", 1, "claude-cli", "snapshot", 1]
    row = {"operation": key, "generation": 0, "state": "abandoned"}
    changed = [*key[:4], 99, key[5], "new snapshot", 1]
    assert ledger._conflicting_dispatch(row, changed, 0)
    assert ledger._conflicting_dispatch(row, key, 2)
    assert not ledger._conflicting_dispatch(row, changed, 2)
    assert ledger._conflicting_dispatch(dict(row, operation=key[:6]), changed, 0)


def test_format_is_not_a_decision():
    for raw in ("有反例，請退回。", '{"findings":[{"severity":"?"}]}', "incomplete-verification"):
        with pytest.raises(SystemExit):
            seat.parse_findings(raw, start={"governance": "guarded"})
        assert seat.parse_findings(raw, start={"governance": "trust"}) is None
    with pytest.raises(SystemExit):
        seat.parse_findings("   ", start={"governance": "trust"})

def test_trust_arm_threshold(tmp_path, monkeypatch):
    import sys
    import council
    import council_arms as arms
    prompt = tmp_path / "scope.md"
    prompt.write_text("請讀指定檔案。", encoding="utf-8")
    monkeypatch.setattr(policy, "check_cli_dispatch", lambda *a, **k: None)
    monkeypatch.setattr(policy, "check_round_budget", lambda *a, **k: None)
    monkeypatch.setattr(arms, "announce_dispatch", lambda *a, **k: None)
    monkeypatch.setattr(arms, "MIN_VERDICT_CHARS", arms.DEFAULT_MIN_CHARS)
    monkeypatch.setattr(council, "run_arm", lambda *a, **k: 0)
    for mode, extra, expected in [("trust", [], 0), ("trust", ["--min-chars", "8"], 8), ("guarded", [], 50)]:
        monkeypatch.setattr(arms, "POLICY_RESULT", policy.resolve(tmp_path, sets=["governance.mode=" + mode]))
        monkeypatch.setattr(sys, "argv", ["council.py", "--arm", "gemini", "--command", "review",
                            "--policy-host", "codex", "--cwd", str(tmp_path), "--prompt-file", str(prompt),
                            "--scan-root", str(tmp_path), "--tier", "normal", *extra])
        assert council.main() == 0
        assert arms.MIN_VERDICT_CHARS == expected


def test_claude_tool_error_preserves_only_completed_answer(monkeypatch):
    import council_arms as arms
    response = arms._claude_result(json.dumps({"type": "result", "subtype": "success", "terminal_reason": "completed",
                                              "is_error": True, "stop_reason": "end_turn", "result": "未執行測試，有兩項問題。"}))
    monkeypatch.setattr(arms, "POLICY_RESULT", {"policy": {"governance": {"mode": "trust"}}})
    assert arms._trust_partial(response)
    for field, value in [("stop_reason", "max_tokens"), ("subtype", "error"), ("result", " ")]:
        assert not arms._trust_partial({**response, field: value})
    monkeypatch.setattr(arms, "POLICY_RESULT", {"policy": {"governance": {"mode": "guarded"}}})
    assert not arms._trust_partial(response)
