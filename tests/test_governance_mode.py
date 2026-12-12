"""治理選擇與歷史鎖驗收。測試只寫臨時專案。"""
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sle_policy as policy


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(tmp_path / "global.json"))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    (tmp_path / ".rsx").mkdir()
    return tmp_path


def test_priority_and_resume(project, monkeypatch):
    def mode(*settings):
        return policy.resolve(project, list(settings))["policy"]["governance"]["mode"]

    assert mode() == "guarded"
    policy.global_path().write_text('{"governance":{"mode":"trust"}}', encoding="utf-8")
    assert mode() == "trust"
    policy.project_path(project).write_text('{"governance":{"mode":"guarded"}}', encoding="utf-8")
    assert mode() == "guarded"
    monkeypatch.setenv("SLE_POLICY_SET", '{"governance":{"mode":"trust"}}')
    assert mode() == "trust"
    assert mode("governance.mode=guarded") == "guarded"
    lock = policy.lock(project, "first")
    monkeypatch.delenv("SLE_POLICY_SET")
    assert mode() == "guarded"
    assert policy.resolve(project, run_id="first")["sha"] == lock["sha"]
    assert policy.lock(project, "first", reuse=True)["policy"]["governance"]["mode"] == "trust"
    with pytest.raises(policy.PolicyError):
        policy.lock(project, "first", ["governance.mode=guarded"])
    with pytest.raises(policy.PolicyError):
        mode("governance.mode=anything")


def test_old_lock_is_guarded(project):
    record = policy.lock(project, "legacy")
    del record["policy"]["governance"]
    for k in ("task_id", "task_digest", "started_at"):
        record.pop(k)
    record["sha"] = hashlib.sha256(json.dumps(record["policy"], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    path = policy.lock_path(project, "legacy")
    path.write_bytes(json.dumps(record).encode())
    before = path.read_bytes()
    policy.global_path().write_text('{"governance":{"mode":"trust"}}', encoding="utf-8")
    previous = policy.resolve(project, run_id="legacy")
    assert previous["policy"]["governance"]["mode"] == "guarded"
    assert previous["sha"] == record["sha"] and path.read_bytes() == before
    path.write_bytes(b"{")
    with pytest.raises(policy.PolicyError):
        policy.resolve(project, run_id="legacy")


def test_origin_cannot_be_moved(project):
    first = policy.lock(project, "case", ["governance.mode=trust"])
    second = policy.lock(project, "case-plan-r2", task_id="case")
    assert first["started_at"] == second["started_at"]
    assert policy.resolve(project, run_id="case-plan-r2")["policy"]["governance"]["mode"] == "trust"
    with pytest.raises(policy.PolicyError):
        policy.lock(project, "case-plan-r3", ["governance.mode=guarded"], task_id="case")
    with pytest.raises(policy.PolicyError):
        policy.lock(project, "case-plan-r2", reuse=True, task_id="other")
    path = policy.lock_path(project, "case")
    first["locked_at"] = "2030-01-01T00:00:00+00:00"
    path.write_text(json.dumps(first), encoding="utf-8")
    for key in ("case", "case-plan-r2"):
        with pytest.raises(policy.PolicyError):
            policy.resolve(project, run_id=key)
    path.rename(path.with_suffix(".missing"))
    with pytest.raises(policy.PolicyError):
        policy.resolve(project, run_id="case-plan-r2")


@pytest.mark.parametrize("mode", ["guarded", "trust"])
def test_followup_preserves_original_ceiling(project, mode):
    first = policy.lock(project, "original", ["governance.mode=" + mode, "research.min_seats=3",
                                             "consent.web_transfer=deny"], host="codex")
    policy.global_path().write_text('{"consent":{"web_transfer":"allow"},"research":{"min_seats":1}}', encoding="utf-8")
    second = policy.lock(project, "followup", task_id="original", host="claude")
    assert second["sha"] == first["sha"] and second["policy"]["research"]["min_seats"] == 3
    assert policy.dispatch_permission(second["policy"], "chatgpt", "review", cwd=project, run_id="followup")
    with pytest.raises(policy.PolicyError):
        policy.lock(project, "forbidden", ["research.min_seats=1"], task_id="original")


def test_revoked_consent_wins_over_stale_run(project, monkeypatch):
    policy.global_path().write_text('{"consent":{"web_transfer":"allow"}}', encoding="utf-8")
    monkeypatch.setenv("SLE_POLICY_SET", '{"consent":{"web_transfer":"allow"},"council":{"seats":{"claude":{"enabled":true}}}}')
    locked = policy.lock(project, "dispatch", host="codex")
    policy.global_path().write_text('{"consent":{"web_transfer":"deny"}}', encoding="utf-8")
    policy.project_path(project).write_text('{"council":{"seats":{"claude":{"enabled":false}}}}', encoding="utf-8")
    for seat in ("claude", "chatgpt"):
        assert policy.dispatch_permission(locked["policy"], seat, "plan", cwd=project, run_id="dispatch")
    assert policy.read_lock(policy.lock_path(project, "dispatch"))["sha"] == locked["sha"]


def test_legacy_defaults_are_not_serialized_under_old_digest(project):
    old = policy.lock(project, "early", ["governance.mode=trust"], host="codex")
    del old["policy"]["research"]["min_seats"]
    old["sha"] = hashlib.sha256(json.dumps(old["policy"], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    old["task_digest"] = policy._task_digest(old)
    path = policy.lock_path(project, "early")
    path.write_text(json.dumps(old), encoding="utf-8")
    before = path.read_bytes()
    policy.lock(project, "late", task_id="early")
    current = policy.resolve(project, run_id="late")
    assert current["sha"] == old["sha"] and current["policy"]["research"]["min_seats"] == 2
    assert path.read_bytes() == before


def test_unrelated_task_does_not_inherit_guarded_authority(project):
    first = project / ".rsx/run/guarded"
    first.mkdir(parents=True)
    policy.lock(project, first.name, host="codex")
    path = first / "ledger.jsonl"
    path.write_text("{}\n", encoding="utf-8")
    with pytest.raises(policy.PolicyError):
        policy.lock(project, "alias", ["governance.mode=trust"], task_id=first.name)
    policy.lock(project, "independent", ["governance.mode=trust"], host="codex")
    assert path.read_bytes().strip() == b"{}"
    assert policy.resolve(project, run_id=first.name)["policy"]["governance"]["mode"] == "guarded"


def test_no_trust_over_ledger(project):
    run = project / ".rsx/run/original"
    run.mkdir(parents=True)
    (run / "ledger.jsonl").write_text("{}\n", encoding="utf-8")
    with pytest.raises(policy.PolicyError):
        policy.lock(project, run.name, ["governance.mode=trust"])
    assert not policy.lock_path(project, run.name).exists()
