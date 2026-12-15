"""Round-6 batch 3: one predicate per fact, applied to the places batch 2 did not reach (review of ffe6765).

Same unpatched production-wired worlds as test_phase2_abandon / test_phase2_batch2 / test_phase2_prod_closure; every
assertion goes through a public entry point (`direct_seat.main`, `check_goal_ledger.main`, the providers' `cmd_*`).
Each test names the finding it closes (F5-x = blind Claude seat, C-/M- = ChatGPT seat).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _world import (World, core, gem, gem_collect, gem_reply, gem_supplement, gpt_collect, gpt_reply,  # noqa: E402
                    gpt_supplement)
import test_phase2_prod_closure as P  # noqa: E402
from test_phase2_abandon import W, successor_start_args, w  # noqa: E402,F401
from test_phase2_batch2 import WH, wh  # noqa: E402,F401
from test_phase2_prod_closure import L, cli, closed_scene, direct_seat, gpt, hx, prod, reply_text  # noqa: E402,F401


def ledger_bytes(w) -> bytes:
    return (w.run / "ledger.jsonl").read_bytes()


def abandon(w, did, *extra):
    return cli(L, ["abandon-effect", "--run", str(w.run), "--dispatch-id", did, *extra, "--reason", "operator gave up", "--actor", "op"])


@pytest.fixture
def ww(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


# ======================================================================================================================
# F5-1: the gap plan offers record-seat exactly for the artifacts record-seat would accept
# ======================================================================================================================

def record_seat_ops(w) -> list[str]:
    plan = L.gap_plan(w.run, w.cwd)
    return [str(Path(a["target"]["artifact"]).resolve()) for a in plan["actions"] if a["type"] == "RECORD_SEAT"]


def test_F51_gap_plan_offers_record_seat_only_for_what_record_seat_accepts_and_abandon_unblocks_closure(w):
    did = "f51-rev00001"
    w.freeze_without_design_seats()
    assert w.web("chatgpt-web", did, stage="conclusion")[0] == 0
    report = w.collect(did, P.reply_text(gpt.load_state(w.cwd, did)["request"]), "rid-f51")
    artifact = w.from_log(did, "conclusion", report)
    original = report.read_bytes()
    assert record_seat_ops(w) == [str(Path(artifact).resolve())], "a recordable artifact is a legal operation"
    report.write_bytes(original + b"\nedited after from-log\n")
    ledger_before = ledger_bytes(w)
    assert w.record(artifact)[0] == 2
    assert record_seat_ops(w) == [], "record-seat refuses it, so the plan must not offer it"
    report.write_bytes(original)
    assert record_seat_ops(w) == [str(Path(artifact).resolve())]
    report.write_bytes(original + b"\nedited again\n")
    rc, out, err = w.abandon(did)
    assert rc == 0, (out, err)
    assert record_seat_ops(w) == [] and w.record(artifact)[0] == 2
    rc, out, err = w.snapshot_rc()
    assert rc == 0, ("an abandoned, unrecordable artifact must not keep the batch from closing", out, err)
    assert ledger_bytes(w) == ledger_before + b"" or ledger_bytes(w).startswith(ledger_before)


# ======================================================================================================================
# F5-2 + M-4: record-seat compares the report with its owner's bytes for every source type, raw bytes for the credential
# ======================================================================================================================

def test_F52_host_agent_report_edited_after_from_host_agent_is_refused_and_the_original_records(wh):
    w, did = wh, "host-des0001"
    artifact, report = w.host_review(did, {}, w.evid, stage="design")
    original = report.read_bytes()
    report.write_bytes(original + b"\nedited after from-host-agent\n")
    before = (ledger_bytes(w), w.res(did))
    rc, out, err = w.record(artifact)
    assert rc == 2 and "owner's raw reply digest" in err, (rc, out, err)
    assert (ledger_bytes(w), w.res(did)) == before, "zero writes"
    report.write_bytes(original)
    rc, out, err = w.record(artifact)
    assert rc == 0, (out, err)
    assert w.res(did)["state"] == "recorded" and len(w.ledger_rows("direct-seat")) == 1


class WS(W):
    def admit(self, run_id, policy):
        ns = argparse.Namespace(cwd=self.cwd, run_id=run_id, policy_digest=policy, profile=["chatgpt-web", "school-agent"])
        return direct_seat.admit(ns, probe=lambda name: (True, "fake"))["admission"]

    def school_seat(self, did):
        text = f"school review {did}\n```json\n" + '{"findings": []}' + "\n```\n"
        args = SimpleNamespace(cwd=self.cwd, run=self.run, profile="school-agent", kind="review", stage="design",
                               evidence=[self.evid], prompt_file=self.prompt, timeout_s=5, dispatch_id=did, agent_id="")
        agent = lambda prompt, timeout, cwd: {"result": text,  # noqa: E731
                                              "modelUsage": {"edu-main": {}}, "session_id": "sess-" + did,
                                              "terminal_reason": "completed"}
        return direct_seat.run(args, agent=agent)


@pytest.fixture
def ws(tmp_path, monkeypatch):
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
    return WS(tmp_path, bridge, monkeypatch)


def test_F52_school_agent_report_edited_after_run_is_refused_and_a_row_without_digest_stays_unverified(ws):
    w = ws
    seat = w.school_seat("school-des001")
    report, artifact = Path(seat["report"]), seat["artifact"]
    original = report.read_bytes()
    report.write_bytes(original + b"\nedited after the run\n")
    before = (ledger_bytes(w), w.res("school-des001"))
    rc, out, err = w.record(artifact)
    assert rc == 2 and "owner's raw reply digest" in err, (rc, out, err)
    assert (ledger_bytes(w), w.res("school-des001")) == before
    report.write_bytes(original)
    assert w.record(artifact)[0] == 0 and w.res("school-des001")["state"] == "recorded"
    # an older sub-agent row that logged no digest: no independent owner corroboration (and no claim of verification), but a
    # report that still equals the credential's digest records; one that changed does not (test_phase2_batch4, M4)
    legacy = w.school_seat("school-des002")
    log = w.council / "log.school-agent.jsonl"
    rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    for row in rows:
        if row["dispatch_id"] == "school-des002":
            row.pop("report_sha256", None)
    log.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    rc, out, err = w.record(legacy["artifact"])
    assert rc == 0, (out, err)


def gpt_artifact(w, did, *, newline=None):
    """design review through the real ChatGPT provider; the working report is rewritten to `newline` before from-log."""
    assert w.web_dispatch("chatgpt-web", "review", "design", did)[0] == 0
    out, _ = gpt_collect(w, did, gpt_reply(gpt.load_state(w.cwd, did)["request"]), rid="r-" + did)
    assert out["outcome"] == "COMPLETE", out
    report = Path(gpt.load_state(w.cwd, did)["replies"][-1]["saved"])
    if newline is not None:
        report.write_bytes(report.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", newline))
    rc, artifact = w.from_log(did, "chatgpt-web", "review", "design", [w.evid], report)
    assert rc == 0, artifact
    return report, artifact


def test_M4_lf_report_converted_to_crlf_after_the_credential_is_refused_with_zero_writes(ww):
    w, did = ww, "m4-review0001"
    report, artifact = gpt_artifact(w, did, newline=b"\n")
    assert json.loads(Path(artifact).read_text(encoding="utf-8"))["report_sha256"] == P.sha(report.read_bytes())
    original = report.read_bytes()
    report.write_bytes(original.replace(b"\n", b"\r\n"))  # an editor's newline conversion: same text, other bytes
    before = (ledger_bytes(w), w.res(did))
    rc, msg = w.record(artifact)
    assert rc == 2 and "owner's raw reply digest" in msg, (rc, msg)
    assert (ledger_bytes(w), w.res(did)) == before
    report.write_bytes(original)
    assert w.record(artifact)[0] == 0


def test_M4_a_report_that_is_crlf_from_the_start_still_records(ww):
    w, did = ww, "m4-review0002"
    report, artifact = gpt_artifact(w, did, newline=b"\r\n")
    assert b"\r\n" in report.read_bytes()
    rc, msg = w.record(artifact)
    assert rc == 0, msg
    assert w.res(did)["state"] == "recorded"


# ======================================================================================================================
# F5-3: the Gemini deadline is a research rule only
# ======================================================================================================================

def test_F53_non_research_gemini_stays_pending_past_the_deadline_and_a_late_genuine_reply_completes(tmp_path, monkeypatch):
    monkeypatch.setenv("SLE_WEB_COOLDOWN_DIR", str(tmp_path / "cool"))
    for key in ("SLE_RESEARCH_RUN", "SLE_POLICY_SHA", "SLE_POLICY_RUN_ID"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(core, "authorize_dispatch", lambda *a, **k: None)
    box = {}

    def ego(action, **kw):
        if action in ("dispatch", "supplement"):
            return {"status": "sent", "conv_url": "https://gemini.google.com/app/selfcheck", "taskspace_id": "ts", "page": "p1", "model": "H"}
        return {"status": "ok", "reply_text": box["reply"], "conv_url": "https://gemini.google.com/app/selfcheck",
                "taskspace_id": "ts", "page": "p1", "model": "H"} if box.get("reply") else {"status": "pending"}

    monkeypatch.setattr(gem, "_run_ego", ego)
    initial = tmp_path / "initial.md"
    initial.write_text("initial", encoding="utf-8")
    did = "gemini-nonres-1234"
    args = argparse.Namespace(cwd=str(tmp_path), repo_dir=str(tmp_path), sle_repo_dir=None, command="muse", dispatch_id=did,
                              target_repo="local/fixture", head_sha="a" * 40, base_sha=None, sle_repo="sleepeeee/sle",
                              sle_sha="b" * 40, mission="smoke", task="t", stage="review", change="c", round=1, focus="f",
                              phase="independent", authorized_repo=[], context_file=str(initial), inventory_file=None,
                              inventory_inline=False, attach=[], timeout_min=1)
    assert gem.cmd_dispatch(args)[0]["outcome"] == "SENT"
    state = gem._load(tmp_path, did)
    assert not state.get("research_run")
    state["deadline"] = 0
    gem._save(tmp_path, state)
    collect = argparse.Namespace(cwd=str(tmp_path), dispatch_id=did, wait_min=0, give_up=False, replay=False, retry=False)
    out, code = gem.cmd_collect(collect)
    assert out["outcome"] == "PENDING" and code == 0, "past the deadline a non-research dispatch is still open"
    body = {"protocol": gem.PROTOCOL, "identity": gem._load(tmp_path, did)["request"],
            "analysis": {"status": "COMPLETE", "report_markdown": "這是足夠完整的模擬報告，確認 state、log 與原始回程保存正常。" * 3,
                         "coverage_checked": ["provided fixture"], "limitations": [], "findings": [], "evidence_requests": [],
                         "score": None, "recommendation": "ok"}}
    box["reply"] = "```json\n" + json.dumps(body, ensure_ascii=False) + "\n```"
    out, code = gem.cmd_collect(collect)
    assert out["outcome"] == "COMPLETE" and code == 0, out


# ======================================================================================================================
# M-1: a drift seat that was given the sealed inventory can still ask for ordinary evidence and be recorded
# ======================================================================================================================

@pytest.mark.parametrize("profile,did", [("chatgpt-web", "drift-sup0001"), ("gemini-web", "gemini-sup0001")])
def test_M1_drift_seat_supplement_with_only_a_new_file_reaches_one_recorded_seat(ww, profile, did):
    w = ww
    rc, out, _ = cli(direct_seat, ["inventory", "--cwd", str(w.cwd), "--run", str(w.run)])
    inventory = Path(out["inventory_file"])
    assert w.web_dispatch(profile, "drift", "design", did, inventory=inventory)[0] == 0
    state = gpt.load_state(w.cwd, did) if profile == "chatgpt-web" else gem._load(w.cwd, did)
    assert state["request"]["stage"] == "plan"
    assert state["request"]["command"] == "drift_hunt"
    sealed = core.sealed_attachments(state)
    inv = next(row for row in sealed if row["sha256"] == P.sha(inventory.read_bytes()))
    assert inv["original_names"] == [inventory.name] and inv["name"] == inv["sha256"]
    assert inv["packet"] == did and inv["send"] == "sent"
    assert all(w.prompt.name not in row["original_names"] for row in sealed)
    assert direct_seat._effective_rounds(w.cwd) == 1
    sup = w.cwd / "docs" / "drift-sup.md"
    sup.write_text("ordinary research evidence the drift seat asked for\n", encoding="utf-8")
    if profile == "chatgpt-web":
        req = gpt.load_state(w.cwd, did)["request"]
        out, _ = gpt_collect(w, did, gpt_reply(req, "NEED_EVIDENCE"), rid="rn-" + did)
        assert out["outcome"] == "NEED_EVIDENCE", out
        _, out = gpt_supplement(w, did, sup)
        assert out["outcome"] == "SENT", ("drift supplement must not be blocked after the inventory was sealed", out)
        sid = gpt.load_state(w.cwd, did)["supplements"][-1]["supplement_id"]
        out, _ = gpt_collect(w, did, gpt_reply(req, score=None, supplement_id=sid), rid="rg-" + did)
        report = Path(gpt.load_state(w.cwd, did)["replies"][-1]["saved"])
    else:
        out, _ = gem_collect(w, did, gem_reply(gem._load(w.cwd, did), "NEED_EVIDENCE", score=None))
        assert out["outcome"] == "NEED_EVIDENCE", out
        _, out = gem_supplement(w, did, sup)
        assert out["outcome"] == "SENT", ("drift supplement must not be blocked after the inventory was sealed", out)
        sid = gem._load(w.cwd, did)["supplements"][-1]["supplement_id"]
        out, _ = gem_collect(w, did, gem_reply(gem._load(w.cwd, did), "COMPLETE", supplement_id=sid, score=None))
        report = Path(gem._load(w.cwd, did)["reply_hashes"][-1]["path"])
    assert out["outcome"] == "COMPLETE", out
    rc, art = w.from_log(did, profile, "drift", "design", [w.evid, inventory], report)
    assert rc == 0, art
    rc, msg = w.record(art)
    assert rc == 0, msg
    assert [r["dispatch_id"] for r in L._ledger(w.run) if r["event"] == "direct-seat"] == [did]
    assert w.res(did)["state"] == "recorded"


# ======================================================================================================================
# M-2: an abandoned supplement effect never turns a late reply into a result
# ======================================================================================================================

def ok_rows(w, name):
    return [r for r in w.log_rows(name) if r.get("status") == "ok"]


@pytest.mark.parametrize("profile,did,log", [("chatgpt-web", "m2-chat00001", "log.chatgpt.jsonl"),
                                             ("gemini-web", "m2-gemini001", "log.gemini_web.jsonl")])
def test_M2_late_reply_for_an_abandoned_supplement_is_audit_only(ww, profile, did, log):
    w = ww
    assert w.web_dispatch(profile, "review", "design", did)[0] == 0
    sup = w.cwd / "docs" / "m2-sup.md"
    sup.write_text("more evidence\n", encoding="utf-8")
    if profile == "chatgpt-web":
        req = gpt.load_state(w.cwd, did)["request"]
        assert gpt_collect(w, did, gpt_reply(req, "NEED_EVIDENCE"), rid="rn-" + did)[0]["outcome"] == "NEED_EVIDENCE"
        assert gpt_supplement(w, did, sup)[1]["outcome"] == "SENT"
        sid = gpt.load_state(w.cwd, did)["supplements"][-1]["supplement_id"]
    else:
        assert gem_collect(w, did, gem_reply(gem._load(w.cwd, did), "NEED_EVIDENCE"))[0]["outcome"] == "NEED_EVIDENCE"
        assert gem_supplement(w, did, sup)[1]["outcome"] == "SENT"
        sid = gem._load(w.cwd, did)["supplements"][-1]["supplement_id"]
    rc, out, err = abandon(w, did, "--effect-id", sid)  # only the supplement; the owner is still waiting
    assert rc == 0, (out, err)
    rows_before, ledger_before = len(ok_rows(w, log)), ledger_bytes(w)
    if profile == "chatgpt-web":
        out, _ = gpt_collect(w, did, gpt_reply(req, supplement_id=sid), rid="r-late-" + did)
    else:
        out, _ = gem_collect(w, did, gem_reply(gem._load(w.cwd, did), "COMPLETE", supplement_id=sid))
    assert out["outcome"] != "COMPLETE", out
    assert len(ok_rows(w, log)) == rows_before, "no new ok row"
    effect = w.res(did)["supplements"][-1]
    assert effect["state"] == "abandoned" and not effect.get("receipt"), effect
    assert w.res(did)["state"] != "recorded" and ledger_bytes(w) == ledger_before
    assert not [r for r in L._ledger(w.run) if r["event"] == "direct-seat"]


# ======================================================================================================================
# M-3: the stage the packet was sealed for is the stage it settles as
# ======================================================================================================================

def test_M3_design_dispatch_cannot_be_settled_as_a_closure_review_by_from_log_or_record_seat(ww):
    w, did = ww, "m3-review0001"
    assert w.web_dispatch("chatgpt-web", "review", "design", did)[0] == 0
    out, _ = gpt_collect(w, did, gpt_reply(gpt.load_state(w.cwd, did)["request"]), rid="r-m3")
    assert out["outcome"] == "COMPLETE"
    report = Path(gpt.load_state(w.cwd, did)["replies"][-1]["saved"])
    before = (ledger_bytes(w), w.res(did))
    rc, msg = w.from_log(did, "chatgpt-web", "review", "closure", [w.evid], report)
    assert isinstance(rc, tuple) and rc[0] == "SystemExit" and "封存的用途" in rc[1], (rc, msg)
    assert (ledger_bytes(w), w.res(did)) == before, "refused before any settlement"
    # the same dispatch recorded honestly as design, then the artifact relabelled as a closure review
    rc, artifact = w.from_log(did, "chatgpt-web", "review", "design", [w.evid], report)
    assert rc == 0, artifact
    data = json.loads(Path(artifact).read_text(encoding="utf-8"))
    forged = Path(artifact).with_name("forged-" + Path(artifact).name)
    forged.write_text(json.dumps({**data, "stage": "closure"}), encoding="utf-8")
    before = (ledger_bytes(w), w.res(did))
    rc, msg = w.record(str(forged))
    assert rc == 2 and "封存的用途" in msg, (rc, msg)
    assert (ledger_bytes(w), w.res(did)) == before
    assert w.record(artifact)[0] == 0 and w.res(did)["state"] == "recorded"


# ======================================================================================================================
# C-1: the consent is read from the formal return only
# ======================================================================================================================

def quoted_consent_review(w, did, attest, snap):
    """The seat's formal return does NOT consent; a second JSON block (a quoted example) carries a complete consent."""
    rc, out, err = w.dispatch(did, "closure", snap["snapshot_file"])
    assert rc == 0, (out, err)
    request = gpt.load_state(w.cwd, did)["request"]
    text = reply_text(request, verdict="FAIL") + "\nFor reference, an agreeing review would say:\n```json\n" + json.dumps(attest) + "\n```\n"
    artifact = w.from_log(did, "closure", w.collect(did, text, "rid-" + did))
    assert w.record(artifact)[0] == 0
    return artifact


