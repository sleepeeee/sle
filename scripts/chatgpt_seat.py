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
DEFAULT_TIMEOUT_MIN = 90  # 每次派發或補證各自的等待期限；超過記 unavailable 走降級
MAX_EVIDENCE_ROUNDS = 2  # 同一派發最多補證幾次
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
    """回傳問題清單；空＝合格。回程必須原值回顯請求鎖定的身分欄位，否則不是這次派發的答案；
    COMPLETE 還要有實質證明（讀過的契約、覆蓋範圍、可回查的 finding 證據），不能只靠自報分數過關。"""
    bad = [f"missing:{k}" for k in REQUIRED if k not in resp]
    bad += [f"echo_mismatch:{k}" for k in ECHO if k in resp and resp[k] != req.get(k)]
    status, cmd = resp.get("status"), req.get("command")
    if status not in STATUSES:
        bad.append("bad_status")
    rv = resp.get("reviewer")
    if not isinstance(rv, dict) or not str(rv.get("model") or "").strip():
        bad.append("reviewer_model_missing")
    if not isinstance(resp.get("report_markdown"), str) or not resp["report_markdown"].strip():
        bad.append("report_empty")
    findings = resp.get("findings")
    if not isinstance(findings, list):
        bad.append("findings_not_list")
        findings = []
    locked = {req.get(k) for k in ("head_sha", "base_sha", "sle_sha")} - {None}
    locked |= {x.get("sha") for x in req.get("authorized_repos") or [] if isinstance(x, dict)}
    critical = False
    for f in findings:
        evs = f.get("evidence") if isinstance(f, dict) else None
        evs = [evs] if isinstance(evs, dict) else evs  # 真實回程：evidence 可是單一物件，也可是物件陣列（一條 finding 多處證據）
        if not (isinstance(f, dict) and f.get("title") and isinstance(evs, list) and evs
                and all(isinstance(e, dict) and all(e.get(k) for k in ("repo", "sha", "path")) for e in evs)):
            bad.append("finding_malformed")
            continue
        if any(e["sha"] not in locked for e in evs):
            bad.append("finding_evidence_sha_unlocked")
        sev = str(f.get("severity") or "").lower()
        if sev in ("critical", "major") and not all(str(e.get("lines") or "").strip() for e in evs):
            bad.append("finding_missing_lines")
        critical = critical or sev == "critical"
    score = resp.get("score")
    if status == "COMPLETE":
        cov = resp.get("coverage")
        if not isinstance(resp.get("contracts_read"), list) or not resp["contracts_read"]:
            bad.append("complete_without_contracts_read")
        if not isinstance(cov, dict) or not isinstance(cov.get("checked"), list) or not cov["checked"]:
            bad.append("complete_without_coverage")
        if cmd == "drift_hunt" and not isinstance(resp.get("strategic_findings"), list):
            bad.append("drift_without_strategic_findings")
        if cmd == "review":
            if isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 10:
                bad.append("review_score_invalid")
            elif critical and score >= 7:
                bad.append("score_conflicts_critical")
    if status == "NEED_EVIDENCE" and not resp.get("evidence_requests"):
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


