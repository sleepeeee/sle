"""離線走 Council 入口、原鎖、重試與輪數帳，封鎖所有真實子程序。"""
import json
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


@pytest.mark.parametrize("point", ["headroom", "stage", "retry", "ladder", "transport", "lock_error", "allow"])
def test_cli_submit(tmp_path, monkeypatch, point):
    (tmp_path / ".rsx").mkdir()
    config = tmp_path / "global.json"
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(config))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    monkeypatch.delenv("SLE_RESEARCH_DISPATCH_ID", raising=False)
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("離線檢查", encoding="utf-8")
    argv = ["council.py", "--arm", "codex", "--cwd", str(tmp_path), "--scan-root", str(tmp_path),
            "--command", "review", "--policy-host", "claude", "--policy-stage", "plan",
            "--change", "permission", "--round", "1", "--prompt-file", str(prompt)]
    if point != "stage":
        argv += ["--policy-run-id", "test-r1"]
    monkeypatch.setattr(sys, "argv", argv)
    # 模組匯入時預讀參數，測試重用程序時逐次重綁。
    monkeypatch.setenv("SLE_POLICY_CWD", str(tmp_path))
    monkeypatch.delenv("SLE_POLICY_RUN_ID", raising=False)
    import sle_policy as policy
    locked = policy.lock(tmp_path, "test-r1", host="claude")
    import council
    import council_arms as arms
    if point != "stage":
        monkeypatch.setenv("SLE_POLICY_RUN_ID", "test-r1")
    monkeypatch.delenv(council.COUNCIL_NESTED_ENV, raising=False)
    monkeypatch.setenv("SLE_POLICY_SHA", "")
    monkeypatch.setattr(arms, "POLICY_RESULT", locked if point != "stage" else policy.resolve(tmp_path))
    monkeypatch.setattr(arms, "DISPATCH", dict(arms.DISPATCH))
    monkeypatch.setattr(arms.council_shared, "ROUTE_SSOT", __file__)
    monkeypatch.setattr(arms, "_arm_uses_headroom", lambda arm: True)
    monkeypatch.setattr(arms, "announce_dispatch", lambda *a: None)
    monkeypatch.setattr(arms, "resolve_model", lambda arm: arms.ModelDecision(arm, "normal", [("a", ""), ("b", "")], "tier"))
    monkeypatch.setattr(arms, "_run_health_probe", lambda *a: pytest.fail("撤權不應觸發探測"))
    monkeypatch.setattr(arms.subprocess, "Popen", lambda *a, **kw: pytest.fail("不可啟動子程序"))
    observation = Mock(return_value={"policy_run_id": "test-r1", "web": {},
                                     "cli": {p: {"status": "available", "remaining": 1} for p in policy.CLI_PROVIDERS}})
    monkeypatch.setattr(policy, "live_resource_observation", observation)

    def revoke(*_):
        change = {"dispatch": {"codex": {"plan": "off"}}} if point == "stage" else {"seats": {"codex": {"enabled": False}}}
        config.write_text(json.dumps({"council": change}), encoding="utf-8")

    def preflight(*_):
        if point in ("headroom", "stage"):
            revoke()
        elif point == "lock_error":
            policy.lock_path(tmp_path, "test-r1").write_text("{", encoding="utf-8")
        return True

    def send(arm, prompt, cwd, result, **kw):
        if point == "ladder":
            revoke()
            raise arms._ArmUnavailable("第一級不可用")
        if point == "retry":
            result.exit, result.raw_stderr = 1, "429"
        elif point == "transport":
            # 通過派發包裝後，CLI 準備啟動時撤權。
            revoke()
            arms._run_codex_json(prompt, cwd, result, **kw)
        else:
            result.exit, result.verdict_text = 0, "檢查通過" * 500

    monkeypatch.setattr(arms, "_preflight_arm", preflight)
    monkeypatch.setattr(arms, "RATE_LIMIT_RETRY_S", 1)
    if point == "retry":
        monkeypatch.setattr(arms.time, "sleep", revoke)
    monkeypatch.setattr(arms, "_codex_env", lambda: {})
    monkeypatch.setattr(arms, "_resolve_trusted_binary", lambda *a: "fake")
    adapter = Mock(side_effect=send)
    monkeypatch.setattr(arms, "_run_one", adapter)
    code = council.main()
    assert code == (arms.EXIT_OK if point == "allow" else arms.EXIT_PAUSE)
    assert adapter.call_count == int(point in ("retry", "ladder", "transport", "allow"))
    observation.assert_called_once()
    rows, voided = policy._round_rows(tmp_path / policy.ROUND_LEDGER)
    assert len(rows) == 1
    assert voided == ({rows[0]["id"]} if point in ("headroom", "stage", "transport") else set())
    log = tmp_path / ".rsx/run/council/log.codex.jsonl"
    rec = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    if point != "allow":
        assert rec["status"] == "pause" and rec["phase"] == "PAUSE"
        assert rec["recovery"]["reason"] == ("policy_unverified" if point == "lock_error" else "policy_denied")