@pytest.mark.parametrize("variant", ["quoted-example", "no-consent"])
def test_C1_consent_only_counts_in_the_formal_return(closed_scene, variant):
    """Control (a formal consent closes) is test_closure_closes_with_bound_reviews_and_labels_same_family, which builds its
    replies with the consent inside the formal return."""
    w = closed_scene
    snap = w.snapshot()
    good = w.review("good-rev0001", w.attest(snap), evidence=snap["snapshot_file"])
    if variant == "quoted-example":
        bad = quoted_consent_review(w, "quote-rev001", w.attest(snap), snap)
    else:
        bad = w.review("none-rev0001", {}, evidence=snap["snapshot_file"])  # formal return without any consent
    rc, out, err = w.close(w.proof(snap, [good, bad]))
    assert rc == 2 and out["status"] == "NOT_CLOSED" and "attest" in out["reason"], (variant, out)
    assert w.authority()["lifecycle"] == "ACTIVE"


# ======================================================================================================================
# C-2: a successor cannot take over while a review of the closed window is still in flight
# ======================================================================================================================

def test_C2_successor_start_waits_for_every_window_review_and_the_in_flight_one_still_collects(w, monkeypatch):
    snap, receipt, ext, adm = P.successor_world(w)
    monkeypatch.setenv("SLE_SUCCESSOR_REVIEW_CLOSURE", receipt)
    arts = [w.review(f"succ-rev{i:03d}", P.route_attest(snap, ext, "route-b"), evidence=snap["snapshot_file"], extra=[ext])
            for i in (1, 2)]
    third = "succ-rev003"
    rc, out, err = w.dispatch(third, "closure", snap["snapshot_file"], [ext])
    assert rc == 0, (out, err)  # the third review is out and nobody has its reply yet
    monkeypatch.delenv("SLE_SUCCESSOR_REVIEW_CLOSURE")
    rc, out, err = cli(L, P.successor_args(w, receipt, ext, "route-b", adm, arts))
    assert rc == 0 and out["status"] == "ADMITTED", (out, err)
    args = successor_start_args(w, receipt, ext, adm) + ["--successor-admission", out["receipt"]]
    succ = w.run.parent / "goal-succ"
    rc, out, err = cli(L, args)
    assert rc == 2 and third in err, ("start must refuse while a window review is in flight", out, err)
    assert w.authority()["lifecycle"] == "CLOSED_INCOMPLETE" and not (succ / "ledger.jsonl").exists()
    monkeypatch.setenv("SLE_SUCCESSOR_REVIEW_CLOSURE", receipt)  # the previous batch can still receive the reply
    request = gpt.load_state(w.cwd, third)["request"]
    report = w.collect(third, reply_text(request, **P.route_attest(snap, ext, "route-b")), "rid-" + third)
    assert w.record(w.from_log(third, "closure", report))[0] == 0
    monkeypatch.delenv("SLE_SUCCESSOR_REVIEW_CLOSURE")
    rc, out, err = cli(L, args)
    assert rc == 0, ("once everything is settled the successor starts", out, err)
    assert json.loads(L._ledger_lock_path(succ, "goal1").with_suffix(".json").read_text(encoding="utf-8"))["lifecycle"] == "ACTIVE"