def inventory_block(path: str, inline: bool = True) -> str:
    """把 drift-hunt 的 .rsx 機械清單（JSONL）轉成可貼進網頁的文字。

    ChatGPT 讀不到本機，清單只能內嵌。.rsx/run/ 以外逐行原文；run/ 底下是臂的 log／trace／暫存，
    量大且技能本就規定「只看檔名與 metadata」，改給各子目錄筆數（機械計算，非摘要）。
    完整檔 sha256 一併附上，讓人能對回原檔。inline=False 時不內嵌任何列，只留筆數與 sha256（原檔另以附件上傳）。
    """
    raw = Path(path).read_bytes()
    rows = [json.loads(l) for l in raw.decode("utf-8").splitlines() if l.strip()]
    keep, counts = [], {}
    for r in rows:
        norm = str(r.get("path", "")).replace("\\", "/")
        if "/.rsx/run/" in norm:
            sub = norm.split("/.rsx/run/", 1)[1].split("/", 1)[0]
            counts[sub] = counts.get(sub, 0) + 1
        else:
            keep.append(r)
    if not inline:
        return (f"本機 .rsx 機械清單（原始 metadata，未摘要）已作為附件上傳：{Path(path).name}，總 {len(rows)} 行，"
                f"完整檔 sha256={hashlib.sha256(raw).hexdigest()}。只有 metadata，沒有任何檔案內容。")
    return (f"本機 .rsx 機械清單（原始 metadata，非摘要）：總 {len(rows)} 行，完整檔 sha256={hashlib.sha256(raw).hexdigest()}。\n"
            f"下列為 .rsx/run/ 以外的 {len(keep)} 行原文；.rsx/run/ 的 {sum(counts.values())} 行只給各子目錄筆數：\n"
            + json.dumps(counts, ensure_ascii=False, sort_keys=True) + "\n"
            + "\n".join(json.dumps(r, ensure_ascii=False) for r in keep))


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
    st = json.loads(p.read_text(encoding="utf-8"))
    for k, v in (("collected", []), ("replies", []), ("supplements", []), ("send_uncertain", False)):
        st.setdefault(k, v)  # 向下相容：舊版程式建立的派發狀態沒有這些欄位
    if isinstance(st.get("finished"), str):  # 舊版 finished 是時間字串
        st["finished"] = {"ts": st["finished"], "status": "unknown", "outcome": "", "phase": ""}
    return st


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
    """寫 log.chatgpt.jsonl；欄位形狀與 council_arms._log 的臂紀錄相容（ts、arm、status、exit、rungs…）。

    每一列的 ts 都是寫入當下（--merge-log 以 ts 去重，同派發的起始列與終態列若共用 ts，終態會被吃掉）；
    派發開始時間另放 started，elapsed_s 由它算。
    """
    rq = st["request"]
    rec = {"ts": now(), "started": st["started"], "arm": SEAT, "command": rq["command"], "session": session_tag(),
           "change": rq["change"], "round": rq["round"], "dispatch_id": rq["dispatch_id"],
           "phase": st["expected_phase"], "conv_url": st.get("conv_url"), "source": "chatgpt-web", **fields}
    d = cdir(cwd)
    d.mkdir(parents=True, exist_ok=True)
    with (d / f"log.{SEAT}.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def trace_enabled() -> bool:
    return os.environ.get("SLE_COUNCIL_TRACE", "1") != "0"  # 與 council_arms 同一個隱私逃生口


def persist_reply(cwd: Path, st: dict, rid: str, text: str, resp: dict | None) -> str:
    """回覆先落地再 ack：原文存 web/<id>.reply<N>.txt、結構化結果（若有）進 trace。逃生口關閉時只留 sha256。"""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    rec = {"reply_id": rid, "sha256": digest, "chars": len(text), "saved": ""}
    if trace_enabled():
        p = cdir(cwd) / "web" / f"{st['request']['dispatch_id']}.reply{len(st['replies']) + 1}.txt"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        rec["saved"] = str(p)
    st["replies"].append(rec)
    return write_trace(cwd, st, text, resp) if trace_enabled() else ""


def write_trace(cwd: Path, st: dict, reply_text: str, resp: dict | None) -> str:
    rq = st["request"]
    d = cdir(cwd) / "traces"
    d.mkdir(parents=True, exist_ok=True)
    stamp = re.sub(r"[^0-9A-Za-z]", "", st["started"])[:20]
    p = d / f"{stamp}-{rq['command']}-{SEAT}-{rq['dispatch_id'][:8]}-{len(st['replies'])}.log"
    rows = [{"event": "request", "request": rq, "conv_url": st.get("conv_url")},
            {"event": "raw_reply", "text": reply_text, "sha256": hashlib.sha256(reply_text.encode("utf-8")).hexdigest()}]
    if resp is not None:
        rows.append({"event": "result", "result": {"response": resp.get("report_markdown", "")}, "response": resp})
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return str(p)


def elapsed(st: dict) -> float:
    return round(time.time() - datetime.fromisoformat(st["started"]).timestamp(), 1)


def finish(cwd: Path, st: dict, outcome: str, code: int, status: str, *, resp: dict | None = None,
           trace: str = "", reason: str = "", extra: dict | None = None) -> tuple[dict, int]:
    """寫終態 log 並回傳給主代理的結論。未驗證通過的回程不進 verdict。"""
    model = ((resp or {}).get("reviewer") or {}).get("model") or ""
    rec = log_row(cwd, st, status=status, exit=code, elapsed_s=elapsed(st), reason=reason,
                  chars=len(verdict_text(resp)) if resp and status == "ok" else 0,
                  rungs=[{"rung": 1, "model": model, "status": status, "exit": code}] if model else [],
                  model_source="self-reported" if model else "",
                  independence=((resp or {}).get("reviewer") or {}).get("independence", ""), trace_path=trace)
    st["finished"] = {"ts": rec["ts"], "status": status, "outcome": outcome, "phase": st["expected_phase"]}
    save_state(cwd, st)
    out = {"outcome": outcome, "dispatch_id": st["request"]["dispatch_id"], "conv_url": st.get("conv_url"),
           "reason": reason, "model": model, "log_status": status, **(extra or {})}
    if resp is not None and status == "ok":
        known = set(REQUIRED) | {"strategic_findings"}
        out.update(score=resp.get("score"), verdict=resp.get("verdict"), findings=resp.get("findings"),
                   strategic_findings=resp.get("strategic_findings"), coverage=resp.get("coverage"),
                   report_markdown=verdict_text(resp), contracts_read=resp.get("contracts_read"),
                   extra_fields={k: v for k, v in resp.items() if k not in known})  # muse 的假說、替代方案等不丟
    return out, code


# ---------- 子指令 ----------


def _git(repo: Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=120)
    return p.stdout.strip() if p.returncode == 0 else ""


def remote_matches(url: str, target: str) -> bool:
    """remote URL 是否指向 GitHub 的 <owner/name>（https 與 ssh 寫法都認，大小寫不分）。"""
    m = re.search(r"github\.com[:/]+([^/]+)/([^/]+?)(?:\.git)?/?$", url.strip(), re.I)
    return bool(m) and f"{m.group(1)}/{m.group(2)}".lower() == target.lower()


def ensure_pushed(repo: Path, sha: str, target: str) -> None:
    """要求 sha 已在 GitHub 的 target 倉庫上：找出指向 target 的 remote、fetch 它、再查它的遠端分支包含 sha。

    只看本機 remote-tracking ref 會被過期或指錯倉庫騙過，所以一定先對對的 remote 做 fetch。
    """
    if not _git(repo, "cat-file", "-t", sha):
        raise SeatError(f"{repo} 找不到 commit {sha}")
    remotes = [r for r in _git(repo, "remote").split() if remote_matches(_git(repo, "remote", "get-url", r), target)]
    if not remotes:
        raise SeatError(f"{repo} 沒有指向 github.com/{target} 的 remote；網頁席位只讀得到該 GitHub 倉庫")
    name = remotes[0]
    p = subprocess.run(["git", "-C", str(repo), "fetch", "-q", name], capture_output=True, text=True, timeout=300)
    if p.returncode != 0:
        raise SeatError(f"fetch {name} 失敗，無法驗證 {sha} 已推送：{p.stderr.strip()[-200:]}")
    heads = [b.strip() for b in _git(repo, "branch", "-r", "--contains", sha).splitlines() if b.strip().startswith(name + "/")]
    if not heads:
        raise SeatError(f"{sha} 還沒推到 {name}（{target}）；先依專案 Git 策略 commit 並 push，ChatGPT 只讀得到已推送的固定 SHA")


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
    ensure_pushed(repo, req["head_sha"], req["target_repo"])
    if req["base_sha"]:
        ensure_pushed(repo, req["base_sha"], req["target_repo"])
    body = "SLE_COUNCIL_REQUEST\n" + json.dumps(req, ensure_ascii=False, indent=2)
    if a.context_file:
        body += "\n\n補充資料（非契約欄位，僅供取證參考）：\n" + Path(a.context_file).read_text(encoding="utf-8-sig")
    attach = _attachments(a)
    if a.inventory_file:
        body += "\n\n" + inventory_block(a.inventory_file, a.inventory_inline)
    msg = cdir(cwd) / "web" / f"{a.dispatch_id}.request.md"
    msg.parent.mkdir(parents=True, exist_ok=True)
    msg.write_text(body, encoding="utf-8")
    topic = f"sle-{a.dispatch_id}"
    st = {"request": req, "topic": topic, "started": now(), "bridge_cwd": str(repo), "collected": [], "replies": [],
          "supplements": [], "send_uncertain": False, "expected_phase": req["phase"],
          "deadline": time.time() + 60 * (a.timeout_min or DEFAULT_TIMEOUT_MIN)}
    save_state(cwd, st)
    log_row(cwd, st, status="dispatch_start", phase="dispatch")
    res = bridge(["send", "--new", "--topic", topic, "--message", str(msg), *attach, "--mention", PLUGIN], str(repo), 660)
    st["conv_url"] = res.get("conv_url")
    if res.get("status") != "sent":
        if st["conv_url"]:  # 橋接契約：帶 conv_url 的 error＝訊息可能已送出，先 read 對帳，不重派、不判死
            st["send_uncertain"] = True
            save_state(cwd, st)
            return {"outcome": "SENT", "dispatch_id": a.dispatch_id, "conv_url": st["conv_url"], "topic": topic,
                    "send_unconfirmed": True, "note": "送達未確認；用 collect 對帳，不要重派"}, 0
        return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason=f"send_{res.get('status')}:{res.get('error', '')}")
    save_state(cwd, st)
    return {"outcome": "SENT", "dispatch_id": a.dispatch_id, "conv_url": st["conv_url"], "topic": topic,
            "deadline_min": a.timeout_min or DEFAULT_TIMEOUT_MIN}, 0


