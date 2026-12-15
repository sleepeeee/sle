"""Production-wired closure / successor / recovery regressions (round-4b review of cc0bfd1, findings 1-9).

Nothing here patches ledger internals or hand-builds closure seats. The world is the real thing: a real
`sle_policy.lock`, `direct_seat.admit`, `check_goal_ledger start --ledger-schema v2`, `direct_seat web-dispatch` ->
`web_seat.main` -> the real ChatGPT provider (dispatch / collect), `direct_seat from-log`, `check_goal_ledger record-seat`,
`closure-snapshot`, `close-incomplete`, `successor-admit`. Only the bridge (transport), the git push check and the
hand-appended "frozen without design seats" row (the incident state a closure exists for) are stand-ins.
Every assertion goes through a public CLI entry point (`main([...])`).
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import check_goal_ledger as L  # noqa: E402
import chatgpt_seat as gpt  # noqa: E402
import direct_seat  # noqa: E402
import sle_policy  # noqa: E402


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def hx(c: str) -> str:
    return c * 40


class Out(io.StringIO):
    def reconfigure(self, **_):
        pass


def cli(mod, argv):
    """Run a public `main([...])`; returns (rc, parsed last JSON line | raw text, stderr)."""
    out, err = Out(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = mod.main(argv)
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else ("SystemExit", str(exc.code))
    text = out.getvalue().strip()
    for candidate in (text, text.splitlines()[-1] if text else ""):
        try:
            return rc, json.loads(candidate), err.getvalue()
        except ValueError:
            continue
    return rc, text, err.getvalue()


class Bridge:
    def __init__(self):
        self.q: dict = {}

    def queue(self, verb, *rows):
        self.q.setdefault(verb, []).extend(rows)

    def __call__(self, argv, cwd, timeout):
        verb = argv[0]
        default = ({"status": "sent", "conv_url": "https://chatgpt.com/c/" + argv[argv.index("--topic") + 1]}
                   if verb == "send" else {"status": "pending"} if verb == "read" else {"status": "ok"})
        queued = self.q.get(verb)
        return queued.pop(0) if queued else default


def reply_text(req: dict, **over) -> str:
    finding = {"title": "a.py boundary not checked", "severity": "Minor",
               "evidence": {"repo": "o/r", "sha": hx("a"), "path": "a.py", "lines": "1-2"}}
    body = {"protocol": gpt.PROTOCOL, "status": "COMPLETE",
            "reviewer": {"host": "chatgpt-web", "model": "GPT-X", "independence": "separate-conversation"},
            "contracts_read": [{"repo": "sleepeeee/sle", "sha": hx("c"), "path": "AGENTS.md"}],
            "coverage": {"checked": ["read AGENTS.md and council.md"], "not_checked": [], "limitations": []},
            "evidence_requests": [],
            "report_markdown": "This is a complete review report covering the contract, coverage, and every finding with "
                               "explanations and recommendations for the main agent to spot check; files and lines cited "
                               "were checked against the fixed snapshot, limits listed under coverage.",
            "score": 8, "verdict": None, "findings": [finding], "strategic_findings": []}
    body.update({key: req[key] for key in gpt.ECHO})
    body.update(over)
    return "```json\n" + json.dumps(body, ensure_ascii=False, indent=2) + "\n```"


@pytest.fixture
def prod(tmp_path, monkeypatch):
    for key in ("SLE_POLICY_SET", "SLE_POLICY_SHA", "SLE_POLICY_STAGE", "SLE_POLICY_COMMAND", "SLE_POLICY_HOST",
                "SLE_POLICY_RUN_ID", "SLE_RESOURCE_OBSERVATION", "SLE_SUCCESSOR_REVIEW_CLOSURE"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / "_none.json").write_text('{"setup": {"confirmed": true}, "consent": {"web_transfer": "allow", "paid_resources": "allow", "cli_fallback": "allow"}, "council": {"dispatch": {"chatgpt": {"plan":"merged","ship":"merged","review":"split","drift_hunt":"split","muse":"split"}}, "fallback": {"custom_backends": ["school-agent"]}}}', encoding="utf-8")
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(tmp_path / "_none.json"))
    monkeypatch.setenv("SLE_WEB_COOLDOWN_DIR", str(tmp_path / "cool"))
    bridge = Bridge()
    monkeypatch.setattr(gpt, "TRANSPORT", bridge)
    monkeypatch.setattr(gpt, "ensure_pushed", lambda *a, **k: None)
    monkeypatch.setattr(gpt, "make_check_ref", lambda st: (lambda repo, s, p, ln=None: None))
    monkeypatch.setattr(direct_seat, "_probe", lambda profile: (True, "fake"))
    return World(tmp_path, bridge, monkeypatch)


class World:
    """Real start of a v2 Goal (goal id == change == run dir name) with a dependency manifest naming route-a."""

    def __init__(self, tmp: Path, bridge: Bridge, monkeypatch, change: str = "goal1"):
        self.tmp, self.bridge, self.mp, self.change = tmp, bridge, monkeypatch, change
        self.cwd = tmp / "proj"
        self.run = self.cwd / ".rsx" / "run" / change
        self.council = self.cwd / ".rsx" / "run" / "council"
        self.council.mkdir(parents=True)
        self.run_id = "run-prod-1"
        self.docs = self.cwd / "docs"
        self.docs.mkdir()
        self.initial = self.docs / "initial.md"
        self.initial.write_text("initial locked evidence\n", encoding="utf-8")
        self.deps = self.docs / "deps.json"
        self.deps.write_text(json.dumps({"schema": "sle-goal-dependency-manifest/v1", "goal_id": change, "revision": 1,
                                         "routes": [self.route("route-a")]}), encoding="utf-8")
        self.policy = sle_policy.lock(str(self.cwd), self.run_id)["sha"]
        self.admission = self.admit(self.run_id, self.policy)
        rc, _, err = cli(L, ["start", "--run", str(self.run), "--ledger-schema", "v2", "--run-id", self.run_id,
                             "--project-id", str(self.cwd.resolve()), "--contract-floor-digest", sha(b"floor"),
                             "--policy-digest", self.policy, "--initial-evidence", str(self.initial),
                             "--admission-artifact", self.admission, "--goal-id", change,
                             "--dependency-manifest", str(self.deps), "--route-id", "route-a"])
        assert rc == 0, err
        self.start = L._ledger(self.run)[0]
        self.evid = self.docs / "criteria.md"
        self.evid.write_text("evidence A for review\n", encoding="utf-8")
        self.prompt = self.docs / "prompt.md"
        self.prompt.write_text("please review the criteria\n", encoding="utf-8")

    def route(self, route_id: str, depends=()):
        return {"route_id": route_id, "depends_on": list(depends), "dependency_status": "known",
                "evidence": [{"path": str(self.initial), "sha256": L._sha(self.initial)}]}

    def admit(self, run_id: str, policy: str) -> str:
        ns = argparse.Namespace(cwd=self.cwd, run_id=run_id, policy_digest=policy, profile=["chatgpt-web"])
        return direct_seat.admit(ns, probe=lambda name: (True, "fake"))["admission"]

    def freeze_without_design_seats(self):
        """The incident state: a first freeze that no later legal seat can repair (what closure exists for)."""
        L._append(self.run, {"event": "freeze", "ts": L._now(), "ledger_schema": L.LEDGER_V2, "event_id": uuid.uuid4().hex,
                             "event_seq": 2, "observed_at": L._now(), "files": {}, "causation_ids": [],
                             "evidence_objects": [], "label": "frozen without design seats"})

    def authority(self) -> dict:
        with L._ledger_lock(self.run, allow_closing=True) as authority:
            return json.loads(json.dumps(authority))

    def log(self, name: str, *rows):
        with (self.council / name).open("a", encoding="utf-8") as stream:
            for row in rows:
                stream.write(json.dumps(row) + "\n")

    # ---- provider flow, all through public entry points ---------------------------------------------------------------
    def dispatch(self, did, stage, evidence, extra=(), run=None):
        argv = ["web-dispatch", "--cwd", str(self.cwd), "--run", str(run or self.run), "--profile", "chatgpt-web",
                "--kind", "review", "--stage", stage, "--evidence", str(evidence), *map(str, extra),
                "--prompt-file", str(self.prompt), "--host", "claude", "--target-repo", "o/r", "--head-sha", hx("a"),
                "--sle-sha", hx("c"), "--mission", "m", "--task", "t", "--focus", "f", "--dispatch-id", did]
        gpt._cool_file().unlink(missing_ok=True)
        return cli(direct_seat, argv)

    def collect(self, did, text, rid):
        self.bridge.queue("read", {"status": "ok", "fresh": True, "reply_id": rid, "human_turns": [], "reply_text": text})
        gpt._cool_file().unlink(missing_ok=True)
        out, code = gpt.cmd_collect(argparse.Namespace(cwd=str(self.cwd), dispatch_id=did, wait_min=0, give_up=False,
                                                       retry=False, replay=False, ack_human=False, resend=False))
        assert out["outcome"] == "COMPLETE" and code == 0, out
        return Path(gpt.load_state(self.cwd, did)["replies"][-1]["saved"])

    def evidence_objects(self, did):
        packet = json.loads(L._cas_packet_path(self.run, did).read_text(encoding="utf-8"))
        return [o["object_path"] for o in packet["objects"] if o.get("role") != "context"]

    def from_log(self, did, stage, report, run=None):
        rc, out, err = cli(direct_seat, ["from-log", "--cwd", str(self.cwd), "--run", str(run or self.run),
                                         "--profile", "chatgpt-web", "--kind", "review", "--stage", stage,
                                         "--evidence", *self.evidence_objects(did), "--dispatch-id", did,
                                         "--report", str(report)])
        assert rc == 0, (out, err)
        return out["artifact"]

    def record(self, artifact, run=None):
        return cli(L, ["record-seat", "--run", str(run or self.run), "--artifact", str(artifact)])

    def review(self, did, attest, *, evidence, extra=(), stage="closure", run=None, doctor=False, record=True):
        """Dispatch -> reply (with the attestation block) -> collect -> from-log -> record-seat. Returns the artifact path."""
        rc, out, err = self.dispatch(did, stage, evidence, extra, run)
        assert rc == 0, (out, err)
        request = gpt.load_state(self.cwd, did)["request"]
        text = reply_text(request, **attest)  # the consent is a field of the formal return, not a second JSON block
        report = self.collect(did, text, "rid-" + did)
        artifact = self.from_log(did, stage, report, run)
        if doctor:  # a real source event, a settled reservation, but a DIFFERENT report than the owner received
            other = report.with_name(report.name + ".altered.md")
            other.write_text(text + "\nappended after the fact\n", encoding="utf-8")
            data = json.loads(Path(artifact).read_text(encoding="utf-8"))
            data.update(report=str(other), report_sha256=L._sha(other))
            altered = Path(artifact).with_name("altered-" + Path(artifact).name)
            altered.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            if record:  # record-seat itself now refuses the doctored file (test_phase2_batch2); settle with the genuine artifact
                rc, out, err = self.record(artifact, run)
                assert rc == 0, (out, err)
                assert self.record(altered, run)[0] == 2
            return str(altered)
        if record:
            rc, out, err = self.record(artifact, run)
            assert rc == 0, (out, err)
        return str(artifact)

    # ---- closure ------------------------------------------------------------------------------------------------------
    def snapshot(self):
        rc, out, err = cli(L, ["closure-snapshot", "--run", str(self.run), "--cwd", str(self.cwd)])
        assert rc == 0, (out, err)
        return out

    def attest(self, snap, **over):
        s = snap["closure_snapshot"]
        return {"schema": "sle-batch-closure-review/v2", "verdict": "CLOSED_INCOMPLETE", "ledger_sha256": s["ledger_sha256"],
                "closure_snapshot_sha256": snap["closure_snapshot_sha256"], "gap_plan_sha256": s["gap_plan_sha256"], **over}

    def closure_reviews(self, snap, tag, *, count=2, **per_seat):
        evidence = snap["snapshot_file"]
        return [self.review(f"{tag}-rev{i:03d}", self.attest(snap), evidence=evidence, **per_seat.get(i, {}))
                for i in range(1, count + 1)]

    def proof(self, snap, artifacts) -> Path:
        path = self.docs / f"proof-{uuid.uuid4().hex[:6]}.json"
        path.write_text(json.dumps({"schema": "sle-batch-closure-proof/v2", "scope": "batch",
                                    "failure_class": "LOCAL_UNRECOVERABLE", "ledger_sha256": L._sha(self.run / "ledger.jsonl"),
                                    "closure_snapshot": snap["closure_snapshot"],
                                    "closure_snapshot_sha256": snap["closure_snapshot_sha256"],
                                    "review_receipts": [{"path": a, "sha256": L._sha(Path(a))} for a in artifacts],
                                    "dependency_status": "unresolved"}), encoding="utf-8")
        return path

    def close(self, proof, *extra):
        return cli(L, ["close-incomplete", "--run", str(self.run), "--cwd", str(self.cwd), "--proof", str(proof), *extra])


@pytest.fixture
def closed_scene(prod):
    prod.freeze_without_design_seats()
    return prod


# ======================================================================================================================
# 1 + 7 + 9: the review attestation is bound to the dispatch, the reservation and the owner's raw reply
# ======================================================================================================================

def test_closure_closes_with_bound_reviews_and_labels_same_family(closed_scene):
    w = closed_scene
    snap = w.snapshot()
    assert L._sha(Path(snap["snapshot_file"])) == snap["closure_snapshot_sha256"]  # the file IS the attested digest
    reviews = w.closure_reviews(snap, "ok")  # two ChatGPT contexts: same family, two independent seats
    proof = w.proof(snap, reviews)
    rc, out, err = w.close(proof)
    assert rc == 0 and out["status"] == "CLOSED_INCOMPLETE", (out, err)
    receipt = json.loads(Path(out["receipt"]).read_text(encoding="utf-8"))
    assert receipt["review_diversity"].startswith("同源"), receipt["review_diversity"]  # a label, never a refusal
    assert receipt["proof_sha256"] == L._sha(proof) and receipt["input_set_sha256"]


@pytest.mark.parametrize("variant,needle", [
    ("unrelated-evidence", "bound input"),
    ("other-snapshot", "bound input"),
    ("wrong-report", "owner's raw reply digest"),
])
def test_closure_refuses_reviews_not_bound_to_the_snapshot(closed_scene, variant, needle):
    w = closed_scene
    snap = w.snapshot()
    good = w.review("good-rev001", w.attest(snap), evidence=snap["snapshot_file"])
    if variant == "unrelated-evidence":  # reply echoes the snapshot digest, but the seat was shown something else
        bad = w.review("bad-rev0001", w.attest(snap), evidence=w.evid)
    elif variant == "other-snapshot":  # a review of an earlier snapshot file, relabelled with this snapshot's digest
        stale = L.closure_snapshot(w.run, w.cwd)["snapshot_file"]
        bad = w.review("bad-rev0001", w.attest(snap), evidence=stale)
    else:  # real source event and snapshot, but the artifact carries a report the owner never delivered
        bad = w.review("bad-rev0001", w.attest(snap), evidence=snap["snapshot_file"], doctor=True)
    rc, out, err = w.close(w.proof(snap, [good, bad]))
    assert rc == 2 and out["status"] == "NOT_CLOSED" and needle in out["reason"], out
    assert w.authority()["lifecycle"] == "ACTIVE", "a refused closure must not leave the Goal fenced"


def test_closure_receipt_binds_the_single_proof_read(closed_scene):
    """The proof is read once: rewriting it after verification must not change the digest the receipt records."""
    w = closed_scene
    snap = w.snapshot()
    proof = w.proof(snap, w.closure_reviews(snap, "once"))
    original = L._sha(proof)
    real = L._closure_state_check

    def check_then_rewrite(*args, **kwargs):
        result = real(*args, **kwargs)
        proof.write_text(proof.read_text(encoding="utf-8") + " ", encoding="utf-8")  # same JSON, different bytes
        return result

    w.mp.setattr(L, "_closure_state_check", check_then_rewrite)
    rc, out, err = w.close(proof)
    assert rc == 0, (out, err)
    assert json.loads(Path(out["receipt"]).read_text(encoding="utf-8"))["proof_sha256"] == original


# ======================================================================================================================
# 2: crash windows of record-seat / freeze are recovered together with their reservation transition
# ======================================================================================================================

class Crash(BaseException):
    pass


def seat_rows(w, did) -> int:
    return sum(1 for r in L._ledger(w.run) if r.get("event") == "direct-seat" and r.get("dispatch_id") == did)


def crash_second_persist(mp):
    """Process death after the ledger append and its intent, before the lock's final persist."""
    real, calls = L._Authority.persist, {"n": 0}

    def persist(self):
        calls["n"] += 1
        if calls["n"] == 2:
            raise Crash("killed before the final persist")
        return real(self)

    mp.setattr(L._Authority, "persist", persist)
    return real


