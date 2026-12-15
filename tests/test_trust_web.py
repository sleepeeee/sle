"""兩模式網頁派遣與補件，只取送出權，完全不呼叫外部服務。"""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_goal_ledger as ledger
import direct_seat as seat
import sle_policy as policy
import web_seat_core as web


@pytest.mark.parametrize("kind,original,command,stage", [
    ("drift", "plan", "review", "plan"),
    ("review", None, "review", "plan"),
    ("review", "plan", "drift_hunt", "plan"),
    ("review", "plan", "review", "ship"),
])
def test_web_stage_matches_packet(tmp_path, kind, original, command, stage):
    run = tmp_path / ".rsx/run/example"
    did = "test-stage"
    context = {"role": "context"}
    if original:
        context["policy_stage"] = original
    ledger._cas_write_packet(run, did, [context], {"stage": "design", "kind": kind})
    state = {"research_run": str(run), "provider": "chatgpt", "request": {"dispatch_id": did, "command": command, "stage": stage}}
    with pytest.raises(ValueError, match="階段|動作"):
        web._request_stage(state)
    with pytest.raises(ValueError, match="階段|動作"):
        web._check_send_permission(state, cwd=tmp_path)
    record = {}
    web.capture_authorization(state, record, "chatgpt", "2026-12-15T00:00:00Z", command)
    assert record["completion_authorization"]["status"] == "unknown"
    state["request"].update(stage=original or "review", command="drift_hunt" if kind == "drift" else "review")
    assert web._request_stage(state) == (original or "review")


def test_supplement_can_attach_prior_context(tmp_path):
    run = tmp_path / ".rsx/run/again"
    item = {"display_name": "packet", "source_path": "original.md", "sha256": "b"*64}
    ledger._cas_write_packet(run, "reuse-prompt", [dict(item, role="context", object_path="original.md")])
    state = {"research_run": str(run), "request": {"dispatch_id": "reuse-prompt"},
             "transport_evidence_objects": [item],
             "supplements": [{"supplement_id": "second", "send": "sent", "transport_evidence_objects": [item]}]}
    assert web.sealed_attachments(state) == [{"name": "packet", "original_names": ["original.md"],
                                             "sha256": item["sha256"], "packet": "second", "send": "sent"}]


def test_missing_packet_does_not_guess_original_name(tmp_path):
    state = {"request": {"dispatch_id": "no-packet"}, "research_run": str(tmp_path),
             "transport_evidence_objects": [{"source_path": "cas", "display_name": "alias", "sha256": "a"*64}]}
    assert web.sealed_attachments(state)[0]["original_names"] == []
    del state["research_run"]
    assert web.sealed_attachments(state)[0]["original_names"] == []
    ledger._cas_write_packet(tmp_path / ".rsx/run/legacy", "no-packet", [{"role": "context"}])
    state.update(research_run=str(tmp_path / ".rsx/run/legacy"))
    state["request"]["command"] = "drift-hunt"
    assert web._request_stage(state) == "drift_hunt"


def test_engineering_contract_follows_first_lock(tmp_path, monkeypatch):
    import chatgpt_seat
    import web_seat

    (tmp_path / ".rsx").mkdir()
    cfg = tmp_path / "test-global.json"
    cfg.write_text(json.dumps({"consent": {"web_transfer": "allow"}, "council":{"dispatch":{"chatgpt":{"review":"split"}}}}), encoding="utf-8")
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(cfg))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    seen = []
    monkeypatch.setattr(chatgpt_seat, "main", lambda args: seen.append(web.natural_review()) or 0)
    for task in ("legacy", "fresh"):
        policy.lock(tmp_path, task, ["governance.mode=trust"], host="codex")
        if task == "legacy":
            path = policy.lock_path(tmp_path, task)
            old = json.loads(path.read_text(encoding="utf-8"))
            old.pop("natural_review")
            old["task_digest"] = policy._task_digest(old)
            path.write_text(json.dumps(old), encoding="utf-8")
        run = task + "-next"
        policy.lock(tmp_path, run, task_id=task, host="codex")
        assert web_seat.main(["chatgpt", "dispatch", "--cwd", str(tmp_path), "--command", "review",
                              "--policy-run-id", run, "--policy-stage", "review", "--policy-host", "codex"]) == 0
    assert seen == [False, True]


