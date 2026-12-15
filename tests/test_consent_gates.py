"""授權閘門回歸（公開化第三批審查的 findings）：舊政策升級、全域拒絕不被專案推翻、計畫與派發同一條件、帳本席數不放寬。"""
from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import check_goal_ledger as L  # noqa: E402
import sle_policy  # noqa: E402
import web_seat_core  # noqa: E402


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


@pytest.mark.parametrize("mode", ["guarded", "trust"])
@pytest.mark.parametrize("locked_limit,live_limit", [(1, 3), (3, 1)])
def test_locked_round_limit_cannot_be_relaxed(world, mode, locked_limit, live_limit):
    g, proj = world
    locked = sle_policy.lock(proj, "r", ["governance.mode=" + mode,
                                         f"council.review.max_rounds.plan={locked_limit}"], host="codex")
    g.write_text(json.dumps({"council": {"review": {"max_rounds": {"plan": live_limit}}}}), encoding="utf-8")
    for n in (1, 2):
        why = sle_policy.check_round_budget(locked["policy"], proj, "plan", "r", n, "chatgpt-web", "review",
                                            grants_dir=proj / "no-grants")
        if n == 1:
            assert why is None
        else:
            assert "[ROUND-CAP]" in why and "上限 1 輪" in why


@pytest.mark.parametrize("required_first", [False, True])
def test_required_intersection_for_cli_and_web(world, monkeypatch, required_first):
    import web_seat
    import gemini_web_seat
    monkeypatch.setattr(gemini_web_seat, "main", lambda *_: pytest.fail("必要席不可用仍進入 adapter"))
    g, proj = world
    policy = {"consent": {"web_transfer": "allow"},
              "council": {"seats": {"chatgpt": {"required": required_first}},
                          "dispatch": {"chatgpt": {"plan":"merged","ship":"merged","review":"split","drift_hunt":"split","muse":"split"},"gemini_web": {"review": "split"}}}}
    g.write_text(json.dumps(policy), encoding="utf-8")
    locked = sle_policy.lock(proj, "r", host="codex")
    policy["council"]["seats"]["chatgpt"]["required"] = not required_first
    g.write_text(json.dumps(policy), encoding="utf-8")
    obs = {"policy_run_id": "r", "cli": {"claude": {"status": "available"}},
           "web": {"chatgpt": {"bridge_status": "unavailable"}, "gemini_web": {"bridge_status": "ready"}}}
    probes = []

    def observe(*a, **kw):
        probes.append(kw["probe_web"])
        return dict(obs)

    monkeypatch.setattr(sle_policy, "live_resource_observation", observe)
    args = dict(host="codex", run_id="r", cwd=proj)
    resolved = {}
    cli = sle_policy.check_cli_dispatch(locked["policy"], "claude", "review", resolved=resolved, **args)
    assert resolved["resource_observation"] == obs
    assert cli.kind == "pause" and "required" in cli and probes == [["chatgpt"]]
    web = sle_policy.check_web_dispatch(locked["policy"], "gemini_web", "review", False, "review",
                                        resource_observation=obs, **args)
    assert "required" in web
    rc, output = web_seat.call_captured(lambda: web_seat.main(["gemini_web", "dispatch", "--cwd", str(proj), "--command", "review", "--stage", "review",
                        "--policy-run-id", "r", "--policy-stage", "review", "--policy-host", "codex"]))
    assert rc == 4 and "required" in output and len(probes) == 2 and "chatgpt" in probes[-1]
    obs["web"]["chatgpt"]["bridge_status"] = "ready"
    assert sle_policy.check_cli_dispatch(locked["policy"], "claude", "review", **args) is None
    assert sle_policy.check_web_dispatch(locked["policy"], "gemini_web", "review", False, "review",
                                          resource_observation=obs, **args) is None


