"""Batch closure / successor / gap-plan regressions (Phase 2 review findings 1-9 of 16e1665).

Real `check_goal_ledger` entry points against a real Goal authority in tmp_path. The scene is a v2 run with a first
freeze and no design seats (an irreparable, gate-blocking state); closure-stage review seats are produced with the
fixture the self-check shares (`_fixture_closure_seat`, same shape `direct_seat --stage closure` writes).
`sle_policy.resolve` is patched: the fixture policy digest is not a resolvable project policy.
"""
from __future__ import annotations

import hashlib
import json
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import check_goal_ledger as L  # noqa: E402
import direct_seat  # noqa: E402
import sle_policy  # noqa: E402

POLICY = hashlib.sha256(b"policy").hexdigest()
SEATS = (("school-agent-runtime", "edu-main"), ("chatgpt-web", "openai"))


class Scene:
    """run dir name `goal-dir`, run id `run-a`, goal id `goal-x`, route id `route-a`: all four differ on purpose."""

    def __init__(self, tmp: Path, route_id: str | None = "route-a"):
        self.project = tmp / "project"
        self.run = self.project / ".rsx" / "run" / "goal-dir"
        self.council = self.project / ".rsx" / "run" / "council"
        self.council.mkdir(parents=True)
        self.gold = self.project / "criteria.md"
        self.gold.write_text("gold\n", encoding="utf-8")
        self.deps = self.project / "deps.json"
        self.deps.write_text(json.dumps({"schema": "sle-goal-dependency-manifest/v1", "goal_id": "goal-x", "revision": 1,
                                         "routes": [self.route("route-a")]}), encoding="utf-8")
        now = datetime.now(timezone.utc)
        self.admission = {"schema": "sle-run-admission/v1", "status": "admitted", "run_id": "run-a",
                          "project_id": str(self.project.resolve()), "policy_digest": POLICY,
                          "resource_observation": {"status": "available", "observed_at": now.isoformat(),
                                                   "fresh_until": (now + timedelta(hours=2)).isoformat()},
                          "seat_qualifications": [{"source": s, "model_family": f, "evidence_level": "runtime_attested"}
                                                  for s, f in SEATS]}
        self.admission_path = self.council / "admission.json"
        self.admission_path.write_text(json.dumps(self.admission), encoding="utf-8")
        args = ["start", "--run", str(self.run), "--ledger-schema", "v2", "--run-id", "run-a",
                "--project-id", str(self.project.resolve()), "--contract-floor-digest", hashlib.sha256(b"f").hexdigest(),
                "--policy-digest", POLICY, "--initial-evidence", str(self.gold),
                "--admission-artifact", str(self.admission_path), "--goal-id", "goal-x",
                "--dependency-manifest", str(self.deps)]
        if route_id:
            args += ["--route-id", route_id]
        assert L.main(args) == 0
        L._append(self.run, {"event": "freeze", "ts": L._now(), "ledger_schema": L.LEDGER_V2, "event_id": uuid.uuid4().hex,
                             "event_seq": 2, "observed_at": L._now(), "files": {}, "causation_ids": [],
                             "evidence_objects": [], "label": "frozen without design seats"})

    def route(self, route_id, depends=()):
        return {"route_id": route_id, "depends_on": list(depends), "dependency_status": "known",
                "evidence": [{"path": str(self.gold), "sha256": L._sha(self.gold)}]}

    def authority_path(self) -> Path:
        return L._ledger_lock_path(self.run, "goal-x").with_suffix(".json")

    def reviews(self, snapshot_sha, snapshot, tag="closure", schema="sle-batch-closure-review/v2", **extra):
        payload = {"schema": schema, "verdict": "CLOSED_INCOMPLETE", "ledger_sha256": snapshot["ledger_sha256"],
                   "closure_snapshot_sha256": snapshot_sha, "gap_plan_sha256": snapshot["gap_plan_sha256"], **extra}
        return [L._fixture_closure_seat(self.run, self.project, f"{tag}-{i}", s, f, payload)
                for i, (s, f) in enumerate(SEATS, 1)]

    def proof(self, snap, reviews) -> Path:
        path = self.project / f"proof-{uuid.uuid4().hex[:6]}.json"
        path.write_text(json.dumps({"schema": "sle-batch-closure-proof/v2", "scope": "batch",
                                    "failure_class": "LOCAL_UNRECOVERABLE", "ledger_sha256": L._sha(self.run / "ledger.jsonl"),
                                    "closure_snapshot": snap["closure_snapshot"],
                                    "closure_snapshot_sha256": snap["closure_snapshot_sha256"],
                                    "review_receipts": reviews, "dependency_status": "unresolved"}), encoding="utf-8")
        return path

    def log(self, name, *rows):
        with (self.council / name).open("a", encoding="utf-8") as stream:
            for row in rows:
                stream.write(json.dumps(row) + "\n")

    def close(self):
        snap = L.closure_snapshot(self.run, self.project)
        reviews = self.reviews(snap["closure_snapshot_sha256"], snap["closure_snapshot"])
        return snap, reviews, L._closure_receipt(self.run, self.project, self.proof(snap, reviews))


