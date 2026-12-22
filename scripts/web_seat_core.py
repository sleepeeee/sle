#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Provider-neutral persistence and command lifecycle primitives for web seats.

Transport, seat identity, protocol validation, and error types are supplied by
the seat module. This module intentionally knows nothing about a browser or a
provider's credentials.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterator

WEB_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .-]{0,63}")
WEB_EFFORTS = ("low", "medium", "high")


def web_model(seat: str) -> dict:
    """只讀使用者偏好，專案內容不能替使用者改網頁模型。"""
    path = Path.home() / ".sle" / "web-models.json"
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(config, dict) or config.keys() - {"chatgpt", "gemini_web"}:
        raise ValueError("invalid web-models.json")
    if seat not in config:
        return {}
    entry = config[seat]
    if entry == {"selection": "current"}:
        return entry
    if (not isinstance(entry, dict) or set(entry) - {"selection"} != {"model", "effort"}
            or entry.get("selection", "prefer") not in ("prefer", "require", "current")
            or not isinstance(entry["model"], str) or not WEB_MODEL_RE.fullmatch(entry["model"])
            or entry["effort"] not in WEB_EFFORTS):
        raise ValueError(f"invalid web-models.json: {seat}")
    return entry


def delivery_possible(row):
    """與送前失敗衝突的送達跡象，優先於可重試或換席訊號。"""
    return (row.get("phase") == "after_send" or row.get("send_state") not in (None, "not_sent", "intent")
            or any(row.get(k) for k in ("conv_url", "message_id", "send_message_id", "send_unconfirmed",
                                        "send_uncertain", "after_send", "sent")))


def web_selection(pref, current=False):
    """當次略過選模不可放寬強制條件。"""
    mode = (pref or {}).get("selection", "prefer" if pref else "current")
    return "current" if current and mode == "prefer" else mode


_DID = re.compile(r"[A-Za-z0-9_.-]{8,64}")
_gateway_dispatch = threading.local()

# Only these proven channel failures (not arbitrary local input errors) activate Web fallback.
WEB_UNAVAILABLE_BEFORE_SEND = {"gemini_web": frozenset({"web_model_unavailable", "web_page_budget_exhausted"})}


@contextmanager
def gateway_dispatch_context(*, natural=False):
    """web_seat.py 在行程內呼叫 adapter 時用；natural=True 才開自然語言回程（不改全域預設）。"""
    previous_natural = natural_review()
    _gateway_dispatch.natural = natural
    try:
        yield
    finally:
        _gateway_dispatch.natural = previous_natural


@contextmanager
def _operation(a):
    """在取送出權時仍可讀取本次派發或補件的專案，不能拿橋接程式的工作目錄當政策來源。"""
    previous = getattr(_gateway_dispatch, "operation", None)
    _gateway_dispatch.operation = a
    try:
        yield
    finally:
        _gateway_dispatch.operation = previous


def invoke_transport(transport: Callable, argv: list[str], cwd: str, timeout_s: int) -> dict:
    """Call an injected seat transport using the shared argv/cwd/timeout shape."""
    return transport(argv, cwd, timeout_s)


def build_log_row(state: dict, *, seat: str, source: str, now: str, duplicate: int = 0, **fields) -> dict:
    """Build a provider-labelled council row while keeping timestamp semantics shared."""
    request = state["request"]
    started = datetime.fromisoformat(state["started"])
    if fields.get("status") == "dispatch_start":
        timestamp = started + timedelta(microseconds=duplicate)
    else:
        state["row_n"] = state.get("row_n", 0) + 1
        timestamp = started - timedelta(microseconds=state["row_n"])
    record = {"event_id": uuid.uuid4().hex,
              "ts": timestamp.isoformat(), "started": state["started"], "arm": seat, "command": request["command"],
              **({"policy_sha": state["policy_sha"], "policy_run_id": state.get("policy_run_id")} if state.get("policy_sha") else {}),
              "session": state.get("session", ""), "change": request["change"], "round": request["round"],
              "dispatch_id": request["dispatch_id"], "phase": state["expected_phase"], "conv_url": state.get("conv_url"),
              **({"resource_observation": state["resource_observation"]} if state.get("resource_observation") else {}),
              "source": source, **fields}
    if request.get("continuation"):
        record.update(continuation=True, prior_dispatch_id=request.get("prior_dispatch_id"))
    if request.get("stage"):
        record["stage"] = request["stage"]
    if fields.get("status") != "dispatch_start":
        record.setdefault("finished_at", now)
        read_stats = state.get("read_stats") or {}
        record.setdefault("reads", read_stats.get("read", 0))
        record.setdefault("r429", read_stats.get("r429", 0))
    return record


