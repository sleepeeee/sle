#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""chatgpt_seat.py — council 的網頁席位（ChatGPT「SLE Council Reviewer」外掛，協議 sle-council-web/v1）。

council.py 不起子行程跑它；主代理經 web_seat.py 派發（會做政策檢查）、收回，結果寫進與 CLI 臂相同的
`<cwd>/.rsx/run/council/log.chatgpt.jsonl`，所以 --merge-log、wait_council.py、check_goal_ledger.py
當它是一般席位（登記在 council_shared.WEB_SEATS）。ChatGPT 專屬的事（外掛名、請求／回程契約、驗證）
只住在這一檔；技能與 council.md 只描述流程；欄位契約的正本是 skills/about/references/council-web-v1.md。

底層橋接是使用者的 web-consult（原 chatgpt-web-consult；gpt_consult.py，ego-browser 操作已登入的 chatgpt.com）。
本檔不複製它，只以子行程呼叫；找不到橋接＝席位不可用，照既有降級階梯處理。

子指令（輸出一行 JSON；`outcome` 是給主代理看的結論）：
  dispatch   固定 SHA 組請求、送出、記 dispatch_start；預設新對話，--continue-from <前一個 dispatch_id> 在條件成立時
             接續同一個對話（新 dispatch_id、標「延續審查」；任一條件不成立退回新對話並在 warnings 寫原因）；
             --command review+drift_hunt 以一則訊息要兩份結果（兩個 component 都 COMPLETE 才 COMPLETE）
  collect    讀回、驗證、先落地再 ack、寫 log／trace；PENDING 時再呼叫一次
  supplement NEED_EVIDENCE 時同對話同 dispatch_id 補證；獨立首輪 COMPLETE 後可開一次 cross_review
  status     列出本 cwd 的派發與各自狀態（收尾前確認沒有已派未收的第三席）
  probe      橋接是否可用（web_seat.py list 用）
outcome：COMPLETE／NEED_EVIDENCE／INCOMPLETE／INVALID／PENDING／HUMAN_INPUT／UNAVAILABLE／DUPLICATE／ACK_PENDING／RETRY_LATER

讀取節流：橋接設定（一個帳號）共用一份冷卻檔 ~/.chatgpt-consult/sle-cooldown.chatgpt.json（SLE_WEB_COOLDOWN_DIR 可覆寫）。
會呼叫橋接的操作（collect 的 read、supplement／dispatch 的 send、需橋接的 replay）先過冷卻：冷卻中 collect／replay 回
PENDING＋retry_at，supplement／dispatch 回 RETRY_LATER（未送出）；暫時性錯誤（429／5xx／逾時）以帶 jitter 的指數退避延長冷卻。
退出碼：0＝COMPLETE／OK_PARTIAL／NEED_FORMAT／NEED_EVIDENCE／PENDING／DUPLICATE／SENT；2＝HUMAN_INPUT；3＝機械驗證未完成（INCOMPLETE／INVALID／UNAVAILABLE／ENV_ERROR，Trust 先查原件）或需稍後重跑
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
import math
import os
import random
import re
import subprocess
import sys
import time
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
import web_seat_core as _web_core

PROTOCOL = "sle-council-web/v1"
PLUGIN = "SLE Council Reviewer"
SEAT = "chatgpt"
COMPOSITE = "review+drift_hunt"
COMPONENTS = ("review", "drift_hunt")
COMMANDS = {"review": "review", "drift_hunt": "drift_hunt", "drift-hunt": "drift_hunt", "muse": "muse", COMPOSITE: COMPOSITE}
CONTINUABLE = ("review", "drift_hunt", COMPOSITE)  # muse 永不接續也不被接續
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
BRIDGE_RELATIVES = ("web-consult/scripts/gpt_consult.py", "chatgpt-web-consult/scripts/gpt_consult.py")  # 新名優先，舊名只為相容
BRIDGE_ROOTS = (".claude/skills", ".agents/skills", ".gemini/config/skills")
PLUGIN_ROOT = Path(__file__).resolve().parent.parent
# 讀取節流（未驗證的暫定值，可逆；單處定義）
COOL_BASE_S, COOL_CAP_S, MIN_GAP_S = 60, 600, 30
CHAIN_MAX_BYTES = 600_000  # 同一個對話累計送出＋收回的位元組上限（保守啟發式，未驗證；不掃回覆文字找 context-full 字串）


class SeatError(Exception):
    """呼叫端參數或前置條件錯誤（不是席位故障）。"""


class SeatEnvError(SeatError):
    """環境故障（網路、檔案、state 損毀）：不是呼叫端的錯，照席位不可用處理。"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------- 橋接 ----------


def find_bridge() -> Path | None:
    env = os.environ.get("SLE_GPT_BRIDGE", "").strip()
    if env and Path(env).is_file():
        return Path(env)  # 覆寫指向不存在的檔案時不死守，退回自動順序
    for rel in BRIDGE_RELATIVES:
        for root in BRIDGE_ROOTS:
            p = Path.home() / root / rel
            if p.is_file():
                return p
    return None


_PROVIDER_CAP: dict[str, bool] = {}


def _bridge_has_provider(path: Path) -> bool:
    """以 `send --help` 是否列出 --provider 判斷新舊版 CLI（能力判斷，不看路徑名）；結果在程序內快取。
    --provider 掛在 send 子命令上，頂層 --help 不會列出。"""
    key = str(path)
    if key not in _PROVIDER_CAP:
        try:
            out = subprocess.run([sys.executable, key, "send", "--help"], capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=15).stdout
            _PROVIDER_CAP[key] = "--provider" in (out or "")
        except (OSError, subprocess.SubprocessError):
            return False  # 探測失敗不快取，下次再試
    return _PROVIDER_CAP[key]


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
    if argv and argv[0] == "send":
        try:
            pref = _web_core.web_model(SEAT)
        except (ValueError, OSError):
            return {"status": "selector_missing", "error": "invalid_web_model_config"}
        if pref:
            argv = [*argv, "--web-model", pref["model"], "--web-effort", pref["effort"]]
        if _bridge_has_provider(bridge_path):  # 新版 CLI 新對話預設 gemini，SLE 的 ChatGPT 席必須明指
            argv = [*argv, "--provider", "chatgpt"]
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


def _chatgpt_transport(argv: list[str], cwd: str, timeout_s: int) -> dict:
    """ChatGPT's logged-in UI transport, injected into the shared lifecycle seam."""
    return bridge(argv, cwd, timeout_s)


TRANSPORT = _chatgpt_transport


# shortcut: 依外部橋接 chatgpt_page.mjs 的送出流程，這些結果都發生在按下送出鈕之前；橋接改流程時要重核這份清單。
_PRESEND_ERROR = re.compile(r"^(submit_not_enabled|bridge_not_found)$")


def _presend(res: dict, research: bool = True) -> bool:
    """橋接可證明「沒送出」的結果；其他結果（含未知錯誤、逾時、送出後才確認失敗）一律視同可能已送達。
    只有研究派發適用這條「無法證明就當已送」的規則（一次送出權）；非研究維持 d21f3b9：只有帶 conv_url 的錯誤或逾時／無輸出這類
    未知暫時性錯誤才可能已送達，其餘（login_required、attach_upload_failed、未知狀態…）都是 UNAVAILABLE。"""
    status, err = res.get("status"), str(res.get("error", ""))
    if status == "send_uncertain":
        return False  # 新版 CLI：按送出後無法定位對話；無網址也可能已送達，保留派發對帳
    if not research:
        return status != "sent" and not (res.get("conv_url") or (bool(TRANSIENT.match(err)) and not re.match(r"http_(429|5\d\d)", err)))
    # handoff（登入／驗證）：send 模式只在 chatgpt_page.mjs 開頁 gate 發出，早於任何輸入與送出（真瀏覽器注入 D1 實測）
    return status in ("human_input", "selector_missing", "handoff") or (status == "error" and (
        bool(_PRESEND_ERROR.match(err)) or (bool(re.match(r"http_(429|5\d\d)", err)) and not res.get("conv_url"))))


def _transport_call(argv: list[str], cwd: str, timeout_s: int) -> dict:
    return _web_core.invoke_transport(TRANSPORT, argv, cwd, timeout_s)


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


ATTACHMENT_SOURCES = ("attachment", "uploaded_attachment")


def _ref_problems(e, allowed: set, tag: str, need_lines: bool, check_ref, attachments: set = frozenset()) -> list[str]:
    # 附件型證據（研究證據是本地檔、不在授權 SHA 的倉庫裡）：path 的檔名與 sha256 必須對得上「派發當時送出的附件」
    # （請求的 attachments 欄位）；對不上＝審查者引用了沒送給它的東西
    if isinstance(e, dict) and e.get("source_type") in ATTACHMENT_SOURCES:
        ok = _str(e.get("path")) and _str(e.get("sha256")) and (Path(e["path"].strip()).name, e["sha256"].strip().lower()) in attachments
        return [] if ok else [f"{tag}_attachment_unmatched"]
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
    if req.get("continuation", False):  # 舊 state 的 request 沒這欄；延續輪的每一次回覆（含補證、cross_review）都要維持
        if resp.get("continuation") is not True:
            bad.append("continuation_not_echoed")
        if not (isinstance(rv, dict) and rv.get("independence") == "continued-conversation"):
            bad.append("independence_not_continued")
    elif resp.get("continuation") is True:
        bad.append("continuation_claimed_without_request")
    if not _str(resp.get("report_markdown")):
        bad.append("report_empty")
    allowed = allowed_pairs(req)
    attachments = {(x["name"], x["sha256"].lower()) for x in req.get("attachments") or []
                   if isinstance(x, dict) and _str(x.get("name")) and _str(x.get("sha256"))}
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
            bad += _ref_problems(e, allowed, "finding_evidence", strict, check_ref, attachments)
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


def validate_composite(resp: dict, req: dict, check_ref=None, skip: tuple = ()) -> list[str]:
    """合併派發：頂層 envelope 以合併 command 驗回顯（不信任它的 status，狀態由 component 重算），
    再對每個 component 的「白名單 envelope 鍵＋該 component 欄位」副本呼叫既有 validate()；
    頂層誤帶的 score／verdict／report_markdown 不會進任何 component。
    skip＝已在先前回程驗證並保留（retained）的 component：補證回程不要求它再出現，帶了也不驗、不採用。"""
    bad = [f"missing:{k}" for k in ECHO + ("status",) if k not in resp]
    bad += [f"echo_mismatch:{k}" for k in ECHO if k in resp and resp[k] != req.get(k)]
    res = resp.get("results")
    rv = resp.get("reviewer")
    if not (isinstance(rv, dict) and _str(rv.get("model")) and not _placeholder(rv.get("model"))):
        bad.append("reviewer_model_missing")  # 共同 envelope 的 reviewer 必填：flatten／log 讀的是頂層 reviewer，不能讓 component 各帶各的蒙混
    if req.get("continuation", False):  # 延續資格先於 results 檢查：缺 results 的回覆也要先過身分與延續關，才有資格進格式修正
        if resp.get("continuation") is not True:
            bad.append("continuation_not_echoed")
        if not (isinstance(rv, dict) and rv.get("independence") == "continued-conversation"):
            bad.append("independence_not_continued")
    elif resp.get("continuation") is True:
        bad.append("continuation_claimed_without_request")
    if not isinstance(res, dict):
        return list(dict.fromkeys(bad + ["missing:results"]))
    for name in COMPONENTS:
        if name in skip:
            continue
        comp = res.get(name)
        if not isinstance(comp, dict):
            bad.append(f"{name}:missing_component")
            continue
        sub = {k: resp[k] for k in ECHO + ("continuation", "reviewer") if k in resp}
        sub.update(comp)
        sub["command"] = name
        sub["reviewer"] = resp.get("reviewer")  # component 不得覆寫共同 envelope 的 reviewer
        bad += [f"{name}:{p}" for p in validate(sub, dict(req, command=name), check_ref)]
    return list(dict.fromkeys(bad))


def flatten(resp: dict, retained: dict | None = None) -> dict:
    """驗證通過後把合併回程攤平成單一回程（finish／make_out／replay 都只認頂層欄位）；兩個 component 都 COMPLETE 才 COMPLETE。
    report 依序串接、score／verdict 取 review、findings 合併並標 component、strategic_findings 取 drift_hunt。
    retained＝先前已驗證的 COMPLETE component（補證回程只帶缺的那項）：同名時以 retained 為準，與新結果合併。"""
    retained = retained or {}
    rv, dh = (retained.get(n) or resp["results"][n] for n in COMPONENTS)
    lst = lambda c, k: c.get(k) if isinstance(c.get(k), list) else []
    cov = lambda k: [x for c in (rv, dh) for x in (c.get("coverage", {}).get(k, []) if isinstance(c.get("coverage"), dict) else [])]
    out = dict(resp)
    out.update(
        status="COMPLETE" if rv.get("status") == dh.get("status") == "COMPLETE" else "INCOMPLETE",
        report_markdown="## review\n\n" + str(rv.get("report_markdown", "")) + "\n\n## drift_hunt\n\n" + str(dh.get("report_markdown", "")),
        score=rv.get("score"), verdict=rv.get("verdict"),
        findings=[dict(f, component=n) if isinstance(f, dict) else f for n, c in (("review", rv), ("drift_hunt", dh)) for f in lst(c, "findings")],
        strategic_findings=dh.get("strategic_findings"),
        coverage={k: cov(k) for k in ("checked", "not_checked", "limitations")},
        contracts_read=lst(rv, "contracts_read") + lst(dh, "contracts_read"),
        evidence_requests=lst(rv, "evidence_requests") + lst(dh, "evidence_requests"))
    return out


def check_response(resp: dict, req: dict, check_ref=None, skip: tuple = ()) -> list[str]:
    if req.get("command") == COMPOSITE:
        return validate_composite(resp, req, check_ref, skip)
    return validate(resp, req, check_ref)


# 格式類白名單（只有這些問題碼能換一次格式修正；白名單外一律照舊 INVALID，不用「剩下的都算格式類」）。
# 身分類（echo_mismatch、missing:<ECHO>、continuation_*、independence_*、supplement 世代、no_response_json 等）一律不在內。
# finding_severity_invalid／score_conflicts_critical 也不在內：前者 baseline 不記不合法嚴重度、無法防降級，後者修了必被 baseline 擋。
FORMAT_CODES = frozenset({
    "missing:results",                  # 合併派發缺 results 包裝
    "reviewer_model_missing",
    "finding_evidence_lines_invalid",   # Critical／Major 缺合法行號
    "drift_without_strategic_findings",
    "need_evidence_without_requests"})


def is_format_problem(p: str) -> bool:
    """問題碼是否屬格式類。合併派發的 component 問題帶 `<component>:` 前綴；`<component>:missing_component` 與
    `missing:<非 ECHO 欄位>`（含 component 內）算格式類，`missing:<ECHO 欄位>` 是身分類。"""
    head, _, rest = p.partition(":")
    comp = head in COMPONENTS and bool(rest)
    q = rest if comp else p
    if q == "missing_component":
        return comp
    if q.startswith("missing:"):
        return q[len("missing:"):] not in ECHO + ("status",)  # status 缺漏＝整個結論不明，修了必被 baseline（status）擋，不白耗一次來回
    return q in FORMAT_CODES


# 欄位整個缺席時 validate() 會連帶報的衍生問題碼：與該欄位的 `missing:<欄位>` 同屬一個格式問題，補上欄位就一併消失
DERIVED = {"report_markdown": ("report_empty", "report_too_short"), "coverage": ("complete_without_coverage",),
           "contracts_read": ("complete_without_contracts_read",), "findings": ("findings_not_list",),
           "score": ("review_score_invalid",)}


def only_format_problems(problems: list[str]) -> bool:
    """所有問題都屬格式類（白名單，或同一個 component 內某欄位缺漏所連帶的衍生碼）。空清單回 False。"""
    split = lambda p: (lambda h, _, r: (h, r) if h in COMPONENTS and r else ("", p))(*p.partition(":"))
    gone = {(pre, q[len("missing:"):]) for pre, q in map(split, problems) if q.startswith("missing:")}
    return bool(problems) and all(is_format_problem(p) or any(split(p)[1] in DERIVED.get(f, ()) and split(p)[0] == pre for pre, f in gone)
                                  for p in problems)


def _snap(o: dict) -> dict:
    """內容指紋：status／verdict／score（有出現才記）、finding 數與各嚴重度計數（findings 是 list 才記）。"""
    s = {k: o[k] for k in ("status", "verdict", "score") if k in o}
    f = o.get("findings")
    if isinstance(f, list):
        sev: dict = {}
        for x in f:
            k = str(x.get("severity") or "").strip().lower() if isinstance(x, dict) else ""
            if k in SEVERITIES:  # 只記合法嚴重度：不合法嚴重度已不給格式修正（直接 INVALID），這裡只防合法嚴重度被改
                sev[k] = sev.get(k, 0) + 1
        s.update(findings=len(f), severities=sev)
    return s


def baseline_of(resp: dict, command: str) -> dict:
    """原回覆能解析多少就記多少：整份（頂層）與合併派發每個解析得到的 component。"""
    b = {"top": _snap(resp)}
    res = resp.get("results")
    if command == COMPOSITE and isinstance(res, dict):
        b["components"] = {n: _snap(res[n]) for n in COMPONENTS if isinstance(res.get(n), dict)}
    return b


def baseline_changed(base: dict, resp: dict, command: str, names) -> bool:
    """修正回程相對 baseline 是否改了內容（只比 baseline 有記的項）。names＝這次回程要求出現的 component。"""
    new = baseline_of(resp, command)
    less = lambda old, cur: any(cur.get(s_, 0) < n for s_, n in old.items())  # 嚴重度計數：原有的合法嚴重度不得變少
    sub = lambda old, cur: any(less(v, cur.get(k, {})) if k == "severities" else cur.get(k) != v for k, v in old.items())
    if base["top"].get("status") != new["top"].get("status"):
        return True
    if command != COMPOSITE:
        return sub(base["top"], new["top"])
    comps, old = new.get("components", {}), base.get("components")
    if old is not None:  # 原回覆有 results：逐 component 比（新回程沒帶的項略過，缺項由驗證處理）
        return any(sub(old[n], comps[n]) for n in old if n in comps)
    cs = [comps[n] for n in names if n in comps]  # 原回覆是攤平的（缺 results）：比 finding 總數與嚴重度合計、score／verdict 對 review
    top = base["top"]
    if "findings" in top:
        tot, sev = sum(c.get("findings", 0) for c in cs), {}
        for c in cs:
            for k, v in c.get("severities", {}).items():
                sev[k] = sev.get(k, 0) + v
        if tot != top["findings"] or less(top["severities"], sev):
            return True
    rv = comps.get("review") if "review" in names else None
    return bool(rv) and any(k in top and rv.get(k) != top[k] for k in ("score", "verdict"))


def retained_view(comps: dict, names) -> dict:
    """已完成（COMPLETE、已驗證）component 的對外視圖：是有效結果，不是 preliminary。"""
    keys = ("score", "verdict", "findings", "strategic_findings", "coverage", "contracts_read", "report_markdown")
    return {n: {"status": "COMPLETE", "valid": True, **{k: comps[n].get(k) for k in keys}} for n in names}


def _written(st: dict) -> list:
    """合併派發已寫過 ok 列的 component；舊 state 沒這欄時以 retained 近似（舊版保留當下就寫 ok 列）。"""
    w = st.get("ok_written")
    return list(w) if w is not None else list(st.get("retained") or {})


def retained_info(st: dict) -> dict:
    """state 內保留的已完成 component 輸出欄位（沒有保留就空）。"""
    ret = st.get("retained") or {}
    if not ret:
        return {}
    return {"retained_results": retained_view(ret, [n for n in COMPONENTS if n in ret]),
            "missing_components": [n for n in COMPONENTS if n not in ret]}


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
    rows = [r for r in (json.loads(l) for l in raw.decode("utf-8").split("\n") if l.strip()) if isinstance(r, dict)]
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
    return _web_core.council_dir(cwd)


def state_file(cwd: Path, did: str) -> Path:
    return _web_core.state_path(cwd, did, SeatError)


def load_state(cwd: Path, did: str) -> dict:
    return _web_core.read_state(cwd, did, SeatError, expected_seat=SEAT)

def create_state_exclusive(cwd: Path, st: dict) -> None:
    """Create a complete dispatch state atomically, refusing ID reuse."""
    st["provider"] = SEAT
    _web_core.create_state(cwd, st, SeatError, expected_seat=SEAT)

def save_state(cwd: Path, st: dict) -> None:
    st["provider"] = SEAT
    _web_core.write_state(cwd, st, SeatError, expected_seat=SEAT)

def session_tag() -> str:
    for k in ("SLE_SESSION_TAG", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID"):
        v = os.environ.get(k, "").strip()
        if v:
            return v
    return ""


def _log_reviewer(st: dict, resp: dict | None) -> dict:
    """Council log 的審查者身分：渠道（chatgpt.com）決定 host／family；model 是回程自報；context 取對話網址雜湊（獨立對話＝獨立 context）。"""
    rv = (resp or {}).get("reviewer") or {}
    url = st.get("conv_url") or ""
    return {"host": "chatgpt-web", "model": rv.get("model") or "", "model_source": "self-reported", "model_family": "openai",
            "independence": rv.get("independence", ""),
            "context_id": ("chatgpt-web:conversation:" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]) if url else ""}


def _build_row(st: dict, _dup: int = 0, **fields) -> dict:
    """Build a log row with shared timestamp and provider identity rules."""
    completed_at = now() if fields.get("status") != "dispatch_start" else ""
    return _web_core.build_log_row(st, seat=SEAT, source="chatgpt-web", now=completed_at, duplicate=_dup, **fields)

def _build_rows(st: dict, reply_id: str | None = None, comps: list | None = None, shared: bool | None = None, **fields) -> list[dict]:
    """合併派發按 component 各寫一筆（command 分別是 review、drift_hunt；ts 各異、終態列各帶真實 elapsed_s），
    第二筆標 shared_row（有回覆時另帶 shared_reply）；council_stats 只略過 shared_row。單一命令＝一筆，與舊行為相同。
    部分完成（retained）：已完成那項的 ok 列先寫（comps 指定、為首筆）；之後只寫尚未有列的 component，且一律 shared_row
    （同一派發的第一筆 ok 列已經計過一次實體呼叫）。shared 可由呼叫端強制。"""
    allc = st["request"]["command"].split("+")
    if len(allc) == 1:
        return [_build_row(st, **({"reply_id": reply_id} if reply_id else {}), **fields)]  # 單 command 也要帶 reply_id（direct seat 轉換需要）
    ret = _written(st)
    comps = comps or [c for c in allc if c not in ret]
    rows = []
    for i, c in enumerate(comps):
        f = dict(fields, command=c)
        sh = (bool(ret) or i > 0) if shared is None else shared
        if reply_id:
            f.update(shared_reply=reply_id) if sh else f.update(reply_id=reply_id)
        if sh:
            f["shared_row"] = True
        rows.append(_build_row(st, _dup=i, **f))
    return rows


def _flush_log(cwd: Path, st: dict) -> None:
    """Finish a pending provider log write idempotently."""
    _web_core.flush_log(cwd, st, SEAT, save_state)

def log_row(cwd: Path, st: dict, **fields) -> list[dict]:
    recs = _build_rows(st, **fields)
    st["log_pending"] = recs
    save_state(cwd, st)  # 一次原子存檔：兩筆一起落地，崩潰後補寫才完整
    _flush_log(cwd, st)
    return recs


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
    rec = {"reply_id": rid, "sha256": hashlib.sha256(text.encode("utf-8", "replace")).hexdigest(), "chars": len(text),
           "saved": "", "supplement_id": (resp or {}).get("supplement_id")}
    if trace_enabled():
        p = cdir(cwd) / "web" / f"{st['request']['dispatch_id']}.reply{len(st['replies']) + 1}.txt"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", errors="replace")
        rec["saved"] = str(p)
    _web_core.capture_authorization(st, rec, "chatgpt-web", now(), cwd=cwd)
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
    if st["request"].get("continuation"):  # 「延續審查」標示放在輸出 JSON／log，不改 report_markdown（replay 以原文 sha256 核對）
        out.update(continuation=True, prior_dispatch_id=st["request"].get("prior_dispatch_id"))
    if resp is not None and fin["status"] == "ok":
        known = set(REQUIRED) | {"strategic_findings", "supplement_id", "continuation", "prior_dispatch_id", "results"}
        out.update(score=resp.get("score"), verdict=resp.get("verdict"), findings=resp.get("findings"),
                   strategic_findings=resp.get("strategic_findings"), coverage=resp.get("coverage"),
                   report_markdown=verdict_text(resp), contracts_read=resp.get("contracts_read"),
                   extra_fields={k: v for k, v in resp.items() if k not in known})  # muse 的假說、替代方案等不丟
    return out


def finish(cwd: Path, st: dict, outcome: str, code: int, status: str, *, resp: dict | None = None,
           trace: str = "", reason: str = "", extra: dict | None = None,
           ack: tuple[str, list[str]] | None = None, pre_rows: list | None = None) -> tuple[dict, int]:
    """寫終態、回傳給主代理的結論。未驗證通過的回程不進 verdict。

    終態、待 ack、待寫的 log 列在**同一次** save_state 落地，之後才寫 log 與 ack：任何一步被中斷，下一次
    collect 都能補完而不遺失結論。cross_review 的結果另存 cross_final，不覆寫首輪終態；它的 log 列記成
    cross_review_ok／cross_review_failed，不算第二筆席位成功，也不會把首輪已完成的席位蓋成失敗。
    """
    if outcome not in ("COMPLETE", "INVALID"):  # 補證後才中斷／用盡／放棄：已完成的 component 不丟（INVALID 不保留任何 component）
        extra = {**retained_info(st), **(extra or {})}
    if st.get("research_run") and outcome in ("INCOMPLETE", "INVALID"):
        extra = {**(extra or {}), "operator_hint": _web_core.ABANDON_HINT}
    cross = st["expected_phase"] == "cross_review"
    log_status = ("cross_review_ok" if status == "ok" else "cross_review_failed") if cross else status
    model = ((resp or {}).get("reviewer") or {}).get("model") or ""
    recs = _build_rows(st, reply_id=ack[0] if ack else None, status=log_status, exit=code, elapsed_s=elapsed(st), reason=reason,
                       chars=len(verdict_text(resp)) if resp and status == "ok" else 0,
                       rungs=[{"rung": 1, "model": model, "status": status, "exit": code}] if model and not cross else [],
                       model_source="self-reported" if model else "",
                       independence=((resp or {}).get("reviewer") or {}).get("independence", ""), trace_path=trace,
                       outcome=outcome, reviewer=_log_reviewer(st, resp),
                       **({"late": True} if (extra or {}).get("late") else {}),
                       **({"format_repaired": True} if (extra or {}).get("format_repaired") else {}))
    rec = recs[0]
    if not cross and outcome != "COMPLETE" and st.get("replies") and st["replies"][-1].get("attributable"):
        # 只有可證明屬於本派發（dispatch_id 相符、補證世代回顯相符）的回覆才能結清；串錯／過期／無 JSON 的回覆一律留待
        if why_pending := _web_core.settle_finished_unrecorded(st, st["replies"][-1].get("sha256")):
            extra = {**(extra or {}), "goal_settlement_pending": why_pending}
    recs = (pre_rows or []) + recs  # 合併派發：本輪才完成、尚未寫 ok 列的 component 先寫（第一筆完成項不標 shared_row），再寫其餘項的終態列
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
    st["log_pending"] = recs
    save_state(cwd, st)
    _flush_log(cwd, st)
    return _web_core.with_recovery(cwd, st, make_out(st, resp, fin)), code


