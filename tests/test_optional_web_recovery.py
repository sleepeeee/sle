"""Exercise the real JS boundary, Trust packets, shared lock and fallback without network calls."""
from datetime import datetime, timezone
import base64
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_goal_ledger as ledger
import direct_seat as seat
import gemini_web_seat as gem
import research_cli
import sle_policy as policy
import sle_recovery as recovery
import web_seat as gateway
import web_seat_core as web


@pytest.mark.parametrize("failure", ["open", "enter"])
def test_budget_error_stage(tmp_path, failure):
    if not shutil.which("node"):
        pytest.skip("Node required to execute the browser adapter")
    payload = {"action": "dispatch", "taskspace": "test", "prompt": "test"}
    fixture = """
const listTaskSpaces = async () => [{name:"test", id:7}];
const full = () => { throw Error("Page budget reached (8/8)"); };
const noop = async () => {};
const taskSpace = async () => ({spaceId:7, pages:async () => [],
  newPage:async () => {
    if (process.argv[2] === "open") full();
    return {label:"p8", url:async () => "https://gemini.google.com/app", title:noop,
      snapshot:async () => "textbox Gemini", evaluate:async () => "Ask Gemini",
      focus:noop, keyboard:{press:noop, paste:noop}, press:full};
  }});
"""
    script = tmp_path / "bridge.mjs"
    script.write_text(fixture + gem._EGO_JS.replace("__PAYLOAD_B64__", base64.b64encode(json.dumps(payload).encode()).decode()),
                      encoding="utf-8")
    output = subprocess.check_output(["node", str(script), failure], text=True, timeout=8)
    result = json.loads(base64.b64decode(output.split("SLE_RESULT:")[1]))
    assert result["taskspace_id"] == 7 and result["error"] == "Page budget reached (8/8)"
    if failure == "open":
        assert gem._pre_input(result) and result["operation"] == "new_page" and "page" not in result
        assert result["reason"] == "web_page_budget_exhausted"
    else:
        assert not gem._pre_input(result) and result["page"] == "p8" and not result.get("reason")
        assert not gem._pre_input(dict(result, error="taskspace_missing"))


