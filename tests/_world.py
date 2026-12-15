"""Unpatched production-wired world for Phase 2 regression tests.

Real: `sle_policy.lock`, `direct_seat.admit`, `check_goal_ledger start --ledger-schema v2`, `direct_seat web-dispatch`
-> `web_seat.main` -> the real chatgpt/gemini provider code, the real Goal authority, CAS and `from_log`.
Fakes: only the bridge (`chatgpt_seat.TRANSPORT`), the ego browser (`gemini_web_seat._run_ego`), the git push check.
Nothing in `check_goal_ledger`, `direct_seat`, `web_seat_core` is patched.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import sys
import uuid
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import check_goal_ledger as ledger  # noqa: E402
import chatgpt_seat as gpt  # noqa: E402
import direct_seat  # noqa: E402
import gemini_web_seat as gem  # noqa: E402
import sle_policy  # noqa: E402
import web_seat_core as core  # noqa: E402


REAL_RUN_EGO = gem._run_ego  # captured before any World replaces it with the fake


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def hx(c: str) -> str:
    return c * 40


class Out(io.StringIO):
    def reconfigure(self, **_):
        pass


class Bridge:
    def __init__(self):
        self.calls, self.sends, self.q = [], [], {}

    def queue(self, verb, *r):
        self.q.setdefault(verb, []).extend(r)

    def __call__(self, argv, cwd, timeout):
        self.calls.append(list(argv))
        verb = argv[0]
        if verb == "send":
            m = argv[argv.index("--message") + 1]
            att = []
            if "--attach" in argv:
                i = argv.index("--attach") + 1
                while i < len(argv) and not argv[i].startswith("--"):
                    att.append(argv[i])
                    i += 1
            self.sends.append({"message": Path(m).read_bytes(), "attach": att,
                               "attach_bytes": [Path(p).read_bytes() for p in att]})
            default = {"status": "sent", "conv_url": "https://chatgpt.com/c/" + argv[argv.index("--topic") + 1]}
        elif verb == "read":
            default = {"status": "pending"}
        else:
            default = {"status": "ok"}
        q = self.q.get(verb)
        return q.pop(0) if q else default


class Ego:
    def __init__(self):
        self.calls, self.q = [], {}

    def queue(self, a, *r):
        self.q.setdefault(a, []).extend(r)

    def __call__(self, action, **kw):
        self.calls.append((action, kw))
        q = self.q.get(action)
        if q:
            return q.pop(0)
        if action in ("supplement", "dispatch", "send"):
            return {"status": "sent", "conv_url": "https://gemini.google.com/app/" + (kw.get("dispatch_id") or "x").replace("-", "")[:20] + "abc",
                    "model": "Gemini X", "taskspace_id": "ts", "page": "p1"}
        return {"status": "pending"}

    def sent(self):
        return [c for c in self.calls if c[0] in ("dispatch", "supplement")]


class World:
    def __init__(self, tmp: Path, mp, change="goal1", profiles=("chatgpt-web", "gemini-web")):
        self.tmp, self.mp = tmp, mp
        self.cwd = tmp / "proj"
        self.run = self.cwd / ".rsx" / "run" / change
        self.council = self.cwd / ".rsx" / "run" / "council"
        self.council.mkdir(parents=True)
        self.run.mkdir(parents=True)
        self.run_id = "run-prod-1"
        (tmp / "_none.json").write_text('{"setup": {"confirmed": true}, "consent": {"web_transfer": "allow", "paid_resources": "allow", "cli_fallback": "allow"}, "council": {"dispatch": {"chatgpt": {"plan":"merged","ship":"merged","review":"split","drift_hunt":"split","muse":"split"}}, "fallback": {"custom_backends": ["school-agent"]}}}', encoding="utf-8")
        mp.setenv("SLE_POLICY_GLOBAL", str(tmp / "_none.json"))
        for k in ("SLE_POLICY_SHA", "SLE_POLICY_STAGE", "SLE_POLICY_COMMAND", "SLE_POLICY_HOST", "SLE_POLICY_RUN_ID",
                  "SLE_RESOURCE_OBSERVATION"):
            mp.delenv(k, raising=False)
        mp.setenv("SLE_POLICY_SET", json.dumps({"council": {"dispatch": {"gemini_web": {
            "plan": "split", "ship": "split", "review": "split", "drift_hunt": "split", "muse": "split"}}}}))
        mp.setenv("SLE_WEB_COOLDOWN_DIR", str(tmp / "cool"))
        lk = sle_policy.lock(str(self.cwd), self.run_id)
        self.policy = lk["sha"]
        ns = argparse.Namespace(cwd=self.cwd, run_id=self.run_id, policy_digest=self.policy, profile=list(profiles))
        self.admission = direct_seat.admit(ns, probe=lambda n: (True, "fake"))["admission"]
        self.initial = self.cwd / "docs" / "initial.md"
        self.initial.parent.mkdir(parents=True)
        self.initial.write_text("initial locked evidence\n", encoding="utf-8")
        rc = ledger.main(["start", "--run", str(self.run), "--ledger-schema", "v2", "--run-id", self.run_id,
                          "--project-id", str(self.cwd.resolve()), "--contract-floor-digest", sha(b"floor"),
                          "--policy-digest", self.policy, "--initial-evidence", str(self.initial),
                          "--admission-artifact", self.admission, "--goal-id", change])
        assert rc == 0, "v2 start failed"
        self.start = ledger._ledger(self.run)[0]
        self.evid = self.cwd / "docs" / "criteria.md"
        self.evid.write_text("evidence A for review\n", encoding="utf-8")
        self.prompt = self.cwd / "docs" / "prompt.md"
        self.prompt.write_text("please review the criteria\n", encoding="utf-8")
        self.bridge, self.ego = Bridge(), Ego()
        mp.setattr(gpt, "TRANSPORT", self.bridge)
        mp.setattr(gpt, "ensure_pushed", lambda *a, **k: None)
        mp.setattr(gpt, "make_check_ref", lambda st: (lambda repo, s, p, ln=None: None))
        mp.setattr(gem, "_run_ego", self.ego)
        mp.setattr(direct_seat, "_probe", lambda p: (True, "fake"))

    def res(self, did):
        with ledger._ledger_lock(self.run, allow_closing=True) as a:
            return json.loads(json.dumps(a))["reservations"].get(did)

    def web_dispatch(self, profile, kind, stage, did, extra_evidence=(), evidence=None, inventory=None):
        argv = ["web-dispatch", "--cwd", str(self.cwd), "--run", str(self.run), "--profile", profile, "--kind", kind,
                "--stage", stage, "--evidence", str(evidence or self.evid), *map(str, extra_evidence),
                "--prompt-file", str(self.prompt), "--host", "claude", "--target-repo", "o/r", "--head-sha", hx("a"),
                "--sle-sha", hx("c"), "--mission", "m", "--task", "t", "--focus", "f", "--dispatch-id", did] + (
            ["--inventory-file", str(inventory)] if inventory else [])
        out = Out()
        gpt._cool_file().unlink(missing_ok=True)
        with contextlib.redirect_stdout(out):
            rc = direct_seat.main(argv)
        return rc, out.getvalue()

    def append_freeze(self):
        led = ledger._ledger(self.run)
        now = ledger._now()
        rec = {"event": "freeze", "ts": now, "ledger_schema": ledger.LEDGER_V2, "event_id": uuid.uuid4().hex,
               "event_seq": max(r.get("event_seq", 0) for r in led) + 1, "observed_at": now,
               "files": {str(self.evid.resolve()): ledger._sha(self.evid)}, "causation_ids": [self.start["event_id"]]}
        ledger._append(self.run, rec)

    def owner_scan(self):
        return ledger._scan_owner_effects(self.run, self.cwd, self.run_id)

    def packet(self, did):
        return json.loads(ledger._cas_packet_path(self.run, did).read_text(encoding="utf-8"))["objects"]

    def evidence_object(self, did):
        return next(o for o in self.packet(did) if o.get("role") not in ("context",) and "transport://" not in o["source_path"])

    def log_rows(self, name):
        f = self.council / name
        return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.is_file() else []

    def from_log(self, did, profile, kind, stage, evidences, report):
        argv = ["from-log", "--cwd", str(self.cwd), "--run", str(self.run), "--profile", profile, "--kind", kind,
                "--stage", stage, "--evidence", *map(str, evidences), "--dispatch-id", did, "--report", str(report)]
        out, err = Out(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = direct_seat.main(argv)
            except SystemExit as exc:
                return ("SystemExit", str(exc)), None
        return rc, (json.loads(out.getvalue())["artifact"] if rc == 0 else err.getvalue())

    def record(self, artifact):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ledger.main(["record-seat", "--run", str(self.run), "--artifact", artifact])
        return rc, out.getvalue() + err.getvalue()


def cli(mod, argv):
    out = Out()
    with contextlib.redirect_stdout(out):
        rc = mod.main(argv)
    lines = out.getvalue().strip().splitlines()
    try:
        return rc, json.loads(lines[-1]) if lines else None
    except ValueError:
        return rc, out.getvalue()


def gpt_reply(req, status="COMPLETE", **over):
    finding = {"title": "a.py boundary not checked", "severity": "Minor",
               "evidence": {"repo": "o/r", "sha": hx("a"), "path": "a.py", "lines": "1-2"}}
    r = {"protocol": gpt.PROTOCOL, "status": status,
         "reviewer": {"host": "chatgpt-web", "model": "GPT-X", "independence": "separate-conversation"},
         "contracts_read": [{"repo": "sleepeeee/sle", "sha": hx("c"), "path": "AGENTS.md"}],
         "coverage": {"checked": ["read AGENTS.md and council.md"], "not_checked": [], "limitations": []},
         "evidence_requests": [],
         "report_markdown": "This is a complete review report covering the contract, coverage, and every finding with explanations and recommendations for the main agent to spot check; files and lines cited were checked against the fixed snapshot, limits listed under coverage.",
         "score": 8, "verdict": None, "findings": [finding], "strategic_findings": []}
    if status == "NEED_EVIDENCE":
        r.update(evidence_requests=[{"need": "supply more evidence"}], score=None, findings=[])
    r.update({k: req[k] for k in gpt.ECHO})
    r.update(over)
    return "```json\n" + json.dumps(r, ensure_ascii=False, indent=2) + "\n```"


def gpt_collect(w, did, text, rid="r1"):
    w.bridge.queue("read", {"status": "ok", "fresh": True, "reply_id": rid, "human_turns": [], "reply_text": text})
    gpt._cool_file().unlink(missing_ok=True)
    a = argparse.Namespace(cwd=str(w.cwd), dispatch_id=did, wait_min=0, give_up=False, retry=False, replay=False,
                           ack_human=False, resend=False)
    return gpt.cmd_collect(a)


def gpt_give_up(w, did):
    a = argparse.Namespace(cwd=str(w.cwd), dispatch_id=did, wait_min=0, give_up=True, retry=False, replay=False,
                           ack_human=False, resend=False)
    return gpt.cmd_collect(a)


def gpt_supplement(w, did, evidence, attach=(), phase=None):
    gpt._cool_file().unlink(missing_ok=True)
    rc, out = cli(gpt, ["supplement", "--cwd", str(w.cwd), "--dispatch-id", did, "--evidence-file", str(evidence),
                        *(["--phase", phase] if phase else []), *(["--attach", *map(str, attach)] if attach else [])])
    return rc, out


def gem_reply(state, status="COMPLETE", supplement_id=None, **an):
    ident = {**state["request"], **({"supplement_id": supplement_id} if supplement_id else {})}
    analysis = {"status": status, "report_markdown": "This is a complete review report with enough meaningful characters for the Gemini parser to accept it." * 2,
                "coverage_checked": ["read AGENTS.md"], "limitations": [], "findings": [], "evidence_requests": [], "score": 8,
                "recommendation": "ok"}
    if status == "NEED_EVIDENCE":
        analysis["evidence_requests"] = ["need more evidence"]
    analysis.update(an)
    body = {"protocol": gem.PROTOCOL, "identity": ident, "analysis": analysis}
    return "```json\n" + json.dumps(body, ensure_ascii=False) + "\n```"


def gem_collect(w, did, text, status="ok", give_up=False):
    w.ego.queue("collect", {"status": status, "reply_text": text, "conv_url": gem._load(w.cwd, did)["conv_url"], "model": "Gemini X"})
    a = argparse.Namespace(cwd=str(w.cwd), dispatch_id=did, wait_min=0, give_up=give_up, replay=False, retry=False)
    return gem.cmd_collect(a)


def gem_supplement(w, did, evidence, attach=()):
    rc, out = cli(gem, ["supplement", "--cwd", str(w.cwd), "--dispatch-id", did, "--evidence-file", str(evidence),
                        *(["--attach", *map(str, attach)] if attach else [])])
    return rc, out
