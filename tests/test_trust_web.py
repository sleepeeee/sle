"""Trust 網頁派遣與補件，只取送出權，完全不呼叫外部服務。"""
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
@pytest.mark.parametrize("revoke", [None, "initial", "supplement"])
def test_trust_web_send(tmp_path, monkeypatch, provider, revoke):
    config = tmp_path / "global.json"
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(config))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    monkeypatch.setenv("SLE_POLICY_COMMAND", "review")
    run = tmp_path / ".rsx/run/topic"
    run.mkdir(parents=True)

    def consent(value):
        config.write_text(json.dumps({"consent": {"web_transfer": value}}), encoding="utf-8")

    def offline(*args, **kwargs):
        assert not kwargs.get("probe_cli") and not kwargs.get("probe_web")
        return {"policy_run_id": run.name, "cli": {}, "web": {}, "hard_pauses": {}}

    monkeypatch.setattr(policy, "live_resource_observation", offline)
    consent("allow")
    lock = policy.lock(tmp_path, run.name, ["governance.mode=trust", "consent.web_transfer=allow"], host="codex")
    for name in ("prompt", "evidence", "extra"):
        (tmp_path / name).write_text("合成資料 " + name, encoding="utf-8")
    did, sid = "web-dispatch-001", "supplement-1"
    args = seat._parser().parse_args([
        "preflight", "--cwd", str(tmp_path), "--run", str(run), "--profile", provider,
        "--stage", "design", "--kind", "review", "--dispatch-id", did,
        "--prompt-file", str(tmp_path / "prompt"), "--evidence", str(tmp_path / "evidence")])
    prepared = seat.preflight(args, probe=lambda profile: (profile == provider, "離線替身"))
    owner = seat.PROFILES[provider]["seat"]
    operation = SimpleNamespace(cwd=tmp_path, policy_seat=owner, stage="review")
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
            extra = tmp_path / "extra"
            objects = web.capture_transport(did, "合成補件", {str(extra): ledger._sha(extra)}, provider, sid)
            state = {"research_run": str(run), "provider": owner,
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
        assert reservation["task_digest"] == lock["task_digest"] and "ledger_sha256" not in reservation
        assert reservation["state"] == ("not_sent" if revoke == "initial" else "send_uncertain")
        if revoke != "initial":
            attempt, = reservation["supplements"]
            assert attempt["state"] == ("reserved" if revoke else "send_claimed")
    assert not (run / "ledger.jsonl").exists()
