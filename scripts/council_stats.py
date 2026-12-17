#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""council_stats.py — 從 council per-arm log 算成本基線（唯讀，不派臂、不花額度）。

用法：python council_stats.py <cwd> [<cwd>...] [--since YYYY-MM-DD] [--json]
  <cwd> 是目標專案根（讀 <cwd>/.rsx/run/council/log.{codex,gemini,claude}.jsonl；master log.jsonl 是副本，不重複計）。

口徑只在這一處定義（以前每次盤點各自手寫，數字對不上）：
- 「一次呼叫」＝status 屬 EXECUTED 且有數字 exit；blocked（被擋下沒派出）、report60s／preflight／dispatch_start 等
  過程紀錄不算呼叫，分開列。
- token 缺值（失敗常為 null）列入 `no_token`，不補 0，也不拿來外推金額；log 沒有金額欄，本腳本不估價、不算「節省比例」。
- 重複派發＝同一 (arm, prompt_hash) 出現 ≥2 次；只有新欄位上線後的 log 才有 prompt_hash，舊紀錄列 `no_hash`。
- command 缺值歸 `none`，不猜。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from council_shared import ALL_SEATS
from check_goal_ledger import DIRECT_SEAT_LOGS

ARMS = (*ALL_SEATS, *DIRECT_SEAT_LOGS)
EXECUTED = {"ok", "ok_partial", "weak", "timeout", "transport_fail", "unavailable", "silent", "rate_limit", "pause", "orphan_reap_failed"}
FAILED = EXECUTED - {"ok", "ok_partial"}


def read_logs(cwd: Path, since: str = "", run_id: str | None = None) -> list[dict]:
    recs: list[dict] = []
    for arm in ARMS:
        f = cwd / ".rsx" / "run" / "council" / f"log.{arm}.jsonl"
        if not f.exists():
            continue
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if (isinstance(r, dict) and str(r.get("ts", "")) >= since
                    and (run_id is None or r.get("policy_run_id") == run_id)):
                r.setdefault("arm", arm)
                recs.append(r)
    return recs


def norm_command(raw: object) -> str:
    """舊 log 的 command 有大量臨時命名（p3rev2、dh139…）；依關鍵字併入三類，其餘歸 other（不猜）。"""
    c = str(raw or "none").casefold().replace("-", "_")
    if c in ("none", ""):
        return "none"
    for key, name in (("drift", "drift_hunt"), ("dh", "drift_hunt"), ("muse", "muse"), ("rev", "review"), ("rv", "review")):
        if key in c:
            return name
    return "other"


def is_call(r: dict) -> bool:
    return r.get("status") in EXECUTED and isinstance(r.get("exit"), int)


def _tok(r: dict, key: str) -> int:
    u = r.get("token_usage")
    v = u.get(key) if isinstance(u, dict) else None
    return v if isinstance(v, int) else 0


def summarize(recs: list[dict]) -> dict:
    out: dict = {"calls": defaultdict(lambda: Counter()), "blocked": Counter(), "other_records": 0,
                 "duplicates": [], "repeated_failures": [], "no_hash_calls": 0}
    seen: Counter = Counter()
    failures: dict[tuple, set] = defaultdict(set)
    for r in recs:
        if r.get("shared_row"): continue  # 合併派發的第二筆列：同一次實體呼叫只計一次
        if r.get("status") == "caller_error":
            out["other_records"] += 1  # 送前輸入修正不當作臂故障或硬停
            continue
        if r.get("dispatch_id") and (is_call(r) and r["status"] in FAILED or r.get("status") == "blocked"):
            cause = r.get("turn_failed_reason") or r.get("blocked_reason") or r["status"]
            failures[(r["arm"], norm_command(r.get("command")), str(cause))].add(r["dispatch_id"])
        if r.get("status") == "blocked":
            out["blocked"][(r.get("arm"), r.get("blocked_reason", "unknown"))] += 1
            continue
        if not is_call(r):
            out["other_records"] += 1
            continue
        k = (r["arm"], norm_command(r.get("command")))
        c = out["calls"][k]
        c["n"] += 1
        c["failed"] += r.get("status") in FAILED
        c["elapsed_s"] += int(r.get("elapsed_s") or 0)
        u = r.get("token_usage")
        if isinstance(u, dict) and isinstance(u.get("input_tokens"), int) and isinstance(u.get("output_tokens"), int):
            c["with_token"] += 1
            c["input"] += _tok(r, "input_tokens")
            c["output"] += _tok(r, "output_tokens")
        else:
            c["no_token"] += 1
        for rg in r.get("rungs") or []:  # 備援各級嘗試也算成本：頂層 token_usage 只含最後一級
            c["rungs"] += 1
            ru = rg.get("token_usage")
            if isinstance(ru, dict) and isinstance(ru.get("input_tokens"), int) and isinstance(ru.get("output_tokens"), int):
                c["rung_input"] += ru["input_tokens"]
                c["rung_output"] += ru["output_tokens"]
            else:
                c["rung_no_token"] += 1
        h = r.get("prompt_hash")
        if h:
            seen[(r["arm"], h)] += 1
        else:
            out["no_hash_calls"] += 1
    out["duplicates"] = [{"arm": a, "prompt_hash": h, "times": n} for (a, h), n in seen.items() if n > 1]
    out["repeated_failures"] = [{"arm": a, "command": c, "reason": r, "dispatches": len(ids)}
                               for (a, c, r), ids in sorted(failures.items()) if len(ids) >= 2]
    return out