def _attachments(a: argparse.Namespace) -> list[str]:
    """橋接 --attach 參數：--attach 指定的檔，加上預設以附件上傳的 .rsx 清單原檔（--inventory-inline 才改內嵌）。"""
    files = [str(Path(f).resolve()) for f in (a.attach or [])]
    if a.inventory_file and not a.inventory_inline:
        files.append(str(Path(a.inventory_file).resolve()))
    missing = [f for f in files if not Path(f).is_file()]
    if missing:
        raise SeatError(f"附件不存在：{missing}")
    return ["--attach", *files] if files else []


def _ack(st: dict, rid: str | None, humans: list[dict]) -> None:
    bridge(["done", "--topic", st["topic"], "--reply-id", rid or "", "--human-ids", *[h["id"] for h in humans]],
           st["bridge_cwd"], 120)


def cmd_collect(a: argparse.Namespace) -> tuple[dict, int]:
    cwd = Path(a.cwd)
    st = load_state(cwd, a.dispatch_id)
    if st.get("finished"):
        return {"outcome": "DUPLICATE", "dispatch_id": a.dispatch_id, "reason": "already_finalized"}, 0
    req = st["request"]
    res = bridge(["read", "--topic", st["topic"], "--wait-min", str(a.wait_min)], st["bridge_cwd"], a.wait_min * 60 + 240)
    s = res.get("status")
    rid = res.get("reply_id")
    if s == "ok" and rid in st["collected"]:
        _ack(st, rid, [])  # 上次落地後、ack 前被中斷：補 ack（冪等），不重複採計
        return {"outcome": "DUPLICATE", "dispatch_id": a.dispatch_id, "reason": "reply_already_collected"}, 0
    if s == "pending" or (s == "ok" and not res.get("fresh")):
        if time.time() > st["deadline"]:
            return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason="timeout")
        return {"outcome": "PENDING", "dispatch_id": a.dispatch_id}, 0
    if s in ("handoff", "selector_missing", "gen_error", "error"):
        return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason=f"bridge_{s}:{res.get('error', '')}")
    if s != "ok":
        return finish(cwd, st, "INVALID", 3, "weak", reason=f"bridge_unexpected_status:{s}")
    humans = res.get("human_turns") or []
    if st["send_uncertain"]:  # 送達未確認時，橋接沒記到我們自己那則訊息，會把它當插話；用 dispatch_id 認出來
        humans = [h for h in humans if st["request"]["dispatch_id"] not in (h.get("text") or "")]
    if humans and not a.ack_human:
        return {"outcome": "HUMAN_INPUT", "dispatch_id": a.dispatch_id, "human_turns": humans,
                "note": "使用者在網頁插話；先納入再帶 --ack-human 重跑 collect"}, 2
    text = res.get("reply_text") or ""
    exp = dict(req, phase=st["expected_phase"])
    resp, why = extract_response(text, req["dispatch_id"])
    problems = [why] if why else validate(resp, exp)
    trace = persist_reply(cwd, st, rid or "", text, resp if not problems else None)
    st["collected"].append(rid)
    if problems:
        out = finish(cwd, st, "INVALID", 3, "weak", trace=trace, reason=",".join(problems))
    elif resp["status"] == "NEED_EVIDENCE":
        log_row(cwd, st, status="need_evidence", exit=0, elapsed_s=elapsed(st), reply_id=rid)
        save_state(cwd, st)
        out = ({"outcome": "NEED_EVIDENCE", "dispatch_id": a.dispatch_id, "evidence_requests": resp["evidence_requests"],
                "model": resp["reviewer"]["model"], "supplements_used": len(st["supplements"])}, 0)
    elif resp["status"] == "INCOMPLETE":
        out = finish(cwd, st, "INCOMPLETE", 3, "weak", resp=resp, trace=trace, reason="seat_incomplete",
                     extra={"evidence_requests": resp["evidence_requests"]})
    else:
        if st["expected_phase"] == "independent":
            st["independent"] = {"reply_id": rid, "score": resp.get("score"), "sha256": st["replies"][-1]["sha256"]}
        out = finish(cwd, st, "COMPLETE", 0, "ok", resp=resp, trace=trace)
    _ack(st, rid, humans)  # 一律在落地（log／state／回覆原文）之後才 ack；中斷在此之前，下次還讀得到同一則回覆
    return out