@pytest.fixture(autouse=True)
def policy():
    pol = {**sle_policy.defaults(), "setup": {"confirmed": True}, "consent": {"web_transfer": "allow", "paid_resources": "allow", "cli_fallback": "allow"}}
    pol["council"] = {**pol["council"], "fallback": {"custom_backends": ["school-agent"]}}
    with mock.patch.object(sle_policy, "resolve", return_value={"sha": POLICY, "policy": pol}):
        yield


@pytest.fixture
def scene(tmp_path):
    return Scene(tmp_path)


def refused(call, needle):
    with pytest.raises(ValueError) as caught:
        call()
    assert needle in str(caught.value), str(caught.value)


# ---- 1: hard brakes are per owner log and component, one derivation shared with policy ----------------------------

def test_pause_in_one_seat_log_is_not_cleared_by_ok_in_another(scene):
    run_row = {"policy_run_id": "run-a", "command": "review"}
    scene.log("log.codex.jsonl", {**run_row, "status": "pause"})
    scene.log("log.claude.jsonl", {**run_row, "status": "ok"})
    scan = L._scan_owner_effects(scene.run, scene.project, "run-a")
    assert [p["owner_log"] for p in scan["hard_pauses"]] == ["log.codex.jsonl"]
    refused(lambda: L.closure_snapshot(scene.run, scene.project), "HARD_PAUSE")
    # the policy owner derives the same brake from the same rows
    assert sle_policy.active_hard_pauses([{**run_row, "status": "pause"}], "run-a") == {"review": "pause"}
    assert sle_policy.active_hard_pauses([{**run_row, "status": "pause"}, {**run_row, "status": "ok"}], "run-a") == {}


def test_pause_appearing_after_snapshot_or_at_commit_blocks_closure(scene):
    snap = L.closure_snapshot(scene.run, scene.project)
    reviews = scene.reviews(snap["closure_snapshot_sha256"], snap["closure_snapshot"])
    proof = scene.proof(snap, reviews)
    scene.log("log.codex.jsonl", {"policy_run_id": "run-a", "command": "review", "status": "pause"})
    refused(lambda: L._closure_receipt(scene.run, scene.project, proof), "paused")
    (scene.council / "log.codex.jsonl").unlink()
    real = L._finish_closing

    def raced(*args, **kwargs):  # the brake lands after the last scan, before the terminal state is written
        scene.log("log.codex.jsonl", {"policy_run_id": "run-a", "command": "review", "status": "blocked"})
        return real(*args, **kwargs)

    with mock.patch.object(L, "_finish_closing", raced):
        refused(lambda: L._closure_receipt(scene.run, scene.project, proof), "paused")
    assert json.loads(scene.authority_path().read_text())["lifecycle"] == "CLOSING"


