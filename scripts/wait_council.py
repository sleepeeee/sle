#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wait_council.py — 等審查臂回來：取代手寫的 for…sleep 迴圈去讀 log.<arm>.jsonl。

只認「派發時間窗 ＋ command ＋ 對話標記」三條件，別的對話的紀錄不算、只另外提醒。
  python wait_council.py --cwd <專案根> --since 15m --command review [--arms codex gemini] [--timeout 1800]
  python wait_council.py --cwd <專案根> --foreign      # 派第三關前：看有沒有別的對話的臂還在跑
  python wait_council.py --self-check

--since：ISO 時間，或「N 分鐘前」寫成 15m（要早於派發時間；council log 的 ts 是臂開始時間）。
退出碼：0 所有臂都有終態紀錄；1 逾時；2 用法錯；3 孤兒（還沒終態、但 council 行程與模型行程都已確認不在）。
終態＝status 屬於成功或失敗類（dispatch_start 不算）。

配對（2026-12-03 起）：council.py 每次派發的所有 log 列共用 `dispatch_id`、並記 `council_pid`。
- 新紀錄：終態必須與「該臂最新一次 dispatch_start」同 dispatch_id 才算；較早那次派發晚到的終態不能結清重派。
- `--dispatch-id <ID>`：只等那一次派發（跨臂找），不看時間窗與 command。
- 舊紀錄（沒有 dispatch_id）照原本的時間窗＋command＋對話標記邏輯。
- 沒終態時印行程存活判斷：council_pid／模型 pid 都確認不在 → 孤兒、提早以 3 結束；仍在 → 繼續等到逾時；
  無法確認或舊紀錄沒有 council_pid → 當作未知、繼續等（不猜）。本工具永遠不殺任何行程、也不代表補位資格。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

UNSENT = {"blocked", "caller_error"}
DONE = UNSENT | {"ok", "ok_partial", "weak", "invalid", "silent", "transport_fail", "rate_limit", "pause", "unavailable", "orphan_reap_failed"}
_READ_ERRORS = []
from council_shared import ALL_SEATS as ARMS, CLI_ARMS  # 席位登記表唯一正本
from check_goal_ledger import DIRECT_SEAT_LOGS


