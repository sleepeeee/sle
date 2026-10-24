#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_goal_ledger.py — 研究 goal 的審查帳：用 council.py 自己寫的 log 證明三關審查真的發生。

Why：/goal 評估器只讀對話文字，接收者寫「已審」它無從核對。2026-10-23 EdgeEdu rag-goal：
muse 一次沒跑、review 在 gold 凍結且結果跑完後才回來、第 2 輪後改的結論沒人再審，評估器照樣放行。
回溯 11 次過去的 goal（2026-10-24）：「最後一次 review 後不改交付檔」11/11 做不到（每輪處置都會改卡），
所以收尾改成「全新子代理終驗後鎖交付檔」，不再要求最後一輪雙臂審後零修改。
本腳本只讀 council.py 寫的 `<cwd>/.rsx/run/council/log.<arm>.jsonl`（status ok／ok_partial 才算）
與本帳的 start／freeze／fallback／final-check 紀錄，第一行印 LEDGER PASS／FAIL，第二行印參考資訊（不判）。
規則正本是 skills/research-run/SKILL.md「審查與卡點」第 2、3 項；這裡逐題、逐席位檢查（不分「輪」，
所以派發先後順序、平行派發都不影響）：
- 每題要有自己的 freeze（標籤寫題號）；凍結前該題要有兩個席位審完的 muse 與 review；
- 凍結後該題要有兩個席位都到的結論 review 至少一次；
- 第一次凍結前要有兩個席位審完的 drift-hunt；每題凍結後的 review 兩席位都派出後，要再有兩個席位的收尾 drift-hunt；
- 最後一筆是 PASS 的 final-check（全新子代理終驗報告），而且晚於所有 review 與 drift-hunt；終驗後交付檔不得再改；
- 席位＝臂（codex／gemini／claude），臂掛掉時登記過的子代理補位算那個臂。
分類靠 council 記的 `command`（只認 muse、drift_hunt／drift-hunt、review）與 `questions`
（prompt 最後一個「本輪題號：」行）；review 要有 verdict 行與「已讀證據」段、drift-hunt 要有「已讀證據」段（該段要有「檔名:行號」引用才算；段標題要以「已讀證據」開頭，判準由本檔的 evidence_ok() 一個來源，council.py 也呼它）；
補位只抵同席位、同命令、題號對得上、且那筆失敗真的已經結束之後登記的（失敗的 ts 是臂開始時間）。

限制：只證明「派過、回來了、格式對、相對凍結與終驗的順序對」；不證明主代理讀了、結果何時算出、
卡片何時寫完，也不偵測凍結資料夾之後新增的檔。log、本帳、補位檔與終驗報告都是接收者寫得到的檔，
評估器也只讀對話，貼一行假的 PASS 擋不住。

用法（<run>＝目標專案 .rsx/run/<goal 名>/，每個 goal 一個新目錄；<cwd>＝目標專案根）：
    python check_goal_ledger.py start       --run <run> --questions 4
    python check_goal_ledger.py freeze      --run <run> --label "題2 題3" <gold.json 或資料夾…>
    python check_goal_ledger.py fallback    --run <run> --kind review --seat gemini --label 題2 <補位輸出.md>
    python check_goal_ledger.py final-check --run <run> --report <終驗報告.md> --final <結果檔> <新卡…>
    python check_goal_ledger.py check       --run <run> --cwd <cwd>

    self-check：
    python check_goal_ledger.py --self-check
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

OK = {"ok", "ok_partial"}
FAILED = {"weak", "silent", "transport_fail", "rate_limit", "pause", "unavailable", "orphan_reap_failed"}
ARMS = ("codex", "gemini", "claude")
KINDS = {"muse": "muse", "drift_hunt": "drift", "drift-hunt": "drift", "review": "review"}
# 與 council.py 的 VERDICT_LINE_RE、LEDGER_QNUM_RE 同義（補位檔與標籤沒經過 council，在這裡自己判）
VERDICT_RE = re.compile(r"Verdict\W{0,8}(PROCEED|CONDITIONAL|FAIL)", re.I)
QNUM_RE = re.compile(r"題\s*([0-9]+)(?:\s*[-–~至到]\s*([0-9]+))?|第\s*([0-9]+)\s*題")
# 終驗結論只認單獨一整行（「終驗：PASS」「**終驗**：FAIL」）；「PASS→FAIL」「PASS/FAIL」這類不算，出現兩種值算 FAIL
FINAL_LINE_RE = re.compile(r"^\W*終驗\W{0,6}(PASS|FAIL)\W*$", re.I)


def _final_verdict(text: str) -> bool:
    vals = {m.group(1).upper() for m in (FINAL_LINE_RE.match(x) for x in text.splitlines()) if m}
    return vals == {"PASS"}
FALLBACK_WINDOW = timedelta(hours=3)  # 補位要對得上同席位在這段時間內的失敗紀錄
EVIDENCE_HEADING_RE = re.compile(r"^\s*[#*>\-\s]*已讀證據")
EVIDENCE_CITE_RE = re.compile(r"[\w.\-\\/]+\.[A-Za-z]{1,6}\s*[:：]\s*\d+")
EVIDENCE_SECTION_END_RE = re.compile(r"^\s*(?:#{1,6}\s+\S|[-=]{3,}\s*$)")