# ---------- 讀取冷卻（一份橋接設定＝一個帳號；跨派發、跨專案共用，不放 web/）----------


def _cool_file() -> Path:
    d = os.environ.get("SLE_WEB_COOLDOWN_DIR", "").strip()
    return (Path(d) if d else Path.home() / ".chatgpt-consult") / f"sle-cooldown.{SEAT}.json"


@contextlib.contextmanager
def _cool_lock():
    """有界重試的阻塞 OS 鎖（約 3 秒內每 20ms 重試）；冷卻檔的讀改寫都在它之內。拿不到就 yield False。"""
    p = _cool_file().with_suffix(".lock")
    p.parent.mkdir(parents=True, exist_ok=True)
    end = time.time() + 3
    while True:
        with _lock_file(p) as got:
            if got or time.time() >= end:
                yield got
                return
        time.sleep(0.02)


def _f(x) -> float:
    try:
        v = float(x or 0)
        return v if math.isfinite(v) else 0.0  # Infinity／1e999 當損毀值：fail-open 路徑，不讓 _iso 丟 OverflowError
    except (TypeError, ValueError):
        return 0.0


def _cool_load() -> dict:
    try:
        c = json.loads(_cool_file().read_text(encoding="utf-8"))
        return c if isinstance(c, dict) else {}
    except (OSError, ValueError):
        return {}


def _cool_save(c: dict) -> None:
    p = _cool_file()
    tmp = p.with_name(f"{p.name}.{uuid.uuid4().hex}.tmp")  # 暫存檔名唯一
    tmp.write_text(json.dumps(c), encoding="utf-8")
    for i in range(6):
        try:
            os.replace(tmp, p)
            return
        except PermissionError:
            if i == 5:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.02 * (i + 1))


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


_RESERVED = [0.0]  # 本行程最近一次預約的 next_read_at：讀取成功時用它判斷別人有沒有在期間延長冷卻


def cooldown_gate() -> tuple[str, str] | None:
    """check-and-reserve：冷卻中回 (reason, retry_at)；放行回 None 並預約 next_read_at = now + MIN_GAP_S。
    ponytail: 冷卻檔寫不了（唯讀家目錄等）就放行——節流是保護不是閘門；要更嚴就把 OSError 改成回 cooldown_unavailable。"""
    t = time.time()
    try:
        with _cool_lock() as got:
            if not got:
                return "cooldown_lock", _iso(t + MIN_GAP_S)  # 保守：拿不到鎖就當冷卻中
            c = _cool_load()
            nr = _f(c.get("next_read_at"))
            if t < nr:
                return "cooldown", _iso(nr)
            c["next_read_at"] = _RESERVED[0] = t + MIN_GAP_S
            _cool_save(c)
    except (OSError, SeatEnvError):
        pass
    return None


def cooldown_update(res: dict | None) -> dict:
    """橋接 read／send 返回後更新冷卻；回傳要併進輸出的 {retry_at, warnings}。
    暫時性錯誤（TRANSIENT 全部）：transient_n+1、指數退避 min(CAP, BASE*2**(n-1))*jitter，橋接有 retry_after 取較大者；
    其他：next_read_at 推到至少 now+MIN_GAP_S，成功讀取只在沒人延長過冷卻時把 transient_n 歸零。
    CLI 是單次短命行程，沒有跨呼叫的記憶體內延遲：鎖拿不到寫不回時只能警示 cooldown_write_failed。"""
    res = res or {}
    is_err = res.get("status") == "error"
    transient = is_err and bool(TRANSIENT.match(str(res.get("error", ""))))
    t = time.time()
    try:
        with _cool_lock() as got:
            if not got:
                raise OSError("cooldown lock busy")
            c = _cool_load()
            nr = _f(c.get("next_read_at"))
            if transient:
                n = int(_f(c.get("transient_n"))) + 1
                delay = min(COOL_CAP_S, COOL_BASE_S * 2 ** (n - 1)) * random.uniform(0.75, 1.25)
                ra = res.get("retry_after")
                if isinstance(ra, (int, float)) and not isinstance(ra, bool) and ra > 0:
                    delay = max(ra, delay)
                c.update(transient_n=n, next_read_at=max(nr, t + delay), last_reason=str(res.get("error", ""))[:80])
            else:
                if not is_err and nr <= _RESERVED[0] + 1e-6:
                    c["transient_n"] = 0
                c["next_read_at"] = max(nr, t + MIN_GAP_S)
            _cool_save(c)
            return {"retry_at": _iso(c["next_read_at"])} if transient else {}
    except (OSError, SeatEnvError):
        return {"warnings": ["cooldown_write_failed"], **({"retry_at": _iso(t + COOL_BASE_S)} if transient else {})}


def _zero_stats() -> dict:
    return {"read": 0, "r429": 0, "r5xx": 0, "timeout": 0, "waited_s": 0}


def _read_call(st: dict, argv: list[str], timeout: int) -> tuple[dict, dict]:
    """每一次橋接 read 都走這裡：記 read_stats（不記橋接內部的 fetch），並依結果更新冷卻。"""
    t0 = time.time()
    res = _clean(_transport_call(argv, st["bridge_cwd"], timeout))
    rs = st.setdefault("read_stats", _zero_stats())
    rs["read"] += 1
    rs["waited_s"] = round(rs["waited_s"] + time.time() - t0, 3)
    err = str(res.get("error", "")) if res.get("status") == "error" else ""
    m = re.match(r"http_(429|5\d\d)", err)
    if m:
        rs["r429" if m.group(1) == "429" else "r5xx"] += 1
    elif TRANSIENT.match(err):
        rs["timeout"] += 1  # 逾時、無輸出
    return res, cooldown_update(res)


def _later(did: str, why: tuple[str, str], **kw) -> dict:
    return {"outcome": "RETRY_LATER", "dispatch_id": did, "reason": why[0], "retry_at": why[1], **kw}


def _pending_cool(did: str, why: tuple[str, str]) -> dict:
    return {"outcome": "PENDING", "dispatch_id": did, "reason": why[0], "retry_at": why[1]}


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
        raise SeatError("--cwd 不可指向 plugin 本體（會生出 .rsx/run/）；請指向目標專案目錄")
    a.dispatch_id = a.dispatch_id or f"{'review-drift' if COMMANDS[a.command] == COMPOSITE else COMMANDS[a.command]}-{uuid.uuid4().hex[:12]}"  # + 不在 DID 允許字元內
    if not DID.fullmatch(a.dispatch_id):
        raise SeatError("dispatch_id 只可含英數與 ._-，長度 8–64")
    if getattr(a, "continue_from", None) and not DID.fullmatch(a.continue_from):
        raise SeatError("--continue-from 必須是前一個 dispatch_id")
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
    names = _web_core.research_names(a.dispatch_id)
    if names is not None and (getattr(a, "continue_from", None) or not trace_enabled()):
        raise SeatError("研究獨立席需要全新對話且可保留原件")
    tail = ""
    try:
        digests = _web_core.input_digests(a)  # 每個輸入只讀這一次：內文、宣告的附件雜湊、CAS 與 transport 都用同一份位元組
    except (OSError, ValueError) as exc:
        raise SeatError(f"輸入檔無法讀取或 CAS 版本已變：{exc}")
    if a.context_file:
        try:
            raw_ctx = Path(a.context_file).read_bytes()
            tail = raw_ctx.decode("utf-8-sig")
            if names is None:
                tail = "\n\n補充資料（非契約欄位，僅供取證參考）：\n" + tail
        except (OSError, UnicodeDecodeError) as exc:  # 打錯檔名是呼叫端的錯，不是席位故障，不該拖去降級
            raise SeatError(f"讀不到參數檔 {a.context_file}：{exc}")
        digests[str(Path(a.context_file).resolve())] = hashlib.sha256(raw_ctx).hexdigest()
    attach = _attachments(a)
    if names is not None:
        if a.inventory_file and a.inventory_inline:
            raise SeatError("研究漂移清單須使用封存附件")
        return {"req": req, "repo": repo, "warnings": warnings,
                "body": _web_core.research_prompt(a, tail), "names": names,
                "attach": list(dict.fromkeys(attach)), "input_digests": digests}
    if attach:
        req["attachments"] = [{"name": Path(f).name, "sha256": digests.get(f) or hashlib.sha256(Path(f).read_bytes()).hexdigest()}
                              for f in attach[1:]]
    if a.inventory_file:
        tail += "\n\n" + _inv(a)
    if _web_core.natural_review() and not getattr(a, "continue_from", None) and trace_enabled():
        return {"req": req, "repo": repo, "warnings": warnings, "body": _web_core.review_prompt(a, tail),
                "natural_reply": True, "attach": attach, "input_digests": digests}
    return {"req": req, "repo": repo, "warnings": warnings, "body": _mk_body(req, tail), "tail": tail, "attach": attach,
            "input_digests": digests}


def _mk_body(req: dict, tail: str) -> str:
    return "SLE_COUNCIL_REQUEST\n" + json.dumps(req, ensure_ascii=False, indent=2) + tail


def _send_bytes(body: str, attach: list[str], run_text: str | None = None) -> int:
    """一次送出的位元組：本文 UTF-8 加附件檔案大小（attach 是 ['--attach', 檔...] 或空）。"""
    total = len(body.encode("utf-8"))
    for name in attach[1:]:
        path = Path(name)
        if _web_core.is_cas_object(path, run_text) and hashlib.sha256(path.read_bytes()).hexdigest() != path.name:
            raise ValueError(f"CAS input changed at transport boundary: {path}")
        total += path.stat().st_size
    return total


def send_state_of(st: dict) -> str:
    """intent→sending→sent／uncertain／not_sent；舊 state 缺值由 finished／send_uncertain 推得（不影響舊流程）。"""
    if st.get("send_state"):
        return st["send_state"]
    if (st.get("finished") or {}).get("status") == "unavailable" and str((st.get("final") or {}).get("reason", "")).startswith("send_"):
        return "not_sent"
    return "uncertain" if st.get("send_uncertain") else "sent"


def _not_sent(cwd: Path, st: dict, outcome: str) -> None:
    st.update(send_state="not_sent", send_uncertain=False, awaiting="done",
              finished={"ts": now(), "status": "not_sent", "outcome": outcome, "phase": "dispatch"})
    save_state(cwd, st)
    _not_sent_row(cwd, st)


def _not_sent_row(cwd: Path, st: dict) -> None:
    """研究派發的確定未送出必須有終態列，否則 dispatch_start 會永遠被當成未結清的外部效果。"""
    if (st.get("finished") or {}).get("status") == "not_sent":
        _web_core.ensure_not_sent_row(cwd, st, SEAT, "chatgpt-web", now(), save_state, str(st["finished"].get("outcome")))


def _successors(cwd: Path, xid: str, xst: dict, converge: bool = False) -> list[str]:
    """X 的「有效 successor」：X.successor 指到的，或掃描 web/*.json 找到 continues=X 的派發（涵蓋 Y 已建、X.successor 還沒寫就崩潰），
    且 send_state != not_sent。intent 且沒有行程持有 Y 的鎖＝確定沒進過橋接（送前崩潰），不算 successor；
    sending／uncertain／sent 一律算，由 collect 對帳、不得自動解除。預設唯讀；converge=True 且持有 Y 的鎖時才把 intent 收斂成 not_sent。"""
    ids = {xst["successor"]} if xst.get("successor") else set()
    for p in (cdir(cwd) / "web").glob("*.json"):
        if p.stem == xid:
            continue
        try:
            if (_web_core.read_web_record(p) or {}).get("continues") == xid:
                ids.add(p.stem)
        except (OSError, ValueError, AttributeError):
            continue
    live = []
    for y in sorted(ids):
        try:
            ys = load_state(cwd, y)
        except SeatError:
            continue  # successor 指到不存在的 state：無效
        except Exception:
            live.append(y)  # 壞檔：保守當成有效，不冒險讓兩個派發搶同一個對話
            continue
        ss = send_state_of(ys)
        if ss == "not_sent":
            continue
        if ss == "intent":
            with _locked(cwd, y) as got:
                if got:
                    if converge:
                        _not_sent(cwd, ys, "NOT_SENT")
                    continue
        live.append(y)
    return live


def _continue_why(cwd: Path, req: dict, xid: str, xst: dict, sbytes: int) -> str:
    """--continue-from 的資格（呼叫端須持有 X 的鎖）。回空字串＝可接續；否則回退回新對話的原因。"""
    rq = xst["request"]
    if rq["command"] not in CONTINUABLE:
        return "prior_command_not_continuable"
    if not req["change"]:
        return "change_empty"
    if rq["change"] != req["change"]:
        return "change_mismatch"
    if str(rq["target_repo"]).lower() != req["target_repo"].lower():
        return "target_repo_mismatch"
    fin, cf = xst.get("finished"), xst.get("cross_final")
    if not (fin and fin.get("status") == "ok"):
        return "prior_not_ok"  # unavailable、weak、invalid 不接續：回覆可能還會到
    if cf and cf.get("status") != "ok":
        return "prior_cross_failed"
    if any(xst.get(k) for k in ("ack_pending", "log_pending", "pending", "send_uncertain")):
        return "prior_unsettled"
    if not xst.get("conv_url"):
        return "no_conv_url"
    if xst.get("topic_unbound"):
        return "topic_unbound"
    if _orphan_bridge(cwd, xid):
        return "orphan_bridge"
    if _successors(cwd, xid, xst, converge=True):
        return "has_successor"
    cb = xst.get("chain_bytes")
    if cb is None:
        return "chain_bytes_unknown"  # 缺值＝未知，不當 0
    if cb + sbytes > CHAIN_MAX_BYTES:
        return "chain_limit"
    return ""


def _claim_prior(cwd: Path, a: argparse.Namespace, prep: dict, st: dict) -> dict | None:
    """--continue-from：在 X 的鎖之下（非阻塞，鎖順序先新後舊）檢查資格；成立才改組 req／body、排他建 Y（send_state=intent）、
    寫 X.successor（commit 點）。回 X 的 state；任一不成立回 None（退回新對話，原因寫進 warnings）。X 的鎖在離開時釋放。"""
    xid, req, warnings = a.continue_from, prep["req"], prep["warnings"]
    fb = lambda why: warnings.append(f"continue_fallback:{why}")
    if req["command"] not in CONTINUABLE:
        return fb("command_not_continuable")
    if not state_file(cwd, xid).is_file():
        return fb("prior_not_found")
    with _locked(cwd, xid) as got:
        if not got:
            return fb("prior_locked")  # 拿不到鎖＝退回新對話，不回 BUSY
        try:
            xst = load_state(cwd, xid)
            cand = dict(req, continuation=True, prior_dispatch_id=xid)  # 資格成立才真的採用；退回新對話不帶 continuation
            cbody = _mk_body(cand, prep["tail"])
            sbytes = _send_bytes(cbody, prep["attach"], _web_core.current_research_run())
            why = _continue_why(cwd, req, xid, xst, sbytes)
        except (OSError, ValueError, KeyError, TypeError, SeatError):
            return fb("prior_unreadable")
        if why:
            return fb(why)
        prep.update(req=cand, body=cbody)
        st.update(request=cand, topic=xst["topic"], continues=xid, conv_url=xst["conv_url"], chain_bytes=xst["chain_bytes"] + sbytes,
                  prior_collected=list(dict.fromkeys([*xst.get("prior_collected", []), *xst["collected"]])))
        create_state_exclusive(cwd, st)
        xst["successor"] = req["dispatch_id"]
        save_state(cwd, xst)
        return xst


def _rollback_successor(cwd: Path, xid: str, yid: str) -> None:
    """Y 確定沒送出：回滾 X.successor。取不到 X 的鎖就算了——Y 的 send_state=not_sent 本身就使 successor 失效。"""
    with _locked(cwd, xid) as got:
        if got:
            xst = load_state(cwd, xid)
            if xst.get("successor") == yid:
                xst["successor"] = None
                save_state(cwd, xst)


def _send(a: argparse.Namespace, prep: dict) -> tuple[dict, int]:
    cwd = Path(a.cwd)
    req, repo, warnings, attach = prep["req"], prep["repo"], prep["warnings"], prep["attach"]
    input_digests = prep.get("input_digests") or _web_core.input_digests(a)
    transport_objects: list[dict] = []  # 接續會改組 body，所以等 body 定稿才擷取
    msg = cdir(cwd) / "web" / f"{a.dispatch_id}.request.md"
    topic = f"sle-{a.dispatch_id}"
    st = {"request": req, "topic": topic, "started": now(), "bridge_cwd": str(repo), "session": session_tag(),
          "policy_sha": os.environ.get("SLE_POLICY_SHA") or None, "policy_run_id": os.environ.get("SLE_POLICY_RUN_ID") or None,
          "research_run": _web_core.current_research_run(), "natural_reply": prep.get("natural_reply", False),
          "resource_observation": json.loads(os.environ["SLE_RESOURCE_OBSERVATION"]) if os.environ.get("SLE_RESOURCE_OBSERVATION") else None,
          "collected": [], "replies": [], "supplements": [], "send_uncertain": False, "expected_phase": "independent",
          "awaiting": "reply", "finished": None, "final": None, "pending": None, "ack_pending": None, "last_need": None,
          "cross_used": False, "row_n": 0, "request_file": str(msg), "sle_repo_dir": a.sle_repo_dir,
          "deadline": time.time() + 60 * (a.timeout_min or DEFAULT_TIMEOUT_MIN),
          "send_state": "intent", "read_stats": _zero_stats(), "continues": None, "successor": None, "prior_collected": [],
          "chain_bytes": _send_bytes(prep["body"], attach, _web_core.current_research_run()), "input_digests": input_digests,
          "transport_evidence_objects": transport_objects}
    xst = _claim_prior(cwd, a, prep, st) if getattr(a, "continue_from", None) else None
    if (xst is None and getattr(a, "continue_from", None) and _web_core.natural_review()
            and not st.get("research_run") and trace_enabled()):
        prep["body"] = _web_core.review_prompt(a, prep["tail"])
        st.update(natural_reply=True, chain_bytes=_send_bytes(prep["body"], attach, None))
    body = prep["body"]  # 接續成立時 _claim_prior 已改組（帶 continuation）
    st["transport_evidence_objects"] = _web_core.capture_transport(
        a.dispatch_id, body, input_digests, "chatgpt-web", names=prep.get("names"))
    if xst is None:
        create_state_exclusive(cwd, st)  # 排他＋完整內容一次落地：輸家不會碰到贏家的任何檔案，也不會留下空 state
    msg.parent.mkdir(parents=True, exist_ok=True)
    msg.write_text(body, encoding="utf-8", newline="\n")
    st["request_sha256"] = hashlib.sha256(msg.read_bytes()).hexdigest()
    fb = [w for w in warnings if w.startswith("continue_fallback")]
    start = {"status": "dispatch_start", "phase": "dispatch", "chain_bytes": st["chain_bytes"], **({"continue_fallback": fb} if fb else {})}  # log 記每次檢查的 chain_bytes 與是否退回新對話
    if xst is None:
        log_row(cwd, st, **start)
    # 呼叫橋接前先落盤 sending＋send_uncertain：只有 intent 能判確定沒送出；此後任何狀態都視同 uncertain（橋接子行程可能已送完才退出）
    st["send_state"], st["send_uncertain"] = "sending", True
    save_state(cwd, st)
    head = ["send", "--topic", st["topic"]] if xst else ["send", "--new", "--topic", topic]
    try:
        _web_core.verify_transport(a.dispatch_id, st["transport_evidence_objects"])
        staged = _web_core.stage_transport(a.dispatch_id, st["transport_evidence_objects"], "request")
    except (OSError, ValueError) as exc:
        st["send_state"], st["send_uncertain"] = "not_sent", False
        _not_sent(cwd, st, "EVIDENCE_CHANGED_BEFORE_SEND")
        return {"outcome": "UNAVAILABLE", "dispatch_id": a.dispatch_id,
                "reason": f"evidence_changed_before_send: {exc}", "note": "未呼叫 provider；重新 preflight 後再派"}, 3
    try:  # 預檢帳本前綴仍成立才發出唯一的初次送出權；凍結／終驗／收尾之後一律拒絕
        _web_core.reserve_and_claim_dispatch(a.dispatch_id, "chatgpt-web", st["transport_evidence_objects"])
    except (OSError, ValueError) as exc:
        _not_sent(cwd, st, "RESERVATION_REFUSED")
        if xst:
            _rollback_successor(cwd, a.continue_from, a.dispatch_id)
        return {"outcome": "UNAVAILABLE", "dispatch_id": a.dispatch_id,
                "reason": f"dispatch_reservation_refused: {exc}", "note": "未呼叫 provider；重新 preflight 後再派"}, 3
    message = staged.get(f"transport://chatgpt-web/{a.dispatch_id}/request", str(msg))
    if staged:  # bridge 只讀 CAS 落出的唯讀副本
        attach = ["--attach", *(staged[str(Path(f).resolve())] for f in attach[1:])] if attach else []
    mention = [] if _web_core.natural_reply(st) else ["--mention", PLUGIN]
    res = _clean(_transport_call([*head, "--message", message, *attach, *mention, *(["--ack-human"] if xst and a.ack_human else [])], str(repo), 660))
    if not _web_core.verify_staged(staged, st["transport_evidence_objects"]):
        st["transport_integrity_failed"] = True
        _web_core.flag_research_integrity(a.dispatch_id)
    err = str(res.get("error", ""))
    cool = cooldown_update(res) if res.get("status") == "error" and TRANSIENT.match(err) else {}  # send 階段的 429／5xx／逾時也先更新冷卻
    if xst and res.get("status") == "human_input":  # 排在 conv_url 判斷之前：只認橋接回傳的 conv_url，不沿用 X 的；不送出、不留起始列
        _web_core.settle_research_dispatch(a.dispatch_id, "not_sent")
        st["conv_url"] = res.get("conv_url")
        _not_sent(cwd, st, "HUMAN_INPUT")
        _rollback_successor(cwd, a.continue_from, a.dispatch_id)
        return {"outcome": "HUMAN_INPUT", "dispatch_id": a.dispatch_id, "human_turns": res.get("human_turns"), "continue_from": a.continue_from,
                "note": "接續前使用者在網頁插話；納入後用新 dispatch_id 重派並帶 --ack-human", "warnings": warnings}, 2
    res_url = res.get("conv_url")
    st["conv_url"] = res_url or st.get("conv_url")  # 接續時預設沿用 X 的 conv_url，橋接回傳的優先；所以 send 逾時的 Y 之後也能被接續
    if xst:
        log_row(cwd, st, **start)  # 接續路徑專用：結果不是 human_input 才寫，不留幽靈起始列
    if res.get("message_id"):
        st["send_message_id"] = res["message_id"]  # binding_not_saved 時橋接沒記到 seen：之後用 --conv 首讀要以它當基線，不吞插話
    extra_out = {"continuation": True, "continued_from": a.continue_from} if xst else {}
    if res.get("status") != "sent":
        # 只有送出前的 429／5xx（沒有 conv_url）算確定沒送出；未知錯誤、逾時、帶 conv_url 的錯誤都可能已送達
        if not _presend(res, bool(st.get("research_run"))) or st.get("transport_integrity_failed"):  # 橋接契約：先 read 對帳，不重派、不判死
            st["send_state"], st["send_uncertain"] = "uncertain", True
            save_state(cwd, st)
            return {"outcome": "SENT", "dispatch_id": a.dispatch_id, "conv_url": st["conv_url"], "topic": st["topic"],
                    "send_unconfirmed": True, "note": "送達未確認，按原編號 collect 對帳，不重派本席。選配網頁對帳期間，CLI 派遣與獨立子代理補位照常進行。", "warnings": warnings, **extra_out}, 0
        _web_core.settle_research_dispatch(a.dispatch_id, "not_sent")
        st["send_state"], st["send_uncertain"] = "not_sent", False
        out_ = finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason=f"send_{res.get('status')}:{res.get('error', '')}", extra=cool or None)
        if xst:  # 先讓 Y 的 not_sent＋終態落盤，再回滾 X：反過來的話，兩步之間崩潰會讓磁碟上的 Y 還是 sending，X 永遠被鎖住
            _rollback_successor(cwd, a.continue_from, a.dispatch_id)
        return out_
    st["send_state"], st["send_uncertain"] = "sent", False
    save_state(cwd, st)
    return {"outcome": "SENT", "dispatch_id": a.dispatch_id, "conv_url": st["conv_url"], "topic": st["topic"],
            "deadline_min": a.timeout_min or DEFAULT_TIMEOUT_MIN, "warnings": warnings, **extra_out}, 0


def _ref(st: dict) -> list[str]:
    """橋接用哪個把手指到這個對話：預設 topic；橋接當初沒能寫下綁定時（binding_not_saved）改用 conv_url。"""
    return ["--conv", st["conv_url"]] if st.get("topic_unbound") and st.get("conv_url") else ["--topic", st["topic"]]


def _read_argv(st: dict, wait_min) -> list[str]:
    base = ["--baseline-id", st["send_message_id"]] if st.get("topic_unbound") and st.get("send_message_id") else []
    return ["read", *_ref(st), "--wait-min", str(wait_min), *base]


def _ack(st: dict, rid: str | None, ids: list[str]) -> bool:
    res = _transport_call(["done", *_ref(st), "--reply-id", rid or "", "--human-ids", *ids], st["bridge_cwd"], 120)
    return res.get("status") == "ok"


def _settle(cwd: Path, st: dict) -> bool:
    """落地之後才 ack；待 ack 已在終態同一次存檔寫進 state，ack 成功才清掉。"""
    ap = st.get("ack_pending")
    if ap and _ack(st, ap["reply_id"], ap["human_ids"]):
        st["ack_pending"] = None
        save_state(cwd, st)
        return True
    return not ap


def own_message_ids(st: dict, humans: list[dict], cwd=None) -> list[str]:
    """送達未確認時，橋接沒記到我們自己送的訊息，會被當成使用者插話。ChatGPT 網頁回傳的文字會被改寫（開頭外掛 pill、
    縮排、網址、編號跳脫），整則內容相等對不上；改認「開頭只有短短一段外掛提及、緊接我方標記行、且內含本次 dispatch_id」。
    使用者自己寫的指令不會以我方標記開頭，引用我方訊息再加指令也過不了前綴長度。"""
    if not (st["send_uncertain"] or st.get("pending") or
            (_web_core.natural_reply(st) and not st.get("send_message_id"))):
        return []
    did = st["request"]["dispatch_id"]
    if _web_core.natural_reply(st):
        if len(humans) != 1:
            return []
        if st.get("research_run"):
            with _web_core.gateway_dispatch_context(st["research_run"]):
                body = _web_core.transport_payload(st["transport_evidence_objects"], f"transport://chatgpt-web/{did}/request")
        else:
            try:
                body = _web_core.engineering_question(cwd, st)
            except (OSError, ValueError, KeyError):
                return []
        return [h["id"] for h in humans if body.replace("\r\n", "\n").strip() ==
                str(h.get("text", "")).replace("\r\n", "\n").strip()]
    files = [st.get("request_file")] + [s_.get("file") for s_ in st["supplements"]] + [(st.get("format_repair") or {}).get("file")]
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


