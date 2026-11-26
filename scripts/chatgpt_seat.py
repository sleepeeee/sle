#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""chatgpt_seat.py — council 的網頁席位（ChatGPT「SLE Council Reviewer」外掛，協議 sle-council-web/v1）。

council.py 不起子行程跑它；主代理經本檔（或共同入口 web_seat.py）派發、收回，結果寫進與 CLI 臂相同的
`<cwd>/.rsx/run/council/log.chatgpt.jsonl`，所以 --merge-log、wait_council.py、check_goal_ledger.py
當它是一般席位（登記在 council_shared.WEB_SEATS）。ChatGPT 專屬的事（外掛名、請求／回程契約、驗證）
只住在這一檔；技能與 council.md 只描述流程；欄位契約的正本是 skills/about/references/council-web-v1.md。

底層橋接是使用者的 chatgpt-web-consult（gpt_consult.py，ego-browser 操作已登入的 chatgpt.com）。
本檔不複製它，只以子行程呼叫；找不到橋接＝席位不可用，照既有降級階梯處理。

子指令（輸出一行 JSON；`outcome` 是給主代理看的結論）：
  dispatch   固定 SHA 組請求、新對話送出、記 dispatch_start
  collect    讀回、驗證、先落地再 ack、寫 log／trace；PENDING 時再呼叫一次
  supplement NEED_EVIDENCE 時同對話同 dispatch_id 補證；獨立首輪 COMPLETE 後可開一次 cross_review
  status     列出本 cwd 的派發與各自狀態（收尾前確認沒有已派未收的第三席）
  probe      橋接是否可用（web_seat.py list 用）
outcome：COMPLETE／NEED_EVIDENCE／INCOMPLETE／INVALID／PENDING／HUMAN_INPUT／UNAVAILABLE／DUPLICATE／ACK_PENDING
退出碼：0＝COMPLETE／NEED_EVIDENCE／PENDING／DUPLICATE／SENT；2＝HUMAN_INPUT；3＝席位沒給出可用結果（INCOMPLETE／INVALID／UNAVAILABLE／ENV_ERROR，需降級）或需稍後重跑
（RETRY_LATER、BUSY、ACK_PENDING：重跑即可，不是降級）；4＝呼叫端參數或前置條件錯誤（ERROR，不是席位故障，不降級）。
COMPLETE 只代表該席完成工作，不代表通過；放行仍由 /sle:review 的三值規則與呼叫方決定。

時間語意（與 CLI 臂一致，研究帳本靠它）：每一列的 `ts` 是**派發時間**減去列序號的微秒（相異才不會被
--merge-log 以 ts 去重吃掉），`ts + elapsed_s` ＝完成時間；`started`／`finished_at` 另給明確時間。
"""
from __future__ import annotations

import argparse
import contextlib
import errno
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROTOCOL = "sle-council-web/v1"
PLUGIN = "SLE Council Reviewer"
SEAT = "chatgpt"
COMMANDS = {"review": "review", "drift_hunt": "drift_hunt", "drift-hunt": "drift_hunt", "muse": "muse"}
STATUSES = ("COMPLETE", "NEED_EVIDENCE", "INCOMPLETE")
ECHO = ("protocol", "dispatch_id", "command", "target_repo", "base_sha", "head_sha", "sle_repo", "sle_sha", "phase")
REQUIRED = ECHO + ("status", "reviewer", "contracts_read", "coverage", "evidence_requests",
                   "report_markdown", "score", "verdict", "findings")
SEVERITIES = ("critical", "major", "minor")
SHA40 = re.compile(r"[0-9a-f]{40}")
DID = re.compile(r"[A-Za-z0-9_.-]{8,64}")
LINE_TOKEN = r"[Ll]?\d+(?:\s*[-–]\s*[Ll]?\d+)?"
LINES = re.compile(rf"^{LINE_TOKEN}(?:\s*[,、;]\s*{LINE_TOKEN})*$")
DEFAULT_TIMEOUT_MIN = 90  # 每次派發或補證各自的「收集期限」；逾期仍 pending 記 unavailable，逾期才讀到的完整回程照收並標 late
MAX_EVIDENCE_ROUNDS = 2  # 同一派發最多補證幾次
MIN_REPORT_CHARS = 50
MAX_REPLY_CHARS = 2_000_000
MAX_JSON_DEPTH = 30
MAX_READ_ERRORS = 3  # 橋接連續讀取失敗幾次才判不可用（http 429／5xx、逾時等暫時性錯誤先重試）
TRANSIENT = re.compile(r"^(http_(429|5\d\d)|bridge_timeout|bridge_no_json|ego 未產生結果|Command .* timed out)")
BRIDGE_RELATIVE = "chatgpt-web-consult/scripts/gpt_consult.py"
BRIDGE_ROOTS = (".claude/skills", ".agents/skills", ".gemini/config/skills")
PLUGIN_ROOT = Path(__file__).resolve().parent.parent


class SeatError(Exception):
    """呼叫端參數或前置條件錯誤（不是席位故障）。"""


class SeatEnvError(SeatError):
    """環境故障（網路、檔案、state 損毀）：不是呼叫端的錯，照席位不可用處理。"""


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


_PIDFILE: Path | None = None  # 目前持鎖的派發的橋接 pid 檔（由 _tracking_bridge 設定）


def _pid_alive(pid) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or not 0 < pid < 2**31:
        return False
    try:
        if sys.platform == "win32":
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, 0, pid)
            if not h:
                return ctypes.windll.kernel32.GetLastError() == 5
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return (not ok) or code.value == 259  # STILL_ACTIVE
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except Exception:
        return True
    return True


def _mark_bridge(pid, argv) -> None:
    if _PIDFILE:
        try:
            _PIDFILE.write_text(json.dumps({"pid": pid, "t": time.time(), "argv": argv[:1]}), encoding="utf-8")
        except OSError:
            pass  # 診斷／守門用的標記，寫不進去不該擋住審查本身


def _kill_tree(proc: subprocess.Popen) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, 9)
        except OSError:
            pass
    proc.kill()


def _bridge_run(argv: list[str], cwd: str, timeout_s: int) -> dict:
    try:
        return _bridge_run_inner(argv, cwd, timeout_s)
    finally:
        if _PIDFILE:
            _PIDFILE.unlink(missing_ok=True)  # 正常結束或逾時（整棵樹已殺）都清；只有 SLE 自己被強殺才會留下


def _bridge_run_inner(argv: list[str], cwd: str, timeout_s: int) -> dict:
    bridge_path = find_bridge()
    if bridge_path is None:
        return {"status": "error", "error": "bridge_not_found"}
    _mark_bridge(None, argv)  # 啟動前先記：Popen 成功到 pid 落地之間被殺，下一次也看得到「可能有孤兒」
    proc = subprocess.Popen([sys.executable, str(bridge_path), *argv], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace", start_new_session=sys.platform != "win32")
    _mark_bridge(proc.pid, argv)
    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        return {"status": "error", "error": "bridge_timeout"}
    for line in reversed((stdout or "").strip().splitlines()):
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):  # 末行若是純量（0、"ok"）不是橋接的回應
            return _clean(obj)
    return {"status": "error", "error": "bridge_no_json", "stderr": (stderr or "")[-400:]}


bridge = _bridge_run  # self-check 以 fake 取代


# ---------- 純函式：解析與驗證 ----------


def _fences(text: str) -> list[str]:
    """fenced 區塊內容（開頭 ``` 可帶語言標記與縮排，結尾是單獨一行 ```）；逐行線性掃描。"""
    out, cur = [], None
    for line in text.splitlines():
        t = line.strip()
        if cur is None:
            if t.startswith("```"):
                cur = []
        elif t == "```":
            out.append("\n".join(cur))
            cur = None
        else:
            cur.append(line)
    return out


def extract_response(text: str, did: str) -> tuple[dict | None, str]:
    """從回覆文字找出本次派發的回程 JSON。回 (物件, 問題碼)；問題碼空字串＝成功。

    回覆常夾著 UI 標記與範例區塊，所以只認「能解析、protocol 正確、dispatch_id 相符」的 fenced 區塊，
    其他 dispatch_id 的區塊視為雜訊（若只有它們，則是過期或串錯對話，記 stale）。同一 dispatch_id 出現
    兩個以上＝重複回程，一律不收。
    """
    mine, foreign = [], 0
    for block in _fences((text or "")[:MAX_REPLY_CHARS]):
        try:
            obj = json.loads(block)
        except (ValueError, RecursionError):  # 深層巢狀的 JSON 會丟 RecursionError，不能讓它崩掉整次收回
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
        return (mine[0], "") if _depth(mine[0]) <= MAX_JSON_DEPTH else (None, "response_too_deep")
    return None, "stale_dispatch_id" if foreign else "no_response_json"


def _clean(o):
    """把字串裡的孤立 surrogate 換成 ?（其他字元不動），免得 state／log 嚴格 utf-8 寫檔時整個卡死。"""
    if isinstance(o, str):
        return o.encode("utf-8", "replace").decode("utf-8")
    if isinstance(o, dict):
        return {_clean(k): _clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_clean(v) for v in o]
    return o


def _depth(o) -> int:
    """JSON 巢狀深度（迭代算，不遞迴）。"""
    deepest, stack = 0, [(o, 1)]
    while stack:
        x, d = stack.pop()
        deepest = max(deepest, d)
        if isinstance(x, dict):
            stack.extend((v, d + 1) for v in x.values())
        elif isinstance(x, list):
            stack.extend((v, d + 1) for v in x)
    return deepest


PLACEHOLDERS = {"n/a", "na", "tbd", "todo", "none", "null", "nil", "x", "無", "略", "同上", "暫無", "暫無資料", "無資料", "未提供", "unknown", "empty", "placeholder", "待補", "沒有", "不適用", "未知", "無內容", "略過"}


def _words(x) -> str:
    return re.sub(r"[\W_]+", "", str(x))  # 去掉所有標點與空白，只留文字（含中日韓）與數字


PH_WORDS = {re.sub(r"[\W_]+", "", p).lower() for p in PLACEHOLDERS} | {"notapplicable", "notavailable"}


def _ph1(x) -> bool:
    w = _words(unicodedata.normalize("NFKC", str(x))).lower()  # 全形轉半形、去掉所有標點括號後再判斷
    if not w or (len(w) >= 2 and len(set(w)) == 1):
        return True
    return any(w == u * (len(w) // len(u)) for u in PH_WORDS if u and len(w) % len(u) == 0)  # N/A/N/A、待補待補


def _placeholder(x) -> bool:
    """占位值：沒有任何文字或數字字元（"?/?"、"...."）、同一字元重複、常見空殼字樣，或整串都由這些組成
    （"N/A / N/A"、"n/a, tbd"）。不看長度：src、契約、Makefile 都是合法的。"""
    toks = [t for t in re.split(r"\s+/\s+|[\s,;、|，；]+", str(x)) if t]
    return _ph1(x) or (len(toks) > 1 and all(_ph1(t) for t in toks))


def _nonempty(x) -> bool:
    """有實質內容：非占位字串，或含至少一個非占位字串值的物件。"""
    if isinstance(x, str):
        return not _placeholder(x)
    if isinstance(x, dict):
        return any(_nonempty(v) for v in x.values() if isinstance(v, (str, dict, list)))
    if isinstance(x, list):
        return any(_nonempty(v) for v in x)
    return False


def allowed_pairs(req: dict) -> set[tuple[str, str]]:
    """請求授權席位讀取的 (repo, sha) 配對；證據與契約引用必須落在這個集合內。"""
    p = {(str(req["target_repo"]).lower(), req["head_sha"]), (str(req["sle_repo"]).lower(), req["sle_sha"])}
    if req.get("base_sha"):
        p.add((str(req["target_repo"]).lower(), req["base_sha"]))
    for x in req.get("authorized_repos") or []:
        if isinstance(x, dict):
            p.add((str(x.get("repo", "")).lower(), x.get("sha")))
    return p


def _str(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _ref_problems(e, allowed: set, tag: str, need_lines: bool, check_ref) -> list[str]:
    if not (isinstance(e, dict) and all(_str(e.get(k)) for k in ("repo", "sha", "path"))):
        return [f"{tag}_malformed"]
    repo, sha_, path = e["repo"].strip(), e["sha"].strip(), e["path"].strip()
    if (repo.lower(), sha_) not in allowed:
        return [f"{tag}_unauthorized_pair"]
    out = []
    r_ = check_ref(repo, sha_, path, None) if check_ref is not None else None
    if r_ != "ok" and _placeholder(path):
        return [f"{tag}_path_placeholder"]
    lines = e.get("lines")
    lines = str(lines) if isinstance(lines, int) and not isinstance(lines, bool) else lines
    ok_lines = _str(lines) and bool(LINES.match(lines.strip())) and all(
        int(a_) <= int(b_) for a_, b_ in re.findall(r"(\d+)\s*[-–]\s*[Ll]?(\d+)", lines))
    if need_lines and not ok_lines:
        out.append(f"{tag}_lines_invalid")
    if check_ref is not None:  # None＝無法查（不是本機有的倉庫），不當失敗
        r = r_
        if r_ == "ok" and ok_lines:
            r = check_ref(repo, sha_, path, lines.strip())  # 路徑查得到才再查行號範圍
        if r == "missing":
            out.append(f"{tag}_path_missing")
        elif r == "range":
            out.append(f"{tag}_lines_out_of_range")
    return out


def validate(resp: dict, req: dict, check_ref=None) -> list[str]:
    """回傳問題清單；空＝合格。不信席位自報：身分欄位原值回顯、引用落在授權的 (repo, SHA) 內、
    COMPLETE 必須附 SLE 契約引用與覆蓋範圍、Review 的 finding 要有合法嚴重度與行號。
    這證明的是「回程有結構、引用查得到」，不是席位真的讀懂；真偽抽查仍是主代理的事。"""
    bad = [f"missing:{k}" for k in REQUIRED if k not in resp]
    bad += [f"echo_mismatch:{k}" for k in ECHO if k in resp and resp[k] != req.get(k)]
    status, cmd = resp.get("status"), req.get("command")
    if status not in STATUSES:
        bad.append("bad_status")
    rv = resp.get("reviewer")
    if not (isinstance(rv, dict) and _str(rv.get("model")) and not _placeholder(rv.get("model"))):
        bad.append("reviewer_model_missing")
    if not _str(resp.get("report_markdown")):
        bad.append("report_empty")
    allowed = allowed_pairs(req)
    findings = resp.get("findings")
    if not isinstance(findings, list):
        bad.append("findings_not_list")
        findings = []
    critical = False
    for f in (findings if status == "COMPLETE" else []):  # 暫定回程（NEED_EVIDENCE／INCOMPLETE）的 finding 不進 verdict，不套完整證據規則
        evs = f.get("evidence") if isinstance(f, dict) else None
        evs = [evs] if isinstance(evs, dict) else evs  # evidence 可是單一物件，也可是物件陣列（一條 finding 多處證據）
        if not (isinstance(f, dict) and _str(f.get("title")) and not _placeholder(f.get("title")) and isinstance(evs, list) and evs):
            bad.append("finding_malformed")
            continue
        sev = str(f.get("severity") or "").strip().lower()
        if cmd == "review" and sev not in SEVERITIES:
            bad.append("finding_severity_invalid")
        strict = sev in ("critical", "major")
        for e in evs:
            bad += _ref_problems(e, allowed, "finding_evidence", strict, check_ref)
        critical = critical or sev == "critical"
    score = resp.get("score")
    if status == "COMPLETE":
        cov = resp.get("coverage")
        if not (isinstance(cov, dict) and isinstance(cov.get("checked"), list) and cov["checked"]
                and all(_str(x) and not _placeholder(x) for x in cov["checked"])
                and all(isinstance(cov.get(k), list) and all(_str(x) for x in cov[k]) for k in ("not_checked", "limitations"))):
            bad.append("complete_without_coverage")
        cr = resp.get("contracts_read")
        if not (isinstance(cr, list) and cr):
            bad.append("complete_without_contracts_read")
        else:
            for e in cr:
                bad += _ref_problems(e, allowed, "contract", False, check_ref)
            if not any(isinstance(e, dict) and str(e.get("repo", "")).strip().lower() == str(req["sle_repo"]).lower()
                       and str(e.get("sha", "")).strip() == req["sle_sha"] for e in cr):
                bad.append("contract_not_from_sle_sha")
        rpt = str(resp.get("report_markdown") or "").strip()
        if len(_words(rpt)) < MIN_REPORT_CHARS * 0.6 or len(set(rpt)) < 8:  # 文字字元太少（"?"*50、"。"*60），或幾乎只有重複字元
            bad.append("report_too_short")
        sf = resp.get("strategic_findings")
        if cmd == "drift_hunt" and not (isinstance(sf, list) and all(_nonempty(x) for x in sf)):
            bad.append("drift_without_strategic_findings")
        if cmd == "review":
            if isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 10:
                bad.append("review_score_invalid")
            elif critical and score >= 7:
                bad.append("score_conflicts_critical")
        elif score is not None or resp.get("verdict") is not None:
            bad.append("non_review_has_score_or_verdict")
    er = resp.get("evidence_requests")
    if status == "NEED_EVIDENCE" and not (isinstance(er, list) and er and all(_nonempty(x) for x in er)):
        bad.append("need_evidence_without_requests")
    return list(dict.fromkeys(bad))


def build_request(a: argparse.Namespace) -> dict:
    cmd = COMMANDS[a.command]
    for k in ("head_sha", "sle_sha"):
        if not SHA40.fullmatch(getattr(a, k) or ""):
            raise SeatError(f"--{k.replace('_', '-')} 必須是完整 40 位小寫 SHA")
    if a.base_sha and not SHA40.fullmatch(a.base_sha):
        raise SeatError("--base-sha 必須是完整 40 位小寫 SHA")
    if a.phase != "independent":
        raise SeatError("獨立派發一律從 independent 開始；cross_review 只能在首輪 COMPLETE 之後用 supplement 開")
    auth = []
    for item in a.authorized_repo or []:
        repo, _, sha_ = item.partition("@")
        if not repo or not SHA40.fullmatch(sha_):
            raise SeatError(f"--authorized-repo 格式 owner/name@40位SHA：{item}")
        auth.append({"repo": repo, "sha": sha_})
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

    ChatGPT 讀不到本機，清單要嘛整檔當附件、要嘛內嵌。.rsx/run/ 以外逐行原文；run/ 底下是臂的
    log／trace／暫存，量大且技能本就規定「只看檔名與 metadata」，改給各子目錄筆數（機械計算，非摘要）。
    完整檔 sha256 一併附上，讓人能對回原檔。inline=False 時不內嵌任何列，只留筆數與 sha256（原檔另以附件上傳）。
    """
    raw = Path(path).read_bytes()
    rows = [r for r in (json.loads(l) for l in raw.decode("utf-8").splitlines() if l.strip()) if isinstance(r, dict)]
    digest = hashlib.sha256(raw).hexdigest()
    if not inline:
        return (f"本機 .rsx 機械清單（原始 metadata，未摘要）已作為附件上傳：{Path(path).name}，總 {len(rows)} 行，"
                f"完整檔 sha256={digest}。只有 metadata，沒有任何檔案內容。")
    keep, counts = [], {}
    for r in rows:
        norm = str(r.get("path", "")).replace("\\", "/")
        if "/.rsx/run/" in norm:
            sub = norm.split("/.rsx/run/", 1)[1].split("/", 1)[0]
            counts[sub] = counts.get(sub, 0) + 1
        else:
            keep.append(r)
    return (f"本機 .rsx 機械清單（原始 metadata，非摘要）：總 {len(rows)} 行，完整檔 sha256={digest}。\n"
            f"下列為 .rsx/run/ 以外的 {len(keep)} 行原文；.rsx/run/ 的 {sum(counts.values())} 行只給各子目錄筆數：\n"
            + json.dumps(counts, ensure_ascii=False, sort_keys=True) + "\n"
            + "\n".join(json.dumps(r, ensure_ascii=False) for r in keep))


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