def evidence_ok(text: str) -> bool:
    """已讀證據段＝有一行以「已讀證據」開頭的標題，且該段（到下一個標題為止）至少一條「檔名:行號」引用。
    標題錨在行首才擋得住自簽報告（「本報告不含已讀證據」這種句子不算），但後綴要留活口——
    本專案範本 `prompts/adversarial_review.md` 要的就是 `## 已讀證據（防偷懶）`，
    `prompts/drift_hunt.md` 要的是行內式 `已讀證據：a.py:12`，擋掉它們等於擋掉自己人。
    引用只在本段數：別段出現的 `b.py:3` 不能借來過關。
    council.py 的 `_ledger_fields` 也呼這份，兩邊一套判準。"""
    lines = text.splitlines()
    for i, x in enumerate(lines):
        if not EVIDENCE_HEADING_RE.match(x):
            continue
        for y in lines[i:]:
            if EVIDENCE_CITE_RE.search(y):
                return True
            if y is not x and EVIDENCE_SECTION_END_RE.match(y):
                break
    return False


def _qnums(text: str) -> set[int]:
    """「題 N」「題 N–M」「第 N 題」；全形先轉半形。"""
    out: set[int] = set()
    for a, b, c in QNUM_RE.findall(unicodedata.normalize("NFKC", text)):
        lo = int(a or c)
        out.update(range(lo, min(int(b) if b else lo, lo + 50) + 1))
    return out


def _ts(s: str) -> datetime:
    t = datetime.fromisoformat(s)
    return t if t.tzinfo else t.astimezone(timezone.utc)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _mtime(p: Path) -> datetime:
    return datetime.fromtimestamp(p.stat().st_mtime, timezone.utc)


