"""授權閘門回歸（公開化第三批審查的 findings）：舊政策升級、全域拒絕不被專案推翻、計畫與派發同一條件、帳本席數不放寬。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import check_goal_ledger as L  # noqa: E402
import sle_policy  # noqa: E402


@pytest.fixture
def world(tmp_path, monkeypatch):
    g = tmp_path / "global.json"
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(g))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    proj = tmp_path / "proj"
    (proj / ".rsx").mkdir(parents=True)
    return g, proj


def test_legacy_confirmed_true_still_loads_and_web_stays_off(world):
    g, proj = world
    g.write_text(json.dumps({"setup": {"confirmed": True}}), encoding="utf-8")
    pol = sle_policy.resolve(str(proj))["policy"]
    assert pol["consent"]["web_transfer"] == "unasked"
    plan = sle_policy.dispatch_plan(pol, "ship", "claude")
    assert "chatgpt" not in plan["web"] and "gemini_web" not in plan["web"]


def test_global_deny_cannot_be_flipped_by_project(world):
    g, proj = world
    g.write_text(json.dumps({"consent": {"web_transfer": "deny"}}), encoding="utf-8")
    (proj / ".rsx" / "policy.json").write_text(json.dumps({"consent": {"web_transfer": "allow"}}), encoding="utf-8")
    assert sle_policy.resolve(str(proj))["policy"]["consent"]["web_transfer"] == "deny"
    assert sle_policy.resolve(str(proj), sets=['consent.web_transfer="allow"'])["policy"]["consent"]["web_transfer"] == "allow"


def test_ledger_seats_never_loosen():
    assert L._led_seats([{"event": "start"}]) == 2
    assert L._led_seats([{"event": "start", "required_seats": 3}]) == 3
    assert all(L._led_seats([{"event": "start", "required_seats": v}]) == 2 for v in (0, 4, True, "1", None))


# ---- 席位與降級通用化（最終收尾）----
import direct_seat  # noqa: E402




def test_school_backend_not_used_unless_registered(world):
    g, proj = world
    g.write_text(json.dumps({}), encoding="utf-8")
    called = []
    from types import SimpleNamespace
    a = SimpleNamespace(cwd=proj, run_id="r1", policy_digest="0" * 64, profile=["school-agent", "claude-subagent"])
    out = direct_seat.admit(a, probe=lambda n: (called.append(n), (True, "fixture"))[1])
    assert "school-agent" not in called and out["qualified"] == ["claude-subagent"], "沒登記學校 LLM：不探測、不納入"
    g.write_text(json.dumps({"council": {"fallback": {"custom_backends": ["school-agent"]}}}), encoding="utf-8")
    out = direct_seat.admit(a, probe=lambda n: (True, "fixture"))
    assert out["qualified"] == ["school-agent", "claude-subagent"], "已登記：照舊可用（個人環境不退化）"


def test_fallback_ladder_by_config(world):
    g, proj = world
    g.write_text(json.dumps({"consent": {"cli_fallback": "allow"}}), encoding="utf-8")
    pol = sle_policy.resolve(str(proj))["policy"]
    assert sle_policy.fallback_ladder(pol) == ["host-subagent"]
    assert sle_policy.dispatch_plan(pol, "ship", "claude")["fallback_ladder"] == ["host-subagent"]
    g.write_text(json.dumps({"consent": {"cli_fallback": "allow"}, "council": {"fallback": {"custom_backends": ["school-agent"]}}}), encoding="utf-8")
    assert sle_policy.fallback_ladder(sle_policy.resolve(str(proj))["policy"]) == ["host-subagent", "school-agent"]


def test_single_resource_user_gets_same_origin_subagent(world):
    g, proj = world
    off = {p: {"enabled": False} for p in ("claude", "codex", "gemini", "chatgpt", "gemini_web")}
    g.write_text(json.dumps({"council": {"seats": off}}), encoding="utf-8")
    pol = sle_policy.resolve(str(proj))["policy"]
    for stage in ("review", "drift_hunt", "ship"):
        plan = sle_policy.dispatch_plan(pol, stage, "claude")
        assert plan["dispatch_status"] == "subagent-only" and plan["baseline_seat"]["heterogeneous"] is False


@pytest.mark.parametrize("n", [1, 2, 3])
def test_new_ledger_locks_policy_seats_through_real_entrypoints(world, n, capsys):
    g, proj = world
    g.write_text(json.dumps({"research": {"min_seats": n}}), encoding="utf-8")
    run = proj / ".rsx" / "run" / "g1"
    assert L.main(["start", "--run", str(run), "--cwd", str(proj)]) in (0, None)
    start = json.loads((run / "ledger.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert start.get("required_seats", 2) == n and L._run_seats(run) == n
    capsys.readouterr()
    L.main(["check", "--run", str(run), "--cwd", str(proj)])
    assert f"0／{n} 席" in capsys.readouterr().out
    if n > 1:  # 明示值不得低於政策
        assert L.main(["start", "--run", str(proj / ".rsx" / "run" / "g2"), "--cwd", str(proj), "--required-seats", str(n - 1)]) == 2


def test_legacy_ledger_keeps_two_seats_even_if_policy_says_one(world, capsys):
    g, proj = world
    g.write_text(json.dumps({"research": {"min_seats": 1}}), encoding="utf-8")
    run = proj / ".rsx" / "run" / "old"
    run.mkdir(parents=True)
    (run / "ledger.jsonl").write_text(json.dumps({"event": "start", "ts": "2026-01-01T00:00:00+00:00", "goal": "old"}) + "\n", encoding="utf-8")
    assert L._run_seats(run) == 2
    L.main(["check", "--run", str(run), "--cwd", str(proj)])
    assert "0／2 席" in capsys.readouterr().out


def test_old_lock_without_new_keys_still_reusable(world):
    g, proj = world
    lp = sle_policy.lock_path(str(proj), "oldrun")
    lp.parent.mkdir(parents=True, exist_ok=True)
    pol = sle_policy.resolve(str(proj))["policy"]
    del pol["council"]["fallback"]  # 模擬升級前的鎖：沒有這個新鍵
    import hashlib
    sha = hashlib.sha256(json.dumps(pol, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    lp.write_text(json.dumps({"run_id": "oldrun", "policy": pol, "sha": sha, "sources": {}, "provenance": {}}), encoding="utf-8")
    got = sle_policy.resolve(str(proj), run_id="oldrun")
    assert got["sha"] == sha and got["policy"]["council"]["fallback"]["custom_backends"] == []


def test_start_without_cwd_derives_project_policy(world):
    g, proj = world
    g.write_text(json.dumps({"research": {"min_seats": 3}}), encoding="utf-8")
    run = proj / ".rsx" / "run" / "g9"
    assert L.main(["start", "--run", str(run)]) in (0, None)
    assert L._run_seats(run) == 3, "照文件省略 --cwd 也要從帳本路徑推回專案政策"
    other = proj.parent / "decoy"
    (other / ".rsx").mkdir(parents=True)
    assert L.main(["start", "--run", str(proj / ".rsx" / "run" / "g10"), "--cwd", str(other)]) == 2, "--cwd 指到別的專案要拒絕"


def test_unregistered_backend_blocked_at_dispatch(world):
    g, proj = world
    with pytest.raises(SystemExit):
        direct_seat._require_registered_backend(proj, "school-agent")
    direct_seat._require_registered_backend(proj, "claude-subagent")  # 宿主子代理不受這個限制


def test_fallback_only_with_empty_ladder_pauses():
    pol = sle_policy.defaults()
    pol = json.loads(json.dumps(pol))
    pol["consent"]["cli_fallback"] = "allow"
    pol["consent"]["web_transfer"] = "deny"
    obs = {"cli": {"codex": {"status": "exhausted"}, "gemini": {"status": "exhausted"}, "claude": {"status": "unknown"}}, "web": {}}
    assert sle_policy.dispatch_plan(pol, "review", "claude", obs)["dispatch_status"] == "fallback-only"
    plan = sle_policy.dispatch_plan(pol, "review", "claude", obs, subagent_available=False)
    assert plan["dispatch_status"] == "PAUSE" and plan["fallback_ladder"] == [], plan["dispatch_status"]


def test_invalid_lock_refuses_instead_of_falling_back(world):
    g, proj = world
    lp = sle_policy.lock_path(str(proj), "badrun")
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text("{壞掉", encoding="utf-8")
    from types import SimpleNamespace
    ns = SimpleNamespace(run=proj / ".rsx" / "run" / "gx", cwd=proj, required_seats=None)
    assert L._start_seats(ns, "badrun", "0" * 64) is None, "鎖在但壞：不得退回現行政策"
    with pytest.raises(SystemExit):
        direct_seat.admit(SimpleNamespace(cwd=proj, run_id="badrun", policy_digest="0" * 64, profile=["claude-subagent"]),
                          probe=lambda n: (True, "x"))