# ---------- 狀態與 log ----------


def cdir(cwd: Path) -> Path:
    return cwd / ".rsx" / "run" / "council"


def state_file(cwd: Path, did: str) -> Path:
    if not DID.fullmatch(did or ""):
        raise SeatError("dispatch_id 只可含英數與 ._-，長度 8–64")
    return cdir(cwd) / "web" / f"{did}.json"


def load_state(cwd: Path, did: str) -> dict:
    p = state_file(cwd, did)
    if not p.is_file():
        raise SeatError(f"找不到派發狀態：{p}")
    for i in range(8):
        try:
            st = json.loads(p.read_text(encoding="utf-8"))
            break
        except PermissionError:
            if i == 7:
                raise
            time.sleep(0.02 * (i + 1))
    for k, v in (("collected", []), ("replies", []), ("supplements", []), ("send_uncertain", False), ("row_n", 0),
                 ("awaiting", "reply"), ("pending", None), ("ack_pending", None), ("last_need", None), ("final", None),
                 ("cross_used", False), ("session", ""), ("read_errors", 0), ("log_pending", None)):
        st.setdefault(k, v)  # 向下相容：舊版程式建立的狀態檔沒有這些欄位
    if isinstance(st.get("finished"), str):  # 舊版 finished 是時間字串
        st["finished"] = {"ts": st["finished"], "status": "unknown", "outcome": "", "phase": ""}
    return st


def create_state_exclusive(cwd: Path, st: dict) -> None:
    """state 檔不存在才建立，且建出來就是完整內容（先寫暫存檔再 os.link：link 遇到已存在的目標會失敗，原子）。"""
    p = state_file(cwd, st["request"]["dispatch_id"])
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f".new-{uuid.uuid4().hex}")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        os.link(tmp, p)
    except FileExistsError:
        raise SeatError(f"dispatch_id 已用過：{st['request']['dispatch_id']}（不可重用；要補證請用 supplement）")
    finally:
        tmp.unlink(missing_ok=True)


def save_state(cwd: Path, st: dict) -> None:
    p = state_file(cwd, st["request"]["dispatch_id"])
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    for i in range(6):  # Windows：status 或殺毒軟體剛好開著目標檔時 replace 會被拒，短暫重試
        try:
            os.replace(tmp, p)
            return
        except PermissionError:
            if i == 5:
                raise
            time.sleep(0.02 * (i + 1))


def session_tag() -> str:
    for k in ("SLE_SESSION_TAG", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID"):
        v = os.environ.get(k, "").strip()
        if v:
            return v
    return ""


def _build_row(st: dict, **fields) -> dict:
    """組一列 log（尚未寫檔）。ts 的語意跟 CLI 臂一致＝派發時間（研究帳本用 ts+elapsed_s 當完成時間）；
    --merge-log 以 ts 去重，所以同派發的列不能共用 ts：起始列用派發時間，其餘列各減 N 微秒（N＝列序號）。"""
    rq = st["request"]
    base = datetime.fromisoformat(st["started"])
    if fields.get("status") == "dispatch_start":
        ts = base
    else:
        st["row_n"] = st.get("row_n", 0) + 1
        ts = base - timedelta(microseconds=st["row_n"])
    rec = {"ts": ts.isoformat(), "started": st["started"], "arm": SEAT, "command": rq["command"],
           "session": st.get("session", ""), "change": rq["change"], "round": rq["round"],
           "dispatch_id": rq["dispatch_id"], "phase": st["expected_phase"], "conv_url": st.get("conv_url"),
           "source": "chatgpt-web", **fields}
    if fields.get("status") != "dispatch_start":
        rec.setdefault("finished_at", now())
    return rec


def _flush_log(cwd: Path, st: dict) -> None:
    """把 state 裡待寫的 log 列補寫進 log.<seat>.jsonl（以 ts 去重，所以重做是冪等的）。"""
    rec = st.get("log_pending")
    if not rec:
        return
    d = cdir(cwd)
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"log.{SEAT}.jsonl"
    seen = set()
    for line in (p.read_text(encoding="utf-8").splitlines() if p.exists() else []):
        try:
            seen.add(json.loads(line).get("ts"))
        except ValueError:
            continue
    if rec["ts"] not in seen:
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    st["log_pending"] = None
    save_state(cwd, st)


def log_row(cwd: Path, st: dict, **fields) -> dict:
    rec = _build_row(st, **fields)
    st["log_pending"] = rec
    save_state(cwd, st)
    _flush_log(cwd, st)
    return rec


def trace_enabled() -> bool:
    return os.environ.get("SLE_COUNCIL_TRACE", "1") != "0"  # 與 council_arms 同一個隱私逃生口


def write_trace(cwd: Path, st: dict, reply_text: str, resp: dict | None) -> str:
    rq = st["request"]
    d = cdir(cwd) / "traces"
    d.mkdir(parents=True, exist_ok=True)
    stamp = re.sub(r"[^0-9A-Za-z]", "", st["started"])[:20]
    p = d / f"{stamp}-{rq['command']}-{SEAT}-{rq['dispatch_id'][:8]}-{len(st['replies'])}.log"
    rows = [{"event": "request", "request": rq, "conv_url": st.get("conv_url")},
            {"event": "raw_reply", "text": reply_text, "sha256": hashlib.sha256(reply_text.encode("utf-8", "replace")).hexdigest()}]
    if resp is not None:
        rows.append({"event": "result", "result": {"response": resp.get("report_markdown", "")}, "response": resp})
    try:
        body = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"
    except (RecursionError, ValueError):
        body = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows[:2]) + "\n"
    p.write_text(body, encoding="utf-8", errors="replace")
    return str(p)


def persist_reply(cwd: Path, st: dict, rid: str, text: str, resp: dict | None) -> str:
    """回覆先落地再 ack：原文存 web/<id>.reply<N>.txt、結構化結果（若有）進 trace。逃生口關閉時只留 sha256。"""
    rec = {"reply_id": rid, "sha256": hashlib.sha256(text.encode("utf-8", "replace")).hexdigest(), "chars": len(text), "saved": ""}
    if trace_enabled():
        p = cdir(cwd) / "web" / f"{st['request']['dispatch_id']}.reply{len(st['replies']) + 1}.txt"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", errors="replace")
        rec["saved"] = str(p)
    st["replies"].append(rec)
    return write_trace(cwd, st, text, resp) if trace_enabled() else ""


def elapsed(st: dict) -> float:
    return max(0.001, round(time.time() - datetime.fromisoformat(st["started"]).timestamp(), 3))


def verdict_text(resp: dict) -> str:
    return resp["report_markdown"]


def _last_fin(st: dict) -> dict:
    return st["cross_final"] if st.get("last_final") == "cross" else st["final"]


def make_out(st: dict, resp: dict | None, fin: dict | None = None) -> dict:
    """由終態與（驗證過的）回程組出給主代理的結論；落地後可重播，不必重寫 log。"""
    fin = fin or _last_fin(st)
    model = ((resp or {}).get("reviewer") or {}).get("model") or ""
    out = {"outcome": fin["outcome"], "dispatch_id": st["request"]["dispatch_id"], "conv_url": st.get("conv_url"),
           "reason": fin["reason"], "model": model, "log_status": fin["log_status"], "phase": fin["phase"], **fin["extra"]}
    if resp is not None and fin["status"] == "ok":
        known = set(REQUIRED) | {"strategic_findings", "supplement_id"}
        out.update(score=resp.get("score"), verdict=resp.get("verdict"), findings=resp.get("findings"),
                   strategic_findings=resp.get("strategic_findings"), coverage=resp.get("coverage"),
                   report_markdown=verdict_text(resp), contracts_read=resp.get("contracts_read"),
                   extra_fields={k: v for k, v in resp.items() if k not in known})  # muse 的假說、替代方案等不丟
    return out


def finish(cwd: Path, st: dict, outcome: str, code: int, status: str, *, resp: dict | None = None,
           trace: str = "", reason: str = "", extra: dict | None = None,
           ack: tuple[str, list[str]] | None = None) -> tuple[dict, int]:
    """寫終態、回傳給主代理的結論。未驗證通過的回程不進 verdict。

    終態、待 ack、待寫的 log 列在**同一次** save_state 落地，之後才寫 log 與 ack：任何一步被中斷，下一次
    collect 都能補完而不遺失結論。cross_review 的結果另存 cross_final，不覆寫首輪終態；它的 log 列記成
    cross_review_ok／cross_review_failed，不算第二筆席位成功，也不會把首輪已完成的席位蓋成失敗。
    """
    cross = st["expected_phase"] == "cross_review"
    log_status = ("cross_review_ok" if status == "ok" else "cross_review_failed") if cross else status
    model = ((resp or {}).get("reviewer") or {}).get("model") or ""
    rec = _build_row(st, status=log_status, exit=code, elapsed_s=elapsed(st), reason=reason,
                     chars=len(verdict_text(resp)) if resp and status == "ok" else 0,
                     rungs=[{"rung": 1, "model": model, "status": status, "exit": code}] if model and not cross else [],
                     model_source="self-reported" if model else "",
                     independence=((resp or {}).get("reviewer") or {}).get("independence", ""), trace_path=trace,
                     **({"late": True} if (extra or {}).get("late") else {}))
    fin = {"ts": rec["ts"], "status": status, "outcome": outcome, "phase": st["expected_phase"], "log_status": log_status,
           "reason": reason, "code": code, "extra": extra or {}}
    if cross:
        st["cross_final"], st["last_final"] = fin, "cross"
        st["finished"] = st.get("independent_finished") or {"ts": rec["ts"], "status": "ok", "outcome": "COMPLETE", "phase": "independent"}
    else:
        st["final"], st["last_final"] = fin, "final"
        st["finished"] = {"ts": rec["ts"], "status": status, "outcome": outcome, "phase": st["expected_phase"]}
    st["awaiting"], st["pending"], st["last_need"] = "done", None, None
    if ack:
        st["ack_pending"] = {"reply_id": ack[0], "human_ids": ack[1]}
    st["log_pending"] = rec
    save_state(cwd, st)
    _flush_log(cwd, st)
    return make_out(st, resp, fin), code


# ---------- 子指令 ----------


def _git(repo: Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=120)
    return p.stdout.strip() if p.returncode == 0 else ""


def remote_matches(url: str, target: str) -> bool:
    """remote URL 是否指向 GitHub 的 <owner/name>（https 與 ssh 寫法都認，大小寫不分）。"""
    m = re.match(r"^(?:(?:https?|ssh|git|git\+ssh)://)?(?:[A-Za-z0-9._-]+@)?(?:www\.|ssh\.)?github\.com[:/]+([^/]+)/([^/]+?)(?:\.git)?/?$", url.strip(), re.I)
    return bool(m) and f"{m.group(1)}/{m.group(2)}".lower() == target.lower()


