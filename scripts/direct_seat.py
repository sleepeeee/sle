#!/usr/bin/env python3
r"""direct_seat.py — 產生「研究帳本可計入的 direct seat」憑據（sle-seat-runtime/v1 artifact）。

兩種來源，同一種輸出，之後都用 `check_goal_ledger.py record-seat --artifact` 登記，是否合格由 v2 gate 重驗：
  run       真的跑一次獨立 context 的子代理（預設學校 LLM `cc-sh -p`，唯讀工具），把它實際回報的
            session／model 與報告寫成 Council log 一列＋artifact
  from-log  把已完成的 Web 席位回程（Council log 內 status=ok、outcome=COMPLETE 的那一列）轉成 artifact

用法：
  direct_seat.py run      --cwd <專案根> --run <帳本目錄> --seat-id school-agent --kind muse|review|drift
                          --prompt-file P.md --evidence F [F…] [--stage design] [--family F] [--command cc-sh]
  direct_seat.py from-log --cwd <專案根> --run <帳本目錄> --seat-id chatgpt-web --arm chatgpt --dispatch-id ID
                          --kind muse|review|drift --report <回程原文檔> --evidence F [F…] [--stage design]
  direct_seat.py --self-check

誠實揭露（也寫進 artifact）：
- context_id 取程序回報的 session_id（run）或 Council log 的 reviewer.context_id（from-log）；model_id 是程序／回程回報值，
  `model_id_basis` 標明來源；family 預設＝平台標示的模型名，不猜底層廠牌（同源要靠 --family 明講，同 family 兩席會被 gate 擋）。
- prior_seat_exposure 只在 evidence 含任何已登記席位的報告時為 True；blind 代表該席只收到 prompt／evidence。
- run 的授權與資源觀測是本次執行自身的結果（成功＝當下可用，有效 1 小時）；子代理不是政策登記的 provider，沒有逐席 dispatch
  閘門，authorization.basis 如實寫出。from-log 沿用該 Council 列已通過的 Web 入口授權，basis 寫該列 event_id。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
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


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat()


def _start(a) -> tuple[Path, list, dict]:
    project = a.cwd.resolve()
    led = ledger._ledger(a.run)
    start = next((r for r in led if r["event"] == "start" and r.get("ledger_schema") == ledger.LEDGER_V2), None)
    if not start:
        raise SystemExit("只支援已建立 v2 的 run（先 check_goal_ledger start --ledger-schema v2）")
    return project, led, start


def _manifest(a, led: list) -> tuple[dict, list]:
    missing = [str(p) for p in a.evidence if not p.is_file()]
    if missing:
        raise SystemExit(f"evidence 不存在：{missing}")
    evidence = [p.resolve() for p in a.evidence]
    prior = {str(Path(r["report"]).resolve()) for r in led if r["event"] == "direct-seat" and r.get("report")}
    return {str(p): ledger._sha(p) for p in evidence}, [str(p) for p in evidence if str(p) in prior]


def _write_artifact(project: Path, start: dict, a, *, source: str, model_id: str, family: str, context_id: str,
                    dispatch_id: str, reply_id: str, source_event_id: str, occurred: datetime, completed: datetime,
                    report: Path, manifest: dict, exposed: list, authorization: dict, resource: dict, notes: dict) -> dict:
    seat_dir = project / ".rsx" / "run" / "council" / "direct-seat"
    seat_dir.mkdir(parents=True, exist_ok=True)
    artifact = {
        "schema": "sle-seat-runtime/v1", "run_id": start["run_id"], "project_id": start["project_id"],
        "stage": a.stage, "kind": a.kind, "seat_id": a.seat_id, "source": source, "model_id": model_id,
        "model_family": family, "model_evidence_level": "runtime_attested", "context_id": context_id,
        "dispatch_id": dispatch_id, "reply_id": reply_id, "source_event_id": source_event_id,
        "occurred_at": _iso(occurred), "completed_at": _iso(completed),
        "causation_ids": [start["event_id"], source_event_id],
        "evidence_manifest": manifest, "evidence_manifest_sha256": ledger._v2_manifest_digest(manifest),
        "report": str(report.resolve()), "report_sha256": ledger._sha(report), "policy_digest": start["policy_digest"],
        "round_policy_digest": hashlib.sha256(f"{start['policy_digest']}:{a.stage}:{a.kind}".encode()).hexdigest(),
        "authorization": authorization, "resource_observation": resource,
        "blind": True, "prior_seat_exposure": bool(exposed), "unresolved_blocking_findings": [],
        "notes": {**notes, "exposed_reports": exposed},
    }
    path = seat_dir / f"{source_event_id}.{a.kind}.json"
    path.write_text(json.dumps(artifact, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"artifact": str(path), "report": str(report), "model_id": model_id, "context_id": context_id,
            "next": f"python check_goal_ledger.py record-seat --run {a.run} --artifact {path}"}


def _run_agent(command: str, prompt: str, timeout_s: int) -> dict:
    """Run the agent once; return the parsed `--output-format json` object. Raises RuntimeError on any failure."""
    if command == "cc-sh":
        argv = ["pwsh", "-Command", "cc-sh -p $env:SLE_SUBAGENT_PROMPT --output-format json --allowedTools 'Read Grep Glob'"]
    else:
        argv = [*command.split(), "-p", prompt, "--output-format", "json"]
    done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout_s, env={**os.environ, "SLE_SUBAGENT_PROMPT": prompt})
    start = done.stdout.find("{")
    if done.returncode or start < 0:
        raise RuntimeError(f"子代理失敗 rc={done.returncode}: {(done.stderr or done.stdout)[-300:]}")
    obj = json.loads(done.stdout[start:])
    if obj.get("is_error") or obj.get("terminal_reason") != "completed" or not obj.get("result"):
        raise RuntimeError(f"子代理未正常完成：{str(obj)[:300]}")
    return obj


def run(a, agent=_run_agent) -> dict:
    project, led, start = _start(a)
    manifest, exposed = _manifest(a, led)
    prompt = a.prompt_file.read_text(encoding="utf-8") + "\n\n證據檔（唯讀）：\n" + "\n".join(manifest)
    occurred = datetime.now(timezone.utc)
    obj = agent(a.command, prompt, a.timeout_s)
    completed = datetime.now(timezone.utc)
    models = list(obj.get("modelUsage") or {})
    if len(models) != 1 or not obj.get("session_id"):
        raise RuntimeError(f"子代理沒有回報單一模型與 session_id：{models} {obj.get('session_id')}")
    model_id, context_id = models[0], obj["session_id"]
    council = project / ".rsx" / "run" / "council"
    (council / "direct-seat").mkdir(parents=True, exist_ok=True)
    dispatch_id = f"{a.seat_id}-{a.kind}-{uuid.uuid4().hex[:12]}"
    reply_id = f"reply-{uuid.uuid4().hex[:12]}"
    report = council / "direct-seat" / f"{dispatch_id}.report.md"
    report.write_text(obj["result"], encoding="utf-8")
    source_event_id = uuid.uuid4().hex
    with (council / f"log.{a.seat_id}.jsonl").open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({
            "event_id": source_event_id, "ts": _iso(completed), "started": _iso(occurred), "finished_at": _iso(completed),
            "arm": a.seat_id, "source": a.source, "command": "drift_hunt" if a.kind == "drift" else a.kind,
            "dispatch_id": dispatch_id, "reply_id": reply_id, "status": "ok", "outcome": "COMPLETE",
            "policy_digest": start["policy_digest"], "report_sha256": ledger._sha(report),
            "reviewer": {"host": a.source, "model": model_id, "context_id": context_id,
                         "independence": "separate-process"}}, ensure_ascii=False) + "\n")
    return _write_artifact(
        project, start, a, source=a.source, model_id=model_id, family=a.family or model_id, context_id=context_id,
        dispatch_id=dispatch_id, reply_id=reply_id, source_event_id=source_event_id, occurred=occurred,
        completed=completed, report=report, manifest=manifest, exposed=exposed,
        authorization={"status": "ok", "expires_at": _iso(completed + FRESH),
                       "basis": "start.policy_digest 鎖定；子代理不是政策登記的 provider，無逐席 dispatch 閘門"},
        resource={"status": "available", "observed_at": _iso(completed), "fresh_until": _iso(completed + FRESH),
                  "basis": "本次子代理執行成功"},
        notes={"model_id_basis": "agent-process-reported", "agent_command": a.command})


def from_log(a) -> dict:
    project, led, start = _start(a)
    manifest, exposed = _manifest(a, led)
    command = "drift_hunt" if a.kind == "drift" else a.kind
    logf = project / ".rsx" / "run" / "council" / f"log.{a.arm}.jsonl"
    rows = [json.loads(ln) for ln in logf.read_text(encoding="utf-8").splitlines() if ln.strip()]
    row = next((r for r in reversed(rows) if r.get("dispatch_id") == a.dispatch_id and r.get("command") == command
                and r.get("status") == "ok" and r.get("outcome") == "COMPLETE"), None)
    if not row:
        raise SystemExit(f"{logf.name} 找不到 dispatch_id={a.dispatch_id} command={command} 的 status=ok／outcome=COMPLETE 列")
    reviewer = row.get("reviewer") or {}
    reply_id = row.get("reply_id") or row.get("shared_reply")
    if not (reply_id and reviewer.get("context_id") and reviewer.get("model") and row.get("source") and row.get("event_id")):
        raise SystemExit("Council 列缺 reply_id／reviewer.context_id／reviewer.model／source／event_id，不能轉成憑據")
    if not a.report.is_file():
        raise SystemExit(f"回程原文不存在：{a.report}")
    completed = ledger._ts(row.get("finished_at") or row["ts"])
    occurred = ledger._ts(row.get("started") or row["ts"])
    return _write_artifact(
        project, start, a, source=row["source"], model_id=reviewer["model"],
        family=a.family or reviewer.get("model_family") or reviewer["model"], context_id=reviewer["context_id"],
        dispatch_id=a.dispatch_id, reply_id=reply_id, source_event_id=row["event_id"], occurred=occurred,
        completed=completed, report=a.report, manifest=manifest, exposed=exposed,
        authorization={"status": "ok", "expires_at": _iso(completed + FRESH),
                       "basis": f"Web 入口授權（Council 列 {row['event_id']} 已通過 web_seat.py 政策閘門）"},
        resource={"status": "available", "observed_at": _iso(completed), "fresh_until": _iso(completed + FRESH),
                  "basis": "該 Council 列 status=ok、outcome=COMPLETE"},
        notes={"model_id_basis": row.get("model_source") or reviewer.get("model_source") or "reported-by-seat"})


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    for name in ("run", "from-log"):
        p = sub.add_parser(name)
        p.add_argument("--cwd", type=Path, required=True)
        p.add_argument("--run", type=Path, required=True)
        p.add_argument("--seat-id", required=True)
        p.add_argument("--kind", choices=KINDS, required=True)
        p.add_argument("--stage", default="design")
        p.add_argument("--evidence", type=Path, nargs="+", required=True)
        p.add_argument("--family", default=None)
        if name == "run":
            p.add_argument("--prompt-file", type=Path, required=True)
            p.add_argument("--source", default="school-agent-runtime")
            p.add_argument("--command", default="cc-sh")
            p.add_argument("--timeout-s", type=int, default=1800)
        else:
            p.add_argument("--arm", required=True)
            p.add_argument("--dispatch-id", required=True)
            p.add_argument("--report", type=Path, required=True)
    return ap


def _self_check() -> int:
    """模擬（不呼叫任何模型）：產生端輸出必須通過 check_goal_ledger 的 record-seat 與 v2 席位驗證。"""
    with tempfile.TemporaryDirectory(prefix="sle-direct-seat-") as td:
        project = Path(td) / "project"
        council = project / ".rsx" / "run" / "council"
        (council / "direct-seat").mkdir(parents=True)
        run_dir = project / ".rsx" / "run" / "goal-v2"
        gold = project / "criteria.md"
        gold.write_text("判準\n", encoding="utf-8")
        now = datetime.now(timezone.utc)
        digest = hashlib.sha256(b"policy").hexdigest()
        admission = council / "direct-seat" / "admission.json"
        admission.write_text(json.dumps({
            "schema": "sle-run-admission/v1", "status": "admitted", "run_id": "r1", "project_id": str(project.resolve()),
            "policy_digest": digest, "resource_observation": {"status": "available", "observed_at": _iso(now),
                                                              "fresh_until": _iso(now + FRESH)},
            "seat_qualifications": [{"source": "school-agent-runtime", "model_family": "edu-main",
                                     "evidence_level": "runtime_attested"}]}), encoding="utf-8")
        assert ledger.main(["start", "--run", str(run_dir), "--ledger-schema", "v2", "--run-id", "r1",
                            "--project-id", str(project.resolve()),
                            "--contract-floor-digest", hashlib.sha256(b"f").hexdigest(), "--policy-digest", digest,
                            "--initial-evidence", str(gold), "--admission-artifact", str(admission)]) == 0
        prompt = project / "p.md"
        prompt.write_text("審查\n", encoding="utf-8")
        fake = lambda command, prompt, timeout: {"result": "報告正文", "session_id": "ctx-" + uuid.uuid4().hex[:8],
                                                  "modelUsage": {"edu-main": {}}, "terminal_reason": "completed"}
        P = _parser().parse_args
        base = ["--cwd", str(project), "--run", str(run_dir)]
        out = run(P(["run", *base, "--seat-id", "school-agent", "--kind", "review", "--prompt-file", str(prompt),
                     "--evidence", str(gold)]), agent=fake)
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", out["artifact"]]) == 0, "run 的 artifact 必須能 record-seat"
        led = ledger._ledger(run_dir)
        seat = next(r for r in led if r["event"] == "direct-seat")
        assert not ledger._v2_seat_problems(run_dir, led[0], [seat]), ledger._v2_seat_problems(run_dir, led[0], [seat])
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", out["artifact"]]) == 2, "同一 artifact 重複登記要被擋"
        # 負例：evidence 含已登記席位報告 → prior_seat_exposure=True → gate 擋
        out2 = run(P(["run", *base, "--seat-id", "school-agent", "--kind", "muse", "--prompt-file", str(prompt),
                      "--evidence", out["report"]]), agent=fake)
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", out2["artifact"]]) == 0
        exposed = next(r for r in ledger._ledger(run_dir) if r["event"] == "direct-seat" and r["kind"] == "muse")
        assert any("接觸其他席位" in p for p in ledger._v2_seat_problems(run_dir, led[0], [exposed])), "接觸他席報告必須被 gate 擋"
        # 負例：子代理沒回 session_id → 不產生任何憑據
        try:
            run(P(["run", *base, "--seat-id", "school-agent", "--kind", "drift", "--prompt-file", str(prompt),
                   "--evidence", str(gold)]),
                agent=lambda c, p, t: {"result": "x", "modelUsage": {"edu-main": {}}, "terminal_reason": "completed"})
            raise AssertionError("缺 session_id 必須失敗")
        except RuntimeError:
            pass
        # from-log：Web 席位 COMPLETE 列 → artifact → record-seat；status 非 ok／缺 outcome 的列不可轉
        reply = council / "web" / "web-0001.reply1.txt"
        reply.parent.mkdir(parents=True)
        reply.write_text("Web 回程原文", encoding="utf-8")
        web_row = {"event_id": uuid.uuid4().hex, "ts": _iso(now), "started": _iso(now - timedelta(seconds=30)),
                   "finished_at": _iso(now), "arm": "chatgpt", "source": "chatgpt-web", "command": "review",
                   "dispatch_id": "web-0001", "reply_id": "rp-1", "status": "ok", "outcome": "COMPLETE",
                   "reviewer": {"host": "chatgpt-web", "model": "GPT-6.2", "model_family": "openai",
                                "context_id": "chatgpt-web:conversation:abc"}}
        (council / "log.chatgpt.jsonl").write_text(json.dumps(web_row) + "\n", encoding="utf-8")
        wargs = ["from-log", *base, "--seat-id", "chatgpt-web", "--arm", "chatgpt", "--dispatch-id", "web-0001",
                 "--report", str(reply), "--evidence", str(gold)]
        wout = from_log(P([*wargs, "--kind", "review"]))
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", wout["artifact"]]) == 0, "from-log 的 artifact 必須能 record-seat"
        wseat = next(r for r in ledger._ledger(run_dir) if r["event"] == "direct-seat" and r["seat_id"] == "chatgpt-web")
        assert wseat["model_family"] == "openai" and wseat["context_id"] == "chatgpt-web:conversation:abc"
        try:
            from_log(P([*wargs, "--kind", "muse"]))
            raise AssertionError("沒有對應 command 的 COMPLETE 列必須拒絕")
        except SystemExit:
            pass
        (council / "log.chatgpt.jsonl").write_text(json.dumps({k: v for k, v in web_row.items() if k != "outcome"}) + "\n", encoding="utf-8")
        try:
            from_log(P([*wargs, "--kind", "review"]))
            raise AssertionError("缺 outcome 的 Web 列必須拒絕")
        except SystemExit:
            pass
    print("direct_seat self-check OK")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["--self-check"]:
        return _self_check()
    a = _parser().parse_args(argv)
    if a.cmd not in ("run", "from-log"):
        _parser().print_help()
        return 2
    print(json.dumps(run(a) if a.cmd == "run" else from_log(a), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
