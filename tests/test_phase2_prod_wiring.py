"""Phase 2 round-4A regressions in the UNPATCHED production-wired world (see tests/_world.py).

Every test builds the real chain (policy lock, admission, v2 `start`, `direct_seat web-dispatch`, `web_seat.main`, the
real chatgpt/gemini providers, real Goal authority, CAS, from-log and record-seat). Fakes: bridge, ego browser, git push.
Numbered items refer to the round-4A review findings.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _world import (REAL_RUN_EGO, Out, World, direct_seat, gem, gem_collect, gem_reply, gem_supplement, gpt,  # noqa: E402
                    gpt_collect, gpt_give_up, gpt_reply, gpt_supplement, hx, ledger)
import web_seat  # noqa: E402


@pytest.fixture
def w(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def add_pause(w: World, name: str = "log.codex.jsonl") -> None:
    row = {"ts": "2099-01-01T00:00:00+00:00", "status": "pause", "command": "review", "arm": "codex",
           "policy_run_id": w.run_id}
    with (w.council / name).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row) + "\n")


def provider_calls(w: World) -> int:
    return len(w.bridge.sends) + len(w.ego.sent())


def need_evidence_gpt(w, did):
    req = gpt.load_state(w.cwd, did)["request"]
    out, _ = gpt_collect(w, did, gpt_reply(req, "NEED_EVIDENCE"), rid="rn-" + did)
    assert out["outcome"] == "NEED_EVIDENCE", out
    return req


def need_evidence_gem(w, did):
    out, _ = gem_collect(w, did, gem_reply(gem._load(w.cwd, did), "NEED_EVIDENCE"))
    assert out["outcome"] == "NEED_EVIDENCE", out


# ============================================================ item 1: Gemini ego typing


class CleanupFails:
    """TemporaryDirectory whose cleanup raises (Windows: PermissionError while the child still holds the file)."""

    def __init__(self, *a, **k):
        self.name = tempfile.mkdtemp(prefix="sle-test-ego-")

    def __enter__(self):
        return self.name

    def __exit__(self, *exc):
        raise PermissionError(13, "The process cannot access the file because it is being used by another process")


def fake_ego_process(monkeypatch, result: dict):
    import base64
    calls = []
    payload = base64.b64encode(json.dumps(result).encode()).decode()
    monkeypatch.setattr(gem.shutil, "which", lambda name: "ego-browser")

    def run(argv, **kw):
        calls.append(argv)
        return types.SimpleNamespace(returncode=0, stdout="SLE_RESULT:" + payload, stderr="")
    monkeypatch.setattr(gem.subprocess, "run", run)
    monkeypatch.setattr(gem.tempfile, "TemporaryDirectory", CleanupFails)
    return calls


def test_item1_post_send_cleanup_error_never_becomes_pre_input(monkeypatch):
    fake_ego_process(monkeypatch, {"status": "sent", "conv_url": "https://gemini.google.com/app/abcdef123456"})
    out = REAL_RUN_EGO("dispatch", prompt="p", dispatch_id="gemini-xyz00001", create_space=True)
    assert out.get("status") == "sent" and not gem._pre_input(out), out


def test_item1_cleanup_error_keeps_one_provider_call_through_the_whole_dispatch(w, monkeypatch):
    calls = fake_ego_process(monkeypatch, {"status": "sent", "conv_url": "https://gemini.google.com/app/abcdef123456",
                                           "model": "Gemini X", "taskspace_id": "ts", "page": "p1"})
    monkeypatch.setattr(gem, "_run_ego", REAL_RUN_EGO)
    rc, out = w.web_dispatch("gemini-web", "review", "design", "gemini-clean001")
    assert rc == 0, out
    assert gem._load(w.cwd, "gemini-clean001")["send_state"] == "sent"
    assert w.res("gemini-clean001")["state"] == "send_uncertain", "must not be settled not_sent"
    again_rc, _ = w.web_dispatch("gemini-web", "review", "design", "gemini-clean001")
    assert len(calls) == 1, "a retry of the same dispatch must never reach the browser a second time"


def test_item1_supplement_cleanup_error_is_not_undone(w, monkeypatch):
    rc, _ = w.web_dispatch("gemini-web", "review", "design", "gemini-clean002")
    assert rc == 0
    need_evidence_gem(w, "gemini-clean002")
    calls = fake_ego_process(monkeypatch, {"status": "sent", "conv_url": "https://gemini.google.com/app/abcdef123456"})
    monkeypatch.setattr(gem, "_run_ego", REAL_RUN_EGO)
    rc, out = gem_supplement(w, "gemini-clean002", write(w.cwd / "docs" / "sup.md", "supplement text\n"))
    assert out["outcome"] == "SENT", out
    attempt = w.res("gemini-clean002")["supplements"][0]
    assert attempt["state"] in ("send_claimed", "send_uncertain"), attempt  # never rolled back to not_sent
    assert len(calls) == 1


def test_item1_page_input_retry_only_when_the_browser_proved_pre_enter(monkeypatch):
    seen = []

    def ego(action, **kw):
        seen.append(kw.get("page_label"))
        return {"status": "error", "error": "something with Input.insertText in the text"}  # free text, no stage
    monkeypatch.setattr(gem, "_run_ego", ego)
    gem._dispatch_with_page_recovery("p", "gemini-retry001")
    assert seen == ["p1"], "an error that merely mentions insertText must not trigger a second submission"


# ============================================================ item 2: outbound bytes == accepted bytes


def preflight_args(w, evidence):
    return argparse.Namespace(cwd=w.cwd, run=w.run, profile="chatgpt-web", kind="review", stage="design",
                              evidence=[evidence], prompt_file=w.prompt, mission="m", task="t", focus="f",
                              inventory_file=None, dispatch_id="review-seal0001", round=1)


def test_item2_manifest_and_reservation_come_from_the_sealed_bytes(w, monkeypatch):
    real = ledger._cas_capture

    def edit_then_capture(run, source, **kw):
        if Path(source).name == "criteria.md":
            Path(source).write_text("evidence EDITED between hashing and capture\n", encoding="utf-8")
        return real(run, source, **kw)
    monkeypatch.setattr(ledger, "_cas_capture", edit_then_capture)
    out = direct_seat.preflight(preflight_args(w, w.evid), probe=lambda p: (True, "fake"))
    for obj in out["evidence_objects"]:
        if obj.get("role") != "context":
            assert out["evidence_manifest"][obj["source_path"]] == obj["sha256"], "manifest must describe the sent bytes"
            assert Path(obj["object_path"]).read_bytes().startswith(b"evidence EDITED")


def test_item2_initial_evidence_edited_before_capture_is_refused_before_any_provider_call(w, monkeypatch):
    real = ledger._cas_capture

    def poison(run, source, **kw):
        if Path(source).resolve() == w.initial.resolve():
            Path(source).write_text("TAMPERED initial evidence\n", encoding="utf-8")
        return real(run, source, **kw)
    monkeypatch.setattr(ledger, "_cas_capture", poison)
    with pytest.raises(SystemExit):
        w.web_dispatch("chatgpt-web", "review", "design", "review-seal0002", evidence=w.initial)
    assert provider_calls(w) == 0


def test_item2_prompt_and_exposure_text_come_from_the_sealed_context(w, monkeypatch):
    real = ledger._cas_capture

    def edit_prompt_after_sealing(run, source, **kw):
        row = real(run, source, **kw)
        if Path(source).name == "prompt.md":
            Path(source).write_text("PROMPT EDITED after it was sealed\n", encoding="utf-8")
        return row
    monkeypatch.setattr(ledger, "_cas_capture", edit_prompt_after_sealing)
    args = preflight_args(w, w.evid)
    direct_seat.preflight(args, probe=lambda p: (True, "fake"))
    assert args._prompt_text == "please review the criteria\n"


# ============================================================ item 3: hard brake at the send claim


@pytest.mark.parametrize("profile,did", [("chatgpt-web", "review-pause001"), ("gemini-web", "gemini-pause001")])
def test_item3_pause_written_after_staging_blocks_the_initial_send(w, monkeypatch, profile, did):
    real = ledger.claim_dispatch_send

    def pause_then_claim(*a, **k):
        add_pause(w)  # the owner log gets a hard pause after staging, immediately before the claim
        return real(*a, **k)
    monkeypatch.setattr(ledger, "claim_dispatch_send", pause_then_claim)
    rc, out = w.web_dispatch(profile, "review", "design", did)
    assert rc != 0 and "hard_pause" in out, out
    assert provider_calls(w) == 0
    assert w.res(did)["state"] == "not_sent"


@pytest.mark.parametrize("profile", ["chatgpt-web", "gemini-web"])
def test_item3_pause_written_after_staging_blocks_the_supplement_send(w, monkeypatch, profile):
    did = "review-pause002" if profile == "chatgpt-web" else "gemini-pause002"
    assert w.web_dispatch(profile, "review", "design", did)[0] == 0
    sends_before = provider_calls(w)
    real = ledger.claim_supplement_send

    def pause_then_claim(*a, **k):
        add_pause(w)
        return real(*a, **k)
    monkeypatch.setattr(ledger, "claim_supplement_send", pause_then_claim)
    sup = write(w.cwd / "docs" / "sup.md", "supplement text\n")
    if profile == "chatgpt-web":
        need_evidence_gpt(w, did)
        _, out = gpt_supplement(w, did, sup)
    else:
        need_evidence_gem(w, did)
        _, out = gem_supplement(w, did, sup)
    assert out["outcome"] == "UNAVAILABLE" and "hard_pause" in json.dumps(out), out
    assert provider_calls(w) == sends_before
    assert [e["state"] for e in w.res(did)["supplements"]] == ["not_sent"]


# ============================================================ item 4: definite not-sent leaves a terminal owner row


def freeze_between_preflight_and_send(w, monkeypatch):
    real = direct_seat._verify_snapshots

    def hook(run, rows):
        real(run, rows)
        w.append_freeze()
    monkeypatch.setattr(direct_seat, "_verify_snapshots", hook)


@pytest.mark.parametrize("profile,did,logname", [("chatgpt-web", "review-nsent001", "log.chatgpt.jsonl"),
                                                 ("gemini-web", "gemini-nsent001", "log.gemini_web.jsonl")])
def test_item4_not_sent_exit_writes_a_terminal_row_and_collect_repairs_a_missing_one(w, monkeypatch, profile, did, logname):
    freeze_between_preflight_and_send(w, monkeypatch)
    rc, _ = w.web_dispatch(profile, "review", "design", did)
    assert rc != 0 and provider_calls(w) == 0
    rows = [r for r in w.log_rows(logname) if r.get("dispatch_id") == did]
    assert [r["status"] for r in rows] == ["dispatch_start", "not_sent"], rows
    assert did not in w.owner_scan()["unsettled_dispatches"] and f"reservation:{did}" not in w.owner_scan()["unsettled_dispatches"]
    # crash between the state transition and the row: collect (and --give-up) repair it, idempotently
    (w.council / logname).write_text(json.dumps(rows[0]) + "\n", encoding="utf-8")
    assert did in w.owner_scan()["unsettled_dispatches"]
    if profile == "chatgpt-web":
        out, _ = gpt_give_up(w, did)
    else:
        out, _ = gem_collect(w, did, "", give_up=True)
    assert out["outcome"] == "DUPLICATE" or out.get("reason") == "already_finalized", out
    assert did not in w.owner_scan()["unsettled_dispatches"]
    again = [r["status"] for r in w.log_rows(logname) if r.get("dispatch_id") == did]
    assert again == ["dispatch_start", "not_sent"]
    if profile == "chatgpt-web":
        gpt_give_up(w, did)
    else:
        gem_collect(w, did, "", give_up=True)
    assert [r["status"] for r in w.log_rows(logname) if r.get("dispatch_id") == did] == again, "idempotent"


# ============================================================ item 5: transport identity vs report qualification


def test_item5_gemini_format_error_still_records_the_receipt_then_invalid(w):
    did = "gemini-recv0001"
    assert w.web_dispatch("gemini-web", "review", "design", did)[0] == 0
    need_evidence_gem(w, did)
    assert gem_supplement(w, did, write(w.cwd / "docs" / "sup.md", "supplement text\n"))[1]["outcome"] == "SENT"
    state = gem._load(w.cwd, did)
    sid = state["supplement_id"]
    short = gem_reply(state, "COMPLETE", supplement_id=sid, report_markdown="too short")
    out, _ = gem_collect(w, did, short)
    assert out["outcome"] == "INVALID" and "report_too_short" in out["reason"], out
    res = w.res(did)
    assert [e["state"] for e in res["supplements"]] == ["receipt_verified"], res["supplements"]
    assert res["state"] == "finished_unrecorded", res["state"]


def test_item5_gemini_unattributable_reply_stays_open_then_the_real_one_completes(w):
    did = "gemini-recv0002"
    assert w.web_dispatch("gemini-web", "review", "design", did)[0] == 0
    state = gem._load(w.cwd, did)
    out, _ = gem_collect(w, did, gem_reply(state).replace(did, "gemini-zzzzz999"))
    assert out["outcome"] == "PENDING" and "unattributable_reply" in out["reason"], out
    assert not gem._load(w.cwd, did).get("finished") and w.res(did)["state"] == "send_uncertain"
    out, _ = gem_collect(w, did, gem_reply(state))
    assert out["outcome"] == "COMPLETE", out


def test_item5_chatgpt_unattributable_reply_stays_open_then_the_real_one_completes(w):
    did = "review-recv0003"
    assert w.web_dispatch("chatgpt-web", "review", "design", did)[0] == 0
    req = gpt.load_state(w.cwd, did)["request"]
    out, _ = gpt_collect(w, did, "I did not follow the protocol, sorry", rid="r-bad")
    assert out["outcome"] == "PENDING" and "unattributable_reply" in out["reason"], out
    assert not gpt.load_state(w.cwd, did).get("finished")
    out, _ = gpt_collect(w, did, gpt_reply(req), rid="r-good")
    assert out["outcome"] == "COMPLETE", out


def test_item5_chatgpt_unattributable_reply_past_the_deadline_still_ends_invalid(w):
    did = "review-recv0004"
    assert w.web_dispatch("chatgpt-web", "review", "design", did)[0] == 0
    out, _ = gpt_collect(w, did, "no protocol here", rid="r-bad")
    assert out["outcome"] == "PENDING"
    st = gpt.load_state(w.cwd, did)
    st["deadline"] = 0
    gpt.save_state(w.cwd, st)
    out, _ = gpt_collect(w, did, "no protocol here", rid="r-bad")  # same reply re-read after the deadline
    assert out["outcome"] == "INVALID", out


# ============================================================ item 6: Gemini give-up never overwrites a finished COMPLETE


def test_item6_give_up_after_complete_changes_nothing(w):
    did = "gemini-giveup01"
    assert w.web_dispatch("gemini-web", "review", "design", did)[0] == 0
    out, code = gem_collect(w, did, gem_reply(gem._load(w.cwd, did)))
    assert out["outcome"] == "COMPLETE" and code == 0
    before_state = gem._load(w.cwd, did)
    before_rows = w.log_rows("log.gemini_web.jsonl")
    before_res = w.res(did)
    out, _ = gem_collect(w, did, "", give_up=True)
    assert out["outcome"] == "DUPLICATE" and out.get("reason") == "already_finalized", out
    after = gem._load(w.cwd, did)
    assert after["final"] == before_state["final"] and after["finished"] == before_state["finished"]
    assert w.log_rows("log.gemini_web.jsonl") == before_rows
    assert w.res(did) == before_res


def test_item6_give_up_still_ends_an_open_dispatch(w):
    did = "gemini-giveup02"
    assert w.web_dispatch("gemini-web", "review", "design", did)[0] == 0
    out, code = gem_collect(w, did, "", give_up=True)
    assert out["outcome"] == "INCOMPLETE" and code == 3


# ============================================================ item 7: file names never identify messages


def record_from_log(w, did, profile, ev_obj_path, report):
    rc, art = w.from_log(did, profile, "review", "design", [ev_obj_path], report)
    assert rc == 0, art
    return w.record(art)


def test_item7_chatgpt_supplement_named_analysis_dot_supplement_is_recorded(w):
    did = "review-name0001"
    assert w.web_dispatch("chatgpt-web", "review", "design", did)[0] == 0
    req = need_evidence_gpt(w, did)
    sup = write(w.cwd / "docs" / "analysis.supplement.md", "an ordinary evidence file\n")
    ev = w.evidence_object(did)
    _, out = gpt_supplement(w, did, sup, attach=[ev["object_path"]])
    assert out["outcome"] == "SENT", out
    sid = gpt.load_state(w.cwd, did)["supplements"][-1]["supplement_id"]
    gpt_collect(w, did, gpt_reply(req, supplement_id=sid), rid="rf-" + did)
    report = Path(gpt.load_state(w.cwd, did)["replies"][-1]["saved"])
    rc, msg = record_from_log(w, did, "chatgpt-web", ev["object_path"], report)
    assert rc == 0, msg
    assert w.res(did)["state"] == "recorded"
    seat = next(r for r in ledger._ledger(w.run) if r["event"] == "direct-seat")
    assert any(Path(k).name == "analysis.supplement.md" for k in seat["evidence_manifest"]), seat["evidence_manifest"]


def test_item7_gemini_supplement_named_analysis_dot_supplement_is_recorded(w):
    did = "gemini-name0001"
    assert w.web_dispatch("gemini-web", "review", "design", did)[0] == 0
    need_evidence_gem(w, did)
    sup = write(w.cwd / "docs" / "analysis.supplement.md", "an ordinary evidence file\n")
    ev = w.evidence_object(did)
    assert gem_supplement(w, did, sup, attach=[ev["object_path"]])[1]["outcome"] == "SENT"
    state = gem._load(w.cwd, did)
    gem_collect(w, did, gem_reply(state, "COMPLETE", supplement_id=state["supplement_id"]))
    report = Path(gem._load(w.cwd, did)["reply_hashes"][-1]["path"])
    rc, msg = record_from_log(w, did, "gemini-web", ev["object_path"], report)
    assert rc == 0, msg
    assert w.res(did)["state"] == "recorded"


# ============================================================ item 8: cross_review is its own effect


def cross_review(w, did, text="another seat's opinion\n"):
    return gpt_supplement(w, did, write(w.cwd / "docs" / "other-seat.md", text), phase="cross_review")


def test_item8_cross_review_then_record_the_independent_seat(w):
    did = "review-cross001"
    assert w.web_dispatch("chatgpt-web", "review", "design", did)[0] == 0
    req = gpt.load_state(w.cwd, did)["request"]
    gpt_collect(w, did, gpt_reply(req), rid="r1-" + did)
    first_reply = Path(gpt.load_state(w.cwd, did)["replies"][0]["saved"])
    _, out = cross_review(w, did)
    assert out["outcome"] == "SENT", out
    sid = gpt.load_state(w.cwd, did)["supplements"][-1]["supplement_id"]
    out, _ = gpt_collect(w, did, gpt_reply(req, supplement_id=sid, phase="cross_review"), rid="r2-" + did)
    assert out["outcome"] == "COMPLETE", out
    assert [r["status"] for r in w.log_rows("log.chatgpt.jsonl") if r.get("dispatch_id") == did][-1] == "cross_review_ok"
    ev = w.evidence_object(did)
    rc, msg = record_from_log(w, did, "chatgpt-web", ev["object_path"], first_reply)
    assert rc == 0, msg
    res = w.res(did)
    assert res["state"] == "recorded" and [e["state"] for e in res["supplements"]] == ["recorded"], res
    assert w.owner_scan()["unsettled_dispatches"] == {}
    # the cross reply itself is not a blind seat and is never recordable
    cross_reply = Path(gpt.load_state(w.cwd, did)["replies"][1]["saved"])
    rc, msg = w.from_log(did, "chatgpt-web", "review", "design", [ev["object_path"]], cross_reply)
    assert rc != 0, msg


def test_item8_cross_review_after_the_seat_was_recorded_is_refused_cleanly(w):
    did = "review-cross002"
    assert w.web_dispatch("chatgpt-web", "review", "design", did)[0] == 0
    req = gpt.load_state(w.cwd, did)["request"]
    gpt_collect(w, did, gpt_reply(req), rid="r1-" + did)
    first_reply = Path(gpt.load_state(w.cwd, did)["replies"][0]["saved"])
    ev = w.evidence_object(did)
    rc, msg = record_from_log(w, did, "chatgpt-web", ev["object_path"], first_reply)
    assert rc == 0, msg
    sends = len(w.bridge.sends)
    _, out = cross_review(w, did)
    assert out["outcome"] == "UNAVAILABLE", out
    assert len(w.bridge.sends) == sends, "nothing may be sent once the seat is recorded"
    assert w.res(did)["state"] == "recorded" and not w.res(did).get("supplements")


# ============================================================ item 9: only the run's own CAS root counts


def non_research_dispatch(w, profile, did, attach):
    seat = "chatgpt" if profile == "chatgpt-web" else "gemini_web"
    argv = [seat, "dispatch", "--cwd", str(w.cwd), "--command", "review", "--stage", "review", "--policy-stage", "review",
            "--policy-host", "claude", "--policy-run-id", w.run_id, "--target-repo", "o/r", "--head-sha", hx("a"),
            "--sle-sha", hx("c"), "--mission", "m", "--task", "t", "--focus", "f", "--dispatch-id", did,
            "--attach", str(attach)]
    gpt._cool_file().unlink(missing_ok=True)
    import contextlib
    out = Out()
    with contextlib.redirect_stdout(out):
        rc = web_seat.main(argv)
    return rc, out.getvalue()


@pytest.mark.parametrize("profile,did", [("chatgpt-web", "review-folder01"), ("gemini-web", "gemini-folder01")])
def test_item9_ordinary_folder_named_cas_v1_is_not_a_cas_store(w, profile, did):
    ordinary = write(w.cwd / "docs" / "cas-v1" / "notes.md", "an ordinary file in a folder that happens to be named cas-v1\n")
    rc, out = non_research_dispatch(w, profile, did, ordinary)
    assert rc == 0, out
    assert provider_calls(w) == 1


# ============================================================ item 10: delivered messages are judged by CAS descriptors


def test_item10_rewriting_delivered_message_files_does_not_unrecord_a_seat(w):
    did = "review-mess0001"
    assert w.web_dispatch("chatgpt-web", "review", "design", did)[0] == 0
    req = need_evidence_gpt(w, did)
    ev = w.evidence_object(did)
    _, out = gpt_supplement(w, did, write(w.cwd / "docs" / "sup.md", "supplement\n"), attach=[ev["object_path"]])
    assert out["outcome"] == "SENT", out
    sid = gpt.load_state(w.cwd, did)["supplements"][-1]["supplement_id"]
    gpt_collect(w, did, gpt_reply(req, supplement_id=sid), rid="rf-" + did)
    report = Path(gpt.load_state(w.cwd, did)["replies"][-1]["saved"])
    rc, art = w.from_log(did, "chatgpt-web", "review", "design", [ev["object_path"]], report)
    assert rc == 0, art
    web = w.council / "web"
    for name in (f"{did}.request.md", f"{did}.supplement1.md"):  # editors / CRLF normalisers touch delivered files
        f = web / name
        f.write_bytes(f.read_bytes().replace(b"\n", b"\r\n"))
    rc, msg = w.record(art)
    assert rc == 0, msg
    assert w.res(did)["state"] == "recorded"


def test_item10_corrupt_cas_transport_object_is_still_refused(w):
    did = "review-mess0002"
    assert w.web_dispatch("chatgpt-web", "review", "design", did)[0] == 0
    req = gpt.load_state(w.cwd, did)["request"]
    gpt_collect(w, did, gpt_reply(req), rid="r1-" + did)
    report = Path(gpt.load_state(w.cwd, did)["replies"][0]["saved"])
    ev = w.evidence_object(did)
    rc, art = w.from_log(did, "chatgpt-web", "review", "design", [ev["object_path"]], report)
    assert rc == 0, art
    seat = json.loads(Path(art).read_text(encoding="utf-8"))
    request_obj = next(o for o in seat["transport_evidence_objects"] if o["source_path"].endswith("/request"))
    Path(request_obj["object_path"]).write_bytes(b"corrupted")
    rc, msg = w.record(art)
    assert rc == 2, msg
    assert w.res(did)["state"] != "recorded"