def ensure_pushed(repo: Path, sha_: str, target: str) -> None:
    """要求 sha 已在 GitHub 的 target 倉庫上：找出指向 target 的 remote、fetch 它、再查它的遠端分支包含 sha。

    只看本機 remote-tracking ref 會被過期或指錯倉庫騙過，所以一定先對對的 remote 做 fetch。
    """
    if not _git(repo, "cat-file", "-t", sha_):
        raise SeatError(f"{repo} 找不到 commit {sha_}")
    remotes = [r for r in _git(repo, "remote").split() if remote_matches(_git(repo, "remote", "get-url", r), target)]
    if not remotes:
        raise SeatError(f"{repo} 沒有指向 github.com/{target} 的 remote；網頁席位只讀得到該 GitHub 倉庫")
    name = remotes[0]
    try:
        p = subprocess.run(["git", "-C", str(repo), "fetch", "-q", "--prune", name], capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        raise SeatEnvError(f"fetch {name} 逾時，無法驗證 {sha_} 已推送")
    if p.returncode != 0:
        raise SeatEnvError(f"fetch {name} 失敗，無法驗證 {sha_} 已推送：{p.stderr.strip()[-200:]}")
    heads = [b.strip() for b in _git(repo, "branch", "-r", "--contains", sha_).splitlines() if b.strip().startswith(name + "/")]
    if not heads:
        raise SeatError(f"{sha_} 還沒推到 {name}（{target}）；先依專案 Git 策略 commit 並 push，ChatGPT 只讀得到已推送的固定 SHA")


def make_check_ref(st: dict):
    """回程引用要在固定 SHA 的 tree 查得到：path 是 blob、行號落在檔案行數內。只查得到本機有的倉庫
    （被審 repo；plugin 根是 git checkout 時的 SLE 契約倉庫）；其他回 None＝無法查，不當失敗。"""
    target, sle = st["request"]["target_repo"].lower(), st["request"]["sle_repo"].lower()

    def check(repo_name: str, sha_: str, path: str, lines: str | None):
        r = repo_name.lower()
        if r == target:
            git_dir = st["bridge_cwd"]
        elif r == sle and st.get("sle_repo_dir") and Path(st["sle_repo_dir"]).is_dir():
            git_dir = st["sle_repo_dir"]
        elif r == sle and (PLUGIN_ROOT / ".git").exists():
            git_dir = str(PLUGIN_ROOT)
        else:
            return None
        if r != target and subprocess.run(["git", "-C", git_dir, "cat-file", "-e", f"{sha_}^{{commit}}"],
                                          capture_output=True, timeout=60).returncode != 0:
            return None
        t = subprocess.run(["git", "-C", git_dir, "cat-file", "-t", f"{sha_}:{path}"], capture_output=True, text=True, timeout=60)
        if t.returncode != 0 or t.stdout.strip() != "blob":
            return "missing"
        if lines:
            blob = subprocess.run(["git", "-C", git_dir, "cat-file", "-p", f"{sha_}:{path}"], capture_output=True, timeout=60).stdout
            if any(x < 1 or x > len(blob.splitlines()) for x in map(int, re.findall(r"\d+", lines))):
                return "range"
        return "ok"

    return check


def _read_arg(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:  # 打錯檔名是呼叫端的錯，不是席位故障，不該拖去降級
        raise SeatError(f"讀不到參數檔 {path}：{exc}")


def _inv(a: argparse.Namespace) -> str:
    try:
        return inventory_block(a.inventory_file, a.inventory_inline)
    except (OSError, ValueError) as exc:
        raise SeatError(f"--inventory-file 讀不到或不是 JSONL：{exc}")


def _attachments(a: argparse.Namespace) -> list[str]:
    """橋接 --attach 參數：--attach 指定的檔，加上預設以附件上傳的 .rsx 清單原檔（--inventory-inline 才改內嵌）。"""
    files = [str(Path(f).resolve()) for f in (a.attach or [])]
    if a.inventory_file and not a.inventory_inline:
        files.append(str(Path(a.inventory_file).resolve()))
    missing = [f for f in files if not Path(f).is_file()]
    if missing:
        raise SeatError(f"附件不存在：{missing}")
    return ["--attach", *files] if files else []


def _prep(a: argparse.Namespace) -> dict:
    """派發前的全部驗證與請求內容組裝；不建任何檔、不取鎖——失敗就什麼都沒留下。"""
    cwd = Path(a.cwd)
    if not cwd.is_absolute():
        raise SeatError("--cwd 必須是絕對路徑")
    if cwd.resolve() == PLUGIN_ROOT or PLUGIN_ROOT in cwd.resolve().parents or ((cwd / "plugin.json").is_file() and (cwd / "scripts" / "council.py").is_file()):
        raise SeatError("--cwd 不可指向 plugin 本體（會生出 .rsx/run/）；dogfood 請指 C:/sle_speace")
    a.dispatch_id = a.dispatch_id or f"{COMMANDS[a.command]}-{uuid.uuid4().hex[:12]}"
    if not DID.fullmatch(a.dispatch_id):
        raise SeatError("dispatch_id 只可含英數與 ._-，長度 8–64")
    if state_file(cwd, a.dispatch_id).exists():
        raise SeatError(f"dispatch_id 已用過：{a.dispatch_id}（不可重用；要補證請用 supplement）")
    req = build_request(a)
    repo = Path(a.repo_dir or a.cwd).resolve()
    a.sle_repo_dir = str(Path(a.sle_repo_dir).resolve()) if a.sle_repo_dir else None  # 相對路徑之後在別的工作目錄會解析錯
    ensure_pushed(repo, req["head_sha"], req["target_repo"])
    if req["base_sha"]:
        ensure_pushed(repo, req["base_sha"], req["target_repo"])
    warnings = []
    if req["sle_repo"].lower() == req["target_repo"].lower():
        ensure_pushed(repo, req["sle_sha"], req["sle_repo"])
    elif a.sle_repo_dir:
        ensure_pushed(Path(a.sle_repo_dir), req["sle_sha"], req["sle_repo"])
    else:
        warnings.append("sle_sha_push_unverified")  # 契約倉庫不是被審倉庫又沒給本機目錄，查不了
    if a.dispatch_id.endswith((".request", ".lock", ".tmp")):
        raise SeatError("dispatch_id 不可以 .request／.lock／.tmp 結尾（會和暫存檔名混淆）")
    body = "SLE_COUNCIL_REQUEST\n" + json.dumps(req, ensure_ascii=False, indent=2)
    if a.context_file:
        body += "\n\n補充資料（非契約欄位，僅供取證參考）：\n" + _read_arg(a.context_file)
    attach = _attachments(a)
    if a.inventory_file:
        body += "\n\n" + _inv(a)
    return {"req": req, "repo": repo, "warnings": warnings, "body": body, "attach": attach}


def _send(a: argparse.Namespace, prep: dict) -> tuple[dict, int]:
    cwd = Path(a.cwd)
    req, repo, warnings, body, attach = prep["req"], prep["repo"], prep["warnings"], prep["body"], prep["attach"]
    msg = cdir(cwd) / "web" / f"{a.dispatch_id}.request.md"
    topic = f"sle-{a.dispatch_id}"
    st = {"request": req, "topic": topic, "started": now(), "bridge_cwd": str(repo), "session": session_tag(),
          "collected": [], "replies": [], "supplements": [], "send_uncertain": False, "expected_phase": "independent",
          "awaiting": "reply", "finished": None, "final": None, "pending": None, "ack_pending": None, "last_need": None,
          "cross_used": False, "row_n": 0, "request_file": str(msg), "sle_repo_dir": a.sle_repo_dir,
          "deadline": time.time() + 60 * (a.timeout_min or DEFAULT_TIMEOUT_MIN)}
    create_state_exclusive(cwd, st)  # 排他＋完整內容一次落地：輸家不會碰到贏家的任何檔案，也不會留下空 state
    msg.parent.mkdir(parents=True, exist_ok=True)
    msg.write_text(body, encoding="utf-8")
    log_row(cwd, st, status="dispatch_start", phase="dispatch")
    st["send_uncertain"] = True  # 送出前先記：橋接送出後、存檔前被殺，下次 collect 才不會把自己的請求當成使用者插話
    save_state(cwd, st)
    res = _clean(bridge(["send", "--new", "--topic", topic, "--message", str(msg), *attach, "--mention", PLUGIN], str(repo), 660))
    st["conv_url"] = res.get("conv_url")
    if res.get("message_id"):
        st["send_message_id"] = res["message_id"]  # binding_not_saved 時橋接沒記到 seen：之後用 --conv 首讀要以它當基線，不吞插話
    if res.get("status") != "sent":
        err = str(res.get("error", ""))
        unknown = bool(TRANSIENT.match(err)) and not re.match(r"http_(429|5\d\d)", err)  # 逾時、無輸出：訊息可能已送出
        if st["conv_url"] or unknown:  # 橋接契約：帶 conv_url 的 error＝訊息可能已送出，先 read 對帳，不重派、不判死
            st["send_uncertain"] = True
            save_state(cwd, st)
            return {"outcome": "SENT", "dispatch_id": a.dispatch_id, "conv_url": st["conv_url"], "topic": topic,
                    "send_unconfirmed": True, "note": "送達未確認；用 collect 對帳，不要重派", "warnings": warnings}, 0
        st["send_uncertain"] = False
        return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason=f"send_{res.get('status')}:{res.get('error', '')}")
    st["send_uncertain"] = False
    save_state(cwd, st)
    return {"outcome": "SENT", "dispatch_id": a.dispatch_id, "conv_url": st["conv_url"], "topic": topic,
            "deadline_min": a.timeout_min or DEFAULT_TIMEOUT_MIN, "warnings": warnings}, 0


def _ref(st: dict) -> list[str]:
    """橋接用哪個把手指到這個對話：預設 topic；橋接當初沒能寫下綁定時（binding_not_saved）改用 conv_url。"""
    return ["--conv", st["conv_url"]] if st.get("topic_unbound") and st.get("conv_url") else ["--topic", st["topic"]]


def _read_argv(st: dict, wait_min) -> list[str]:
    base = ["--baseline-id", st["send_message_id"]] if st.get("topic_unbound") and st.get("send_message_id") else []
    return ["read", *_ref(st), "--wait-min", str(wait_min), *base]


def _ack(st: dict, rid: str | None, ids: list[str]) -> bool:
    res = bridge(["done", *_ref(st), "--reply-id", rid or "", "--human-ids", *ids], st["bridge_cwd"], 120)
    return res.get("status") == "ok"


def _settle(cwd: Path, st: dict) -> bool:
    """落地之後才 ack；待 ack 已在終態同一次存檔寫進 state，ack 成功才清掉。"""
    ap = st.get("ack_pending")
    if ap and _ack(st, ap["reply_id"], ap["human_ids"]):
        st["ack_pending"] = None
        save_state(cwd, st)
        return True
    return not ap


def own_message_ids(st: dict, humans: list[dict]) -> list[str]:
    """送達未確認時，橋接沒記到我們自己送的訊息，會被當成使用者插話。ChatGPT 網頁回傳的文字會被改寫（開頭外掛 pill、
    縮排、網址、編號跳脫），整則內容相等對不上；改認「開頭只有短短一段外掛提及、緊接我方標記行、且內含本次 dispatch_id」。
    使用者自己寫的指令不會以我方標記開頭，引用我方訊息再加指令也過不了前綴長度。"""
    if not (st["send_uncertain"] or st.get("pending")):
        return []
    did = st["request"]["dispatch_id"]
    files = [st.get("request_file")] + [s_.get("file") for s_ in st["supplements"]]
    tails = ["".join(Path(f).read_text(encoding="utf-8").split())[-40:] for f in files if f and Path(f).is_file()]
    out = []
    for h in humans:
        t = str(h.get("text") or "").replace("\r\n", "\n")
        flat = "".join(t.split())
        for mark in ("SLE_COUNCIL_REQUEST\n", "SLE_COUNCIL_SUPPLEMENT\n"):
            k = t.find(mark)
            # 結尾仍須是我方原文的結尾：使用者在後面加的指令會讓結尾對不上
            pre = t[:k].strip()
            pre_ok = not pre or (len(pre) <= 200 and "\n" not in pre and re.fullmatch(r"[@\[\]()$\w\s:/.\-]*", pre) and ("app://" in pre or "council" in pre.lower()))
            if k != -1 and pre_ok and did in t[k:] and any(flat.endswith(x) for x in tails if x):
                out.append(h["id"])
                break
    return out


def replay(st: dict) -> tuple[dict, int]:
    """已落地的終態重播（ack 補完後回給主代理）：由已存的回覆原文，或（SLE_COUNCIL_TRACE=0）重讀同一則並核對 sha256。
    報告原文重建不了時不回 COMPLETE：席位其實做完了、但主代理沒拿到結論，回 RESULT_LOST 請重派新對話。"""
    fin, rep = _last_fin(st), (st["replies"][-1] if st["replies"] else None)
    resp = None
    if fin["status"] == "ok" and rep:
        text = ""
        if rep.get("saved") and Path(rep["saved"]).is_file():
            text = Path(rep["saved"]).read_text(encoding="utf-8")
        else:
            res = bridge(["read", *_ref(st), "--wait-min", "0"], st["bridge_cwd"], 240)
            text = (res.get("reply_text") or "") if res.get("status") == "ok" else ""
        if hashlib.sha256(text.encode("utf-8", "replace")).hexdigest() == rep["sha256"]:
            resp, _ = extract_response(text, st["request"]["dispatch_id"])
            resp = _clean(resp) if resp is not None else None
    if fin["status"] == "ok" and resp is None:
        return {"outcome": "RESULT_LOST", "dispatch_id": st["request"]["dispatch_id"], "recovered": True, "phase": fin["phase"],
                "note": "席位已完成但報告原文未能重建（SLE_COUNCIL_TRACE=0 且橋接已不回該則）；log 有完整終態紀錄，請重派新對話"}, 3
    out = make_out(st, resp, fin)
    out["recovered"] = True
    return out, fin["code"]


def _collect(a: argparse.Namespace) -> tuple[dict, int]:
    cwd = Path(a.cwd)
    st = load_state(cwd, a.dispatch_id)
    _flush_log(cwd, st)  # 上次寫 log 前被中斷：補寫（以 ts 去重，冪等）
    ap = st.get("ack_pending")
    if ap and not a.give_up:  # 上次已落地、ack 沒完成就中斷：先補 ack，再把當時的結論補發給主代理
        if not _settle(cwd, st):
            return {"outcome": "ACK_PENDING", "dispatch_id": a.dispatch_id, "reason": "ack_failed"}, 3
        if st.get("last_need") and not st.get("finished"):
            return dict(st["last_need"], recovered=True), 0
        if st.get("finished") and st.get("final"):
            return replay(st)
    fin = st.get("finished")
    cf = st.get("cross_final")
    if fin and a.retry and st.get("last_final") == "cross" and cf and cf["status"] == "unavailable" \
            and str(cf["reason"]).startswith(("bridge_", "timeout")):
        # 辯論階段的橋接暫時性故障：只重開辯論，首輪結果（final／independent）一概不動
        st.update(finished=None, awaiting="reply", read_errors=0, deadline=time.time() + 60 * DEFAULT_TIMEOUT_MIN)
        last = st["supplements"][-1] if st["supplements"] else None
        if last and last.get("send") in ("sent", "uncertain", "intent"):
            st["pending"] = {"kind": last["kind"], "supplement_id": last["supplement_id"], "send": last["send"], "backup": last.get("backup") or {}}
        save_state(cwd, st)
        fin = None
    elif fin and a.retry and fin["status"] == "unavailable" and str((st.get("final") or {}).get("reason", "")).startswith(("bridge_", "timeout")):
        # 橋接暫時性故障後重新嘗試收回：對話裡的回覆可能早就好了；重開後走正常收回流程（先前的 unavailable 列留著，之後的終態列會取代它）
        st.update(finished=None, final=None, awaiting="reply", read_errors=0, deadline=time.time() + 60 * DEFAULT_TIMEOUT_MIN)
        last = st["supplements"][-1] if st["supplements"] else None
        if last and last.get("send") in ("sent", "uncertain", "intent") and last.get("after_reply") == (st["collected"][-1] if st["collected"] else None):
            # 最後一次補證已送出、回覆還沒收到：重開時把世代條件帶回來，否則舊世代的回覆會繞過 supplement_id 驗證
            st["pending"] = {"kind": last["kind"], "supplement_id": last["supplement_id"], "send": last["send"], "backup": last.get("backup") or {}}
        save_state(cwd, st)
    elif fin and a.replay and st.get("final"):  # 上次 collect 在輸出前被中斷：結論已落地，重播給主代理
        return replay(st)
    elif not fin and a.replay and st.get("last_need"):
        return dict(st["last_need"], recovered=True), 0
    elif fin:
        return {"outcome": "DUPLICATE", "dispatch_id": a.dispatch_id, "reason": "already_finalized"}, 0
    if a.give_up:  # 主代理決定不再等（例如補證補不齊）：明確終結成 INCOMPLETE，走降級
        return finish(cwd, st, "INCOMPLETE", 3, "weak", reason="abandoned_by_caller")
    req = st["request"]
    res = _clean(bridge(_read_argv(st, a.wait_min), st["bridge_cwd"], a.wait_min * 60 + 240))
    if res.get("status") == "error" and "未綁定" in str(res.get("error", "")) and st.get("conv_url") and not st.get("topic_unbound"):
        st["topic_unbound"] = True  # 橋接當初沒能寫下 topic 綁定：改用 conv_url 讀（之後的 ack、補證也用它）
        save_state(cwd, st)
        res = _clean(bridge(_read_argv(st, a.wait_min), st["bridge_cwd"], a.wait_min * 60 + 240))
    s, rid = res.get("status"), res.get("reply_id")
    late = time.time() > st["deadline"]
    if s != "error" and st["read_errors"]:
        st["read_errors"] = 0
        save_state(cwd, st)
    waiting = s == "pending" or (s == "ok" and not res.get("fresh")) or (s == "ok" and rid in st["collected"] and st.get("pending"))
    if s == "ok" and rid and rid in st["collected"] and not st.get("pending"):
        return {"outcome": "DUPLICATE", "dispatch_id": a.dispatch_id, "reason": "reply_already_collected"}, 0
    if waiting:  # 補證已送出、橋接還回舊回覆＝新回覆還沒來，不是重複
        if late:
            return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason="timeout")
        return {"outcome": "PENDING", "dispatch_id": a.dispatch_id}, 0
    if s == "error" and TRANSIENT.match(str(res.get("error", ""))) and not late:
        st["read_errors"] += 1
        save_state(cwd, st)
        if st["read_errors"] < MAX_READ_ERRORS:  # 暫時性錯誤：回覆可能早就好了，不當終態
            return {"outcome": "PENDING", "dispatch_id": a.dispatch_id, "reason": f"transient_bridge_error:{res.get('error')}",
                    "read_errors": st["read_errors"]}, 0
    if s in ("handoff", "selector_missing", "gen_error", "error"):
        return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason=f"bridge_{s}:{res.get('error', '')}")
    if s != "ok" or not isinstance(rid, str) or not rid:
        return finish(cwd, st, "INVALID", 3, "weak", reason=f"bridge_unexpected:{s}:{'no_reply_id' if s == 'ok' else ''}")
    humans = res.get("human_turns")
    good_h = lambda h: isinstance(h, dict) and isinstance(h.get("id"), str) and bool(h["id"])
    shape_bad = humans is not None and not (isinstance(humans, list) and all(good_h(h) for h in humans))
    humans = [h for h in humans if good_h(h)] if isinstance(humans, list) else []
    mine = own_message_ids(st, humans)
    humans = [h for h in humans if h["id"] not in mine]
    if humans and not a.ack_human:
        return {"outcome": "HUMAN_INPUT", "dispatch_id": a.dispatch_id, "human_turns": humans,
                "note": "使用者在網頁插話；先納入再帶 --ack-human 重跑 collect"}, 2
    ack = (rid, [h["id"] for h in humans] + mine)
    text = res.get("reply_text")
    text = text if isinstance(text, str) else ""
    exp = dict(req, phase=st["expected_phase"])
    resp, why = extract_response(text, req["dispatch_id"])
    resp = _clean(resp) if resp is not None else None
    warnings = ["late_reply"] if late else []
    if shape_bad:
        warnings.append("human_turns_malformed")  # 橋接回傳的插話清單形狀不對：可能有使用者插話被忽略，主代理要去網頁確認
    try:
        unverified = [0]
        base_check = make_check_ref(st)

        def counting(repo_, sha_, path_, lines_):
            r_ = base_check(repo_, sha_, path_, lines_)
            unverified[0] += r_ is None
            return r_

        problems = [why] if why else validate(resp, exp, counting)
        if unverified[0]:
            warnings.append(f"refs_unverified:{unverified[0]}")  # 本機沒有該倉庫，這些引用沒被核實，主代理不可當已核實
    except Exception as exc:  # 席位回傳什麼型別都不能讓 caller 崩潰卡死（卡住就永遠等不到終態）
        problems = [f"validator_crash:{type(exc).__name__}"]
    pend = st.get("pending")
    if not problems and pend and resp is not None:
        gen = pend["supplement_id"]
        if "supplement_id" in resp and resp["supplement_id"] != gen:
            problems.append("supplement_generation_mismatch")
        elif "supplement_id" not in resp:
            warnings.append("supplement_id_not_echoed")  # 席位沒回顯補證世代：無法證明它讀的是最新補證，揭露給主代理
    trace = persist_reply(cwd, st, rid, text, resp if not problems else None)
    st["collected"].append(rid)
    st["send_uncertain"], st["pending"] = False, None
    used = sum(1 for x in st["supplements"] if x["kind"] == "evidence")
    if problems or (resp["status"] == "NEED_EVIDENCE" and used >= MAX_EVIDENCE_ROUNDS):  # 後者：補證用盡，不留永不終結的派發
        if problems:
            out_, code = finish(cwd, st, "INVALID", 3, "weak", trace=trace, reason=",".join(problems), ack=ack)
        else:
            out_, code = finish(cwd, st, "INCOMPLETE", 3, "weak", trace=trace, reason="evidence_rounds_exhausted", ack=ack,
                                extra={"evidence_requests": resp["evidence_requests"], "warnings": warnings})
        if not _settle(cwd, st):
            out_["ack_pending"] = True
        return out_, code
    if resp["status"] == "NEED_EVIDENCE":
        out = {"outcome": "NEED_EVIDENCE", "dispatch_id": a.dispatch_id, "evidence_requests": resp["evidence_requests"],
               "model": resp["reviewer"]["model"], "supplements_used": used, "not_for_verdict": True,
               "preliminary_report_markdown": resp["report_markdown"], "preliminary_findings": resp.get("findings"),
               "warnings": warnings, "phase": st["expected_phase"]}
        keep = out if trace_enabled() else {k: v for k, v in out.items() if not k.startswith("preliminary_")}  # TRACE=0 不把暫定內容存進 state
        rec = _build_row(st, status="need_evidence", exit=0, elapsed_s=elapsed(st), reply_id=rid)
        st.update(awaiting="evidence", last_need=keep, ack_pending={"reply_id": rid, "human_ids": ack[1]}, log_pending=rec)
        save_state(cwd, st)
        _flush_log(cwd, st)
        out_, code = out, 0
    elif resp["status"] == "INCOMPLETE":
        out_, code = finish(cwd, st, "INCOMPLETE", 3, "weak", resp=resp, trace=trace, reason="seat_incomplete", ack=ack,
                            extra={"evidence_requests": resp["evidence_requests"], "warnings": warnings})
    else:
        if st["expected_phase"] == "independent":
            st["independent"] = {"reply_id": rid, "score": resp.get("score"), "sha256": st["replies"][-1]["sha256"]}
        out_, code = finish(cwd, st, "COMPLETE", 0, "ok", resp=resp, trace=trace, ack=ack,
                            extra={"warnings": warnings, **({"late": True} if late else {})})
    if not _settle(cwd, st):  # 一律在落地（log／state／回覆原文）之後才 ack
        out_["ack_pending"] = True
    return out_, code


