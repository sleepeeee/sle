#!/usr/bin/env python3
r"""direct_seat.py — 產生「研究帳本可計入的 direct seat」憑據（sle-seat-runtime/v1 artifact）。

信任模型（先讀這段）：憑據的可信度來自「登記表＋已持久化的來源列」，不是來自呼叫端給的旗標。
- 席位身分（seat_id／source／model_family）只能從下面的 PROFILES 登記表選，沒有任何旗標可自填或覆寫。
- `from-log` 只轉換 Council log 內「status=ok、outcome=COMPLETE」的來源列，並核對：來源列的 source 與登記表一致、
  發生在本 run 開始之後、報告原文的 sha256 出現在該派發的 state 檔裡、不是接續對話（接續＝看過前輪，不算盲審）、
  回程 JSON 內的 finding 嚴重度（有 Blocking／Critical／Major 即寫入 unresolved_blocking_findings，gate 會擋）。
- `run` 真的跑一次獨立進程的子代理；blocking finding 無結構化來源，所以必須由呼叫端顯式 `--findings none|<json>`，
  不給就拒絕（不預設「沒有」），並在 notes 標 attested-by-caller。
- `admit` 依登記表與非推論探測產生 admission；探測不過的 profile 不寫進合格清單。
- gate（check_goal_ledger v2）另外要求每席的 (source, model_family) 在 admission 的合格清單內。
這個腳本與 gate 仍在同一個本機信任域：它防的是錯配與誤用，不防同一 OS 帳號的惡意程序（威脅模型見 policy.md）。

用法：
  direct_seat.py admit    --cwd <專案根> --run-id R --policy-digest SHA256 --profile school-agent [--profile chatgpt-web …]
  direct_seat.py run      --cwd <專案根> --run <帳本目錄> --profile school-agent --kind muse|review|drift
                          --prompt-file P.md --evidence F [F…] --findings none|<json 檔> [--stage design]
  direct_seat.py from-log --cwd <專案根> --run <帳本目錄> --profile chatgpt-web --dispatch-id ID
                          --kind muse|review|drift --report <回程原文檔> --evidence F [F…] [--stage design]
  direct_seat.py --self-check
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_goal_ledger as ledger  # noqa: E402

KINDS = ("muse", "review", "drift")
FRESH = timedelta(hours=1)
BLOCKING = {"blocking", "blocker", "critical", "major"}
# 登記表：席位身分的唯一來源。family 是平台標示（不猜底層廠牌）：學校模型只知道 edu-main，所以 family 就是 edu-main。
PROFILES = {
    "school-agent": {"type": "agent", "source": "school-agent-runtime", "family": "edu-main"},
    "chatgpt-web": {"type": "web", "arm": "chatgpt", "source": "chatgpt-web", "family": "openai", "seat": "chatgpt"},
    "gemini-web": {"type": "web", "arm": "gemini_web", "source": "gemini-web", "family": "gemini", "seat": "gemini_web"},
}


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat()


def _start(a) -> tuple[Path, list, dict]:
    project = a.cwd.resolve()
    led = ledger._ledger(a.run)
    start = next((r for r in led if r["event"] == "start" and r.get("ledger_schema") == ledger.LEDGER_V2), None)
    if not start:
        raise SystemExit("只支援已建立 v2 的 run（先 check_goal_ledger start --ledger-schema v2）")
    return project, led, start


STAGE_KIND = {"design": KINDS, "conclusion": ("review",), "close": ("drift",)}  # 第一關三類／第二關結論 review／第三關收尾 drift


def _parents(led: list, start: dict, a) -> list:
    """閘門（_v2_stage_gate）要求的因果 parent：design＝start；conclusion＝freeze；close＝freeze＋全部 conclusion review。"""
    if a.kind not in STAGE_KIND[a.stage]:
        raise SystemExit(f"stage={a.stage} 只收 kind={STAGE_KIND[a.stage]}")
    if a.stage == "design":
        return [start["event_id"]]
    freezes = [r for r in led if r["event"] == "freeze" and r.get("ledger_schema") == ledger.LEDGER_V2]
    if not freezes:
        raise SystemExit(f"stage={a.stage} 需要先有 freeze")
    if a.stage == "conclusion":
        return [freezes[0]["event_id"]]
    concl = [r["event_id"] for r in led if r["event"] == "direct-seat" and r.get("stage") == "conclusion" and r.get("kind") == "review"]
    if not concl:
        raise SystemExit("stage=close 需要先有 conclusion review 席位憑據")
    return [freezes[0]["event_id"], *concl]


def _hard_pause(project: Path, start: dict, kind: str) -> None:
    """送出／轉換前查同 run 的 Council 硬煞車（pause／blocked／orphan_reap_failed、log 無法確認）；有就拒絕。"""
    import sle_policy
    stage = {"muse": "muse", "review": "review", "drift": "drift_hunt"}[kind]
    _, pauses = sle_policy._run_resource_events(str(project), start["run_id"], stage)
    if pauses:
        raise SystemExit(f"同 run 有硬煞車，不產生憑據：{pauses}")


def _exposed_in_text(led: list, text: str) -> list:
    """prompt／request 原文含已登記席位報告的路徑或 sha256＝已接觸他席結果。"""
    hits = []
    for r in led:
        if r["event"] == "direct-seat":
            for needle in (str(Path(r["report"]).resolve()), r.get("report_sha256")):
                if needle and needle in text:
                    hits.append(needle)
    return hits


def _manifest(a, led: list) -> tuple[dict, list]:
    missing = [str(p) for p in a.evidence if not p.is_file()]
    if missing:
        raise SystemExit(f"evidence 不存在：{missing}")
    evidence = [p.resolve() for p in a.evidence]
    prior = {str(Path(r["report"]).resolve()) for r in led if r["event"] == "direct-seat" and r.get("report")}
    return {str(p): ledger._sha(p) for p in evidence}, [str(p) for p in evidence if str(p) in prior]


def _blocking(findings) -> list:
    return [f for f in findings if isinstance(f, dict) and str(f.get("severity", "")).lower() in BLOCKING
            and str(f.get("status", "open")).lower() not in ("resolved", "closed", "fixed")]


def _write_artifact(project: Path, start: dict, a, profile: dict, *, parents: list, model_id: str, context_id: str,
                    dispatch_id: str, reply_id: str, source_event_id: str, occurred: datetime, completed: datetime, report: Path,
                    manifest: dict, exposed: list, blind: bool, findings: list, authorization: dict, resource: dict,
                    notes: dict) -> dict:
    seat_dir = project / ".rsx" / "run" / "council" / "direct-seat"
    seat_dir.mkdir(parents=True, exist_ok=True)
    artifact = {
        "schema": "sle-seat-runtime/v1", "run_id": start["run_id"], "project_id": start["project_id"],
        "stage": a.stage, "kind": a.kind, "seat_id": a.profile, "source": profile["source"], "model_id": model_id,
        "model_family": profile["family"], "model_evidence_level": "runtime_attested", "context_id": context_id,
        "dispatch_id": dispatch_id, "reply_id": reply_id, "source_event_id": source_event_id,
        "occurred_at": _iso(occurred), "completed_at": _iso(completed),
        "causation_ids": [*parents, source_event_id],
        "evidence_manifest": manifest, "evidence_manifest_sha256": ledger._v2_manifest_digest(manifest),
        "report": str(report.resolve()), "report_sha256": ledger._sha(report), "policy_digest": start["policy_digest"],
        "round_policy_digest": hashlib.sha256(f"{start['policy_digest']}:{a.stage}:{a.kind}".encode()).hexdigest(),
        "authorization": authorization, "resource_observation": resource,
        "blind": blind and not exposed, "prior_seat_exposure": bool(exposed),
        "unresolved_blocking_findings": _blocking(findings),
        "notes": {**notes, "exposed_reports": exposed},
    }
    path = seat_dir / f"{source_event_id}.{a.kind}.json"
    path.write_text(json.dumps(artifact, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"artifact": str(path), "report": str(report), "model_id": model_id, "context_id": context_id,
            "next": f"python check_goal_ledger.py record-seat --run {a.run} --artifact {path}"}


# ---------------------------------------------------------------- admit

def _probe(profile_name: str) -> tuple[bool, str]:
    """非推論探測：不花模型額度。"""
    p = PROFILES[profile_name]
    if p["type"] == "agent":
        if not shutil.which("pwsh"):
            return False, "pwsh not found"
        done = subprocess.run(["pwsh", "-Command", "if (Get-Command cc-sh -ErrorAction SilentlyContinue) { exit 0 } else { exit 3 }"],
                              capture_output=True, text=True, timeout=60)
        return done.returncode == 0, "cc-sh 可呼叫（未做推論）" if done.returncode == 0 else "cc-sh 不存在"
    import web_seat
    r = web_seat._probe(web_seat._script(p["seat"]))
    return r["status"] == "ready", f"bridge {r['status']}"


def admit(a, probe=_probe) -> dict:
    now = datetime.now(timezone.utc)
    quals, notes = [], {}
    for name in a.profile:
        ok, why = probe(name)
        notes[name] = why
        if ok:
            quals.append({"source": PROFILES[name]["source"], "model_family": PROFILES[name]["family"],
                          "evidence_level": "runtime_attested", "profile": name})
    if not quals:
        raise SystemExit(f"沒有任何 profile 通過非推論探測，不寫 admission：{notes}")
    project = a.cwd.resolve()
    path = project / ".rsx" / "run" / "council" / "direct-seat" / f"admission-{a.run_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schema": "sle-run-admission/v1", "status": "admitted", "run_id": a.run_id, "project_id": str(project),
        "policy_digest": a.policy_digest,
        "resource_observation": {"status": "available", "observed_at": _iso(now), "fresh_until": _iso(now + FRESH),
                                 "basis": "非推論探測", "probes": notes},
        "seat_qualifications": quals}, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"admission": str(path), "qualified": [q["profile"] for q in quals], "probes": notes}


# ---------------------------------------------------------------- run (agent)

def _run_agent(prompt: str, timeout_s: int, cwd: Path) -> dict:
    """Run the school agent once (read-only tools); return the parsed `--output-format json` object."""
    argv = ["pwsh", "-Command", "cc-sh -p $env:SLE_SUBAGENT_PROMPT --output-format json --allowedTools 'Read Grep Glob'"]
    done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout_s, cwd=str(cwd), env={**os.environ, "SLE_SUBAGENT_PROMPT": prompt})
    start = done.stdout.find("{")
    if done.returncode or start < 0:
        raise RuntimeError(f"子代理失敗 rc={done.returncode}: {(done.stderr or done.stdout)[-300:]}")
    obj = json.loads(done.stdout[start:])
    if obj.get("is_error") or obj.get("terminal_reason") != "completed" or not obj.get("result"):
        raise RuntimeError(f"子代理未正常完成：{str(obj)[:300]}")
    return obj


def _load_findings(spec: str) -> list:
    if spec == "none":
        return []
    data = json.loads(Path(spec).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise SystemExit("--findings 檔必須是 JSON 陣列（每項至少 severity）")
    return data


def run(a, agent=_run_agent) -> dict:
    profile = PROFILES[a.profile]
    if profile["type"] != "agent":
        raise SystemExit(f"{a.profile} 不是子代理 profile；Web 席位請用 from-log")
    findings = _load_findings(a.findings)
    project, led, start = _start(a)
    parents = _parents(led, start, a)
    _hard_pause(project, start, a.kind)
    manifest, exposed = _manifest(a, led)
    prompt = a.prompt_file.read_text(encoding="utf-8") + "\n\n證據檔（唯讀）：\n" + "\n".join(manifest)
    exposed += _exposed_in_text(led, prompt)
    occurred = datetime.now(timezone.utc)
    obj = agent(prompt, a.timeout_s, project)
    completed = datetime.now(timezone.utc)
    models = list(obj.get("modelUsage") or {})
    if len(models) != 1 or not obj.get("session_id"):
        raise RuntimeError(f"子代理沒有回報單一模型與 session_id：{models} {obj.get('session_id')}")
    model_id, context_id = models[0], obj["session_id"]
    council = project / ".rsx" / "run" / "council"
    (council / "direct-seat").mkdir(parents=True, exist_ok=True)
    dispatch_id = f"{a.profile}-{a.kind}-{uuid.uuid4().hex[:12]}"
    reply_id = f"reply-{uuid.uuid4().hex[:12]}"
    report = council / "direct-seat" / f"{dispatch_id}.report.md"
    report.write_text(obj["result"], encoding="utf-8")
    source_event_id = uuid.uuid4().hex
    with (council / f"log.{a.profile}.jsonl").open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({
            "event_id": source_event_id, "ts": _iso(completed), "started": _iso(occurred), "finished_at": _iso(completed),
            "arm": a.profile, "source": profile["source"], "command": "drift_hunt" if a.kind == "drift" else a.kind,
            "dispatch_id": dispatch_id, "reply_id": reply_id, "status": "ok", "outcome": "COMPLETE",
            "policy_digest": start["policy_digest"], "report_sha256": ledger._sha(report),
            "reviewer": {"host": profile["source"], "model": model_id, "context_id": context_id,
                         "independence": "separate-process"}}, ensure_ascii=False) + "\n")
    return _write_artifact(
        project, start, a, profile, parents=parents, model_id=model_id, context_id=context_id, dispatch_id=dispatch_id,
        reply_id=reply_id, source_event_id=source_event_id, occurred=occurred, completed=completed, report=report,
        manifest=manifest, exposed=exposed, blind=True, findings=findings,
        authorization={"status": "ok", "expires_at": _iso(completed + FRESH),
                       "basis": "start.policy_digest 鎖定；子代理不是政策登記的 provider，無逐席 dispatch 閘門"},
        resource={"status": "available", "observed_at": _iso(completed), "fresh_until": _iso(completed + FRESH),
                  "basis": "本次子代理執行成功"},
        notes={"model_id_basis": "agent-process-reported", "findings_basis": "attested-by-caller"})


# ---------------------------------------------------------------- from-log (web)

def _reply_hashes(state: dict) -> set:
    out = set()
    for r in state.get("replies") or []:
        if isinstance(r, dict) and isinstance(r.get("sha256"), str):
            out.add(r["sha256"])
    for r in state.get("reply_hashes") or []:
        out.add(r.get("sha256") if isinstance(r, dict) else r)
    return {h for h in out if isinstance(h, str)}


def _report_findings(text: str) -> list:
    """Web 回程是 ```json 區塊（sle-council-web/v1）：取 results.*.findings。解析不了＝空（由 gate 的其他檢查與人讀報告把關）。"""
    m = re.search(r"```json\s*(\{.*\})\s*```", text, re.S)
    try:
        results = json.loads(m.group(1)).get("results", {}) if m else {}
    except ValueError:
        return []
    return [f for comp in results.values() if isinstance(comp, dict) for f in comp.get("findings", []) or []]


def from_log(a) -> dict:
    profile = PROFILES[a.profile]
    if profile["type"] != "web":
        raise SystemExit(f"{a.profile} 不是 Web profile；子代理請用 run")
    project, led, start = _start(a)
    parents = _parents(led, start, a)
    _hard_pause(project, start, a.kind)
    manifest, exposed = _manifest(a, led)
    command = "drift_hunt" if a.kind == "drift" else a.kind
    council = project / ".rsx" / "run" / "council"
    logf = council / f"log.{profile['arm']}.jsonl"
    if not logf.is_file():
        raise SystemExit(f"找不到 {logf.name}")
    rows = [json.loads(ln) for ln in logf.read_text(encoding="utf-8").splitlines() if ln.strip()]
    row = next((r for r in reversed(rows) if r.get("dispatch_id") == a.dispatch_id and r.get("command") == command
                and r.get("status") == "ok" and r.get("outcome") == "COMPLETE"), None)
    if not row:
        raise SystemExit(f"{logf.name} 找不到 dispatch_id={a.dispatch_id} command={command} 的 status=ok／outcome=COMPLETE 列")
    if row.get("source") != profile["source"]:
        raise SystemExit(f"來源列 source={row.get('source')!r} 與 profile {a.profile} 的 {profile['source']!r} 不符")
    if row.get("policy_run_id") != start["run_id"]:
        raise SystemExit(f"來源列的 policy_run_id={row.get('policy_run_id')!r} 與本 run 的 {start['run_id']!r} 不符："
                         "派發時要帶 --policy-run-id <帳本 run-id>，沒綁 run 的派發不計入本 run")
    reviewer = row.get("reviewer") or {}
    if not reviewer.get("model") or re.search(r"unreported|unknown|unidentified", str(reviewer.get("model")), re.I):
        raise SystemExit(f"reviewer.model 未回報或為占位值：{reviewer.get('model')!r}，不能當 runtime_attested")
    reply_id = row.get("reply_id") or row.get("shared_reply")
    if not (reply_id and reviewer.get("context_id") and reviewer.get("model") and row.get("event_id")):
        raise SystemExit("Council 列缺 reply_id／reviewer.context_id／reviewer.model／event_id，不能轉成憑據")
    occurred, completed = ledger._ts(row.get("started") or row["ts"]), ledger._ts(row.get("finished_at") or row["ts"])
    if occurred < ledger._ts(start["ts"]):
        raise SystemExit("來源列發生在本 run 開始之前，不能計入本 run")
    if not a.report.is_file():
        raise SystemExit(f"回程原文不存在：{a.report}")
    state_path = council / "web" / f"{a.dispatch_id}.json"
    if not state_path.is_file():
        raise SystemExit(f"找不到派發 state：{state_path}")
    # adapter 記的是「回程文字」的 sha256，存檔時 Windows 會把換行寫成 CRLF；所以讀回文字（換行還原）再雜湊，演算法與 persist_reply 相同
    report_sha = hashlib.sha256(a.report.read_text(encoding="utf-8", errors="replace").encode("utf-8", "replace")).hexdigest()
    if report_sha not in _reply_hashes(json.loads(state_path.read_text(encoding="utf-8"))):
        raise SystemExit("--report 的 sha256 不在該派發 state 記錄的回程裡：不是這次派發的原文")
    continued = bool(row.get("continuation")) or str(reviewer.get("independence", "")).startswith("continued")
    request_md = council / "web" / f"{a.dispatch_id}.request.md"
    if request_md.is_file():
        exposed += _exposed_in_text(led, request_md.read_text(encoding="utf-8", errors="replace"))
    return _write_artifact(
        project, start, a, profile, parents=parents, model_id=reviewer["model"], context_id=reviewer["context_id"],
        dispatch_id=a.dispatch_id, reply_id=reply_id, source_event_id=row["event_id"], occurred=occurred,
        completed=completed, report=a.report, manifest=manifest, exposed=exposed, blind=not continued,
        findings=_report_findings(a.report.read_text(encoding="utf-8", errors="replace")),
        authorization={"status": "ok", "expires_at": _iso(completed + FRESH),
                       "basis": f"Web 入口授權（Council 列 {row['event_id']} 已通過 web_seat.py 政策閘門）"},
        resource={"status": "available", "observed_at": _iso(completed), "fresh_until": _iso(completed + FRESH),
                  "basis": "該 Council 列 status=ok、outcome=COMPLETE"},
        notes={"model_id_basis": row.get("model_source") or reviewer.get("model_source") or "reported-by-seat",
               "continued_conversation": continued})


# ---------------------------------------------------------------- CLI

def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("admit")
    p.add_argument("--cwd", type=Path, required=True)
    p.add_argument("--run-id", required=True)
    p.add_argument("--policy-digest", required=True)
    p.add_argument("--profile", action="append", choices=sorted(PROFILES), required=True)
    for name in ("run", "from-log"):
        p = sub.add_parser(name)
        p.add_argument("--cwd", type=Path, required=True)
        p.add_argument("--run", type=Path, required=True)
        p.add_argument("--profile", choices=sorted(PROFILES), required=True)
        p.add_argument("--kind", choices=KINDS, required=True)
        p.add_argument("--stage", choices=sorted(STAGE_KIND), default="design")
        p.add_argument("--evidence", type=Path, nargs="+", required=True)
        if name == "run":
            p.add_argument("--prompt-file", type=Path, required=True)
            p.add_argument("--findings", required=True, help="none＝呼叫端明確聲明報告沒有未解 blocking finding；否則 JSON 陣列檔")
            p.add_argument("--timeout-s", type=int, default=1800)
        else:
            p.add_argument("--dispatch-id", required=True)
            p.add_argument("--report", type=Path, required=True)
    return ap


def _self_check() -> int:
    """模擬（不呼叫任何模型）：產生端輸出必須通過 check_goal_ledger 的 record-seat 與 v2 席位驗證，且各種錯配都被擋。"""
    import chatgpt_seat
    with tempfile.TemporaryDirectory(prefix="sle-direct-seat-") as td:
        project = Path(td) / "project"
        council = project / ".rsx" / "run" / "council"
        (council / "direct-seat").mkdir(parents=True)
        run_dir = project / ".rsx" / "run" / "goal-v2"
        gold = project / "criteria.md"
        gold.write_text("判準\n", encoding="utf-8")
        digest = hashlib.sha256(b"policy").hexdigest()
        P = _parser().parse_args
        adm = admit(P(["admit", "--cwd", str(project), "--run-id", "r1", "--policy-digest", digest,
                       "--profile", "school-agent", "--profile", "chatgpt-web", "--profile", "gemini-web"]),
                    probe=lambda n: (n != "gemini-web", "模擬探測"))
        assert adm["qualified"] == ["school-agent", "chatgpt-web"], "探測不過的 profile 不得進合格清單"
        try:
            admit(P(["admit", "--cwd", str(project), "--run-id", "r2", "--policy-digest", digest, "--profile", "gemini-web"]),
                  probe=lambda n: (False, "x"))
            raise AssertionError("全部探測失敗必須拒絕寫 admission")
        except SystemExit:
            pass
        assert ledger.main(["start", "--run", str(run_dir), "--ledger-schema", "v2", "--run-id", "r1",
                            "--project-id", str(project.resolve()),
                            "--contract-floor-digest", hashlib.sha256(b"f").hexdigest(), "--policy-digest", digest,
                            "--initial-evidence", str(gold), "--admission-artifact", adm["admission"]]) == 0
        prompt = project / "p.md"
        prompt.write_text("審查\n", encoding="utf-8")
        base = ["--cwd", str(project), "--run", str(run_dir)]
        fake = lambda prompt, timeout, cwd: {"result": "報告正文", "session_id": "ctx-" + uuid.uuid4().hex[:8],
                                         "modelUsage": {"edu-main": {}}, "terminal_reason": "completed"}
        runargs = lambda kind, ev, findings="none": P(["run", *base, "--profile", "school-agent", "--kind", kind,
                                                      "--prompt-file", str(prompt), "--evidence", *map(str, ev), "--findings", findings])
        # 沒有 --findings 就拒絕（不預設「沒有」）；profile 不是旗標可自填
        try:
            P(["run", *base, "--profile", "school-agent", "--kind", "review", "--prompt-file", str(prompt), "--evidence", str(gold)])
            raise AssertionError("缺 --findings 必須被 argparse 拒絕")
        except SystemExit:
            pass
        for forbidden in ("--source", "--family", "--command", "--seat-id"):
            try:
                P(["run", *base, "--profile", "school-agent", "--kind", "review", "--prompt-file", str(prompt),
                   "--evidence", str(gold), "--findings", "none", forbidden, "x"])
                raise AssertionError(f"{forbidden} 不得存在（席位身分只來自登記表）")
            except SystemExit:
                pass
        out = run(runargs("review", [gold]), agent=fake)
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", out["artifact"]]) == 0, "run 的 artifact 必須能 record-seat"
        led = ledger._ledger(run_dir)
        seat = next(r for r in led if r["event"] == "direct-seat")
        assert seat["seat_id"] == "school-agent" and seat["model_family"] == "edu-main" and not ledger._v2_seat_problems(run_dir, led[0], [seat])
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", out["artifact"]]) == 2, "同一 artifact 重複登記要被擋"
        # 負例：evidence 含已登記席位報告 → exposed → gate 擋
        out2 = run(runargs("muse", [Path(out["report"])]), agent=fake)
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", out2["artifact"]]) == 0
        exposed = next(r for r in ledger._ledger(run_dir) if r["event"] == "direct-seat" and r["kind"] == "muse")
        assert any("接觸其他席位" in p or "盲審" in p for p in ledger._v2_seat_problems(run_dir, led[0], [exposed])), "接觸他席報告必須被 gate 擋"
        # 負例：呼叫端聲明的未解 blocking finding 進 artifact → gate 擋
        fjson = project / "f.json"
        fjson.write_text(json.dumps([{"id": "F1", "severity": "Blocking", "status": "open"}]), encoding="utf-8")
        out3 = run(runargs("drift", [gold], str(fjson)), agent=fake)
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", out3["artifact"]]) == 0
        blocked = next(r for r in ledger._ledger(run_dir) if r["event"] == "direct-seat" and r["kind"] == "drift")
        assert any("blocking finding" in p for p in ledger._v2_seat_problems(run_dir, led[0], [blocked])), "未解 blocking finding 必須被 gate 擋"
        # 負例：子代理沒回 session_id → 不產生任何憑據
        try:
            run(runargs("review", [gold]), agent=lambda p, t, c: {"result": "x", "modelUsage": {"edu-main": {}}, "terminal_reason": "completed"})
            raise AssertionError("缺 session_id 必須失敗")
        except RuntimeError:
            pass
        # 階段：conclusion 需要先有 freeze；stage 與 kind 要對得上閘門（conclusion 只收 review、close 只收 drift）
        for stage, kind in (("conclusion", "review"), ("close", "drift"), ("conclusion", "muse")):
            try:
                run(P(["run", *base, "--profile", "school-agent", "--kind", kind, "--stage", stage, "--prompt-file", str(prompt),
                       "--evidence", str(gold), "--findings", "none"]), agent=fake)
                raise AssertionError(f"stage={stage} kind={kind} 在沒有 freeze 時必須拒絕")
            except SystemExit:
                pass
        # 同 run 有硬煞車（Council log）→ 不產生憑據
        (council / "log.codex.jsonl").write_text(json.dumps({"policy_run_id": "r1", "command": "review", "status": "pause"}) + chr(10), encoding="utf-8")
        try:
            run(runargs("review", [gold]), agent=fake)
            raise AssertionError("同 run 有硬煞車時 run 必須拒絕")
        except SystemExit:
            pass
        (council / "log.codex.jsonl").write_text("", encoding="utf-8")
        # prompt 內含已登記席位報告路徑＝已接觸他席結果
        leaky = project / "leaky.md"
        leaky.write_text("參考：" + out["report"], encoding="utf-8")
        leak_out = run(P(["run", *base, "--profile", "school-agent", "--kind", "review", "--prompt-file", str(leaky),
                          "--evidence", str(gold), "--findings", "none"]), agent=fake)
        assert json.loads(Path(leak_out["artifact"]).read_text(encoding="utf-8"))["prior_seat_exposure"] is True, "prompt 洩漏他席報告必須標 exposure"
        # from-log：用真實的 ChatGPT 列產生器（chatgpt_seat._build_rows）做來源列，不手刻
        did = "web-0001"
        started = datetime.now(timezone.utc)  # 晚於本 run 的 start、早於列的 finished_at
        reply_text = "```json\n" + json.dumps({"results": {"review": {"findings": []}}}) + "\n```"
        reply = council / "web" / f"{did}.reply1.txt"
        reply.parent.mkdir(parents=True, exist_ok=True)
        reply.write_text(reply_text, encoding="utf-8")
        st = {"request": {"command": "review", "change": "c", "round": 1, "dispatch_id": did}, "started": _iso(started),
              "expected_phase": "independent", "conv_url": "https://chatgpt.com/c/abc", "row_n": 0, "session": "s", "policy_sha": digest,
              "policy_run_id": "r1"}
        (council / "web" / f"{did}.json").write_text(json.dumps({"replies": [
            {"reply_id": "rp-1", "sha256": hashlib.sha256(reply_text.encode()).hexdigest(), "saved": str(reply)}]}), encoding="utf-8")
        resp = {"reviewer": {"model": "GPT-6.2", "independence": "separate-conversation"}}
        row = chatgpt_seat._build_rows(st, reply_id="rp-1", status="ok", exit=0, elapsed_s=1.0, outcome="COMPLETE",
                                       reviewer=chatgpt_seat._log_reviewer(st, resp))[0]
        assert row["reply_id"] == "rp-1" and row["outcome"] == "COMPLETE" and row["reviewer"]["context_id"], "單 command 的真實 Web 列必須帶 reply_id／outcome／reviewer"
        logf = council / "log.chatgpt.jsonl"
        logf.write_text(json.dumps(row) + "\n", encoding="utf-8")
        wargs = lambda kind="review", report=reply, profile="chatgpt-web": P(
            ["from-log", *base, "--profile", profile, "--dispatch-id", did, "--kind", kind, "--report", str(report), "--evidence", str(gold)])
        wout = from_log(wargs())
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", wout["artifact"]]) == 0, "真實 Web 列轉出的 artifact 必須能 record-seat"
        wseat = next(r for r in ledger._ledger(run_dir) if r["event"] == "direct-seat" and r["seat_id"] == "chatgpt-web")
        assert wseat["model_family"] == "openai" and not ledger._v2_seat_problems(run_dir, led[0], [wseat]), ledger._v2_seat_problems(run_dir, led[0], [wseat])
        for label, mutate, kw in (
                ("command 不符", None, {"kind": "muse"}),
                ("profile 與來源列 source 不符", None, {"profile": "gemini-web"}),
                ("report 不是該派發的原文", lambda: reply.with_name("other.txt").write_text("別的檔", encoding="utf-8"), {"report": reply.with_name("other.txt")}),
                ("來源列早於 run 開始", lambda: logf.write_text(json.dumps({**row, "started": "2000-01-01T00:00:00+00:00"}) + "\n", encoding="utf-8"), {}),
                ("缺 outcome", lambda: logf.write_text(json.dumps({k: v for k, v in row.items() if k != "outcome"}) + "\n", encoding="utf-8"), {})):
            if mutate:
                mutate()
            try:
                from_log(wargs(**kw))
                raise AssertionError(f"from-log 必須拒絕：{label}")
            except SystemExit:
                pass
        # 接續對話不算盲審；回程 JSON 有 Major finding → 寫進 unresolved_blocking_findings
        logf.write_text(json.dumps({**row, "continuation": True}) + "\n", encoding="utf-8")
        cont = json.loads(Path(from_log(wargs())["artifact"]).read_text(encoding="utf-8"))
        assert cont["blind"] is False, "接續對話不得標盲審"
        major_text = "```json\n" + json.dumps({"results": {"review": {"findings": [{"id": "M1", "severity": "Major"}]}}}) + "\n```"
        reply.write_text(major_text, encoding="utf-8")
        (council / "web" / f"{did}.json").write_text(json.dumps({"replies": [{"sha256": hashlib.sha256(major_text.encode()).hexdigest()}]}), encoding="utf-8")
        logf.write_text(json.dumps(row) + "\n", encoding="utf-8")
        assert json.loads(Path(from_log(wargs())["artifact"]).read_text(encoding="utf-8"))["unresolved_blocking_findings"], "回程 Major finding 必須進 unresolved_blocking_findings"
    print("direct_seat self-check OK")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["--self-check"]:
        return _self_check()
    a = _parser().parse_args(argv)
    if a.cmd not in ("admit", "run", "from-log"):
        _parser().print_help()
        return 2
    print(json.dumps({"admit": admit, "run": run, "from-log": from_log}[a.cmd](a), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
