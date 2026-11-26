#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""chatgpt_seat.py — council 的網頁席位（ChatGPT「SLE Council Reviewer」外掛，協議 sle-council-web/v1）。

council.py 不起子行程跑它；主代理經本檔派發、收回，結果寫進與 CLI 臂相同的
`<cwd>/.rsx/run/council/log.chatgpt.jsonl`，所以 --merge-log、wait_council.py、
check_goal_ledger.py 當它是一般席位（登記在 council_shared.WEB_SEATS）。
ChatGPT 專屬的事（外掛名、請求／回程契約、驗證）只住在這一檔；技能與 council.md 只描述流程。

底層橋接是使用者的 chatgpt-web-consult（gpt_consult.py，ego-browser 操作已登入的 chatgpt.com）。
本檔不複製它，只以子行程呼叫；找不到橋接＝席位不可用，照既有降級階梯補位。

子指令（輸出一行 JSON；`outcome` 是給主代理看的結論）：
  dispatch   固定 SHA 組請求、新對話送出、記 dispatch_start
  collect    讀回、驗證、寫 log／trace、標 done；pending 時再呼叫一次
  supplement NEED_EVIDENCE 時，同對話、同 dispatch_id 補證（或進入 cross_review）
outcome：COMPLETE／NEED_EVIDENCE／INCOMPLETE／INVALID／PENDING／HUMAN_INPUT／UNAVAILABLE／DUPLICATE
退出碼：0＝COMPLETE／NEED_EVIDENCE／PENDING／DUPLICATE；2＝HUMAN_INPUT；3＝其餘（席位沒給出可用結果，需降級）。
COMPLETE 只代表該席完成工作，不代表通過；放行仍由 /sle:review 的三值規則與呼叫方決定。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

PROTOCOL = "sle-council-web/v1"
PLUGIN = "SLE Council Reviewer"
SEAT = "chatgpt"
COMMANDS = {"review": "review", "drift_hunt": "drift_hunt", "drift-hunt": "drift_hunt", "muse": "muse"}
STATUSES = ("COMPLETE", "NEED_EVIDENCE", "INCOMPLETE")
ECHO = ("protocol", "dispatch_id", "command", "target_repo", "base_sha", "head_sha", "sle_repo", "sle_sha", "phase")
REQUIRED = ECHO + ("status", "reviewer", "contracts_read", "coverage", "evidence_requests",
                   "report_markdown", "score", "verdict", "findings")
SHA40 = re.compile(r"^[0-9a-f]{40}$")
DID = re.compile(r"^[A-Za-z0-9_.-]{8,64}$")
FENCE = re.compile(r"```[a-zA-Z]*[ \t]*\r?\n(.*?)\r?\n[ \t]*```", re.S)
DEFAULT_TIMEOUT_MIN = 90  # 派發到回收的總期限；超過記 unavailable 走降級
BRIDGE_RELATIVE = "chatgpt-web-consult/scripts/gpt_consult.py"
BRIDGE_ROOTS = (".claude/skills", ".agents/skills", ".gemini/config/skills")
PLUGIN_ROOT = Path(__file__).resolve().parent.parent


