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
    def no_parse(*args, **kwargs):
        pytest.fail("Trust 不應解析回覆或檢查未完成宣告")
    monkeypatch.setattr(seat, "_incomplete", no_parse)
    monkeypatch.setattr(ledger, "parse_report_findings", no_parse)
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


def test_two_original_replies(research, capsys):
    import wait_council
    cwd = research.parents[2]
    parse = seat._parser().parse_args
    question = "合成資料 A 的 17 次讀值是否全部達到 5？"
    (cwd / "prompt").write_text(question, encoding="utf-8")
    files = [cwd / "criteria.md", *(cwd / f"sample-{i}.txt" for i in range(1, 18))]
    for i, f in enumerate(files):
        f.write_text("下限 5" if not i else str(5 + i % 3), encoding="utf-8")
    seats = []
    for index in (1, 2):
        args = ["--cwd", str(cwd), "--run", str(research), "--profile", "codex-subagent", "--kind", "review",
                "--seat-index", str(index), "--dispatch-id", f"return-case-{index}",
                "--prompt-file", str(cwd / "prompt"), "--evidence", *map(str, files)]
        seat.preflight(parse(["preflight", *args]))
        seats.append(args)
    versions = set()
    for i, text in enumerate(("我核對了 17 筆，最低值為 5，符合含等號的下限。",
                              "第 3 筆恰為 5。依原判準算達標，若改成嚴格大於就不成立。")):
        report = cwd / f"reply-{i+1}.md"
        started = datetime.now(timezone.utc).isoformat()
        report.write_text(text, encoding="utf-8")
        result = seat.from_host_agent(parse(["from-host-agent", *seats[i], "--report", str(report),
            "--agent-type", "verifier", "--model", "test-model", "--agent-id", f"separate-{i}", "--started", started]))
        assert result["status"] == "finished_unrecorded" and "next" not in result
        assert "原文已保存，未抽取結構化意見，請讀原文判斷" in result["guidance"]
        assert "18 份" in result["guidance"] and Path(result["report"]).read_text(encoding="utf-8") == text
        art = json.loads(Path(result["artifact"]).read_bytes())
        assert art["notes"]["findings_basis"] == "not-parsed" and art["model_family"] == "openai"
        versions.add(art["evidence_manifest_sha256"])
        capsys.readouterr()
        assert wait_council.main(["--cwd", str(cwd), "--dispatch-id", result["dispatch_id"], "--status-only"]) == 0
        recovered = json.loads(capsys.readouterr().out)
        assert recovered["artifact"] == result["artifact"] and recovered["report"] == result["report"]
        assert "完成時授權未核實" in seat.trust_guidance(research, result["dispatch_id"], art["evidence_objects"], {})
        assert "未抽取" not in seat.trust_guidance(research, result["dispatch_id"], art["evidence_objects"],
                                              {"status": "denied", "basis": "已撤權"})
    assert len(versions) == 1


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
            assert item["reviewer_prompt"].startswith("prompt\n")
            assert all(path in item["reviewer_prompt"] for path in item["transport_evidence"])
            assert "findings" not in item["reviewer_prompt"]
            assert not (run / "ledger.jsonl").exists()
            report = cwd / (did + ".md")
            start = datetime.now(timezone.utc).isoformat()
            report.write_text("重大問題，請修正。" if i else '合成報告 ' + did + '\n```json\n{"findings": []}\n```\n', encoding="utf-8")
            answer = parse(["from-host-agent", *args, "--report", str(report), "--agent-type", "verifier",
                            "--model", "test-model", "--agent-id", did, "--started", start])
            out = seat.from_host_agent(answer)
            assert out["governance"] == "trust" and out["status"] == "finished_unrecorded"
            assert "next" not in out
            assert out["dispatch_id"] == did and "勿因格式重派" in out["guidance"]
            artifact = json.loads(Path(out["artifact"]).read_bytes())
            assert artifact["unresolved_blocking_findings"] is None
            assert artifact["notes"]["findings_basis"] == "not-parsed"
            assert "causation_ids" not in artifact and artifact["authorization"]["status"] == "requires_review"
            with pytest.raises(SystemExit, match="reservation"):
                seat.from_host_agent(answer)
    with ledger._ledger_lock(run) as state:
        assert len(state["reservations"]) == 10
        for did, row in state["reservations"].items():
            assert row["state"] == "finished_unrecorded"
            assert "ledger_sha256" not in row
    assert not (run / "ledger.jsonl").exists()
    report.write_text("已改", encoding="utf-8")
    with pytest.raises(SystemExit, match="改變"):
        seat.inventory(parse(["inventory", *scope]))


