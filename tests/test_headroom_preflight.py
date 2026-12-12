"""離線注入 Headroom 查詢故障，執行真實派發與記帳判斷，不啟動路由或供應者。"""
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import council_arms as arms
import sle_policy as policy
import sle_recovery as recovery


@pytest.fixture
def probe(tmp_path, monkeypatch):
    (tmp_path / ".rsx").mkdir()
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(tmp_path / "global.json"))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    monkeypatch.setenv("SLE_POLICY_SHA", "a" * 64)
    monkeypatch.setenv("SLE_POLICY_RUN_ID", "test-plan-r1")
    monkeypatch.setattr(arms.council_shared, "ROUTE_SSOT", __file__)
    monkeypatch.setattr(arms, "_resolve_trusted_binary", lambda name: "pwsh")
    monkeypatch.setattr(arms, "COMMAND", "drift_hunt")
    monkeypatch.setattr(arms, "DISPATCH", dict(arms.DISPATCH))
    capture = Mock()
    provider = Mock(side_effect=AssertionError("預檢未過，禁止派送"))
    monkeypatch.setattr(arms, "_run_capture", capture)
    monkeypatch.setattr(arms, "_run_rung", provider)
    yield capture
    provider.assert_not_called()


def _run(root):
    arms.DISPATCH["dispatch_id"] = ""
    code = arms.run_arm("codex", "p", root, enforce_recovery=True)
    log = root / ".rsx/run/council/log.codex.jsonl"
    row = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert row["exit"] == code and row["rungs"] == []
    return row


def test_first_probe_timeout_spends_attempt_without_freezing_run(tmp_path, probe):
    probe.side_effect = subprocess.TimeoutExpired("status", 30)
    args = (policy.defaults(), tmp_path, "plan", "test", 1, "codex", "drift_hunt")
    for _ in range(2):
        assert policy.check_round_budget(*args) is None
        row = _run(tmp_path)
        assert row["status"] == "unavailable" and row["exit"] == arms.EXIT_UNAVAILABLE
        assert row["recovery"]["reason"] == "TimeoutExpired"
        assert not recovery.is_global_hard_block(row)
        assert recovery.classify(row) == "RETRYABLE"
    assert policy.check_round_budget(*args).kind == "exhausted"
    assert probe.call_count == 2
    failures, brakes = policy._run_resource_events(tmp_path, "test-plan-r1", "plan")
    assert not brakes and failures["codex"]["count"] == 2


_unhealthy = (0, '{"status":"not_ok"}', "", 1)
_timeout = subprocess.TimeoutExpired("probe", 30)


@pytest.mark.parametrize("responses", [
    [OSError("probe")],
    [_unhealthy, _timeout, _unhealthy],
    [_unhealthy, (0, '{"status":"ok"}', "", 2), _timeout],
])
def test_other_failures_still_pause(tmp_path, probe, responses):
    probe.side_effect = responses
    row = _run(tmp_path)
    assert probe.call_count == len(responses)
    assert row["exit"] == arms.EXIT_PAUSE and recovery.is_global_hard_block(row)
    assert row["status"] == "pause" and row["phase"] == "PAUSE"
