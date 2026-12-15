"""Round-5 batch 2: one entry for "the same bytes" (B), one pre-send gate (C), provider lifecycle parity (D).

Same unpatched production-wired world as test_phase2_abandon / test_phase2_prod_closure; every assertion goes through a
public entry point (`direct_seat.main`, `check_goal_ledger.main`, the providers' `cmd_*`).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _world import gem, gem_collect, gem_reply, gpt_collect, gpt_reply  # noqa: E402
import test_phase2_prod_closure as P  # noqa: E402
from test_phase2_abandon import W, w  # noqa: E402,F401
from test_phase2_prod_closure import L, cli, direct_seat, gpt, hx, reply_text  # noqa: E402


def ledger_bytes(w) -> bytes:
    return (w.run / "ledger.jsonl").read_bytes()


# ======================================================================================================================
# B / C1: record-seat checks every Web seat's report against the bytes its owner received
# ======================================================================================================================

def test_C1_report_edited_between_from_log_and_record_seat_is_refused_with_zero_writes(w):
    did = "c1-review0001"
    assert w.dispatch(did, "design", w.evid)[0] == 0
    report = w.collect(did, reply_text(gpt.load_state(w.cwd, did)["request"]), "rid-c1")
    original = report.read_bytes()
    artifact = w.from_log(did, "design", report)
    report.write_bytes(original + b"\nedited after from-log\n")
    ledger_before, reservation_before = ledger_bytes(w), w.res(did)
    rc, out, err = w.record(artifact)
    assert rc == 2 and "owner's raw reply digest" in err, (rc, out, err)
    assert ledger_bytes(w) == ledger_before and w.res(did) == reservation_before
    report.write_bytes(original)  # the working file is restored: the very same artifact now records
    rc, out, err = w.record(artifact)
    assert rc == 0, (out, err)
    assert w.res(did)["state"] == "recorded" and len(w.ledger_rows("direct-seat")) == 1


def test_C1_findings_and_artifact_hash_come_from_the_bytes_that_were_checked(w, monkeypatch):
    """from-log reads the report once: a file swapped after that read cannot change what was parsed or hashed."""
    did = "c1-review0002"
    assert w.dispatch(did, "design", w.evid)[0] == 0
    report = w.collect(did, reply_text(gpt.load_state(w.cwd, did)["request"]), "rid-c1b")
    original = report.read_bytes()
    real = direct_seat.parse_findings

    def swap_after_parse(text, dispatch_id=None, recorded=None):
        result = real(text, dispatch_id, recorded)
        report.write_bytes(original + b"\nswapped\n")
        return result

    monkeypatch.setattr(direct_seat, "parse_findings", swap_after_parse)
    artifact = w.from_log(did, "design", report)
    data = json.loads(Path(artifact).read_text(encoding="utf-8"))
    assert data["report_sha256"] == P.sha(original), "the artifact hashes the bytes that were parsed, not a later re-read"
    rc, out, err = w.record(artifact)
    assert rc == 2 and "owner's raw reply digest" in err, (out, err)


# ======================================================================================================================
# B / M6: a host sub-agent seat carries the full digests, so it can sit on a closure beside a Web seat
# ======================================================================================================================

class WH(W):
    def admit(self, run_id, policy):
        import argparse
        ns = argparse.Namespace(cwd=self.cwd, run_id=run_id, policy_digest=policy, profile=["chatgpt-web", "claude-subagent"])
        return direct_seat.admit(ns, probe=lambda name: (True, "fake"))["admission"]

    def log_rows(self, name):
        return [json.loads(x) for x in (self.council / name).read_text(encoding="utf-8").splitlines()]

    def host_review(self, did, attest, evidence, stage="closure"):
        common = ["--cwd", str(self.cwd), "--run", str(self.run), "--profile", "claude-subagent", "--kind", "review",
                  "--stage", stage, "--evidence", str(evidence)]
        rc, out, err = cli(direct_seat, ["preflight", *common, "--prompt-file", str(self.prompt), "--dispatch-id", did])
        assert rc == 0, (out, err)
        started = L._now()
        report = self.docs / f"{did}.report.md"
        report.write_text("host sub-agent closure review\n```json\n" + json.dumps({**attest, "findings": []}) + "\n```\n",
                          encoding="utf-8")
        rc, out, err = cli(direct_seat, ["from-host-agent", *common, "--dispatch-id", did, "--prompt-file", str(self.prompt),
                                         "--report", str(report), "--agent-id", "agent-" + did, "--agent-type", "verifier", "--model", "claude-x", "--started", started])
        assert rc == 0, (out, err)
        return out["artifact"], report


@pytest.fixture
def wh(tmp_path, monkeypatch):
    for key in ("SLE_POLICY_SET", "SLE_POLICY_SHA", "SLE_POLICY_STAGE", "SLE_POLICY_COMMAND", "SLE_POLICY_HOST",
                "SLE_POLICY_RUN_ID", "SLE_RESOURCE_OBSERVATION", "SLE_SUCCESSOR_REVIEW_CLOSURE"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / "_none.json").write_text('{"setup": {"confirmed": true}, "consent": {"web_transfer": "allow", "paid_resources": "allow", "cli_fallback": "allow"}, "council": {"dispatch": {"chatgpt": {"plan":"merged","ship":"merged","review":"split","drift_hunt":"split","muse":"split"}}, "fallback": {"custom_backends": ["school-agent"]}}}', encoding="utf-8")
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(tmp_path / "_none.json"))
    monkeypatch.setenv("SLE_WEB_COOLDOWN_DIR", str(tmp_path / "cool"))
    bridge = P.Bridge()
    monkeypatch.setattr(gpt, "TRANSPORT", bridge)
    monkeypatch.setattr(gpt, "ensure_pushed", lambda *a, **k: None)
    monkeypatch.setattr(gpt, "make_check_ref", lambda st: (lambda repo, s, p, ln=None: None))
    monkeypatch.setattr(direct_seat, "_probe", lambda profile: (True, "fake"))
    return WH(tmp_path, bridge, monkeypatch)


def test_M6_host_subagent_plus_web_seat_close_the_batch_and_the_row_stays_host_reported(wh):
    w = wh
    w.freeze_without_design_seats()
    snap = w.snapshot()
    host_artifact, host_report = w.host_review("host-rev0001", w.attest(snap), snap["snapshot_file"])
    row = next(r for r in w.log_rows("log.claude-subagent.jsonl") if r["dispatch_id"] == "host-rev0001")
    assert len(row["reply_sha256"]) == 64 and len(row["report_sha256"]) == 64
    assert row["reviewer"]["independence"] == "host-subagent" and row["reviewer"]["model_source"] == "host-reported"
    assert w.record(host_artifact)[0] == 0
    web_artifact = w.review("web-rev00001", w.attest(snap), evidence=snap["snapshot_file"])
    rc, out, err = w.close(w.proof(snap, [host_artifact, web_artifact]))
    assert rc == 0 and out["status"] == "CLOSED_INCOMPLETE", (out, err)


def test_M6_legacy_host_row_without_digests_stays_unverified(wh):
    w = wh
    w.freeze_without_design_seats()
    snap = w.snapshot()
    host_artifact, _ = w.host_review("host-rev0002", w.attest(snap), snap["snapshot_file"])
    log = w.council / "log.claude-subagent.jsonl"
    rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    for r in rows:
        r.pop("reply_sha256", None), r.pop("report_sha256", None)
    log.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    assert w.record(host_artifact)[0] == 0
    web_artifact = w.review("web-rev00002", w.attest(snap), evidence=snap["snapshot_file"])
    rc, out, err = w.close(w.proof(snap, [host_artifact, web_artifact]))
    assert rc == 2 and "no digest" in out["reason"], out


# ======================================================================================================================
# B / m1: from-log accepts the dispatch's source path or its sealed object path (the sealed descriptor proves the version)
# ======================================================================================================================

def test_m1_from_log_accepts_the_original_evidence_path_and_still_refuses_an_edited_one(w):
    did = "m1-review0001"
    assert w.dispatch(did, "design", w.evid)[0] == 0
    report = w.collect(did, reply_text(gpt.load_state(w.cwd, did)["request"]), "rid-m1")
    argv = ["from-log", "--cwd", str(w.cwd), "--run", str(w.run), "--profile", "chatgpt-web", "--kind", "review",
            "--stage", "design", "--evidence", str(w.evid), "--dispatch-id", did, "--report", str(report)]
    original = w.evid.read_bytes()
    w.evid.write_bytes(original + b"edited after the dispatch\n")
    rc, out, err = cli(direct_seat, argv)
    assert rc != 0, (out, err)
    w.evid.write_bytes(original)
    rc, out, err = cli(direct_seat, argv)  # the very path the caller first supplied, content unchanged
    assert rc == 0, (out, err)
    assert w.record(out["artifact"])[0] == 0 and w.res(did)["state"] == "recorded"


# ======================================================================================================================
# B / M1: the drift inventory is sent once, from the sealed bytes, by both providers
# ======================================================================================================================

from _world import Out, World  # noqa: E402
import web_seat  # noqa: E402


@pytest.fixture
def ww(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


@pytest.mark.parametrize("profile,did", [("chatgpt-web", "drift-inv0001"), ("gemini-web", "gemini-inv0001")])
def test_M1_inventory_updated_after_preflight_is_not_sent_and_never_twice(ww, monkeypatch, profile, did):
    w = ww
    rc, out, _ = cli(direct_seat, ["inventory", "--cwd", str(w.cwd), "--run", str(w.run)])
    assert rc == 0
    inventory = Path(out["inventory_file"])
    sealed_bytes = inventory.read_bytes()
    marker = json.dumps({"path": str(w.cwd / ".rsx" / "UPDATED-AFTER-PREFLIGHT"), "type": "file", "bytes": 1, "mtime_ns": 1}) + "\n"
    real = web_seat.main

    def update_working_file_then_send(*args, **kwargs):  # the working inventory changes after preflight sealed it
        inventory.write_text(sealed_bytes.decode("utf-8") + marker, encoding="utf-8")
        return real(*args, **kwargs)

    monkeypatch.setattr(web_seat, "main", update_working_file_then_send)
    rc, text = w.web_dispatch(profile, "drift", "design", did, inventory=inventory)
    assert rc == 0, text
    if profile == "chatgpt-web":
        sent = w.bridge.sends[0]
        blobs = [b for b in sent["attach_bytes"] if b.startswith(sealed_bytes[:20])]
        assert blobs == [sealed_bytes], "exactly one inventory attachment, and it is the sealed version"
        assert b"UPDATED-AFTER-PREFLIGHT" not in sent["message"] + b"".join(sent["attach_bytes"])
    else:
        prompt = w.ego.sent()[0][1]["prompt"]
        assert "UPDATED-AFTER-PREFLIGHT" not in prompt
        assert prompt.count(sealed_bytes.decode("utf-8").splitlines()[0]) == 1, "the inventory is embedded exactly once"


# ======================================================================================================================
# C / C3: a Gemini page-switch retry passes the same pre-send gate as the first claim
# ======================================================================================================================

def add_pause(w, name="log.codex.jsonl"):
    row = {"ts": "2099-01-01T00:00:00+00:00", "status": "pause", "command": "review", "arm": "codex", "policy_run_id": w.run_id}
    with (w.council / name).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row) + "\n")


def test_C3_pause_after_the_first_page_proved_unsent_stops_the_page_switch(ww, monkeypatch):
    w, did = ww, "gemini-page0001"
    pre_input = {"status": "error", "stage": "pre_input", "error": gem._PAGE_INPUT_FAILED + ": input box not found"}
    w.ego.queue("dispatch", pre_input)
    real = w.ego

    def ego(action, **kw):
        result = real(action, **kw)
        if action == "dispatch" and len(real.sent()) == 1:
            add_pause(w)  # a hard pause lands in the run's owner log while the first page is reporting its failure
        return result

    monkeypatch.setattr(gem, "_run_ego", ego)
    rc, out = w.web_dispatch("gemini-web", "review", "design", did)
    assert rc != 0, out
    assert len(real.sent()) == 1, "no second provider call after the pause"
    assert w.res(did)["state"] == "not_sent", "the first page proved it unsent, so the dispatch settles not_sent"


def test_C3_without_a_pause_the_second_page_still_goes_out(ww, monkeypatch):
    w, did = ww, "gemini-page0002"
    w.ego.queue("dispatch", {"status": "error", "stage": "pre_input", "error": gem._PAGE_INPUT_FAILED + ": x"})
    rc, out = w.web_dispatch("gemini-web", "review", "design", did)
    assert rc == 0, out
    assert [kw.get("page_label") for _, kw in w.ego.sent()] == ["p1", "p2"]
    assert w.res(did)["state"] == "send_uncertain"


# ======================================================================================================================
# C / C2: the successor-review window admits only a closure-stage review carrying the snapshot and the next manifest
# ======================================================================================================================

@pytest.mark.parametrize("variant", ["no-manifest", "no-snapshot", "conclusion-review", "ordinary-design-review"])
def test_C2_window_refuses_everything_but_a_bound_successor_review_with_zero_provider_calls(w, monkeypatch, variant):
    snap, receipt, ext, adm = P.successor_world(w)
    monkeypatch.setenv("SLE_SUCCESSOR_REVIEW_CLOSURE", receipt)
    sends = w.sends()
    stage, evidence, extra = {
        "no-manifest": ("closure", snap["snapshot_file"], []),
        "no-snapshot": ("closure", w.evid, [ext]),
        "conclusion-review": ("conclusion", snap["snapshot_file"], [ext]),  # a freeze exists and no final-check: the old stage gate is satisfied
        "ordinary-design-review": ("design", w.evid, []),
    }[variant]
    rc, out, err = w.dispatch("win-rev00001", stage, evidence, extra)
    assert rc != 0, (out, err)
    assert w.sends() == sends and "win-rev00001" not in w.authority()["reservations"]
    assert w.authority()["lifecycle"] == "CLOSED_INCOMPLETE"
    # the legitimate shape still goes through in the same window
    rc, out, err = w.dispatch("win-rev00002", "closure", snap["snapshot_file"], [ext])
    assert rc == 0, (out, err)
    assert w.sends() == sends + 1
    assert w.res("win-rev00002")["purpose"]["kind"] == "successor-review"


# ======================================================================================================================
# C / M9: policy gate, direct_seat and closure read unbound hard pauses from the same persisted run start
# ======================================================================================================================

import contextlib  # noqa: E402
import io  # noqa: E402
from datetime import datetime, timedelta  # noqa: E402

import council_arms  # noqa: E402
import sle_policy  # noqa: E402


class RequiredChatgpt:
    """monkeypatch stand-in that makes the locked policy require the ChatGPT Web seat (so the policy gate reads resources)."""

    def __init__(self, mp):
        self._mp = mp

    def __getattr__(self, name):
        return getattr(self._mp, name)

    def setenv(self, key, value, *a, **k):
        if key == "SLE_POLICY_SET":
            value = json.dumps({**json.loads(value), "council": {**json.loads(value)["council"],
                                                                 "seats": {"chatgpt": {"required": True}}}})
        return self._mp.setenv(key, value, *a, **k)


def policy_gate_denies_for_pause(w) -> bool:
    out = Out()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        try:
            web_seat.main(["chatgpt", "dispatch", "--cwd", str(w.cwd), "--command", "review", "--policy-stage", "review",
                           "--policy-host", "claude", "--policy-run-id", w.run_id], research_run=str(w.run))
        except SystemExit:
            pass  # the gate let it through and the provider's own argument parser refused the bare argv
    print(out.getvalue())
    return "policy_denied" in out.getvalue()


def test_M9_three_time_segments_one_answer_for_policy_gate_direct_seat_and_closure(tmp_path, monkeypatch):
    monkeypatch.setattr(council_arms, "_quota_codex", lambda: {"remaining": 1.0})
    monkeypatch.setattr(council_arms, "_quota_agy", lambda: {"groups": [{"group": "Gemini Models", "remaining": 1.0},
                                                                       {"group": "Claude and GPT models", "remaining": 1.0}]})
    monkeypatch.setattr(web_seat, "_probe", lambda script: {"status": "ready", "reason": "ok", "elapsed_ms": 1})
    w = World(tmp_path, RequiredChatgpt(monkeypatch))
    locked_at = datetime.fromisoformat(json.loads(sle_policy._lock_path(str(w.cwd), w.run_id).read_text(encoding="utf-8"))["locked_at"]) \
        if hasattr(sle_policy, "_lock_path") else None
    started = datetime.fromisoformat(w.start["ts"])
    segments = {"before-lock": started - timedelta(hours=2), "between-lock-and-start": started - timedelta(milliseconds=1),
                "after-start": started + timedelta(hours=1)}
    log = w.council / "log.codex.jsonl"

    def answers():
        try:
            direct_seat._hard_pause(w.cwd, w.start, "review")
            direct = False
        except SystemExit:
            direct = True
        return (policy_gate_denies_for_pause(w), direct, bool(w.owner_scan()["hard_pauses"]))

    assert answers() == (False, False, False), "baseline: no brake anywhere"
    for name, when in segments.items():
        log.write_text(json.dumps({"ts": when.isoformat(), "status": "pause", "command": "review", "arm": "codex"}) + "\n",
                       encoding="utf-8")  # a pause row that never carried --policy-run-id
        expected = name == "after-start"
        assert answers() == (expected,) * 3, (name, answers())
        with log.open("a", encoding="utf-8") as stream:  # a later legitimate release (same arm, same command) lifts it everywhere
            stream.write(json.dumps({"ts": (started + timedelta(hours=2)).isoformat(), "status": "ok", "command": "review",
                                     "arm": "codex", "policy_run_id": w.run_id}) + "\n")
        assert answers() == (False, False, False), (name, "after release")


# ======================================================================================================================
# D / M2: one reply that forgot the supplement id is audited on that reply, not on the whole dispatch
# ======================================================================================================================

def test_M2_chatgpt_missing_supplement_id_then_correct_echo_records_one_seat(ww):
    w, did = ww, "review-m2000001"
    assert w.web_dispatch("chatgpt-web", "review", "design", did)[0] == 0
    req = gpt.load_state(w.cwd, did)["request"]
    out, _ = gpt_collect(w, did, gpt_reply(req, "NEED_EVIDENCE"), rid="rn-m2")
    assert out["outcome"] == "NEED_EVIDENCE"
    sup = w.cwd / "docs" / "sup.md"
    sup.write_text("more evidence\n", encoding="utf-8")
    ev = w.evidence_object(did)
    from _world import gpt_supplement
    _, out = gpt_supplement(w, did, sup, attach=[ev["object_path"]])
    assert out["outcome"] == "SENT", out
    sid = gpt.load_state(w.cwd, did)["supplements"][-1]["supplement_id"]
    out, _ = gpt_collect(w, did, gpt_reply(req), rid="r-noid")  # eligible in every other field, but no supplement_id
    assert out["outcome"] == "PENDING" and "supplement_id_not_echoed" in out["reason"], out
    state = gpt.load_state(w.cwd, did)
    assert not state.get("transport_trace_incomplete"), "the miss is recorded on the reply, not as a dispatch-wide flag"
    assert state["replies"][-1]["attributable"] is False
    out, _ = gpt_collect(w, did, gpt_reply(req, supplement_id=sid), rid="r-good")
    assert out["outcome"] == "COMPLETE", out
    report = Path(gpt.load_state(w.cwd, did)["replies"][-1]["saved"])
    rc, art = w.from_log(did, "chatgpt-web", "review", "design", [ev["object_path"]], report)
    assert rc == 0, art
    rc, msg = w.record(art)
    assert rc == 0, msg
    assert [r["dispatch_id"] for r in ledger_rows(w, "direct-seat")] == [did]
    assert w.res(did)["state"] == "recorded"


def ledger_rows(w, event):
    return [r for r in L._ledger(w.run) if r["event"] == event]


# ======================================================================================================================
# D / M8: both Gemini "nothing of this generation yet" branches obey the deadline; the unproven send stays open
# ======================================================================================================================

def expire(w, did):
    state = gem._load(w.cwd, did)
    state["deadline"] = 0
    gem._save(w.cwd, state)


def assert_timeout_leaves_effect_open_and_abandonable(w, did, out):
    assert out["outcome"] == "UNAVAILABLE" and out["reason"] == "timeout" and "abandon-effect" in out["operator_hint"], out
    assert w.res(did)["state"] == "send_uncertain", "a timeout never infers sent or not-sent"
    assert did in json.dumps(w.owner_scan()["unsettled_dispatches"])
    rc, res, err = cli(L, ["abandon-effect", "--run", str(w.run), "--dispatch-id", did, "--reason", "no receipt", "--actor", "op"])
    assert rc == 0 and w.res(did)["state"] == "abandoned", (res, err)


def test_M8_gemini_page_without_this_dispatch_id_is_pending_then_unavailable_after_the_deadline(ww):
    w, did = ww, "gemini-m8a00001"
    assert w.web_dispatch("gemini-web", "review", "design", did)[0] == 0
    out, _ = gem_collect(w, did, "", status="pending")
    assert out["outcome"] == "PENDING"
    expire(w, did)
    out, code = gem_collect(w, did, "", status="pending")
    assert code == 3
    assert_timeout_leaves_effect_open_and_abandonable(w, did, out)


def test_M8_gemini_prior_generation_reply_is_pending_then_unavailable_after_the_deadline(ww):
    w, did = ww, "gemini-m8b00001"
    assert w.web_dispatch("gemini-web", "review", "design", did)[0] == 0
    out, _ = gem_collect(w, did, gem_reply(gem._load(w.cwd, did), "NEED_EVIDENCE"))
    assert out["outcome"] == "NEED_EVIDENCE"
    from _world import gem_supplement
    sup = w.cwd / "docs" / "sup8.md"
    sup.write_text("more evidence\n", encoding="utf-8")
    assert gem_supplement(w, did, sup, attach=[w.evidence_object(did)["object_path"]])[1]["outcome"] == "SENT"
    old_generation_reply = gem_reply(gem._load(w.cwd, did), "NEED_EVIDENCE", supplement_id=None)  # still the first generation's identity
    out, _ = gem_collect(w, did, old_generation_reply)
    assert out["outcome"] == "PENDING", out
    expire(w, did)
    out, code = gem_collect(w, did, old_generation_reply)
    assert code == 3
    assert out["outcome"] == "UNAVAILABLE" and out["reason"] == "timeout", out
    assert w.res(did)["supplements"][0]["state"] in ("send_claimed", "send_uncertain"), "the supplement effect stays open"


# ======================================================================================================================
# D / M4: the first dispatch's settlement is a persisted intent that every later collect retries (sends unchanged)
# ======================================================================================================================

@pytest.mark.parametrize("profile,did", [("chatgpt-web", "review-m4000001"), ("gemini-web", "gemini-m4000001")])
def test_M4_first_goal_write_failure_is_settled_by_the_next_collect_without_a_resend(ww, monkeypatch, profile, did):
    w = ww
    assert w.web_dispatch(profile, "review", "design", did)[0] == 0
    sends = len(w.bridge.sends) + len(w.ego.sent())
    real, calls = L.settle_dispatch, []

    def flaky(run, **kw):
        calls.append(kw["state"])
        if kw["state"] == "finished_unrecorded" and calls.count("finished_unrecorded") == 1:
            raise OSError("ledger lock timeout")  # only the first Goal write fails
        return real(run, **kw)

    monkeypatch.setattr(L, "settle_dispatch", flaky)
    if profile == "chatgpt-web":
        req = gpt.load_state(w.cwd, did)["request"]
        out, _ = gpt_collect(w, did, gpt_reply(req, report_markdown="too short"), rid="r-m4")
    else:
        out, _ = gem_collect(w, did, gem_reply(gem._load(w.cwd, did), "COMPLETE", report_markdown="too short"))
    assert out["outcome"] == "INVALID" and "ledger lock timeout" in json.dumps(out), out
    assert w.res(did)["state"] == "send_uncertain"
    if profile == "chatgpt-web":
        out, _ = gpt_collect(w, did, "", rid="r-m4")
    else:
        out, _ = gem_collect(w, did, "")
    assert out["outcome"] == "DUPLICATE", out
    assert w.res(did)["state"] == "finished_unrecorded", "the next collect retried the persisted settlement"
    assert len(w.bridge.sends) + len(w.ego.sent()) == sends, "no second external send"
    assert calls.count("finished_unrecorded") == 2


def test_M1_drift_seat_from_the_sealed_inventory_reaches_the_ledger(ww):
    """The sealed inventory is the one that was sent; the caller still names its original path and the seat records."""
    w, did = ww, "gemini-inv0002"
    rc, out, _ = cli(direct_seat, ["inventory", "--cwd", str(w.cwd), "--run", str(w.run)])
    inventory = Path(out["inventory_file"])
    assert w.web_dispatch("gemini-web", "drift", "design", did, inventory=inventory)[0] == 0
    out, _ = gem_collect(w, did, gem_reply(gem._load(w.cwd, did), score=None))
    assert out["outcome"] == "COMPLETE", out.get("reason")
    report = Path(gem._load(w.cwd, did)["reply_hashes"][-1]["path"])
    rc, art = w.from_log(did, "gemini-web", "drift", "design", [w.evid, inventory], report)
    assert rc == 0, art
    rc, msg = w.record(art)
    assert rc == 0, msg
    assert w.res(did)["state"] == "recorded"