def cmd_supplement(a: argparse.Namespace) -> tuple[dict, int]:
    cwd = Path(a.cwd)
    st = load_state(cwd, a.dispatch_id)
    phase = a.phase or st["expected_phase"]
    fin = st.get("finished")
    to_cross = phase == "cross_review" and st["expected_phase"] == "independent"
    if fin and not (to_cross and fin["status"] == "ok"):
        raise SeatError("這次派發已終結；只有獨立首輪 COMPLETE 之後可轉 cross_review，head 或契約變了要用新的 dispatch_id 重派")
    if not st["collected"]:
        raise SeatError("還沒有收回過回覆，不能補證；先 collect")
    kind = "cross_review" if to_cross else "evidence"
    if kind == "evidence" and sum(1 for x in st["supplements"] if x["kind"] == "evidence") >= MAX_EVIDENCE_ROUNDS:
        raise SeatError(f"同一派發補證已達 {MAX_EVIDENCE_ROUNDS} 次；仍缺證據就當 INCOMPLETE 走降級")
    raw = Path(a.evidence_file).read_text(encoding="utf-8-sig")
    msg_obj = {"protocol": PROTOCOL, "kind": "SLE_COUNCIL_SUPPLEMENT", "dispatch_id": a.dispatch_id,
               "prior_response_id": st["collected"][-1], "phase": phase,
               "head_sha": st["request"]["head_sha"], "sle_sha": st["request"]["sle_sha"]}
    body = "SLE_COUNCIL_SUPPLEMENT\n" + json.dumps(msg_obj, ensure_ascii=False, indent=2) + "\n\n補充資料：\n" + raw
    attach = _attachments(a)
    if a.inventory_file:
        body += "\n\n" + inventory_block(a.inventory_file, a.inventory_inline)
    msg = cdir(cwd) / "web" / f"{a.dispatch_id}.supplement{len(st['supplements']) + 1}.md"
    msg.write_text(body, encoding="utf-8")
    argv = ["send", "--topic", st["topic"], "--message", str(msg), *attach, "--mention", PLUGIN]
    if a.ack_human:  # 預設不吞插話：橋接會回 human_input，由主代理讀過再帶 --ack-human
        argv.append("--ack-human")
    res = bridge(argv, st["bridge_cwd"], 660)
    if res.get("status") == "human_input":
        return {"outcome": "HUMAN_INPUT", "dispatch_id": a.dispatch_id, "human_turns": res.get("human_turns"),
                "note": "補證前使用者在網頁插話；先納入再帶 --ack-human 重跑 supplement"}, 2
    if res.get("status") != "sent":
        if res.get("conv_url"):
            st["send_uncertain"] = True  # 補證可能已送出：不判死，交給 collect 對帳
            save_state(cwd, st)
            return {"outcome": "SENT", "dispatch_id": a.dispatch_id, "supplement": True, "send_unconfirmed": True}, 0
        return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason=f"supplement_send_{res.get('status')}:{res.get('error', '')}")
    st["supplements"].append({"kind": kind, "file": str(msg), "sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
                              "ts": now(), "after_reply": st["collected"][-1]})
    st["expected_phase"] = phase
    st["finished"] = None  # cross_review 重新開啟等待；首輪結果留在 st["independent"] 與 log，不被覆寫
    st["deadline"] = time.time() + 60 * (a.timeout_min or DEFAULT_TIMEOUT_MIN)  # 每次派發或補證各自計時
    save_state(cwd, st)
    return {"outcome": "SENT", "dispatch_id": a.dispatch_id, "supplement": True, "kind": kind}, 0