# ---- 3: reviews bind a snapshot fixed first; the allowed delta is review events and other runs -----------------------

def test_closure_commits_with_review_events_and_unrelated_runs_but_not_foreign_rows(scene):
    snap = L.closure_snapshot(scene.run, scene.project)
    before = L._scan_owner_effects(scene.run, scene.project, "run-a")["sha256"]
    reviews = scene.reviews(snap["closure_snapshot_sha256"], snap["closure_snapshot"])
    scene.log("log.other.jsonl", {"policy_run_id": "other-run", "command": "review", "status": "ok", "dispatch_id": "o-1"})
    assert L._scan_owner_effects(scene.run, scene.project, "run-a")["sha256"] != before, "file hashes moved with the reviews"
    # an extra row of THIS run that is not a closure review is substantive state: refused before any fence
    scene.log("log.codex.jsonl", {"policy_run_id": "run-a", "command": "review", "status": "ok", "dispatch_id": "stray"})
    proof = scene.proof(snap, reviews)
    refused(lambda: L._closure_receipt(scene.run, scene.project, proof), "gained a row")
    assert json.loads(scene.authority_path().read_text())["lifecycle"] == "ACTIVE"
    (scene.council / "log.codex.jsonl").unlink()
    receipt = L._closure_receipt(scene.run, scene.project, proof)
    assert receipt["status"] == "CLOSED_INCOMPLETE"
    body = json.loads(Path(receipt["receipt"]).read_text())
    assert body["closure_snapshot_sha256"] == snap["closure_snapshot_sha256"] and body["route_id"] == "route-a"


def test_rewritten_owner_log_and_stale_snapshot_ledger_are_refused(scene):
    scene.log("log.codex.jsonl", {"policy_run_id": "other-run", "status": "ok", "command": "x"})
    snap = L.closure_snapshot(scene.run, scene.project)
    reviews = scene.reviews(snap["closure_snapshot_sha256"], snap["closure_snapshot"])
    proof = scene.proof(snap, reviews)
    (scene.council / "log.codex.jsonl").write_text(json.dumps({"policy_run_id": "other-run", "status": "ok", "command": "y"}) + "\n",
                                                  encoding="utf-8")
    refused(lambda: L._closure_receipt(scene.run, scene.project, proof), "rewritten")


# ---- 2: the formal generator can produce closure-stage review seats; record-seat settles without a ledger write -----

def test_generator_accepts_closure_stage_and_keeps_scientific_close_duties(scene, tmp_path):
    assert direct_seat.STAGE_KIND["closure"] == ("review",) and direct_seat.STAGE_KIND["close"] == ("drift",)
    prompt = scene.project / "prompt.md"
    prompt.write_text("closure review prompt\n", encoding="utf-8")
    evidence = scene.project / "snapshot.json"
    evidence.write_text("{}", encoding="utf-8")
    args = lambda stage, kind: SimpleNamespace(cwd=scene.project, run=scene.run, profile="school-agent", kind=kind, stage=stage,
                                               prompt_file=prompt, evidence=[evidence])
    result = direct_seat.preflight(args("closure", "review"), probe=lambda _: (True, "fixture"))
    assert result["stage"] == "closure" and result["kind"] == "review"
    with pytest.raises(SystemExit):  # the scientific third gate is still drift-only and still needs conclusion seats
        direct_seat.preflight(args("close", "review"), probe=lambda _: (True, "fixture"))