def test_live_web_form_fallback_and_last_local_check(world, monkeypatch):
    g, proj = world
    policy = {"consent": {"web_transfer": "allow"}, "council": {"dispatch": {"chatgpt": {"review": "split"}, "gemini_web": {"review":"fallback"}}}}
    g.write_text(json.dumps(policy), encoding="utf-8")
    monkeypatch.setenv("SLE_POLICY_SET", json.dumps(policy))
    locked = sle_policy.lock(proj, "r", host="codex")
    for key, value in {"SHA": locked["sha"], "RUN_ID": "r", "STAGE": "review",
                       "COMMAND": "review", "HOST": "codex"}.items():
        monkeypatch.setenv("SLE_POLICY_" + key, value)
    monkeypatch.delenv("SLE_RESOURCE_OBSERVATION", raising=False)
    monkeypatch.setattr(sle_policy, "live_resource_observation", lambda *a, **kw: pytest.fail("送出權檢查重複探測"))
    a = SimpleNamespace(cwd=proj, command="review", stage="review", policy_seat="chatgpt")
    with web_seat_core.gateway_dispatch_context(), web_seat_core._operation(a):
        web_seat_core._check_send_permission()
        policy["council"]["dispatch"]["chatgpt"] = {"review": "fallback", "plan": "split"}
        g.write_text(json.dumps(policy), encoding="utf-8")
        with pytest.raises(ValueError, match="policy_denied"):
            web_seat_core._check_send_permission()
    obs = {"policy_run_id": "r", "cli": {"claude": {"status": "available"}},
           "web": {"chatgpt": {"bridge_status": "ready"}}}

    def check(command="review", stage="review"):
        return sle_policy.check_web_dispatch(locked["policy"], "chatgpt", command, False, stage,
                                              host="codex", run_id="r", cwd=proj, resource_observation=obs)
    assert check() and check("review+drift_hunt", "plan")
    obs["cli"]["claude"]["status"] = "exhausted"
    assert check() is None
    obs["hard_pauses"] = ["blocked"]
    assert check()


def test_supplement_rechecks_required_seat_without_probing_inside_claim(world, monkeypatch):
    from datetime import datetime, timezone
    g, proj = world
    g.write_text('{"consent":{"web_transfer":"allow"},"council":{"dispatch":{"chatgpt": {"plan":"merged","ship":"merged","review":"split","drift_hunt":"split","muse":"split"}}}}', encoding="utf-8")
    locked = sle_policy.lock(proj, "r", host="codex")
    state = {"provider": "chatgpt", "request": {"stage": "review", "command": "review"},
             "policy_run_id": "r", "policy_sha": locked["sha"]}
    g.write_text('{"consent":{"web_transfer":"allow"},"council":{"dispatch":{"chatgpt": {"plan":"merged","ship":"merged","review":"split","drift_hunt":"split","muse":"split"}},"seats":{"chatgpt":{"required":true}}}}',
                 encoding="utf-8")
    obs = {"policy_run_id": "r", "schema": "sle-resource-observation/v1",
           "observed_at": datetime.now(timezone.utc).isoformat(), "web": {"chatgpt": {"bridge_status": "ready"}}}
    monkeypatch.setattr(sle_policy, "live_resource_observation", lambda *a, **kw: obs)
    a = SimpleNamespace(cwd=proj)
    with web_seat_core._operation(a):
        web_seat_core.check_research_supplement(proj, state, a, "extra", ValueError)
        monkeypatch.setattr(sle_policy, "live_resource_observation", lambda *a, **kw: pytest.fail("重複探測"))
        web_seat_core._check_send_permission(state)
        obs["observed_at"] = "2000-01-01T00:00:00+00:00"
        with pytest.raises(ValueError, match="stale"):
            web_seat_core._check_send_permission(state)


def test_ledger_seats_never_loosen():
    assert L._led_seats([{"event": "start"}]) == 2
    assert L._led_seats([{"event": "start", "required_seats": 3}]) == 3
    assert all(L._led_seats([{"event": "start", "required_seats": v}]) == 2 for v in (0, 4, True, "1", None))