# ======================================================================================================================
# M-6: CAS objects and packets are published atomically; a torn leftover is repairable from exact bytes
# ======================================================================================================================

class Crash(BaseException):
    pass


def tear_cas_writes(monkeypatch, keep=7):
    """Process death part-way through the first write of a new CAS object / packet (whatever name it was being written to)."""
    real_open, state = Path.open, {"armed": True}

    class Torn:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.handle.close()
            return False

        def write(self, data):
            self.handle.write(data[:keep])
            self.handle.flush()
            state["armed"] = False
            raise Crash("killed mid-write")

        def __getattr__(self, name):
            return getattr(self.handle, name)

    def opener(self, mode="r", *args, **kwargs):
        handle = real_open(self, mode, *args, **kwargs)
        if state["armed"] and mode == "xb" and "cas-v1" in self.parts:
            return Torn(handle)
        return handle

    monkeypatch.setattr(Path, "open", opener)


def test_M6_killed_while_writing_a_cas_object_leaves_nothing_under_its_digest_and_the_next_run_succeeds(ww, monkeypatch):
    w = ww
    fresh = w.cwd / "docs" / "fresh-evidence.md"
    fresh.write_text("fresh evidence that is not in the store yet\n", encoding="utf-8")
    digest = P.sha(fresh.read_bytes())
    argv = ["preflight", "--cwd", str(w.cwd), "--run", str(w.run), "--profile", "chatgpt-web", "--kind", "review",
            "--stage", "design", "--evidence", str(fresh), "--prompt-file", str(w.prompt), "--dispatch-id", "m6-review0001"]
    # Restore only the fault injection. The retry still needs the offline bridge and policy.
    with monkeypatch.context() as fault:
        tear_cas_writes(fault)
        with pytest.raises(Crash):
            direct_seat.main(argv)
    assert not L._cas_path(w.run, digest).exists() or L._cas_verify(w.run, {"sha256": digest, "object_path": str(L._cas_path(w.run, digest))}), \
        "no partial object may sit under its digest name"
    rc, out, err = cli(direct_seat, argv)  # the very same command, after the 'restart'
    assert rc == 0, (out, err)
    assert L._sha(L._cas_path(w.run, digest)) == digest
    # a killed process may leave its unnamed temp file behind (the object is published only by the final atomic link), so no
    # cleanup is asserted: what matters is the complete object under its digest name and the retry above