def _replay(cwd: Path, st: dict) -> tuple[dict, int]:
    """replay 加上 replay_pending 旗標：需橋接重讀卻遇冷卻或暫時性錯誤（回 PENDING）時記下，下一次不帶 --replay 的 collect 自動續播；
    成功輸出（或確定性的 RESULT_LOST）才清旗標。"""
    out, code = replay(st, cwd)
    st["replay_pending"] = out["outcome"] == "PENDING"
    save_state(cwd, st)
    return _web_core.with_recovery(cwd, st, out), code


def replay(st: dict, cwd: Path) -> tuple[dict, int]:
    """已落地的終態重播（ack 補完後回給主代理）：由已存的回覆原文，或（SLE_COUNCIL_TRACE=0）重讀同一則並核對 sha256。
    報告原文重建不了時不回 COMPLETE：席位其實做完了、但主代理沒拿到結論，回 RESULT_LOST 請重派新對話。
    需要橋接重讀時走冷卻與 TRANSIENT 處理：冷卻或暫時性錯誤回 PENDING＋retry_at，只有確定性的內容不符才 RESULT_LOST。"""
    fin, rep = _last_fin(st), (st["replies"][-1] if st["replies"] else None)
    resp, did = None, st["request"]["dispatch_id"]
    if _web_core.natural_reply(st) and fin["outcome"] == "OK_PARTIAL":
        if not _web_core.replay_original(cwd, st, fin["extra"]):
            return {"outcome": "RESULT_LOST", "dispatch_id": did, "reason": "原件無法核對，查原對話勿重送"}, 3
    if fin["status"] == "ok" and rep:
        text = ""
        if rep.get("saved") and Path(rep["saved"]).is_file():
            text = Path(rep["saved"]).read_text(encoding="utf-8")
        else:
            why = cooldown_gate()
            if why:
                return _pending_cool(did, why), 0
            res, cool = _read_call(st, ["read", *_ref(st), "--wait-min", "0"], 240)
            if res.get("status") == "pending":  # 回覆還沒好：不是遺失，之後再讀
                return {"outcome": "PENDING", "dispatch_id": did, "reason": "bridge_pending", **cool}, 0
            if res.get("status") == "error" and TRANSIENT.match(str(res.get("error", ""))):
                return {"outcome": "PENDING", "dispatch_id": did, "reason": f"transient_bridge_error:{res.get('error')}", **cool}, 0
            if res.get("status") != "ok":  # 讀不到（橋接錯誤、交接、選擇器壞掉…）≠ 內容不符：保留重播、之後再讀，不能鎖成 RESULT_LOST／DUPLICATE
                return {"outcome": "PENDING", "dispatch_id": did, "reason": f"bridge_{res.get('status')}:{res.get('error', '')}", **cool}, 0
            text = res.get("reply_text") or ""
        if hashlib.sha256(text.encode("utf-8", "replace")).hexdigest() == rep["sha256"]:
            resp, _ = extract_response(text, did)
            resp = _clean(resp) if resp is not None else None
            if resp is not None and st["request"]["command"] == COMPOSITE:
                try:
                    resp = flatten(resp, st.get("retained"))  # 與 _collect 同一個函式：重解後攤平，INCOMPLETE 也讀得到 evidence_requests
                except (KeyError, TypeError, AttributeError):
                    resp = None
    if fin["status"] == "ok" and resp is None:
        return {"outcome": "RESULT_LOST", "dispatch_id": st["request"]["dispatch_id"], "recovered": True, "phase": fin["phase"],
                "note": "席位已完成但報告原文未能重建（SLE_COUNCIL_TRACE=0 且橋接已不回該則）；log 有完整終態紀錄，請重派新對話"}, 3
    out = make_out(st, resp, fin)
    out["recovered"] = True
    return out, fin["code"]


def _receive_research(cwd, st, trace=""):
    rep = st["replies"][-1]
    rid = rep["reply_id"]
    try:
        if not rep.get("native_conversation") or rep["native_conversation"] != st.get("conv_url"):
            raise ValueError("請核對原對話的發話者與時序")
        original = _web_core.receive_original(cwd, st, rep["sha256"])
    except (OSError, ValueError) as exc:
        return {"outcome": "PENDING", "dispatch_id": st["request"]["dispatch_id"],
                "reason": str(exc), "reply_file": rep["saved"]}, 0
    st["collected"].append(rid)
    out, code = finish(cwd, st, "OK_PARTIAL", 0, "ok_partial", reason="trust_original_received",
                       trace=trace, ack=(rid, rep.get("own_messages", [])), extra=original)
    if not _settle(cwd, st):
        out["ack_pending"] = True
    return out, code


def _collect(a: argparse.Namespace) -> tuple[dict, int]:
    cwd = Path(a.cwd)
    st = load_state(cwd, a.dispatch_id)
    recovery_action_id = getattr(a, "recovery_action_id", None)
    if (digest := getattr(a, "confirm_reply", None)) is not None:
        if not digest or any(getattr(a, k, False) for k in ("retry", "give_up", "replay", "ack_human", "recovery_action_id")):
            raise ValueError("確認原件只做本機對帳，不能合併其他操作")
        result = _web_core.confirm_trust_reply(cwd, st, digest)
        if not st.get("finished"):
            finish(cwd, st, "OK_PARTIAL", 0, "ok_partial", reason="trust_original_received")
        return result, 0
    if _web_core.research_abandoned(st):  # operator-abandoned in the Goal authority: terminal, never touched again
        return {"outcome": "DUPLICATE", "dispatch_id": a.dispatch_id, "reason": "abandoned_by_operator"}, 0
    if st.get("pending_receipt"):  # 上次 authority 收據沒寫成：每條 collect 路徑（含 DUPLICATE、recovery）先冪等重送，未成功不往下收
        settle = bool(st["pending_receipt"].get("settle"))  # the first dispatch's own settlement retries but never hides its final answer
        why_receipt = _web_core.flush_pending_receipt(st)
        save_state(cwd, st)
        if why_receipt and not settle:
            return {"outcome": "PENDING", "dispatch_id": a.dispatch_id, "reason": f"goal_receipt_pending:{why_receipt}"}, 0
    if recovery_action_id:
        return _reconcile_recovery_collect(cwd, st, a, SEAT)
    _flush_log(cwd, st)  # 上次寫 log 前被中斷：補寫（以 ts 去重，冪等）
    _not_sent_row(cwd, st)  # 確定未送出的研究派發若缺終態列（寫入前崩潰），在任何 collect／--give-up 路徑冪等補上
    ap = st.get("ack_pending")
    if ap and not a.give_up:  # 上次已落地、ack 沒完成就中斷：先補 ack，再把當時的結論補發給主代理
        if not _settle(cwd, st):
            return {"outcome": "ACK_PENDING", "dispatch_id": a.dispatch_id, "reason": "ack_failed"}, 3
        if st.get("last_need") and not st.get("finished"):
            return dict(st["last_need"], recovered=True), 0
        if st.get("finished") and st.get("final"):
            return _replay(cwd, st)
    fin = st.get("finished")
    if (not fin and not a.give_up and _web_core.natural_reply(st) and st.get("replies")
            and st["replies"][-1].get("native_conversation")):
        return _receive_research(cwd, st)
    cf = st.get("cross_final")
    retry_cross = bool(fin and a.retry and st.get("last_final") == "cross" and cf and cf["status"] == "unavailable"
                       and str(cf["reason"]).startswith(("bridge_", "timeout")))
    retry_main = bool(fin and a.retry and not retry_cross and fin["status"] == "unavailable"
                      and str((st.get("final") or {}).get("reason", "")).startswith(("bridge_", "timeout")))
    reserved = False  # 冷卻預約：--retry 重開前先檢查的那次，同一次呼叫的第一次 read 不重複預約
    if a.retry and _successors(cwd, a.dispatch_id, st):
        raise SeatError("這個派發已被後續派發接續（同一個對話），不能再 --retry；請對後續派發 collect")
    if a.retry and (retry_cross or retry_main):
        why = cooldown_gate()  # 在清除 finished／final 之前先檢查：冷卻中不動 state、不寫 log
        if why:
            return _pending_cool(a.dispatch_id, why), 0
        reserved = True
    if retry_cross:
        # 辯論階段的橋接暫時性故障：只重開辯論，首輪結果（final／independent）一概不動；期限不延長，只清 read_errors
        st.update(finished=None, awaiting="reply", read_errors=0)
        last = st["supplements"][-1] if st["supplements"] else None
        if last and last.get("send") in ("sent", "uncertain", "intent"):
            st["pending"] = {"kind": last["kind"], "supplement_id": last["supplement_id"], "send": last["send"], "backup": last.get("backup") or {}}
        save_state(cwd, st)
        fin = None
    elif retry_main:
        # 橋接暫時性故障後重新嘗試收回：對話裡的回覆可能早就好了；重開後走正常收回流程（先前的 unavailable 列留著，之後的終態列會取代它）；期限不延長
        st.update(finished=None, final=None, awaiting="reply", read_errors=0)
        last = st["supplements"][-1] if st["supplements"] else None
        fr_ = st.get("format_repair") or {}
        if fr_.get("used") == 1 and fr_.get("send") in ("sent", "uncertain", "intent") and fr_.get("after_reply") == (st["collected"][-1] if st["collected"] else None):
            st["pending"] = {"kind": "format", "supplement_id": fr_.get("carried_supplement_id"), "send": fr_["send"], "backup": fr_.get("backup") or {}}
        elif last and last.get("send") in ("sent", "uncertain", "intent") and last.get("after_reply") == (st["collected"][-1] if st["collected"] else None):
            # 最後一次補證已送出、回覆還沒收到：重開時把世代條件帶回來，否則舊世代的回覆會繞過 supplement_id 驗證
            st["pending"] = {"kind": last["kind"], "supplement_id": last["supplement_id"], "send": last["send"], "backup": last.get("backup") or {}}
        save_state(cwd, st)
    elif fin and (a.replay or st.get("replay_pending")) and st.get("final"):  # 上次 collect 在輸出前被中斷（或重播被冷卻擋下）：結論已落地，重播給主代理
        return _replay(cwd, st)
    elif not fin and (a.replay or (st.get("awaiting") == "format" and not st.get("pending") and not a.give_up)) and st.get("last_need"):
        return dict(st["last_need"], recovered=True), 0  # awaiting=format：修正訊息還沒送，橋接不會有新回覆，直接重述 NEED_FORMAT
    elif fin:
        return _web_core.with_recovery(cwd, st, {"outcome": "DUPLICATE", "dispatch_id": a.dispatch_id, "reason": "already_finalized"}), 0
    if a.give_up:  # 主代理決定不再等（例如補證補不齊）：明確終結成 INCOMPLETE，走降級
        return finish(cwd, st, "INCOMPLETE", 3, "weak", reason="abandoned_by_caller")
    req = st["request"]
    if not st.get("finished") and send_state_of(st) == "intent":
        # 送前崩潰的孤兒（建了 state 卻還沒落盤 sending＝確定沒進過橋接）：此時持有 Y 的鎖，不會有行程正在送。
        # 直接收斂成 not_sent，不進橋接也不吃冷卻預約——否則延續輪的 Y 繼承了 X 的對話，會讀到 X 的舊回覆而一直 PENDING 到逾時。
        _not_sent(cwd, st, "NOT_SENT")
        return {"outcome": "UNAVAILABLE", "dispatch_id": a.dispatch_id, "reason": "send_never_started", "send_state": "not_sent"}, 3
    if not reserved:
        why = cooldown_gate()  # 冷卻優先、期限不延長：冷卻中一律 PENDING（含已逾期的派發），冷卻後那一次讀取才依 late 規則處理
        if why:
            return _pending_cool(a.dispatch_id, why), 0
    res, cool = _read_call(st, _read_argv(st, a.wait_min), a.wait_min * 60 + 240)
    if res.get("status") == "error" and "未綁定" in str(res.get("error", "")) and st.get("conv_url") and not st.get("topic_unbound"):
        st["topic_unbound"] = True  # 橋接當初沒能寫下 topic 綁定：改用 conv_url 讀（之後的 ack、補證也用它）
        save_state(cwd, st)
        res, cool = _read_call(st, _read_argv(st, a.wait_min), a.wait_min * 60 + 240)  # 共用同一次預約、不重檢冷卻，但照計 read_stats
    s, rid = res.get("status"), res.get("reply_id")
    late = time.time() > st["deadline"]
    if s == "pending" and res.get("error") == "target_turn_missing":  # 送件回合已不在目前分支（使用者編輯舊訊息）：回覆不會來，立刻帶原因結束
        save_state(cwd, st)
        return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason="bridge_target_turn_missing", extra=cool or None)
    if s != "error" and st["read_errors"]:
        st["read_errors"] = 0
    save_state(cwd, st)  # read_stats 每次都要落地
    waiting = (s == "pending" or (s == "ok" and not res.get("fresh")) or (s == "ok" and rid in st["collected"] and st.get("pending"))
               or (s == "ok" and rid in st.get("prior_collected", [])))  # 最後一項：接續對話時橋接還回前一輪的舊回覆＝新回覆還沒來，不是 stale
    if s == "ok" and rid and rid in st["collected"] and not st.get("pending"):
        last_reply = (st["replies"] or [{}])[-1]
        if st.get("research_run") and late and not st.get("finished") and last_reply.get("attributable") is False:
            # 研究派發曾留下「身分對不上」的未驗證回覆保持開著；期限已過仍沒有真回覆才照舊判 INVALID
            return finish(cwd, st, "INVALID", 3, "weak", reason=str(last_reply.get("unqualified") or "unattributable_reply"))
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
                    "read_errors": st["read_errors"], **cool}, 0
    if s in ("handoff", "selector_missing", "gen_error", "error"):
        return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason=f"bridge_{s}:{res.get('error', '')}", extra=cool or None)
    if s != "ok" or not isinstance(rid, str) or not rid:
        return finish(cwd, st, "INVALID", 3, "weak", reason=f"bridge_unexpected:{s}:{'no_reply_id' if s == 'ok' else ''}")
    humans = res.get("human_turns")
    good_h = lambda h: isinstance(h, dict) and isinstance(h.get("id"), str) and bool(h["id"])
    shape_bad = humans is not None and not (isinstance(humans, list) and all(good_h(h) for h in humans))
    humans = [h for h in humans if good_h(h)] if isinstance(humans, list) else []
    mine = own_message_ids(st, humans, cwd)
    humans = [h for h in humans if h["id"] not in mine]
    if humans and not a.ack_human:
        return {"outcome": "HUMAN_INPUT", "dispatch_id": a.dispatch_id, "human_turns": humans,
                "note": "使用者在網頁插話；先納入再帶 --ack-human 重跑 collect"}, 2
    if humans or shape_bad:
        st["transport_trace_incomplete"] = True
    ack = (rid, [h["id"] for h in humans] + mine)
    text = res.get("reply_text")
    text = text if isinstance(text, str) else ""
    if _web_core.natural_reply(st):
        # 僅承認新對話內由橋接證實完成的模型回覆，無法歸屬時保留原件供對帳。
        if not text.strip():
            if late:
                return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason="timeout")
            return {"outcome": "PENDING", "dispatch_id": a.dispatch_id, "reason": "empty_reply"}, 0
        trace = persist_reply(cwd, st, rid, text, None)
        rep = st["replies"][-1]
        url = res.get("conv_url")
        rep["late"] = late
        if ((not late or not st.get("research_run")) and res.get("fresh") is True and not humans and not shape_bad
                and isinstance(res.get("human_turns"), list) and url and url == st.get("conv_url")
                and not st.get("transport_trace_incomplete")):
            if mine and (not st.get("send_message_id") or st["send_message_id"] == mine[0]):
                st.update(send_state="sent", send_uncertain=False, send_message_id=mine[0])
            if (st.get("send_message_id") != rid and st.get("send_state") == "sent"
                    and not st.get("send_uncertain") and not st.get("transport_integrity_failed")
                    and (not mine or st.get("send_message_id") == mine[0])):
                rep["native_conversation"] = url
                rep["own_messages"] = mine
        save_state(cwd, st)
        if late and st.get("research_run"):
            return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason="timeout",
                          extra={"reply_file": rep["saved"]})
        if (st.get("transport_trace_incomplete") and st.get("send_state") == "sent"
                and not st.get("send_uncertain") and url and url == st.get("conv_url")):
            # 插話後原文仍可閱讀，但不能替獨立席背書，也不確認未知送達。
            return finish(cwd, st, "INCOMPLETE", 3, "weak", reason="interrupted_conversation",
                          extra={"reply_file": rep["saved"]}, trace=trace)
        return _receive_research(cwd, st, trace)
    exp = dict(req, phase=st["expected_phase"])
    supplemental = [{"name": Path(path).name, "sha256": digest}
                    for sup in st["supplements"] for path, digest in sup.get("input_digests", {}).items()]
    if supplemental:
        exp["attachments"] = [*(req.get("attachments") or []), *supplemental]
    resp, why = extract_response(text, req["dispatch_id"])
    resp = _clean(resp) if resp is not None else None
    formal = resp  # the one return the adapter accepted; `flatten` below returns a copy, so this object stays as received
    warnings = ["late_reply"] if late else []
    warnings += [w for w in (cool or {}).get("warnings", []) if w not in warnings]  # 冷卻檔寫不進去要讓主代理看得到，成功讀取路徑也一樣
    cdetail, info, partial = "", {}, None  # info＝合併派發已完成那些項的輸出欄位；partial＝(已完成, 要補證的) 才走 NEED_EVIDENCE 補證
    old_ret = dict(st.get("retained") or {})
    prior = {**(st.get("needing") or {}), **old_ret}  # 先前輪次已知的 component 結果（已完成＋仍待補證）
    last_sup = st["supplements"][-1] if st["supplements"] else None
    pend, fr = st.get("pending"), st.get("format_repair")
    repairing = bool(fr and fr.get("used") == 1 and pend and pend.get("kind") == "format")  # 這一則是格式修正的回程
    fr_f = {"format_repaired": True} if repairing else {}
    # 這一輪回程要求出現的 component；其餘沿用先前結果（修正回程沿用原回覆當時的 components）
    targets = ((fr.get("components") if repairing else (last_sup.get("components") if last_sup else None))) or list(COMPONENTS)
    base = {n: prior[n] for n in COMPONENTS if n not in targets and n in prior}
    if shape_bad:
        warnings.append("human_turns_malformed")  # 橋接回傳的插話清單形狀不對：可能有使用者插話被忽略，主代理要去網頁確認
    try:
        unverified = [0]
        base_check = make_check_ref(st)

        def counting(repo_, sha_, path_, lines_):
            r_ = base_check(repo_, sha_, path_, lines_)
            unverified[0] += r_ is None
            return r_

        problems = [why] if why else check_response(resp, exp, counting, tuple(n for n in COMPONENTS if n not in targets))
        if unverified[0]:
            warnings.append(f"refs_unverified:{unverified[0]}")  # 本機沒有該倉庫，這些引用沒被核實，主代理不可當已核實
        if not problems and exp["command"] == COMPOSITE:  # 驗證通過後、分流之前攤平：INCOMPLETE 路徑也讀得到 evidence_requests
            comp = {n: base.get(n) or resp["results"][n] for n in COMPONENTS}
            cdetail = ",".join(f"{n}={comp[n]['status']}" for n in COMPONENTS)
            done = [n for n in COMPONENTS if comp[n]["status"] == "COMPLETE"]
            need = [n for n in COMPONENTS if comp[n]["status"] == "NEED_EVIDENCE"]
            miss = [n for n in COMPONENTS if n not in done]
            resp = flatten(resp, base)
            if miss:  # 有效完成的結果不能因另一項沒完成而丟掉；沒有可保留的也照實列出缺的
                info = {"retained_results": retained_view(comp, done), "missing_components": miss} if done else {"missing_components": miss}
                if need and len(need) == len(miss):  # 沒有任何 INCOMPLETE：整份走 NEED_EVIDENCE，只補要補證的 component
                    partial = (done, need)
                    ers = {n: comp[n].get("evidence_requests") for n in need}
                    resp.update(status="NEED_EVIDENCE", evidence_requests=[x for n in need for x in ers[n]],
                                report_markdown="\n\n".join(f"## {n}\n\n{comp[n].get('report_markdown', '')}" for n in need),
                                findings=[dict(f, component=n) if isinstance(f, dict) else f for n in need for f in (comp[n].get("findings") or [])])
                    info["component_evidence_requests"] = ers
    except Exception as exc:  # 席位回傳什麼型別都不能讓 caller 崩潰卡死（卡住就永遠等不到終態）
        problems = [f"validator_crash:{type(exc).__name__}"]
    if pend and resp is not None and (gen := pend.get("supplement_id")) is not None:  # 世代檢查不被 component problems 短路：身分類問題一律先於格式修正
        if "supplement_id" in resp and resp["supplement_id"] != gen:
            problems.append("supplement_generation_mismatch")
        elif "supplement_id" not in resp:
            if st.get("research_run") or repairing:  # an unattributable reply is audited on that reply (unqualified), never on the whole dispatch；修正回程必須回顯同一世代
                problems.append("supplement_id_not_echoed")
            else:
                st["transport_trace_incomplete"] = True
                warnings.append("supplement_id_not_echoed")
    if repairing and not problems and formal is not None and fr.get("baseline") and baseline_changed(fr["baseline"], formal, exp["command"], targets):
        problems.append("repair_changed_content")  # 修正只許移動欄位、補包裝、補缺欄位，不得改結論
    attributable = resp is not None and (not pend or resp.get("supplement_id") == pend["supplement_id"])
    if st.get("research_run") and not attributable and not late:
        # 傳輸身分與報告資格分開：身分（dispatch_id＋補證世代）對不上＝只留一份未驗證的稽核紀錄，不終結、不結清；
        # 真正的回覆可能稍後才到，唯讀對帳保持開著（期限過了才判 INVALID，見上方 DUPLICATE 分支與下方 finish）
        persist_reply(cwd, st, rid, text, None)
        st["replies"][-1].update(attributable=False, unqualified=",".join(problems) or "unattributable_reply")
        st["collected"].append(rid)
        save_state(cwd, st)
        return {"outcome": "PENDING", "dispatch_id": a.dispatch_id, "reply_file": st["replies"][-1]["saved"],
                "reply_sha256": st["replies"][-1]["sha256"], "reason": f"unattributable_reply:{st['replies'][-1]['unqualified']}"}, 0
    if pend and resp is not None and resp.get("supplement_id") == pend["supplement_id"] and st.get("research_run"):
        # 回顯該補證 ID 的回程＝該補證 attempt 的 receipt；先結 authority 再推進 owner，寫不成就整輪留待（回覆仍在對話裡，下次重讀）
        sup = next((x for x in reversed(st["supplements"]) if x.get("supplement_id") == pend["supplement_id"]), None)
        why_receipt = _web_core.receipt_research_supplement(
            st, sup, "chatgpt-web", hashlib.sha256(text.encode("utf-8", "replace")).hexdigest())
        if why_receipt == _web_core.RECEIPT_ABANDONED:  # the operator gave this effect up: the late reply is an audit record only
            persist_reply(cwd, st, rid, text, None)
            st["replies"][-1].update(attributable=False, unqualified=why_receipt)
            st["collected"].append(rid)
            save_state(cwd, st)
            return {"outcome": "DUPLICATE", "dispatch_id": a.dispatch_id, "reason": "abandoned_by_operator"}, 0
        if why_receipt:
            save_state(cwd, st)
            return {"outcome": "PENDING", "dispatch_id": a.dispatch_id, "reason": f"goal_receipt_pending:{why_receipt}"}, 0
    trace = persist_reply(cwd, st, rid, text, resp if not problems else None)
    st["replies"][-1]["attributable"] = attributable
    if formal is not None and not problems:  # recorded next to the owner's reply: the ledger reads the decision from here, never from the prose
        st["replies"][-1]["formal_return"] = formal
    st["collected"].append(rid)
    st["send_uncertain"], st["pending"] = False, None
    if st.get("chain_bytes") is not None:  # 單調累計：收回的回覆也算（未知＝舊 state，維持未知）
        st["chain_bytes"] += len(text.encode("utf-8", "replace"))
    used =sum(1 for x in st["supplements"] if x["kind"] == "evidence")
    ok_recs = []
    if info and not problems:  # 與 collected／replies 同一次存檔落地（finish 或 NEED_EVIDENCE 分支的 save_state）
        written = _written(st)
        newly = [n for n in done if n not in written]  # 有效完成、還沒寫過 ok 列的：任何終態路徑都先補寫它的 ok 列
        st["retained"] = {**old_ret, **{n: comp[n] for n in done}}
        st["needing"] = {n: comp[n] for n in partial[1]} if partial else {}
        if newly:
            mdl = resp["reviewer"]["model"]
            ok_recs = _build_rows(st, reply_id=rid, comps=newly, shared=bool(written), status="ok", exit=0, elapsed_s=elapsed(st),
                                  reason="", chars=sum(len(str(comp[n].get("report_markdown", ""))) for n in newly), **fr_f,
                                  rungs=[{"rung": 1, "model": mdl, "status": "ok", "exit": 0}], model_source="self-reported",
                                  independence=resp["reviewer"].get("independence", ""), trace_path=trace,
                                  outcome="COMPLETE", reviewer=_log_reviewer(st, resp))
            st["ok_written"] = written + newly
    if problems and not why and not fr and not st.get("research_run") and only_format_problems(problems):
        # 身分、世代、延續資格都已通過、只剩格式類問題：第一次不終結，先 settle ack，等主代理 supplement --format-repair（研究派發照舊 INVALID）
        out = {"outcome": "NEED_FORMAT", "dispatch_id": a.dispatch_id, "format_problems": problems, "not_for_verdict": True,
               "supplements_used": used, "warnings": warnings, "phase": st["expected_phase"]}
        recs = [_build_row(st, status="need_format", exit=0, elapsed_s=elapsed(st), reply_id=rid)]
        st["format_repair"] = {"used": 0, "after_reply": rid, "problems": problems, "baseline": baseline_of(formal, exp["command"]),
                               "carried_supplement_id": pend.get("supplement_id") if pend else None,
                               "components": (last_sup.get("components") if pend and last_sup else None)}
        st.update(awaiting="format", last_need=out, ack_pending={"reply_id": rid, "human_ids": ack[1]}, log_pending=recs)
        save_state(cwd, st)
        _flush_log(cwd, st)
        if not _settle(cwd, st):
            out["ack_pending"] = True
        return out, 0
    if problems or (resp["status"] == "NEED_EVIDENCE" and used >= MAX_EVIDENCE_ROUNDS):  # 後者：補證用盡，不留永不終結的派發
        if problems:
            out_, code = finish(cwd, st, "INVALID", 3, "weak", trace=trace, reason=",".join(problems), ack=ack)
        else:
            out_, code = finish(cwd, st, "INCOMPLETE", 3, "weak", trace=trace, reason="evidence_rounds_exhausted", ack=ack, pre_rows=ok_recs,
                                extra={"evidence_requests": resp["evidence_requests"], "warnings": warnings, **info, **fr_f})
        if not _settle(cwd, st):
            out_["ack_pending"] = True
        return out_, code
    if resp["status"] == "NEED_EVIDENCE":
        out = {"outcome": "NEED_EVIDENCE", "dispatch_id": a.dispatch_id, "evidence_requests": resp["evidence_requests"],
               "model": resp["reviewer"]["model"], "supplements_used": used, "not_for_verdict": True,
               "preliminary_report_markdown": resp["report_markdown"], "preliminary_findings": resp.get("findings"),
               "warnings": warnings, "phase": st["expected_phase"], **fr_f}
        if not partial:
            recs = [_build_row(st, status="need_evidence", exit=0, elapsed_s=elapsed(st), reply_id=rid, **fr_f)]
        else:  # not_for_verdict／preliminary_* 只指缺的那項；已完成那項在 retained_results，是有效結果
            out.update({"retained_results": {}, **info, "preliminary_components": partial[1]})
            recs = ok_recs + _build_rows(st, reply_id=rid, comps=partial[1], shared=True, status="need_evidence", exit=0, elapsed_s=elapsed(st), **fr_f)
        keep = out if trace_enabled() else {k: v for k, v in out.items() if not k.startswith("preliminary_")}  # TRACE=0 不把暫定內容存進 state
        st.update(awaiting="evidence", last_need=keep, ack_pending={"reply_id": rid, "human_ids": ack[1]}, log_pending=recs)
        save_state(cwd, st)
        _flush_log(cwd, st)
        out_, code = out, 0
    elif resp["status"] == "INCOMPLETE":
        out_, code = finish(cwd, st, "INCOMPLETE", 3, "weak", resp=resp, trace=trace, reason="seat_incomplete" + (f":{cdetail}" if cdetail else ""), ack=ack, pre_rows=ok_recs,
                            extra={"evidence_requests": resp["evidence_requests"], "warnings": warnings, **info, **fr_f})
    else:
        if st["expected_phase"] == "independent":
            st["independent"] = {"reply_id": rid, "score": resp.get("score"), "sha256": st["replies"][-1]["sha256"]}
        out_, code = finish(cwd, st, "COMPLETE", 0, "ok", resp=resp, trace=trace, ack=ack,
                            extra={"warnings": warnings, **({"late": True} if late else {}), **fr_f})
    if not _settle(cwd, st):  # 一律在落地（log／state／回覆原文）之後才 ack
        out_["ack_pending"] = True
    return out_, code