@pytest.mark.parametrize("failure", ["capacity", "legacy", "waiting_for_url", "original_page_missing", "pending", "backup_ready"])
def test_trust_muse_fallback(tmp_path, monkeypatch, failure):
    run = tmp_path / ".rsx/run/first"
    run.mkdir(parents=True)
    web.council_dir(tmp_path).mkdir()
    for name in ("evidence", "prompt"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    config = tmp_path / "global.json"
    config.write_text(json.dumps({"consent": {"web_transfer":"allow", "cli_fallback":"allow"},
                                  "council":{"seats":{"gemini":{"enabled":False}}}}), encoding="utf-8")
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(config))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    monkeypatch.delenv("SLE_POLICY_STATIC_RESOURCES", raising=False)
    locked = policy.lock(tmp_path, run.name, ["governance.mode=trust"], host="codex")
    monkeypatch.setattr(gateway, "_probe", lambda *_: dict(status="ready", reason=None, elapsed_ms=0))
    parse = seat._parser().parse_args
    scope = ["--cwd", str(tmp_path), "--run", str(run), "--kind", "muse", "--stage", "design",
             "--round", "1", "--prompt-file", str(tmp_path / "prompt"), "--evidence", str(tmp_path / "evidence")]
    calls = []
    def fake_cli(argv, **kw):
        did = kw["env"]["SLE_RESEARCH_DISPATCH_ID"]
        calls.append(did)
        body = Path(argv[argv.index("--prompt-file")+1]).read_bytes()
        reply = "先比較兩次測量的差異。"
        row = dict(status="ok", exit=0, arm="claude", command="muse", event_id="e", dispatch_id="cli",
                   policy_run_id=run.name, policy_sha=locked["sha"], native_context="independent",
                   native_model="claude-sonnet-5-5", native_report_sha256=hashlib.sha256(reply.encode()).hexdigest(),
                   research=dict(host="codex", dispatch_id=did, prompt_sha256=hashlib.sha256(body).hexdigest()),
                   isolation=dict(write_restriction_requested=True))
        (web.council_dir(tmp_path)/"log.claude.jsonl").write_text(json.dumps(row)+"\n", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout=reply + "\n")
    with monkeypatch.context() as patch:
        patch.setattr(research_cli.subprocess, "run", fake_cli)
        cli = seat.run(parse(["run", *scope, "--profile", "claude-cli"]))
    did = "first-web-attempt"
    def bridge(action, **kwargs):
        if action == "collect":
            assert failure in ("waiting_for_url", "original_page_missing")
            assert kwargs["recover_space"] == 7 and kwargs["page_label"] == "p3"
            return dict(status="pending", error=failure)
        assert action == "dispatch"
        calls.append(did)
        result = dict(status="error", error="Page budget reached (8/8)")
        if failure == "capacity":
            result.update(stage="pre_input", reason="web_page_budget_exhausted", operation="new_page", taskspace_id=9)
        elif failure not in ("legacy", "pending", "backup_ready"):
            result.update(conv_url=gem.GEMINI_URL, taskspace_id=7, page="p3")
        return result
    monkeypatch.setattr(gem, "_run_ego", bridge)
    args = parse(["web-dispatch", *scope, "--profile", "gemini-web", "--dispatch-id", did, "--host", "codex",
                  "--mission", "study", "--task", "test", "--focus", "blind", "--target-repo", "test/test",
                  "--head-sha", "a"*40, "--sle-sha", "b"*40])
    rc, out = gateway.call_captured(lambda: seat.web_dispatch(args, probe=lambda _: (True, "fixture")))
    state = gem._load(tmp_path, did)
    collect = gem.parser().parse_args(["collect", "--cwd", str(tmp_path), "--dispatch-id", did, "--until-deadline"])
    def finish_host_seat():
        host = seat.preflight(parse(["preflight", *scope, "--profile", "codex-subagent"]))
        order = host["evidence_objects"][-1]["research_order"]
        assert order["states"]["claude"] == "used" and order["required"] == 2 and len(order["prior"]) == 1
        started = datetime.now(timezone.utc).isoformat()
        report = tmp_path / "host.md"
        report.write_text("先檢查有沒有獨立的對照資料。", encoding="utf-8")
        returned = seat.from_host_agent(parse(["from-host-agent", *scope, "--profile", "codex-subagent",
            "--dispatch-id", host["dispatch_id"], "--agent-type", "verifier", "--agent-id", "fresh-context",
            "--model", "fixture-model", "--started", started, "--report", str(report)]))
        assert returned["status"] == "finished_unrecorded" and calls == [cli["dispatch_id"], did]
        assert Path(returned["report"]).read_bytes() == report.read_bytes()
        with ledger._ledger_lock(run) as authority:
            rows = authority["reservations"]
            assert rows[cli["dispatch_id"]]["state"] == rows[host["dispatch_id"]]["state"] == "finished_unrecorded"
            assert set(ledger._unsettled_reservations(authority)) == (set() if failure == "capacity" else {did})
            assert rows[did]["state"] == ("not_sent" if failure == "capacity" else "send_uncertain")
            assert host["reservation"]["operation"][:5] == rows[did]["operation"][:5]

    if failure == "capacity":
        assert rc == 3 and json.loads(out)["reason"] == "web_page_budget_exhausted"
        assert state["taskspace_id"] == 9 and state["page_label"] is None
        assert state["send_state"] == "not_sent" and not state["send_uncertain"]
        assert gem.cmd_collect(collect)[0]["outcome"] == "DUPLICATE"
    else:
        assert rc == 0 and json.loads(out)["send_unconfirmed"]
        assert not policy._web_dispatch_failures(tmp_path, run.name, seat="gemini_web")
        assert state["send_uncertain"]
        if failure == "legacy":
            assert not state["taskspace_id"] and not state["conv_url"]
        def status(at):
            rows, _ = web.status_rows(tmp_path, load=gem._load, send_state=lambda s:s["send_state"], lock=None, clock=lambda:at)
            return recovery.web_status_next({"dispatches":rows}, did, tmp_path, "", "", run.name)
        assert status(state["deadline"]-0.1)["status"] == "IN_PROGRESS"
        if failure == "pending":
            assert "CLI 派遣與獨立子代理補位" in json.loads(out)["note"]
            finish_host_seat()
            assert not gem._load(tmp_path, did).get("finished")
            assert status(state["deadline"]-0.1)["status"] == "IN_PROGRESS"
            return
        assert status(state["deadline"]+0.1)["status"] == "COLLECT_DUE"
        with monkeypatch.context() as patch:
            clock = [state["deadline"]-1]
            patch.setattr(gem, "time", SimpleNamespace(time=lambda:clock[0], sleep=lambda s:clock.__setitem__(0,clock[0]+s)))
            result, code = gem.cmd_collect(collect)
            assert code == 3 and result["outcome"] == "INSPECT"  # 久候先提前叫主持者看原頁（0.9.799 的設計），不終結
            result, code = gem.cmd_collect(collect)
        assert code == 3 and result["reason"] == "timeout"
        assert result["research_recovery"]["next"] == "replan_missing_seat"
        for replay in (True, False):
            again = gem.parser().parse_args(["collect", "--cwd", str(tmp_path), "--dispatch-id", did] +
                                            (["--replay"] if replay else []))
            restored, _ = gem.cmd_collect(again)
            assert restored["research_recovery"] == result["research_recovery"]
            assert "abandon-effect" not in restored["operator_hint"]
        assert status(time.time())["research_recovery"]["goal_dispatch_state"] == "send_uncertain"
        observed = recovery.watch(tmp_path, "web", did, time.time()+30, 10, run.name)
        assert observed["read_only"] and observed["research_recovery"]["next"] == "replan_missing_seat"
        stale = dict(gem._load(tmp_path, did), pending_receipt={"settle":True})
        assert web.research_recovery(tmp_path, stale)["next"] == "reconcile_original"
        with pytest.raises(ValueError, match="未決"):
            with ledger._ledger_lock(run) as authority:
                original = authority["reservations"][did]
            ledger.reserve_dispatch(run, dispatch_id="forbidden-retry", task_digest=original["task_digest"],
                policy_digest=original["policy_digest"], ledger_sha256=None, packet_sha256=original["packet_sha256"],
                operation=original["operation"])
    plan_args = ["dispatch-plan","--cwd",str(tmp_path),"--run-id",run.name,"--stage","muse","--host","codex"]
    rc, raw = gateway.call_captured(lambda: policy.main(plan_args))
    plan = json.loads(raw)
    assert rc == 0 and list(plan["web"]) == ["chatgpt"]
    assert plan["research_recovery"][did]["next"] == "replan_missing_seat"
    assert "無須等待網頁" in plan["research_recovery"][did]["operator_hint"]
    assert policy.check_web_dispatch(locked["policy"], "chatgpt", "muse", False, "muse", host="codex",
             resource_observation=plan["resource_observation"], run_id=run.name) is None
    if failure == "backup_ready":
        finish_host_seat()
        return
    if failure == "legacy":
        import chatgpt_seat as chat
        monkeypatch.setattr(chat, "ensure_pushed", lambda *a: None)
        monkeypatch.setattr(chat, "cooldown_gate", lambda: None)
        def gpt(argv, *unused):
            assert argv[:2] == ["send", "--new"]
            calls.append("chatgpt")
            return dict(status="sent", conv_url="https://chatgpt.com/c/test", message_id="question")
        monkeypatch.setattr(chat, "TRANSPORT", gpt)
        args.profile, args.dispatch_id = "chatgpt-web", "replacement-web"
        rc, out = gateway.call_captured(lambda: seat.web_dispatch(args, probe=lambda _: (True, "fixture")))
        assert rc == 0 and json.loads(out)["outcome"] == "SENT"
        assert calls == [cli["dispatch_id"], did, "chatgpt"]
        with ledger._ledger_lock(run) as authority:
            rows = authority["reservations"]
            assert rows[did]["state"] == "send_uncertain"
            assert rows[args.dispatch_id]["operation"][:5] == rows[did]["operation"][:5]
        return
    monkeypatch.setattr(gateway, "_probe", lambda *_: dict(status="unavailable", reason="offline", elapsed_ms=0))
    plan = json.loads(gateway.call_captured(lambda: policy.main(plan_args))[1])
    assert not plan["web"] and "host-subagent" in plan["fallback_ladder"]
    finish_host_seat()