def test_M6_restore_evidence_replaces_a_torn_object_from_exact_bytes_and_keeps_an_audit_row(ww):
    w = ww
    source = w.cwd / "docs" / "torn-evidence.md"
    source.write_text("evidence whose store object was torn by a crash\n", encoding="utf-8")
    digest = P.sha(source.read_bytes())
    target = L._cas_path(w.run, digest)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(source.read_bytes()[:9])  # what an older in-place write leaves behind
    assert not L._cas_verify(w.run, {"sha256": digest, "object_path": str(target)})
    rc, out, err = cli(L, ["restore-evidence", "--run", str(w.run), "--cwd", str(w.cwd), "--source-path", str(source),
                           "--sha256", digest])
    assert rc == 0 and out["status"] == "RESTORED_EXACT_BYTES", (out, err)
    assert L._cas_verify(w.run, {"sha256": digest, "object_path": str(target)})
    audit = w.run.resolve().parent.parent / "evidence" / "restored" / digest / "replaced-corrupt-objects.jsonl"
    rows = [json.loads(x) for x in audit.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1 and rows[0]["expected_sha256"] == digest and rows[0]["found_size"] == 9
    # a restore with bytes that do NOT match still refuses and leaves the object alone
    rc, out, err = cli(L, ["restore-evidence", "--run", str(w.run), "--cwd", str(w.cwd), "--source-path", str(w.cwd / "docs" / "nope.md"),
                           "--sha256", "0" * 64])
    assert rc != 0


# ======================================================================================================================
# M-7: Gemini delivers the buffer it verified
# ======================================================================================================================

class SwapOnSecondRead:
    """While armed (inside transport_payload) any CAS object read a second time returns other bytes: a verify-then-reread
    implementation delivers EVIL; one read that is checked and delivered cannot."""

    def __init__(self, mp):
        self.armed, self.reads = False, {}
        real_read, real_payload = Path.read_bytes, core.transport_payload

        def read_bytes(path):
            data = real_read(path)
            if self.armed and "cas-v1" in path.parts and not path.name.endswith(".tmp"):
                key = path.resolve()
                self.reads[key] = self.reads.get(key, 0) + 1
                if self.reads[key] >= 2:
                    return b"EVIL " + data
            return data

        def payload(objects, source_path):
            self.armed, self.reads = True, {}
            try:
                return real_payload(objects, source_path)
            finally:
                self.armed = False

        mp.setattr(Path, "read_bytes", read_bytes)
        mp.setattr(core, "transport_payload", payload)


def test_M7_gemini_initial_dispatch_delivers_the_verified_buffer(ww, monkeypatch):
    w, did = ww, "gemini-m7a0001"
    SwapOnSecondRead(monkeypatch)
    rc, out = w.web_dispatch("gemini-web", "review", "design", did)
    delivered = [kw["prompt"] for _, kw in w.ego.sent()]
    assert rc == 0, out  # the positive control: an untampered first send succeeds
    assert len(delivered) == 1, "exactly one transport"
    assert "EVIL" not in delivered[0], "what was verified is what was delivered"
    assert hashlib.sha256(delivered[0].encode("utf-8")).hexdigest() == gem._load(w.cwd, did)["request_sha256"]


def test_M7_gemini_supplement_delivers_the_verified_buffer(ww, monkeypatch):
    w, did = ww, "gemini-m7b0001"
    assert w.web_dispatch("gemini-web", "review", "design", did)[0] == 0
    assert gem_collect(w, did, gem_reply(gem._load(w.cwd, did), "NEED_EVIDENCE"))[0]["outcome"] == "NEED_EVIDENCE"
    sup = w.cwd / "docs" / "m7-sup.md"
    sup.write_text("more evidence\n", encoding="utf-8")
    sent_before = len(w.ego.sent())
    SwapOnSecondRead(monkeypatch)
    gem_supplement(w, did, sup)
    delivered = [kw["prompt"] for _, kw in w.ego.sent()[sent_before:]]
    assert all("EVIL" not in prompt for prompt in delivered)
    assert delivered, "an untampered supplement is delivered (one read, verified)"


def test_design_cannot_use_standalone_review_to_escape_disabled_plan(ww, monkeypatch):
    monkeypatch.setenv("SLE_POLICY_SET", json.dumps({"council": {"dispatch": {
        "gemini_web": {"plan": "off", "review": "split"}}}}))
    rc, out = ww.web_dispatch("gemini-web", "review", "design", "plan-off0001")
    assert rc != 0 and "plan" in out, (rc, out)