def test_record_seat_crash_after_append_is_recovered_and_retry_is_idempotent(prod):
    w = prod
    rc, out, err = w.dispatch("crash-rev001", "design", w.evid)
    assert rc == 0, (out, err)
    report = w.collect("crash-rev001", reply_text(gpt.load_state(w.cwd, "crash-rev001")["request"]), "rid-crash")
    artifact = w.from_log("crash-rev001", "design", report)
    real = crash_second_persist(w.mp)
    with pytest.raises(Crash):
        cli(L, ["record-seat", "--run", str(w.run), "--artifact", artifact])
    w.mp.setattr(L._Authority, "persist", real)
    assert seat_rows(w, "crash-rev001") == 1, "the seat row reached the ledger"
    assert json.loads(L._ledger_lock_path(w.run, "goal1").with_suffix(".json").read_text())["reservations"][
        "crash-rev001"]["state"] == "send_uncertain", "the crash really left the authority behind"
    reservation = w.authority()["reservations"]["crash-rev001"]  # lock entry = recovery
    assert reservation["state"] == "recorded" and reservation["components"] == ["review"], reservation
    rc, out, err = w.record(artifact)  # operator retries: already settled, so the normal duplicate refusal applies
    assert rc == 2 and "重複" in err, (out, err)
    assert w.authority()["reservations"]["crash-rev001"]["state"] == "recorded"
    assert seat_rows(w, "crash-rev001") == 1, "no duplicate row"
    scan = L._scan_owner_effects(w.run, w.cwd, w.run_id)
    assert not [k for k in scan["unsettled_dispatches"] if "crash-rev001" in k], scan["unsettled_dispatches"]