def capture_authorization(state, record, source, completed_at, command=None, *, cwd=None):
    """網頁回覆沒有授權證據可核對：回覆紀錄固定標未知，判斷由主代理讀原件。"""
    record["completion_authorization"] = {"status": "unknown"}


def input_digests(a) -> dict:
    """本次派發實際送出的輸入檔（--attach／context／inventory）的 {絕對路徑: sha256}，記進 state。"""
    out = {}
    for path in [*(getattr(a, "attach", None) or []), getattr(a, "context_file", None),
                 getattr(a, "inventory_file", None), getattr(a, "evidence_file", None)]:
        if path and Path(path).is_file():
            resolved = Path(path).resolve()
            digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
            out[str(resolved)] = digest
    return out


# 口吻照使用者平常說話（2026-12-18 統計 357 則：口語、「我們」「幫我」「然後」、問句、不條列、不帶編號）。
# 工單式題目（派發編號、40 位 SHA、「依 context-file」）會被 Gemini 當成機器人而回罐頭拒答。
CLOSING = "照你自己的判斷就好。看完跟我說你實際讀了哪些、發現什麼問題（附檔名和行號），還有哪裡你沒把握或沒讀到。"


def research_prompt(a, evidence: str) -> str:
    parts = (a.mission, a.task, a.focus, evidence, CLOSING)
    return "\n\n".join(dict.fromkeys(s.strip() for s in parts if s and s.strip()))


def natural_review():
    return getattr(_gateway_dispatch, "natural", False)


def review_prompt(a, evidence, github: bool = True):
    """github=False（Gemini 網頁）：它看不到 GitHub，不給版本碼與契約位置，只留短版本號方便對照。"""
    ver = f"{a.base_sha[:7]} 到 {a.head_sha[:7]}" if a.base_sha else a.head_sha[:7]
    head = f"嗨，幫我看一下我們在 {a.target_repo} 這次的改動（版本 {ver}）。"
    if github:
        head += f"GitHub 上要看的是 {a.head_sha} 這個版本，審查方式照 {a.sle_repo}@{a.sle_sha} 裡 SLE 的說明。"
    return head + "\n\n" + research_prompt(a, evidence)


def engineering_question(cwd, state):
    path = state_path(Path(cwd), state["request"]["dispatch_id"], ValueError).with_suffix(".request.md")
    if path.is_symlink() or not path.is_file():
        raise ValueError("找不到原派件")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != state["request_sha256"]:
        raise ValueError("原派件已變更，請核對原對話")
    return raw.decode()


def natural_reply(state):
    return state.get("natural_reply") is True


def _reply_original(cwd, did, last, digest):
    path = Path(last.get("saved") or last.get("path") or "").resolve()
    if path.parent != council_dir(cwd).resolve() / "web" or not path.name.startswith(did + ".reply"):
        raise ValueError("回覆原件位置不符")
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    if not text.strip() or digest not in (hashlib.sha256(raw).hexdigest(), hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest()):
        raise ValueError("回覆原件已變更或空白")
    return path, text


def replay_original(cwd, state, final):
    """只驗原件與當時授權，不重讀網站或重新計席。"""
    replies = state.get("reply_hashes") or state.get("replies") or []
    try:
        reply = replies[-1]
        digest = final["reply_sha256"]
        report, _ = _reply_original(cwd, state["request"]["dispatch_id"], reply, digest)
        return (digest == reply["sha256"] and str(report) == final["report"]
                and reply["native_conversation"] == state["conv_url"]
                and reply.get("completion_authorization", {"status": "unknown"}) == final["completion_authorization"])
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return False


