"""直接派發的離線回歸。供應者以替身重入，其餘使用真實預約、鎖及輪次。"""
from pathlib import Path
import json
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_goal_ledger as ledger
import direct_seat as seat
import sle_policy


def test_close_keeps_prior_review_in_order_check(request_args, monkeypatch):
    args = request_args()
    args.stage, args.kind = "close", "drift"
    start = ledger._ledger(args.run)[0]
    freeze = {"event": "freeze", "event_id": "frozen", "ts": start["ts"], "ledger_schema": ledger.LEDGER_V2}
    rows = [dict(event="direct-seat", event_id=i, context_id=i, stage="conclusion", kind="review")
            for i in ("first", "second")]

    # 只代替已驗章的回程。第二席的來源順序要看到第一席，先前逐列呼叫必定錯判。
    def verify(run, initial, events, **bounds):
        assert initial == start and bounds["required_parents"] == {"frozen"}
        return ["second: 派席未連結同階段先前憑據"] if events == rows[1:] else []

    monkeypatch.setattr(ledger, "_v2_seat_problems", verify)
    with pytest.raises(SystemExit, match="獨立合格結論"):
        seat._dispatch_inputs(args, args.cwd, [start, freeze, rows[0]], start)
    # 抵達後續授權檢查即停止，不能外送。
    def reached(*_):
        raise RuntimeError("已核對兩席")

    monkeypatch.setattr(seat, "_hard_pause", reached)
    with pytest.raises(RuntimeError, match="已核對兩席"):
        seat._dispatch_inputs(args, args.cwd, [start, freeze, *rows], start)
    with pytest.raises(SystemExit, match="派席未連結"):
        seat._dispatch_inputs(args, args.cwd, [start, freeze, rows[1]], start)


def test_sealed_finding_short_path_needs_one_exact_source(tmp_path):
    digest = "ab" + "1" * 62
    short = "ab/" + digest
    source = str(tmp_path / "result.md")
    obj = dict(dispatch_id="d", source_path=source, sha256=digest,
               object_path=str(tmp_path / ".rsx/evidence/cas-v1" / short))
    row = dict(dispatch_id="d", evidence_manifest={source: digest}, evidence_objects=[obj])
    assert ledger._finding_sources(row, {"file": short}) == [source]
    for wrong in ("aa/" + digest, short[:-1], "../" + short, "elsewhere/" + short):
        assert not ledger._finding_sources(row, {"file": wrong})
    assert not ledger._finding_sources(dict(row, dispatch_id="other"), {"file": short})
    row["evidence_manifest"]["other.md"] = digest
    row["evidence_objects"].append(dict(obj, source_path="other.md"))
    assert not ledger._finding_sources(row, {"file": short})


def test_revoked_after_claim_is_not_submitted(request_args, monkeypatch):
    args = request_args()
    reserve = seat._reserve_dispatch

    def revoke(*a, **kw):
        result = reserve(*a, **kw)
        sle_policy.global_path().write_text('{"council":{"fallback":{"custom_backends":[]}}}', encoding="utf-8")
        return result

    monkeypatch.setattr(seat, "_reserve_dispatch", revoke)
    with pytest.raises(SystemExit, match="自備後端"):
        seat.run(args, agent=lambda *_: pytest.fail("撤權後仍然提交"))
    with ledger._ledger_lock(args.run) as authority:
        assert authority["reservations"][args.dispatch_id]["state"] == "not_sent"
    assert seat._effective_rounds(args.cwd) == 0


@pytest.fixture
def request_args(tmp_path, monkeypatch):
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"setup": {"confirmed": True},
                                  "consent": {"cli_fallback": "allow"},
                                  "council": {"fallback": {"custom_backends": ["school-agent"]}}}), encoding="utf-8")
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(policy))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    run = tmp_path / ".rsx/run/double-send"
    run.mkdir(parents=True)
    criteria, prompt = tmp_path / "criteria.md", tmp_path / "prompt.md"
    criteria.write_text("合成判準", encoding="utf-8")
    prompt.write_text("離線審查", encoding="utf-8")
    parse = seat._parser().parse_args
    digest = sle_policy.lock(tmp_path, run.name)["sha"]
    admission = seat.admit(parse(["admit", "--cwd", str(tmp_path), "--run-id", run.name,
                                  "--policy-digest", digest, "--profile", "school-agent",
                                  "--profile", "codex-subagent"]), probe=lambda _: (True, "離線替身"))
    assert ledger.main(["start", "--run", str(run), "--ledger-schema", "v2", "--run-id", run.name,
                        "--project-id", str(tmp_path.resolve()), "--contract-floor-digest", "a" * 64,
                        "--policy-digest", digest, "--initial-evidence", str(criteria),
                        "--admission-artifact", admission["admission"]]) == 0
    argv = ["run", "--cwd", str(tmp_path), "--run", str(run), "--profile", "school-agent",
            "--stage", "design", "--kind", "review", "--prompt-file", str(prompt),
            "--evidence", str(criteria)]
    return lambda unit="q1": parse([*argv, "--unit", unit])