def test_record_seat_retry_without_recovery_marker_still_settles(prod):
    """Crash AFTER the ledger append but with the authority fully lost behind it: the retry reconciles instead of refusing."""
    w = prod
    assert w.dispatch("retry-rev001", "design", w.evid)[0] == 0
    report = w.collect("retry-rev001", reply_text(gpt.load_state(w.cwd, "retry-rev001")["request"]), "rid-retry")
    artifact = w.from_log("retry-rev001", "design", report)
    assert w.record(artifact)[0] == 0
    path = L._ledger_lock_path(w.run, "goal1").with_suffix(".json")
    state = json.loads(path.read_text(encoding="utf-8"))
    state["reservations"]["retry-rev001"].update(state="send_uncertain")  # as if the settlement never persisted
    path.write_text(json.dumps(state), encoding="utf-8")
    rc, out, err = w.record(artifact)
    assert rc == 0, (out, err)
    assert w.authority()["reservations"]["retry-rev001"]["state"] == "recorded"


def test_freeze_crash_after_append_is_recoverable(prod, monkeypatch):
    """freeze (like final-check) appends through the same intent mechanism; its own gate is the only stand-in."""
    w = prod
    monkeypatch.setattr(L, "_v2_first_freeze_blockers", lambda *a, **k: [])
    crash_second_persist(monkeypatch)
    with pytest.raises(Crash):
        cli(L, ["freeze", "--run", str(w.run), str(w.evid)])
    monkeypatch.undo()
    assert '"event": "freeze"' in (w.run / "ledger.jsonl").read_text(encoding="utf-8")
    assert w.authority()["ledger_sha256"] == L._sha(w.run / "ledger.jsonl"), "lock entry adopted the intended append"