def receive_original(cwd: Path, state: dict, digest: str) -> dict:
    if not natural_reply(state):
        raise ValueError("非本次自然語言派件")
    # 工程原件只供讀取，不寫成已審通過。
    did = state["request"]["dispatch_id"]
    replies = state.get("reply_hashes") or state.get("replies") or []
    if (len(replies) != 1 or not state.get("conv_url") or state.get("send_uncertain")
            or state.get("send_state") != "sent" or state.get("supplements")
            or replies[0].get("native_conversation") != state["conv_url"] or replies[0]["sha256"] != digest):
        raise ValueError("回到原對話核對，勿重送")
    path, _ = _reply_original(cwd, did, replies[0], digest)
    return {"outcome": "OK_PARTIAL", "dispatch_id": did, "reply_sha256": digest, "report": str(path),
            "late": replies[0].get("late", False),
            "completion_authorization": replies[0].get("completion_authorization", {"status": "unknown"})}


def council_dir(cwd: Path) -> Path:
    return cwd / ".rsx" / "run" / "council"


def state_path(cwd: Path, dispatch_id: str, error_type: type[Exception]) -> Path:
    if not _DID.fullmatch(dispatch_id or ""):
        raise error_type("dispatch_id 只可含英數與 ._-，長度 8–64")
    return council_dir(cwd) / "web" / f"{dispatch_id}.json"


def state_owner(state: dict) -> str | None:
    """Identify persisted Web state without letting one provider load another's work."""
    provider = state.get("provider")
    if provider in {"chatgpt", "gemini_web"}:
        return provider
    protocol = state.get("protocol") or (state.get("request") or {}).get("protocol")
    if protocol == "sle-council-gemini/v1":
        return "gemini_web"
    if protocol == "sle-council-web/v1" or "topic" in state:
        return "chatgpt"
    return None


def read_state(cwd: Path, dispatch_id: str, error_type: type[Exception], expected_seat: str | None = None) -> dict:
    path = state_path(cwd, dispatch_id, error_type)
    if not path.is_file():
        raise error_type(f"找不到派發狀態：{path}")
    for attempt in range(8):
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            break
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(0.02 * (attempt + 1))
    owner = state_owner(state)
    if expected_seat and owner != expected_seat:
        raise error_type(f"Web state owner mismatch: expected {expected_seat}, observed {owner or 'unknown'}")
    if not isinstance(state.get("request"), dict) or state["request"].get("dispatch_id") != dispatch_id:
        raise error_type(f"Web state dispatch mismatch: requested {dispatch_id}, observed "
                         f"{(state.get('request') or {}).get('dispatch_id') if isinstance(state.get('request'), dict) else 'unknown'}")
    for key, value in (("collected", []), ("replies", []), ("supplements", []), ("send_uncertain", False), ("row_n", 0),
                       ("awaiting", "reply"), ("pending", None), ("ack_pending", None), ("last_need", None), ("final", None),
                       ("cross_used", False), ("session", ""), ("read_errors", 0), ("log_pending", None),
                       ("read_stats", {"read": 0, "r429": 0, "r5xx": 0, "timeout": 0, "waited_s": 0}), ("send_state", None),
                       ("continues", None), ("successor", None), ("prior_collected", []), ("chain_bytes", None), ("replay_pending", False)):
        state.setdefault(key, value)
    if isinstance(state.get("log_pending"), dict):
        state["log_pending"] = [state["log_pending"]]
    if isinstance(state.get("finished"), str):
        state["finished"] = {"ts": state["finished"], "status": "unknown", "outcome": "", "phase": ""}
    return state


def read_web_record(path: Path) -> dict | None:
    """舊請求副本沒有狀態外層。Gemini 的合法派件編號也可能以 .request 結尾。"""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("state envelope is invalid")
    if path.name.endswith(".request.json") and "request" not in raw:
        return None
    return raw