@pytest.mark.parametrize("seat", ["chatgpt", "gemini_web"])
@pytest.mark.parametrize("change", ["consent", "seat", "stage"])
def test_revoked_web_dispatch_and_followup(world, monkeypatch, seat, change):
    g, proj = world
    policy = {"consent": {"web_transfer": "allow"}, "council": {"dispatch": {seat: {"review": "split"}}}}
    g.write_text(json.dumps(policy), encoding="utf-8")
    lock = sle_policy.lock(proj, "old")
    for key, value in {"SHA": lock["sha"], "RUN_ID": "old", "STAGE": "review",
                       "COMMAND": "review", "HOST": "codex"}.items():
        monkeypatch.setenv("SLE_POLICY_" + key, value)
    monkeypatch.delenv("SLE_RESOURCE_OBSERVATION", raising=False)
    args = SimpleNamespace(cwd=proj, stage="review", command="review", policy_seat=seat, dispatch_id="review-0001")
    state = {"provider": seat, "request": {"stage": "review"}, "policy_run_id": "old"}
    with web_seat_core.gateway_dispatch_context():
        assert web_seat_core.authorize_dispatch(args, seat) is None
        web_seat_core.check_research_supplement(proj, state, args, "extra", ValueError)

        @contextlib.contextmanager
        def revoke_on_lock(*_):
            if change == "consent":
                policy["consent"]["web_transfer"] = "deny"
            elif change == "seat":
                policy["council"]["seats"] = {seat: {"enabled": False}}
            else:
                policy["council"]["dispatch"][seat]["review"] = "off"
            g.write_text(json.dumps(policy), encoding="utf-8")
            yield True

        result, code = web_seat_core.run_dispatch(
            args, lock=revoke_on_lock, holder_pid=lambda *_: None, tracking=lambda *_: contextlib.nullcontext(),
            handler=lambda: pytest.fail("等待鎖時撤權仍送出"))
        assert code == 4 and "policy_denied" in result["error"]
        assert web_seat_core.authorize_dispatch(args, seat)
        with pytest.raises(ValueError, match="policy_denied"):
            web_seat_core.check_research_supplement(proj, state, args, "extra", ValueError)
    assert sle_policy.resolve(proj, run_id="old")["sha"] == lock["sha"]


@pytest.mark.parametrize("change", [{"seats": {"claude": {"enabled": False}}},
                                    {"dispatch": {"claude": {"review": "off"}}}])
def test_cli_revocation_preserves_model_lock(world, change):
    g, proj = world
    lock = sle_policy.lock(proj, "old")
    obs = {"cli": {"claude": {"status": "unknown"}}, "web": {}}

    def denial():
        return sle_policy.check_cli_dispatch(lock["policy"], "claude", "review", host="codex",
                                             cwd=str(proj), run_id="old", resource_observation=obs)
    assert not denial()
    g.write_text(json.dumps({"council": change}), encoding="utf-8")
    assert "關閉" in (denial() or "")
    assert sle_policy.resolve(proj, run_id="old")["policy"]["council"]["models"] == lock["policy"]["council"]["models"]


@pytest.mark.parametrize("profile", ["chatgpt-web", "gemini-web"])
@pytest.mark.parametrize("supplement", [False, True])
def test_revocation_after_staging(tmp_path, monkeypatch, profile, supplement):
    from _world import World, gem, gem_collect, gem_reply, gem_supplement, gpt, gpt_collect, gpt_reply, gpt_supplement
    w = World(tmp_path, monkeypatch)
    did = "review-revoke01" if profile == "chatgpt-web" else "gemini-revoke01"
    if supplement:
        assert w.web_dispatch(profile, "review", "design", did)[0] == 0
        if profile == "chatgpt-web":
            req = gpt.load_state(w.cwd, did)["request"]
            out, _ = gpt_collect(w, did, gpt_reply(req, "NEED_EVIDENCE"), rid="reply-" + did)
        else:
            out, _ = gem_collect(w, did, gem_reply(gem._load(w.cwd, did), "NEED_EVIDENCE"))
        assert out["outcome"] == "NEED_EVIDENCE"
    claim = "claim_supplement_send" if supplement else "claim_dispatch_send"
    original = getattr(L, claim)

    def revoke(*args, **kwargs):
        assert sle_policy.global_path() == tmp_path / "_none.json"
        (tmp_path / "_none.json").write_text('{"consent":{"web_transfer":"deny"}}', encoding="utf-8")
        return original(*args, **kwargs)
    monkeypatch.setattr(L, claim, revoke)
    if supplement:
        extra = w.cwd / "docs" / "extra.md"
        extra.write_text("extra evidence", encoding="utf-8")
        code, out = (gpt_supplement if profile == "chatgpt-web" else gem_supplement)(w, did, extra)
        assert w.res(did)["supplements"][-1]["state"] == "not_sent"
    else:
        code, out = w.web_dispatch(profile, "review", "design", did)
        assert w.res(did)["state"] == "not_sent"
    assert code != 0 and "policy_denied" in str(out)
    assert len(w.bridge.sends) + len(w.ego.sent()) == int(supplement)