# ======================================================================================================================
# 3: a brake after CLOSING was entered has a defined, history-preserving way out
# ======================================================================================================================

def test_brake_before_closing_refuses_without_fencing_the_goal(closed_scene):
    w = closed_scene
    snap = w.snapshot()
    proof = w.proof(snap, w.closure_reviews(snap, "pre"))
    w.log("log.codex.jsonl", {"status": "pause", "command": "review", "policy_run_id": w.run_id, "ts": L._now()})
    rc, out, err = w.close(proof)
    assert rc == 2 and w.authority()["lifecycle"] == "ACTIVE", (out, err)


def test_brake_after_closing_entered_can_be_reopened_and_closed(closed_scene):
    w = closed_scene
    snap = w.snapshot()
    proof = w.proof(snap, w.closure_reviews(snap, "first"))
    real = L.begin_closing

    def brake_in_the_gap(*args, **kwargs):
        generation = real(*args, **kwargs)
        w.log("log.codex.jsonl", {"status": "pause", "command": "review", "policy_run_id": w.run_id, "ts": L._now()})
        return generation

    w.mp.setattr(L, "begin_closing", brake_in_the_gap)
    rc, out, err = w.close(proof)
    assert rc == 2 and "owner scan" in out["reason"], out
    assert w.authority()["lifecycle"] == "CLOSING", "the brake appeared after the fence went up"
    w.mp.setattr(L, "begin_closing", real)
    w.log("log.codex.jsonl", {"status": "ok", "command": "review", "policy_run_id": w.run_id, "ts": L._now()})  # released
    rc, out, err = w.close(proof, "--resume")
    assert rc == 2 and w.authority()["lifecycle"] == "CLOSING", "the old snapshot cannot absorb the release row"
    rc, out, err = cli(L, ["reopen-closure", "--run", str(w.run), "--reason", "brake released after the fence"])
    assert rc == 0 and out["status"] == "REOPENED", (out, err)
    authority = w.authority()
    assert authority["lifecycle"] == "ACTIVE" and len(authority["closure_attempts"]) == 1
    assert authority["closure_attempts"][0]["reason"] == "brake released after the fence"
    snap2 = w.snapshot()
    assert snap2["closure_snapshot_sha256"] != snap["closure_snapshot_sha256"]
    rc, out, err = w.close(w.proof(snap2, w.closure_reviews(snap2, "second")))
    assert rc == 0 and out["status"] == "CLOSED_INCOMPLETE", (out, err)