def _reconcile_recovery_collect(cwd: Path, st: dict, a: argparse.Namespace, provider: str):
    """Recovery-ID collect only settles durable owner data; it never reads or acknowledges the browser."""
    action_id = str(getattr(a, "recovery_action_id", ""))
    payload_digest = str(getattr(a, "recovery_action_payload_digest", ""))
    if not getattr(a, "replay", False) or not re.fullmatch(r"[0-9a-f]{64}", action_id) or not re.fullmatch(r"[0-9a-f]{64}", payload_digest):
        return {"outcome": "UNKNOWN", "dispatch_id": st["request"]["dispatch_id"],
                "recovery_action_id": action_id or None, "reason": "invalid_recovery_action_binding"}, 3
    actions = st.setdefault("recovery_actions", {})
    if not isinstance(actions, dict):
        return {"outcome": "UNKNOWN", "dispatch_id": st["request"]["dispatch_id"],
                "recovery_action_id": action_id, "reason": "recovery_action_state_corrupt"}, 3
    record = actions.get(action_id)
    if record and record.get("payload_digest") != payload_digest:
        return {"outcome": "UNKNOWN", "dispatch_id": st["request"]["dispatch_id"],
                "recovery_action_id": action_id, "reason": "recovery_action_payload_conflict"}, 3
    if record and record.get("status") == "SETTLED" and isinstance(record.get("result"), dict):
        return record["result"], int(record.get("exit_code", 0))
    if not record:
        if len(actions) >= 8:
            return {"outcome": "UNKNOWN", "dispatch_id": st["request"]["dispatch_id"],
                    "recovery_action_id": action_id, "reason": "recovery_action_capacity_exhausted"}, 3
        record = {"payload_digest": payload_digest, "status": "INTENT", "dispatch_id": st["request"]["dispatch_id"]}
        actions[action_id] = record
        save_state(cwd, st)
    # `done` is a bridge operation without proven idempotency. Never perform it in this recovery path.
    if st.get("ack_pending"):
        return {"outcome": "UNKNOWN", "dispatch_id": st["request"]["dispatch_id"],
                "recovery_action_id": action_id, "recovery_action_status": "INTENT",
                "reason": "external_ack_pending_requires_owner_reconciliation"}, 3
    _flush_log(cwd, st)
    if st.get("ack_pending") or st.get("log_pending"):
        return {"outcome": "UNKNOWN", "dispatch_id": st["request"]["dispatch_id"],
                "recovery_action_id": action_id, "recovery_action_status": "INTENT",
                "reason": "owner_settlement_not_durable"}, 3
    saved = st.get("final") if st.get("finished") else st.get("last_need")
    if not isinstance(saved, dict) or str(saved.get("outcome") or "").upper() not in {
            "COMPLETE", "NEED_EVIDENCE", "INCOMPLETE", "INVALID", "WEAK", "OK_PARTIAL", "UNAVAILABLE"}:
        return {"outcome": "UNKNOWN", "dispatch_id": st["request"]["dispatch_id"],
                "recovery_action_id": action_id, "recovery_action_status": "INTENT",
                "reason": "no_persisted_owner_result_to_settle"}, 3
    result = {**saved, "dispatch_id": st["request"]["dispatch_id"],
              "recovered": True, "recovery_action_id": action_id}
    record.update(status="SETTLED", result=result, exit_code=int((st.get("finished") or {}).get("code", 0)))
    save_state(cwd, st)
    return result, record["exit_code"]


def _recovery_action_self_check():
    from copy import deepcopy
    from types import SimpleNamespace
    real_save, real_flush = save_state, _flush_log
    snapshots, flushes = [], []
    try:
        globals()["save_state"] = lambda _cwd, state: snapshots.append(deepcopy(state))
        globals()["_flush_log"] = lambda _cwd, _state: flushes.append("flush")
        state = {"request": {"dispatch_id": "recovery-chatgpt"}, "provider": SEAT,
                 "finished": {"code": 0}, "final": {"outcome": "COMPLETE", "dispatch_id": "recovery-chatgpt"},
                 "ack_pending": None, "log_pending": None}
        args = SimpleNamespace(replay=True, recovery_action_id="a" * 64, recovery_action_payload_digest="b" * 64)
        first, _ = _reconcile_recovery_collect(Path("."), state, args, SEAT)
        assert snapshots[0]["recovery_actions"][args.recovery_action_id]["status"] == "INTENT", \
            "recovery intent must be durable before settlement"
        accepted_snapshot = deepcopy(state)  # simulate process loss after owner acceptance, before controller finish
        second, _ = _reconcile_recovery_collect(Path("."), accepted_snapshot, args, SEAT)
        assert first == second and len(flushes) == 1, "same action ID returns the durable settlement without duplicate log flush"
        conflict = SimpleNamespace(replay=True, recovery_action_id=args.recovery_action_id,
                                   recovery_action_payload_digest="c" * 64)
        rejected, _ = _reconcile_recovery_collect(Path("."), accepted_snapshot, conflict, SEAT)
        assert rejected["reason"] == "recovery_action_payload_conflict", "same ID with another payload must be rejected"
    finally:
        globals()["save_state"], globals()["_flush_log"] = real_save, real_flush


def repair_text(st: dict, fr: dict) -> str:
    """格式修正訊息全文（由程式依 problems 與該 command 的欄位要求產生，不經呼叫端）。"""
    rq, comps, sid = st["request"], fr.get("components"), fr.get("carried_supplement_id")
    msg_obj = {"protocol": PROTOCOL, "kind": "SLE_COUNCIL_FORMAT_REPAIR", "dispatch_id": rq["dispatch_id"], "prior_response_id": fr["after_reply"],
               "phase": st["expected_phase"], "head_sha": rq["head_sha"], "sle_sha": rq["sle_sha"], **({"supplement_id": sid} if sid else {})}
    if rq["command"] == COMPOSITE:
        names = comps or list(COMPONENTS)
        shape = ("這是合併派發（review+drift_hunt）：回程是單一 JSON 區塊，頂層放身分欄位（" + "、".join(ECHO) + "）、status、reviewer"
                 + ("、supplement_id" if sid else "") + "，並把結果放在 " + " 與 ".join(f"`results.{n}`" for n in names)
                 + "；每個 results.<component> 含 status、contracts_read、coverage、evidence_requests、report_markdown、findings；"
                 + "review 另含 score、verdict；drift_hunt 另含 strategic_findings（score、verdict 為 null）。")
    else:
        shape = "回程是單一 JSON 區塊，欄位：" + "、".join(REQUIRED + (("strategic_findings",) if rq["command"] == "drift_hunt" else ())) + "。"
    return ("SLE_COUNCIL_SUPPLEMENT\n" + json.dumps(msg_obj, ensure_ascii=False, indent=2)
            + "\n\n你上一則回覆的格式不合格，問題：\n" + "\n".join(f"- {p}" for p in fr["problems"]) + "\n\n" + shape
            + "\n\n請照你上一則的審查內容重新輸出一個合格 JSON 區塊（放在 ```json 圍欄內，只輸出一個區塊）。不重審、不改 status／verdict／score／findings"
            + "（內容與數量都不變），只調整欄位位置、補包裝、補缺的欄位與合法行號格式。"
            + (f"請在回程 JSON 原值回顯 supplement_id：{sid}。" if sid else ""))


def _format_repair(a: argparse.Namespace, cwd: Path, st: dict) -> tuple[dict, int]:
    """supplement --format-repair：對 NEED_FORMAT 的派發送一次格式修正訊息（每派發最多 1 次，與補證額度分開，不進 st["supplements"]）。"""
    did = a.dispatch_id
    fr, pend0, gated = st.get("format_repair"), st.get("pending"), False
    if pend0 and pend0.get("kind") == "format" and pend0.get("send") in ("intent", "uncertain") and pend0.get("backup"):
        if not a.resend:  # 上次送出途中被殺：預設視同可能已送達，由操作者確定沒送出才加 --resend
            fr["send"] = pend0["send"] = "uncertain"
            st["send_uncertain"] = True
            save_state(cwd, st)
            return {"outcome": "SENT", "dispatch_id": did, "format_repair": True, "send_unconfirmed": True,
                    "note": "上次格式修正可能已送達，先 collect 對帳；確定沒送出才加 --resend"}, 0
        why = cooldown_gate()
        if why:
            return _later(did, why, phase=st["expected_phase"]), 3
        gated = True
        st.update(**pend0["backup"])
        fr.update(used=0, send=None)
        st.update(pending=None, transport_trace_incomplete=True)
        save_state(cwd, st)
    if st.get("research_run"):
        raise SeatError("研究派發不支援格式修正")
    if st.get("ack_pending") or st.get("pending"):
        raise SeatError("上一則回覆或補證還沒處理完；先 collect")
    if not fr or st.get("awaiting") != "format" or st.get("finished") or fr.get("used") != 0:
        raise SeatError("只有收到 NEED_FORMAT 且還沒修正過才能 --format-repair（每個派發最多 1 次）")
    if _successors(cwd, did, st):
        raise SeatError("這個派發已被後續派發接續（同一個對話），不能再格式修正；請對後續派發操作")
    why = None if gated else cooldown_gate()
    if why:
        return _later(did, why, phase=st["expected_phase"]), 3
    body = repair_text(st, fr)
    msg = cdir(cwd) / "web" / f"{did}.format-repair.md"
    msg.write_text(body, encoding="utf-8", newline="\n")
    backup = {"finished": None, "expected_phase": st["expected_phase"], "awaiting": "format", "deadline": st["deadline"],
              "last_need": st["last_need"], "chain_bytes": st.get("chain_bytes")}
    if st.get("chain_bytes") is not None:
        st["chain_bytes"] += _send_bytes(body, [], None)
    fr.update(used=1, send="intent", file=str(msg), backup=backup, ts=now())
    st["pending"] = {"kind": "format", "supplement_id": fr.get("carried_supplement_id"), "send": "intent", "backup": backup}
    st.update(awaiting="reply", last_need=None, deadline=time.time() + 60 * (a.timeout_min or DEFAULT_TIMEOUT_MIN))
    save_state(cwd, st)
    argv = ["send", *_ref(st), "--message", str(msg), "--mention", PLUGIN]
    if a.ack_human:
        argv.append("--ack-human")
    res = _clean(_transport_call(argv, st["bridge_cwd"], 660))
    err = str(res.get("error", ""))
    cool = cooldown_update(res) if TRANSIENT.match(err) and res.get("status") == "error" else {}
    if not (res.get("status") == "human_input" or _presend(res, False)):  # 只有確定沒送出才退回；其餘視同可能已送達
        uncertain = res.get("status") != "sent"
        fr["send"] = st["pending"]["send"] = "uncertain" if uncertain else "sent"
        st["send_uncertain"] = st["send_uncertain"] or uncertain
        save_state(cwd, st)
        return {"outcome": "SENT", "dispatch_id": did, "format_repair": True, **({"send_unconfirmed": True} if uncertain else {})}, 0
    st.update(**backup)  # 明確沒送出：整個退回，格式修正額度不算
    fr.update(used=0, send=None)
    st["pending"] = None
    save_state(cwd, st)
    if res.get("status") == "human_input":
        return {"outcome": "HUMAN_INPUT", "dispatch_id": did, "human_turns": res.get("human_turns"),
                "note": "格式修正前使用者在網頁插話；先納入再帶 --ack-human 重跑 supplement --format-repair"}, 2
    reason = f"format_repair_send_{res.get('status')}:{err}"
    if TRANSIENT.match(err):
        return {"outcome": "RETRY_LATER", "dispatch_id": did, "reason": reason, "phase": st["expected_phase"], **cool}, 3
    return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason=reason)


def _supplement(a: argparse.Namespace) -> tuple[dict, int]:
    cwd = Path(a.cwd)
    st = load_state(cwd, a.dispatch_id)
    if getattr(a, "format_repair", False):
        return _format_repair(a, cwd, st)
    if not getattr(a, "evidence_file", None):
        raise SeatError("補證需要 --evidence-file（只有 --format-repair 不用）")
    comp_arg = getattr(a, "component", None)
    comps = [comp_arg] if isinstance(comp_arg, str) else list(comp_arg or [])
    if st["request"]["command"] == COMPOSITE:
        missing = [n for n in COMPONENTS if n in (st.get("needing") or {})]  # 目前仍 NEED_EVIDENCE 的 component
        if a.phase not in (None, st["expected_phase"]):
            raise SeatError("合併派發不支援 cross_review；只能補證")
        if not missing:
            raise SeatError("合併派發只有「沒有 INCOMPLETE、至少一項 NEED_EVIDENCE」才能補證；其餘情況請重派單項（--command <component>）")
        given = comps
        comps = missing if "all" in given else [n for n in COMPONENTS if n in given]
        if not comps or any(n != "all" and n not in missing for n in given):
            raise SeatError(f"合併派發補證必須指定 --component（可重複，或 all），且只能是仍缺的項：{missing}")
    elif comps:
        raise SeatError("--component 只用於合併派發（review+drift_hunt）的補證")
    if _successors(cwd, a.dispatch_id, st):
        raise SeatError("這個派發已被後續派發接續（同一個對話），不能再補證或 cross_review；請對後續派發操作")
    gated = False  # --resend 路徑已先過冷卻閘就不重複預約
    pend0 = st.get("pending")
    research = bool(st.get("research_run"))
    if pend0 and pend0.get("kind") != "format" and pend0.get("send") in ("intent", "uncertain") and pend0.get("backup") and (
            pend0["send"] == "intent" or a.resend or research):
        # 上次在「補證意圖已落地、橋接回覆還沒記下」時被殺。研究派發以 Goal authority 對帳：authority 沒發出送出權（沒有 attempt、
        # 或停在 reserved／not_sent）＝可證明沒送出，才退回重來；已發出送出權一律視同可能已送達，只能 collect，--resend 也不得再送。
        # 非研究派發沒有 authority：intent 預設視同已送出，由操作者確定沒送出才加 --resend。
        attempt = _web_core.supplement_attempt(st, pend0["supplement_id"]) if research else None
        proven_unsent = research and (attempt is None or attempt.get("state") in ("reserved", "not_sent"))
        if not proven_unsent and (research or not a.resend):
            st["supplements"][-1]["send"] = pend0["send"] = "uncertain"
            st["send_uncertain"] = True
            save_state(cwd, st)
            return {"outcome": "SENT", "dispatch_id": a.dispatch_id, "supplement": True, "send_unconfirmed": True,
                    "note": "上次補證可能已送達，先 collect 對帳" + ("；Goal authority 已發出送出權，研究派發不接受 --resend"
                                                                    if research else "；確定沒送出才加 --resend")}, 0
        why = cooldown_gate()  # 還原 backup、刪舊補證紀錄之前先過冷卻：冷卻拒絕時 state 位元組不變，舊的 uncertain 對帳依據才不會被抹掉
        if why:
            return _later(a.dispatch_id, why, phase=st["expected_phase"]), 3
        gated = True
        if attempt and attempt.get("state") == "reserved":  # 先結 authority 再改 owner：中途中止時重來仍可對帳
            _web_core.mark_research_supplement(st, attempt, "not_sent", reason="restart_before_send_claim")
        st.update(**pend0["backup"])
        if not proven_unsent:
            st["transport_trace_incomplete"] = True  # 先前可能已送達，重送會覆蓋同世代的紀錄
        st["supplements"].pop()
        st["pending"] = None
        save_state(cwd, st)
    exp, fin = st["expected_phase"], st.get("finished")
    if st.get("ack_pending") or st.get("pending"):
        raise SeatError("上一則回覆或補證還沒處理完；先 collect")
    if a.phase in (None, exp):
        kind, phase = "evidence", exp
        if st["awaiting"] == "format":
            raise SeatError("這個派發在等格式修正：請用 supplement --format-repair（補證額度不受影響）")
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
    try:
        raw_bytes = Path(a.evidence_file).read_bytes()
        raw = raw_bytes.decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:  # 打錯檔名是呼叫端的錯，不是席位故障
        raise SeatError(f"讀不到參數檔 {a.evidence_file}：{exc}")
    attach = _attachments(a)
    why = None if gated else cooldown_gate()  # 先於寫訊息檔、pending、supplements 與 state 存檔：拒絕送出時不留下已補證的次數與意圖（--resend 路徑已在還原前過閘，不重複預約）
    if why:
        return _later(a.dispatch_id, why, phase=exp), 3
    gen = len(st["supplements"]) + 1
    sid = f"{a.dispatch_id}-s{gen}"
    msg_obj = {"protocol": PROTOCOL, "kind": "SLE_COUNCIL_SUPPLEMENT", "dispatch_id": a.dispatch_id, "supplement_id": sid,
               "prior_response_id": st["collected"][-1], "phase": phase,
               "head_sha": st["request"]["head_sha"], "sle_sha": st["request"]["sle_sha"]}
    with _web_core.gateway_dispatch_context(st.get("research_run")):  # CAS 根由本派發的研究 run 決定
        input_digests = _web_core.input_digests(a)
    input_digests[str(Path(a.evidence_file).resolve())] = hashlib.sha256(raw_bytes).hexdigest()  # 內文與宣告雜湊同一次讀取；來源之後變動由 capture_transport 擋下
    msg_obj["attachments"] = [{"name": Path(path).name, "sha256": digest} for path, digest in input_digests.items()]
    scope = ""
    if st["request"]["command"] == COMPOSITE:  # 合併派發：只要求指定的 component；其餘已收到或本次不處理
        rest = [n for n in COMPONENTS if n not in comps]
        retained_ = [n for n in rest if n in (st.get("retained") or {})]
        msg_obj.update(components=comps, retained_components=retained_)
        want = "、".join(f"`results.{n}`" for n in comps)
        scope = (f"\n\n本次補證只要求 {want}（回程必須逐項出現）；" + (f"{'、'.join(retained_)} 已收到有效結果，不需重做；" if retained_ else "")
                 + (f"{'、'.join(n for n in rest if n not in retained_)} 本次不處理；" if len(retained_) != len(rest) else "")
                 + "回程 `results` 不必再帶其餘項（帶了也不採用）。回程仍須是完整 envelope（身分欄位、status、reviewer）加上述 results。")
    body = ("SLE_COUNCIL_SUPPLEMENT\n" + json.dumps(msg_obj, ensure_ascii=False, indent=2)
            + "\n\n請在回程 JSON 原值回顯 supplement_id。" + scope + "\n\n補充資料：\n" + raw)
    if a.inventory_file:
        body += "\n\n" + _inv(a)
    _web_core.check_research_supplement(cwd, st, a, body, SeatError, exposure=(kind == "evidence" and phase == "independent"))
    msg = cdir(cwd) / "web" / f"{a.dispatch_id}.supplement{gen}.md"
    msg.write_text(body, encoding="utf-8", newline="\n")
    try:  # 讀進本文的位元組與宣告雜湊同一份；來源在 capture 時已變就整個不送（此時 state 與 authority 都還沒動）
        with _web_core.gateway_dispatch_context(st.get("research_run")):
            supplement_objects = _web_core.capture_transport(a.dispatch_id, body, input_digests, "chatgpt-web", sid)
    except (OSError, ValueError) as exc:
        return {"outcome": "UNAVAILABLE", "dispatch_id": a.dispatch_id,
                "reason": f"evidence_changed_before_send: {exc}", "note": "未呼叫 provider"}, 3
    # 先把「送出意圖」寫進 state 再呼叫橋接：送達不確定也算已補證（次數、世代、期限都已轉移），不當它沒發生
    if kind == "cross_review":
        st["independent_finished"] = fin
    backup = {"finished": fin, "expected_phase": exp, "awaiting": st["awaiting"], "deadline": st["deadline"],
              "cross_used": st["cross_used"], "last_need": st["last_need"], "chain_bytes": st.get("chain_bytes")}
    if st.get("chain_bytes") is not None:  # 送出位元組累計（含附件）；送出失敗回滾時隨 backup 還原
        st["chain_bytes"] += _send_bytes(body, attach, st.get("research_run"))
    st["supplements"].append({"kind": kind, "file": str(msg), "sha256": hashlib.sha256(msg.read_bytes()).hexdigest(),
                              "input_digests": input_digests,
                              "transport_evidence_objects": supplement_objects,
                              "ts": now(), "after_reply": st["collected"][-1], "supplement_id": sid, "send": "intent", "backup": backup,
                              **({"components": comps} if comps else {})})
    st["pending"] = {"kind": kind, "supplement_id": sid, "send": "intent", "backup": backup}
    st.update(finished=None, expected_phase=phase, awaiting="reply", last_need=None, cross_used=st["cross_used"] or kind == "cross_review",
              deadline=time.time() + 60 * (a.timeout_min or DEFAULT_TIMEOUT_MIN))
    save_state(cwd, st)
    effect = None

    def undo(reason: str | None = None) -> None:
        # authority 先結（未取得送出權不需理由；已取得送出權必須是可證明的送出前失敗），再退 owner 轉移
        if effect:
            _web_core.mark_research_supplement(st, effect, "not_sent", reason=reason)
        st.update(**backup)
        st["supplements"].pop()
        st["pending"] = None
        save_state(cwd, st)

    try:
        with _web_core.gateway_dispatch_context(st.get("research_run")):
            effect = _web_core.reserve_research_supplement(st, sid, "chatgpt-web", supplement_objects)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        undo()
        return {"outcome": "UNAVAILABLE", "dispatch_id": a.dispatch_id,
                "reason": f"goal_supplement_reservation_failed:{exc}"}, 3
    if effect:
        st["supplements"][-1]["attempt"] = st["pending"]["attempt"] = effect["attempt"]
        save_state(cwd, st)
    try:
        with _web_core.gateway_dispatch_context(st.get("research_run")):
            _web_core.verify_transport(a.dispatch_id, supplement_objects)
            staged = _web_core.stage_transport(a.dispatch_id, supplement_objects, f"{sid}-a{effect['attempt']}" if effect else sid)
    except (OSError, ValueError) as exc:
        undo()
        return {"outcome": "UNAVAILABLE", "dispatch_id": a.dispatch_id,
                "reason": f"evidence_changed_before_send: {exc}"}, 3
    message = staged.get(f"transport://chatgpt-web/{a.dispatch_id}/{sid}", str(msg))
    if staged:  # bridge 只讀 CAS 落出的唯讀副本，不再開可變原路徑
        attach = ["--attach", *(staged[str(Path(f).resolve())] for f in attach[1:])] if attach else []
    argv = ["send", *_ref(st), "--message", message, *attach, "--mention", PLUGIN]
    if a.ack_human:  # 預設不吞插話：橋接會回 human_input，由主代理讀過再帶 --ack-human
        argv.append("--ack-human")
    try:
        _web_core.claim_research_supplement(st, effect)  # 唯一的送出權：同一 attempt 只發一次
    except (OSError, ValueError) as exc:
        undo()
        return {"outcome": "UNAVAILABLE", "dispatch_id": a.dispatch_id,
                "reason": f"goal_supplement_claim_failed:{exc}"}, 3
    res = _clean(_transport_call(argv, st["bridge_cwd"], 660))
    intact = _web_core.verify_staged(staged, supplement_objects)
    err = str(res.get("error", ""))
    cool = cooldown_update(res) if TRANSIENT.match(err) and res.get("status") == "error" else {}  # send 階段的 429／5xx／逾時也先更新冷卻
    # 只有橋接契約明示「送出前」的結果算沒送出：插話擋下、帶 http 429／5xx 且沒有 conv_url。其餘（含未知錯誤）一律視同可能已送達
    presend = res.get("status") == "human_input" or _presend(res, research)  # d21f3b9: an interjection never sent the message
    if not presend or not intact:
        uncertain = res.get("status") != "sent" or not intact
        if uncertain:
            _web_core.mark_research_supplement(st, effect, "send_uncertain", integrity_failed=not intact,
                                               reason=None if intact else "staged_transport_bytes_changed")
        st["supplements"][-1]["send"] = st["pending"]["send"] = "uncertain" if uncertain else "sent"
        st["send_uncertain"] = st["send_uncertain"] or uncertain
        save_state(cwd, st)
        out = {"outcome": "SENT", "dispatch_id": a.dispatch_id, "supplement": True, "kind": kind, "supplement_id": sid}
        if uncertain:
            out["send_unconfirmed"] = True
        if not intact:
            out["transport_integrity_failed"] = True
        return out, 0
    # 明確沒送出（插話擋下或送出前的 429／5xx）：把轉移整個退回，補證次數不算
    undo(f"bridge_{res.get('status')}:{err}")
    if res.get("status") == "human_input":
        return {"outcome": "HUMAN_INPUT", "dispatch_id": a.dispatch_id, "human_turns": res.get("human_turns"),
                "note": "補證前使用者在網頁插話；先納入再帶 --ack-human 重跑 supplement"}, 2
    reason = f"supplement_send_{res.get('status')}:{res.get('error', '')}"
    if TRANSIENT.match(err):  # http 429／5xx 發生在橋接送出之前：什麼都沒送出，轉移已退回，稍後原樣重跑
        return {"outcome": "RETRY_LATER", "dispatch_id": a.dispatch_id, "reason": reason, "phase": exp, **cool}, 3
    if kind == "cross_review":  # 辯論送不出去不推翻首輪結果，也不寫第二筆終態
        return {"outcome": "UNAVAILABLE", "dispatch_id": a.dispatch_id, "reason": reason, "phase": "cross_review"}, 3
    return finish(cwd, st, "UNAVAILABLE", 3, "unavailable", reason=reason)


