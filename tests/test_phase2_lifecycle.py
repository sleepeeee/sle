"""End-to-end fault-injection suite for the Web review-seat supplement lifecycle (Phase 2, T01-T16, L01).

Scope and method
- Real adapter entry points (`chatgpt_seat.cmd_supplement/cmd_collect`, `gemini_web_seat.cmd_supplement/cmd_collect`) run
  against a REAL Goal authority (`check_goal_ledger._ledger_lock` state file) and REAL CAS/transport staging in tmp_path.
- Only the transports are fakes: `chatgpt_seat.TRANSPORT` (bridge argv) and `gemini_web_seat._run_ego`.
- Owner state (the dispatch JSON a prior dispatch/collect would have left behind) is built by hand because the first
  dispatch needs git pushes and policy receipts that are out of scope; shapes are copied from `_send` and the self-checks.
- `check_goal_ledger._ledger` is patched to return the start row (full ledger validation needs a whole v2 run);
  `direct_seat.check_web_supplement` (the ledger and exposure checks) is patched out. Live consent stays enforced.
- T02, T10, T11, T15 call ledger functions directly (spec allows). `record-seat` CLI is NOT driven (needs a complete
  sle-seat-runtime artifact); its refusal predicates are asserted through `settle_dispatch` and the authority state.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing
import os
import stat
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import check_goal_ledger as ledger  # noqa: E402
import direct_seat  # noqa: E402
import chatgpt_seat as gpt  # noqa: E402
import gemini_web_seat as gem  # noqa: E402
import web_seat_core as core  # noqa: E402

CONV = "https://chatgpt.com/c/x"
GEM_CONV = "https://gemini.google.com/app/abcdef123456"


class Crash(BaseException):
    """Simulated process death: not caught by any `except Exception/OSError/ValueError` in the product."""


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fsha(path) -> str:
    return sha(Path(path).read_bytes())


def hx(c: str) -> str:
    return c * 40


# ---------------------------------------------------------------- world


class World:
    def __init__(self, tmp: Path, did: str, provider: str):
        self.tmp, self.did, self.provider = tmp, did, provider
        self.cwd = tmp / "proj"
        self.run = self.cwd / ".rsx" / "run" / "goal"
        self.policy = sha(b"policy")
        self.src = tmp / "src" / "evidence.md"

    def authority(self) -> dict:
        with ledger._ledger_lock(self.run, allow_closing=True) as authority:
            return json.loads(json.dumps(authority))

    def res(self, did: str | None = None) -> dict:
        return self.authority()["reservations"][did or self.did]

    def attempts(self) -> list[dict]:
        return self.res().get("supplements", [])

    def ledger_bytes(self) -> bytes:
        return (self.run / "ledger.jsonl").read_bytes()


def isolate_policy(tmp: Path, monkeypatch):
    # 這批只使用替身傳輸，兩個 Web 介面的即時授權都讀隔離政策。
    policy = tmp / "web-policy.json"
    policy.write_text('{"consent":{"web_transfer":"allow"},"council":{"dispatch":{"gemini_web":{"review":"split"}}}}',
                      encoding="utf-8")
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(policy))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)


def make_world(tmp: Path, monkeypatch, provider: str = "chatgpt-web", did: str = "review-aaaa0001") -> World:
    w = World(tmp, did, provider)
    w.run.mkdir(parents=True)
    isolate_policy(tmp, monkeypatch)
    start = {"event": "start", "event_id": "start-event", "ts": "2026-01-01T00:00:00+00:00", "run_id": "run-1",
             "evidence_store": "cas-v1", "policy_digest": w.policy}
    (w.run / "ledger.jsonl").write_bytes((json.dumps(start) + "\n").encode("utf-8"))
    monkeypatch.setattr(ledger, "_ledger", lambda run: [start])
    monkeypatch.setenv("SLE_WEB_COOLDOWN_DIR", str(tmp / "cool"))
    monkeypatch.setattr(direct_seat, "check_web_supplement", lambda *a, **k: None)
    w.src.parent.mkdir(parents=True)
    w.src.write_bytes("initial evidence".encode("utf-8"))
    with core.gateway_dispatch_context(str(w.run)):
        w.initial = core.capture_transport(did, "initial request body", {str(w.src.resolve()): fsha(w.src)}, provider)
        evidence = ledger._cas_capture(w.run, w.src, dispatch_id=did, parents=["start-event"])
        evidence["role"] = "evidence"
        packet = {"schema": "sle-evidence-packet/cas-v1", "dispatch_id": did, "objects": [evidence],
                  "manifest_sha256": ledger._v2_manifest_digest([evidence])}
        path = ledger._cas_packet_path(w.run, did)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(packet), encoding="utf-8")
        core.reserve_research_dispatch(did, provider, w.initial)
        core.settle_research_dispatch(did, "send_uncertain")  # what _send does before calling the provider
    return w


# ---------------------------------------------------------------- ChatGPT harness


class Bridge:
    """Fake chatgpt bridge: records exact bytes of --message/--attach at call time."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.sends: list[dict] = []
        self.q: dict[str, list] = {}
        self.on_send = None
        self.crash_on_send = False

    def queue(self, verb: str, *results: dict) -> None:
        self.q.setdefault(verb, []).extend(results)

    @staticmethod
    def _paths(argv: list[str]) -> tuple[str, list[str]]:
        message = argv[argv.index("--message") + 1]
        attach = []
        if "--attach" in argv:
            i = argv.index("--attach") + 1
            while i < len(argv) and not argv[i].startswith("--"):
                attach.append(argv[i])
                i += 1
        return message, attach

    def __call__(self, argv, cwd, timeout):
        self.calls.append(list(argv))
        verb = argv[0]
        if verb == "send":
            message, attach = self._paths(argv)
            if self.on_send:
                self.on_send(message, attach)
            self.sends.append({"message_path": message, "attach_paths": attach,
                               "message": Path(message).read_bytes(),
                               "attach": [Path(p).read_bytes() for p in attach]})
            if self.crash_on_send:
                self.crash_on_send = False
                raise Crash("process died after the provider received the message")
            default = {"status": "sent", "conv_url": CONV}
        elif verb == "read":
            default = {"status": "pending"}
        else:
            default = {"status": "ok"}
        queue = self.q.get(verb)
        return queue.pop(0) if queue else default