def test_reopen_refuses_outside_closing(closed_scene):
    w = closed_scene
    rc, out, err = cli(L, ["reopen-closure", "--run", str(w.run), "--reason", "nothing to reopen"])
    assert rc == 2 and out["status"] == "NOT_REOPENED"


# ======================================================================================================================
# 4 + 5: successor-admit through the real CLI, with reviews dispatched after the predecessor closed
# ======================================================================================================================

def successor_world(w):
    w.freeze_without_design_seats()
    snap = w.snapshot()
    rc, out, err = w.close(w.proof(snap, w.closure_reviews(snap, "pred")))
    assert rc == 0, (out, err)
    receipt = out["receipt"]
    ext = w.docs / "deps-r2.json"
    base, _ = L._read_dependency_manifest(w.deps, "goal1")
    ext.write_text(json.dumps({**base, "revision": 2, "parent_manifest_sha256": L._sha(w.deps),
                               "routes": [*base["routes"], w.route("route-b"), w.route("route-c"),
                                          w.route("route-d", depends=["route-a"])]}), encoding="utf-8")
    run_id = "run-succ-1"
    policy = sle_policy.lock(str(w.cwd), run_id)["sha"]
    return snap, receipt, ext, w.admit(run_id, policy)


def route_attest(snap, ext, route):
    return {"schema": "sle-route-dependency-review/v2", "verdict": "INDEPENDENT",
            "closure_snapshot_sha256": snap["closure_snapshot_sha256"], "dependency_manifest_sha256": L._sha(ext),
            "route_id": route}


