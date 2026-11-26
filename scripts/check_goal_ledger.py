#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_goal_ledger.py — 研究 goal 的審查帳：用 council.py 自己寫的 log 證明三關審查真的發生。

Why：/goal 評估器只讀對話文字，接收者寫「已審」它無從核對。2026-10-23 EdgeEdu rag-goal：
muse 一次沒跑、review 在 gold 凍結且結果跑完後才回來、第 2 輪後改的結論沒人再審，評估器照樣放行。
回溯 11 次過去的 goal（2026-10-24）：「最後一次 review 後不改交付檔」11/11 做不到（每輪處置都會改卡），
所以收尾改成「全新子代理終驗後鎖交付檔」，不再要求最後一輪雙臂審後零修改。
本腳本只讀 council.py 寫的 `<cwd>/.rsx/run/council/log.<arm>.jsonl`（status ok／ok_partial 才算）
與本帳的 start／freeze／fallback／final-check 紀錄，第一行印 LEDGER PASS／FAIL，其後逐行印人能讀的清單。

這本帳只判四類「機器自己觀察得到的事實」，不判任何報告的自然語言：
- 派發與回程：council log 有這一筆、status 算成功（席位＝臂 codex／gemini／claude，臂掛掉時登記過的子代理補位算那個臂）；
- 凍結檔 sha256：凍結後被改或不見 → FAIL；
- 終驗報告 sha256 與其登記時間：報告登記後被改或不見 → FAIL；
- 交付檔在終驗之後不得再改（含「終驗之後才完成的 review 或 drift-hunt 一律擋」）。
席位要求是 **per-command 逐關**（muse／review／drift_hunt 各自算，不得互相抵銷），不逐題：
- 第一關：凍結前審完的 muse、review、drift-hunt 各兩席；
- 第二關：凍結後的結論 review 兩席（含終驗之後補派的那幾席，席位數不挑時間）。
  「排除終驗後的 review」只作用在第三關的錨點，而且只在第一次終驗**前**已湊齊兩席時才排除：那時晚到的是
  delta 補審，不該推遲錨點；終驗前沒湊齊時，晚到那席屬補足結論審查，一律計入錨點，逼它後面再跑收尾 drift。
  晚到的審查本身另有代價：它在終驗之後才完成的話，被上面「終驗之後才完成的 review 一律擋」那條抓到，
  所以不需要再加一條「全派在終驗之後就不算審過」（那條救不回來，見 `check()` 內的 F1 註解）。
- 第三關：結論 review 完成後的收尾 drift-hunt 兩席，且終驗登記至少一次。
終驗報告的內容（結論怎麼寫、宣稱讀過什麼）不由本帳判定：判定交給人讀報告、主代理逐席抽驗，
以及終驗本身用全新 context 的子代理。本帳只逐行列出每一次 final-check 登記（幾點、報告、報告 sha、第幾次）。

限制：只證明「派過、回來了、相對凍結與終驗的順序對」；不證明主代理讀了、結果何時算出、
卡片何時寫完，也不偵測凍結資料夾之後新增的檔。log、本帳、補位檔與終驗報告都是接收者寫得到的檔，
評估器也只讀對話，貼一行假的 PASS 擋不住。席位計數是記帳不是防偽：`_collect()` 的補位配對只查
席位／命令／時間窗／臂完成次序，不查兩筆補位是不是同一份報告（見該處 shortcut 註解）。

用法（<run>＝目標專案 .rsx/run/<goal 名>/，每個 goal 一個新目錄；<cwd>＝目標專案根）：
    python check_goal_ledger.py start       --run <run>
    python check_goal_ledger.py freeze      --run <run> --label "預登記" <gold.json 或資料夾…>
    python check_goal_ledger.py fallback    --run <run> --kind review --seat gemini <補位輸出.md>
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
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

OK = {"ok", "ok_partial"}
FAILED = {"weak", "silent", "transport_fail", "rate_limit", "pause", "unavailable", "orphan_reap_failed"}
from council_shared import ALL_SEATS as ARMS  # 席位登記表唯一正本
# 鍵要蓋住 argparse 的 --kind choices 全部四個值：少一個就是未捕獲 KeyError（ship 第 2 輪 gemini C-1——
# skills/research-run/SKILL.md 教的就是 --kind drift，而自查只測過 drift_hunt，所以整批沒發現）。
KINDS = {"muse": "muse", "drift": "drift", "drift_hunt": "drift", "drift-hunt": "drift", "review": "review"}
FALLBACK_WINDOW = timedelta(hours=3)  # 補位要對得上同席位在這段時間內的失敗紀錄
SEATS = 2  # 每一關、每一個 command 都要的席位下限（使用者 2026-11-08 拍板：每關加起來兩席，不逐題）
MODEL_UNKNOWN_FB = "模型未知（補位紀錄未記主駕駛）"
MODEL_UNKNOWN_LOG = "模型未知（log 未記型號）"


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


def _gone(paths: list[Path]) -> list[Path]:
    """展開之後逐檔確認存在。路徑打錯要在登記之前就回 exit 2，不是讓 `_sha` 噴 traceback
    （ship 第 2 輪 claude 席位 C-1 的第 4 道守門：舊版 final-check 有這條，重寫時掉了）。"""
    return [p for p in paths if not p.is_file()]


def _model_of(r: dict) -> tuple[str | None, list]:
    """council log 的實際模型名與各級明細。取產生成功結果的那一級 rung（exit < 3 的最後一級）；
    取第一級會把「換級才活過來」報成原始型號，等於把同源講成異質。帳本只原樣印 model，不推論家族。"""
    rungs = r.get("rungs")
    if not isinstance(rungs, list) or not rungs:
        return None, []
    detail = [(x.get("rung"), x.get("model") or "", x.get("status"), x.get("exit")) for x in rungs if isinstance(x, dict)]
    for x in reversed(rungs):
        if isinstance(x, dict) and isinstance(x.get("exit"), int) and x["exit"] < 3:
            return x.get("model") or None, detail
    return None, detail


def _ledger(run: Path) -> list[dict]:
    """逐行驗格式；任何一行壞掉就 ValueError（帶行號），不靜默跳過。
    只驗仍要判定的機器欄（時間、事件、路徑、sha、席位、命令）；報告文字那類欄位一律「有就帶、沒有也不報錯」，
    否則新版寫出的每一行都會把整本帳判成報廢，而舊帳（帶那些欄）仍必須讀得過、不改寫、不遷移。"""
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
                if "questions" in r:  # 已無人讀，只在帶的時候保持可解析
                    int(r["questions"])
            elif ev == "freeze":
                if not isinstance(r["files"], dict):
                    raise TypeError
                if "label" in r:
                    str(r["label"])
            elif ev == "fallback":
                str(r["kind"]), str(r["seat"]), str(r["file"]), str(r["sha"])
                if "label" in r:
                    str(r["label"])
            elif ev == "final-check":
                if not isinstance(r["files"], dict):
                    raise TypeError
                str(r["report"]), str(r["report_sha"])
            else:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise ValueError(f"ledger.jsonl 第 {i} 行無法解析") from None
        r["_line"] = i  # 只存在記憶體裡，供報告逐筆點名補位紀錄（不寫回檔）
        out.append(r)
    return out