def _expand(paths: list[Path]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        out += sorted(x for x in p.rglob("*") if x.is_file()) if p.is_dir() else [p]
    return out


def _ledger(run: Path) -> list[dict]:
    """逐行驗格式；任何一行壞掉就 ValueError（帶行號），不靜默跳過。"""
    p = run / "ledger.jsonl"
    if not p.exists():
        return []
    out = []
    for i, x in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not x.strip():
            continue
        try:
            r = json.loads(x)
            _ts(r["ts"])
            ev = r["event"]
            if ev == "start":
                int(r["questions"])
            elif ev == "freeze":
                if not isinstance(r["files"], dict) or not isinstance(r["label"], str):
                    raise TypeError
            elif ev == "fallback":
                if r["kind"] not in ("muse", "review", "drift") or not isinstance(r["questions"], list):
                    raise TypeError
                str(r["seat"]), str(r["file"]), str(r["sha"]), bool(r["has_verdict"]), bool(r["has_evidence"])
                [int(q) for q in r["questions"]]
            elif ev == "final-check":
                if not isinstance(r["files"], dict) or not isinstance(r["passed"], bool):
                    raise TypeError
                str(r["report"]), str(r["report_sha"]), bool(r["has_evidence"])
            else:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise ValueError(f"ledger.jsonl 第 {i} 行無法解析") from None
        out.append(r)
    return out


def _append(run: Path, rec: dict) -> None:
    run.mkdir(parents=True, exist_ok=True)
    with (run / "ledger.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _valid(kind: str, r: dict) -> bool:
    if kind == "muse":
        return True
    if "has_evidence" not in r:  # council.py 太舊、沒記格式 → 不冒充過關
        return False
    return bool(r["has_evidence"]) and (kind == "drift" or bool(r.get("has_verdict")))


def _collect(cwd: Path, since: datetime, fallbacks: list[dict]) -> tuple[dict, Counter]:
    """回傳 ({kind: [(派發, 完成, 席位, 題號集合, verdict)]}, 計數)，只收 since 之後。"""
    recs: dict = {}
    cnt: Counter = Counter()
    fails: list[tuple[datetime, datetime, str, str, set[int]]] = []  # (開始, 完成, 臂, kind, 題號)
    for arm in ARMS:
        p = cwd / ".rsx" / "run" / "council" / f"log.{arm}.jsonl"
        if not p.exists():
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
                t = _ts(r["ts"])
                kind = KINDS.get(r.get("command", "review"))
                status = r.get("status")
                if t < since or status not in OK | FAILED:
                    continue
                if kind is None:
                    cnt["其他command"] += 1
                    continue
                qs = {int(q) for q in r.get("questions") or []}
                done = t + timedelta(seconds=float(r.get("elapsed_s") or 0))
                if status in FAILED:
                    cnt["臂失敗"] += 1
                    fails.append((t, done, arm, kind, qs))
                    continue
            except (ValueError, KeyError, TypeError, AttributeError):
                cnt["log 壞行"] += 1
                continue
            if not _valid(kind, r):  # 格式不合也算該席位失敗，可以補位
                cnt["格式不合"] += 1
                fails.append((t, done, arm, kind, qs))
                continue
            if kind != "drift" and not qs:
                cnt["未標題號"] += 1
            recs.setdefault(kind, []).append((t, done, arm, qs, r.get("verdict")))
    for f in fallbacks:  # 子代理補位：登記時間當派發也當完成，算被補的那個臂；一筆失敗只抵一次補位
        t, p = _ts(f["ts"]), Path(f["file"])
        if t < since:
            continue
        qs = {int(q) for q in f["questions"]}
        hit = next((j for j, (ft, fdone, a, k, fqs) in enumerate(fails)
                    if a == f["seat"] and k == f["kind"] and t - FALLBACK_WINDOW <= ft <= t
                    # 失敗紀錄的 ts 是臂「開始」時間：臂還沒跑完就登記補位，等於搶在失敗之前作弊
                    and fdone <= t
                    # 雙方都有題號時必須對得上，否則題 1 的補位可以拿去抵題 2 的失敗
                    and not (fqs and qs and fqs.isdisjoint(qs))), None)
        if hit is None or not (p.is_file() and _sha(p) == f["sha"] and _valid(f["kind"], f)):
            cnt["補位無效"] += 1
            continue
        fails.pop(hit)
        cnt["補位"] += 1
        recs.setdefault(f["kind"], []).append((t, t, f["seat"], qs, f.get("verdict")))
    return recs, cnt


def _seats(rs: list[tuple], keep) -> set[str]:
    return {r[2] for r in rs if keep(r[0], r[1], r[3])}


def _info(cwd: Path, since: datetime) -> str:
    """參考資訊：期間動過的 EXP 卡與 OpenSpec change（不判 PASS／FAIL）。"""
    def show(xs: list[str]) -> str:
        return "、".join(xs[:5]) + (f" 等 {len(xs)} 個" if len(xs) > 5 else "") if xs else "無"

    exp_dir = "experiments"
    lock = cwd / ".rsx" / "sle.lock"
    if lock.exists():
        m = re.search(r'^experiments_dir:\s*"?([^"\n]+?)"?\s*$', lock.read_text(encoding="utf-8"), re.M)
        exp_dir = m.group(1) if m else exp_dir
    root = cwd / exp_dir
    exps = sorted(d.name.split("_")[0] for d in root.glob("EXP-*")
                  if d.is_dir() and any(_mtime(p) >= since for p in d.glob("*.md"))) if root.is_dir() else []
    changes = []
    ch_root = cwd / "openspec" / "changes"
    for tasks in sorted(ch_root.glob("*/tasks.md")) if ch_root.is_dir() else []:
        if tasks.parent.name != "archive" and _mtime(tasks) >= since:
            open_n = len(re.findall(r"^\s*- \[ \]", tasks.read_text(encoding="utf-8"), re.M))
            changes.append(f"{tasks.parent.name}(未勾 {open_n})")
    for tasks in sorted((ch_root / "archive").glob("*/tasks.md")) if (ch_root / "archive").is_dir() else []:
        if _mtime(tasks) >= since:
            changes.append(f"{tasks.parent.name}(已歸檔)")
    return f"EXP 卡={len(exps)}（{show(exps)}） change={show(changes)}"


def check(run: Path, cwd: Path) -> tuple[bool, str]:
    try:
        led = _ledger(run)
    except ValueError as e:
        return False, f"LEDGER FAIL {e}"
    starts = [r for r in led if r["event"] == "start"]
    freezes = [r for r in led if r["event"] == "freeze"]
    finals = [r for r in led if r["event"] == "final-check"]
    if not starts:
        return False, "LEDGER FAIL 沒有 start 紀錄"
    start, q = _ts(starts[0]["ts"]), int(starts[0]["questions"])
    if q < 1:  # CLI 已擋 0，這裡補住舊帳本：零題數會讓逐題的 muse/review 檢查全部真空過關
        return False, f"LEDGER FAIL start 登記的題數是 {q}（小於 1 時逐題檢查全部真空通過，等同沒審）"
    recs, cnt = _collect(cwd, start, [r for r in led if r["event"] == "fallback"])
    muse, rev, drift = (recs.get(k, []) for k in ("muse", "review", "drift"))
    bad: list[str] = []
    fmap: dict[int, datetime] = {}
    for f in freezes:
        for i in _qnums(f["label"]):
            fmap[i] = min(fmap.get(i, _ts(f["ts"])), _ts(f["ts"]))
        for path, h in f["files"].items():
            p = Path(path)
            if not p.is_file() or _sha(p) != h:
                bad.append(f"凍結後被改或不見：{p.name}（凍結檔只放判定標準與預登記；結果要寫別的檔）")
    ok_muse = ok_pre = ok_post = 0
    g2: list[datetime] = []  # 每題「凍結後 review 兩席位都派出」的時間
    for i in range(1, q + 1):
        if i not in fmap:
            bad.append(f"題{i} 沒有 freeze（--label 要寫題號）")
            continue
        ft = fmap[i]
        n = len(_seats(muse, lambda t, d, qs: i in qs and d <= ft))
        if n >= 2:
            ok_muse += 1
        else:
            bad.append(f"題{i}：凍結前審完的 muse 只有 {n} 個席位")
        n = len(_seats(rev, lambda t, d, qs: i in qs and d <= ft))
        if n >= 2:
            ok_pre += 1
        else:
            bad.append(f"題{i}：凍結前審完的 review 只有 {n} 個席位")
        post = [(r[2], r[0]) for r in rev if i in r[3] and r[0] >= ft]
        per = Counter(seat for seat, _ in post)
        rounds = sorted(per.values(), reverse=True)[1] if len(per) >= 2 else 0  # 兩席位都到的次數
        if rounds >= 1:
            ok_post += 1
        else:
            bad.append(f"題{i}：凍結後沒有兩席位都到的結論 review")
        firsts = sorted(min(t for s, t in post if s == seat) for seat in per)
        if len(firsts) >= 2:
            g2.append(firsts[1])
    first = min(fmap.values()) if fmap else None
    n_pre_drift = len(_seats(drift, lambda t, d, qs: first is not None and d <= first))
    if not freezes:
        bad.append("沒有 freeze 紀錄（開跑前要凍結判定標準或題目計畫檔）")
    elif n_pre_drift < 2:
        bad.append(f"第一關：凍結前審完的 drift-hunt 只有 {n_pre_drift} 個席位（派發要帶 --command drift_hunt）")
    n_close = len(_seats(drift, lambda t, d, qs: bool(g2) and t >= max(g2)))
    if g2 and n_close < 2:
        bad.append(f"第三關：結論 review 派出後的收尾 drift-hunt 只有 {n_close} 個席位")
    if not finals:
        bad.append("沒有終驗紀錄（收尾要派全新子代理終驗並用 final-check 登記）")
    else:
        fc = max(finals, key=lambda r: _ts(r["ts"]))
        fct = _ts(fc["ts"])
        rp = Path(fc["report"])
        if not fc["passed"]:
            bad.append("最後一次終驗不是 PASS（修完重驗再登記）")
        if not fc["has_evidence"]:
            bad.append("終驗報告沒有「已讀證據」段")
        if fc.get("unmentioned"):
            bad.append(f"終驗報告沒提到交付檔：{'、'.join(fc['unmentioned'])}")
        if not rp.is_file() or _sha(rp) != fc["report_sha"]:
            bad.append("終驗報告登記後被改或不見")
        for path, h in fc["files"].items():
            p = Path(path)
            if not p.is_file() or _sha(p) != h:
                bad.append(f"終驗後又改過：{p.name}")
        if any(r[1] > fct for r in rev + drift):  # 比完成時間：早派但結果晚於終驗，終驗也沒看過它
            bad.append("終驗之後才完成 review 或 drift-hunt（晚派、或早派晚回都算，要重跑終驗再登記）")
    vc = Counter((("凍結前" if fmap and any(qq in fmap and r[1] <= fmap[qq] for qq in r[3]) else "凍結後"),
                  (r[4] or "?")[0]) for r in rev)
    verdicts = "／".join(f"{w} " + " ".join(f"{k}{vc[(w, k)]}" for k in ("P", "C", "F", "?")) for w in ("凍結前", "凍結後"))
    stats = (f"題數={q} muse={ok_muse}/{q} review凍結前={ok_pre}/{q} review凍結後={ok_post}/{q} "
             f"drift席位=凍結前{n_pre_drift}／收尾{n_close} freeze={len(freezes)} 終驗={len(finals)} "
             + " ".join(f"{k}={cnt[k]}" for k in ("補位", "補位無效", "未標題號", "格式不合", "其他command", "臂失敗", "log 壞行")))
    locked = "、".join(Path(p).name for p in max(finals, key=lambda r: _ts(r["ts"]))["files"]) if finals else "無"
    info = f"參考（不判）：review verdict（P 放行／C 有條件／F 不過／? 未記）{verdicts}；鎖定的交付檔={locked}；{_info(cwd, start)}"
    if bad:
        return False, f"LEDGER FAIL {'；'.join(bad)} ｜ {stats}\n{info}"
    return True, f"LEDGER PASS {stats}\n{info}"


def _self_check() -> int:
    import contextlib
    import io
    import os
    import tempfile

    t0 = datetime.now(timezone.utc) - timedelta(hours=10)

    def at(h: float) -> str:
        return (t0 + timedelta(hours=h)).isoformat()

    def scene(td: Path, rows: list[tuple], fc_h: float | None = 6.8, q: int = 1, label: str = "題1",
              report: str = "終驗：PASS\n## 已讀證據\n- result.md:1\n"):
        """rows：(arm, command, status, 派發小時, 耗時秒, 題號[, 額外欄位])；凍結在第 2 小時，終驗在 fc_h。"""
        cwd = td / "proj"
        run, council = cwd / ".rsx" / "run" / "g", cwd / ".rsx" / "run" / "council"
        council.mkdir(parents=True)
        gold, final, rep = cwd / "gold.json", cwd / "result.md", cwd / "final-check.md"
        gold.write_text("{}", encoding="utf-8")
        final.write_text("x", encoding="utf-8")
        rep.write_text(report, encoding="utf-8")
        _append(run, {"event": "start", "ts": at(0), "questions": q})
        _append(run, {"event": "freeze", "ts": at(2), "label": label, "files": {str(gold.resolve()): _sha(gold)}})
        if fc_h is not None:
            _append(run, {"event": "final-check", "ts": at(fc_h), "report": str(rep.resolve()), "report_sha": _sha(rep),
                          "passed": _final_verdict(report), "has_evidence": evidence_ok(report), "unmentioned": [],
                          "files": {str(final.resolve()): _sha(final)}})
        for arm, cmd, st, h, el, qs, *extra in rows:
            rec = {"ts": at(h), "arm": arm, "status": st, "elapsed_s": el, "command": cmd, "questions": qs,
                   "has_verdict": cmd == "review", "verdict": "CONDITIONAL" if cmd == "review" else None,
                   "has_evidence": True}
            rec.update(extra[0] if extra else {})
            with (council / f"log.{arm}.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": at(h), "arm": arm, "status": "dispatch_start", "command": cmd}) + "\n")
                f.write(json.dumps(rec) + "\n")
        return run, cwd, gold, final

    def both(cmd: str, h: float, qs: list[int], el: float = 900) -> list[tuple]:
        return [("codex", cmd, "ok", h, el, qs), ("gemini", cmd, "ok", h, el, qs)]

    good = (both("muse", 0.5, [1]) + both("review", 1, [1]) + both("drift_hunt", 1.3, [])
            + both("review", 5, [1]) + both("drift_hunt", 6, []))
    quiet = contextlib.redirect_stdout(io.StringIO())
    with tempfile.TemporaryDirectory() as d:
        # 1) 三關齊全、雙臂、終驗 PASS → PASS；verdict 統計與 EXP 卡列在參考行
        run, cwd, _, final = scene(Path(d), good)
        (cwd / "experiments" / "EXP-03_x").mkdir(parents=True)
        (cwd / "experiments" / "EXP-03_x" / "EXP-03.md").write_text("x", encoding="utf-8")
        ok, line = check(run, cwd)
        assert ok and "review凍結後=1/1" in line and "drift席位=凍結前2／收尾2" in line, line
        assert "凍結前 P0 C2 F0 ?0／凍結後 P0 C2 F0 ?0" in line and "EXP 卡=1（EXP-03）" in line, line
        # 2) weak 不算但記臂失敗；終驗後又改交付檔 → FAIL
        with (cwd / ".rsx" / "run" / "council" / "log.codex.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": at(6.9), "arm": "codex", "status": "weak", "command": "review"}) + "\n")
        final.write_text("改過", encoding="utf-8")
        ok, line = check(run, cwd)
        assert not ok and "終驗後又改過：result.md" in line and "臂失敗=1" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 3) 10/23 模式：review 凍結前派出、凍結後才回來；drift 用預設 review 名 → 第一關 FAIL
        late = both("muse", 0.5, [1]) + [("codex", "review", "ok", 1.9, 900, [1]), ("gemini", "review", "ok", 1.95, 900, [1])]
        run, cwd, _, _ = scene(Path(d), late + good[6:])
        ok, line = check(run, cwd)
        assert not ok and "凍結前審完的 review 只有 0 個席位" in line and "drift-hunt 只有 0 個席位" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 4) 凍結檔被改、muse 沒跑、凍結後沒有結論 review、沒有終驗 → 各自 FAIL
        rows = both("review", 1, [1]) + both("drift_hunt", 1.3, []) + both("drift_hunt", 4, [])
        run, cwd, gold, _ = scene(Path(d), rows, fc_h=None)
        gold.write_text('{"C3": 1}', encoding="utf-8")
        ok, line = check(run, cwd)
        for s in ("muse 只有 0 個席位", "凍結後被改或不見：gold.json", "凍結後沒有兩席位都到的結論 review", "沒有終驗紀錄"):
            assert s in line, (s, line)
        # 5) start 重複呼叫不重設起點
        with quiet:
            assert main(["start", "--run", str(run), "--questions", "3"]) == 0
        assert sum(r["event"] == "start" for r in _ledger(run)) == 1
    with tempfile.TemporaryDirectory() as d:
        # 6) 三題、範圍標籤、先派完所有 codex 再派 gemini（平行派發順序）→ PASS；題2 的 muse 晚於凍結 → FAIL
        def per_q(cmd: str, h: float) -> list[tuple]:
            return [(arm, cmd, "ok", h + 0.01 * (k + 3 * j), 900, [k + 1]) for j, arm in enumerate(("codex", "gemini"))
                    for k in range(3)]
        three = per_q("muse", 0.3) + per_q("review", 1) + both("drift_hunt", 1.4, []) + per_q("review", 5) + both("drift_hunt", 6, [])
        run, cwd, _, _ = scene(Path(d), three, q=3, label="題１–３")
        assert check(run, cwd)[0], check(run, cwd)[1]
        late_muse = [r[:3] + (3,) + r[4:] if r[1] == "muse" and r[5] == [2] else r for r in three]
        run2, cwd2, _, _ = scene(Path(d) / "b", late_muse, q=3, label="第1題 第2題 第3題")
        ok, line = check(run2, cwd2)
        assert not ok and "題2：凍結前審完的 muse 只有 0 個席位" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 7) 沒 start 就 freeze → 報錯；壞掉的帳 → FAIL 不 traceback；壞掉的 log 行只計數
        run, g = Path(d) / "run", Path(d) / "gold.json"
        g.write_text("{}", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            assert main(["freeze", "--run", str(run), "--label", "題1", str(g)]) == 2
            run.mkdir()
            for bad in ('{"event": "start"\n', '[1]\n', '{"event": "start", "ts": "壞", "questions": 1}\n',
                        '{"event": "freeze", "ts": "2026-10-23T00:00:00+00:00", "label": "題1", "files": [["x", "y"]]}\n'):
                (run / "ledger.jsonl").write_text(bad, encoding="utf-8")
                ok, line = check(run, Path(d))
                assert not ok and "第 1 行無法解析" in line, line
                assert main(["start", "--run", str(run), "--questions", "1"]) == 2
        run3, cwd3, _, _ = scene(Path(d) / "c", good + [("codex", "review", "ok", 6.2, "x", [1]),
                                                       ("gemini", "review", "ok", 6.3, 1, 5)])
        assert "log 壞行=2" in check(run3, cwd3)[1]
    with tempfile.TemporaryDirectory() as d:
        # 8) gemini 掛了：只有 codex 不算；登記補位（對得上 gemini 失敗紀錄）就算；沒失敗紀錄的補位無效
        solo = [r for r in good if r[0] == "codex"]
        fails = [("gemini", c, "rate_limit", h, 1, []) for c, h in (("muse", 0.45), ("review", 0.95), ("drift_hunt", 1.25),
                                                                   ("review", 4.95), ("drift_hunt", 5.95))]
        run, cwd, _, _ = scene(Path(d), solo + fails)
        ok, line = check(run, cwd)
        assert not ok and "只有 1 個席位" in line, line
        out = cwd / "fb.md"
        out.write_text("## 整體\n- Verdict：**CONDITIONAL**\n## 已讀證據\n- a.py:1\n", encoding="utf-8")
        for kind, h, qs in (("muse", 0.5, [1]), ("review", 1.05, [1]), ("drift", 1.35, []),
                            ("review", 5.05, [1]), ("drift", 6.05, [])):
            _append(run, {"event": "fallback", "ts": at(h), "kind": kind, "seat": "gemini", "file": str(out),
                          "sha": _sha(out), "questions": qs, "has_verdict": True, "has_evidence": True,
                          "verdict": "CONDITIONAL"})
        ok, line = check(run, cwd)
        assert ok and "補位=5" in line, line
        _append(run, {"event": "fallback", "ts": at(6.5), "kind": "review", "seat": "claude", "file": str(out),
                      "sha": _sha(out), "questions": [1], "has_verdict": True, "has_evidence": True})
        assert "補位無效=1" in check(run, cwd)[1]
        # 一筆失敗只抵一次：同一筆 gemini 失敗再登記一次補位 → 無效
        _append(run, {"event": "fallback", "ts": at(5.1), "kind": "review", "seat": "gemini", "file": str(out),
                      "sha": _sha(out), "questions": [1], "has_verdict": True, "has_evidence": True})
        assert "補位無效=2" in check(run, cwd)[1]
        with quiet:
            assert main(["fallback", "--run", str(run), "--kind", "review", "--seat", "gemini", "--label", "題1", str(out)]) == 0
    with tempfile.TemporaryDirectory() as d:
        # 9) 格式：沒 verdict 行、舊 council 沒格式欄位不算；沒題號的 review（例如審程式 diff）不算該題；其他 command 不算
        rows = (both("muse", 0.5, [1]) + both("review", 1, [1]) + both("drift_hunt", 1.3, []) + both("review", 5, [])
                + both("drift_hunt", 6, [])
                + [("codex", "review", "ok", 5.5, 900, [1], {"has_verdict": False}), ("gemini", "dh139", "ok", 5.5, 900, [1])])
        run, cwd, _, _ = scene(Path(d), rows)
        with (cwd / ".rsx" / "run" / "council" / "log.gemini.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": at(5.6), "arm": "gemini", "status": "ok", "command": "review"}) + "\n")
        ok, line = check(run, cwd)
        assert not ok and "凍結後沒有兩席位都到的結論 review" in line and "格式不合=2" in line, line
        assert "其他command=1" in line and "未標題號=2" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 10) freeze 收資料夾（遞迴展開）；標籤沒題號 → 拒絕；final-check 登記終驗報告與交付檔
        gd = Path(d) / "gold"
        (gd / "sub").mkdir(parents=True)
        (gd / "sub" / "a.json").write_text("{}", encoding="utf-8")
        run, rep = Path(d) / "run", Path(d) / "fc.md"
        rep.write_text("**終驗**：PASS\n## 已讀證據\n- a.json:1、dispositions.md:3\n", encoding="utf-8")
        with quiet, contextlib.redirect_stderr(io.StringIO()):
            assert main(["start", "--run", str(run), "--questions", "1"]) == 0
            assert main(["freeze", "--run", str(run), "--label", "gold v1", str(gd)]) == 2
            assert main(["freeze", "--run", str(run), "--label", "題1", str(gd)]) == 0
            assert main(["final-check", "--run", str(run), "--report", str(rep), "--final", str(gd)]) == 2  # 沒回覆表
            (run / "dispositions.md").write_text("- codex R1 M-1：採納，改 a.json:1\n", encoding="utf-8")
            assert main(["final-check", "--run", str(run), "--report", str(rep), "--final", str(run)]) == 2  # run 資料夾
            assert main(["final-check", "--run", str(run), "--report", str(rep), "--final", str(gd)]) == 0
        fcrec = _ledger(run)[-1]
        assert len(_ledger(run)[-2]["files"]) == 1 and fcrec["passed"] and len(fcrec["files"]) == 2, fcrec
        assert fcrec["unmentioned"] == [], fcrec
        # 終驗結論只認單獨一整行、兩種值算 FAIL
        for txt, want in (("終驗：PASS", True), ("- **終驗**：pass", True), ("終驗：PASS→FAIL", False),
                          ("終驗：PASS/FAIL", False), ("終驗結果：PASS", False), ("終驗：FAIL\n修完應為 終驗：PASS", False),
                          ("終驗：FAIL\n終驗：PASS", False)):
            assert _final_verdict(txt) is want, (txt, want)
    with tempfile.TemporaryDirectory() as d:
        # 11) 終驗 FAIL、終驗報告被改、終驗之後又派 review → 各自 FAIL；終驗後重驗 PASS 就過
        run, cwd, _, final = scene(Path(d), good, report="終驗：FAIL\n## 已讀證據\n- x\n")
        ok, line = check(run, cwd)
        assert not ok and "最後一次終驗不是 PASS" in line, line
        rows2 = good + both("review", 7, [1])
        run2, cwd2, _, _ = scene(Path(d) / "b", rows2)
        (cwd2 / "final-check.md").write_text("終驗：PASS（改過）", encoding="utf-8")
        ok, line = check(run2, cwd2)
        assert not ok and "終驗之後才完成 review" in line and "終驗報告登記後被改或不見" in line, line
        rep3 = cwd2 / "final-check-2.md"
        rep3.write_text("終驗：PASS\n## 已讀證據\n- result.md:1\n", encoding="utf-8")
        _append(run2, {"event": "final-check", "ts": at(7.5), "report": str(rep3.resolve()), "report_sha": _sha(rep3),
                       "passed": True, "has_evidence": True, "unmentioned": ["dispositions.md"],
                       "files": {str((cwd2 / "result.md").resolve()): _sha(cwd2 / "result.md")}})
        ok, line = check(run2, cwd2)
        assert not ok and "終驗報告沒提到交付檔：dispositions.md" in line, line
        _append(run2, {"event": "final-check", "ts": at(7.6), "report": str(rep3.resolve()), "report_sha": _sha(rep3),
                       "passed": True, "has_evidence": True, "unmentioned": [],
                       "files": {str((cwd2 / "result.md").resolve()): _sha(cwd2 / "result.md")}})
        assert check(run2, cwd2)[0], check(run2, cwd2)[1]
    with tempfile.TemporaryDirectory() as d:
        # 12) 早派晚回：review 在終驗前派出、終驗之後才回來 → 終驗沒看過它，FAIL（只看派發時間會放過）
        run, cwd, _, _ = scene(Path(d), good + both("review", 6.6, [1]))
        ok, line = check(run, cwd)
        assert not ok and "終驗之後才完成 review" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 13) 補位要對得上題號：gemini 只在題2 失敗，補位宣稱題1 不能抵、宣稱題2 才算
        for claim, want in (([1], False), ([2], True)):
            sub = Path(d) / str(claim)
            run, cwd, _, _ = scene(sub, [("gemini", "review", "rate_limit", 4.95, 60, [2])], fc_h=None)
            fb = sub / "fb.md"
            fb.write_text("## 已讀證據\n- a.py:1\n- Verdict：**PROCEED**\n", encoding="utf-8")
            _append(run, {"event": "fallback", "ts": at(5.2), "kind": "review", "seat": "gemini", "file": str(fb),
                          "sha": _sha(fb), "questions": claim, "has_verdict": True, "has_evidence": True,
                          "verdict": "PROCEED"})
            _, cnt = _collect(cwd, _ts(at(0)), [r for r in _ledger(run) if r["event"] == "fallback"])
            assert (cnt["補位"] == 1) is want and (cnt["補位無效"] == 1) is not want, (claim, cnt)
    with tempfile.TemporaryDirectory() as d:
        # 14) 補位要登記在臂真的失敗之後：失敗的 ts 是臂開始時間（耗時 1 小時），跑完前就登記 → 無效
        run, cwd, _, _ = scene(Path(d), [("gemini", "review", "rate_limit", 4.9, 3600, [1])], fc_h=None)
        fb = Path(d) / "fb2.md"
        fb.write_text("## 已讀證據\n- a.py:1\n- Verdict：**PROCEED**\n", encoding="utf-8")
        _append(run, {"event": "fallback", "ts": at(5.0), "kind": "review", "seat": "gemini", "file": str(fb),
                      "sha": _sha(fb), "questions": [1], "has_verdict": True, "has_evidence": True,
                      "verdict": "PROCEED"})
        _, cnt = _collect(cwd, _ts(at(0)), [r for r in _ledger(run) if r["event"] == "fallback"])
        assert cnt["補位"] == 0 and cnt["補位無效"] == 1, cnt
    with tempfile.TemporaryDirectory() as d:
        # 15) 終驗報告自簽：只有「已讀證據」四個字、沒有標題行與「檔名:行號」→ 不認定讀過證據
        run, gd, rep = Path(d) / "run", Path(d) / "gold.json", Path(d) / "fc.md"
        gd.write_text("{}", encoding="utf-8")
        rep.write_text("終驗：PASS\n本報告不含已讀證據，我保證都讀完了\n", encoding="utf-8")
        with quiet, contextlib.redirect_stderr(io.StringIO()):
            assert main(["start", "--run", str(run), "--questions", "1"]) == 0
            assert main(["freeze", "--run", str(run), "--label", "題1", str(gd)]) == 0
            (run / "dispositions.md").write_text("- codex R1 M-1：採納\n", encoding="utf-8")
            assert main(["final-check", "--run", str(run), "--report", str(rep), "--final", str(gd)]) == 0
        assert not _ledger(run)[-1]["has_evidence"], "報告裡出現「已讀證據」四個字就算讀過證據"
        assert not evidence_ok("## 已讀證據\n- 我讀過全部檔案了\n"), "有標題行但沒有任何 檔名:行號 引用"
        assert evidence_ok("## 已讀證據\n- result.md:12\n")
    with tempfile.TemporaryDirectory() as d:
        # 16) --questions 是操作者自己填的：0 會把逐題檢查整個跳過 → 拒絕
        with quiet, contextlib.redirect_stderr(io.StringIO()):
            for bad_q in ("0", "-3", "100"):
                assert main(["start", "--run", str(Path(d) / f"r{bad_q.lstrip('-')}"), "--questions", bad_q]) == 2, bad_q
            assert main(["start", "--run", str(Path(d) / "rok"), "--questions", "4"]) == 0
    # 17) 證據判準要認得範本要求的寫法（誤擋自己人），又不能讓別段的引用借來過關
    assert evidence_ok("## 已讀證據（防偷懶）\n- scripts/council.py:162\n"), "範本標題帶後綴被誤擋"
    assert evidence_ok("已讀證據：scripts/council.py:162、skills/review/SKILL.md:14\n"), "drift 範本的行內式被誤擋"
    assert evidence_ok("**已讀證據**：以下是我讀過的\nscripts/council.py:162\n"), "粗體標題＋說明句被誤擋"
    assert not evidence_ok("## 已讀證據\n- 全部讀完了\n\n## 其他\n- scripts/council.py:162\n"), "別段的引用借來過關"
    assert not evidence_ok("以下說明已讀證據：\n- scripts/council.py:162\n"), "標題沒錨在行首＝句子裡提四個字也算"
    with tempfile.TemporaryDirectory() as d:
        # 18) 舊帳本（CLI 守門加入前開跑的）題數 0：逐題檢查全部真空過關 → 也要擋
        run = Path(d) / "run"
        run.mkdir()
        (run / "ledger.jsonl").write_text(
            json.dumps({"event": "start", "ts": at(0), "questions": 0}) + "\n", encoding="utf-8")
        ok, line = check(run, Path(d))
        assert not ok and "題數是 0" in line, line
    print("check_goal_ledger.py self-check OK")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if args and args[0] == "--self-check":
        return _self_check()
    ap = argparse.ArgumentParser(description="研究 goal 審查帳（三關）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("--run", type=Path, required=True)
    s.add_argument("--questions", type=int, required=True)
    f = sub.add_parser("freeze")
    f.add_argument("--run", type=Path, required=True)
    f.add_argument("--label", required=True, help="寫題號，例如 題2、題2 題3 或 題1–3")
    f.add_argument("files", type=Path, nargs="+", help="檔案或資料夾（遞迴展開）")
    b = sub.add_parser("fallback")
    b.add_argument("--run", type=Path, required=True)
    b.add_argument("--kind", choices=["muse", "review", "drift_hunt"], required=True)
    b.add_argument("--seat", required=True, choices=ARMS, help="被補位的臂")
    b.add_argument("--label", required=True, help="寫題號；drift_hunt 不分題可寫 題1")
    b.add_argument("file", type=Path)
    fc = sub.add_parser("final-check")
    fc.add_argument("--run", type=Path, required=True)
    fc.add_argument("--report", type=Path, required=True, help="全新子代理的終驗報告（要有『終驗：PASS／FAIL』行與已讀證據段）")
    fc.add_argument("--final", type=Path, nargs="+", required=True, help="交付檔（結果檔、本次新建或更新的卡；可給資料夾）")
    c = sub.add_parser("check")
    c.add_argument("--run", type=Path, required=True)
    c.add_argument("--cwd", type=Path, required=True)
    a = ap.parse_args(args)

    if a.cmd == "check":
        ok, line = check(a.run, a.cwd)
        print(line)
        return 0 if ok else 1
    try:
        old = [r for r in _ledger(a.run) if r["event"] == "start"]
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    if a.cmd == "start":
        if not 1 <= a.questions <= 99:  # 填 0 會把逐題的 muse/review 檢查整個跳過（實跑確認過）
            print(f"ERROR: --questions 要填 1–99 的整數（現在 {a.questions}）", file=sys.stderr)
            return 2
        if old:  # 壓縮或恢復後重跑不重設起點
            print(f"已有起點 {old[0]['ts']}（題數 {old[0]['questions']}），不重設")
            return 0
        _append(a.run, {"event": "start", "ts": _now(), "questions": a.questions})
        print("start 已記")
        return 0
    if not old:
        print("ERROR: 先跑 start（開工就要記起點，之前的審查才算得到）", file=sys.stderr)
        return 2
    if a.cmd == "final-check":
        disp, runr = (a.run / "dispositions.md").resolve(), a.run.resolve()
        if not disp.is_file() or not disp.read_text(encoding="utf-8", errors="replace").strip():
            print(f"ERROR: 先寫逐條回覆表 {disp}（每條 finding：來源、採納或否決、改在哪或理由）", file=sys.stderr)
            return 2
        files = [p.resolve() for p in _expand(a.final)]
        if not a.report.is_file() or not files or any(not p.is_file() for p in files):
            print(f"ERROR: 終驗報告或交付檔不存在：{a.report} {a.final}", file=sys.stderr)
            return 2
        if any(p == runr or runr in p.parents for p in files if p != disp):
            print(f"ERROR: 不要把 {runr} 底下的檔列成交付檔（帳本會一直變；逐條回覆表會自動列入）", file=sys.stderr)
            return 2
        files = [disp] + [p for p in dict.fromkeys(files) if p != disp]
        text = a.report.read_text(encoding="utf-8", errors="replace")
        rec = {"event": "final-check", "ts": _now(), "report": str(a.report.resolve()), "report_sha": _sha(a.report),
               "passed": _final_verdict(text), "has_evidence": evidence_ok(text),
               "unmentioned": [p.name for p in files if p.name not in text],
               "files": {str(p): _sha(p) for p in files}}
        _append(a.run, rec)
        print(f"final-check 已記：終驗={'PASS' if rec['passed'] else 'FAIL 或沒有單獨一行的終驗結論'} "
              f"已讀證據={rec['has_evidence']} 交付檔 {len(files)} 個（含逐條回覆表）"
              + (f"；報告沒提到：{'、'.join(rec['unmentioned'])}" if rec["unmentioned"] else ""))
        return 0
    if not _qnums(a.label):
        print("ERROR: --label 要寫題號，例如 題2", file=sys.stderr)
        return 2
    if a.cmd == "fallback":
        if not a.file.is_file():
            print(f"ERROR: 檔案不存在：{a.file}", file=sys.stderr)
            return 2
        text = a.file.read_text(encoding="utf-8", errors="replace")
        m = VERDICT_RE.search(text)
        rec = {"event": "fallback", "ts": _now(), "kind": KINDS[a.kind], "seat": a.seat, "file": str(a.file.resolve()),
               "sha": _sha(a.file), "questions": sorted(_qnums(a.label)), "has_verdict": bool(m),
               "verdict": m.group(1).upper() if m else None, "has_evidence": evidence_ok(text)}
        _append(a.run, rec)
        print(f"fallback {a.kind}（補 {a.seat}）已記；verdict={rec['verdict']} 已讀證據={rec['has_evidence']}")
        return 0
    paths = _expand(a.files)
    missing = [str(p) for p in paths if not p.is_file()]
    if missing or not paths:
        print(f"ERROR: 檔案不存在或資料夾是空的：{missing or a.files}", file=sys.stderr)
        return 2
    files = {str(p.resolve()): _sha(p) for p in paths}
    _append(a.run, {"event": "freeze", "ts": _now(), "label": a.label, "files": files})
    print(f"freeze {a.label} 已記 {len(files)} 檔")
    return 0


if __name__ == "__main__":
    sys.exit(main())
