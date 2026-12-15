"""Round-5 regressions: one operator-authorized terminal for effects nobody can prove (`abandon-effect`), plus the
three recovery gaps of the round-4 blind review (successor first append, CLOSING exit, torn ledger tail) and the
non-research hard-pause reading.

Everything goes through public entry points (`check_goal_ledger.main`, `direct_seat.main`, the providers' `cmd_*`) in the
unpatched production-wired world of test_phase2_prod_closure (real lock/admission/start/dispatch/collect/from-log/
record-seat/closure). Fakes: bridge, ego browser, git push check; crash points are injected BaseExceptions.
"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _world import Ego, gem, gem_collect, gem_reply, gpt_collect, gpt_give_up, gpt_reply, gpt_supplement  # noqa: E402
import test_phase2_prod_closure as P  # noqa: E402
from test_phase2_prod_closure import Crash, L, cli, crash_second_persist, direct_seat, gpt, hx, sha, sle_policy  # noqa: E402


class CountingBridge(P.Bridge):
    def __init__(self):
        super().__init__()
        self.sends = []

    def __call__(self, argv, cwd, timeout):
        if argv[0] == "send":
            self.sends.append(argv)
        return super().__call__(argv, cwd, timeout)


class W(P.World):
    """Closure world that can also dispatch Gemini Web (both web profiles admitted, ego browser faked)."""

    def __init__(self, tmp, bridge, mp):
        mp.setenv("SLE_POLICY_SET", json.dumps({"council": {"dispatch": {"gemini_web": {
            "plan": "split", "ship": "split", "review": "split", "drift_hunt": "split", "muse": "split"}}}}))
        self.ego = Ego()
        mp.setattr(gem, "_run_ego", self.ego)
        super().__init__(tmp, bridge, mp)

    def admit(self, run_id, policy):
        ns = argparse.Namespace(cwd=self.cwd, run_id=run_id, policy_digest=policy, profile=["chatgpt-web", "gemini-web"])
        return direct_seat.admit(ns, probe=lambda name: (True, "fake"))["admission"]

    def web(self, profile, did, stage="design"):
        argv = ["web-dispatch", "--cwd", str(self.cwd), "--run", str(self.run), "--profile", profile, "--kind", "review",
                "--stage", stage, "--evidence", str(self.evid), "--prompt-file", str(self.prompt), "--host", "claude",
                "--target-repo", "o/r", "--head-sha", hx("a"), "--sle-sha", hx("c"), "--mission", "m", "--task", "t",
                "--focus", "f", "--dispatch-id", did]
        gpt._cool_file().unlink(missing_ok=True)
        return cli(direct_seat, argv)

    def res(self, did):
        return self.authority()["reservations"].get(did)

    def freeze_without_design_seats(self):  # same incident row, but numbered after whatever the ledger already holds
        L._append(self.run, {"event": "freeze", "ts": L._now(), "ledger_schema": L.LEDGER_V2, "event_id": uuid.uuid4().hex,
                             "event_seq": max(r["event_seq"] for r in L._ledger(self.run)) + 1, "observed_at": L._now(),
                             "files": {}, "causation_ids": [], "evidence_objects": [], "label": "frozen without design seats"})

    def owner_scan(self):
        return L._scan_owner_effects(self.run, self.cwd, self.run_id)

    def sends(self):
        return len(self.bridge.sends) + len(self.ego.sent())

    def abandon(self, did, *extra, reason="operator gave up", actor="test-operator"):
        return cli(L, ["abandon-effect", "--run", str(self.run), "--dispatch-id", did, *extra,
                       "--reason", reason, "--actor", actor])

    def snapshot_rc(self):
        return cli(L, ["closure-snapshot", "--run", str(self.run), "--cwd", str(self.cwd)])

    def close_fully(self, tag="fin"):
        snap = self.snapshot()
        rc, out, err = self.close(self.proof(snap, self.closure_reviews(snap, tag)))
        assert rc == 0, (out, err)
        return json.loads(Path(out["receipt"]).read_text(encoding="utf-8"))

    def ledger_rows(self, event):
        return [r for r in L._ledger(self.run) if r["event"] == event]


@pytest.fixture
def w(tmp_path, monkeypatch):
    for key in ("SLE_POLICY_SET", "SLE_POLICY_SHA", "SLE_POLICY_STAGE", "SLE_POLICY_COMMAND", "SLE_POLICY_HOST",
                "SLE_POLICY_RUN_ID", "SLE_RESOURCE_OBSERVATION", "SLE_SUCCESSOR_REVIEW_CLOSURE"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / "_none.json").write_text('{"setup": {"confirmed": true}, "consent": {"web_transfer": "allow", "paid_resources": "allow", "cli_fallback": "allow"}, "council": {"dispatch": {"chatgpt": {"plan":"merged","ship":"merged","review":"split","drift_hunt":"split","muse":"split"}}, "fallback": {"custom_backends": ["school-agent"]}}}', encoding="utf-8")
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(tmp_path / "_none.json"))
    monkeypatch.setenv("SLE_WEB_COOLDOWN_DIR", str(tmp_path / "cool"))
    bridge = CountingBridge()
    monkeypatch.setattr(gpt, "TRANSPORT", bridge)
    monkeypatch.setattr(gpt, "ensure_pushed", lambda *a, **k: None)
    monkeypatch.setattr(gpt, "make_check_ref", lambda st: (lambda repo, s, p, ln=None: None))
    monkeypatch.setattr(direct_seat, "_probe", lambda profile: (True, "fake"))
    return W(tmp_path, bridge, monkeypatch)


def assert_stuck_then_abandon_then_close(w, did, *abandon_args, expect_listed):
    """The shared story: closure refuses on the unsettled dispatch, abandon-effect clears it, the batch closes and says so."""
    w.freeze_without_design_seats()
    rc, out, err = w.snapshot_rc()
    assert rc == 2 and did in json.dumps(w.owner_scan()["unsettled_dispatches"]), (out, err)
    sends = w.sends()
    rc, out, err = w.abandon(did, *abandon_args)
    assert rc == 0 and out["status"] == "ABANDONED", (out, err)
    assert not [k for k in w.owner_scan()["unsettled_dispatches"] if did in k], w.owner_scan()["unsettled_dispatches"]
    receipt = w.close_fully()
    listed = {(row["dispatch_id"], row.get("effect_id")) for row in receipt["abandoned_unverified"]}
    assert expect_listed <= listed, receipt["abandoned_unverified"]
    assert all(row["reason"] == "operator gave up" and row["actor"] == "test-operator" for row in receipt["abandoned_unverified"])
    assert w.sends() == sends + 2, "abandoning sends nothing; only the two closure reviews went out afterwards"
    return receipt


# ======================================================================================================================
# A. abandon-effect: F-1 (a)(b)(c), F-2, F-5 and the refusals
# ======================================================================================================================

def test_F1a_chatgpt_prose_reply_gives_up_duplicate_then_abandon_closes_the_batch(w):
    did = "prose-rev001"
    assert w.web("chatgpt-web", did)[0] == 0
    out, _ = gpt_collect(w, did, "prose with no protocol block", rid="r-bad")
    assert out["outcome"] == "PENDING"
    st = gpt.load_state(w.cwd, did)
    st["deadline"] = 0
    gpt.save_state(w.cwd, st)
    out, _ = gpt_collect(w, did, "prose with no protocol block", rid="r-bad")
    assert out["outcome"] == "INVALID" and "abandon-effect" in out["operator_hint"], out
    out, _ = gpt_give_up(w, did)
    assert out["outcome"] == "DUPLICATE" and w.res(did)["state"] == "send_uncertain"
    receipt = assert_stuck_then_abandon_then_close(w, did, expect_listed={(did, None)})
    assert receipt["status"] == "CLOSED_INCOMPLETE"
    assert w.res(did)["state"] == "abandoned" and w.res(did)["abandoned"]["reason"] == "operator gave up"
    row = w.ledger_rows("abandon-effect")[0]
    assert row["dispatch_id"] == did and row["actor"] == "test-operator" and "effect_id" not in row


def test_F1b_gemini_prose_reply_gives_up_incomplete_then_abandon_closes_the_batch(w):
    did = "gemini-prose01"
    assert w.web("gemini-web", did)[0] == 0
    out, _ = gem_collect(w, did, "prose with no protocol block")
    assert out["outcome"] == "PENDING"
    out, code = gem_collect(w, did, "", give_up=True)
    assert out["outcome"] == "INCOMPLETE" and "abandon-effect" in out["operator_hint"], out
    assert w.res(did)["state"] == "send_uncertain"
    assert_stuck_then_abandon_then_close(w, did, expect_listed={(did, None)})
    out, _ = gem_collect(w, did, gem_reply(gem._load(w.cwd, did)))  # a late genuine reply after the abandonment
    assert out["outcome"] == "DUPLICATE" and out["reason"] == "abandoned_by_operator", out
    assert w.res(did)["state"] == "abandoned"


def test_F1c_supplement_sent_then_give_up_then_late_reply_needs_abandon(w):
    did = "supp-rev0001"
    assert w.web("chatgpt-web", did)[0] == 0
    req = gpt.load_state(w.cwd, did)["request"]
    out, _ = gpt_collect(w, did, gpt_reply(req, "NEED_EVIDENCE"), rid="rn")
    assert out["outcome"] == "NEED_EVIDENCE"
    sup = w.docs / "sup.md"
    sup.write_text("more evidence\n", encoding="utf-8")
    _, out = gpt_supplement(w, did, sup, attach=[w.evidence_objects(did)[0]])
    assert out["outcome"] == "SENT", out
    sid = out["supplement_id"]
    out, _ = gpt_give_up(w, did)
    assert out["outcome"] == "INCOMPLETE", out
    out, _ = gpt_collect(w, did, gpt_reply(req, supplement_id=sid), rid="late")  # late echoed reply: already final
    assert out["reason"] == "already_finalized", out
    w.bridge.q.clear()  # the late reply was never read: do not leave it queued for the closure reviews
    w.freeze_without_design_seats()
    assert w.snapshot_rc()[0] == 2
    # the attempt alone is abandoned (reservation untouched) ...
    rc, out, err = w.abandon(did, "--effect-id", sid)
    assert rc == 0 and w.res(did)["supplements"][0]["state"] == "abandoned" and w.res(did)["state"] == "send_uncertain"
    assert w.snapshot_rc()[0] == 2, "the dispatch itself still has no receipt: abandoning the attempt cannot close it"
    # ... the dispatch has none either, so the operator abandons that too; the attempt is already terminal
    sends = w.sends()
    assert w.abandon(did)[0] == 0
    receipt = w.close_fully()
    listed = {(row["dispatch_id"], row.get("effect_id")) for row in receipt["abandoned_unverified"]}
    assert {(did, None), (did, sid)} <= listed, listed
    out, _ = gpt_collect(w, did, gpt_reply(req, supplement_id=sid), rid="later")
    w.bridge.q.clear()
    assert out["reason"] == "abandoned_by_operator" and w.sends() == sends + 2, "only the two closure reviews were sent"
    with pytest.raises(ValueError):  # a late receipt never back-fills an abandoned attempt
        L.mark_supplement(w.run, dispatch_id=did, effect_id=sid, attempt=1, outcome="receipt_verified",
                          receipt={"supplement_id": sid, "reply_sha256": "a" * 64})


def test_F2_crash_between_reservation_and_send_claim_is_abandoned_not_stuck(w, monkeypatch):
    did = "crash-rev0001"
    real = L.claim_dispatch_send

    def killed(*args, **kwargs):
        raise Crash("process died after the reservation, before the send claim")

    monkeypatch.setattr(L, "claim_dispatch_send", killed)
    with pytest.raises(Crash):
        w.web("chatgpt-web", did)
    monkeypatch.setattr(L, "claim_dispatch_send", real)
    assert w.sends() == 0 and w.res(did)["state"] == "reserved"
    rc, out, err = w.web("chatgpt-web", did)  # re-dispatching the used id is refused
    assert rc != 0 and w.sends() == 0
    assert w.res(did)["state"] == "reserved"
    assert_stuck_then_abandon_then_close(w, did, expect_listed={(did, None)})
    rc, out, err = w.web("chatgpt-web", did)
    assert rc != 0 and w.sends() == 2, "no send for the abandoned id (the two closure reviews only)"
    with pytest.raises((ValueError, OSError)):  # the Goal is closed by now; before that the state check refuses
        L.claim_dispatch_send(w.run, dispatch_id=did)


def test_F5_stalled_cross_review_is_abandoned_and_the_complete_seat_records(w):
    did = "xrev-rev0001"
    assert w.web("chatgpt-web", did)[0] == 0
    req = gpt.load_state(w.cwd, did)["request"]
    out, _ = gpt_collect(w, did, gpt_reply(req), rid="r1")
    assert out["outcome"] == "COMPLETE"
    first = Path(gpt.load_state(w.cwd, did)["replies"][0]["saved"])
    other = w.docs / "other-seat.md"
    other.write_text("another seat's opinion\n", encoding="utf-8")
    _, out = gpt_supplement(w, did, other, phase="cross_review")
    assert out["outcome"] == "SENT", out
    sid = out["supplement_id"]
    artifact = w.from_log(did, "design", first)
    rc, out, err = w.record(artifact)
    assert rc == 2 and sid in err, (out, err)  # stalled effect strands the seat
    rc, out, err = w.abandon(did, "--effect-id", sid, reason="cross review never answered")
    assert rc == 0 and out["reservation_state"] == "send_uncertain", (out, err)
    rc, out, err = w.record(artifact)
    assert rc == 0, (out, err)
    res = w.res(did)
    assert res["state"] == "recorded" and [e["state"] for e in res["supplements"]] == ["abandoned"], res
    assert [r["dispatch_id"] for r in w.ledger_rows("direct-seat")] == [did]


def test_abandon_refuses_settled_work_and_missing_reason(w):
    did = "done-rev0001"
    assert w.web("chatgpt-web", did)[0] == 0
    report = w.collect(did, P.reply_text(gpt.load_state(w.cwd, did)["request"]), "rid-done")
    w.record(w.from_log(did, "design", report))
    assert w.res(did)["state"] == "recorded"
    before = (w.run / "ledger.jsonl").read_bytes()
    rc, out, _ = w.abandon(did)
    assert rc == 2 and out["status"] == "NOT_ABANDONED" and "recorded" in out["reason"], out
    assert (w.run / "ledger.jsonl").read_bytes() == before and w.res(did)["state"] == "recorded"
    # a finished_unrecorded closure review is settled too
    w.freeze_without_design_seats()
    snap = w.snapshot()
    review = "fin-rev00001"
    w.review(review, w.attest(snap), evidence=snap["snapshot_file"])
    assert w.res(review)["state"] == "finished_unrecorded"
    rc, out, _ = w.abandon(review)
    assert rc == 2 and "finished_unrecorded" in out["reason"], out
    # reason / actor are mandatory (argparse and blank)
    for argv in (["--reason", "x"], ["--actor", "x"]):
        rc, out, err = cli(L, ["abandon-effect", "--run", str(w.run), "--dispatch-id", did, *argv])
        assert rc == 2
    for reason, actor in ((" ", "a"), ("r", " ")):
        rc, out, _ = w.abandon("nope-rev0001", reason=reason, actor=actor)
        assert rc == 2 and out["status"] == "NOT_ABANDONED"
    rc, out, _ = w.abandon("nope-rev0001")
    assert rc == 2 and "missing" in out["reason"]


def test_abandon_is_idempotent_and_never_a_receipt(w):
    did = "idem-rev0001"
    assert w.web("chatgpt-web", did)[0] == 0
    assert w.abandon(did)[0] == 0
    ledger_bytes = (w.run / "ledger.jsonl").read_bytes()
    rc, out, _ = w.abandon(did)
    assert rc == 0 and out["status"] == "ALREADY_ABANDONED"
    assert (w.run / "ledger.jsonl").read_bytes() == ledger_bytes and len(w.ledger_rows("abandon-effect")) == 1
    for state in ("recorded", "finished_unrecorded", "not_sent"):  # no later transition can turn it into a result
        with pytest.raises(ValueError):
            L.settle_dispatch(w.run, dispatch_id=did, state=state, receipt_sha256="a" * 64 if "rec" in state else None)
    with pytest.raises(ValueError):
        L.claim_dispatch_send(w.run, dispatch_id=did)
    assert w.res(did)["state"] == "abandoned" and w.sends() == 1


# ======================================================================================================================
# B. successor first append survives a crash
# ======================================================================================================================

def successor_start_args(w, receipt, ext, adm):
    admission = json.loads(Path(adm).read_text(encoding="utf-8"))
    new_initial = w.docs / "successor-initial.md"
    new_initial.write_text("successor initial evidence\n", encoding="utf-8")
    return ["start", "--run", str(w.run.parent / "goal-succ"), "--ledger-schema", "v2", "--run-id", "run-succ-1",
            "--project-id", str(w.cwd.resolve()), "--contract-floor-digest", sha(b"floor"),
            "--policy-digest", admission["policy_digest"], "--initial-evidence", str(new_initial),
            "--admission-artifact", adm, "--goal-id", "goal1", "--route-id", "route-b", "--dependency-manifest", str(ext)]


@pytest.mark.parametrize("crash_at", ["after_append", "before_append"])
def test_F3_successor_start_crash_converges(w, monkeypatch, crash_at):
    snap, receipt, ext, adm = P.successor_world(w)
    monkeypatch.setenv("SLE_SUCCESSOR_REVIEW_CLOSURE", receipt)
    arts = [w.review(f"succ-rev{i:03d}", P.route_attest(snap, ext, "route-b"), evidence=snap["snapshot_file"], extra=[ext])
            for i in (1, 2)]
    monkeypatch.delenv("SLE_SUCCESSOR_REVIEW_CLOSURE")
    rc, out, err = cli(L, P.successor_args(w, receipt, ext, "route-b", adm, arts))
    assert rc == 0 and out["status"] == "ADMITTED", (out, err)
    args = successor_start_args(w, receipt, ext, adm) + ["--successor-admission", out["receipt"]]
    succ = w.run.parent / "goal-succ"
    authority_file = L._ledger_lock_path(succ, "goal1").with_suffix(".json")
    real_append = L._append_unlocked
    real_persist = L._Authority.persist
    if crash_at == "after_append":
        crash_second_persist(monkeypatch)  # killed after the first row is on disk, before the hand-over is persisted
    else:
        def killed(run, rec, authority=None, post=None):
            real_append(run, rec, authority, post)  # intent persisted ...
            (run / "ledger.jsonl").unlink()  # ... but the process died before a single byte reached the ledger
            raise Crash("killed")

        monkeypatch.setattr(L, "_append_unlocked", killed)
    with pytest.raises(Crash):
        cli(L, args)
    monkeypatch.setattr(L, "_append_unlocked", real_append)
    monkeypatch.setattr(L._Authority, "persist", real_persist)
    rc, out, err = cli(L, args)  # the same public command converges
    assert rc == 0, (out, err)
    assert json.loads(authority_file.read_text(encoding="utf-8"))["lifecycle"] == "ACTIVE"
    assert len(L._ledger(succ)) == 1 and L._ledger(succ)[0]["predecessor_closure_sha256"]
    with L._ledger_lock(succ) as authority:  # an ordinary lock entry (what check / dispatch use) is healthy
        assert authority["ledger_sha256"] == L._sha(succ / "ledger.jsonl") and "append_intent" not in authority


# ======================================================================================================================
# C. CLOSING always has an exit
# ======================================================================================================================

def test_F4_prepared_but_uncommitted_closure_can_be_reopened(w, monkeypatch):
    w.freeze_without_design_seats()
    snap = w.snapshot()
    proof = w.proof(snap, w.closure_reviews(snap, "first"))
    real = L._finish_closing

    def brake_before_commit(*args, **kwargs):
        w.log("log.codex.jsonl", {"status": "pause", "command": "review", "policy_run_id": w.run_id, "ts": L._now()})
        return real(*args, **kwargs)

    monkeypatch.setattr(L, "_finish_closing", brake_before_commit)
    rc, out, err = w.close(proof)
    assert rc == 2, (out, err)
    authority = w.authority()
    assert authority["lifecycle"] == "CLOSING" and authority["pending_closure"], "the receipt was prepared, not committed"
    monkeypatch.setattr(L, "_finish_closing", real)
    w.log("log.codex.jsonl", {"status": "ok", "command": "review", "policy_run_id": w.run_id, "ts": L._now()})
    rc, out, err = w.close(proof, "--resume")
    assert rc == 2 and w.authority()["lifecycle"] == "CLOSING", "resume stays strict about foreign rows"
    rc, out, err = cli(L, ["reopen-closure", "--run", str(w.run), "--reason", "brake released after the receipt was prepared"])
    assert rc == 0 and out["status"] == "REOPENED", (out, err)
    authority = w.authority()
    assert authority["lifecycle"] == "ACTIVE" and "pending_closure" not in authority
    attempt = authority["closure_attempts"][0]
    assert attempt["abandoned_pending_closure"]["path"] and attempt["reason"].startswith("brake released")
    receipt = w.close_fully("second")  # a new snapshot and new reviews close it for real
    assert receipt["status"] == "CLOSED_INCOMPLETE"
    rc, out, _ = cli(L, ["reopen-closure", "--run", str(w.run), "--reason", "too late"])
    assert rc == 2 and out["status"] == "NOT_REOPENED", "a committed closure is never reopened"


# ======================================================================================================================
# D. torn ledger tail: only a provable strict prefix of the intended row is completed
# ======================================================================================================================

class TornWrite:
    """Wraps the real ledger append handle: writes only the first `keep` bytes, then the process 'dies'."""

    def __init__(self, handle, keep):
        self.handle, self.keep = handle, keep

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.handle.close()
        return False

    def write(self, data):
        self.handle.write(data[:self.keep])
        self.handle.flush()
        raise Crash("killed mid-write")


def tear_next_ledger_append(monkeypatch, keep):
    """Returns the undo callable (monkeypatch.undo() would also drop the world's own patches)."""
    real_open = Path.open

    def opener(self, mode="r", *args, **kwargs):
        handle = real_open(self, mode, *args, **kwargs)
        if self.name == "ledger.jsonl" and mode == "ab":
            return TornWrite(handle, keep)
        return handle

    monkeypatch.setattr(Path, "open", opener)
    return lambda: monkeypatch.setattr(Path, "open", real_open)


def test_F6_torn_tail_of_the_intended_row_is_completed(w, monkeypatch):
    did = "torn-rev0001"
    assert w.web("chatgpt-web", did)[0] == 0
    report = w.collect(did, P.reply_text(gpt.load_state(w.cwd, did)["request"]), "rid-torn")
    artifact = w.from_log(did, "design", report)
    untear = tear_next_ledger_append(monkeypatch, keep=57)
    with pytest.raises(Crash):
        cli(L, ["record-seat", "--run", str(w.run), "--artifact", artifact])
    untear()
    raw = (w.run / "ledger.jsonl").read_bytes()
    assert not raw.endswith(b"\n"), "the ledger really ends in a torn row"
    reservation = w.authority()["reservations"][did]  # the next lock entry completes the append and settles the seat
    assert reservation["state"] == "recorded", reservation
    assert [r["dispatch_id"] for r in w.ledger_rows("direct-seat")] == [did]
    assert (w.run / "ledger.jsonl").read_bytes().startswith(raw), "the fragment was completed, never rewritten"
    rc, out, err = w.record(artifact)
    assert rc == 2 and "重複" in err, "a retry is the ordinary duplicate refusal"


def test_F6_fragment_that_is_not_the_intended_prefix_stays_fail_closed(w, monkeypatch):
    did = "torn-rev0002"
    assert w.web("chatgpt-web", did)[0] == 0
    report = w.collect(did, P.reply_text(gpt.load_state(w.cwd, did)["request"]), "rid-torn2")
    artifact = w.from_log(did, "design", report)
    untear = tear_next_ledger_append(monkeypatch, keep=57)
    with pytest.raises(Crash):
        cli(L, ["record-seat", "--run", str(w.run), "--artifact", artifact])
    untear()
    raw = bytearray((w.run / "ledger.jsonl").read_bytes())
    raw[-3] ^= 0x01  # the fragment is no longer a prefix of the row the intent promised
    (w.run / "ledger.jsonl").write_bytes(bytes(raw))
    with pytest.raises(OSError, match="stale worktree"):
        w.authority()


# ======================================================================================================================
# E. non-research flows keep their d21f3b9 hard-pause reading
# ======================================================================================================================

def old_paused(rows, run_id, commands):
    """The d21f3b9 rule, verbatim in effect: only rows bound to this run count; a later ok of the same run clears them."""
    paused = {}
    for row in rows:
        names = {sle_policy.norm_command(part.strip()) for part in str(row.get("command") or "").split("+") if part.strip()}
        for command in [c for c in commands if c in names]:
            if row.get("policy_run_id") != run_id:
                continue
            if row.get("status") in ("pause", "blocked", "orphan_reap_failed"):
                paused[command] = row["status"]
            elif row.get("status") == "ok":
                paused.pop(command, None)
    return paused


UNBOUND_AFTER_LOCK = [{"status": "blocked", "command": "review"}]
LEGACY_CASES = {
    "unbound-blocked-after-lock": UNBOUND_AFTER_LOCK,
    "unbound-pause-then-other-run-ok": [{"status": "pause", "command": "review"},
                                        {"status": "ok", "command": "review", "policy_run_id": "other"}],
    "bound-pause": [{"status": "pause", "command": "review", "policy_run_id": "RUN"}],
    "bound-pause-then-ok": [{"status": "pause", "command": "review", "policy_run_id": "RUN"},
                            {"status": "ok", "command": "review", "policy_run_id": "RUN"}],
    "bound-pause-other-run-ok": [{"status": "pause", "command": "review", "policy_run_id": "RUN"},
                                 {"status": "ok", "command": "review", "policy_run_id": "other"}],
    "bound-and-unbound": [{"status": "blocked", "command": "review"},
                          {"status": "orphan_reap_failed", "command": "review", "policy_run_id": "RUN"}],
}


@pytest.mark.parametrize("name", sorted(LEGACY_CASES))
def test_E_non_research_pause_reading_equals_d21f3b9(w, name):
    rows = [{**row, "ts": L._now(), **({"policy_run_id": w.run_id} if row.get("policy_run_id") == "RUN" else {})}
            for row in LEGACY_CASES[name]]
    w.log("log.chatgpt.jsonl", *rows)
    commands = sle_policy.COMMANDS_BY_STAGE["review"]
    expected = sorted(f"web:chatgpt:{status}" for status in old_paused(rows, w.run_id, commands).values())
    assert sorted(sle_policy._run_resource_events(str(w.cwd), w.run_id, "review")[1]) == expected
    # the research callers (dispatch, send claim, closure) pass the run start and read the same log more strictly
    strict = sle_policy._run_resource_events(str(w.cwd), w.run_id, "review", unbound_since=w.start["ts"])[1]
    assert set(expected) <= set(strict)


def test_E_unbound_blocked_row_after_the_lock_blocks_research_but_not_a_plain_policy_read(w):
    w.log("log.chatgpt.jsonl", {"status": "blocked", "command": "review", "ts": L._now()})
    assert sle_policy._run_resource_events(str(w.cwd), w.run_id, "review")[1] == []
    assert sle_policy._run_resource_events(str(w.cwd), w.run_id, "review", unbound_since=w.start["ts"])[1] == ["web:chatgpt:blocked"]
    with pytest.raises(SystemExit):
        direct_seat._hard_pause(w.cwd, w.start, "review")
    assert w.owner_scan()["hard_pauses"]