def successor_args(w, receipt, ext, route, adm, artifacts):
    return ["successor-admit", "--closure", receipt, "--dependency-manifest", str(ext), "--route-id", route,
            "--authorization-artifact", adm, *[x for a in artifacts for x in ("--review-artifact", a)], "--cwd", str(w.cwd)]


def test_successor_reviews_after_closure_and_public_successor_admit(prod):
    w = prod
    snap, receipt, ext, adm = successor_world(w)
    # the predecessor stays fenced for everything else, including dispatching without the receipt-bound window
    rc, out, err = w.dispatch("succ-fence01", "closure", snap["snapshot_file"], [ext])
    assert rc != 0, "a closed predecessor must still refuse an ordinary dispatch"
    w.mp.setenv("SLE_SUCCESSOR_REVIEW_CLOSURE", receipt)
    arts = [w.review(f"succ-rev{i:03d}", route_attest(snap, ext, "route-b"), evidence=snap["snapshot_file"], extra=[ext])
            for i in (1, 2)]
    w.mp.delenv("SLE_SUCCESSOR_REVIEW_CLOSURE")
    assert w.authority()["lifecycle"] == "CLOSED_INCOMPLETE"
    assert L._sha(w.run / "ledger.jsonl") == w.authority()["closure_ledger_sha256"], "predecessor ledger untouched"

    rc, out, err = cli(L, successor_args(w, receipt, ext, "route-b", adm, arts))  # positive: documented public command
    assert rc == 0 and out["status"] == "ADMITTED", (out, err)
    again_rc, again, _ = cli(L, successor_args(w, receipt, ext, "route-b", adm, arts))  # idempotent retry
    assert again_rc == 0 and again["receipt_sha256"] == out["receipt_sha256"]
    admission = json.loads(Path(out["receipt"]).read_text(encoding="utf-8"))
    assert admission["review_diversity"].startswith("同源")

    rc, out, _ = cli(L, successor_args(w, receipt, ext, "route-a", adm, arts))  # the failed route itself
    assert rc == 2 and out["status"] == "DEPENDENT_BLOCKED"
    rc, out, _ = cli(L, successor_args(w, receipt, ext, "route-d", adm, arts))  # depends on the failed route
    assert rc == 2 and out["status"] == "DEPENDENT_BLOCKED"
    rc, out, _ = cli(L, successor_args(w, receipt, ext, "route-c", adm, arts))  # reviews attested route-b, not route-c
    assert rc == 2 and out["status"] == "DENIED" and "attest" in out["reason"], out


