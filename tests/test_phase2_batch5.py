"""Round-6 batch 5: the gaps batch 4 left open (review of 3e6c105). Same unpatched production-wired world as batch 3;
every assertion goes through a public entry point (`direct_seat.main`, `check_goal_ledger.main`, the providers' `cmd_*`).
Each test names the finding it closes (M2, M3, M5, M6, V2-5, V2-6, V2-7)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _world import World, gem, gem_collect, gem_reply, gpt_collect, gpt_reply  # noqa: E402
import test_phase2_prod_closure as P  # noqa: E402
from test_phase2_prod_closure import L, cli, direct_seat, gpt  # noqa: E402,F401


class Crash(BaseException):
    pass


@pytest.fixture
def ww(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def ledger_bytes(w) -> bytes:
    return (w.run / "ledger.jsonl").read_bytes()


def gem_status(w):
    return gem.cmd_status(argparse.Namespace(cwd=str(w.cwd), dispatch_id=None))[0]


# ======================================================================================================================
# M2: a Gemini dispatch that claimed the send authority and died before the provider answered is not "finished:not_sent"
# ======================================================================================================================

def test_M2_gemini_killed_after_claim_stays_open_and_is_never_reported_as_not_sent(ww, monkeypatch):
    w, did = ww, "m2-gemini0001"

    def killed(action, **kw):
        if action in ("dispatch", "supplement", "send"):
            raise Crash("process killed after the send claim, before the provider returned")
        return w.ego(action, **kw)

    monkeypatch.setattr(gem, "_run_ego", killed)
    with pytest.raises(Crash):
        w.web_dispatch("gemini-web", "review", "design", did)
    assert w.res(did)["state"] == "send_uncertain", "the Goal authority already holds the one send"
    out = gem_status(w)
    row = next(r for r in out["dispatches"] if r["dispatch_id"] == did)
    assert row["send_state"] != "not_sent" and not row["state"].startswith("finished"), row
    assert did in out["open"], out
    assert w.res(did)["state"] == "send_uncertain" and not w.ego.sent(), "status neither settles nor re-sends"
    monkeypatch.setattr(gem, "_run_ego", w.ego)  # the restarted process can still reconcile with collect
    state = gem._load(w.cwd, did)
    result, _ = gem_collect(w, did, gem_reply(state))
    assert result["outcome"] == "COMPLETE", result
    assert not w.ego.sent(), "collect never re-issues the send authority"


# ======================================================================================================================
# M5 + V2-5: from-log credentials, successor receipts and restore copies are published atomically; a torn leftover recovers
# ======================================================================================================================

from test_phase2_abandon import W, w  # noqa: E402,F401


def tear(path: Path, keep: int) -> bytes:
    """What the old direct `xb` write left behind when the process died part-way through it."""
    whole = path.read_bytes()
    path.write_bytes(whole[:keep])
    return whole


@pytest.mark.parametrize("keep", [0, 40])
def test_M5_from_log_credential_torn_leftover_recovers_on_the_same_inputs_with_an_audit_row(ww, keep):
    w, did = ww, "m5-review0001"
    assert w.web_dispatch("chatgpt-web", "review", "design", did)[0] == 0
    out, _ = gpt_collect(w, did, gpt_reply(gpt.load_state(w.cwd, did)["request"]), rid="r-m5")
    assert out["outcome"] == "COMPLETE"
    report = Path(gpt.load_state(w.cwd, did)["replies"][-1]["saved"])
    rc, artifact = w.from_log(did, "chatgpt-web", "review", "design", [w.evid], report)
    assert rc == 0, artifact
    path = Path(artifact)
    whole = tear(path, keep)
    rc, again = w.from_log(did, "chatgpt-web", "review", "design", [w.evid], report)
    assert rc == 0 and again == artifact, (rc, again)
    assert path.read_bytes() == whole, "the same inputs rebuild the identical credential"
    audit = path.parent / "replaced-torn-artifacts.jsonl"
    rows = [json.loads(x) for x in audit.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1 and rows[0]["found_size"] == keep and rows[0]["path"] == artifact
    assert w.record(artifact)[0] == 0 and w.res(did)["state"] == "recorded"
    rc, third = w.from_log(did, "chatgpt-web", "review", "design", [w.evid], report)  # an intact one is left alone: no new row
    assert rc == 0 and len(audit.read_text(encoding="utf-8").splitlines()) == 1


def test_M5_successor_receipt_torn_leftover_recovers_on_the_same_inputs(w, monkeypatch):
    snap, receipt, ext, adm = P.successor_world(w)
    monkeypatch.setenv("SLE_SUCCESSOR_REVIEW_CLOSURE", receipt)
    arts = [w.review(f"succ-rev{i:03d}", P.route_attest(snap, ext, "route-b"), evidence=snap["snapshot_file"], extra=[ext])
            for i in (1, 2)]
    monkeypatch.delenv("SLE_SUCCESSOR_REVIEW_CLOSURE")
    rc, out, err = cli(L, P.successor_args(w, receipt, ext, "route-b", adm, arts))
    assert rc == 0 and out["status"] == "ADMITTED", (out, err)
    path = Path(out["receipt"])
    tear(path, 25)
    rc, again, err = cli(L, P.successor_args(w, receipt, ext, "route-b", adm, arts))
    assert rc == 0 and again["status"] == "ADMITTED" and again["receipt"] == out["receipt"], (again, err)
    assert json.loads(path.read_text(encoding="utf-8"))["schema"] == "sle-successor-admission/v1"
    assert len((path.parent / "replaced-torn-receipts.jsonl").read_text(encoding="utf-8").splitlines()) == 1
    # an intact receipt that differs is still a collision, not a "torn" file
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, "route_id": "other"}), encoding="utf-8")
    rc, out2, err = cli(L, P.successor_args(w, receipt, ext, "route-b", adm, arts))
    assert rc != 0, (out2, err)


def restore_args(w, source, digest):
    return ["restore-evidence", "--run", str(w.run), "--cwd", str(w.cwd), "--source-path", str(source), "--sha256", digest]


def test_M5_restored_copy_torn_leftover_recovers_and_the_corrupt_object_audit_follows_the_replacement(ww, monkeypatch):
    w = ww
    source = w.cwd / "docs" / "torn-copy.md"
    source.write_text("evidence whose restored copy and store object were both torn\n", encoding="utf-8")
    digest = P.sha(source.read_bytes())
    target = L._cas_path(w.run, digest)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(source.read_bytes()[:9])
    root = w.run.resolve().parent.parent / "evidence" / "restored" / digest
    root.mkdir(parents=True)
    (root / source.name).write_bytes(source.read_bytes()[:5])  # a half-written restored copy
    rc, out, err = cli(L, restore_args(w, source, digest))
    assert rc == 0 and out["status"] == "RESTORED_EXACT_BYTES", (out, err)
    assert (root / source.name).read_bytes() == source.read_bytes() and L._cas_verify(w.run, {"sha256": digest, "object_path": str(target)})
    assert len((root / "replaced-torn-copies.jsonl").read_text(encoding="utf-8").splitlines()) == 1
    assert len((root / "replaced-corrupt-objects.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_V25_corrupt_object_audit_row_is_written_only_after_the_replacement_succeeded(ww, monkeypatch):
    w = ww
    source = w.cwd / "docs" / "audit-order.md"
    source.write_text("evidence whose store object was torn\n", encoding="utf-8")
    digest = P.sha(source.read_bytes())
    target = L._cas_path(w.run, digest)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(source.read_bytes()[:7])
    root = w.run.resolve().parent.parent / "evidence" / "restored" / digest
    real = L._cas_capture_bytes

    def failing(*a, **k):
        raise OSError("disk full while replacing the object")

    monkeypatch.setattr(L, "_cas_capture_bytes", failing)
    rc, out, err = cli(L, restore_args(w, source, digest))
    assert rc != 0 and out["status"] == "UNRECOVERABLE_OR_UNKNOWN", (out, err)
    assert not (root / "replaced-corrupt-objects.jsonl").exists(), "no audit row for a replacement that did not happen"
    monkeypatch.setattr(L, "_cas_capture_bytes", real)
    rc, out, err = cli(L, restore_args(w, source, digest))  # the same inputs, after the failure
    assert rc == 0 and len((root / "replaced-corrupt-objects.jsonl").read_text(encoding="utf-8").splitlines()) == 1


# ======================================================================================================================
# M3: a credential whose sealed purpose can no longer be read is held, not waved through (historical packets stay legal)
# ======================================================================================================================

def sealed_review(w, did):
    assert w.web_dispatch("chatgpt-web", "review", "design", did)[0] == 0
    out, _ = gpt_collect(w, did, gpt_reply(gpt.load_state(w.cwd, did)["request"]), rid="r-" + did)
    assert out["outcome"] == "COMPLETE"
    report = Path(gpt.load_state(w.cwd, did)["replies"][-1]["saved"])
    rc, artifact = w.from_log(did, "chatgpt-web", "review", "design", [w.evid], report)
    assert rc == 0, artifact
    return artifact, L._cas_packet_path(w.run, did)


@pytest.mark.parametrize("damage", ["deleted", "unparseable", "not-an-object", "purpose-string"])
def test_M3_artifact_generated_then_purpose_evidence_lost_is_held_with_zero_writes_and_records_once_restored(ww, damage):
    w, did = ww, "m3-lost" + damage[:3] + "01"
    artifact, packet = sealed_review(w, did)
    good = packet.read_bytes()
    data = json.loads(good)
    bad = {"deleted": None, "unparseable": b"{ torn", "not-an-object": b"[1, 2]",
           "purpose-string": json.dumps({**data, "purpose": "design"}).encode()}[damage]
    packet.unlink() if bad is None else packet.write_bytes(bad)
    before = (ledger_bytes(w), w.res(did))
    rc, msg = w.record(artifact)
    assert rc == 2 and "派發封包" in msg and "保留待核" in msg, (rc, msg)
    assert (ledger_bytes(w), w.res(did)) == before, "zero writes"
    packet.write_bytes(good)
    assert w.record(artifact)[0] == 0 and w.res(did)["state"] == "recorded"


def test_M3_historical_packet_without_a_purpose_key_still_records(ww):
    w, did = ww, "m3-historic01"
    artifact, packet = sealed_review(w, did)
    data = json.loads(packet.read_bytes())
    data.pop("purpose")
    packet.write_bytes(json.dumps(data).encode())
    assert w.record(artifact)[0] == 0 and w.res(did)["state"] == "recorded", "the pre-purpose format keeps its verifiable scope"


# ======================================================================================================================
# M6 + V2-6: record-seat reads the credential once; the gap plan asks the same admission predicate (fence included)
# ======================================================================================================================

def recorded_digests(w, did, artifact):
    row = next(r for r in L._ledger(w.run) if r["event"] == "direct-seat" and r["dispatch_id"] == did)
    return row["runtime_artifact_sha256"], w.res(did)["artifact_sha256"]


def test_M6_credential_swapped_between_reads_cannot_split_the_row_and_the_reservation(ww, monkeypatch):
    w, did = ww, "m6-swap000001"
    artifact, _ = sealed_review(w, did)
    target = Path(artifact).resolve()
    original = target.read_bytes()
    real_text, real_bytes, state = Path.read_text, Path.read_bytes, {"swapped": False}

    def swap_after_first_read():
        if not state["swapped"]:
            state["swapped"] = True
            with open(target, "wb") as stream:  # another writer replaces the credential right after record-seat read it
                stream.write(original + b"\n")

    def read_text(self, *a, **k):
        data = real_text(self, *a, **k)
        if self.resolve() == target:
            swap_after_first_read()
        return data

    def read_bytes(self):
        data = real_bytes(self)
        if self.resolve() == target:
            swap_after_first_read()
        return data

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    rc, msg = w.record(artifact)
    monkeypatch.undo()
    assert state["swapped"], "the swap hook must have fired"
    if rc == 0:
        row_sha, reservation_sha = recorded_digests(w, did, artifact)
        assert row_sha == reservation_sha == P.sha(original), "the row and the reservation describe the bytes that were parsed"
    else:
        assert rc == 2 and w.res(did)["state"] != "recorded"


def test_M6_public_record_seat_row_and_reservation_carry_the_digest_of_the_file(ww):
    """Regression for the patch-based test above: the unpatched CLI path still wires the single read through."""
    w, did = ww, "m6-plain00001"
    artifact, _ = sealed_review(w, did)
    assert w.record(artifact)[0] == 0
    row_sha, reservation_sha = recorded_digests(w, did, artifact)
    assert row_sha == reservation_sha == P.sha(Path(artifact).read_bytes())
    assert w.record(artifact)[0] == 2, "a settled credential is still a duplicate"


def test_V26_fenced_goal_is_not_offered_record_seat_and_record_seat_refuses_it(ww):
    w, did = ww, "v26-fenced0001"
    artifact, _ = sealed_review(w, did)
    plan = L.gap_plan(w.run, w.cwd)
    assert [a for a in plan["actions"] if a["type"] == "RECORD_SEAT"], "control: an ACTIVE Goal offers the recordable credential"
    authority = L._ledger_lock_path(w.run, "goal1").with_suffix(".json")
    state = json.loads(authority.read_text(encoding="utf-8"))
    authority.write_text(json.dumps({**state, "lifecycle": "CLOSING"}), encoding="utf-8")
    before = ledger_bytes(w)
    assert w.record(artifact)[0] == 2 and ledger_bytes(w) == before
    plan = L.gap_plan(w.run, w.cwd)
    assert not [a for a in plan["actions"] if a["type"] == "RECORD_SEAT"], "the plan must not offer what record-seat refuses"
