"""Round-3A regression suite: production-shaped transport packets, initial-send claim, attribution, receipt retry.

The world here is built exactly as `direct_seat.web_dispatch` hands it to the providers: the evidence and the context
file are CAS snapshots, `--attach/--context-file` carry the CAS *object paths*, so `capture_transport` rows have
`source_path == object_path` while the dispatch packet objects keep the original `source_path`.
Transports stay fakes (bridge argv / `_run_ego`); the Goal authority, CAS and `direct_seat.from_log` are real.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import test_phase2_lifecycle as base
from test_phase2_lifecycle import (ledger, gpt, gem, core, sha, fsha, hx, Bridge, Ego, CONV, GEM_CONV, gpt_collect,
                                   gpt_reply, gpt_request, gpt_sup, sid_of, gem_sup, gem_world, gpt_world, cool_reset)

import direct_seat  # noqa: E402  (scripts dir is on sys.path through test_phase2_lifecycle)
import sle_policy  # noqa: E402


# ---------------------------------------------------------------- production-shaped world


def prod_world(tmp_path, monkeypatch, *, stage: str = "design", did: str = "review-bbbb0001",
               provider: str = "chatgpt-web"):
    w = base.World(tmp_path, did, provider)
    w.run.mkdir(parents=True)
    base.isolate_policy(tmp_path, monkeypatch)
    # 同一把原鎖供補件送出與完成時授權核對，不能只在帳上填一個假摘要。
    policy = sle_policy.lock(w.cwd, "run-1", host="claude")["sha"]
    start = {"event": "start", "event_id": "start-event", "ts": ledger._now(),
             "ledger_schema": ledger.LEDGER_V2, "evidence_store": "cas-v1", "policy_digest": policy,
             "project_id": str(w.cwd), "run_id": "run-1", "initial_evidence_manifest": {}}
    rows = [start]
    if stage != "design":
        rows.append({"event": "freeze", "event_id": "freeze-event", "ts": ledger._now(),
                     "ledger_schema": ledger.LEDGER_V2})
    (w.run / "ledger.jsonl").write_bytes("".join(json.dumps(r) + "\n" for r in rows).encode("utf-8"))
    monkeypatch.setattr(ledger, "_ledger", lambda run: rows)
    monkeypatch.setenv("SLE_WEB_COOLDOWN_DIR", str(tmp_path / "cool"))
    monkeypatch.setattr(direct_seat, "_hard_pause", lambda *a, **k: None)
    parents = ["start-event"] if stage == "design" else ["freeze-event"]
    w.src.parent.mkdir(parents=True)
    w.src.write_bytes(b"criteria evidence")
    ctx_src = tmp_path / "src" / "context.md"
    ctx_src.write_bytes(b"dispatch context")
    evidence = ledger._cas_capture(w.run, w.src, dispatch_id=did, parents=parents)
    context = ledger._cas_capture(w.run, ctx_src, dispatch_id=did, parents=parents)
    context["role"] = "context"
    ledger._cas_write_packet(w.run, did, [evidence, context])
    w.evidence_object, w.context_object = evidence["object_path"], context["object_path"]
    args = argparse.Namespace(attach=[w.evidence_object], context_file=w.context_object, inventory_file=None,
                              evidence_file=None)
    digests = core.input_digests(args)
    with core.gateway_dispatch_context(str(w.run)):
        w.initial = core.capture_transport(did, "initial request body", digests, provider)
        core.reserve_and_claim_dispatch(did, provider, w.initial)
    w.digests, w.rows, w.parents, w.policy = digests, rows, parents, policy
    return w


def gpt_prod_state(w, monkeypatch):
    br = Bridge()
    monkeypatch.setattr(gpt, "TRANSPORT", br)
    monkeypatch.setattr(gpt, "make_check_ref", lambda st: (lambda repo, s, p, ln=None: None))
    req = gpt_request(w.did)
    web = w.cwd / ".rsx" / "run" / "council" / "web"
    web.mkdir(parents=True, exist_ok=True)
    (web / f"{w.did}.request.md").write_bytes(b"initial request body")
    st = {"request": req, "topic": f"sle-{w.did}", "started": gpt.now(), "bridge_cwd": str(w.cwd), "session": "s",
          "policy_sha": w.policy, "policy_run_id": "run-1", "research_run": str(w.run), "resource_observation": None,
          "collected": ["r1"],
          "replies": [{"reply_id": "r1", "sha256": sha(b"first reply"), "chars": 11, "saved": "", "supplement_id": None,
                       "attributable": True}],
          "supplements": [], "send_uncertain": False, "expected_phase": "independent", "awaiting": "evidence",
          "finished": None, "final": None, "pending": None, "ack_pending": None,
          "last_need": {"outcome": "NEED_EVIDENCE", "dispatch_id": w.did}, "cross_used": False, "row_n": 0,
          "request_file": str(web / f"{w.did}.request.md"), "deadline": time.time() + 3600, "send_state": "sent",
          "read_stats": gpt._zero_stats(), "continues": None, "successor": None, "prior_collected": [],
          "chain_bytes": None, "conv_url": CONV, "input_digests": w.digests, "transport_evidence_objects": w.initial,
          "request_sha256": sha(b"initial request body")}
    gpt.create_state_exclusive(w.cwd, st)
    return br, req


def packet_digest_of_from_log(w, report: Path, stage: str = "design") -> tuple[dict, dict]:
    a = argparse.Namespace(profile=w.provider, cwd=w.cwd, run=w.run, stage=stage, kind="review", dispatch_id=w.did,
                           evidence=[Path(w.evidence_object)], report=report)
    out = direct_seat.from_log(a)
    return out, json.loads(Path(out["artifact"]).read_text(encoding="utf-8"))


# ================================================================ finding 1 + 2 + 10


@pytest.mark.parametrize("stage", ["design", "conclusion"])
def test_F1_F2_production_cas_attach_supplement_digest_matches_reservation_through_from_log(tmp_path, monkeypatch, stage):
    w = prod_world(tmp_path, monkeypatch, stage=stage)
    br, req = gpt_prod_state(w, monkeypatch)
    # the production shape: transport rows for attachments are keyed by CAS object path, not by the original source
    assert w.initial[1]["source_path"] == w.evidence_object != str(w.src)
    extra = tmp_path / "src" / "extra.md"
    extra.write_bytes(b"genuinely new supplement file")
    twin = tmp_path / "src" / "twin" / "criteria.md"  # equal bytes as the evidence, different logical source
    twin.parent.mkdir()
    twin.write_bytes(w.src.read_bytes())
    ev = tmp_path / "ev.md"
    ev.write_text("supplemental evidence", encoding="utf-8")
    out, code = gpt_sup(w, evidence=ev, attach=[extra, twin])
    assert (out["outcome"], code) == ("SENT", 0), out  # old code: "supplement packet base changed"
    attempt = w.attempts()[0]
    assert attempt["state"] == "send_claimed"
    out, code = gpt_collect(w, br, gpt_reply(req, supplement_id=sid_of(w)), rid="r2")
    assert out["outcome"] == "COMPLETE", out
    assert w.attempts()[0]["state"] == "receipt_verified"
    st = gpt.load_state(w.cwd, w.did)
    # the working files change after the send: historical attribution must come from the pinned descriptors
    for path in (extra, twin, ev):
        path.write_bytes(b"mutated after send")
    web = w.cwd / ".rsx" / "run" / "council" / "web"
    for name in (f"{w.did}.request.md", f"{w.did}.supplement1.md"):
        (web / name).write_bytes(b"message file mutated after send")
    report = Path(st["replies"][-1]["saved"])
    done, artifact = packet_digest_of_from_log(w, report, stage)
    assert artifact["authorization"]["status"] == "ok", artifact["authorization"]
    assert ledger._seat_packet_digest(artifact) == w.res()["packet_sha256"], "artifact packet must equal the reservation"
    labelled = {row["source_path"]: row["role"] for row in artifact["evidence_objects"] if row.get("role") == "supplement"}
    assert str(extra.resolve()) in labelled and str(twin.resolve()) in labelled, "genuine supplements keep their own provenance"
    assert w.evidence_object not in labelled, "a row already represented by the dispatch packet is never re-labelled"
    supplement_rows = [row for row in artifact["evidence_objects"] if row.get("role") == "supplement"]
    assert all(row["causation_ids"] == ["start-event"] for row in supplement_rows), "descriptors are the send-time ones"
    assert w.res()["state"] == "send_uncertain"


def test_F10_web_inputs_uses_send_time_descriptors_not_mutable_files(tmp_path, monkeypatch):
    w = prod_world(tmp_path, monkeypatch)
    br, req = gpt_prod_state(w, monkeypatch)
    attach = tmp_path / "attach.md"
    attach.write_bytes(b"attachment v1")
    ev = tmp_path / "ev.md"
    ev.write_text("supplemental evidence", encoding="utf-8")
    br.on_send = lambda m, paths: (attach.write_bytes(b"attachment v2"), ev.write_bytes(b"ev v2"))
    out, code = gpt_sup(w, evidence=ev, attach=[attach])
    assert (out["outcome"], code) == ("SENT", 0), out
    state = gpt.load_state(w.cwd, w.did)
    state_path = w.cwd / ".rsx" / "run" / "council" / "web" / f"{w.did}.json"
    sent, messages = direct_seat._web_inputs(state_path, state, run=w.run)
    assert sent[str(attach.resolve())] == sha(b"attachment v1")
    with pytest.raises(SystemExit):  # the legacy re-read of mutable files would reject exactly this
        direct_seat._web_inputs(state_path, state)
    obj = next(o for o in state["supplements"][0]["transport_evidence_objects"] if o["source_path"] == str(attach.resolve()))
    Path(obj["object_path"]).write_bytes(b"cas tampered")
    with pytest.raises(SystemExit):
        direct_seat._web_inputs(state_path, state, run=w.run)


# ================================================================ finding 11


def test_F11_from_log_validation_failure_does_not_touch_authority_and_terminal_is_a_clean_refusal(tmp_path, monkeypatch):
    w = prod_world(tmp_path, monkeypatch)
    br, req = gpt_prod_state(w, monkeypatch)
    ev = tmp_path / "ev.md"
    ev.write_text("e", encoding="utf-8")
    out, code = gpt_sup(w, evidence=ev)
    assert out["outcome"] == "SENT"
    out, code = gpt_collect(w, br, gpt_reply(req, supplement_id=sid_of(w)), rid="r2")
    st = gpt.load_state(w.cwd, w.did)
    report = Path(st["replies"][-1]["saved"])
    bad = tmp_path / "wrong-report.txt"
    bad.write_text("not the reply", encoding="utf-8")
    before = json.dumps(w.res(), sort_keys=True)
    with pytest.raises(SystemExit):
        packet_digest_of_from_log(w, bad)
    assert json.dumps(w.res(), sort_keys=True) == before
    ledger.settle_dispatch(w.run, dispatch_id=w.did, state="finished_unrecorded", receipt_sha256=sha(b"r"))
    with pytest.raises(SystemExit, match="已終結"):  # not a raw ValueError traceback
        packet_digest_of_from_log(w, report)


# ================================================================ finding 3


def make_ledger_world(tmp_path, monkeypatch, did="review-cccc0001", provider="chatgpt-web"):
    w = prod_world(tmp_path, monkeypatch, did=did, provider=provider)
    return w


def test_F3_reservation_binds_preflight_anchor_and_send_claim_refuses_after_freeze(tmp_path, monkeypatch):
    w = base.World(tmp_path, "review-dddd0001", "chatgpt-web")
    w.run.mkdir(parents=True)
    start = {"event": "start", "event_id": "start-event", "ts": "2026-01-01T00:00:00+00:00",
             "run_id": "run-1", "evidence_store": "cas-v1", "policy_digest": w.policy}
    (w.run / "ledger.jsonl").write_bytes((json.dumps(start) + "\n").encode("utf-8"))
    monkeypatch.setattr(ledger, "_ledger", lambda run: [start])
    w.src.parent.mkdir(parents=True)
    w.src.write_bytes(b"x")
    anchor = direct_seat._ledger_anchor(w.run)
    assert anchor["lines"] == 1

    def dispatch(did):
        with core.gateway_dispatch_context(str(w.run), anchor):
            objects = core.capture_transport(did, "body " + did, {str(w.src.resolve()): fsha(w.src)}, "chatgpt-web")
            evidence = ledger._cas_capture(w.run, w.src, dispatch_id=did, parents=["start-event"])
            ledger._cas_write_packet(w.run, did, [evidence])
            core.reserve_and_claim_dispatch(did, "chatgpt-web", objects)

    # a parallel seat's direct-seat append after preflight must not block the send, and the anchor (not "now") is bound
    base.append_event(w, "direct-seat", dispatch_id="other-seat")
    dispatch("review-dddd0001")
    reservation = w.res("review-dddd0001")
    assert reservation["state"] == "send_uncertain" and reservation["ledger_sha256"] == anchor["sha256"]
    assert reservation["ledger_lines"] == 1
    # a second claim never yields a second send token
    with core.gateway_dispatch_context(str(w.run), anchor):
        with pytest.raises(ValueError, match="already claimed"):
            core.claim_research_dispatch_send("review-dddd0001")
    # a freeze between preflight and send refuses both a fresh reservation and a claim on a reserved dispatch
    base.append_event(w, "freeze")
    with pytest.raises(ValueError, match="qualification"):
        dispatch("review-dddd0002")
    assert "review-dddd0002" not in w.authority()["reservations"]


def test_F3_claim_after_freeze_settles_the_admitted_reservation_not_sent(tmp_path, monkeypatch):
    w = base.World(tmp_path, "review-eeee0001", "chatgpt-web")
    w.run.mkdir(parents=True)
    start = {"event": "start", "event_id": "start-event", "ts": "2026-01-01T00:00:00+00:00",
             "run_id": "run-1", "evidence_store": "cas-v1", "policy_digest": w.policy}
    (w.run / "ledger.jsonl").write_bytes((json.dumps(start) + "\n").encode("utf-8"))
    monkeypatch.setattr(ledger, "_ledger", lambda run: [start])
    w.src.parent.mkdir(parents=True)
    w.src.write_bytes(b"x")
    did = w.did
    with core.gateway_dispatch_context(str(w.run)):
        objects = core.capture_transport(did, "body", {str(w.src.resolve()): fsha(w.src)}, "chatgpt-web")
        evidence = ledger._cas_capture(w.run, w.src, dispatch_id=did, parents=["start-event"])
        ledger._cas_write_packet(w.run, did, [evidence])
        real = core.claim_research_dispatch_send

        def freeze_then_claim(dispatch_id):
            base.append_event(w, "freeze")
            return real(dispatch_id)
        monkeypatch.setattr(core, "claim_research_dispatch_send", freeze_then_claim)
        with pytest.raises(ValueError):
            core.reserve_and_claim_dispatch(did, "chatgpt-web", objects)
    assert w.res()["state"] == "not_sent"


def test_F3_gemini_send_refuses_without_calling_the_browser_after_a_freeze(tmp_path, monkeypatch):
    w = base.World(tmp_path, "gemini-ffff0001", "gemini-web")
    w.run.mkdir(parents=True)
    start = {"event": "start", "event_id": "start-event", "ts": "2026-01-01T00:00:00+00:00",
             "run_id": "run-1", "evidence_store": "cas-v1", "policy_digest": w.policy}
    (w.run / "ledger.jsonl").write_bytes((json.dumps(start) + "\n").encode("utf-8"))
    monkeypatch.setattr(ledger, "_ledger", lambda run: [start])
    anchor = direct_seat._ledger_anchor(w.run)
    ego = Ego()
    monkeypatch.setattr(gem, "_run_ego", ego)
    evidence = ledger._cas_capture(w.run, _write(tmp_path / "src" / "e.md", b"evidence"), dispatch_id=w.did,
                                   parents=["start-event"])
    ledger._cas_write_packet(w.run, w.did, [evidence])
    a = argparse.Namespace(cwd=str(w.cwd), dispatch_id=w.did, command="review", target_repo="o/r", head_sha=hx("a"),
                           base_sha=None, sle_repo="sleepeeee/sle", sle_sha=hx("c"), stage="s", change="ch", round=1,
                           phase="independent", authorized_repo=None, mission="m", task="t", focus="f", repo_dir=None,
                           timeout_min=None, context_file=None, inventory_file=None, attach=[evidence["object_path"]])
    base.append_event(w, "freeze")  # between preflight and send
    with core.gateway_dispatch_context(str(w.run), anchor):
        out, code = gem._send(a)
    assert out["outcome"] == "UNAVAILABLE" and "dispatch_reservation_refused" in out["reason"] and code == 3, out
    assert ego.calls == [], "the provider must never be reached"


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


# ================================================================ finding 4


def test_F4_chatgpt_foreign_dispatch_reply_never_settles_the_unknown_first_send(tmp_path, monkeypatch):
    w, br, req = gpt_world(tmp_path, monkeypatch, awaiting="reply")
    foreign = gpt_reply(req, dispatch_id="review-zzzz9999")
    out, code = gpt_collect(w, br, foreign, rid="r9")
    assert out["outcome"] == "PENDING" and "stale_dispatch_id" in out["reason"], out  # audit record only; collect stays open
    assert w.res()["state"] == "send_uncertain", "an unattributable reply must leave the reservation pending"
    gen = ledger.begin_closing(w.run)
    with pytest.raises(ValueError, match="unsettled"):
        ledger._finish_closing(w.run, gen, sha(b"closure"))


def test_F4_chatgpt_reply_with_no_json_is_not_attributable_but_own_invalid_reply_is(tmp_path, monkeypatch):
    w, br, req = gpt_world(tmp_path, monkeypatch, awaiting="reply")
    out, _ = gpt_collect(w, br, "no json block here at all", rid="r1")
    assert out["outcome"] == "PENDING" and w.res()["state"] == "send_uncertain"
    assert not gpt.load_state(w.cwd, w.did).get("finished")
    w2, br2, req2 = gpt_world(tmp_path / "second", monkeypatch, awaiting="reply", did="review-aaaa0002")
    out, _ = gpt_collect(w2, br2, gpt_reply(req2, score="bad"), rid="r1")
    assert out["outcome"] == "INVALID" and w2.res()["state"] == "finished_unrecorded"


def gem_reply(state: dict, **identity_over) -> str:
    identity = {**state["request"], **({"supplement_id": state["supplement_id"]} if state.get("supplement_id") else {}),
                **identity_over}
    body = {"protocol": gem.PROTOCOL, "identity": identity,
            "analysis": {"status": "COMPLETE", "report_markdown": "這是一份完整的審查報告，內容涵蓋契約、覆蓋範圍與各項發現的說明與建議，限制另列。" * 3,
                         "coverage_checked": ["讀過 AGENTS.md"], "limitations": [], "findings": [], "evidence_requests": [],
                         "score": 8, "recommendation": "可放行"}}
    return "```json\n" + json.dumps(body, ensure_ascii=False) + "\n```"


def gem_collect(w, ego, text, status="ok", **kw):
    ego.queue("collect", {"status": status, "reply_text": text, "conv_url": GEM_CONV, "model": "Gemini X"})
    return gem.cmd_collect(argparse.Namespace(cwd=str(w.cwd), dispatch_id=w.did, wait_min=0, give_up=False, replay=False,
                                              retry=False, **kw))


def test_F4_F6_gemini_attribution_and_give_up_follow_the_same_settlement_rule(tmp_path, monkeypatch):
    # no reply at all -> give-up leaves the reservation open
    w, ego = gem_world(tmp_path, monkeypatch)
    out, code = gem.cmd_collect(argparse.Namespace(cwd=str(w.cwd), dispatch_id=w.did, wait_min=0, give_up=True,
                                                   replay=False, retry=False))
    assert out["outcome"] == "INCOMPLETE" and w.res()["state"] == "send_uncertain"
    # identity of another dispatch -> unqualified audit record only: reconciliation stays open (never settled)
    w2, ego2 = gem_world(tmp_path / "b", monkeypatch, did="gemini-aaaa0002")
    state = gem._load(w2.cwd, w2.did)
    out, _ = gem_collect(w2, ego2, gem_reply(state, dispatch_id="gemini-zzzz9999"))
    assert out["outcome"] == "PENDING" and w2.res()["state"] == "send_uncertain"
    assert not gem._load(w2.cwd, w2.did).get("finished")
    state = gem._load(w2.cwd, w2.did)
    state["deadline"] = 0  # past the deadline the unattributable reply ends the collect as before
    gem._save(w2.cwd, state)
    out, _ = gem_collect(w2, ego2, gem_reply(state, dispatch_id="gemini-zzzz9999"))
    assert out["outcome"] == "INVALID" and w2.res()["state"] == "send_uncertain"
    # the dispatch's own reply that fails validation is attributable -> settles
    w3, ego3 = gem_world(tmp_path / "c", monkeypatch, did="gemini-aaaa0003")
    state = gem._load(w3.cwd, w3.did)
    out, _ = gem_collect(w3, ego3, gem_reply(state).replace('"score": 8', '"score": 99'))
    assert out["outcome"] == "INVALID" and w3.res()["state"] == "finished_unrecorded"
    # an attributable NEED_EVIDENCE reply observed earlier lets a later give-up settle (all attempts terminal)
    w4, ego4 = gem_world(tmp_path / "d", monkeypatch, did="gemini-aaaa0004")
    state = gem._load(w4.cwd, w4.did)
    need = gem_reply(state).replace('"status": "COMPLETE"', '"status": "NEED_EVIDENCE"').replace(
        '"evidence_requests": []', '"evidence_requests": ["more"]')
    out, _ = gem_collect(w4, ego4, need)
    assert out["outcome"] == "NEED_EVIDENCE" and w4.res()["state"] == "send_uncertain"
    out, _ = gem.cmd_collect(argparse.Namespace(cwd=str(w4.cwd), dispatch_id=w4.did, wait_min=0, give_up=True,
                                                replay=False, retry=False))
    assert out["outcome"] == "INCOMPLETE" and w4.res()["state"] == "finished_unrecorded"
    # COMPLETE never settles from the owner
    w5, ego5 = gem_world(tmp_path / "e", monkeypatch, did="gemini-aaaa0005")
    out, _ = gem_collect(w5, ego5, gem_reply(gem._load(w5.cwd, w5.did)))
    assert out["outcome"] == "COMPLETE" and w5.res()["state"] == "send_uncertain"


def test_F6_gemini_uncertain_supplement_then_receipt_clears_owner_uncertainty(tmp_path, monkeypatch):
    w, ego = gem_world(tmp_path, monkeypatch)
    ego.queue("supplement", {"status": "error", "error": "ego_timeout"})  # may have been submitted
    out, _ = gem_sup(w)
    assert out["outcome"] == "SENT" and out.get("send_unconfirmed") is True
    assert w.attempts()[0]["state"] == "send_uncertain"
    state = gem._load(w.cwd, w.did)
    assert state["send_uncertain"] is True
    out, _ = gem_collect(w, ego, gem_reply(state))
    assert out["outcome"] == "COMPLETE"
    assert w.attempts()[0]["state"] == "receipt_verified"
    state = gem._load(w.cwd, w.did)
    assert state["send_uncertain"] is False and state["supplements"][-1]["send"] == "sent"


# ================================================================ finding 5


def test_F5_chatgpt_receipt_write_failure_stays_pending_and_is_retried_before_anything_else(tmp_path, monkeypatch):
    w, br, req = gpt_world(tmp_path, monkeypatch)
    out, _ = gpt_sup(w)
    assert out["outcome"] == "SENT"
    real = core.mark_research_supplement
    calls = {"n": 0}

    def flaky(state, effect, outcome, **kw):
        if outcome == "receipt_verified":
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("authority temporarily unavailable")
        return real(state, effect, outcome, **kw)
    monkeypatch.setattr(core, "mark_research_supplement", flaky)
    reply = gpt_reply(req, supplement_id=sid_of(w))
    out, code = gpt_collect(w, br, reply, rid="r2")
    assert out["outcome"] == "PENDING" and "goal_receipt_pending" in out["reason"], out
    st = gpt.load_state(w.cwd, w.did)
    assert st["pending_receipt"]["supplement_id"] == sid_of(w) and st["collected"] == ["r1"] and not st["finished"]
    assert w.attempts()[0]["state"] == "send_claimed"
    out, code = gpt_collect(w, br, reply, rid="r2")
    assert out["outcome"] == "COMPLETE", out
    st = gpt.load_state(w.cwd, w.did)
    assert st["pending_receipt"] is None and w.attempts()[0]["state"] == "receipt_verified"


def test_F5_pending_receipt_is_flushed_even_on_the_duplicate_path(tmp_path, monkeypatch):
    w, br, req = gpt_world(tmp_path, monkeypatch)
    out, _ = gpt_sup(w)
    out, _ = gpt_collect(w, br, gpt_reply(req, supplement_id=sid_of(w)), rid="r2")
    assert out["outcome"] == "COMPLETE"
    st = gpt.load_state(w.cwd, w.did)
    # simulate a crash that lost the authority write but kept the owner's intent
    attempt = w.attempts()[0]
    st["pending_receipt"] = {"supplement_id": sid_of(w), "attempt": attempt["attempt"], "reply_sha256": attempt["receipt"]["reply_sha256"],
                             "provider": "chatgpt-web", "dispatch_id": w.did}
    gpt.save_state(w.cwd, st)
    out, _ = gpt_collect(w, br, None, rid="r2")
    assert out["outcome"] == "DUPLICATE"
    assert gpt.load_state(w.cwd, w.did)["pending_receipt"] is None


def test_F5_gemini_receipt_write_failure_stays_pending(tmp_path, monkeypatch):
    w, ego = gem_world(tmp_path, monkeypatch)
    out, _ = gem_sup(w)
    assert out["outcome"] == "SENT"
    real = core.mark_research_supplement
    fail = {"on": True}

    def flaky(state, effect, outcome, **kw):
        if outcome == "receipt_verified" and fail["on"]:
            raise OSError("authority temporarily unavailable")
        return real(state, effect, outcome, **kw)
    monkeypatch.setattr(core, "mark_research_supplement", flaky)
    state = gem._load(w.cwd, w.did)
    out, _ = gem_collect(w, ego, gem_reply(state))
    assert out["outcome"] == "PENDING" and "goal_receipt_pending" in out["reason"], out
    state = gem._load(w.cwd, w.did)
    assert state["pending_receipt"] and not state["finished"]
    fail["on"] = False
    out, _ = gem_collect(w, ego, gem_reply(state))
    assert out["outcome"] == "COMPLETE" and w.attempts()[0]["state"] == "receipt_verified"
    assert gem._load(w.cwd, w.did)["pending_receipt"] is None


# ================================================================ finding 7


def test_F7_run_ego_types_pre_input_failures_and_keeps_the_rest_uncertain(monkeypatch):
    monkeypatch.setattr(gem.shutil, "which", lambda name: None)
    assert gem._run_ego("dispatch")["stage"] == "pre_input"
    monkeypatch.setattr(gem.shutil, "which", lambda name: "ego-browser")

    def timeout(*a, **k):
        raise gem.subprocess.TimeoutExpired("ego", 1)
    monkeypatch.setattr(gem.subprocess, "run", timeout)
    assert "stage" not in gem._run_ego("dispatch"), "a timeout may have submitted the prompt"

    def cannot_start(*a, **k):
        raise FileNotFoundError("ego-browser")
    monkeypatch.setattr(gem.subprocess, "run", cannot_start)
    out = gem._run_ego("dispatch")
    assert out["stage"] == "pre_input" and out["error"].startswith("ego_start_failed")
    for result, expected in (({"status": "ui_unavailable"}, True), ({"status": "login_required"}, True),
                             ({"status": "error", "error": "taskspace_missing"}, True),
                             ({"status": "error", "error": "send_unconfirmed"}, False),
                             ({"status": "error", "error": "ego_timeout"}, False),
                             ({"status": "error", "error": "ego_exit_1:boom"}, False),
                             ({"status": "error", "error": "something exploded after paste"}, False)):
        assert gem._pre_input(result) is expected, result


def test_F7_gemini_supplement_pre_input_failure_is_not_sent_and_rolls_back_owner(tmp_path, monkeypatch):
    w, ego = gem_world(tmp_path, monkeypatch)
    ego.queue("supplement", {"status": "error", "error": "ego_browser_not_found", "stage": "pre_input"})
    out, code = gem_sup(w)
    assert out["outcome"] == "UNAVAILABLE" and code == 3, out
    assert [a["state"] for a in w.attempts()] == ["not_sent"]
    state = gem._load(w.cwd, w.did)
    assert state["supplements"] == [] and state["awaiting"] == "evidence" and not state["send_uncertain"]
    ego.queue("supplement", {"status": "error", "error": "ego_timeout"})  # unknown: stays fenced
    out, _ = gem_sup(w)
    assert out["outcome"] == "SENT" and out.get("send_unconfirmed") is True


def test_F7_gemini_initial_dispatch_pre_input_failure_is_not_sent_unavailable(tmp_path, monkeypatch):
    w = base.World(tmp_path, "gemini-gggg0001", "gemini-web")
    w.run.mkdir(parents=True)
    start = {"event": "start", "event_id": "start-event", "ts": "2026-01-01T00:00:00+00:00",
             "run_id": "run-1", "evidence_store": "cas-v1", "policy_digest": w.policy}
    (w.run / "ledger.jsonl").write_bytes((json.dumps(start) + "\n").encode("utf-8"))
    monkeypatch.setattr(ledger, "_ledger", lambda run: [start])
    evidence = ledger._cas_capture(w.run, _write(tmp_path / "src" / "e.md", b"evidence"), dispatch_id=w.did,
                                   parents=["start-event"])
    ledger._cas_write_packet(w.run, w.did, [evidence])
    a = argparse.Namespace(cwd=str(w.cwd), dispatch_id=w.did, command="review", target_repo="o/r", head_sha=hx("a"),
                           base_sha=None, sle_repo="sleepeeee/sle", sle_sha=hx("c"), stage="s", change="ch", round=1,
                           phase="independent", authorized_repo=None, mission="m", task="t", focus="f", repo_dir=None,
                           timeout_min=None, context_file=None, inventory_file=None, attach=[evidence["object_path"]])
    ego = Ego()
    ego.queue("dispatch", {"status": "error", "error": "ego_browser_not_found"})
    monkeypatch.setattr(gem, "_run_ego", lambda action, **kw: gem._typed(ego(action, **kw)))
    with core.gateway_dispatch_context(str(w.run)):
        out, code = gem._send(a)
    assert out["outcome"] == "UNAVAILABLE" and code == 3, out
    assert w.res()["state"] == "not_sent"
    assert gem._load(w.cwd, w.did)["send_state"] == "not_sent"


# ================================================================ finding 8


def test_F8_chatgpt_supplement_body_digest_and_cas_come_from_one_read(tmp_path, monkeypatch):
    w, br, req = gpt_world(tmp_path, monkeypatch)
    ev = tmp_path / "ev.md"
    ev.write_text("evidence v1", encoding="utf-8")
    real = core.input_digests

    def digests_after_swap(a):  # the file changes between the body read and the digest read
        ev.write_text("evidence v2", encoding="utf-8")
        return real(a)
    monkeypatch.setattr(core, "input_digests", digests_after_swap)
    out, code = gpt_sup(w, evidence=ev)
    assert out["outcome"] == "UNAVAILABLE" and "evidence_changed_before_send" in out["reason"] and code == 3, out
    assert br.sends == [] and w.attempts() == []
    assert gpt.load_state(w.cwd, w.did)["supplements"] == []


def test_F8_chatgpt_initial_body_attachment_digests_match_the_pinned_bytes(tmp_path, monkeypatch):
    a = argparse.Namespace(cwd=str(tmp_path), dispatch_id="x", context_file=None, attach=[], inventory_file=None,
                           evidence_file=None, inventory_inline=False)
    f = _write(tmp_path / "att.md", b"attachment bytes")
    a.attach = [str(f)]
    digests = core.input_digests(a)
    assert gpt._attachments(a)[1:] == [str(f.resolve())] and digests[str(f.resolve())] == sha(b"attachment bytes")


# ================================================================ finding 9


@pytest.mark.parametrize("phase,exposure", [(None, True), ("cross_review", False)])
def test_F9_every_research_followup_runs_the_policy_check_exposure_only_for_independent_evidence(tmp_path, monkeypatch, phase, exposure):
    w, br, req = gpt_world(tmp_path, monkeypatch)
    seen = []
    monkeypatch.setattr(direct_seat, "check_web_supplement", lambda cwd, run, st, inputs, body, exposure=True: seen.append(exposure))
    if phase == "cross_review":
        st = gpt.load_state(w.cwd, w.did)
        st.update(finished={"ts": gpt.now(), "status": "ok", "outcome": "COMPLETE", "phase": "independent"},
                  independent={"reply_id": "r1", "score": 8, "sha256": sha(b"first reply")}, awaiting="done")
        gpt.save_state(w.cwd, st)
    ev = tmp_path / "ev.md"
    ev.write_text("e", encoding="utf-8")
    if phase is None:
        out, code = gpt_sup(w, evidence=ev)
    else:
        a = argparse.Namespace(cwd=str(w.cwd), dispatch_id=w.did, component=None, phase=phase, evidence_file=str(ev),
                               attach=[], context_file=None, inventory_file=None, inventory_inline=False,
                               ack_human=False, timeout_min=None, resend=False)
        cool_reset()
        out, code = gpt.cmd_supplement(a)
    assert out["outcome"] == "SENT", out
    assert seen[-1] is exposure and seen


def test_F9_check_web_supplement_skips_only_the_exposure_scan(tmp_path, monkeypatch):
    w = prod_world(tmp_path, monkeypatch)
    br, req = gpt_prod_state(w, monkeypatch)
    state = gpt.load_state(w.cwd, w.did)
    hard = []
    monkeypatch.setattr(direct_seat, "_hard_pause", lambda *a, **k: hard.append(1))
    scanned = []
    monkeypatch.setattr(direct_seat, "_exposed_in_text", lambda led, text: scanned.append(1) or [])
    direct_seat.check_web_supplement(w.cwd, w.run, state, {}, "m", exposure=False)
    assert hard == [1] and scanned == []
    direct_seat.check_web_supplement(w.cwd, w.run, state, {}, "m")
    assert hard == [1, 1] and scanned == [1]


def test_D1_presend_covers_login_challenge_handoff_but_not_post_click_results():
    # 真瀏覽器注入：handoff 只在開頁 gate 發出（早於輸入與送出）→ 可證明沒送出；點擊後的結果仍視同可能已送達。
    assert gpt._presend({"status": "handoff", "error": "challenge"})
    assert gpt._presend({"status": "handoff", "error": "login"})
    assert not gpt._presend({"status": "error", "error": "sent_message_not_confirmed", "conv_url": CONV})
    assert not gpt._presend({"status": "sent", "conv_url": CONV})
    assert not gpt._presend({"status": "error", "error": "timeout"})