def render(s: dict) -> str:
    L = ["| arm | command | calls | failed | with_token | no_token | input_tok | output_tok | wall_s |", "|---|---|---|---|---|---|---|---|---|"]
    for (arm, cmd), c in sorted(s["calls"].items()):
        L.append(f"| {arm} | {cmd} | {c['n']} | {c['failed']} | {c['with_token']} | {c['no_token']} | {c['input']} | {c['output']} | {c['elapsed_s']} |" + (f"（備援各級 {c['rungs']} 次，input {c['rung_input']}／output {c['rung_output']}，缺 token {c['rung_no_token']}）" if c["rungs"] else ""))
    L.append(f"\n過程紀錄（不算呼叫）：{s['other_records']}；沒有 prompt_hash 的呼叫：{s['no_hash_calls']}（舊 log，無法判重複）")
    L.append("被擋派發：" + ("、".join(f"{a}/{r}×{n}" for (a, r), n in sorted(s["blocked"].items())) or "無（新欄位上線前不留痕）"))
    L.append("重複派發（同 arm＋prompt_hash）：" + ("、".join(f"{d['arm']}:{d['prompt_hash']}×{d['times']}" for d in s["duplicates"]) or "無"))
    L.append("同因重複失敗（建議重新選路）：" + ("、".join(
        f"{d['arm']}/{d['command']}/{d['reason']}×{d['dispatches']}" for d in s["repeated_failures"]) or "無已辨認事件"))
    return "\n".join(L)


def self_check() -> None:
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / ".rsx" / "run" / "council"
        d.mkdir(parents=True)
        rows = [
            {"ts": "2026-11-01", "arm": "codex", "status": "ok", "exit": 0, "command": "review", "elapsed_s": 10,
             "token_usage": {"input_tokens": 100, "output_tokens": 5}, "prompt_hash": "aa"},
            {"ts": "2026-11-02", "arm": "codex", "status": "ok", "exit": 0, "command": "review", "elapsed_s": 20,
             "token_usage": {"input_tokens": 50, "output_tokens": 1}, "prompt_hash": "aa"},
            {"ts": "2026-11-03", "arm": "codex", "status": "transport_fail", "exit": 3, "command": "drift-hunt", "elapsed_s": 1, "token_usage": None},
            {"ts": "2026-11-04", "arm": "codex", "status": "blocked", "exit": 8, "blocked_reason": "scan_roots_missing"},
            {"ts": "2026-11-05", "arm": "codex", "status": "report60s", "exit": None},
        ]
        (d / "log.codex.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8")
        s = summarize(read_logs(Path(td)))
        assert s["calls"][("codex", "review")]["n"] == 2 and s["calls"][("codex", "review")]["input"] == 150
        assert s["calls"][("codex", "drift_hunt")]["failed"] == 1 and s["calls"][("codex", "drift_hunt")]["no_token"] == 1
        assert s["blocked"][("codex", "scan_roots_missing")] == 1 and s["other_records"] == 1
        assert s["duplicates"] == [{"arm": "codex", "prompt_hash": "aa", "times": 2}] and s["no_hash_calls"] == 1
        rr = summarize([{"arm": "codex", "status": "ok", "exit": 0, "token_usage": {"input_tokens": 9, "output_tokens": 1},
                         "rungs": [{"token_usage": None}, {"token_usage": {"input_tokens": 9, "output_tokens": 1}}]}])["calls"][("codex", "none")]
        assert rr["rungs"] == 2 and rr["rung_no_token"] == 1 and rr["rung_input"] == 9, "各級備援 token 要逐級計、缺值標未知"
        assert is_call({"status": "orphan_reap_failed", "exit": 8}), "orphan_reap_failed 是真的執行過的失敗"
        t = summarize([{"arm": "gemini", "status": "ok", "exit": 0, "token_usage": {"total_tokens": 2}}])["calls"][("gemini", "none")]
        assert t["no_token"] == 1 and t["input"] == 0 and t["with_token"] == 0, "缺 input/output 欄不得算有 token"
        assert len(read_logs(Path(td), "2026-11-03")) == 3, "--since 過濾"
        failed = {"arm": "codex", "status": "transport_fail", "exit": 3, "command": "review"}
        assert not summarize([{**failed, "dispatch_id": "same"}] * 2)["repeated_failures"]
        assert summarize([{**failed, "dispatch_id": f"dispatch-{i}"} for i in (1, 2)])["repeated_failures"][0]["dispatches"] == 2
        assert read_logs(Path(td), run_id="other") == []
        assert [norm_command(x) for x in ("dh139", "p3rev2", "muse", "card138", None, "drift-hunt")] ==             ["drift_hunt", "review", "muse", "other", "none", "drift_hunt"]
    print("council_stats.py self-check OK")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("cwd", nargs="*")
    ap.add_argument("--since", default="")
    ap.add_argument("--run-id", help="只採計持久綁定此 policy_run_id 的事件")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args()
    if a.self_check:
        self_check()
        return 0
    for c in a.cwd:
        s = summarize(read_logs(Path(c), a.since, a.run_id))
        if a.json:
            s["calls"] = {f"{k[0]}/{k[1]}": dict(v) for k, v in s["calls"].items()}
            s["blocked"] = {f"{k[0]}/{k[1]}": n for k, n in s["blocked"].items()}
            print(json.dumps({"cwd": c, **s}, ensure_ascii=False, indent=2))
        else:
            print(f"## {c}\n{render(s)}\n")
    return 0


if __name__ == "__main__":
    import council_shared
    council_shared.retired_entry_guard()
    sys.exit(main())
