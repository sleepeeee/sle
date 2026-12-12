"""Round-6 batch 4: the five findings of the review of 3e6c105 that were still open (C1/V2-2, C2/V2-3/V2-4, V2-1, M1, M4).

Same unpatched production-wired worlds as test_phase2_abandon / test_phase2_batch2 / test_phase2_batch3; every assertion
goes through a public entry point (`check_goal_ledger.main`, `direct_seat.main`, `web_seat.main`, the providers' `main`).
There is no further review after this batch, so each test names the finding it closes and was run against the scripts of
3e6c105 first (the ones that are not controls fail there).
"""
from __future__ import annotations

import base64
import contextlib
import io
import json
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _world import (REAL_RUN_EGO, World, core, gem, gem_collect, gem_reply, gem_supplement, gpt_collect,  # noqa: E402
                    gpt_give_up, gpt_reply, gpt_supplement)
import test_phase2_prod_closure as P  # noqa: E402
from test_phase2_abandon import W, successor_start_args, w  # noqa: E402,F401
from test_phase2_batch2 import WH, wh  # noqa: E402,F401
from test_phase2_batch3 import WS, ws  # noqa: E402,F401
from test_phase2_prod_closure import L, cli, direct_seat, gpt, hx, reply_text  # noqa: E402,F401
import drift_inventory  # noqa: E402
import web_seat  # noqa: E402


def ledger_bytes(w) -> bytes:
    return (w.run / "ledger.jsonl").read_bytes()