@contextlib.contextmanager
def _locked(cwd: Path, did: str):
    """同一派發同一時間只讓一個 dispatch／collect／supplement 動 state（非阻塞；拿不到 yield False）。"""
    p = state_file(cwd, did).with_suffix(".lock")
    p.parent.mkdir(parents=True, exist_ok=True)
    with _lock_file(p) as got:
        yield got


@contextlib.contextmanager
def _lock_file(p: Path):
    """Use the shared provider-neutral OS file lock."""
    with _web_core.file_lock(p, SeatEnvError) as acquired:
        yield acquired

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
            return -1  # 啟動中就被殺、pid 沒落地：保守當成可能有孤兒，30 分鐘內擋著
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
        return _web_core.run_locked(a, error_type=SeatError, state_path_fn=state_file, lock=_locked,
                                    holder_pid=_holder_pid, orphan=_orphan_bridge,
                                    orphan_note="上次被強殺時橋接行程可能還活著（pid＝-1 表示啟動中就被殺、pid 沒落地），可能還會送出訊息；先確認該 pid 真的是橋接行程（命令列含 gpt_consult／ego-browser，pid 可能被別的程式重用），確定它已不存在就刪掉 <id>.bridge，再重跑",
                                    tracking=_tracking_bridge,
                                    handler=fn)
    return run

def cmd_dispatch(a: argparse.Namespace) -> tuple[dict, int]:
    a.policy_seat = "chatgpt"
    why = _web_core.authorize_dispatch(a, a.policy_seat)
    if why:
        return {"outcome": "ERROR", "error": f"policy_denied: {why}"}, 4
    prep = _prep(a)  # 先驗證：沒推送、參數錯、cwd 不對都在這裡就停，不碰檔案系統
    cwd = Path(a.cwd)
    why = cooldown_gate()  # 所有 dispatch 的 send 都過冷卻；在建 state、寫 X.successor、寫 dispatch_start 之前檢查，冷卻中什麼都不建
    if why:
        return _later(a.dispatch_id, why), 3
    return _web_core.run_dispatch(a, lock=_locked, holder_pid=_holder_pid,
                                  tracking=_tracking_bridge, handler=lambda: _send(a, prep))


cmd_collect = _with_lock(_collect)
cmd_supplement = _with_lock(_supplement)


def cmd_status(a: argparse.Namespace) -> tuple[dict, int]:
    cwd = Path(a.cwd)
    rows, open_ids = _web_core.status_rows(cwd, load=load_state, send_state=send_state_of, lock=_locked, expected_seat=SEAT)
    if a.dispatch_id:
        rows = [row for row in rows if row.get("dispatch_id") == a.dispatch_id]
        open_ids = [dispatch_id for dispatch_id in open_ids if dispatch_id == a.dispatch_id]
    cool = _cool_load()
    return {"outcome": "STATUS", "dispatches": rows,
            "cooldown": {"next_read_at": _iso(_f(cool["next_read_at"])) if _f(cool.get("next_read_at")) else None,
                         "transient_n": cool.get("transient_n", 0)}, "open": open_ids}, 0

def cmd_probe(a: argparse.Namespace) -> tuple[dict, int]:
    b = find_bridge()
    return {"outcome": "PROBE", "seat": SEAT, "ready": b is not None, "bridge": str(b) if b else None}, 0 if b else 3


# ---------- self-check（不碰真實 ChatGPT；橋接以 fake 取代）----------


class _Boom(Exception):
    """模擬程序在 ack 當下被殺。"""