def test_successor_review_not_dispatched_with_the_manifest_is_refused_at_dispatch(prod):
    w = prod
    snap, receipt, ext, adm = successor_world(w)
    w.mp.setenv("SLE_SUCCESSOR_REVIEW_CLOSURE", receipt)
    rc, out, err = w.dispatch("nom-rev001", "closure", snap["snapshot_file"])  # no manifest: not a successor review
    assert rc != 0 and "next dependency manifest" in json.dumps(out), (out, err)
    assert "nom-rev001" not in w.authority()["reservations"]


def test_review_window_never_appends_to_the_closed_ledger(prod):
    w = prod
    snap, receipt, ext, adm = successor_world(w)
    w.mp.setenv("SLE_SUCCESSOR_REVIEW_CLOSURE", receipt)
    before = (w.run / "ledger.jsonl").read_bytes()
    rc, _, err = cli(L, ["freeze", "--run", str(w.run), str(w.evid)])
    assert rc == 2 and (w.run / "ledger.jsonl").read_bytes() == before, err


# ======================================================================================================================
# 6: one hard-pause rule for policy, direct_seat and closure
# ======================================================================================================================

def now_plus(hours):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


PAUSE_SCENARIOS = {
    "stale-unbound-pause": ([{"ts": "2020-01-01T00:00:00+00:00", "status": "pause", "command": "review"}], False),
    "run-bound-pause": ([{"ts": "now", "status": "pause", "command": "review", "policy_run_id": "RUN"}], True),
    "run-bound-pause-then-ok": ([{"ts": "now", "status": "pause", "command": "review", "policy_run_id": "RUN"},
                                 {"ts": "now", "status": "ok", "command": "review", "policy_run_id": "RUN"}], False),
    "fresh-unbound-pause": ([{"ts": "later", "status": "pause", "command": "review"}], True),
    "unbound-pause-cleared-by-other-run-ok": ([{"ts": "later", "status": "pause", "command": "review"},
                                               {"ts": "later", "status": "ok", "command": "review", "policy_run_id": "other"}], False),
    "other-run-pause": ([{"ts": "now", "status": "pause", "command": "review", "policy_run_id": "other"}], False),
    "other-run-ok-does-not-clear-bound-pause": ([{"ts": "now", "status": "pause", "command": "review", "policy_run_id": "RUN"},
                                                 {"ts": "now", "status": "ok", "command": "review", "policy_run_id": "other"}], True),
}