def test_research_host_baseline_and_withdrawn_fallback(world, monkeypatch):
    g, proj = world
    policy = {"consent": {"cli_fallback": "allow"}}
    g.write_text(json.dumps(policy), encoding="utf-8")
    sle_policy.lock(proj, "r")
    obs = {"policy_run_id": "r", "cli": {"claude": {"status": "available"}, "gemini": {"status": "exhausted"}}}
    monkeypatch.setattr(sle_policy, "live_resource_observation", lambda *a, **kw: obs)
    rows = [{"event_id": "e", "seat_id": "claude-cli"}]

    def order():
        return sle_policy.research_order(proj, "r", "codex", "review", rows, 2)

    def denied(snapshot):
        return sle_policy.research_order_problem(snapshot, "codex", "review", "r", "codex-subagent")
    prior = order()
    assert not denied(prior)
    policy["consent"]["cli_fallback"] = "deny"
    g.write_text(json.dumps(policy), encoding="utf-8")
    with pytest.raises(sle_policy.PolicyError, match="cli_fallback"):
        order()
    assert not denied(prior)
    policy["council"] = {"seats": {"gemini": {"enabled": False}}}
    g.write_text(json.dumps(policy), encoding="utf-8")
    assert not denied(order())
    policy["council"]["seats"]["claude"] = {"enabled": False}
    rows.clear()
    g.write_text(json.dumps(policy), encoding="utf-8")
    assert not denied(order())


# ---- 席位與降級通用化（最終收尾）----
import direct_seat  # noqa: E402




@pytest.mark.parametrize("mode", ["guarded", "trust"])
@pytest.mark.parametrize("withdraw", ["global", "project"])
def test_active_school_revocation_overrides_stale_settings(world, monkeypatch, mode, withdraw):
    g, proj = world
    files = {"global": g, "project": sle_policy.project_path(proj)}
    allow = {"consent": {"cli_fallback": "allow"}, "council": {"fallback": {"custom_backends": ["school-agent"]}}}
    for path in files.values():
        path.write_text(json.dumps(allow), encoding="utf-8")
    monkeypatch.setenv("SLE_POLICY_SET", json.dumps(allow))
    locked = sle_policy.lock(proj, "r", ["governance.mode=" + mode], host="codex")
    monkeypatch.setattr(sle_policy, "live_resource_observation", lambda *a, **kw: {"policy_run_id": "r"})

    def order():
        return sle_policy.research_order(proj, "r", "codex", "review", [], 2, admitted=set())

    before = order()
    assert before["registered"]
    direct_seat._require_registered_backend(proj, "school-agent")
    files[withdraw].write_text('{"council":{"fallback":{"custom_backends":[]}}}', encoding="utf-8")
    assert not order()["registered"]
    with pytest.raises(SystemExit, match="custom_backends"):
        direct_seat._require_registered_backend(proj, "school-agent")
    current = sle_policy.resolve(proj, ['council.fallback.custom_backends=["school-agent"]'], active=True)
    assert sle_policy.fallback_ladder(current["policy"]) == ["host-subagent"]
    assert before["registered"] and sle_policy.resolve(proj, run_id="r")["sha"] == locked["sha"]


def test_active_registration_cannot_hide_invalid_layer(world, monkeypatch):
    g, proj = world
    g.write_text('{"council":{"fallback":{"custom_backends":[]}}}', encoding="utf-8")
    monkeypatch.setenv("SLE_POLICY_SET", '{"council":{"fallback":{"custom_backends":["unknown"]}}}')
    with pytest.raises(sle_policy.PolicyError, match="custom_backends"):
        sle_policy.resolve(proj, active=True)