def create_state(cwd: Path, state: dict, error_type: type[Exception], expected_seat: str | None = None) -> None:
    if expected_seat and state_owner(state) != expected_seat:
        raise error_type(f"Web state owner mismatch: expected {expected_seat}, observed {state_owner(state) or 'unknown'}")
    path = state_path(cwd, state["request"]["dispatch_id"], error_type)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f".new-{uuid.uuid4().hex}")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        if not natural_review():
            os.link(temp, path)
            return
        # 編號只代表單次派發。用現有原件確認同一工程工作沒有未對帳派件。
        req = state["request"]
        keys = ("target_repo", "change", "stage", "round", "head_sha")
        with file_lock(path.parent / ".dispatch.lock", error_type) as acquired:
            if not acquired:
                raise error_type("policy_denied: 網頁席正在保存派件，請查原件")
            for prior in path.parent.glob("*.json"):
                old = read_web_record(prior)
                if old is None:
                    continue
                if old.get("send_state") == "not_sent" and not old.get("send_uncertain"):
                    continue
                if old.get("finished") and not old.get("send_uncertain") and old.get("send_state") == "sent":
                    continue
                other = old.get("request") or {}
                if (all(req.get(k) == other.get(k) for k in keys)
                        and set(req["command"].split("+")).intersection(other.get("command", "").split("+"))):
                    raise error_type(f"policy_denied: 同一工作尚待對帳，請查 {prior.stem}，不要重送")
            os.link(temp, path)
    except FileExistsError:
        raise error_type(f"dispatch_id 已用過：{state['request']['dispatch_id']}（不可重用；要補證請用 supplement）")
    finally:
        temp.unlink(missing_ok=True)


def write_state(cwd: Path, state: dict, error_type: type[Exception], expected_seat: str | None = None) -> None:
    if expected_seat and state_owner(state) != expected_seat:
        raise error_type(f"Web state owner mismatch: expected {expected_seat}, observed {state_owner(state) or 'unknown'}")
    path = state_path(cwd, state["request"]["dispatch_id"], error_type)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    for attempt in range(6):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.02 * (attempt + 1))


def flush_log(cwd: Path, state: dict, seat: str, save: Callable[[Path, dict], None]) -> None:
    """Idempotently finish a log write recorded in state before interruption."""
    if state_owner(state) != seat:
        raise ValueError(f"Web log owner mismatch: expected {seat}, observed {state_owner(state) or 'unknown'}")
    records = state.get("log_pending")
    if not records:
        return
    directory = council_dir(cwd)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"log.{seat}.jsonl"
    seen_ids = set()
    seen_legacy_ts = set()
    for line in (path.read_text(encoding="utf-8").splitlines() if path.exists() else []):
        try:
            row = json.loads(line)
            if row.get("event_id"):
                seen_ids.add(row["event_id"])
            else:
                seen_legacy_ts.add(row.get("ts"))
        except ValueError:
            continue
    with path.open("a", encoding="utf-8") as stream:
        for record in records:
            event_id = record.get("event_id")
            if (event_id and event_id not in seen_ids) or (not event_id and record.get("ts") not in seen_legacy_ts):
                if event_id:
                    seen_ids.add(event_id)
                else:
                    seen_legacy_ts.add(record.get("ts"))
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    state["log_pending"] = None
    save(cwd, state)


def ensure_not_sent_row(cwd: Path, state: dict, seat: str, source: str, now: str, save: Callable[[Path, dict], None],
                        reason: str) -> None:
    """Idempotently give a definitely-not-sent dispatch its terminal owner row (status `not_sent`).

    The `dispatch_start` row alone reads as an unsettled external effect forever; this row (deterministic event id,
    de-duplicated by flush_log) closes it. Callers write it in the same state transition that marks the dispatch not
    sent; every later collect re-runs this to repair a crash between the two."""
    if seat == "gemini_web" and reason == "error:web_model_unavailable:model_unavailable":
        reason = "web_model_unavailable"
    if reason not in WEB_UNAVAILABLE_BEFORE_SEND.get(seat, ()):
        return
    event_id = f"{state['request']['dispatch_id']}:not_sent"
    path = council_dir(cwd) / f"log.{seat}.jsonl"
    if path.is_file() and event_id in path.read_text(encoding="utf-8"):
        return
    pending = state.get("log_pending") or []
    if isinstance(pending, dict):
        pending = [pending]
    if not any(row.get("event_id") == event_id for row in pending):
        pending = [*pending, build_log_row(state, seat=seat, source=source, now=now, status="not_sent",
                                           outcome="UNAVAILABLE", reason=reason, event_id=event_id)]
    state["log_pending"] = pending
    save(cwd, state)
    flush_log(cwd, state, seat, save)