def gpt_request(did: str) -> dict:
    ns = argparse.Namespace(command="review", dispatch_id=did, target_repo="o/r", head_sha=hx("a"), base_sha=hx("b"),
                            sle_repo="sleepeeee/sle", sle_sha=hx("c"), mission="m", task="t", stage="review", change="ch",
                            round=1, focus="f", authorized_repo=None, phase="independent", prior_id=None)
    return gpt.build_request(ns)


def gpt_world(tmp_path, monkeypatch, awaiting: str = "evidence", did: str = "review-aaaa0001"):
    w = make_world(tmp_path, monkeypatch, "chatgpt-web", did)
    br = Bridge()
    monkeypatch.setattr(gpt, "TRANSPORT", br)
    monkeypatch.setattr(gpt, "make_check_ref", lambda st: (lambda repo, s, p, ln=None: None))
    req = gpt_request(did)
    first = awaiting == "evidence"
    st = {"request": req, "topic": f"sle-{did}", "started": gpt.now(), "bridge_cwd": str(w.cwd), "session": "s",
          "policy_sha": None, "policy_run_id": None, "research_run": str(w.run), "resource_observation": None,
          "collected": ["r1"] if first else [],
          "replies": [{"reply_id": "r1", "sha256": sha(b"first reply"), "chars": 11, "saved": "", "supplement_id": None,
                      "attributable": True}] if first else [],
          "supplements": [], "send_uncertain": False, "expected_phase": "independent", "awaiting": awaiting,
          "finished": None, "final": None, "pending": None, "ack_pending": None,
          "last_need": {"outcome": "NEED_EVIDENCE", "dispatch_id": did} if first else None,
          "cross_used": False, "row_n": 0, "request_file": str(w.cwd / "req.md"),
          "deadline": time.time() + 3600, "send_state": "sent", "read_stats": gpt._zero_stats(), "continues": None,
          "successor": None, "prior_collected": [], "chain_bytes": None, "conv_url": CONV,
          "input_digests": {str(w.src.resolve()): fsha(w.src)}, "transport_evidence_objects": w.initial}
    gpt.create_state_exclusive(w.cwd, st)
    return w, br, req


def cool_reset() -> None:
    gpt._cool_file().unlink(missing_ok=True)


def gpt_sup(w: World, evidence: Path | None = None, attach: list[Path] | None = None, **kw):
    ev = evidence or (w.tmp / "ev.md")
    if evidence is None and not ev.exists():
        ev.write_text("supplemental evidence", encoding="utf-8")
    cool_reset()
    a = argparse.Namespace(cwd=str(w.cwd), dispatch_id=w.did, component=None, phase=None, evidence_file=str(ev),
                           attach=[str(p) for p in (attach or [])], context_file=None, inventory_file=None,
                           inventory_inline=False, ack_human=False, timeout_min=None, resend=False, **kw)
    return gpt.cmd_supplement(a)


def gpt_collect(w: World, br: Bridge, text: str | None = None, rid: str = "r2", read: dict | None = None, **kw):
    br.queue("read", read or {"status": "ok", "fresh": True, "reply_id": rid, "human_turns": [], "reply_text": text})
    cool_reset()
    args = dict(cwd=str(w.cwd), dispatch_id=w.did, wait_min=0, give_up=False, retry=False, replay=False,
                ack_human=False, resend=False)
    args.update(kw)
    return gpt.cmd_collect(argparse.Namespace(**args))


def gpt_reply(req: dict, **over) -> str:
    finding = {"title": "a.py 的邊界條件沒檢查", "severity": "Minor",
               "evidence": {"repo": "o/r", "sha": hx("a"), "path": "a.py", "lines": "1-2"}}
    r = {"protocol": gpt.PROTOCOL, "status": "COMPLETE",
         "reviewer": {"host": "chatgpt-web", "model": "GPT-X", "independence": "separate-conversation"},
         "contracts_read": [{"repo": "sleepeeee/sle", "sha": hx("c"), "path": "AGENTS.md"}],
         "coverage": {"checked": ["讀過 AGENTS.md 與 council.md"], "not_checked": [], "limitations": []},
         "evidence_requests": [],
         "report_markdown": "這是一份完整的審查報告，內容涵蓋契約、覆蓋範圍與各項發現的說明與建議，供主代理抽查；本報告引用的檔案與行號都已在固定快照核對過，限制與未覆蓋範圍另列於 coverage。",
         "score": 8, "verdict": None, "findings": [finding], "strategic_findings": []}
    r.update({k: req[k] for k in gpt.ECHO})
    r.update(over)
    return "```json\n" + json.dumps(r, ensure_ascii=False, indent=2) + "\n```"


def sid_of(w: World) -> str:
    return f"{w.did}-s1"


# ---------------------------------------------------------------- Gemini harness


class Ego:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.q: dict[str, list] = {}
        self.crash_on = None

    def queue(self, action: str, *results: dict) -> None:
        self.q.setdefault(action, []).extend(results)

    def __call__(self, action, **kw):
        self.calls.append((action, kw))
        if self.crash_on == action:
            self.crash_on = None
            raise Crash("process died after the browser pressed Enter")
        queue = self.q.get(action)
        if queue:
            return queue.pop(0)
        return {"status": "sent", "conv_url": GEM_CONV, "model": "Gemini X", "taskspace_id": "ts", "page": "p1"} \
            if action == "supplement" else {"status": "pending"}

    def sent(self, action: str = "supplement") -> list[dict]:
        return [kw for act, kw in self.calls if act == action]


