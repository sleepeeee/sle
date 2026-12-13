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


@pytest.mark.parametrize("provider", ["chatgpt-web", "gemini-web"])
@pytest.mark.parametrize("revoke", [None, "initial", "supplement", "original"])
@pytest.mark.parametrize("mode", ["guarded", "trust"])
def test_research_web_send(tmp_path, monkeypatch, provider, revoke, mode):
    config = tmp_path / "global.json"
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(config))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    monkeypatch.setenv("SLE_POLICY_COMMAND", "review")
    run = tmp_path / ".rsx/run/topic"
    run.mkdir(parents=True)

    def consent(value):
        config.write_text(json.dumps({"consent": {"web_transfer": value},
                                     "council": {"dispatch": {"gemini_web": {"review": "split"}}}}), encoding="utf-8")

    def offline(*args, **kwargs):
        assert not kwargs.get("probe_cli") and not kwargs.get("probe_web")
        return {"policy_run_id": run.name, "cli": {}, "web": {}, "hard_pauses": {}}

    monkeypatch.setattr(policy, "live_resource_observation", offline)
    consent("allow")
    lock = policy.lock(tmp_path, run.name, ["governance.mode=" + mode, "consent.web_transfer=allow",
                                           "council.review.max_rounds.plan=1"], host="codex")
    monkeypatch.setenv("SLE_POLICY_STAGE", "review")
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
    args = seat._parser().parse_args([
        "preflight", "--cwd", str(tmp_path), "--run", str(run), "--profile", provider,
        "--stage", "design", "--kind", "review", "--dispatch-id", did,
        "--prompt-file", str(tmp_path / "prompt"), "--evidence", str(tmp_path / "evidence")])
    prepared = seat.preflight(args, probe=lambda profile: (profile == provider, "離線替身"))
    operation = prepared["ledger_anchor"]["operation"]
    assert operation[5] == provider
    assert len(operation[6]) == 64 and operation[7] == 1
    args.round = 2
    with pytest.raises(SystemExit):
        seat._round_gate(args, tmp_path)
    owner = seat.PROFILES[provider]["seat"]
    operation = SimpleNamespace(cwd=tmp_path, policy_seat=owner, stage="review", command="review")
    with web._operation(operation), web.gateway_dispatch_context(str(run), prepared["ledger_anchor"]):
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
                         "request": {"dispatch_id": did, "command": "review", "phase": "independent"},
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
                                              "command": "review+drift_hunt"}}
                for component, kind in (("review", "review"), ("drift_hunt", "drift")):
                    row = web.build_log_row(merged, seat=owner, source=provider, now=client.now(),
                                            command=component, status="ok", outcome="COMPLETE")
                    assert row["completion_authorization"]["kind"] == kind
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
                     "request": {"dispatch_id": did, "command": "review", "stage": "review"},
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