def test_stage_bound_failure_and_live_permissions(tmp_path, monkeypatch):
    run = tmp_path / ".rsx/run/locked"
    run.mkdir(parents=True)
    config = tmp_path / "global.json"
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(config))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    monkeypatch.delenv("SLE_POLICY_STATIC_RESOURCES", raising=False)
    def configure(consent="allow", required=False):
        config.write_text(json.dumps({"consent":{"web_transfer":consent, "cli_fallback":consent},
            "council":{"seats":{"gemini":{"enabled":False}, "gemini_web":{"required":required}}}}), encoding="utf-8")
    configure()
    policy.lock(tmp_path, run.name, ["governance.mode=trust"], host="codex")
    probes = []
    def ready(script):
        probes.append(script.name)
        return dict(status="ready", reason=None, elapsed_ms=1)
    monkeypatch.setattr(gateway, "_probe", ready)
    def plan(stage):
        rc, out = gateway.call_captured(lambda: policy.main(["dispatch-plan", "--cwd", str(tmp_path),
            "--run-id", run.name, "--host", "codex", "--stage", stage]))
        assert rc == 0, out
        return json.loads(out)
    did = "legacy-plan-review"
    request = dict(command="review", stage="plan", dispatch_id=did, round=1)
    state = dict(provider="gemini_web", policy_run_id=run.name, request=request)
    web.write_state(tmp_path, state, ValueError)
    event = dict(arm="gemini_web", policy_run_id=run.name, dispatch_id=did, command="review", round=1,
                 status="unavailable", outcome="UNAVAILABLE", reason="timeout")
    log = web.council_dir(tmp_path) / "log.gemini_web.jsonl"
    log.write_text(json.dumps(event)+"\n", encoding="utf-8")
    assert recovery._replan_stage(tmp_path, event) == "plan"
    assert list(plan("plan")["web"]) == ["chatgpt"]
    assert list(plan("ship")["web"]) == ["gemini_web"]
    revised = json.loads(config.read_bytes())
    revised["council"]["seats"]["gemini_web"]["enabled"] = False
    revised["council"]["dispatch"] = {"chatgpt": {"plan":"split"}}
    revised["council"]["conversation"] = {"continue_within_change": False}
    config.write_text(json.dumps(revised), encoding="utf-8")
    backup = plan("plan")["web"]["chatgpt"]
    assert backup["commands"] == ["review", "drift_hunt"] and backup["fresh_conversation"]
    configure(required=True)
    assert plan("plan")["dispatch_status"] == "PAUSE"
    for name in ("prompt", "evidence"):
        (tmp_path/name).write_text(name, encoding="utf-8")
    preflight = seat._parser().parse_args(["preflight", "--cwd", str(tmp_path), "--run", str(run), "--kind", "review",
        "--stage", "design", "--profile", "codex-subagent", "--prompt-file", str(tmp_path/"prompt"),
        "--evidence", str(tmp_path/"evidence")])
    with pytest.raises((SystemExit, policy.PolicyError), match="required"):
        seat.preflight(preflight)
    configure("deny")
    probes.clear()
    denied = plan("plan")
    assert not probes and not denied["web"] and not denied["fallback_ladder"]
    configure()
    log.write_text(json.dumps(event)+"\n"+json.dumps(dict(event, status="ok",outcome="COMPLETE"))+"\n", encoding="utf-8")
    assert list(plan("plan")["web"]) == ["gemini_web"]

