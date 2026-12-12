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
    policy.write_text('{"setup":{"confirmed":true},"consent":{"web_transfer":"allow"}}', encoding="utf-8")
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