# ---------- self-check（不碰真實 ChatGPT；橋接以 fake 取代）----------


def _self_check() -> int:
    import tempfile
    from datetime import timedelta

    import council
    import wait_council

    def sha(c: str) -> str:
        return c * 40

    def good_finding(**kw) -> dict:
        f = {"title": "x", "severity": "Minor", "evidence": {"repo": "o/r", "sha": sha("a"), "path": "a.py", "lines": "1-2"}}
        f.update(kw)
        return f

    def reply(req: dict, **over) -> str:
        r = {"protocol": PROTOCOL, "status": "COMPLETE",
             "reviewer": {"host": "chatgpt-web", "model": "GPT-X", "independence": "separate-conversation"},
             "contracts_read": [{"repo": "sleepeeee/sle", "sha": sha("c"), "path": "AGENTS.md"}],
             "coverage": {"checked": ["a"], "not_checked": [], "limitations": []}, "evidence_requests": [],
             "report_markdown": "報告", "score": 8, "verdict": None, "findings": [good_finding()],
             "strategic_findings": []}
        r.update({k: req[k] for k in ECHO})
        r.update(over)
        noise = '<box>\n  ```json\n  {"protocol": "sle-council-web/v1", "dispatch_id": "<unique-id>", "status": "x"}\n  ```\n</box>\n'
        return noise + "```json\n" + json.dumps(r, ensure_ascii=False, indent=2) + "\n```"

    ns = argparse.Namespace(command="review", dispatch_id=None, target_repo="o/r", head_sha=sha("a"), base_sha=sha("b"),
                            sle_repo="sleepeeee/sle", sle_sha=sha("c"), mission="m", task="t", stage="s", change="ch",
                            round=1, focus="f", authorized_repo=None, phase="independent", prior_id=None,
                            context_file=None, timeout_min=None, repo_dir=None, cwd=None, inventory_file=None,
                            ack_human=False, evidence_file=None, inventory_inline=False, attach=None)
    req = build_request(argparse.Namespace(**{**vars(ns), "dispatch_id": "review-test0001"}))

    # 1 解析：UI 範例區塊不算、唯一合法區塊被取出、重複與串錯對話被擋
    r, why = extract_response(reply(req), req["dispatch_id"])
    assert r and not why, "1a 應取出唯一回程"
    assert extract_response("沒有 json", req["dispatch_id"])[1] == "no_response_json", "1b"
    assert extract_response(reply(req, dispatch_id="other-id-0002"), req["dispatch_id"])[1] == "stale_dispatch_id", "1c 串錯對話"
    assert extract_response(reply(req) + "\n" + reply(req), req["dispatch_id"])[1] == "duplicate_response_blocks", "1d 重複"
    # 2 驗證：突變逐項應被抓
    assert validate(r, req) == [], f"2a 合格回程不應有問題：{validate(r, req)}"
    ev = lambda **k: dict(good_finding()["evidence"], **k)
    for k, v, tag in (("head_sha", sha("d"), "echo_mismatch:head_sha"), ("sle_sha", sha("d"), "echo_mismatch:sle_sha"),
                      ("status", "DONE", "bad_status"), ("score", None, "review_score_invalid"),
                      ("score", 11, "review_score_invalid"), ("report_markdown", " ", "report_empty"),
                      ("reviewer", {"host": "x"}, "reviewer_model_missing"), ("findings", {}, "findings_not_list"),
                      ("contracts_read", [], "complete_without_contracts_read"),
                      ("coverage", {"checked": []}, "complete_without_coverage"),
                      ("coverage", "全部", "complete_without_coverage"),
                      ("findings", [good_finding(evidence=ev(sha=sha("e")))], "finding_evidence_sha_unlocked"),
                      ("findings", [good_finding(severity="Major", evidence=ev(lines=""))], "finding_missing_lines"),
                      ("findings", [{"title": "x"}], "finding_malformed"),
                      ("findings", [good_finding(severity="Critical")], "score_conflicts_critical")):
        assert tag in validate(dict(r, **{k: v}), req), f"2b 突變 {k} 應被抓：{tag}"
    assert "need_evidence_without_requests" in validate(dict(r, status="NEED_EVIDENCE"), req), "2c"
    assert validate(dict(r, score=None, command="muse"), dict(req, command="muse")) == [], "2d muse 允許 score=null"
    assert "missing:findings" in validate({k: v for k, v in r.items() if k != "findings"}, req), "2e 缺欄位"
    assert "drift_without_strategic_findings" in validate(
        dict(r, score=None, command="drift_hunt", strategic_findings=None), dict(req, command="drift_hunt")), "2g"
    assert validate(dict(r, score=3, findings=[good_finding(severity="Critical")]), req) == [], "2h 低分＋Critical 是一致的"
    multi = good_finding(evidence=[ev(), ev(path="b.py")])  # 2h2 真實回程的形狀：evidence 是物件陣列
    assert validate(dict(r, findings=[multi]), req) == [], "2h2 evidence 陣列應被接受"
    assert "finding_evidence_sha_unlocked" in validate(dict(r, findings=[good_finding(evidence=[ev(), ev(sha=sha("e"))])]), req), "2h3 陣列中任一條 SHA 未鎖定都要抓"
    assert "finding_malformed" in validate(dict(r, findings=[good_finding(evidence=[])]), req), "2h4 空 evidence 陣列"
    # 2f 清單內嵌：run/ 以外原文、run/ 只給筆數，並附完整檔 sha256
    with tempfile.TemporaryDirectory() as itd:
        inv = Path(itd) / "inv.jsonl"
        rows_in = [{"path": "C:/p/.rsx/decisions/a.md", "bytes": 1}, {"path": "C:/p/.rsx/run/council/x.log", "bytes": 2},
                   {"path": "C:\\p\\.rsx\\run\\council\\y.log", "bytes": 3}]  # 兩種斜線都要認得
        inv.write_text("\n".join(json.dumps(x) for x in rows_in) + "\n", encoding="utf-8")
        blk = inventory_block(str(inv))
        assert "a.md" in blk and "x.log" not in blk and '"council": 2' in blk and hashlib.sha256(inv.read_bytes()).hexdigest() in blk, blk
        att = inventory_block(str(inv), inline=False)
        assert "a.md" not in att and "附件" in att and "總 3 行" in att and hashlib.sha256(inv.read_bytes()).hexdigest() in att, att
        assert _attachments(argparse.Namespace(attach=None, inventory_file=str(inv), inventory_inline=False)) == ["--attach", str(inv.resolve())]
        assert _attachments(argparse.Namespace(attach=None, inventory_file=str(inv), inventory_inline=True)) == []
    # 2i remote 必須指向目標倉庫
    for url, ok in (("https://github.com/Sleepeeee/sle.git", True), ("git@github.com:sleepeeee/sle.git", True),
                    ("https://github.com/sleepeeee/sle-fork.git", False), ("https://gitlab.com/sleepeeee/sle.git", False)):
        assert remote_matches(url, "sleepeeee/sle") is ok, url
    # 2j 契約正本：請求／回程每個欄位都要在 council-web-v1.md 出現，漂移會紅
    doc = (PLUGIN_ROOT / "skills" / "about" / "references" / "council-web-v1.md").read_text(encoding="utf-8")
    for k in set(REQUIRED) | set(req) | {"strategic_findings"}:
        assert f"`{k}`" in doc, f"2j 契約文件缺欄位 {k}（chatgpt_seat.py 與 council-web-v1.md 不同步）"

    # 2k 舊版狀態檔（缺新欄位、finished 是字串）仍能讀
    with tempfile.TemporaryDirectory() as otd:
        sf = state_file(Path(otd), "review-oldstate1")
        sf.parent.mkdir(parents=True)
        sf.write_text(json.dumps({"request": dict(req, dispatch_id="review-oldstate1"), "topic": "t", "started": now(),
                                  "bridge_cwd": ".", "collected": ["x"], "expected_phase": "independent", "finished": "2026-01-01"}),
                      encoding="utf-8")
        old_st = load_state(Path(otd), "review-oldstate1")
        assert old_st["supplements"] == [] and old_st["replies"] == [] and old_st["finished"]["status"] == "unknown", old_st

    # 3 完整流程（fake 橋接、fake git）
    global bridge, ensure_pushed
    saved = (bridge, ensure_pushed)
    ensure_pushed = lambda repo, s, t: None
    calls: list[list[str]] = []
    script: dict = {}
    order: list[str] = []

    def fake(argv, cwd, timeout):
        calls.append(argv)
        order.append(argv[0])
        if argv[0] == "done" and "on_done" in script:
            script["on_done"]()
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
                return run("collect", dispatch_id=did, wait_min=0, **kw)

            def rd(rid, did, text=None, humans=None, **over):
                script["read"] = {"status": "ok", "fresh": True, "reply_id": rid, "human_turns": humans or [],
                                  "reply_text": text if text is not None else reply(rq(did), **over)}

            def rows():
                return [json.loads(l) for l in (cdir(cwd) / "log.chatgpt.jsonl").read_text(encoding="utf-8").splitlines()]

            # 3a 正常回收；mention 帶外掛名、新對話；落地先於 ack
            did = started()
            assert calls[-1][:2] == ["send", "--new"] and PLUGIN in calls[-1], calls[-1]
            script["read"] = {"status": "pending"}
            assert col(did)[0]["outcome"] == "PENDING"
            rd("r1", did)
            seen_at_ack: list[list[str]] = []
            script["done"] = {"status": "ok"}
            script["on_done"] = lambda: seen_at_ack.append([r["status"] for r in rows()])
            out, code = col(did)
            assert out["outcome"] == "COMPLETE" and code == 0 and out["score"] == 8 and out["model"] == "GPT-X", out
            assert seen_at_ack and seen_at_ack[0][-1] == "ok", f"3a 呼叫 done 時終態必須已落地：{seen_at_ack}"
            script.pop("on_done")
            rs = rows()
            assert [r["status"] for r in rs] == ["dispatch_start", "ok"] and rs[-1]["rungs"][0]["model"] == "GPT-X", rs
            assert len({r["ts"] for r in rs}) == len(rs), "3a 同派發各列 ts 必須相異（merge-log 以 ts 去重）"
            since = datetime.now(timezone.utc) - timedelta(minutes=5)
            mine, _ = wait_council.scan(cwd, since, "review", ("chatgpt",), "")
            assert mine.get("chatgpt", {}).get("status") == "ok", "3a wait_council 要認得 chatgpt 席"
            council._merge_log(cwd)  # 3a2 兩列都要活過 --merge-log
            master = [json.loads(l)["status"] for l in (cdir(cwd) / "log.jsonl").read_text(encoding="utf-8").splitlines()]
            assert master == ["dispatch_start", "ok"], f"3a2 merge-log 吃掉了列：{master}"
            assert col(did)[0]["outcome"] == "DUPLICATE", "3b 已終結不重複收"
            # 3c 串錯對話／過期：INVALID 且不進 verdict
            did = started()
            rd("r2", did, reply(dict(rq(did), dispatch_id="zzzzzzzz-old")))
            out, code = col(did)
            assert out["outcome"] == "INVALID" and code == 3 and "report_markdown" not in out, out
            # 3d 使用者插話：先交給主代理，不終結、不 ack
            did = started()
            rd("r3", did, humans=[{"id": "h1", "text": "hi"}])
            n_done = order.count("done")
            out, code = col(did)
            assert out["outcome"] == "HUMAN_INPUT" and code == 2 and not load_state(cwd, did).get("finished"), out
            assert order.count("done") == n_done, "3d 插話未處理前不得 ack"
            out, code = col(did, ack_human=True)
            assert out["outcome"] == "COMPLETE" and calls[-1][-1] == "h1", (out, calls[-1])
            # 3e NEED_EVIDENCE → supplement（同 dispatch_id、同對話、不吞插話）→ COMPLETE
            did = started()
            rd("r4", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "log"}], score=None)
            out, code = col(did)
            assert out["outcome"] == "NEED_EVIDENCE" and code == 0 and not load_state(cwd, did).get("finished"), out
            evf = cwd / "ev.md"
            evf.write_text("證據", encoding="utf-8")
            script["send"] = {"status": "sent", "conv_url": "https://chatgpt.com/c/x"}
            out, _ = run("supplement", dispatch_id=did, evidence_file=str(evf), phase=None)
            assert out["outcome"] == "SENT" and "--new" not in calls[-1] and "--ack-human" not in calls[-1], calls[-1]
            assert calls[-1][calls[-1].index("--topic") + 1] == f"sle-{did}", calls[-1]
            rd("r5", did)
            assert col(did)[0]["outcome"] == "COMPLETE", "3e 補證後完成"
            script["read"] = {"status": "ok", "fresh": False, "reply_id": "r5", "human_turns": []}
            assert col(did)[0]["outcome"] == "DUPLICATE"
            # 3e2 補證前使用者插話：回 HUMAN_INPUT，不送出；帶 --ack-human 才送
            did = started()
            rd("r4b", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "log"}], score=None)
            col(did)
            script["send"] = {"status": "human_input", "human_turns": [{"id": "h9", "text": "等等"}]}
            out, code = run("supplement", dispatch_id=did, evidence_file=str(evf), phase=None)
            assert out["outcome"] == "HUMAN_INPUT" and code == 2 and not load_state(cwd, did)["supplements"], out
            script["send"] = {"status": "sent", "conv_url": "https://chatgpt.com/c/x"}
            run("supplement", dispatch_id=did, evidence_file=str(evf), phase=None, ack_human=True)
            assert "--ack-human" in calls[-1], calls[-1]
            # 3e3 補證上限
            for rid in ("r4c", "r4d"):
                rd(rid, did, status="NEED_EVIDENCE", evidence_requests=[{"need": "log"}], score=None)
                col(did)
                if rid == "r4c":
                    run("supplement", dispatch_id=did, evidence_file=str(evf), phase=None)
            try:
                run("supplement", dispatch_id=did, evidence_file=str(evf), phase=None)
                raise AssertionError("3e3 第三次補證應被拒")
            except SeatError:
                pass
            # 3f 獨立首輪 COMPLETE 之後才能 cross_review，且不覆寫首輪結果
            did = started()
            rd("r7", did)
            col(did)
            first = load_state(cwd, did)["independent"]
            script["send"] = {"status": "sent", "conv_url": "https://chatgpt.com/c/x"}
            out, _ = run("supplement", dispatch_id=did, evidence_file=str(evf), phase="cross_review")
            assert out["outcome"] == "SENT" and out["kind"] == "cross_review", out
            rd("r8", did, phase="cross_review", score=6)
            out, code = col(did)
            assert out["outcome"] == "COMPLETE" and out["score"] == 6 and load_state(cwd, did)["independent"] == first, out
            assert [r["phase"] for r in rows() if r["dispatch_id"] == did and r["status"] == "ok"] == ["independent", "cross_review"]
            try:
                run("supplement", dispatch_id=did, evidence_file=str(evf), phase="cross_review")
                raise AssertionError("3f 辯論結束後不得再開")
            except SeatError:
                pass
            # 3g 橋接 handoff（額度／驗證）→ UNAVAILABLE、exit 3
            did = started()
            script["read"] = {"status": "handoff", "error": "challenge"}
            out, code = col(did)
            assert out["outcome"] == "UNAVAILABLE" and code == 3 and "bridge_handoff" in out["reason"], out
            # 3h 送不出去（沒有 conv_url）才判不可用
            script["send"] = {"status": "selector_missing", "error": "mention_not_selected"}
            out, code = run("dispatch")
            assert out["outcome"] == "UNAVAILABLE" and code == 3, out
            # 3h2 送達未確認（有 conv_url）：不判死、不重派，collect 對帳；橋接把自己那則當插話要濾掉
            script["send"] = {"status": "error", "error": "sent_message_not_confirmed", "conv_url": "https://chatgpt.com/c/x"}
            out, code = run("dispatch")
            assert out["outcome"] == "SENT" and out["send_unconfirmed"] and code == 0, out
            did = out["dispatch_id"]
            assert load_state(cwd, did)["send_uncertain"] and not load_state(cwd, did).get("finished")
            rd("r9", did, humans=[{"id": "mine", "text": f"SLE_COUNCIL_REQUEST {did}"}])
            assert col(did)[0]["outcome"] == "COMPLETE", "3h2 自己那則不算插話"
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
            rd("r10", did, status="INCOMPLETE", score=None)
            out, code = col(did)
            assert out["outcome"] == "INCOMPLETE" and code == 3 and out["log_status"] == "weak" and "report_markdown" not in out, out
            # 3j2 COMPLETE 的 strategic_findings／extra 欄位要帶出（drift_hunt／muse）
            ns.command = "drift_hunt"
            did = started()
            rd("r11", did, score=None, strategic_findings=[{"title": "漂移"}], hypotheses=["h"])
            out, code = col(did)
            assert out["outcome"] == "COMPLETE" and out["strategic_findings"] == [{"title": "漂移"}] and out["extra_fields"] == {"hypotheses": ["h"]}, out
            ns.command = "review"
            # 3k dispatch_id 不可重用、cwd 不可是 plugin 本體
            for kw, msg in ((dict(dispatch_id=did), "3k 重用 dispatch_id 應被拒"), (dict(cwd=str(PLUGIN_ROOT)), "3k cwd=plugin 本體應被拒")):
                try:
                    run("dispatch", **kw)
                    raise AssertionError(msg)
                except SeatError:
                    pass
            # 3l 隱私逃生口：SLE_COUNCIL_TRACE=0 時不落回覆原文與 trace，只留 sha256
            os.environ["SLE_COUNCIL_TRACE"] = "0"
            try:
                before = set((cdir(cwd) / "traces").glob("*"))
                did = started()
                rd("r12", did)
                out, _ = col(did)
                s12 = load_state(cwd, did)
                assert out["outcome"] == "COMPLETE" and s12["replies"][0]["saved"] == "" and s12["replies"][0]["sha256"], s12["replies"]
                assert not list((cdir(cwd) / "web").glob(f"{did}.reply*")) and set((cdir(cwd) / "traces").glob("*")) == before, "3l 不得落原文"
            finally:
                os.environ.pop("SLE_COUNCIL_TRACE", None)
            # 3m 已落地但 ack 前中斷：再 collect 補 ack、不重複採計
            did = started()
            rd("r13", did)
            col(did)
            st = load_state(cwd, did)
            st["finished"] = None
            save_state(cwd, st)
            n_done = order.count("done")
            assert col(did)[0]["outcome"] == "DUPLICATE" and order.count("done") == n_done + 1, "3m 要補 ack"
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
    # 5 擴充性：虛構新席位只改登記表一行，三個使用端都要自動認得（複製 scripts 到暫存、不碰正本）
    import shutil
    with tempfile.TemporaryDirectory() as ptd:
        dst = Path(ptd) / "scripts"
        shutil.copytree(Path(__file__).parent, dst, ignore=shutil.ignore_patterns("__pycache__"))
        reg = dst / "council_shared.py"
        raw = reg.read_bytes()
        assert b'WEB_SEATS = ("chatgpt",)' in raw, "5 登記表格式變了，這項測試要跟著改"
        reg.write_bytes(raw.replace(b'WEB_SEATS = ("chatgpt",)', b'WEB_SEATS = ("chatgpt", "fakeseat")'))
        probe = ("import council, wait_council, council_stats, check_goal_ledger as g;"
                 "print(sorted(set(council._MERGE_ARMS) & set(wait_council.ARMS) & set(g.ARMS) & set(council_stats.ARMS)))")
        res = subprocess.run([sys.executable, "-I", "-c", "import sys;sys.path.insert(0, sys.argv[1]);" + probe, str(dst)],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        assert "fakeseat" in res.stdout and "chatgpt" in res.stdout, f"5 新席位未被四個使用端同時認得：{res.stdout}{res.stderr[-300:]}"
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
    d.add_argument("--inventory-file", help="drift-hunt 的 .rsx 機械清單 JSONL；預設整檔以附件上傳")
    d.add_argument("--inventory-inline", action="store_true", help="改成把 .rsx/run/ 以外的列內嵌在訊息裡（附件不可用時）")
    d.add_argument("--attach", nargs="*", help="其他要上傳的原始證據檔")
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
    s.add_argument("--inventory-file")
    s.add_argument("--inventory-inline", action="store_true")
    s.add_argument("--attach", nargs="*")
    s.add_argument("--ack-human", action="store_true", help="已讀過使用者在網頁的插話，補證時一併標記處理")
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