def test_host_prompt_version_and_duplicate_names(research):
    cwd = research.parents[2]
    parse = seat._parser().parse_args
    inputs = []
    for name in ("甲", "乙"):
        path = cwd / name / "證據 1.md"
        path.parent.mkdir()
        path.write_text(name, encoding="utf-8")
        inputs.append(str(path))
    args = ["--cwd", str(cwd), "--run", str(research), "--profile", "codex-subagent", "--kind", "review",
            "--dispatch-id", "host-duplicate", "--prompt-file", str(cwd / "prompt"), "--evidence", *inputs]
    result = seat.preflight(parse(["preflight", *args]))
    prompt = result["reviewer_prompt"]
    for i, path in enumerate(result["transport_evidence"], 1):
        assert f"{i}. 證據 1.md → {path}" in prompt and inputs[i - 1] not in prompt
        assert Path(path).is_absolute() and Path(path).read_bytes() == Path(inputs[i - 1]).read_bytes()
    (cwd / "prompt").write_text("不同題目", encoding="utf-8")
    answer = parse(["from-host-agent", *args, "--report", str(cwd / "evidence"), "--agent-type", "verifier",
                    "--model", "test-model", "--agent-id", "a", "--started", datetime.now(timezone.utc).isoformat()])
    with pytest.raises(SystemExit, match="題目版本"):
        seat.from_host_agent(answer)


@pytest.mark.parametrize("issue", ["none", "version", "missing"])
def test_school_preserves_partial_coverage(research, monkeypatch, issue):
    import time
    cwd = research.parents[2]
    run = research.parent / "school"
    run.mkdir()
    (cwd / "global.json").write_text(json.dumps({"consent": {"cli_fallback": "allow"},
        "council": {"fallback": {"custom_backends": ["school-agent"]}}}), encoding="utf-8")
    policy.lock(cwd, run.name, ["governance.mode=trust", "council.seats.claude.enabled=false",
                                "council.seats.gemini.enabled=false"], host="codex")
    monkeypatch.setattr(policy, "read_capability_receipt", lambda *a: {
        "schema": "sle-runtime-capability/v1", "registry_version": 1, "run_id": run.name, "host": "codex",
        "capability": "subagent", "source": "host-adapter-receipt", "status": "unavailable",
        "tool": policy.RUNTIME_CAPABILITIES["subagent"]["codex"]["tool"],
        "probe_action_id": "a" * 64, "probe_receipt_sha256": "b" * 64,
        "observed_at_epoch": time.time() - 1, "expires_at_epoch": time.time() + 10})
    reply = "incomplete-verification：只讀到第一張圖，有反例。"

    criteria = cwd / "criteria.md"
    criteria.write_text("下限 5", encoding="utf-8")
    def school(prompt, timeout_s, project):
        if issue == "version":
            criteria.write_text("下限 6", encoding="utf-8")
        elif issue == "missing":
            criteria.rename(cwd / "moved.md")
        assert "1. criteria.md → " in prompt and "findings" not in prompt
        return {"terminal_reason": "completed", "session_id": "school-seat",
                "modelUsage": {"edu-main": {}}, "result": reply}

    result = seat.run(seat._parser().parse_args(["run", "--cwd", str(cwd), "--run", str(run),
        "--profile", "school-agent", "--kind", "review", "--prompt-file", str(cwd / "prompt"),
        "--evidence", str(criteria)]), agent=school)
    if issue != "none":
        assert "criteria.md" in result["guidance"] and "未核實前不計席" in result["guidance"]
        assert ("版本不符" if issue == "version" else "缺失") in result["guidance"]
        assert "未抽取" not in result["guidance"]
    assert result["status"] == "finished_unrecorded" and Path(result["report"]).read_bytes() == reply.encode()
    assert json.loads(Path(result["artifact"]).read_bytes())["unresolved_blocking_findings"] is None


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