def test_record_seat_settles_closure_seat_without_touching_the_ledger(scene):
    snap = L.closure_snapshot(scene.run, scene.project)
    seat = L._fixture_closure_seat(scene.run, scene.project, "settle", "school-agent-runtime", "edu-main",
                                   {"schema": "sle-batch-closure-review/v2"}, settle=False)
    artifact = json.loads(Path(seat["path"]).read_text())
    L.reserve_dispatch(scene.run, dispatch_id=artifact["dispatch_id"], ledger_sha256=L._sha(scene.run / "ledger.jsonl"),
                       policy_digest=POLICY, packet_sha256=L._seat_packet_digest(artifact))
    ledger_bytes = (scene.run / "ledger.jsonl").read_bytes()
    assert L.main(["record-seat", "--run", str(scene.run), "--artifact", seat["path"]]) == 0
    assert (scene.run / "ledger.jsonl").read_bytes() == ledger_bytes
    state = json.loads(scene.authority_path().read_text())["reservations"][artifact["dispatch_id"]]
    assert state["state"] == "finished_unrecorded" and state["receipt_sha256"] == seat["sha256"]
    assert snap["closure_snapshot"]["ledger_sha256"] == L._sha(scene.run / "ledger.jsonl")


# ---- 9: per-seat qualification is shared and strict -------------------------------------------------------------------

def _tamper(seat, **changes):
    path = Path(seat["path"])
    artifact = json.loads(path.read_text())
    artifact.update(changes)
    path.write_text(json.dumps(artifact), encoding="utf-8")
    return {"path": str(path), "sha256": L._sha(path)}


@pytest.mark.parametrize("changes,needle", [
    ({"model_family": "gemini", "source": "gemini-web"}, "不在 admission"),
    ({"run_id": "other-run"}, "run 身分"),
    ({"blind": False}, "盲審"),
    ({"source_event_id": "no-such-event"}, "Council runtime log"),
    ({"authorization": {"status": "revoked"}}, "授權"),
])
def test_closure_seat_must_qualify_like_a_ledger_seat(scene, changes, needle):
    snap = L.closure_snapshot(scene.run, scene.project)
    reviews = scene.reviews(snap["closure_snapshot_sha256"], snap["closure_snapshot"])
    reviews[0] = _tamper(reviews[0], **changes)
    refused(lambda: L._closure_receipt(scene.run, scene.project, scene.proof(snap, reviews)), needle)


def test_closure_requires_locked_required_provider_and_same_family_is_refused(scene):
    snap = L.closure_snapshot(scene.run, scene.project)
    reviews = scene.reviews(snap["closure_snapshot_sha256"], snap["closure_snapshot"])
    policy = sle_policy.defaults()
    policy["council"]["seats"]["gemini_web"]["required"] = True
    with mock.patch.object(sle_policy, "resolve", return_value={"sha": POLICY, "policy": policy}):
        refused(lambda: L._closure_receipt(scene.run, scene.project, scene.proof(snap, reviews)), "required seats")


# ---- 4: interrupted ledger append is recoverable only when the whole intent matches ------------------------------------

class Crash(BaseException):
    pass


def _crashing_append(scene, tail=b""):
    real = L._Authority.persist
    calls = []

    def persist(self):
        calls.append(1)
        if len(calls) == 2:  # the lock's final persist: the process dies after the append, before the digest moves
            raise Crash()
        return real(self)

    with mock.patch.object(L._Authority, "persist", persist):
        with pytest.raises(Crash):
            L._append(scene.run, {"event": "note", "ts": L._now(), "event_id": "evt-crash"})
    if tail:
        with (scene.run / "ledger.jsonl").open("ab") as stream:
            stream.write(tail)


def test_interrupted_append_recovers_exactly_once(scene):
    _crashing_append(scene)
    assert json.loads(scene.authority_path().read_text())["ledger_sha256"] != L._sha(scene.run / "ledger.jsonl")
    with L._ledger_lock(scene.run) as authority:
        assert authority["ledger_sha256"] == L._sha(scene.run / "ledger.jsonl")
    assert "append_intent" not in json.loads(scene.authority_path().read_text())
    L._append(scene.run, {"event": "note", "ts": L._now(), "event_id": "evt-after"})