def _native_exchange(root, run, prepared, provider, monkeypatch, case, consent):
    import chatgpt_seat as chat
    import gemini_web_seat as gem

    did = prepared["dispatch_id"]
    args = SimpleNamespace(cwd=str(root), dispatch_id=did, command="review", stage=prepared.get("policy_stage", "review"), change="topic",
        target_repo="owner/test", sle_repo="owner/test", head_sha="a"*40, sle_sha="b"*40,
        base_sha=None, prior_id=None, authorized_repo=[], phase="independent", round=1, repo_dir=None,
        sle_repo_dir=None, task="審閱", mission="測試", focus="請找反例", context_file=prepared["context_file"],
        attach=prepared["transport_evidence"], inventory_file=None, inventory_inline=False, timeout_min=5,
        ack_human=False, retry=False, give_up=False, replay=False, wait_min=0)
    answer = "這行假設不成立，左括號 { 是反例。"
    sent = []
    mismatch = False
    def forbid(*args, **kwargs):
        pytest.fail("Trust 不解析回答或送出格式補件")
    monkeypatch.setattr(ledger, "_report_json_objects", forbid)
    monkeypatch.setattr(chat, "extract_response", forbid)
    monkeypatch.setattr(gem, "_parse_response", forbid)
    if provider == "chatgpt-web":
        client = chat
        url = "https://chatgpt.com/c/research"
        def bridge(argv, *unused):
            if argv[0] == "send":
                assert "--mention" not in argv
                files = [Path(f) for f in argv[argv.index("--attach")+1:]]
                assert len(set(p.name for p in files)) == 2
                assert {p.read_text(encoding="utf-8") for p in files} == {"合成資料 evidence", "另一個內容"}
                sent.append(Path(argv[argv.index("--message")+1]).read_text(encoding="utf-8"))
                return dict(status="sent", conv_url=url, message_id=None if case=="missing_id" else "question")
            assert argv[0] in ("done", "read")
            return dict(status="ok", conv_url=url+"2" if mismatch else url, reply_text=answer,
                        reply_id="foreign" if mismatch else "reply", fresh=True,
                        human_turns=[{"id":"other","text":"補充"}] if case=="human" else
                        [{"id":"question","text":sent[0]}] if case in ("supplement", "uncertain") else [])
        monkeypatch.setattr(chat, "ensure_pushed", lambda *a: None)
        monkeypatch.setattr(chat, "cooldown_gate", lambda: None)
        monkeypatch.setattr(chat, "TRANSPORT", bridge)
        if case == "fallback":
            args.continue_from = "previous-request"
            monkeypatch.setattr(chat, "_claim_prior", lambda *a: None)
        out, code = chat._send(args, chat._prep(args))
    else:
        client = gem
        def bridge(action, **kw):
            if action == "dispatch":
                sent.append(kw["prompt"])
                assert "另一個內容" in sent[0] and "合成資料 evidence" in sent[0]
                return dict(status="sent", conv_url="https://gemini.google.com/app/selfcheck",
                            taskspace_id=5, page="p1", model="Hydrogen")
            if action == "close":  # 結清後關本派發自己的對話分頁
                assert kw["conv_url"].startswith("https://gemini.google.com/app/selfcheck") and kw["page_label"] == "p1"
                return dict(status="closed")
            assert action == "collect"
            if case == "bare":
                assert kw["recover_space"] == 5 and kw["page_label"] == "p1"
            return dict(status="ok", conv_url="https://gemini.google.com/app/selfcheck"+("2" if mismatch else ""),
                        native_complete=True, reply_text=answer)
        monkeypatch.setattr(gem, "_run_ego", bridge)
        out, code = gem._send(args)
    assert code == 0 and out["outcome"] == "SENT", out
    assert "合成資料 prompt" in sent[0] and "請找反例" in sent[0]
    assert all(x not in sent[0] for x in (did, "SLE_COUNCIL_REQUEST", "JSON", str(root)))
    if case == "human" and client is chat:
        assert client._collect(args)[0]["outcome"] == "HUMAN_INPUT"
        args.ack_human = True
        out, code = client._collect(args)
        assert code == 3 and out["outcome"] == "INCOMPLETE"
        assert Path(out["reply_file"]).read_text(encoding="utf8") == answer
        return
    if case == "bare" and client is gem:
        state = web.read_state(root, did, ValueError)
        state.update(send_state="uncertain", send_uncertain=True, conv_url="https://gemini.google.com/app")
        web.write_state(root, state, ValueError)
    if case in ("late", "uncertain"):
        state = web.read_state(root, did, ValueError)
        if case == "late":
            state["deadline"] = 1
        else:
            state.update(send_state="uncertain", send_uncertain=True, send_message_id=None)
        web.write_state(root, state, ValueError)
        if case == "uncertain":
            copy = web.council_dir(root) / "web" / "legacy.request.json"
            copy.write_text(json.dumps(state["request"]), encoding="utf-8")
            assert web.read_web_record(copy) is None
            assert web.read_web_record(copy.parent / f"{did}.json")["send_uncertain"]
            other = {**state, "request": {**state["request"], "dispatch_id": "new-dispatch-id"}}
            with pytest.raises(ValueError, match="尚待對帳"):
                web.create_state(root, other, ValueError)
    if case == "timeout":
        answer = " "
        assert client._collect(args)[0]["outcome"] == "PENDING"
        state = web.read_state(root, did, ValueError)
        state["deadline"] = 1
        (web.council_dir(root)/"web"/(did+".json")).write_text(json.dumps(state), encoding="utf-8")
        if client is gem and not state.get("research_run"):  # 過期限時橋接報錯也要終結，不讓派發永遠佔著分頁
            monkeypatch.setattr(gem, "_run_ego", lambda action, **kw: dict(status="error", error="ego_timeout"))
        out, code = client._collect(args)
        assert out["outcome"] == "UNAVAILABLE" and len(sent) == 1
        return
    if case == "initial":
        consent("deny")
    if case == "original":
        with monkeypatch.context() as patch:
            def interrupted(*a, **kw):
                raise OSError("原文已存，結清中斷")
            patch.setattr(web, "receive_original", interrupted)
            assert client._collect(args)[0]["outcome"] == "PENDING"
        if client is chat:
            monkeypatch.setattr(chat, "_read_call", forbid)
        else:
            # 已存原件只重讀本機；結清時唯一允許碰網頁的是關本派發的分頁
            monkeypatch.setattr(gem, "_run_ego", lambda action, **kw: dict(status="closed") if action == "close" else forbid())
    if case == "supplement":
        state = web.read_state(root, did, ValueError)
        state.update(send_uncertain=True, send_state="uncertain")
        mismatch = True
        (web.council_dir(root)/"web"/(did+".json")).write_text(json.dumps(state), encoding="utf-8")
        assert client._collect(args)[0]["outcome"] == "PENDING"
        with ledger._ledger_lock(run) as authority:
            assert authority["reservations"][did]["state"] == "send_uncertain"
        mismatch = False
    out, code = client._collect(args)
    assert code == 0 and out["outcome"] == "OK_PARTIAL", out
    assert Path(out["report"]).read_text(encoding="utf-8") == answer
    rows, _ = web.status_rows(root, load=lambda root, did: web.read_state(root, did, ValueError),
                              send_state=lambda state: state["send_state"], lock=None)
    assert next(row for row in rows if row["dispatch_id"] == did)["reply_count"] == (2 if client is chat and case == "supplement" else 1)
    assert out["completion_authorization"]["status"] == ("denied" if case == "initial" else "ok")
    if run is not None:
        assert ("未抽取結構化意見" in out["guidance"]) == (case != "initial")
        if case == "initial":
            assert "不計席" in out["guidance"]
    if run is None:
        assert out["late"] == (case == "late")
        assert "owner/test" in sent[0] and args.head_sha in sent[0]
    args.replay = True
    again, code = client._collect(args)
    assert code == 0 and again["report"] == out["report"] and len(sent) == 1
    if run is not None:
        with ledger._ledger_lock(run) as state:
            assert state["reservations"][did]["state"] == "finished_unrecorded"
    Path(out["report"]).write_text("不同原文", encoding="utf-8")
    assert client._collect(args)[0]["outcome"] == "RESULT_LOST"