@pytest.mark.parametrize("host", ["codex", "claude", "agy"])
@pytest.mark.parametrize("bridge", ["unknown", "unavailable", "ready"])
def test_cli_lane_independent_of_optional_web(tmp_path, monkeypatch, host, bridge):
    config = tmp_path / "global.json"
    config.write_text(json.dumps({"consent":{"web_transfer":"allow", "cli_fallback":"allow"}}))
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(config))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    pol = policy.resolve(tmp_path)["policy"]
    peers = set(policy.CLI_PROVIDERS) - {policy.HOST_SELF_ARM[host]}
    obs = {"web": {w: {"bridge_status": bridge} for w in policy.WEB_PROVIDERS},
           "cli": {p: {"status": "available"} for p in peers}}
    plan = policy.dispatch_plan(pol, "review", host, obs)
    assert set(plan["cli"]) == peers and bool(plan["web"]) == (bridge == "ready")
    obs["cli"] = {p: {"status":"exhausted"} for p in peers}
    failed = policy.dispatch_plan(pol, "review", host, obs)
    assert failed["dispatch_status"] == ("degraded" if bridge == "ready" else "fallback-only")
    assert not failed["cli"] and failed["fallback_ladder"][0] == "host-subagent"
    for peer in peers:
        pol["council"]["seats"][peer]["enabled"] = False
    if bridge != "ready":
        solo = policy.dispatch_plan(pol, "review", host, obs)
        assert solo["dispatch_status"] == "subagent-only" and not solo["web"]
        pol["council"]["seats"]["gemini_web"]["required"] = True
        assert policy.dispatch_plan(pol, "review", host, obs)["dispatch_status"] == "PAUSE"