@contextmanager
def file_lock(path: Path, env_error: type[Exception]) -> Iterator[bool]:
    """A process lock whose ownership is released by the OS when a process exits."""
    fd = os.open(path, os.O_CREAT | os.O_RDWR)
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
                raise env_error(f"取鎖失敗（不是鎖衝突，可能是不支援鎖的檔案系統或權限）：{exc}")
        if got:
            try:
                os.lseek(fd, 1, os.SEEK_SET)
                os.write(fd, str(os.getpid()).encode().ljust(16))
            except OSError:
                pass
        yield got
    finally:
        if got and sys.platform == "win32":
            try:
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        os.close(fd)


def run_locked(a, *, error_type, state_path_fn, lock, holder_pid, orphan, orphan_note, tracking, handler):
    """Shared recovery guard for collect/supplement entrypoints."""
    cwd = Path(a.cwd)
    if not cwd.is_absolute():
        raise error_type("--cwd 必須是絕對路徑")
    path = state_path_fn(cwd, a.dispatch_id)
    if not path.is_file():
        raise error_type(f"找不到派發狀態：{path}")
    with lock(cwd, a.dispatch_id) as acquired:
        if not acquired:
            return {"outcome": "BUSY", "dispatch_id": a.dispatch_id,
                    "reason": "another_process_is_working_on_this_dispatch",
                    "holder_pid": holder_pid(cwd, a.dispatch_id)}, 3
        pid = orphan(cwd, a.dispatch_id)
        if pid:
            return {"outcome": "BUSY", "dispatch_id": a.dispatch_id,
                    "reason": "orphan_bridge_still_running", "holder_pid": pid,
                    "note": orphan_note}, 3
        with tracking(cwd, a.dispatch_id), _operation(a):
            return handler(a)


WEB_TOKEN_ENV = "SLE_WEB_DISPATCH_TOKEN"


def web_send_allowed(cwd, seat: str) -> str | None:
    """外送邊界的政策兩項：consent.web_transfer 為 allow 且該席 enabled。允許回 None，否則回原因。"""
    import sle_policy
    try:
        policy = sle_policy.resolve(cwd)["policy"]
        if policy["consent"]["web_transfer"] != "allow":
            return "consent.web_transfer 不是 allow"
        if not policy["council"]["seats"][seat]["enabled"]:
            return f"council.seats.{seat}.enabled 為 false"
    except (sle_policy.PolicyError, KeyError, TypeError) as exc:
        return f"政策無法解析：{exc}"
    return None


def authorize_dispatch(a, seat, env=None):
    """送出前的外送邊界：一次性權杖（只在 seats.py 給網頁子行程的環境，讀完即移除）＋ web_send_allowed。

    誠實限制：權杖是防誤用的軟性邊界，不是防惡意；真正的外送閘門是同意與席位啟用。"""
    env = os.environ if env is None else env
    token = env.pop(WEB_TOKEN_ENV, None)
    if not token or len(token) < 16:
        return "dispatch 缺派發權杖；網頁席只能由 scripts/seats.py 派發"
    return web_send_allowed(a.cwd, seat)


def run_dispatch(a, *, seat, lock, holder_pid, tracking, handler):
    """Serialize a fresh dispatch and track its transport process."""
    cwd = Path(a.cwd)
    with lock(cwd, a.dispatch_id) as acquired:
        if not acquired:
            return {"outcome": "BUSY", "dispatch_id": a.dispatch_id,
                    "reason": "another_process_is_working_on_this_dispatch",
                    "holder_pid": holder_pid(cwd, a.dispatch_id)}, 3
        why = web_send_allowed(cwd, seat)  # 前置的 git fetch 與等鎖期間使用者可能撤回同意
        if why:
            return {"outcome": "ERROR", "error": f"policy_denied: {why}"}, 4
        with tracking(cwd, a.dispatch_id), _operation(a):
            return handler()


def require_web_send(cwd, seat: str, error_type: type[Exception]) -> None:
    """supplement／--continue-from 送出前的授權：只核對 web_send_allowed。"""
    if why := web_send_allowed(cwd, seat):
        raise error_type(f"policy_denied: {why}")