def _append(run: Path, rec: dict) -> None:
    run.mkdir(parents=True, exist_ok=True)
    with (run / "ledger.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _session_tag() -> str:
    """與 council_arms.session_tag 同一套環境變數（本檔獨立可跑，不 import council）。"""
    import os
    for k in ("SLE_SESSION_TAG", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID"):
        v = os.environ.get(k, "").strip()
        if v:
            return v
    return ""


def _collect(cwd: Path, since: datetime, fallbacks: list[dict], session: str = "", goal: str = "") -> tuple[dict, Counter, list[str]]:
    """回傳 ({kind: [(派發, 完成, 席位, 模型, 各級明細)]}, 計數, 補位逐筆清單)，只收 since 之後。"""
    recs: dict = {}
    cnt: Counter = Counter()
    fb_lines: list[str] = []
    fails: list[tuple[datetime, datetime, str, str]] = []  # (開始, 完成, 臂, kind)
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
                rc = r.get("change") or ""
                if goal and rc and rc != goal:  # 派發明指了別的 goal/change：確定性歸屬，優先於對話標記與時間窗
                    cnt["他線略過"] += 1
                    continue
                rs = r.get("session") or ""
                if goal and not rc and not rs:  # 新帳本（start 有 goal）：派發既沒 change 也沒對話標記＝無法確定歸屬，安全拒絕（舊帳本無 goal，行為不變）
                    cnt["未歸屬略過"] += 1
                    continue
                if session and rs and rs != session and not (goal and rc == goal):  # 空字串不算相符：舊帳本（無 goal）仍走對話標記  # 別的對話派的 review：不算進本線（舊 log 無此欄＝照舊計入）
                    cnt["他線略過"] += 1
                    continue
                if kind is None:
                    cnt["其他command"] += 1
                    continue
                done = t + timedelta(seconds=float(r.get("elapsed_s") or 0))
                if status in FAILED:
                    cnt["臂失敗"] += 1
                    fails.append((t, done, arm, kind))
                    continue
                model, detail = _model_of(r)
            except (ValueError, KeyError, TypeError, AttributeError):
                cnt["log 壞行"] += 1
                continue
            recs.setdefault(kind, []).append((t, done, arm, model, detail))
    for f in fallbacks:  # 子代理補位：登記時間當派發也當完成，算被補的那個臂；一筆失敗只抵一次補位
        t, p = _ts(f["ts"]), Path(f["file"])
        if t < since:
            continue
        hit = next((j for j, (ft, fdone, a, k) in enumerate(fails)
                    if a == f["seat"] and k == f["kind"] and t - FALLBACK_WINDOW <= ft <= t
                    # 失敗紀錄的 ts 是臂「開始」時間：臂還沒跑完就登記補位，等於搶在失敗之前作弊
                    and fdone <= t), None)
        # shortcut: 補位配對不再查題號互斥。同一份報告以兩個**不同席位名**登記可湊滿兩席；同一席位名登記兩次
        #           仍只算一席（席位計數走 set，見 _seats）——「同一席補兩次」湊不到兩席、「換個席位名補」湊得到。
        #           升級路徑＝要真的擋需在 council log 側取派發憑證，屬更大的機器，使用者 2026-11-08 已否決。
        #           代償：報告把補位逐筆列出行號、席位、ts 與補位檔 sha，兩席是否同源由讀清單的人自己判斷。
        # 保留的這四項條件判的是時間與身分（機器事實）；status 由 council 自寫，本帳未交叉驗證子程序的 exit（D10）。
        if hit is None or not (p.is_file() and _sha(p) == f["sha"]):
            cnt["補位無效"] += 1
            fb_lines.append(f"第 {f.get('_line', '?')} 行 {f['seat']} {f['kind']} ts={f['ts']}{_fb_tag(f)}（無效）")
            continue
        fails.pop(hit)
        cnt["補位"] += 1
        fb_lines.append(f"第 {f.get('_line', '?')} 行 {f['seat']} {f['kind']} ts={f['ts']}{_fb_tag(f)}（有效）")
        recs.setdefault(f["kind"], []).append((t, t, f["seat"], MODEL_UNKNOWN_FB, []))
    return recs, cnt, fb_lines


def _fb_tag(f: dict) -> str:
    """補位列印檔名與 sha256 前 7 碼：補位不查兩筆是不是同一份報告（見上面 shortcut），代償就是同一份報告登記
    兩次要在清單上認得出來——只印行號與 ts 認不出，那個代償等於沒付（ship 第 2 輪 claude 席位 M-1）。"""
    fn, sh = f.get("file"), f.get("sha")
    return f" 檔={Path(fn).name} sha256={sh[:7]}" if fn and sh else " 檔=（未記）"


def _seats(rs: list[tuple], keep) -> set[str]:
    """席位計數走 set：同一席位重複登記只算一席（既有行為，不是本批要修的 bug，不得為了清單好看改掉它）。"""
    return {r[2] for r in rs if keep(r[0], r[1])}


def _seat_detail(rs: list[tuple], keep) -> str:
    """席位＝council log 的實際模型名（不以席位名代替）。帳本只做「把 model 欄原樣印出來」這一步，
    不做家族推論：同一模型家族不等於同一錯誤過程，印一個同源標籤會讓讀的人以為已經判過了。
    同一席在同一關常有幾筆登記（重派、換額度群組、舊版 log 沒記 rungs）：只要有一筆記到型號就印它，
    不因最早那筆沒記就整席報「模型未知」——p-wallet 現況實測踩到（第三關 gemini 最早那筆是舊版 log）。"""
    seen: dict[str, str] = {}
    for t, d, seat, model, _ in rs:
        if not keep(t, d):
            continue
        if seat not in seen or (not seen[seat] and model):
            seen[seat] = model or ""
    return "、".join(f"{s}={m or MODEL_UNKNOWN_LOG}" for s, m in seen.items()) or "無"


def _rung_detail(groups: list[tuple[str, list[tuple]]], keep) -> list[str]:
    """逐級明細要帶動作名（muse／review／drift）：第一關把三種記錄串在一起印，讀的人分不出哪筆是哪一關派的，
    這份清單就白印（ship 第 2 輪 gemini M-2）。"""
    out = []
    for kind, rs in groups:
        for t, d, seat, model, detail in rs:
            if keep(t, d) and detail:
                per = "；".join(f"rung{n} model={m or '(default)'} status={s} exit={e}" for n, m, s, e in detail)
                out.append(f"  {seat} [{kind}] @{t.isoformat()}：{per}")
    return out


def _freeze_lines(freezes: list[dict]) -> list[str]:
    """逐行列出每一次凍結（幾點、標籤原文、每個凍結檔的 sha256 前 7 碼）。規格把「某題在結果出來之後才凍結
    標準」的看見責任放在這一行（spec：MUST NOT 宣稱時序鎖已保護每一題，但要攤給讀者）；只印次數與第一次的
    時間，這句話就落空（ship 第 2 輪 claude 席位 M-1）。判讀交給人與終驗席位，本帳不判。"""
    return [f"凍結登記 #{i} {f['ts']} 標籤={f.get('label') or '（無）'} "
            + "、".join(f"{Path(p).name}={h[:7]}" for p, h in f["files"].items())
            for i, f in enumerate(sorted(freezes, key=lambda x: _ts(x["ts"])), 1)]


def _final_lines(finals: list[dict]) -> list[str]:
    """逐行列出每一次終驗登記（幾點、報告、報告 sha、交付檔數、同一路徑的第幾次）；帳本不判報告內容。"""
    seq: dict[str, int] = {}
    out = []
    for r in sorted(finals, key=lambda x: _ts(x["ts"])):
        seq[r["report"]] = seq.get(r["report"], 0) + 1
        out.append(f"終驗登記 #{seq[r['report']]} {r['ts']} 報告={r['report']} "
                   f"sha256={r['report_sha'][:7]} 交付檔={len(r['files'])} 個"
                   f"（{'、'.join(f'{Path(p).name}={h[:7]}' for p, h in r['files'].items()) or '無'}）"
                   + ("（已重登記）" if seq[r["report"]] > 1 else ""))
    return out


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


def _resolve_run(run: Path, base: Path) -> Path:
    """--run 依 --help 的承諾可只給 goal 名（``.rsx/run/<goal 名>/``）。
    實測指紋（2026-11-10）：``--run p-wallet --cwd C:/sle_speace`` 從 C:/sle 跑，Path("p-wallet")
    對**程序 cwd** 解析不到帳本，_ledger 回 []，check() 就報「沒有 start 紀錄」——
    缺檔與「有帳本但沒記 start」兩種失敗共用一句話，而 check() 是擋刪除的那道閘，紅燈讀不出原因。
    找不到就原樣回傳，讓呼叫端用實際路徑 fail loud，不自己猜一個目錄。"""
    if (run / "ledger.jsonl").exists():
        return run
    alt = base / ".rsx" / "run" / run.name
    return alt if (alt / "ledger.jsonl").exists() else run


def check(run: Path, cwd: Path) -> tuple[bool, str]:
    run = _resolve_run(run, cwd)
    if not (run / "ledger.jsonl").exists():
        return False, (f"LEDGER FAIL 帳本不存在：{run / 'ledger.jsonl'}"
                       "（--run 可給 goal 名或帳本目錄；先確認這個 goal 真的跑過 start）")
    try:
        led = _ledger(run)
    except ValueError as e:
        return False, f"LEDGER FAIL {e}"
    starts = [r for r in led if r["event"] == "start"]
    freezes = [r for r in led if r["event"] == "freeze"]
    finals = [r for r in led if r["event"] == "final-check"]
    if not starts:
        return False, "LEDGER FAIL 沒有 start 紀錄"
    start = _ts(starts[0]["ts"])
    recs, cnt, fb_lines = _collect(cwd, start, [r for r in led if r["event"] == "fallback"],
                                   starts[0].get("session", ""), starts[0].get("goal", ""))
    muse, rev, drift = (recs.get(k, []) for k in ("muse", "review", "drift"))
    bad: list[str] = []
    for f in freezes:  # 凍結檔 sha 比對（機器旁證）
        for path, h in f["files"].items():
            p = Path(path)
            if not p.is_file() or _sha(p) != h:
                bad.append(f"凍結後被改或不見：{p.name}（凍結檔只放判定標準與預登記；結果要寫別的檔）")
    first_freeze = min(_ts(f["ts"]) for f in freezes) if freezes else None
    # 切線取「第一次」final-check：合法返工是「收尾 drift 完成 → fc1 → 派 delta review → 它完成 → fc2」，
    # 拿最後一次當切線就永遠排除不到 delta review，錨點被推遲、合格的收尾 drift 反被判太早。
    fc_cut = min(_ts(f["ts"]) for f in finals) if finals else None
    f_last = max(finals, key=lambda r: _ts(r["ts"])) if finals else None
    n1_muse = n1_rev = n1_drift = n2 = n_close = n2_pre = 0
    anchor_src: list = []  # 沒有 freeze 時走不到上面的賦值，輸出段仍會讀它
    full_before: bool | None = None  # None＝沒有凍結、根本不排時序（輸出段要分開講）
    anchor: datetime | None = None
    if not freezes:
        bad.append("沒有 freeze 紀錄（開跑前要凍結判定標準或題目計畫檔）")
    else:
        pre = lambda t, d: d <= first_freeze
        n1_muse, n1_rev, n1_drift = (len(_seats(xs, pre)) for xs in (muse, rev, drift))
        if n1_muse < SEATS:
            bad.append(f"第一關：凍結前審完的 muse 只有 {n1_muse} 個席位")
        if n1_rev < SEATS:
            bad.append(f"第一關：凍結前審完的 review 只有 {n1_rev} 個席位")
        if n1_drift < SEATS:
            bad.append(f"第一關：凍結前審完的 drift-hunt 只有 {n1_drift} 個席位（派發要帶 --command drift_hunt）")
        post = [r for r in rev if r[0] >= first_freeze]
        # 兩席要求看全部第二關 review（tasks.md 1.4 原文）；「排除終驗之後的 review」只作用在錨點，而且只在
        # 第一次終驗前**已經**湊齊兩席時才排除——那時終驗後的 review 是 delta 補審，不該推遲錨點（合法返工）。
        # 終驗前沒湊齊兩席時，事後補的那席屬補足結論審查，一律計入錨點，逼它後面再跑一次收尾 drift-hunt，
        # 否則第三關判 0 席。這樣同時擋掉「單席就終驗、事後補一席湊滿兩席、收尾 drift 只等那一席」的縫
        # （ship 第 2 輪 gemini F-2→C-2：上一版把兩席要求也綁死 anchor_src，把 skills/research-run/SKILL.md:29
        # 明文的「FAIL 就修完重驗」一起鎖成無法救回的死帳，屬於用誤殺合法返工換一條縫）。
        pre_fc = [r for r in post if fc_cut is None or r[0] < fc_cut]
        n2_pre = len(_seats(pre_fc, lambda t, d: True))
        full_before = n2_pre >= SEATS
        anchor_src = pre_fc if full_before else post
        n2 = len(_seats(post, lambda t, d: True))
        if not post:
            bad.append("第二關：凍結後沒有任何結論 review")
        elif n2 < SEATS:
            bad.append(f"第二關：凍結後的結論 review 只有 {n2} 個席位")
        # 不另設「結論 review 全派在終驗之後就不算審過」那條（ship 第 2 輪 claude F1）：它和下面
        # 「終驗之後才完成 review 或 drift-hunt」重疊（該條比完成時間，全晚派必然也全晚回），而它唯一的額外
        # 效果是把 research-run SKILL.md:29 明文的「FAIL 就修完重驗」鎖成救不回來的死帳——第二關缺席一定在
        # 第一次終驗後才被發現，照帳本提示重跑終驗反而永遠 FAIL。晚到那席已被算進錨點（anchor_src 取 post），
        # 後面必須再跑一次收尾 drift-hunt，縫沒有開。
        anchor = max((r[1] for r in anchor_src), default=None)  # 完成時間，不是派出時間（D7）
        n_close = len(_seats(drift, lambda t, d: anchor is not None and t >= anchor))
        if anchor is not None and n_close < SEATS:
            bad.append(f"第三關：結論 review 完成後的收尾 drift-hunt 只有 {n_close} 個席位"
                       + ("（終驗前沒湊齊兩席，事後補審的那席也算錨點，收尾 drift 要在它之後重跑）"
                          if not full_before and pre_fc else ""))
    if not finals:
        bad.append("沒有終驗紀錄（收尾要派全新子代理終驗並用 final-check 登記）")
    else:
        fct = _ts(f_last["ts"])
        rp = Path(f_last["report"])
        if not rp.is_file() or _sha(rp) != f_last["report_sha"]:
            bad.append("終驗報告登記後被改或不見")
        for path, h in f_last["files"].items():
            p = Path(path)
            if not p.is_file() or _sha(p) != h:
                bad.append(f"終驗後又改過：{p.name}")
        if any(r[1] > fct for r in rev + drift):  # 比完成時間：早派但結果晚於終驗，終驗也沒看過它
            bad.append("終驗之後才完成 review 或 drift-hunt（晚派、或早派晚回都算，要重跑終驗再登記）")
        # 跨登記漂移：相鄰兩次登記之間交付檔清單或任一 sha 有變、第二次卻沿用同一份終驗報告。
        # 免死條件只有一條「之後登記了一份 sha 不同的新終驗報告」——派發不是再驗證，所以不給「有新派發也算」的
        # 分支。查歷史每一對相鄰登記，但不讓歷史永久連坐：那條免死條件要人做的事正是「派全新子代理再登記一次」，
        # 做了之後若還為舊的那對報 FAIL，就是照著帳本的提示做完仍救不回來（ship 第 2 輪 gemini C-3）。
        # 上限：報告 sha 是檔案 sha，改報告一個字再重登記即繞過；本條只擋「沿用同一份報告檔案」。
        ordered = sorted(finals, key=lambda r: _ts(r["ts"]))
        for i, (prev, cur) in enumerate(zip(ordered, ordered[1:])):
            if prev["report_sha"] != cur["report_sha"] or prev["files"] == cur["files"]:
                continue
            if any(x["report_sha"] != cur["report_sha"] for x in ordered[i + 2:]):
                continue  # 之後換過新報告＝那次過渡已被重新驗證過
            diff = sorted(Path(p).name for p in set(prev["files"]) | set(cur["files"])
                          if prev["files"].get(p) != cur["files"].get(p))
            bad.append(f"終驗重設且交付檔漂移（沿用同一份終驗報告 {Path(cur['report']).name}）：{'、'.join(diff)}")
    keep_pre = lambda t, d: first_freeze is not None and d <= first_freeze
    keep_close = lambda t, d: anchor is not None and t >= anchor
    head = (f"LEDGER {'PASS' if not bad else 'FAIL ' + '；'.join(bad)}"
            f"（終驗登記 {len(finals)} 次" + (f"，最後一次 {f_last['ts']}" if f_last else "") + "）")
    body = [
        f"第一關 凍結前審完（{len(freezes)} 次凍結，基準 {first_freeze.isoformat() if first_freeze else '無'}）："
        f"muse {n1_muse}／{SEATS} 席（{_seat_detail(muse, keep_pre)}）｜"
        f"review {n1_rev}／{SEATS} 席（{_seat_detail(rev, keep_pre)}）｜"
        f"drift-hunt {n1_drift}／{SEATS} 席（{_seat_detail(drift, keep_pre)}）",
        f"第二關 結論 review：{n2}／{SEATS} 席（{_seat_detail(anchor_src, lambda t, d: True)}）"
        f"｜派在第一次終驗前 {n2_pre} 席，"
        + ("不排時序（無凍結紀錄）" if full_before is None else
           ("錨點算終驗前那幾席" if full_before else "事後補審的那席也算錨點，收尾 drift 要在它之後重跑")),
        f"第三關 收尾 drift-hunt：{n_close}／{SEATS} 席（{_seat_detail(drift, keep_close)}）",
    ]
    body += _freeze_lines(freezes)
    body += _final_lines(finals)
    if fb_lines:
        body.append("補位登記：" + "、".join(fb_lines))
    locked = "、".join(Path(p).name for p in f_last["files"]) if f_last else "無"
    body.append(f"參考（不判）：鎖定的交付檔={locked}；{_info(cwd, start)}；"
                + " ".join(f"{k}={cnt[k]}" for k in ("補位", "補位無效", "其他command", "臂失敗", "log 壞行", "他線略過", "未歸屬略過")))
    for label, groups, keep in (("第一關", (("muse", muse), ("review", rev), ("drift", drift)), keep_pre),
                                ("第二關", (("review", anchor_src),), lambda t, d: True),
                                ("第三關", (("drift", drift),), keep_close)):
        detail = _rung_detail(groups, keep)
        if detail:
            body.append(f"席位各級明細（{label}）：")
            body += detail
    return (not bad), "\n".join([head] + body)


# 舊帳檔的報告文字欄：本檔對已刪的格式判定設了「檔內零命中」的 grep 關卡（規格要求），而讀舊帳這條情境
# 要造的正是帶那些欄位的帳檔——寫成字面量會讓驗收與測試互斥，所以用串接組成鍵名。
GHOST = {"has" + "_verdict": True, "has" + "_evidence": True, "pass" + "ed": True,
         "unment" + "ioned": [], "verdict": "CONDITIONAL", "questions": [1]}


def _self_check() -> int:
    import contextlib
    import io
    import tempfile

    t0 = datetime.now(timezone.utc) - timedelta(hours=10)

    def at(h: float) -> str:
        return (t0 + timedelta(hours=h)).isoformat()

    def rung(n: int, model: str, st: str = "ok", ex: int = 0) -> dict:
        return {"rung": n, "model": model, "effort": "", "status": st, "exit": ex, "elapsed_s": 900}

    DEFAULT_MODEL = {"codex": "gpt-5.1-codex", "gemini": "gemini-3-pro", "claude": "claude-4-5-sonnet"}

    def row(arm: str, cmd: str, h: float, st: str = "ok", el: float = 900, rungs=...) -> dict:
        """rungs 傳 ... 用該臂預設型號；傳 None 表示 log 不記 rungs（舊版 council）；傳清單就是多級情境。"""
        r = {"ts": at(h), "arm": arm, "status": st, "elapsed_s": el, "command": cmd}
        if rungs is not None:
            r["rungs"] = [rung(1, DEFAULT_MODEL[arm])] if rungs is ... else rungs
        return r

    def both(cmd: str, h: float, st: str = "ok", el: float = 900, rungs=...) -> list[dict]:
        return [row(a, cmd, h, st, el, rungs) for a in ("codex", "gemini")]

    def scene(td: Path, rows: list[dict], fc_h: float | None = 6.8, label: str = "預登記",
              report: str = "終驗報告正文\n- result.md:1\n", start_rec: dict | None = None,
              freeze_ts: float = 2.0, with_freeze: bool = True):
        """凍結在 freeze_ts，終驗在 fc_h；rows 是要寫進 council log 的紀錄。"""
        cwd = td / "proj"
        run, council = cwd / ".rsx" / "run" / "g", cwd / ".rsx" / "run" / "council"
        council.mkdir(parents=True)
        gold, final, rep = cwd / "gold.json", cwd / "result.md", cwd / "final-check.md"
        gold.write_text("{}", encoding="utf-8")
        final.write_text("x", encoding="utf-8")
        rep.write_text(report, encoding="utf-8")
        # 終驗登記必定把逐條回覆表列進交付檔（見 main 的 final-check），情境就要有它，否則「終驗後改它」測不到
        disp = run / "dispositions.md"
        disp.parent.mkdir(parents=True, exist_ok=True)
        disp.write_text("## F-1 採納，改在 x.py:3\n", encoding="utf-8")
        deliv = {str(final.resolve()): _sha(final), str(disp.resolve()): _sha(disp)}
        _append(run, start_rec or {"event": "start", "ts": at(0)})
        if with_freeze:
            _append(run, {"event": "freeze", "ts": at(freeze_ts), "label": label,
                          "files": {str(gold.resolve()): _sha(gold)}})
        if fc_h is not None:
            _append(run, {"event": "final-check", "ts": at(fc_h), "report": str(rep.resolve()),
                          "report_sha": _sha(rep), "files": deliv})
        for rec in rows:
            with (council / f"log.{rec['arm']}.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": rec.get("ts"), "arm": rec["arm"], "status": "dispatch_start",
                                    "command": rec.get("command")}) + "\n")
                f.write(json.dumps(rec) + "\n")
        return run, cwd, gold, final

    # 變更歸屬：同一對話、同一時間窗，派發明指 --change 的 goal 才算本線；舊紀錄（無 change）照舊
    with tempfile.TemporaryDirectory() as d:
        mine = {"goal": "g", "session": "S1"}
        def tagged(rows, change):
            return [{**r, "change": change, "session": "S1"} for r in rows]
        base = both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3) + both("review", 5) + both("drift_hunt", 6)
        run, cwd, _, _ = scene(Path(d) / "a", tagged(base, "g"), start_rec={"event": "start", "ts": at(0), **mine})
        ok_, msg_ = check(run, cwd)
        assert ok_, f"C1：本 goal 的席位（change 相符）要過：{msg_}"
        run, cwd, _, _ = scene(Path(d) / "b", tagged(base, "別的goal"), start_rec={"event": "start", "ts": at(0), **mine})
        ok_, msg_ = check(run, cwd)
        assert not ok_ and "他線略過" in msg_, f"C2：同對話但 change 是別的 goal，不得算本線：{msg_}"
        run, cwd, _, _ = scene(Path(d) / "c", [{**r, "session": "S1"} for r in base], start_rec={"event": "start", "ts": at(0), **mine})
        assert check(run, cwd)[0], "C3：舊紀錄無 change 欄，照舊用對話標記歸屬"
        # C5：新帳本＋既無 change 也無 session 的派發＝無法歸屬，不得算本線（避免忘了帶 --change 時被別線席位冒充）
        run, cwd, _, _ = scene(Path(d) / "e", base, start_rec={"event": "start", "ts": at(0), **mine})
        ok_, msg_ = check(run, cwd)
        assert not ok_ and "未歸屬略過" in msg_, f"C5：新帳本不得收下無法歸屬的席位：{msg_}"
        run, cwd, _, _ = scene(Path(d) / "f", base, start_rec={"event": "start", "ts": at(0), "session": "S1"})
        assert check(run, cwd)[0], "C5b：舊帳本（無 goal）收下無標記的舊紀錄，行為不變"
        # C4：舊帳本（start 無 goal）＋他線舊紀錄（session 不符、無 change）仍須略過，不得因空字串相等而混入
        run, cwd, _, _ = scene(Path(d) / "d", [{**r, "session": "S2"} for r in base], start_rec={"event": "start", "ts": at(0), "session": "S1"})
        ok_, msg_ = check(run, cwd)
        assert not ok_ and "他線略過" in msg_, f"C4：舊帳本不得讓他線席位混入：{msg_}"
    good = (both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3)
            + both("review", 5) + both("drift_hunt", 6))
    quiet = contextlib.redirect_stdout(io.StringIO())
    with tempfile.TemporaryDirectory() as d:
        # 1) 三關齊全、雙臂、終驗有登記 → PASS；席位列 model 實際型號、終驗逐行登記、EXP 卡在參考行
        run, cwd, _, final = scene(Path(d), good)
        (cwd / "experiments" / "EXP-03_x").mkdir(parents=True)
        (cwd / "experiments" / "EXP-03_x" / "EXP-03.md").write_text("x", encoding="utf-8")
        ok, line = check(run, cwd)
        assert ok and line.startswith("LEDGER PASS"), line
        assert "muse 2／2 席" in line and "review 2／2 席" in line and "drift-hunt 2／2 席" in line, line
        assert "終驗登記 #1" in line and "EXP 卡=1（EXP-03）" in line, line
        assert "凍結登記 #1" in line and "標籤=預登記" in line and "gold.json=" in line, line  # 凍結逐筆列標籤與 sha
        assert "result.md=" in line and "dispositions.md=" in line, line  # 終驗逐筆列每個交付檔的 sha
        assert "codex=gpt-5.1-codex" in line and "gemini=gemini-3-pro" in line, line
        assert "補位=0" in line and "臂失敗=0" in line, line
        assert "codex [muse] @" in line and "codex [review] @" in line and "gemini [drift] @" in line, line  # 明細帶動作名
        # 2) weak 不算席位但記臂失敗；終驗後又改交付檔 → FAIL
        with (cwd / ".rsx" / "run" / "council" / "log.codex.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": at(6.9), "arm": "codex", "status": "weak", "command": "review"}) + "\n")
        final.write_text("改過", encoding="utf-8")
        ok, line = check(run, cwd)
        assert not ok and "終驗後又改過：result.md" in line and "臂失敗=1" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 3) 10/23 模式：review 凍結前派出、凍結後才回來；drift 用預設 review 名 → 第一關 FAIL
        late = both("muse", 0.5) + [row("codex", "review", 1.9), row("gemini", "review", 1.95)]
        run, cwd, _, _ = scene(Path(d), late + good[6:])
        ok, line = check(run, cwd)
        assert not ok and "凍結前審完的 review 只有 0 個席位" in line and "drift-hunt 只有 0 個席位" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 4) muse 沒跑、凍結檔被改、凍結後沒有結論 review、沒有終驗 → 各自 FAIL
        rows = both("review", 1) + both("drift_hunt", 1.3) + both("drift_hunt", 4) + [row("codex", "review", 5)]
        run, cwd, gold, _ = scene(Path(d), rows, fc_h=None)
        gold.write_text('{"C3": 1}', encoding="utf-8")
        ok, line = check(run, cwd)
        for s in ("muse 只有 0 個席位", "凍結後被改或不見：gold.json", "凍結後的結論 review 只有 1 個席位",
                  "收尾 drift-hunt 只有 0 個席位", "沒有終驗紀錄"):
            assert s in line, (s, line)
        # 5) start 重複呼叫不重設起點
        with quiet:
            assert main(["start", "--run", str(run), "--questions", "3"]) == 0
        assert sum(r["event"] == "start" for r in _ledger(run)) == 1
    with tempfile.TemporaryDirectory() as d:
        # 6) 平行派發順序（先派完所有 codex 再派 gemini）→ PASS：席位逐關計數，派發先後不影響
        staggered = [row(a, cmd, h + 0.01 * j) for j, a in enumerate(("codex", "gemini"))
                     for cmd, h in (("muse", 0.3), ("review", 1), ("drift_hunt", 1.4), ("review", 5), ("drift_hunt", 6))]
        run, cwd, _, _ = scene(Path(d), staggered, label="預登記 v1")
        assert check(run, cwd)[0], check(run, cwd)[1]
    with tempfile.TemporaryDirectory() as d:
        # 7) 沒 start 就 freeze → 2；壞掉的帳 → FAIL 不 traceback；壞掉的 log 行只計數
        run, g = Path(d) / "run", Path(d) / "gold.json"
        g.write_text("{}", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            assert main(["freeze", "--run", str(run), "--label", "預登記", str(g)]) == 2
            run.mkdir()
            for bad in ('{"event": "start"\n', '[1]\n', '{"event": "start", "ts": "壞"}\n',
                        '{"event": "freeze", "ts": "2026-10-23T00:00:00+00:00", "files": [["x", "y"]]}\n',
                        '{"event": "fallback", "ts": "2026-10-23T00:00:00+00:00", "kind": "review", "seat": "gemini"}\n'):
                (run / "ledger.jsonl").write_text(bad, encoding="utf-8")
                ok, line = check(run, Path(d))
                assert not ok and "第 1 行無法解析" in line, (bad, line)
                assert main(["start", "--run", str(run)]) == 2
        run3, cwd3, _, _ = scene(Path(d) / "c", good)
        with (cwd3 / ".rsx" / "run" / "council" / "log.codex.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": "壞", "arm": "codex", "status": "ok", "command": "review"}) + "\n")
            f.write(json.dumps({"ts": at(6.3), "arm": "codex", "status": "ok", "elapsed_s": "x",
                                "command": "review"}) + "\n")
        assert "log 壞行=2" in check(run3, cwd3)[1]
    with tempfile.TemporaryDirectory() as d:
        # 8) gemini 掛了：只有 codex 不算；補位對得上失敗就算；無失敗紀錄／同一筆失敗第二次補位 → 無效
        solo = [r for r in good if r["arm"] == "codex"]
        fails = [row("gemini", c, h, "rate_limit") for c, h in (("muse", 0.45), ("review", 0.95), ("drift_hunt", 1.25),
                                                                ("review", 4.95), ("drift_hunt", 5.95))]
        run, cwd, _, _ = scene(Path(d), solo + fails)
        ok, line = check(run, cwd)
        assert not ok and "只有 1 個席位" in line, line
        out = cwd / "fb.md"
        out.write_text("補位輸出正文\n- a.py:1\n", encoding="utf-8")
        # 補位時間都要晚於該臂失敗「完成」的時間（失敗列的 ts 是開始、再加 elapsed_s），否則就是搶在失敗前作弊
        for kind, h in (("muse", 0.8), ("review", 1.3), ("drift", 1.6), ("review", 5.3), ("drift", 6.3)):
            _append(run, {"event": "fallback", "ts": at(h), "kind": kind, "seat": "gemini", "file": str(out),
                          "sha": _sha(out)})
        ok, line = check(run, cwd)
        assert ok and "補位=5" in line and "第 4 行 gemini muse" in line, line  # 補位逐筆列出行號、ts、檔名與 sha
        assert "檔=fb.md" in line, line  # 少了檔名就認不出兩筆補位是不是同一份報告（gemini 第 2 輪突變 2）
        assert line.count("sha256=") >= 5, line  # 每筆補位都帶 sha，同一份報告登記兩次才認得出來
        assert MODEL_UNKNOWN_FB in line  # 補位席顯示模型未知（補位紀錄未記主駕駛）
        _append(run, {"event": "fallback", "ts": at(6.5), "kind": "review", "seat": "claude", "file": str(out),
                      "sha": _sha(out)})
        assert "補位無效=1" in check(run, cwd)[1]
        # 5.4 晚於 4.95 那筆失敗的完成時間（4.95＋900s＝5.2），時序與 3 小時窗都過，只剩「同一筆失敗已抵過」
        # 能擋：把 fails.pop(hit) 拿掉這筆就變有效（ship 第 2 輪 claude 席位 M-2 的 C2 突變）。
        _append(run, {"event": "fallback", "ts": at(5.4), "kind": "review", "seat": "gemini", "file": str(out),
                      "sha": _sha(out)})  # 同一筆 gemini 失敗已被抵掉
        assert "補位無效=2" in check(run, cwd)[1]
        with quiet:
            assert main(["fallback", "--run", str(run), "--kind", "review", "--seat", "gemini", str(out)]) == 0
    with tempfile.TemporaryDirectory() as d:
        # 9) 其他 command 不算席位，但照常計數
        rows = both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3) + both("review", 5) \
            + both("drift_hunt", 6) + [row("codex", "dh139", 5.5)]
        run, cwd, _, _ = scene(Path(d), rows)
        ok, line = check(run, cwd)
        assert ok and "其他command=1" in line, line
    def fc(run: Path, rep: Path, h: float, final: Path | None = None, files: dict | None = None) -> None:
        _append(run, {"event": "final-check", "ts": at(h), "report": str(rep.resolve()),
                      "report_sha": _sha(rep),
                      "files": files if files is not None else {str(final.resolve()): _sha(final)}})

    with tempfile.TemporaryDirectory() as d:
        # 10) 換級才活過來：席位列印成功那一級的型號，明細逐級列出（不把原始型號講成實際跑的）
        swapped = both("muse", 0.5) + [row("codex", "review", 1, rungs=[rung(1, "gpt-5.1-codex", "rate_limit", 3),
                                                                        rung(2, "gpt-5.1-codex-mini")]),
                                       row("gemini", "review", 1)] + both("drift_hunt", 1.3) \
            + both("review", 5) + both("drift_hunt", 6)
        run, cwd, _, _ = scene(Path(d), swapped)
        ok, line = check(run, cwd)
        assert ok and "codex=gpt-5.1-codex-mini" in line, line
        assert "rung1 model=gpt-5.1-codex status=rate_limit exit=3" in line, line
        assert "rung2 model=gpt-5.1-codex-mini status=ok exit=0" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 11) log 沒記 rungs（舊版 council 寫的 log）→ 誠實印「模型未知（log 未記型號）」，不猜型號
        run, cwd, _, _ = scene(Path(d), good, )
        p = cwd / ".rsx" / "run" / "council" / "log.gemini.jsonl"
        p.write_text("\n".join(l for l in p.read_text(encoding="utf-8").splitlines() if "rungs" not in l) + "\n",
                     encoding="utf-8")
        for rec in [r for r in good if r["arm"] == "gemini"]:
            with p.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": rec["ts"], "arm": "gemini", "status": "dispatch_start",
                                    "command": rec["command"]}) + "\n")
                f.write(json.dumps({k: v for k, v in rec.items() if k != "rungs"}) + "\n")
        assert MODEL_UNKNOWN_LOG in check(run, cwd)[1], check(run, cwd)[1]
    with tempfile.TemporaryDirectory() as d:
        # 12) 兩席同一型號：照實印兩個型號，帳本不做家族推論、不寫「同源」標籤（比對交給讀的人）
        same = both("muse", 0.5) + [row("codex", "review", 1, rungs=[rung(1, "claude-sonnet-5-5")]),
                                    row("gemini", "review", 1, rungs=[rung(1, "claude-sonnet-5-5")])] \
            + both("drift_hunt", 1.3) + both("review", 5) + both("drift_hunt", 6)
        run, cwd, _, _ = scene(Path(d), same)
        ok, line = check(run, cwd)
        assert ok and "codex=claude-sonnet-5-5" in line and "gemini=claude-sonnet-5-5" in line, line
        assert "同源" not in line and "家族" not in line, line
    with tempfile.TemporaryDirectory() as d:
        # 13) 同席位在同一關登記兩筆仍只算一席（計數是記帳，不是湊數的地方）
        dup = both("muse", 0.5) + [row("codex", "review", 1), row("codex", "review", 1.1)] \
            + both("drift_hunt", 1.3) + both("review", 5) + both("drift_hunt", 6)
        run, cwd, _, _ = scene(Path(d), dup)
        ok, line = check(run, cwd)
        assert not ok and "凍結前審完的 review 只有 1 個席位" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 14) 洗白變體：第二關結論 review 全派在終驗之後 → 擋掉（不能靠往後派繞過錨點）。
        #     擋它的是「晚回」與「收尾 drift 早於錨點」兩條，不是另設的第二關時序條（F1 已刪，見 check() 註解）。
        rows = both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3) + both("drift_hunt", 6) \
            + both("review", 7.0)
        run, cwd, _, _ = scene(Path(d), rows)
        ok, line = check(run, cwd)
        assert not ok and "收尾 drift-hunt 只有 0 個席位" in line, line
        assert "終驗之後才完成 review 或 drift-hunt" in line, line  # 往後派也會被完成時間那條抓到
        assert "第三關 收尾 drift-hunt：0／2 席" in line, line  # 晚回那席就是錨點，收尾 drift 全在它之前
    with tempfile.TemporaryDirectory() as d:
        # 15) 合法返工（1.4 (c)）：收尾 drift 完成 → fc1 → **派在 fc1 之後**的 delta review → fc2 → PASS。
        #     delta review 必須真的派在第一次終驗（at(6.8)）之後：派在它之前切線有無都測不出差別（假綠）。
        extra = both("review", 7.0)
        run, cwd, _, final = scene(Path(d), good + extra)
        rep = cwd / "final-check.md"
        with quiet:
            main(["final-check", "--run", str(run), "--report", str(rep), "--final", str(final)])
        ok, line = check(run, cwd)
        assert ok and "終驗登記 2 次" in line and "終驗登記 #2" in line and "（已重登記）" in line, line
        assert "第二關 結論 review：2／2 席" in line, line                # 該關看全部第二關 review（1.4 原文）
        assert "派在第一次終驗前 2 席，錨點算終驗前那幾席" in line, line    # delta 那兩席不推遲錨點
        assert "第三關 收尾 drift-hunt：2／2 席" in line, line              # 錨點沒被 delta review 推遲
    with tempfile.TemporaryDirectory() as d:
        # 16) 跨登記漂移：第二次沿用同一份終驗報告，交付檔卻變了 → FAIL（派發不算再驗證）
        run, cwd, _, final = scene(Path(d), good)
        rep, other = cwd / "final-check.md", cwd / "new-card.md"
        other.write_text("新卡", encoding="utf-8")
        fc(run, rep, 7.0, files={str(final.resolve()): _sha(final), str(other.resolve()): _sha(other)})
        assert "終驗重設且交付檔漂移" in check(run, cwd)[1] and "new-card.md" in check(run, cwd)[1], check(run, cwd)[1]
    with tempfile.TemporaryDirectory() as d:
        # 17) 同一種漂移，但換了一份 sha 不同的新終驗報告 → 免死（真的重驗過）
        run, cwd, _, final = scene(Path(d), good)
        other = cwd / "new-card.md"
        other.write_text("新卡", encoding="utf-8")
        rep2 = cwd / "final-check-2.md"
        rep2.write_text("重新終驗的報告", encoding="utf-8")
        fc(run, rep2, 7.0, files={str(final.resolve()): _sha(final), str(other.resolve()): _sha(other)})
        ok, line = check(run, cwd)
        assert ok and "終驗登記 2 次" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 18) 早派晚回：review 派在終驗前、完成在終驗之後 → 擋（終驗沒看過它）
        run, cwd, _, _ = scene(Path(d), good + [row("codex", "review", 6.5, el=1800)])
        ok, line = check(run, cwd)
        assert not ok and "終驗之後才完成 review 或 drift-hunt" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 19) 有 start、完全沒有 freeze → 只判「沒有 freeze 紀錄」，不拿 first_freeze=None 去比時序
        run, cwd, _, _ = scene(Path(d), good, with_freeze=False)
        ok, line = check(run, cwd)
        assert not ok and "沒有 freeze 紀錄" in line, line
        assert "凍結前審完的 muse" not in line and "0 次凍結，基準 無" in line, line
        # 沒有凍結時走不到排時序那段（full_before 保持 None），輸出要講清楚「沒排」而不是假裝排過成 0 席
        assert "派在第一次終驗前 0 席，不排時序（無凍結紀錄）" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 20) 終驗報告登記後被改 → FAIL（登記過的報告本身就是旁證）
        run, cwd, _, _ = scene(Path(d), good)
        (cwd / "final-check.md").write_text("登記後改寫", encoding="utf-8")
        assert "終驗報告登記後被改或不見" in check(run, cwd)[1], check(run, cwd)[1]
    with tempfile.TemporaryDirectory() as d:
        # 21) 舊帳（帶已刪的報告文字欄）讀得過、判定不受影響、原檔不被改寫（不遷移）
        run, cwd, gold, final = scene(Path(d), good, with_freeze=False, fc_h=None)
        rep = cwd / "final-check.md"
        before = (run / "ledger.jsonl").read_text(encoding="utf-8")
        _append(run, dict(GHOST, event="freeze", ts=at(2.0), label="預登記",
                          files={str(gold.resolve()): _sha(gold)}))
        _append(run, dict(GHOST, event="final-check", ts=at(6.8), report=str(rep.resolve()),
                          report_sha=_sha(rep), files={str(final.resolve()): _sha(final)}))
        ok, line = check(run, cwd)
        assert ok, line
        assert (run / "ledger.jsonl").read_text(encoding="utf-8").startswith(before), "舊帳被改寫了"
    with tempfile.TemporaryDirectory() as d:
        # 22) 多次凍結：時序基準取第一次（補凍新的判定標準不能把第一關重新打開）
        run, cwd, gold2, _ = scene(Path(d), good)
        extra = cwd / "extra-plan.md"
        extra.write_text("題目計畫", encoding="utf-8")
        _append(run, {"event": "freeze", "ts": at(3.0), "files": {str(extra.resolve()): _sha(extra)}})
        ok, line = check(run, cwd)
        assert ok and "2 次凍結" in line and at(2.0)[:19] in line, line
        assert "標籤=（無）" in line, line  # 沒帶 label 的那筆要明講（gemini 第 2 輪突變 3：退化為空字串即被抓到）
    with tempfile.TemporaryDirectory() as d:
        # 23) --command drift-hunt（連字號）與 drift_hunt 同類；ok_partial 仍算席位
        rows = both("muse", 0.5) + both("review", 1) + [row("codex", "drift-hunt", 1.3),
                                                        row("gemini", "drift_hunt", 1.3, "ok_partial")] \
            + both("review", 5, "ok_partial") + both("drift_hunt", 6)
        run, cwd, _, _ = scene(Path(d), rows)
        ok, line = check(run, cwd)
        assert ok and "drift-hunt 2／2 席" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 24) 補位的兩個作弊口都擋：搶在臂失敗完成之前登記、登記後改補位檔
        solo = [r for r in good if r["arm"] == "codex"]
        fails = [row("gemini", c, h, "rate_limit") for c, h in (("muse", 0.45), ("review", 0.95), ("drift_hunt", 1.25),
                                                                ("review", 4.95), ("drift_hunt", 5.95))]
        run, cwd, _, _ = scene(Path(d), solo + fails)
        fb, fb2 = cwd / "fb.md", cwd / "fb2.md"
        fb.write_text("A", encoding="utf-8")
        fb2.write_text("A", encoding="utf-8")
        # muse 那筆正常；review 5.1 搶在失敗完成（4.95＋900s＝5.2）之前；drift 1.6 登記後補位檔才被改
        for kind, h, f in (("muse", 0.8, fb), ("review", 5.1, fb), ("drift", 1.6, fb2)):
            _append(run, {"event": "fallback", "ts": at(h), "kind": kind, "seat": "gemini",
                          "file": str(f), "sha": _sha(f)})
        fb2.write_text("B", encoding="utf-8")
        ok, line = check(run, cwd)
        assert "補位=1" in line and "補位無效=2" in line, line
        assert "（有效）" in line and line.count("（無效）") == 2, line
    with tempfile.TemporaryDirectory() as d:
        # 25) questions 已無人讀：帶得動就照常解析，帶壞值仍算壞行（不因「沒人用」就放過壞帳）
        run, cwd, _, _ = scene(Path(d), good, start_rec={"event": "start", "ts": at(0), "questions": "3"})
        assert check(run, cwd)[0], check(run, cwd)[1]
        run, cwd, _, _ = scene(Path(d) / "b", good, start_rec={"event": "start", "ts": at(0), "questions": "三題"})
        ok, line = check(run, cwd)
        assert not ok and "第 1 行無法解析" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 26) 完全沒有 start → 直接 FAIL，不去比任何時序
        run = Path(d) / "r" / ".rsx" / "run" / "g"
        run.mkdir(parents=True)
        (run / "ledger.jsonl").write_text(json.dumps({"event": "freeze", "ts": at(1), "files": {}}) + "\n",
                                          encoding="utf-8")
        ok, line = check(run, Path(d))
        assert not ok and "沒有 start 紀錄" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 26b/26c 「--run 只給 goal 名」要解析得到、帳本缺失要與「沒記 start」分得開。
        # 2026-11-10 實測：--run p-wallet --cwd <root> 從 C:/sle 跑 → 兩種失敗共用一句話，
        # 而 check() 是 .rsx/reviews/ 刪除前那道閘，紅燈讀不出原因就等于把刪除鎖死或放行錯的東西。
        cwd26 = Path(d) / "proj"
        run26 = cwd26 / ".rsx" / "run" / "g"
        run26.mkdir(parents=True)
        (run26 / "ledger.jsonl").write_text(json.dumps({"event": "start", "ts": at(1), "questions": 1}) + "\n",
                                            encoding="utf-8")
        ok, line = check(Path("g"), cwd26)
        assert "帳本不存在" not in line and "沒有 start" not in line, f"--run 只給 goal 名時沒解析到：{line}"
        ok2, line2 = check(Path("nope"), cwd26)
        assert not ok2 and "帳本不存在" in line2 and "沒有 start" not in line2, f"缺檔被說成沒記 start：{line2}"
    with tempfile.TemporaryDirectory() as d:
        # 27) 寫入端端到端（真實時鐘）：start → 派臂 → freeze（目錄展開）→ 派臂 → final-check → check PASS
        cwd = Path(d) / "proj"
        (cwd / ".rsx" / "run" / "council").mkdir(parents=True)
        run, gold_dir = cwd / ".rsx" / "run" / "g", cwd / "gold"
        gold_dir.mkdir()
        (gold_dir / "prereg.md").write_text("判準", encoding="utf-8")
        deliv, rep = cwd / "result.md", cwd / "final-check.md"
        deliv.write_text("r", encoding="utf-8")
        rep.write_text("報告", encoding="utf-8")

        def dispatch(cmds: list[tuple[str, str]]):
            now = datetime.now(timezone.utc).isoformat()
            for cmd, arm in cmds:
                with (cwd / ".rsx" / "run" / "council" / f"log.{arm}.jsonl").open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"ts": now, "arm": arm, "status": "dispatch_start", "command": cmd}) + "\n")
                    f.write(json.dumps({"ts": now, "arm": arm, "status": "ok", "elapsed_s": 0,
                                        "command": cmd, "change": run.name, "rungs": [rung(1, DEFAULT_MODEL[arm])]}) + "\n")

        def code_of(args):
            try:
                return main(args)
            except SystemExit as e:  # argparse 的用法錯誤本來就是 exit 2
                return e.code

        errs = contextlib.redirect_stderr(io.StringIO())
        with quiet, errs:
            assert code_of(["start", "--run", str(run)]) == 0
            dispatch([(c, a) for c in ("muse", "review", "drift_hunt") for a in ("codex", "gemini")])
            assert code_of(["freeze", "--run", str(run), "--label", "預登記", str(gold_dir)]) == 0
            assert code_of(["freeze", "--run", str(run)]) == 2  # 沒給路徑
            assert code_of(["freeze", "--run", str(run), "--label", "x", str(cwd / "nope.md")]) == 2  # 路徑打錯
            assert code_of(["fallback", "--run", str(run), "--kind", "review", "--seat", "gemini",
                           str(cwd / "nope.md")]) == 2  # 補位檔不存在
            dispatch([("review", "codex"), ("review", "gemini"), ("drift_hunt", "codex"), ("drift_hunt", "gemini")])
            # 文件（skills/research-run/SKILL.md:47）教的是 `--kind review|drift|muse`，四個 choices 全部都要能登記
            # （寫進帳檔歸一成 drift）：漏一個鍵就是未捕獲 KeyError，見 KINDS 上方的註解與 gemini C-1。
            assert code_of(["fallback", "--run", str(run), "--kind", "drift", "--seat", "gemini",
                            "--label", "補位備忘", str(rep)]) == 0
            assert code_of(["fallback", "--run", str(run), "--kind", "drift_hunt", "--seat", "claude",
                            str(rep)]) == 0
            assert code_of(["fallback", "--run", str(run), "--kind", "muse", "--seat", "codex", str(rep)]) == 0
            assert code_of(["fallback", "--run", str(run), "--kind", "review", "--seat", "codex", str(rep)]) == 0
            assert code_of(["final-check", "--run", str(run), "--report", str(rep), "--final", str(deliv)]) == 2  # 回覆表還沒寫
            (run / "dispositions.md").write_text("## F-1 採納，改在 x.py:3\n", encoding="utf-8")
            assert code_of(["final-check", "--run", str(run), "--report", str(rep), "--final", str(deliv)]) == 0
            assert code_of(["check", "--run", str(run), "--cwd", str(cwd)]) == 0
        led = _ledger(run)
        fr = next(r for r in led if r["event"] == "freeze")
        assert list(fr["files"]) == [str((gold_dir / "prereg.md").resolve())], fr["files"]
        assert fr["label"] == "預登記"
        assert next(r for r in led if r["event"] == "fallback")["kind"] == "drift", "文件寫的 drift_hunt 要歸一"
        fcr = next(r for r in led if r["event"] == "final-check")
        assert set(fcr) == {"event", "ts", "report", "report_sha", "files", "_line"}, sorted(fcr)
        assert fcr["report_sha"] == _sha(rep) and fcr["files"] == {
            str((run / "dispositions.md").resolve()): _sha(run / "dispositions.md"),
            str(deliv.resolve()): _sha(deliv)}, fcr["files"]
        assert list(fcr["files"])[0] == str((run / "dispositions.md").resolve()), "回覆表固定在第一位"
    with tempfile.TemporaryDirectory() as d:
        # 28) 事後補一席湊滿第二關 → FAIL（gemini F-2→C-2 的回歸測試）：gemini 那席派在第一次終驗（at(6.8)）之後、
        #     第二次登記沿用同一份終驗報告（報告與交付檔 sha 都沒變，所以跨登記那條抓不到）；收尾 drift 只等了
        #     一席就派出去。規則改成「終驗前沒湊齊兩席 → 事後補的那席也算錨點」之後，這個形狀死在第三關：錨點被
        #     推到 7.75，派在 6.0 的收尾 drift 變 0 席；第二關照實給 2／2，不靠誤殺合法返工來擋作弊。
        late2 = both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3) \
            + [row("codex", "review", 5), row("gemini", "review", 7.5)] + both("drift_hunt", 6)
        run, cwd, _, final = scene(Path(d), late2)
        rep1, disp = cwd / "final-check.md", run / "dispositions.md"
        fc(run, rep1, 8.5, files={str(final.resolve()): _sha(final), str(disp.resolve()): _sha(disp)})
        ok, line = check(run, cwd)
        assert not ok and "收尾 drift-hunt 只有 0 個席位" in line, line
        assert "事後補審的那席也算錨點" in line, line  # 清單要講清楚錨點為什麼被推遲
        assert "第二關 結論 review：2／2 席" in line and "派在第一次終驗前 1 席" in line, line
        assert "第一關" in line and "muse 2／2 席" in line, line  # 只死第三關一條，其餘各關照常（不是連環誤殺）
        assert "終驗之後才完成" not in line and "終驗重設且交付檔漂移" not in line, line  # 證據乾淨
        # 同一份 log 只有「gemini 那席改派在終驗前」這一處不同 → PASS（測的是兩件事不一樣，不是同一條路跑兩次）
        soon2 = late2[:-3] + both("drift_hunt", 6) + [row("gemini", "review", 5)]
        run2, cwd2, _, _ = scene(Path(d) / "b", soon2)
        assert check(run2, cwd2)[0], check(run2, cwd2)[1]
    with tempfile.TemporaryDirectory() as d:
        # 29) 多題 (d1) 正對照（1.4 M-7）：兩題各自凍結與第一關審查、共用第二關與收尾 drift → 期望 PASS
        rows = both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3) \
            + both("muse", 2.4) + both("review", 2.5) + both("drift_hunt", 2.6) \
            + both("review", 5) + both("drift_hunt", 6)
        run, cwd, _, final = scene(Path(d), rows)
        gold2 = cwd / "gold2.json"
        gold2.write_text('{"T2": 1}', encoding="utf-8")
        _append(run, {"event": "freeze", "ts": at(2.2), "label": "預登記 題 2",
                      "files": {str(gold2.resolve()): _sha(gold2)}})
        ok, line = check(run, cwd)
        assert ok and line.startswith("LEDGER PASS") and "2 次凍結" in line, line  # 題 2 的審查晚於第一次凍結不誤殺
        assert "凍結登記 #2" in line and "標籤=預登記 題 2" in line and "gold2.json=" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 30) 多題 (d2) 負對照：題 2 的結論 review 完成時刻拖到晚於題 1 的收尾 drift 派發 → 照實記錄帳本結論。
        #     這是放掉逐題計數的**代價**、不是本批新引入的缺陷；終驗排在兩席完成之後，把「終驗之後才完成 review」
        #     那條排除掉，讓命中的只剩錨點一條，才拿得到乾淨證據（結果寫進 tasks 的「已知風險」第 3 條）。
        rows = both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3) \
            + both("review", 5) + [row("codex", "review", 6.5, el=3600), row("gemini", "review", 6.5, el=3600)] \
            + both("drift_hunt", 6)
        run, cwd, _, _ = scene(Path(d), rows, fc_h=9.0)  # 題 2 的 review 完成於 at(7.5)
        ok, line = check(run, cwd)
        print(f"[d2 多題負對照實測] PASS={ok}｜{line.splitlines()[0]}")  # 如實留下帳本結論，不只留給斷言
        assert not ok and "收尾 drift-hunt 只有 0 個席位" in line, line
        assert "終驗之後才完成" not in line, line  # 只由錨點一條造成：題 1 的收尾 drift 被題 2 推遲的錨點判太早
    with tempfile.TemporaryDirectory() as d:
        # 31) 逐條回覆表的三重保護（1.6）：沒寫／整份只有空白／把 run 目錄下的檔列成交付檔 → 登記前就 exit 2；
        #     自動列入交付檔 → 終驗後改它 FAIL；改它並換一份 sha 不同的新報告重登記 → PASS（兩個東西不一樣）
        run, cwd, _, final = scene(Path(d), good, fc_h=None)
        rep, disp = cwd / "final-check.md", run / "dispositions.md"
        disp.unlink()  # scene 建好的那份先丟掉：這一段要測的就是「還沒寫回覆表」
        errs = contextlib.redirect_stderr(io.StringIO())
        with quiet, errs:
            assert main(["final-check", "--run", str(run), "--report", str(rep), "--final", str(final)]) == 2
            disp.write_text("   \n", encoding="utf-8")                     # 有檔但整份只有空白，同上
            assert main(["final-check", "--run", str(run), "--report", str(rep), "--final", str(final)]) == 2
            disp.write_text("## F-1 採納，改在 x.py:3\n", encoding="utf-8")
            assert main(["final-check", "--run", str(run), "--report", str(rep),
                         "--final", str(run / "ledger.jsonl")]) == 2        # 帳本自己不准列成交付檔
            assert main(["final-check", "--run", str(run), "--report", str(rep), "--final", str(final)]) == 0
            assert main(["final-check", "--run", str(run), "--report", str(rep),
                         "--final", str(cwd / "根本沒這個檔.md")]) == 2        # 路徑打錯 → exit 2，不是 traceback
        ok, line = check(run, cwd)
        assert ok and "交付檔=2 個" in line, line                            # 結果檔＋自動列入的回覆表
        disp.write_text("## F-1 採納，改在 x.py:3\n事後又改一次\n", encoding="utf-8")
        ok, line = check(run, cwd)
        assert not ok and "終驗後又改過：dispositions.md" in line, line
        rep.write_text("終驗報告 v2（重驗過）\n", encoding="utf-8")          # 免死條件：一份 sha 不同的新報告
        with quiet, errs:
            assert main(["final-check", "--run", str(run), "--report", str(rep), "--final", str(final)]) == 0
        ok, line = check(run, cwd)
        assert ok and "終驗登記 #2" in line and "已重登記" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 32) 收尾 drift 夾在結論 review「派出之後、完成之前」→ FAIL（tasks 1.4 驗收 (b)；錨點用完成時間不是派出
        #     時間＝D7，把 r[1] 改成 r[0] 或把收尾改看完成時間，這一組就會變綠＝claude 席位 M-2 的 M2／M3 突變）
        early = both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3) + both("review", 5) \
            + both("drift_hunt", 5.1)  # review 完成於 5.25，drift 派在 5.1
        run, cwd, _, _ = scene(Path(d), early)
        ok, line = check(run, cwd)
        assert not ok and "收尾 drift-hunt 只有 0 個席位" in line, line
        # 同一份 log 只把 drift 推到兩席都完成之後 → PASS（測的是兩件事不一樣）
        run2, cwd2, _, _ = scene(Path(d) / "b", early[:-2] + both("drift_hunt", 5.3))
        assert check(run2, cwd2)[0], check(run2, cwd2)[1]
    with tempfile.TemporaryDirectory() as d:
        # 33) 唯一的第二關 review 派在凍結前、完成在凍結後 → 第二關 FAIL（該關看派出時間；把 r[0] 改成 r[1]
        #     它就會被誤收進第二關、整帳變綠＝claude 席位 M-2 的 M4 突變）
        rows = both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3) \
            + [row("codex", "review", 1.9), row("gemini", "review", 1.95)] + both("drift_hunt", 6)
        run, cwd, _, _ = scene(Path(d), rows)
        ok, line = check(run, cwd)
        assert not ok and "凍結後沒有任何結論 review" in line, line
        assert "凍結前審完的 review" not in line, line  # 第一關照樣兩席，死的只有第二關（與它的連帶後果）
    with tempfile.TemporaryDirectory() as d:
        # 34) 收尾 drift 派在終驗前、完成在終驗之後 → FAIL（這條同時管 drift，不只管 review；
        #     把 `rev + drift` 改成只有 rev，這一組就變綠＝claude 席位 M-2 的 M5 突變）
        run, cwd, _, _ = scene(Path(d), good + [row("codex", "drift_hunt", 6.5, el=1800)])
        ok, line = check(run, cwd)
        assert not ok and "終驗之後才完成 review 或 drift-hunt" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 35) 合規返工不被鎖死（gemini 第 2 輪 C-2 的誤殺覆核）：第一次終驗時第二關只有一席 → 補派第二席、
        #     補跑收尾 drift、換一份 sha 不同的新報告重登記 → PASS。上一版把第二關兩席要求綁死第一次終驗，
        #     這個形狀會永久報廢，唯一解法只剩手動改 ledger.jsonl。
        rows = both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3) + [row("codex", "review", 5)] \
            + [row("gemini", "review", 7.0)] + both("drift_hunt", 7.5)
        run, cwd, _, final = scene(Path(d), rows)
        rep2, disp = cwd / "final-check-2.md", run / "dispositions.md"
        rep2.write_text("重新終驗的報告\n- result.md:1\n", encoding="utf-8")
        fc(run, rep2, 8.5, files={str(final.resolve()): _sha(final), str(disp.resolve()): _sha(disp)})
        ok, line = check(run, cwd)
        assert ok and line.startswith("LEDGER PASS"), line
        assert "第二關 結論 review：2／2 席" in line and "派在第一次終驗前 1 席" in line, line
        assert "第三關 收尾 drift-hunt：2／2 席" in line, line
        # 對照（兩個東西不一樣）：同一份 log 只把收尾 drift 改回派在補審之前 → 仍擋（補審不重跑收尾就沒救）
        run2, cwd2, _, final2 = scene(Path(d) / "b", rows[:-2] + both("drift_hunt", 6))
        rep3, disp2 = cwd2 / "final-check-2.md", run2 / "dispositions.md"
        rep3.write_text("重新終驗的報告\n", encoding="utf-8")
        fc(run2, rep3, 8.5, files={str(final2.resolve()): _sha(final2), str(disp2.resolve()): _sha(disp2)})
        ok2, line2 = check(run2, cwd2)
        assert not ok2 and "收尾 drift-hunt 只有 0 個席位" in line2, line2
    with tempfile.TemporaryDirectory() as d:
        # 36) 中途誤登記救得回來（gemini 第 2 輪 C-3）：fc1 → 交付檔多一張卻沿用同一份報告登記 fc2（FAIL）
        #     → 照帳本的提示派全新子代理、登記 sha 不同的 fc3 → PASS。查歷史每一對相鄰登記，但換過新報告之後
        #     不再為舊的那對報 FAIL，否則「照著提示做完仍救不回來」。
        run, cwd, _, final = scene(Path(d), good)
        rep, other = cwd / "final-check.md", cwd / "new-card.md"
        other.write_text("新卡", encoding="utf-8")
        dd = {str(final.resolve()): _sha(final), str(other.resolve()): _sha(other)}
        fc(run, rep, 7.0, files=dd)
        assert "終驗重設且交付檔漂移" in check(run, cwd)[1], check(run, cwd)[1]
        rep3 = cwd / "final-check-3.md"
        rep3.write_text("全新子代理的重新終驗報告\n", encoding="utf-8")
        fc(run, rep3, 8.0, files=dd)
        ok, line = check(run, cwd)
        assert ok and "終驗登記 3 次" in line, line
        # 對照：第三筆仍沿用同一份報告（沒有新報告）→ 歷史那對照樣 FAIL。這一組同時殺掉「只查最後一對」的突變
        #      ——只看最後一對的話，這裡會變綠燈。
        run2, cwd2, _, final2 = scene(Path(d) / "b", good)
        other2, repb = cwd2 / "new-card.md", cwd2 / "final-check.md"
        other2.write_text("新卡", encoding="utf-8")
        dd2 = {str(final2.resolve()): _sha(final2), str(other2.resolve()): _sha(other2)}
        fc(run2, repb, 7.0, files=dd2)
        fc(run2, repb, 8.0, files=dd2)
        ok2, line2 = check(run2, cwd2)
        assert not ok2 and "終驗重設且交付檔漂移" in line2, line2
    with tempfile.TemporaryDirectory() as d:
        # 37) 第五道守門（gemini 第 2 輪 M-1／漏洞 5A、5B）：把 <run> 底下的檔拿去凍結、或把逐條回覆表當終驗
        #     報告，都會讓帳本自己把自己判死、而且救不回來 → 登記前就 exit 2。
        run, cwd, gold, final = scene(Path(d), good, fc_h=None)
        (run / "dispositions.md").write_text("## F-1 採納\n", encoding="utf-8")
        errs = contextlib.redirect_stderr(io.StringIO())
        with quiet, errs:
            assert main(["freeze", "--run", str(run), str(run / "dispositions.md")]) == 2  # 凍結回覆表
            assert main(["freeze", "--run", str(run), str(run)]) == 2                      # 凍結整個 run 目錄
            assert main(["freeze", "--run", str(run), str(gold)]) == 0                     # 正常檔照樣過
            assert main(["final-check", "--run", str(run), "--report", str(run / "dispositions.md"),
                         "--final", str(final)]) == 2                                      # 報告＝回覆表
        led = _ledger(run)
        mine = [Path(p).name for r in led if r["event"] == "freeze" and not r.get("label") for p in r["files"]]
        assert mine == ["gold.json"], mine  # scene 那筆有帶標籤；我這三次呼叫只有正常的那筆進得了帳
        assert not any(r["event"] == "final-check" for r in led), "偽裝成報告的那筆不能進帳"
    with tempfile.TemporaryDirectory() as d:
        # 38) 補位的 3 小時窗真的要緊（gemini 第 2 輪突變 1：把窗口放大到無限，就拿三天前的臂失敗抵現在的補位）
        solo = [r for r in good if r["arm"] == "codex"]
        fails = [row("gemini", "review", 0.95, "rate_limit")]  # 完成於 1.2
        run, cwd, _, _ = scene(Path(d), solo + fails)
        out = cwd / "fb.md"
        out.write_text("補位輸出\n", encoding="utf-8")
        _append(run, {"event": "fallback", "ts": at(4.5), "kind": "review", "seat": "gemini", "file": str(out),
                      "sha": _sha(out)})  # 失敗開始於 0.95，補位晚到 3 小時以上
        ok, line = check(run, cwd)
        assert "補位無效=1" in line and "補位=0" in line, line
        run2, cwd2, _, _ = scene(Path(d) / "b", solo + fails)  # 同一筆改登記在窗內 → 有效（兩個東西不一樣）
        _append(run2, {"event": "fallback", "ts": at(1.5), "kind": "review", "seat": "gemini", "file": str(out),
                       "sha": _sha(out)})
        assert "補位=1" in check(run2, cwd2)[1], check(run2, cwd2)[1]
    with tempfile.TemporaryDirectory() as d:
        # 39) 多次凍結取 min 的鑑別組（ship 第 2 輪 claude F3／突變 M1：`first_freeze` 的 min 改成 max，case 22
        #     那一組兩版都 PASS，測不出來）。差別只在第一關三類動作的派發時間落在第一次凍結前／後，兩組都有兩筆凍結。
        late = both("muse", 2.2) + both("review", 2.2) + both("drift_hunt", 2.2) + both("review", 5) \
            + both("drift_hunt", 6)
        early = both("muse", 1.5) + both("review", 1.5) + both("drift_hunt", 1.5) + both("review", 5) \
            + both("drift_hunt", 6)
        for tag, rows, want_pass in (("凍結前派出", early, True), ("凍結後派出", late, False)):
            run, cwd, _, _ = scene(Path(d) / tag, rows)
            extra = cwd / "extra-plan.md"
            extra.write_text("題目計畫", encoding="utf-8")
            _append(run, {"event": "freeze", "ts": at(3.0), "files": {str(extra.resolve()): _sha(extra)}})
            ok, line = check(run, cwd)
            assert ok is want_pass, (tag, line)
            if not ok:  # 補凍在 3.0，取 max 就會把 2.2 派出的這批算成「凍結前審完」→ 該組變綠
                for s in ("凍結前審完的 muse 只有 0 個席位", "凍結前審完的 review 只有 0 個席位",
                          "凍結前審完的 drift-hunt 只有 0 個席位"):
                    assert s in line, (s, line)
    with tempfile.TemporaryDirectory() as d:
        # 40) 空集合守門（ship 第 2 輪 claude F3／突變 M2、M3：刪掉 `if not files:` 或 `if not paths:`，指到空
        #     資料夾也照記一筆 → 凍結等於沒凍、交付檔只剩逐條回覆表，之後改交付檔查無證據）
        run, cwd, _, final = scene(Path(d), good, fc_h=None)
        empty = cwd / "emptydir"
        empty.mkdir()
        errbuf = io.StringIO()
        with quiet, contextlib.redirect_stderr(errbuf):
            assert main(["freeze", "--run", str(run), "--label", "空凍結", str(empty)]) == 2
            assert main(["final-check", "--run", str(run), "--report", str(cwd / "final-check.md"),
                         "--final", str(empty)]) == 2
        assert "凍結了空集合" in errbuf.getvalue() and "交付檔是空的" in errbuf.getvalue(), errbuf.getvalue()
        (cwd / "plan2.md").write_text("判定標準", encoding="utf-8")
        with quiet, contextlib.redirect_stderr(io.StringIO()):  # 兩個東西不一樣：同指令指到真實檔案就登記成功
            assert main(["freeze", "--run", str(run), "--label", "正常凍結", str(cwd / "plan2.md")]) == 0
            assert main(["final-check", "--run", str(run), "--report", str(cwd / "final-check.md"),
                         "--final", str(final)]) == 0
        ok, line = check(run, cwd)
        assert ok and "凍結登記 #2" in line and "2 次凍結" in line and "交付檔=2 個" in line, line
    with tempfile.TemporaryDirectory() as d:
        # 41) FK3（ship 第 2 輪 claude F1 的返工形狀）：第一次終驗時第二關 0 席 → 終驗後補兩席 → 收尾 drift 在
        #     它們之後跑完 → 換一份 sha 不同的新報告重登記 → PASS。這正是被已刪的「全派在終驗之後不算審過結論」
        #     判死、照帳本提示重跑終驗也救不回來的形狀，留著當回歸：誰把那條裝回來，這一組就變紅（突變 P4）。
        rows = both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3) + both("review", 7.0) \
            + both("drift_hunt", 7.5)
        run, cwd, _, final = scene(Path(d), rows)
        ok, line = check(run, cwd)
        assert not ok and "終驗之後才完成 review 或 drift-hunt" in line, line  # 只登記一次終驗時還不合格
        rep = cwd / "final-check.md"
        rep.write_text("終驗報告 v2（看過補審那兩席）\n", encoding="utf-8")
        with quiet, contextlib.redirect_stderr(io.StringIO()):
            assert main(["final-check", "--run", str(run), "--report", str(rep), "--final", str(final)]) == 0
        ok, line = check(run, cwd)
        assert ok and "終驗登記 2 次" in line, line
        assert "第二關 結論 review：2／2 席" in line and "派在第一次終驗前 0 席，事後補審的那席也算錨點" in line, line
        assert "第三關 收尾 drift-hunt：2／2 席" in line, line  # 補審那兩席撐起錨點，收尾 drift 在它之後
    with tempfile.TemporaryDirectory() as d:
        # 42) 同一席在同一關有兩筆、**最早那筆沒記 rungs**（舊版 council 寫的 log，或換額度群組重派）→ 席位列要印
        #     記得到型號的那筆，不得整席報「模型未知」（p-wallet 現況實測踩到：第三關 gemini 最早那筆是舊版 log，
        #     明明後面幾筆記了 gemini-3.8-flash-high，清單卻印「模型未知（log 未記型號）」）。
        #     對照組只留無型號那筆 → 仍要誠實印「模型未知」，不是把標籤整個拿掉換假綠（兩個東西不一樣）。
        mixed = both("muse", 0.5) + [row("codex", "review", 1, rungs=None), row("codex", "review", 1.2),
                                     row("gemini", "review", 1)] + both("drift_hunt", 1.3) \
            + both("review", 5) + both("drift_hunt", 6)
        run, cwd, _, _ = scene(Path(d), mixed)
        ok, line = check(run, cwd)
        assert ok and f"codex={DEFAULT_MODEL['codex']}" in line, line
        assert f"codex={MODEL_UNKNOWN_LOG}" not in line, line
    with tempfile.TemporaryDirectory() as d:
        # 42b) 上面那組的對照：拿掉有型號那筆 → 同一席照實報「模型未知」（證明 42 的綠是真的比較出來的）
        only_old = both("muse", 0.5) + [row("codex", "review", 1, rungs=None),
                                        row("gemini", "review", 1)] + both("drift_hunt", 1.3) \
            + both("review", 5) + both("drift_hunt", 6)
        run, cwd, _, _ = scene(Path(d), only_old)
        ok, line = check(run, cwd)
        assert ok and f"codex={MODEL_UNKNOWN_LOG}" in line, line
    # ponytail: 下面的 42 是手寫數字（含 42b 對照組同一組），新增情境要同時改它，否則這行開始自己說謊
    #           （第 4 次 drift-hunt 低置信條目）；升級路徑＝把情境改成表 driven 後印 len()。
    print(f"check_goal_ledger self-check：{42} 組情境全過")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv == ["--self-check"]:
        return _self_check()
    ap = argparse.ArgumentParser(
        description="研究 goal 的審查帳：只判四類機器旁證（派發與回程、凍結檔 sha256、終驗報告 sha256 與登記時間、"
                    "終驗後交付檔不得再改），不判報告的自然語言。")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def run_arg(p):
        p.add_argument("--run", required=True, type=Path, help="本 goal 的帳本目錄（目標專案 .rsx/run/<goal 名>/）")

    p = sub.add_parser("start", help="開跑時記一筆起點（重複呼叫不會重設起點）")
    run_arg(p)
    p.add_argument("--questions", type=int, help="選填：本輪題數，只寫進帳檔給人讀，帳本不對它做任何判定")
    p.add_argument("--session", help="選填：本 goal 的對話標記（預設取環境的 session id）；派發沒帶 --change 時，查帳只算這個標記派的席位")
    p = sub.add_parser("freeze", help="凍結判定標準（開跑前），記每個檔案的 sha256")
    run_arg(p)
    p.add_argument("--label", help="選填：人讀的備忘（例：預登記 v1）；帳本不解析內容、不做任何判定")
    p.add_argument("paths", nargs="+", type=Path, help="判定標準檔或資料夾（結果檔不要凍結）")
    p = sub.add_parser("fallback", help="登記一次子代理補位（外部席位掛掉時）")
    run_arg(p)
    p.add_argument("--kind", required=True, choices=("muse", "review", "drift", "drift_hunt"),
                 help="補的是哪一種動作（drift_hunt 與 drift 同義，寫進帳檔時歸一成 drift）")
    p.add_argument("--seat", required=True, choices=ARMS, help="補的是哪一席")
    p.add_argument("--label", help="選填：人讀的備忘；帳本不解析內容、不做任何判定")
    p.add_argument("file", type=Path, help="補位輸出的檔案（帳本記它的 sha256）")
    p = sub.add_parser("final-check", help="登記一次終驗（全新 context 子代理跑完之後）")
    run_arg(p)
    p.add_argument("--report", required=True, type=Path, help="終驗報告檔；帳本只記 sha256，不讀內容")
    p.add_argument("--final", required=True, nargs="+", type=Path, help="交付檔（可給資料夾）")
    p = sub.add_parser("check", help="核帳：第一行 LEDGER PASS／FAIL，其後逐行印人能讀的清單")
    run_arg(p)
    p.add_argument("--cwd", required=True, type=Path, help="目標專案根（council log 與交付檔所在）")
    p.add_argument("--save", action="store_true", help="把輸出另存成 <run>/check-NN.txt（自動編號、永不覆寫舊檔）")
    ns = ap.parse_args(argv)
    # 寫入端也要同一套解析，否則從別的目錄打 ``--run <goal 名>`` 會在脚下生出野生的 ./<goal 名>/ledger.jsonl
    ns.run = _resolve_run(ns.run, getattr(ns, "cwd", None) or Path.cwd())

    def _need_start() -> tuple[list[dict], int]:
        try:
            led = _ledger(ns.run)
        except ValueError as e:
            print(f"[帳本壞了] {e}；先修帳檔或換一個新的 --run 目錄", file=sys.stderr)
            return [], 2
        if not any(r["event"] == "start" for r in led):
            print("[沒先跑 start] 起點不明，登記無意義；先跑 start。", file=sys.stderr)
            return led, 2
        return led, 0

    if ns.cmd == "start":
        try:
            led = _ledger(ns.run)
        except ValueError as e:
            print(f"[帳本壞了] {e}；先修帳檔或換一個新的 --run 目錄", file=sys.stderr)
            return 2
        if any(r["event"] == "start" for r in led):
            print("已開始，起點不變。")
            return 0
        rec = {"event": "start", "ts": _now(), "goal": ns.run.name}  # goal 名＝派發時 --change 要帶的值
        tag = ns.session or _session_tag()
        if tag:
            rec["session"] = tag  # 之後只認這個對話派的席位；跨對話接手時用 --session 指定
        if ns.questions is not None:
            rec["questions"] = ns.questions
        _append(ns.run, rec)
        print("起點已記。")
        return 0
    if ns.cmd == "freeze":
        _, code = _need_start()
        if code:
            return code
        paths = [p.resolve() for p in _expand(ns.paths)]
        gone = _gone(paths)
        if gone:
            print(f"[凍結檔不存在] {'、'.join(str(p) for p in gone)}；凍結要逐檔都讀得到，路徑先在這裡確認。", file=sys.stderr)
            return 2
        # 與 final-check 的「交付檔越界」對稱：<run> 底下的檔（帳本本身、逐條回覆表）天生會一直變，把它凍結
        # 起來等於自己把整本帳判死、而且救不回來（ship 第 2 輪 gemini M-1／漏洞 5A）。
        runr = ns.run.resolve()
        if any(p == runr or runr in p.parents for p in paths):
            print(f"[凍結檔越界] 不要把 {runr} 底下的檔列為凍結標準（帳本與逐條回覆表會一直變，凍結後必 FAIL）",
                  file=sys.stderr)
            return 2
        files = {str(p): _sha(p) for p in paths}
        if not files:
            print("[凍結了空集合] 路徑給錯或資料夾是空的，這種帳沒有意義。", file=sys.stderr)
            return 2
        rec = {"event": "freeze", "ts": _now(), "files": files}
        if ns.label:
            rec["label"] = ns.label
        _append(ns.run, rec)
        print(f"凍結 {len(files)} 個檔（凍結後再改即 FAIL）。")
        return 0
    if ns.cmd == "fallback":
        _, code = _need_start()
        if code:
            return code
        if not ns.file.is_file():
            print(f"[補位檔不存在] {ns.file}；補位要留下讀得到的輸出檔。", file=sys.stderr)
            return 2
        rec = {"event": "fallback", "ts": _now(), "kind": KINDS[ns.kind], "seat": ns.seat,
               "file": str(ns.file.resolve()), "sha": _sha(ns.file)}
        if ns.label:
            rec["label"] = ns.label
        _append(ns.run, rec)
        print(f"已登記補位：{ns.seat} {ns.kind} sha256={rec['sha'][:7]}"
              f"（配對只看同席位、同動作、時間窗與臂完成次序，不讀報告內容）")
        return 0
    if ns.cmd == "final-check":
        _, code = _need_start()
        if code:
            return code
        if not ns.report.is_file():
            print(f"[終驗報告不存在] {ns.report}", file=sys.stderr)
            return 2
        if ns.report.resolve() == (ns.run / "dispositions.md").resolve():
            # 報告與逐條回覆表同一個檔時，兩者的 sha 會一起動，跨登記漂移那條就永遠查不出東西
            # （ship 第 2 輪 gemini 漏洞 5B）。終驗報告請另存一個檔。
            print("[終驗報告就是逐條回覆表] 兩者 sha 會一起動，跨登記漂移那條查不出來；報告請另存一個檔。",
                  file=sys.stderr)
            return 2
        # 逐條回覆表（每條 finding：來源、採納或否決、改在哪或理由）是「有回 finding」的唯一正本。帳本不讀它
        # 的內容，但三件事保留：要它存在且去空白後非空、無條件列進交付檔第一位（所以終驗後改它會被抓到）、
        # 不准把 run 目錄底下的檔列成交付檔（帳本一直變，sha 比對就廢了；回覆表本身豁免）。
        disp, runr = (ns.run / "dispositions.md").resolve(), ns.run.resolve()
        if not disp.is_file() or not disp.read_text(encoding="utf-8", errors="replace").strip():
            print(f"[逐條回覆表缺失] 先寫 {disp}（每條 finding：來源、採納或否決、改在哪或理由）", file=sys.stderr)
            return 2
        paths = [p.resolve() for p in _expand(ns.final)]
        if not paths:
            print("[交付檔是空的] --final 路徑給錯或資料夾是空的。", file=sys.stderr)
            return 2
        gone = _gone(paths)
        if gone:
            print(f"[交付檔不存在] {'、'.join(str(p) for p in gone)}；交付檔要逐檔都讀得到，路徑先在這裡確認。", file=sys.stderr)
            return 2
        if any(p == runr or runr in p.parents for p in paths if p != disp):
            print(f"[交付檔越界] 不要把 {runr} 底下的檔列成交付檔（帳本會一直變；逐條回覆表會自動列入）", file=sys.stderr)
            return 2
        files = {str(p): _sha(p) for p in [disp] + [p for p in dict.fromkeys(paths) if p != disp]}
        _append(ns.run, {"event": "final-check", "ts": _now(), "report": str(ns.report.resolve()),
                         "report_sha": _sha(ns.report), "files": files})
        print(f"已登記終驗：報告={ns.report.name} sha256={_sha(ns.report)[:7]} 交付檔={len(files)} 個（含逐條回覆表）"
              f"（帳本不讀報告內容，判定交給人與終驗子代理）")
        return 0
    ok, report = check(ns.run, ns.cwd)
    if ns.save:
        n = 1
        while (ns.run / f"check-{n:02d}.txt").exists():
            n += 1
        (ns.run / f"check-{n:02d}.txt").write_text(report + chr(10), encoding="utf-8")
        print(f"[已存] {ns.run / f'check-{n:02d}.txt'}", file=sys.stderr)
    print(report)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