@pytest.mark.parametrize("status,code", [("ok", 0), ("weak", 5), ("ok_partial", 0), ("caller_error", 2), ("policy_gate", 3), ("started", 2), ("rate_limit", 7)])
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
        assert "1. evidence → " in body.decode() and "findings" not in body.decode()
        assert argv[argv.index("--policy-run-id") + 1] == run.name
        did = kw["env"]["SLE_RESEARCH_DISPATCH_ID"]
        calls.append(did)
        reply = '' if status == 'rate_limit' else '判準未涵蓋零值，不予通過。'
        row = {"status": status, "exit": code, "arm": "claude", "command": "muse", "event_id": "e", "dispatch_id": "c",
               "policy_run_id": run.name, "policy_sha": locked["sha"], "native_context": "independent",
               "native_model": "claude-sonnet-5-5", "native_report_sha256": hashlib.sha256(reply.encode()).hexdigest(),
               "research": {"host": "codex", "dispatch_id": did, "prompt_sha256": hashlib.sha256(body).hexdigest()},
               "isolation": {"write_restriction_requested": True}}
        prefix = ""
        if status == "policy_gate":
            row.update(phase=status, status="unavailable", turn_failed_reason="resource_not_selected")
        if status == "started":
            prefix = json.dumps(dict(row, status="dispatch_start")) + "\n"
            row["status"] = "caller_error"
        (run.parent / "council/log.claude.jsonl").write_text(prefix + json.dumps(row) + "\n", encoding="utf-8")
        return SimpleNamespace(returncode=code, stdout=reply + "\n")

    monkeypatch.setattr(research_cli.subprocess, "run", fake_cli)
    args = seat._parser().parse_args(["run", "--cwd", str(project), "--run", str(run), "--kind", "muse",
                                      "--profile", "claude-cli", "--evidence", str(project / "evidence"),
                                      "--prompt-file", str(project / "prompt")])
    if status == "rate_limit":
        with pytest.raises(SystemExit, match="rate_limit.*未計席"):
            seat.run(args)
        with ledger._ledger_lock(run) as state:
            row = state["reservations"][calls[0]]
            assert row["state"] == "finished_unrecorded" and not row.get("artifact")
        return
    if status in ("started", "caller_error", "policy_gate"):
        with pytest.raises(SystemExit if status != "started" else (RuntimeError, ValueError)):
            seat.run(args)
        with ledger._ledger_lock(run) as state:
            assert state["reservations"][calls[0]]["state"] == ("not_sent" if status != "started" else "send_uncertain")
        return
    result = seat.run(args)
    item = json.loads(Path(result["artifact"]).read_bytes())
    assert item["unresolved_blocking_findings"] is None and "不予通過" in Path(item["report"]).read_text(encoding="utf-8")
    assert ("未抽取結構化意見" in result["guidance"]) == (status != "weak")
    assert item["cli_receipt"]["sha256"] and calls == [item["dispatch_id"]]
    native = json.loads((run.parent / "council/log.claude-cli.jsonl").read_bytes())
    assert (native["status"], native["exit"], native["outcome"]) == (status, code, "OK_PARTIAL")
    assert (item["cli_receipt"]["status"], item["cli_receipt"]["exit"]) == (status, code)
    assert research_cli.problem(item["cli_receipt"], item, "claude") is None
    context = item["evidence_objects"][-1]
    assert research_cli.rejected_returns(run, "design", "muse", item["evidence_manifest"], context["research_round"]) == {}
    context.pop("research_prompt")
    assert research_cli.problem(item["cli_receipt"], item, "claude")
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


def test_trust_parallel_host_neither_counts_nor_replaces_cli(research, monkeypatch):
    import research_cli
    cwd = research.parents[2]
    run = research.parent / "parallel"
    run.mkdir()
    policy.lock(cwd, run.name, ["governance.mode=trust", "council.seats.gemini.enabled=false"], host="codex")
    obs = {"cli": {"claude": {"status": "unknown"}}, "web": {}, "hard_pauses": [], "recent_cli_failures": {}}
    monkeypatch.setattr(policy, "live_resource_observation", lambda *a, **k: obs)
    parse = seat._parser().parse_args
    scope = ["--cwd", str(cwd), "--run", str(run), "--kind", "review", "--evidence", str(cwd / "evidence"),
             "--prompt-file", str(cwd / "prompt"), "--unit", "same"]
    host = ["preflight", *scope, "--profile", "codex-subagent"]
    cli = ["run", *scope, "--profile", "claude-cli"]
    def interrupted(*args):
        # 外臂無回程，確實啟動與否仍未知。不讀取 PID 決定獨立宿主能否工作。
        order = seat.preflight(parse(host))["evidence_objects"][-1]["research_order"]
        assert not order["prior"] and order["states"]["claude"] == "ready" and not order["school_allowed"]
        assert policy.research_order_problem(order, "codex", "review", run.name, "codex-subagent")
        with pytest.raises((ValueError, SystemExit), match="未決"):
            seat.preflight(parse(host))
        raise TimeoutError
    monkeypatch.setattr(research_cli, "invoke", interrupted)
    with pytest.raises(TimeoutError):
        seat.run(parse(cli))
    with pytest.raises((ValueError, SystemExit), match="未決"):
        seat.run(parse(cli))