def gem_world(tmp_path, monkeypatch, did: str = "gemini-aaaa0001"):
    w = make_world(tmp_path, monkeypatch, "gemini-web", did)
    ego = Ego()
    monkeypatch.setattr(gem, "_run_ego", ego)
    identity = {"dispatch_id": did, "command": "review", "target_repo": "o/r", "head_sha": hx("a"), "base_sha": None,
                "contract_repo": "sleepeeee/sle", "contract_sha": hx("c"), "stage": "review", "change": "ch", "round": 1,
                "phase": "independent", "authorized_repos": []}
    state = {"provider": gem.SEAT, "request": identity, "input_digests": {str(w.src.resolve()): fsha(w.src)},
             "started": gem.now(), "bridge_cwd": str(w.cwd), "session": "", "policy_sha": None, "policy_run_id": None,
             "research_run": str(w.run), "resource_observation": None, "expected_phase": "independent",
             "collected": [], "replies": [], "supplements": [], "send_uncertain": False, "awaiting": "evidence",
             "finished": None, "final": {"outcome": "NEED_EVIDENCE", "dispatch_id": did, "supplement_id": None},
             "pending": None, "ack_pending": None, "last_need": [{"need": "more"}], "cross_used": False, "row_n": 0,
             "deadline": time.time() + 3600, "send_state": "sent", "read_stats": gpt._zero_stats(),
             "log_pending": None, "request_file": str(w.cwd / "req.md"), "request_sha256": sha(b"x"),
             "transport_evidence_objects": w.initial, "reply_hashes": [], "warnings": [], "model": None,
             "taskspace_id": "ts", "conv_url": GEM_CONV, "page_label": "p1", "supplement_rounds": 0,
             "supplement_id": None}
    core.create_state(w.cwd, state, gem.SeatError, expected_seat=gem.SEAT)
    return w, ego


def gem_sup(w: World, evidence: Path | None = None, **kw):
    ev = evidence or (w.tmp / "ev.md")
    if evidence is None and not ev.exists():
        ev.write_text("supplemental evidence", encoding="utf-8")
    a = argparse.Namespace(cwd=str(w.cwd), dispatch_id=w.did, evidence_file=str(ev), attach=None, context_file=None,
                           inventory_file=None, timeout_min=None, phase=None, **kw)
    return gem.cmd_supplement(a)


def gem_payload(state: dict) -> bytes:
    """Bytes the CAS pinned for the latest supplement request (what the provider must have been sent)."""
    sup = state["supplements"][-1]
    request = next(r for r in sup["transport_evidence_objects"] if r["source_path"].endswith("/" + sup["supplement_id"]))
    return Path(request["object_path"]).read_bytes()


# ---------------------------------------------------------------- ledger-level helpers


def reserve(w: World, eid: str, body: bytes = b"body", did: str | None = None) -> dict:
    did = did or w.did
    return ledger.extend_dispatch_reservation(
        w.run, dispatch_id=did, effect_id=eid, effect_sha256=sha(body),
        ledger_sha256=ledger._sha(w.run / "ledger.jsonl"), policy_digest=w.policy,
        packet_sha256=sha(b"packet:" + eid.encode() + body),
        expected_previous_packet_sha256=w.res(did)["packet_sha256"])


def append_event(w: World, event: str, **kw) -> None:
    with ledger._ledger_lock(w.run) as _authority:
        ledger._append_unlocked(w.run, {"event": event, "ts": "2026-01-01T00:00:00+00:00", **kw})


def receipt(eid: str, text: bytes = b"reply") -> dict:
    return {"supplement_id": eid, "reply_sha256": sha(text), "provider": "chatgpt-web"}


# ================================================================ T01


def test_T01_replay_after_uncertain_send_invokes_provider_once(tmp_path, monkeypatch):
    w, br, _ = gpt_world(tmp_path, monkeypatch)
    before = w.ledger_bytes()
    br.queue("send", {"status": "error", "error": "bridge_timeout"})  # not provably pre-send => uncertain
    out, code = gpt_sup(w)
    assert (out["outcome"], code, out.get("send_unconfirmed")) == ("SENT", 0, True)
    assert len(br.sends) == 1
    assert [a["state"] for a in w.attempts()] == ["send_uncertain"]
    for replay in (gpt_sup, _gpt_resend, _gpt_resend):
        out, code = replay(w)
        assert out["outcome"] == "SENT" and out.get("send_unconfirmed") and code == 0, out
    assert len(br.sends) == 1, "replay and --resend must never reach the provider again"
    st = gpt.load_state(w.cwd, w.did)
    assert st["pending"]["send"] == "uncertain" and st["send_uncertain"] is True
    assert [a["state"] for a in w.attempts()] == ["send_uncertain"] and w.attempts()[0]["attempt"] == 1
    assert w.ledger_bytes() == before


def _gpt_resend(w: World):
    cool_reset()
    a = argparse.Namespace(cwd=str(w.cwd), dispatch_id=w.did, component=None, phase=None,
                           evidence_file=str(w.tmp / "ev.md"), attach=[], context_file=None, inventory_file=None,
                           inventory_inline=False, ack_human=False, timeout_min=None, resend=True)
    return gpt.cmd_supplement(a)


def test_T01b_gemini_replay_after_uncertain_send_invokes_provider_once(tmp_path, monkeypatch):
    w, ego = gem_world(tmp_path, monkeypatch)
    ego.queue("supplement", {"status": "error", "error": "ego_timeout"})
    out, code = gem_sup(w)
    assert (out["outcome"], code, out.get("send_unconfirmed")) == ("SENT", 0, True)
    with pytest.raises(gem.SeatError):  # awaiting a reply now; the second call must not send either
        gem_sup(w)
    assert len(ego.sent()) == 1
    assert [a["state"] for a in w.attempts()] == ["send_uncertain"]


# ================================================================ T02


def _race_worker(run: str, did: str, eid: str, attempt: int, barrier, queue) -> None:
    sys.path.insert(0, str(SCRIPTS))
    import check_goal_ledger as L
    barrier.wait(timeout=60)
    try:
        L.claim_supplement_send(Path(run), dispatch_id=did, effect_id=eid, attempt=attempt)
        queue.put("won")
    except ValueError:
        queue.put("lost")
    except BaseException as exc:  # pragma: no cover - reported through the assert below
        queue.put(f"error:{exc!r}")


