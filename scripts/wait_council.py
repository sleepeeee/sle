#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wait_council.py — 等審查臂回來：取代手寫的 for…sleep 迴圈去讀 log.<arm>.jsonl。

只認「派發時間窗 ＋ command ＋ 對話標記」三條件，別的對話的紀錄不算、只另外提醒。
  python wait_council.py --cwd <專案根> --since 15m --command review [--arms codex gemini] [--timeout 1800]
  python wait_council.py --cwd <專案根> --foreign      # 派第三關前：看有沒有別的對話的臂還在跑
  python wait_council.py --self-check

--since：ISO 時間，或「N 分鐘前」寫成 15m（要早於派發時間；council log 的 ts 是臂開始時間）。
退出碼：0 所有臂都有終態紀錄；1 逾時；2 用法錯。終態＝status 屬於成功或失敗類（dispatch_start 不算）。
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

DONE = {"ok", "ok_partial", "weak", "silent", "transport_fail", "rate_limit", "pause", "unavailable", "orphan_reap_failed", "blocked"}
from council_shared import ALL_SEATS as ARMS, CLI_ARMS  # 席位登記表唯一正本


def _tag() -> str:
    for k in ("SLE_SESSION_TAG", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID"):
        v = os.environ.get(k, "").strip()
        if v:
            return v
    return ""


def _since(s: str) -> datetime:
    if s.endswith("m") and s[:-1].isdigit():
        return datetime.now(timezone.utc) - timedelta(minutes=int(s[:-1]))
    t = datetime.fromisoformat(s)
    return t if t.tzinfo else t.astimezone()


def _rows(cwd: Path, arm: str) -> list[dict]:
    p = cwd / ".rsx" / "run" / "council" / f"log.{arm}.jsonl"
    out = []
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
                r["_t"] = datetime.fromisoformat(r["ts"])
                out.append(r)
            except (ValueError, KeyError):
                continue
    return out


def scan(cwd: Path, since: datetime, command: str, arms, tag: str):
    """回傳 (各臂最新終態紀錄 dict, 他線仍在跑的清單)。"""
    mine, foreign = {}, []
    for arm in ARMS:
        rows = [r for r in _rows(cwd, arm) if r["_t"] >= since]
        for r in rows:
            who = r.get("session") or ""
            if tag and who and who != tag:
                continue
            if arm in arms and r.get("status") == "dispatch_start" and r.get("command", "review").replace("-", "_") == command.replace("-", "_"):
                mine.pop(arm, None)  # 同臂較新的派發開始：舊終態（例如先前被 blocked）不再代表本次
            if arm in arms and r.get("command", "review").replace("-", "_") == command.replace("-", "_") and r.get("status") in DONE:
                mine[arm] = r
        for r in rows:  # 他線：有 dispatch_start、之後同對話同臂沒有終態
            who = r.get("session") or ""
            if r.get("status") == "dispatch_start" and tag and who and who != tag:
                # 終態紀錄的 ts 是臂「開始」時間（比 dispatch_start 還早幾秒），要用 ts＋elapsed＝完成時間比
                if not any(x.get("status") in DONE and (x.get("session") or "") == who
                           and x.get("command", "review") == r.get("command", "review")
                           and x["_t"] + timedelta(seconds=float(x.get("elapsed_s") or 0)) >= r["_t"] for x in rows):
                    foreign.append(f"{arm}｜{r.get('command', '?')}｜對話 {who[:8]}｜自 {r['ts']}")
    return mine, foreign


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cwd", type=Path)
    ap.add_argument("--since")
    ap.add_argument("--command", default="review")
    ap.add_argument("--arms", nargs="+", default=["codex", "gemini"], choices=CLI_ARMS)  # 網頁席位的終態列在 collect 時才寫，不能等它
    ap.add_argument("--session", default=None, help="預設取環境 session id")
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--interval", type=int, default=20)
    ap.add_argument("--foreign", action="store_true", help="只列別的對話還在跑的臂就結束")
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args(argv)
    if a.self_check:
        return _self_check()
    if not a.cwd or not (a.foreign or a.since):
        ap.print_usage(sys.stderr)
        return 2
    tag = a.session if a.session is not None else _tag()
    since = _since(a.since) if a.since else datetime.now(timezone.utc) - timedelta(hours=6)
    if a.foreign:
        _, foreign = scan(a.cwd, since, a.command, a.arms, tag)
        print("\n".join(foreign) if foreign else "無他線臂在跑")
        return 0
    end = time.time() + a.timeout
    while True:
        mine, foreign = scan(a.cwd, since, a.command, a.arms, tag)
        if all(x in mine for x in a.arms) or time.time() >= end:
            break
        time.sleep(a.interval)
    for arm in a.arms:
        r = mine.get(arm)
        print(f"{arm}: {r['status']} elapsed={r.get('elapsed_s')}s trace={r.get('trace_path')}"
              + (f" blocked_reason={r.get('blocked_reason')}（本次沒派出）" if r and r["status"] == "blocked" else "")
              if r else f"{arm}: 未回（逾時）")
    for f in foreign:
        print(f"[提醒] 他線臂在跑（不算進本線）：{f}")
    return 0 if all(x in mine and mine[x]["status"] != "blocked" for x in a.arms) else 1


def _self_check() -> int:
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
    print("wait_council self-check OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