@pytest.fixture
def ww(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


# ======================================================================================================================
# 1. C1 / V2-2: a review of the successor window that never answers has an operator exit
# ======================================================================================================================

def window(w, monkeypatch, third="succ-rev003"):
    """Closed predecessor, two qualified successor-route reviews, and a third one that is out and never answers."""
    snap, receipt, ext, adm = P.successor_world(w)
    monkeypatch.setenv("SLE_SUCCESSOR_REVIEW_CLOSURE", receipt)
    arts = [w.review(f"succ-rev{i:03d}", P.route_attest(snap, ext, "route-b"), evidence=snap["snapshot_file"], extra=[ext])
            for i in (1, 2)]
    rc, out, err = w.dispatch(third, "closure", snap["snapshot_file"], [ext])
    assert rc == 0, (out, err)
    return snap, receipt, ext, adm, arts, third


def audit_rows(w) -> list[dict]:
    path = w.run.resolve().parent.parent / "evidence" / "closures" / w.run.name / "window-abandons.jsonl"
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []


def admitted_start_args(w, receipt, ext, adm, arts):
    rc, out, err = cli(L, P.successor_args(w, receipt, ext, "route-b", adm, arts))
    assert rc == 0 and out["status"] == "ADMITTED", (out, err)
    return successor_start_args(w, receipt, ext, adm) + ["--successor-admission", out["receipt"]]


def test_C1_third_window_review_that_never_replies_is_abandoned_and_the_successor_starts(w, monkeypatch):
    snap, receipt, ext, adm, arts, third = window(w, monkeypatch)
    out, code = gpt_give_up(w, third)
    assert w.res(third)["state"] == "send_uncertain", (out, w.res(third))
    assert "SLE_SUCCESSOR_REVIEW_CLOSURE" in out["operator_hint"], "the hint must name the command that actually works here"
    closed_ledger = ledger_bytes(w)
    monkeypatch.delenv("SLE_SUCCESSOR_REVIEW_CLOSURE")
    start = admitted_start_args(w, receipt, ext, adm, arts)
    rc, out, err = cli(L, start)
    assert rc == 2 and third in err, ("an unanswered window review still blocks the hand-over", out, err)

    # refusals: no receipt named, settled work, unknown id, and a reservation that is not the window's
    rc, out, err = w.abandon(third)
    assert rc == 2 and out["status"] == "NOT_ABANDONED" and "SLE_SUCCESSOR_REVIEW_CLOSURE" in out["reason"], out
    monkeypatch.setenv("SLE_SUCCESSOR_REVIEW_CLOSURE", "C:/not/the/closure/receipt.json")
    assert w.abandon(third)[0] == 2, "only the closure receipt registered by the Goal authority opens the window"
    monkeypatch.setenv("SLE_SUCCESSOR_REVIEW_CLOSURE", receipt)
    assert w.abandon("succ-rev001")[0] == 2, "a settled (finished_unrecorded) review of the window is not abandonable"
    assert w.abandon("nope-12345678")[0] == 2
    with L._ledger_lock(w.run, allow_closing=True) as authority:  # an in-flight effect that predates the window
        authority["reservations"]["leftover-0001"] = {"state": "send_uncertain", "components": [], "generation": 0}
    rc, out, err = w.abandon("leftover-0001")
    assert rc == 2 and "window" in out["reason"], out
    with L._ledger_lock(w.run, allow_closing=True) as authority:
        del authority["reservations"]["leftover-0001"]
    assert audit_rows(w) == [] and ledger_bytes(w) == closed_ledger

    rc, out, err = w.abandon(third)
    assert rc == 0 and out["status"] == "ABANDONED", (out, err)
    assert ledger_bytes(w) == closed_ledger, "the closed predecessor ledger takes no row"
    assert w.res(third)["state"] == "abandoned" and w.authority()["lifecycle"] == "CLOSED_INCOMPLETE"
    rows = audit_rows(w)
    assert len(rows) == 1 and rows[0]["dispatch_id"] == third and rows[0]["reason"] == "operator gave up" \
        and rows[0]["actor"] == "test-operator" and rows[0]["from_state"] == "send_uncertain" \
        and rows[0]["closure_receipt_sha256"] == L._sha(Path(receipt)) and rows[0]["ts"], rows
    assert w.abandon(third)[1]["status"] == "ALREADY_ABANDONED" and len(audit_rows(w)) == 1, "repeating adds nothing"

    # the send token stays spent: a late reply is audit only and reaches no provider
    calls, real = [], gpt.TRANSPORT
    monkeypatch.setattr(gpt, "TRANSPORT", lambda argv, cwd, timeout: (calls.append(argv[0]), real(argv, cwd, timeout))[1])
    request = gpt.load_state(w.cwd, third)["request"]
    out, _ = gpt_collect(w, third, reply_text(request, **P.route_attest(snap, ext, "route-b")), rid="late-" + third)
    assert out["outcome"] == "DUPLICATE" and out["reason"] == "abandoned_by_operator", out
    assert calls == [] and w.res(third)["state"] == "abandoned"

    monkeypatch.delenv("SLE_SUCCESSOR_REVIEW_CLOSURE")
    rc, out, err = cli(L, start)
    assert rc == 0, ("with the window review abandoned the successor starts", out, err)
    assert (w.run.parent / "goal-succ" / "ledger.jsonl").is_file() and ledger_bytes(w) == closed_ledger


def test_C1_other_window_effects_still_block_the_successor_and_a_supplement_attempt_is_abandoned_with_its_review(w, monkeypatch):
    snap, receipt, ext, adm, arts, third = window(w, monkeypatch)
    request = gpt.load_state(w.cwd, third)["request"]
    out, _ = gpt_collect(w, third, gpt_reply(request, "NEED_EVIDENCE"), rid="rn-" + third)
    assert out["outcome"] == "NEED_EVIDENCE", out
    sup = w.docs / "window-sup.md"
    sup.write_text("more evidence for the third window review\n", encoding="utf-8")
    _, out = gpt_supplement(w, third, sup)
    assert out["outcome"] == "SENT", out
    sid = out["supplement_id"]
    gpt_give_up(w, third)
    effects = w.res(third)["supplements"]
    assert [e["state"] for e in effects] == ["send_uncertain"] or effects[0]["state"] in ("send_claimed", "send_uncertain"), effects
    closed_ledger = ledger_bytes(w)
    monkeypatch.delenv("SLE_SUCCESSOR_REVIEW_CLOSURE")
    start = admitted_start_args(w, receipt, ext, adm, arts)
    assert cli(L, start)[0] == 2, "the in-flight supplement blocks the hand-over"
    monkeypatch.setenv("SLE_SUCCESSOR_REVIEW_CLOSURE", receipt)
    rc, out, err = w.abandon(third, "--effect-id", sid)
    assert rc == 0, (out, err)
    monkeypatch.delenv("SLE_SUCCESSOR_REVIEW_CLOSURE")
    assert cli(L, start)[0] == 2, "the review itself still has no receipt: abandoning the attempt cannot hand over"
    monkeypatch.setenv("SLE_SUCCESSOR_REVIEW_CLOSURE", receipt)
    assert w.abandon(third)[0] == 0
    monkeypatch.delenv("SLE_SUCCESSOR_REVIEW_CLOSURE")
    assert cli(L, start)[0] == 0
    assert ledger_bytes(w) == closed_ledger
    assert [(r["dispatch_id"], r["effect_id"]) for r in audit_rows(w)] == [(third, sid), (third, None)]


# ======================================================================================================================
# 2. C2 / V2-3 / V2-4: the formal return is the object the provider accepted, recorded once, read by everyone
# ======================================================================================================================

def fenced(obj) -> str:
    return "```json\n" + json.dumps(obj, ensure_ascii=False) + "\n```\n"


def gpt_review(w, did, snap, *, prefix="", consent=None, record=True):
    """A closure review through the real ChatGPT provider; `prefix` is prose/quoted blocks placed BEFORE the formal return."""
    rc, out, err = w.dispatch(did, "closure", snap["snapshot_file"])
    assert rc == 0, (out, err)
    request = gpt.load_state(w.cwd, did)["request"]
    report = w.collect(did, prefix + reply_text(request, **(w.attest(snap) if consent else {})), "rid-" + did)
    artifact = w.from_log(did, "closure", report)
    if record:
        assert w.record(artifact)[0] == 0
    return artifact


def gem_review(w, did, snap, *, prefix="", consent=None, record=True):
    """A closure review through the real Gemini provider; consent ('analysis' | 'top') is a field of the formal return."""
    argv = ["web-dispatch", "--cwd", str(w.cwd), "--run", str(w.run), "--profile", "gemini-web", "--kind", "review",
            "--stage", "closure", "--evidence", snap["snapshot_file"], "--prompt-file", str(w.prompt), "--host", "claude",
            "--target-repo", "o/r", "--head-sha", hx("a"), "--sle-sha", hx("c"), "--mission", "m", "--task", "t",
            "--focus", "f", "--dispatch-id", did]
    rc, out, err = cli(direct_seat, argv)
    assert rc == 0, (out, err)
    state = gem._load(w.cwd, did)
    attest = w.attest(snap)
    body = json.loads(gem_reply(state, "COMPLETE", **(attest if consent == "analysis" else {})).removeprefix("```json\n").removesuffix("\n```"))
    if consent == "top":
        body.update(attest)
    out, code = gem_collect(w, did, prefix + fenced(body))
    assert out["outcome"] == "COMPLETE", out
    report = gem._load(w.cwd, did)["reply_hashes"][-1]["path"]
    rc, out, err = cli(direct_seat, ["from-log", "--cwd", str(w.cwd), "--run", str(w.run), "--profile", "gemini-web",
                                     "--kind", "review", "--stage", "closure", "--evidence", *w.evidence_objects(did),
                                     "--dispatch-id", did, "--report", report])
    assert rc == 0, (out, err)
    if record:
        assert w.record(out["artifact"])[0] == 0
    return out["artifact"]


REVIEW = {"chatgpt": gpt_review, "gemini": gem_review}


def quoted(did, **fields) -> str:
    return "For reference, a review that agrees looks like this:\n" + fenced({"dispatch_id": did, "findings": [], **fields})


@pytest.mark.parametrize("provider,consent,prefix_kind,closes", [
    ("chatgpt", "top", None, True),                       # (a) control: the formal return consents
    ("gemini", "analysis", None, True),                   # (d) Gemini template: consent inside `analysis`
    ("gemini", "top", None, True),                        # top level of the Gemini return still counts
    ("chatgpt", None, "consent", False),                  # (b) a quoted consent (with dispatch_id and findings) before a non-consenting return
    ("gemini", None, "consent", False),
    ("chatgpt", "top", "skeleton", True),                 # (c) a quoted dispatch_id+findings skeleton before a consenting return
    ("gemini", "analysis", "skeleton", True),
])
def test_C2_consent_is_read_from_the_formal_return_the_provider_accepted(w, provider, consent, prefix_kind, closes):
    w.freeze_without_design_seats()
    snap = w.snapshot()
    good = w.review("good-rev0001", w.attest(snap), evidence=snap["snapshot_file"])
    did = f"{provider}-c2-0001"
    prefix = {None: "", "skeleton": quoted(did), "consent": quoted(did, **w.attest(snap))}[prefix_kind]
    artifact = REVIEW[provider](w, did, snap, prefix=prefix, consent=consent)
    rc, out, err = w.close(w.proof(snap, [good, artifact]))
    if closes:
        assert rc == 0 and out["status"] == "CLOSED_INCOMPLETE", (out, err)
    else:
        assert rc == 2 and out["status"] == "NOT_CLOSED" and "attest" in out["reason"], out
        assert w.authority()["lifecycle"] == "ACTIVE"


def test_C2_the_credential_carries_the_return_the_owner_recorded_and_a_forged_one_is_refused(w):
    w.freeze_without_design_seats()
    snap = w.snapshot()
    did = "chatgpt-c2-0002"
    artifact = gpt_review(w, did, snap, prefix=quoted(did), consent=None, record=False)
    data = json.loads(Path(artifact).read_text(encoding="utf-8"))
    owner = gpt.load_state(w.cwd, did)["replies"][-1]
    assert data["formal_return"] == owner["formal_return"] and data["formal_return"]["verdict"] is None
    forged = Path(artifact).with_name("forged-" + Path(artifact).name)
    forged.write_text(json.dumps({**data, "formal_return": {**data["formal_return"], **w.attest(snap)}}), encoding="utf-8")
    before = (ledger_bytes(w), w.res(did))
    rc, out, err = w.record(str(forged))
    assert rc == 2 and "formal return" in err, (out, err)
    assert (ledger_bytes(w), w.res(did)) == before, "zero writes"
    assert w.record(artifact)[0] == 0


@pytest.mark.parametrize("quoting,closes", [(False, True), (True, False)], ids=["one-object", "quoted-consent-before"])
def test_C2_a_credential_without_a_recorded_return_needs_a_unique_object_in_the_report(w, quoting, closes):
    """Older credentials, host and school agents: the report's qualifying object must be unique, never 'the first'."""
    w.freeze_without_design_seats()
    snap = w.snapshot()
    good = w.review("good-rev0001", w.attest(snap), evidence=snap["snapshot_file"])
    did = "chatgpt-c2-0003"
    artifact = gpt_review(w, did, snap, prefix=quoted(did, **w.attest(snap)) if quoting else "", consent=None if quoting else "top",
                          record=False)
    data = json.loads(Path(artifact).read_text(encoding="utf-8"))
    data.pop("formal_return", None)  # a credential written before the provider recorded the return
    legacy = Path(artifact).with_name("legacy-" + Path(artifact).name)
    legacy.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    assert w.record(str(legacy))[0] == 0
    rc, out, err = w.close(w.proof(snap, [good, str(legacy)]))
    if closes:
        assert rc == 0, ("one qualifying object: the old behaviour", out, err)
    else:
        assert rc == 2 and "attest" in out["reason"], ("two qualifying objects: ambiguous, not 'take the first'", out)


# ======================================================================================================================
# 3. V2-1: "cannot prove it was not sent, so it was sent" is a research rule; non-research equals d21f3b9
# ======================================================================================================================

class Plain:
    """Non-research (no research_run) dispatches through the public gateway `web_seat.main`; d21f3b9 outcomes are written out."""

    def __init__(self, w):
        self.w = w
        self.ctx = w.cwd / "docs" / "plain-context.md"
        self.ctx.write_text("plain context\n", encoding="utf-8")

    def dispatch(self, seat, did):
        argv = [seat, "dispatch", "--cwd", str(self.w.cwd), "--command", "review", "--stage", "review", "--policy-stage", "review",
                "--dispatch-id", did, "--target-repo", "o/r", "--head-sha", hx("a"), "--sle-sha", hx("c"), "--mission", "m",
                "--task", "t", "--focus", "f", "--context-file", str(self.ctx)]
        return run_main(web_seat.main, argv)


def run_main(main, argv):
    out = io.StringIO()
    out.reconfigure = lambda **_: None  # web_seat.main reconfigures stdout
    with contextlib.redirect_stdout(out):
        rc = main(argv)
    return rc, json.loads(out.getvalue().strip().splitlines()[-1])


# d21f3b9 (bridge result -> outcome, exit code, unconfirmed?): written out, not loaded from the old code
GPT_D21 = [
    ({"status": "error", "error": "attach_upload_failed"}, "UNAVAILABLE", 3, False),
    ({"status": "login_required"}, "UNAVAILABLE", 3, False),
    ({"status": "something_new"}, "UNAVAILABLE", 3, False),
    ({"status": "handoff"}, "UNAVAILABLE", 3, False),
    ({"status": "selector_missing"}, "UNAVAILABLE", 3, False),
    ({"status": "error", "error": "submit_not_enabled"}, "UNAVAILABLE", 3, False),
    ({"status": "error", "error": "http_429"}, "UNAVAILABLE", 3, False),
    ({"status": "error", "error": "bridge_timeout"}, "SENT", 0, True),
    ({"status": "error", "error": "bridge_no_json"}, "SENT", 0, True),
    ({"status": "error", "error": "weird", "conv_url": "https://chatgpt.com/c/abc"}, "SENT", 0, True),
    ({"status": "sent", "conv_url": "https://chatgpt.com/c/ok"}, "SENT", 0, False),
]


@pytest.mark.parametrize("result,outcome,code,unconfirmed", GPT_D21, ids=[json.dumps(r[0]) for r in GPT_D21])
def test_V21_non_research_chatgpt_dispatch_equals_d21f3b9(ww, result, outcome, code, unconfirmed):
    ww.bridge.queue("send", result)
    gpt._cool_file().unlink(missing_ok=True)
    rc, out = Plain(ww).dispatch("chatgpt", "plain-gpt-0001")
    assert (out["outcome"], rc, bool(out.get("send_unconfirmed"))) == (outcome, code, unconfirmed), out


def test_V21_research_chatgpt_dispatch_still_treats_an_unproven_send_as_sent(ww):
    ww.bridge.queue("send", {"status": "error", "error": "attach_upload_failed"})
    rc, text = ww.web_dispatch("chatgpt-web", "review", "design", "res-gpt-00001")
    assert rc == 0 and "send_unconfirmed" in text, text
    assert ww.res("res-gpt-00001")["state"] == "send_uncertain"


GPT_SUPP_D21 = [
    ({"status": "error", "error": "attach_upload_failed"}, "UNAVAILABLE", 3),
    ({"status": "login_required"}, "UNAVAILABLE", 3),
    ({"status": "error", "error": "http_429"}, "RETRY_LATER", 3),
    ({"status": "human_input", "human_turns": [], "conv_url": "https://chatgpt.com/c/abc"}, "HUMAN_INPUT", 2),
    ({"status": "error", "error": "bridge_timeout"}, "SENT", 0),
    ({"status": "sent"}, "SENT", 0),
]


@pytest.mark.parametrize("result,outcome,code", GPT_SUPP_D21, ids=[json.dumps(r[0]) for r in GPT_SUPP_D21])
def test_V21_non_research_chatgpt_supplement_equals_d21f3b9(ww, result, outcome, code):
    did = "plain-gpt-0002"
    assert Plain(ww).dispatch("chatgpt", did)[0] == 0
    out, _ = gpt_collect(ww, did, gpt_reply(gpt.load_state(ww.cwd, did)["request"], "NEED_EVIDENCE"), rid="rn")
    assert out["outcome"] == "NEED_EVIDENCE", out
    sup = ww.cwd / "docs" / "plain-sup.md"
    sup.write_text("more evidence\n", encoding="utf-8")
    ww.bridge.queue("send", result)
    gpt._cool_file().unlink(missing_ok=True)
    rc, out = gpt_supplement(ww, did, sup)
    assert (out["outcome"], rc) == (outcome, code), out


GEM_D21 = [
    ({"status": "error", "error": "ego_timeout"}, "UNAVAILABLE", 3),
    ({"status": "error", "error": "ego_no_output"}, "UNAVAILABLE", 3),
    ({"status": "error", "error": "something_unknown"}, "UNAVAILABLE", 3),
    ({"status": "ui_unavailable"}, "UNAVAILABLE", 3),
    ({"status": "login_required"}, "HUMAN_INPUT", 2),
    ({"status": "human_verification"}, "HUMAN_INPUT", 2),
    ({"status": "sent", "conv_url": "https://gemini.google.com/app/abcdefghij", "taskspace_id": "ts", "page": "p1", "model": "Gemini X"}, "SENT", 0),
]


@pytest.mark.parametrize("result,outcome,code", GEM_D21, ids=[r[0].get("error") or r[0]["status"] for r in GEM_D21])
def test_V21_non_research_gemini_dispatch_equals_d21f3b9(ww, result, outcome, code):
    ww.ego.queue("dispatch", result)
    rc, out = Plain(ww).dispatch("gemini_web", "plain-gem-0001")
    assert (out["outcome"], rc) == (outcome, code), out
    assert not out.get("send_unconfirmed")


@pytest.mark.parametrize("result,outcome,code", [
    ({"status": "error", "error": "ego_timeout"}, "UNAVAILABLE", 3),
    ({"status": "error", "error": "ego_no_output"}, "UNAVAILABLE", 3),
    ({"status": "login_required"}, "UNAVAILABLE", 3),
    ({"status": "sent", "conv_url": "https://gemini.google.com/app/abcdefghij"}, "SENT", 0),
], ids=["ego_timeout", "ego_no_output", "login_required", "sent"])
def test_V21_non_research_gemini_supplement_equals_d21f3b9(ww, result, outcome, code):
    did = "plain-gem-0002"
    assert Plain(ww).dispatch("gemini_web", did)[0] == 0
    out, _ = gem_collect(ww, did, gem_reply(gem._load(ww.cwd, did), "NEED_EVIDENCE"))
    assert out["outcome"] == "NEED_EVIDENCE", out
    sup = ww.cwd / "docs" / "plain-sup.md"
    sup.write_text("more evidence\n", encoding="utf-8")
    ww.ego.queue("supplement", result)
    rc, out = gem_supplement(ww, did, sup)
    assert (out["outcome"], rc) == (outcome, code), out
    assert not out.get("send_unconfirmed")


def test_V21_research_gemini_dispatch_and_supplement_still_treat_an_unproven_send_as_sent(ww):
    ww.ego.queue("dispatch", {"status": "error", "error": "ego_timeout"})
    rc, text = ww.web_dispatch("gemini-web", "review", "design", "res-gem-00001")
    assert rc == 0 and "send_unconfirmed" in text, text
    assert ww.res("res-gem-00001")["state"] == "send_uncertain"
    # 未知送達時，換派發編號仍不可送出同一份工作。
    before = len(ww.ego.sent())
    assert ww.web_dispatch("gemini-web", "review", "design", "res-gem-00003")[0] != 0
    assert len(ww.ego.sent()) == before


def test_V21_independent_supplement_unknown_remains_sent(ww):
    did = "res-gem-00002"
    assert ww.web_dispatch("gemini-web", "review", "design", did)[0] == 0
    assert gem_collect(ww, did, gem_reply(gem._load(ww.cwd, did), "NEED_EVIDENCE"))[0]["outcome"] == "NEED_EVIDENCE"
    sup = ww.cwd / "docs" / "res-sup.md"
    sup.write_text("more evidence\n", encoding="utf-8")
    ww.ego.queue("supplement", {"status": "error", "error": "ego_timeout"})
    rc, out = gem_supplement(ww, did, sup)
    assert (out["outcome"], rc, out.get("send_unconfirmed")) == ("SENT", 0, True), out


def sent_payload(monkeypatch, run, dispatch):
    """What the real `_ego_exec` hands to the ego runtime for one dispatch (the script text is captured, never run)."""
    seen = []
    monkeypatch.setattr(gem, "_run_ego", REAL_RUN_EGO)
    monkeypatch.setattr(gem.shutil, "which", lambda name: "ego-browser")
    real = subprocess.run

    def fake_run(args, *a, **kw):
        if isinstance(args, list) and args[1:3] == ["nodejs", "-e"]:
            uri = re.search(r"import\('([^']+)'\)", args[3]).group(1)
            script = Path(urllib.request.url2pathname(urlparse(uri).path)).read_text(encoding="utf-8")
            seen.append(json.loads(base64.b64decode(re.search(r'Buffer\.from\("([^"]+)", "base64"\)', script).group(1))))
            result = {"status": "sent", "conv_url": "https://gemini.google.com/app/abcdefghij", "taskspace_id": "ts", "page": "p1", "model": "G"}
            return subprocess.CompletedProcess(args, 0, "SLE_RESULT:" + base64.b64encode(json.dumps(result).encode()).decode(), "")
        return real(args, *a, **kw)

    monkeypatch.setattr(gem.subprocess, "run", fake_run)
    run(dispatch)
    return seen


def test_V21_only_a_non_research_gemini_dispatch_may_use_the_send_button_fallback(ww, monkeypatch):
    plain = sent_payload(monkeypatch, lambda did: Plain(ww).dispatch("gemini_web", did), "plain-gem-0003")
    research = sent_payload(monkeypatch, lambda did: ww.web_dispatch("gemini-web", "review", "design", did), "res-gem-00003")
    assert [p["click_fallback"] for p in plain] == [True] and [p["click_fallback"] for p in research] == [False]


MOCK_PAGE = r'''
const state = { clicks: [], submitted: false, enters: 0 };
const page = {
  label: "p1",
  url: async () => state.submitted ? "https://gemini.google.com/app/abcdefghij" : "https://gemini.google.com/app",
  title: async () => "Gemini",
  evaluate: async () => "Ask Gemini what can I help",
  snapshot: async () => "textbox Gemini",
  goto: async () => {}, focus: async () => {}, close: async () => {},
  keyboard: { press: async () => {}, paste: async () => {} },
  press: async () => { state.enters += 1; },
  click: async (selector) => { state.clicks.push(selector); if (process.env.MOCK_CLICK_SUBMITS === "1") state.submitted = true; },
  waitForFunction: async () => { if (!state.submitted) throw new Error("not submitted"); },
  waitForTimeout: async () => {},
};
const task = { spaceId: "ts1", pages: async () => [page], newPage: async () => page, handOff: async () => {} };
globalThis.listTaskSpaces = async () => [];
globalThis.taskSpace = async () => task;
globalThis.claimTaskSpace = async () => task;
process.on("exit", () => console.log("MOCK_STATE:" + JSON.stringify(state)));
'''


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the ego script against a mocked page")
@pytest.mark.parametrize("fallback,click_submits,status,error,clicks", [
    (False, True, "error", "send_unconfirmed", 0),   # research: Enter did not confirm -> unconfirmed, the button is never clicked
    (True, True, "sent", None, 1),                   # non-research: d21f3b9 fallback clicks the send button once and it goes out
    (True, False, "error", "ego_no_output", 1),      # non-research: still nothing after the click -> d21f3b9 error
])
def test_V21_gemini_script_clicks_send_only_when_asked(tmp_path, monkeypatch, fallback, click_submits, status, error, clicks):
    payload = {"action": "dispatch", "taskspace": "t", "page_label": "p1", "new_page": False, "url": "https://gemini.google.com/app",
               "prompt": "hello did", "dispatch_id": "did", "supplement_id": None, "conv_url": None, "wait_ms": 0,
               "create_space": True, "click_fallback": fallback}
    encoded = base64.b64encode(json.dumps(payload).encode()).decode()
    script = tmp_path / "run.mjs"
    script.write_text(MOCK_PAGE + gem._EGO_JS.replace("__PAYLOAD_B64__", encoded), encoding="utf-8")
    env = {**__import__("os").environ, "MOCK_CLICK_SUBMITS": "1" if click_submits else "0"}
    done = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    assert done.returncode == 0, done.stderr
    result = json.loads(base64.b64decode(re.search(r"SLE_RESULT:([A-Za-z0-9+/=]+)", done.stdout).group(1)))
    state = json.loads(re.search(r"MOCK_STATE:(.*)", done.stdout).group(1))
    assert (result["status"], result.get("error")) == (status, error), result
    assert len(state["clicks"]) == clicks and state["enters"] == 1, state


# ======================================================================================================================
# 4. M1: the exposure scan reads the verified sealed bytes; the original inventory's current state is irrelevant
# ======================================================================================================================

@pytest.mark.parametrize("profile,did", [("chatgpt-web", "drift-m1-0001"), ("gemini-web", "gemini-m1-0001")])
@pytest.mark.parametrize("fate", ["archived", "replaced"])
def test_M1_supplement_and_from_log_read_the_sealed_inventory_not_the_original(ww, monkeypatch, tmp_path, profile, did, fate):
    w = ww
    rc, out, _ = cli(direct_seat, ["inventory", "--cwd", str(w.cwd), "--run", str(w.run)])
    inventory = Path(out["inventory_file"])
    sealed_bytes = inventory.read_bytes()
    assert w.web_dispatch(profile, "drift", "design", did, inventory=inventory)[0] == 0
    if fate == "archived":  # the working copy is archived away after the dispatch
        archive = tmp_path / "archive"
        archive.mkdir()
        shutil.move(str(inventory), str(archive / inventory.name))
    else:  # a new, different (here: not even valid) file takes its place
        inventory.write_bytes(b"this is no longer the dispatched inventory\n")
    reads = []
    real_read = drift_inventory.read_metadata

    def spy(path, data=None):
        reads.append((Path(path).name, data))
        return real_read(path, data)

    monkeypatch.setattr(drift_inventory, "read_metadata", spy)
    sup = w.cwd / "docs" / "m1-sup.md"
    sup.write_text("ordinary evidence the drift seat asked for\n", encoding="utf-8")
    if profile == "chatgpt-web":
        req = gpt.load_state(w.cwd, did)["request"]
        assert gpt_collect(w, did, gpt_reply(req, "NEED_EVIDENCE"), rid="rn-" + did)[0]["outcome"] == "NEED_EVIDENCE"
        out = gpt_supplement(w, did, sup)[1]
    else:
        assert gem_collect(w, did, gem_reply(gem._load(w.cwd, did), "NEED_EVIDENCE", score=None))[0]["outcome"] == "NEED_EVIDENCE"
        out = gem_supplement(w, did, sup)[1]
    assert out["outcome"] == "SENT", ("the supplement must not depend on the original inventory file", out)
    if profile == "chatgpt-web":
        sid = gpt.load_state(w.cwd, did)["supplements"][-1]["supplement_id"]
        assert gpt_collect(w, did, gpt_reply(req, score=None, supplement_id=sid), rid="rg-" + did)[0]["outcome"] == "COMPLETE"
        report = Path(gpt.load_state(w.cwd, did)["replies"][-1]["saved"])
    else:
        sid = gem._load(w.cwd, did)["supplements"][-1]["supplement_id"]
        assert gem_collect(w, did, gem_reply(gem._load(w.cwd, did), "COMPLETE", supplement_id=sid, score=None))[0]["outcome"] == "COMPLETE"
        report = Path(gem._load(w.cwd, did)["reply_hashes"][-1]["path"])
    sealed = [o["object_path"] for o in w.packet(did) if o.get("role") != "context"]
    rc, artifact = w.from_log(did, profile, "drift", "design", sealed, report)
    assert rc == 0, artifact
    assert w.record(artifact)[0] == 0 and w.res(did)["state"] == "recorded"
    assert reads and all(name.startswith("drift-inventory-") and data == sealed_bytes for name, data in reads), \
        "every metadata read of the inventory after dispatch used the sealed bytes"


# ======================================================================================================================
# 5. M4: an older credential (no owner digest) is still refused when its report no longer matches the credential
# ======================================================================================================================

def strip_owner_digests(log: Path, did: str) -> None:
    rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    for row in rows:
        if row.get("dispatch_id") == did:
            row.pop("report_sha256", None), row.pop("reply_sha256", None)
    log.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_M4_school_agent_row_without_owner_digest(ws):
    w, did = ws, "school-m4-001"
    seat = w.school_seat(did)
    report, artifact = Path(seat["report"]), seat["artifact"]
    original = report.read_bytes()
    strip_owner_digests(w.council / "log.school-agent.jsonl", did)
    report.write_bytes(original + b"\nedited after the credential was made\n")
    before = (ledger_bytes(w), w.res(did))
    rc, out, err = w.record(artifact)
    assert rc == 2 and "differs" in err, (out, err)
    assert (ledger_bytes(w), w.res(did)) == before, "zero writes"
    report.write_bytes(original)
    rc, out, err = w.record(artifact)
    assert rc == 0 and w.res(did)["state"] == "recorded", (out, err)


def test_M4_host_agent_row_without_owner_digest(wh):
    w, did = wh, "host-m4-0001"
    artifact, report = w.host_review(did, {}, w.evid, stage="design")
    original = report.read_bytes()
    strip_owner_digests(w.council / "log.claude-subagent.jsonl", did)
    report.write_bytes(original + b"\nedited after the credential was made\n")
    before = (ledger_bytes(w), w.res(did))
    rc, out, err = w.record(artifact)
    assert rc == 2 and "differs" in err, (out, err)
    assert (ledger_bytes(w), w.res(did)) == before
    report.write_bytes(original)
    assert w.record(artifact)[0] == 0 and w.res(did)["state"] == "recorded"