def test_foreign_or_torn_tail_after_the_intent_stays_stale(scene):
    _crashing_append(scene, tail=b'{"event": "foreign"}\n')
    with pytest.raises(OSError, match="stale worktree"):
        with L._ledger_lock(scene.run):
            pass


# ---- 5 + 7: rejected successor start leaves the closed predecessor untouched; route identity -------------------------

def _admit_successor(scene, receipt, snap, route="route-new", depends=()):
    manifest = json.loads(scene.deps.read_text())
    ext = {**manifest, "revision": 2, "parent_manifest_sha256": L._sha(scene.deps),
           "routes": [*manifest["routes"], scene.route(route, depends)]}
    ext_path = scene.project / f"deps-{route}.json"
    ext_path.write_text(json.dumps(ext), encoding="utf-8")
    now = datetime.now(timezone.utc)
    auth = {**scene.admission, "run_id": "run-b", "resource_observation": scene.admission["resource_observation"]}
    auth_path = scene.council / f"auth-{route}.json"
    auth_path.write_text(json.dumps(auth), encoding="utf-8")
    reviews = [L._fixture_closure_seat(scene.run, scene.project, f"succ-{route}-{i}", s, f,
                                       {"schema": "sle-route-dependency-review/v2", "verdict": "INDEPENDENT",
                                        "closure_snapshot_sha256": snap["closure_snapshot_sha256"],
                                        "dependency_manifest_sha256": L._sha(ext_path), "route_id": route},
                                       extra_evidence=(ext_path,))
               for i, (s, f) in enumerate(SEATS, 1)]
    return ext_path, auth_path, reviews


def test_rejected_successor_start_leaves_predecessor_authority_byte_identical_and_retry_works(scene):
    snap, _, receipt = scene.close()
    ext, auth, reviews = _admit_successor(scene, receipt, snap)
    admitted = L.successor_admit(Path(receipt["receipt"]), ext, "route-new", auth, reviews, scene.project)
    assert admitted["status"] == "ADMITTED"
    before = scene.authority_path().read_bytes()
    new_criteria = scene.project / "new.md"
    new_criteria.write_text("new\n", encoding="utf-8")
    successor_run = scene.run.parent / "goal-succ"
    args = ["start", "--run", str(successor_run), "--ledger-schema", "v2", "--run-id", "run-b",
            "--project-id", str(scene.project.resolve()), "--contract-floor-digest", hashlib.sha256(b"f").hexdigest(),
            "--policy-digest", POLICY, "--initial-evidence", str(new_criteria), "--admission-artifact", str(auth),
            "--goal-id", "goal-x", "--route-id", "route-new", "--dependency-manifest", str(ext),
            "--successor-admission", admitted["receipt"]]
    with mock.patch.object(L, "_v2_admission_problems", return_value=["fixture rejection"]):
        assert L.main(args) == 2
    assert scene.authority_path().read_bytes() == before and not (successor_run / "ledger.jsonl").exists()
    assert L.main(args) == 0
    started = L._ledger(successor_run)[0]
    assert started["route_id"] == "route-new" and started["predecessor_closure_sha256"] == receipt["receipt_sha256"]
    assert json.loads(scene.authority_path().read_text())["ledger_sha256"] == L._sha(successor_run / "ledger.jsonl")


def test_route_identity_is_the_route_not_run_id_or_directory_name(scene):
    snap, _, receipt = scene.close()
    manifest = json.loads(scene.deps.read_text())
    # routes named like the failed run id / directory are ordinary routes; only route-a (and its dependents) is failed
    ext = {**manifest, "revision": 2, "parent_manifest_sha256": L._sha(scene.deps),
           "routes": [*manifest["routes"], scene.route("run-a"), scene.route("goal-dir"), scene.route("child", ["route-a"])]}
    path = scene.project / "deps-2.json"
    path.write_text(json.dumps(ext), encoding="utf-8")
    nothing = scene.project / "none.json"
    for route in ("route-a", "child"):
        out = L.successor_admit(Path(receipt["receipt"]), path, route, nothing, [], scene.project)
        assert out["status"] == "DEPENDENT_BLOCKED", (route, out)
    for route in ("run-a", "goal-dir"):  # not blocked as dependent: it proceeds to the authorization requirement
        with pytest.raises(ValueError, match="authorization"):
            L.successor_admit(Path(receipt["receipt"]), path, route, nothing, [], scene.project)