def _tag() -> str:
    for k in ("SLE_SESSION_TAG", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID"):
        v = os.environ.get(k, "").strip()
        if v:
            return v
    return ""


def _alive(pid) -> "bool | None":
    """行程是否存在：True／False；無法判斷回 None。不送任何訊號（Windows 的 os.kill 會終止行程，絕不用）。
    shortcut: 不核對行程建立時間，PID 被重用時會把已死的臂報成「還活著」（只多等到逾時，不會誤殺）；要升級再加 process_started_at。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0 or pid >= 2 ** 32:  # 超出 32 位元 pid 會被 ctypes 靜默截斷成別的行程
        return None
    try:
        if os.name == "nt":
            import ctypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # get_last_error 只在這種載入方式下可靠（不混用 GetLastError）
            k32.OpenProcess.restype = ctypes.c_void_p
            k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False if ctypes.get_last_error() == 87 else None  # 87＝參數錯＝沒有此 pid；5（拒絕存取）等一律未知
            try:
                code = ctypes.c_ulong(0)
                if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return None
                return code.value == 259  # STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return None


def _since(s: str) -> datetime:
    if s.endswith("m") and s[:-1].isdigit():
        return datetime.now(timezone.utc) - timedelta(minutes=int(s[:-1]))
    t = datetime.fromisoformat(s)
    return t if t.tzinfo else t.astimezone()


def _rows(cwd: Path, arm: str) -> list[dict]:
    p = cwd / ".rsx" / "run" / "council" / f"log.{arm}.jsonl"
    out = []
    if p.exists():
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError) as exc:
            _READ_ERRORS.append(f"{p.name}: {exc}")
            return out
        for line_no, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
                if not isinstance(r, dict):
                    _READ_ERRORS.append(f"{p.name}:{line_no}: non-object JSON row")
                    continue
                r["_t"] = datetime.fromisoformat(r["ts"])
                out.append(r)
            except (ValueError, TypeError, KeyError):
                _READ_ERRORS.append(f"{p.name}:{line_no}: malformed row")
                continue
    return out


def scan(cwd: Path, since: datetime, command: str, arms, tag: str):
    """回傳 (各臂最新終態紀錄 dict, 他線仍在跑的清單)。"""
    mine, foreign, start_id, started, terms, start_pos, start_t = {}, [], {}, {}, {}, {}, {}
    for arm in ARMS:
        rows = [r for r in _rows(cwd, arm) if r["_t"] >= since]
        for pos, r in enumerate(rows):
            who = r.get("session") or ""
            if tag and who and who != tag:
                continue
            if arm in arms and r.get("status") == "dispatch_start" and r.get("command", "review").replace("-", "_") == command.replace("-", "_"):
                mine.pop(arm, None)  # 同臂較新的派發開始：舊終態（例如先前被 blocked）不再代表本次
                start_id[arm] = r.get("dispatch_id")
                started.setdefault(arm, set()).add(r.get("dispatch_id"))
                start_pos[arm] = pos
                start_t[arm] = r["_t"]
            if arm in arms and r.get("command", "review").replace("-", "_") == command.replace("-", "_") and r.get("status") in DONE:
                mine[arm] = r
                terms.setdefault(arm, []).append((pos, r))
        for r in rows:  # 他線：有 dispatch_start、之後同對話同臂沒有終態
            who = r.get("session") or ""
            if r.get("status") == "dispatch_start" and tag and who and who != tag:
                # 終態紀錄的 ts 是臂「開始」時間（比 dispatch_start 還早幾秒），要用 ts＋elapsed＝完成時間比
                if not any(x.get("status") in DONE and (x.get("session") or "") == who
                           and x.get("command", "review") == r.get("command", "review")
                           and x["_t"] + timedelta(seconds=float(x.get("elapsed_s") or 0)) >= r["_t"] for x in rows):
                    foreign.append(f"{arm}｜{r.get('command', '?')}｜對話 {who[:8]}｜自 {r['ts']}")
    for arm in arms:  # 新紀錄（最新 dispatch_start 有 dispatch_id）：終態必須同 id；沒有自己 dispatch_start 的終態（blocked／unavailable…）是更新的一次派發，也算；
        sid = start_id.get(arm)  # 沒有 id 的舊終態、或屬於較早那次派發（id 有自己的 dispatch_start 卻不是最新）的晚到終態，都不能結清最新這次。取符合者中檔案順序最後一筆。
        if not sid:
            continue
        # 一律要求終態寫在最新 dispatch_start 之後（終態是行程收尾才寫，檔案順序必在所有 start 之後；同行程重試會有多筆同 id 的 start）：
        # 同 id 的終態，或「沒有自己 dispatch_start 的終態（blocked／unavailable…）」＝更新的一次派發。寫在最新 start 之前的都是更早的東西，不能結清這次。
        # 沒有自己 start 的終態另要求 ts（＝該派發開始時間）不早於最新 start：重疊的舊派發（preflight 先開始、晚點才失敗寫終態）ts 較早，不算（codex 第 3 輪 M2）。
        ok = [t for pos_t, t in terms.get(arm, []) if t.get("dispatch_id") and pos_t > start_pos.get(arm, -1)
              and (t["dispatch_id"] == sid or (t["dispatch_id"] not in started.get(arm, ()) and t["_t"] >= start_t.get(arm, t["_t"])))]
        if ok:
            mine[arm] = ok[-1]
        else:
            mine.pop(arm, None)
    return mine, foreign


def pending_info(cwd: Path, since: datetime, command: str, arms, tag: str, mine: dict) -> dict:
    """還沒終態的臂 → 最新一次 dispatch_start 與行程存活判斷。state：running／orphan／unknown。"""
    out = {}
    for arm in arms:
        if arm in mine:
            continue
        start = None
        for r in _rows(cwd, arm):
            who = r.get("session") or ""
            if r["_t"] < since or (tag and who and who != tag):
                continue
            if r.get("status") == "dispatch_start" and r.get("command", "review").replace("-", "_") == command.replace("-", "_"):
                start = r
        if start is None:
            continue
        cp, mp = start.get("council_pid"), start.get("pid")
        st = _state(cp, mp)
        out[arm] = {"state": st, "dispatch_id": start.get("dispatch_id"), "council_pid": cp, "pid": mp, "since": start.get("ts")}
    return out


def _return_pointer(cwd, term):
    """只指向本次原件。日誌終態不能替代資格核對。"""
    if not term or term.get("arm") not in DIRECT_SEAT_LOGS:
        return {}
    event = term.get("event_id", "")
    if not isinstance(event, str) or len(event) != 32 or not event.isascii() or not event.isalnum():
        return {}
    paths = list((cwd / ".rsx/run/council/direct-seat").glob(f"{event}.*.json"))
    try:
        if len(paths) == 1 and not paths[0].is_symlink():
            item = json.loads(paths[0].read_bytes())
            if (item.get("governance") == "trust" and item.get("source_event_id") == event
                    and all(item[k] == term[k] for k in ("dispatch_id", "report_sha256"))
                    and item["report"]):
                return {"artifact": str(paths[0]), "report": item["report"],
                        "completion_authorization": term.get("completion_authorization"),
                        "guidance": "查原話及 evidence_objects，重核現行版本、授權與原限制。未核實前不計席。"}
            if item.get("governance") != "trust":
                return {}
    except (OSError, ValueError, AttributeError, KeyError):
        pass
    return {"guidance": "沒有唯一可核的回程，請查原派遣，勿重送。"}


def scan_id(cwd: Path, dispatch_id: str):
    """--dispatch-id：回 (終態列或 None, 該派發的 dispatch_start 或 None)。跨臂找，不看時間窗。"""
    term = start = None
    for arm in (*ARMS, *DIRECT_SEAT_LOGS):
        for r in _rows(cwd, arm):
            if r.get("dispatch_id") != dispatch_id:
                continue
            if r.get("status") == "dispatch_start":
                start, term = r, None   # 同 id 又一筆 start（同行程重試）＝先前的中間終態作廢（codex 第 3 輪 M1）
            elif r.get("status") in DONE:
                term = r
    return term, start


def web_owner_from_log(cwd: Path, dispatch_id: str):
    """Return Web provider matches and whether all provider logs were readable."""
    root = Path(cwd) / ".rsx" / "run" / "council"
    providers = set()
    complete = True
    for provider in ("chatgpt", "gemini_web"):
        path = root / f"log.{provider}.jsonl"
        try:
            lines = path.read_bytes().splitlines()
        except FileNotFoundError:
            continue
        except OSError:
            complete = False
            continue
        for line in lines:
            try:
                row = json.loads(line.decode("utf-8"))
            except (UnicodeError, json.JSONDecodeError):
                complete = False
                continue
            if isinstance(row, dict) and row.get("dispatch_id") == dispatch_id:
                providers.add(provider)
                break
    return providers, complete


def web_state_exists(cwd: Path, dispatch_id: str) -> bool:
    try:
        from web_seat_core import state_path as web_state_path
        return web_state_path(Path(cwd), dispatch_id, ValueError).is_file()
    except (OSError, ValueError):
        return False


def web_owner_ambiguity(dispatch_id: str, providers: set[str]) -> int:
    print(json.dumps({"schema": "sle-wait-council/v1", "dispatch_id": dispatch_id,
                      "status": "OWNER_AMBIGUOUS", "failure_class": "UNKNOWN",
                      "providers": sorted(providers), "next_action": None,
                      "reason": "dispatch id occurs in multiple provider logs; refusing to guess owner"},
                     ensure_ascii=False))
    return 2


def web_owner_unknown(dispatch_id: str) -> int:
    print(json.dumps({"schema": "sle-wait-council/v1", "dispatch_id": dispatch_id,
                      "status": "OWNER_RECONCILIATION_REQUIRED", "failure_class": "UNKNOWN",
                      "next_action": None,
                      "reason": "Web owner evidence is missing or corrupt; refusing cross-seat dispatch-id fallback"},
                     ensure_ascii=False))
    return 2


def web_owner_action(cwd: Path, dispatch_id: str, provider_hint: str | None = None):
    """Route a Web dispatch by its persisted owner before interpreting Council log rows."""
    try:
        from web_seat_core import state_path as web_state_path, state_owner
        path = web_state_path(Path(cwd), dispatch_id, ValueError)
        state = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError, json.JSONDecodeError):
        state = {}
    provider = state_owner(state)
    if provider not in {"chatgpt", "gemini_web"}:
        provider = provider_hint
    if provider not in {"chatgpt", "gemini_web"}:
        return None
    script = "chatgpt_seat.py" if provider == "chatgpt" else "gemini_web_seat.py"
    owner = "chatgpt_seat" if provider == "chatgpt" else "gemini_web_seat"
    return {"type": "READ_WEB_STATUS" if provider == "chatgpt" else "READ_GEMINI_WEB_STATUS",
            "owner": owner,
            "argv": [sys.executable, str(Path(__file__).with_name(script)), "status", "--cwd",
                     str(Path(cwd).resolve()), "--dispatch-id", dispatch_id],
            "side_effect": False}


def main(argv=None) -> int:
    _READ_ERRORS.clear()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cwd", type=Path)
    ap.add_argument("--since")
    ap.add_argument("--command", default="review")
    ap.add_argument("--arms", nargs="+", default=["codex", "gemini"], choices=CLI_ARMS)  # 網頁席位的終態列在 collect 時才寫，不能等它
    ap.add_argument("--session", default=None, help="預設取環境 session id")
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--interval", type=int, default=20)
    ap.add_argument("--foreign", action="store_true", help="只列別的對話還在跑的臂就結束")
    ap.add_argument("--dispatch-id", default=None, help="只等這一次派發（council log 的 dispatch_id，跨臂找，不看 --since／--command）")
    ap.add_argument("--status-only", action="store_true", help="與 --dispatch-id 合用，唯讀查一次，不等待")
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args(argv)
    if a.self_check:
        return _self_check()
    if not a.cwd or not (a.foreign or a.since or a.dispatch_id):
        ap.print_usage(sys.stderr)
        return 2
    a.cwd = a.cwd.resolve()
    if a.status_only:
        if not a.dispatch_id or a.foreign:
            ap.error("--status-only 必須搭配 --dispatch-id，且不接受 --foreign")
        web_next = web_owner_action(a.cwd, a.dispatch_id)
        if not web_next:
            providers, complete = web_owner_from_log(a.cwd, a.dispatch_id)
            if len(providers) > 1:
                return web_owner_ambiguity(a.dispatch_id, providers)
            if providers:
                web_next = web_owner_action(a.cwd, a.dispatch_id, next(iter(providers)))
            elif not complete or web_state_exists(a.cwd, a.dispatch_id):
                return web_owner_unknown(a.dispatch_id)
        if web_next:
            print(json.dumps({"dispatch_id": a.dispatch_id, "status": "web_owner", "terminal": False,
                              "event_id": None, "next_action": web_next}, ensure_ascii=False))
            return 0
        term, start = scan_id(a.cwd, a.dispatch_id)
        if _READ_ERRORS:
            print(json.dumps({"dispatch_id": a.dispatch_id, "status": "UNKNOWN", "terminal": False,
                              "failure_class": "UNKNOWN", "reason": "Council source log is malformed or unreadable",
                              "source_errors": list(_READ_ERRORS)[:8], "next_action": None}, ensure_ascii=False))
            return 2
        pending = _pend_of_start(start) if start and not term else None
        print(json.dumps({"dispatch_id": a.dispatch_id, "status": term["status"] if term else (
            pending["state"] if pending else "missing"), "terminal": term is not None,
            **_return_pointer(a.cwd, term),
            "trace": term.get("trace_path") if term else None, "since": start.get("ts") if pending else None,
            "event_id": (term or start or {}).get("event_id"), "arm": (term or start or {}).get("arm"),
            "phase": (term or start or {}).get("phase"), "exit": (term or start or {}).get("exit"),
            "blocked_reason": (term or start or {}).get("blocked_reason"), "reason": (term or start or {}).get("reason"),
            "outcome": (term or start or {}).get("outcome"),
            "hard_block": (term or start or {}).get("hard_block"),
            "next_action": None},
            ensure_ascii=False))
        return 0 if (term or start) else 1
    if a.dispatch_id:
        web_next = web_owner_action(a.cwd, a.dispatch_id)
        if not web_next:
            providers, complete = web_owner_from_log(a.cwd, a.dispatch_id)
            if len(providers) > 1:
                return web_owner_ambiguity(a.dispatch_id, providers)
            if providers:
                web_next = web_owner_action(a.cwd, a.dispatch_id, next(iter(providers)))
            elif not complete or web_state_exists(a.cwd, a.dispatch_id):
                return web_owner_unknown(a.dispatch_id)
        if web_next:
            print(json.dumps({"schema": "sle-wait-council/v1", "dispatch_id": a.dispatch_id,
                              "status": "CALLER_ERROR", "failure_class": "CALLER_ERROR",
                              "reason": "Web dispatch must use its provider status/collect lifecycle",
                              "next_action": web_next}, ensure_ascii=False))
            return 2
    tag = a.session if a.session is not None else _tag()
    since = _since(a.since) if a.since else datetime.now(timezone.utc) - timedelta(hours=6)
    if a.foreign:
        _, foreign = scan(a.cwd, since, a.command, a.arms, tag)
        print("\n".join(foreign) if foreign else "無他線臂在跑")
        return 0
    end = time.time() + a.timeout
    if a.dispatch_id:
        while True:
            term, start = scan_id(a.cwd, a.dispatch_id)
            pend = {} if term else (_pend_of_start(start) if start else {})
            if term or time.time() >= end or (pend and pend["state"] == "orphan"):
                break
            time.sleep(a.interval)
        if not term and pend and pend["state"] == "orphan":  # 判孤兒前一律給一次寬限並重查（含逾時邊界），避免終態剛寫入的空窗誤報
            time.sleep(min(a.interval, 2))
            term, start = scan_id(a.cwd, a.dispatch_id)
            pend = {} if term else (_pend_of_start(start) if start else {})
        if term:
            print(f"{term.get('arm')}: {term['status']} elapsed={term.get('elapsed_s')}s dispatch_id={a.dispatch_id} trace={term.get('trace_path')}")
            return 0 if term["status"] not in UNSENT else 1
        if start is None:
            print(f"找不到 dispatch_id={a.dispatch_id} 的 dispatch_start（逾時前沒出現）")
            return 1
        print(f"{start.get('arm')}: 尚無終態 dispatch_id={a.dispatch_id} 行程判斷={pend['state']}"
              + ("（council 與模型行程都已不在，視為孤兒；不代表可補位，照 council.md 分診）" if pend["state"] == "orphan" else ""))
        return 3 if pend["state"] == "orphan" else 1

    def _all_orphan(mine_, pend_):  # 還沒終態的每一臂都必須有 start 且確認孤兒；沒有 start 的臂是未知，不能湊成孤兒
        miss = [x for x in a.arms if x not in mine_]
        return bool(miss) and all(pend_.get(x, {}).get("state") == "orphan" for x in miss)

    while True:
        mine, foreign = scan(a.cwd, since, a.command, a.arms, tag)
        pend = pending_info(a.cwd, since, a.command, a.arms, tag, mine)
        if all(x in mine for x in a.arms) or time.time() >= end or _all_orphan(mine, pend):
            break
        time.sleep(a.interval)
    if not all(x in mine for x in a.arms) and any(p_["state"] == "orphan" for p_ in pend.values()):
        time.sleep(min(a.interval, 2))  # 同上：任何即將回 3 的路徑（含逾時邊界）都先寬限、重掃一次
        mine, foreign = scan(a.cwd, since, a.command, a.arms, tag)
        pend = pending_info(a.cwd, since, a.command, a.arms, tag, mine)
    for arm in a.arms:
        r = mine.get(arm)
        print(f"{arm}: {r['status']} elapsed={r.get('elapsed_s')}s trace={r.get('trace_path')}"
              + (f" blocked_reason={r.get('blocked_reason')}（本次沒派出）" if r and r["status"] in UNSENT else "")
              if r else f"{arm}: 未回（逾時）")
    for arm, p_ in pend.items():
        print(f"[未終態] {arm}｜dispatch_id={p_['dispatch_id']}｜行程判斷={p_['state']}（council_pid={p_['council_pid']}、模型 pid={p_['pid']}、自 {p_['since']}）"
              + ("｜council 與模型行程都已不在＝孤兒；不代表可補位，照 council.md 分診" if p_["state"] == "orphan" else ""))
    for f in foreign:
        print(f"[提醒] 他線臂在跑（不算進本線）：{f}")
    if all(x in mine and mine[x]["status"] not in UNSENT for x in a.arms):
        return 0
    if any(mine[x]["status"] in UNSENT for x in a.arms if x in mine):
        return 1  # 有臂被擋（本次沒派出）時不報孤兒碼，免得呼叫端只看 exit code 漏掉 blocked
    return 3 if _all_orphan(mine, pend) else 1


def _state(cp, mp) -> str:
    """running：council 或模型行程確認存活；orphan：council 行程確認不在，且模型 pid「沒記」或「確認不在」；其餘（含 pid 有記但查不出）一律 unknown。"""
    a_c, a_m = _alive(cp), _alive(mp)
    if a_c is True or a_m is True:
        return "running"
    if a_c is False and (mp in (None, "", 0) or a_m is False):
        return "orphan"
    return "unknown"


def _pend_of_start(start: dict) -> dict:
    cp, mp = start.get("council_pid"), start.get("pid")
    return {"state": _state(cp, mp), "council_pid": cp, "pid": mp, "event_id": start.get("event_id")}


def _self_check() -> int:
    os.environ["SLE_INTERNAL_CALL"] = "1"  # self-check 起的子行程屬內部呼叫
    with tempfile.TemporaryDirectory() as td:
        cwd = Path(td)
        d = cwd / ".rsx" / "run" / "council"
        d.mkdir(parents=True)
        now = datetime.now(timezone.utc)

        def w(arm, **k):
            rec = {"ts": (now - timedelta(minutes=k.pop("ago", 1))).isoformat(), "arm": arm, "command": "review", **k}
            with (d / f"log.{arm}.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
        w("codex", status="ok", session="A", elapsed_s=5)
        w("gemini", status="ok", session="B", elapsed_s=5)          # 別人的 gemini：不能算我的
        w("claude", status="dispatch_start", session="B")           # 他線還在跑
        since = now - timedelta(minutes=10)
        mine, foreign = scan(cwd, since, "review", ("codex", "gemini"), "A")
        assert "codex" in mine and "gemini" not in mine, "他線的 gemini 不得算成我的"
        assert len(foreign) == 1 and "claude" in foreign[0], "他線在跑的臂要被抓到"
        # 真實時序（2026-11-25 log）：preflight 先記 ts，dispatch_start 晚 3 秒，終態紀錄沿用 preflight 的 ts＋elapsed
        t0 = now - timedelta(minutes=5)
        for st, dt, el in (("dispatch_start", 3, None), ("ok", 0, 300)):
            with (d / "log.codex.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": (t0 + timedelta(seconds=dt)).isoformat(), "arm": "codex", "status": st,
                                    "command": "muse", "session": "C", "elapsed_s": el}) + chr(10))
        assert not any("對話 C" in x for x in scan(cwd, since, "review", ("codex",), "A")[1]), "已完成的他線臂不得報成在跑"
        w("gemini", status="ok", session="A", elapsed_s=7)
        assert set(scan(cwd, since, "review", ("codex", "gemini"), "A")[0]) == {"codex", "gemini"}
        assert main(["--cwd", str(cwd), "--since", "10m", "--session", "A", "--timeout", "1"]) == 0
        w("codex", status="ok", session="A", elapsed_s=1, command="drift_hunt")
        assert "codex" in scan(cwd, since, "drift-hunt", ("codex",), "A")[0], "drift-hunt 與 drift_hunt 視為同一個 command"
        assert main(["--cwd", str(cwd), "--since", "10m", "--session", "A", "--command", "muse", "--timeout", "1", "--interval", "1"]) == 1
        # 被擋下的派發（council 寫 status=blocked）是終態：晚於先前成功時以它為準，且 exit 非 0
        w("codex", status="blocked", session="A", elapsed_s=0, command="review", blocked_reason="scan_roots_missing", ago=0)
        assert scan(cwd, since, "review", ("codex",), "A")[0]["codex"]["status"] == "blocked", "先成功、後 blocked：以 blocked 為準"
        w("codex", status="dispatch_start", session="A", ago=0)
        assert "codex" not in scan(cwd, since, "review", ("codex",), "A")[0], "blocked 後重派（dispatch_start）仍在跑：不得回報舊 blocked"
        assert main(["--cwd", str(cwd), "--since", "10m", "--session", "A", "--arms", "codex", "--timeout", "1"]) == 1, "blocked 要 exit 1"
    # --- 2026-12-03：dispatch_id 精確配對、孤兒、--dispatch-id、存活判斷 ---
    import subprocess
    assert _alive(os.getpid()) is True, "自己的行程要判存活"
    _p = subprocess.Popen([sys.executable, "-c", "pass"]); _p.wait()
    assert _alive(_p.pid) is False, "已結束的行程要判不存在"
    assert _alive(None) is None and _alive(0) is None and _alive("x") is None, "無效 pid 判未知"
    with tempfile.TemporaryDirectory() as td:
        cwd = Path(td); d = cwd / ".rsx" / "run" / "council"; d.mkdir(parents=True)
        now = datetime.now(timezone.utc)

        def w2(ago, **k):
            rec = {"ts": (now - timedelta(seconds=ago)).isoformat(), "arm": "codex", "command": "muse", "session": "A", **k}
            with (d / "log.codex.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + chr(10))
        since = now - timedelta(minutes=30)
        # L01：同 session／command 派兩次；第一次（id1）晚到的終態出現在第二次（id2）dispatch_start 之後，不得結清第二次
        w2(600, status="dispatch_start", dispatch_id="id1", council_pid=_p.pid)
        w2(300, status="dispatch_start", dispatch_id="id2", council_pid=os.getpid())
        w2(299, status="ok", dispatch_id="id1", elapsed_s=500)
        mine, _ = scan(cwd, since, "muse", ("codex",), "A")
        assert "codex" not in mine, "id1 的晚到終態不得結清 id2"
        assert pending_info(cwd, since, "muse", ("codex",), "A", mine)["codex"]["state"] == "running", "id2 的 council 行程活著＝running"
        w2(10, status="ok", dispatch_id="id2", elapsed_s=290)
        mine, _ = scan(cwd, since, "muse", ("codex",), "A")
        assert mine["codex"]["dispatch_id"] == "id2", "id2 自己的終態才算"
        assert scan_id(cwd, "id1")[0]["status"] == "ok" and scan_id(cwd, "id2")[0]["status"] == "ok" and scan_id(cwd, "nope") == (None, None)
        direct = cwd / ".rsx" / "run" / "council" / "log.school-agent.jsonl"
        direct.write_text(json.dumps({"dispatch_id": "school-isolated", "status": "ok", "outcome": "COMPLETE",
                                      "ts": now.isoformat()}) + "\n", encoding="utf-8")
        assert scan_id(cwd, "school-isolated")[0]["outcome"] == "COMPLETE"
        # 孤兒：council 行程已死、沒有終態 → 3；活著 → 等到逾時 1；舊紀錄（沒有 council_pid）→ unknown、不猜
        w2(5, status="dispatch_start", dispatch_id="id3", council_pid=_p.pid, command="review")
        assert main(["--cwd", str(cwd), "--since", "30m", "--session", "A", "--command", "review", "--arms", "codex", "--timeout", "30", "--interval", "1"]) == 3, "孤兒要提早 exit 3"
        assert main(["--cwd", str(cwd), "--dispatch-id", "id3", "--timeout", "30", "--interval", "1"]) == 3
        w2(4, status="dispatch_start", dispatch_id="id4", council_pid=os.getpid(), command="drift_hunt")
        assert main(["--cwd", str(cwd), "--since", "30m", "--session", "A", "--command", "drift_hunt", "--arms", "codex", "--timeout", "1", "--interval", "1"]) == 1, "還活著：等到逾時 exit 1"
        w2(3, status="dispatch_start", command="muse2")  # 舊格式：沒有 dispatch_id／council_pid
        mine, _ = scan(cwd, since, "muse2", ("codex",), "A")
        assert pending_info(cwd, since, "muse2", ("codex",), "A", mine)["codex"]["state"] == "unknown", "舊紀錄不得猜成孤兒"
    with tempfile.TemporaryDirectory() as td:  # M1：完成後的重派在 dispatch_start 之前被擋（blocked，沒有 dispatch_start）→ 回報 blocked，不得報孤兒
        cwd = Path(td); d = cwd / ".rsx" / "run" / "council"; d.mkdir(parents=True)
        now = datetime.now(timezone.utc)

        def w3(ago, **k):
            rec = {"ts": (now - timedelta(seconds=ago)).isoformat(), "arm": "codex", "command": "review", "session": "A", **k}
            with (d / "log.codex.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + chr(10))
        w3(100, status="dispatch_start", dispatch_id="m1a", council_pid=_p.pid)
        w3(99, status="ok", dispatch_id="m1a", elapsed_s=90)
        w3(5, status="blocked", dispatch_id="m1b", council_pid=_p.pid, elapsed_s=0)
        since = now - timedelta(minutes=30)
        mine, _ = scan(cwd, since, "review", ("codex",), "A")
        assert mine["codex"]["status"] == "blocked" and not pending_info(cwd, since, "review", ("codex",), "A", mine), "M1：blocked 要原樣回報，不得變孤兒"
        assert main(["--cwd", str(cwd), "--since", "30m", "--session", "A", "--arms", "codex", "--timeout", "5", "--interval", "1"]) == 1
    with tempfile.TemporaryDirectory() as td:  # codex M1：新舊混合與寫入順序
        cwd = Path(td); d = cwd / ".rsx" / "run" / "council"; d.mkdir(parents=True)
        now = datetime.now(timezone.utc)

        def w4(ago, **k):
            rec = {"ts": (now - timedelta(seconds=ago)).isoformat(), "arm": "codex", "command": "review", "session": "A", **k}
            with (d / "log.codex.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + chr(10))
        since = now - timedelta(minutes=30)
        w4(50, status="dispatch_start", dispatch_id="n1", council_pid=os.getpid())
        w4(40, status="ok", elapsed_s=30)                       # 沒有 dispatch_id 的舊格式終態，晚到：不能結清有 id 的 n1
        assert "codex" not in scan(cwd, since, "review", ("codex",), "A")[0], "舊格式終態不得結清有 id 的派發"
        w4(30, status="ok", dispatch_id="n1", elapsed_s=20)
        w4(29, status="ok", dispatch_id="zzz-old", elapsed_s=1)  # 另一個沒有 start 在窗內的 id？→ 視為自己派發的終態，會被選為最後一筆（blocked 類語意）
        assert scan(cwd, since, "review", ("codex",), "A")[0]["codex"]["dispatch_id"] == "zzz-old"
    assert _state(_p.pid, 99999999) == "orphan" and _state(_p.pid, None) == "orphan" and _state(os.getpid(), None) == "running"
    _real_alive = globals()["_alive"]
    globals()["_alive"] = lambda pid: None if pid == 111 else _real_alive(pid)  # 模擬「pid 有記但查不出」（拒絕存取）
    assert _state(_p.pid, 111) == "unknown", "有記 pid 但查不出不得判孤兒"
    globals()["_alive"] = _real_alive
    with tempfile.TemporaryDirectory() as td:  # codex 第 2 輪：順序條件、逾時邊界寬限、多臂回傳碼
        cwd = Path(td); d = cwd / ".rsx" / "run" / "council"; d.mkdir(parents=True)
        now = datetime.now(timezone.utc)

        def w5(arm, ago, **k):
            rec = {"ts": (now - timedelta(seconds=ago)).isoformat(), "arm": arm, "command": "review", "session": "A", **k}
            with (d / f"log.{arm}.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + chr(10))
        since = now - timedelta(minutes=30)
        w5("codex", 90, status="blocked", dispatch_id="b0", elapsed_s=0)       # 較早、沒有自己 start 的終態，寫在最新 start 之前
        w5("codex", 80, status="ok", dispatch_id="o0", elapsed_s=5)
        w5("codex", 60, status="dispatch_start", dispatch_id="s1", council_pid=_p.pid)
        assert "codex" not in scan(cwd, since, "review", ("codex",), "A")[0], "最新 start 之前沒有 start 的舊終態不得結清新派發（M1）"
        w5("codex", 55, status="transport_fail", dispatch_id="s1", elapsed_s=3)          # 同行程重試：失敗終態寫在「又一筆同 id start」之前
        w5("codex", 50, status="dispatch_start", dispatch_id="s1", council_pid=_p.pid)
        assert "codex" not in scan(cwd, since, "review", ("codex",), "A")[0], "同 id 的中間終態寫在最新 start 之前不得結清"
        # 多臂：codex 孤兒、gemini 完全沒有 start → 不能回 3（gemini 是未知）
        assert main(["--cwd", str(cwd), "--since", "30m", "--session", "A", "--arms", "codex", "gemini", "--timeout", "0", "--interval", "1"]) == 1, "多臂：一臂孤兒、另一臂無 start → 1"
        assert main(["--cwd", str(cwd), "--since", "30m", "--session", "A", "--arms", "codex", "--timeout", "0", "--interval", "1"]) == 3, "單臂孤兒逾時邊界 → 3"
        # 逾時邊界的終態空窗：寬限（sleep）期間終態寫入 → 不得回 3
        _real_sleep = time.sleep

        def _sleep_and_finish(_x):
            w5("codex", 0, status="ok", dispatch_id="s1", elapsed_s=50)
        time.sleep = _sleep_and_finish
        try:
            assert main(["--cwd", str(cwd), "--since", "30m", "--session", "A", "--arms", "codex", "--timeout", "0", "--interval", "1"]) == 0, "寬限期間終態寫入要被重掃抓到（逾時邊界）"
        finally:
            time.sleep = _real_sleep
    with tempfile.TemporaryDirectory() as td:  # codex 第 3 輪：scan_id 的中間終態、重疊 preflight 的舊派發晚寫終態
        cwd = Path(td); d = cwd / ".rsx" / "run" / "council"; d.mkdir(parents=True)
        now = datetime.now(timezone.utc)

        def w6(ago, **k):
            rec = {"ts": (now - timedelta(seconds=ago)).isoformat(), "arm": "codex", "command": "review", "session": "A", **k}
            with (d / "log.codex.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + chr(10))
        since = now - timedelta(minutes=30)
        w6(60, status="dispatch_start", dispatch_id="q", council_pid=os.getpid())
        w6(58, status="transport_fail", dispatch_id="q", elapsed_s=2)
        w6(50, status="dispatch_start", dispatch_id="q", council_pid=os.getpid())
        assert scan_id(cwd, "q")[0] is None, "scan_id：同 id 又一筆 start 之後，先前的中間終態不得結清"
        assert "codex" not in scan(cwd, since, "review", ("codex",), "A")[0]
        w6(80, status="pause", dispatch_id="old", elapsed_s=0)      # 舊派發 preflight 先開始（ts 較早），晚寫的失敗終態排在新 start 之後
        assert "codex" not in scan(cwd, since, "review", ("codex",), "A")[0], "重疊 preflight 的舊派發終態（ts 早於最新 start）不得結清新派發"
        w6(10, status="blocked", dispatch_id="newer", elapsed_s=0)  # 更新的一次派發在 start 前被擋：ts 晚於最新 start，算
        assert scan(cwd, since, "review", ("codex",), "A")[0]["codex"]["status"] == "blocked"
    assert _alive(2 ** 32 + os.getpid()) is None, "超出 32 位元的 pid 要判未知，不是被截斷成別的行程"
    with tempfile.TemporaryDirectory() as td:  # codex=blocked＋gemini=孤兒：exit 1，不是 3
        cwd = Path(td); d = cwd / ".rsx" / "run" / "council"; d.mkdir(parents=True)
        now = datetime.now(timezone.utc)
        for arm, rec in (("codex", {"status": "blocked", "dispatch_id": "x1", "elapsed_s": 0}), ("gemini", {"status": "dispatch_start", "dispatch_id": "x2", "council_pid": _p.pid})):
            with (d / f"log.{arm}.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": (now - timedelta(seconds=5)).isoformat(), "arm": arm, "command": "review", "session": "A", **rec}) + chr(10))
        assert main(["--cwd", str(cwd), "--since", "30m", "--session", "A", "--arms", "codex", "gemini", "--timeout", "0", "--interval", "1"]) == 1
    with tempfile.TemporaryDirectory() as td:
        import contextlib
        import io
        cwd = Path(td)
        web_dir = cwd / ".rsx" / "run" / "council" / "web"
        web_dir.mkdir(parents=True)
        (web_dir / "web-fixture-0001.json").write_text(json.dumps({"provider": "chatgpt",
            "request": {"dispatch_id": "web-fixture-0001"}}), encoding="utf-8")
        (web_dir / "web-gemini-0001.json").write_text(json.dumps({"provider": "gemini_web",
            "request": {"dispatch_id": "web-gemini-0001"}}), encoding="utf-8")
        web_log = cwd / ".rsx" / "run" / "council" / "log.chatgpt.jsonl"
        web_log.write_text(json.dumps({"dispatch_id": "web-fixture-0001", "status": "dispatch_start",
            "arm": "chatgpt", "command": "review", "ts": now.isoformat()}) + "\n", encoding="utf-8")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert main(["--cwd", str(cwd), "--dispatch-id", "web-fixture-0001", "--status-only"]) == 0
        web_status = json.loads(output.getvalue())
        assert web_status["status"] == "web_owner" and web_status["next_action"]["owner"] == "chatgpt_seat"
        assert web_status["next_action"]["argv"][1].endswith("chatgpt_seat.py")
        assert web_status["next_action"]["side_effect"] is False
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert main(["--cwd", str(cwd), "--dispatch-id", "web-fixture-0001", "--timeout", "1"]) == 2
        assert json.loads(output.getvalue())["status"] == "CALLER_ERROR"
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert main(["--cwd", str(cwd), "--dispatch-id", "web-gemini-0001", "--status-only"]) == 0
        assert json.loads(output.getvalue())["next_action"]["argv"][1].endswith("gemini_web_seat.py")
        with (cwd / ".rsx" / "run" / "council" / "log.codex.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"dispatch_id": "terminal-invalid", "status": "invalid", "outcome": "INVALID",
                                     "arm": "codex", "ts": now.isoformat()}) + "\n")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert main(["--cwd", str(cwd), "--dispatch-id", "terminal-invalid", "--status-only"]) == 0
        assert json.loads(output.getvalue())["status"] == "invalid" and json.loads(output.getvalue())["outcome"] == "INVALID"
        missing_state_log = cwd / ".rsx" / "run" / "council" / "log.gemini_web.jsonl"
        with missing_state_log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"dispatch_id": "web-state-missing", "status": "dispatch_start",
                                     "arm": "gemini_web", "command": "review", "ts": now.isoformat()}) + "\n")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert main(["--cwd", str(cwd), "--dispatch-id", "web-state-missing", "--status-only"]) == 0
        missing_state_status = json.loads(output.getvalue())
        assert missing_state_status["status"] == "web_owner" \
               and missing_state_status["next_action"]["type"] == "READ_GEMINI_WEB_STATUS", missing_state_status
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert main(["--cwd", str(cwd), "--dispatch-id", "web-state-missing", "--timeout", "1"]) == 2
        assert json.loads(output.getvalue())["status"] == "CALLER_ERROR"
        (web_dir / "web-state-corrupt.json").write_text("{", encoding="utf-8")
        with (cwd / ".rsx" / "run" / "council" / "log.chatgpt.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"dispatch_id": "web-state-corrupt", "status": "dispatch_start",
                                     "arm": "chatgpt", "command": "review", "ts": now.isoformat()}) + "\n")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert main(["--cwd", str(cwd), "--dispatch-id", "web-state-corrupt", "--status-only"]) == 0
        corrupt_state_status = json.loads(output.getvalue())
        assert corrupt_state_status["status"] == "web_owner" \
               and corrupt_state_status["next_action"]["type"] == "READ_WEB_STATUS", corrupt_state_status
        chat_log = cwd / ".rsx" / "run" / "council" / "log.chatgpt.jsonl"
        with chat_log.open("a", encoding="utf-8") as stream:
            stream.write("{malformed json\n")
            stream.write(json.dumps({"dispatch_id": "malformed-before-valid", "status": "dispatch_start",
                                     "arm": "chatgpt", "command": "review", "ts": now.isoformat()}) + "\n")
        assert web_owner_from_log(cwd, "malformed-before-valid") == ({"chatgpt"}, False), \
            "a malformed row must not hide a later valid provider event"
        with chat_log.open("ab") as stream:
            stream.write(b"\xff\xfe\n" + (json.dumps({"dispatch_id": "invalid-utf8-before-valid", "status": "dispatch_start",
                                                        "arm": "chatgpt", "command": "review", "ts": now.isoformat()}) + "\n").encode())
        assert web_owner_from_log(cwd, "invalid-utf8-before-valid") == ({"chatgpt"}, False), \
            "invalid UTF-8 in one row must not hide a later valid provider event"
        with (cwd / ".rsx" / "run" / "council" / "log.gemini_web.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"dispatch_id": "web-state-corrupt", "status": "dispatch_start",
                                     "arm": "gemini_web", "command": "review", "ts": now.isoformat()}) + "\n")
        assert web_owner_from_log(cwd, "web-state-corrupt")[0] == {"chatgpt", "gemini_web"}
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert main(["--cwd", str(cwd), "--dispatch-id", "web-state-corrupt", "--status-only"]) == 2
        assert json.loads(output.getvalue())["status"] == "OWNER_AMBIGUOUS"
        (web_dir / "web-state-corrupt.json").unlink()
        codex_log = cwd / ".rsx" / "run" / "council" / "log.codex.jsonl"
        with codex_log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"dispatch_id": "malformed-web-and-cli", "status": "ok", "arm": "codex",
                                     "command": "review", "ts": now.isoformat()}) + "\n")
        with (cwd / ".rsx" / "run" / "council" / "log.chatgpt.jsonl").open("a", encoding="utf-8") as stream:
            stream.write("{broken web row\n")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert main(["--cwd", str(cwd), "--dispatch-id", "malformed-web-and-cli", "--status-only"]) == 2
        assert json.loads(output.getvalue())["status"] == "OWNER_RECONCILIATION_REQUIRED", \
            "incomplete Web owner logs must not fall through to a same-ID Council arm"
        (cwd / ".rsx" / "run" / "council" / "log.chatgpt.jsonl").write_bytes(b"\xff\xfe\n")
        with codex_log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"dispatch_id": "invalid-web-utf8-and-cli", "status": "ok", "arm": "codex",
                                     "command": "review", "ts": now.isoformat()}) + "\n")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert main(["--cwd", str(cwd), "--dispatch-id", "invalid-web-utf8-and-cli", "--status-only"]) == 2
        assert json.loads(output.getvalue())["status"] == "OWNER_RECONCILIATION_REQUIRED"
    with tempfile.TemporaryDirectory() as td:
        import contextlib
        import io
        cwd = Path(td)
        council = cwd / ".rsx" / "run" / "council"
        council.mkdir(parents=True)
        (council / "log.codex.jsonl").write_bytes(b"\xff\xfe\n[]\n\n")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert main(["--cwd", str(cwd), "--dispatch-id", "unknown-target", "--status-only"]) == 2
        malformed = json.loads(output.getvalue())
        assert malformed["status"] == "UNKNOWN" and malformed["failure_class"] == "UNKNOWN", malformed
    print("wait_council self-check OK")
    return 0


if __name__ == "__main__":
    import council_shared
    council_shared.retired_entry_guard()
    sys.exit(main())