def test_trust_returns_keep_common_text_and_original_round(research, monkeypatch):
    cwd = research.parents[2]
    parse = seat._parser().parse_args
    monkeypatch.setattr(seat, "_exposed_in_text", lambda *a: pytest.fail("Trust 不分析文字相似度"))
    question = cwd / "prompt"
    common = "相同的文獻證據與判準" * 10
    question.write_text(common + " 是否成立？", encoding="utf-8")
    scope = ["--cwd", str(cwd), "--run", str(research), "--kind", "review", "--profile", "codex-subagent",
             "--prompt-file", str(question)]
    for n in (1, 2):
        args = [*scope, "--evidence", str(cwd / "evidence"), "--round", "3"]
        request = seat.preflight(parse(["preflight", *args]))
        args += ["--dispatch-id", request["dispatch_id"]]
        assert seat._effective_rounds(cwd) == n
        report = cwd / f"report-{n}"
        start = datetime.now(timezone.utc).isoformat()
        report.write_text(common + "\n此處有反例。", encoding="utf-8")
        if n == 2:
            policy.check_round_budget(policy.resolve(cwd)["policy"], cwd, "ship", research.name, 1, "other", "review")
        out = seat.from_host_agent(parse(["from-host-agent", *args, "--report", str(report), "--agent-type", "verifier",
                                         "--model", "test-model", "--agent-id", str(n), "--started", start]))
        assert json.loads(Path(out["artifact"]).read_bytes())["blind"] is None
        assert seat._effective_rounds(cwd) == n + (n == 2)
        if n == 1:
            copy = cwd / "renamed"
            copy.write_bytes(report.read_bytes())
            with pytest.raises(SystemExit, match="他席報告"):
                seat.preflight(parse(["preflight", *scope, "--evidence", str(copy), "--round", "3"]))