def test_legacy_closure_without_route_id_is_dependency_unknown(tmp_path):
    scene = Scene(tmp_path, route_id=None)
    assert "route_id" not in L._ledger(scene.run)[0]
    snap, _, receipt = scene.close()
    manifest = json.loads(scene.deps.read_text())
    ext = {**manifest, "revision": 2, "parent_manifest_sha256": L._sha(scene.deps),
           "routes": [*manifest["routes"], scene.route("other")]}
    path = scene.project / "deps-2.json"
    path.write_text(json.dumps(ext), encoding="utf-8")
    out = L.successor_admit(Path(receipt["receipt"]), path, "other", scene.project / "none.json", [], scene.project)
    assert out["status"] == "DEPENDENCY_UNKNOWN"


# ---- 6: LOCAL_UNRECOVERABLE needs a concrete irreparable blocker -------------------------------------------------------

def test_just_frozen_batch_awaiting_conclusion_review_is_not_unrecoverable(scene):
    only_conclusion = ["v2 第二關 review 合格獨立席位 0/2", "v2 尚無 freeze 後 conclusion review"]
    with mock.patch.object(L, "_v2_stage_gate", return_value=only_conclusion), \
            mock.patch.object(L, "check", lambda run, cwd: (False, "LEDGER FAIL\n阻擋：" + only_conclusion[0])):
        plan = L.gap_plan(scene.run, scene.project)
    assert plan["failure_class"] != "LOCAL_UNRECOVERABLE" and plan["irreparable_blockers"] == []
    plan = L.gap_plan(scene.run, scene.project)  # no design seats before the freeze: that gate can never be repaired
    assert plan["failure_class"] == "LOCAL_UNRECOVERABLE"
    assert {row["stage"] for row in plan["irreparable_blockers"]} == {"design"}


# ---- 8: legacy recorded supplements without per-supplement receipts block closure ------------------------------------

def test_legacy_recorded_supplement_without_receipt_is_unverified_and_blocks(scene):
    L.reserve_dispatch(scene.run, dispatch_id="d-1", ledger_sha256=L._sha(scene.run / "ledger.jsonl"),
                       policy_digest=POLICY, packet_sha256=hashlib.sha256(b"p").hexdigest())
    with L._ledger_lock(scene.run, allow_closing=True) as authority:
        reservation = authority["reservations"]["d-1"]
        reservation.update(state="recorded", supplements=[{"effect_id": "d-1-s1", "state": "recorded"}])
    scan = L._scan_owner_effects(scene.run, scene.project, "run-a")
    assert scan["legacy_unverified"] == ["supplement:d-1:d-1-s1#1"]
    refused(lambda: L.closure_snapshot(scene.run, scene.project), "HARD_PAUSE")
    plan = L.gap_plan(scene.run, scene.project)
    assert plan["failure_class"] == "HARD_PAUSE"
    assert any(row.get("status") == "LEGACY_SUPPLEMENT_UNVERIFIED" for row in plan["evidence_recovery"])
    # the old row is never rewritten; a verified receipt (new code) is accepted
    with L._ledger_lock(scene.run, allow_closing=True) as authority:
        authority["reservations"]["d-1"]["supplements"][0]["receipt"] = {
            "supplement_id": "d-1-s1", "reply_sha256": hashlib.sha256(b"reply").hexdigest()}
    assert L._scan_owner_effects(scene.run, scene.project, "run-a")["legacy_unverified"] == []