def _self_check() -> int:
    global bridge, ensure_pushed, make_check_ref, _prep, cooldown_gate
    import shutil
    import tempfile

    import atexit

    import check_goal_ledger
    import council
    import council_stats
    import wait_council
    _recovery_action_self_check()
    _web_core.self_check()
    import web_seat
    from types import SimpleNamespace

    _probe_run, _probe_timeout = web_seat.subprocess.run, []
    _real_dispatch_authorizer = _web_core.authorize_dispatch
    _saved_policy_env = {k: os.environ.pop(k, None) for k in (
        "SLE_POLICY_SHA", "SLE_POLICY_STAGE", "SLE_POLICY_COMMAND", "SLE_POLICY_HOST",
        "SLE_POLICY_RUN_ID", "SLE_RESOURCE_OBSERVATION")}
    _prep_before_auth, _cooldown_before_auth = _prep, cooldown_gate
    try:
        _prep = lambda *_: (_ for _ in ()).throw(AssertionError("_prep ran before policy denial"))
        cooldown_gate = lambda: (_ for _ in ()).throw(AssertionError("cooldown ran before policy denial"))
        denied, rc = cmd_dispatch(SimpleNamespace(cwd=str(Path(tempfile.gettempdir()).resolve()), command="review"))
        assert rc == 4 and denied["outcome"] == "ERROR" and "scripts/web_seat.py" in denied["error"]
    finally:
        _prep, cooldown_gate = _prep_before_auth, _cooldown_before_auth
        for _k, _v in _saved_policy_env.items():
            if _v is not None:
                os.environ[_k] = _v
    _web_core.authorize_dispatch = lambda *_: None  # Transport lifecycle tests bypass the separately tested policy boundary.
    try:
        def _slow_probe(*args, **kwargs):
            _probe_timeout.append(kwargs.get("timeout"))
            raise web_seat.subprocess.TimeoutExpired(args[0], kwargs["timeout"])
        web_seat.subprocess.run = _slow_probe
        assert web_seat._probe(Path("slow-seat"))["status"] == "unknown" and not web_seat._ready(Path("slow-seat")) \
            and _probe_timeout == [web_seat.PROBE_TIMEOUT_S, web_seat.PROBE_TIMEOUT_S], \
            f"web seat probe timeout must fail closed at {web_seat.PROBE_TIMEOUT_S}s: {_probe_timeout}"
        web_seat.subprocess.run = lambda *args, **kwargs: SimpleNamespace(returncode=3, stdout='{"ready":true}')
        assert web_seat._probe(Path("failed-seat"))["status"] == "unknown", "nonzero probe with ready-looking output is unknown"
        web_seat.subprocess.run = lambda *args, **kwargs: SimpleNamespace(returncode=3, stdout='{"ready":false,"reason":"bridge_missing"}')
        assert web_seat._probe(Path("missing-seat"))["status"] == "unavailable", "valid not-ready probe is unavailable"
        for _invalid in ('{"ready":"false"}', '{"ready":1}', '{"ready":null}'):
            web_seat.subprocess.run = lambda *args, _stdout=_invalid, **kwargs: SimpleNamespace(returncode=0, stdout=_stdout)
            assert web_seat._probe(Path("invalid-seat"))["status"] == "unknown", f"non-boolean ready must stay unknown: {_invalid}"
        web_seat.subprocess.run = lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout='{"ready":true}')
        assert web_seat._probe(Path("healthy-seat"))["status"] == "ready" and web_seat._ready(Path("healthy-seat")), \
            "successful probe JSON must remain usable"
    finally:
        web_seat.subprocess.run = _probe_run

    real_uniform0 = random.uniform
    cool_dir = tempfile.mkdtemp(prefix="sle-cool-")  # 冷卻檔一律指向暫存目錄：自檢不碰使用者的 ~/.chatgpt-consult
    os.environ["SLE_WEB_COOLDOWN_DIR"] = cool_dir
    atexit.register(shutil.rmtree, cool_dir, True)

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
                            sle_repo="sleepeeee/sle", sle_sha=sha("c"), mission="m", task="t", stage="review", change="ch",
                            round=1, focus="f", authorized_repo=None, phase="independent", prior_id=None,
                            context_file=None, timeout_min=None, repo_dir=None, cwd=None, inventory_file=None,
                            ack_human=False, evidence_file=None, inventory_inline=False, attach=None, sle_repo_dir=None, retry=False, give_up=False, replay=False, resend=False,
                            continue_from=None)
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
    # 附件型證據（2026-12-01 真實 Web 往返發現：研究證據是本地附件，原協議只認授權 SHA 下的倉庫檔，GPT 回程被判 INVALID）
    att_req = dict(req, attachments=[{"name": "criteria.md", "sha256": "ab" * 32}])
    att_evid = {"source_type": "uploaded_attachment", "path": "C:/x/criteria.md", "lines": "1", "sha256": "AB" * 32}
    evp = lambda rq, evid: [x for x in validate(dict(r, findings=[good_finding(severity="Major", evidence=evid)]), rq) if x.startswith("finding_evidence")]
    assert evp(att_req, att_evid) == [], "附件型證據：名稱與雜湊對得上派發附件就接受（雜湊大小寫不分）"
    for label, rq, evid in (("雜湊不符", att_req, dict(att_evid, sha256="cd" * 32)), ("檔名不符", att_req, dict(att_evid, path="other.md")),
                          ("派發沒有附件", req, att_evid), ("缺雜湊", att_req, {k: v for k, v in att_evid.items() if k != "sha256"})):
        assert evp(rq, evid) == ["finding_evidence_attachment_unmatched"], f"附件型證據必須拒絕：{label}"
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
        rows_in = [{"path": "C:/p/.rsx/decisions/行\u2028名-a.md", "bytes": 1}, {"path": "C:/p/.rsx/run/council/x.log", "bytes": 2},
                   {"path": "C:\\p\\.rsx\\run\\council\\y.log", "bytes": 3}]  # 兩種斜線都要認得
        inv.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in rows_in) + "\n", encoding="utf-8")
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
    for k in set(REQUIRED) | set(req) | {"strategic_findings", "supplement_id", "continuation", "prior_dispatch_id", "results"}:
        assert f"`{k}`" in doc, f"2j 契約文件缺欄位 {k}（欄位存在性檢查；語意同步靠上面的突變項）"
    for lit in (COMPOSITE, "continued-conversation", "results.review", "results.drift_hunt"):
        assert lit in doc, f"2j 契約文件缺字面值 {lit}"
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
        import sle_policy
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ):
            cwd = Path(td)
            ns.cwd = td
            (cwd / ".rsx").mkdir()
            config = cwd / "global.json"
            config.write_text(json.dumps({"consent": {"web_transfer": "allow"},
                "council": {"dispatch": {"chatgpt": {"plan":"merged","ship":"merged","review":"split","drift_hunt":"split","muse":"split"}}}}), encoding="utf-8")
            os.environ["SLE_POLICY_GLOBAL"] = str(config)
            os.environ.pop("SLE_POLICY_SET", None)
            os.environ.pop("SLE_RESOURCE_OBSERVATION", None)
            os.environ["SLE_POLICY_RUN_ID"] = "chatgpt-selfcheck"
            os.environ["SLE_POLICY_SHA"] = sle_policy.lock(cwd, "chatgpt-selfcheck", host="codex")["sha"]

            def run(cmd: str, **kw):
                if not kw.pop("keep_cool", False):
                    _cool_file().unlink(missing_ok=True)  # 既有測項不關心冷卻：每次呼叫前歸零；冷卻測項帶 keep_cool=True
                a = argparse.Namespace(**{**vars(ns), **kw})
                if cmd == "dispatch" and "stage" not in kw:
                    a.stage = "ship" if a.command == "review+drift_hunt" else a.command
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
            receipt = st["supplements"][0]
            assert receipt["sha256"] == hashlib.sha256(Path(receipt["file"]).read_bytes()).hexdigest()
            assert receipt["input_digests"][str(evf.resolve())] == hashlib.sha256(evf.read_bytes()).hexdigest()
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
            assert load_state(cwd, did)["transport_trace_incomplete"]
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
            # 3g2 送件回合已不在目前分支 → 帶原因立即結束，不當一般等待
            did = started()
            script["read"] = {"status": "pending", "error": "target_turn_missing"}
            out, code = col(did)
            assert out["outcome"] == "UNAVAILABLE" and code == 3 and out["reason"] == "bridge_target_turn_missing", out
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

            # ===== chatgpt-seat-conversation-reuse：讀取節流、接續同一對話、合併派發 =====
            # 全部走上面的假橋接；冷卻檔指向暫存目錄（cool_dir）。沒有任何一項碰真實 ChatGPT 或真實橋接。
            script["done"] = {"status": "ok"}
            real_home_cf = Path.home() / ".chatgpt-consult" / f"sle-cooldown.{SEAT}.json"
            home_before = real_home_cf.stat().st_mtime_ns if real_home_cf.exists() else None
            assert _cool_file().parent == Path(cool_dir), "N0 冷卻檔要指向暫存目錄"
            cf = _cool_file
            cool = lambda: json.loads(cf().read_text(encoding="utf-8"))
            set_cool = lambda secs, **kw: cf().write_text(json.dumps({"next_read_at": time.time() + secs, **kw}), encoding="utf-8")
            n_reads = lambda: [c[0] for c in calls].count("read")
            sent_ok = {"status": "sent", "conv_url": "https://chatgpt.com/c/x"}
            real_uniform = random.uniform
            random.uniform = lambda a_, b_: 1.0  # 退避數學要可預測；jitter 範圍另測

            # --- A 讀取節流 ---
            # A1 429 之後冷卻：collect（含別的派發）不進橋接、回 PENDING＋reason=cooldown＋retry_at；到期後放行
            dA, dB = started(), started()
            script["read"] = {"status": "error", "error": "http_429"}
            out, code = col(dA)
            assert out["outcome"] == "PENDING" and out["retry_at"] and cool()["transient_n"] == 1 and cool()["next_read_at"] > time.time() + 50, out
            n0 = len(calls)
            out, code = col(dB, keep_cool=True)
            assert out["outcome"] == "PENDING" and out["reason"] == "cooldown" and out["retry_at"] and code == 0 and len(calls) == n0, "A1 冷卻跨派發共用、不進橋接"
            assert load_state(cwd, dA)["read_stats"]["r429"] == 1 and load_state(cwd, dA)["read_stats"]["read"] == 1, "A1 read_stats"
            set_cool(-1)
            script["read"] = {"status": "pending"}
            assert col(dB, keep_cool=True)[0]["outcome"] == "PENDING" and len(calls) == n0 + 1, "A1 冷卻到期後放行"
            # A2 不同 --cwd 共用同一冷卻檔；dispatch 冷卻中回 RETRY_LATER、什麼都沒建
            with tempfile.TemporaryDirectory() as td2:
                set_cool(100)
                n_json = len(list((cdir(cwd) / "web").glob("*.json")))
                out, code = run("dispatch", cwd=td2, keep_cool=True)
                assert out["outcome"] == "RETRY_LATER" and code == 3 and out["retry_at"] and not (Path(td2) / ".rsx").exists(), out
                assert len(list((cdir(cwd) / "web").glob("*.json"))) == n_json, "A2 冷卻中的 dispatch 不得建 state"
                out, _ = run("dispatch", cwd=td2, keep_cool=True, continue_from=dA)
                assert out["outcome"] == "RETRY_LATER" and not (Path(td2) / ".rsx").exists() and load_state(cwd, dA)["successor"] is None, "A2 接續也先過冷卻，且不寫 successor"
            # A3 supplement 冷卻中：RETRY_LATER，沒寫訊息檔、pending、supplements、state
            dN = started()
            rd("rA3", dN, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(dN)
            before_bytes = state_file(cwd, dN).read_bytes()
            script["send"] = sent_ok
            set_cool(100)
            n0 = len(calls)
            out, code = run("supplement", dispatch_id=dN, evidence_file=str(evf), phase=None, keep_cool=True)
            assert out["outcome"] == "RETRY_LATER" and code == 3 and len(calls) == n0, out
            assert state_file(cwd, dN).read_bytes() == before_bytes and not list((cdir(cwd) / "web").glob(f"{dN}.supplement*")), "A3 沒寫訊息檔／state"
            assert load_state(cwd, dN)["pending"] is None and not load_state(cwd, dN)["supplements"], "A3"
            # A4 純本地操作不被冷卻擋：DUPLICATE、--give-up、有已存回覆的 replay、_ack
            dO = started()
            rd("rA4", dO)
            col(dO)
            dG = started()
            rd("rA4g", dG, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(dG)
            set_cool(100)
            n0 = len(calls)
            assert col(dO, keep_cool=True)[0]["outcome"] == "DUPLICATE", "A4 DUPLICATE 不過冷卻"
            assert col(dG, give_up=True, keep_cool=True)[0]["outcome"] == "INCOMPLETE", "A4 --give-up 不過冷卻"
            assert col(dO, replay=True, keep_cool=True)[0]["outcome"] == "COMPLETE" and len(calls) == n0, "A4 有已存回覆的 replay 不進橋接"
            st_ack = load_state(cwd, dO)
            st_ack["ack_pending"] = {"reply_id": "rA4", "human_ids": []}
            assert _settle(cwd, st_ack) and calls[-1][0] == "done", "A4 _ack 不過冷卻"
            # A5 TRACE=0：需橋接的 replay 冷卻中／暫時性錯誤回 PENDING，不落入 RESULT_LOST／DUPLICATE；之後自動續播
            os.environ["SLE_COUNCIL_TRACE"] = "0"
            try:
                dR = started()
                rd("rA5", dR)
                txt5 = script["read"]["reply_text"]
                script["done"] = [{"status": "error"}, {"status": "ok"}]
                out, _ = col(dR)
                assert out["outcome"] == "COMPLETE" and out["ack_pending"], out
                set_cool(100)
                n0 = len(calls)
                out, code = col(dR, keep_cool=True)
                st5 = load_state(cwd, dR)
                assert out["outcome"] == "PENDING" and out["reason"] == "cooldown" and out["retry_at"] and not st5["ack_pending"] and st5["replay_pending"] and len(calls) == n0 + 1 and calls[-1][0] == "done", (out, calls[-1])
                script["read"] = {"status": "error", "error": "http_429"}
                out, code = col(dR)  # 沒帶 --replay：replay_pending 自動續播（不是 DUPLICATE）；暫時性錯誤仍回 PENDING
                assert out["outcome"] == "PENDING" and out["retry_at"] and out["outcome"] != "RESULT_LOST" and load_state(cwd, dR)["replay_pending"], out
                script["read"] = {"status": "ok", "fresh": False, "reply_id": "rA5", "human_turns": [], "reply_text": txt5}
                out, code = col(dR)
                assert out["outcome"] == "COMPLETE" and out["recovered"] and out["score"] == 8 and not load_state(cwd, dR)["replay_pending"], out
                assert col(dR)[0]["outcome"] == "DUPLICATE", "A5 續播成功後旗標已清"
                dR2 = started()  # 確定性的內容不符才 RESULT_LOST（既有 3t 同款）
                rd("rA5b", dR2)
                script["done"] = [{"status": "error"}, {"status": "ok"}]
                col(dR2)
                script["read"] = {"status": "ok", "fresh": False, "reply_id": "rA5b", "human_turns": [], "reply_text": "換成別的內容"}
                assert col(dR2)[0]["outcome"] == "RESULT_LOST", "A5 內容不符仍是 RESULT_LOST"
            finally:
                os.environ.pop("SLE_COUNCIL_TRACE", None)
                script["done"] = {"status": "ok"}
            # A6 --retry：冷卻中先檢查、不重開（state、log 都不動）；冷卻後可收逾期的完整回程；期限不重設
            dT = started()
            script["read"] = {"status": "error", "error": "http_429"}
            for _ in range(MAX_READ_ERRORS):
                out, _c = col(dT)
            assert out["outcome"] == "UNAVAILABLE", out
            st = load_state(cwd, dT)
            st["deadline"] = time.time() - 5
            save_state(cwd, st)
            old_deadline, n_rows, bytes_before = st["deadline"], len(rows()), state_file(cwd, dT).read_bytes()
            set_cool(100)
            n0 = len(calls)
            out, code = col(dT, retry=True, keep_cool=True)
            assert out["outcome"] == "PENDING" and out["reason"] == "cooldown" and len(calls) == n0 and len(rows()) == n_rows, out
            assert state_file(cwd, dT).read_bytes() == bytes_before and load_state(cwd, dT)["finished"], "A6 冷卻中 --retry 不動 state"
            set_cool(-1)
            rd("rA6", dT)
            out, code = col(dT, retry=True, keep_cool=True)
            assert out["outcome"] == "COMPLETE" and out["late"] and load_state(cwd, dT)["deadline"] == old_deadline, "A6 冷卻後 --retry 收逾期完整回程，期限不重設"
            # A6b 逾期且冷卻中：不讀橋接、不終結（冷卻優先）；冷卻後仍 pending 才依 late 規則 timeout
            dU = started()
            st = load_state(cwd, dU)
            st["deadline"] = time.time() - 1
            save_state(cwd, st)
            set_cool(100)
            n0 = len(calls)
            out, _ = col(dU, keep_cool=True)
            assert out["outcome"] == "PENDING" and out["reason"] == "cooldown" and len(calls) == n0 and not load_state(cwd, dU)["finished"], out
            set_cool(-1)
            script["read"] = {"status": "pending"}
            assert col(dU, keep_cool=True)[0]["reason"] == "timeout", "A6b 冷卻後才依 late 規則"
            # A7 send 階段與 late 的 429 也更新冷卻
            script["send"] = {"status": "error", "error": "http_429"}
            out, code = run("dispatch")
            assert out["outcome"] == "UNAVAILABLE" and cool()["transient_n"] == 1 and out.get("retry_at"), out
            dL = started()
            st = load_state(cwd, dL)
            st["deadline"] = time.time() - 1
            save_state(cwd, st)
            script["read"] = {"status": "error", "error": "http_429"}
            out, _ = col(dL)
            assert out["outcome"] == "UNAVAILABLE" and cool()["transient_n"] == 1, "A7 late 的 429 也更新冷卻"
            # A8 退避數學：指數、上限、retry_after 取較大者、jitter 範圍、transient_n 只在沒人延長冷卻時歸零
            cf().unlink(missing_ok=True)
            e429 = {"status": "error", "error": "http_429"}
            for n, want in ((1, 60), (2, 120), (3, 240), (4, 480), (5, 600), (6, 600)):
                cooldown_update(e429)
                assert cool()["transient_n"] == n and abs(cool()["next_read_at"] - time.time() - want) < 5, (n, cool())
                set_cool(-1, transient_n=n)
            cooldown_update(dict(e429, retry_after=900))
            assert cool()["next_read_at"] - time.time() > 890, "A8 retry_after 較大要採用"
            cf().unlink(missing_ok=True)
            assert cooldown_gate() is None and cooldown_gate() is not None, "A8 最小間隔預約"
            c0 = cool()
            c0["transient_n"] = 3
            cf().write_text(json.dumps(c0), encoding="utf-8")
            cooldown_update({"status": "ok"})
            assert cool()["transient_n"] == 0, "A8 成功且沒人延長冷卻：歸零"
            cf().unlink(missing_ok=True)
            cooldown_gate()
            cooldown_update(e429)  # 別的派發在期間累計退避
            cooldown_update({"status": "ok"})
            assert cool()["transient_n"] == 1, "A8 別人剛延長的退避不能被成功讀取清掉"
            random.uniform = real_uniform
            for _ in range(30):
                set_cool(-1, transient_n=0)
                cooldown_update(e429)
                assert 44 <= cool()["next_read_at"] - time.time() <= 76, "A8 jitter 範圍 0.75–1.25"
            random.uniform = lambda a_, b_: 1.0
            for bad_c in ("not json", "[]", '{"next_read_at": "x", "transient_n": "y"}'):  # 壞檔不崩
                cf().write_text(bad_c, encoding="utf-8")
                cooldown_gate()
                cooldown_update(e429)
            # A9 真正的多行程：6 個行程同時過閘，只有一個放行；冷卻鎖被占住時保守回 cooldown_lock、寫不回時警示
            cf().unlink(missing_ok=True)
            gate_worker = ("import sys, time\nsys.path.insert(0, sys.argv[1])\nimport chatgpt_seat as c\n"
                           "while time.time() < float(sys.argv[2]):\n    time.sleep(0.005)\nprint('GO' if c.cooldown_gate() is None else 'WAIT')\n")
            t_go = str(time.time() + 3)
            ps = [subprocess.Popen([sys.executable, "-c", gate_worker, str(Path(__file__).parent), t_go], stdout=subprocess.PIPE, text=True) for _ in range(6)]
            res_go = [p_.communicate()[0].strip() for p_ in ps]
            assert res_go.count("GO") == 1 and res_go.count("WAIT") == 5, f"A9 兩個以上行程同時進橋接：{res_go}"
            cool_holder = ("import sys, time\nsys.path.insert(0, sys.argv[1])\nimport chatgpt_seat as c\n"
                           "with c._cool_lock() as ok:\n    print('GOT' if ok else 'NO', flush=True)\n    time.sleep(40)\n")
            ch = subprocess.Popen([sys.executable, "-c", cool_holder, str(Path(__file__).parent)], stdout=subprocess.PIPE, text=True)
            try:
                assert ch.stdout.readline().strip() == "GOT"
                t0_ = time.time()
                why = cooldown_gate()
                assert why and why[0] == "cooldown_lock" and 2 < time.time() - t0_ < 10, f"A9 鎖被占：有界重試後保守回冷卻 {why}"
                upd = cooldown_update(e429)
                assert upd["warnings"] == ["cooldown_write_failed"] and upd["retry_at"], "A9 寫不回要警示且仍給 retry_at"
            finally:
                ch.kill()
                ch.wait()
            # A10 冷卻檔存在不影響 status.open；status 帶 read_stats 與冷卻資訊
            with tempfile.TemporaryDirectory() as td3:
                script["send"] = sent_ok
                out, _ = run("dispatch", cwd=td3)
                d3 = out["dispatch_id"]
                rd_ = {"status": "ok", "fresh": True, "reply_id": "rA10", "human_turns": [], "reply_text": reply(load_state(Path(td3), d3)["request"])}
                script["read"] = rd_
                assert run("collect", cwd=td3, dispatch_id=d3, wait_min=0)[0]["outcome"] == "COMPLETE"
                set_cool(100, transient_n=2)
                out, _ = run("status", cwd=td3, keep_cool=True)
                assert out["open"] == [] and out["cooldown"]["transient_n"] == 2 and out["dispatches"][0]["read_stats"]["read"] == 1, out
            assert _cool_file().resolve() != real_home_cf.resolve(), "A11 自檢的冷卻檔必須隔離在暫存目錄，不是使用者的（不比 mtime：同時有真實派發在用同一個桥接時 mtime 會合法變動）"

            # --- B 同一變更共用對話 ---
            CONT_RV = {"host": "chatgpt-web", "model": "GPT-X", "independence": "continued-conversation"}

            def crd(rid, did, **over):
                rd(rid, did, **{"continuation": True, "reviewer": CONT_RV, **over})

            def finished_x(**kw):  # 已 COMPLETE、可被接續的派發
                d_ = started(**kw)
                rd("rx-" + d_, d_)
                assert col(d_)[0]["outcome"] == "COMPLETE"
                return d_

            def cont(x, send=None, **kw):
                script["send"] = send or sent_ok
                return run("dispatch", continue_from=x, **kw)

            def fell_back(out, why, x=None):
                out = out[0] if isinstance(out, tuple) else out
                assert out["outcome"] == "SENT" and "--new" in calls[-1] and f"continue_fallback:{why}" in out["warnings"], (why, out, calls[-1])
                y_ = load_state(cwd, out["dispatch_id"])
                assert not y_["continues"] and "continuation" not in y_["request"] and "--ack-human" not in calls[-1], (why, y_["request"])
                if x:
                    assert load_state(cwd, x)["successor"] is None, "退回新對話不得寫 successor"

            # B1 接續成功：同 topic、不帶 --new、新 dispatch_id、successor／continues／prior_collected／chain_bytes
            X = finished_x()
            assert "continuation" not in rq(X), "B1 非接續請求不新增欄位（向下相容）"
            xs = load_state(cwd, X)
            out, code = cont(X)
            Y = out["dispatch_id"]
            assert out["outcome"] == "SENT" and out["continuation"] and out["continued_from"] == X and Y != X and code == 0, out
            assert "--new" not in calls[-1] and calls[-1][calls[-1].index("--topic") + 1] == xs["topic"] and "--ack-human" not in calls[-1], calls[-1]
            ys = load_state(cwd, Y)
            assert ys["continues"] == X and ys["request"]["continuation"] is True and ys["request"]["prior_dispatch_id"] == X and ys["send_state"] == "sent", ys["request"]
            assert load_state(cwd, X)["successor"] == Y and ys["prior_collected"] == ["rx-" + X] and ys["conv_url"] == xs["conv_url"], "B1 successor／prior_collected／沿用 conv_url"
            assert ys["chain_bytes"] > xs["chain_bytes"] and ys["chain_bytes"] - xs["chain_bytes"] < 20000, "B1 chain_bytes 繼承 X 再累加本次送出，不沿鏈重加"
            assert "continuation" in Path(ys["request_file"]).read_text(encoding="utf-8")
            start_rows = [r for r in rows() if r["dispatch_id"] == Y and r["status"] == "dispatch_start"]
            assert len(start_rows) == 1 and start_rows[0]["continuation"] is True and start_rows[0]["prior_dispatch_id"] == X and start_rows[0]["chain_bytes"] == ys["chain_bytes"], start_rows
            # B1b Y 讀到 X 的舊回覆＝PENDING（不被 stale_dispatch_id 毒殺成 INVALID）；延續輪回覆要回顯 continuation 與 independence
            script["read"] = {"status": "ok", "fresh": True, "reply_id": "rx-" + X, "human_turns": [], "reply_text": reply(rq(X))}
            out, _ = col(Y)
            assert out["outcome"] == "PENDING" and not load_state(cwd, Y)["finished"], ("B1b", out)
            crd("ry-" + Y, Y)
            out, code = col(Y)
            assert out["outcome"] == "COMPLETE" and out["continuation"] is True and out["prior_dispatch_id"] == X and "延續" not in out["report_markdown"], out
            ok_rows = [r for r in rows() if r["dispatch_id"] == Y and r["status"] == "ok"]
            assert ok_rows and ok_rows[0]["continuation"] is True and ok_rows[0]["independence"] == "continued-conversation", ok_rows
            assert load_state(cwd, Y)["chain_bytes"] > ys["chain_bytes"], "B1b 收回的回覆也累計 chain_bytes"
            # B1c 延續輪回覆缺或不符＝INVALID；非延續輪自稱 continuation=true 也 INVALID
            Y2 = cont(finished_x())[0]["dispatch_id"]
            rd("ry2", Y2)
            out, _ = col(Y2)
            assert out["outcome"] == "INVALID" and "continuation_not_echoed" in out["reason"] and "independence_not_continued" in out["reason"], out
            Y3 = cont(finished_x())[0]["dispatch_id"]
            crd("ry3", Y3, reviewer={"host": "chatgpt-web", "model": "GPT-X", "independence": "separate-conversation"})
            assert "independence_not_continued" in col(Y3)[0]["reason"], "B1c independence 不符"
            dN2 = started()
            rd("rn2", dN2, continuation=True)
            assert "continuation_claimed_without_request" in col(dN2)[0]["reason"], "B1c 非延續輪不得自稱延續"
            r_old = dict(r)
            assert validate(r_old, req) == [] and validate(dict(r_old, continuation=False), req) == [], "B1c 舊 fixture／缺欄位照常通過"
            creq = dict(req, continuation=True, prior_dispatch_id="x")
            assert validate(dict(r_old, continuation=True, reviewer=CONT_RV), creq) == [], "B1c 延續輪合格回覆"
            for ph in ("independent", "cross_review"):  # 補證、辯論的每一次回覆都要維持
                assert {"continuation_not_echoed", "independence_not_continued"} <= set(validate(dict(r_old, phase=ph), dict(creq, phase=ph))), ph
            # B1d 延續輪補證：每次回覆都要維持 continuation／independence，缺＝INVALID
            Y4 = cont(finished_x())[0]["dispatch_id"]
            crd("ry4a", Y4, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            assert col(Y4)[0]["outcome"] == "NEED_EVIDENCE"
            out, _ = sup(Y4)
            assert out["outcome"] == "SENT" and "--ack-human" not in calls[-1]
            rd("ry4b", Y4, supplement_id=out["supplement_id"])
            assert "continuation_not_echoed" in col(Y4)[0]["reason"], "B1d 補證回覆缺 continuation"
            # B2 每個不成立的條件各自退回新對話（含 warnings 原因）；新對話永遠安全
            X = finished_x()
            fell_back(cont(X, command="muse"), "command_not_continuable", X)
            fell_back(cont(X, change=""), "change_empty", X)
            fell_back(cont(X, change="other-change"), "change_mismatch", X)
            fell_back(cont(X, target_repo="o/other"), "target_repo_mismatch", X)
            fell_back(cont("review-nosuchid1"), "prior_not_found")
            script["send"] = {"status": "sent"}  # 沒 conv_url
            Xn = run("dispatch")[0]["dispatch_id"]
            rd("rn", Xn)
            col(Xn)
            fell_back(cont(Xn), "no_conv_url", Xn)
            Xt = finished_x()
            st = load_state(cwd, Xt)
            st["topic_unbound"] = True
            save_state(cwd, st)
            fell_back(cont(Xt), "topic_unbound", Xt)
            for k, v, why in (("ack_pending", {"reply_id": "x", "human_ids": []}, "prior_unsettled"), ("log_pending", [{"ts": "x"}], "prior_unsettled"),
                              ("pending", {"kind": "evidence", "supplement_id": "s", "send": "sent", "backup": {}}, "prior_unsettled"),
                              ("send_uncertain", True, "prior_unsettled"), ("chain_bytes", None, "chain_bytes_unknown"),
                              ("chain_bytes", CHAIN_MAX_BYTES, "chain_limit")):
                Xk = finished_x()
                st = load_state(cwd, Xk)
                st[k] = v
                save_state(cwd, st)
                fell_back(cont(Xk), why, Xk)
            Xw = started()  # 終態非 ok（INCOMPLETE）
            rd("rw", Xw, status="INCOMPLETE", score=None)
            col(Xw)
            fell_back(cont(Xw), "prior_not_ok", Xw)
            Xc = finished_x()  # 辯論階段失敗（cross_final 非 ok）
            script["send"] = sent_ok
            run("supplement", dispatch_id=Xc, evidence_file=str(evf), phase="cross_review")
            rd("rc", Xc, "亂碼，沒有 json")
            assert col(Xc)[0]["outcome"] == "INVALID"
            fell_back(cont(Xc), "prior_cross_failed", Xc)
            Xo = finished_x()
            orphan3 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            state_file(cwd, Xo).with_suffix(".bridge").write_text(json.dumps({"pid": orphan3.pid, "t": time.time()}), encoding="utf-8")
            fell_back(cont(Xo), "orphan_bridge", Xo)
            orphan3.kill()
            orphan3.wait()
            state_file(cwd, Xo).with_suffix(".bridge").unlink(missing_ok=True)
            Xl = finished_x()  # X 的鎖被占：prior_locked（不回 BUSY）
            with _locked(cwd, Xl) as got_l:
                assert got_l
                fell_back(cont(Xl), "prior_locked", Xl)
            Xs = finished_x()  # 已有有效 successor
            assert cont(Xs)[0]["continuation"]
            fell_back(cont(Xs), "has_successor")
            # B3 已交棒的 X 不能再被操作
            for bad_op, call_ in (("--retry", lambda: col(Xs, retry=True)), ("supplement", lambda: sup(Xs)),
                                  ("cross_review", lambda: run("supplement", dispatch_id=Xs, evidence_file=str(evf), phase="cross_review"))):
                try:
                    call_()
                    raise AssertionError(f"B3 有 successor 的 X 應拒絕 {bad_op}")
                except SeatError:
                    pass
            assert main(["collect", "--cwd", td, "--dispatch-id", Xs, "--retry"]) == 4, "B3 exit 4"
            # B4 human_input：不送出、Y 為 not_sent、無 dispatch_start、status.open 為空、successor 失效；--ack-human 重派傳遞，退回新對話不傳
            X = finished_x()
            hi = {"status": "human_input", "conv_url": "https://chatgpt.com/c/x", "human_turns": [{"id": "h1", "text": "等等"}]}
            out, code = cont(X, hi)
            Yh = [p.stem for p in (cdir(cwd) / "web").glob("*.json") if json.loads(p.read_text(encoding="utf-8")).get("continues") == X][0]
            sh = load_state(cwd, Yh)
            assert out["outcome"] == "HUMAN_INPUT" and code == 2 and out["human_turns"][0]["id"] == "h1", out
            assert sh["send_state"] == "not_sent" and sh["finished"]["outcome"] == "HUMAN_INPUT" and sh["finished"]["status"] == "not_sent", sh["finished"]
            assert not [r for r in rows() if r["dispatch_id"] == Yh], "B4 human_input 不留起始列"
            assert Yh not in run("status")[0]["open"] and load_state(cwd, X)["successor"] is None and _successors(cwd, X, load_state(cwd, X)) == [], "B4"
            out, _ = cont(X, ack_human=True)
            assert out["continuation"] and "--ack-human" in calls[-1], "B4 納入插話後 --ack-human 重派"
            X2 = finished_x()
            out, _ = cont(X2, change="other-change", ack_human=True)
            fell_back(out, "change_mismatch", X2)
            # B5 明確失敗：照現行 UNAVAILABLE 配對終態列、Y not_sent、回滾 successor；X 可再被接續。unknown 錯誤＝uncertain 且保留 successor
            X = finished_x()
            out, code = cont(X, {"status": "selector_missing", "error": "mention_not_selected"})
            Yf = out.get("dispatch_id")
            assert out["outcome"] == "UNAVAILABLE" and code == 3 and load_state(cwd, X)["successor"] is None, out
            yrs = [r["status"] for r in rows() if r["dispatch_id"] == Yf]
            assert yrs == ["dispatch_start", "unavailable"] and load_state(cwd, Yf)["send_state"] == "not_sent", yrs
            assert cont(X)[0]["continuation"], "B5 明確失敗後 X 仍可接續"
            X = finished_x()
            out, _ = cont(X, {"status": "error", "error": "bridge_timeout"})
            Yu = out["dispatch_id"]
            assert out["outcome"] == "SENT" and out["send_unconfirmed"] and load_state(cwd, Yu)["send_state"] == "uncertain" and load_state(cwd, X)["successor"] == Yu, out
            assert load_state(cwd, Yu)["conv_url"] == load_state(cwd, X)["conv_url"], "B5 沿用 X 的 conv_url：逾時的 Y 之後也能被接續"
            fell_back(cont(X), "has_successor")
            crd("ryu", Yu)
            assert col(Yu)[0]["outcome"] == "COMPLETE", "B5 uncertain 的 Y 用 collect 對帳"
            assert cont(Yu)[0]["continuation"], "B5 Y 之後可再被接續（鏈）"
            # B5b 明確失敗後「Y 的 not_sent 先落盤、再回滾 X」：回滾那一步崩潰時，Y 在磁碟上已是 not_sent，X 不會被永遠鎖住
            X = finished_x()
            real_rb = globals()["_rollback_successor"]

            def boom_rb(*a_, **k_):
                raise _Boom()

            globals()["_rollback_successor"] = boom_rb
            try:
                cont(X, {"status": "selector_missing", "error": "mention_not_selected"})
                raise AssertionError("B5b 應在回滾步驟崩潰")
            except _Boom:
                pass
            finally:
                globals()["_rollback_successor"] = real_rb
            Yb = [p.stem for p in (cdir(cwd) / "web").glob("*.json") if json.loads(p.read_text(encoding="utf-8")).get("continues") == X][0]
            assert load_state(cwd, Yb)["send_state"] == "not_sent" and _successors(cwd, X, load_state(cwd, X)) == [], "B5b Y 已 not_sent，X 不被鎖"
            assert cont(X)[0]["continuation"], "B5b 崩潰後 X 仍可接續"
            # B5c intent 孤兒（建了 state 還沒落盤 sending）被 collect：直接收斂 not_sent，不進橋接、不吃冷卻預約
            Xi = finished_x()
            Yi = started()
            sti = load_state(cwd, Yi)
            sti.update(send_state="intent", send_uncertain=True)
            save_state(cwd, sti)
            n_calls = len(calls)
            out, code = col(Yi)
            assert out["outcome"] == "UNAVAILABLE" and out["reason"] == "send_never_started" and code == 3 and len(calls) == n_calls, out
            assert load_state(cwd, Yi)["send_state"] == "not_sent" and load_state(cwd, Yi)["finished"]["status"] == "not_sent"
            # B5d replay 重讀回 pending（TRACE=0、只存 SHA）：回 PENDING，不是 RESULT_LOST
            os.environ["SLE_COUNCIL_TRACE"] = "0"
            try:
                Yr = started()
                rd("r-b5d", Yr)
                script["done"] = [{"status": "error"}, {"status": "ok"}]
                col(Yr)
                script["done"] = {"status": "ok"}
                script["read"] = {"status": "pending"}
                out, code = col(Yr)
                assert out["outcome"] == "PENDING" and "RESULT_LOST" not in json.dumps(out), out
                # 橋接非暫時錯誤（讀不到）也只能 PENDING 並保留重播；下一次普通 collect 續播，不得落入 DUPLICATE
                script["read"] = {"status": "error", "error": "bridge_not_found"}
                out, code = col(Yr)
                assert out["outcome"] == "PENDING" and load_state(cwd, Yr).get("replay_pending"), out
                rd("r-b5d", Yr)
                out, code = col(Yr)
                assert out["outcome"] != "DUPLICATE" and not load_state(cwd, Yr).get("replay_pending"), out
            finally:
                os.environ.pop("SLE_COUNCIL_TRACE", None)
            script["done"] = {"status": "ok"}
            # B5g 冷卻檔含非有限數字（Infinity／1e999）：當損毀值處理，不丟 OverflowError
            _cool_file().write_text('{"next_read_at": 1e999, "transient_n": Infinity}', encoding="utf-8")
            Xg = started()
            _cool_file().unlink(missing_ok=True)
            # B5e supplement --resend 遇冷卻：回 RETRY_LATER，且 state 位元組不變（舊的 uncertain 對帳依據不被抹掉）
            did = started()
            rd("r-b5e", did, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(did)
            script["on_send"] = die_on_send
            try:
                sup(did)
            except _Boom:
                pass
            script.pop("on_send")
            assert sup(did)[0]["send_unconfirmed"]  # intent→uncertain
            script["read"] = {"status": "pending"}
            assert col(did)[0]["outcome"] == "PENDING"
            before_b = state_file(cwd, did).read_bytes()
            set_cool(300)
            out, code = run("supplement", dispatch_id=did, evidence_file=str(evf), phase=None, resend=True, keep_cool=True)
            assert out["outcome"] == "RETRY_LATER" and code == 3 and state_file(cwd, did).read_bytes() == before_b, ("B5e", out)
            _cool_file().unlink(missing_ok=True)
            # B5f 合併回程的共同 envelope 必須有 reviewer（component 各帶各的不算）
            Xc = started()
            rq_c = dict(rq(Xc), command=COMPOSITE)
            env_c = {k: rq_c[k] for k in ECHO if k in rq_c}
            env_c["status"] = "COMPLETE"
            bad_c = validate_composite(dict(env_c, results={"review": {}, "drift_hunt": {}}), rq_c)
            assert "reviewer_model_missing" in bad_c, bad_c
            # B6 三個崩潰窗口
            real_create, real_save = globals()["create_state_exclusive"], globals()["save_state"]
            # B6a 建 Y 之後、寫 X.successor 之前被殺
            X = finished_x()
            globals()["create_state_exclusive"] = lambda c_, s_: (real_create(c_, s_), (_ for _ in ()).throw(_Boom()) if s_.get("continues") else None)
            try:
                cont(X)
                raise AssertionError("B6a 應被中斷")
            except _Boom:
                pass
            finally:
                globals()["create_state_exclusive"] = real_create
            Ya = [p.stem for p in (cdir(cwd) / "web").glob("*.json") if json.loads(p.read_text(encoding="utf-8")).get("continues") == X][0]
            assert load_state(cwd, Ya)["send_state"] == "intent" and load_state(cwd, X)["successor"] is None
            assert _successors(cwd, X, load_state(cwd, X)) == [], "B6a intent 且無行程持鎖＝確定沒進橋接，不算 successor"
            row_a = [r for r in run("status")[0]["dispatches"] if r["dispatch_id"] == Ya][0]
            assert row_a["state"] == "finished:not_sent" and Ya not in run("status")[0]["open"] and load_state(cwd, Ya)["send_state"] == "intent", "B6a status 唯讀推導、不改寫 state"
            out, _ = cont(X)
            assert out["continuation"] and load_state(cwd, Ya)["send_state"] == "not_sent" and load_state(cwd, Ya)["finished"]["status"] == "not_sent", "B6a 接續資格檢查才把孤兒 intent 收斂"
            # B6b 寫 X.successor 之後、橋接送出之前被殺
            X = finished_x()

            def save_then_die(c_, s_):
                real_save(c_, s_)
                if s_.get("successor") and s_["request"]["dispatch_id"] == X:
                    raise _Boom()

            globals()["save_state"] = save_then_die
            n_before = len(calls)
            try:
                cont(X)
                raise AssertionError("B6b 應被中斷")
            except _Boom:
                pass
            finally:
                globals()["save_state"] = real_save
            Yb = load_state(cwd, X)["successor"]
            assert len(calls) == n_before, "B6b 橋接沒被呼叫"
            assert Yb and load_state(cwd, Yb)["send_state"] == "intent" and _successors(cwd, X, load_state(cwd, X)) == [], "B6b X.successor 已寫但 Y 確定沒送：無效"
            out, _ = cont(X)
            assert out["continuation"] and out["dispatch_id"] != Yb and load_state(cwd, X)["successor"] == out["dispatch_id"], "B6b 之後可重新接續"
            # B6c 橋接已送出（子行程可能已完成）但 send_state 存檔前被殺：sending＋send_uncertain，一律視同 uncertain，不得自動解除
            X = finished_x()
            script["on_send"] = boom
            try:
                cont(X)
                raise AssertionError("B6c 應被中斷")
            except _Boom:
                pass
            finally:
                script.pop("on_send")
            Yc = load_state(cwd, X)["successor"]
            sc = load_state(cwd, Yc)
            assert sc["send_state"] == "sending" and sc["send_uncertain"], sc["send_state"]
            assert _successors(cwd, X, load_state(cwd, X)) == [Yc], "B6c sending 算有效 successor"
            fell_back(cont(X), "has_successor")
            assert Yc in run("status")[0]["open"], "B6c 這個 Y 還開著，等 collect 對帳"
            crd("ryc", Yc)
            out, _ = col(Yc)
            assert out["outcome"] == "COMPLETE" and out["continuation"], "B6c collect 對帳得到回覆"
            # B7 兩個行程同時接續同一個 X：只有一個成功，另一個開新對話並在 warnings 寫明（多行程）
            X = finished_x()
            cont_worker = ("import sys, json, time\nsys.path.insert(0, sys.argv[1])\nimport chatgpt_seat as c\nc._web_core.authorize_dispatch = lambda *_: None\nc.ensure_pushed = lambda *a: None\n"
                           "def fake(argv, cwd, t):\n    time.sleep(1.0)\n    return {'status': 'sent', 'conv_url': 'https://chatgpt.com/c/x'}\n"
                           "c.bridge = fake\nsys.exit(c.main(json.loads(sys.argv[2])))\n")
            procs = []
            for i_ in range(2):
                cd_ = Path(td) / f"cdir{i_}"
                cd_.mkdir(exist_ok=True)
                argv_ = ["dispatch", "--cwd", td, "--command", "review", "--target-repo", "o/r", "--head-sha", sha("a"), "--sle-sha", sha("c"), "--mission", "m",
                         "--task", "t", "--stage", "s", "--focus", "f", "--change", "ch", "--continue-from", X, "--dispatch-id", f"review-par000{i_}"]
                procs.append(subprocess.Popen([sys.executable, "-c", cont_worker, str(Path(__file__).parent), json.dumps(argv_)],
                                              stdout=subprocess.PIPE, text=True, env={**os.environ, "SLE_WEB_COOLDOWN_DIR": str(cd_)}))
            outs = [json.loads(p_.communicate()[0].strip().splitlines()[-1]) for p_ in procs]
            assert [o.get("continuation", False) for o in outs].count(True) == 1, f"B7 只有一個接續成功：{outs}"
            loser = [o for o in outs if not o.get("continuation")][0]
            assert loser["outcome"] == "SENT" and any(w.startswith("continue_fallback:") for w in loser["warnings"]), loser
            # B8 chain_bytes：附件算 st_size、UTF-8 位元組；supplement 失敗回滾還原
            af = Path(td) / "att.bin"
            af.write_bytes(b"x" * 1000)
            assert _send_bytes("é", ["--attach", str(af)]) == 2 + 1000
            d8 = started(attach=[str(af)])
            assert 1000 < load_state(cwd, d8)["chain_bytes"] < 1000 + 20000, "B8 附件用 st_size 計入"
            rd("r8a", d8, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(d8)
            cb0 = load_state(cwd, d8)["chain_bytes"]
            script["send"] = {"status": "selector_missing", "error": "x"}
            run("supplement", dispatch_id=d8, evidence_file=str(evf), phase=None)  # 失敗並終結
            assert load_state(cwd, d8)["chain_bytes"] == cb0, "B8 補證送出失敗回滾 chain_bytes"
            d8b = started()
            rd("r8b", d8b, status="NEED_EVIDENCE", evidence_requests=[{"need": "提供 council.md 原文"}], score=None)
            col(d8b)
            cb1 = load_state(cwd, d8b)["chain_bytes"]
            sup(d8b)
            assert load_state(cwd, d8b)["chain_bytes"] > cb1, "B8 補證送出累加"
            # --- C 合併派發 ---
            def comp_resp(did, rv=None, dh=None, _cwd=None, **top):
                q = load_state(_cwd or cwd, did)["request"]
                rv_ = {"status": "COMPLETE", "contracts_read": [{"repo": "sleepeeee/sle", "sha": sha("c"), "path": "AGENTS.md"}],
                       "coverage": {"checked": ["讀過 AGENTS.md 與 council.md"], "not_checked": [], "limitations": []}, "evidence_requests": [],
                       "report_markdown": "這是 review 的完整報告，涵蓋契約、覆蓋範圍與各項發現，供主代理抽查；引用的檔案與行號都已核對，限制另列於 coverage。",
                       "score": 8, "verdict": None, "findings": [good_finding()], "strategic_findings": []}
                dh_ = dict(rv_, report_markdown="這是 drift_hunt 的完整報告，涵蓋使命、架構與策略漂移，供主代理抽查；引用的檔案與行號都已核對，限制另列於 coverage。",
                           score=None, findings=[], strategic_findings=[{"title": "漂移"}])
                rv_.update(rv or {})
                dh_.update(dh or {})
                body = {"protocol": PROTOCOL, "status": "COMPLETE", "reviewer": {"host": "chatgpt-web", "model": "GPT-X", "independence": "separate-conversation"},
                        **{k: q[k] for k in ECHO}, "results": {"review": rv_, "drift_hunt": dh_}, **top}
                return "```json\n" + json.dumps(body, ensure_ascii=False, indent=2) + "\n```"

            cdid = started(command="review+drift_hunt")
            assert cdid.startswith("review-drift-") and "+" not in cdid and rq(cdid)["command"] == COMPOSITE, cdid
            assert [r["status"] for r in rows() if r["dispatch_id"] == cdid] == ["dispatch_start", "dispatch_start"], "C1 起始列按 component 各一筆"
            sr = [r for r in rows() if r["dispatch_id"] == cdid]
            assert [r["command"] for r in sr] == ["review", "drift_hunt"] and len({r["ts"] for r in sr}) == 2 and "shared_row" not in sr[0] and sr[1]["shared_row"], sr
            rd("rc1", cdid, text=comp_resp(cdid))
            out, code = col(cdid)
            assert out["outcome"] == "COMPLETE" and code == 0 and out["score"] == 8 and out["strategic_findings"] == [{"title": "漂移"}], out
            assert out["extra_fields"] == {} and [f["component"] for f in out["findings"]] == ["review"], out
            assert out["report_markdown"].index("## review") < out["report_markdown"].index("## drift_hunt"), "C1 report 依序串接"
            crow = [r for r in rows() if r["dispatch_id"] == cdid and r["status"] == "ok"]
            assert [r["command"] for r in crow] == ["review", "drift_hunt"] and all(r["elapsed_s"] > 0 for r in crow), crow
            assert not crow[0].get("shared_row") and crow[1]["shared_row"] and crow[1]["shared_reply"] == crow[0]["reply_id"] == "rc1", crow
            assert len({r["ts"] for r in rows() if r["dispatch_id"] == cdid}) == 4, "C1 四列 ts 各異（merge-log 以 ts 去重）"
            # C2 一個 component 壞＝INVALID 且 reason 指 component；NEED_EVIDENCE／INCOMPLETE＝INCOMPLETE；頂層誤帶欄位不偷渡；頂層回顯被驗
            def cbad(rid, **kw):
                d_ = started(command="review+drift_hunt")
                rd(rid, d_, text=comp_resp(d_, **kw))
                return col(d_)

            out, code = cbad("rc2", dh={"strategic_findings": None})
            assert out["outcome"] == "NEED_FORMAT" and out["format_problems"] == ["drift_hunt:drift_without_strategic_findings"] and code == 0, out  # 格式類：不終結，等修正
            out, _ = cbad("rc2b", rv={"score": 99})
            assert out["outcome"] == "INVALID" and "review:review_score_invalid" in out["reason"], out
            ne_ = {"status": "NEED_EVIDENCE", "score": None, "evidence_requests": [{"need": "提供 council.md 原文"}]}
            out, code = cbad("rc3", dh=ne_)
            assert out["outcome"] == "NEED_EVIDENCE" and code == 0 and out["missing_components"] == ["drift_hunt"] and out["evidence_requests"], out
            out, code = cbad("rc3a", rv=dict(ne_, findings=[]), dh=ne_)  # 兩項都要補證：整份 NEED_EVIDENCE，沒有可保留的
            assert out["outcome"] == "NEED_EVIDENCE" and code == 0 and out["missing_components"] == ["review", "drift_hunt"] and out["retained_results"] == {}, out
            out, _ = cbad("rc3b", rv={"status": "INCOMPLETE"})
            assert out["outcome"] == "INCOMPLETE" and "review=INCOMPLETE" in out["reason"], out
            assert list(out["retained_results"]) == ["drift_hunt"] and out["missing_components"] == ["review"], "C2 另一項有效完成：INCOMPLETE 仍附 retained_results"
            out, _ = cbad("rc4", score=9, verdict="PROCEED", report_markdown="X" * 200)
            assert out["outcome"] == "COMPLETE" and out["score"] == 8 and "X" * 50 not in out["report_markdown"], "C2 頂層 score／verdict／report 不得被 component 吃到"
            d_ = started(command="review+drift_hunt")  # 頂層的 report_markdown 不得補進缺 report 的 component（白名單 envelope）
            obj_ = json.loads(comp_resp(d_).split("```json\n")[1].rsplit("\n```", 1)[0])
            del obj_["results"]["drift_hunt"]["report_markdown"]
            obj_["report_markdown"] = "這是頂層偷渡的報告內容，不應被任何 component 吃到。" * 5
            rd("rc4b", d_, text="```json\n" + json.dumps(obj_, ensure_ascii=False) + "\n```")
            out, _ = col(d_)
            assert out["outcome"] == "NEED_FORMAT" and "drift_hunt:missing:report_markdown" in out["format_problems"], "C2 頂層欄位不得偷渡進 component"
            out, _ = cbad("rc5", command="review")
            assert out["outcome"] == "INVALID" and "echo_mismatch:command" in out["reason"], "C2 頂層 command 回顯被驗"
            d_ = started(command="review+drift_hunt")
            rd("rc6", d_, text=comp_resp(d_).replace('"results"', '"resultz"'))
            assert "missing:results" in col(d_)[0]["format_problems"], "C2 缺 results（格式類，見 F 區的修正流程）"
            d_ = started(command="review+drift_hunt")
            try:
                run("supplement", dispatch_id=d_, evidence_file=str(evf), phase=None)
                raise AssertionError("C2 合併派發不支援補證")
            except SeatError:
                pass
            # C5 部分完成：一項 COMPLETE、另一項 NEED_EVIDENCE → 保留有效項、只補缺的、補齊後合併 COMPLETE
            def only(text, *names):  # 補證回程：results 只留指定的 component
                o_ = json.loads(text.split("```json\n")[1].rsplit("\n```", 1)[0])
                for n_ in [n for n in o_["results"] if n not in names]:
                    del o_["results"][n_]
                return "```json\n" + json.dumps(o_, ensure_ascii=False) + "\n```"

            ne_dh = {"status": "NEED_EVIDENCE", "score": None, "evidence_requests": [{"need": "提供 council.md 原文"}]}
            d_ = started(command="review+drift_hunt")
            rd("rp1", d_, text=comp_resp(d_, dh=ne_dh))
            out, code = col(d_)
            assert out["outcome"] == "NEED_EVIDENCE" and code == 0 and out["not_for_verdict"] and out["preliminary_components"] == ["drift_hunt"], out
            assert out["missing_components"] == ["drift_hunt"] and list(out["retained_results"]) == ["review"], out
            rr_ = out["retained_results"]["review"]
            assert rr_["valid"] and rr_["status"] == "COMPLETE" and rr_["score"] == 8 and rr_["findings"] and "review 的完整報告" in rr_["report_markdown"], rr_
            assert out["component_evidence_requests"] == {"drift_hunt": out["evidence_requests"]} and "drift_hunt" in out["preliminary_report_markdown"], out
            st_ = load_state(cwd, d_)
            assert list(st_["retained"]) == ["review"] and st_["awaiting"] == "evidence" and not st_["finished"], "C5 retained 與 awaiting 同次落地"
            pr_ = [r for r in rows() if r["dispatch_id"] == d_ and r["status"] in ("ok", "need_evidence")]
            assert [(r["command"], r["status"], bool(r.get("shared_row"))) for r in pr_] == [("review", "ok", False), ("drift_hunt", "need_evidence", True)], pr_
            again, _ = col(d_, replay=True)  # 未終結時的重播：last_need 帶 retained_results
            assert again["recovered"] and again["retained_results"] == out["retained_results"] and again["missing_components"] == ["drift_hunt"], again
            for bad_kw in ({}, {"component": "review"}, {"component": "drift_hunt", "phase": "cross_review"}):
                try:
                    run("supplement", dispatch_id=d_, evidence_file=str(evf), **{"phase": None, **bad_kw})
                    raise AssertionError(f"C5 補證參數應被拒：{bad_kw}")
                except SeatError:
                    pass
            assert not load_state(cwd, d_)["supplements"], "C5 被拒的補證不留痕"
            try:
                sup(started(), component="review")
                raise AssertionError("C5 單項派發不得帶 --component")
            except SeatError:
                pass
            assert sup(d_, component="drift_hunt")[0]["outcome"] == "SENT"
            msgtxt = Path(load_state(cwd, d_)["supplements"][-1]["file"]).read_text(encoding="utf-8")
            sm_ = json.loads(msgtxt.split("\n\n")[0].split("\n", 1)[1])
            assert sm_["components"] == ["drift_hunt"] and sm_["retained_components"] == ["review"] and "已收到有效結果，不需重做" in msgtxt and "results.drift_hunt" in msgtxt, msgtxt
            new_dh = {"report_markdown": "這是補證後 drift_hunt 的完整報告，涵蓋使命、架構與策略漂移，供主代理抽查；引用的檔案與行號都已核對。", "strategic_findings": [{"title": "補證後漂移"}]}
            both_ = json.loads(comp_resp(d_, dh=new_dh, rv={"score": 99}, supplement_id=f"{d_}-s1").split("```json\n")[1].rsplit("\n```", 1)[0])  # 重帶 retained 的 component：不驗、不採用
            rd("rp2", d_, text="```json\n" + json.dumps(both_, ensure_ascii=False) + "\n```")
            out, code = col(d_)
            assert out["outcome"] == "COMPLETE" and code == 0 and out["score"] == 8 and out["strategic_findings"] == [{"title": "補證後漂移"}], out
            assert "補證後 drift_hunt" in out["report_markdown"] and "review 的完整報告" in out["report_markdown"] and [f["component"] for f in out["findings"]] == ["review"], out
            assert "retained_results" not in out, "C5 COMPLETE 不帶 retained_results"
            fr_ = [r for r in rows() if r["dispatch_id"] == d_ and r["status"] == "ok"]
            assert [(r["command"], bool(r.get("shared_row"))) for r in fr_] == [("review", False), ("drift_hunt", True)] and fr_[1]["shared_reply"] == "rp2" and fr_[0]["reply_id"] == "rp1", fr_
            assert len({r["ts"] for r in rows() if r["dispatch_id"] == d_}) == len([r for r in rows() if r["dispatch_id"] == d_]), "C5 ts 各異"
            from council_stats import summarize
            calls_ = summarize([r for r in rows() if r["dispatch_id"] == d_])["calls"]
            assert calls_[("chatgpt", "review")]["n"] == 1 and ("chatgpt", "drift_hunt") not in calls_, "C5 stats 只計一次"
            again, _ = col(d_, replay=True)
            assert again["recovered"] and again["outcome"] == "COMPLETE" and all(again[k] == out[k] for k in ("score", "findings", "strategic_findings", "report_markdown", "coverage", "contracts_read")), "C5 COMPLETE replay 與 collect 一致（含 retained 合併）"
            # C5b 補證用盡：INCOMPLETE 仍保留有效項；--give-up 同樣；補證回程不合格＝INVALID 不外露 retained
            d_ = started(command="review+drift_hunt")
            rd("rq1", d_, text=comp_resp(d_, dh=ne_dh))
            col(d_)
            for i_ in range(MAX_EVIDENCE_ROUNDS):
                sup(d_, component="drift_hunt")
                rd(f"rq2{i_}", d_, text=only(comp_resp(d_, dh=ne_dh, supplement_id=f"{d_}-s{i_ + 1}"), "drift_hunt"))
                out, code = col(d_)
                if i_ < MAX_EVIDENCE_ROUNDS - 1:
                    assert out["outcome"] == "NEED_EVIDENCE" and list(out["retained_results"]) == ["review"], out
            assert out["outcome"] == "INCOMPLETE" and out["reason"] == "evidence_rounds_exhausted" and code == 3, out
            assert list(out["retained_results"]) == ["review"] and out["missing_components"] == ["drift_hunt"] and out["evidence_requests"], out
            ex_ = [r for r in rows() if r["dispatch_id"] == d_ and r["status"] in ("ok", "weak", "need_evidence")]
            assert [(r["command"], r["status"], bool(r.get("shared_row"))) for r in ex_] == [("review", "ok", False), ("drift_hunt", "need_evidence", True),
                                                                                          ("drift_hunt", "need_evidence", True), ("drift_hunt", "weak", True)], ex_
            again, _ = col(d_, replay=True)
            assert again["recovered"] and again["retained_results"] == out["retained_results"] and again["missing_components"] == ["drift_hunt"], again
            d_ = started(command="review+drift_hunt")
            rd("rq3", d_, text=comp_resp(d_, dh=ne_dh))
            col(d_)
            out, code = col(d_, give_up=True)
            assert out["reason"] == "abandoned_by_caller" and list(out["retained_results"]) == ["review"], out
            d_ = started(command="review+drift_hunt")
            rd("rq4", d_, text=comp_resp(d_, dh=ne_dh))
            col(d_)
            sup(d_, component="drift_hunt")
            rd("rq5", d_, text=only(comp_resp(d_, dh={"score": 5}, supplement_id=f"{d_}-s1"), "drift_hunt"))
            out, _ = col(d_)
            assert out["outcome"] == "INVALID" and "drift_hunt:non_review_has_score_or_verdict" in out["reason"] and "retained_results" not in out, out
            assert [(r["command"], r["status"]) for r in rows() if r["dispatch_id"] == d_ and r["status"] == "weak"] == [("drift_hunt", "weak")], "C5 INVALID 只記缺的那項失敗"
            d_ = started(command="review+drift_hunt")  # 補證回程缺該 component＝INVALID
            rd("rq6", d_, text=comp_resp(d_, dh=ne_dh))
            col(d_)
            sup(d_, component="drift_hunt")
            rd("rq7", d_, text=only(comp_resp(d_, supplement_id=f"{d_}-s1"), "review"))
            out, _ = col(d_)
            assert out["outcome"] == "NEED_FORMAT" and out["format_problems"] == ["drift_hunt:missing_component"], out  # 補證回程缺 component＝格式類（修正流程見 F 區）
            # --- F 格式容錯（design 決策 6）：身分先驗、白名單、一次修正、baseline、不動補證額度 ---
            def frp(did, **kw):
                script["send"] = {"status": "sent", "conv_url": "https://chatgpt.com/c/x"}
                return run("supplement", dispatch_id=did, evidence_file=None, phase=None, format_repair=True, **kw)

            jtxt = lambda o: "```json\n" + json.dumps(o, ensure_ascii=False) + "\n```"
            flat_obj = lambda did, **over: extract_response(reply(rq(did), **over), did)[0]

            def need_format(rid, did, text):
                rd(rid, did, text=text)
                out_, code_ = col(did)
                assert out_["outcome"] == "NEED_FORMAT" and code_ == 0 and out_["not_for_verdict"], out_
                return out_

            def expect_invalid(rid, did, text, tag):
                rd(rid, did, text=text)
                out_, code_ = col(did)
                assert out_["outcome"] == "INVALID" and code_ == 3 and tag in out_["reason"] and not out_.get("format_repaired"), (tag, out_)
                return out_

            # F1 合併派發缺 results（今天兩次真實失敗的結構：頂層 status／findings，沒有 results）→ NEED_FORMAT → 修正 → COMPLETE
            d_ = started(command="review+drift_hunt")
            out = need_format("rf1", d_, reply(rq(d_)))
            st_ = load_state(cwd, d_)
            assert out["format_problems"] == ["missing:results"] and out["supplements_used"] == 0, out
            assert st_["awaiting"] == "format" and not st_["finished"] and not st_["supplements"] and not st_["ack_pending"], "F1 非終態、不動補證、ack 已 settle"
            fr_ = st_["format_repair"]
            assert fr_["used"] == 0 and fr_["after_reply"] == "rf1" and fr_["carried_supplement_id"] is None and fr_["components"] is None, fr_
            assert fr_["baseline"]["top"] == {"status": "COMPLETE", "verdict": None, "score": 8, "findings": 1, "severities": {"minor": 1}}, fr_["baseline"]
            assert [r["status"] for r in rows() if r["dispatch_id"] == d_] == ["dispatch_start", "dispatch_start", "need_format"], "F1 log 一筆非終態列、不算完成席"
            assert col(d_)[0]["outcome"] == "NEED_FORMAT" and calls[-1][0] != "read", "F1 還沒送修正時 collect 直接重述，不讀橋接"
            try:
                sup(d_)
                raise AssertionError("F1 等格式修正時一般補證應被拒")
            except SeatError:
                pass
            out, code = frp(d_)
            assert out["outcome"] == "SENT" and out["format_repair"] and code == 0 and calls[-1][0] == "send", out
            st_ = load_state(cwd, d_)
            txt = Path(st_["format_repair"]["file"]).read_text(encoding="utf-8")
            assert txt.startswith("SLE_COUNCIL_SUPPLEMENT\n") and "missing:results" in txt and "`results.review` 與 `results.drift_hunt`" in txt and "不重審" in txt, txt
            assert st_["format_repair"]["used"] == 1 and not st_["supplements"] and st_["awaiting"] == "reply" and st_["pending"]["kind"] == "format", "F1 修正不進 supplements"
            try:
                frp(d_)
                raise AssertionError("F1 第二次 --format-repair 應被拒")
            except SeatError:
                pass
            rd("rf1b", d_, text=comp_resp(d_))
            out, code = col(d_)
            assert out["outcome"] == "COMPLETE" and code == 0 and out["format_repaired"] is True and out["score"] == 8, out
            ok_ = [r for r in rows() if r["dispatch_id"] == d_ and r["status"] == "ok"]
            assert len(ok_) == 2 and all(r.get("format_repaired") for r in ok_), ok_
            try:
                frp(d_)
                raise AssertionError("F1 已完成的派發不得再格式修正")
            except SeatError:
                pass
            # F2 修正後仍缺 → INVALID，不給第二次
            d_ = started(command="review+drift_hunt")
            need_format("rf2", d_, reply(rq(d_)))
            frp(d_)
            expect_invalid("rf2b", d_, reply(rq(d_)), "missing:results")
            try:
                frp(d_)
                raise AssertionError("F2 INVALID 後不得再修正")
            except SeatError:
                pass
            # F3 修正改了內容（verdict、finding 數、score、另一個 component 多出 finding）→ INVALID repair_changed_content
            for label, kw in (("verdict", dict(rv={"verdict": "PROCEED"})), ("review finding 數", dict(rv={"findings": [good_finding(), good_finding(title="另一條 finding 的標題")]})),
                              ("score", dict(rv={"score": 9})), ("drift finding 數", dict(dh={"findings": [good_finding()]}))):
                d_ = started(command="review+drift_hunt")
                need_format("rf3", d_, reply(rq(d_)))
                frp(d_)
                expect_invalid("rf3b", d_, comp_resp(d_, **kw), "repair_changed_content")
            # F4 身分不過一律直接 INVALID：ECHO 欄位缺、回顯不符、串錯對話——即使同時缺 results 也不進格式修正
            d_ = started(command="review+drift_hunt")
            o_ = flat_obj(d_)
            del o_["head_sha"]
            expect_invalid("rf4a", d_, jtxt(o_), "missing:head_sha")
            assert not load_state(cwd, d_).get("format_repair"), "F4 身分類不留格式修正狀態"
            d_ = started(command="review+drift_hunt")
            expect_invalid("rf4b", d_, reply(rq(d_), head_sha=sha("d")), "echo_mismatch:head_sha")
            d_ = started(command="review+drift_hunt")
            expect_invalid("rf4c", d_, reply(rq(d_), dispatch_id="other-id-0002"), "stale_dispatch_id")
            d_ = started(command="review+drift_hunt")
            expect_invalid("rf4d", d_, "沒有任何 json", "no_response_json")
            d_ = started(command="review+drift_hunt")
            pb_ = validate_composite(flat_obj(d_), dict(rq(d_), continuation=True))  # 延續資格先於 results 檢查：缺 results 的回覆也要驗到
            assert {"missing:results", "continuation_not_echoed", "independence_not_continued"} <= set(pb_) and not only_format_problems(pb_), pb_
            # F5 補證回程格式錯 → NEED_FORMAT（沿用原 supplement_id 與 components）→ 修正只帶缺的 component 也 COMPLETE，retained 不被覆蓋
            d_ = started(command="review+drift_hunt")
            rd("rf5", d_, text=comp_resp(d_, dh=ne_dh))
            col(d_)
            sup(d_, component="drift_hunt")
            out = need_format("rf5b", d_, only(comp_resp(d_, supplement_id=f"{d_}-s1"), "review"))
            assert out["format_problems"] == ["drift_hunt:missing_component"], out
            st_ = load_state(cwd, d_)
            fr_ = st_["format_repair"]
            assert fr_["carried_supplement_id"] == f"{d_}-s1" and fr_["components"] == ["drift_hunt"] and len(st_["supplements"]) == 1 and list(st_["retained"]) == ["review"], fr_
            frp(d_)
            txt = Path(load_state(cwd, d_)["format_repair"]["file"]).read_text(encoding="utf-8")
            assert f"{d_}-s1" in txt and "`results.drift_hunt`" in txt and "`results.review`" not in txt, txt
            rd("rf5c", d_, text=only(comp_resp(d_, supplement_id=f"{d_}-s1", rv={"score": 9}), "drift_hunt"))  # 帶了已保留的 review 也不驗、不採用
            out, code = col(d_)
            assert out["outcome"] == "COMPLETE" and out["format_repaired"] is True and out["score"] == 8 and len(load_state(cwd, d_)["supplements"]) == 1, out
            # F6 修正回程缺 supplement_id／世代不符 → INVALID
            for tag, kw in (("supplement_id_not_echoed", {}), ("supplement_generation_mismatch", {"supplement_id": "other-s9"})):
                d_ = started(command="review+drift_hunt")
                rd("rf6", d_, text=comp_resp(d_, dh=ne_dh))
                col(d_)
                sup(d_, component="drift_hunt")
                need_format("rf6b", d_, only(comp_resp(d_, supplement_id=f"{d_}-s1"), "review"))
                frp(d_)
                expect_invalid("rf6c", d_, only(comp_resp(d_, **kw), "drift_hunt"), tag)
            # F6b 世代不符「同時」缺 component：身分類先於格式類，直接 INVALID（不得 NEED_FORMAT）
            d_ = started(command="review+drift_hunt")
            rd("rf6d", d_, text=comp_resp(d_, dh=ne_dh))
            col(d_)
            sup(d_, component="drift_hunt")
            expect_invalid("rf6e", d_, only(comp_resp(d_, supplement_id="other-s9"), "review"), "supplement_generation_mismatch")
            # F6c 研究派發遇白名單格式問題照舊 INVALID，不進 NEED_FORMAT
            d_ = started(command="review+drift_hunt")
            st_ = load_state(cwd, d_)
            st_["research_run"] = str(Path(cwd) / ".rsx" / "run" / "rr-selfcheck")  # 絕對路徑：相對路徑會讓 Goal 鎖檔落到呼叫端的工作目錄
            save_state(cwd, st_)
            rd("rf6f", d_, text=reply(rq(d_)))
            out_, code_ = col(d_)
            assert out_["outcome"] != "NEED_FORMAT" and "format_repair" not in load_state(cwd, d_), out_
            # F6d 修正回程把頂層 status 改掉（兩個方向）→ INVALID repair_changed_content
            d_ = started(command="review+drift_hunt")
            need_format("rf6g", d_, reply(rq(d_)))  # 攤平、頂層 COMPLETE
            frp(d_)
            expect_invalid("rf6h", d_, comp_resp(d_, status="NEED_EVIDENCE"), "repair_changed_content")
            d_ = started(command="review+drift_hunt")
            need_format("rf6i", d_, reply(rq(d_), status="NEED_EVIDENCE", score=None, evidence_requests=[{"request": "r", "reason": "x"}]))  # 攤平、頂層 NEED_EVIDENCE
            frp(d_)
            expect_invalid("rf6j", d_, comp_resp(d_), "repair_changed_content")
            # F7 白名單逐碼歸類：只有明列的才是格式類，ECHO 缺漏、回顯、延續、世代、解析類一律不是
            for code_, want in (("missing:results", True), ("review:missing_component", True), ("drift_hunt:missing_component", True), ("missing_component", False),
                                ("missing:coverage", True), ("review:missing:report_markdown", True), ("missing:status", False), ("review:missing:status", False),
                                ("reviewer_model_missing", True), ("finding_severity_invalid", False), ("review:finding_severity_invalid", False),
                                ("finding_evidence_lines_invalid", True), ("score_conflicts_critical", False), ("drift_hunt:drift_without_strategic_findings", True),
                                ("need_evidence_without_requests", True), ("review:need_evidence_without_requests", True),
                                ("echo_mismatch:head_sha", False), ("bad_status", False), ("continuation_not_echoed", False), ("independence_not_continued", False),
                                ("continuation_claimed_without_request", False), ("supplement_generation_mismatch", False), ("supplement_id_not_echoed", False),
                                ("no_response_json", False), ("duplicate_response_blocks", False), ("response_too_deep", False), ("stale_dispatch_id", False),
                                ("repair_changed_content", False), ("finding_malformed", False), ("finding_evidence_unauthorized_pair", False),
                                ("finding_evidence_path_missing", False), ("review_score_invalid", False), ("report_too_short", False),
                                ("complete_without_coverage", False), ("non_review_has_score_or_verdict", False), ("validator_crash:KeyError", False)):
                assert is_format_problem(code_) is want, f"F7 白名單歸類 {code_}：應為 {want}"
            for k_ in ECHO:
                assert not is_format_problem(f"missing:{k_}") and not is_format_problem(f"review:missing:{k_}"), f"F7 missing:{k_} 是身分類"
            assert only_format_problems(["missing:coverage", "complete_without_coverage"]) and not only_format_problems(["missing:coverage", "complete_without_contracts_read"]), "F7 衍生碼只抵銷同欄位"
            assert not only_format_problems(["missing:results", "echo_mismatch:head_sha"]) and not only_format_problems([]), "F7 夾帶身分類問題不算格式類"
            assert not only_format_problems(["review:missing:coverage", "drift_hunt:complete_without_coverage"]), "F7 衍生碼不跨 component 抵銷"
            # F8 單派發：欄位缺漏／值不合法也走修正；修正內容不得變
            d_ = started()
            o_ = flat_obj(d_)
            del o_["coverage"]
            need_format("rf8", d_, jtxt(o_))
            frp(d_)
            assert "coverage" in Path(load_state(cwd, d_)["format_repair"]["file"]).read_text(encoding="utf-8")
            rd("rf8b", d_)
            out, _ = col(d_)
            assert out["outcome"] == "COMPLETE" and out["format_repaired"] is True, out
            # 不合法嚴重度（baseline 不記、無法防降級）、Critical 與高分並存、缺 status 都不給修正：直接 INVALID
            d_ = started()
            expect_invalid("rf8c", d_, reply(rq(d_), findings=[good_finding(severity="blocker")]), "finding_severity_invalid")
            assert not load_state(cwd, d_).get("format_repair")
            d_ = started()
            expect_invalid("rf8c2", d_, reply(rq(d_), findings=[good_finding(severity="Critical")], score=8), "score_conflicts_critical")
            d_ = started(command="review+drift_hunt")
            o_ = json.loads(comp_resp(d_).split("```json\n")[1].rsplit("\n```", 1)[0])
            del o_["results"]["review"]["status"]
            expect_invalid("rf8c3", d_, jtxt(o_), "review:missing:status")
            d_ = started()
            o_ = flat_obj(d_)
            del o_["coverage"]
            need_format("rf8e", d_, jtxt(o_))
            frp(d_)
            expect_invalid("rf8f", d_, reply(rq(d_), score=5), "repair_changed_content")
            # F9 用今天真實失敗回覆的結構（NEED_EVIDENCE、頂層 findings 與 evidence_requests、沒有 results）：修正後照常 NEED_EVIDENCE，補證額度不被吃掉
            real_flat = dict(status="NEED_EVIDENCE", score=None, strategic_findings=[],
                             findings=[good_finding(severity="Major"), good_finding(severity="Major", title="第二條 finding 的標題"), good_finding(title="第三條 finding 的標題")],
                             evidence_requests=[{"request": "提供 check_round_budget 的全部呼叫者", "reason": "驗證輪號空洞的實際可達性"}])
            d_ = started(command="review+drift_hunt")
            out = need_format("rf9", d_, reply(rq(d_), **real_flat))
            assert out["format_problems"] == ["missing:results"], out
            frp(d_)
            rv9 = {"status": "NEED_EVIDENCE", "score": None, "findings": real_flat["findings"], "evidence_requests": real_flat["evidence_requests"]}
            rd("rf9b", d_, text=comp_resp(d_, rv=rv9, status="NEED_EVIDENCE"))
            out, code = col(d_)
            assert out["outcome"] == "NEED_EVIDENCE" and code == 0 and out["format_repaired"] is True and out["supplements_used"] == 0, out
            assert out["missing_components"] == ["review"] and list(out["retained_results"]) == ["drift_hunt"], out
            assert not load_state(cwd, d_)["supplements"], "F9 格式修正不計補證"
            assert sup(d_, component="review")[0]["outcome"] == "SENT" and len(load_state(cwd, d_)["supplements"]) == 1, "F9 補證額度仍在"
            # F10 送出失敗不吃修正額度：送出前失敗（插話擋下）整個退回，可原樣重跑
            d_ = started(command="review+drift_hunt")
            need_format("rf10", d_, reply(rq(d_)))
            script["send"] = {"status": "human_input", "human_turns": [{"id": "h1", "text": "插話"}]}
            out, code = run("supplement", dispatch_id=d_, evidence_file=None, phase=None, format_repair=True)
            st_ = load_state(cwd, d_)
            assert out["outcome"] == "HUMAN_INPUT" and code == 2 and st_["format_repair"]["used"] == 0 and st_["awaiting"] == "format" and not st_["pending"], out
            assert frp(d_)[0]["outcome"] == "SENT", "F10 退回後可重送"
            # C6 兩項都 NEED_EVIDENCE：整份 NEED_EVIDENCE、可一次補兩項（算 1 次額度）、補一項留一項、用盡保留已完成、單項 INCOMPLETE 不可補
            ne_rv = dict(ne_dh, findings=[])
            both_ne = lambda d__: comp_resp(d__, rv=ne_rv, dh=ne_dh)
            d_ = started(command="review+drift_hunt")
            rd("rs1", d_, text=both_ne(d_))
            out, code = col(d_)
            assert out["outcome"] == "NEED_EVIDENCE" and code == 0 and out["missing_components"] == ["review", "drift_hunt"] and out["retained_results"] == {}, out
            assert set(out["component_evidence_requests"]) == {"review", "drift_hunt"} and len(out["evidence_requests"]) == 2 and out["preliminary_components"] == ["review", "drift_hunt"], out
            st_ = load_state(cwd, d_)
            assert not st_["retained"] and list(st_["needing"]) == ["review", "drift_hunt"] and st_["awaiting"] == "evidence", "C6 needing 落地、retained 空"
            assert not [r for r in rows() if r["dispatch_id"] == d_ and r["status"] == "ok"], "C6 沒有任何完成項時不寫 ok 列"
            for bad_kw in ({}, {"component": "nope"}):
                try:
                    sup(d_, **bad_kw)
                    raise AssertionError(f"C6 補證參數應被拒：{bad_kw}")
                except SeatError:
                    pass
            assert sup(d_, component=["review", "drift_hunt"])[0]["outcome"] == "SENT"
            msgtxt = Path(load_state(cwd, d_)["supplements"][-1]["file"]).read_text(encoding="utf-8")
            assert "`results.review`、`results.drift_hunt`" in msgtxt and '"components": [' in msgtxt, msgtxt
            rd("rs2", d_, text=comp_resp(d_, supplement_id=f"{d_}-s1"))
            out, code = col(d_)
            assert out["outcome"] == "COMPLETE" and code == 0 and out["score"] == 8 and [f["component"] for f in out["findings"]] == ["review"], out
            fr_ = [r for r in rows() if r["dispatch_id"] == d_ and r["status"] == "ok"]
            assert [(r["command"], bool(r.get("shared_row"))) for r in fr_] == [("review", False), ("drift_hunt", True)], fr_
            assert len([x for x in load_state(cwd, d_)["supplements"] if x["kind"] == "evidence"]) == 1, "C6 一次補兩項只算 1 次額度"
            assert col(d_, replay=True)[0]["score"] == 8
            # 補一項留一項（all 全補；回程只完成一項→已完成併入 retained，另一項續補，額度共用）
            d_ = started(command="review+drift_hunt")
            rd("rs3", d_, text=both_ne(d_))
            col(d_)
            assert sup(d_, component="all")[0]["outcome"] == "SENT"
            rd("rs4", d_, text=comp_resp(d_, dh=ne_dh, supplement_id=f"{d_}-s1"))
            out, code = col(d_)
            assert out["outcome"] == "NEED_EVIDENCE" and out["missing_components"] == ["drift_hunt"] and list(out["retained_results"]) == ["review"] and out["supplements_used"] == 1, out
            st_ = load_state(cwd, d_)
            assert list(st_["retained"]) == ["review"] and list(st_["needing"]) == ["drift_hunt"], "C6 新完成併入 retained、其餘續缺"
            assert [(r["command"], r["status"], bool(r.get("shared_row"))) for r in rows() if r["dispatch_id"] == d_ and r["status"] in ("ok", "weak")] == [("review", "ok", False)], "C6 完成那項寫 ok 列"
            try:
                sup(d_, component="review")
                raise AssertionError("C6 已完成的項不得再補")
            except SeatError:
                pass
            sup(d_, component="drift_hunt")
            rd("rs5", d_, text=only(comp_resp(d_, supplement_id=f"{d_}-s2"), "drift_hunt"))
            out, code = col(d_)
            assert out["outcome"] == "COMPLETE" and out["score"] == 8 and out["strategic_findings"] == [{"title": "漂移"}], out
            assert [(r["command"], bool(r.get("shared_row"))) for r in rows() if r["dispatch_id"] == d_ and r["status"] == "ok"] == [("review", False), ("drift_hunt", True)]
            # 只補其中一項：另一項本次不處理、續缺；補證回程少了被指定的項＝INVALID
            d_ = started(command="review+drift_hunt")
            rd("rs6", d_, text=both_ne(d_))
            col(d_)
            sup(d_, component="review")
            rd("rs7", d_, text=only(comp_resp(d_, supplement_id=f"{d_}-s1"), "review"))
            out, _ = col(d_)
            assert out["outcome"] == "NEED_EVIDENCE" and out["missing_components"] == ["drift_hunt"] and list(out["retained_results"]) == ["review"], out
            d_ = started(command="review+drift_hunt")
            rd("rs8", d_, text=both_ne(d_))
            col(d_)
            sup(d_, component="review")
            rd("rs9", d_, text=only(comp_resp(d_, supplement_id=f"{d_}-s1"), "drift_hunt"))
            out, _ = col(d_)
            assert out["outcome"] == "NEED_FORMAT" and out["format_problems"] == ["review:missing_component"] and "retained_results" not in out, out
            # 用盡：保留已完成那項
            d_ = started(command="review+drift_hunt")
            rd("rs10", d_, text=both_ne(d_))
            col(d_)
            sup(d_, component="all")
            rd("rs11", d_, text=comp_resp(d_, dh=ne_dh, supplement_id=f"{d_}-s1"))
            assert col(d_)[0]["outcome"] == "NEED_EVIDENCE"
            sup(d_, component="drift_hunt")
            rd("rs12", d_, text=only(comp_resp(d_, dh=ne_dh, supplement_id=f"{d_}-s2"), "drift_hunt"))
            out, code = col(d_)
            assert out["reason"] == "evidence_rounds_exhausted" and code == 3 and list(out["retained_results"]) == ["review"] and out["missing_components"] == ["drift_hunt"], out
            assert col(d_, replay=True)[0]["retained_results"] == out["retained_results"], "C6 用盡後 replay 一致"
            # 單項 INCOMPLETE（另一項 NEED_EVIDENCE）：整份 INCOMPLETE、不可補證
            d_ = started(command="review+drift_hunt")
            rd("rs13", d_, text=comp_resp(d_, rv=ne_rv, dh={"status": "INCOMPLETE"}))
            out, code = col(d_)
            assert out["outcome"] == "INCOMPLETE" and code == 3 and "drift_hunt=INCOMPLETE" in out["reason"] and "retained_results" not in out, out
            try:
                sup(d_, component="all")
                raise AssertionError("C6 INCOMPLETE 不可補證")
            except SeatError:
                pass
            # C7 任何終態路徑：有效完成的 component 必有 ok 列（第一筆不標 shared_row），其餘項寫終態列；stats 計一次、wait_council 不誤判在跑
            with tempfile.TemporaryDirectory() as td7:
                c7 = Path(td7)
                (c7 / ".rsx").mkdir()
                assert sle_policy.lock(c7, "chatgpt-selfcheck", host="codex")["sha"] == os.environ["SLE_POLICY_SHA"]
                os.environ["SLE_SESSION_TAG"] = "sess-A"
                try:
                    ne7 = {"status": "NEED_EVIDENCE", "score": None, "evidence_requests": [{"need": "提供 council.md 原文"}], "findings": []}

                    def c7_step(dd, rid, **kw):
                        script["read"] = {"status": "ok", "fresh": True, "reply_id": rid, "human_turns": [], "reply_text": comp_resp(dd, _cwd=c7, **kw)}
                        return run("collect", cwd=td7, dispatch_id=dd, wait_min=0)

                    def c7_sup(dd):
                        script["send"] = sent_ok
                        assert run("supplement", cwd=td7, dispatch_id=dd, evidence_file=str(evf), phase=None, component="all")[0]["outcome"] == "SENT"

                    def c7_check(dd, since, bad_status, label):
                        lr = [json.loads(l_) for l_ in (c7 / ".rsx" / "run" / "council" / "log.chatgpt.jsonl").read_text(encoding="utf-8").splitlines()]
                        lr = [r_ for r_ in lr if r_["dispatch_id"] == dd]
                        okr = [r_ for r_ in lr if r_["status"] == "ok"]
                        assert [(r_["command"], bool(r_.get("shared_row"))) for r_ in okr] == [("review", False)], (label, okr)
                        badr = [r_ for r_ in lr if r_["status"] == bad_status]
                        assert [(r_["command"], bool(r_.get("shared_row"))) for r_ in badr] == [("drift_hunt", True)], (label, badr)
                        assert len({r_["ts"] for r_ in lr}) == len(lr), label
                        for cmd_ in ("review", "drift_hunt"):
                            _, foreign = wait_council.scan(c7, since, cmd_, ("chatgpt",), "sess-B")
                            assert foreign == [], (label, cmd_, foreign)
                        s7 = council_stats.summarize([r_ for r_ in lr])
                        assert s7["calls"][("chatgpt", "review")]["n"] == 1 and ("chatgpt", "drift_hunt") not in s7["calls"], (label, "stats 只計一次")

                    script["send"] = sent_ok
                    since7 = datetime.now(timezone.utc) - timedelta(minutes=5)
                    # (a) 補證用盡：首輪兩項皆 NEED_EVIDENCE，最後一輪其中一項 COMPLETE、另一項仍 NEED_EVIDENCE
                    da = run("dispatch", cwd=td7, command=COMPOSITE)[0]["dispatch_id"]
                    assert c7_step(da, "ga1", rv=ne7, dh=ne7)[0]["outcome"] == "NEED_EVIDENCE"
                    c7_sup(da)
                    assert c7_step(da, "ga2", rv=ne7, dh=ne7, supplement_id=f"{da}-s1")[0]["outcome"] == "NEED_EVIDENCE"
                    c7_sup(da)
                    out, code = c7_step(da, "ga3", dh=ne7, supplement_id=f"{da}-s2")
                    assert out["reason"] == "evidence_rounds_exhausted" and code == 3 and list(out["retained_results"]) == ["review"], out
                    c7_check(da, since7, "weak", "7a 用盡")
                    # (b) give-up：最後一輪完成一項、仍欠一項時放棄
                    db = run("dispatch", cwd=td7, command=COMPOSITE)[0]["dispatch_id"]
                    assert c7_step(db, "gb1", rv=ne7, dh=ne7)[0]["outcome"] == "NEED_EVIDENCE"
                    c7_sup(db)
                    assert c7_step(db, "gb2", dh=ne7, supplement_id=f"{db}-s1")[0]["outcome"] == "NEED_EVIDENCE"
                    out, _ = run("collect", cwd=td7, dispatch_id=db, wait_min=0, give_up=True)
                    assert out["reason"] == "abandoned_by_caller" and list(out["retained_results"]) == ["review"], out
                    c7_check(db, since7, "weak", "7b give-up")
                    # (c) 首輪一項 COMPLETE、一項 INCOMPLETE：log 與輸出一致
                    dc = run("dispatch", cwd=td7, command=COMPOSITE)[0]["dispatch_id"]
                    out, _ = c7_step(dc, "gc1", dh={"status": "INCOMPLETE"})
                    assert out["outcome"] == "INCOMPLETE" and list(out["retained_results"]) == ["review"], out
                    c7_check(dc, since7, "weak", "7c 首輪 COMPLETE+INCOMPLETE")
                finally:
                    os.environ.pop("SLE_SESSION_TAG", None)
            # C3 replay 與 _collect 同一個 flatten（TRACE=0 重讀；INCOMPLETE 也不 KeyError）
            os.environ["SLE_COUNCIL_TRACE"] = "0"
            try:
                d_ = started(command="review+drift_hunt")
                rd("rc7", d_, text=comp_resp(d_))
                script["done"] = [{"status": "error"}, {"status": "ok"}]
                first, _ = col(d_)
                again, _ = col(d_)
                assert first["outcome"] == again["outcome"] == "COMPLETE" and again["recovered"], again
                assert all(first[k] == again[k] for k in ("score", "findings", "strategic_findings", "coverage", "report_markdown", "contracts_read")), "C3 replay 與 collect 一致"
            finally:
                os.environ.pop("SLE_COUNCIL_TRACE", None)
                script["done"] = {"status": "ok"}
            rd("rc7b", cdid, text=comp_resp(cdid))
            out, _ = col(cdid, replay=True)
            assert out["recovered"] and out["outcome"] == "COMPLETE" and out["score"] == 8, "C3 有已存回覆的 replay"
            # C4 log 下游（直接呼叫函式，列是真實派發寫出的 chatgpt 列）：wait_council foreign 判定、--merge-log、council_stats、check_goal_ledger
            with tempfile.TemporaryDirectory() as td4:
                c4 = Path(td4)
                os.environ["SLE_SESSION_TAG"] = "sess-A"
                try:
                    script["send"] = sent_ok
                    dd = run("dispatch", cwd=td4, command=COMPOSITE)[0]["dispatch_id"]
                    since = datetime.now(timezone.utc) - timedelta(minutes=5)
                    _, foreign = wait_council.scan(c4, since, "review", ("chatgpt",), "sess-B")
                    assert len(foreign) == 2 and any("drift_hunt" in f_ for f_ in foreign), f"C4 未收回時兩個 component 都是他線在跑：{foreign}"
                    script["read"] = {"status": "ok", "fresh": True, "reply_id": "rc8", "human_turns": [], "reply_text": comp_resp(dd, _cwd=c4)}
                    assert run("collect", cwd=td4, dispatch_id=dd, wait_min=0)[0]["outcome"] == "COMPLETE"
                    for cmd_ in ("review", "drift_hunt"):
                        _, foreign = wait_council.scan(c4, since, cmd_, ("chatgpt",), "sess-B")
                        mine, _ = wait_council.scan(c4, since, cmd_, ("chatgpt",), "sess-A")
                        assert foreign == [] and mine["chatgpt"]["status"] == "ok", f"C4 起訖要成對、不誤判未完成：{cmd_} {foreign}"
                    council._merge_log(c4)
                    master = [json.loads(l_) for l_ in (c4 / ".rsx" / "run" / "council" / "log.jsonl").read_text(encoding="utf-8").splitlines()]
                    assert sorted(r_["command"] for r_ in master) == ["drift_hunt", "drift_hunt", "review", "review"], f"C4 --merge-log 不吃列（四列 ts 各異）：{master}"
                    s4 = council_stats.summarize(council_stats.read_logs(c4))
                    one = [r_ for r_ in master if r_["status"] == "ok" and not r_.get("shared_row")][0]
                    assert s4["calls"][("chatgpt", "review")]["n"] == 1 and ("chatgpt", "drift_hunt") not in s4["calls"], "C4 council_stats 一次實體呼叫只計一次"
                    assert s4["calls"][("chatgpt", "review")]["elapsed_s"] == int(one["elapsed_s"]), "C4 elapsed_s 不雙計"
                    recs4, cnt4, _fb = check_goal_ledger._collect(c4, since, [])
                    assert recs4["review"][0][2] == "chatgpt" and recs4["drift"][0][2] == "chatgpt" and not cnt4.get("log 壞行"), (recs4, cnt4)
                    # 沒有回覆的失敗列（UNAVAILABLE）：第二筆照樣標 shared_row，只是沒有 shared_reply
                    dd2 = run("dispatch", cwd=td4, command=COMPOSITE)[0]["dispatch_id"]
                    script["read"] = {"status": "handoff", "error": "challenge"}
                    assert run("collect", cwd=td4, dispatch_id=dd2, wait_min=0)[0]["outcome"] == "UNAVAILABLE"
                    frows = [r_ for r_ in (json.loads(l_) for l_ in (c4 / ".rsx" / "run" / "council" / "log.chatgpt.jsonl").read_text(encoding="utf-8").splitlines())
                             if r_["dispatch_id"] == dd2 and r_["status"] == "unavailable"]
                    assert len(frows) == 2 and frows[1]["shared_row"] and "shared_reply" not in frows[1] and all(r_["elapsed_s"] > 0 for r_ in frows), frows
                finally:
                    os.environ.pop("SLE_SESSION_TAG", None)
            # C5 log_pending 兩筆原子落地：終態存檔後、寫 log 前被殺，補寫完整且不重複；舊版單筆 dict 的 log_pending 載入後轉成 list 仍可補寫
            d5 = started(command=COMPOSITE)
            rd("rc9", d5, text=comp_resp(d5))
            real_flush = globals()["_flush_log"]

            def die_flush(c_, s_):
                if s_.get("log_pending"):
                    raise _Boom()

            globals()["_flush_log"] = die_flush
            try:
                col(d5)
                raise AssertionError("C5 應被中斷")
            except _Boom:
                pass
            finally:
                globals()["_flush_log"] = real_flush
            st5 = load_state(cwd, d5)
            assert len(st5["log_pending"]) == 2 and st5["finished"] and not [r_ for r_ in rows() if r_["dispatch_id"] == d5 and r_["status"] == "ok"], "C5 兩筆同一次落地、log 還沒寫"
            out, _ = col(d5)
            assert out["recovered"] and len([r_ for r_ in rows() if r_["dispatch_id"] == d5 and r_["status"] == "ok"]) == 2 and load_state(cwd, d5)["log_pending"] is None, "C5 補寫完整"
            d6 = started()
            probe_row = _build_row(load_state(cwd, d6), status="legacy_probe", exit=0)
            raw6 = json.loads(state_file(cwd, d6).read_text(encoding="utf-8"))
            raw6["log_pending"] = probe_row  # 部署前存檔的舊格式：單筆 dict
            state_file(cwd, d6).write_text(json.dumps(raw6), encoding="utf-8")
            st6 = load_state(cwd, d6)
            assert st6["log_pending"] == [probe_row], "C5 舊 dict 轉 list"
            _flush_log(cwd, st6)
            assert any(r_["ts"] == probe_row["ts"] for r_ in rows()) and load_state(cwd, d6)["log_pending"] is None, "C5 舊格式補寫"
            # C6 合併派發與接續整合：合併可被接續、也可接續別的 review／drift_hunt；延續輪的合併回覆要在頂層維持 continuation／independence
            dcc = started(command=COMPOSITE)
            rd("rc10", dcc, text=comp_resp(dcc))
            assert col(dcc)[0]["outcome"] == "COMPLETE"
            out, _ = cont(dcc, command="review")
            assert out["continuation"] and out["continued_from"] == dcc, out
            Xr = finished_x()
            out, _ = cont(Xr, command=COMPOSITE)
            Yc2 = out["dispatch_id"]
            assert out["continuation"] and rq(Yc2)["command"] == COMPOSITE and rq(Yc2)["continuation"] is True, out
            rd("rc11", Yc2, text=comp_resp(Yc2))
            assert "continuation_not_echoed" in col(Yc2)[0]["reason"], "C6 延續輪的合併回覆缺 continuation＝INVALID"
            Yc3 = cont(finished_x(), command=COMPOSITE)[0]["dispatch_id"]
            rd("rc12", Yc3, text=comp_resp(Yc3, continuation=True, reviewer=CONT_RV))
            out, _ = col(Yc3)
            assert out["outcome"] == "COMPLETE" and out["continuation"] is True, out
            # D 回歸：沒給 --continue-from 的派發請求不新增欄位；自檢全程沒碰使用者的冷卻檔
            assert not ({"continuation", "prior_dispatch_id"} & set(rq(started()))), "D 向下相容"
            assert _cool_file().resolve() != real_home_cf.resolve(), "D 自檢的冷卻檔必須隔離在暫存目錄，不是使用者的（不比 mtime：同時有真實派發在用同一個桥接時 mtime 會合法變動）"
    finally:
        bridge, ensure_pushed, make_check_ref = saved
        random.uniform = real_uniform0
    # 4 找不到橋接 → 不可用，不丟例外
    old = os.environ.get("SLE_GPT_BRIDGE")
    os.environ["SLE_GPT_BRIDGE"] = str(Path(__file__).with_name("no_such_bridge.py"))
    from unittest.mock import patch
    try:
        with tempfile.TemporaryDirectory() as etd, patch.object(Path, "home", return_value=Path(etd)):  # 自動搜尋也落空才算找不到
            assert _bridge_run(["read"], ".", 5)["error"] == "bridge_not_found", "4"
            assert cmd_probe(argparse.Namespace())[0]["ready"] is False, "4b probe 要回 ready=false"
    finally:
        if old is None:
            os.environ.pop("SLE_GPT_BRIDGE", None)
        else:
            os.environ["SLE_GPT_BRIDGE"] = old
    # 4e 覆寫指向不存在檔案時退回自動搜尋（先 web-consult 後 chatgpt-web-consult）；新舊版 CLI 的 --provider 判斷
    with tempfile.TemporaryDirectory() as htd:
        home_ = Path(htd)
        old_ = home_ / ".claude/skills/chatgpt-web-consult/scripts/gpt_consult.py"
        new_ = home_ / ".agents/skills/web-consult/scripts/gpt_consult.py"
        old_.parent.mkdir(parents=True)
        old_.write_text("import sys, json\nprint(json.dumps({'argv': sys.argv[1:]}) if '--help' not in sys.argv else 'usage: gpt_consult.py send')\n", encoding="utf-8")
        with patch.object(Path, "home", return_value=home_), patch.dict(os.environ, {"SLE_GPT_BRIDGE": str(home_ / "gone.py")}):
            assert find_bridge() == old_, "4e 覆寫不存在時退回自動搜尋（只有舊名）"
            new_.parent.mkdir(parents=True)
            new_.write_text("import sys, json\nprint(json.dumps({'argv': sys.argv[1:]}) if '--help' not in sys.argv else ('usage: gpt_consult.py send [--provider P]' if sys.argv[1:2] == ['send'] else 'usage: gpt_consult.py {send,read,done}'))\n", encoding="utf-8")
            assert find_bridge() == new_, "4e 新名優先於舊名"
            _PROVIDER_CAP.clear()
            assert _bridge_has_provider(new_) and not _bridge_has_provider(old_), "4e send --help 判斷新舊版（頂層 --help 不列 --provider）"
            r_ = _bridge_run(["send", "--new"], htd, 20)
            assert r_["argv"][-2:] == ["--provider", "chatgpt"], f"4e 新版 send argv 要帶 --provider chatgpt：{r_}"
            os.environ["SLE_GPT_BRIDGE"] = str(old_)
            r_ = _bridge_run(["send", "--new"], htd, 20)
            assert "--provider" not in r_["argv"], f"4e 舊版不帶 --provider：{r_}"
    assert _presend({"status": "send_uncertain"}, False) is False and _presend({"status": "send_uncertain"}, True) is False, "4e send_uncertain 無網址不得判 not_sent"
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
        registry_line = next((line for line in raw.splitlines() if line.startswith(b"WEB_SEATS = (")), None)
        assert registry_line and b'"chatgpt"' in registry_line, "5 登記表格式變了，這項測試要跟著改"
        reg.write_bytes(raw.replace(registry_line, registry_line[:-1] + b', "fakeseat")'))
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
        for _seat in ("chatgpt", "gemini_web"):
            (dst / f"{_seat}_seat.py").write_text(
                f"import json\nprint(json.dumps({{'outcome':'PROBE','seat':'{_seat}','ready':True}}))\n",
                encoding="utf-8")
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
        current = {x["seat"]: x["ready"] for x in lst2["seats"]}
        assert current.get("fakeseat") is False and len(lst2["seats"]) == len(lst["seats"]) \
            and all(current.get(seat) is True for seat in {x["seat"] for x in lst["seats"] if x["seat"] != "fakeseat"}), \
            f"5 一席壞掉不能拖垮 list：{lst2}"
        tail = ("import sys;sys.path.insert(0, sys.argv[1]);from pathlib import Path;from datetime import *;import council, wait_council;"
                "council._merge_log(Path(sys.argv[2]));"
                "m,_=wait_council.scan(Path(sys.argv[2]), datetime.now(timezone.utc)-timedelta(minutes=5), 'review', ('fakeseat',), '');"
                "print(sorted(m))")
        res = sub("-c", tail, str(dst), str(wd))
        assert "fakeseat" in res.stdout.splitlines()[-1], f"5 下游（merge-log、wait_council）要認得它的結果列：{res.stdout}{res.stderr[-300:]}"
    _web_core.authorize_dispatch = _real_dispatch_authorizer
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
    d.add_argument("--continue-from", metavar="DISPATCH_ID", help="接續前一個派發的同一個對話（同 change＋target_repo；條件不成立退回新對話並在 warnings 寫原因）")
    d.add_argument("--ack-human", action="store_true", help="只在接續時有效：已讀過使用者在網頁的插話，重派時一併標記處理")
    c = sub.add_parser("collect")
    c.add_argument("--cwd", required=True)
    c.add_argument("--dispatch-id", required=True)
    c.add_argument("--wait-min", type=int, default=8)
    c.add_argument("--ack-human", action="store_true")
    c.add_argument("--retry", action="store_true", help="橋接暫時性故障（unavailable）後重新嘗試收回")
    c.add_argument("--replay", action="store_true", help="結論已落地但上次沒送到你手上（輸出前被中斷）：重播")
    c.add_argument("--confirm-reply", metavar="SHA256", help="Trust 主持者核實回覆後，僅在本機結清送達")
    c.add_argument("--give-up", action="store_true", help="不再等：把這次派發終結成 INCOMPLETE（走降級）")
    c.add_argument("--recovery-action-id")
    c.add_argument("--recovery-action-payload-digest")
    s = sub.add_parser("supplement")
    s.add_argument("--cwd", required=True)
    s.add_argument("--dispatch-id", required=True)
    s.add_argument("--evidence-file")
    s.add_argument("--format-repair", action="store_true", help="NEED_FORMAT 之後送一次格式修正訊息（不需 --evidence-file；每派發 1 次，與補證額度分開）")
    s.add_argument("--phase", choices=["independent", "cross_review"])
    s.add_argument("--component", action="append", choices=[*COMPONENTS, "all"], help="合併派發補證時必填：可重複，或 all＝全部仍缺的項")
    s.add_argument("--inventory-file")
    s.add_argument("--inventory-inline", action="store_true")
    s.add_argument("--attach", nargs="*")
    s.add_argument("--ack-human", action="store_true", help="已讀過使用者在網頁的插話，補證時一併標記處理")
    s.add_argument("--resend", action="store_true", help="上次補證在送出途中被中斷、確定沒送達時，退回該轉移重送")
    s.add_argument("--timeout-min", type=int)
    st_ = sub.add_parser("status")
    st_.add_argument("--cwd", required=True)
    st_.add_argument("--dispatch-id")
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