def status_rows(cwd: Path, *, load, send_state, lock, expected_seat: str | None = None, clock=time.time) -> tuple[list[dict], list[str]]:
    rows = []
    directory = council_dir(cwd) / "web"
    for path in sorted(directory.glob("*.json")):
        try:
            raw = read_web_record(path)
            if raw is None:
                continue
            if not isinstance(raw.get("request"), dict):
                raise ValueError("state envelope/request is invalid")
            owner = state_owner(raw)
            if expected_seat and owner and owner != expected_seat:
                continue
            if expected_seat and owner is None:
                rows.append({"dispatch_id": path.stem, "command": "?", "phase": "?", "state": "owner_unknown",
                             "error": "provider identity is missing; refusing to expose this state to an adapter"})
                continue
            state = load(cwd, path.stem)
            finished = state.get("finished")
            send = send_state(state)
            if not finished and send == "intent":
                with lock(cwd, path.stem) as acquired:
                    if acquired:
                        send, finished = "not_sent", {"status": "not_sent"}
            label = (f"finished:{finished['status']}" if finished else "need_evidence" if state["awaiting"] == "evidence" else "need_format" if state["awaiting"] == "format" else "pending")
            settlement_pending = bool(state.get("log_pending") or state.get("ack_pending"))
            if settlement_pending:
                label = "unsettled"
            remaining = state["deadline"] - clock()
            rows.append({"dispatch_id": path.stem, "provider": state_owner(state), "command": state["request"]["command"], "phase": state["expected_phase"], "state": label,
                         "stage": state["request"].get("stage"), "round": state["request"].get("round"),
                         "run_id": state.get("policy_run_id"), "change": state["request"].get("change"),
                         "reply_count": len(state.get("reply_hashes") or state.get("replies") or []),
                         "ack_pending": bool(state.get("ack_pending")), "send_uncertain": state["send_uncertain"], "send_state": send,
                         "replay_available": settlement_pending,
                         "settlement_pending": settlement_pending,
                         "terminal_outcome": ((state.get("final") or {}).get("outcome") if finished else
                                              "NEED_EVIDENCE" if settlement_pending and state.get("awaiting") == "evidence" else
                                              "NEED_FORMAT" if settlement_pending and state.get("awaiting") == "format" else None),
                         "continues": state.get("continues"), "read_stats": state["read_stats"], "started": state["started"],
                         "deadline_left_s": round(remaining), "collect_due": label == "pending" and remaining < 0})
        except Exception as exc:
            rows.append({"dispatch_id": path.stem, "command": "?", "phase": "?", "state": "corrupt",
                         "error": f"{type(exc).__name__}: {exc}"[:120]})
    return rows, [row["dispatch_id"] for row in rows if not row["state"].startswith("finished")]