def _supplement(a: argparse.Namespace) -> tuple[dict, int]:
    cwd = Path(a.cwd)
    st = load_state(cwd, a.dispatch_id)
    pend0 = st.get("pending")
    if pend0 and pend0.get("send") in ("intent", "uncertain") and pend0.get("backup") and (pend0["send"] == "intent" or a.resend):
        # 上次在「補證意圖已落地、橋接回覆還沒記下」時被殺：橋接可能已送出（橋接沒有以 supplement_id 去重）。
        # 預設視同已送出未確認，由 collect 對帳；確定沒送出（等不到回覆）才加 --resend 退回該轉移重送。
        if not a.resend:  # 只有 intent 會走到這：uncertain 且沒帶 --resend 不進這個區塊
            st["supplements"][-1]["send"] = pend0["send"] = "uncertain"
            st["send_uncertain"] = True
            save_state(cwd, st)
            return {"outcome": "SENT", "dispatch_id": a.dispatch_id, "supplement": True, "send_unconfirmed": True,
                    "note": "上次補證在送出途中被中斷，無法確定是否已送達；先 collect 對帳，等不到回覆再加 --resend 重送"}, 0
        st.update(**pend0["backup"])
        st["supplements"].pop()
        st["pending"] = None
        save_state(cwd, st)
    exp, fin = st["expected_phase"], st.get("finished")
    if st.get("ack_pending") or st.get("pending"):
        raise SeatError("上一則回覆或補證還沒處理完；先 collect")
    if a.phase in (None, exp):
        kind, phase = "evidence", exp
        if fin or st["awaiting"] != "evidence":
            raise SeatError("只有收到 NEED_EVIDENCE 之後才能補證（派發已終結或還在等回覆）")
        if sum(1 for x in st["supplements"] if x["kind"] == "evidence") >= MAX_EVIDENCE_ROUNDS:
            raise SeatError(f"同一派發補證已達 {MAX_EVIDENCE_ROUNDS} 次；用 collect --give-up 終結成 INCOMPLETE 再走降級")
    elif a.phase == "cross_review" and exp == "independent":
        kind, phase = "cross_review", "cross_review"
        if not (fin and fin["status"] == "ok" and st.get("independent")) or st["cross_used"]:
            raise SeatError("cross_review 只能在獨立首輪 COMPLETE 之後開一次；不得在首輪完成前引入其他席位的意見")
    else:
        raise SeatError(f"不允許的 phase 轉移：{exp} → {a.phase}（只有 independent → cross_review 一個方向、一次）")
    raw = _read_arg(a.evidence_file)
    attach = _attachments(a)
    gen = len(st["supplements"]) + 1
    sid = f"{a.dispatch_id}-s{gen}"
    msg_obj = {"protocol": PROTOCOL, "kind": "SLE_COUNCIL_SUPPLEMENT", "dispatch_id": a.dispatch_id, "supplement_id": sid,
               "prior_response_id": st["collected"][-1], "phase": phase,
               "head_sha": st["request"]["head_sha"], "sle_sha": st["request"]["sle_sha"]}
    body = ("SLE_COUNCIL_SUPPLEMENT\n" + json.dumps(msg_obj, ensure_ascii=False, indent=2)
            + "\n\n請在回程 JSON 原值回顯 supplement_id。\n\n補充資料：\n" + raw)
    if a.inventory_file:
        body += "\n\n" + _inv(a)
    msg = cdir(cwd) / "web" / f"{a.dispatch_id}.supplement{gen}.md"
    msg.write_text(body, encoding="utf-8")
    # 先把「送出意圖」寫進 state 再呼叫橋接：送達不確定也算已補證（次數、世代、期限都已轉移），不當它沒發生
    if kind == "cross_review":
        st["independent_finished"] = fin
    backup = {"finished": fin, "expected_phase": exp, "awaiting": st["awaiting"], "deadline": st["deadline"],
              "cross_used": st["cross_used"], "last_need": st["last_need"]}
    st["supplements"].append({"kind": kind, "file": str(msg), "sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
                              "ts": now(), "after_reply": st["collected"][-1], "supplement_id": sid, "send": "intent", "backup": backup})
    st["pending"] = {"kind": kind, "supplement_id": sid, "send": "intent", "backup": backup}
    st.update(finished=None, expected_phase=phase, awaiting="reply", last_need=None, cross_used=st["cross_used"] or kind == "cross_review",
              deadline=time.time() + 60 * (a.timeout_min or DEFAULT_TIMEOUT_MIN))
    save_state(cwd, st)
    argv = ["send", *_ref(st), "--message", str(msg), *attach, "--mention", PLUGIN]
    if a.ack_human:  # 預設不吞插話：橋接會回 human_input，由主代理讀過再帶 --ack-human
        argv.append("--ack-human")
    res = _clean(bridge(argv, st["bridge_cwd"], 660))
    err = str(res.get("error", ""))
    unknown = bool(TRANSIENT.match(err)) and not re.match(r"http_(429|5\d\d)", err)  # 逾時、無輸出：訊息可能已送出
    if res.get("status") == "sent" or (res.get("status") != "human_input" and (res.get("conv_url") or unknown)):
        uncertain = res.get("status") != "sent"
        st["supplements"][-1]["send"] = st["pending"]["send"] = "uncertain" if uncertain else "sent"
        st["send_uncertain"] = st["send_uncertain"] or uncertain
        save_state(cwd, st)
        out = {"outcome": "SENT", "dispatch_id": a.dispatch_id, "supplement": True, "kind": kind, "supplement_id": sid}
        if uncertain:
            out["send_unconfirmed"] = True
        return out, 0
    # 明確沒送出（插話擋下或送出失敗）：把轉移整個退回，補證次數不算
    st.update(**backup)
    st["supplements"].pop()
    st["pending"] = None
    save_state(cwd, st)
    if res.get("status") == "human_input":
        return {"outcome": "HUMAN_INPUT", "dispatch_id": a.dispatch_id, "human_turns": res.get("human_turns"),
                "note": "補證前使用者在網頁插話；先納入再帶 --ack-human 重跑 supplement"}, 2
    reason = f"supplement_send_{res.get('status')}:{res.get('error', '')}"
    if TRANSIENT.match(err):  # http 429／5xx 發生在橋接送出之前：什麼都沒送出，轉移已退回，稍後原樣重跑
        return {"outcome": "RETRY_LATER", "dispatch_id": a.dispatch_id, "reason": reason, "phase": exp}, 3
    if kind == "cross_review":  # 辯論送不出去不推翻首輪結果，也不寫第二筆終態
        return {"outcome": "UNAVAILABLE", "dispatch_id": a.dispatch_id, "reason": reason, "phase": "cross_review"}, 3
    return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason=reason)


@contextlib.contextmanager
def _locked(cwd: Path, did: str):
    """同一派發同一時間只讓一個 dispatch／collect／supplement 動 state。
    用作業系統管理的跨行程鎖（Windows msvcrt.locking／POSIX flock），鎖綁在開著的檔案描述子上：持有者行程不論怎麼死，
    作業系統都會釋放，所以沒有過期接手、沒有 pid 存活判定、沒有「判定與搬鎖之間被插隊」的競態（自製的鎖三輪審查都被構造出雙持有者）。
    鎖檔本身不刪（刪除在 POSIX 上會讓兩個行程鎖到不同的 inode）。"""
    p = state_file(cwd, did).with_suffix(".lock")
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_CREAT | os.O_RDWR)
    got = False
    try:
        try:
            if sys.platform == "win32":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            got = True
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) and getattr(exc, "winerror", None) not in (33,):
                raise SeatEnvError(f"取鎖失敗（不是鎖衝突，可能是不支援鎖的檔案系統或權限）：{exc}")
            got = False
        if got:
            try:  # 診斷用：把持有者 pid 寫在位元組 1 之後（位元組 0 是被鎖的那一格，Windows 上別人讀不到）
                os.lseek(fd, 1, os.SEEK_SET)
                os.write(fd, str(os.getpid()).encode().ljust(16))
            except OSError:
                pass
        yield got
    finally:
        if got:
            try:
                if sys.platform == "win32":
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        os.close(fd)


@contextlib.contextmanager
def _tracking_bridge(cwd: Path, did: str):
    global _PIDFILE
    _PIDFILE = state_file(cwd, did).with_suffix(".bridge")
    try:
        yield
    finally:
        _PIDFILE = None


def _orphan_bridge(cwd: Path, did: str):
    """上次 SLE 被強殺時還在跑的橋接行程 pid（還活著才回；pid 檔超過 2 小時視為過期，避免 pid 被重用誤判）。"""
    p = state_file(cwd, did).with_suffix(".bridge")
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
        age = time.time() - float(rec.get("t", 0))
        if rec.get("pid") is None and age < 1800:
            return -1  # 啟動中就被殺、pid 沒落地：保守當成可能有孤兒，5 分鐘內擋著
        if age < 7200 and _pid_alive(rec.get("pid")):
            return rec["pid"]
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    p.unlink(missing_ok=True)
    return None


def _holder_pid(cwd: Path, did: str):
    try:
        with open(state_file(cwd, did).with_suffix(".lock"), "rb") as f:
            f.seek(1)
            return int(f.read(16).strip() or 0) or None
    except (OSError, ValueError):
        return None


def _tidy(cwd: Path) -> None:
    """失敗的派發不該在目標專案留下空的 .rsx 目錄串（只刪空目錄，從最內層往外）。"""
    for d in (cdir(cwd) / "web", cdir(cwd), cdir(cwd).parent, cdir(cwd).parent.parent):
        try:
            d.rmdir()
        except OSError:
            break


def _with_lock(fn):
    def run(a: argparse.Namespace) -> tuple[dict, int]:
        if not Path(a.cwd).is_absolute():
            raise SeatError("--cwd 必須是絕對路徑")
        if not state_file(Path(a.cwd), a.dispatch_id).is_file():
            raise SeatError(f"找不到派發狀態：{state_file(Path(a.cwd), a.dispatch_id)}")  # 先查再鎖：不為錯的 --cwd 建出 .rsx 目錄
        with _locked(Path(a.cwd), a.dispatch_id) as ok:
            if not ok:
                return {"outcome": "BUSY", "dispatch_id": a.dispatch_id, "reason": "another_process_is_working_on_this_dispatch",
                        "holder_pid": _holder_pid(Path(a.cwd), a.dispatch_id)}, 3
            pid = _orphan_bridge(Path(a.cwd), a.dispatch_id)
            if pid:  # 上一個橋接行程可能還在跑：任何會呼叫橋接的操作都先別動（普通 collect 也會經由橋接改綁定檔、消費插話）
                return {"outcome": "BUSY", "dispatch_id": a.dispatch_id, "reason": "orphan_bridge_still_running", "holder_pid": pid,
                        "note": "上次被強殺時橋接行程可能還活著（pid＝-1 表示啟動中就被殺、pid 沒落地），可能還會送出訊息；先確認該 pid 真的是橋接行程（命令列含 gpt_consult／ego-browser，pid 可能被別的程式重用），確定它已不存在就刪掉 <id>.bridge，再重跑"}, 3
            with _tracking_bridge(Path(a.cwd), a.dispatch_id):
                return fn(a)
    return run


def cmd_dispatch(a: argparse.Namespace) -> tuple[dict, int]:
    prep = _prep(a)  # 先驗證：沒推送、參數錯、cwd 不對都在這裡就停，不碰檔案系統
    cwd = Path(a.cwd)
    with _locked(cwd, a.dispatch_id) as ok:
        if not ok:
            return {"outcome": "BUSY", "dispatch_id": a.dispatch_id, "reason": "another_process_is_working_on_this_dispatch",
                    "holder_pid": _holder_pid(cwd, a.dispatch_id)}, 3
        with _tracking_bridge(cwd, a.dispatch_id):
            return _send(a, prep)


cmd_collect = _with_lock(_collect)
cmd_supplement = _with_lock(_supplement)


def cmd_status(a: argparse.Namespace) -> tuple[dict, int]:
    rows = []
    for p in sorted((cdir(Path(a.cwd)) / "web").glob("*.json")):
        if p.name.endswith(".request.json"):
            continue
        try:
            st = load_state(Path(a.cwd), p.stem)
            fin = st.get("finished")
            state = (f"finished:{fin['status']}" if fin else "need_evidence" if st["awaiting"] == "evidence" else "pending")
            if fin and (st.get("log_pending") or st.get("ack_pending")):
                state = "unsettled"  # 終態已存但 log 或 ack 還沒補完：再 collect 一次補完
            rows.append({"dispatch_id": p.stem, "command": st["request"]["command"], "phase": st["expected_phase"], "state": state,
                         "ack_pending": bool(st.get("ack_pending")), "send_uncertain": st["send_uncertain"],
                         "started": st["started"], "deadline_left_s": round(st["deadline"] - time.time())})
        except Exception as exc:  # 壞檔、形狀不對（[]、null、缺欄位）都不能毒掉整份清單；它自己列為 corrupt（算 open）
            rows.append({"dispatch_id": p.stem, "command": "?", "phase": "?", "state": "corrupt", "error": f"{type(exc).__name__}: {exc}"[:120]})
    return {"outcome": "STATUS", "dispatches": rows,
            "open": [r["dispatch_id"] for r in rows if not r["state"].startswith("finished")]}, 0


def cmd_probe(a: argparse.Namespace) -> tuple[dict, int]:
    b = find_bridge()
    return {"outcome": "PROBE", "seat": SEAT, "ready": b is not None, "bridge": str(b) if b else None}, 0 if b else 3


# ---------- self-check（不碰真實 ChatGPT；橋接以 fake 取代）----------


class _Boom(Exception):
    """模擬程序在 ack 當下被殺。"""


