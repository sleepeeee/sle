"""派發前拒絕可退次數，送達不明時不退。全程使用臨時資料。"""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import web_seat as web

DID = "proof-dispatch-01"


@pytest.mark.parametrize("rc, output, expected", [
    (4, "", False),
    (4, "{}", False),
    (4, '{"outcome":"ERROR","error":"未知錯誤"}', False),
    (4, '{"outcome":"SENT"}', False),
    (4, '{"outcome":"ERROR","error":"policy_denied: stage"}', True),
    (4, '{"outcome":"ERROR","error":"參數錯誤：缺參數"}', True),
    (4, '{"outcome":"ERROR","error":"--head-sha 必須是完整 40 位小寫 SHA"}', True),
    (3, '{"outcome":"BUSY","dispatch_id":"other-dispatch"}', False),
    (3, '{"outcome":"RETRY_LATER","send_uncertain":true}', False),
    (3, '{"outcome":"BUSY","send_state":"sent"}', False),
    (3, '{"outcome":"SENT"}\n{"outcome":"RETRY_LATER"}', False),
    (0, '{"outcome":"RETRY_LATER"}', False),
    (3, '{"outcome":"RETRY_LATER"}', True),
    (3, '{"outcome":"BUSY","dispatch_id":"proof-dispatch-01"}', True),
])
def test_before_state(tmp_path, rc, output, expected):
    assert web.not_sent(tmp_path, "chatgpt", DID, rc, output) is expected


@pytest.mark.parametrize("status, uncertain, expected", [
    ("sent", False, False), ("intent", False, False),
    ("not_sent", True, False), ("not_sent", False, True),
])
def test_owner_state_takes_precedence(tmp_path, status, uncertain, expected):
    state = web.web_seat_core.state_path(tmp_path, DID, ValueError)
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"provider": "chatgpt", "request": {"dispatch_id": DID},
                                 "send_state": status, "send_uncertain": uncertain}), encoding="utf-8")
    reply = '{"outcome":"BUSY"}'
    assert web.not_sent(tmp_path, "chatgpt", DID, 3, reply) is expected
    assert not web.not_sent(tmp_path, "gemini_web", DID, 3, reply)
    assert not web.not_sent(tmp_path, "chatgpt", DID, 3, reply, existed_before=True)


def test_parser_exit_is_captured_but_unknown_exit_propagates(capsys):
    def invalid_args():
        print('{"outcome":"ERROR","error":"參數錯誤：缺參數"}')
        raise SystemExit(4)

    rc, out = web.call_captured(invalid_args)
    assert rc == 4 and capsys.readouterr().out == out
    with pytest.raises(SystemExit):
        web.call_captured(lambda: sys.exit(4))


def test_gateway_void_requires_evidence(tmp_path, monkeypatch):
    import chatgpt_seat

    (tmp_path / ".rsx").mkdir()
    assert web.sle_policy.project_root(tmp_path) == tmp_path
    policy = tmp_path / "global.json"
    policy.write_text('{"setup":{"confirmed":true},"council":{"dispatch":{"chatgpt": {"plan":"merged","ship":"merged","review":"split","drift_hunt":"split","muse":"split"}}},"consent":{"web_transfer":"allow"}}', encoding="utf-8")
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(policy))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    monkeypatch.setattr(chatgpt_seat, "_send", lambda *_: pytest.fail("禁止呼叫橋接"))
    args = ["chatgpt", "dispatch", "--policy-stage", "plan", "--cwd", str(tmp_path),
            "--command", "review", "--stage", "plan", "--change", "proof", "--round", "1"]
    # 真的缺必填參數，解析器回 4，入口應追加作廢紀錄。
    rc, out = web.call_captured(lambda: web.main(args))
    assert rc == 4 and "參數錯誤" in out
    log = tmp_path / web.sle_policy.ROUND_LEDGER
    first, void = map(json.loads, log.read_text(encoding="utf-8").splitlines())
    assert void["void"] == first["id"]

    # 同樣退出碼但沒有正向證據，兩次後須被輪次上限擋住。
    monkeypatch.setattr(chatgpt_seat, "main", lambda _: 4)
    for _ in range(2):
        assert web.call_captured(lambda: web.main(args)) == (4, "")
    assert "ROUND-CAP" in web.call_captured(lambda: web.main(args))[1]


def test_web_model_preferences(tmp_path, monkeypatch):
    import web_seat_core as core
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    config = tmp_path / ".sle" / "web-models.json"
    config.parent.mkdir()
    assert not core.web_model("gemini_web")
    pref = {"model": "4 Neon", "effort": "high"}
    config.write_text(json.dumps({"gemini_web": pref}), encoding="utf-8")
    assert core.web_model("gemini_web") == pref and not core.web_model("chatgpt")
    config.write_text('{"gemini_web":{"model":"4 Neon","effort":"typo"}}', encoding="utf-8")
    with pytest.raises(ValueError):
        core.web_model("gemini_web")


def test_gemini_failure_only_same_run(tmp_path):
    policy = web.sle_policy
    logs = tmp_path / ".rsx" / "run" / "council"
    logs.mkdir(parents=True)
    row = dict(policy_run_id="r", command="review", outcome="UNAVAILABLE", status="unavailable")
    path = logs / "log.gemini_web.jsonl"
    path.write_text(json.dumps(row), encoding="utf-8")
    obs = policy.live_resource_observation(tmp_path, "r", "review", probe_cli=[], probe_web=[])
    assert policy._fallback_trigger(obs, policy.defaults()["council"], "review") == ["web:gemini_web:dispatch_UNAVAILABLE"]
    assert not policy._web_dispatch_failures(tmp_path, "other", seat="gemini_web")
    path.write_text(json.dumps(dict(row, status="not_sent")) + "\n", encoding="utf-8")
    assert not policy._web_dispatch_failures(tmp_path, "r", seat="gemini_web")

    import gemini_web_seat as gem
    state = {"request": {"dispatch_id":"model-check-01", "command":"review", "round":1, "change":"model"},
             "started": gem.now(), "expected_phase":"independent", "policy_sha":"x", "policy_run_id":"r"}
    gem._not_sent(tmp_path, state, "error:web_model_unverified:timeout")
    assert not policy._web_dispatch_failures(tmp_path, "r", seat="gemini_web")
    state = dict(state, request=dict(state["request"], dispatch_id="model-check-02"))
    gem._not_sent(tmp_path, state, "error:web_model_unavailable:model_unavailable")
    assert state["send_state"] == "not_sent" and not state["send_uncertain"]
    assert policy._web_dispatch_failures(tmp_path, "r", seat="gemini_web")


def test_web_preference_and_cli_exhaustion(tmp_path, monkeypatch):
    policy = web.sle_policy
    cfg = tmp_path / "global.json"
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(cfg))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    cfg.write_text('{"consent":{"web_transfer":"allow"}}', encoding="utf-8")
    obs = {"web": {s: {"bridge_status": "ready"} for s in policy.WEB_PROVIDERS},
           "cli": {"gemini": {"status": "exhausted"}}}
    def seats(*sets):
        pol = policy.resolve(tmp_path, sets)["policy"]
        return list(policy.dispatch_plan(pol, "review", "claude", obs)["web"])
    assert seats() == ["gemini_web"]
    assert seats("council.seats.gemini_web.enabled=false") == ["chatgpt"]
    assert seats("council.dispatch.gemini_web.review=off") == ["chatgpt"]
    assert not seats("council.dispatch.gemini_web.review=off", "council.dispatch.chatgpt.review=fallback")