@pytest.mark.parametrize("provider", ["chatgpt-web", "gemini-web"])
@pytest.mark.parametrize("mode,revoke", [
    (mode, case) for mode in ("guarded", "trust", "native")
    for case in (None, "initial", "supplement", "original")
] + [("native", "timeout"), ("engineering", "timeout"), ("engineering", None), ("engineering", "original"),
     ("engineering", "late"), ("engineering", "uncertain"), ("engineering", "initial"),
     ("engineering", "human"), ("engineering", "bare"), ("engineering", "missing_id"), ("engineering", "fallback")])
def test_research_web_send(tmp_path, monkeypatch, provider, revoke, mode):
    engineering = mode == "engineering"
    native = mode == "native"
    if native or engineering:
        mode = "trust"
    config = tmp_path / "global.json"
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(config))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    monkeypatch.setenv("SLE_POLICY_COMMAND", "review")
    run = tmp_path / ".rsx/run/topic"
    run.mkdir(parents=True)

    def consent(value):
        config.write_text(json.dumps({"consent": {"web_transfer": value},
                                     "council": {"dispatch": {"chatgpt": {"plan":"merged", "review":"split"}, "gemini_web": {"plan": "split", "review": "split"}}}}), encoding="utf-8")

    def offline(*args, **kwargs):
        assert not kwargs.get("probe_cli") and not kwargs.get("probe_web")
        return {"policy_run_id": run.name, "cli": {}, "web": {}, "hard_pauses": {}}

    monkeypatch.setattr(policy, "live_resource_observation", offline)
    consent("allow")
    lock = policy.lock(tmp_path, run.name, ["governance.mode=" + mode, "consent.web_transfer=allow",
                                           "council.review.max_rounds.plan=1"], host="codex")
    monkeypatch.setenv("SLE_POLICY_STAGE", "review" if engineering else "plan")
    monkeypatch.setenv("SLE_POLICY_HOST", "codex")
    monkeypatch.setenv("SLE_POLICY_RUN_ID", run.name)
    monkeypatch.setenv("SLE_POLICY_SHA", lock["sha"])
    monkeypatch.delenv("SLE_RESOURCE_OBSERVATION", raising=False)
    for name in ("prompt", "evidence", "extra"):
        (tmp_path / name).write_text("合成資料 " + name, encoding="utf-8")
    if mode == "guarded":
        admission = seat.admit(seat._parser().parse_args(["admit", "--cwd", str(tmp_path), "--run-id", run.name,
                "--policy-digest", lock["sha"], "--profile", provider, "--profile", "codex-subagent"]),
                probe=lambda _: (True, "離線替身"))
        assert ledger.main(["start", "--run", str(run), "--ledger-schema", "v2", "--run-id", run.name,
            "--project-id", str(tmp_path.resolve()), "--contract-floor-digest", "a" * 64,
            "--policy-digest", lock["sha"], "--initial-evidence", str(tmp_path / "evidence"),
            "--admission-artifact", admission["admission"]]) == 0
    did, sid = "web-dispatch-001", "supplement-1"
    if engineering:
        if provider == "gemini-web" and revoke == "uncertain":
            did += ".request"  # 舊請求副本的外觀不得遮住未結派件。
        (tmp_path / "extra").write_text("另一個內容", encoding="utf-8")
        prepared = {"context_file": str(tmp_path / "prompt"), "dispatch_id": did,
                    "transport_evidence": [str(tmp_path / n) for n in ("evidence", "extra")]}
        with web.gateway_dispatch_context(natural=True):
            return _native_exchange(tmp_path, None, prepared, provider, monkeypatch, revoke, consent)
    args = seat._parser().parse_args([
        "preflight", "--cwd", str(tmp_path), "--run", str(run), "--profile", provider,
        "--stage", "design", "--kind", "review", "--dispatch-id", did,
        "--prompt-file", str(tmp_path / "prompt"), "--evidence", str(tmp_path / "evidence")])
    if native:
        other = tmp_path / "other/evidence"
        other.parent.mkdir()
        other.write_text("另一個內容", encoding="utf-8")
        args.evidence.append(other)
    prepared = seat.preflight(args, probe=lambda profile: (profile == provider, "離線替身"))
    operation = prepared["ledger_anchor"]["operation"]
    assert operation[5] == provider
    with pytest.raises(ValueError, match="階段"):
        web._request_stage({"research_run": str(run), "request": {"dispatch_id": did,
                            "command": "review", "stage": "review"}})
    assert len(operation[6]) == 64 and operation[7] == 1
    args.round = 2
    with pytest.raises(SystemExit):
        seat._round_gate(args, tmp_path)
    owner = seat.PROFILES[provider]["seat"]
    operation = SimpleNamespace(cwd=tmp_path, policy_seat=owner, stage=prepared["policy_stage"], command="review")
    with web._operation(operation), web.gateway_dispatch_context(str(run), prepared["ledger_anchor"]):
        if native:
            return _native_exchange(tmp_path, run, prepared, provider, monkeypatch, revoke, consent)
        source = Path(prepared["evidence_objects"][0]["object_path"])
        initial = web.capture_transport(did, "合成請求", {str(source): ledger._sha(source)}, provider)
        web.verify_transport(did, initial)
        if revoke == "initial":
            consent("deny")
            with pytest.raises(ValueError, match="web_transfer=deny"):
                web.reserve_and_claim_dispatch(did, provider, initial)
        else:
            web.reserve_and_claim_dispatch(did, provider, initial)
            with pytest.raises(ValueError, match="already claimed"):
                web.claim_research_dispatch_send(did)
            with pytest.raises(ValueError, match="未決"):
                ledger.reserve_dispatch(run, dispatch_id="other-id", task_digest=prepared["ledger_anchor"].get("task_digest"),
                    policy_digest=lock["sha"], ledger_sha256=prepared["ledger_anchor"]["sha256"],
                    packet_sha256="b" * 64, operation=prepared["ledger_anchor"]["operation"])
            if revoke == "original":
                import hashlib
                import chatgpt_seat as chat
                import gemini_web_seat as gem
                client = chat if owner == "chatgpt" else gem
                path = run.parent / "council/web" / (did + ".reply1.txt")
                path.parent.mkdir(parents=True, exist_ok=True)
                state = {"research_run": str(run), "provider": owner, "policy_run_id": run.name,
                         "request": {"dispatch_id": did, "command": "review", "stage": prepared["policy_stage"], "phase": "independent"},
                         "conv_url": "https://example.invalid/test", "started": lock["locked_at"],
                         "expected_phase": "independent", "policy_sha": lock["sha"], "send_state": "sent",
                         "transport_evidence_objects": initial, "request_sha256": initial[0]["sha256"],
                         "finished": {"status": "weak", "outcome": "INCOMPLETE"},
                         "final": {"reason": "已收回但不合格式", "outcome": "INCOMPLETE"}}
                def save(body):
                    path.write_bytes(body.encode())
                    h = hashlib.sha256(body.encode()).hexdigest()
                    key, field = ("replies", "saved") if client is chat else ("reply_hashes", "path")
                    state[key] = [{"sha256": h, field: str(path), "reply_id": "one", "attributable": False}]
                    return h

                h = save('{"dispatch_id":"other-id"}')
                with pytest.raises(ValueError):
                    web.confirm_trust_reply(tmp_path, state, h)
                h = save("讀過指定判準，誤差上限的解釋不成立，請修正。")
                if mode == "guarded":
                    with pytest.raises(ValueError):
                        web.confirm_trust_reply(tmp_path, state, h)
                    return
                for key, bad in [("send_uncertain", True), ("send_state", "sending"), ("pending", {"kind":"evidence"}),
                                 ("awaiting", "evidence"), ("transport_integrity_failed", True), ("supplement_id", "s1"),
                                 ("expected_phase", "cross_review"), ("request_sha256", "a" * 64)]:
                    with pytest.raises(ValueError):
                        web.confirm_trust_reply(tmp_path, {**state, key: bad}, h)
                for key in ("base_sha", "target_repo", "sle_sha", "contract_sha", "head_sha", "stage", "change"):
                    wrong = save(json.dumps({"dispatch_id": did, key: "conflicting"}))
                    with pytest.raises(ValueError, match="不符"):
                        web.confirm_trust_reply(tmp_path, state, wrong)
                h = save("只收到判準，缺少原始觀測。")
                path.write_text("已改", encoding="utf-8")
                with pytest.raises(ValueError):
                    web.confirm_trust_reply(tmp_path, state, h)
                h = save('完整意見\n```json\n{"dispatch_id":"web-dispatch-001","command":"review"}\n```' if client is chat else '{"protocol":"sle-council-gemini/v1","identity":{"dispatch_id":"web-dispatch-001"},"analysis":{"report_markdown":"有反例。"}}')
                item = (state["replies"] if client is chat else state["reply_hashes"])[0]
                item["received_at"] = "2000-01-01T00:00:00+00:00"
                with pytest.raises(ValueError, match="早於"):
                    web.confirm_trust_reply(tmp_path, state, h)
                merged = {**state, "request": {**state["request"], "change": "sample", "round": 1,
                                              "stage": "plan", "command": "review+drift_hunt"}}
                for component in ("review", "drift_hunt"):
                    row = web.build_log_row(merged, seat=owner, source=provider, now=client.now(),
                                            command=component, status="ok", outcome="COMPLETE")
                    # 此封包只封存 review，不能把它改為合併派件再分拆計席。
                    assert row["completion_authorization"]["status"] == "unknown"
                row = web.build_log_row({**state, "request": {**state["request"], "change": "sample", "round": 1}},
                                        seat=owner, source=provider, now=client.now(),
                                        command="review", status="ok", outcome="COMPLETE")
                assert row["completion_authorization"]["kind"] == "review"
                consent("deny")
                web.capture_authorization(state, item, provider, client.now())
                assert item["completion_authorization"]["status"] == "denied"
                consent("allow")
                web.create_state(tmp_path, state, ValueError, owner)
                call = SimpleNamespace(cwd=str(tmp_path), dispatch_id=did, confirm_reply=h)
                with pytest.raises(ValueError):
                    client._collect(SimpleNamespace(**vars(call), retry=True))
                for _ in range(2):
                    result, rc = client._collect(call)
                    assert rc == 0 and result["outcome"] == "OK_PARTIAL"
                    assert result["completion_authorization"]["status"] == "denied"
                assert web.read_state(tmp_path, did, ValueError, owner)["final"] == state["final"]
                import direct_seat
                prior = direct_seat._start(SimpleNamespace(cwd=tmp_path, run=run))[1]
                assert direct_seat._exposed_in_text(prior, str(path))
                path.rename(path.with_suffix(".moved"))
                with pytest.raises(ValueError):
                    list(web.prior_web_reports(tmp_path, "missing-owner", h, required=True))
                with pytest.raises(SystemExit, match=did):
                    direct_seat._start(SimpleNamespace(cwd=tmp_path, run=run))
                with ledger._ledger_lock(run) as authority:
                    record = authority["reservations"][did]
                    assert record["state"] == "finished_unrecorded" and record["receipt_sha256"] == h
                return
            extra = tmp_path / "extra"
            objects = web.capture_transport(did, "合成補件", {str(extra): ledger._sha(extra)}, provider, sid)
            state = {"research_run": str(run), "provider": owner, "policy_run_id": run.name,
                     "policy_sha": lock["sha"], "policy_host": "codex",
                     "request": {"dispatch_id": did, "command": "review", "stage": prepared["policy_stage"]},
                     "transport_evidence_objects": initial,
                     "supplements": [{"supplement_id": sid, "transport_evidence_objects": objects}]}
            effect = web.reserve_research_supplement(state, sid, provider, objects)
            assert effect["state"] == "reserved" and effect["attempt"] == 1
            assert effect["packet_sha256"] != effect["previous_packet_sha256"]
            # 未取送出權前可接回同一次預約，不能再增加一次嘗試。
            assert web.reserve_research_supplement(state, sid, provider, objects) == effect
            if revoke == "supplement":
                consent("deny")
                with pytest.raises(ValueError, match="web_transfer=deny"):
                    web.claim_research_supplement(state, effect)
            else:
                web.claim_research_supplement(state, effect)
                with pytest.raises(ValueError, match="never send again"):
                    web.reserve_research_supplement(state, sid, provider, objects)
                with pytest.raises(ValueError, match="already claimed"):
                    web.claim_research_supplement(state, effect)
    with ledger._ledger_lock(run) as authority:
        reservation = authority["reservations"][did]
        if mode == "trust":
            assert reservation["task_digest"] == lock["task_digest"] and "ledger_sha256" not in reservation
        assert reservation["state"] == ("not_sent" if revoke == "initial" else "send_uncertain")
        if revoke != "initial":
            attempt, = reservation["supplements"]
            assert attempt["state"] == ("reserved" if revoke else "send_claimed")
    assert (run / "ledger.jsonl").exists() == (mode == "guarded")


def test_engineering_scope_and_receipt_boundary(tmp_path):
    import web_seat_core as core

    args = SimpleNamespace(target_repo="o/r", change="c", stage="ship", round=1, command="review",
                           base_sha=None, head_sha="a"*40, sle_repo="o/sle", sle_sha="b"*40,
                           mission="", task="", focus="")
    prompt = core.review_prompt(args, "")
    assert "None" not in prompt and args.head_sha in prompt and "o/sle@" + args.sle_sha in prompt
    args.base_sha = "c"*40
    assert args.base_sha in core.review_prompt(args, "")
    state = {"request": {"dispatch_id": "test"}, "natural_reply": True}
    with pytest.raises(ValueError, match="不屬於此研究批次"):
        core.confirm_trust_reply(tmp_path, state, "f"*64)