@pytest.mark.parametrize("name", sorted(PAUSE_SCENARIOS))
def test_hard_pause_rule_is_one_answer_for_policy_direct_seat_and_closure(prod, name):
    w = prod
    rows, blocked = PAUSE_SCENARIOS[name]
    stamp = {"now": L._now(), "later": now_plus(1)}
    w.log("log.codex.jsonl", *[{**row, "ts": stamp.get(row["ts"], row["ts"]), **(
        {"policy_run_id": w.run_id} if row.get("policy_run_id") == "RUN" else {})} for row in rows])
    policy_blocked = bool(sle_policy._run_resource_events(str(w.cwd), w.run_id, "review", unbound_since=w.start["ts"])[1])
    try:
        direct_seat._hard_pause(w.cwd, w.start, "review")
        direct_blocked = False
    except SystemExit:
        direct_blocked = True
    closure_blocked = bool(L._scan_owner_effects(w.run, w.cwd, w.run_id)["hard_pauses"])
    assert (policy_blocked, direct_blocked, closure_blocked) == (blocked,) * 3, (name, policy_blocked, direct_blocked, closure_blocked)


# ======================================================================================================================
# 8: a vanished first source must not hide a later source that still holds the exact bytes
# ======================================================================================================================

def test_gap_plan_finds_the_second_source_when_the_first_is_gone(prod):
    w = prod
    twin = w.docs / "initial-copy.md"
    twin.write_bytes(w.initial.read_bytes())
    descriptor = L._cas_capture(w.run, twin, dispatch_id="twin", parents=[w.start["event_id"]])
    L._append(w.run, {"event": "freeze", "ts": L._now(), "ledger_schema": L.LEDGER_V2, "event_id": uuid.uuid4().hex,
                      "event_seq": 2, "observed_at": L._now(), "files": {}, "causation_ids": [],
                      "evidence_objects": [descriptor]})
    digest = L._sha(w.initial)
    assert descriptor["sha256"] == digest
    L._cas_path(w.run, digest).unlink()  # the CAS object vanished ...
    w.initial.unlink()  # ... and so did the first logical source
    rc, plan, _ = cli(L, ["gap-plan", "--run", str(w.run), "--cwd", str(w.cwd)])
    entry = next(row for row in plan["evidence_recovery"] if row["sha256"] == digest)
    assert entry["status"] == "RECOVERABLE_FROM_CURRENT_SOURCE" and entry["source_path"] == str(twin.resolve()), entry
    assert len(entry["sources"]) == 2, "each logical source identity is kept"
    assert plan["failure_class"] != "LOCAL_UNRECOVERABLE"
    assert any(op["type"] == "RESTORE_EVIDENCE" for op in plan["next_legal_operations"])