def test_prior_web_copy_and_sealed_paths(research, monkeypatch):
    import hashlib
    root = research.parents[2]
    did = "review-original"
    report = web.council_dir(root) / "web" / (did + ".reply1.txt")
    report.parent.mkdir(parents=True)
    report.write_bytes(b"first line\r\nsecond line\r\n")
    receipt = hashlib.sha256(report.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    monkeypatch.setattr(web, "read_state", lambda *a: {"replies": [{"path": str(report), "sha256": receipt}]})
    prior = list(web.prior_web_reports(root, did, receipt, required=True))
    ctx = ledger.trust_context(research)
    def start(a):
        return root, prior, ctx
    monkeypatch.setattr(seat, "_start", start)
    parse = seat._parser().parse_args
    scope = ["--cwd", str(root), "--run", str(research)]
    def prepare(kind, evidence):
        return seat.preflight(parse(["preflight", *scope, "--profile", "codex-subagent", "--kind", kind,
                                     "--prompt-file", str(root / "prompt"), "--evidence", str(evidence)]))
    copy = root / "renamed"
    state = {"policy_run_id": ctx["run_id"], "policy_sha": ctx["policy_digest"],
             "request": {"command": "review", "dispatch_id": "supplement-case"}}
    monkeypatch.setattr(seat, "_web_inputs", lambda *a, **k: ({}, {}))
    monkeypatch.setattr(seat, "_logical_sources", lambda *a: {})
    seat.check_web_supplement(root, research, state, {}, "這題也引用相同公式")
    for body in (report.read_bytes(), report.as_posix().encode(), json.dumps(str(report)).encode()):
        copy.write_bytes(body)
        with pytest.raises(SystemExit, match="他席報告"):
            prepare("review", copy)
        with pytest.raises(SystemExit, match="補件含他席"):
            seat.check_web_supplement(root, research, state, {str(copy): ledger._sha(copy)}, "請看附件")
    inv = Path(seat.inventory(parse(["inventory", *scope]))["inventory_file"])
    inv.write_text('{"note":"invalid"}', encoding="utf-8")
    with pytest.raises((ValueError, SystemExit), match="清單"):
        prepare("drift", inv)


def test_legacy_findings():
    start = {"governance": "trust"}
    reply = '{"findings":[{"severity":"Major","title":"counterexample"}]}'
    assert seat.report_findings(reply, start=start, legacy=True)[0]["severity"] == "Major"
    assert seat.report_findings("有反例", start=start, legacy=True) is None
    assert seat.report_findings(reply, start=start) is None


def test_format_is_not_a_decision():
    for raw in ("有反例，請退回。", '{"findings":[{"severity":"?"}]}', "incomplete-verification"):
        with pytest.raises(SystemExit):
            seat.report_findings(raw, start={"governance": "guarded"})
        assert seat.report_findings(raw, start={"governance": "trust"}) is None
    assert seat.report_findings('{"findings":[]}', start={"governance": "trust"}) is None
    with pytest.raises(SystemExit):
        seat.report_findings("   ", start={"governance": "trust"})

def test_trust_arm_threshold(tmp_path, monkeypatch):
    import sys
    import council
    import council_arms as arms
    prompt = tmp_path / "scope.md"
    prompt.write_text("請讀指定檔案。", encoding="utf-8")
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(tmp_path / "global.json"))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    monkeypatch.setattr(policy, "check_cli_dispatch", lambda *a, **k: None)
    monkeypatch.setattr(policy, "check_round_budget", lambda *a, **k: None)
    monkeypatch.setattr(arms, "announce_dispatch", lambda *a, **k: None)
    monkeypatch.setattr(arms, "DISPATCH", {})
    monkeypatch.setattr(arms, "MIN_VERDICT_CHARS", arms.DEFAULT_MIN_CHARS)
    monkeypatch.setattr(council, "run_arm", lambda *a, **k: 0)
    for mode, extra, expected in [("trust", [], 0), ("trust", ["--min-chars", "8"], 8), ("guarded", [], 50)]:
        if not policy.lock_path(tmp_path, mode).exists():
            policy.lock(tmp_path, mode, ["governance.mode=" + mode], host="codex")
        monkeypatch.setenv("SLE_POLICY_RUN_ID", mode)
        monkeypatch.setenv("SLE_RESEARCH_DISPATCH_ID", "research-" + mode)
        monkeypatch.setattr(arms, "POLICY_RESULT", None)
        monkeypatch.setattr(sys, "argv", ["council.py", "--arm", "gemini", "--command", "review",
                            "--policy-host", "codex", "--policy-run-id", mode, "--cwd", str(tmp_path), "--prompt-file", str(prompt),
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

def test_late_host_preserves_round_and_does_not_count_exposed_context(research):
    cwd = research.parents[2]
    parse = seat._parser().parse_args
    ref = cwd / "first-answer"
    hint = cwd / "second-prompt"
    hint.write_text(ref.as_posix(), encoding="utf-8")
    scope = ["--cwd", str(cwd), "--run", str(research), "--kind", "review", "--profile", "codex-subagent",
             "--evidence", str(cwd / "evidence"), "--round", "1"]
    def request(prompt, index):
        args = [*scope, "--seat-index", str(index), "--prompt-file", str(prompt)]
        sent = seat.preflight(parse(["preflight", *args]))
        return [*args, "--dispatch-id", sent["dispatch_id"]]
    first = request(cwd / "prompt", 1)
    second = request(hint, 2)
    start = datetime.now(timezone.utc).isoformat()
    def receive(args, report):
        return seat.from_host_agent(parse(["from-host-agent", *args, "--report", str(report),
               "--agent-type", "verifier", "--model", "test-model", "--agent-id", report.name, "--started", start]))
    ref.write_text("第一份反證", encoding="utf-8")
    receive(first, ref)
    other = cwd / "second"
    other.write_text("參考意見", encoding="utf-8")
    reply = receive(second, other)
    saved = json.loads(Path(reply["artifact"]).read_bytes())
    assert "盲審未核實" in reply["guidance"] and "未抽取" not in reply["guidance"]
    assert saved["prior_seat_exposure"] and saved["blind"] is False and saved["report_sha256"] == ledger._sha(other)
    third = request(cwd / "prompt", 1)
    packet = json.loads(ledger._cas_packet_path(research, third[-1]).read_bytes())
    prior = packet["objects"][-1]["research_order"]["prior"]
    assert len(prior) == 1 and saved["source_event_id"] not in prior
    assert not policy.check_round_budget(policy.resolve(cwd)["policy"], cwd, "plan", research.name, 2, "other", "review")
    before = seat._effective_rounds(cwd)
    late = cwd / "late"
    late.write_text("遲回的獨立反證", encoding="utf-8")
    out = receive(third, late)
    assert Path(out["report"]).read_bytes() == late.read_bytes()
    with pytest.raises((ValueError, SystemExit)):
        receive(third, late)
    assert seat._effective_rounds(cwd) == before
    with pytest.raises(SystemExit, match="倒退"):
        request(cwd / "prompt", 2)