def test_T02_two_processes_race_claim_exactly_one_wins(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    effect = reserve(w, "sup-race")
    assert effect["authorization"] == "RESERVED"
    ctx = multiprocessing.get_context("spawn")
    barrier, queue = ctx.Barrier(3), ctx.Queue()
    procs = [ctx.Process(target=_race_worker, args=(str(w.run), w.did, "sup-race", 1, barrier, queue)) for _ in range(3)]
    for p in procs:
        p.start()
    results = sorted(queue.get(timeout=90) for _ in procs)
    for p in procs:
        p.join(timeout=30)
    assert results == ["lost", "lost", "won"], results
    assert [a["state"] for a in w.attempts()] == ["send_claimed"]


# ================================================================ T03 / T04


def _crash_once(monkeypatch, owner, name: str) -> None:
    real, fired = getattr(owner, name), []

    def wrapper(*a, **k):
        if not fired:
            fired.append(1)
            raise Crash(name)
        return real(*a, **k)
    monkeypatch.setattr(owner, name, wrapper)


def test_T03_crash_after_owner_intent_before_authority_reservation(tmp_path, monkeypatch):
    w, br, _ = gpt_world(tmp_path, monkeypatch)
    before = w.ledger_bytes()
    _crash_once(monkeypatch, core, "reserve_research_supplement")
    with pytest.raises(Crash):
        gpt_sup(w)
    st = gpt.load_state(w.cwd, w.did)
    assert st["pending"]["send"] == "intent" and len(st["supplements"]) == 1
    assert w.attempts() == [] and br.sends == []
    out, code = gpt_sup(w)  # restart: authority proves nothing was sent
    assert (out["outcome"], code) == ("SENT", 0) and not out.get("send_unconfirmed")
    assert len(br.sends) == 1
    st = gpt.load_state(w.cwd, w.did)
    assert len(st["supplements"]) == 1 and st["supplements"][0]["send"] == "sent"
    assert [(a["attempt"], a["state"]) for a in w.attempts()] == [(1, "send_claimed")]
    assert w.ledger_bytes() == before


def test_T04_crash_after_reservation_before_claim(tmp_path, monkeypatch):
    w, br, _ = gpt_world(tmp_path, monkeypatch)
    before = w.ledger_bytes()
    _crash_once(monkeypatch, core, "claim_research_supplement")
    with pytest.raises(Crash):
        gpt_sup(w)
    assert [a["state"] for a in w.attempts()] == ["reserved"] and br.sends == []
    out, code = gpt_sup(w)
    assert (out["outcome"], code) == ("SENT", 0)
    assert len(br.sends) == 1, "exactly one provider call across the crash and the restart"
    assert [(a["attempt"], a["state"]) for a in w.attempts()] == [(1, "not_sent"), (2, "send_claimed")]
    assert w.attempts()[0]["not_sent_reason"] == "restart_before_send_claim"
    assert w.ledger_bytes() == before


def test_T04b_gemini_crash_after_reservation_before_claim(tmp_path, monkeypatch):
    w, ego = gem_world(tmp_path, monkeypatch)
    _crash_once(monkeypatch, core, "claim_research_supplement")
    with pytest.raises(Crash):
        gem_sup(w)
    assert [a["state"] for a in w.attempts()] == ["reserved"] and ego.sent() == []
    out, code = gem_sup(w)
    assert (out["outcome"], code) == ("SENT", 0)
    assert len(ego.sent()) == 1
    assert [(a["attempt"], a["state"]) for a in w.attempts()] == [(1, "not_sent"), (2, "send_claimed")]


# ================================================================ T05


def test_T05_crash_after_claim_provider_called_owner_not_recorded(tmp_path, monkeypatch):
    w, br, req = gpt_world(tmp_path, monkeypatch)
    before = w.ledger_bytes()
    br.crash_on_send = True
    with pytest.raises(Crash):
        gpt_sup(w)
    assert len(br.sends) == 1
    assert gpt.load_state(w.cwd, w.did)["pending"]["send"] == "intent"
    assert [a["state"] for a in w.attempts()] == ["send_claimed"]
    out, code = gpt_sup(w)
    assert (out["outcome"], code, out.get("send_unconfirmed")) == ("SENT", 0, True)
    assert len(br.sends) == 1, "a claimed attempt must never be sent again"
    assert [a["state"] for a in w.attempts()] == ["send_claimed"], "authority stays open until a receipt"
    sid = sid_of(w)
    text = gpt_reply(req, supplement_id=sid)
    out, code = gpt_collect(w, br, text)
    assert out["outcome"] == "COMPLETE", out
    attempt = w.attempts()[0]
    st = gpt.load_state(w.cwd, w.did)
    assert attempt["state"] == "receipt_verified"
    assert attempt["receipt"]["supplement_id"] == sid
    assert attempt["receipt"]["reply_sha256"] == st["replies"][-1]["sha256"] == sha(text.encode("utf-8"))
    assert w.ledger_bytes() == before
    # closure: only a recorded (or finished_unrecorded) dispatch is terminal; receipt alone does not close it
    gen = ledger.begin_closing(w.run)
    with pytest.raises(ValueError, match="unsettled"):
        ledger._finish_closing(w.run, gen, sha(b"closure"))
    ledger.settle_dispatch(w.run, dispatch_id=w.did, state="recorded", receipt_sha256=sha(b"ledger-after-record"))
    assert w.attempts()[0]["state"] == "recorded"
    ledger._finish_closing(w.run, gen, sha(b"closure"))


def test_T05b_gemini_crash_after_provider_called_never_resends(tmp_path, monkeypatch):
    w, ego = gem_world(tmp_path, monkeypatch)
    ego.crash_on = "supplement"
    with pytest.raises(Crash):
        gem_sup(w)
    out, code = gem_sup(w)
    assert (out["outcome"], code, out.get("send_unconfirmed")) == ("SENT", 0, True)
    assert len(ego.calls) == 1, "the crashed call is the only provider invocation"
    assert [a["state"] for a in w.attempts()] == ["send_claimed"]


# ================================================================ T06


def test_T06_proven_not_sent_http429_then_retry_same_bytes(tmp_path, monkeypatch):
    w, br, _ = gpt_world(tmp_path, monkeypatch)
    br.queue("send", {"status": "error", "error": "http_429"})
    out, code = gpt_sup(w)
    assert out["outcome"] == "RETRY_LATER" and code == 3, out
    assert [(a["attempt"], a["state"]) for a in w.attempts()] == [(1, "not_sent")]
    st = gpt.load_state(w.cwd, w.did)
    assert st["supplements"] == [] and st["pending"] is None and st["awaiting"] == "evidence"
    # a different payload under the same supplement id is rejected, provider untouched
    other = w.tmp / "other.md"
    other.write_text("different bytes", encoding="utf-8")
    out, code = gpt_sup(w, evidence=other)
    assert out["outcome"] == "UNAVAILABLE" and "different bytes" in out["reason"], out
    assert len(br.sends) == 1 and [a["state"] for a in w.attempts()] == ["not_sent"]
    # same bytes: attempt 2, attempt 1 remains recorded as not_sent
    out, code = gpt_sup(w)
    assert (out["outcome"], code) == ("SENT", 0)
    assert [(a["attempt"], a["state"]) for a in w.attempts()] == [(1, "not_sent"), (2, "send_claimed")]
    assert len(br.sends) == 2 and br.sends[0]["message"] == br.sends[1]["message"]
    assert br.sends[0]["attach"] == br.sends[1]["attach"]


def test_T06b_selector_missing_is_proven_not_sent(tmp_path, monkeypatch):
    w, br, _ = gpt_world(tmp_path, monkeypatch)
    br.queue("send", {"status": "selector_missing"})
    out, code = gpt_sup(w)
    assert out["outcome"] == "UNAVAILABLE" and code == 3, out
    assert [(a["attempt"], a["state"]) for a in w.attempts()] == [(1, "not_sent")]
    assert len(br.sends) == 1
    # the first reply was observed, every attempt is terminal: the dispatch settles instead of staying open
    assert w.res()["state"] == "finished_unrecorded"


# ================================================================ T07


def test_T07_rollback_crash_between_authority_not_sent_and_owner_restore(tmp_path, monkeypatch):
    w, br, _ = gpt_world(tmp_path, monkeypatch)
    real, fired = core.mark_research_supplement, []

    def mark_then_die(state, effect, outcome, **kw):
        real(state, effect, outcome, **kw)
        if outcome == "not_sent" and not fired:
            fired.append(1)
            raise Crash("died after authority not_sent, before owner restore")
    monkeypatch.setattr(core, "mark_research_supplement", mark_then_die)
    br.queue("send", {"status": "error", "error": "http_429"})
    with pytest.raises(Crash):
        gpt_sup(w)
    assert [a["state"] for a in w.attempts()] == ["not_sent"]
    st = gpt.load_state(w.cwd, w.did)
    assert st["pending"]["send"] == "intent", "owner never restored"
    out, code = gpt_sup(w)
    assert (out["outcome"], code) == ("SENT", 0)
    assert [(a["attempt"], a["state"]) for a in w.attempts()] == [(1, "not_sent"), (2, "send_claimed")]
    assert len(br.sends) == 2 and len([a for a in w.attempts() if a["state"] != "not_sent"]) == 1
    st = gpt.load_state(w.cwd, w.did)
    assert len(st["supplements"]) == 1 and st["supplements"][0]["send"] == "sent"


# ================================================================ T08


def _mutate(path) -> None:
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    Path(path).write_bytes(b"MUTATED " + Path(path).read_bytes())


def test_T08a_source_mutated_after_capture_is_caught_before_send(tmp_path, monkeypatch):
    w, br, _ = gpt_world(tmp_path, monkeypatch)
    attach = w.tmp / "attach.md"
    attach.write_bytes(b"attachment v1")
    real = core.capture_transport

    def capture_then_mutate(did, payload, digests, provider, payload_id="request"):
        out = real(did, payload, digests, provider, payload_id)
        if payload_id != "request":
            attach.write_bytes(b"attachment v2")
        return out
    monkeypatch.setattr(core, "capture_transport", capture_then_mutate)
    out, code = gpt_sup(w, attach=[attach])
    assert out["outcome"] == "UNAVAILABLE" and "evidence_changed_before_send" in out["reason"], out
    assert br.sends == []
    assert [a["state"] for a in w.attempts()] == ["not_sent"]


def test_T08b_provider_receives_staged_cas_bytes_after_source_mutation(tmp_path, monkeypatch):
    w, br, _ = gpt_world(tmp_path, monkeypatch)
    attach = w.tmp / "attach.md"
    attach.write_bytes(b"attachment v1")
    original = attach.read_bytes()
    ev = w.tmp / "ev.md"
    ev.write_text("supplemental evidence", encoding="utf-8")

    def mutate_sources(message_path, attach_paths):  # after staging, while the bridge runs
        attach.write_bytes(b"attachment v2 mutated")
        ev.write_bytes(b"evidence mutated")
        (w.cwd / ".rsx" / "run" / "council" / "web" / f"{w.did}.supplement1.md").write_bytes(b"msg file mutated")
    br.on_send = mutate_sources
    out, code = gpt_sup(w, evidence=ev, attach=[attach])
    assert (out["outcome"], code) == ("SENT", 0) and not out.get("transport_integrity_failed"), out
    st = gpt.load_state(w.cwd, w.did)
    objects = st["supplements"][0]["transport_evidence_objects"]
    request = next(o for o in objects if o["source_path"].endswith("/" + sid_of(w)))
    sent = br.sends[0]
    assert sha(sent["message"]) == request["sha256"] == fsha(request["object_path"])
    assert sent["attach"] == [original] and sha(sent["attach"][0]) == next(
        o["sha256"] for o in objects if o["source_path"] == str(attach.resolve()))
    assert Path(sent["message_path"]) != Path(w.cwd / ".rsx" / "run" / "council" / "web" / f"{w.did}.supplement1.md")
    assert Path(sent["attach_paths"][0]).resolve() != attach.resolve(), "the bridge must not read the mutable source"


def test_T08c_staged_file_mutated_during_send_is_detected_and_blocks_record(tmp_path, monkeypatch):
    w, br, req = gpt_world(tmp_path, monkeypatch)
    attach = w.tmp / "attach.md"
    attach.write_bytes(b"attachment v1")
    br.on_send = lambda message_path, attach_paths: _mutate(attach_paths[0])
    out, code = gpt_sup(w, attach=[attach])
    assert (out["outcome"], code) == ("SENT", 0)
    assert out.get("transport_integrity_failed") is True and out.get("send_unconfirmed") is True, out
    attempt = w.attempts()[0]
    assert attempt["state"] == "send_uncertain" and attempt["transport_integrity"] == "failed"
    with pytest.raises(ValueError):  # uncertain and failed integrity
        ledger.settle_dispatch(w.run, dispatch_id=w.did, state="recorded", receipt_sha256=sha(b"r"))
    out, code = gpt_collect(w, br, gpt_reply(req, supplement_id=sid_of(w)))
    assert out["outcome"] == "COMPLETE"
    assert w.attempts()[0]["state"] == "receipt_verified"
    with pytest.raises(ValueError, match="transport integrity"):
        ledger.settle_dispatch(w.run, dispatch_id=w.did, state="recorded", receipt_sha256=sha(b"r"))
    assert w.res()["state"] == "send_uncertain"


# ================================================================ T09


@pytest.mark.parametrize("variant", ["stale_prior_generation_reply", "missing_supplement_id", "wrong_supplement_id"])
def test_T09_no_receipt_without_the_matching_supplement_echo(tmp_path, monkeypatch, variant):
    w, br, req = gpt_world(tmp_path, monkeypatch)
    out, code = gpt_sup(w)
    assert (out["outcome"], code) == ("SENT", 0)
    assert w.attempts()[0]["state"] == "send_claimed"
    if variant == "stale_prior_generation_reply":
        out, _ = gpt_collect(w, br, gpt_reply(req), rid="r1")  # the reply collected before the supplement, re-read late
        assert out["outcome"] == "PENDING", out
    elif variant == "missing_supplement_id":
        out, _ = gpt_collect(w, br, gpt_reply(req))
        # transport identity of this generation is missing: unqualified audit record, reconciliation stays open
        assert out["outcome"] == "PENDING" and "supplement_id_not_echoed" in json.dumps(out), out
    else:
        out, _ = gpt_collect(w, br, gpt_reply(req, supplement_id="review-aaaa0001-s9"))
        assert out["outcome"] == "PENDING" and "supplement_generation_mismatch" in json.dumps(out), out
    attempt = w.attempts()[0]
    assert attempt["state"] == "send_claimed" and "receipt" not in attempt
    assert w.res()["state"] == "send_uncertain", "an unreceipted supplement keeps the dispatch open"
    with pytest.raises(ValueError):
        ledger.settle_dispatch(w.run, dispatch_id=w.did, state="recorded", receipt_sha256=sha(b"r"))


# ================================================================ T10


def test_T10a_closing_fences_new_claims_and_reservations(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    reserve(w, "sup-1")
    gen = ledger.begin_closing(w.run)
    with pytest.raises(OSError, match="fenced"):
        ledger.claim_supplement_send(w.run, dispatch_id=w.did, effect_id="sup-1", attempt=1)
    with pytest.raises(OSError, match="fenced"):
        reserve(w, "sup-2")
    with pytest.raises(OSError, match="fenced"):
        ledger.reserve_dispatch(w.run, dispatch_id="other-dispatch", ledger_sha256=ledger._sha(w.run / "ledger.jsonl"),
                                policy_digest=w.policy, packet_sha256=sha(b"p"))
    assert [a["state"] for a in w.attempts()] == ["reserved"]
    with pytest.raises(ValueError, match="unsettled"):
        ledger._finish_closing(w.run, gen, sha(b"closure"))
    # settlement paths stay open while CLOSING so the owner can drain
    ledger.mark_supplement(w.run, dispatch_id=w.did, effect_id="sup-1", attempt=1, outcome="not_sent")
    ledger.settle_dispatch(w.run, dispatch_id=w.did, state="not_sent")
    ledger._finish_closing(w.run, gen, sha(b"closure"))
    assert w.authority()["lifecycle"] == "CLOSED_INCOMPLETE"


def test_T10b_claimed_attempt_blocks_closure_until_receipt_and_settlement(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    reserve(w, "sup-1")
    ledger.claim_supplement_send(w.run, dispatch_id=w.did, effect_id="sup-1", attempt=1)
    gen = ledger.begin_closing(w.run)
    with pytest.raises(ValueError, match="unsettled"):
        ledger._finish_closing(w.run, gen, sha(b"closure"))
    ledger.mark_supplement(w.run, dispatch_id=w.did, effect_id="sup-1", attempt=1, outcome="send_uncertain")
    with pytest.raises(ValueError, match="unsettled"):
        ledger._finish_closing(w.run, gen, sha(b"closure"))
    with pytest.raises(ValueError):
        ledger.settle_dispatch(w.run, dispatch_id=w.did, state="not_sent")
    ledger.mark_supplement(w.run, dispatch_id=w.did, effect_id="sup-1", attempt=1, outcome="receipt_verified",
                           receipt=receipt("sup-1"))
    with pytest.raises(ValueError, match="unsettled"):  # the dispatch itself is still non-terminal
        ledger._finish_closing(w.run, gen, sha(b"closure"))
    ledger.settle_dispatch(w.run, dispatch_id=w.did, state="recorded", receipt_sha256=sha(b"r"))
    resumed = ledger.begin_closing(w.run, resume=True)
    assert resumed == gen + 1
    with pytest.raises(ValueError, match="stale"):
        ledger._finish_closing(w.run, gen, sha(b"closure"))
    ledger._finish_closing(w.run, resumed, sha(b"closure"))


# ================================================================ T11


def _two_seats(w: World) -> str:
    b = "seat-b-0001"
    ledger.reserve_dispatch(w.run, dispatch_id=b, ledger_sha256=ledger._sha(w.run / "ledger.jsonl"),
                            policy_digest=w.policy, packet_sha256=sha(b"packet-b"))
    with ledger._ledger_lock(w.run) as authority:  # seat A record-seat style append
        ledger._append_unlocked(w.run, {"event": "direct-seat", "ts": "2026-01-01T00:00:00+00:00", "dispatch_id": w.did})
        authority["reservations"][w.did].update(state="recorded")
    return b


def test_T11_parallel_seats_direct_seat_append_allowed_then_freeze_invalidates(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    b = _two_seats(w)
    assert ledger._ledger_prefix_ok(w.run, w.res(b))
    effect = reserve(w, "sup-b", did=b)
    assert effect["authorization"] == "RESERVED"
    append_event(w, "freeze")
    assert not ledger._ledger_prefix_ok(w.run, w.res(b)), "a qualification-changing append invalidates seat B"
    with pytest.raises(ValueError, match="matching unsettled"):
        reserve(w, "sup-b2", did=b)
    with pytest.raises(ValueError, match="changed qualification"):
        ledger.reserve_dispatch(w.run, dispatch_id=b, ledger_sha256=ledger._sha(w.run / "ledger.jsonl"),
                                policy_digest=w.policy, packet_sha256=sha(b"packet-b"))


def test_T11b_claim_after_freeze_is_refused(tmp_path, monkeypatch):
    """A reservation invalidated by a freeze must not still hand out a send token."""
    w = make_world(tmp_path, monkeypatch)
    b = _two_seats(w)
    reserve(w, "sup-b", did=b)
    append_event(w, "freeze")
    with pytest.raises((ValueError, OSError)):
        ledger.claim_supplement_send(w.run, dispatch_id=b, effect_id="sup-b", attempt=1)


# ================================================================ T12 / T13


def test_T12_gemini_js_has_no_second_send_click_after_enter():
    """A research dispatch (no `click_fallback`) answers send_unconfirmed before any further click or key press; the one
    send-button click left in the script is the non-research d21f3b9 fallback (behaviour: test_phase2_batch4)."""
    js = gem._EGO_JS
    after = js.split('await page.press(box, "Enter");', 1)[1].split('emit({status:"sent"', 1)[0]
    code = "\n".join(line for line in after.splitlines() if not line.strip().startswith("//"))
    guard = 'if (!p.click_fallback) { emit({status:"error",error:"send_unconfirmed"'
    assert guard in code and code.index(guard) < code.index(".click("), "the research answer comes before any second submit"
    assert not any(token in code for token in ("press(", "keyboard", "Enter")), "no second key press after Enter"
    clicks = [line for line in js.splitlines() if "page.click(" in line]
    assert len(clicks) == 2 and "新對話" in clicks[0] and "傳送訊息" in clicks[1], clicks
    assert js.count('press(box, "Enter")') == 1


def test_T12b_gemini_send_unconfirmed_is_sent_uncertain_not_unavailable(tmp_path, monkeypatch):
    w, ego = gem_world(tmp_path, monkeypatch)
    ego.queue("supplement", {"status": "error", "error": "send_unconfirmed"})
    out, code = gem_sup(w)
    assert (out["outcome"], code, out.get("send_unconfirmed")) == ("SENT", 0, True), out
    assert [a["state"] for a in w.attempts()] == ["send_uncertain"]
    assert w.attempts()[0]["uncertain_reason"] == "send_unconfirmed"
    state = gem._load(w.cwd, w.did)
    sent = ego.sent()
    assert len(sent) == 1 and sent[0]["prompt"].encode("utf-8") == gem_payload(state)
    assert sent[0]["supplement_id"] == f"{w.did}-s1"


def test_T13_gemini_recovery_replay_after_supplement_sent_requires_current_collect(tmp_path, monkeypatch):
    w, ego = gem_world(tmp_path, monkeypatch)
    out, code = gem_sup(w)
    assert (out["outcome"], code) == ("SENT", 0)
    args = argparse.Namespace(cwd=str(w.cwd), dispatch_id=w.did, recovery_action_id="a" * 64,
                              recovery_action_payload_digest="b" * 64, replay=True, give_up=False, wait_min=0)
    out, code = gem.cmd_collect(args)
    assert out["outcome"] == "UNKNOWN" and out["reason"] == "collect_required_current_generation" and code == 3, out
    assert len(ego.calls) == 1, "recovery replay never touches the browser"


# ================================================================ T14


def test_T14a_same_bytes_two_paths_distinct_provenance_and_same_basename_does_not_collide(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    data_x, data_y = b"shared bytes", b"other bytes"
    p1, p2, p3 = (tmp_path / d / "x.md" for d in ("d1", "d2", "d3"))
    for p, data in ((p1, data_x), (p2, data_x), (p3, data_y)):
        p.parent.mkdir()
        p.write_bytes(data)
    with core.gateway_dispatch_context(str(w.run)):
        objs = core.capture_transport(w.did, "twin request", {str(p.resolve()): fsha(p) for p in (p1, p2, p3)},
                                      "chatgpt-web", "sup-twin")
        state = {"research_run": str(w.run), "request": {"dispatch_id": w.did},
                 "transport_evidence_objects": w.initial, "supplements": []}
        packet = core._supplement_packet(w.run, state, "chatgpt-web", "sup-twin", objs)
        manifest = packet["evidence_manifest"]
        assert {str(p1.resolve()), str(p2.resolve()), str(p3.resolve())} <= set(manifest)
        assert manifest[str(p1.resolve())] == manifest[str(p2.resolve())] == sha(data_x)
        assert manifest[str(p3.resolve())] == sha(data_y) != manifest[str(p1.resolve())]
        assert objs[1]["object_path"] == objs[2]["object_path"], "CAS stores identical bytes once"
        staged = core.stage_transport(w.did, objs, "sup-twin-a1")
    paths = [staged[str(p.resolve())] for p in (p1, p2, p3)]
    assert len(set(paths)) == 3, "equal basenames must not collide when staged"
    assert [Path(p).read_bytes() for p in paths] == [data_x, data_x, data_y]


def test_T14b_end_to_end_two_attachments_same_basename_reach_provider_intact(tmp_path, monkeypatch):
    w, br, _ = gpt_world(tmp_path, monkeypatch)
    a1, a2 = tmp_path / "da" / "same.md", tmp_path / "db" / "same.md"
    for p, data in ((a1, b"AAAA"), (a2, b"BBBB")):
        p.parent.mkdir()
        p.write_bytes(data)
    out, code = gpt_sup(w, attach=[a1, a2])
    assert (out["outcome"], code) == ("SENT", 0), out
    sent = br.sends[0]
    assert sent["attach"] == [b"AAAA", b"BBBB"] and len(set(sent["attach_paths"])) == 2
    st = gpt.load_state(w.cwd, w.did)
    packet = core._supplement_packet(w.run, {**st, "supplements": []}, "chatgpt-web", sid_of(w),
                                     st["supplements"][0]["transport_evidence_objects"])
    assert {str(a1.resolve()): sha(b"AAAA"), str(a2.resolve()): sha(b"BBBB")}.items() <= packet["evidence_manifest"].items()


# ================================================================ T15


def test_T15_recorded_requires_receipt_and_no_uncertain_attempt(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    reserve(w, "sup-1")
    ledger.claim_supplement_send(w.run, dispatch_id=w.did, effect_id="sup-1", attempt=1)
    for state in ("recorded", "finished_unrecorded"):
        with pytest.raises(ValueError, match="requires the owner-observed receipt"):
            ledger.settle_dispatch(w.run, dispatch_id=w.did, state=state)
        with pytest.raises(ValueError, match="uncertain without a receipt"):  # claimed
            ledger.settle_dispatch(w.run, dispatch_id=w.did, state=state, receipt_sha256=sha(b"r"))
    ledger.mark_supplement(w.run, dispatch_id=w.did, effect_id="sup-1", attempt=1, outcome="send_uncertain")
    for state in ("recorded", "finished_unrecorded"):
        with pytest.raises(ValueError, match="uncertain without a receipt"):
            ledger.settle_dispatch(w.run, dispatch_id=w.did, state=state, receipt_sha256=sha(b"r"))
    with pytest.raises(ValueError, match="uncertain or was received"):
        ledger.settle_dispatch(w.run, dispatch_id=w.did, state="not_sent")
    with pytest.raises(ValueError, match="receipt must bind this supplement id"):
        ledger.mark_supplement(w.run, dispatch_id=w.did, effect_id="sup-1", attempt=1, outcome="receipt_verified",
                               receipt=receipt("some-other-id"))
    assert w.res()["state"] == "send_uncertain"
    ledger.mark_supplement(w.run, dispatch_id=w.did, effect_id="sup-1", attempt=1, outcome="receipt_verified",
                           receipt=receipt("sup-1"))
    ledger.flag_transport_integrity(w.run, dispatch_id=w.did)
    with pytest.raises(ValueError, match="transport integrity"):
        ledger.settle_dispatch(w.run, dispatch_id=w.did, state="recorded", receipt_sha256=sha(b"r"))
    assert ledger.settle_dispatch(w.run, dispatch_id=w.did, state="finished_unrecorded",
                                  receipt_sha256=sha(b"r"))["state"] == "finished_unrecorded"


def test_T15b_recorded_succeeds_with_receipt_and_marks_effect_recorded(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    reserve(w, "sup-1")
    ledger.claim_supplement_send(w.run, dispatch_id=w.did, effect_id="sup-1", attempt=1)
    ledger.mark_supplement(w.run, dispatch_id=w.did, effect_id="sup-1", attempt=1, outcome="receipt_verified",
                           receipt=receipt("sup-1"))
    ledger.settle_dispatch(w.run, dispatch_id=w.did, state="recorded", receipt_sha256=sha(b"r"))
    assert (w.res()["state"], w.attempts()[0]["state"]) == ("recorded", "recorded")


# ================================================================ T16


@pytest.mark.parametrize("lifecycle", ["CLOSING", "HARD_PAUSE"])
@pytest.mark.parametrize("provider", ["chatgpt", "gemini"])
def test_T16_fenced_authority_never_reaches_provider(tmp_path, monkeypatch, provider, lifecycle):
    if provider == "chatgpt":
        w, br, _ = gpt_world(tmp_path, monkeypatch)
        invoke, calls = (lambda: gpt_sup(w)), (lambda: br.sends)
        owner = lambda: gpt.load_state(w.cwd, w.did)
    else:
        w, ego = gem_world(tmp_path, monkeypatch)
        invoke, calls = (lambda: gem_sup(w)), (lambda: ego.calls)
        owner = lambda: gem._load(w.cwd, w.did)
    if lifecycle == "CLOSING":
        ledger.begin_closing(w.run)
    else:
        with ledger._ledger_lock(w.run) as authority:
            authority["lifecycle"] = "HARD_PAUSE"
    before = w.ledger_bytes()
    out, code = invoke()
    assert out["outcome"] == "UNAVAILABLE" and code == 3 and "goal_supplement_reservation_failed" in out["reason"], out
    assert "fenced" in out["reason"]
    assert calls() == [], "the provider must never be invoked under a fenced authority"
    assert w.attempts() == []
    st = owner()
    assert st["supplements"] == [] and st["awaiting"] == "evidence" and st.get("pending") is None
    assert w.ledger_bytes() == before and w.authority()["lifecycle"] == lifecycle


# ================================================================ L01


def test_L01_invalid_after_observed_reply_settles_finished_unrecorded_and_closure_allowed(tmp_path, monkeypatch):
    w, br, req = gpt_world(tmp_path, monkeypatch, awaiting="reply")
    # this dispatch's own reply (right dispatch_id) that fails validation is provably attributable
    out, code = gpt_collect(w, br, gpt_reply(req, score="not-a-score"), rid="r1")
    assert out["outcome"] == "INVALID" and code == 3, out
    res = w.res()
    assert res["state"] == "finished_unrecorded"
    st = gpt.load_state(w.cwd, w.did)
    assert res["receipt_sha256"] == st["replies"][-1]["sha256"]
    gen = ledger.begin_closing(w.run)
    ledger._finish_closing(w.run, gen, sha(b"closure"))
    assert w.authority()["lifecycle"] == "CLOSED_INCOMPLETE"


def test_L01b_give_up_without_any_reply_leaves_reservation_open(tmp_path, monkeypatch):
    w, br, _ = gpt_world(tmp_path, monkeypatch, awaiting="reply")
    out, code = gpt.cmd_collect(argparse.Namespace(cwd=str(w.cwd), dispatch_id=w.did, wait_min=0, give_up=True,
                                                   retry=False, replay=False, ack_human=False, resend=False))
    assert out["outcome"] == "INCOMPLETE" and code == 3, out
    assert w.res()["state"] == "send_uncertain", "no observed reply => no evidence the provider was ever reached"
    gen = ledger.begin_closing(w.run)
    with pytest.raises(ValueError, match="unsettled"):
        ledger._finish_closing(w.run, gen, sha(b"closure"))