def self_check() -> None:
    """Small checks for the injected provider identity and transport seams."""
    state = {"request": {"command": "review", "change": "c", "round": 1, "dispatch_id": "seat-0001"},
             "started": "2026-01-01T00:00:00+00:00", "expected_phase": "independent", "row_n": 0,
             "policy_sha": None, "session": "s", "read_stats": {"read": 2, "r429": 1}}
    row = build_log_row(state, seat="independent-seat", source="web", now="done", status="ok", elapsed_s=1)
    assert row["arm"] == "independent-seat" and row["source"] == "web" and row["finished_at"] == "done"
    assert row["ts"] == "2025-12-31T23:59:59.999999+00:00" and row["reads"] == 2 and row["r429"] == 1
    assert state_owner({"protocol": "sle-council-gemini/v1"}) == "gemini_web"
    assert state_owner({"topic": "chatgpt", "request": {}}) == "chatgpt"
    seen = []
    assert invoke_transport(lambda argv, cwd, timeout: seen.append((argv, cwd, timeout)) or {"status": "ok"},
                            ["read"], "repo", 7) == {"status": "ok"}
    assert seen == [(["read"], "repo", 7)]
    from types import SimpleNamespace
    import sle_policy
    from unittest.mock import patch

    def policy(web="allow", enabled=True):
        return {"sha": "s", "policy": {"consent": {"web_transfer": web},
                                       "council": {"seats": {"chatgpt": {"enabled": enabled}, "gemini_web": {"enabled": True}}}}}
    with tempfile.TemporaryDirectory(prefix="sle-web-auth-") as temp:
        a = SimpleNamespace(cwd=temp, dispatch_id="seat-0003")
        with patch.object(Path, "home", return_value=Path(temp)):
            config = Path(temp) / ".sle/web-models.json"
            config.parent.mkdir()
            assert web_selection(web_model("chatgpt")) == "current"
            for seat in ("gemini_web", "chatgpt"):
                for mode in (None, "prefer", "require", "current", "invalid"):
                    item = {} if mode == "current" else {"model": "Example", "effort": "high"}
                    if mode:
                        item["selection"] = mode
                    config.write_text(json.dumps({seat: item}), encoding="utf-8")
                    try:
                        pref = web_model(seat)
                    except ValueError:
                        assert mode == "invalid"
                    else:
                        assert web_selection(pref) == (mode or "prefer")
                        assert web_selection(pref, True) == ("require" if mode == "require" else "current")
        token = "t" * 16
        with patch.object(sle_policy, "resolve", return_value=policy()):
            assert web_send_allowed(temp, "chatgpt") is None
            for env in ({}, {WEB_TOKEN_ENV: "short"}):
                assert authorize_dispatch(a, "chatgpt", env), "無權杖或權杖過短必須拒絕"
            env = {WEB_TOKEN_ENV: token}
            assert authorize_dispatch(a, "chatgpt", env) is None and WEB_TOKEN_ENV not in env, "權杖讀完要從環境移除"
            assert authorize_dispatch(a, "chatgpt", env), "權杖是一次性的"
        with patch.object(sle_policy, "resolve", return_value=policy(web="ask")):
            assert "web_transfer" in authorize_dispatch(a, "chatgpt", {WEB_TOKEN_ENV: token})
        with patch.object(sle_policy, "resolve", return_value=policy(enabled=False)):
            assert "enabled" in authorize_dispatch(a, "chatgpt", {WEB_TOKEN_ENV: token})
            assert web_send_allowed(temp, "gemini_web") is None, "只擋被停用的那一席"
        # 取鎖後重核：等鎖期間撤回同意 → 橋接（handler）完全不被呼叫
        sent: list = []

        @contextmanager
        def lock_then_revoke(cwd, did):
            patcher.start()
            yield True
        patcher = patch.object(sle_policy, "resolve", return_value=policy(web="deny"))
        try:
            out, code = run_dispatch(a, seat="chatgpt", lock=lock_then_revoke, holder_pid=lambda *_: None,
                                     tracking=lambda *_: contextlib.nullcontext(), handler=lambda: sent.append("send"))
        finally:
            patcher.stop()
        assert code == 4 and "policy_denied" in out["error"] and not sent, f"取鎖後撤回同意必須在送出前擋下：{out} {sent}"
        with patch.object(sle_policy, "resolve", return_value=policy()):
            out, code = run_dispatch(a, seat="chatgpt", lock=lambda *_: contextlib.nullcontext(True), holder_pid=lambda *_: None,
                                     tracking=lambda *_: contextlib.nullcontext(), handler=lambda: ({"outcome": "SENT"}, 0))
            assert code == 0 and out["outcome"] == "SENT"
    with tempfile.TemporaryDirectory(prefix="sle-web-core-") as temp:
        cwd = Path(temp)
        shared_dir = council_dir(cwd) / "web"
        shared_dir.mkdir(parents=True)
        gemini_state = {"provider": "gemini_web", "protocol": "sle-council-gemini/v1",
                        "request": {"command": "review", "dispatch_id": "gemini-0001"},
                        "expected_phase": "independent", "started": "2026-01-01T00:00:00+00:00",
                        "finished": {"status": "ok"}, "log_pending": [{"event_id": "pending"}],
                        "ack_pending": None, "send_uncertain": False, "send_state": "sent",
                        "awaiting": "reply", "read_stats": {}}
        (shared_dir / "gemini-0001.json").write_text(json.dumps(gemini_state), encoding="utf-8")
        try:
            read_state(cwd, "gemini-0001", RuntimeError, expected_seat="chatgpt")
            raise AssertionError("ChatGPT loader accepted Gemini-owned state")
        except RuntimeError as exc:
            assert "owner mismatch" in str(exc)
        mismatched_dispatch = {**gemini_state, "provider": "chatgpt", "protocol": "sle-council-web/v1",
                               "request": {**gemini_state["request"], "dispatch_id": "dispatch-B"}}
        (shared_dir / "dispatch-A.json").write_text(json.dumps(mismatched_dispatch), encoding="utf-8")
        try:
            read_state(cwd, "dispatch-A", RuntimeError, expected_seat="chatgpt")
            raise AssertionError("Web owner loader accepted an embedded dispatch id that differs from its filename")
        except RuntimeError as exc:
            assert "dispatch mismatch" in str(exc)
        (shared_dir / "dispatch-A.json").unlink()
        rows, open_ids = status_rows(cwd, load=lambda *_: gemini_state, send_state=lambda s:s.get("send_state"),
                                     lock=lambda *_: None, expected_seat="chatgpt")
        assert rows == [] and open_ids == [], "provider status must not expose or settle another provider's state"
        evidence_state = {"provider": "chatgpt", "protocol": "sle-council-web/v1",
                          "request": {"command": "review", "dispatch_id": "evidence-0001"},
                          "expected_phase": "independent", "started": "2026-01-01T00:00:00+00:00",
                          "finished": None, "last_need": {"outcome": "NEED_EVIDENCE"},
                          "log_pending": [{"status": "need_evidence"}], "ack_pending": {"reply_id": "reply-1"},
                          "send_uncertain": False, "send_state": "sent", "awaiting": "evidence",
                          "read_stats": {}, "deadline": time.time() + 60}
        (shared_dir / "evidence-0001.json").write_text(json.dumps(evidence_state), encoding="utf-8")
        rows, open_ids = status_rows(cwd, load=lambda *_: evidence_state, send_state=lambda s: s.get("send_state"),
                                     lock=lambda *_: None, expected_seat="chatgpt")
        assert len(rows) == 1 and rows[0]["state"] == "unsettled" and rows[0]["replay_available"] \
               and rows[0]["settlement_pending"] and rows[0]["terminal_outcome"] == "NEED_EVIDENCE", rows
        assert open_ids == ["evidence-0001"], "NEED_EVIDENCE with pending acknowledgement remains open until owner settlement"
        format_state = {**evidence_state, "request": {"command": "review", "dispatch_id": "format-0001"}, "awaiting": "format",
                        "last_need": {"outcome": "NEED_FORMAT"}, "log_pending": None, "ack_pending": None}
        (shared_dir / "format-0001.json").write_text(json.dumps(format_state), encoding="utf-8")
        rows, _ = status_rows(cwd, load=lambda *_: format_state, send_state=lambda s: s.get("send_state"),
                              lock=lambda *_: None, expected_seat="chatgpt")
        assert any(r["dispatch_id"] == "format-0001" and r["state"] == "need_format" for r in rows), ("awaiting=format 要顯示 need_format、不是 pending", rows)
        state = {"provider": "chatgpt", "request": {"command": "review", "change": "c", "round": 1, "dispatch_id": "seat-0002"}}
        def save(root: Path, value: dict) -> None:
            path = root / "state.json"
            path.write_text(json.dumps(value), encoding="utf-8")
        first = {"event_id": "event-a", "ts": "same", "status": "ok"}
        second = {"event_id": "event-b", "ts": "same", "status": "ok"}
        state["log_pending"] = [first, second]
        flush_log(cwd, state, "chatgpt", save)
        state["log_pending"] = [first]
        flush_log(cwd, state, "chatgpt", save)
        rows = [json.loads(line) for line in (council_dir(cwd) / "log.chatgpt.jsonl").read_text(encoding="utf-8").splitlines()]
        assert [row["event_id"] for row in rows] == ["event-a", "event-b"]


if __name__ == "__main__":
    if sys.argv[1:] == ["--self-check"]:
        self_check()
        print("web_seat_core self-check OK")
        sys.exit(0)
    print("web_seat_core 是共用函式庫；只有 --self-check 可直接執行", file=sys.stderr)
    sys.exit(2)