def test_two_independent_host_returns_without_cli_or_web(tmp_path, monkeypatch):
    run = tmp_path / ".rsx/run/solo"
    run.mkdir(parents=True)
    config = tmp_path / "global.json"
    config.write_text(json.dumps({"consent": {"web_transfer": "allow", "cli_fallback": "allow"}}))
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(config))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    monkeypatch.delenv("SLE_POLICY_STATIC_RESOURCES", raising=False)
    policy.lock(tmp_path, run.name, ["governance.mode=trust"], host="codex")
    monkeypatch.setattr(policy, "live_resource_observation", lambda *a, **kw: {
        "cli": {p: {"status": "exhausted"} for p in ("claude", "gemini")},
        "web": {p: {"bridge_status": "unavailable"} for p in policy.WEB_PROVIDERS}})
    for name in ("prompt", "evidence"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    parse = seat._parser().parse_args
    scope = ["--cwd", str(tmp_path), "--run", str(run), "--kind", "muse", "--stage", "design",
             "--round", "1", "--prompt-file", str(tmp_path / "prompt"), "--evidence", str(tmp_path / "evidence"),
             "--profile", "codex-subagent"]
    for i, reply in enumerate(("先找獨立對照。", "檢查採樣偏差。")):
        host = seat.preflight(parse(["preflight", *scope]))
        order = host["evidence_objects"][-1]["research_order"]
        assert order["required"] == 2 and len(order["prior"]) == i
        assert order["states"] == {"claude": "unavailable", "gemini": "unavailable"}
        started = datetime.now(timezone.utc).isoformat()
        report = tmp_path / f"host-{i}.md"
        report.write_text(reply, encoding="utf-8")
        result = seat.from_host_agent(parse(["from-host-agent", *scope, "--dispatch-id", host["dispatch_id"],
            "--agent-type", "verifier", "--agent-id", f"fresh-{i}", "--model", "fixture-model",
            "--started", started, "--report", str(report)]))
        assert result["status"] == "finished_unrecorded"
    with ledger._ledger_lock(run) as authority:
        assert len(authority["reservations"]) == 2 and not ledger._unsettled_reservations(authority)


@pytest.mark.parametrize("mode", ["guarded", "trust"])
@pytest.mark.parametrize("case, status", [
    ("quota", "fallback-only"), ("no_host", "PAUSE"), ("unknown", "pause-no-eligible-resource"),
    ("no_consent", "PAUSE"), ("required", "PAUSE"), ("hard_stop", "PAUSE"),
])
def test_dispatch_limits_do_not_decide_goal(tmp_path, monkeypatch, mode, case, status):
    run = tmp_path / ".rsx/run/continuity"
    run.mkdir(parents=True)
    config = tmp_path / "global.json"
    config.write_text(json.dumps({
        "consent": {"web_transfer": "allow", "cli_fallback": "deny" if case == "no_consent" else "allow"},
        "council": {"seats": {"gemini_web": {"required": case == "required"}}},
    }))
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(config))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    monkeypatch.delenv("SLE_POLICY_STATIC_RESOURCES", raising=False)
    policy.lock(tmp_path, run.name, [f"governance.mode={mode}"], host="codex")
    obs = {"cli": {"claude": {"status": "exhausted"},
                   "gemini": {"status": "unknown" if case == "unknown" else "exhausted"}},
           "web": {w: {"bridge_status": "unavailable"} for w in policy.WEB_PROVIDERS},
           "hard_pauses": ["authorization-hard-pause"] if case == "hard_stop" else []}
    monkeypatch.setattr(policy, "web_observation", lambda *a: obs)
    args = ["dispatch-plan", "--cwd", str(tmp_path), "--run-id", run.name,
            "--host", "codex", "--stage", "review"]
    if case == "no_host":
        args.append("--no-subagent-available")
    rc, out = gateway.call_captured(lambda: policy.main(args))
    plan = json.loads(out)
    assert rc == 0 and plan["dispatch_status"] == status
    assert not plan["web"] and not plan["cli"]
    if case == "hard_stop":
        assert "research_continuity" not in plan and plan["pause_reasons"] == obs["hard_pauses"]
        return
    assert "立即續做已授權的獨立工作" in plan["research_continuity"]
    if case == "quota":
        assert plan["fallback_ladder"][0] == "host-subagent"
    elif case == "unknown":  # 待探測不是失效：提示要指出宿主子代理可先補缺
        assert "宿主子代理補缺" in plan["research_continuity"]
    elif status == "PAUSE":
        assert not plan["fallback_ladder"] and not plan["order"]