class SeatError(Exception):
    """呼叫端參數或前置條件錯誤（不是席位故障）。"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------- 橋接 ----------


def find_bridge() -> Path | None:
    env = os.environ.get("SLE_GPT_BRIDGE", "").strip()
    if env:
        return Path(env) if Path(env).is_file() else None
    for root in BRIDGE_ROOTS:
        p = Path.home() / root / BRIDGE_RELATIVE
        if p.is_file():
            return p
    return None


def _bridge_run(argv: list[str], cwd: str, timeout_s: int) -> dict:
    bridge = find_bridge()
    if bridge is None:
        return {"status": "error", "error": "bridge_not_found"}
    try:
        proc = subprocess.run([sys.executable, str(bridge), *argv], cwd=cwd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return {"status": "error", "error": "bridge_timeout"}
    for line in reversed((proc.stdout or "").strip().splitlines()):
        try:
            return json.loads(line)
        except ValueError:
            continue
    return {"status": "error", "error": "bridge_no_json", "stderr": (proc.stderr or "")[-400:]}


bridge = _bridge_run  # self-check 以 fake 取代


# ---------- 純函式：解析與驗證 ----------


def extract_response(text: str, did: str) -> tuple[dict | None, str]:
    """從回覆文字找出本次派發的唯一回程 JSON。回 (物件, 問題碼)；問題碼空字串＝成功。

    回覆常夾著 UI 標記與範例區塊，所以只認「能解析、protocol 正確、dispatch_id 相符」的 fenced 區塊；
    另有 protocol 正確卻 dispatch_id 不同的區塊＝過期或串錯對話，不當成本次回程。
    """
    mine, foreign = [], 0
    for m in FENCE.finditer(text or ""):
        try:
            obj = json.loads(m.group(1))
        except ValueError:
            continue
        if not isinstance(obj, dict) or obj.get("protocol") != PROTOCOL or "status" not in obj:
            continue
        if obj.get("dispatch_id") == did:
            mine.append(obj)
        else:
            foreign += 1
    if len(mine) > 1:
        return None, "duplicate_response_blocks"
    if mine:
        return mine[0], ""
    return None, "stale_dispatch_id" if foreign else "no_response_json"


def validate(resp: dict, req: dict) -> list[str]:
    """回傳問題清單；空＝合格。回程必須原值回顯請求鎖定的身分欄位，否則不是這次派發的答案。"""
    bad = [f"missing:{k}" for k in REQUIRED if k not in resp]
    bad += [f"echo_mismatch:{k}" for k in ECHO if k in resp and resp[k] != req.get(k)]
    if resp.get("status") not in STATUSES:
        bad.append("bad_status")
    if not isinstance(resp.get("findings"), list):
        bad.append("findings_not_list")
    rv = resp.get("reviewer")
    if not isinstance(rv, dict) or not str(rv.get("model") or "").strip():
        bad.append("reviewer_model_missing")
    if not isinstance(resp.get("report_markdown"), str) or not resp["report_markdown"].strip():
        bad.append("report_empty")
    if resp.get("status") == "COMPLETE" and req.get("command") == "review":
        sc = resp.get("score")
        if isinstance(sc, bool) or not isinstance(sc, (int, float)) or not 0 <= sc <= 10:
            bad.append("review_score_invalid")
    if resp.get("status") == "NEED_EVIDENCE" and not resp.get("evidence_requests"):
        bad.append("need_evidence_without_requests")
    return bad


def build_request(a: argparse.Namespace) -> dict:
    cmd = COMMANDS[a.command]
    for k in ("head_sha", "sle_sha"):
        if not SHA40.match(getattr(a, k) or ""):
            raise SeatError(f"--{k.replace('_', '-')} 必須是完整 40 位小寫 SHA")
    if a.base_sha and not SHA40.match(a.base_sha):
        raise SeatError("--base-sha 必須是完整 40 位小寫 SHA")
    auth = []
    for item in a.authorized_repo or []:
        repo, _, sha = item.partition("@")
        if not repo or not SHA40.match(sha):
            raise SeatError(f"--authorized-repo 格式 owner/name@40位SHA：{item}")
        auth.append({"repo": repo, "sha": sha})
    return {
        "protocol": PROTOCOL, "dispatch_id": a.dispatch_id, "command": cmd,
        "target_repo": a.target_repo, "head_sha": a.head_sha, "base_sha": a.base_sha or None,
        "sle_repo": a.sle_repo, "sle_sha": a.sle_sha,
        "mission": a.mission, "task": a.task, "stage": a.stage, "change": a.change or "",
        "round": a.round or 1, "focus": a.focus, "authorized_repos": auth,
        "phase": a.phase, "prior_response_id": a.prior_id or None,
    }


def verdict_text(resp: dict) -> str:
    return resp["report_markdown"]


# ---------- 狀態與 log ----------


def cdir(cwd: Path) -> Path:
    return cwd / ".rsx" / "run" / "council"


def state_file(cwd: Path, did: str) -> Path:
    if not DID.match(did or ""):
        raise SeatError("dispatch_id 只可含英數與 ._-，長度 8–64")
    return cdir(cwd) / "web" / f"{did}.json"


def load_state(cwd: Path, did: str) -> dict:
    p = state_file(cwd, did)
    if not p.is_file():
        raise SeatError(f"找不到派發狀態：{p}")
    return json.loads(p.read_text(encoding="utf-8"))


def save_state(cwd: Path, st: dict) -> None:
    p = state_file(cwd, st["request"]["dispatch_id"])
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def session_tag() -> str:
    for k in ("SLE_SESSION_TAG", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID"):
        v = os.environ.get(k, "").strip()
        if v:
            return v
    return ""


def log_row(cwd: Path, st: dict, **fields) -> dict:
    """寫 log.chatgpt.jsonl；欄位形狀與 council_arms._log 的臂紀錄相容（ts、arm、status、exit、rungs…）。"""
    rq = st["request"]
    rec = {"ts": st["started"], "arm": SEAT, "command": rq["command"], "session": session_tag(),
           "change": rq["change"], "round": rq["round"], "dispatch_id": rq["dispatch_id"],
           "conv_url": st.get("conv_url"), "source": "chatgpt-web", **fields}
    d = cdir(cwd)
    d.mkdir(parents=True, exist_ok=True)
    with (d / f"log.{SEAT}.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def write_trace(cwd: Path, st: dict, reply_text: str, resp: dict | None) -> str:
    rq = st["request"]
    d = cdir(cwd) / "traces"
    d.mkdir(parents=True, exist_ok=True)
    stamp = re.sub(r"[^0-9A-Za-z]", "", st["started"])[:20]
    p = d / f"{stamp}-{rq['command']}-{SEAT}-{rq['dispatch_id'][:8]}.log"
    rows = [{"event": "request", "request": rq, "conv_url": st.get("conv_url")},
            {"event": "raw_reply", "text": reply_text, "sha256": hashlib.sha256(reply_text.encode("utf-8")).hexdigest()}]
    if resp is not None:
        rows.append({"event": "result", "result": {"response": resp.get("report_markdown", "")}, "response": resp})
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return str(p)


def elapsed(st: dict) -> float:
    return round(time.time() - datetime.fromisoformat(st["started"]).timestamp(), 1)


def finish(cwd: Path, st: dict, outcome: str, code: int, status: str, *, resp: dict | None = None,
           reply_text: str = "", reason: str = "", extra: dict | None = None) -> tuple[dict, int]:
    """寫終態 log 並回傳給主代理的結論。未驗證通過的回程不進 verdict。"""
    model = ((resp or {}).get("reviewer") or {}).get("model") or ""
    rec = log_row(cwd, st, status=status, exit=code, elapsed_s=elapsed(st), reason=reason,
                  chars=len(verdict_text(resp)) if resp and status == "ok" else 0,
                  rungs=[{"rung": 1, "model": model, "status": status if status != "ok" else "ok", "exit": code}]
                  if model else [],
                  model_source="self-reported" if model else "",
                  independence=((resp or {}).get("reviewer") or {}).get("independence", ""),
                  trace_path=write_trace(cwd, st, reply_text, resp) if reply_text else "")
    st["finished"] = rec["ts"]
    save_state(cwd, st)
    out = {"outcome": outcome, "dispatch_id": st["request"]["dispatch_id"], "conv_url": st.get("conv_url"),
           "reason": reason, "model": model, "log_status": status, **(extra or {})}
    if resp is not None and status == "ok":
        out.update(score=resp.get("score"), verdict=resp.get("verdict"), findings=resp.get("findings"),
                   coverage=resp.get("coverage"), report_markdown=verdict_text(resp),
                   contracts_read=resp.get("contracts_read"))
    return out, code


# ---------- 子指令 ----------


def _git(repo: Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=60)
    return p.stdout.strip() if p.returncode == 0 else ""


def ensure_pushed(repo: Path, sha: str) -> None:
    if not _git(repo, "cat-file", "-t", sha):
        raise SeatError(f"{repo} 找不到 commit {sha}")
    if not _git(repo, "branch", "-r", "--contains", sha):
        raise SeatError(f"{sha} 還沒推到遠端；先依專案 Git 策略 commit 並 push，ChatGPT 只讀得到已推送的固定 SHA")


def cmd_dispatch(a: argparse.Namespace) -> tuple[dict, int]:
    cwd = Path(a.cwd)
    if not cwd.is_absolute():
        raise SeatError("--cwd 必須是絕對路徑")
    if cwd.resolve() == PLUGIN_ROOT:
        raise SeatError("--cwd 不可指向 plugin 本體（會生出 .rsx/run/）；dogfood 請指 C:/sle_speace")
    a.dispatch_id = a.dispatch_id or f"{COMMANDS[a.command]}-{uuid.uuid4().hex[:12]}"
    if not DID.match(a.dispatch_id):
        raise SeatError("dispatch_id 只可含英數與 ._-，長度 8–64")
    if state_file(cwd, a.dispatch_id).exists():
        raise SeatError(f"dispatch_id 已用過：{a.dispatch_id}（不可重用；要補證請用 supplement）")
    req = build_request(a)
    repo = Path(a.repo_dir or a.cwd)
    ensure_pushed(repo, req["head_sha"])
    if req["base_sha"]:
        ensure_pushed(repo, req["base_sha"])
    body = "SLE_COUNCIL_REQUEST\n" + json.dumps(req, ensure_ascii=False, indent=2)
    if a.context_file:
        body += "\n\n補充資料（非契約欄位，僅供取證參考）：\n" + Path(a.context_file).read_text(encoding="utf-8-sig")
    msg = cdir(cwd) / "web" / f"{a.dispatch_id}.request.md"
    msg.parent.mkdir(parents=True, exist_ok=True)
    msg.write_text(body, encoding="utf-8")
    topic = f"sle-{a.dispatch_id}"
    st = {"request": req, "topic": topic, "started": now(), "bridge_cwd": str(repo), "collected": [],
          "deadline": time.time() + 60 * (a.timeout_min or DEFAULT_TIMEOUT_MIN), "expected_phase": req["phase"]}
    save_state(cwd, st)
    log_row(cwd, st, status="dispatch_start", phase="dispatch")
    res = bridge(["send", "--new", "--topic", topic, "--message", str(msg), "--mention", PLUGIN], str(repo), 660)
    st["conv_url"] = res.get("conv_url")
    if res.get("status") != "sent":
        return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason=f"send_{res.get('status')}:{res.get('error', '')}")
    save_state(cwd, st)
    return {"outcome": "SENT", "dispatch_id": a.dispatch_id, "conv_url": st["conv_url"], "topic": topic,
            "deadline_min": a.timeout_min or DEFAULT_TIMEOUT_MIN}, 0


def cmd_collect(a: argparse.Namespace) -> tuple[dict, int]:
    cwd = Path(a.cwd)
    st = load_state(cwd, a.dispatch_id)
    if st.get("finished"):
        return {"outcome": "DUPLICATE", "dispatch_id": a.dispatch_id, "reason": "already_finalized"}, 0
    req = st["request"]
    res = bridge(["read", "--topic", st["topic"], "--wait-min", str(a.wait_min)], st["bridge_cwd"], a.wait_min * 60 + 240)
    s = res.get("status")
    if s == "pending" or (s == "ok" and not res.get("fresh")):
        if time.time() > st["deadline"]:
            return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason="timeout")
        return {"outcome": "PENDING", "dispatch_id": a.dispatch_id}, 0
    if s in ("handoff", "selector_missing", "gen_error", "error"):
        return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason=f"bridge_{s}:{res.get('error', '')}")
    if s != "ok":
        return finish(cwd, st, "INVALID", 3, "weak", reason=f"bridge_unexpected_status:{s}")
    humans = res.get("human_turns") or []
    if humans and not a.ack_human:
        return {"outcome": "HUMAN_INPUT", "dispatch_id": a.dispatch_id, "human_turns": humans,
                "note": "使用者在網頁插話；先納入再帶 --ack-human 重跑 collect"}, 2
    text, rid = res.get("reply_text") or "", res.get("reply_id")
    if rid in st["collected"]:
        return {"outcome": "DUPLICATE", "dispatch_id": a.dispatch_id, "reason": "reply_already_collected"}, 0
    exp = dict(req, phase=st["expected_phase"])
    resp, why = extract_response(text, req["dispatch_id"])
    problems = [why] if why else validate(resp, exp)
    done_args = ["done", "--topic", st["topic"], "--reply-id", rid or "", "--human-ids", *[h["id"] for h in humans]]
    if problems:
        bridge(done_args, st["bridge_cwd"], 120)  # 壞回覆也標已處理，避免下次當新回覆重複判
        st["collected"].append(rid)
        return finish(cwd, st, "INVALID", 3, "weak", reply_text=text, reason=",".join(problems))
    bridge(done_args, st["bridge_cwd"], 120)
    st["collected"].append(rid)
    if resp["status"] == "NEED_EVIDENCE":
        log_row(cwd, st, status="need_evidence", exit=0, elapsed_s=elapsed(st), reply_id=rid)
        save_state(cwd, st)
        return {"outcome": "NEED_EVIDENCE", "dispatch_id": a.dispatch_id, "evidence_requests": resp["evidence_requests"],
                "model": resp["reviewer"]["model"]}, 0
    if resp["status"] == "INCOMPLETE":
        return finish(cwd, st, "INCOMPLETE", 3, "weak", resp=resp, reply_text=text, reason="seat_incomplete",
                      extra={"evidence_requests": resp["evidence_requests"]})
    return finish(cwd, st, "COMPLETE", 0, "ok", resp=resp, reply_text=text)


def cmd_supplement(a: argparse.Namespace) -> tuple[dict, int]:
    cwd = Path(a.cwd)
    st = load_state(cwd, a.dispatch_id)
    if st.get("finished"):
        raise SeatError("這次派發已終結；head 或契約變了要用新的 dispatch_id 重派")
    prior = st["collected"][-1] if st["collected"] else None
    if prior is None:
        raise SeatError("還沒有收回過回覆，不能補證；先 collect")
    msg_obj = {"protocol": PROTOCOL, "kind": "SLE_COUNCIL_SUPPLEMENT", "dispatch_id": a.dispatch_id,
               "prior_response_id": prior, "phase": a.phase or st["expected_phase"],
               "head_sha": st["request"]["head_sha"], "sle_sha": st["request"]["sle_sha"]}
    body = "SLE_COUNCIL_SUPPLEMENT\n" + json.dumps(msg_obj, ensure_ascii=False, indent=2) + "\n\n補充資料：\n" \
        + Path(a.evidence_file).read_text(encoding="utf-8-sig")
    msg = cdir(cwd) / "web" / f"{a.dispatch_id}.supplement{len(st['collected'])}.md"
    msg.write_text(body, encoding="utf-8")
    res = bridge(["send", "--topic", st["topic"], "--message", str(msg), "--mention", PLUGIN, "--ack-human"],
                 st["bridge_cwd"], 660)
    if res.get("status") != "sent":
        return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason=f"supplement_send_{res.get('status')}:{res.get('error', '')}")
    st["expected_phase"] = msg_obj["phase"]
    st["deadline"] = time.time() + 60 * (a.timeout_min or DEFAULT_TIMEOUT_MIN)
    save_state(cwd, st)
    return {"outcome": "SENT", "dispatch_id": a.dispatch_id, "supplement": True}, 0


# ---------- self-check（不碰真實 ChatGPT；橋接以 fake 取代）----------


def _self_check() -> int:
    import tempfile
    from datetime import timedelta

    import wait_council

    def sha(c: str) -> str:
        return c * 40

    def reply(req: dict, **over) -> str:
        r = {"protocol": PROTOCOL, "status": "COMPLETE", "reviewer": {"host": "chatgpt-web", "model": "GPT-X",
             "independence": "separate-conversation"}, "contracts_read": [], "coverage": {}, "evidence_requests": [],
             "report_markdown": "報告", "score": 8, "verdict": None, "findings": []}
        r.update({k: req[k] for k in ECHO})
        r.update(over)
        noise = '<box>\n  ```json\n  {"protocol": "sle-council-web/v1", "dispatch_id": "<unique-id>", "status": "x"}\n  ```\n</box>\n'
        return noise + "```json\n" + json.dumps(r, ensure_ascii=False, indent=2) + "\n```"

    ns = argparse.Namespace(command="review", dispatch_id=None, target_repo="o/r", head_sha=sha("a"), base_sha=sha("b"),
                            sle_repo="sleepeeee/sle", sle_sha=sha("c"), mission="m", task="t", stage="s", change="ch",
                            round=1, focus="f", authorized_repo=None, phase="independent", prior_id=None,
                            context_file=None, timeout_min=None, repo_dir=None, cwd=None)
    req = build_request(argparse.Namespace(**{**vars(ns), "dispatch_id": "review-test0001"}))

    # 1 解析：UI 範例區塊不算、唯一合法區塊被取出、重複與串錯對話被擋
    r, why = extract_response(reply(req), req["dispatch_id"])
    assert r and not why, "1a 應取出唯一回程"
    assert extract_response("沒有 json", req["dispatch_id"])[1] == "no_response_json", "1b"
    assert extract_response(reply(req, dispatch_id="other-id-0002"), req["dispatch_id"])[1] == "stale_dispatch_id", "1c 串錯對話"
    assert extract_response(reply(req) + "\n" + reply(req), req["dispatch_id"])[1] == "duplicate_response_blocks", "1d 重複"
    # 2 驗證：突變逐項應被抓
    assert validate(r, req) == [], "2a 合格回程不應有問題"
    for k, v, tag in (("head_sha", sha("d"), "echo_mismatch:head_sha"), ("sle_sha", sha("d"), "echo_mismatch:sle_sha"),
                      ("status", "DONE", "bad_status"), ("score", None, "review_score_invalid"),
                      ("score", 11, "review_score_invalid"), ("report_markdown", " ", "report_empty"),
                      ("reviewer", {"host": "x"}, "reviewer_model_missing"), ("findings", {}, "findings_not_list")):
        assert tag in validate(dict(r, **{k: v}), req), f"2b 突變 {k} 應被抓：{tag}"
    assert "need_evidence_without_requests" in validate(dict(r, status="NEED_EVIDENCE"), req), "2c"
    assert validate(dict(r, score=None, command="muse"), dict(req, command="muse")) == [], "2d muse 允許 score=null"
    assert "missing:findings" in validate({k: v for k, v in r.items() if k != "findings"}, req), "2e 缺欄位"

    # 3 完整流程（fake 橋接、fake git）
    global bridge, ensure_pushed
    saved = (bridge, ensure_pushed)
    ensure_pushed = lambda repo, s: None
    calls: list[list[str]] = []
    script: dict = {}

    def fake(argv, cwd, timeout):
        calls.append(argv)
        return script.get(argv[0], {"status": "error", "error": "unscripted"})

    bridge = fake
    try:
        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td)
            ns.cwd = td

            def run(cmd: str, **kw):
                a = argparse.Namespace(**{**vars(ns), **kw})
                return {"dispatch": cmd_dispatch, "collect": cmd_collect, "supplement": cmd_supplement}[cmd](a)

            def started():
                script["send"] = {"status": "sent", "conv_url": "https://chatgpt.com/c/x"}
                out, code = run("dispatch")
                assert out["outcome"] == "SENT" and code == 0, out
                return out["dispatch_id"]

            def rq(did):
                return load_state(cwd, did)["request"]

            def col(did, **kw):
                return run("collect", dispatch_id=did, wait_min=0, ack_human=False, **kw)

            # 3a 正常回收；mention 帶外掛名、新對話
            did = started()
            assert calls[-1][:2] == ["send", "--new"] and PLUGIN in calls[-1], calls[-1]
            script["read"] = {"status": "pending"}
            assert col(did)[0]["outcome"] == "PENDING"
            script["read"] = {"status": "ok", "fresh": True, "reply_id": "r1", "human_turns": [], "reply_text": reply(rq(did))}
            out, code = col(did)
            assert out["outcome"] == "COMPLETE" and code == 0 and out["score"] == 8 and out["model"] == "GPT-X", out
            rows = [json.loads(l) for l in (cdir(cwd) / "log.chatgpt.jsonl").read_text(encoding="utf-8").splitlines()]
            assert [r["status"] for r in rows] == ["dispatch_start", "ok"] and rows[-1]["rungs"][0]["model"] == "GPT-X", rows
            since = datetime.now(timezone.utc) - timedelta(minutes=5)
            mine, _ = wait_council.scan(cwd, since, "review", ("chatgpt",), "")
            assert mine.get("chatgpt", {}).get("status") == "ok", "3a wait_council 要認得 chatgpt 席"
            assert col(did)[0]["outcome"] == "DUPLICATE", "3b 已終結不重複收"
            # 3c 串錯對話／過期：INVALID 且不進 verdict
            did = started()
            script["read"] = {"status": "ok", "fresh": True, "reply_id": "r2", "human_turns": [],
                              "reply_text": reply(dict(rq(did), dispatch_id="zzzzzzzz-old"))}
            out, code = col(did)
            assert out["outcome"] == "INVALID" and code == 3 and "report_markdown" not in out, out
            # 3d 使用者插話：先交給主代理，不終結
            did = started()
            script["read"] = {"status": "ok", "fresh": True, "reply_id": "r3", "human_turns": [{"id": "h1", "text": "hi"}],
                              "reply_text": reply(rq(did))}
            out, code = col(did)
            assert out["outcome"] == "HUMAN_INPUT" and code == 2 and not load_state(cwd, did).get("finished"), out
            out, code = run("collect", dispatch_id=did, wait_min=0, ack_human=True)
            assert out["outcome"] == "COMPLETE" and calls[-1][-1] == "h1", (out, calls[-1])
            # 3e NEED_EVIDENCE → supplement → COMPLETE（同 dispatch_id、同對話）
            did = started()
            script["read"] = {"status": "ok", "fresh": True, "reply_id": "r4", "human_turns": [],
                              "reply_text": reply(rq(did), status="NEED_EVIDENCE", evidence_requests=[{"need": "log"}], score=None)}
            out, code = col(did)
            assert out["outcome"] == "NEED_EVIDENCE" and code == 0 and not load_state(cwd, did).get("finished"), out
            ev = cwd / "ev.md"
            ev.write_text("證據", encoding="utf-8")
            script["send"] = {"status": "sent", "conv_url": "https://chatgpt.com/c/x"}
            out, _ = run("supplement", dispatch_id=did, evidence_file=str(ev), phase=None)
            assert out["outcome"] == "SENT" and "--new" not in calls[-1] and calls[-1][calls[-1].index("--topic") + 1] == f"sle-{did}", calls[-1]
            script["read"] = {"status": "ok", "fresh": True, "reply_id": "r5", "human_turns": [], "reply_text": reply(rq(did))}
            assert col(did)[0]["outcome"] == "COMPLETE", "3e 補證後完成"
            # 3f 已終結後再收（舊回覆）不重複判
            script["read"] = {"status": "ok", "fresh": False, "reply_id": "r5", "human_turns": []}
            assert col(did)[0]["outcome"] == "DUPLICATE"
            # 3g 橋接 handoff（額度／驗證）→ UNAVAILABLE、exit 3
            did = started()
            script["read"] = {"status": "handoff", "error": "challenge"}
            out, code = col(did)
            assert out["outcome"] == "UNAVAILABLE" and code == 3 and "bridge_handoff" in out["reason"], out
            # 3h 送不出去
            script["send"] = {"status": "selector_missing", "error": "mention_not_selected"}
            out, code = run("dispatch")
            assert out["outcome"] == "UNAVAILABLE" and code == 3, out
            # 3i 逾時
            did = started()
            st = load_state(cwd, did)
            st["deadline"] = time.time() - 1
            save_state(cwd, st)
            script["read"] = {"status": "pending"}
            out, code = col(did)
            assert out["outcome"] == "UNAVAILABLE" and out["reason"] == "timeout", out
            # 3j INCOMPLETE 不當成功
            did = started()
            script["read"] = {"status": "ok", "fresh": True, "reply_id": "r6", "human_turns": [],
                              "reply_text": reply(rq(did), status="INCOMPLETE", score=None)}
            out, code = col(did)
            assert out["outcome"] == "INCOMPLETE" and code == 3 and out["log_status"] == "weak" and "report_markdown" not in out, out
            # 3k dispatch_id 不可重用、cwd 不可是 plugin 本體
            try:
                run("dispatch", dispatch_id=did)
                raise AssertionError("3k 重用 dispatch_id 應被拒")
            except SeatError:
                pass
            try:
                run("dispatch", cwd=str(PLUGIN_ROOT))
                raise AssertionError("3k cwd=plugin 本體應被拒")
            except SeatError:
                pass
    finally:
        bridge, ensure_pushed = saved
    # 4 找不到橋接 → 不可用，不丟例外
    old = os.environ.get("SLE_GPT_BRIDGE")
    os.environ["SLE_GPT_BRIDGE"] = str(Path(__file__).with_name("no_such_bridge.py"))
    try:
        assert _bridge_run(["read"], ".", 5)["error"] == "bridge_not_found", "4"
    finally:
        if old is None:
            os.environ.pop("SLE_GPT_BRIDGE", None)
        else:
            os.environ["SLE_GPT_BRIDGE"] = old
    print("chatgpt_seat self-check: ALL PASS")
    return 0


# ---------- CLI ----------


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--self-check", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    d = sub.add_parser("dispatch")
    d.add_argument("--cwd", required=True)
    d.add_argument("--repo-dir", help="被審 repo 的本機目錄（驗 SHA 已推送、橋接的工作目錄）；預設 --cwd")
    d.add_argument("--command", required=True, choices=sorted(COMMANDS))
    d.add_argument("--dispatch-id")
    d.add_argument("--target-repo", required=True)
    d.add_argument("--head-sha", required=True)
    d.add_argument("--base-sha")
    d.add_argument("--sle-repo", default="sleepeeee/sle")
    d.add_argument("--sle-sha", required=True)
    d.add_argument("--mission", required=True)
    d.add_argument("--task", required=True)
    d.add_argument("--stage", required=True)
    d.add_argument("--change", default="")
    d.add_argument("--round", type=int, default=1)
    d.add_argument("--focus", required=True)
    d.add_argument("--authorized-repo", action="append", metavar="OWNER/NAME@SHA")
    d.add_argument("--phase", choices=["independent", "cross_review"], default="independent")
    d.add_argument("--prior-id")
    d.add_argument("--context-file")
    d.add_argument("--timeout-min", type=int)
    c = sub.add_parser("collect")
    c.add_argument("--cwd", required=True)
    c.add_argument("--dispatch-id", required=True)
    c.add_argument("--wait-min", type=int, default=8)
    c.add_argument("--ack-human", action="store_true")
    s = sub.add_parser("supplement")
    s.add_argument("--cwd", required=True)
    s.add_argument("--dispatch-id", required=True)
    s.add_argument("--evidence-file", required=True)
    s.add_argument("--phase", choices=["independent", "cross_review"])
    s.add_argument("--timeout-min", type=int)
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = parser()
    a = ap.parse_args(argv)
    if a.self_check:
        return _self_check()
    if not a.cmd:
        ap.print_usage(sys.stderr)
        return 2
    try:
        out, code = {"dispatch": cmd_dispatch, "collect": cmd_collect, "supplement": cmd_supplement}[a.cmd](a)
    except (SeatError, OSError, ValueError) as exc:
        out, code = {"outcome": "ERROR", "error": str(exc)}, 3
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