def test_active_required_seat_survives_old_run_setting(world, monkeypatch):
    g, proj = world
    g.write_text('{"council":{"dispatch":{"chatgpt": {"plan":"merged","ship":"merged","review":"split","drift_hunt":"split","muse":"split"}},"seats":{"chatgpt":{"required":true}}}}', encoding="utf-8")
    monkeypatch.setenv("SLE_POLICY_SET", '{"council":{"seats":{"chatgpt":{"required":false}}}}')
    assert sle_policy.resolve(proj, active=True)["policy"]["council"]["seats"]["chatgpt"]["required"]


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
    del pol["governance"]  # 當時尚未引入治理模式與任務摘要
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


def test_bound_dispatch_host(world):
    _, root = world
    lock = sle_policy.lock(root, "origin", host="codex")
    kw = dict(cwd=root, run_id="origin", host="claude")
    with pytest.raises(sle_policy.PolicyError, match="派發宿主"):
        sle_policy.check_cli_dispatch(lock["policy"], "codex", "review", **kw)
    with pytest.raises(sle_policy.PolicyError, match="派發宿主"):
        sle_policy.check_web_dispatch(lock["policy"], "chatgpt", "review", False, "review", **kw)
    sle_policy.require_dispatch_host({}, "claude")
    next_lock = sle_policy.lock(root, "next", task_id="origin", host="claude")
    sle_policy.require_dispatch_host(next_lock, "claude")


@pytest.mark.parametrize("mode,uncertain", [("split", False), ("split", True), ("fallback", False)])
def test_parallel_web_seats(world, mode, uncertain):
    _, root = world
    sle_policy.lock(root, "dual", ["governance.mode=trust", "council.seats.chatgpt.enabled=true",
                    "council.dispatch.chatgpt.ship=split", "council.seats.gemini_web.enabled=true", "council.dispatch.gemini_web.ship=" + mode,
                    "consent.web_transfer=allow"], host="codex")
    def start(seat, did):
        req = dict(dispatch_id=did, command="review", change="merge", stage="ship", round=1,
                   target_repo="test/test", head_sha="a"*40)
        state = dict(request=req, provider=seat, policy_run_id="dual", send_state="sent", send_uncertain=uncertain)
        web_seat_core.create_state(root, state, ValueError, seat)
    with web_seat_core.gateway_dispatch_context(natural=True):
        start("chatgpt", "test-first")
        with pytest.raises(ValueError, match="尚待對帳"):
            start("chatgpt", "test-duplicate")
        if mode == "split" and not uncertain:
            start("gemini_web", "test-parallel")
        else:
            with pytest.raises(ValueError, match="尚待對帳"):
                start("gemini_web", "test-fallback")


@pytest.mark.parametrize("kind,code", [("usage", 2), ("unavailable", 3)])
def test_research_refusal_links_original(world, monkeypatch, kind, code):
    import council
    import council_arms
    import hashlib
    import research_cli
    _, root = world
    lock = sle_policy.lock(root, "refusal", ["governance.mode=trust"], host="codex")
    prompt = root / "question.md"
    prompt.write_bytes("判準".encode())
    did = "direct-offline-refusal"
    monkeypatch.setattr(council_arms, "DISPATCH", council_arms.DISPATCH.copy())
    monkeypatch.setattr(council_arms, "POLICY_RESULT", None)
    monkeypatch.setenv("SLE_RESEARCH_DISPATCH_ID", did)
    monkeypatch.setenv("SLE_POLICY_RUN_ID", "refusal")
    monkeypatch.setenv("SLE_POLICY_SHA", lock["sha"])
    monkeypatch.setattr(sle_policy, "check_cli_dispatch", lambda *a, **k: sle_policy.Denial("測例拒送", kind))
    monkeypatch.setattr(sys, "argv", ["council.py", "--arm", "gemini", "--cwd", str(root),
        "--policy-host", "codex", "--policy-run-id", "refusal", "--command", "review",
        "--policy-stage", "review", "--prompt-file", str(prompt), "--scan-root", str(root)])
    assert council.main() == code
    row = research_cli._terminal(root, "gemini", did)
    assert row["exit"] == code and row["policy_sha"] == lock["sha"] and row["phase"] == "policy_gate"
    assert row["research"] == dict(dispatch_id=did, host="codex", prompt_sha256=hashlib.sha256(prompt.read_bytes()).hexdigest())