def _self_check() -> int:
    global bridge, ensure_pushed, make_check_ref
    import shutil
    import tempfile

    import council
    import wait_council

    def sha(c: str) -> str:
        return c * 40

    def good_finding(**kw) -> dict:
        f = {"title": "a.py 的邊界條件沒檢查", "severity": "Minor", "evidence": {"repo": "o/r", "sha": sha("a"), "path": "a.py", "lines": "1-2"}}
        f.update(kw)
        return f

    def reply(req: dict, **over) -> str:
        r = {"protocol": PROTOCOL, "status": "COMPLETE",
             "reviewer": {"host": "chatgpt-web", "model": "GPT-X", "independence": "separate-conversation"},
             "contracts_read": [{"repo": "sleepeeee/sle", "sha": sha("c"), "path": "AGENTS.md"}],
             "coverage": {"checked": ["讀過 AGENTS.md 與 council.md"], "not_checked": [], "limitations": []}, "evidence_requests": [],
             "report_markdown": "這是一份完整的審查報告，內容涵蓋契約、覆蓋範圍與各項發現的說明與建議，供主代理抽查；本報告引用的檔案與行號都已在固定快照核對過，限制與未覆蓋範圍另列於 coverage。", "score": 8, "verdict": None, "findings": [good_finding()],
             "strategic_findings": []}
        r.update({k: req[k] for k in ECHO})
        r.update(over)
        noise = '<box>\n  ```json\n  {"protocol": "sle-council-web/v1", "dispatch_id": "<unique-id>", "status": "x"}\n  ```\n</box>\n'
        return noise + "```json\n" + json.dumps(r, ensure_ascii=False, indent=2) + "\n```"

    ns = argparse.Namespace(command="review", dispatch_id=None, target_repo="o/r", head_sha=sha("a"), base_sha=sha("b"),
                            sle_repo="sleepeeee/sle", sle_sha=sha("c"), mission="m", task="t", stage="s", change="ch",
                            round=1, focus="f", authorized_repo=None, phase="independent", prior_id=None,
                            context_file=None, timeout_min=None, repo_dir=None, cwd=None, inventory_file=None,
                            ack_human=False, evidence_file=None, inventory_inline=False, attach=None, sle_repo_dir=None, retry=False, give_up=False, replay=False, resend=False)
    req = build_request(argparse.Namespace(**{**vars(ns), "dispatch_id": "review-test0001"}))

    # 1 解析：UI 範例區塊不算、唯一合法區塊被取出、重複與串錯對話被擋
    r, why = extract_response(reply(req), req["dispatch_id"])
    assert r and not why, "1a 應取出唯一回程"
    assert extract_response("沒有 json", req["dispatch_id"])[1] == "no_response_json", "1b"
    assert extract_response(reply(req, dispatch_id="other-id-0002"), req["dispatch_id"])[1] == "stale_dispatch_id", "1c 串錯對話"
    assert extract_response(reply(req) + "\n" + reply(req), req["dispatch_id"])[1] == "duplicate_response_blocks", "1d 重複"
    # 2 驗證：突變逐項應被抓（每項都是一個「假資料能過關」的反例）
    assert validate(r, req) == [], f"2a 合格回程不應有問題：{validate(r, req)}"
    ev = lambda **k: dict(good_finding()["evidence"], **k)
    ctr = lambda **k: dict({"repo": "sleepeeee/sle", "sha": sha("c"), "path": "AGENTS.md"}, **k)
    cov_ok = {"checked": ["讀過 AGENTS.md 與 council.md"], "not_checked": [], "limitations": []}
    for k, v, tag in (
            ("head_sha", sha("d"), "echo_mismatch:head_sha"), ("sle_sha", sha("d"), "echo_mismatch:sle_sha"),
            ("status", "DONE", "bad_status"), ("score", None, "review_score_invalid"), ("score", 11, "review_score_invalid"),
            ("report_markdown", " ", "report_empty"), ("report_markdown", "x", "report_too_short"),
            ("reviewer", {"host": "x"}, "reviewer_model_missing"), ("reviewer", "GPT", "reviewer_model_missing"),
            ("findings", {}, "findings_not_list"), ("findings", [1, 2], "finding_malformed"),
            ("contracts_read", [], "complete_without_contracts_read"), ("contracts_read", [None], "contract_malformed"),
            ("contracts_read", [ctr(repo="evil/x")], "contract_unauthorized_pair"),
            ("contracts_read", [ctr(repo="o/r", sha=sha("a"))], "contract_not_from_sle_sha"),
            ("coverage", {"checked": []}, "complete_without_coverage"), ("coverage", {"checked": [None]}, "complete_without_coverage"),
            ("coverage", {"checked": ["讀過 AGENTS.md 與 council.md"], "not_checked": []}, "complete_without_coverage"),
            ("coverage", "全部", "complete_without_coverage"), ("coverage", None, "complete_without_coverage"),
            ("findings", [good_finding(evidence=ev(repo="evil/x"))], "finding_evidence_unauthorized_pair"),
            ("findings", [good_finding(evidence=ev(sha=sha("e")))], "finding_evidence_unauthorized_pair"),
            ("findings", [good_finding(evidence=ev(sha=["a"]))], "finding_evidence_malformed"),
            ("findings", [good_finding(evidence=ev(path=None))], "finding_evidence_malformed"),
            ("findings", [good_finding(severity="Major", evidence=ev(lines=""))], "finding_evidence_lines_invalid"),
            ("findings", [good_finding(severity="Major", evidence=ev(lines="N/A"))], "finding_evidence_lines_invalid"),
            ("findings", [{"title": "x"}], "finding_malformed"),
            ("findings", [good_finding(severity=None)], "finding_severity_invalid"),
            ("findings", [good_finding(severity="blocker")], "finding_severity_invalid"),
            ("findings", [good_finding(severity="Critical ")], "score_conflicts_critical")):
        assert tag in validate(dict(r, **{k: v}), req), f"2b 突變 {k}={str(v)[:30]} 應被抓：{tag}"
    for ok_txt in ("src", "契約", "程式碼", "Makefile", "LICENSE", "src/tests"):  # 2b1 合法的短內容不得誤殺
        assert validate(dict(r, coverage={"checked": [ok_txt], "not_checked": [], "limitations": []}, contracts_read=[ctr(path=ok_txt)]), req) == [], f"2b1 誤殺 {ok_txt}"
    for ph in ("N/A", "TBD", "x", "-", "無", "略", "N/A.", "....", "xxxx", "暫無資料", "none。", " ", "?/?", "???", "--/--",
               "N/A / N/A", "n/a, tbd", "待補", "沒有", "不適用", "未知",
               "N/A/N/A", "n/a-n/a", "(none)", "[N/A]", "<TBD>", "n.a.", "not applicable", "N/A，無", "待補待補", "無資料無資料", "Ｎ／Ａ"):  # 2b2 空殼占位值（終驗補位席構造的反例）
        assert "complete_without_coverage" in validate(dict(r, coverage={"checked": [ph], "not_checked": [], "limitations": []}), req), f"2b2 coverage 占位 {ph}"
        assert {"contract_path_placeholder", "contract_malformed"} & set(validate(dict(r, contracts_read=[ctr(path=ph)]), req)), f"2b2 contract path 占位 {ph!r}"
    assert "finding_evidence_lines_invalid" in validate(dict(r, findings=[good_finding(severity="Major", evidence=ev(lines="30-12"))]), req), "2b3 顛倒行號"
    deep = json.loads("[" * 40 + "1" + "]" * 40)  # 2b4 深層巢狀：解析階段不得崩潰、要記 INVALID
    t0_ = time.time()
    extract_response("x```json\n" * 40000, "review-test0001")  # 2b5 大量未閉合區塊：線性掃描
    assert time.time() - t0_ < 2, "2b5 FENCE 掃描不得是平方級"
    assert extract_response("```json\n" + "[" * 100000 + "]" * 100000 + "\n```", "review-test0001")[1] == "no_response_json", "2b4 超深 JSON"
    assert extract_response("```json\n" + json.dumps(dict(json.loads(reply(req).split("```json")[2].split("```")[0]), x=deep)) + "\n```",
                            "review-test0001")[1] == "response_too_deep", "2b4 合法但過深"
    assert _depth({"a": [1, {"b": 2}]}) == 4
    for url in ("https://evilgithub.com/o/r.git", "https://x.com/github.com/o/r"):
        assert remote_matches(url, "o/r") is False, url  # 2i2 github.com 要有左側錨定
    assert remote_matches("https://evil.com?x=@github.com/o/r", "o/r") is False and remote_matches("git@ssh.github.com:o/r.git", "o/r"), "2i2b"
    assert DID.fullmatch("review-abcdefgh\n") is None and SHA40.fullmatch(sha("a") + "\n") is None, "2i3 結尾換行不得通過"
    for bad_r in ("x" * 60, "。" * 60, "?" * 60, "?/" * 40, "... --- ..." * 8):  # 2b6 其餘欄位的空殼（終驗補位席構造）
        assert "report_too_short" in validate(dict(r, report_markdown=bad_r), req), "2b6 report 空殼"
    assert "reviewer_model_missing" in validate(dict(r, reviewer={"model": "N/A"}), req) and "reviewer_model_missing" in validate(dict(r, reviewer={"model": "x"}), req), "2b6 model 占位"
    assert "finding_malformed" in validate(dict(r, findings=[good_finding(title="x")]), req), "2b6 title 占位"
    for bad_er in ([""], [{}], [None], [0], [" "], [{"need": "N/A"}]):
        assert "need_evidence_without_requests" in validate(dict(r, status="NEED_EVIDENCE", evidence_requests=bad_er), req), f"2b6 evidence_requests {bad_er}"
    assert validate(dict(r, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 全文"}]), req) == [], "2b6 合法的補證要求"
    assert "drift_without_strategic_findings" in validate(
        dict(r, score=None, command="drift_hunt", strategic_findings=[1, None]), dict(req, command="drift_hunt")), "2b6 strategic 空殼"
    assert "need_evidence_without_requests" in validate(dict(r, status="NEED_EVIDENCE"), req), "2c"
    assert "missing:findings" in validate({k: v for k, v in r.items() if k != "findings"}, req), "2e 缺欄位"
    mreq = dict(req, command="muse")
    mr = dict(r, command="muse", score=None)
    assert validate(mr, mreq) == [], "2d muse 允許 score=null"
    for k, v in (("score", 9), ("verdict", "PROCEED")):
        assert "non_review_has_score_or_verdict" in validate(dict(mr, **{k: v}), mreq), f"2d2 muse 不得帶 {k}"
    assert "drift_without_strategic_findings" in validate(
        dict(r, score=None, command="drift_hunt", strategic_findings=None), dict(req, command="drift_hunt")), "2g"
    assert validate(dict(r, score=3, findings=[good_finding(severity="Critical")]), req) == [], "2h 低分＋Critical 是一致的"
    assert validate(dict(r, findings=[good_finding(evidence=[ev(), ev(path="b.py")])]), req) == [], "2h2 evidence 陣列應被接受"
    assert "finding_evidence_unauthorized_pair" in validate(
        dict(r, findings=[good_finding(evidence=[ev(), ev(sha=sha("e"))])]), req), "2h3 陣列中任一條未授權都要抓"
    assert "finding_malformed" in validate(dict(r, findings=[good_finding(evidence=[])]), req), "2h4 空 evidence 陣列"
    assert validate(dict(r, findings=[good_finding(severity="Major", evidence=ev(lines="12-30、44"))]), req) == [], "2h5 合法行號寫法"
    assert "finding_evidence_path_missing" in validate(r, req, lambda repo, s, p, ln=None: "missing"), "2h6 引用的 path 查不到"
    assert validate(r, req, lambda repo, s, p, ln=None: None) == [], "2h7 查不了（非被審 repo）不算失敗"
    with tempfile.TemporaryDirectory() as itd:  # 2f 清單：內嵌（run/ 以外原文、run/ 只給筆數）與附件兩種模式
        inv = Path(itd) / "inv.jsonl"
        rows_in = [{"path": "C:/p/.rsx/decisions/a.md", "bytes": 1}, {"path": "C:/p/.rsx/run/council/x.log", "bytes": 2},
                   {"path": "C:\\p\\.rsx\\run\\council\\y.log", "bytes": 3}]  # 兩種斜線都要認得
        inv.write_text("\n".join(json.dumps(x) for x in rows_in) + "\n", encoding="utf-8")
        digest = hashlib.sha256(inv.read_bytes()).hexdigest()
        blk = inventory_block(str(inv))
        assert "a.md" in blk and "x.log" not in blk and '"council": 2' in blk and digest in blk, blk
        att = inventory_block(str(inv), inline=False)
        assert "a.md" not in att and "附件" in att and "總 3 行" in att and digest in att, att
        assert _attachments(argparse.Namespace(attach=None, inventory_file=str(inv), inventory_inline=False)) == ["--attach", str(inv.resolve())]
        assert _attachments(argparse.Namespace(attach=None, inventory_file=str(inv), inventory_inline=True)) == []
    for url, ok in (("https://github.com/Sleepeeee/sle.git", True), ("git@github.com:sleepeeee/sle.git", True),
                    ("https://github.com/sleepeeee/sle-fork.git", False), ("https://gitlab.com/sleepeeee/sle.git", False)):
        assert remote_matches(url, "sleepeeee/sle") is ok, url  # 2i remote 必須指向目標倉庫
    doc = (PLUGIN_ROOT / "skills" / "about" / "references" / "council-web-v1.md").read_text(encoding="utf-8")
    for k in set(REQUIRED) | set(req) | {"strategic_findings", "supplement_id"}:
        assert f"`{k}`" in doc, f"2j 契約文件缺欄位 {k}（欄位存在性檢查；語意同步靠上面的突變項）"
    with tempfile.TemporaryDirectory() as otd:  # 2k 舊版狀態檔（缺新欄位、finished 是字串）仍能讀
        sf = state_file(Path(otd), "review-oldstate1")
        sf.parent.mkdir(parents=True)
        sf.write_text(json.dumps({"request": dict(req, dispatch_id="review-oldstate1"), "topic": "t", "started": now(),
                                  "bridge_cwd": ".", "collected": ["x"], "expected_phase": "independent", "finished": "2026-01-01"}),
                      encoding="utf-8")
        old_st = load_state(Path(otd), "review-oldstate1")
        assert old_st["supplements"] == [] and old_st["row_n"] == 0 and old_st["finished"]["status"] == "unknown", old_st
    assert _bridge_run.__name__ and isinstance(_bridge_run(["x"], ".", 1), dict), "2l 橋接回傳一定是 dict"

    with tempfile.TemporaryDirectory() as gtd:  # 2m 真 git：blob／目錄／行數範圍／查不了
        def g(*args):
            return subprocess.run(["git", "-C", gtd, "-c", "user.email=t@t", "-c", "user.name=t", *args],
                                  capture_output=True, text=True, check=True).stdout.strip()
        g("init", "-q")
        (Path(gtd) / "sub").mkdir()
        (Path(gtd) / "sub" / "f.txt").write_text("a\nb\nc\n", encoding="utf-8")
        g("add", "."); g("commit", "-q", "-m", "x")
        head = g("rev-parse", "HEAD")
        chk = make_check_ref({"request": {"target_repo": "o/r", "sle_repo": "x/other"}, "bridge_cwd": gtd})
        assert chk("o/r", head, "sub/f.txt", "1-3") == "ok" and chk("o/r", head, "sub/f.txt", "1-4") == "range", "2m 行數範圍"
        assert chk("o/r", head, "sub/f.txt", "0") == "range" and chk("o/r", head, "sub/f.txt", None) == "ok", "2m 行號從 1 起"
        assert chk("o/r", head, "nope.txt", None) == "missing" and chk("o/r", head, "sub", None) == "missing", "2m 不存在與目錄都不是 blob"
        assert chk("x/other", head, "sub/f.txt", None) is None, "2m 不是本機有的倉庫＝查不了"
        chk2 = make_check_ref({"request": {"target_repo": "o/r", "sle_repo": "x/other"}, "bridge_cwd": "C:/nonexistent", "sle_repo_dir": gtd})
        assert chk2("x/other", head, "sub/f.txt", "1-3") == "ok" and chk2("x/other", head, "nope.txt", None) == "missing", "2m 契約倉庫目錄要記得"

    # 3 完整流程（fake 橋接、fake git、fake 引用查證）
    saved = (bridge, ensure_pushed, make_check_ref)
    ensure_pushed = lambda repo, s, t: None
    make_check_ref = lambda st: (lambda repo, s, p, ln=None: None)
    calls: list[list[str]] = []
    script: dict = {}

    def fake(argv, cwd, timeout):
        calls.append(argv)
        hook = script.get("on_" + argv[0])
        if hook:
            hook()
        r = script.get(argv[0], {"status": "error", "error": "unscripted"})
        return r.pop(0) if isinstance(r, list) else r

    bridge = fake
    try:
        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td)
            ns.cwd = td

            def run(cmd: str, **kw):
                a = argparse.Namespace(**{**vars(ns), **kw})
                return {"dispatch": cmd_dispatch, "collect": cmd_collect, "supplement": cmd_supplement, "status": cmd_status}[cmd](a)

            def started(**kw):
                script["send"] = {"status": "sent", "conv_url": "https://chatgpt.com/c/x"}
                out, code = run("dispatch", **kw)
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

            def sup(did, **kw):
                script["send"] = {"status": "sent", "conv_url": "https://chatgpt.com/c/x"}
                return run("supplement", dispatch_id=did, evidence_file=str(evf), phase=None, **kw)

            evf = cwd / "ev.md"
            evf.write_text("證據", encoding="utf-8")
            script["done"] = {"status": "ok"}

            # 3a 正常回收；mention 帶外掛名、新對話；落地先於 ack；ts 語意與帳本一致
            did = started()
            assert calls[-1][:2] == ["send", "--new"] and PLUGIN in calls[-1], calls[-1]
            script["read"] = {"status": "pending"}
            assert col(did)[0]["outcome"] == "PENDING"
            rd("r1", did)
            seen_at_ack: list[list[str]] = []
            script["on_done"] = lambda: seen_at_ack.append([r["status"] for r in rows()])
            out, code = col(did)
            script.pop("on_done")
            assert out["outcome"] == "COMPLETE" and code == 0 and out["score"] == 8 and out["model"] == "GPT-X", out
            assert seen_at_ack and seen_at_ack[0][-1] == "ok", f"3a 呼叫 done 時終態必須已落地：{seen_at_ack}"
            rs = rows()
            assert [r["status"] for r in rs] == ["dispatch_start", "ok"] and rs[-1]["rungs"][0]["model"] == "GPT-X", rs
            assert len({r["ts"] for r in rs}) == len(rs), "3a 同派發各列 ts 必須相異（merge-log 以 ts 去重）"
            t0, t1 = (datetime.fromisoformat(rs[0]["started"]), datetime.fromisoformat(rs[-1]["ts"]))
            assert t1 <= t0 and t1 + timedelta(seconds=rs[-1]["elapsed_s"]) >= t0, "3a ts 必須是派發時間、ts+elapsed 是完成時間（帳本語意）"
            since = datetime.now(timezone.utc) - timedelta(minutes=5)
            mine, _ = wait_council.scan(cwd, since, "review", ("chatgpt",), "")
            assert mine.get("chatgpt", {}).get("status") == "ok", "3a wait_council 要認得 chatgpt 席"
            council._merge_log(cwd)
            master = [json.loads(l)["status"] for l in (cdir(cwd) / "log.jsonl").read_text(encoding="utf-8").splitlines()]
            assert master == ["dispatch_start", "ok"], f"3a2 merge-log 吃掉了列：{master}"
            assert col(did)[0]["outcome"] == "DUPLICATE", "3b 已終結不重複收"
            # 3c 串錯對話／過期：INVALID 且不進 verdict
            did = started()
            rd("r2", did, reply(dict(rq(did), dispatch_id="zzzzzzzz-old")))
            out, code = col(did)
            assert out["outcome"] == "INVALID" and code == 3 and "report_markdown" not in out, out
            # 3c2 驗證器遇到怪型別不崩潰（崩潰＝卡死到永遠等不到終態）、引用查不到的 path 判 INVALID
            did = started()
            rd("r2b", did, findings=[good_finding(evidence=ev(sha=["a"]))])
            out, code = col(did)
            assert out["outcome"] == "INVALID" and code == 3 and load_state(cwd, did)["finished"], out
            make_check_ref = lambda st: (lambda repo, s, p, ln=None: "missing")
            did = started()
            rd("r2c", did)
            assert "path_missing" in col(did)[0]["reason"], "3c2 path 查不到要判 INVALID"
            make_check_ref = lambda st: (lambda repo, s, p, ln=None: None)
            # 3d 使用者插話：先交給主代理，不終結、不 ack；--ack-human 時連 id 一起 ack
            did = started()
            rd("r3", did, humans=[{"id": "h1", "text": "停一下，我有想法"}])
            n_done = [c[0] for c in calls].count("done")
            out, code = col(did)
            assert out["outcome"] == "HUMAN_INPUT" and code == 2 and not load_state(cwd, did).get("finished"), out
            assert [c[0] for c in calls].count("done") == n_done, "3d 插話未處理前不得 ack"
            out, code = col(did, ack_human=True)
            assert out["outcome"] == "COMPLETE" and calls[-1][0] == "done" and calls[-1][-1] == "h1", (out, calls[-1])
            # 3e NEED_EVIDENCE → supplement（同 dispatch_id、同對話、不吞插話、帶世代）→ COMPLETE
            did = started()
            try:
                sup(did)
                raise AssertionError("3e0 還沒收到 NEED_EVIDENCE 就補證應被拒")
            except SeatError:
                pass
            rd("r4", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None, findings=[good_finding()])
            out, code = col(did)
            assert out["outcome"] == "NEED_EVIDENCE" and code == 0 and out["not_for_verdict"] and out["preliminary_findings"], out
            assert out["preliminary_report_markdown"] and not load_state(cwd, did).get("finished"), "3e 補證上下文要給主代理"
            out, _ = sup(did)
            assert out["outcome"] == "SENT" and "--new" not in calls[-1] and "--ack-human" not in calls[-1], calls[-1]
            assert calls[-1][calls[-1].index("--topic") + 1] == f"sle-{did}", calls[-1]
            sid = out["supplement_id"]
            rd("r5", did, supplement_id="WRONG-s9")
            assert "supplement_generation_mismatch" in col(did)[0]["reason"], "3e1 補證世代不符要擋"
            did = started()  # 3e1b 世代回顯正確／沒回顯（揭露警告）
            rd("r4x", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            out, _ = sup(did)
            rd("r5x", did, supplement_id=out["supplement_id"])
            out, _ = col(did)
            assert out["outcome"] == "COMPLETE" and "supplement_id_not_echoed" not in out["warnings"], out
            did = started()
            rd("r4y", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            sup(did)
            rd("r5y", did)
            out, _ = col(did)
            assert out["outcome"] == "COMPLETE" and "supplement_id_not_echoed" in out["warnings"], "3e1c 沒回顯世代要揭露"
            # 3e2 補證前使用者插話：回 HUMAN_INPUT、轉移整個退回；帶 --ack-human 才送
            did = started()
            rd("r4b", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            script["send"] = {"status": "human_input", "human_turns": [{"id": "h9", "text": "等等"}]}
            out, code = run("supplement", dispatch_id=did, evidence_file=str(evf), phase=None)
            st = load_state(cwd, did)
            assert out["outcome"] == "HUMAN_INPUT" and code == 2 and not st["supplements"] and st["awaiting"] == "evidence" and not st["pending"], out
            sup(did, ack_human=True)
            assert "--ack-human" in calls[-1], calls[-1]
            # 3e3 補證上限（兩次），第三次被拒
            rd("r4c", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            sup(did)
            rd("r4d", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            try:
                sup(did)
                raise AssertionError("3e3 第三次補證應被拒")
            except SeatError:
                pass
            # 3e4 補證送達未確認：次數、世代、期限已轉移；橋接把自己那則當插話要濾掉並一起 ack，真正的人類指令（即使提到 dispatch_id）要保留
            did = started()
            rd("r4e", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            script["send"] = {"status": "error", "error": "sent_message_not_confirmed", "conv_url": "https://chatgpt.com/c/x"}
            out, code = run("supplement", dispatch_id=did, evidence_file=str(evf), phase=None)
            st = load_state(cwd, did)
            assert out["outcome"] == "SENT" and out["send_unconfirmed"] and st["send_uncertain"] and len(st["supplements"]) == 1, out
            assert st["pending"]["send"] == "uncertain" and st["awaiting"] == "reply", "3e4 補證意圖要先落地"
            try:
                sup(did)
                raise AssertionError("3e4 補證未收回前不得再補證")
            except SeatError:
                pass
            mine_text = Path(st["supplements"][0]["file"]).read_text(encoding="utf-8")
            rd("r5e", did, humans=[{"id": "mine1", "text": mine_text}, {"id": "hu1", "text": f"請停止 dispatch {did}，不要採計"}])
            out, code = col(did)
            assert out["outcome"] == "HUMAN_INPUT" and [h["id"] for h in out["human_turns"]] == ["hu1"], "3e4 提到 dispatch_id 的真人指令不能被吞"
            out, code = col(did, ack_human=True)
            assert out["outcome"] == "COMPLETE" and {"mine1", "hu1"} <= set(calls[-1]), calls[-1]
            # 3f 獨立首輪 COMPLETE 之後才能 cross_review（且只一次、不可倒退）、不覆寫首輪、列用獨立狀態
            did = started()
            for bad in ("cross_review",):
                try:
                    run("dispatch", phase=bad)
                    raise AssertionError("3f0 新派發直接指定 cross_review 應被拒")
                except SeatError:
                    pass
            rd("r6a", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            try:
                run("supplement", dispatch_id=did, evidence_file=str(evf), phase="cross_review")
                raise AssertionError("3f1 首輪未完成不得 cross_review")
            except SeatError:
                pass
            sup(did)
            rd("r7", did)
            col(did)
            first = load_state(cwd, did)["independent"]
            script["send"] = {"status": "selector_missing", "error": "x"}  # 辯論送不出去：不推翻首輪、不寫第二筆終態
            n_rows = len(rows())
            out, code = run("supplement", dispatch_id=did, evidence_file=str(evf), phase="cross_review")
            st = load_state(cwd, did)
            assert out["outcome"] == "UNAVAILABLE" and code == 3 and len(rows()) == n_rows and st["finished"]["status"] == "ok" and not st["cross_used"], out
            script["send"] = {"status": "sent", "conv_url": "https://chatgpt.com/c/x"}
            out, _ = run("supplement", dispatch_id=did, evidence_file=str(evf), phase="cross_review")
            assert out["outcome"] == "SENT" and out["kind"] == "cross_review", out
            rd("r8", did, phase="cross_review", score=6)
            out, code = col(did)
            assert out["outcome"] == "COMPLETE" and out["score"] == 6 and load_state(cwd, did)["independent"] == first, out
            mine_rows = [r for r in rows() if r["dispatch_id"] == did]
            assert [r["status"] for r in mine_rows if r["status"] in ("ok", "cross_review_ok")] == ["ok", "cross_review_ok"], mine_rows
            assert len({r["ts"] for r in mine_rows}) == len(mine_rows), "3f 各列 ts 相異"
            for bad_phase in ("cross_review", "independent"):
                try:
                    run("supplement", dispatch_id=did, evidence_file=str(evf), phase=bad_phase)
                    raise AssertionError(f"3f2 辯論後不得再轉移 {bad_phase}")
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
            own = Path(load_state(cwd, did)["request_file"]).read_text(encoding="utf-8")
            rd("r9", did, humans=[{"id": "mine", "text": own}])
            assert col(did)[0]["outcome"] == "COMPLETE", "3h2 自己那則不算插話"
            # 3i 逾時：仍 pending 才判；3i2 逾期才讀到的完整回程照收並標 late
            did = started()
            st = load_state(cwd, did)
            st["deadline"] = time.time() - 1
            save_state(cwd, st)
            script["read"] = {"status": "pending"}
            out, code = col(did)
            assert out["outcome"] == "UNAVAILABLE" and out["reason"] == "timeout", out
            did = started()
            st = load_state(cwd, did)
            st["deadline"] = time.time() - 1
            save_state(cwd, st)
            rd("r9b", did)
            out, code = col(did)
            assert out["outcome"] == "COMPLETE" and out["late"] and "late_reply" in out["warnings"], out
            assert any(r.get("late") for r in rows() if r["dispatch_id"] == did), "3i2 log 也要標 late"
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
            # 3k dispatch_id 不可重用、cwd 不可是 plugin 本體或長得像 plugin 原始碼的目錄
            for kw, msg in ((dict(dispatch_id=did), "3k 重用 dispatch_id"), (dict(cwd=str(PLUGIN_ROOT)), "3k cwd=plugin 本體")):
                try:
                    run("dispatch", **kw)
                    raise AssertionError(msg + "應被拒")
                except SeatError:
                    pass
            with tempfile.TemporaryDirectory() as ptd2:
                (Path(ptd2) / "scripts").mkdir()
                (Path(ptd2) / "plugin.json").write_text("{}", encoding="utf-8")
                (Path(ptd2) / "scripts" / "council.py").write_text("", encoding="utf-8")
                try:
                    run("dispatch", cwd=ptd2)
                    raise AssertionError("3k2 plugin 原始碼目錄（如 cache 副本）應被拒")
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
                # 3l2 trace 關閉＋ack 失敗：補 ack 時改重讀同一則並核對 sha256 重建結論
                did = started()
                rd("r12b", did)
                script["done"] = [{"status": "error", "error": "x"}, {"status": "ok"}]
                out, code = col(did)
                assert out["outcome"] == "COMPLETE" and out["ack_pending"] and load_state(cwd, did)["ack_pending"], out
                out, code = col(did)
                assert out["recovered"] and out["outcome"] == "COMPLETE" and out["score"] == 8 and not load_state(cwd, did)["ack_pending"], out
            finally:
                os.environ.pop("SLE_COUNCIL_TRACE", None)
            script["done"] = {"status": "ok"}
            # 3m ack 前真的被殺（不手工改 state）：state 已落地、再 collect 補 ack 並重播原結論，不重複採計
            did = started()
            rd("r13", did)

            def boom():
                raise _Boom()

            script["on_done"] = boom
            try:
                col(did)
                raise AssertionError("3m 應該被模擬的中斷打斷")
            except _Boom:
                pass
            script.pop("on_done")
            st = load_state(cwd, did)
            assert st["finished"] and st["ack_pending"], "3m 中斷時終態與待 ack 都已落地"
            n_ok = sum(1 for r in rows() if r["dispatch_id"] == did and r["status"] == "ok")
            out, code = col(did)
            assert out["recovered"] and out["outcome"] == "COMPLETE" and out["score"] == 8 and out["report_markdown"], out
            assert calls[-1][0] == "done" and not load_state(cwd, did)["ack_pending"], "3m 要補 ack"
            assert sum(1 for r in rows() if r["dispatch_id"] == did and r["status"] == "ok") == n_ok == 1, "3m 不得重複寫終態列"
            # 3m2 NEED_EVIDENCE 的 ack 中斷：結論補發，不遺失
            did = started()
            rd("r13b", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            script["on_done"] = boom
            try:
                col(did)
            except _Boom:
                pass
            script.pop("on_done")
            out, code = col(did)
            assert out["recovered"] and out["outcome"] == "NEED_EVIDENCE" and out["evidence_requests"], out
            # 3n 沒有 reply_id 的 ok 不收，也不吞掉之後的正常回覆
            did = started()
            script["read"] = {"status": "ok", "fresh": True, "reply_id": None, "human_turns": [], "reply_text": reply(rq(did))}
            assert col(did)[0]["outcome"] == "INVALID", "3n 無 reply_id"
            did = started()
            rd("r14", did)
            assert col(did)[0]["outcome"] == "COMPLETE"
            # 3p 暫時性橋接錯誤（http_429 等）先重試，連續 MAX_READ_ERRORS 次才判不可用；之後可用 --retry 重新收回
            did = started()
            script["read"] = {"status": "error", "error": "http_429"}
            for _ in range(MAX_READ_ERRORS - 1):
                out, code = col(did)
                assert out["outcome"] == "PENDING" and "transient" in out["reason"] and code == 0, out
            out, code = col(did)
            assert out["outcome"] == "UNAVAILABLE" and code == 3 and "bridge_error" in out["reason"], out
            assert col(did)[0]["outcome"] == "DUPLICATE", "3p 沒帶 --retry 不重開"
            rd("r15", did)
            out, code = col(did, retry=True)
            assert out["outcome"] == "COMPLETE" and code == 0, out
            try:
                col(did, retry=True)
            except SeatError:
                raise AssertionError("3p 已成功的派發帶 --retry 不該丟例外")
            assert col(did, retry=True)[0]["outcome"] == "DUPLICATE", "3p 成功的派發不能被 --retry 重開"
            did = started()  # 3p2 暫時性錯誤之後成功，計數歸零
            script["read"] = {"status": "error", "error": "http_503"}
            col(did)
            rd("r16", did)
            assert col(did)[0]["outcome"] == "COMPLETE" and load_state(cwd, did)["read_errors"] == 0, "3p2"
            did = started()  # 3p3 非暫時性錯誤（handoff）照舊直接判不可用，不重試
            script["read"] = {"status": "handoff", "error": "challenge"}
            assert col(did)[0]["outcome"] == "UNAVAILABLE", "3p3"
            # 3q cross_review 失敗不得改寫首輪終態（兩個獨立審查臂各自構造出的反例）
            script["done"] = {"status": "ok"}  # 前面的測試可能把 done 換成失敗腳本，這裡明確還原
            did = started()
            rd("r20", did)
            col(did)
            script["send"] = {"status": "sent", "conv_url": "https://chatgpt.com/c/x"}
            run("supplement", dispatch_id=did, evidence_file=str(evf), phase="cross_review")
            rd("r21", did, "亂碼，沒有 json")
            out, code = col(did)
            st = load_state(cwd, did)
            assert out["outcome"] == "INVALID" and st["final"]["outcome"] == "COMPLETE" and st["finished"]["status"] == "ok" \
                and st["cross_final"]["outcome"] == "INVALID", out
            assert [x["state"] for x in run("status")[0]["dispatches"] if x["dispatch_id"] == did] == ["finished:ok"], ("3q status 仍顯示首輪結果", [x for x in run("status")[0]["dispatches"] if x["dispatch_id"] == did], {k: st.get(k) for k in ("ack_pending", "log_pending")})
            # 3r 補證用盡後再來 NEED_EVIDENCE 直接終結成 INCOMPLETE；--give-up 可主動放棄
            did = started()
            for i in range(MAX_EVIDENCE_ROUNDS):
                rd(f"r22{i}", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
                col(did)
                sup(did)
            rd("r22z", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            out, code = col(did)
            assert out["outcome"] == "INCOMPLETE" and out["reason"] == "evidence_rounds_exhausted" and code == 3 and load_state(cwd, did)["finished"], out
            did = started()
            rd("r22g", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            out, code = col(did, give_up=True)
            assert out["outcome"] == "INCOMPLETE" and out["reason"] == "abandoned_by_caller" and load_state(cwd, did)["finished"], out
            # 3s 補證送出後橋接還回舊回覆＝PENDING（不是 DUPLICATE）；逾期才終結
            did = started()
            rd("r23", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            sup(did)
            assert col(did)[0]["outcome"] == "PENDING", "3s 補證後還讀到舊回覆"
            st = load_state(cwd, did)
            st["deadline"] = time.time() - 1
            save_state(cwd, st)
            assert col(did)[0]["reason"] == "timeout", "3s 逾期要終結"
            # 3t TRACE=0、ack 失敗、橋接已換成別的回覆：不得回 COMPLETE，回 RESULT_LOST（exit 3）
            os.environ["SLE_COUNCIL_TRACE"] = "0"
            try:
                did = started()
                rd("r24", did)
                script["done"] = [{"status": "error"}, {"status": "ok"}]
                col(did)
                script["read"] = {"status": "ok", "fresh": False, "reply_id": "r24", "human_turns": [], "reply_text": "換成別的內容"}
                out, code = col(did)
                assert out["outcome"] == "RESULT_LOST" and code == 3, out
            finally:
                os.environ.pop("SLE_COUNCIL_TRACE", None)
            script["done"] = {"status": "ok"}
            # 3u 終態存檔後、寫 log 前被殺：下次 collect 補寫 log、不重複、結論可重播
            did = started()
            rd("r25", did)
            real_flush = globals()["_flush_log"]

            def bad_flush(c, s_):
                if s_.get("log_pending"):
                    raise _Boom()

            globals()["_flush_log"] = bad_flush
            try:
                col(did)
                raise AssertionError("3u 應被中斷")
            except _Boom:
                pass
            finally:
                globals()["_flush_log"] = real_flush
            st = load_state(cwd, did)
            assert st["finished"] and st["log_pending"] and st["ack_pending"], "3u 終態、待寫 log、待 ack 要同一次落地"
            out, code = col(did)
            assert out["recovered"] and out["outcome"] == "COMPLETE" and not load_state(cwd, did)["log_pending"], out
            assert sum(1 for r in rows() if r["dispatch_id"] == did and r["status"] == "ok") == 1, "3u 終態列只能有一筆"
            # 3v 補證送出遇暫時性錯誤：轉移整個退回、派發不終結、可原樣重跑；不是暫時性錯誤才照舊終結
            did = started()
            rd("r26", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            script["send"] = {"status": "error", "error": "http_429"}
            out, code = run("supplement", dispatch_id=did, evidence_file=str(evf), phase=None)
            st = load_state(cwd, did)
            assert out["outcome"] == "RETRY_LATER" and code == 3 and not st["finished"] and not st["supplements"] and st["awaiting"] == "evidence", out
            assert sup(did)[0]["outcome"] == "SENT", "3v 退回後原樣重跑要能送出"
            # 3v2 補證送出逾時（橋接被殺、送出狀態未知）：視同已送出未確認，不原樣重跑、不終結
            did = started()
            rd("r26b", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            script["send"] = {"status": "error", "error": "bridge_timeout"}
            out, code = run("supplement", dispatch_id=did, evidence_file=str(evf), phase=None)
            st = load_state(cwd, did)
            assert out["outcome"] == "SENT" and out["send_unconfirmed"] and len(st["supplements"]) == 1 and st["pending"], out
            # 3w 結論已落地但上次沒送到主代理（輸出前被中斷）：--replay 重播同一份結論
            did = started()
            rd("r27", did)
            first, _ = col(did)
            out, code = col(did, replay=True)
            assert out["recovered"] and out["outcome"] == "COMPLETE" and out["score"] == first["score"] and code == 0, out
            assert col(did)[0]["outcome"] == "DUPLICATE", "3w 沒帶 --replay 仍是 DUPLICATE"
            # 3y 補證後讀取 429 連續失敗被判 unavailable，再 --retry：世代驗證條件必須還在（舊世代回覆不能繞過）
            did = started()
            rd("r30", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            out, _ = sup(did)
            script["read"] = {"status": "error", "error": "http_429"}
            for _ in range(MAX_READ_ERRORS):
                out2, _ = col(did)
            assert out2["outcome"] == "UNAVAILABLE", out2
            rd("r31", did, supplement_id="WRONG-s9")
            out3, _ = col(did, retry=True)
            assert out3["outcome"] == "INVALID" and "supplement_generation_mismatch" in out3["reason"], out3
            # 3z 辯論階段 429 用盡被記 cross_review_failed：--retry 只重開辯論，首輪結果不動，重開後可完成
            did = started()
            rd("r40", did)
            col(did)
            first_final = dict(load_state(cwd, did)["final"])
            script["send"] = {"status": "sent", "conv_url": "https://chatgpt.com/c/x"}
            run("supplement", dispatch_id=did, evidence_file=str(evf), phase="cross_review")
            script["read"] = {"status": "error", "error": "http_429"}
            for _ in range(MAX_READ_ERRORS):
                out, _c = col(did)
            st = load_state(cwd, did)
            assert out["outcome"] == "UNAVAILABLE" and out["log_status"] == "cross_review_failed" and st["final"] == first_final and st["finished"]["status"] == "ok", out
            rd("r41", did, phase="cross_review", score=6, supplement_id=load_state(cwd, did)["supplements"][-1]["supplement_id"])
            out, code = col(did, retry=True)
            st = load_state(cwd, did)
            assert out["outcome"] == "COMPLETE" and out["phase"] == "cross_review" and st["final"] == first_final and st["cross_final"]["status"] == "ok", out
            # 3A dispatch 送出逾時（橋接被殺、狀態未知）：視同已送出未確認，不終結；之後 collect 可收到回覆
            script["send"] = {"status": "error", "error": "bridge_timeout"}
            out, code = run("dispatch")
            assert out["outcome"] == "SENT" and out["send_unconfirmed"] and code == 0, out
            did = out["dispatch_id"]
            rd("r50", did)
            assert col(did)[0]["outcome"] == "COMPLETE", "3A 逾時後仍收得到回覆"
            # 3B 補證意圖已落地、橋接回覆還沒記下就被殺：預設視同已送出未確認（不重送）；--resend 才退回重送
            did = started()
            rd("r51", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "x 需要原文"}], score=None)
            col(did)

            def die_on_send():
                raise _Boom()

            script["on_send"] = die_on_send
            try:
                sup(did)
                raise AssertionError("3B 應被中斷")
            except _Boom:
                pass
            script.pop("on_send")
            assert load_state(cwd, did)["pending"]["send"] == "intent", "3B 意圖已落地"
            out, _c = sup(did)
            st = load_state(cwd, did)
            assert out["outcome"] == "SENT" and out["send_unconfirmed"] and len(st["supplements"]) == 1 and st["pending"]["send"] == "uncertain", out
            did = started()  # 3B2 確定沒送出時 --resend 退回該轉移再送
            rd("r51b", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            script["on_send"] = die_on_send
            try:
                sup(did)
            except _Boom:
                pass
            script.pop("on_send")
            out, _c = sup(did, resend=True)
            st = load_state(cwd, did)
            assert out["outcome"] == "SENT" and not out.get("send_unconfirmed") and len(st["supplements"]) == 1 and st["pending"]["send"] == "sent", out
            did = started()  # 3B3 文件流程：被殺 → 預設重跑（變 uncertain）→ collect 等不到 → --resend 才重送
            rd("r51c", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            script["on_send"] = die_on_send
            try:
                sup(did)
            except _Boom:
                pass
            script.pop("on_send")
            assert sup(did)[0]["send_unconfirmed"], "3B3 預設重跑"
            script["read"] = {"status": "pending"}
            assert col(did)[0]["outcome"] == "PENDING", "3B3 等不到回覆"
            out, _c = sup(did, resend=True)
            st = load_state(cwd, did)
            assert out["outcome"] == "SENT" and len(st["supplements"]) == 1 and st["pending"]["send"] == "sent", out
            # 3C 引用查不了（非本機倉庫）：不靜默——回報 warnings 帶 refs_unverified
            did = started()
            rd("r52", did)
            out, _c = col(did)
            assert out["outcome"] == "COMPLETE" and any(w.startswith("refs_unverified:") for w in out["warnings"]), out
            # 3D 呼叫端錯誤（檔名打錯）是 ERROR exit 4，不是環境故障
            assert main(["dispatch", "--cwd", td, "--command", "review", "--target-repo", "o/r", "--head-sha", sha("a"), "--sle-sha", sha("c"),
                         "--mission", "m", "--task", "t", "--stage", "s", "--focus", "f", "--context-file", str(cwd / "不存在.md")]) == 4, "3D"
            # 3F 同一個 dispatch_id 的第二次派發被拒（排他建立）
            did3 = started()
            try:
                run("dispatch", dispatch_id=did3)
                raise AssertionError("3F 重用 dispatch_id 應被拒")
            except SeatError:
                pass
            # 3G 終態已存、log 還沒補完：status 列為 unsettled（算 open）
            did4 = started()
            rd("r60", did4)
            real_flush = globals()["_flush_log"]
            globals()["_flush_log"] = lambda c, s_: (_ for _ in ()).throw(_Boom()) if s_.get("log_pending") else None
            try:
                col(did4)
            except _Boom:
                pass
            finally:
                globals()["_flush_log"] = real_flush
            row_ = [x for x in run("status")[0]["dispatches"] if x["dispatch_id"] == did4][0]
            assert row_["state"] == "unsettled", row_
            col(did4)
            row_ = [x for x in run("status")[0]["dispatches"] if x["dispatch_id"] == did4][0]
            assert row_["state"].startswith("finished"), row_
            # 3H 同一 dispatch_id 的輸家不得改寫贏家的請求檔或 state（終驗 Critical）
            did = started(dispatch_id="review-race0001", focus="任務A")
            req_file = Path(load_state(cwd, did)["request_file"])
            before_req, before_state = req_file.read_bytes(), state_file(cwd, did).read_bytes()
            try:
                run("dispatch", dispatch_id=did, focus="任務B")
                raise AssertionError("3H 輸家應被拒")
            except SeatError:
                pass
            assert req_file.read_bytes() == before_req and state_file(cwd, did).read_bytes() == before_state, "3H 輸家改寫了贏家的檔案"
            assert not list((cdir(cwd) / "web").glob("*.new-*")), "3H 不得留下暫存檔"
            for bad_id in ("review-abcd1234.request", "review-abcd1234.lock"):
                try:
                    run("dispatch", dispatch_id=bad_id)
                    raise AssertionError("3H2 與暫存檔名混淆的 id 應被拒")
                except SeatError:
                    pass
            # 3I 空的／壞的 state 檔不能毒掉 status
            state_file(cwd, "review-empty0001").write_text("", encoding="utf-8")
            out, _c = run("status")
            assert any(x["dispatch_id"] == "review-empty0001" and x["state"] == "corrupt" for x in out["dispatches"]) and "review-empty0001" in out["open"], "3I"
            state_file(cwd, "review-empty0001").unlink()
            # 3K 橋接內層 TimeoutExpired（ego-browser 的逾時字串）＝送出狀態未知
            script["send"] = {"status": "error", "error": "Command '['ego-browser', 'nodejs']' timed out after 600 seconds"}
            out, code = run("dispatch")
            assert out["outcome"] == "SENT" and out["send_unconfirmed"] and code == 0, out
            # 3L 回覆不是字串／含孤立 surrogate：記 INVALID，不卡死
            for weird in (123, "\ud800 亂碼"):
                did = started()
                script["read"] = {"status": "ok", "fresh": True, "reply_id": f"r7{type(weird).__name__}", "human_turns": [], "reply_text": weird}
                out, code = col(did)
                assert out["outcome"] == "INVALID" and code == 3 and load_state(cwd, did)["finished"], (weird, out)
            # 3M 孤立 surrogate 出現在 NEED_EVIDENCE／reviewer 欄位：清掉後照常落地，不卡死
            did = started()
            bad = "報告\ud83d"
            rd("r80", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文" + bad}], score=None, report_markdown="暫定" * 40 + bad)
            out, code = col(did)
            assert out["outcome"] == "NEED_EVIDENCE" and code == 0 and "ud83d" not in json.dumps(load_state(cwd, did), ensure_ascii=True), out
            did = started()
            rd("r81", did, reviewer={"host": "chatgpt-web", "model": "GPT-X" + bad, "independence": "separate" + bad})
            out, code = col(did)
            assert out["outcome"] == "COMPLETE" and code == 0, out
            # 3N 橋接回傳的 human_turns 形狀不對：當沒有插話，不崩
            for weird_h in ("abc", [None], 5, [{"x": 1}]):
                did = started()
                script["read"] = {"status": "ok", "fresh": True, "reply_id": f"r9{abs(hash(str(weird_h))) % 9999}", "human_turns": weird_h,
                                  "reply_text": reply(rq(did))}
                assert col(did)[0]["outcome"] == "COMPLETE", f"3N human_turns={weird_h!r}"
            # 3O status 對任何形狀的 state 都不崩
            for bad_state in ("[]", "null", "{}", '{"request": "x"}', "{"):
                state_file(cwd, "review-shape0001").write_text(bad_state, encoding="utf-8")
                out, _c = run("status")
                assert any(x["dispatch_id"] == "review-shape0001" and x["state"] == "corrupt" for x in out["dispatches"]), bad_state
            state_file(cwd, "review-shape0001").unlink()
            # 3R 補證意圖中斷（intent）→ 逾時 → --retry：世代驗證條件仍在（舊世代回覆不能繞過）
            did = started()
            rd("r90", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            script["on_send"] = die_on_send
            try:
                sup(did)
            except _Boom:
                pass
            script.pop("on_send")
            st = load_state(cwd, did)
            st["deadline"] = time.time() - 1
            save_state(cwd, st)
            script["read"] = {"status": "pending"}
            assert col(did)[0]["outcome"] == "UNAVAILABLE"
            rd("r91", did, supplement_id="WRONG-s9")
            out3, _c = col(did, retry=True)
            assert out3["outcome"] == "INVALID" and "supplement_generation_mismatch" in out3["reason"], out3
            # 3S dispatch_id 排他建立：6 個行程同時建同一個 id，只有一個成功（真的進競態窗口）
            did5 = "review-race9999"
            create_worker = ("import sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\nimport chatgpt_seat as c\n"
                             "st = {'request': {'dispatch_id': sys.argv[3], 'who': sys.argv[4]}}\n"
                             "try:\n    c.create_state_exclusive(Path(sys.argv[2]), st)\n    print('WIN')\nexcept c.SeatError:\n    print('LOSE')\n")
            outs = [subprocess.Popen([sys.executable, "-c", create_worker, str(Path(__file__).parent), td, did5, str(i_)],
                                     stdout=subprocess.PIPE, text=True) for i_ in range(6)]
            results = [p_.communicate()[0].strip() for p_ in outs]
            assert results.count("WIN") == 1 and results.count("LOSE") == 5, results
            winner = json.loads(state_file(cwd, did5).read_text(encoding="utf-8"))["request"]["who"]
            assert winner in {str(i_) for i_ in range(6)} and not list((cdir(cwd) / "web").glob("*.new-*")), "3S 暫存檔要清乾淨"
            state_file(cwd, did5).unlink()
            # 3x 作業系統鎖：持有者行程在，別人拿到 BUSY；持有者被強殺，作業系統立刻釋放（不必等任何逾時）
            holder_code = ("import sys, time\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\nimport chatgpt_seat as c\n"
                           "with c._locked(Path(sys.argv[2]), sys.argv[3]) as ok:\n    print('GOT' if ok else 'NO', flush=True)\n    time.sleep(60)\n")
            did_l = "review-oslock001"
            holder = subprocess.Popen([sys.executable, "-c", holder_code, str(Path(__file__).parent), td, did_l], stdout=subprocess.PIPE, text=True)
            assert holder.stdout.readline().strip() == "GOT", "3x 持有者要拿到鎖"
            with _locked(cwd, did_l) as ok_b:
                assert not ok_b, "3x 持有者還活著，別人要 BUSY"
            out_b, code_b = run("dispatch", dispatch_id=did_l)
            assert out_b["outcome"] == "BUSY" and code_b == 3, "3x dispatch 也受同一把鎖約束"
            holder.kill()
            holder.wait()
            with _locked(cwd, did_l) as ok_c:
                assert ok_c, "3x 持有者被強殺後要立刻能拿到鎖"
            # 3Q 6 個行程同時搶同一把鎖，各自重試到拿到為止：任何時刻最多一個持有者，且全部成功結束
            did_q = "review-oslock002"
            log_q = Path(td) / "race2.log"
            worker_code = ("import sys, time, json\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\nimport chatgpt_seat as c\n"
                           "end = time.time() + 30\nwhile time.time() < end:\n"
                           "    with c._locked(Path(sys.argv[2]), sys.argv[3]) as ok:\n"
                           "        if ok:\n            t0 = time.time(); time.sleep(0.15); t1 = time.time()\n"
                           "            open(sys.argv[4], 'a').write(json.dumps([t0, t1]) + '\\n')\n            sys.exit(0)\n"
                           "    time.sleep(0.01)\nsys.exit(3)\n")
            ps = [subprocess.Popen([sys.executable, "-c", worker_code, str(Path(__file__).parent), td, did_q, str(log_q)]) for _ in range(6)]
            codes = [p_.wait() for p_ in ps]
            spans = sorted(json.loads(l_) for l_ in log_q.read_text(encoding="utf-8").splitlines())
            assert codes == [0] * 6 and len(spans) == 6, (codes, len(spans))
            assert all(spans[k][1] <= spans[k + 1][0] + 0.001 for k in range(5)), f"3Q 持有區間重疊：{spans}"
            # 3T 真實檔名 TODO／00／NONE 若查得到（blob 存在）不是占位值；查不到才依占位值規則擋
            real_ok = lambda repo_, s_, p_, ln_=None: "ok"
            assert validate(dict(r, findings=[good_finding(evidence=ev(path="TODO"))]), req, real_ok) == [], "3T 查得到的 TODO 不誤殺"
            assert validate(dict(r, findings=[good_finding(evidence=ev(path="00"))]), req, real_ok) == [], "3T 查得到的 00 不誤殺"
            assert "finding_evidence_path_placeholder" in validate(dict(r, findings=[good_finding(evidence=ev(path="TODO"))]), req, lambda *a_: None), "3T 查不到的 TODO 要擋"
            # 3U human_turns 形狀不對：不 fail-open，COMPLETE 但 warnings 揭露
            did = started()
            script["read"] = {"status": "ok", "fresh": True, "reply_id": "r95", "human_turns": "abc", "reply_text": reply(rq(did))}
            out, code = col(did)
            assert out["outcome"] == "COMPLETE" and "human_turns_malformed" in out["warnings"], out
            # 3V 橋接錯誤字串含孤立 surrogate：不卡死
            did = started()
            script["read"] = {"status": "handoff", "error": "challenge\ud83d"}
            out, code = col(did)
            assert out["outcome"] == "UNAVAILABLE" and load_state(cwd, did)["finished"], out
            # 3W refs_unverified 每個引用只算一次（查不了的倉庫）
            did = started()
            rd("r100", did, findings=[good_finding(severity="Major", evidence=[ev(path="a.py", lines="1-2"), ev(path="b.py", lines="3")])])
            out, code = col(did)
            n_unv = [int(w.split(":")[1]) for w in out["warnings"] if w.startswith("refs_unverified:")]
            assert out["outcome"] == "COMPLETE" and n_unv == [3], (n_unv, out["warnings"])  # 1 個契約引用＋2 個證據引用
            # 3X 非字串的插話 id 不卡 ack、算形狀錯誤；使用者引用我方訊息再加指令不被當成自己的訊息
            did = started()
            script["read"] = {"status": "ok", "fresh": True, "reply_id": "r101", "human_turns": [{"id": 7, "text": "x"}], "reply_text": reply(rq(did))}
            out, code = col(did)
            assert out["outcome"] == "COMPLETE" and "human_turns_malformed" in out["warnings"] and not load_state(cwd, did)["ack_pending"], out
            script["send"] = {"status": "error", "error": "bridge_timeout"}
            out, code = run("dispatch")
            did = out["dispatch_id"]
            own = Path(load_state(cwd, did)["request_file"]).read_text(encoding="utf-8")
            rd("r102", did, humans=[{"id": "quote1", "text": own + "\n\n另外請停止這次審查"}])
            out, code = col(did)
            assert out["outcome"] == "HUMAN_INPUT" and [h["id"] for h in out["human_turns"]] == ["quote1"], "3X 引用我方訊息再加指令是真人插話"
            rd("r103", did, humans=[{"id": "mine2", "text": "@SLE Council Reviewer " + own}])
            assert col(did)[0]["outcome"] == "COMPLETE", "3X 只多了外掛提及的是自己的訊息"
            # 3Y 失敗的 dispatch 不在目標專案留下 .rsx 目錄與鎖檔
            with tempfile.TemporaryDirectory() as ctd:
                ensure_pushed = lambda repo_, s_, t_: (_ for _ in ()).throw(SeatError("沒推送"))
                try:
                    run("dispatch", cwd=ctd)
                    raise AssertionError("3Y 應被拒")
                except SeatError:
                    pass
                assert not (Path(ctd) / ".rsx").exists(), "3Y 失敗的 dispatch（驗證階段）不得碰檔案系統：沒有 .rsx、沒有鎖檔"
                ensure_pushed = lambda repo_, s_, t_: None
            # 3Z BUSY 帶持有者 pid（診斷用）
            holder_code2 = ("import sys, time\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\nimport chatgpt_seat as c\n"
                            "with c._locked(Path(sys.argv[2]), sys.argv[3]) as ok:\n    print(c.os.getpid(), flush=True)\n    time.sleep(60)\n")
            did_p = "review-pidtest01"
            hp = subprocess.Popen([sys.executable, "-c", holder_code2, str(Path(__file__).parent), td, did_p], stdout=subprocess.PIPE, text=True)
            hpid = int(hp.stdout.readline().strip())
            out_b, code_b = run("dispatch", dispatch_id=did_p)
            hp.kill()
            hp.wait()
            assert out_b["outcome"] == "BUSY" and out_b["holder_pid"] == hpid, (out_b, hpid)
            # 3AA 自身訊息辨識：任何其他前綴（例如真人的「請停止此次審查」）都是真人插話，不被吞
            script["send"] = {"status": "error", "error": "bridge_timeout"}
            out, code = run("dispatch")
            did = out["dispatch_id"]
            own = Path(load_state(cwd, did)["request_file"]).read_text(encoding="utf-8")
            rd("r110", did, humans=[{"id": "stop1", "text": "請停止此次審查" + own}])
            out, code = col(did)
            assert out["outcome"] == "HUMAN_INPUT" and [h["id"] for h in out["human_turns"]] == ["stop1"], "3AA 短前綴的真人指令要保留"
            # 3AB 橋接 envelope：reply_id 不是字串不能進 ack
            did = started()
            script["read"] = {"status": "ok", "fresh": True, "reply_id": 7, "human_turns": [], "reply_text": reply(rq(did))}
            out, code = col(did)
            assert out["outcome"] == "INVALID" and "no_reply_id" in out["reason"] and not load_state(cwd, did)["ack_pending"], out
            # 3AC 孤兒橋接行程守門：上次被強殺時橋接行程還活著，會改遠端狀態的操作先 BUSY；行程結束後才放行
            did = started()
            rd("r111", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            orphan = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            state_file(cwd, did).with_suffix(".bridge").write_text(json.dumps({"pid": orphan.pid, "t": time.time()}), encoding="utf-8")
            out, code = sup(did)
            assert out["outcome"] == "BUSY" and out["reason"] == "orphan_bridge_still_running" and out["holder_pid"] == orphan.pid and code == 3, out
            orphan.kill()
            orphan.wait()
            out, code = sup(did)
            assert out["outcome"] == "SENT" and not state_file(cwd, did).with_suffix(".bridge").exists(), out
            # 3AD 啟動中被殺（pid 沒落地）：30 分鐘內保守擋 supplement 與 collect；不覆蓋也不刪孤兒標記
            did = started()
            rd("r120", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            mark = state_file(cwd, did).with_suffix(".bridge")
            mark.write_text(json.dumps({"pid": None, "t": time.time()}), encoding="utf-8")
            out, code = sup(did)
            assert out["outcome"] == "BUSY" and out["holder_pid"] == -1, out
            before_mark = mark.read_bytes()
            script["read"] = {"status": "pending"}
            o_, c_ = col(did)
            assert o_["outcome"] == "BUSY" and c_ == 3 and mark.read_bytes() == before_mark, "孤兒（含啟動中）時普通 collect 也 BUSY，且不得動標記"
            old_mark = {"pid": None, "t": time.time() - 1900}
            mark.write_text(json.dumps(old_mark), encoding="utf-8")
            assert _orphan_bridge(cwd, did) is None, "啟動中標記過了 30 分鐘不再擋"
            # 3AE 真的走 _bridge_run：孤兒活著時，collect 直接 BUSY，孤兒標記仍在且內容不變
            orphan2 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            mark.write_text(json.dumps({"pid": orphan2.pid, "t": time.time()}), encoding="utf-8")
            fb_dir = Path(td) / "fakebridge"
            fb_dir.mkdir(exist_ok=True)
            (fb_dir / "gpt_consult.py").write_text("import json\nprint(json.dumps({'status': 'pending'}))\n", encoding="utf-8")
            os.environ["SLE_GPT_BRIDGE"] = str(fb_dir / "gpt_consult.py")
            saved_bridge = bridge
            bridge = _bridge_run
            try:
                before_mark = mark.read_bytes()
                assert col(did)[0]["outcome"] == "BUSY" and mark.exists() and mark.read_bytes() == before_mark, "3AE 孤兒活著時不呼叫橋接，標記不變"
            finally:
                bridge = saved_bridge
                os.environ.pop("SLE_GPT_BRIDGE", None)
                orphan2.kill()
                orphan2.wait()
            # 3AF 自身訊息辨識：被 ChatGPT 改寫過的格式（pill 前綴、縮排吃掉、網址改寫）仍認得；人類寫的、引用我方訊息再加指令的不吞
            did = started()
            own = Path(load_state(cwd, did)["request_file"]).read_text(encoding="utf-8")
            st = load_state(cwd, did)
            st["send_uncertain"] = True
            save_state(cwd, st)
            pill = "[$sle-council-reviewer](app://plugins_x)  "
            mangled = pill + "\n".join(ln.lstrip() for ln in own.splitlines())
            assert own_message_ids(st, [{"id": "v1", "text": mangled}]) == ["v1"], "3AF 真實改寫格式要認得"
            assert own_message_ids(st, [{"id": "v2", "text": own.replace("\n", "\r\n")}]) == ["v2"], "3AF 原文換行格式不同仍認得"
            assert own_message_ids(st, [{"id": "v3", "text": "請停止審查，改看 focus。\n" + own}]) == [], "3AF 人類在前面加指令不是我方訊息"
            assert own_message_ids(st, [{"id": "v5", "text": mangled + "\n\n另外請停止這次審查"}]) == [], "3AF 人類在後面加指令不是我方訊息"
            assert own_message_ids(st, [{"id": "v4", "text": mangled.replace(did, "other-id")}]) == [], "3AF 別的 dispatch 的訊息不算"
            # 3AG 橋接 send 成功但綁定沒寫進去（binding_not_saved，帶 conv_url）：派發不判死；collect 發現 topic 未綁定後改用 --conv
            script["send"] = {"status": "error", "error": "binding_not_saved: 鎖逾時", "conv_url": "https://chatgpt.com/c/zz", "message_id": "m1"}
            out, code = run("dispatch")
            assert out["outcome"] == "SENT" and out["send_unconfirmed"] and code == 0, out
            did = out["dispatch_id"]
            seen_calls = []
            real_fake = bridge

            def spy(argv, cwd_, timeout_):
                seen_calls.append(list(argv))
                if argv[0] == "read" and "--topic" in argv:
                    return {"status": "error", "error": "topic 未綁定：" + argv[argv.index("--topic") + 1] + "，請用 --new 或 --conv"}
                return real_fake(argv, cwd_, timeout_)

            bridge = spy
            try:
                rd("r130", did)
                out, code = col(did)
            finally:
                bridge = real_fake
            assert out["outcome"] == "COMPLETE", out
            assert load_state(cwd, did)["topic_unbound"] and any(c[0] == "read" and "--conv" in c for c in seen_calls), seen_calls
            assert any(c[0] == "done" and "--conv" in c and "--topic" not in c for c in seen_calls), "ack 也要改用 --conv"
            assert any(c[0] == "read" and "--baseline-id" in c and c[c.index("--baseline-id") + 1] == "m1" for c in seen_calls), "M-1 首讀要帶 baseline"
            # 3o status：未收的派發列為 open，收尾前用它確認沒有已派未收的第三席
            did_open = started()
            out, _ = run("status")
            assert did_open in out["open"] and did4 not in out["open"], (did_open, did4)
    finally:
        bridge, ensure_pushed, make_check_ref = saved
    # 4 找不到橋接 → 不可用，不丟例外
    old = os.environ.get("SLE_GPT_BRIDGE")
    os.environ["SLE_GPT_BRIDGE"] = str(Path(__file__).with_name("no_such_bridge.py"))
    try:
        assert _bridge_run(["read"], ".", 5)["error"] == "bridge_not_found", "4"
        assert cmd_probe(argparse.Namespace())[0]["ready"] is False, "4b probe 要回 ready=false"
    finally:
        if old is None:
            os.environ.pop("SLE_GPT_BRIDGE", None)
        else:
            os.environ["SLE_GPT_BRIDGE"] = old
    # 4c 逾時要真的生效：橋接留下握著 stdout 的孫行程時，不能被它卡住（Windows 的 communicate 會一直等）
    with tempfile.TemporaryDirectory() as btd:
        fb = Path(btd) / "gpt_consult.py"
        fb.write_text("import subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', 'import time; time.sleep(40)'])\ntime.sleep(40)\n", encoding="utf-8")
        os.environ["SLE_GPT_BRIDGE"] = str(fb)
        t0_ = time.time()
        try:
            res_ = _bridge_run(["read"], btd, 2)
        finally:
            os.environ.pop("SLE_GPT_BRIDGE", None)
        assert res_["error"] == "bridge_timeout" and time.time() - t0_ < 25, f"4c 逾時沒生效：{res_} {time.time() - t0_:.1f}s"
    try:  # 4d argparse 的參數錯誤要是 JSON＋exit 4
        parser().parse_args(["collect"])
        raise AssertionError("4d 缺參數應退出")
    except SystemExit as ex_:
        assert ex_.code == 4, f"4d exit {ex_.code}"
    # 5 擴充性：虛構新席位只加登記表一行＋一支 fakeseat_seat.py，經共同入口 web_seat.py 走完派發→收回→log→下游認得，
    #   不改任何技能或使用端（複製 scripts 到暫存、不碰正本）
    with tempfile.TemporaryDirectory() as ptd:
        dst = Path(ptd) / "scripts"
        shutil.copytree(Path(__file__).parent, dst, ignore=shutil.ignore_patterns("__pycache__"))
        reg = dst / "council_shared.py"
        raw = reg.read_bytes()
        assert b'WEB_SEATS = ("chatgpt",)' in raw, "5 登記表格式變了，這項測試要跟著改"
        reg.write_bytes(raw.replace(b'WEB_SEATS = ("chatgpt",)', b'WEB_SEATS = ("chatgpt", "fakeseat")'))
        (dst / "fakeseat_seat.py").write_text(
            "import json, sys, pathlib, datetime\n"
            "cmd = sys.argv[1]\n"
            "if cmd == 'probe':\n    print(json.dumps({'outcome': 'PROBE', 'seat': 'fakeseat', 'ready': True}))\n"
            "elif cmd == 'dispatch':\n    print(json.dumps({'outcome': 'SENT', 'dispatch_id': 'fake-0001'}))\n"
            "elif cmd == 'collect':\n"
            "    cwd = pathlib.Path(sys.argv[sys.argv.index('--cwd') + 1]) / '.rsx' / 'run' / 'council'\n"
            "    cwd.mkdir(parents=True, exist_ok=True)\n"
            "    ts = datetime.datetime.now(datetime.timezone.utc).isoformat()\n"
            "    (cwd / 'log.fakeseat.jsonl').write_text(json.dumps({'ts': ts, 'arm': 'fakeseat', 'status': 'ok', 'command': 'review', 'elapsed_s': 1}) + '\\n', encoding='utf-8')\n"
            "    print(json.dumps({'outcome': 'COMPLETE'}))\n", encoding="utf-8")
        pe = {**os.environ, "PYTHONIOENCODING": "utf-8"}

        def sub(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, *args], capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=120, env=pe)

        probe = ("import sys;sys.path.insert(0, sys.argv[1]);import council, wait_council, council_stats, check_goal_ledger as g;"
                 "print(sorted(set(council._MERGE_ARMS) & set(wait_council.ARMS) & set(g.ARMS) & set(council_stats.ARMS)))")
        res = sub("-c", probe, str(dst))
        assert "fakeseat" in res.stdout and "chatgpt" in res.stdout, f"5 新席位未被四個使用端同時認得：{res.stdout}{res.stderr[-300:]}"
        lst = json.loads(sub(str(dst / "web_seat.py"), "list").stdout)
        assert {x["seat"]: x["ready"] for x in lst["seats"]}.get("fakeseat") is True, f"5 web_seat list：{lst}"
        assert json.loads(sub(str(dst / "web_seat.py"), "fakeseat", "dispatch").stdout)["outcome"] == "SENT", "5 經共同入口派發"
        wd = Path(ptd) / "proj"
        assert json.loads(sub(str(dst / "web_seat.py"), "fakeseat", "collect", "--cwd", str(wd)).stdout)["outcome"] == "COMPLETE", "5 收回"
        assert sub(str(dst / "web_seat.py"), "nope", "dispatch").returncode == 4, "5 未登記的席位要拒絕（呼叫端錯，exit 4）"
        (dst / "fakeseat_seat.py").write_text("import sys\nif sys.argv[1] == 'probe':\n    raise SystemExit('boom')\n", encoding="utf-8")
        lst2 = json.loads(sub(str(dst / "web_seat.py"), "list").stdout)
        assert {x["seat"]: x["ready"] for x in lst2["seats"]}.get("fakeseat") is False and len(lst2["seats"]) == 2, f"5 一席壞掉不能拖垮 list：{lst2}"
        tail = ("import sys;sys.path.insert(0, sys.argv[1]);from pathlib import Path;from datetime import *;import council, wait_council;"
                "council._merge_log(Path(sys.argv[2]));"
                "m,_=wait_council.scan(Path(sys.argv[2]), datetime.now(timezone.utc)-timedelta(minutes=5), 'review', ('fakeseat',), '');"
                "print(sorted(m))")
        res = sub("-c", tail, str(dst), str(wd))
        assert "fakeseat" in res.stdout.splitlines()[-1], f"5 下游（merge-log、wait_council）要認得它的結果列：{res.stdout}{res.stderr[-300:]}"
    print("chatgpt_seat self-check: ALL PASS")
    return 0


# ---------- CLI ----------


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # 參數錯誤是呼叫端的錯：JSON＋exit 4（argparse 預設的 exit 2 會和 HUMAN_INPUT 撞碼）
        sys.stdout.reconfigure(encoding="utf-8")
        print(json.dumps({"outcome": "ERROR", "error": f"參數錯誤：{message}"}, ensure_ascii=False))
        sys.exit(4)


def parser() -> argparse.ArgumentParser:
    ap = _Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--self-check", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    d = sub.add_parser("dispatch")
    d.add_argument("--cwd", required=True)
    d.add_argument("--repo-dir", help="被審 repo 的本機目錄（驗 SHA 已推送、橋接的工作目錄）；預設 --cwd")
    d.add_argument("--sle-repo-dir", help="契約倉庫（--sle-repo）的本機目錄，用來驗 --sle-sha 已推送；與被審 repo 同一個時不用給")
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
    d.add_argument("--phase", choices=["independent"], default="independent")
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
    c.add_argument("--retry", action="store_true", help="橋接暫時性故障（unavailable）後重新嘗試收回")
    c.add_argument("--replay", action="store_true", help="結論已落地但上次沒送到你手上（輸出前被中斷）：重播")
    c.add_argument("--give-up", action="store_true", help="不再等：把這次派發終結成 INCOMPLETE（走降級）")
    s = sub.add_parser("supplement")
    s.add_argument("--cwd", required=True)
    s.add_argument("--dispatch-id", required=True)
    s.add_argument("--evidence-file", required=True)
    s.add_argument("--phase", choices=["independent", "cross_review"])
    s.add_argument("--inventory-file")
    s.add_argument("--inventory-inline", action="store_true")
    s.add_argument("--attach", nargs="*")
    s.add_argument("--ack-human", action="store_true", help="已讀過使用者在網頁的插話，補證時一併標記處理")
    s.add_argument("--resend", action="store_true", help="上次補證在送出途中被中斷、確定沒送達時，退回該轉移重送")
    s.add_argument("--timeout-min", type=int)
    st_ = sub.add_parser("status")
    st_.add_argument("--cwd", required=True)
    sub.add_parser("probe")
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
        out, code = {"dispatch": cmd_dispatch, "collect": cmd_collect, "supplement": cmd_supplement,
                     "status": cmd_status, "probe": cmd_probe}[a.cmd](a)
    except (SeatEnvError, OSError, ValueError, AttributeError, KeyError, TypeError) as exc:  # ValueError 含 state 損毀的 JSONDecodeError；形狀不對的 state 也算環境故障
        out, code = {"outcome": "ENV_ERROR", "error": f"{type(exc).__name__}: {exc}"[:300]}, 3  # 環境故障：照席位不可用處理（降級）
    except SeatError as exc:
        out, code = {"outcome": "ERROR", "error": str(exc)}, 4  # 呼叫端參數／前置條件錯誤，不是席位故障：不降級、修了重跑
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(_clean(out), ensure_ascii=False))  # 最後一道：任何輸出都不能因孤立 surrogate 編碼失敗
    return code


if __name__ == "__main__":
    sys.exit(main())