@pytest.mark.parametrize("variant", ["same-id", "fresh-id", "changed-input"])
def test_reentry_and_crash(request_args, variant):
    first = request_args()
    second = first if variant == "same-id" else request_args("Ｑ1")
    calls = []

    def provider(*_):
        calls.append(first.dispatch_id)
        with ledger._ledger_lock(first.run) as authority:
            row = authority["reservations"][first.dispatch_id]
            assert row["state"] == "send_uncertain" and row["send_claimed_at"]
        if variant == "changed-input":
            first.prompt_file.write_text("其他輸入", encoding="utf-8")
        with pytest.raises(ValueError, match="未決派發"):
            seat.run(second, agent=lambda *_: pytest.fail("重入送出了第二次"))
        raise TimeoutError("供應者中斷")

    with pytest.raises(TimeoutError, match="供應者中斷"):
        seat.run(first, agent=provider)
    with pytest.raises(ValueError, match="未決派發"):
        seat.run(request_args(), agent=lambda *_: pytest.fail("中斷後重送"))
    assert calls == [first.dispatch_id]
    assert seat._effective_rounds(first.cwd) == 1
    with ledger._ledger_lock(first.run) as authority:
        assert list(authority["reservations"]) == [first.dispatch_id]
        assert authority["reservations"][first.dispatch_id]["state"] == "send_uncertain"
    ledger.abandon_effect(first.run, dispatch_id=first.dispatch_id, reason="離線中斷", actor="fixture")
    with pytest.raises(ValueError, match="已放棄"):
        seat.run(request_args(), agent=lambda *_: pytest.fail("放棄未知回程後重送"))


def test_independent_unit_and_return(request_args):
    def provider(*_):
        return {"terminal_reason": "completed", "session_id": "ctx-school", "modelUsage": {"edu-main": {}},
                "result": '僅供離線測試\n```json\n{"findings": []}\n```\n'}

    first = request_args()
    out = seat.run(first, agent=provider)
    with pytest.raises(ValueError, match="命題"):
        seat.run(request_args("q2"), agent=lambda *_: pytest.fail("同一份判準換名稱重送"))
    second = request_args("q2")
    different = second.cwd / "q2.md"
    different.write_text("獨立第二題的定版判準", encoding="utf-8")
    second.evidence.append(different)
    seat.run(second, agent=provider)
    assert ledger.main(["record-seat", "--run", str(first.run), "--artifact", out["artifact"]]) == 0
    with ledger._ledger_lock(first.run) as authority:
        rows = authority["reservations"]
        assert rows[first.dispatch_id]["state"] == "recorded"
        assert rows[second.dispatch_id]["state"] == "send_uncertain"
    with pytest.raises(ValueError, match="派發編號已用"):
        seat.run(first, agent=lambda *_: pytest.fail("結清後原編號重送"))


@pytest.mark.parametrize("brake", ["revoked", "pause"])
def test_recheck_before_claim(request_args, monkeypatch, brake):
    args = request_args()
    reserve = seat._reserve_dispatch

    def late_change(*a, **kw):
        if brake == "revoked":
            sle_policy.global_path().write_text("{}", encoding="utf-8")
        else:
            path = args.cwd / ".rsx/run/council/log.codex.jsonl"
            path.write_text(json.dumps({"policy_run_id": args.run.name, "command": "review",
                                       "status": "pause"}) + "\n", encoding="utf-8")
        return reserve(*a, **kw)

    monkeypatch.setattr(seat, "_reserve_dispatch", late_change)
    with pytest.raises(SystemExit, match="未列在|硬煞車"):
        seat.run(args, agent=lambda *_: pytest.fail("撤權或硬停後仍有外送"))
    assert seat._effective_rounds(args.cwd) == 0
    with ledger._ledger_lock(args.run) as authority:
        assert not authority["reservations"]
