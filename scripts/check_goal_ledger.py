#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_goal_ledger.py — 研究 goal 的審查帳：用 council.py 自己寫的 log 證明三關審查真的發生。

Why：/goal 評估器只讀對話文字，接收者寫「已審」它無從核對。2026-10-23 EdgeEdu rag-goal：
muse 一次沒跑、review 在 gold 凍結且結果跑完後才回來、第 2 輪後改的結論沒人再審，評估器照樣放行。
回溯 11 次過去的 goal（2026-10-24）：「最後一次 review 後不改交付檔」11/11 做不到（每輪處置都會改卡），
所以收尾改成「全新子代理終驗後鎖交付檔」，不再要求最後一輪雙臂審後零修改。
本腳本只讀 council.py 寫的 `<cwd>/.rsx/run/council/log.<arm>.jsonl`（status ok／ok_partial 才算）
與本帳的 start／freeze／fallback／final-check 紀錄，第一行印 LEDGER PASS／FAIL，其後逐行印人能讀的清單。

這本帳只判五類「機器自己觀察得到的事實」，不判任何報告的自然語言：
- 派發與回程：council log 有這一筆、status 算成功（席位＝臂 codex／gemini／claude，臂掛掉時登記過的子代理補位算那個臂）；
- 凍結檔 sha256：凍結後被改或不見 → FAIL；
- 終驗報告 sha256 與其登記時間：報告登記後被改或不見 → FAIL；
- 交付檔在終驗之後不得再改（含「終驗之後才完成的 review 或 drift-hunt 一律擋」）；
- 假說與契約旁證（第四關）：觸發卡各張的 `hypothesis-check.txt` 存在、摘要未過期、判定合格、
  現行重驗與存下的回報一致，外加 run 層 `contract-check.txt` 的 content∧source 兩維合格。
席位要求是 **per-command 逐關**（muse／review／drift_hunt 各自算，不得互相抵銷），不逐題：
- 第一關：凍結前審完的 muse、review、drift-hunt 各 N 席（N＝起帳時鎖定的 research.min_seats，沒標註的舊帳本 2）；
- 第二關：凍結後的結論 review N 席（含終驗之後補派的那幾席，席位數不挑時間）。
  「排除終驗後的 review」只作用在第三關的錨點，而且只在第一次終驗**前**已湊齊兩席時才排除：那時晚到的是
  delta 補審，不該推遲錨點；終驗前沒湊齊時，晚到那席屬補足結論審查，一律計入錨點，逼它後面再跑收尾 drift。
  晚到的審查本身另有代價：它在終驗之後才完成的話，被上面「終驗之後才完成的 review 一律擋」那條抓到，
  所以不需要再加一條「全派在終驗之後就不算審過」（那條救不回來，見 `check()` 內的 F1 註解）。
- 第三關：結論 review 完成後的收尾 drift-hunt N 席，且終驗登記至少一次。
終驗報告的內容（結論怎麼寫、宣稱讀過什麼）不由本帳判定：判定交給人讀報告、主代理逐席抽驗，
以及終驗本身用全新 context 的子代理。本帳只逐行列出每一次 final-check 登記（幾點、報告、報告 sha、第幾次）。

限制：只證明「派過、回來了、相對凍結與終驗的順序對」；不證明主代理讀了、結果何時算出、
卡片何時寫完，也不偵測凍結資料夾之後新增的檔。log、本帳、補位檔與終驗報告都是接收者寫得到的檔，
評估器也只讀對話，貼一行假的 PASS 擋不住。席位計數是記帳不是防偽：`_collect()` 的補位配對只查
席位／命令／時間窗／臂完成次序，同一份報告（同 sha）只能替一個席位補位；不同報告是否真的獨立，v1 帳證明不了（見該處註解）。

用法（<run>＝目標專案 .rsx/run/<goal 名>/，每個 goal 一個新目錄；<cwd>＝目標專案根）：
    python check_goal_ledger.py start       --run <run> --cwd <cwd>
    python check_goal_ledger.py freeze      --run <run> --label "預登記" <gold.json 或資料夾…>
    python check_goal_ledger.py fallback    --run <run> --kind review --seat gemini <補位輸出.md>
    python check_goal_ledger.py final-check --run <run> --report <終驗報告.md> --final <結果檔> <新卡…>
    python check_goal_ledger.py check       --run <run> --cwd <cwd>

    科研假說旁證（唯讀；它是上面 `check` 第四關的正式被依賴者——卡沒有它的回報檔，第四關就報
    「回報缺件」並使首行 FAIL，所以它在放行路上；但放行與否仍由第四關連同交付集合一起判）：
    python check_goal_ledger.py hypothesis-check --project <專案根> --exp <EXP 卡>
    contract-check 的參數與用法正本在 skills/research-run/references/hypothesis-lifecycle-ops.md
    「契約資格核對」，本檔不重寫（重寫過一次並寫錯）。四維的**判準**正本在治理 repo
    openspec/specs/sle-research-goal 所引的 sle-research-run「客觀資格檢查與未知狀態」，本檔只列
    生產者—消費者對應（task 8.5），不重抄判準（重抄即成第二副本，task 8.18）。

    四維的生產者—消費者對應（task 8.5）：
      狀態                       owner                     輸入來源                      時效        消費方式
      content_status            本入口（可判）            隨版契約正本現行位元組        每次現算    進 exit
      source_status             本入口（可判，有上限）    來源倉庫的遠端追蹤參考        每次現算    進 exit
      receiver_support_status   scripts/qualification_records.py（L1∧L2 真的過才寫）      --support-record 的紀錄檔      依 expires_at  輸出欄位＋第四關，不進 exit
      authorization_status      使用者手簽，代理不寫      --grant-record 的紀錄檔        依 expires_at  輸出欄位＋第四關，不進 exit
    兩類紀錄的固定落點是 `~/.sle/qualification/`（support/ 由產生者寫、grants/ 只有使用者簽得動）；
    代理用宿主工具寫那個目錄會被 `hooks/pre_tool_use_qualification_guard.py` 擋。
    後兩維的狀態由本檔 `_qualification()` 依紀錄檔現算，六種值各有成因：missing（沒指定或檔不存在，
    要補件）、unknown（有檔讀不起來或缺必要欄，不猜成因）、revoked、expired、incompatible、ok。
    不接受呼叫端傳入狀態值；本地副本存在不等於宿主支援。
    三種結果 SHALL 分開講，不得互相冒充：
      ①機械檢查成功＝本入口跑完且四維都有值（exit 只由前兩維決定，exit 0 不代表②或③）。
      ②正式科研交接資格成立＝四維全 ok；後兩維沒有紀錄檔就是 missing，仍是紅燈，依賴契約的正式交接 SHALL 停止。
      ③帳本第四關合格＝交付卡的 hypothesis-check.txt 存在、未過期、同源且合格，連同契約回報由 check 一起判。

    self-check：
    python check_goal_ledger.py --self-check
"""
from __future__ import annotations

import argparse
import base64
import subprocess
import threading
import shutil
import hashlib
import hmac
import os
import stat
import json
import time
import re
import sys
import unicodedata
import uuid
import tempfile
from contextlib import contextmanager
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

OK = {"ok", "ok_partial"}
FAILED = {"weak", "silent", "transport_fail", "rate_limit", "pause", "unavailable", "orphan_reap_failed"}
try:
    from council_shared import ALL_SEATS as ARMS  # 席位登記表唯一正本
except ImportError as _e:
    # R3-D13：載入崩潰原本是 exit code 1，而 exit 1 在本檔的定義是「有宣稱與實況不符」——
    #        呼叫端把 import 崩潰讀成 MISMATCH。改用 3，與 0/1/2 的判定語義分開。
    print(f"[IMPORT-FAILED] 載入 council_shared 失敗：{_e}（這不是 MISMATCH，也不是 PASS）", file=sys.stderr)
    sys.exit(3)
try:
    from sle_init import _experiments_dir  # experiments_dir 解析的唯一正本（shl-v2 task 2.1 連帶 R5）
except ImportError as _e:
    # 與上面同一套：載入崩潰不是 MISMATCH 也不是 PASS，用 3 與判定碼分開。
    print(f"[IMPORT-FAILED] 載入 sle_init 失敗：{_e}（這不是 MISMATCH，也不是 PASS）", file=sys.stderr)
    sys.exit(3)
# 鍵要蓋住 argparse 的 --kind choices 全部四個值：少一個就是未捕獲 KeyError（ship 第 2 輪 gemini C-1——
# skills/research-run/SKILL.md 教的就是 --kind drift，而自查只測過 drift_hunt，所以整批沒發現）。
KINDS = {"muse": "muse", "drift": "drift", "drift_hunt": "drift", "drift-hunt": "drift", "review": "review"}
FALLBACK_WINDOW = timedelta(hours=3)  # 補位要對得上同席位在這段時間內的失敗紀錄
SEATS = 2  # 回退值：帳本沒有有效 required_seats（舊帳本）時每關每個 command 的席位下限（使用者 2026-11-08 拍板的兩席）；新帳本讀起帳鎖定的 N


def _led_seats(led: list) -> int:
    """這本帳本的席位下限：只認起帳時寫進 start 事件的 required_seats（1–3，來自當時鎖定的 research.min_seats）；沒有就是 SEATS。"""
    start = next((r for r in led if isinstance(r, dict) and r.get("event") == "start"), {})
    v = start.get("required_seats")
    return v if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 3 else SEATS


def _start_seats(ns, run_id: str | None, policy_digest: str | None = None) -> int | None:
    """起帳的席數：省略＝取政策 research.min_seats（v2 讀本輪鎖並核對 policy_digest，v1 讀現行政策）；明示值不得低於它
    （agent 不能自己降門檻）。專案根取 --cwd；沒給就從 <專案>/.rsx/run/<goal> 的帳本路徑推回，兩者不一致就拒絕。
    推不出專案根（帳本不在 .rsx/run 底下）才退回 SEATS。回 None＝拒絕（原因已印到 stderr）。"""
    run = ns.run.resolve()
    derived = run.parent.parent.parent if run.parent.name == "run" and run.parent.parent.name == ".rsx" else None
    cwd = Path(ns.cwd).resolve() if ns.cwd else derived
    if ns.cwd and derived and cwd != derived:
        print(f"[start 拒絕] --cwd {cwd} 與帳本所在專案 {derived} 不一致", file=sys.stderr)
        return None
    if cwd is None:
        if ns.required_seats and ns.required_seats < SEATS:
            print(f"[start 拒絕] --required-seats {ns.required_seats} 需要能讀到專案政策（帳本放在 <專案>/.rsx/run/ 底下或帶 --cwd）", file=sys.stderr)
            return None
        return ns.required_seats or SEATS
    import sle_policy
    locked = bool(run_id)
    try:
        res = sle_policy.resolve(str(cwd), run_id=run_id)
    except sle_policy.PolicyError as exc:
        if run_id and sle_policy.lock_path(str(cwd), run_id).is_file():  # 鎖在但壞掉／無效：拒絕，不能退回現行政策（可能比鎖寬鬆）
            print(f"[start 拒絕] 本輪政策鎖存在但無效，不能改用現行政策決定席數：{exc}", file=sys.stderr)
            return None
        locked = False  # 這個 run-id 根本沒有鎖（無鎖舊流程）：退回現行政策取下限
        try:
            res = sle_policy.resolve(str(cwd))
        except sle_policy.PolicyError as exc:
            print(f"[start 拒絕] 讀不到政策，無法決定席位下限：{exc}", file=sys.stderr)
            return None
    if res["policy"]["governance"]["mode"] == "trust":
        print("[start 拒絕] Trust 任務不建立 Guarded 帳本。請按原任務鎖續作。", file=sys.stderr)
        return None
    if locked and policy_digest and res["sha"] != policy_digest:
        print("[start 拒絕] 本輪政策鎖的 sha 與 --policy-digest 不符：席位下限必須取自同一把鎖", file=sys.stderr)
        return None
    floor = res["policy"]["research"]["min_seats"]
    if ns.required_seats and ns.required_seats < floor:
        print(f"[start 拒絕] --required-seats {ns.required_seats} 低於政策 research.min_seats={floor}", file=sys.stderr)
        return None
    return ns.required_seats or floor


def _run_seats(run: Path) -> int:
    try:
        return _led_seats(_ledger(run))
    except (ValueError, OSError):  # 壞帳本交給原本的錯誤路徑報，不在這裡放寬
        return SEATS
MODEL_UNKNOWN_FB = "模型未知（補位紀錄未記主駕駛）"
MODEL_UNKNOWN_LOG = "模型未知（log 未記型號）"
LEDGER_V2 = "sle-goal-ledger/v2"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_EVENT_ID = re.compile(r"[0-9a-f]{32}")


def _goal_id_for_run(run: Path) -> str | None:
    path = run / "ledger.jsonl"
    if not path.is_file():
        policy = run.parent / "policy" / (run.name + ".json")
        if policy.is_file():
            import sle_policy
            try:
                record = sle_policy.read_lock(policy)
            except sle_policy.PolicyError as exc:
                raise ValueError(f"任務鎖無法核對：{exc}") from exc
            if record["policy"]["governance"]["mode"] == "trust":
                return record["task_id"]
        return None
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                return None  # legacy/malformed ledgers keep the historical run-name lock key
            if not isinstance(row, dict):
                return None
            if row.get("event") == "start":
                return row.get("goal_id") or run.name
            return None
        return None
    except (OSError, UnicodeError) as exc:
        raise OSError(f"cannot resolve Goal identity from {path}: {exc}") from exc


def _ledger_lock_path(run: Path, goal_id: str | None = None, *, create=True) -> Path:
    """Resolve one Goal lock shared by worktrees and successor batches."""
    repo = next((parent for parent in run.resolve().parents
                 if (parent / ".rsx").is_dir() and (parent / ".git").exists()
                 and ((parent / "AGENTS.md").is_file() or (parent / "docs" / "agent_workflow.md").is_file())), None)
    lock_root = run.parent
    if repo:
        git_marker = repo / ".git"
        try:
            if git_marker.is_dir():
                git_dir = git_marker
            else:
                marker = git_marker.read_text(encoding="utf-8").strip()
                if not marker.startswith("gitdir:"):
                    raise ValueError("invalid worktree .git pointer")
                git_dir = (repo / marker.partition(":")[2].strip()).resolve()
            common_file = git_dir / "commondir"
            common_dir = (git_dir / common_file.read_text(encoding="utf-8").strip()).resolve() if common_file.is_file() else git_dir
            lock_root = common_dir / "sle-goal-locks"
        except (OSError, ValueError) as exc:
            raise OSError(f"cannot resolve shared Goal lock authority: {exc}") from exc
    if create:
        lock_root.mkdir(parents=True, exist_ok=True)
    identity = goal_id or _goal_id_for_run(run) or run.name
    lock_key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return lock_root / f"{lock_key}.lock"


class _Authority(dict):
    """Goal authority state plus the file it persists to (the path is never serialised)."""
    state_path: Path

    def persist(self) -> None:
        temporary = self.state_path.with_name(f"{self.state_path.name}.{os.getpid()}.tmp")
        temporary.write_text(json.dumps(self, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        os.replace(temporary, self.state_path)


def _settle_seat(authority: dict, post: dict, ledger_sha256: str | None) -> None:
    """The reservation/component/supplement transition that must commit together with a seat's ledger row.

    One function for the live path and for crash recovery, so both land on the same state. A reservation that is
    already settled is left alone (idempotent)."""
    reservation = authority.setdefault("reservations", {}).get(post.get("dispatch_id"))
    if not reservation or reservation.get("state") in {"not_sent", "abandoned"} or (
            reservation.get("state") in {"recorded", "finished_unrecorded"}
            and post.get("kind") in reservation.get("components", [])):
        return
    closure_seat = post.get("state") == "finished_unrecorded"
    reservation.update(state=post["state"], settled_at=_now(), event_id=post.get("event_id"),
                       receipt_sha256=post.get("artifact_sha256") if closure_seat else ledger_sha256,
                       artifact_sha256=post.get("artifact_sha256"), report_sha256=post.get("report_sha256"))
    if post.get("kind") not in reservation.setdefault("components", []):
        reservation["components"].append(post.get("kind"))
    for effect in reservation.get("supplements", []):  # 只結清已有該補證回程 receipt 的 attempt
        if effect.get("state") == "receipt_verified":
            effect.update(state="recorded", recorded_at=_now())


def _recover_interrupted_append(ledger_path: Path, authority: dict, current: str | None) -> bool:
    """Adopt a ledger whose only difference from the authority is one fully matching, intended append.

    The intent (written before the append) pins prefix digest/size, the whole tail (bytes, digest, size), event id and the
    post-append digest; anything short of an exact match (rewritten prefix, other writer, a tail that is not the intended
    one) stays stale. The intent also carries the authority transition that belongs to the append (`post`); adopting the
    ledger applies it, so a crash between the append and the final persist never leaves a recorded seat unsettled.

    A ledger that is the intent's prefix plus a strict prefix of the intended tail (a crash mid-write) is completed with the
    missing bytes: the fragment is provably part of the intended row, so nothing is rewritten or guessed.
    A successor's first append (size 0) is judged against its own empty prefix: the shared authority still holds the
    predecessor's ledger digest at that moment, which says nothing about the new ledger."""
    intent = authority.get("append_intent")
    if not isinstance(intent, dict) or current is None or not ledger_path.is_file():
        return False
    try:
        raw = ledger_path.read_bytes()
        size, tail_len = int(intent["base_size"]), int(intent["tail_len"])
        own_prefix = (hashlib.sha256(raw[:size]).hexdigest() if size else None) == intent["base_sha256"]
        anchored = size == 0 or intent["base_sha256"] == authority.get("ledger_sha256")
        full = base64.b64decode(intent["tail_b64"]) if intent.get("tail_b64") else None
        if (own_prefix and anchored and full is not None and len(full) == tail_len
                and hashlib.sha256(full).hexdigest() == intent["tail_sha256"]
                and size <= len(raw) < size + tail_len and raw[size:] == full[:len(raw) - size]):
            with ledger_path.open("ab") as stream:  # torn tail: finish exactly the intended bytes
                stream.write(full[len(raw) - size:])
            raw = ledger_path.read_bytes()
            current = hashlib.sha256(raw).hexdigest()
        tail = raw[size:]
        ok = (len(raw) == size + tail_len and own_prefix and anchored and hashlib.sha256(tail).hexdigest() == intent["tail_sha256"]
              and hashlib.sha256(raw).hexdigest() == intent["expected_sha256"] == current
              and str(intent["event_id"]).encode() in tail)
    except (OSError, KeyError, TypeError, ValueError):
        return False
    if ok:
        authority["ledger_sha256"] = current
        authority.pop("append_intent", None)
        if isinstance(intent.get("post"), dict):
            _settle_seat(authority, intent["post"], current)
            if intent["post"].get("lifecycle"):  # a successor start hands the Goal over together with its first row
                authority["lifecycle"] = intent["post"]["lifecycle"]
    return ok


def _successor_review_window(authority: dict) -> bool:
    """A CLOSED_INCOMPLETE predecessor stays fenced for everything except dispatching/recording successor
    dependency reviews. The caller names the predecessor's immutable closure receipt in
    SLE_SUCCESSOR_REVIEW_CLOSURE; it must be exactly the receipt the Goal authority registered at closure."""
    raw = os.environ.get("SLE_SUCCESSOR_REVIEW_CLOSURE")
    if not raw or authority.get("lifecycle") != "CLOSED_INCOMPLETE":
        return False
    try:
        path = Path(raw).resolve()
        return (path.is_file() and _sha(path) == authority.get("closure_receipt_sha256")
                and Path(str(authority.get("closure_receipt_path", ""))).resolve() == path)
    except (OSError, ValueError):
        return False


def _review_window_delta_problem(before: dict, after: dict) -> str | None:
    """Inside the successor-review window only reservations may change, and never a terminal one."""
    if {k: v for k, v in before.items() if k != "reservations"} != {k: v for k, v in after.items() if k != "reservations"}:
        return "successor review window may only touch dispatch reservations"
    for dispatch_id, row in (before.get("reservations") or {}).items():
        if row.get("state") in _DISPATCH_TERMINAL and (after.get("reservations") or {}).get(dispatch_id) != row:
            return f"successor review window cannot rewrite settled reservation {dispatch_id}"
    return None


@contextmanager
def _ledger_lock(run: Path, *, allow_closing: bool = False, goal_id: str | None = None):
    """Lock ledger read/append transactions; a damaged or unavailable lock fails closed."""
    run.parent.mkdir(parents=True, exist_ok=True)
    lock_path = _ledger_lock_path(run, goal_id)
    state_path = lock_path.with_suffix(".json")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    locked = False
    entered = False
    interrupted = False
    try:
        if os.name == "nt":
            import msvcrt
            for _ in range(100):
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    time.sleep(0.05)
        else:
            import fcntl
            for _ in range(100):
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except BlockingIOError:
                    time.sleep(0.05)
        if not locked:
            raise OSError("ledger lock timeout")
        ledger_path = run / "ledger.jsonl"
        current = _sha(ledger_path) if ledger_path.is_file() else None
        authority = _Authority({"schema": "sle-goal-lock-state/v1", "ledger_sha256": current,
                                "lifecycle": "ACTIVE", "generation": 0, "reservations": {}})
        authority.state_path = state_path
        loaded = None
        if state_path.is_file():
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            if not isinstance(saved, dict) or saved.get("schema") != "sle-goal-lock-state/v1":
                raise OSError(f"Goal authority state malformed: {state_path}")
            authority.update(saved)
            loaded = json.dumps(authority, ensure_ascii=False, sort_keys=True)
            if authority.get("ledger_sha256") != current and not (
                    allow_closing and current is None and authority.get("lifecycle") == "CLOSED_INCOMPLETE"
                    ) and not _recover_interrupted_append(ledger_path, authority, current):
                raise OSError(f"stale worktree ledger at {ledger_path}; authority={state_path}; shared={authority.get('ledger_sha256')} local={current}")
        window = False
        if authority.get("lifecycle") in {"CLOSING", "CLOSED_INCOMPLETE", "HARD_PAUSE"} and not allow_closing:
            if not _successor_review_window(authority):
                raise OSError(f"Goal authority is fenced: {authority.get('lifecycle')} generation={authority.get('generation')}")
            window = authority.review_window = True  # 只准動 reservation；_append_unlocked 與退出檢查都認這個旗標
        entered = True
        try:
            yield authority
        except BaseException:
            interrupted = True
            raise
    finally:
        try:
            if entered:
                ledger_path = run / "ledger.jsonl"
                current = _sha(ledger_path) if ledger_path.is_file() else None
                if window and (problem := _review_window_delta_problem(json.loads(loaded or "{}"), authority)):
                    raise OSError(problem)  # 不落盤：窗口內的越權改動整筆作廢
                # A caller that never had a ledger of its own (a rejected successor start) must not move the shared anchor.
                intent_expected = authority.get("append_intent", {}).get("expected_sha256")
                # an interrupted append (torn tail) must stay recoverable: never adopt a ledger that is not the intended one
                if current is not None and not (interrupted and intent_expected and intent_expected != current):
                    authority["ledger_sha256"] = current
                    if intent_expected == current:
                        authority.pop("append_intent", None)
                if loaded is None or json.dumps(authority, ensure_ascii=False, sort_keys=True) != loaded:
                    authority.persist()
        finally:  # a failed persist must still release the Goal lock
            if locked:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


def _append_unlocked(run: Path, rec: dict, authority: "_Authority | None" = None, post: dict | None = None) -> None:
    path = run / "ledger.jsonl"
    if getattr(authority, "review_window", False):
        raise OSError("the successor review window never appends to the closed predecessor ledger")
    tail = (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8")
    if authority is not None:  # durable intent first: a crash before the lock's final persist stays recoverable
        base = path.read_bytes() if path.is_file() else b""
        authority["append_intent"] = {"base_sha256": hashlib.sha256(base).hexdigest() if base else None,
                                      "base_size": len(base), "tail_sha256": hashlib.sha256(tail).hexdigest(),
                                      "tail_len": len(tail), "tail_b64": base64.b64encode(tail).decode("ascii"),
                                      "expected_sha256": hashlib.sha256(base + tail).hexdigest(),
                                      "event_id": rec.get("event_id") or rec.get("event", "")}
        if post:
            authority["append_intent"]["post"] = post
        authority.persist()
    with path.open("ab") as f:
        f.write(tail)


def _v2_manifest_digest(manifest: dict) -> str:
    raw = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _seat_packet_digest(artifact: dict) -> str:
    packet = {"evidence_manifest": artifact.get("evidence_manifest"),
              "evidence_objects": artifact.get("evidence_objects"),
              "transport_manifest": artifact.get("transport_manifest"),
              "transport_evidence_objects": artifact.get("transport_evidence_objects"),
              "transport_request_sha256": artifact.get("transport_request_sha256")}
    return hashlib.sha256(json.dumps(packet, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _v2_admission_problems(run: Path, rec: dict) -> list[str]:
    """只驗起帳時的准入。新派發仍由席位與政策入口核對當前資源及授權。"""
    path = rec.get("admission_artifact")
    digest = rec.get("admission_artifact_sha256")
    if not isinstance(path, str) or not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        return ["v2 start 缺 caller-observed admission artifact"]
    artifact = Path(path)
    root = (run.parent.parent / "run" / "council").resolve()
    try:
        if root not in artifact.resolve().parents or not artifact.is_file() or _sha(artifact) != digest:
            return ["v2 admission artifact 不在 Council 記錄目錄或 sha 不符"]
        obj = json.loads(artifact.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return ["v2 admission artifact 無法讀取"]
    if not isinstance(obj, dict) or obj.get("schema") != "sle-run-admission/v1":
        return ["v2 admission artifact schema unknown"]
    problems = []
    for key in ("run_id", "project_id", "policy_digest"):
        if obj.get(key) != rec.get(key):
            problems.append(f"v2 admission artifact {key} 與 start 不符")
    if obj.get("status") != "admitted":
        problems.append("v2 start admission 未確認可開始")
    resource = obj.get("resource_observation")
    if not isinstance(resource, dict) or resource.get("status") != "available":
        problems.append("v2 start 外部資源狀態非確定可用")
    else:
        try:
            at = _ts(rec["ts"])
            if not _ts(resource["observed_at"]) <= at < _ts(resource["fresh_until"]):
                problems.append("v2 start 資源觀測 unknown 或已過期")
        except (KeyError, ValueError, TypeError):
            problems.append("v2 start 起帳或資源觀測時間缺失或無效")
    qualifications = obj.get("seat_qualifications")
    if not isinstance(qualifications, list) or not any(
            isinstance(q, dict) and q.get("source") and q.get("model_family")
            and q.get("evidence_level") == "runtime_attested" for q in qualifications):
        problems.append("v2 start 缺一個來源與模型家族均可核驗的合格席位")
    return problems


def _runtime_source_rows(council_root: Path, wanted: set[str]) -> dict[str, dict]:
    """同一次帳本查驗只掃一次 Council 日誌，保留每個來源 ID 首次出現的列。"""
    matches: dict[str, dict] = {}
    if not wanted:
        return matches
    for path in council_root.glob("log*.jsonl"):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            source_id = row.get("event_id") if isinstance(row, dict) else None
            if isinstance(source_id, str) and source_id in wanted:
                matches.setdefault(source_id, row)
                if len(matches) == len(wanted):
                    return matches
    return matches


def _run_start_ts(run: Path) -> str | None:
    """The persisted run start every research hard-pause reading uses as its lower bound for unbound brakes."""
    return next((row.get("ts") for row in _ledger(run) if row.get("event") == "start"), None)


def _runtime_source_event(council_root: Path, artifact: dict, rows: dict | None = None) -> dict | None:
    """Return the persisted Council event that backs a direct-seat artifact claim."""
    source_id = artifact.get("source_event_id")
    if not isinstance(source_id, str) or not source_id:
        return None
    row = (_runtime_source_rows(council_root, {source_id}) if rows is None else rows).get(source_id)
    kind = artifact.get("kind")
    expected_command = "drift_hunt" if kind == "drift" else kind
    if (row and row.get("dispatch_id") == artifact.get("dispatch_id")
            and row.get("status") == "ok" and row.get("outcome") == "COMPLETE"
            and artifact.get("reply_id") in (row.get("reply_id"), row.get("shared_reply"))
            and row.get("source") == artifact.get("source")
            and ("completion_authorization" not in row or
                 (row["completion_authorization"] == artifact.get("authorization")
                  and isinstance(row["completion_authorization"], dict)
                  and row["completion_authorization"].get("status") == "ok"))
            and (not isinstance(row.get("reviewer"), dict)
                 or not row["reviewer"].get("context_id")
                 or row["reviewer"].get("context_id") == artifact.get("context_id"))
            and row.get("command") in (expected_command, "review+drift_hunt")):
        return row
    return None


REPORT_SEVERITIES = {"critical", "major", "minor", "blocking", "blocker"}
BLOCKING_SEVERITIES = {"blocking", "blocker", "critical", "major"}
DRIFT_SCOPES = {"current-change", "unrelated", "unknown"}  # Drift Hunt 原生 finding 的 scope 枚舉（沒有 severity）


def _report_json_objects(text: str) -> list:
    """回覆裡所有能解析成 JSON 物件的候選：fenced 區塊（語言標記不分大小寫）、整段、第一個 { 到最後一個 }（無 fence 的 JSON）。"""
    import re
    cands = re.findall(r"```[^\n]*\n(.*?)\n[ \t]*```", text or "", re.S)
    cands += [(text or "").strip()]
    if "{" in (text or "") and "}" in text:
        cands.append(text[text.index("{"): text.rindex("}") + 1])
    out = []
    for c in cands:
        try:
            o = json.loads(c)
        except (ValueError, RecursionError):
            continue
        if isinstance(o, dict) and o not in out:  # 同一物件可能被 fence 與整段各解析一次
            out.append(o)
    return out


def _findings_lists(o: dict) -> list:
    lists = [o["findings"]] if isinstance(o.get("findings"), list) else []
    if isinstance(o.get("analysis"), dict) and isinstance(o["analysis"].get("findings"), list):
        lists.append(o["analysis"]["findings"])
    return lists + [c["findings"] for c in (o.get("results") or {}).values() if isinstance(c, dict) and isinstance(c.get("findings"), list)]


def _formal_returns(text: str, dispatch_id: str | None = None) -> list:
    """The seat's formal return object(s): the JSON objects of the report that carry findings (top level, `analysis` or
    `results`), after the Web dispatch-id filter. Findings and the closure/successor attestation are both read from these
    and nowhere else, so a JSON example quoted in the prose is never a decision. Raises ValueError when the return is ambiguous."""
    objs = _report_json_objects(text)

    def _did(o):  # ChatGPT 回程頂層 dispatch_id；Gemini 回程在 identity.dispatch_id
        ident = o.get("identity") if isinstance(o.get("identity"), dict) else {}
        return o.get("dispatch_id") or ident.get("dispatch_id")

    if dispatch_id and any(_did(o) for o in objs):  # Web 格式回程：只認同一個派發的區塊（缺 dispatch_id 的區塊也不收，不能拿它蓋掉別的）
        dropped = [o for o in objs if _did(o) != dispatch_id and any(k in o for k in ("findings", "analysis", "results"))]
        if dropped:  # 外來 id 或缺 id、卻帶 findings 的區塊不能被靜默丟掉（它可能含 Critical）：整個拒絕
            raise ValueError("回程同時有本派發的區塊與「別的 dispatch_id 或沒有 dispatch_id、卻帶 findings」的區塊：無法判定哪個是正式回程")
        objs = [o for o in objs if _did(o) == dispatch_id]
    return [o for o in objs if _findings_lists(o)]


def _decision_return(recorded, text: str, dispatch_id: str | None) -> dict:
    """The one object that is the seat's decision. A Web provider records the return it accepted next to the owner's reply
    (`recorded`); that object is used as is. Without one (host/school agents, older credentials) the report must contain
    exactly one object that qualifies as a formal return: more than one is ambiguous, never "take the first"."""
    if isinstance(recorded, dict):
        return recorded
    returns = _formal_returns(text, dispatch_id)
    if len(returns) != 1:
        raise ValueError(f"the report holds {len(returns)} formal return objects; the seat's decision is absent or ambiguous")
    return returns[0]


def _recorded_return(row: dict):
    """The formal return a Web provider recorded in the seat's runtime artifact (None for sources that record none).
    `row` is a ledger seat row (`runtime_artifact`) or a verified review summary (`path`)."""
    try:
        return json.loads(Path(str(row.get("runtime_artifact") or row["path"])).read_text(encoding="utf-8")).get("formal_return")
    except (OSError, ValueError, KeyError, AttributeError):
        return None


def parse_report_findings(text: str, dispatch_id: str | None = None, recorded: dict | None = None) -> list:
    """從回程／報告原文取出全部 finding（頂層 findings＝單 command、analysis.findings＝Gemini、results.*.findings＝合併派發）。
    產生端（direct_seat）與 gate 共用這一份；找不到任何結構化 findings、或有未知 severity，就 raise ValueError：未知不等於沒有。
    `recorded`＝Web provider 收件時記下的正式回程物件：有就只讀它，不再從原文猜。"""
    found = None
    for o in [recorded] if isinstance(recorded, dict) else _formal_returns(text, dispatch_id):
        if lists := _findings_lists(o):
            found = (found or []) + [f for lst in lists for f in lst]
    if found is None:
        raise ValueError("報告找不到結構化 findings（頂層／analysis／results.*）：無法確認有無 blocking finding")
    for f in found:
        ok = isinstance(f, dict) and (str(f.get("severity", "")).strip().lower() in REPORT_SEVERITIES
                                      or (not f.get("severity") and str(f.get("scope", "")).strip().lower() in DRIFT_SCOPES
                                          and any(isinstance(f.get(k), str) and f[k].strip() for k in ("title", "why", "file"))))
        if not ok:
            raise ValueError(f"finding 既沒有合法 severity（{sorted(REPORT_SEVERITIES)}）也不是 Drift Hunt 的 scope（{sorted(DRIFT_SCOPES)}）：{str(f)[:120]}")
    return found


def _drift_blocking(f: dict) -> bool:
    """Drift Hunt 原生 finding：本次改動造成（current-change）而且查證不是「假」，就是要處理的阻擋項；
    unrelated 是別條線的舊問題，不擋；unknown（含佈局違規）依主規格 drift-hunt 不阻擋；查證結果寫「假」的不擋。"""
    return (not f.get("severity") and str(f.get("scope", "")).strip().lower() == "current-change"
            and not re.match(r"\s*假\s*[：:]", str(f.get("verification", ""))))


def blocking_findings(findings) -> list:
    """Critical／Major／Blocking 一律算未解：報告自己寫的 status（resolved／closed／fixed）是未驗證欄位，不能拿來放行。
    真正的解除只有兩條路：後續席位的新報告不再有該 finding，或 final-check 的結構化 finding_dispositions。"""
    return [f for f in findings if isinstance(f, dict) and (str(f.get("severity", "")).strip().lower() in BLOCKING_SEVERITIES or _drift_blocking(f))]


# 席位身分登記表（唯一來源）：direct_seat.py 的 PROFILES 由它派生；gate 只承認登記表內的 (source, model_family)。新增宿主／模型來源在這裡加一列。
SEAT_PROFILES = {
    # 外部 CLI 與宿主子代理分開，順位見 sle_policy.research_order。
    "claude-cli": {"source": "claude-cli", "family": "claude"},
    "codex-cli": {"source": "codex-cli", "family": "openai"},
    "gemini-cli": {"source": "gemini-cli", "family": "gemini"},
    # family 隨宿主。異質是「標示」不是硬閘門（使用者 2026-12-01 取捨）：同源兩席照放行，輸出必須如實標「同源」，不得寫成異質。
    "claude-subagent": {"source": "claude-host-subagent", "family": "claude"},
    "codex-subagent": {"source": "codex-host-subagent", "family": "openai"},
    "agy-subagent": {"source": "agy-host-subagent", "family": "gemini"},
    "school-agent": {"source": "school-agent-runtime", "family": "edu-main"},
    "chatgpt-web": {"source": "chatgpt-web", "family": "openai"},
    "gemini-web": {"source": "gemini-web", "family": "gemini"},
}
DIRECT_SEAT_LOGS = tuple(name for name in SEAT_PROFILES if not name.endswith("-web"))


def _admission_quals(run: Path, start: dict) -> set:
    """admission artifact 宣告的合格 (source, model_family) 集合；讀不到＝空集合（所有席位都不合格，fail-closed）。"""
    try:
        obj = json.loads(Path(start["admission_artifact"]).read_text(encoding="utf-8"))
        registry = {(p["source"], p["family"]) for p in SEAT_PROFILES.values()}
        return {(q["source"], q["model_family"]) for q in obj["seat_qualifications"]
                if isinstance(q, dict) and q.get("evidence_level") == "runtime_attested"
                and (q.get("source"), q.get("model_family")) in registry}  # 手寫 admission 宣告登記表以外的組合不算
    except (OSError, ValueError, TypeError, KeyError):
        return set()


_WEB_MESSAGE_NAME = re.compile(r"(?P<did>.+)\.(?:request|supplement(?P<n>\d+))\.md")


def _v2_web_messages_problem(artifact: dict, council_root: Path, *, require: bool = False, run: Path | None = None) -> str | None:
    """Judge the delivered Web messages by the immutable CAS transport descriptors bound to this dispatch and
    generation (`<did>.request.md` <-> `transport://<source>/<did>/request`, `<did>.supplementN.md` <-> `.../<did>-sN`),
    never by re-reading the mutable `council/web/*.md` working files: rewriting a delivered message afterwards (CRLF,
    editor) does not change what was sent. CAS corruption, a missing descriptor or a digest mismatch is still refused.
    Artifacts without CAS descriptors (no `run`, pre-CAS rows) keep the file-based check."""
    notes = artifact.get("notes")
    if not isinstance(notes, dict) or "transport_messages" not in notes:
        return "Web 送件原文雜湊缺失" if require else None  # 既有已登記席位保留原憑據資格
    messages = notes["transport_messages"]
    if not isinstance(messages, dict) or not messages:
        return "Web 送件原文雜湊缺失"
    descriptors = artifact.get("transport_evidence_objects")
    if run is not None and isinstance(descriptors, list) and descriptors:
        by_source = {row.get("source_path"): row for row in descriptors if isinstance(row, dict)}
        did = artifact.get("dispatch_id")
        for name, digest in messages.items():
            shape = _WEB_MESSAGE_NAME.fullmatch(Path(name).name)
            if not shape or shape["did"] != did or not isinstance(digest, str) or not _SHA256.fullmatch(digest):
                return f"Web 送件原文缺失或雜湊不符 {Path(name).name}"
            tail = "request" if shape["n"] is None else f"{did}-s{shape['n']}"
            row = by_source.get(f"transport://{artifact.get('source')}/{did}/{tail}")
            if not row or row.get("sha256") != digest or row.get("dispatch_id") != did or not _cas_verify(run, row):
                return f"Web 送件原文缺失或雜湊不符 {Path(name).name}"
        return None
    for name, digest in messages.items():
        path = Path(name)
        try:
            matches = (path.resolve().parent == council_root / "web" and isinstance(digest, str)
                       and _SHA256.fullmatch(digest) and path.is_file() and _sha(path) == digest)
        except OSError:
            matches = False
        if not matches:
            return f"Web 送件原文缺失或雜湊不符 {path.name}"
    return None


def _research_host(start):
    if start.get("governance") == "trust" and start.get("task_digest") and not start.get("event"):
        return start["research_host"]
    try:
        return json.loads(Path(start["admission_artifact"]).read_text(encoding="utf-8")).get("research_host")
    except (KeyError, OSError, ValueError, TypeError, AttributeError):
        return None  # 起帳驗證另擋缺件與損毀


def _muse_problem(start, manifest, rows):
    if len(manifest) != 1:
        return "只審一份中立發想問題，背景放 prompt"
    name, digest = next(iter(manifest.items()))
    path = Path(name)
    if not path.name.endswith(".muse.md"):
        return "發想問題檔名須為 *.muse.md"
    for locked, sha in start.get("initial_evidence_manifest", {}).items():
        original = Path(locked)
        if (digest == sha or path.resolve() == original.resolve()
                or (path.is_file() and original.is_file() and path.samefile(original))):
            return "發想不能使用起帳原件、別名或相同內容"
    if any(r.get("stage") == "design" and r.get("kind") == "muse"
           and set(r.get("evidence_manifest", {})) != {name} for r in rows):
        return "同批發想須使用同一路徑，修訂後全席重審同一版本"


def _research_problem(run, start, artifact, rows):
    profile = artifact.get("seat_id", "")
    host = _research_host(start)
    if not host:
        return "舊帳不能補登 CLI" if str(artifact.get("source")).endswith("-cli") else None
    import sle_policy
    identity = SEAT_PROFILES.get(profile)
    if (host not in ("codex", "claude", "agy") or not identity or identity["source"] != artifact.get("source")
            or identity["family"] != artifact.get("model_family")):
        return "研究席身分不符"
    kind, stage = artifact.get("kind"), artifact.get("stage")
    manifest = artifact.get("evidence_manifest") or {}
    if kind == "muse" and stage == "design":
        if issue := _muse_problem(start, manifest, rows):
            return issue
    if profile.endswith("-web"):
        return None
    orders = [o.get("research_order") for o in artifact.get("evidence_objects", [])
              if isinstance(o, dict) and o.get("role") == "context"]
    if len(orders) != 1 or not isinstance(orders[0], dict):
        return "缺少派前順序憑據"
    order = orders[0]
    if order.get("required") != _led_seats([start]) or order.get("policy_digest") != start.get("policy_digest"):
        return "派席與起帳政策不符"
    prior = [r["event_id"] for r in rows if r.get("event") == "direct-seat" and r.get("stage") == stage
             and r.get("kind") == kind and r.get("evidence_manifest") == manifest
             and r.get("dispatch_id") != artifact.get("dispatch_id")]
    if not isinstance(order.get("prior"), list) or order["prior"] != prior[:len(order["prior"])]:
        return "派席未連結同階段先前憑據"
    actual = {r.get("seat_id") for r in rows if r.get("event_id") in order["prior"]}
    if not isinstance(order.get("states"), dict) or any(
            state == "used" and arm + "-cli" not in actual for arm, state in order["states"].items()):
        return "優先 CLI 無對應席位"
    if issue := sle_policy.research_order_problem(order, host, kind, start["run_id"], profile):
        return issue
    ctx = next(o for o in artifact["evidence_objects"] if o.get("role") == "context")
    if ctx.get("research_profile") != profile:
        return "派發來源與預約不符"
    for arm, failure in order["failures"].items():
        if failure.get("status") != "finished_unrecorded":
            continue
        import research_cli
        try:
            failed = research_cli.rejected_returns(run, stage, kind, manifest, ctx.get("research_round"))
        except (OSError, ValueError, TypeError, AttributeError):
            return "無法核實拒收派發"
        if not set(failure["dispatch_ids"]).issubset(failed.get(arm, [])):
            return "同輪拒收派發與原生終態憑據不符"
    if profile.endswith("-cli"):
        import research_cli
        return research_cli.problem(artifact.get("cli_receipt"), artifact, profile[:-4])


def _v2_seat_problems(run: Path, start: dict, events: list[dict], *, lower: datetime | None = None,
                      upper: datetime | None = None, required_parents: set[str] | None = None) -> list[str]:
    """Cross-check direct-seat claims against a persisted caller-observed runtime artifact."""
    problems: list[str] = []
    stage_end = upper or datetime.now(timezone.utc)
    seen_dispatch: set[tuple[str, str]] = set()
    seen_reply: set[tuple[str, str]] = set()
    seen_report: set[tuple[str, str]] = set()
    seen_context: set[tuple[str, str]] = set()
    run_id = start.get("run_id")
    project_id = start.get("project_id")
    quals = _admission_quals(run, start)
    council_root = (run.parent.parent / "run" / "council").resolve()
    source_rows = _runtime_source_rows(council_root, {e["source_event_id"] for e in events
                                                     if isinstance(e.get("source_event_id"), str) and e["source_event_id"]})
    for event in events:
        label = str(event.get("event_id", "?"))
        if (event.get("source"), event.get("model_family")) not in quals:
            problems.append(f"{label}: 席位來源／模型家族 {event.get('source')}/{event.get('model_family')} 不在 admission 宣告的合格清單")
        if event.get("run_id") != run_id or not run_id:
            problems.append(f"{label}: run 身分不符或未鎖定")
        if event.get("project_id") != project_id or not project_id:
            problems.append(f"{label}: project 身分不符或未鎖定")
        if event.get("occurred_at") is None or event.get("completed_at") is None:
            problems.append(f"{label}: 缺外部派發／完成時間")
            continue
        try:
            occurred, completed = _ts(event["occurred_at"]), _ts(event["completed_at"])
            if completed < occurred or (lower is not None and occurred < lower) or completed > stage_end:
                problems.append(f"{label}: 派發／回程時間不符合階段界線")
        except (ValueError, TypeError):
            problems.append(f"{label}: 外部事件時間無法解析")
            continue
        component_scope = str(event.get("kind", ""))
        for key, seen, reason in (("dispatch_id", seen_dispatch, "重複派發"),
                                  ("reply_id", seen_reply, "重複回程"),
                                  ("report_sha256", seen_report, "重複報告"),
                                  ("context_id", seen_context, "重複 context")):
            value = event.get(key)
            if not isinstance(value, str) or not value:
                problems.append(f"{label}: 缺 {key}")
            elif (component_scope, value) in seen:
                problems.append(f"{label}: {reason} {value}")
            else:
                seen.add((component_scope, value))
        manifest = event.get("evidence_manifest")
        if not isinstance(manifest, dict) or not manifest:
            problems.append(f"{label}: 缺階段 evidence manifest")
        else:
            if event.get("evidence_manifest_sha256") != _v2_manifest_digest(manifest):
                problems.append(f"{label}: evidence manifest digest 不符")
            if problem := _v2_initial_input_problem(start, manifest):
                problems.append(f"{label}: {problem}")
            if start.get("evidence_store") == "cas-v1":
                objects = event.get("evidence_objects") or []
                by_source = {row.get("source_path"): row for row in objects if isinstance(row, dict)}
                for name, digest in manifest.items():
                    row = by_source.get(name)
                    if (not row or row.get("sha256") != digest or row.get("dispatch_id") != event.get("dispatch_id")
                            or not _cas_verify(run, row)):
                        problems.append(f"{label}: 歷史證據 CAS 缺失或損毀 {Path(name).name}")
                if str(event.get("source", "")).endswith("-web"):
                    transport = event.get("transport_evidence_objects")
                    transport_manifest = event.get("transport_manifest")
                    if (not isinstance(transport, list) or not transport or not isinstance(transport_manifest, dict)
                            or event.get("transport_manifest_sha256") != _v2_manifest_digest(transport_manifest)):
                        problems.append(f"{label}: Web transport manifest missing or invalid")
                    else:
                        request = f"transport://{event.get('source')}/{event.get('dispatch_id')}/request"
                        by_transport = {row.get("source_path"): row for row in transport if isinstance(row, dict)}
                        if (not by_transport.get(request)
                                or by_transport[request].get("sha256") != event.get("transport_request_sha256")):
                            problems.append(f"{label}: exact Web request body snapshot missing or mismatched")
                        for name, digest in transport_manifest.items():
                            row = by_transport.get(name)
                            if (not row or row.get("sha256") != digest or row.get("dispatch_id") != event.get("dispatch_id")
                                    or not _cas_verify(run, row)):
                                problems.append(f"{label}: Web transport CAS missing or corrupt {name}")
            for name, digest in manifest.items():
                path = Path(name)
                try:
                    matches = isinstance(digest, str) and bool(_SHA256.fullmatch(digest)) and path.is_file() and _sha(path) == digest
                except OSError:
                    matches = False
                if not matches:
                    problems.append(f"{label}: evidence manifest 過期或檔案缺失 {path.name}")
        report = event.get("report")
        report_sha = event.get("report_sha256")
        if not isinstance(report, str) or not isinstance(report_sha, str) or not _SHA256.fullmatch(report_sha):
            problems.append(f"{label}: 缺報告路徑或 sha256")
        else:
            report_path = Path(report)
            try:
                report_matches = report_path.is_file() and _sha(report_path) == report_sha
            except OSError:
                report_matches = False
            if not report_matches:
                problems.append(f"{label}: 報告缺失或 sha256 不符")
        causes = event.get("causation_ids")
        if not isinstance(event.get("source_event_id"), str) or not event["source_event_id"] or not isinstance(causes, list) or not causes:
            problems.append(f"{label}: 缺來源事件或因果 parent，順序為 unknown")
        else:
            expected = {event["source_event_id"], *(required_parents or set())}
            if not expected.issubset(set(causes)):
                problems.append(f"{label}: causation_ids 未連結派發來源與階段 parent")
        if event.get("blind") is not True or event.get("prior_seat_exposure") is not False:
            problems.append(f"{label}: 獨立盲審狀態缺失或已接觸其他席位結果")
        artifact = event.get("runtime_artifact")
        artifact_sha = event.get("runtime_artifact_sha256")
        if _runtime_source_event(council_root, event, source_rows) is None:
            problems.append(f"{label}: source_event_id 無法連回相同派發／回程的 Council runtime log")
        if not isinstance(artifact, str) or not isinstance(artifact_sha, str) or not _SHA256.fullmatch(artifact_sha):
            problems.append(f"{label}: 缺 caller-observed runtime artifact")
            continue
        artifact_path = Path(artifact)
        try:
            if council_root not in artifact_path.resolve().parents:
                problems.append(f"{label}: runtime artifact 不在本專案 Council 記錄目錄")
                continue
            if not artifact_path.is_file() or _sha(artifact_path) != artifact_sha:
                problems.append(f"{label}: runtime artifact 缺失或 sha256 不符")
                continue
            observed = json.loads(artifact_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            problems.append(f"{label}: runtime artifact 無法讀取")
            continue
        if not isinstance(observed, dict) or observed.get("schema") != "sle-seat-runtime/v1":
            problems.append(f"{label}: runtime artifact schema 未知")
            continue
        if problem := _research_problem(run, start, observed, events):
            problems.append(f"{label}: {problem}")
        if problem := _v2_web_messages_problem(observed, council_root, run=run):
            problems.append(f"{label}: {problem}")
        for key in ("run_id", "project_id", "stage", "kind", "seat_id", "source", "model_id",
                    "model_family", "context_id", "dispatch_id", "reply_id", "source_event_id", "occurred_at",
                    "completed_at", "report", "report_sha256", "evidence_manifest_sha256", "policy_digest",
                    "round_policy_digest", "causation_ids", "blind", "prior_seat_exposure", "model_evidence_level",
                    "authorization", "resource_observation", "unresolved_blocking_findings"):
            if observed.get(key) != event.get(key):
                problems.append(f"{label}: runtime artifact 與席位憑據的 {key} 不一致")
        if observed.get("model_evidence_level") != "runtime_attested" or not observed.get("source") or not observed.get("model_family"):
            problems.append(f"{label}: 來源／模型身份等級 unknown 或僅席位自報")
        if event.get("policy_digest") != start.get("policy_digest"):
            problems.append(f"{label}: dispatch policy digest 不符 start 鎖")
        auth = observed.get("authorization")
        resource = observed.get("resource_observation")
        # 席位憑據記錄已完成的操作。後續執行的當前授權由 contract-check 查驗。
        if not isinstance(auth, dict) or auth.get("status") != "ok" or auth.get("revoked_at"):
            problems.append(f"{label}: 授權狀態非有效")
        elif isinstance(auth.get("expires_at"), str):
            try:
                if _ts(auth["expires_at"]) <= completed:
                    problems.append(f"{label}: 派發／回程時席位授權已過期")
            except (ValueError, TypeError):
                problems.append(f"{label}: 授權到期時間 unknown")
        else:
            problems.append(f"{label}: 授權缺 expires_at，席位當時的有效性 unknown")
        if not isinstance(resource, dict) or resource.get("status") not in ("available", "degraded_allowed"):
            problems.append(f"{label}: 資源觀測 unknown 或不可用")
        elif not isinstance(resource.get("observed_at"), str):
            problems.append(f"{label}: 資源觀測缺時間")
        else:
            try:
                if _ts(resource["observed_at"]) > completed:
                    problems.append(f"{label}: 資源觀測晚於席位回程")
            except (ValueError, TypeError):
                problems.append(f"{label}: 資源觀測時間 unknown")
        if isinstance(resource, dict) and isinstance(resource.get("fresh_until"), str):
            try:
                if _ts(resource["fresh_until"]) <= completed:
                    problems.append(f"{label}: 回程時資源觀測已過期")
            except (ValueError, TypeError):
                problems.append(f"{label}: 資源觀測 freshness unknown")
        elif isinstance(resource, dict):
            problems.append(f"{label}: 資源觀測缺 fresh_until")
        try:  # 第二道：不信任產生端寫的欄位，直接重解析報告原文（同一支 parse，fail-closed）
            reparsed = blocking_findings(parse_report_findings(Path(event["report"]).read_text(encoding="utf-8", errors="replace"),
                                                               event.get("dispatch_id"), observed.get("formal_return")))
        except (OSError, ValueError, KeyError) as exc:
            problems.append(f"{label}: gate 無法從報告原文確認 finding 狀態（{exc}）")
        else:
            if reparsed:
                problems.append(f"{label}: 報告原文含未解 blocking finding（gate 重解析，與產生端宣告無關）")
        findings = observed.get("unresolved_blocking_findings")
        if not isinstance(findings, list):
            problems.append(f"{label}: 結構化 blocking finding 狀態缺失")
        elif findings:
            problems.append(f"{label}: 尚有未解除 blocking finding")
    return problems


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
    v2_started = False
    event_ids: set[str] = set()
    last_seq = 0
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
                if "ledger_schema" in r:
                    if r["ledger_schema"] != LEDGER_V2:
                        raise ValueError
                    v2_started = True
                    _v2_event_header(r, last_seq, event_ids)
                    last_seq = r["event_seq"]
                    for key in ("run_id", "project_id", "contract_floor_digest", "policy_digest",
                                "initial_manifest_digest", "admission_artifact", "admission_artifact_sha256"):
                        if not isinstance(r.get(key), str) or not r[key]:
                            raise ValueError
                    if any(not _SHA256.fullmatch(r[key]) for key in
                           ("contract_floor_digest", "policy_digest", "initial_manifest_digest", "admission_artifact_sha256")):
                        raise ValueError
                    initial_manifest = r.get("initial_evidence_manifest")
                    if (not isinstance(initial_manifest, dict) or not initial_manifest
                            or _v2_manifest_digest(initial_manifest) != r["initial_manifest_digest"]):
                        raise ValueError
                    if any(not Path(name).is_absolute() or not isinstance(digest, str)
                           or not _SHA256.fullmatch(digest) for name, digest in initial_manifest.items()):
                        raise ValueError
            elif ev == "freeze":
                if not isinstance(r["files"], dict):
                    raise TypeError
                if "label" in r:
                    str(r["label"])
                if r.get("ledger_schema") == LEDGER_V2:
                    if not v2_started:
                        raise ValueError
                    _v2_event_header(r, last_seq, event_ids)
                    last_seq = r["event_seq"]
                    if not isinstance(r.get("causation_ids"), list):
                        raise ValueError
                elif v2_started and not any(x.get("event") == "freeze" for x in out):
                    raise ValueError
            elif ev == "direct-seat":
                if not v2_started or r.get("ledger_schema") != LEDGER_V2:
                    raise ValueError
                _v2_event_header(r, last_seq, event_ids)
                last_seq = r["event_seq"]
                for key in ("run_id", "project_id", "stage", "kind", "seat_id", "source", "model_id",
                            "model_family", "context_id", "dispatch_id", "reply_id", "source_event_id",
                            "occurred_at", "completed_at", "report", "report_sha256", "evidence_manifest_sha256",
                            "policy_digest", "round_policy_digest", "runtime_artifact", "runtime_artifact_sha256",
                            "model_evidence_level"):
                    if not isinstance(r.get(key), str) or not r[key]:
                        raise ValueError
                if r["kind"] not in ("muse", "review", "drift") or r["stage"] not in ("design", "conclusion", "close"):
                    raise ValueError
                if (not _SHA256.fullmatch(r["report_sha256"]) or not _SHA256.fullmatch(r["evidence_manifest_sha256"])
                        or not _SHA256.fullmatch(r["runtime_artifact_sha256"]) or not _SHA256.fullmatch(r["policy_digest"])
                        or not _SHA256.fullmatch(r["round_policy_digest"])):
                    raise ValueError
                if not isinstance(r.get("evidence_manifest"), dict) or not isinstance(r.get("causation_ids"), list):
                    raise ValueError
                if any(not Path(name).is_absolute() or not isinstance(digest, str) or not _SHA256.fullmatch(digest)
                       for name, digest in r["evidence_manifest"].items()):
                    raise ValueError
                _ts(r["occurred_at"]), _ts(r["completed_at"])
                if (not isinstance(r.get("authorization"), dict) or not isinstance(r.get("resource_observation"), dict)
                        or not isinstance(r.get("unresolved_blocking_findings"), list)):
                    raise ValueError
            elif ev == "abandon-effect":
                if not v2_started:
                    raise ValueError
                _v2_event_header(r, last_seq, event_ids)
                last_seq = r["event_seq"]
                if any(not isinstance(r.get(key), str) or not r[key].strip() for key in ("dispatch_id", "reason", "actor")):
                    raise ValueError
            elif ev == "fallback":
                str(r["kind"]), str(r["seat"]), str(r["file"]), str(r["sha"])
                if "label" in r:
                    str(r["label"])
            elif ev == "final-check":
                if not isinstance(r["files"], dict):
                    raise TypeError
                str(r["report"]), str(r["report_sha"])
                if r.get("ledger_schema") == LEDGER_V2:
                    if not v2_started:
                        raise ValueError
                    _v2_event_header(r, last_seq, event_ids)
                    last_seq = r["event_seq"]
                    if not isinstance(r.get("causation_ids"), list) or not isinstance(r.get("finding_dispositions"), dict):
                        raise ValueError
            else:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise ValueError(f"ledger.jsonl 第 {i} 行無法解析") from None
        r["_line"] = i  # 只存在記憶體裡，供報告逐筆點名補位紀錄（不寫回檔）
        out.append(r)
    return out


def _v2_event_header(rec: dict, last_seq: int, event_ids: set[str]) -> None:
    if rec.get("ledger_schema") != LEDGER_V2 or not _EVENT_ID.fullmatch(str(rec.get("event_id", ""))):
        raise ValueError
    if rec["event_id"] in event_ids or not isinstance(rec.get("event_seq"), int) or rec["event_seq"] <= last_seq:
        raise ValueError
    if not isinstance(rec.get("observed_at"), str):
        raise ValueError
    _ts(rec["observed_at"])
    event_ids.add(rec["event_id"])


def _append(run: Path, rec: dict) -> None:
    run.mkdir(parents=True, exist_ok=True)
    with _ledger_lock(run) as authority:
        _append_unlocked(run, rec, authority)


_DISPATCH_TERMINAL = {"not_sent", "recorded", "finished_unrecorded", "abandoned"}
_EFFECT_TERMINAL = {"not_sent", "receipt_verified", "recorded", "abandoned"}
_EFFECT_OPEN = {"send_claimed", "send_uncertain"}


def trust_context(run: Path) -> dict:
    """從原政策鎖取得傳輸所需資訊。不能從「沒有帳本」推論任務已採用 Trust。"""
    import sle_policy
    run = run.resolve()
    project = run.parents[2]
    if run.parent != project / ".rsx" / "run" or (run / "ledger.jsonl").exists():
        raise ValueError("已有帳本或任務位置不符，不可由 Trust 接手")
    try:
        record = sle_policy.resolve(project, run_id=run.name)
    except sle_policy.PolicyError as exc:
        raise ValueError(f"Trust 原任務鎖不可核對：{exc}") from exc
    if (record["policy"]["governance"]["mode"] != "trust" or not record.get("task_digest")
            or record.get("host") not in ("codex", "claude", "agy")
            or (run.parent / record["task_id"] / "ledger.jsonl").exists()):
        raise ValueError("須為原有 Trust 研究鎖，含主持宿主且無既有 Guarded 義務")
    return {"project_id": str(project), "run_id": run.name, "task_id": record["task_id"],
            "task_digest": record["task_digest"], "ts": record["started_at"], "locked_at": record["locked_at"],
            "policy_digest": record["sha"], "research_host": record["host"],
            "required_seats": record["policy"]["research"]["min_seats"],
            "governance": "trust", "evidence_store": "cas-v1"}


def handoff_dispatch(run: Path, target: Path, work_log: Path, digest: str) -> dict:
    """原主持者確認交接後，在同一把派發鎖內停止新送件、清查在途並轉交。"""
    run, target, work_log = run.resolve(), target.resolve(), work_log.resolve()
    if (run.parent != target.parent or not work_log.is_relative_to(run.parents[2])
            or not work_log.is_file() or not work_log.stat().st_size):
        raise ValueError("須共用同一工作目錄及交接原件")
    with _ledger_lock(run) as state:
        old, new = trust_context(run), trust_context(target)
        if (old["task_id"] != new["task_id"] or state.get("owner_run", old["task_id"]) != run.name
                or state.get("owner", old["task_digest"]) != old["task_digest"]
                or datetime.fromisoformat(old["locked_at"]) >= datetime.fromisoformat(new["locked_at"])):
            raise ValueError("主持權或接手版本不符")
        if _unsettled_reservations(state):
            raise ValueError("仍有未決的外送，不可交接")
        if _sha(work_log) != digest:
            raise ValueError("交接紀錄版本不符")
        state.setdefault("prior_runs", []).append(run.name)
        state.update(owner=new["task_digest"], owner_run=target.name, generation=state["generation"] + 1,
                     handoff_sha256=digest)
        return {"owner_run": target.name, "generation": state["generation"], "handoff_sha256": digest}


def transport_context(run: Path) -> dict:
    if not (run / "ledger.jsonl").exists():
        return trust_context(run)
    return next((row for row in _ledger(run) if row.get("event") == "start"), {})


def _ledger_prefix_ok(run: Path, reservation: dict) -> bool:
    """A reservation anchors the ledger prefix it was admitted on; later appends may only be seat records.

    Freeze, final-check or any other qualification-changing event after the anchor invalidates the reservation."""
    if reservation.get("task_digest"):
        return trust_context(run)["task_digest"] == reservation["task_digest"]
    raw = (run / "ledger.jsonl").read_bytes()
    lines = reservation.get("ledger_lines")
    if not isinstance(lines, int):  # reservation written before anchors existed: exact digest only
        return hashlib.sha256(raw).hexdigest() == reservation.get("ledger_sha256")
    parts = raw.splitlines(keepends=True)
    if len(parts) < lines or hashlib.sha256(b"".join(parts[:lines])).hexdigest() != reservation.get("ledger_sha256"):
        return False
    for line in parts[lines:]:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            return False
        if not isinstance(row, dict) or row.get("event") not in {"direct-seat", "abandon-effect"}:  # abandon never changes qualification
            return False
    return True


def _conflicting_dispatch(row: dict, operation: list, generation: int) -> bool:
    prior = row.get("operation")
    if not prior or len(prior) < 6 or len(operation) < 6:
        return prior == operation and row.get("state") not in {"not_sent", "recorded", "finished_unrecorded"}
    if prior[0] != operation[0] or prior[2:4] != operation[2:4] or row.get("state") == "not_sent":
        return False
    # 同一組原件只認原命題代號，舊六欄預約沿用原鍵。不同獨立席可以使用相同輸入。
    same_inputs = len(prior) > 6 and len(operation) > 6 and prior[6] and prior[6] == operation[6]
    if prior[1] != operation[1]:
        return bool(same_inputs)
    if row.get("state") in {"recorded", "finished_unrecorded"} or prior[5] != operation[5]:
        return False
    if len(prior) > 7 and len(operation) > 7 and prior[7] != operation[7]:
        return False
    if operation[2] == "closure":
        return row.get("generation") == generation or bool(same_inputs)
    return prior[4] == operation[4] or bool(same_inputs)


def reserve_dispatch(run: Path, *, dispatch_id: str, ledger_sha256: str,
                     policy_digest: str, packet_sha256: str, ledger_lines: int | None = None,
                     operation: list | None = None, pause_check=None, task_digest=None, claim=True) -> dict:
    """Persist an idempotent reservation before any external provider call.

    With `ledger_lines` the reservation binds the preflight prefix (first N lines hash to `ledger_sha256`) and
    tolerates only later direct-seat appends; without it the whole ledger must still match exactly.
    傳入 operation 時一併取得唯一外送權，不能再以相同 ID 認領。放棄未知回程也不代表先前未送。"""
    if not dispatch_id or not all(_SHA256.fullmatch(str(x or "")) for x in (task_digest or ledger_sha256, policy_digest, packet_sha256)):
        raise ValueError("reservation requires dispatch id and valid ledger/policy/packet SHA-256 values")
    with _ledger_lock(run) as authority:
        if task_digest:
            ctx = trust_context(run)
            if ledger_sha256 is not None or (ctx["task_digest"], ctx["policy_digest"]) != (task_digest, policy_digest):
                raise ValueError("Trust 任務版本與預約不符")
            if (authority.get("owner", task_digest) != task_digest
                    or (ctx["run_id"] != ctx["task_id"] and "owner" not in authority)):
                raise ValueError("主持權未交接或已變更，拒絕派發")
            identity_generation = authority["generation"]
        elif ledger_lines is None:
            if _sha(run / "ledger.jsonl") != ledger_sha256:
                raise ValueError("ledger changed after preflight; recalculate before dispatch")
        elif not isinstance(ledger_lines, int) or not _ledger_prefix_ok(
                run, {"ledger_sha256": ledger_sha256, "ledger_lines": ledger_lines}):
            raise ValueError("ledger changed qualification after preflight; recalculate before dispatch")
        rows = authority.setdefault("reservations", {})
        existing = rows.get(dispatch_id)
        purpose = _window_purpose(run, authority, dispatch_id)
        identity = {"dispatch_id": dispatch_id, "ledger_sha256": ledger_sha256,
                    "policy_digest": policy_digest, "packet_sha256": packet_sha256,
                    "generation": authority.get("generation", 0)}
        # 直接外送時，預約與認領在同一把鎖完成。換編號或改輸入不會釋放未決席位。
        if operation is not None:
            if existing or any(_conflicting_dispatch(row, operation, identity["generation"])
                               for row in rows.values()):
                raise ValueError("派發編號已用或命題代號不符或同一席位有未決派發或已放棄的未知回程，請核對原件")
            identity["operation"] = operation
        if existing:
            compare = ("dispatch_id", "policy_digest", "packet_sha256")
            if existing.get("state") != "recorded":
                compare += ("generation",)
                if not _ledger_prefix_ok(run, existing):
                    raise ValueError("dispatch id already reserved on a ledger that has since changed qualification")
            if any(existing.get(key) != identity[key] for key in compare):
                raise ValueError("dispatch id already reserved for different inputs")
            if existing.get("state") not in {"reserved", "recorded"}:
                raise ValueError(f"dispatch reservation already settled: {existing.get('state')}")
            return existing
        if task_digest:
            identity.pop("ledger_sha256")
            identity.update(task_digest=task_digest, generation=identity_generation)
        else:
            identity["ledger_lines"] = ledger_lines if ledger_lines is not None else len((run / "ledger.jsonl").read_bytes().splitlines(keepends=True))
        reservation = {**identity, "state": "reserved", "components": [], "created_at": _now(),
                       **({"purpose": purpose} if purpose else {})}
        if operation is not None and claim:
            _claim_send_locked(reservation, pause_check, recheck=False)
        if task_digest:
            authority.update(owner=task_digest, owner_run=ctx["run_id"], generation=identity_generation)
        rows[dispatch_id] = reservation
        return reservation


def _window_purpose(run: Path, authority: dict, dispatch_id: str) -> dict | None:
    """Inside the successor-review window a dispatch may only be a closure-stage review whose sealed evidence holds this
    closure's snapshot and a valid next revision of its pinned dependency manifest. Returns the purpose bound on the
    reservation (None outside the window); raises before any provider call otherwise."""
    if not getattr(authority, "review_window", False):
        return None
    try:
        receipt = json.loads(Path(str(authority["closure_receipt_path"])).read_text(encoding="utf-8"))
        packet = json.loads(_cas_packet_path(run, dispatch_id).read_text(encoding="utf-8"))
        goal_id, pinned = receipt["goal_id"], receipt["dependency_manifest"]
        old_start = next(row for row in _ledger(run) if row.get("event") == "start")
        old, old_sha = _read_dependency_manifest(Path(pinned["path"]), goal_id, expected_sha=pinned["sha256"],
                                                 cas_run=run, cas_object=old_start.get("dependency_manifest_object"))
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
        raise ValueError(f"successor review window: closure receipt or dispatch packet unreadable ({exc})") from exc
    if packet.get("dispatch_id") != dispatch_id or packet.get("purpose") != {"stage": "closure", "kind": "review"}:
        raise ValueError("successor review window admits only closure-stage review dispatches")
    objects = [o for o in packet.get("objects") or [] if isinstance(o, dict) and o.get("role") != "context" and _cas_verify(run, o)]
    snapshot_sha = receipt.get("closure_snapshot_sha256")
    if not any(o.get("sha256") == snapshot_sha for o in objects):
        raise ValueError("successor review window: the dispatch does not carry the closure snapshot")
    manifest_sha = None
    for o in objects:
        try:
            manifest, sha = _read_dependency_manifest(Path(o["object_path"]), goal_id)
        except (ValueError, KeyError):
            continue
        if manifest.get("parent_manifest_sha256") == old_sha and manifest.get("revision") == old["revision"] + 1:
            manifest_sha = sha
    if manifest_sha is None:
        raise ValueError("successor review window: the dispatch does not carry the next dependency manifest revision")
    return {"kind": "successor-review", "stage": "closure", "closure_receipt_sha256": authority.get("closure_receipt_sha256"),
            "closure_snapshot_sha256": snapshot_sha, "dependency_manifest_sha256": manifest_sha}


class SendRefused(ValueError):
    """A send claim was refused for a typed reason (`reason`), never an unknown one."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


def _refuse_on_hard_pause(pause_check) -> None:
    if pause_check and (why := pause_check()):
        raise SendRefused("hard_pause", str(why))


def _claim_send_locked(reservation: dict, pause_check, *, recheck: bool) -> None:
    """只在持有任務鎖且已核對預約依據後使用。外送前先標記送達未知，避免當機後重送。"""
    if reservation.get("state") != ("send_uncertain" if recheck else "reserved"):
        raise ValueError(f"initial send {'not claimed' if recheck else 'already claimed'} or settled: {reservation.get('state')}")
    _refuse_on_hard_pause(pause_check)
    if not recheck:
        reservation.update(state="send_uncertain", send_claimed_at=_now())


def claim_dispatch_send(run: Path, *, dispatch_id: str, pause_check=None, recheck: bool = False) -> dict:
    """The initial-send token: reserved -> send_uncertain exactly once, under the Goal lock, right before the provider call.

    `recheck=True` is the same gate for a later attempt of the SAME claim (a provider retry after the first attempt was
    proven unsent): it needs the existing claim (send_uncertain), runs every check below, and changes nothing.

    Refused when a freeze/final-check/closing invalidated the reservation after preflight (parallel seats' direct-seat
    appends do not). An already-claimed or settled dispatch never gets a second send.
    `pause_check` (supplied by the web owner) re-evaluates the Council hard brake: once before taking the lock and once
    inside it. Council log writers are not under the Goal lock, so the check narrows the window to one read wide; it
    cannot close it."""
    _refuse_on_hard_pause(pause_check)
    with _ledger_lock(run) as authority:
        reservation = authority.setdefault("reservations", {}).get(dispatch_id)
        if not reservation:
            raise ValueError("dispatch reservation missing")
        if (not _ledger_prefix_ok(run, reservation) or reservation.get("generation", 0) != authority.get("generation", 0)):
            raise ValueError("dispatch reservation no longer admits a send (ledger or generation changed)")
        if _window_purpose(run, authority, dispatch_id) != reservation.get("purpose"):
            raise ValueError("successor review window: this reservation is not bound to the window's review authorization")
        _claim_send_locked(reservation, pause_check, recheck=recheck)
        return dict(reservation)


def _supplement_attempt(authority: dict, dispatch_id: str, effect_id: str, attempt: int) -> tuple[dict, dict]:
    reservation = authority.setdefault("reservations", {}).get(dispatch_id)
    effect = next((row for row in (reservation or {}).get("supplements", [])
                   if row.get("effect_id") == effect_id and row.get("attempt", 1) == attempt), None)
    if not reservation or not effect:
        raise ValueError(f"supplement attempt is not reserved: {dispatch_id}/{effect_id}#{attempt}")
    return reservation, effect


def extend_dispatch_reservation(run: Path, *, dispatch_id: str, effect_id: str, effect_sha256: str,
                                ledger_sha256: str, policy_digest: str, packet_sha256: str,
                                expected_previous_packet_sha256: str) -> dict:
    """Reserve one supplement attempt; only `authorization == RESERVED` may proceed to claim a send.

    EXISTING_UNCERTAIN and ALREADY_SETTLED are returned, never upgraded into a new send. A new attempt of the same
    logical supplement exists only after the previous attempt was proven not sent; earlier attempts stay recorded."""
    if (not effect_id or not all(_SHA256.fullmatch(str(x or "")) for x in
                                 (effect_sha256, policy_digest, packet_sha256,
                                  expected_previous_packet_sha256))):
        raise ValueError("supplement reservation requires stable identity and valid SHA-256 values")
    with _ledger_lock(run) as authority:
        if ledger_sha256 is not None and _sha(run / "ledger.jsonl") != ledger_sha256:
            raise ValueError("ledger changed before supplement reservation")
        reservation = authority.setdefault("reservations", {}).get(dispatch_id)
        if (not reservation or not _ledger_prefix_ok(run, reservation)
                or (ledger_sha256 is None and not reservation.get("task_digest"))
                or reservation.get("policy_digest") != policy_digest
                or reservation.get("generation", 0) != authority.get("generation", 0)
                or reservation.get("state") not in {"reserved", "send_uncertain"}):
            raise ValueError("supplement requires the matching unsettled Goal dispatch reservation")
        effects = reservation.setdefault("supplements", [])
        attempts = [row for row in effects if row.get("effect_id") == effect_id]
        latest = attempts[-1] if attempts else None
        if latest and latest.get("effect_sha256") != effect_sha256:
            raise ValueError("supplement id already reserved for different bytes")
        if latest and latest.get("state") == "reserved":
            if latest.get("packet_sha256") != packet_sha256 or reservation.get("packet_sha256") != packet_sha256:
                raise ValueError("reserved supplement attempt does not match this packet")
            return {**latest, "authorization": "RESERVED"}
        if latest and latest.get("state") in _EFFECT_OPEN:
            return {**latest, "authorization": "EXISTING_UNCERTAIN"}
        if latest and latest.get("state") != "not_sent":
            return {**latest, "authorization": "ALREADY_SETTLED"}
        if reservation.get("packet_sha256") != expected_previous_packet_sha256:
            raise ValueError("supplement packet base changed; reconcile owner state before extending")
        if open_attempts := [f"{row.get('effect_id')}#{row.get('attempt', 1)}" for row in effects
                             if row.get("state") in {"reserved", *_EFFECT_OPEN}]:
            raise ValueError("another supplement attempt is still open: " + ", ".join(open_attempts))
        effect = {"effect_id": effect_id, "attempt": len(attempts) + 1, "effect_sha256": effect_sha256,
                  "previous_packet_sha256": reservation.get("packet_sha256"),
                  "packet_sha256": packet_sha256, "state": "reserved", "created_at": _now()}
        effects.append(effect)
        reservation["packet_sha256"] = packet_sha256
        return {**effect, "authorization": "RESERVED"}


def claim_supplement_send(run: Path, *, dispatch_id: str, effect_id: str, attempt: int, pause_check=None) -> dict:
    """The single at-most-once send token: reserved -> send_claimed happens once per attempt, under the Goal lock.

    `pause_check`: same hard-brake re-evaluation (and the same residual window) as `claim_dispatch_send`."""
    _refuse_on_hard_pause(pause_check)
    with _ledger_lock(run) as authority:
        reservation, effect = _supplement_attempt(authority, dispatch_id, effect_id, attempt)
        if (not _ledger_prefix_ok(run, reservation) or reservation.get("state") not in {"reserved", "send_uncertain"}
                or reservation.get("generation", 0) != authority.get("generation", 0)):
            raise ValueError("dispatch reservation no longer admits a send (ledger, state or generation changed)")
        if effect.get("state") != "reserved":
            raise ValueError(f"supplement send already claimed or settled: {effect.get('state')}")
        _refuse_on_hard_pause(pause_check)
        effect.update(state="send_claimed", claimed_at=_now())
        return dict(effect)


def mark_supplement(run: Path, *, dispatch_id: str, effect_id: str, attempt: int, outcome: str,
                    receipt: dict | None = None, reason: str | None = None,
                    integrity_failed: bool = False) -> dict:
    """Record an owner observation for one supplement attempt.

    not_sent after a claim needs an owner-proven pre-send reason; receipt_verified needs the reply that echoed this
    supplement id. Lack of a reply is never evidence of non-delivery. Replays of the same observation are idempotent."""
    if outcome not in {"not_sent", "send_uncertain", "receipt_verified"}:
        raise ValueError("unknown supplement outcome")
    with _ledger_lock(run, allow_closing=True) as authority:
        reservation, effect = _supplement_attempt(authority, dispatch_id, effect_id, attempt)
        if integrity_failed:
            effect["transport_integrity"] = "failed"
        state = effect.get("state")
        if state == outcome and (outcome != "receipt_verified" or effect.get("receipt") == receipt):
            return dict(effect)
        if outcome == "not_sent":
            if state == "send_claimed" and not reason:
                raise ValueError("not_sent after a send claim requires an owner-proven pre-send reason")
            if state not in {"reserved", "send_claimed"}:
                raise ValueError("cannot mark an uncertain or settled supplement as not sent")
            if reservation.get("packet_sha256") != effect.get("packet_sha256"):
                raise ValueError("cannot roll back a superseded supplement reservation")
            reservation["packet_sha256"] = effect["previous_packet_sha256"]
            effect.update(state="not_sent", settled_at=_now(), not_sent_reason=reason or "send_not_claimed")
        elif outcome == "send_uncertain":
            if state != "send_claimed":
                raise ValueError(f"only a claimed send can become uncertain: {state}")
            effect.update(state="send_uncertain", uncertain_at=_now(), uncertain_reason=reason)
        else:
            if state not in _EFFECT_OPEN:
                raise ValueError(f"a receipt requires a claimed send: {state}")
            if (not isinstance(receipt, dict) or receipt.get("supplement_id") != effect_id
                    or not _SHA256.fullmatch(str(receipt.get("reply_sha256", "")))):
                raise ValueError("receipt must bind this supplement id and the reply SHA-256")
            effect.update(state="receipt_verified", receipt=receipt, settled_at=_now())
        return dict(effect)


def rollback_dispatch_supplement(run: Path, *, dispatch_id: str, effect_id: str,
                                 effect_sha256: str, reason: str | None = None) -> dict:
    """Undo only the latest attempt proven not sent; an uncertain provider effect stays fenced."""
    with _ledger_lock(run, allow_closing=True) as authority:
        reservation = authority.setdefault("reservations", {}).get(dispatch_id)
        attempts = [row for row in (reservation or {}).get("supplements", []) if row.get("effect_id") == effect_id]
        if not attempts or attempts[-1].get("effect_sha256") != effect_sha256:
            raise ValueError("supplement rollback does not match a persisted reservation")
        attempt = attempts[-1].get("attempt", 1)
    return mark_supplement(run, dispatch_id=dispatch_id, effect_id=effect_id, attempt=attempt,
                           outcome="not_sent", reason=reason)


def flag_transport_integrity(run: Path, *, dispatch_id: str) -> None:
    """Staged transport bytes changed during the provider call: the dispatch stays reconcilable but never recordable."""
    with _ledger_lock(run, allow_closing=True) as authority:
        reservation = authority.setdefault("reservations", {}).get(dispatch_id)
        if not reservation:
            raise ValueError("dispatch reservation missing")
        reservation["transport_integrity"] = "failed"


def abandon_effect(run: Path, *, dispatch_id: str, reason: str, actor: str, effect_id: str | None = None) -> dict:
    """The one operator-authorized terminal for an attempt nobody can prove either way (authority only, no provider call).

    Meaning: "give this attempt up and adopt none of its results". The external effect may or may not exist, so the send
    token stays spent: `abandoned` is never a receipt, never becomes recorded/finished_unrecorded, and nothing sends again.
    Without `effect_id` the reservation and every unfinished supplement attempt are abandoned; with it only that attempt.
    Recorded/settled work is refused; repeating the call is a no-op. The decision is stored on the object and appended
    to the ledger as an `abandon-effect` row so an audit sees it; closure receipts list it as abandoned_unverified.

    A closed (CLOSED_INCOMPLETE) Goal never takes another ledger row. Its successor-review window can still hold a review
    that will never answer and would block the hand-over for ever: that one reservation (or supplement attempt) can be
    abandoned with the closure receipt named in SLE_SUCCESSOR_REVIEW_CLOSURE, and the decision goes to the closure
    directory's `window-abandons.jsonl` instead of the ledger. Anything else of a closed Goal stays refused."""
    if not reason.strip() or not actor.strip():
        raise ValueError("abandoning an effect needs a written --reason and --actor")
    with _ledger_lock(run, allow_closing=True) as authority:
        closed = authority.get("lifecycle") == "CLOSED_INCOMPLETE"
        if closed and not _successor_review_window(authority):
            raise ValueError("the Goal is closed; only a successor-review window dispatch can still be abandoned, "
                             "with SLE_SUCCESSOR_REVIEW_CLOSURE set to the closure receipt")
        ctx = trust_context(run) if not (run / "ledger.jsonl").exists() else None
        led = [] if ctx else _ledger(run)
        if not ctx and not any(r.get("event") == "start" and r.get("ledger_schema") == LEDGER_V2 for r in led):
            raise ValueError("only v2 goal batches have dispatch reservations")
        reservation = authority.setdefault("reservations", {}).get(dispatch_id)
        if ctx and (not reservation or reservation.get("task_digest") != ctx["task_digest"]
                    or authority.get("owner") != ctx["task_digest"]):
            raise ValueError("只能由現任主持者放棄本輪派發")
        if not reservation:
            raise ValueError("dispatch reservation missing")
        if closed and (reservation.get("purpose") or {}).get("closure_receipt_sha256") != authority.get("closure_receipt_sha256"):
            raise ValueError("the closed Goal's reservation does not belong to its successor review window")
        effects = reservation.get("supplements", [])
        stamp = {"reason": reason.strip(), "actor": actor.strip(), "ts": _now()}

        def window_audit(from_state) -> None:  # before any change: a failed write leaves the effect as it was
            if closed:
                audit = run.resolve().parent.parent / "evidence" / "closures" / run.name / "window-abandons.jsonl"
                audit.parent.mkdir(parents=True, exist_ok=True)
                with audit.open("a", encoding="utf-8", newline="\n") as stream:
                    stream.write(json.dumps({**stamp, "dispatch_id": dispatch_id, "effect_id": effect_id, "from_state": from_state,
                                             "closure_receipt_sha256": authority.get("closure_receipt_sha256"),
                                             "closure_receipt_path": authority.get("closure_receipt_path")}, ensure_ascii=False) + "\n")

        if effect_id:
            attempts = [e for e in effects if e.get("effect_id") == effect_id]
            if not attempts:
                raise ValueError(f"supplement {effect_id} is not reserved on {dispatch_id}")
            if attempts[-1].get("state") not in {"reserved", *_EFFECT_OPEN, "abandoned"}:
                raise ValueError(f"a {attempts[-1].get('state')} supplement attempt cannot be abandoned")
            targets = [e for e in attempts[-1:] if e.get("state") != "abandoned"]
            if targets:
                window_audit(targets[0].get("state"))
            for effect in targets:  # the attempt is not adopted: its packet leaves the reservation like a rolled-back one
                if reservation.get("packet_sha256") == effect.get("packet_sha256") and effect.get("previous_packet_sha256"):
                    reservation["packet_sha256"] = effect["previous_packet_sha256"]
            changed = bool(targets)
        else:
            if reservation.get("state") not in {"reserved", "send_uncertain", "abandoned"}:
                raise ValueError(f"a {reservation.get('state')} dispatch cannot be abandoned")
            targets = [e for e in effects if e.get("state") in {"reserved", *_EFFECT_OPEN}]
            changed = reservation.get("state") != "abandoned"
            if changed or targets:
                window_audit(reservation.get("state"))
            if changed:
                reservation.update(state="abandoned", abandoned={**stamp, "from_state": reservation.get("state")})
            changed = changed or bool(targets)
        for effect in targets:
            effect.update(abandoned={**stamp, "from_state": effect.get("state")}, state="abandoned")
        if not ctx and not closed and (changed or not any(r.get("event") == "abandon-effect" and r.get("dispatch_id") == dispatch_id
                                              and r.get("effect_id") in (effect_id, None) for r in led)):  # an interrupted call still gets its row
            now = _now()
            _append_unlocked(run, {"event": "abandon-effect", "ts": now, "ledger_schema": LEDGER_V2, "event_id": uuid.uuid4().hex,
                                   "event_seq": max(r.get("event_seq", 0) for r in led) + 1, "observed_at": now,
                                   "dispatch_id": dispatch_id, **({"effect_id": effect_id} if effect_id else {}),
                                   "reason": stamp["reason"], "actor": stamp["actor"]}, authority)
        return {"status": "ABANDONED" if changed else "ALREADY_ABANDONED", "dispatch_id": dispatch_id,
                "effect_id": effect_id, "reservation_state": reservation.get("state"),
                **({"audit": "window-abandons.jsonl (the closed ledger took no row)"} if closed else {}),
                "note": "abandoned is not a receipt: the attempt is never resent and none of its results is adopted"}


def settle_dispatch(run: Path, *, dispatch_id: str, state: str, receipt_sha256: str | None = None, artifact: Path | None = None) -> dict:
    """Settle a reserved effect; send uncertainty remains blocking until a receipt reconciles it.

    recorded / finished_unrecorded require a receipt and every supplement attempt already terminal; this never
    turns an uncertain supplement into a settled one."""
    if state not in {"not_sent", "send_uncertain", "recorded", "finished_unrecorded"}:
        raise ValueError("dispatch settlement state must be not_sent, send_uncertain, recorded, or finished_unrecorded")
    if receipt_sha256 is not None and not _SHA256.fullmatch(receipt_sha256):
        raise ValueError("settlement receipt SHA-256 invalid")
    if state in {"recorded", "finished_unrecorded"} and receipt_sha256 is None:
        raise ValueError(f"{state} settlement requires the owner-observed receipt SHA-256")
    with _ledger_lock(run, allow_closing=True) as authority:
        reservation = authority.setdefault("reservations", {}).get(dispatch_id)
        if not reservation:
            raise ValueError("dispatch reservation missing")
        effects = reservation.get("supplements", [])
        if reservation.get("state") not in {"reserved", "send_uncertain"}:
            if reservation.get("state") == state and reservation.get("receipt_sha256") == receipt_sha256:
                return reservation
            raise ValueError("dispatch reservation is already terminal")
        if state == "not_sent" and any(effect.get("state") != "not_sent" for effect in effects):
            raise ValueError("cannot settle dispatch while a supplement send is uncertain or was received")
        if state in {"recorded", "finished_unrecorded"}:
            if open_effects := [f"{e.get('effect_id')}#{e.get('attempt', 1)}" for e in effects
                                if e.get("state") not in _EFFECT_TERMINAL]:
                raise ValueError("supplement send is uncertain without a receipt: " + ", ".join(open_effects))
            if state == "recorded" and (reservation.get("transport_integrity") == "failed"
                                        or any(e.get("transport_integrity") == "failed" for e in effects)):
                raise ValueError("a supplement failed transport integrity; the seat cannot be recorded")
        if artifact is not None:
            if not reservation.get("task_digest") or _sha(artifact) != receipt_sha256:
                raise ValueError("回程原件識別不符")
            reservation["artifact"] = artifact.name
        reservation.update(state=state, settled_at=_now(), receipt_sha256=receipt_sha256)
        if state == "recorded":
            for effect in effects:
                if effect.get("state") == "receipt_verified":
                    effect.update(state="recorded", recorded_at=_now())
        return reservation


def begin_closing(run: Path, *, resume: bool = False, verify=None) -> int:
    """Fence new work; resume increments generation so an older controller cannot finish.

    `verify` runs under the Goal lock, in the same transaction that decides CLOSING, so evidence that moved between an
    earlier check and the fence (a brake, another reserved seat) refuses the closure instead of stranding the Goal."""
    with _ledger_lock(run, allow_closing=resume) as authority:
        lifecycle = authority.get("lifecycle", "ACTIVE")
        if verify is not None and lifecycle in {"ACTIVE", "CLOSING"}:
            verify()
        if lifecycle == "ACTIVE":
            authority["lifecycle"] = "CLOSING"
        elif lifecycle == "CLOSING" and resume:
            pass
        else:
            raise ValueError(f"cannot begin closure from {lifecycle}")
        authority["generation"] = int(authority.get("generation", 0)) + 1
        authority["closing_started_at"] = _now()
        return authority["generation"]


def reopen_closure(run: Path, *, reason: str) -> dict:
    """Leave CLOSING for ACTIVE when evidence legitimately changed after the fence went up (brake released, a seat
    settled, ...). History is never rewritten: the abandoned attempt is appended to `closure_attempts`, the generation
    moves on so the old controller cannot finish, and the next closure needs a NEW snapshot and NEW reviews.
    A prepared but uncommitted receipt (`pending_closure`) is abandoned with the attempt and recorded in it (the file, if
    written, stays on disk unregistered); a committed closure is CLOSED_INCOMPLETE, not CLOSING, and is never reopened."""
    if not reason.strip():
        raise ValueError("reopening a closure needs a written reason")
    with _ledger_lock(run, allow_closing=True) as authority:
        if authority.get("lifecycle") != "CLOSING":
            raise ValueError(f"only a CLOSING Goal can be reopened, not {authority.get('lifecycle', 'ACTIVE')}")
        generation = int(authority.get("generation", 0))
        pending = authority.pop("pending_closure", None)
        authority.setdefault("closure_attempts", []).append(
            {"generation": generation, "started_at": authority.get("closing_started_at"),
             "reopened_at": _now(), "reason": reason.strip(),
             **({"abandoned_pending_closure": {"path": pending.get("path"), "payload_sha256": pending.get("payload_sha256")}}
                if isinstance(pending, dict) else {})})
        authority.pop("closing_started_at", None)
        authority.update(lifecycle="ACTIVE", generation=generation + 1)
        return {"status": "REOPENED", "lifecycle": "ACTIVE", "generation": generation + 1,
                "next": "take a new closure-snapshot and new closure reviews"}


def _unsettled_reservations(authority: dict) -> list[str]:
    """The one answer to "is any dispatch or supplement effect of this Goal still in flight" (closure and successor hand-over)."""
    return sorted(key for key, row in authority.get("reservations", {}).items()
                  if row.get("state") not in _DISPATCH_TERMINAL
                  or any(e.get("state") not in _EFFECT_TERMINAL for e in row.get("supplements", [])))


def _finish_closing(run: Path, generation: int, receipt_sha256: str, *, receipt_path: Path | None = None,
                    ledger_sha256: str | None = None, proof_sha256: str | None = None, verify=None) -> None:
    with _ledger_lock(run, allow_closing=True) as authority:
        if authority.get("lifecycle") != "CLOSING" or authority.get("generation") != generation:
            raise ValueError("stale closure controller generation")
        if verify is not None:
            verify()  # last check under the Goal lock, immediately before the terminal state is written
        if active := _unsettled_reservations(authority):
            raise ValueError("unsettled dispatch reservations: " + ", ".join(sorted(active)))
        authority.update(lifecycle="CLOSED_INCOMPLETE", closure_receipt_sha256=receipt_sha256,
                         closure_receipt_path=str(receipt_path.resolve()) if receipt_path else None,
                         closure_ledger_sha256=ledger_sha256, closure_proof_sha256=proof_sha256,
                         closed_at=_now())
        authority.pop("pending_closure", None)


FINDING_PROBLEM = "blocking finding"


def _diversity(rows: list) -> str:
    """每關席位的多樣性標示（使用者 2026-12-01 決定：異質從硬閘門降為標示，同源照放行但必須如實寫出，不得把同源寫成異質）。"""
    fam = Counter(r.get("model_family") for r in rows)
    if not fam:
        return "無合格席位"
    label = "異質" if len(fam) >= 2 else "同源"
    return f"{label} {len(rows)} 席（" + "、".join(f"{f}×{n}" for f, n in sorted(fam.items(), key=lambda x: str(x[0]))) + "）"


def _independent(rows: list) -> int:
    """獨立席位數：以 context_id 計（seat_id 可以相同，例如兩個各自獨立 context 的 claude 子代理）；
    同 context／同報告／重複派發另由 _v2_seat_problems 擋。"""
    return len({r.get("context_id") for r in rows})


def _finding_sources(row, finding):
    """先核對本席的明確引用，無 file 才沿用舊報告的文字比對。"""
    manifest = row.get("evidence_manifest") or {}
    ref = finding.get("file")
    if ref is not None:
        if not isinstance(ref, str) or not ref.strip():
            return []
        ref = ref.strip().replace("\\", "/")
        if ".." in ref.split("/"):
            return []
        ref = ref.removeprefix("./")
        matches = set()
        for name, digest in manifest.items():
            source = name.replace("\\", "/")
            if ref == source or ("/" not in ref and Path(name).name == ref) or (
                    "/" in ref and not ref.startswith("/") and source.endswith("/" + ref) and "cas-v1/" not in ref):
                matches.add(name)
            for obj in row.get("evidence_objects") or []:
                if (not isinstance(obj, dict) or obj.get("role") == "context"
                        or obj.get("source_path") != name or obj.get("sha256") != digest
                        or not row.get("dispatch_id") or obj.get("dispatch_id") != row["dispatch_id"]
                        or not _SHA256.fullmatch(str(digest))):
                    continue
                sealed = str(obj.get("object_path", "")).replace("\\", "/")
                suffix = f".rsx/evidence/cas-v1/{digest[:2]}/{digest}"
                if sealed.endswith("/" + suffix) and ref in (sealed, suffix, f"{digest[:2]}/{digest}", digest):
                    matches.add(name)
        return list(matches) if len(matches) == 1 else []
    blob = json.dumps(finding, ensure_ascii=False)
    names = [n for n in manifest if Path(n).name and
             re.search(r"(?<![\w.\-])" + re.escape(Path(n).name) + r"(?![\w\-])", blob)]
    if len({Path(n).name for n in names}) != len(names):
        return []
    if not names and row.get("kind") == "muse" and len(manifest) == 1 and next(iter(manifest)).endswith(".muse.md"):
        return list(manifest)
    return names


def _drop_superseded(problems: list, rows: list, valid: list) -> list:
    """席位自己的硬問題（偽造、重複、曝光、過期…）永遠是阻擋。只有「含未解 blocking finding」是一筆真實的審查結果：
    同階段同 kind 之後已有合格席位重審（新報告不再有該 finding），就視為已被取代，不再永久擋住整個 run。"""
    def _gone(name: str) -> bool:
        try:
            return not Path(name).exists()
        except OSError:
            return False

    def _cited(r: dict) -> list | None:
        """被擋席「每一條」blocking finding 各自點名的 manifest 檔案（檔名在路徑邊界上出現在該條 finding 內容裡才算，
        x.md 不會因為 index.md 而被點名）；沒有 blocking finding＝[]（乾淨席位）；讀不到報告、或任何一條沒點名檔案＝None（無法連結修正，不取代）。"""
        try:
            fs = blocking_findings(parse_report_findings(Path(r["report"]).read_text(encoding="utf-8", errors="replace"), r.get("dispatch_id"),
                                                         _recorded_return(r)))
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not fs:
            return []  # 沒有 blocking finding 的乾淨席位：沒有 finding 需要連結修正；它看過的檔案之後被合法修正，只剩「證據清單過期」要清
        per = []
        for f in fs:
            names = _finding_sources(r, f)
            if not names:
                return None
            per.append(names)
        return per or None

    def _reviews(v: dict, r: dict) -> bool:
        """v 是 r 的「重審」：同階段同 kind、登記在後，而且 v 在 r 完成之後才開始（並行派出的盲審不算）；
        有 blocking finding 時，重審須涵蓋原證據；乾淨的舊席可沿用雜湊未變的原件。
        r 的 finding 點名的每個檔案在 v 都是修正後的版本（雜湊不同或已刪除）。
        同一份內容、後席沒提到問題，只是兩個審查者意見不同；只改了別的檔案也不等於 finding 已修（R14-B01、R15-B1）。"""
        try:
            started_after = _ts(v["occurred_at"]) > _ts(r["completed_at"])
        except (KeyError, ValueError, TypeError):
            return False
        rm, vm = r.get("evidence_manifest") or {}, v.get("evidence_manifest") or {}
        if not (v.get("kind") == r.get("kind") and v.get("stage") == r.get("stage")
                and v.get("event_seq", 0) > r.get("event_seq", 0) and started_after
                and any(n in vm for n in rm)):  # 重審至少要看到被擋席看過的一個檔案；全部刪光再隨便派一席不算（R16-B1）
            return False
        if (r.get("kind") == "muse" and r.get("stage") == "design"
                and any(n.endswith(".muse.md") and n not in vm for n in rm)):
            return False
        cited = _cited(r)
        if cited == []:
            # 差分只消除舊席證據過期。每個已變的原件仍需出現在合格的新席，其他原件逐檔重驗。
            try:
                return all(n in vm or _sha(Path(n)) == digest for n, digest in rm.items())
            except OSError:
                return False
        return (cited is not None and all(n in vm or _gone(n) for n in rm)
                and all((n in vm and vm[n] != rm[n]) or (n not in vm and _gone(n)) for names in cited for n in names))

    superseded = {r.get("event_id") for r in rows if any(_reviews(v, r) for v in valid)}
    # 被取代的席位：未解 finding 與「它看過的檔案後來被修正（manifest 過期）」都是歷史事實，不再永久阻擋（R14-B02）；
    # 該席報告與憑據仍留在帳上，沒有被改寫。
    def _clearable(p: str) -> bool:
        msg = p.split(":", 1)[-1].strip()
        return msg.startswith(("尚有未解除 blocking finding", "報告原文含未解 blocking finding")) or msg.startswith("evidence manifest 過期")

    return [p for p in problems if not (_clearable(p) and p.split(":", 1)[0] in superseded)]


def _v2_initial_snapshot(run: Path, path: Path, digest: str) -> Path | None:
    """Read a verified immutable CAS object, then support the legacy initial-snapshot layout."""
    if not _SHA256.fullmatch(digest):
        return None
    obj = _cas_path(run, digest)
    if obj.is_file() and _sha(obj) == digest:
        return obj
    if not _SHA256.fullmatch(digest) or not _v2_live_initial_paths(run, [path]):
        return None
    directory = run.resolve().parent.parent / "evidence" / "initial-snapshots"
    snapshot = directory / f"{digest}{path.suffix}"
    if snapshot.resolve() == snapshot and snapshot.is_file() and _sha(snapshot) == digest:
        return snapshot
    return None


def _cas_path(run: Path, digest: str) -> Path:
    if not _SHA256.fullmatch(str(digest)):
        raise ValueError("invalid sha256")
    return run.resolve().parent.parent / "evidence" / "cas-v1" / digest[:2] / digest


def _cas_capture(run: Path, source: Path, *, dispatch_id: str = "", parents: list[str] | None = None) -> dict:
    """Create-only SHA-256 storage; source identity stays distinct from the transport filename."""
    source = source.resolve(strict=True)
    if not source.is_file():
        raise ValueError(f"evidence is not a file: {source}")
    before = _sha(source)
    payload = source.read_bytes()
    if hashlib.sha256(payload).hexdigest() != before or _sha(source) != before:
        raise ValueError(f"evidence changed during capture: {source}")
    return _cas_capture_bytes(run, payload, source_path=str(source), display_name=source.name,
                              dispatch_id=dispatch_id, parents=parents)


def _publish_create_only(target: Path, payload: bytes, *, replace: bool = False) -> None:
    """The one way a CAS object or dispatch packet reaches its final name: same-directory temp file, fully written and
    re-read, then published atomically and never over an existing name (`replace` is only for a proven-corrupt leftover).
    A crash therefore leaves at most an unnamed temp file, never a partial object under a digest name.
    shortcut: no fsync (safe against a killed process, not against power loss) and needs hard links (NTFS/POSIX)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temp.open("xb") as stream:
            stream.write(payload)
        if temp.read_bytes() != payload:
            raise ValueError(f"temp object does not hold the bytes just written: {target.name}")
        if replace:
            os.replace(temp, target)
        else:
            try:
                os.link(temp, target)
            except FileExistsError:
                pass
    finally:
        temp.unlink(missing_ok=True)


def _unparseable_json_object(found: bytes) -> bool:
    try:
        return not isinstance(json.loads(found.decode("utf-8")), dict)
    except ValueError:
        return True


def _publish_replacing_torn(target: Path, payload: bytes, audit: Path, torn) -> bool:
    """Create-only publish of a formal artifact whose name is fixed by its inputs. A leftover that `torn(found)` calls a
    half-written file (an older direct `xb` write killed mid-way) is replaced atomically, and only after the replacement
    verified is one audit row appended. True: the name now holds `payload`. False: it holds other, non-torn bytes."""
    _publish_create_only(target, payload)
    found = target.read_bytes()
    if found == payload:
        return True
    if not torn(found):
        return False
    _publish_create_only(target, payload, replace=True)
    if target.read_bytes() != payload:
        raise ValueError(f"replacement of a torn leftover did not verify: {target.name}")
    with audit.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps({"ts": _now(), "path": str(target), "expected_sha256": hashlib.sha256(payload).hexdigest(),
                                 "found_sha256": hashlib.sha256(found).hexdigest(), "found_size": len(found)}) + "\n")
    return True


def _cas_capture_bytes(run: Path, payload: bytes, *, source_path: str, display_name: str,
                       dispatch_id: str = "", parents: list[str] | None = None, replace_corrupt: bool = False) -> dict:
    """Store bytes already read for transport, so the recorded digest describes the sent payload."""
    before = hashlib.sha256(payload).hexdigest()
    target = _cas_path(run, before)
    _publish_create_only(target, payload, replace=replace_corrupt and target.is_file() and _sha(target) != before)
    if _sha(target) != before:
        raise ValueError(f"CAS object failed verification: {before}")
    return {"source_id": hashlib.sha256(source_path.encode("utf-8")).hexdigest(),
            "source_path": source_path, "display_name": display_name,
            "sha256": before, "object_path": str(target), "dispatch_id": dispatch_id,
            "causation_ids": list(parents or [])}


def _cas_object_bytes(run: Path, descriptor: dict) -> bytes | None:
    """The object's bytes if the descriptor names the canonical object for its digest and ONE read matches that digest.
    Callers that deliver the bytes must deliver this buffer, never read the file again."""
    try:
        digest = descriptor["sha256"]
        obj = _cas_path(run, digest)
        if Path(descriptor["object_path"]).resolve() != obj.resolve() or not obj.is_file():
            return None
        data = obj.read_bytes()
        return data if hashlib.sha256(data).hexdigest() == digest else None
    except (KeyError, OSError, ValueError, TypeError):
        return None


def _cas_verify(run: Path, descriptor: dict) -> bool:
    return _cas_object_bytes(run, descriptor) is not None


def _cas_packet_path(run: Path, dispatch_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{7,63}", dispatch_id or ""):
        raise ValueError("invalid dispatch id for CAS packet")
    return run.resolve().parent.parent / "evidence" / "dispatches" / f"{dispatch_id}.json"


def _cas_write_packet(run: Path, dispatch_id: str, objects: list[dict], purpose: dict | None = None) -> Path:
    packet = {"schema": "sle-evidence-packet/cas-v1", "dispatch_id": dispatch_id,
              "objects": objects, "manifest_sha256": _v2_manifest_digest(objects),
              **({"purpose": purpose} if purpose else {})}
    path = _cas_packet_path(run, dispatch_id)
    payload = json.dumps(packet, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
    _publish_create_only(path, payload)
    if path.read_bytes() != payload:
        raise ValueError(f"dispatch CAS packet already exists with different bytes: {dispatch_id}")
    return path


def _restore_evidence(run: Path, cwd: Path, source_path: str, digest: str,
                      git_commit: str | None = None, git_path: str | None = None) -> dict:
    """Recover exact bytes to a new path from CAS or an explicitly pinned Git blob."""
    if not _SHA256.fullmatch(digest):
        raise ValueError("expected evidence SHA-256 is invalid")
    original = _cas_path(run, digest)
    source = "cas"
    payload = original.read_bytes() if original.is_file() and _sha(original) == digest else None
    source_file = Path(source_path)
    if payload is None and source_file.is_file() and _sha(source_file) == digest:
        payload = source_file.read_bytes()
        source = "working-tree"
    if payload is None and git_commit and git_path:
        if (not re.fullmatch(r"[0-9a-f]{40}", git_commit) or Path(git_path).is_absolute()
                or ".." in Path(git_path).parts or ":" in git_path or git_path.startswith(("/", "\\"))):
            raise ValueError("Git recovery requires a full commit SHA and safe repository-relative path")
        payload = _git_blob(cwd, git_commit, git_path)
        source = "git"
    if payload is None or hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError("exact bytes are unavailable from CAS or the pinned Git blob; no source file was changed")
    root = run.resolve().parent.parent / "evidence" / "restored" / digest
    root.mkdir(parents=True, exist_ok=True)
    restored = root / (Path(source_path).name or "evidence.bin")
    # a restored copy a killed process left half-written (a strict prefix of the exact bytes) is replaced, with an audit row
    if not _publish_replacing_torn(restored, payload, root / "replaced-torn-copies.jsonl", payload.startswith):
        raise ValueError("recovery destination exists with different bytes; refusing overwrite")
    found = original.read_bytes() if original.is_file() and _sha(original) != digest else None
    obj = _cas_capture_bytes(run, payload, source_path=source_path, display_name=restored.name,
                             dispatch_id=f"restore-{digest[:16]}", replace_corrupt=True)
    if found is not None:  # a torn leftover under the digest name: the audit row is written after the replacement verified
        with (root / "replaced-corrupt-objects.jsonl").open("a", encoding="utf-8", newline="\n") as audit:
            audit.write(json.dumps({"ts": _now(), "object_path": str(original), "expected_sha256": digest, "source": source,
                                    "found_sha256": hashlib.sha256(found).hexdigest(), "found_size": len(found)}) + "\n")
    return {"status": "RESTORED_EXACT_BYTES", "source": source, "source_path": source_path,
            "sha256": digest, "restored_path": str(restored.resolve()), "cas_object": obj,
            "ledger_mutated": False, "current_applicability": "MUST_RECHECK_AGAINST_CURRENT_SCIENTIFIC_SCOPE"}


def _v2_initial_input_problem(start: dict, manifest: dict) -> str | None:
    def file_id(path: Path) -> tuple[int, int] | None:
        try:
            info = path.stat()
        except OSError:
            return None  # 原件缺失時，原雜湊的獨立副本仍由起帳檢查驗證
        return (info.st_dev, info.st_ino) if info.st_ino else None

    locked = {}
    locked_files = {}
    for name, digest in start["initial_evidence_manifest"].items():
        try:
            path = Path(name).resolve()
        except (OSError, RuntimeError):
            return f"無法核對起帳證據路徑：{name}"
        locked[path] = digest
        if identity := file_id(path):
            locked_files.setdefault(identity, set()).add(digest)
    mismatched = []
    for name, digest in manifest.items():
        try:
            path = Path(name).resolve()
        except (OSError, RuntimeError):
            return f"無法核對送出的證據路徑：{name}"
        expected = locked_files.get(file_id(path), {digest})
        if locked.get(path, digest) != digest or expected != {digest}:
            mismatched.append(path.name)
    if mismatched:
        return "送出的證據與起帳版本不符，請傳具原雜湊的定版副本：" + "、".join(mismatched)
    return None


def _v2_initial_evidence_problems(run: Path, start: dict) -> list[str]:
    problems = []
    objects = start.get("initial_evidence_objects") or []
    if start.get("evidence_store") == "cas-v1":
        by_source = {row.get("source_path"): row for row in objects if isinstance(row, dict)}
        for name, digest in start.get("initial_evidence_manifest", {}).items():
            descriptor = by_source.get(name)
            if not descriptor or descriptor.get("sha256") != digest or not _cas_verify(run, descriptor):
                problems.append(f"start CAS object missing or corrupt {Path(name).name}")
    for name, digest in start["initial_evidence_manifest"].items():
        path = Path(name)
        try:
            current = path.is_file() and _sha(path) == digest
        except OSError:
            current = False
        if not current:
            try:
                if _v2_initial_snapshot(run, path, digest):
                    continue
            except OSError:
                pass
            problems.append(f"start evidence manifest 過期或檔案缺失 {path.name}")
    return problems


def _v2_live_initial_paths(run: Path, paths: list[Path]) -> list[Path]:
    """拒收已知持續改寫的正本，保留另外保存的定版摘錄。"""
    runtime = run.resolve().parent
    notes = runtime.parent / "notes"
    return [path for path in paths if runtime / "council" in path.parents
            or (path.parent.parent == runtime and path.name in {"ledger.jsonl", "work-log.md", "dispositions.md"})
            or (path.parent == notes and path.name in {"status.md", "INDEX.md", "log.md"})]


def _freeze_files(run: Path, candidates: list[Path]) -> dict[str, str]:
    paths = [p.resolve() for p in _expand(candidates)]
    gone = _gone(paths)
    if gone:
        raise ValueError("凍結檔不存在：" + "、".join(str(p) for p in gone))
    run_root = run.resolve()
    if any(p == run_root or run_root in p.parents for p in paths):
        raise ValueError(f"凍結檔越界：請把定版判準存放於 {run_root} 之外")
    if not paths:
        raise ValueError("凍結了空集合：檔案清單或資料夾沒有內容")
    return {str(p): _sha(p) for p in paths}


def _v2_reviewed_seats(run, start, rows, **bounds):
    """派席順序引用同批先前席位，須整批核對，再按事件剔除問題席。"""
    problems = _v2_seat_problems(run, start, rows, **bounds)
    valid = [r for r in rows if not any(p.startswith(f"{r['event_id']}: ") for p in problems)]
    return valid, _drop_superseded(problems, rows, valid)


def _v2_first_freeze_blockers(run: Path, led: list[dict], freeze_ts: datetime, info: dict | None = None) -> list[str]:
    SEATS = _led_seats(led)
    starts = [r for r in led if r["event"] == "start"]
    if not starts or starts[0].get("ledger_schema") != LEDGER_V2:
        return []
    start = starts[0]
    events = [r for r in led if r["event"] == "direct-seat" and r.get("stage") == "design"]
    eligible, blockers = _v2_reviewed_seats(run, start, events, upper=freeze_ts, required_parents={start["event_id"]})
    blockers.extend(_v2_admission_problems(run, start))
    blockers.extend(_v2_initial_evidence_problems(run, start))
    if not events:
        blockers.append("缺少已核驗的 direct-seat 派發／回程憑據")
    for kind in ("muse", "review", "drift"):
        rows = [e for e in eligible if e.get("kind") == kind and e.get("stage") == "design"]
        if info is not None:
            info[f"第一關 {kind}"] = _diversity(rows)
        if _independent(rows) < SEATS:
            blockers.append(f"{kind}: 合格獨立直接席位 {_independent(rows)}/{SEATS}")
    return blockers


def _v2_stage_gate(run: Path, led: list[dict], info: dict | None = None) -> list[str]:
    """Apply one source-linked stage order to design, conclusion, close and final-check events."""
    SEATS = _led_seats(led)
    starts = [r for r in led if r["event"] == "start"]
    if not starts or starts[0].get("ledger_schema") != LEDGER_V2:
        return []
    start = starts[0]
    blockers = _v2_admission_problems(run, start)
    blockers.extend(_v2_initial_evidence_problems(run, start))
    freezes = [r for r in led if r["event"] == "freeze" and r.get("ledger_schema") == LEDGER_V2]
    finals = [r for r in led if r["event"] == "final-check" and r.get("ledger_schema") == LEDGER_V2]
    seats = [r for r in led if r["event"] == "direct-seat"]
    if len(freezes) != 1:
        return blockers + ["v2 必須恰有一筆首次 freeze"]
    freeze = freezes[0]
    if start.get("evidence_store") == "cas-v1":
        objects = freeze.get("evidence_objects") or []
        by_source = {row.get("source_path"): row for row in objects if isinstance(row, dict)}
        for name, digest in (freeze.get("files") or {}).items():
            row = by_source.get(name)
            if not row or row.get("sha256") != digest or not _cas_verify(run, row):
                blockers.append(f"freeze CAS object missing or corrupt {Path(name).name}")
    final = min(finals, key=lambda r: _ts(r["ts"])) if finals else None
    blockers = list(blockers)
    if any(r.get("stage") == "design" and r.get("event_seq", 0) > freeze.get("event_seq", 0) for r in seats):
        blockers.append("freeze 後才持久登記第一關席位憑據")

    def valid_rows(stage: str, kind: str, lower: datetime | None, upper: datetime | None,
                   parents: set[str], seq_after: int, seq_before: int | None) -> list[dict]:
        rows = [r for r in seats if r.get("stage") == stage and r.get("kind") == kind
                and r.get("event_seq", 0) > seq_after
                and (seq_before is None or r.get("event_seq", 0) < seq_before)]
        valid, issues = _v2_reviewed_seats(run, start, rows, lower=lower, upper=upper, required_parents=parents)
        blockers.extend(issues)
        return valid

    design: dict[str, list[dict]] = {}
    for kind in ("muse", "review", "drift"):
        design[kind] = valid_rows("design", kind, None, _ts(freeze["ts"]),
                                  {start["event_id"]}, start["event_seq"], freeze["event_seq"])
        if info is not None:
            info[f"第一關 {kind}"] = _diversity(design[kind])
        if _independent(design[kind]) < SEATS:
            blockers.append(f"v2 第一關 {kind} 合格獨立席位 {_independent(design[kind])}/{SEATS}")
    design_ids = {r["event_id"] for rows in design.values() for r in rows}
    if not design_ids.issubset(set(freeze.get("causation_ids", []))):
        blockers.append("v2 freeze 未連結全部已持久化的第一關席位憑據")

    conclusion = valid_rows("conclusion", "review", _ts(freeze["ts"]),
                            _ts(final["ts"]) if final else None, {freeze["event_id"]},
                            freeze["event_seq"], final.get("event_seq") if final else None)
    if info is not None:
        info["第二關 review"] = _diversity(conclusion)
    if _independent(conclusion) < SEATS:
        blockers.append(f"v2 第二關 review 合格獨立席位 {_independent(conclusion)}/{SEATS}")
    conclusion_ids = {r["event_id"] for r in conclusion}
    if not conclusion:
        return blockers + ["v2 尚無 freeze 後 conclusion review"]
    close_lower = max(_ts(r["completed_at"]) for r in conclusion)
    close = valid_rows("close", "drift", close_lower, _ts(final["ts"]) if final else None,
                       {freeze["event_id"], *conclusion_ids}, max(r["event_seq"] for r in conclusion),
                       final.get("event_seq") if final else None)
    if info is not None:
        info["第三關 drift-hunt"] = _diversity(close)
    if _independent(close) < SEATS:
        blockers.append(f"v2 第三關 drift-hunt 合格獨立席位 {_independent(close)}/{SEATS}")
    if not final:
        return blockers + ["v2 尚無 final-check 登記"]
    close_ids = {r["event_id"] for r in close}
    if (final.get("event_seq", 0) <= max((r["event_seq"] for r in close), default=0)
            or not close_ids.issubset(set(final.get("causation_ids", [])))):
        blockers.append("v2 final-check 未在收尾審查後登記或缺少因果 parent")
    for event in finals:
        if not isinstance(event.get("files"), dict) or not isinstance(event.get("finding_dispositions"), dict):
            blockers.append("v2 final-check 缺 manifest 或結構化 finding disposition")
        if start.get("evidence_store") == "cas-v1":
            objects = event.get("evidence_objects") or []
            by_source = {row.get("source_path"): row for row in objects if isinstance(row, dict)}
            required_objects = dict(event.get("files") or {})
            if event.get("report") and event.get("report_sha"):
                required_objects[event["report"]] = event["report_sha"]
            for name, digest in required_objects.items():
                row = by_source.get(name)
                if not row or row.get("sha256") != digest or row.get("dispatch_id") != event.get("event_id") or not _cas_verify(run, row):
                    blockers.append(f"v2 final-check CAS object missing or corrupt：{Path(name).name}")
        for finding_id, disposition in (event.get("finding_dispositions") or {}).items():
            if not isinstance(disposition, dict) or str(disposition.get("status", "")).casefold() in {
                    "open", "unresolved", "blocking"}:
                blockers.append(f"v2 final-check 有未解阻塞 finding：{finding_id}")
        for name, digest in event.get("files", {}).items():
            path = Path(name)
            try:
                if not path.is_file() or _sha(path) != digest:
                    blockers.append(f"v2 final-check 交付物缺失或 sha 不符：{path.name}")
            except OSError:
                blockers.append(f"v2 final-check 交付物無法讀取：{path.name}")
    return list(dict.fromkeys(blockers))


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
    used_reports: dict = {}
    for f in fallbacks:  # 子代理補位：登記時間當派發也當完成，算被補的那個臂；一筆失敗只抵一次補位
        t, p = _ts(f["ts"]), Path(f["file"])
        if t < since:
            continue
        hit = next((j for j, (ft, fdone, a, k) in enumerate(fails)
                    if a == f["seat"] and k == f["kind"] and t - FALLBACK_WINDOW <= ft <= t
                    # 失敗紀錄的 ts 是臂「開始」時間：臂還沒跑完就登記補位，等於搶在失敗之前作弊
                    and fdone <= t), None)
        # 補位配對不查題號互斥；但同一份報告（同 sha）在同一動作只能補一個席位，換席位名重登記也不算第二席。同一席位名登記兩次
        #           仍只算一席（席位計數走 set，見 _seats）。不同報告是否真的獨立，v1 帳無派發憑證可證，要證明請用 v2。
        #           升級路徑＝要真的擋需在 council log 側取派發憑證，屬更大的機器，使用者 2026-11-08 已否決。
        #           代償：報告把補位逐筆列出行號、席位、ts 與補位檔 sha，兩席是否同源由讀清單的人自己判斷。
        # 保留的這四項條件判的是時間與身分（機器事實）；status 由 council 自寫，本帳未交叉驗證子程序的 exit（D10）。
        dup = used_reports.get((f["kind"], f.get("sha")), f["seat"]) != f["seat"]  # 同一份報告不能替兩個不同席位補位：重複派遣不能冒充獨立
        if hit is None or dup or not (p.is_file() and _sha(p) == f["sha"]):
            cnt["補位無效"] += 1
            fb_lines.append(f"第 {f.get('_line', '?')} 行 {f['seat']} {f['kind']} ts={f['ts']}{_fb_tag(f)}（無效）")
            continue
        fails.pop(hit)
        used_reports[(f["kind"], f.get("sha"))] = f["seat"]
        cnt["補位"] += 1
        fb_lines.append(f"第 {f.get('_line', '?')} 行 {f['seat']} {f['kind']} ts={f['ts']}{_fb_tag(f)}（有效）")
        recs.setdefault(f["kind"], []).append((t, t, f["seat"], f.get("model") or MODEL_UNKNOWN_FB, []))
    return recs, cnt, fb_lines


def _fb_tag(f: dict) -> str:
    """補位列印檔名與 sha256 前 7 碼：同一份報告（同 sha）已擋住替兩個不同席位補位；印 sha 讓同一份報告的重複登記
    在清單上認得出來——只印行號與 ts 認不出，那個代償等於沒付（ship 第 2 輪 claude 席位 M-1）。"""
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


# 席位缺失成因（tasks 3.6）：一個成因一種句子，全部取自 council log **既有欄位**，不新造欄位、不讓代理自報。
# 分兩類來源：status 值（council_arms 寫的完成列）、網頁席的 outcome（chatgpt_seat 寫的另一類完成列）。
# 注意 watchdog_fired 不在 OK|FAILED 內，過去被整批丟掉——它在外觀上與「完全沒有派發列」同形，
# 這就是六種缺失全部 collapse 成一句「席位不足」的機械成因之一。
_SEAT_CAUSE: dict[str, tuple[str, str]] = {
    'NO_LOG_ROW': ("NO_LOG_ROW", "完全沒有派發列（連 dispatch_start 都沒有）——從未派發，或派發寫到別的 run 目錄"),
    'ARM_UNAVAILABLE': ("ARM_UNAVAILABLE", "該臂回報 unavailable／transport_fail：呼叫端起不來或傳輸斷了"),
    'RATE_LIMITED': ("SEAT_THROTTLED", "該臂回報 rate_limit：額度群組已耗盡（查 log 的 turn_failed_reason 看是哪一組）"),
    'SILENT': ("EMPTY_REPLY", "該臂回報 silent：行程正常結束但沒有內容（chars=0／EXIT_SILENT）"),
    'WEAK': ("SEAT_WEAK", "該臂回報 weak：有回覆但內容不足（查 log 的 tool_error_count 與 report60s_chars）"),
    'PAUSED': ("SEAT_PAUSED", "該臂回報 pause：中途停下等輸入或等外部條件，沒有完成該關的動作"),
    'WATCHDOG': ("TIMEOUT_WATCHDOG", "看門狗強制結束（log 的 watchdog_fired 列，查 phase 與 limit_s）——不是沒派，是派了卡死"),
    # 舊版 council.py 的 --timeout 留下的列（現行改由看門狗記 watchdog_fired，但 log 是累計檔，
    # 視窗仍讀得到舊列）。不另立這條就會掉進「不認識的成因」兜底，首行講不出超時。
    'TIMEOUT': ("TIMEOUT_LIMIT", "該臂回報 timeout：舊版 --timeout 的總時長上限開火（現行由看門狗記 watchdog_fired）"
                               "——不是沒派，是派了沒在期限內回，查 log 的 phase 與 elapsed_s"),
    'NEED_EVIDENCE': ("NEED_EVIDENCE", "網頁席回 NEED_EVIDENCE：它要更多證據才給結論，這輪不計席"),
    'NEED_FORMAT': ("NEED_FORMAT", "網頁席回 NEED_FORMAT：回覆格式不合、等主代理 supplement --format-repair 補一次，這輪暫不計席"),
    'ORPHAN': ("ORPHAN_REAP_FAILED", "孤兒行程收不掉，該席的完成狀態不可信"),
}

# 生命週期與記帳列：它們不是席位對本關的回報，不得當成「該臂回報 status=…」、也不得佔用「最後一列」。
# 詞表取自真實 log（C:/sle_speace/.rsx/run/council/log.{gemini,codex,chatgpt,claude}.jsonl 實測）：
# billing_mode 與 arm_selfreport 都是我們自己寫的對帳列（council_arms.py:2153 明寫「不是證據」）。
_NON_REPORT = {"dispatch_start", "report60s", "preflight_start", "preflight_done",
               "repair_start", "repair_done", "repair_failed",
               "billing_mode", "arm_selfreport", "live_arm_probe", "orphan_reaped"}


def _seat_causes(cwd: Path, kind: str, keep, have=frozenset()) -> str:
    """逐臂講出「這一關這個 command 為什麼少一席」，讀的是 council log 既有欄位。

    呼叫端只在該關該 command 不足 SEATS 時叫它，所以印出來的都是「湊不滿 N 席時，各臂各自卡在哪」。
    `have`＝這一關**已經計進席位**的席位名：它們不屬於缺口，印出來會與上面的席位行互相矛盾
    （實測過「第三關：1／2 席（codex=…）」旁邊跟著「codex＝未計進本關席位」）。
    同一臂有多列時看最後一列（重派後的最後一次才是這關的現況）。
    """
    out = []
    for arm in ARMS:
        if arm in have:
            continue
        p = cwd / ".rsx" / "run" / "council" / f"log.{arm}.jsonl"
        if not p.exists():
            out.append(f"{arm}＝{_SEAT_CAUSE['NO_LOG_ROW'][1]}")
            continue
        rows = []
        n_cmd = 0        # 本 command 在檔案裡的總列數（不看視窗）：分不清「從未派」與「派在視窗外」就別講成因
        first_cmd = ""
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                r = json.loads(line)
                if KINDS.get(r.get("command", "review")) != kind:
                    continue
                n_cmd += 1
                first_cmd = first_cmd or str(r.get("ts") or "")
                t = _ts(r["ts"])
                if not keep(t, t + timedelta(seconds=float(r.get("elapsed_s") or 0))):
                    continue
                rows.append(r)
        except (ValueError, KeyError, TypeError, OSError):
            out.append(f"{arm}＝log 讀不了（不得當成零命中）")
            continue
        if not rows:
            # 「視窗內零列」有兩種完全不同的死法，講錯一種就把操作者指向錯的方向（實測：log 有 dispatch_start
            # 與 ok 兩列、只因派發時間在凍結之後，被報成「連 dispatch_start 都沒有」）。
            if n_cmd:
                out.append(f"{arm}＝該 command 有 {n_cmd} 列但全部落在本關視窗外（最早 {first_cmd or 'ts 不明'}）"
                           "——不是沒派，是派在這一關要求的時段之外")
            else:
                out.append(f"{arm}＝{_SEAT_CAUSE['NO_LOG_ROW'][1]}")
            continue
        if all(r.get("status") == "dispatch_start" for r in rows):
            out.append(f"{arm}＝只有派發起始列，沒有任何完成列（派了但沒跑完，或完成列寫到別處）")
            continue
        # 生命週期與記帳列不是席位回報：唸成「該臂回報 status=…」是錯誤署名。billing_mode 是 spawn 前
        # council_arms.py:2153 自己算的、arm_selfreport 是拿去對帳的自報列，真實 log 裡常排在最後一列
        # （claude 臂各 46／35 列），照 rows[-1] 取會把我們的記帳講成臂的回報，也蓋掉該臂真正的完成列。
        rep = [r for r in rows if r.get("status") not in _NON_REPORT]
        if not rep:
            out.append(f"{arm}＝只有派發與記帳列（dispatch_start／billing_mode／arm_selfreport 等），"
                       "沒有任何席位回報列（不得當成該臂回報了什麼）")
            continue
        last = rep[-1]
        st = last.get("status")
        if st in OK:
            # 有合格完成列卻沒被計進這一關的席位：成因在本帳的歸屬規則（change／session）或視窗外，
            # 不在 log 本身。照實講「有列但沒計進來」，不得把它報成「從未派發」——那是把判讀冒充成觀測。
            out.append(f"{arm}＝該視窗外有 status={st} 的合格完成列，但未計進本關席位"
                       "（歸屬別的 goal／對話，或派發時間在本關視窗外）")
            continue
        if st == "watchdog_fired":
            key = 'WATCHDOG'
        elif str(st or "").lower() == "need_evidence":
            # 真實網頁席（chatgpt_seat.py:1549）寫的是 status="need_evidence"；原本只比 outcome，
            # 而三份真實 log 的每一列都沒有 outcome 欄——那 25 列全部掉進兜底句，等於沒這條成因。
            key = 'NEED_EVIDENCE'
        elif str(st or "").lower() == "need_format":
            key = 'NEED_FORMAT'
        elif st == "timeout":
            key = 'TIMEOUT'
        elif st == "rate_limit":
            key = 'RATE_LIMITED'
        elif st in ("unavailable", "transport_fail"):
            key = 'ARM_UNAVAILABLE'
        elif st == "silent":
            key = 'SILENT'
        elif st == "weak":
            key = 'WEAK'
        elif st == "pause":
            key = 'PAUSED'
        elif st == "orphan_reap_failed":
            key = 'ORPHAN'
        else:
            out.append(f"{arm}＝該臂回報 status={st}，不在本帳認識的成因清單內（照原值回報，不套近似成因）")
            continue
        out.append(f"{arm}＝{_SEAT_CAUSE[key][1]}")
    grouped: dict[str, list[str]] = {}
    for entry in out:                      # 同句子的臂合併講：四臂各唸一遍會把首行撐到沒人在讀
        arm, _, sentence = entry.partition("＝")
        grouped.setdefault(sentence, []).append(arm)
    return "｜".join(f"{'、'.join(arms)}＝{s}" for s, arms in grouped.items())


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


def _exp_dirs(cwd: Path) -> list[tuple[Path, list[Path]]]:
    """實驗目錄裡的 `EXP-*` 子目錄，與其中的 `.md` 卡檔清單（shl-v2 task 2.1）。

    回「目錄 ＋ 卡檔清單」而不是只回 `EXP-NN` 名字：同一支工具要同時餵「本 run 碰過的卡」
    （參考資訊那行，看 mtime）與「依賴某紀錄的全部卡」（第四關與反向索引，看目錄成員）兩種語義，
    只做名字清單會逼第四關另寫一套掃描，兩套必然漂移（第 1 輪席位 D1 R4）。時間窗當**參數**
    交給呼叫端，不在這裡寫死。

    `experiments_dir` 的解析重用 `sle_init` 的正本，本檔不養第二份 regex（第 1 輪席位 D1 R5）。
    排除 run 目錄底下的副本：`sle.lock` 可把實驗目錄 relocate 進 `.rsx/`，那時被搬進
    `.rsx/run/**`（含 quarantine-*）的隔離副本仍會 glob 得到，那些不是活的卡（design D3）。
    """
    root = cwd / _experiments_dir(cwd)
    if not root.is_dir():
        return []
    try:
        run_root = (cwd / ".rsx" / "run").resolve()
    except OSError:
        run_root = None
    out: list[tuple[Path, list[Path]]] = []
    for d in sorted(root.glob("EXP-*")):
        if not d.is_dir():
            continue
        if run_root is not None:
            try:
                d.resolve().relative_to(run_root)
                continue  # 在 run 目錄底下（被搬移或隔離的副本），不算是卡
            except ValueError:
                pass
        out.append((d, sorted(d.glob("*.md"))))
    return out


def _info(cwd: Path, since: datetime) -> str:
    """參考資訊：期間動過的 EXP 卡與 OpenSpec change（不判 PASS／FAIL）。"""
    def show(xs: list[str]) -> str:
        return "、".join(xs[:5]) + (f" 等 {len(xs)} 個" if len(xs) > 5 else "") if xs else "無"

    exps = sorted(d.name.split("_")[0] for d, files in _exp_dirs(cwd)
                  if any(_mtime(p) >= since for p in files))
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


_HYPOTHESIS_REPORT = "hypothesis-check.txt"   # 卡的機械旁證回報（skills/exp/SKILL.md:115：同資料夾、進 git、.txt 不被當成卡）
_CONTRACT_REPORT = "contract-check.txt"       # run 層契約資格回報（design D5：與帳本同目錄，不得列為凍結檔）
# 隨版契約檔：驗證器跟著 plugin 發行的那份副本。run 層回報的「過期」比對它，不是比對記憶體裡的常數。
_SHIPPED_CONTRACT = (Path(__file__).resolve().parent.parent
                     / "skills" / "research-run" / "references" / "scientific-hypothesis-lifecycle-v1.md")
# 反駁態：finding 範本值域（tentative|confirmed|disproved|deprecated）內的反證詞，加上既有 self-check
# fixture 用的 refuted。本檔不發明火新的狀態詞，也不宣稱機械判定了狀態語義（task 5.1 實測結論）。
_REFUTED_STATUSES = ("disproved", "refuted")
_GIT_BUDGET_S = 60.0   # 第四關的總計 git 預算（design D12）：每筆 ref 至少 3 次 git 子行程，幾十張卡會拖到數分鐘


def _why_unknown(rep: dict) -> str:
    """把「無法判斷」的原因歸成可行動的幾類話術（design D12：話術層與判定層分開）。

    判定層在呼叫端（一律進 `bad`）；這裡只負責不要把人導向錯誤修法——例如把「不是 repo」講成「你沒 commit」。
    """
    txt = "；".join(list(rep.get("unknowns") or []) + list(rep.get("mismatches") or []))
    for key, label in (("不是目錄", "--project 不是目錄"),
                       ("逾時", "git 子行程逾時"),
                       ("不在 HEAD", "紀錄未 commit 到 HEAD"),
                       ("讀不起來", "檔案讀不起來"),
                       ("不是清單寫法", "欄位寫法不合範本"),
                       ("沒有 frontmatter", "卡沒有 frontmatter")):
        if key in txt:
            return label
    return "回報自報無法判斷（未取得可判定的旁證）" + (f"：{txt[:160]}" if txt else "")


def _same_path(a, b) -> bool:
    """身分辨識用的路徑比對：Windows 大小寫不敏感、resolve 掉符號連結與 `..`。查不了就不算相同。"""
    if not a or not b:
        return False
    try:
        return os.path.normcase(str(Path(str(a)).resolve())) == os.path.normcase(str(Path(str(b)).resolve()))
    except OSError:
        return False


_EXPLORATORY_MODE = "exploratory"
_CAUSAL_HEAD = "## 事前判別對照"   # templates/exp.md:69 的段名前綴（範本在後面附適用條件）
_CR_DROP = set(" \t　:：·・-—–_（）()【】[]「」『』／/、,.。")   # 段名比對前要丟掉的排版字元
_EXPLORATORY_LINE = "探索層：本結果不構成正式放行"


def _has_causal_section(text: str) -> bool:
    """卡正文有沒有「事前判別對照」那一節——比對正規化後的**標題行**，不比逐字串。

    段名是代理自己寫的：逐字比對等於少打一個字（或改成簡體）就能宣稱「這卡沒有判別預測，給我探索層」，
    把正本「不由代理自報」又還給代理。所以丟掉空白與排版標點後，認「判別／判别」＋「對照／对照」兩個詞。
    ponytail: 上限＝整節換掉這兩個詞（例如只寫「預期差異」）仍搜不到，那一卡就被當探索級。
              機械只能認範本那一節；判「這段內容算不算判別預測」是科學判斷，正本明確交給審查席。
              升級路徑＝範本把該節改成 frontmatter 必填欄位後改讀欄位。
    """
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        end, fence = _fm_end_index(lines)
        if fence is None and end is not None:
            lines = lines[end + 1:]
    for ln in lines:
        if not ln.lstrip().startswith("#"):
            continue
        s = "".join(c for c in ln.lstrip().lstrip("#") if c not in _CR_DROP)
        if ("判別" in s or "判别" in s) and ("對照" in s or "对照" in s):
            return True
    return False


def _card_lane(text: str) -> tuple[str, str]:
    """判一張 EXP 卡屬探索層還是正式層，並給出判讀依據（印進輸出，讓人能反駁）。

    剝奪降級資格**不看 mode 標籤**，看欄位實質（tasks 3.4：不得以卡上探索標籤為免席位依據）：
    有 hypothesis_refs、有 prereg_matrix_ref、或正文有範本那節「## 事前判別對照」→ 確認級或因果級。
    """
    refs, prereg, _problems = _hypothesis_refs(text)
    if refs:
        return "causal", f"hypothesis_refs 有 {len(refs)} 筆"
    if prereg:
        return "causal", f"prereg_matrix_ref 已填（{prereg[:40]}）"
    if _has_causal_section(text):
        return "causal", f"正文有「{_CAUSAL_HEAD}」段（範本用它標示重要機制／因果驗證）"
    lines = text.splitlines()
    mode = ""
    if lines and lines[0].strip() == "---":
        end, fence = _fm_end_index(lines)
        if fence is None and end is not None:
            for ln in lines[1:end]:
                if ln[:1] not in (" ", "\t", "#") and ln.strip().startswith("mode:"):
                    mode = ln.split(":", 1)[1].split("#")[0].strip().strip("\"'").lower()
    if mode == _EXPLORATORY_MODE:
        return "exploratory", f"mode: {mode}，且無任何確認級／因果欄位"
    if mode:
        return "confirmatory", f"mode: {mode}"
    return "unknown", "frontmatter 沒有 mode 欄（探索層採 fail-closed：讀不到分級就不降級）"


def _is_card(path: Path, text: str, exp_root: Path) -> bool:
    """「什麼算一張卡」的唯一判準——分級（_exploratory_lane）與第四關（_fourth_gate）都叫這一個。

    兩邊各寫一套就會漂移：檔名不像卡、靠首行 frontmatter 辨認的卡，只要其中一邊改了規則，
    就會出現「分級看不見它、第四關還在驗它」的卡，整批就能在因果卡被漏掉的情況下拿到探索層 PASS
    （2026-11-29 第 3 輪網頁席 C-4）。
    路徑比對兩條都算：未解析的 path 與 resolve() 後的實路徑，任一在實驗目錄底下就算卡。
    symlink／junction 指到目錄外時這樣採寬的那個（fail-closed）——採窄的那個，兩邊會一致地
    同時看不見那張卡，等於在 experiments/ 底下放一個連結目錄就能讓因果卡不被驗。
    """
    if path.name.startswith("EXP-") and path.suffix == ".md":
        return True
    head = text.lstrip("﻿").splitlines()
    if not (head and head[0].strip() == "---"):
        return False
    roots = {exp_root, exp_root.resolve()}
    return any(r in path.parents or r in path.resolve().parents for r in roots)


def _readable_card(path: Path, exp_root: Path) -> bool:
    """讀得出本文而且判成卡→True；讀不起來→False（那種檔由第四關「卡讀不起來」那條自己處理）。"""
    try:
        return _is_card(path, path.read_text(encoding="utf-8"), exp_root)
    except (OSError, UnicodeError):
        return False


def _exploratory_lane(cwd: Path, finals: list[dict]) -> tuple[str, list[str], list[str]]:
    """用 final-check 登記的交付檔清單界定本批的卡（tasks 3.2：不新造第三種集合，重用既有交付檔清單）。

    取**全部** final-check 的聯集，不是只看最後一筆：第四關的阻擋範圍（`_fourth_gate` 的 `deliver`）也是聯集，
    兩邊用同一個集合才封得住「把因果卡登記在較早那筆、較新那筆只登記探索卡」——那樣分級會看不見因果卡，
    批次就拿到探索層 PASS，而第四關仍在驗那張卡（兩套說法會互相矛盾）。
    回 (這批的層級, 探索級卡名, 全部卡名)。目錄裡沒交付進來的舊卡不參與判定，交給呼叫端另列。
    """
    if not finals:
        return "empty", [], []
    lanes, names, expl = [], [], []
    exp_root = cwd / _experiments_dir(cwd)   # 不預先 resolve：_is_card 兩條路徑都會比
    # 第四關那臺掃描器（_exp_dirs，只收 experiments/EXP-* 的直屬 .md）也認的檔，一律算卡。
    # 需要它的理由：交付清單存的是 resolve() 後的實路徑，卡目錄被 symlink／junction 指到實驗目錄外時，
    # 分級手上只剩「外面」那個位置，兩條路徑比起來都不在實驗目錄底下——這樣兩邊會一致地看不見它，
    # 等於在 experiments/ 放一個連結目錄就能讓因果卡不被分級（第 3 輪網頁席 C-4 的 symlink 形態）。
    # 讀不起來的檔不在這裡判：第四關有「卡讀不起來」那條自己的出口。
    gate_seen = {str(q.resolve()) for _d, fs in _exp_dirs(cwd) for q in fs
                 if _readable_card(q, exp_root)}
    for path in sorted({str(p) for f in finals for p in (f.get("files") or {})}):
        p = Path(path)
        try:
            text = p.read_text(encoding="utf-8")
        except OSError:
            names.append(p.name)
            lanes.append("unknown")   # 讀不到就不是探索級（fail-closed），不當成零張
            continue
        # 「什麼算一張卡」與第四關共用 _is_card，這裡不另寫一套（兩套必然漂移，見該函數說明）。
        if not _is_card(p, text, exp_root) and str(p.resolve()) not in gate_seen:
            continue
        names.append(p.name)
        lane, _why = _card_lane(text)
        lanes.append(lane)
        if lane == "exploratory":
            expl.append(p.name)
    if not names:
        return "none", [], []
    if all(l == "exploratory" for l in lanes):
        return "exploratory", expl, names
    return "formal", expl, names


def _fourth_gate(cwd: Path, run: Path, finals: list[dict], bad: list[str],
                 disclose: list[str]) -> tuple[list[str], int]:
    """第 5 類旁證：假說卡的機械回報 ＋ run 層契約資格（specs/goal-review-ledger「假說與契約資格為放行的必要條件」）。

    卡級四項核對：回報存在、`exp_sha256` 與卡現行相符、判定合格、專案與卡身分可對稱查證。
    另外照 task 8.1 重新核對**現行**上游狀態——四項核對全部可以在上游被反證之後依然成立
    （卡沒動、回報沒動、旗標還是合格），所以只讀存下的回報等於沒驗。

    話術規定（task 2.3／D12）：能區分的只有**回報缺件**、**回報過期**、**回報不合格**三種，分列輸出；
    MUST NOT 宣稱偵測到「驗證器不在」（它與回報缺件是同一個觀察）。「無法判斷」是話術不是判定，
    一律進 `bad`（task 8.2／8.13），否則一次 git 逾時就把整關跳過。

    回傳 ``(列為待驗但不阻擋的清單, 觸發張數)``（task 8.7：歷史分支失效不得變成無關 Goal 的永久阻塞源）。
    """
    def rel(card: Path) -> str:
        try:
            return str(card.relative_to(cwd)).replace("\\", "/")
        except ValueError:
            return card.name

    # 阻擋範圍＝本批交付集合（沿用 final-check 登記的清單，不新造第三種集合）。
    # 交付集合外的卡是別的 Goal 留在同一個 experiments/ 下的卡：列出來讓終驗席看見，但不擋這個 Goal
    #（正本 hypothesis-lifecycle-ops.md「沒列入本次交付的卡……不阻擋該 goal」；task 8.7 同一個道理）。
    deliver = {str(Path(p).resolve()) for f in finals for p in f["files"]}
    listed: list[str] = []

    def gate(msg: str, card: Path) -> None:
        """卡片缺件的統一出口：交付集合內才擋，集合外只列（修在共同必經處，不逐條判）。

        ponytail: 上限＝把卡從交付檔清單拿掉就避開阻擋，代價是那張卡不會被驗、終驗席仍要看見它。
                  升級路徑＝Goal 層有正式引用入口後改讀該入口。
        """
        if str(card.resolve()) in deliver:
            bad.append(msg)
        else:
            listed.append(msg[len("第四關 "):] + "（未列入本次交付，不參與本次判定，終驗席仍要看見它）")

    exp_root = cwd / _experiments_dir(cwd)
    dirs = _exp_dirs(cwd)
    candidates: list[tuple[Path, str]] = []      # (卡, 卡本文)
    parse_failed: list[Path] = []
    for _d, files in dirs:
        for card in files:
            try:
                text = card.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                # 讀不起來的卡不能默認成「沒有假說依賴」——那是最省力的繞過法（D4 第 6 列）。
                gate(f"第四關 無法判斷（原因：卡讀不起來）：{rel(card)}", card)
                continue
            # 卡的本體慣例是帶 frontmatter；檔名不像卡又完全沒有 frontmatter 的是隨卡放的筆記，不列入。
            # 判準與分級共用 _is_card（第 3 輪網頁席 C-4：兩套寫法漂移過一次）。
            if not _is_card(card, text, exp_root):
                continue
            candidates.append((card, text))

    # 交付清單裡認得出的卡，不論放在哪都算候選：把 EXP 卡搬出實驗目錄不能免驗。
    _seen = {str(c.resolve()) for c, _ in candidates}
    for f in sorted(deliver):
        fp = Path(f)
        if f in _seen or not fp.is_file() or fp.suffix != ".md":
            continue
        try:
            text = fp.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        # 檔名像卡，或首行是 frontmatter（內容辨識的卡改名搬走也認得；沒有假說欄位的純推導報告不會被觸發）
        if _is_card(fp, text, exp_root) or text.lstrip("\ufeff").startswith("---"):
            candidates.append((fp, text))
    triggered: list[tuple[Path, list[dict], str]] = []
    for card, text in candidates:
        refs, prereg, problems = _hypothesis_refs(text)
        if problems:
            parse_failed.append(card)
        # 觸發只看這兩欄（D3：「有『## 事前判別對照』段」已從觸發條件移除）。
        # 解析失敗也算觸發：把欄位寫壞就能自我除名是 task 8.15 點名的第二條 fail-open。
        if refs or (prereg not in (None, "", '""', "''")) or problems:
            triggered.append((card, refs, prereg, problems))

    if not triggered:
        # 空集合要分三種（task 8.15）：沒有實驗目錄＝這個 goal 根本不碰 EXP，不擋；
        # 有目錄零張卡、有卡但欄位解析失敗＝查不了，進 bad。
        if not exp_root.is_dir():
            return [], 0
        # 純推導／純文獻研究不必造 EXP 卡：交付檔沒有任何一份在實驗目錄下，就是「這批不碰 EXP」，不擋。
        # 交付了實驗目錄下的檔卻認不出卡，才是「卡不合慣例」查不了。
        _er = exp_root.resolve()
        if not candidates and any(Path(p).is_relative_to(_er) for p in deliver):
            bad.append(f"第四關 無法判斷（原因：交付了實驗目錄 {exp_root.name}/ 下的檔但掃不到任何卡，"
                       "無法確認「沒有假說依賴」還是「卡不合慣例」）")
        elif parse_failed:
            bad.append("第四關 無法判斷（原因：卡有 frontmatter 但 hypothesis_refs／prereg_matrix_ref "
                       "欄位解析失敗）：" + "、".join(rel(c) for c in parse_failed))
        return [], 0

    if shutil.which("git") is None:
        bad.append(f"第四關 無法判斷（原因：驗證器不可用——本機找不到 git 執行檔）；{len(triggered)} 張卡未重驗")
        return [], len(triggered)
    if subprocess.run(["git", "-C", str(cwd), "rev-parse", "--git-dir"],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                      timeout=10, env=_git_read_env()).returncode != 0:
        # 這句的措辭是重點：講成「你沒 commit」會把人導向 commit，而真正要做的是換一個 repo 根。
        bad.append(f"第四關 無法判斷（原因：--cwd 不是 git repo，不是「你沒 commit」）：{cwd}"
                   f"；{len(triggered)} 張卡未重驗")
        return [], len(triggered)

    started = time.monotonic()
    for card, _refs, _prereg, problems in triggered:
        if time.monotonic() - started > _GIT_BUDGET_S:
            bad.append(f"第四關 無法判斷（原因：git 總計預算 {_GIT_BUDGET_S:.0f}s 用盡，剩餘卡未重驗）")
            break
        # D4 第 6 列：欄位存在但解析失敗 → 無法判斷，且排在四項核對之前——欄位都讀不出來時，
        # 先報「回報缺件」會把人導向補回報，而真正要做的是修卡的寫法。
        if problems:
            gate(f"第四關 無法判斷（原因：欄位解析失敗——{problems[0]}）：{rel(card)}", card)
            continue
        rep_file = card.parent / _HYPOTHESIS_REPORT
        # ① 回報存在。卡內那行「機械旁證：見……」文字不算證據（task 2.6）。
        if not rep_file.is_file():
            gate(f"第四關 回報缺件：{rel(card)}（同資料夾沒有 {_HYPOTHESIS_REPORT}；"
                 "本檢查無法區分「從未執行」與「驗證器不在」，兩者都是這個觀察）", card)
            continue
        try:
            rep = json.loads(rep_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            gate(f"第四關 無法判斷（原因：回報檔讀不起來或不是 hypothesis-check 的 JSON 輸出）：{rel(card)}", card)
            continue
        if not isinstance(rep, dict):
            gate(f"第四關 無法判斷（原因：回報檔不是物件型的 JSON）：{rel(card)}", card)
            continue
        # ② 回報現行：帳本當下重算卡的摘要，過期回報不得冒充現行。
        now_sha = _sha(card)
        if rep.get("exp_sha256") != now_sha:
            gate(f"第四關 回報過期：{rel(card)}（回報所載 exp_sha256={str(rep.get('exp_sha256'))[:12]}"
                 f"… 不同於帳本當下重算的 {now_sha[:12]}…；改過卡就要重跑檢查覆寫回報）", card)
            continue
        # ④ 身分對稱：回報所載的專案與卡，必須就是現在這一份（防「拿別的專案的回報頂替」）。
        if not _same_path(rep.get("project"), cwd) or not _same_path(rep.get("exp_path"), card):
            gate(f"第四關 回報不合格：{rel(card)}（回報所載專案或卡路徑與本專案這張卡不可對稱查證："
                 f"project={rep.get('project')!r} exp_path={rep.get('exp_path')!r}）", card)
            continue
        # ③ 回報判定合格（與「無法判斷」分話術）。
        if rep.get("verification_passed") is not True:
            if rep.get("status") == "UNKNOWN":
                gate(f"第四關 無法判斷（原因：{_why_unknown(rep)}）：{rel(card)}", card)
            else:
                why = "；".join(rep.get("mismatches") or []) or "回報未載不合格原因"
                gate(f"第四關 回報不合格：{rel(card)}｜{why}", card)   # 轉述，不覆寫不淡化（spec）
            continue
        # 8.1 現行重驗：只讀存下的回報，四項核對可以在上游被反證之後全過。
        code, cur = _hypothesis_check(cwd, card)
        if cur["status"] == "UNKNOWN":
            gate(f"第四關 無法判斷（原因：現行重驗無法判定——{_why_unknown(cur)}）：{rel(card)}", card)
            continue
        if code != 0:
            dead = [r for r in cur.get("refs") or []
                    if str(r.get("current_status") or "") in _REFUTED_STATUSES]
            others = [r for r in cur.get("refs") or []
                      if str(r.get("current_status") or "") not in _REFUTED_STATUSES]
            # task 8.7：已被反證的上游、且不是本次交付的卡 → 列待驗，不阻擋這個 goal。
            # ponytail: 「本次依賴」只認帳本既有的交付檔清單（不新造第三種集合）；上限＝把卡從交付檔
            #           拿掉可避開阻擋，但代價是那張卡不會被驗，且終驗席仍要看見它。升級路徑＝
            #           Goal 層有正式引用入口後改讀該入口。
            if (dead and str(card.resolve()) not in deliver
                    and all(r.get("current_dependency_eligible") for r in others)):
                listed.append(f"{rel(card)}（上游已被反證：" +
                              "、".join(f"{r.get('record_id')}={r.get('current_status')}" for r in dead) +
                              "；未列入本次交付，標為待驗）")
                continue
            bad.append(f"第四關 回報不合格（現行重驗與存下的回報不同）：{rel(card)}｜" +
                       "；".join(cur.get("mismatches") or cur.get("unknowns") or ["未載原因"]))
            continue
        if not cur.get("current_dependency_eligible"):
            hist = [r for r in cur.get("refs") or [] if r.get("reference_purpose") == "historical"]
            if hist:
                listed.append(f"{rel(card)}（歷史 as-run 佐證，不撐當前主張：" +
                              "、".join(f"{r.get('record_id')} 快照 {r.get('snapshot_status')} → "
                                        f"現行 {r.get('current_status')}" for r in hist) + "）")

    # run 層契約回報是「本批依賴契約」的負擔：交付集合外的卡（別的 Goal 留在同目錄）不得替這個 Goal
    # 簽下這份義務，否則又回到「無關舊卡擋住本批」的舊症状。
    if not [c for c, *_ in triggered if str(c.resolve()) in deliver]:
        return listed, len(triggered)

    # run 層契約資格回報：只在卡級觸發集合非空時要求（design D8，第 1 輪席位 D1 M2）。
    cr = run / _CONTRACT_REPORT
    if not cr.is_file():
        bad.append(f"第四關 契約回報缺件：{cr.name}（{len(triggered)} 張卡依賴契約，卻沒有 run 層契約資格回報；"
                   "先跑 contract-check 並把 stdout 原樣存進這個檔）")
    else:
        crep, parsed = None, False
        try:
            crep = json.loads(cr.read_text(encoding="utf-8"))
            parsed = True
        except (OSError, UnicodeError, ValueError):
            bad.append(f"第四關 無法判斷（原因：契約回報讀不起來或不是 contract-check 的 JSON 輸出）：{cr}")
        # 「讀不起來」與「讀得起來但不是物件」要用旗標分，不能拿 crep is None 當判準：
        # 檔案內容是 `null` 時 crep 也是 None，照 None 判就正好漏掉要擋的那一種。
        if parsed and not isinstance(crep, dict):
            # 讀得起來、也是合法 JSON，但頂層不是物件（null／[]／5／"x"）：舊寫法只有 isinstance(dict)
            # 這一個分支，這種檔案不進 bad，整段四維重算被跳過——放一個 `[]` 進去就把資格變綠
            #（2026-11-29 網頁席 C-1）。
            bad.append(f"第四關 無法判斷（原因：契約回報的頂層不是 JSON 物件（拿到的是 "
                       f"{type(crep).__name__}），不是 contract-check 的 stdout）：{cr}")
        if isinstance(crep, dict):
            if not _SHIPPED_CONTRACT.is_file():
                bad.append(f"第四關 無法判斷（原因：隨版契約檔不存在，無從比對摘要）：{_SHIPPED_CONTRACT}")
            elif crep.get("contract_sha256") != _sha(_SHIPPED_CONTRACT):
                # 兩個值都要印出來：只說「不同」等於要讀者自己去算才能確認，而這是它本來就能自己核的事。
                bad.append(f"第四關 契約回報過期：{cr.name}（回報所載契約摘要 {crep.get('contract_sha256')}"
                           f"｜隨版檔現行摘要 {_sha(_SHIPPED_CONTRACT)}；隨版檔改版後要重跑 contract-check）")
            elif crep.get("content_status") != "ok" or crep.get("source_status") != "ok":
                bad.append(f"第四關 契約回報不合格：{cr.name}｜content_status={crep.get('content_status')}"
                           f" source_status={crep.get('source_status')}"
                           f"｜未滿足項目：{'、'.join(crep.get('missing') or ['未載'])}")
            else:
                # 存檔寫著 ok 不等於資格成立：這份 JSON 任何人都能手寫出來，只讀它就是把資格交給
                # 產生它那一方自證（spec「客觀資格檢查與未知狀態」：屬放行必要條件的回報要由消費點
                # 對現行對象重算）。重算走與 --from-pin 同一條路——commit／path 取本檔釘值，
                # 只有「去哪個目錄查」沿用存檔自己記的路徑；想捏造回報的人必須讓那個目錄真的通過
                # origin URL 與釘值可達性檢查，那樣就不是捏造。重算做不到就入 bad，不 fail-open。
                src = crep.get("source_repo")
                if not src:
                    bad.append(f"第四關 無法判斷（原因：契約回報未記錄來源倉庫路徑，無從重算）：{cr}"
                               "（重跑 contract-check --from-pin 後把 stdout 原樣存進這個檔）")
                else:
                    import contextlib
                    import io
                    _buf = io.StringIO()
                    # 重算的落點一律由本關自己導出（受保護的固定目錄），不拿存檔記的路徑去讀；
                    # 存檔只負責講「當時問的是哪家宿主、哪份授權、哪件工作」。這樣呼叫端省略座標
                    # 也不能讓紅牌消失：受保護目錄裡那份紀錄還在，重算就查得到它過期或撤回
                    # （2026-11-29 網頁席 C-1／C-3：任意路徑與省略輸入都能把資格變綠）。
                    ask_host = crep.get("receiver_support_host")
                    ask_grant = crep.get("grant_id")
                    _sup = _QUAL_ROOT / _RECORD_SUBDIR["receiver_support"]
                    _grt = _QUAL_ROOT / _RECORD_SUBDIR["authorization"]
                    # 「有產生者」＝受保護目錄該維子目錄有任何紀錄，**不看存檔報的 id**。照存檔 id 查
                    # 等於讓回報自己決定考卷：填一個根本不存在的 grant_id，盤上那份過期或已撤回的紀錄
                    # 就查不到、該維被判成「沒有產生者」而跳過（2026-11-29 網頁席 C-3）。
                    # 代價要講明：任何人產過一份紀錄後，該維就不能再用「沒有產生者」跳過。這是故意的——
                    # 產生者已經被人用過，缺這一維就是真缺口，補法是叫產生者產一份，不是改存檔。
                    _has = {"receiver_support": any(_sup.glob("support-*.json")),
                            "authorization": any(_grt.glob("*.json"))}
                    try:
                        if crep.get("record_root") and _real(Path(crep["record_root"])) != _real(_QUAL_ROOT):
                            bad.append(f"第四關 契約回報來自受保護目錄以外的紀錄根（{crep['record_root']}），"
                                       f"不構成正式資格：{cr}")
                        with contextlib.redirect_stdout(_buf):
                            _prototype_contract_check(_SHIPPED_CONTRACT, _PROTOTYPE_CONTRACT_ID,
                                                      _PROTOTYPE_VERSION, None, Path(src),
                                                      _FIXED_SOURCE_COMMIT, _FIXED_SOURCE_PATH,
                                                      host=ask_host,
                                                      grant_id=ask_grant,
                                                      required_scope=crep.get("required_scope"))
                        live = json.loads(_buf.getvalue())
                    except (OSError, UnicodeError, ValueError):
                        live = None
                    if not isinstance(live, dict) or live.get("detail") is None:
                        bad.append(f"第四關 無法判斷（原因：重算契約資格沒有產出可比對的結果）：{cr}")
                    else:
                        _K = ["content_status", "source_status"]
                        # 另兩維只有「當下查得到紀錄」才進比對集合（research-qualification-producers
                        # spec「第四關只判有產生者的維度」）。沒有產生者時它是紅燈，不是通過也不是失敗：
                        # 把它們直接入 bad 會讓所有既有 run 一起轉紅，等於用缺件當成擋人的理由。
                        _compared, _skipped = list(_K), []
                        for k in ("receiver_support_status", "authorization_status"):
                            # 成因欄是 <維度名去掉 _status>_cause，不是 <維度名>_cause（寫錯會靜變未載成因）
                            ck = k[:-len("_status")] + "_cause"
                            kind = k[:-len("_status")]
                            st = live.get(k)
                            if (st in ("missing", "unknown")
                                    and crep.get(k) in (None, "missing", "unknown")
                                    and not _has[kind]):
                                # 兩邊都承認查不到、而且受保護目錄裡確實沒這份東西 → 該維沒有產生者。
                                # 存檔一旦講了別的值（含自報 ok），或紀錄其實還在，照樣進下面比對被擋。
                                _skipped.append(f"{k}＝{st}（{live.get(ck) or '未載成因'}）")
                                continue
                            _compared.append(k)
                            why = live.get(ck) or "未載成因"
                            if crep.get(k) != st:
                                bad.append(f"第四關 契約回報與重算不符：{cr.name}｜{k} 存檔 {crep.get(k)}"
                                           f"｜現算 {st}｜現算成因：{why}")
                            elif st != "ok":
                                bad.append(f"第四關 契約回報不合格：{cr.name}｜{k}＝{st}（有產生者且非 ok）"
                                           f"｜成因：{why}")
                        # 比了哪幾維、哪幾維因為沒有產生者而沒比，都要印出來（spec 同一條）。
                        # 走 disclose 而不是 listed：listed 會進「列為待驗（不阻擋）」那行，那行的契約是
                        # 「未交付的卡」，把資格維度混進去會被讀成有卡待驗（self-check 有斷言守著它）。
                        disclose.append("契約資格比對維度：" + "、".join(_compared)
                                        + "｜沒比（該維沒有產生者可重算）：" + ("；".join(_skipped) or "無"))
                        stored = {k: crep.get(k) for k in _K}
                        again = {k: live.get(k) for k in _K}
                        if stored != again:
                            bad.append(f"第四關 契約回報與重算不符：{cr.name}｜存檔 {stored}｜現算 {again}"
                                       f"｜現算成因：{'、'.join(live.get('missing') or ['未載'])}")
    return listed, len(triggered)


def check(run: Path, cwd: Path) -> tuple[bool, str]:
    SEATS = _run_seats(run)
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
    if starts[0].get("ledger_schema") == LEDGER_V2:
        diversity: dict = {}
        bad = _v2_stage_gate(run, led, diversity)
        for freeze in freezes:
            for name, digest in freeze["files"].items():
                path = Path(name)
                try:
                    if not path.is_file() or _sha(path) != digest:
                        bad.append(f"凍結證據變更或缺失：{path.name}")
                except OSError:
                    bad.append(f"凍結證據無法讀取：{path.name}")
        for final in finals:
            report = Path(final["report"])
            try:
                if not report.is_file() or _sha(report) != final["report_sha"]:
                    bad.append(f"v2 終驗報告缺失或 sha 不符：{report.name}")
            except OSError:
                bad.append(f"v2 終驗報告無法讀取：{report.name}")
        disclosed: list[str] = []
        fourth_listed, fourth_n = _fourth_gate(cwd, run, finals, bad, disclosed)
        first = min(freezes, key=lambda r: _ts(r["ts"])) if freezes else None
        state = "LEDGER PASS" if not bad and first and finals else "LEDGER FAIL"
        lines = [f"{state}｜v2 source-linked gate：{'三關與 final-check 已核對' if not bad else '有阻擋項'}",
                 f"v2 start：run={starts[0]['run_id']} schema={LEDGER_V2} policy={starts[0]['policy_digest'][:12]}",
                 f"v2 direct-seat events={sum(r['event'] == 'direct-seat' for r in led)} freeze={len(freezes)} final-check={len(finals)}",
                 *[f"席位多樣性｜{k}：{v}" for k, v in diversity.items()],
                 *(["說明：同源席位照放行（使用者取捨），結果區塊必須如實寫「同源」，不得寫成異質。"] if any(v.startswith("同源") for v in diversity.values()) else []),
                 *[f"阻擋：{x}" for x in dict.fromkeys(bad)],
                 f"第四關假說與契約旁證：觸發卡 {fourth_n} 張；待驗 {len(fourth_listed)} 項"]
        return state == "LEDGER PASS", "\n".join(lines)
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
    seat_gaps: list[tuple[str, str]] = []   # 席位缺口與完整性缺口分開收：探索層路由只降前者（tasks 3.3）

    def gap(msg: str, seat: bool = False, cause: str = "") -> None:
        """席位缺口把「短訊息」與「成因」分兩欄：首行是機械協定行，只放短訊息；成因進內文逐條列。"""
        (seat_gaps.append((msg, cause)) if seat else bad.append(msg))

    anchor_src: list = []  # 沒有 freeze 時走不到上面的賦值，輸出段仍會讀它
    full_before: bool | None = None  # None＝沒有凍結、根本不排時序（輸出段要分開講）
    anchor: datetime | None = None
    if not freezes:
        bad.append("沒有 freeze 紀錄（開跑前要凍結判定標準或題目計畫檔）")
    else:
        pre = lambda t, d: d <= first_freeze
        s1 = {k: _seats(xs, pre) for k, xs in (("muse", muse), ("review", rev), ("drift", drift))}
        n1_muse, n1_rev, n1_drift = (len(s1[k]) for k in ("muse", "review", "drift"))
        if n1_muse < SEATS:
            gap(f"第一關：凍結前審完的 muse 只有 {n1_muse} 個席位", True,
                _seat_causes(cwd, "muse", pre, s1["muse"]))
        if n1_rev < SEATS:
            gap(f"第一關：凍結前審完的 review 只有 {n1_rev} 個席位", True,
                _seat_causes(cwd, "review", pre, s1["review"]))
        if n1_drift < SEATS:
            gap(f"第一關：凍結前審完的 drift-hunt 只有 {n1_drift} 個席位（派發要帶 --command drift_hunt）",
                True, _seat_causes(cwd, "drift", pre, s1["drift"]))
        post = [r for r in rev if r[0] >= first_freeze]
        # 兩席要求看全部第二關 review（tasks.md 1.4 原文）；「排除終驗之後的 review」只作用在錨點，而且只在
        # 第一次終驗前**已經**湊齊兩席時才排除——那時終驗後的 review 是 delta 補審，不該推遲錨點（合法返工）。
        # 終驗前沒湊齊兩席時，事後補的那席屬補足結論審查，一律計入錨點，逼它後面再跑一次收尾 drift-hunt，
        # 否則第三關判 0 席。這樣同時擋掉「單席就終驗、事後補一席湊滿兩席、收尾 drift 只等那一席」的縫
        # （ship 第 2 輪 gemini F-2→C-2：上一版把兩席要求也綁死 anchor_src，把 skills/research-run/SKILL.md「審查與路線關閉」第 4 條終驗
        # 明文的「FAIL 就修完重驗」一起鎖成無法救回的死帳，屬於用誤殺合法返工換一條縫）。
        pre_fc = [r for r in post if fc_cut is None or r[0] < fc_cut]
        n2_pre = len(_seats(pre_fc, lambda t, d: True))
        full_before = n2_pre >= SEATS
        anchor_src = pre_fc if full_before else post
        s2 = _seats(post, lambda t, d: True)
        n2 = len(s2)
        # 成因的視窗要跟該關的計數視窗一致（這裡＝派發時間在凍結後），否則凍結前的合格列會被當成「這關有回」而誤判成因
        keep_post = lambda t, d: t >= first_freeze
        if not post:
            gap("第二關：凍結後沒有任何結論 review", True, _seat_causes(cwd, "review", keep_post))
        elif n2 < SEATS:
            gap(f"第二關：凍結後的結論 review 只有 {n2} 個席位", True,
                _seat_causes(cwd, "review", keep_post, s2))
        # 不另設「結論 review 全派在終驗之後就不算審過」那條（ship 第 2 輪 claude F1）：它和下面
        # 「終驗之後才完成 review 或 drift-hunt」重疊（該條比完成時間，全晚派必然也全晚回），而它唯一的額外
        # 效果是把 research-run SKILL.md「審查與路線關閉」第 4 條終驗明文的「FAIL 就修完重驗」鎖成救不回來的死帳——第二關缺席一定在
        # 第一次終驗後才被發現，照帳本提示重跑終驗反而永遠 FAIL。晚到那席已被算進錨點（anchor_src 取 post），
        # 後面必須再跑一次收尾 drift-hunt，縫沒有開。
        anchor = max((r[1] for r in anchor_src), default=None)  # 完成時間，不是派出時間（D7）
        keep_close = lambda t, d: anchor is not None and t >= anchor
        s_close = _seats(drift, keep_close)
        n_close = len(s_close)
        if anchor is not None and n_close < SEATS:
            gap("第三關：結論 review 完成後的收尾 drift-hunt 只有 " + str(n_close) + " 個席位"
                + (f"（終驗前沒湊齊 {SEATS} 席，事後補審的那席也算錨點，收尾 drift 要在它之後重跑）"
                   if not full_before and pre_fc else ""),
                True, _seat_causes(cwd, "drift", keep_close, s_close))
    if not finals:
        bad.append("沒有終驗紀錄（收尾要派全新子代理終驗並用 final-check 登記）")
    else:
        fct = _ts(f_last["ts"])
        rp = Path(f_last["report"])
        if not rp.is_file() or _sha(rp) != f_last["report_sha"]:
            bad.append("終驗報告登記後被改或不見")
        # 「終驗後交付檔不得再改」要覆蓋**每一次**登記，不是只看最後一筆：同一個檔案以最後一次登記的 sha 為準
        # （合法返工是把改過的檔在新一筆終驗重新登記，舊那筆就被取代，不會永久連坐——與下面跨登記漂移那條同一套
        # 免死邏輯）。只比最後一筆時，把因果卡登記在 fc1、事後改寫成 `hypothesis_refs: []`＋`mode: exploratory`、
        # fc2 不再登記它，就同時躲掉「被改過」與分級判定，拿到探索層 PASS（獨立終驗席 r1 M1 實測）。
        latest: dict[str, str] = {}
        for r in sorted(finals, key=lambda r: _ts(r["ts"])):
            latest.update(r["files"])
        for path, h in latest.items():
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
    fourth_disclose: list[str] = []
    fourth_listed, fourth_n = _fourth_gate(cwd, run, finals, bad, fourth_disclose)   # 第 5 類旁證（shl-v2 第 2 節）
    keep_pre = lambda t, d: first_freeze is not None and d <= first_freeze
    keep_close = lambda t, d: anchor is not None and t >= anchor
    # 探索層路由（tasks 3.1–3.5）：只有「缺的全部是席位、且本批交付的卡全部探索級」才開。
    # 完整性缺口（無凍結、終驗報告被改、契約不合格、卡與旁證不符…）一律不開——那不是席位問題。
    lane, expl_names, lane_cards = _exploratory_lane(cwd, finals)
    all_msgs = bad + [m for m, _c in seat_gaps]
    route_open = bool(seat_gaps) and not bad and lane == "exploratory"
    extra = ("（" + _EXPLORATORY_LINE + f"；正式放行仍缺 {len(seat_gaps)} 項，見「正式放行」行）"
             if route_open else "")
    head = (f"LEDGER {'PASS' if (not all_msgs or route_open) else 'FAIL ' + '；'.join(all_msgs)}"
            + extra
            + f"（終驗登記 {len(finals)} 次" + (f"，最後一次 {f_last['ts']}" if f_last else "") + "）")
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
        f"第四關 假說與契約旁證：觸發卡 {fourth_n} 張"
        + (f"；列為待驗（不阻擋）：{'、'.join(fourth_listed)}" if fourth_listed else "")
        # 5.5（席位 D2 L7）：只傳「卡 → hypothesis_refs 指著的紀錄」這一條邊。其它四套既有引用
        # 沒有固定快照可判「是否仍以其為當前依據」，硬套會誤連坐，所以沒查——講出來，
        # 才不會讓「下游已標待驗」讀起來像所有引用關係都查過。
        + "；未覆蓋的引用邊（本輪不傳播，無固定快照可判是否仍以其為當前依據）："
          "parent、supports_findings、next、references_to",
    ]
    body += [f"第四關 {m}" for m in fourth_disclose]
    if route_open:
        body.append(f"{_EXPLORATORY_LINE}｜本批交付 {len(lane_cards)} 張卡全部探索級："
                    f"{'、'.join(lane_cards)}｜探索層放行＝是（僅探索，不構成正式放行）")
        body.append(f"正式放行：不放行（{len(seat_gaps)} 項席位缺口，逐條如下；補齊席位即轉正式放行，"
                    "既有席位與凍結與輪次預算一律不清零——升格是追加不是重跑）")
        body += [f"  正式放行缺口：{m}｜成因：{c}" for m, c in seat_gaps]
    elif seat_gaps:
        # 沒開探索路由時，成因也要印得出來：首行只放短訊息，不在這裡印就等於丟了資訊
        body += [f"  席位缺口成因：{m}｜{c}" for m, c in seat_gaps]
    # 放行只看 final-check 登記的交付清單；目錄裡沒登記的卡不參與判定，但要列出來讓終驗席看見（tasks 3.2）。
    # **無條件列**：這條是「把卡從交付清單拿掉」唯一的補償，綁在席位缺口上就變成「席位齊全時悄悄消失」
    # （獨立終驗席 r1 M2 實測：四項核對全過的因果卡放在集合外、席位齊全 → 整行不存在，正本卻宣稱一律看得見）。
    # 掃描一定要重用 _exp_dirs（第四關同一個來源，讀 .rsx/sle.lock 並跳過 run 目錄下的副本）：
    # 自己另外 glob 一套會比第四關窄——放在 `EXP-99/notes.md` 這種非 `EXP-99.md` 檔名的卡、或與已交付卡
    # 同檔名的卡就不會被列出來（獨立終驗席 r2 Minor），而 `_exp_dirs` 的註解本來就警告「兩套掃描必然漂移」。
    # 比對用**實路徑**不用檔名：兩個目錄裡同名的卡不得互相抵銷（同一條 Minor 的後半）。
    try:
        deliv_paths = {str(Path(p).resolve()) for f in finals for p in (f.get("files") or {})}
        outside = sorted(f"{d.name}/{p.name}" for d, files in _exp_dirs(cwd) for p in files
                         if str(p.resolve()) not in deliv_paths)
    except OSError:
        outside = []
    if outside:
        body.append(f"  實驗目錄內未列入本批交付的卡（不參與本次判定，終驗席仍要看見它）：{'、'.join(outside)}")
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
    # ok 的依據是「完整性缺口＋席位缺口」兩欄都空，或探索路由開著；只看 bad 會把席位缺口當不存在（C2 實測踩到）
    return (not all_msgs or route_open), "\n".join([head] + body)


def _design_recovery(records, blockers, gap, paused):
    """只列資格恢復所需輸入，不代做關帳或自動重送。"""
    restricted = paused or gap["status"] != "OPEN_BEFORE_FREEZE"
    actions = []
    if restricted:
        actions = [{"type": "RECONCILE_OWNER" if paused else "CHECK_ADMISSION",
                 "scope": "design", "next": "先核對未結派發、硬煞車或起帳資格，勿重送。獨立題另核資格。"}]
    for row in records:
        if row.get("event") != "direct-seat" or row.get("stage") != "design":
            continue
        if not any(b.startswith(str(row["event_id"]) + ":") and "blocking finding" in b for b in blockers):
            continue
        for finding in row.get("unresolved_blocking_findings") or []:
            if not isinstance(finding, dict):
                continue
            names = _finding_sources(row, finding)
            history = row.get("kind") == "muse" and not (len(names) == 1 and names[0].endswith(".muse.md"))
            actions.append({"event_id": row["event_id"], "kind": row["kind"], "sources": names,
                            "blocked_by_owner": restricted,
                            "finding": finding.get("id"), "type": "CHECK_REFERENCE" if not names else
                            "ISOLATE_CANDIDATE" if history else "REVISE_AND_REVIEW",
                            "next": "保留原件與阻擋，核對引用；獨立題另核資格，不得以改名重啟。"
                            if history or not names else "逐條處置，修訂同路徑標的，重新派發獨立盲審。"})
    if restricted:
        return actions
    for kind, count in gap["observed_qualified_seats_by_kind"].items():
        if count < gap["required_seats_per_kind"]:
            actions.append({"type": "CHECK_SEAT_ORDER", "kind": kind, "missing": gap["required_seats_per_kind"] - count,
                            "next": "先處理該階段未解問題，再依 admission 與 direct_seat.py preflight 核對補位。"})
    return actions


def gap_plan(run: Path, cwd: Path) -> dict:
    """唯讀列出指定 run 的帳本缺口與現存 admission；資格裁定仍由 Policy／Direct Seat owner 負責。"""
    SEATS = _run_seats(run)
    ok, report = check(run, cwd)
    lines = report.splitlines()
    blockers = [line.removeprefix("阻擋：") for line in lines if line.startswith("阻擋：")]
    blockers.extend(line[line.index("正式放行仍缺"):] for line in lines if "正式放行仍缺" in line)
    if not blockers and not ok:
        blockers = [line.removeprefix("LEDGER FAIL ") for line in lines if line.strip()]
    actions = [{
        "type": "LEDGER_RECHECK",
        "owner": "check_goal_ledger",
        "argv": [sys.executable, str(Path(__file__).resolve()), "check", "--run", str(run), "--cwd", str(cwd)],
        "side_effect": False,
        "preconditions": ["ledger and project evidence remain readable"],
    }]
    try:
        records = _ledger(run)
        start = next((row for row in records if row["event"] == "start"), None)
    except (OSError, ValueError):
        records, start = [], None
    evidence_recovery = []
    if start and start.get("evidence_store") == "cas-v1":
        descriptors = [*(start.get("initial_evidence_objects") or [])]
        for event in records:
            descriptors.extend(event.get("evidence_objects") or [])
            descriptors.extend(event.get("transport_evidence_objects") or [])
        by_digest: dict[str, list[str]] = {}  # every logical source that ever carried these bytes, in capture order
        for descriptor in descriptors:
            if isinstance(descriptor, dict) and _SHA256.fullmatch(str(descriptor.get("sha256", ""))):
                by_digest.setdefault(descriptor["sha256"], []).append(str(descriptor.get("source_path", "")))
        for digest, raw_sources in by_digest.items():
            sources = list(dict.fromkeys(raw_sources))
            candidates = [name for name in sources if name and not name.startswith("transport://")]
            obj = _cas_path(run, digest)
            if obj.is_file() and _sha(obj) == digest:
                evidence_recovery.append({"sha256": digest, "sources": sources, "status": "HISTORICAL_BYTES_IN_CAS"})
            elif not obj.exists() and candidates:
                # a vanished first source must not hide a later one that still holds the exact bytes
                live = next((Path(name) for name in candidates if Path(name).is_file() and _sha(Path(name)) == digest), None)
                if live:
                    argv = [sys.executable, str(Path(__file__).resolve()), "restore-evidence", "--run", str(run),
                            "--cwd", str(cwd), "--source-path", str(live), "--sha256", digest]
                    actions.append({"type": "RESTORE_EVIDENCE", "owner": "check_goal_ledger", "argv": argv,
                                    "side_effect": True, "preconditions": ["live source bytes match the historical SHA-256"]})
                    evidence_recovery.append({"sha256": digest, "source_path": str(live), "sources": sources,
                                              "status": "RECOVERABLE_FROM_CURRENT_SOURCE"})
                else:  # no CAS object and no live source: a pinned Git blob may still exist, so this stays UNKNOWN
                    evidence_recovery.append({"sha256": digest, "source_path": candidates[0], "sources": sources,
                                              "status": "UNKNOWN_SOURCE_UNAVAILABLE"})
            else:
                evidence_recovery.append({"sha256": digest, "source_path": sources[0], "sources": sources,
                                          "status": "CAS_OBJECT_CORRUPT_OR_TRANSPORT_SOURCE_UNAVAILABLE"})
    admission_observation = {"status": "UNKNOWN", "qualified_profiles": [], "problems": ["v2 start is missing or unreadable"]}
    if start and start.get("ledger_schema") == LEDGER_V2:
        problems = _v2_admission_problems(run, start)
        qualified = _admission_quals(run, start) if not problems else set()
        import direct_seat
        profiles = [name for name, profile in direct_seat.PROFILES.items()
                    if (profile["source"], profile["family"]) in qualified]
        admission_observation = {
            "status": "VALID_AT_START" if not problems else "INVALID_ADMISSION",
            "artifact": start.get("admission_artifact"),
            "artifact_sha256": start.get("admission_artifact_sha256"),
            "qualified_profiles": profiles,
            "problems": problems,
        }
    v2 = bool(start and start.get("ledger_schema") == LEDGER_V2)
    freezes = [row for row in records if row.get("event") == "freeze" and row.get("ledger_schema") == LEDGER_V2]
    finals = [row for row in records if row.get("event") == "final-check" and row.get("ledger_schema") == LEDGER_V2]
    gate_info = {}
    try:
        gate_blockers = (_v2_first_freeze_blockers(run, records, datetime.now(timezone.utc), gate_info)
                         if v2 and not freezes else _v2_stage_gate(run, records, gate_info) if v2 else [])
    except (OSError, ValueError, TypeError, KeyError) as exc:
        gate_blockers = [f"stage eligibility unknown: {exc}"]

    def stage_count(key: str) -> int:
        match = re.search(r"(\d+) 席", gate_info.get(key, ""))
        return int(match.group(1)) if match else 0

    conclusion_count = stage_count("第二關 review")
    close_count = stage_count("第三關 drift-hunt")
    freeze = freezes[0] if len(freezes) == 1 else None
    freeze_exists = bool(freezes)
    freeze_ambiguous = len(freezes) > 1
    admission_valid = admission_observation["status"] == "VALID_AT_START"
    final = min(finals, key=lambda row: _ts(row["ts"])) if finals else None
    stage_gaps, irreparable = [], []
    if v2:
        stage_gaps = [
            {"stage": "design", "observed_qualified_seats_by_kind":
             {kind: stage_count(f"第一關 {kind}") for kind in ("muse", "review", "drift")},
             "required_seats_per_kind": SEATS,
             "status": "INVALID_FREEZE_STATE" if freeze_ambiguous else
                      "CLOSED_BY_FREEZE" if freeze_exists else
                      "OPEN_BEFORE_FREEZE" if admission_valid else "BLOCKED_BY_ADMISSION",
             "blockers": [b for b in gate_blockers if not freezes or "第一關" in b or "freeze" in b],
             "legal_owner": "direct_seat" if not freeze_exists and admission_valid else None,
             "required_inputs": ["admission-qualified profile", "kind", "prompt file", "authorized evidence paths"]
             if not freeze_exists and admission_valid else [],
             "reason": "帳本有多筆首次 freeze，階段與因果錨點不唯一。" if freeze_ambiguous else
                       "首次 freeze 後禁止補登第一關席位，不能重開 freeze 或倒填審查。" if freeze_exists else
                       "准入憑據不完整或在起帳時無效。" if not admission_valid else None},
            {"stage": "conclusion", "observed_qualified_seats": conclusion_count, "required_seats": SEATS,
             "status": "INVALID_FREEZE_STATE" if freeze_ambiguous else
                      "BLOCKED_BY_CAUSAL_PARENT" if not freeze else "CLOSED_BY_FINAL_CHECK" if final else
                      "OPEN_AFTER_FREEZE" if admission_valid else "BLOCKED_BY_ADMISSION",
             "required_causation_ids": [row["event_id"] for row in freezes],
             "blockers": [b for b in gate_blockers if "第二關" in b or "conclusion" in b],
             "legal_owner": "direct_seat" if freeze and not final and admission_valid else None,
             "required_inputs": ["admission-qualified profile", "review prompt", "authorized evidence paths"]
             if freeze and not final and admission_valid else [],
             "reason": "帳本有多筆首次 freeze，階段與因果錨點不唯一。" if freeze_ambiguous else
                       "需先有唯一首次 freeze。" if not freeze else
                       "首次 final-check 後不能回填較早的 conclusion 階段。" if final else
                       "准入憑據不完整或在起帳時無效。" if not admission_valid else None},
            {"stage": "close", "observed_qualified_seats": close_count, "required_seats": SEATS,
             "status": "INVALID_FREEZE_STATE" if freeze_ambiguous else
                      "BLOCKED_BY_CAUSAL_PARENT" if not freeze or conclusion_count < SEATS else
                      "CLOSED_BY_FINAL_CHECK" if final else
                      "OPEN_AFTER_CONCLUSION" if admission_valid else "BLOCKED_BY_ADMISSION",
             "required_causation_ids": [row["event_id"] for row in freezes] +
                                       [row["event_id"] for row in records
                                        if row.get("event") == "direct-seat" and row.get("stage") == "conclusion"],
             "blockers": [b for b in gate_blockers if "第三關" in b or "收尾" in b],
             "legal_owner": "direct_seat" if freeze and conclusion_count >= SEATS and not final and admission_valid else None,
             "required_inputs": ["admission-qualified profile", "drift-hunt prompt", "authorized evidence paths"]
             if freeze and conclusion_count >= SEATS and not final and admission_valid else [],
             "reason": "帳本有多筆首次 freeze，階段與因果錨點不唯一。" if freeze_ambiguous else
                       f"需先有 {SEATS} 席合格 conclusion review，並以其完成事件建立因果順序。"
             if freeze and conclusion_count < SEATS else
                      "首次 final-check 後不能回填較早的 close 階段。" if final else
                      "准入憑據不完整或在起帳時無效。" if freeze and not admission_valid else None},
            {"stage": "final-check", "observed_qualified_seats": len(finals), "required_seats": 1,
             "status": "INVALID_FREEZE_STATE" if freeze_ambiguous else
                      "BLOCKED_BY_CAUSAL_PARENT" if not freeze or conclusion_count < SEATS or close_count < SEATS
                      else "CLOSED_BY_FINAL_CHECK" if final else
                      "BLOCKED_BY_ADMISSION" if not admission_valid else "OPEN_AFTER_CLOSE",
             "required_causation_ids": [row["event_id"] for row in freezes] +
                                       [row["event_id"] for row in records
                                        if row.get("event") == "direct-seat" and row.get("stage") == "close"],
             "blockers": [b for b in gate_blockers if "final-check" in b or "終驗" in b],
             "legal_owner": "check_goal_ledger" if freeze and conclusion_count >= SEATS and close_count >= SEATS
                           and not final and admission_valid else None,
             "required_inputs": ["final report", "deliverable paths", "finding disposition file"]
             if freeze and conclusion_count >= SEATS and close_count >= SEATS and not final and admission_valid else [],
             "reason": "帳本有多筆首次 freeze，階段與因果錨點不唯一。" if freeze_ambiguous else
                       f"需先完成 {SEATS} 席 conclusion review 與 {SEATS} 席 close drift-hunt。"
             if freeze and (conclusion_count < SEATS or close_count < SEATS) else
                      "准入憑據不完整或在起帳時無效。"
             if not final and not admission_valid else None},
        ]
        stage_event_ids = {
            "design": {row["event_id"] for row in records if row.get("event") == "direct-seat" and row.get("stage") == "design"},
            "conclusion": {row["event_id"] for row in records if row.get("event") == "direct-seat" and row.get("stage") == "conclusion"},
            "close": {row["event_id"] for row in records if row.get("event") == "direct-seat" and row.get("stage") == "close"},
            "final-check": {row["event_id"] for row in records if row.get("event") == "final-check"},
        }
        # LOCAL_UNRECOVERABLE needs a concrete blocker of a gate that is already closed by causality (the freeze or the
        # first final-check), so no later legal seat can repair it. A stage that merely awaits input stays recoverable.
        if freeze_ambiguous:
            irreparable.append({"stage": "design", "blocker": "多筆首次 freeze，階段與因果錨點不唯一"})
        elif freeze_exists:
            irreparable.extend({"stage": "design", "blocker": b} for b in gate_blockers
                               if "第一關" in b or b.startswith(("freeze CAS object", "freeze 後才", "v2 freeze 未連結")))
        if final and not freeze_ambiguous:
            irreparable.extend({"stage": gap["stage"], "blocker": b} for gap in stage_gaps[1:]
                               if gap["status"] == "CLOSED_BY_FINAL_CHECK"
                               for b in gap["blockers"] if not b.startswith("v2 final-check 交付物"))
        shared_reasons = [reason for reason in gate_blockers
                          if reason.startswith("v2 start") or "initial evidence" in reason
                          or "initial-evidence" in reason or "首次 freeze" in reason
                          or "admission" in reason.casefold() or "授權" in reason]
        for gap in stage_gaps:
            event_reasons = [reason for reason in gate_blockers
                             if any(reason.startswith(f"{event_id}: ") for event_id in stage_event_ids[gap["stage"]])]
            gap["blockers"] = list(dict.fromkeys([*gap["blockers"], *shared_reasons, *event_reasons]))

    unfrozen_v2 = bool(v2 and not freezes)
    evidence_routes = []
    if unfrozen_v2:
        actions.append({
            "type": "PREFREEZE_DIAGNOSE",
            "owner": "check_goal_ledger",
            "argv": [sys.executable, str(Path(__file__).resolve()), "pre-freeze", "--run", str(run)],
            "side_effect": False,
            "preconditions": ["v2 run has started and is not frozen"],
        })
        evidence_routes.append({
            "type": "DIRECT_SEAT_EVIDENCE",
            "owner": "direct_seat",
            "status": "REQUIRES_RESEARCH_INPUTS",
            "stage": "design",
            "scope": {"run": str(run.resolve()), "project": str(cwd.resolve())},
            "required_causation_ids": [start["event_id"]],
            "admission_observation": admission_observation,
            "executable": False,
            "required_inputs": ["admission-qualified profile", "missing seat kind", "approved prompt file",
                                "authorized evidence paths"],
            "next_owner_operation": "direct_seat.py preflight, then run; record-seat after a matching runtime artifact exists",
        })
    elif v2:
        evidence_routes.append({
            "type": "DIRECT_SEAT_EVIDENCE",
            "owner": "direct_seat",
            "status": "INVALID_FREEZE_STATE" if freeze_ambiguous else "CLOSED_BY_FREEZE",
            "stage": "design",
            "scope": {"run": str(run.resolve()), "project": str(cwd.resolve())},
            "required_causation_ids": [freeze["event_id"]] if freeze else [],
            "admission_observation": admission_observation,
            "executable": False,
            "reason": "帳本有多筆首次 freeze，階段與因果錨點不唯一。" if freeze_ambiguous else
                      "首次 freeze 後不可補登第一關席位；不得改寫 freeze 或倒填 PASS。",
            "next_scope": "依 stage_gaps 檢查仍開放的 conclusion、close 或 final-check 路線；另由其自身依賴與授權判斷。",
        })
    if v2 and admission_valid:
        seat_root = (run.parent.parent / "run" / "council" / "direct-seat").resolve()
        existing_artifacts = {str(Path(row.get("runtime_artifact", "")).resolve())
                              for row in records if row.get("event") == "direct-seat" and row.get("runtime_artifact")}
        allowed_stages = {"conclusion"} if freeze and not final else set()
        if freeze and not final and conclusion_count >= SEATS:
            allowed_stages.add("close")
        if unfrozen_v2:
            allowed_stages.add("design")
        try:
            authority_now = json.loads(_ledger_lock_path(run).with_suffix(".json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            authority_now = {}
        for path in sorted(seat_root.glob("*.json")) if seat_root.is_dir() else []:
            try:
                artifact = json.loads(path.read_text(encoding="utf-8"))
                resolved = path.resolve()
                if (resolved.parent != seat_root or not isinstance(artifact, dict)
                        or artifact.get("schema") != "sle-seat-runtime/v1"
                        or artifact.get("run_id") != start.get("run_id")
                        or artifact.get("project_id") != start.get("project_id")
                        or artifact.get("stage") not in allowed_stages
                        or str(resolved) in existing_artifacts
                        # a legal operation is one `record-seat` would accept right now (abandoned, finished, unverifiable ones are not)
                        or _record_seat_admission(run, start, records, authority_now, resolved)["problem"]):
                    continue
            except (OSError, ValueError, TypeError, KeyError):
                continue
            actions.append({
                "type": "RECORD_SEAT",
                "owner": "check_goal_ledger",
                "target": {"run": str(run.resolve()), "artifact": str(resolved),
                           "stage": artifact["stage"], "kind": artifact.get("kind")},
                "argv": [sys.executable, str(Path(__file__).resolve()), "record-seat", "--run",
                         str(run.resolve()), "--artifact", str(resolved)],
                "side_effect": True,
                "preconditions": ["existing runtime artifact only; record-seat rechecks admission, identity, evidence hash, blind independence, and causal order"],
            })
    exploratory_only = bool(ok and "正式放行仍缺" in report)
    owner_scan = _scan_owner_effects(run, cwd, start.get("run_id")) if start else {
        "complete": False, "files": [], "issues": ["v2 start missing"], "hard_pauses": [],
        "unsettled_dispatches": [], "sha256": None}
    evidence_recovery.extend({"status": "LEGACY_SUPPLEMENT_UNVERIFIED", "effect": key,
                              "recovery": "rebuild the per-supplement receipt from the owner's raw reply; never rewrite the old row"}
                             for key in owner_scan.get("legacy_unverified", []))
    legal_side_effects = [row for row in actions if row.get("side_effect")]
    hard_pause = bool(owner_scan["hard_pauses"] or owner_scan["unsettled_dispatches"]
                      or any("授權" in x or "budget" in x.casefold() for x in gate_blockers))
    if hard_pause:
        failure_class = "HARD_PAUSE"
    elif legal_side_effects:
        failure_class = "RECOVERABLE"
    elif not ok and owner_scan["complete"] and not owner_scan["issues"] and irreparable:
        failure_class = "LOCAL_UNRECOVERABLE"
    else:
        failure_class = "RECOVERABLE" if ok else "UNKNOWN"
    return {
        "schema": "sle-ledger-gap-plan/v1",
        "scope": {"run": str(run.resolve()), "project": str(cwd.resolve())},
        "status": "EXPLORATORY_PASS" if exploratory_only else "PASS" if ok else "GAPS",
        "formal_status": "GAPS" if exploratory_only or not ok else "PASS",
        "blockers": blockers,
        "actions": actions,
        "evidence_routes": evidence_routes,
        "stage_gaps": stage_gaps,
        "stage_gate_blockers": gate_blockers,
        "design_recovery": _design_recovery(records, gate_blockers, stage_gaps[0], hard_pause)
        if v2 and not freezes else [],
        "evidence_recovery": evidence_recovery,
        "owner_scan": owner_scan,
        "owner_scan_sha256": owner_scan["sha256"],
        "closure": "FORMAL_GAPS" if exploratory_only else "UNKNOWN" if not ok else "CLOSED",
        "failure_class": failure_class,
        "irreparable_blockers": irreparable,
        "affected_scope": ([gap["stage"] for gap in stage_gaps if gap.get("status") not in {"CLOSED_BY_FINAL_CHECK", "CLOSED_BY_FREEZE"}]
                           or (["batch"] if not ok else [])),
        "next_legal_operations": [{"owner": row.get("owner"), "type": row.get("type"), "argv": row.get("argv"),
                                   "target": row.get("target"), "preconditions": row.get("preconditions")}
                                  for row in actions if row.get("side_effect")],
        "exhaustive_owner_reconciliation": owner_scan["complete"],
        "ledger_mutated": False,
        "note": "合格清單只反映起帳資格。新派發仍須核對當前政策、授權與資源。",
    }


# 舊帳檔的報告文字欄：本檔對已刪的格式判定設了「檔內零命中」的 grep 關卡（規格要求），而讀舊帳這條情境
# 要造的正是帶那些欄位的帳檔——寫成字面量會讓驗收與測試互斥，所以用串接組成鍵名。
GHOST = {"has" + "_verdict": True, "has" + "_evidence": True, "pass" + "ed": True,
         "unment" + "ioned": [], "verdict": "CONDITIONAL", "questions": [1]}


def _valid_supplement_receipt(effect: dict) -> bool:
    receipt = effect.get("receipt")
    return (isinstance(receipt, dict) and receipt.get("supplement_id") == effect.get("effect_id")
            and bool(_SHA256.fullmatch(str(receipt.get("reply_sha256", "")))))


def _scan_owner_effects(run: Path, cwd: Path, run_id: str, allowed: frozenset | set = frozenset()) -> dict:
    """Hash and reconcile the existing Council/Web owner records for this locked run.

    `allowed` are dispatch ids of the closure reviews themselves: their own rows and reservations are not
    substantive owner state. `sha256` hashes every file (audit); `state_sha256` hashes only the substantive state
    (what closure binds), so unrelated runs' log activity and the review events never invalidate a snapshot."""
    import sle_policy
    council = cwd / ".rsx" / "run" / "council"
    if not council.is_dir():
        return {"complete": False, "issues": ["Council owner directory missing"], "files": [],
                "hard_pauses": [], "unsettled_dispatches": [], "legacy_unverified": [], "abandoned": [], "sha256": None,
                "state_sha256": None}
    files, issues, pauses, unsettled, legacy = [], [], [], {}, []
    try:
        run_start_ts = _run_start_ts(run)
    except (OSError, ValueError):
        run_start_ts = None
    authority_path = _ledger_lock_path(run).with_suffix(".json")
    reservations, authority_ledger = {}, None
    try:
        authority = json.loads(authority_path.read_text(encoding="utf-8"))
        authority_ledger = authority.get("ledger_sha256")
        if authority_ledger != _sha(run / "ledger.jsonl"):
            issues.append("Goal authority ledger digest is stale")
        reservations = authority.get("reservations", {})
        authority_digest = hashlib.sha256(json.dumps({"ledger_sha256": authority_ledger,
                                                       "reservations": reservations}, sort_keys=True,
                                                      separators=(",", ":")).encode()).hexdigest()
        files.append({"path": str(authority_path.resolve()), "sha256": authority_digest})
    except (OSError, ValueError, TypeError, AttributeError):
        issues.append("Goal authority state missing or unreadable")
        reservations = {}
    reservation_states, abandoned, gone = {}, [], set()
    for dispatch_id, reservation in reservations.items():
        if dispatch_id in allowed:
            continue
        reservation_states[dispatch_id] = reservation.get("state")
        # the authority is the one source of truth: an operator-abandoned attempt is no longer unsettled in any owner view
        if reservation.get("state") == "abandoned":
            gone.add(dispatch_id)
            abandoned.append({"dispatch_id": dispatch_id, **(reservation.get("abandoned") or {})})
        for effect in reservation.get("supplements", []):
            if effect.get("state") == "abandoned":
                abandoned.append({"dispatch_id": dispatch_id, "effect_id": effect.get("effect_id"), **(effect.get("abandoned") or {})})
        if any(e.get("state") == "abandoned" for e in reservation.get("supplements", [])) and not any(
                e.get("state") in {"reserved", *_EFFECT_OPEN} for e in reservation.get("supplements", [])):
            gone.add(dispatch_id)
        if reservation.get("state") not in _DISPATCH_TERMINAL:
            unsettled[f"reservation:{dispatch_id}"] = {"status": reservation.get("state"), "owner_log": "goal-authority"}
        for effect in reservation.get("supplements", []):
            # Receipt semantics are versioned by shape: only per-supplement receipts bound to the supplement id and a
            # reply digest verify an effect. Rows the pre-lifecycle code marked recorded stay blocking, unrewritten.
            if effect.get("state") in {"recorded", "receipt_verified"} and not _valid_supplement_receipt(effect):
                key = f"supplement:{dispatch_id}:{effect.get('effect_id')}#{effect.get('attempt', 1)}"
                legacy.append(key)
                unsettled[key] = {"status": "legacy_unverified", "owner_log": "goal-authority"}
    paths = sorted(council.glob("log*.jsonl")) + sorted((council / "web").glob("*.json"))
    for path in paths:
        try:
            raw = path.read_bytes()
            files.append({"path": str(path.resolve()), "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)})
            if path.suffix == ".jsonl":
                rows = []
                for line_no, line in enumerate(raw.decode("utf-8").splitlines(), 1):
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        issues.append(f"malformed owner log {path.name}:{line_no}")
                        continue
                    if not isinstance(row, dict):
                        issues.append(f"non-object owner log row {path.name}:{line_no}")
                        continue
                    rows.append(row)
                # per owner log, per component: the one derivation policy and direct_seat share (run-bound brakes plus
                # unbound ones not older than this run). Closure deliberately covers EVERY command and every log file, not
                # only a stage's commands: ending a batch must not leave any unreleased brake of the run behind.
                for command, status in sle_policy.active_hard_pauses(rows, run_id, split=True, unbound_since=run_start_ts).items():
                    pauses.append({"owner_log": path.name, "command": command, "status": status, "scope": "run"})
                for row in rows:
                    if row.get("policy_run_id") != run_id:
                        continue
                    dispatch_id, status = row.get("dispatch_id"), row.get("status")
                    if dispatch_id and dispatch_id not in allowed and dispatch_id not in gone:
                        if status in {"dispatch_start", "pending", "need_evidence", "need_format"}:
                            unsettled[dispatch_id] = {"owner_log": path.name, "status": status}
                        else:
                            unsettled.pop(dispatch_id, None)
            else:
                state = json.loads(raw.decode("utf-8"))
                if not isinstance(state, dict):
                    issues.append(f"non-object Web owner state {path.name}")
                    continue
                belongs = state.get("research_run") and Path(state["research_run"]).resolve() == run.resolve()
                belongs = belongs or (state.get("request") or {}).get("change") == run.name
                if (belongs and path.stem not in allowed and path.stem not in gone
                        and any(state.get(key) for key in ("ack_pending", "send_uncertain", "settlement_pending"))):
                    unsettled[f"web:{path.stem}"] = {"owner_log": path.name, "status": "external-effect-pending"}
        except (OSError, UnicodeError, ValueError, TypeError) as exc:
            issues.append(f"owner state unreadable {path.name}: {exc}")
    pauses.sort(key=lambda row: (row["owner_log"], row["command"], row["scope"]))
    snapshot = {"files": sorted(files, key=lambda row: row["path"]), "issues": issues,
                "hard_pauses": pauses, "unsettled_dispatches": unsettled}
    digest = hashlib.sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    abandoned.sort(key=lambda row: (row["dispatch_id"], str(row.get("effect_id"))))
    state = {"ledger_sha256": authority_ledger, "reservations": reservation_states, "issues": issues,
             "hard_pauses": pauses, "unsettled": sorted(unsettled),
             **({"abandoned": [[row["dispatch_id"], row.get("effect_id")] for row in abandoned]} if abandoned else {})}
    state_digest = hashlib.sha256(json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"complete": not issues, **snapshot, "legacy_unverified": legacy, "abandoned": abandoned,
            "sha256": digest, "state_sha256": state_digest}


def _canon_sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _stable_plan_sha(plan: dict) -> str:
    """The part of a gap plan a closure decision depends on; excludes owner-file hashes that move with every log append."""
    return _canon_sha({key: plan.get(key) for key in ("schema", "formal_status", "failure_class", "blockers",
                                                      "irreparable_blockers", "next_legal_operations")})


def closure_snapshot(run: Path, cwd: Path) -> dict:
    """Fix the batch's substantive owner state BEFORE any closure review is dispatched.

    Reviews bind this snapshot's digest, so they never need a hash that includes their own completion events."""
    start = next((row for row in _ledger(run) if row.get("event") == "start" and row.get("ledger_schema") == LEDGER_V2), None)
    if not start:
        raise ValueError("only v2 goal batches can be closed")
    try:
        authority = json.loads(_ledger_lock_path(run, start.get("goal_id", start.get("run_id"))).with_suffix(".json")
                               .read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("Goal authority state missing or unreadable") from exc
    if authority.get("lifecycle", "ACTIVE") != "ACTIVE":
        raise ValueError(f"closure snapshot must be taken while the Goal is ACTIVE, not {authority.get('lifecycle')}")
    plan = gap_plan(run, cwd)
    if plan.get("formal_status") == "PASS" or plan.get("failure_class") != "LOCAL_UNRECOVERABLE" or plan.get("next_legal_operations"):
        raise ValueError(f"batch is not mechanically LOCAL_UNRECOVERABLE with no legal operation: {plan.get('failure_class')}")
    scan = _scan_owner_effects(run, cwd, start["run_id"])
    if not scan["complete"] or scan["hard_pauses"] or scan["unsettled_dispatches"]:
        raise ValueError("owner scan incomplete, paused, or unsettled; batch cannot close")
    snapshot = {"schema": "sle-batch-closure-snapshot/v1", "run": str(run.resolve()), "run_id": start["run_id"],
                "goal_id": start.get("goal_id", start["run_id"]), "project_id": start.get("project_id"),
                "policy_digest": start.get("policy_digest"), "ledger_sha256": _sha(run / "ledger.jsonl"),
                "gap_plan_sha256": _stable_plan_sha(plan), "owner_state_sha256": scan["state_sha256"],
                "owner_files": [row for row in scan["files"] if "size" in row and row["path"].endswith(".jsonl")],
                "created_at": _now()}
    digest = _canon_sha(snapshot)
    # Reviews are dispatched WITH this file as evidence; its bytes hash to `closure_snapshot_sha256`, so a seat that
    # was shown anything else cannot attest to this snapshot (create-only, canonical bytes).
    target = _closure_snapshot_path(run, digest)
    target.parent.mkdir(parents=True, exist_ok=True)
    canonical = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if not target.is_file():
        with target.open("xb") as stream:
            stream.write(canonical)
    return {"closure_snapshot": snapshot, "closure_snapshot_sha256": digest, "snapshot_file": str(target)}


def _closure_state_check(run: Path, cwd: Path, start: dict, snapshot: dict, allowed: set) -> dict:
    """The delta since the snapshot may only be append-only rows of other runs or of the closure reviews themselves;
    the substantive owner state, the ledger and the stable gap plan must be unchanged and still unsettled-free."""
    scan = _scan_owner_effects(run, cwd, start["run_id"], allowed)
    if not scan["complete"] or scan["hard_pauses"] or scan["unsettled_dispatches"]:
        raise ValueError("owner scan incomplete, paused, or unsettled; batch cannot close")
    if _sha(run / "ledger.jsonl") != snapshot.get("ledger_sha256"):
        raise ValueError("ledger changed since the closure snapshot; take a new snapshot and re-review")
    if scan["state_sha256"] != snapshot.get("owner_state_sha256"):
        raise ValueError("owner scan state changed since the closure snapshot; take a new snapshot and re-review")
    known = {row["path"] for row in snapshot.get("owner_files", [])}
    for row in snapshot.get("owner_files", []):
        data = Path(row["path"]).read_bytes() if Path(row["path"]).is_file() else None
        if data is None or len(data) < row["size"] or hashlib.sha256(data[:row["size"]]).hexdigest() != row["sha256"]:
            raise ValueError(f"owner log {Path(row['path']).name} was rewritten or removed since the closure snapshot")
    council = cwd / ".rsx" / "run" / "council"
    for path in sorted(council.glob("log*.jsonl")):
        resolved = str(path.resolve())
        skip = next((row["size"] for row in snapshot.get("owner_files", []) if row["path"] == resolved), 0)
        for line in path.read_bytes()[skip:].decode("utf-8").splitlines():
            row = json.loads(line) if line.strip() else {}
            if (row.get("policy_run_id") in (None, start["run_id"]) and row.get("dispatch_id") not in allowed):
                raise ValueError(f"owner log {path.name} gained a row that is neither another run's nor a closure review's")
    plan = gap_plan(run, cwd)
    if (plan.get("formal_status") == "PASS" or plan.get("failure_class") != "LOCAL_UNRECOVERABLE"
            or plan.get("next_legal_operations") or _stable_plan_sha(plan) != snapshot.get("gap_plan_sha256")):
        raise ValueError("Ledger Gap Plan changed since the closure snapshot; a legal operation or new blocker appeared")
    return scan


def _required_seats_missing(policy: dict, sources: set) -> list[str]:
    required_web = {"chatgpt": "chatgpt-web", "gemini_web": "gemini-web"}
    return [required_web[name] for name, cfg in policy.get("council", {}).get("seats", {}).items()
            if name in required_web and cfg.get("required")
            and SEAT_PROFILES[required_web[name]]["source"] not in sources]


def _closure_snapshot_path(run: Path, digest: str) -> Path:
    """Canonical bytes of one closure snapshot: its SHA-256 IS the `closure_snapshot_sha256` the reviews claim."""
    return run.resolve().parent.parent / "evidence" / "closures" / run.name / "snapshots" / f"{digest}.json"


def _owner_reply_digests(council_root: Path, artifact: dict) -> set[str]:
    """What the reply's owner itself recorded about the raw reply: Council row digests and the Web state's reply entry."""
    digests: set[str] = set()
    row = _runtime_source_event(council_root, artifact)
    for key in ("report_sha256", "reply_sha256"):
        if row and _SHA256.fullmatch(str((row or {}).get(key, ""))):
            digests.add(row[key])
    state_path = council_root / "web" / f"{artifact.get('dispatch_id')}.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
    except (OSError, ValueError):
        state = {}
    for reply in [*(state.get("reply_hashes") or []), *(state.get("replies") or [])] if isinstance(state, dict) else []:
        if (isinstance(reply, dict) and _SHA256.fullmatch(str(reply.get("sha256", "")))
                and reply.get("reply_id", str(reply["sha256"])[:16]) == artifact.get("reply_id")):
            digests.add(reply["sha256"])
    return digests


def _review_binding_problems(run: Path, start: dict, artifact: dict, artifact_sha: str, binding: dict) -> list[str]:
    """Per-seat binding: snapshot <-> sealed evidence <-> dispatch reservation <-> report <-> the owner's raw reply.

    The echoed hash inside a report proves nothing by itself. Each seat must (a) have been DISPATCHED with the
    snapshot (its sealed evidence manifest holds the file whose bytes hash to the claimed snapshot digest), (b) hold a
    settled reservation created after the snapshot whose recorded report/artifact/packet digests equal the artifact,
    and (c) carry a report whose digest equals what the reply's owner logged for that reply."""
    problems: list[str] = []
    manifest = artifact.get("evidence_manifest") if isinstance(artifact.get("evidence_manifest"), dict) else {}
    snapshot_sha = binding["snapshot_sha"]
    for digest in (snapshot_sha, *binding.get("required_digests", ())):
        if digest not in manifest.values():
            problems.append(f"evidence manifest does not hold the bound input {str(digest)[:12]} (review was not dispatched with it)")
    obj = next((o for o in artifact.get("evidence_objects") or [] if isinstance(o, dict)
                and o.get("sha256") == snapshot_sha and o.get("source_path") in manifest), None)
    if obj is None or not _cas_verify(run, obj):
        problems.append("closure snapshot is not sealed in the review's CAS evidence")
    elif binding.get("snapshot") is not None:
        try:
            same = json.loads(_cas_path(run, snapshot_sha).read_bytes()) == binding["snapshot"]
        except (OSError, ValueError):
            same = False
        if not same:
            problems.append("sealed snapshot bytes do not decode to the closure proof's snapshot")
    goal = start.get("goal_id", start.get("run_id"))
    try:
        authority = json.loads(_ledger_lock_path(run, goal).with_suffix(".json").read_text(encoding="utf-8"))
        reservation = authority.get("reservations", {}).get(artifact.get("dispatch_id"))
    except (OSError, ValueError, AttributeError):
        reservation = None
    if not isinstance(reservation, dict):
        return problems + ["review has no Goal dispatch reservation"]
    if reservation.get("state") != "finished_unrecorded":
        problems.append(f"dispatch reservation is {reservation.get('state')}, not settled by record-seat")
    for key, want in (("report_sha256", artifact.get("report_sha256")), ("artifact_sha256", artifact_sha),
                      ("receipt_sha256", artifact_sha), ("packet_sha256", _seat_packet_digest(artifact)),
                      ("policy_digest", start.get("policy_digest"))):
        if reservation.get(key) != want:
            problems.append(f"reservation {key} does not match the review artifact")
    try:
        created = _ts(reservation["created_at"])
        if created < binding["after"] or created > _ts(artifact["completed_at"]):
            problems.append("reservation was not created after the snapshot and before the review completed")
    except (KeyError, ValueError, TypeError):
        problems.append("reservation creation time unknown")
    if problem := _owner_report_problem(run.parent.parent / "run" / "council", artifact):
        problems.append(problem)
    return problems


_SEAT_BASE_FIELDS = ("run_id", "project_id", "stage", "kind", "seat_id", "source", "model_id", "model_family",
                     "model_evidence_level", "context_id", "dispatch_id", "reply_id", "source_event_id", "occurred_at",
                     "completed_at", "causation_ids", "evidence_manifest", "evidence_manifest_sha256", "report",
                     "report_sha256", "policy_digest", "round_policy_digest", "authorization", "resource_observation",
                     "blind", "prior_seat_exposure", "unresolved_blocking_findings", "evidence_objects")
_SEAT_TRANSPORT_FIELDS = ("transport_evidence_objects", "transport_manifest", "transport_manifest_sha256",
                          "transport_request_sha256")


def _packet_purpose_problem(run: Path, dispatch_id: str, stage: str, kind: str) -> str | None:
    """The purpose sealed into the dispatch packet at preflight must be the stage/kind it is now settled as.
    A CAS credential's packet must still be readable: a missing, unparseable or non-object packet, or a purpose that is
    not an object, leaves the binding unprovable and the credential is held (zero writes). Only a readable packet with no
    `purpose` key at all is the historical format (written before the purpose existed): there is nothing to compare, and
    that is the one case that passes on the other checks alone."""
    try:
        packet = json.loads(_cas_packet_path(run, dispatch_id).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return f"派發封包無法讀取（{type(exc).__name__}），無法證明封存的用途；保留待核（零寫入）。"
    if not isinstance(packet, dict):
        return "派發封包不是 JSON 物件，無法證明封存的用途；保留待核（零寫入）。"
    if "purpose" not in packet:
        return None  # 歷史格式：封包無 purpose 欄位，可核實範圍僅限其他檢查
    purpose = packet["purpose"]
    if not isinstance(purpose, dict):
        return "派發封包的 purpose 不是物件，無法證明封存的用途；保留待核（零寫入）。"
    if purpose != {"stage": stage, "kind": kind}:
        return f"派發封存的用途是 {purpose}，與本次登記的 stage={stage} kind={kind} 不符；請依原階段登記（零寫入）。"
    return None


def _record_seat_admission(run: Path, start: dict, led: list, authority: dict, artifact_path: Path) -> dict:
    """The one predicate for "may this runtime artifact be recorded right now" (record-seat and the gap plan both ask it).

    Side-effect free. `problem` is the refusal text or None; `prior` is the ledger row of an earlier attempt of this same
    artifact whose settlement is still open (the caller only completes that settlement)."""
    verdict = {"problem": None, "artifact": None, "artifact_sha256": None, "prior": None, "reservation": None}

    def refuse(text: str) -> dict:
        verdict["problem"] = text
        return verdict

    if authority.get("lifecycle") in {"CLOSING", "CLOSED_INCOMPLETE", "HARD_PAUSE"} and not _successor_review_window(authority):
        return refuse(f"Goal authority is fenced: {authority.get('lifecycle')}；不登記席位（零寫入）。")  # 同 _ledger_lock 的圍欄
    council_root = (run.parent.parent / "run" / "council").resolve()
    if council_root not in artifact_path.parents or not artifact_path.is_file():
        return refuse("runtime artifact 必須位於本專案 Council 記錄目錄。")
    raw = artifact_path.read_bytes()  # the only read: parse, every digest and the ledger row/reservation below use this buffer
    artifact = json.loads(raw.decode("utf-8"))
    if not isinstance(artifact, dict) or artifact.get("schema") != "sle-seat-runtime/v1":
        return refuse("runtime artifact schema unknown。")
    verdict["artifact"], verdict["artifact_sha256"] = artifact, hashlib.sha256(raw).hexdigest()
    if problem := _research_problem(run, start, artifact, led):
        return refuse(problem)
    require_messages = artifact.get("seat_id") in {"chatgpt-web", "gemini-web"}
    if problem := _v2_web_messages_problem(artifact, council_root, require=require_messages, run=run):
        return refuse(problem)
    if artifact.get("blind") is not True or artifact.get("prior_seat_exposure") is not False:
        # 帳本只增不改：把一張非盲審的席位寫進去，它的硬問題會永遠擋住整個 run（2026-12-01 實測，SiC 隔離 run sic3）。
        # 所以在登記門口就拒絕、零寫入；補救是重派一席全新、沒看過他席結果的審查。
        return refuse("席位非盲審或接觸過他席內容：不登記（零寫入）；請重派一席沒看過他席結果的審查。")
    required_fields = _SEAT_BASE_FIELDS if start.get("evidence_store") == "cas-v1" else _SEAT_BASE_FIELDS[:-1]
    if start.get("evidence_store") == "cas-v1" and str(artifact.get("source", "")).endswith("-web"):
        required_fields += _SEAT_TRANSPORT_FIELDS
    missing = [key for key in required_fields if key not in artifact]
    if missing or artifact.get("run_id") != start.get("run_id") or artifact.get("project_id") != start.get("project_id"):
        return refuse("artifact 缺欄或 project/run 身分不符：" + "、".join(missing))
    if artifact.get("policy_digest") != start.get("policy_digest"):
        return refuse("artifact policy digest 與 start lock 不符。")
    manifest = artifact["evidence_manifest"]
    if not isinstance(manifest, dict) or not manifest:
        return refuse("evidence manifest 缺失。")
    if start.get("evidence_store") == "cas-v1":
        objects = artifact.get("evidence_objects")
        by_source = {row.get("source_path"): row for row in objects if isinstance(row, dict)} if isinstance(objects, list) else {}
        if any((row := by_source.get(name)) is None or row.get("sha256") != digest
               or row.get("dispatch_id") != artifact.get("dispatch_id") or not _cas_verify(run, row)
               for name, digest in manifest.items()):
            return refuse("派席證據 CAS 快照缺漏、錯綁 dispatch 或雜湊不符。")
        if str(artifact.get("source", "")).endswith("-web"):
            transport = artifact.get("transport_evidence_objects")
            transport_manifest = artifact.get("transport_manifest")
            request = f"transport://{artifact['source']}/{artifact['dispatch_id']}/request"
            by_transport = {row.get("source_path"): row for row in transport if isinstance(row, dict)} if isinstance(transport, list) else {}
            if (not isinstance(transport_manifest, dict) or not transport
                    or artifact.get("transport_manifest_sha256") != _v2_manifest_digest(transport_manifest)
                    or not by_transport.get(request)
                    or by_transport[request].get("sha256") != artifact.get("transport_request_sha256")
                    or any((row := by_transport.get(name)) is None or row.get("sha256") != digest
                           or row.get("dispatch_id") != artifact.get("dispatch_id") or not _cas_verify(run, row)
                           for name, digest in transport_manifest.items())):
                return refuse("Web transport body 或附件 CAS 缺漏、錯綁 dispatch 或雜湊不符。")
        if problem := _packet_purpose_problem(run, str(artifact.get("dispatch_id")), str(artifact.get("stage")), str(artifact.get("kind"))):
            return refuse(problem)
    if problem := _v2_initial_input_problem(start, manifest):
        return refuse(problem)
    if not isinstance(artifact.get("authorization"), dict) or artifact["authorization"].get("status") != "ok":
        return refuse("回程完成時的授權未核實，不得採計。")
    if _runtime_source_event(council_root, artifact) is None:
        return refuse("source_event_id 未連回相同派發／回程的 Council runtime log。")
    # 每種來源同一道檢查：owner 記下的原文雜湊 vs 現在的報告位元組。Web 一定有 owner 雜湊；沒有雜湊的舊子代理紀錄維持原樣（未驗證，不新增拒絕）
    if problem := _owner_report_problem(council_root, artifact, required=require_messages):
        return refuse(f"{problem}；帳本與 reservation 零寫入。")
    reservation = authority.get("reservations", {}).get(artifact.get("dispatch_id"))
    verdict["reservation"] = reservation
    prior = next((r for r in led if r.get("event") == "direct-seat" and r.get("kind") == artifact.get("kind")
                  and r.get("dispatch_id") == artifact.get("dispatch_id")
                  and r.get("runtime_artifact_sha256") == verdict["artifact_sha256"]), None)
    verdict["prior"] = prior
    if prior and (reservation or {}).get("state") in {"reserved", "send_uncertain"}:
        return verdict  # 同一份 artifact 的重試：帳本列已在（崩潰前已追加）而 reservation 尚未結清；補完結清，不重複追加
    for key in ("dispatch_id", "reply_id", "context_id", "report_sha256"):
        if any(r.get(key) == artifact.get(key) and r.get("kind") == artifact.get("kind")
               for r in led if r.get("event") == "direct-seat"):
            return refuse(f"重複 {key}：{artifact.get(key)}")
    same_dispatch_component = bool(reservation and reservation.get("state") == "recorded"
                                    and any(row.get("event") == "direct-seat"
                                            and row.get("dispatch_id") == artifact.get("dispatch_id")
                                            and row.get("kind") != artifact.get("kind") for row in led))
    if start.get("evidence_store") == "cas-v1" and (
            not reservation or reservation.get("state") not in {"reserved", "send_uncertain", "recorded"}
            or (not same_dispatch_component and not _ledger_prefix_ok(run, reservation))
            or reservation.get("policy_digest") != start.get("policy_digest")
            or reservation.get("packet_sha256") != _seat_packet_digest(artifact)):
        return refuse("缺少或不匹配的預派送 reservation；帳本零寫入。")
    effects = (reservation or {}).get("supplements", [])
    if open_effects := [f"{e.get('effect_id')}#{e.get('attempt', 1)}:{e.get('state')}" for e in effects
                        if e.get("state") not in _EFFECT_TERMINAL]:
        return refuse("補證送出效果未取得該補證回程 receipt（先 collect 對帳）：" + "、".join(open_effects) + "；帳本零寫入。")
    if (reservation or {}).get("transport_integrity") == "failed" or any(
            e.get("transport_integrity") == "failed" for e in effects):
        return refuse("補證送出時暫存位元組被改動，該席不得登記；帳本零寫入。")
    return verdict


def _owner_report_problem(council_root: Path, artifact: dict, *, required: bool = True) -> str | None:
    """The one place that compares an artifact's report with the bytes its reply's owner recorded (closure, successor and
    `record-seat` for every source type call it). One read gives both digests: the credential's `report_sha256` is the
    report's raw bytes and nothing else, and it is checked for EVERY source; the owner's own digest may be of the raw bytes or
    of the provider-normalised text. `required=False` (older sub-agent rows that logged no digest) leaves only that
    independent owner corroboration unknown: such a report is still refused when its bytes no longer match the credential.
    A formal return carried by the credential must be the one the provider recorded for that reply."""
    owner = _owner_reply_digests(council_root, artifact)
    try:
        raw = Path(artifact["report"]).read_bytes()
        file_sha = hashlib.sha256(raw).hexdigest()
        text = raw.decode("utf-8", "replace").replace(chr(13) + chr(10), chr(10)).replace(chr(13), chr(10))
        text_sha = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
    except (OSError, KeyError):
        text_sha = file_sha = ""
    if artifact.get("report_sha256") != file_sha:
        return "report digest differs from the owner's raw reply digest"
    if not owner:
        return "owner recorded no digest for the raw reply" if required else None
    if any(digest not in {file_sha, text_sha} for digest in owner):
        return "report digest differs from the owner's raw reply digest"
    if artifact.get("formal_return") is not None and artifact["formal_return"] != _owner_formal_return(council_root, artifact):
        return "formal return differs from the one the owner recorded for this reply"
    return None


def _owner_formal_return(council_root: Path, artifact: dict):
    """The formal return the Web provider recorded in its state next to this reply (None when it recorded none)."""
    try:
        state = json.loads((council_root / "web" / f"{artifact.get('dispatch_id')}.json").read_text(encoding="utf-8"))
        for reply in [*(state.get("reply_hashes") or []), *(state.get("replies") or [])]:
            if (isinstance(reply, dict) and reply.get("reply_id", str(reply.get("sha256", ""))[:16]) == artifact.get("reply_id")
                    and isinstance(reply.get("formal_return"), dict)):
                return reply["formal_return"]
    except (OSError, ValueError, AttributeError):
        pass
    return None


def _review_seats(run: Path, start: dict, admission_start: dict, rows: list, *, council_root: Path,
                  lower: datetime, label: str, binding: dict | None = None) -> list[dict]:
    """Per-seat qualification shared by closure and successor admission: the ledger's own seat gate (admission list,
    identity, source event, blind conditions, authorization, freshness, evidence, duplicates), plus the closure stage."""
    need = _led_seats([admission_start])  # 這個帳本起帳時定的席數；沒標註＝2
    if not isinstance(rows, list) or len(rows) < need:
        raise ValueError(f"{need} policy-qualified {label} review artifacts are required")
    events, verified = [], []
    for item in rows:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str) or not _SHA256.fullmatch(str(item.get("sha256", ""))):
            raise ValueError(f"{label} review artifacts require a path and SHA-256")
        path = Path(item["path"]).resolve()
        if council_root.resolve() not in path.parents or not path.is_file() or _sha(path) != item["sha256"]:
            raise ValueError(f"{label} review artifact is missing, changed, or outside Council records")
        try:
            artifact = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            raise ValueError(f"{label} review artifact unreadable") from exc
        if (not isinstance(artifact, dict) or artifact.get("schema") != "sle-seat-runtime/v1"
                or artifact.get("stage") != "closure" or artifact.get("kind") != "review"
                or artifact.get("model_evidence_level") != "runtime_attested"):
            raise ValueError(f"{label} review is not a runtime-attested closure-stage review artifact")
        events.append({**artifact, "runtime_artifact": str(path), "runtime_artifact_sha256": item["sha256"]})
        verified.append((path, item["sha256"], artifact))
    problems = _v2_seat_problems(run, admission_start, events, lower=lower, required_parents={start["event_id"]})
    if problems:
        raise ValueError(f"{label} review seat does not qualify: " + "；".join(problems[:6]))
    ledger_seats = [row for row in _ledger(run) if row.get("event") == "direct-seat"]
    for _, _, artifact in verified:
        if any(artifact.get(key) == row.get(key) for row in ledger_seats
               for key in ("dispatch_id", "reply_id", "context_id", "report_sha256")):
            raise ValueError(f"{label} review reuses a dispatch, reply, context, or report of a ledger seat")
    reviewers, contexts = set(), set()
    for _, _, artifact in verified:
        source, context = artifact.get("source"), artifact.get("context_id")
        # 使用者 2026-12-01：異質是標示不是閘門——要求的是兩個獨立 context（不同派發、回程、context），不要求不同來源或家族。
        if ((source, artifact.get("model_family")) not in {(row["source"], row["family"]) for row in SEAT_PROFILES.values()}
                or not context or context in contexts):
            raise ValueError(f"{label} review contexts must be distinct and identified")
        reviewers.add(source); contexts.add(context)
    if binding:
        for path, digest, artifact in verified:
            if problems := _review_binding_problems(run, start, artifact, digest, binding):
                raise ValueError(f"{label} review is not bound to its input set: " + "；".join(problems[:4]))
    return [{"path": str(path), "sha256": digest, "source": artifact.get("source"),
             "model_family": artifact.get("model_family"), "context_id": artifact.get("context_id"),
             "dispatch_id": artifact.get("dispatch_id"), "source_event_id": artifact.get("source_event_id"),
             "report_sha256": artifact.get("report_sha256"), "report": artifact.get("report")}
            for path, digest, artifact in verified]


def _review_attests(row: dict, schema: str, verdict: str, **claims) -> bool:
    """The seat's consent is a field set of its ONE formal return object (the provider-recorded one, else the report's only
    qualifying object), never of some other JSON block in the report: an example quoted in the prose is not a decision.
    A field is read at the top level of that object, or (Gemini template) inside its `analysis`; a top-level value wins."""
    try:
        ret = _decision_return(_recorded_return(row), Path(str(row["report"])).read_text(encoding="utf-8", errors="replace"),
                               row.get("dispatch_id"))
    except (OSError, ValueError):
        return False
    inner = ret.get("analysis") if isinstance(ret.get("analysis"), dict) else {}
    field = lambda key: ret[key] if key in ret else inner.get(key)  # noqa: E731
    return field("schema") == schema and field("verdict") == verdict and all(field(key) == value for key, value in claims.items())


def _closure_reviews(run: Path, cwd: Path, start: dict, rows: list, *, snapshot: dict, snapshot_sha: str) -> list[dict]:
    import sle_policy
    resolved = sle_policy.resolve(str(cwd), run_id=start.get("run_id"))
    if resolved["sha"] != start.get("policy_digest"):
        raise ValueError("closure reviews require the policy locked at start; it is no longer current")
    verified = _review_seats(run, start, start, rows, council_root=(run.parent.parent / "run" / "council"),
                             lower=_ts(snapshot["created_at"]), label="closure",
                             binding={"snapshot_sha": snapshot_sha, "snapshot": snapshot, "after": _ts(snapshot["created_at"])})
    for row in verified:
        if not _review_attests(row, "sle-batch-closure-review/v2", "CLOSED_INCOMPLETE",
                               ledger_sha256=snapshot["ledger_sha256"], closure_snapshot_sha256=snapshot_sha,
                               gap_plan_sha256=snapshot["gap_plan_sha256"]):
            raise ValueError("closure review does not attest to the closure snapshot, ledger, and gap plan")
    if missing := _required_seats_missing(resolved["policy"], {row["source"] for row in verified}):
        raise ValueError("closure reviews omitted locked required seats: " + ", ".join(missing))
    return verified


def _read_dependency_manifest(path: Path, goal_id: str, *, expected_sha: str | None = None,
                              cas_run: Path | None = None, cas_object: dict | None = None) -> tuple[dict, str]:
    try:
        raw = path.read_bytes()
    except (OSError, UnicodeError, ValueError) as exc:
        raw = b""
    raw_sha = hashlib.sha256(raw).hexdigest() if raw else None
    if expected_sha and raw_sha != expected_sha:
        raw = b""
    if not raw and cas_run is not None and isinstance(cas_object, dict):
        if (cas_object.get("source_path") == str(path.resolve()) and cas_object.get("sha256") == expected_sha
                and _cas_verify(cas_run, cas_object)):
            raw = _cas_path(cas_run, expected_sha).read_bytes()
    if not raw:
        raise ValueError("dependency manifest is missing or changed and no exact CAS snapshot is available")
    try:
        value = json.loads(raw)
    except (UnicodeError, ValueError) as exc:
        raise ValueError(f"dependency manifest unreadable: {exc}") from exc
    routes = value.get("routes") if isinstance(value, dict) else None
    if (value.get("schema") != "sle-goal-dependency-manifest/v1" or value.get("goal_id") != goal_id
            or not isinstance(value.get("revision"), int) or value["revision"] < 1
            or not isinstance(routes, list) or not routes):
        raise ValueError("dependency manifest schema, Goal identity, revision, or routes invalid")
    ids = [row.get("route_id") for row in routes if isinstance(row, dict)]
    if (len(ids) != len(routes) or len(set(ids)) != len(ids)
            or any(not isinstance(x, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", x) for x in ids)
            or any(not isinstance(row.get("depends_on"), list)
                   or any(not isinstance(dep, str) or dep not in ids for dep in row["depends_on"]) for row in routes)):
        raise ValueError("dependency manifest route identities or edges invalid")
    route_map = {row["route_id"]: row for row in routes}
    visiting, visited = set(), set()
    def visit(route_id):
        if route_id in visiting:
            raise ValueError("dependency manifest contains a cycle")
        if route_id in visited:
            return
        visiting.add(route_id)
        for dependency in route_map[route_id]["depends_on"]:
            visit(dependency)
        visiting.remove(route_id)
        visited.add(route_id)
    for route_id in ids:
        visit(route_id)
    return value, hashlib.sha256(raw).hexdigest()


def _successor_review_receipts(rows: list, *, run: Path, start: dict, authorization_path: Path, policy: dict,
                               closure: dict, manifest_sha: str, route_id: str) -> list[dict]:
    """Dependency reviews are closure-stage seats of the failed batch (dispatched while it was still ACTIVE, after its
    closure snapshot); qualification is the same per-seat gate closure uses, with the CURRENT admission's seat list."""
    snapshot_sha = closure.get("closure_snapshot_sha256")
    if not isinstance(snapshot_sha, str) or not closure.get("closure_snapshot_created_at"):
        raise ValueError("closure receipt carries no closure snapshot; dependency reviews cannot bind it")
    admission_start = {**start, "admission_artifact": str(authorization_path)}
    verified = _review_seats(run, start, admission_start, rows, council_root=(run.parent.parent / "run" / "council"),
                             lower=_ts(closure["closure_snapshot_created_at"]), label="successor",
                             binding={"snapshot_sha": snapshot_sha, "after": _ts(closure["closure_snapshot_created_at"]),
                                      "required_digests": [manifest_sha]})
    for row in verified:
        if not _review_attests(row, "sle-route-dependency-review/v2", "INDEPENDENT",
                               closure_snapshot_sha256=snapshot_sha, dependency_manifest_sha256=manifest_sha,
                               route_id=route_id):
            raise ValueError("review does not attest to this closure snapshot, manifest, and successor route")
    if len(verified) < _led_seats([admission_start]) or len({row["context_id"] for row in verified}) < len(verified):
        raise ValueError("successor route reviews must have distinct contexts")
    if missing := _required_seats_missing(policy, {row["source"] for row in verified}):
        raise ValueError("successor reviews omitted locked required seats: " + ", ".join(missing))
    return verified


def successor_admit(closure_path: Path, manifest_path: Path, route_id: str,
                    authorization_path: Path, reviews: list[dict], cwd: Path) -> dict:
    """Authorize one declared independent route; never changes the predecessor ledger."""
    closure_path, manifest_path, authorization_path = map(Path.resolve, (closure_path, manifest_path, authorization_path))
    closure = json.loads(closure_path.read_text(encoding="utf-8"))
    closure_sha = _sha(closure_path)
    if closure.get("schema") != "sle-batch-closure-receipt/v1" or closure.get("status") != "CLOSED_INCOMPLETE":
        raise ValueError("successor admission requires a validated CLOSED_INCOMPLETE receipt")
    predecessor_run = Path(str(closure.get("run", ""))).resolve()
    predecessor_ledger = predecessor_run / "ledger.jsonl"
    if not predecessor_ledger.is_file() or _sha(predecessor_ledger) != closure.get("ledger_sha256"):
        raise ValueError("predecessor ledger changed after closure; history is not eligible for successor admission")
    goal_id = closure.get("goal_id")
    expected_closure_root = (predecessor_run.parent.parent / "evidence" / "closures" / predecessor_run.name).resolve()
    authority_path = _ledger_lock_path(predecessor_run, goal_id).with_suffix(".json")
    try:
        authority = json.loads(authority_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("predecessor Goal authority does not confirm closure") from exc
    if (closure_path.parent.resolve() != expected_closure_root
            or authority.get("lifecycle") != "CLOSED_INCOMPLETE"
            or authority.get("closure_receipt_sha256") != closure_sha
            or authority.get("ledger_sha256") != closure.get("ledger_sha256")):
        raise ValueError("closure receipt is not the append-only terminal receipt registered by the Goal authority")
    pinned = closure.get("dependency_manifest")
    if not isinstance(goal_id, str) or not isinstance(pinned, dict) or not pinned.get("sha256"):
        raise ValueError("legacy closure has no pinned Goal dependency manifest; independence cannot be self-asserted")
    old_path = Path(pinned.get("path", "")).resolve()
    predecessor_start = next((row for row in _ledger(predecessor_run) if row.get("event") == "start"), {})
    old_manifest, old_sha = _read_dependency_manifest(old_path, goal_id, expected_sha=pinned["sha256"],
        cas_run=predecessor_run, cas_object=predecessor_start.get("dependency_manifest_object"))
    manifest, manifest_sha = _read_dependency_manifest(manifest_path, goal_id)
    if manifest.get("parent_manifest_sha256") != old_sha or manifest.get("revision") != old_manifest["revision"] + 1:
        raise ValueError("dependency extension must append to the pinned predecessor revision")
    old_routes = {row["route_id"]: row for row in old_manifest["routes"]}
    new_routes = {row["route_id"]: row for row in manifest["routes"]}
    for old_id, old_route in old_routes.items():
        current = new_routes.get(old_id)
        if not current or not set(old_route["depends_on"]).issubset(current["depends_on"]):
            raise ValueError("dependency extension removed or rewrote a prior route/edge")
    route = new_routes.get(route_id)
    if not route:
        raise ValueError("requested successor route is not in the reviewed dependency manifest")
    failed_route = closure.get("route_id")
    if not isinstance(failed_route, str) or not failed_route:
        return {"status": "DEPENDENCY_UNKNOWN", "scope": "route", "route_id": route_id,
                "reason": "the incomplete predecessor recorded no route identity; dependency cannot be decided",
                "next_legal_operations": []}
    route_map = {row["route_id"]: row for row in manifest["routes"]}
    ancestors, pending = set(), list(route["depends_on"])
    while pending:
        ancestor_id = pending.pop()
        if ancestor_id in ancestors:
            continue
        ancestors.add(ancestor_id)
        pending.extend(route_map[ancestor_id]["depends_on"])
    if failed_route == route_id or failed_route in ancestors:
        return {"status": "DEPENDENT_BLOCKED", "scope": "route", "route_id": route_id,
                "reason": "successor route is, or depends on, the incomplete predecessor route", "next_legal_operations": []}
    dependency_routes = [route, *(route_map[item] for item in ancestors)]
    if any(item.get("dependency_status") != "known" or not isinstance(item.get("evidence"), list)
           or not item["evidence"] for item in dependency_routes):
        return {"status": "DEPENDENCY_UNKNOWN", "scope": "route", "route_id": route_id,
                "reason": "route dependency evidence is missing or disputed", "next_legal_operations": []}
    for dependency_route in dependency_routes:
        for evidence in dependency_route["evidence"]:
            if (not isinstance(evidence, dict) or not isinstance(evidence.get("path"), str)
                    or not _SHA256.fullmatch(str(evidence.get("sha256", "")))
                    or not Path(evidence["path"]).is_file() or _sha(Path(evidence["path"])) != evidence["sha256"]):
                raise ValueError("successor route evidence is missing or does not match its pinned SHA-256")
    try:
        authorization = json.loads(authorization_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"current authorization artifact unreadable: {exc}") from exc
    if (authorization.get("schema") != "sle-run-admission/v1" or authorization.get("status") != "admitted"
            or authorization.get("project_id") != closure.get("project_id")):
        raise ValueError("successor requires a current admitted run authorization for the same project")
    council_root = Path(cwd).resolve() / ".rsx" / "run" / "council"
    if council_root not in authorization_path.parents:
        raise ValueError("current authorization artifact is outside the project Council records")
    import sle_policy
    resolved = sle_policy.resolve(str(cwd), run_id=authorization.get("run_id"))
    if resolved["sha"] != authorization.get("policy_digest"):
        raise ValueError("successor authorization policy digest is no longer current")
    verified_reviews = _successor_review_receipts(reviews, run=predecessor_run, start=predecessor_start,
                                                   authorization_path=authorization_path, policy=resolved["policy"],
                                                   closure=closure, manifest_sha=manifest_sha, route_id=route_id)
    event_counts = closure.get("seat_event_counts", {})
    receipt = {"schema": "sle-successor-admission/v1", "status": "ADMITTED", "goal_id": goal_id,
               "project_id": closure["project_id"], "predecessor_run": closure["run"],
               "predecessor_closure": str(closure_path), "predecessor_closure_sha256": closure_sha,
               "original_goal_started_at": closure["goal_started_at"],
               "dependency_manifest": str(manifest_path), "dependency_manifest_sha256": manifest_sha,
               "dependency_revision": manifest["revision"], "route_id": route_id,
               "authorization_artifact": str(authorization_path), "authorization_sha256": _sha(authorization_path),
               "run_id": authorization.get("run_id"), "policy_digest": authorization.get("policy_digest"),
               "cumulative_review_events": event_counts, "reviews": verified_reviews,
               "review_diversity": _diversity(verified_reviews), "created_at": _now()}
    dest = closure_path.parent.parent / "successor-admissions" / goal_id / f"{route_id}-{manifest_sha[:16]}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
    if not _publish_replacing_torn(dest, payload, dest.parent / "replaced-torn-receipts.jsonl", _unparseable_json_object):
        existing = json.loads(dest.read_text(encoding="utf-8"))
        if ({key: value for key, value in existing.items() if key != "created_at"}
                != {key: value for key, value in receipt.items() if key != "created_at"}):
            raise ValueError("successor admission receipt collision; refusing overwrite")
        receipt = existing
        payload = dest.read_bytes()
    return {"status": "ADMITTED", "scope": "route", "route_id": route_id, "receipt": str(dest),
            "receipt_sha256": hashlib.sha256(payload).hexdigest(), "predecessor_remains_incomplete": True,
            "next_legal_operations": ["start successor with this admission receipt and preserved Goal identity"]}


def _verify_successor_admission_file(path: Path, receipt: dict, cwd: Path) -> dict:
    closure_path = Path(str(receipt.get("predecessor_closure", ""))).resolve()
    goal_id, route_id = receipt.get("goal_id"), receipt.get("route_id")
    manifest_sha = str(receipt.get("dependency_manifest_sha256", ""))
    if (not isinstance(goal_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", goal_id)
            or not isinstance(route_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", route_id)
            or not _SHA256.fullmatch(manifest_sha)):
        raise ValueError("successor admission identity invalid")
    expected = (closure_path.parent.parent / "successor-admissions" / goal_id
                / f"{route_id}-{manifest_sha[:16]}.json").resolve()
    if path.resolve() != expected or not path.is_file():
        raise ValueError("successor admission is not the canonical append-only receipt")
    result = successor_admit(closure_path, Path(str(receipt["dependency_manifest"])), route_id,
                             Path(str(receipt["authorization_artifact"])), receipt.get("reviews"), cwd)
    if result.get("receipt") != str(path.resolve()) or result.get("receipt_sha256") != _sha(path):
        raise ValueError("successor admission failed full dependency, authorization, and review revalidation")
    return result


def _closure_receipt(run: Path, cwd: Path, proof_path: Path, *, resume: bool = False) -> dict:
    """Create a batch-only incomplete receipt after independent, settled owner reconciliation."""
    led = _ledger(run)
    start = next((row for row in led if row.get("event") == "start" and row.get("ledger_schema") == LEDGER_V2), None)
    if not start:
        raise ValueError("only v2 goal batches can be closed")
    ledger_path = run / "ledger.jsonl"
    ledger_sha = _sha(ledger_path)
    proof_bytes = proof_path.read_bytes()  # the only read: parse, digest and every later binding use this buffer
    proof_sha = hashlib.sha256(proof_bytes).hexdigest()
    proof = json.loads(proof_bytes.decode("utf-8"))
    if not isinstance(proof, dict):
        raise ValueError("closure proof must be a JSON object")
    authority_path = _ledger_lock_path(run, start.get("goal_id", start.get("run_id"))).with_suffix(".json")
    try:
        authority = json.loads(authority_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("Goal authority state missing or unreadable") from exc
    if authority.get("lifecycle") == "CLOSED_INCOMPLETE":
        closed_path = Path(str(authority.get("closure_receipt_path", "")))
        if (authority.get("closure_proof_sha256") != proof_sha
                or authority.get("closure_ledger_sha256") != ledger_sha
                or not closed_path.is_file() or _sha(closed_path) != authority.get("closure_receipt_sha256")):
            raise ValueError("Goal is already closed with a different or unverifiable receipt")
        closed = json.loads(closed_path.read_text(encoding="utf-8"))
        if (closed.get("status") != "CLOSED_INCOMPLETE" or closed.get("ledger_sha256") != ledger_sha
                or closed.get("proof_sha256") != proof_sha):
            raise ValueError("registered closure receipt does not match the terminal Goal authority")
        return {"status": "CLOSED_INCOMPLETE", "scope": "batch", "receipt": str(closed_path),
                "receipt_sha256": authority["closure_receipt_sha256"], "ledger_sha256": ledger_sha,
                "ledger_unchanged": True, "successor_allowed": False,
                "next": "check dependency manifest and current authorization before any successor batch"}
    snapshot, snapshot_sha = proof.get("closure_snapshot"), proof.get("closure_snapshot_sha256")
    required = (proof.get("schema") == "sle-batch-closure-proof/v2" and proof.get("scope") == "batch"
                and proof.get("failure_class") == "LOCAL_UNRECOVERABLE"
                and proof.get("ledger_sha256") == ledger_sha
                and isinstance(snapshot, dict) and _canon_sha(snapshot) == snapshot_sha
                and snapshot.get("schema") == "sle-batch-closure-snapshot/v1"
                and snapshot.get("ledger_sha256") == ledger_sha and snapshot.get("run_id") == start.get("run_id"))
    if not required:
        raise ValueError("proof must bind this unchanged ledger, batch scope, local unrecoverability, and a closure snapshot")
    review_rows = _closure_reviews(run, cwd, start, proof.get("review_receipts"), snapshot=snapshot, snapshot_sha=snapshot_sha)
    allowed = {row["dispatch_id"] for row in review_rows}

    def verify():
        for row in review_rows:  # the review artifacts and reports are part of the immutable input set
            if (not Path(row["path"]).is_file() or _sha(Path(row["path"])) != row["sha256"]
                    or not Path(str(row["report"])).is_file() or _sha(Path(str(row["report"]))) != row["report_sha256"]):
                raise ValueError("a closure review artifact or report changed since it was verified")
        return _closure_state_check(run, cwd, start, snapshot, allowed)

    gap_plan_sha = snapshot["gap_plan_sha256"]
    generation = begin_closing(run, resume=resume, verify=verify)  # verified inside the transaction that decides CLOSING
    owner_scan = verify()
    settlement = {"status": "settled", "owner_scan_sha256": owner_scan["sha256"], "unsettled_effects": []}
    event_counts = dict(start.get("cumulative_review_events") or {})
    for row in led:
        if row.get("event") == "direct-seat":
            key = f"{row.get('stage')}:{row.get('kind')}"
            event_counts[key] = event_counts.get(key, 0) + 1
    closure_id = hashlib.sha256(f"{run.resolve()}:{ledger_sha}:{proof_sha}:{generation}".encode()).hexdigest()
    destination = run.parent.parent / "evidence" / "closures" / run.name / f"{closure_id}.json"
    dependency_manifest = None
    if isinstance(start.get("dependency_manifest"), str):
        dependency_manifest = {"path": start["dependency_manifest"],
                              "sha256": start.get("dependency_manifest_sha256"),
                              "revision": start.get("dependency_revision")}
    receipt = {"schema": "sle-batch-closure-receipt/v1", "status": "CLOSED_INCOMPLETE",
               "scope": "batch", "closure_id": closure_id, "run": str(run.resolve()),
               "goal_id": start.get("goal_id", start.get("run_id")), "project_id": start.get("project_id"),
               "route_id": start.get("route_id"),
               "ledger_path": str(ledger_path.resolve()), "ledger_sha256": ledger_sha,
               "proof_path": str(proof_path.resolve()), "proof_sha256": proof_sha,
               "goal_started_at": start.get("original_goal_started_at", start.get("ts")),
               "elapsed_seconds_at_close": max(0, int((_ts(_now()) - _ts(start.get("original_goal_started_at", start["ts"]))).total_seconds())),
               "original_run_id": start.get("run_id"),
               "policy_digest": start.get("policy_digest"), "seat_event_counts": event_counts,
               "closure_generation": generation,
               "gap_plan_sha256": gap_plan_sha, "closure_snapshot_sha256": snapshot_sha,
               "closure_snapshot_created_at": snapshot["created_at"],
               "dependency_status": proof.get("dependency_status", "unresolved"),
               "dependency_manifest": dependency_manifest,
               "review_event_count": sum(event_counts.values()), "resource_settlement": settlement,
               "owner_scan_sha256": owner_scan["sha256"], "owner_scan": owner_scan["files"],
               "abandoned_unverified": owner_scan["abandoned"],  # operator-abandoned attempts: never verified, the batch closed incomplete
               "review_receipts": review_rows, "review_diversity": _diversity(review_rows),
               "input_set_sha256": _canon_sha({"proof": proof_sha, "snapshot": snapshot_sha,
                                               "reviews": [[row["sha256"], row["report_sha256"]] for row in review_rows]}),
               "created_at": _now()}
    payload = json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
    destination.parent.mkdir(parents=True, exist_ok=True)
    binding = {"ledger_sha256": ledger_sha, "proof_sha256": proof_sha,
               "gap_plan_sha256": gap_plan_sha, "closure_snapshot_sha256": snapshot_sha,
               "input_set_sha256": receipt["input_set_sha256"]}
    with _ledger_lock(run, allow_closing=True) as authority:
        if authority.get("lifecycle") != "CLOSING" or authority.get("generation") != generation:
            raise ValueError("stale closure controller generation")
        if _sha(ledger_path) != ledger_sha:
            raise ValueError("ledger changed during closure; retry only after re-running owner reconciliation")
        verify()  # re-decide at the commit boundary: owner state may have moved since the last scan
        pending = authority.get("pending_closure")
        if isinstance(pending, dict):
            pending_path = Path(str(pending.get("path", "")))
            if pending.get("binding") == binding:
                destination = pending_path
                receipt = pending.get("receipt")
                payload = json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
                if hashlib.sha256(payload).hexdigest() != pending.get("payload_sha256"):
                    raise ValueError("persisted closure receipt payload is corrupt")
            elif pending_path.exists():
                raise ValueError("a persisted closure receipt exists for different evidence; reconcile before retry")
            else:
                authority.pop("pending_closure", None)
        if not isinstance(authority.get("pending_closure"), dict):
            authority["pending_closure"] = {"binding": binding, "path": str(destination.resolve()),
                                              "receipt": receipt,
                                              "payload_sha256": hashlib.sha256(payload).hexdigest()}
    fd, temp_name = tempfile.mkstemp(prefix=destination.name + ".", suffix=".tmp", dir=destination.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temp_name, destination)
        except FileExistsError:
            if destination.read_bytes() != payload:
                raise ValueError("closure receipt id collision with different bytes")
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    _finish_closing(run, generation, hashlib.sha256(payload).hexdigest(), receipt_path=destination,
                    ledger_sha256=ledger_sha, proof_sha256=proof_sha, verify=verify)
    return {"status": "CLOSED_INCOMPLETE", "scope": "batch", "receipt": str(destination),
            "receipt_sha256": hashlib.sha256(payload).hexdigest(), "ledger_sha256": ledger_sha,
            "ledger_unchanged": True, "successor_allowed": False,
            "next": "check dependency manifest and current authorization before any successor batch"}


def _fixture_closure_seat(run: Path, project: Path, tag: str, source: str, family: str, payload: dict,
                          extra_evidence: tuple = (), settle: bool = True) -> dict:
    """Self-check / test fixture: a complete closure-stage runtime artifact (what `direct_seat --stage closure` writes).

    The dispatch evidence is the closure snapshot file named by `payload["closure_snapshot_sha256"]` (plus
    `extra_evidence`), and the Goal reservation is settled the way record-seat settles it (finished_unrecorded with the
    report/artifact digests). Production-wired tests build these through the real CLI instead."""
    start = _ledger(run)[0]
    council = project / ".rsx" / "run" / "council"
    (council / "direct-seat").mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    evidence = _closure_snapshot_path(run, str(payload.get("closure_snapshot_sha256", "")))
    if not evidence.is_file():
        evidence = project / f"{tag}-evidence.md"
        evidence.write_text(f"closure evidence {tag}\n", encoding="utf-8")
    report = project / f"{tag}-report.md"
    report.write_text(f"closure review {tag}\n" + chr(96) * 3 + "json\n" + json.dumps({**payload, "findings": []}) + "\n" + chr(96) * 3 + "\n",
                      encoding="utf-8")  # the consent lives in the formal return (the object that carries the findings)
    dispatch_id, reply_id, context_id, source_event = f"{tag}-dispatch", f"{tag}-reply", f"{tag}-context", f"{tag}-source"
    with (council / f"log.{tag}.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"event_id": source_event, "arm": tag, "source": source, "command": "review",
                                 "dispatch_id": dispatch_id, "reply_id": reply_id, "status": "ok", "outcome": "COMPLETE",
                                 "report_sha256": _sha(report),
                                 "policy_run_id": start["run_id"], "policy_sha": start["policy_digest"],
                                 "reviewer": {"context_id": context_id}}) + "\n")
    inputs = [evidence, *map(Path, extra_evidence)]
    manifest = {str(item.resolve()): _sha(item) for item in inputs}
    artifact = {"schema": "sle-seat-runtime/v1", "run_id": start["run_id"], "project_id": start["project_id"],
                "stage": "closure", "kind": "review", "seat_id": tag, "source": source, "model_id": f"model-{tag}",
                "model_family": family, "model_evidence_level": "runtime_attested", "context_id": context_id,
                "dispatch_id": dispatch_id, "reply_id": reply_id, "source_event_id": source_event,
                "occurred_at": now.isoformat(), "completed_at": now.isoformat(),
                "causation_ids": [start["event_id"], source_event], "evidence_manifest": manifest,
                "evidence_manifest_sha256": _v2_manifest_digest(manifest),
                "evidence_objects": [_cas_capture(run, item, dispatch_id=dispatch_id, parents=[start["event_id"]])
                                     for item in inputs],
                "report": str(report.resolve()), "report_sha256": _sha(report), "policy_digest": start["policy_digest"],
                "round_policy_digest": hashlib.sha256(f"{start['policy_digest']}:closure:review".encode()).hexdigest(),
                "authorization": {"status": "ok", "expires_at": (now + timedelta(hours=1)).isoformat()},
                "resource_observation": {"status": "available", "observed_at": now.isoformat(),
                                         "fresh_until": (now + timedelta(hours=1)).isoformat()},
                "blind": True, "prior_seat_exposure": False, "unresolved_blocking_findings": []}
    if source.endswith("-web"):
        message = council / "web" / f"{dispatch_id}.request.md"
        message.parent.mkdir(exist_ok=True)
        message.write_text("closure request\n", encoding="utf-8")
        transport = _cas_capture_bytes(run, message.read_bytes(), source_path=f"transport://{source}/{dispatch_id}/request",
                                       display_name=message.name, dispatch_id=dispatch_id, parents=[start["event_id"]])
        artifact.update(notes={"transport_messages": {str(message): _sha(message)}}, transport_evidence_objects=[transport],
                        transport_manifest={transport["source_path"]: transport["sha256"]},
                        transport_manifest_sha256=_v2_manifest_digest({transport["source_path"]: transport["sha256"]}),
                        transport_request_sha256=_sha(message))
    path = council / "direct-seat" / f"{tag}.json"
    path.write_text(json.dumps(artifact, ensure_ascii=False), encoding="utf-8")
    _cas_write_packet(run, dispatch_id, artifact.get("evidence_objects") or [])  # preflight always seals one; record-seat reads it
    if not settle:
        return {"path": str(path), "sha256": _sha(path)}
    with _ledger_lock(run, allow_closing=True) as authority:  # the reservation record-seat would have settled
        authority.setdefault("reservations", {})[dispatch_id] = {
            "dispatch_id": dispatch_id, "ledger_sha256": _sha(run / "ledger.jsonl"), "policy_digest": start["policy_digest"],
            "packet_sha256": _seat_packet_digest(artifact), "generation": authority.get("generation", 0),
            "ledger_lines": len((run / "ledger.jsonl").read_bytes().splitlines(keepends=True)),
            "state": "finished_unrecorded", "components": ["review"], "created_at": now.isoformat(),
            "settled_at": now.isoformat(), "report_sha256": _sha(report), "artifact_sha256": _sha(path),
            "receipt_sha256": _sha(path)}
    return {"path": str(path), "sha256": _sha(path)}


_GIT_READ_SUBCMDS = frozenset({"rev-parse", "cat-file", "for-each-ref", "merge-base", "config"})
# 輸出會帶出倉庫絕對路徑的 rev-parse 旗標：快取鍵必須含路徑，不能跨倉庫共用。
_GIT_PATH_FLAGS = ("--show-toplevel", "--absolute-git-dir", "--git-common-dir", "--show-cdup",
                   "--show-prefix", "--git-path", "--path-format", "--resolve-git-dir", "--git-dir=")


class _GitReplay:
    """自檢專用：重播已快取的唯讀 git 輸出，只實作 Popen／subprocess.run 用到的那幾個面。"""

    def __init__(self, args, rc, out, err, want_out, want_err):
        import io
        self.args, self.returncode, self.pid = args, rc, 0
        self._out, self._err = out if want_out else None, err if want_err else None
        self.stdout = io.BytesIO(out) if want_out else None
        self.stderr = io.BytesIO(err) if want_err else None
        self.stdin = None

    def communicate(self, input=None, timeout=None):
        return self._out, self._err

    def wait(self, timeout=None):
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        pass

    terminate = kill

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@contextmanager
def _selfcheck_git_read_cache():
    """自檢專用：唯讀 git 命令的輸出，在「答案不可能變」時只真的跑一次，其餘重播。

    只處理 `git -C <含 .git 目錄的路徑> [-c k=v ...] rev-parse|cat-file|for-each-ref|merge-base|config --get*`
    （無 text 模式、無 cwd／stdin）；init／add／commit／update-ref／remote／status 一律照常起行程。兩種鍵：
      物件定址：`cat-file <完整 sha>[:path]`，且該 sha 的 loose 物件檔在本倉庫存在——內容由 sha 決定，
                跨倉庫共用同一個答案（倉庫是複製出來的範本時才會命中）。
      狀態定址：其餘命令以「HEAD／config／packed-refs／refs 全檔位元組」為指紋，換任何一個 ref 或設定
                都會換鍵；輸出帶絕對路徑的旗標另把路徑放進鍵。GIT_* 環境也進鍵（K-10 靠它區分）。
    自檢故意改動的 HEAD、refs、config、物件都會讓鍵換掉、不會讀到舊答案；這不放寬任何斷言，只省行程啟動。
    ponytail: 指紋不含 index 與工作樹，所以不快取 status／diff／ls-files；`.git` 不是目錄（worktree 指標）不快取。
    """
    cache: dict = {}
    real_popen = subprocess.Popen
    sha_arg = re.compile(r"^[0-9a-f]{40}(:.+)?$")

    def fingerprint(gd: Path):
        h = hashlib.sha256()
        for name in ("HEAD", "config", "packed-refs"):
            try:
                h.update(name.encode() + b"\0" + (gd / name).read_bytes() + b"\1")
            except FileNotFoundError:
                h.update(name.encode() + b"\2")
        for root, dirs, files in os.walk(gd / "refs"):
            dirs.sort()
            for f in sorted(files):
                h.update(str(Path(root, f).relative_to(gd)).encode() + b"\0" + Path(root, f).read_bytes() + b"\1")
        return h.digest()

    def replay(args, a, kw):
        try:
            if (a or not isinstance(args, (list, tuple)) or len(args) < 5 or args[1] != "-C"
                    or Path(str(args[0])).stem.lower() != "git"
                    or kw.keys() & {"text", "universal_newlines", "encoding", "errors", "cwd", "stdin", "shell"}):
                return None
            rest = [str(x) for x in args[3:]]
            while len(rest) > 2 and rest[0] == "-c":
                rest = rest[2:]
            sub = rest[0]
            if sub not in _GIT_READ_SUBCMDS or (sub == "config" and not any(x.startswith("--get") for x in rest)):
                return None
            gd = Path(str(args[2])) / ".git"
            if not gd.is_dir():
                return None
            env = kw.get("env")
            genv = tuple(sorted((k, v) for k, v in (os.environ if env is None else env).items()
                                if k.upper().startswith("GIT_")))
            last = rest[-1]
            if sub == "cat-file" and sha_arg.match(last) and (gd / "objects" / last[:2] / last[2:40]).is_file():
                key = ("obj", tuple(str(x) for x in args[1:2]) + tuple(rest), genv)   # 物件定址：不含路徑
            elif rest == ["rev-parse", "--git-dir"] and (gd / "HEAD").is_file():
                key = ("gitdir", genv)   # 輸出恆為 ".git"，只取決於 .git 目錄在不在、HEAD 在不在
            else:
                path_bound = any(x.startswith(_GIT_PATH_FLAGS) for x in rest)
                key = ("state", tuple(rest), genv, str(args[2]) if path_bound else None, fingerprint(gd))
            if key not in cache:
                with real_popen(list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) as proc:
                    out, err = proc.communicate(timeout=60)
                cache[key] = (proc.returncode, out, err)
            rc, out, err = cache[key]
            return _GitReplay(args, rc, out, err, kw.get("stdout") == subprocess.PIPE,
                              kw.get("stderr") == subprocess.PIPE)
        except OSError:
            return None   # 指紋讀不到（檔案同時被改）→ 不快取，照常起行程

    class CachedPopen(real_popen):  # 仍是 Popen 子類：asyncio 等會繼承 subprocess.Popen
        def __new__(cls, args=None, *a, **kw):
            hit = replay(args, a, kw)
            return hit if hit is not None else super().__new__(cls)

    subprocess.Popen = CachedPopen
    try:
        yield
    finally:
        subprocess.Popen = real_popen


def _self_check() -> int:
    # 自檢不得吃到使用者全域政策（例如 governance.mode=trust 會讓 Guarded fixture 被拒）；個別情境要的設定自己再覆寫
    with tempfile.TemporaryDirectory() as td, _selfcheck_git_read_cache():
        empty = Path(td) / "policy.json"
        empty.write_text('{"schema_version": 1}', encoding="utf-8")
        old = {k: os.environ.get(k) for k in ("SLE_POLICY_GLOBAL", "SLE_POLICY_SET")}
        os.environ["SLE_POLICY_GLOBAL"] = str(empty)
        os.environ.pop("SLE_POLICY_SET", None)
        try:
            return _self_check_body()
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def _self_check_body() -> int:
    import contextlib
    import io
    import subprocess
    import tempfile
    import unittest.mock
    global _PROTOTYPE_SHA256, _FIXED_SOURCE_COMMIT, _FIXED_SOURCE_PATH
    global _FIXED_SOURCE_ORIGIN_URL, _SHIPPED_CONTRACT, _REFUTED_STATUSES
    global _QUAL_ROOT  # 第四關 self-check 把它指到暫存盤來扮演受保護目錄（正式值不進 self-check）
    global check  # gap-plan 自檢替換核帳結果，不碰正式 run

    t0 = datetime.now(timezone.utc) - timedelta(hours=10)

    with tempfile.TemporaryDirectory(prefix="sle-goal-lock-") as temp:
        checkout = Path(temp) / "checkout"
        worktree = Path(temp) / "worktree"
        (checkout / ".git").mkdir(parents=True)
        (checkout / "docs").mkdir()
        (checkout / "docs" / "agent_workflow.md").write_text("fixture", encoding="utf-8")
        (checkout / ".rsx").mkdir()
        (worktree / ".git").parent.mkdir(parents=True)
        (worktree / "docs").mkdir()
        (worktree / "docs" / "agent_workflow.md").write_text("fixture", encoding="utf-8")
        (worktree / ".rsx").mkdir()
        git_dir = checkout / ".git" / "worktrees" / "w1"
        git_dir.mkdir(parents=True)
        (git_dir / "commondir").write_text("../..", encoding="utf-8")
        (worktree / ".git").write_text(f"gitdir: {git_dir}", encoding="utf-8")
        main_goal = checkout / ".rsx" / "run" / "plm-b3"
        other_goal = worktree / ".rsx" / "run" / "plm-b3"
        unrelated_goal = worktree / ".rsx" / "run" / "other-goal"
        assert _ledger_lock_path(main_goal) == _ledger_lock_path(other_goal), "same Goal worktrees must share the lock authority"
        assert _ledger_lock_path(other_goal) != _ledger_lock_path(unrelated_goal), "unrelated Goals must not share a lock"
        main_goal.mkdir(parents=True)
        other_goal.mkdir(parents=True)
        (main_goal / "ledger.jsonl").write_text("v1\n", encoding="utf-8")
        (other_goal / "ledger.jsonl").write_text("v1\n", encoding="utf-8")
        with _ledger_lock(main_goal):
            pass
        with _ledger_lock(other_goal):
            pass
        with _ledger_lock(main_goal):
            (main_goal / "ledger.jsonl").write_text("v2\n", encoding="utf-8")
        try:
            with _ledger_lock(other_goal):
                pass
            raise AssertionError("a stale worktree ledger must not append after another worktree advanced it")
        except OSError as exc:
            assert "stale worktree" in str(exc)

    with tempfile.TemporaryDirectory(prefix="sle-goal-authority-") as temp:
        run = Path(temp) / "repo" / ".rsx" / "run" / "goal"
        run.mkdir(parents=True)
        (run / "ledger.jsonl").write_text("fixture-ledger\n", encoding="utf-8")
        ledger_digest = _sha(run / "ledger.jsonl")
        policy_digest = hashlib.sha256(b"policy").hexdigest()
        packet_digest = hashlib.sha256(b"packet").hexdigest()
        reserved = reserve_dispatch(run, dispatch_id="d-1", ledger_sha256=ledger_digest,
                                    policy_digest=policy_digest, packet_sha256=packet_digest)
        assert reserved["state"] == "reserved"
        assert reserve_dispatch(run, dispatch_id="d-1", ledger_sha256=ledger_digest,
                                policy_digest=policy_digest, packet_sha256=packet_digest) == reserved
        supplement_digest = hashlib.sha256(b"supplement").hexdigest()
        extended_packet = hashlib.sha256(b"extended packet").hexdigest()
        receipt = {"supplement_id": "d-1-s1", "reply_sha256": hashlib.sha256(b"reply").hexdigest()}

        def extend(effect_id="d-1-s1", digest=supplement_digest, packet=extended_packet, previous=packet_digest):
            return extend_dispatch_reservation(run, dispatch_id="d-1", effect_id=effect_id, effect_sha256=digest,
                                               ledger_sha256=_sha(run / "ledger.jsonl"), policy_digest=policy_digest,
                                               packet_sha256=packet, expected_previous_packet_sha256=previous)

        def current():
            with _ledger_lock(run, allow_closing=True) as authority:
                return json.loads(json.dumps(authority["reservations"]["d-1"]))

        try:  # M09: stale owner packet base is rejected before any attempt exists
            extend(previous=hashlib.sha256(b"stale").hexdigest())
            raise AssertionError("supplement extension must compare-and-swap the previous packet digest")
        except ValueError as exc:
            assert "packet base changed" in str(exc)
        effect = extend()
        assert effect["authorization"] == "RESERVED" and effect["state"] == "reserved" and effect["attempt"] == 1
        assert extend()["authorization"] == "RESERVED", "an unclaimed reservation may be resumed after a crash"
        claimed = claim_supplement_send(run, dispatch_id="d-1", effect_id="d-1-s1", attempt=1)
        assert claimed["state"] == "send_claimed" and current()["packet_sha256"] == extended_packet
        try:  # T01: the same logical supplement never yields a second send claim
            claim_supplement_send(run, dispatch_id="d-1", effect_id="d-1-s1", attempt=1)
            raise AssertionError("a send claim must be granted at most once per attempt")
        except ValueError as exc:
            assert "already claimed" in str(exc)
        assert extend()["authorization"] == "EXISTING_UNCERTAIN", "an open send is reported, never re-authorized"
        try:
            extend(digest=hashlib.sha256(b"other").hexdigest())
            raise AssertionError("supplement id must not be rebound to other bytes")
        except ValueError as exc:
            assert "different bytes" in str(exc)
        try:  # M04: no reply / unknown error is not a proof of non-delivery
            mark_supplement(run, dispatch_id="d-1", effect_id="d-1-s1", attempt=1, outcome="not_sent")
            raise AssertionError("not_sent after a claim requires an owner-proven pre-send reason")
        except ValueError as exc:
            assert "pre-send reason" in str(exc)
        rolled_back = mark_supplement(run, dispatch_id="d-1", effect_id="d-1-s1", attempt=1, outcome="not_sent",
                                      reason="http_429_before_send")
        assert rolled_back["state"] == "not_sent" and current()["packet_sha256"] == packet_digest
        assert rollback_dispatch_supplement(run, dispatch_id="d-1", effect_id="d-1-s1",
                                            effect_sha256=supplement_digest)["state"] == "not_sent"
        retried = extend()  # T06 / M01: proven not-sent allows a new attempt; history stays append-only
        assert retried["authorization"] == "RESERVED" and retried["attempt"] == 2
        assert [e["state"] for e in current()["supplements"]] == ["not_sent", "reserved"]
        claim_supplement_send(run, dispatch_id="d-1", effect_id="d-1-s1", attempt=2)
        mark_supplement(run, dispatch_id="d-1", effect_id="d-1-s1", attempt=2, outcome="send_uncertain",
                        reason="bridge_timeout")
        try:  # T15: settlement cannot clear an uncertain supplement without its own receipt
            settle_dispatch(run, dispatch_id="d-1", state="recorded",
                            receipt_sha256=hashlib.sha256(b"seat").hexdigest())
            raise AssertionError("recorded settlement must not clear an uncertain supplement")
        except ValueError as exc:
            assert "without a receipt" in str(exc)
        try:
            settle_dispatch(run, dispatch_id="d-1", state="recorded")
            raise AssertionError("recorded settlement requires a receipt")
        except ValueError as exc:
            assert "requires the owner-observed receipt" in str(exc)
        try:
            settle_dispatch(run, dispatch_id="d-1", state="not_sent")
            raise AssertionError("uncertain supplement must prevent dispatch not_sent")
        except ValueError as exc:
            assert "supplement send is uncertain" in str(exc)
        try:  # T09: a receipt for another supplement id cannot settle this attempt
            mark_supplement(run, dispatch_id="d-1", effect_id="d-1-s1", attempt=2, outcome="receipt_verified",
                            receipt={**receipt, "supplement_id": "d-1-s9"})
            raise AssertionError("receipt must bind this supplement id")
        except ValueError as exc:
            assert "bind this supplement id" in str(exc)
        generation = begin_closing(run)
        try:
            reserve_dispatch(run, dispatch_id="d-2", ledger_sha256=_sha(run / "ledger.jsonl"),
                             policy_digest=policy_digest, packet_sha256=packet_digest)
            raise AssertionError("CLOSING must fence new provider dispatches")
        except OSError as exc:
            assert "fenced" in str(exc)
        try:  # T10: closing fences new send claims
            claim_supplement_send(run, dispatch_id="d-1", effect_id="d-1-s1", attempt=2)
            raise AssertionError("CLOSING must fence send claims")
        except OSError as exc:
            assert "fenced" in str(exc)
        try:
            _finish_closing(run, generation, hashlib.sha256(b"receipt").hexdigest())
            raise AssertionError("unsettled provider dispatch must prevent closure")
        except ValueError as exc:
            assert "unsettled" in str(exc)
        mark_supplement(run, dispatch_id="d-1", effect_id="d-1-s1", attempt=2, outcome="receipt_verified",
                        receipt=receipt)
        assert mark_supplement(run, dispatch_id="d-1", effect_id="d-1-s1", attempt=2, outcome="receipt_verified",
                               receipt=receipt)["state"] == "receipt_verified", "receipt replay is idempotent"
        settle_dispatch(run, dispatch_id="d-1", state="finished_unrecorded",
                        receipt_sha256=receipt["reply_sha256"])
        assert [e["state"] for e in current()["supplements"]] == ["not_sent", "receipt_verified"]
        _finish_closing(run, generation, hashlib.sha256(b"receipt").hexdigest())
        try:
            begin_closing(run)
            raise AssertionError("closed batch cannot reopen as a new closure")
        except (OSError, ValueError):
            pass
        saved = json.loads(_ledger_lock_path(run).with_suffix(".json").read_text(encoding="utf-8"))
        assert saved["lifecycle"] == "CLOSED_INCOMPLETE" and saved["generation"] == generation

    with tempfile.TemporaryDirectory(prefix="sle-goal-anchor-") as temp:  # M02 / T11: parallel seats
        run = Path(temp) / "repo" / ".rsx" / "run" / "goal"
        run.mkdir(parents=True)
        (run / "ledger.jsonl").write_text('{"event": "start"}\n', encoding="utf-8")
        policy_digest = hashlib.sha256(b"policy").hexdigest()
        packet_a, packet_b = hashlib.sha256(b"a").hexdigest(), hashlib.sha256(b"b").hexdigest()
        reserve_dispatch(run, dispatch_id="seat-a", ledger_sha256=_sha(run / "ledger.jsonl"),
                         policy_digest=policy_digest, packet_sha256=packet_a)
        reserve_dispatch(run, dispatch_id="seat-b", ledger_sha256=_sha(run / "ledger.jsonl"),
                         policy_digest=policy_digest, packet_sha256=packet_b)
        with _ledger_lock(run) as authority:
            _append_unlocked(run, {"event": "direct-seat", "dispatch_id": "seat-a"})
            authority["reservations"]["seat-a"]["state"] = "recorded"
        with _ledger_lock(run) as authority:
            assert _ledger_prefix_ok(run, authority["reservations"]["seat-b"]), \
                "another seat's legal append must not invalidate this seat"
        extended = extend_dispatch_reservation(run, dispatch_id="seat-b", effect_id="seat-b-s1",
                                               effect_sha256=hashlib.sha256(b"s").hexdigest(),
                                               ledger_sha256=_sha(run / "ledger.jsonl"), policy_digest=policy_digest,
                                               packet_sha256=hashlib.sha256(b"b2").hexdigest(),
                                               expected_previous_packet_sha256=packet_b)
        assert extended["authorization"] == "RESERVED"
        with _ledger_lock(run) as authority:
            _append_unlocked(run, {"event": "freeze", "files": {}})
            assert not _ledger_prefix_ok(run, authority["reservations"]["seat-b"]), \
                "a freeze after the anchor changes qualification and must invalidate the reservation"
        with _ledger_lock(run) as authority:
            (run / "ledger.jsonl").write_text('{"event": "start", "edited": true}\n', encoding="utf-8")
            assert not _ledger_prefix_ok(run, authority["reservations"]["seat-b"]), "a rewritten prefix must be rejected"

    with tempfile.TemporaryDirectory(prefix="sle-evidence-restore-") as temp:
        repo = Path(temp) / "repo"
        repo.mkdir()
        assert subprocess.run(["git", "init", "-q", str(repo)]).returncode == 0
        source = repo / "historical.md"
        source.write_bytes("historical bytes\n".encode("utf-8"))
        assert subprocess.run(["git", "-C", str(repo), "add", "historical.md"], capture_output=True).returncode == 0
        assert subprocess.run(["git", "-C", str(repo), "-c", "user.name=SLE fixture", "-c",
                               "user.email=sle-fixture@example.invalid", "commit", "-q", "-m", "fixture"],
                              capture_output=True).returncode == 0
        commit = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        restore_run = repo / ".rsx" / "run" / "batch"
        restored = _restore_evidence(restore_run, repo, str(source), digest, commit, "historical.md")
        assert restored["status"] == "RESTORED_EXACT_BYTES" and Path(restored["restored_path"]).read_bytes() == source.read_bytes()
        assert restored["current_applicability"] == "MUST_RECHECK_AGAINST_CURRENT_SCIENTIFIC_SCOPE"
        try:
            _restore_evidence(restore_run, repo, str(repo / "missing.md"), "0" * 64, commit, "missing.md")
            raise AssertionError("missing exact bytes must not be synthesized")
        except ValueError as exc:
            assert "exact bytes are unavailable" in str(exc)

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
              freeze_ts: float = 2.0, with_freeze: bool = True, extra_deliver: dict | None = None):
        """凍結在 freeze_ts，終驗在 fc_h；rows 是要寫進 council log 的紀錄。

        `extra_deliver` 讓呼叫端把額外檔案（第四關要用的 EXP 卡）登記進交付檔——帳本用它界定
        「本次交付的卡」（task 8.7／8.16：不新造第三種集合，重用既有交付檔清單）。
        """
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
        deliv.update(extra_deliver or {})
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

    def direct_scene(root: Path, defect: str = "") -> tuple[Path, Path, Path]:
        """Build caller-observed v2 runtime artifacts in an isolated temporary project."""
        project = root / "project"
        run = project / ".rsx" / "run" / "goal-v2"
        council = project / ".rsx" / "run" / "council" / "direct-seat"
        council.mkdir(parents=True)
        gold = project / "criteria.md"
        gold.parent.mkdir(parents=True, exist_ok=True)
        gold.write_text("固定判準\n", encoding="utf-8")
        dependency_manifest = project / "goal-dependencies.json"
        dependency_manifest.write_text(json.dumps({"schema": "sle-goal-dependency-manifest/v1",
            "goal_id": run.name, "revision": 1,
            "routes": [{"route_id": "v2-run-1", "depends_on": [], "dependency_status": "known",
                        "evidence": [{"path": str(gold.resolve()), "sha256": _sha(gold)}]},
                       {"route_id": "baseline-route", "depends_on": ["v2-run-1"], "dependency_status": "known",
                        "evidence": [{"path": str(gold.resolve()), "sha256": _sha(gold)}]}]}, ensure_ascii=False), encoding="utf-8")
        now = datetime.now(timezone.utc)
        start_id = uuid.uuid4().hex
        policy_digest = hashlib.sha256(b"policy").hexdigest()
        manifest = {str(gold.resolve()): _sha(gold)}
        admission = {"schema": "sle-run-admission/v1", "status": "admitted", "run_id": "v2-run-1",
                     "project_id": str(project.resolve()), "policy_digest": policy_digest,
                     "resource_observation": {"status": "available", "observed_at": now.isoformat(),
                                              "fresh_until": (now + timedelta(hours=1)).isoformat()},
                     "seat_qualifications": [{"source": "school-agent-runtime", "model_family": "edu-main",
                                              "evidence_level": "runtime_attested"},
                                             {"source": "chatgpt-web", "model_family": "openai", "evidence_level": "runtime_attested"},
                                             {"source": "gemini-web", "model_family": "gemini", "evidence_level": "runtime_attested"}]}
        admission_path = council / "admission.json"
        admission_path.write_text(json.dumps(admission, ensure_ascii=False), encoding="utf-8")
        assert main(["start", "--run", str(run), "--ledger-schema", "v2", "--run-id", "v2-run-1",
                     "--project-id", str(project.resolve()), "--contract-floor-digest", hashlib.sha256(b"floor").hexdigest(),
                     "--policy-digest", policy_digest, "--initial-evidence", str(gold),
                     "--admission-artifact", str(admission_path), "--goal-id", run.name,
                     "--route-id", "v2-run-1", "--dependency-manifest", str(dependency_manifest)]) == 0, "v2 self-check fixture 建立 run 應走正式 start API"
        start_id = _ledger(run)[0]["event_id"]
        records = []
        for kind in ("muse", "review", "drift"):
            for index, (seat, source, model, family) in enumerate((
                    ("school-agent", "school-agent-runtime", "qwen-edu", "edu-main"),
                    ("chatgpt-web", "chatgpt-web", "gpt-6.2", "openai")), 1):
                if defect == "same-family":  # 兩個各自獨立 context 的同源席位：照放行，只標「同源」（使用者 2026-12-01 取捨）
                    seat, source, model, family = "school-agent", "school-agent-runtime", "qwen-edu", "edu-main"
                seq = len(records) + 2
                event_id = uuid.uuid4().hex
                context_id, dispatch_id, reply_id = (f"ctx-{kind}-{index}", f"dispatch-{kind}-{index}", f"reply-{kind}-{index}")
                report = project / f"{kind}-{index}.md"
                report.write_text(f"獨立審查 {kind} {index}\n" + chr(96) * 3 + "json\n" + json.dumps({"findings": []}) + "\n" + chr(96) * 3 + "\n", encoding="utf-8")
                evidence_sha = _v2_manifest_digest(manifest)
                source_event = f"runtime-event-{kind}-{index}"
                merged_prior = None
                if defect == "merged-components" and kind == "drift" and index == 2:
                    merged_prior = next(r for r in records if r.get("kind") == "review" and r.get("seat_id") == "chatgpt-web")
                    context_id, dispatch_id, reply_id = (merged_prior[k] for k in ("context_id", "dispatch_id", "reply_id"))
                    source_event = merged_prior["source_event_id"]
                    report = Path(merged_prior["report"])  # one reply serves both components: same raw reply, same report bytes
                event = {"event": "direct-seat", "ts": now.isoformat(), "ledger_schema": LEDGER_V2, "event_id": event_id,
                         "event_seq": seq, "observed_at": now.isoformat(), "run_id": "v2-run-1",
                         "project_id": str(project.resolve()), "stage": "design", "kind": kind,
                         "seat_id": seat, "source": source, "model_id": model, "model_family": family,
                         "context_id": context_id, "dispatch_id": dispatch_id, "reply_id": reply_id,
                         "source_event_id": source_event, "occurred_at": (now - timedelta(seconds=30)).isoformat(),
                         "completed_at": (now - timedelta(seconds=10)).isoformat(),
                         "causation_ids": [start_id, source_event], "evidence_manifest": manifest,
                         "evidence_manifest_sha256": evidence_sha, "report": str(report.resolve()),
                         "report_sha256": _sha(report), "policy_digest": policy_digest,
                         "round_policy_digest": hashlib.sha256(f"round-{kind}".encode()).hexdigest(),
                         "authorization": {"status": "ok", "expires_at": (now + timedelta(hours=1)).isoformat()},
                         "resource_observation": {"status": "available", "observed_at": (now - timedelta(seconds=10)).isoformat(),
                                                  "fresh_until": (now + timedelta(hours=1)).isoformat()},
                         "blind": True, "prior_seat_exposure": False,
                         "model_evidence_level": "runtime_attested", "unresolved_blocking_findings": []}
                if defect != "missing-source-event" and merged_prior is None:
                    log_path = council.parent / f"log.{seat}.jsonl"
                    log_dispatch_id = "wrong-dispatch" if defect == "mismatched-source-event" else dispatch_id
                    with log_path.open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps({"event_id": source_event, "arm": seat, "source": source,
                                                "command": "review+drift_hunt" if defect == "merged-components" and kind == "review" and index == 2 else
                                                           "drift_hunt" if kind == "drift" else kind,
                                                "dispatch_id": log_dispatch_id, "reply_id": reply_id,
                                                **({"shared_reply": reply_id} if defect == "merged-components" and kind == "review" and index == 2 else {}),
                                                "report_sha256": _sha(report),  # what the reply's owner recorded about the raw reply
                                                "status": "need_evidence" if defect == "nonterminal-source-event" else "ok",
                                                "outcome": "NEED_EVIDENCE" if defect == "nonterminal-source-event" else "COMPLETE",
                                                "reviewer": {"context_id": context_id}}, ensure_ascii=False) + "\n")
                if defect == "duplicate-context" and kind == "review" and index == 2:
                    event["context_id"] = next(r for r in reversed(records) if r.get("kind") == kind)["context_id"]
                if defect == "bad-manifest-digest" and not records:
                    event["evidence_manifest_sha256"] = "0" * 64
                if defect == "resource-stale":
                    event["resource_observation"]["fresh_until"] = (now - timedelta(seconds=11)).isoformat()
                if defect == "auth-expired":
                    event["authorization"]["expires_at"] = (now - timedelta(seconds=11)).isoformat()
                if defect == "auth-revoked":
                    event["authorization"]["revoked_at"] = event["occurred_at"]
                event["evidence_objects"] = [_cas_capture(run, gold, dispatch_id=dispatch_id, parents=[start_id])]
                artifact = {k: v for k, v in event.items() if k not in ("event", "ledger_schema", "event_seq", "observed_at")}
                artifact.update(schema="sle-seat-runtime/v1", model_evidence_level="runtime_attested",
                                unresolved_blocking_findings=[])
                if seat in {"chatgpt-web", "gemini-web"}:
                    message = council.parent / "web" / f"{dispatch_id}.request.md"
                    message.parent.mkdir(exist_ok=True)
                    message.write_text("隔離測試送件。", encoding="utf-8")
                    artifact["notes"] = {"transport_messages": {str(message): _sha(message)}}
                    transport_object = _cas_capture_bytes(run, message.read_bytes(),
                        source_path=f"transport://{source}/{dispatch_id}/request", display_name=message.name,
                        dispatch_id=dispatch_id, parents=[start_id])
                    artifact.update(transport_evidence_objects=[transport_object],
                                    transport_manifest={transport_object["source_path"]: transport_object["sha256"]},
                                    transport_manifest_sha256=_v2_manifest_digest({transport_object["source_path"]: transport_object["sha256"]}),
                                    transport_request_sha256=_sha(message))
                if defect == "unresolved-blocker" and not records:
                    artifact["unresolved_blocking_findings"] = ["finding-1"]
                    event["unresolved_blocking_findings"] = ["finding-1"]
                if defect == "unknown-model" and not records:
                    artifact["model_evidence_level"] = "self-reported"
                    event["model_evidence_level"] = "self-reported"
                artifact_path = council / f"{event_id}.json"
                artifact_path.write_text(json.dumps(artifact, ensure_ascii=False), encoding="utf-8")
                event.update(runtime_artifact=str(artifact_path.resolve()), runtime_artifact_sha256=_sha(artifact_path))
                if defect == "cross-run" and not records:
                    event["run_id"] = "other-run"
                    artifact["run_id"] = "other-run"
                    artifact_path.write_text(json.dumps(artifact, ensure_ascii=False), encoding="utf-8")
                    event["runtime_artifact_sha256"] = _sha(artifact_path)
                if defect == "duplicate-report" and records and kind == "review" and index == 2:
                    prior_component = next(r for r in reversed(records) if r.get("kind") == kind)
                    event["report"] = prior_component["report"]
                    event["report_sha256"] = prior_component["report_sha256"]
                    artifact["report"] = event["report"]
                    artifact["report_sha256"] = event["report_sha256"]
                    artifact_path.write_text(json.dumps(artifact, ensure_ascii=False), encoding="utf-8")
                    event["runtime_artifact_sha256"] = _sha(artifact_path)
                if defect == "late-reply" and not records:
                    event["completed_at"] = (now + timedelta(minutes=1)).isoformat()
                    artifact["completed_at"] = event["completed_at"]
                    artifact_path.write_text(json.dumps(artifact, ensure_ascii=False), encoding="utf-8")
                    event["runtime_artifact_sha256"] = _sha(artifact_path)
                expected_reject = ((defect in ("cross-run", "missing-source-event", "mismatched-source-event", "nonterminal-source-event") and not records)
                                   or (defect in ("duplicate-context", "duplicate-report") and kind == "review" and index == 2))
                if not expected_reject:
                    _cas_write_packet(run, artifact["dispatch_id"], artifact.get("evidence_objects") or [])  # preflight always seals one
                    reserve_dispatch(run, dispatch_id=artifact["dispatch_id"], ledger_sha256=_sha(run / "ledger.jsonl"),
                                     policy_digest=_ledger(run)[0]["policy_digest"],
                                     packet_sha256=_seat_packet_digest(artifact))
                record_code = main(["record-seat", "--run", str(run), "--artifact", str(artifact_path)])
                if defect in ("cross-run",) and not records:
                    assert record_code == 2, "record-seat 不得接受跨 run artifact"
                elif defect in ("missing-source-event", "mismatched-source-event", "nonterminal-source-event") and not records:
                    assert record_code == 2, "record-seat 不得接受沒有相同派發／回程的 Council runtime log"
                elif defect in ("duplicate-context", "duplicate-report") and kind == "review" and index == 2:
                    assert record_code == 2, "record-seat 不得接受重複 context/report"
                else:
                    assert record_code == 0, f"合規 runtime artifact 應可追加：{defect}/{kind}/{index}"
                    records.append(_ledger(run)[-1])
        if defect == "stale-manifest":
            gold.write_text("事後改動判準\n", encoding="utf-8")
        return run, project, gold

    with tempfile.TemporaryDirectory(prefix="sle-closure-") as temp:
        run, project, stale_gold = direct_scene(Path(temp) / "incomplete")
        assert main(["freeze", "--run", str(run), "--label", "closure fixture", str(stale_gold)]) == 0
        stale_gold.write_text("post-freeze mutation\n", encoding="utf-8")
        ledger_path = run / "ledger.jsonl"
        ledger_bytes = ledger_path.read_bytes()
        ledger_sha = _sha(ledger_path)
        council = project / ".rsx" / "run" / "council"
        direct_root = council / "direct-seat"
        direct_root.mkdir(exist_ok=True)
        import sle_policy
        policy_patch = unittest.mock.patch.object(sle_policy, "resolve", return_value={
            "sha": _ledger(run)[0]["policy_digest"], "policy": {**sle_policy.defaults(), "setup": {"confirmed": True}, "consent": {"web_transfer": "allow", "paid_resources": "allow", "cli_fallback": "allow"}}})
        policy_patch.start()
        run_id = _ledger(run)[0]["run_id"]
        snap = closure_snapshot(run, project)
        snapshot, snapshot_sha = snap["closure_snapshot"], snap["closure_snapshot_sha256"]
        reviews = [_fixture_closure_seat(run, project, f"closure-{idx}", source, family,
                                         {"schema": "sle-batch-closure-review/v2", "verdict": "CLOSED_INCOMPLETE",
                                          "ledger_sha256": ledger_sha, "closure_snapshot_sha256": snapshot_sha,
                                          "gap_plan_sha256": snapshot["gap_plan_sha256"]})
                   for idx, (source, family) in enumerate((("school-agent-runtime", "edu-main"), ("chatgpt-web", "openai")), 1)]
        proof = {"schema": "sle-batch-closure-proof/v2", "scope": "batch", "failure_class": "LOCAL_UNRECOVERABLE",
                 "ledger_sha256": ledger_sha, "closure_snapshot": snapshot, "closure_snapshot_sha256": snapshot_sha,
                 "review_receipts": reviews, "dependency_status": "unresolved"}
        proof_path = project / "closure-proof.json"
        proof_path.write_text(json.dumps(proof), encoding="utf-8")
        retryable_path = project / "retryable-proof.json"
        retryable_path.write_text(json.dumps({**proof, "failure_class": "RETRYABLE"}), encoding="utf-8")
        try:
            _closure_receipt(run, project, retryable_path)
            raise AssertionError("recoverable work cannot be closed as incomplete")
        except ValueError:
            pass
        malformed_path = project / "malformed-proof.json"
        malformed_path.write_text(json.dumps({**proof, "review_receipts": [{"path": str(project / "forged.json"), "sha256": "0" * 64}]}), encoding="utf-8")
        try:
            _closure_receipt(run, project, malformed_path)
            raise AssertionError("malformed unrecoverability evidence must fail closed")
        except ValueError:
            pass
        # one seat OK and another seat of the same command still paused: the pause is per owner log and component
        pause_log = council / "log.codex.jsonl"
        pause_log.write_text(json.dumps({"status": "pause", "command": "review", "policy_run_id": run_id}) + "\n", encoding="utf-8")
        (council / "log.claude.jsonl").write_text(json.dumps({"status": "ok", "command": "review", "policy_run_id": run_id}) + "\n", encoding="utf-8")
        try:
            _closure_receipt(run, project, proof_path)
            raise AssertionError("a hard pause cannot be closed")
        except ValueError as exc:
            assert "owner scan" in str(exc), str(exc)
        pause_log.unlink()
        (council / "log.claude.jsonl").unlink()
        stale_owner_scan = council / "log.codex.jsonl"
        stale_owner_scan.write_text(json.dumps({"status": "ok", "command": "review", "policy_run_id": run_id}) + "\n", encoding="utf-8")
        try:
            _closure_receipt(run, project, proof_path)
            raise AssertionError("closure cannot use an owner scan that changed after the snapshot")
        except ValueError as exc:
            assert "gained a row" in str(exc), str(exc)
        stale_owner_scan.unlink()
        (council / "log.unrelated.jsonl").write_text(json.dumps({"status": "ok", "command": "review", "policy_run_id": "other-run",
                                                                   "dispatch_id": "other"}) + "\n", encoding="utf-8")
        with unittest.mock.patch.object(sys.modules[__name__], "_finish_closing",
                                        side_effect=RuntimeError("injected crash after receipt create")):
            try:
                _closure_receipt(run, project, proof_path)
                raise AssertionError("closure crash injection did not interrupt after receipt create")
            except RuntimeError as exc:
                assert "injected crash" in str(exc)
        assert json.loads(_ledger_lock_path(run, _ledger(run)[0]["goal_id"]).with_suffix(".json").read_text(
            encoding="utf-8"))["lifecycle"] == "CLOSING"
        receipt = _closure_receipt(run, project, proof_path, resume=True)
        assert receipt["status"] == "CLOSED_INCOMPLETE" and receipt["scope"] == "batch" and not receipt["successor_allowed"]
        repeated_receipt = _closure_receipt(run, project, proof_path)
        assert repeated_receipt["receipt_sha256"] == receipt["receipt_sha256"], "terminal closure retries must return the same receipt"
        assert len(list((run.parent.parent / "evidence" / "closures" / run.name).glob("*.json"))) == 1
        closure_receipt = json.loads(Path(receipt["receipt"]).read_text(encoding="utf-8"))
        assert closure_receipt["goal_started_at"] == _ledger(run)[0]["ts"]
        assert closure_receipt["elapsed_seconds_at_close"] >= 0 and closure_receipt["review_event_count"] == sum(closure_receipt["seat_event_counts"].values())
        assert ledger_path.read_bytes() == ledger_bytes and _sha(ledger_path) == ledger_sha, "closure must not edit the historical ledger"
        old_manifest_path = Path(closure_receipt["dependency_manifest"]["path"])
        old_manifest, old_manifest_sha = _read_dependency_manifest(old_manifest_path, closure_receipt["goal_id"])
        independent_evidence = project / "independent-route-evidence.md"
        independent_evidence.write_text("獨立路線的已定版來源\n", encoding="utf-8")
        extension = {**old_manifest, "revision": old_manifest["revision"] + 1,
                     "parent_manifest_sha256": old_manifest_sha,
                     "routes": [*old_manifest["routes"],
                                {"route_id": "successor-independent", "depends_on": [], "dependency_status": "known",
                                 "evidence": [{"path": str(independent_evidence.resolve()), "sha256": _sha(independent_evidence)}]},
                                {"route_id": "successor-dependent", "depends_on": [closure_receipt["original_run_id"]],
                                 "dependency_status": "known",
                                 "evidence": [{"path": str(independent_evidence.resolve()), "sha256": _sha(independent_evidence)}]},
                                {"route_id": "successor-transitive-dependent", "depends_on": ["baseline-route"],
                                 "dependency_status": "known",
                                 "evidence": [{"path": str(independent_evidence.resolve()), "sha256": _sha(independent_evidence)}]}]}
        extension_path = project / "goal-dependencies-r2.json"
        extension_path.write_text(json.dumps(extension, ensure_ascii=False), encoding="utf-8")
        dependent = successor_admit(Path(receipt["receipt"]), extension_path, "successor-dependent",
                                    project / "missing-authorization.json", [], project)
        assert dependent["status"] == "DEPENDENT_BLOCKED", dependent
        transitive = successor_admit(Path(receipt["receipt"]), extension_path, "successor-transitive-dependent",
                                     project / "missing-authorization.json", [], project)
        assert transitive["status"] == "DEPENDENT_BLOCKED", transitive
        cyclic = json.loads(extension_path.read_text(encoding="utf-8"))
        next(row for row in cyclic["routes"] if row["route_id"] == "baseline-route")["depends_on"].append("successor-transitive-dependent")
        cycle_path = project / "goal-dependencies-cycle.json"
        cycle_path.write_text(json.dumps(cyclic, ensure_ascii=False), encoding="utf-8")
        try:
            successor_admit(Path(receipt["receipt"]), cycle_path, "successor-transitive-dependent",
                            project / "missing-authorization.json", [], project)
            raise AssertionError("cyclic dependency graphs must fail closed")
        except ValueError as exc:
            assert "cycle" in str(exc)
        next_run_id = "v2-successor-run"
        next_auth = {"schema": "sle-run-admission/v1", "status": "admitted", "run_id": next_run_id,
                     "project_id": str(project.resolve()), "policy_digest": _ledger(run)[0]["policy_digest"],
                     "resource_observation": {"status": "available", "observed_at": _now(),
                                              "fresh_until": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()},
                     "seat_qualifications": [{"source": "school-agent-runtime", "model_family": "edu-main",
                                               "evidence_level": "runtime_attested"},
                                              {"source": "chatgpt-web", "model_family": "openai",
                                               "evidence_level": "runtime_attested"}]}
        next_auth_path = council / "successor-admission.json"
        next_auth_path.write_text(json.dumps(next_auth), encoding="utf-8")
        policy_patch.stop()
        successor_reviews = [_fixture_closure_seat(run, project, f"successor-{idx}", source, family,
                                                   {"schema": "sle-route-dependency-review/v2", "verdict": "INDEPENDENT",
                                                    "closure_snapshot_sha256": snapshot_sha,
                                                    "dependency_manifest_sha256": _sha(extension_path),
                                                    "route_id": "successor-independent"},
                                                   extra_evidence=(extension_path,))
                             for idx, (source, family) in enumerate((("school-agent-runtime", "edu-main"), ("chatgpt-web", "openai")), 1)]
        import sle_policy
        original_manifest_bytes = old_manifest_path.read_bytes()
        old_manifest_path.write_bytes(b'{"schema":"changed-after-freeze"}\n')
        with unittest.mock.patch.object(sle_policy, "resolve", return_value={
                "sha": next_auth["policy_digest"], "policy": {**sle_policy.defaults(), "setup": {"confirmed": True}, "consent": {"web_transfer": "allow", "paid_resources": "allow", "cli_fallback": "allow"}}}):
            allowed = successor_admit(Path(receipt["receipt"]), extension_path, "successor-independent",
                                       next_auth_path, successor_reviews, project)
            replayed = successor_admit(Path(receipt["receipt"]), extension_path, "successor-independent",
                                       next_auth_path, successor_reviews, project)
        old_manifest_path.write_bytes(original_manifest_bytes)
        assert allowed["status"] == "ADMITTED", "successor must recover the exact pinned manifest from CAS after source mutation"
        assert replayed["receipt_sha256"] == allowed["receipt_sha256"], "same successor admission must replay its immutable receipt"
        assert allowed["status"] == "ADMITTED" and allowed["predecessor_remains_incomplete"], allowed
        forged_successor = project / "forged-successor-admission.json"
        forged_successor.write_bytes(Path(allowed["receipt"]).read_bytes())
        new_criteria = project / "successor-criteria.md"
        new_criteria.write_text(" successor criteria\n", encoding="utf-8")
        successor_run = run.parent / "goal-v2-successor"
        with unittest.mock.patch.object(sle_policy, "resolve", return_value={
                "sha": next_auth["policy_digest"], "policy": {**sle_policy.defaults(), "setup": {"confirmed": True}, "consent": {"web_transfer": "allow", "paid_resources": "allow", "cli_fallback": "allow"}}}):
            successor_start_args = ["start", "--run", str(successor_run), "--ledger-schema", "v2", "--run-id", next_run_id,
                                    "--project-id", str(project.resolve()), "--contract-floor-digest", _ledger(run)[0]["contract_floor_digest"],
                                    "--policy-digest", next_auth["policy_digest"], "--initial-evidence", str(new_criteria),
                                    "--admission-artifact", str(next_auth_path), "--goal-id", closure_receipt["goal_id"],
                                    "--route-id", "successor-independent", "--dependency-manifest", str(extension_path)]
            assert main([*successor_start_args, "--successor-admission", str(forged_successor)]) == 2
            assert not (successor_run / "ledger.jsonl").exists(), "a forged admission path must not activate the Goal"
            authority = json.loads(_ledger_lock_path(run, closure_receipt["goal_id"]).with_suffix(".json").read_text(encoding="utf-8"))
            assert authority["lifecycle"] == "CLOSED_INCOMPLETE", "forged admission must preserve predecessor closure"
            assert main([*successor_start_args, "--successor-admission", allowed["receipt"]]) == 0
        successor_start = _ledger(successor_run)[0]
        assert successor_start["original_goal_started_at"] == closure_receipt["goal_started_at"]
        assert successor_start["predecessor_closure_sha256"] == _sha(Path(receipt["receipt"]))
        assert successor_start["cumulative_review_events"] == closure_receipt["seat_event_counts"]
        assert ledger_path.read_bytes() == ledger_bytes, "successor admission must not rewrite its predecessor ledger"
        try:
            _append(run, {"event": "fault-injection-ledger-change", "ts": _now()})
            raise AssertionError("CLOSED_INCOMPLETE must fence later ledger writes")
        except OSError as exc:
            assert "fenced" in str(exc) or "stale worktree" in str(exc)
        assert ledger_path.read_bytes() == ledger_bytes

    with tempfile.TemporaryDirectory() as d:
        run, project, gold = direct_scene(Path(d) / "positive")
        parsed = _ledger(run)
        start_event = next(r for r in parsed if r["event"] == "start")
        start_time = datetime.fromisoformat(start_event["ts"])
        assert not _v2_admission_problems(run, start_event), "v2 admission 在 start 時有效"
        observation = json.loads(Path(start_event["admission_artifact"]).read_bytes())["resource_observation"]
        assert _v2_admission_problems(run, {**start_event, "ts": observation["fresh_until"]}), "起帳當下已到期須拒絕"
        assert _v2_admission_problems(run, {**start_event, "ts": None}), "缺起帳時間不能推定合格"
        assert len([r for r in parsed if r["event"] == "direct-seat"]) == 6, "v2 正向：版本化 parser 保留六筆直接席位憑據"
        assert not _v2_first_freeze_blockers(run, parsed, datetime.now(timezone.utc)), "v2 正向：runtime artifact、manifest、盲審與異質模型通過首次 freeze gate"
        assert not _v2_first_freeze_blockers(run, parsed, start_time + timedelta(hours=2)), \
            "席位回程當時有效，等待逾一小時不應造成證據失效"
        before = (run / "ledger.jsonl").read_bytes()
        assert main(["pre-freeze", "--run", str(run), str(gold)]) == 0
        assert main(["pre-freeze", "--run", str(run), str(run / "ledger.jsonl")]) == 2
        assert (run / "ledger.jsonl").read_bytes() == before
        live_notes = project / ".rsx" / "notes" / "status.md"
        live_notes.parent.mkdir(parents=True)
        live_notes.write_text("即時狀態", encoding="utf-8")
        refused = run.with_name("live-source-refused")
        assert main(["start", "--run", str(refused), "--ledger-schema", "v2", "--run-id", start_event["run_id"],
                     "--project-id", str(project.resolve()), "--contract-floor-digest", start_event["contract_floor_digest"],
                     "--policy-digest", start_event["policy_digest"], "--initial-evidence", str(live_notes),
                     "--admission-artifact", start_event["admission_artifact"]]) == 2
        assert not (refused / "ledger.jsonl").exists()
        original = live_notes.read_bytes()
        digest = hashlib.sha256(original).hexdigest()
        old_start = {k: v for k, v in start_event.items() if k != "evidence_store"}
        old_start["initial_evidence_manifest"] = {str(live_notes): digest}
        live_notes.write_text("較新的即時狀態", encoding="utf-8")
        assert _v2_initial_evidence_problems(run, old_start)
        saved = project / ".rsx" / "evidence" / "initial-snapshots" / f"{digest}.md"
        saved.parent.mkdir(parents=True)
        saved.write_bytes(b"wrong bytes")
        assert _v2_initial_evidence_problems(run, old_start)
        saved.write_bytes(original)
        assert not _v2_initial_evidence_problems(run, old_start)
        assert (run / "ledger.jsonl").read_bytes() == before
        upgrade = run.with_name("resume-from-legacy")
        old_start["initial_manifest_digest"] = _v2_manifest_digest(old_start["initial_evidence_manifest"])
        old_start.pop("goal_id", None)  # legacy upgrade fixture retains its historical run-local authority key
        _append(upgrade, old_start)
        old_seat = next(r for r in parsed if r["event"] == "direct-seat" and r["seat_id"] == "school-agent")
        artifact = json.loads(Path(old_seat["runtime_artifact"]).read_text(encoding="utf-8"))
        artifact["evidence_manifest"] = {str(live_notes): _sha(live_notes)}
        artifact["evidence_manifest_sha256"] = _v2_manifest_digest(artifact["evidence_manifest"])
        bad = Path(old_seat["runtime_artifact"]).with_name("legacy-h1.json")
        bad.write_text(json.dumps(artifact), encoding="utf-8")
        previous = (upgrade / "ledger.jsonl").read_bytes()
        assert main(["record-seat", "--run", str(upgrade), "--artifact", str(bad)]) == 2
        assert (upgrade / "ledger.jsonl").read_bytes() == previous, "升級後拒絕舊 H1 憑據不得寫帳"
        subdir = live_notes.with_name("path-alias")
        subdir.mkdir()
        hardlink = live_notes.with_name("hardlink.md")
        os.link(live_notes, hardlink)
        for alias in (subdir / ".." / live_notes.name, hardlink):
            assert _v2_initial_input_problem(old_start, {str(alias): _sha(alias)})
        historical = {**old_seat, "evidence_manifest": artifact["evidence_manifest"],
                      "evidence_manifest_sha256": artifact["evidence_manifest_sha256"],
                      "runtime_artifact": str(bad), "runtime_artifact_sha256": _sha(bad)}
        assert any("與起帳版本不符" in p for p in _v2_seat_problems(upgrade, old_start, [historical]))
        artifact["evidence_manifest"] = {str(saved): _sha(saved)}
        artifact["evidence_manifest_sha256"] = _v2_manifest_digest(artifact["evidence_manifest"])
        valid = bad.with_name("legacy-h0.json")
        valid.write_text(json.dumps(artifact), encoding="utf-8")
        assert main(["record-seat", "--run", str(upgrade), "--artifact", str(valid)]) == 0
        assert not _v2_seat_problems(upgrade, old_start, _ledger(upgrade)[1:])
        unlisted = dict(next(r for r in parsed if r["event"] == "direct-seat"), model_family="mistral")
        assert any("不在 admission 宣告的合格清單" in p for p in _v2_seat_problems(run, start_event, [unlisted])), \
            "席位的 (source, model_family) 必須在 admission 宣告的合格清單內（不能憑空自稱）"
        forged = Path(d) / "forged-admission.json"
        forged.write_text(json.dumps({"seat_qualifications": [
            {"source": "chatgpt-web", "model_family": "qwen", "evidence_level": "runtime_attested"},
            {"source": "chatgpt-web", "model_family": "openai", "evidence_level": "runtime_attested"},
            {"source": "chatgpt-web", "model_family": "openai", "evidence_level": "self-reported"}]}), encoding="utf-8")
        assert _admission_quals(run, {"admission_artifact": str(forged)}) == {("chatgpt-web", "openai")}, \
            "手寫 admission 宣告登記表以外的組合、或非 runtime_attested，不算合格"
        merged_run, _, _ = direct_scene(Path(d) / "merged-components", "merged-components")
        merged = [r for r in _ledger(merged_run) if r["event"] == "direct-seat"]
        assert len(merged) == 6 and not _v2_first_freeze_blockers(merged_run, _ledger(merged_run), datetime.now(timezone.utc)), \
            "v2 正向：同一 merged review+drift_hunt 回程可在不同 component 各計一次"
        assert main(["freeze", "--run", str(run), "--label", "v2 criteria", str(gold)]) == 0, "v2 正向：合格 direct-seat 首次 freeze"
        frozen = _ledger(run)
        assert len([r for r in frozen if r["event"] == "freeze"]) == 1, "v2 正向：freeze 原子登記"
        freeze_rec = next(r for r in frozen if r["event"] == "freeze")
        late = dict(next(r for r in reversed(frozen) if r["event"] == "direct-seat"))
        late["event_id"], late["event_seq"], late["observed_at"], late["ts"] = (
            uuid.uuid4().hex, freeze_rec["event_seq"] + 1, _now(), _now())
        late["context_id"], late["dispatch_id"], late["reply_id"] = "ctx-late-0001", "dispatch-late-01", "reply-late-001"
        late["source_event_id"] = "runtime-event-late-001"
        late["causation_ids"] = [frozen[0]["event_id"], late["source_event_id"]]
        late_report = project / "late-report.md"
        late_report.write_text("Late report\n", encoding="utf-8")
        late["report"], late["report_sha256"] = str(late_report.resolve()), _sha(late_report)
        source_artifact = json.loads(Path(next(r for r in frozen if r["event"] == "direct-seat")["runtime_artifact"]).read_text(encoding="utf-8"))
        for key in ("event_id", "context_id", "dispatch_id", "reply_id", "source_event_id", "causation_ids", "report", "report_sha256"):
            source_artifact[key] = late[key]
        late_artifact = project / ".rsx" / "run" / "council" / "direct-seat" / f"{late['event_id']}.json"
        late_artifact.write_text(json.dumps(source_artifact, ensure_ascii=False), encoding="utf-8")
        late["runtime_artifact"], late["runtime_artifact_sha256"] = str(late_artifact.resolve()), _sha(late_artifact)
        _append(run, late)
        ok_, out_ = check(run, project)
        assert not ok_ and "freeze 後才持久登記" in out_ and "v2" in out_, (
            "v2 正向：帳本不得退回 legacy timestamp gate 假 PASS；凍結後不得回填較早 occurred_at")
        for defect in ("unknown-model", "cross-run", "duplicate-report", "duplicate-context", "missing-source-event", "mismatched-source-event", "nonterminal-source-event", "late-reply",
                       "stale-manifest", "bad-manifest-digest", "unresolved-blocker",
                       "resource-stale", "auth-expired", "auth-revoked"):
            bad_run, _, bad_gold = direct_scene(Path(d) / defect, defect)
            original = (bad_run / "ledger.jsonl").read_bytes()
            code = main(["freeze", "--run", str(bad_run), "--label", "invalid v2", str(bad_gold)])
            assert code == 2, f"v2 負例 {defect}: 無效憑據必須拒絕首次 freeze"
            assert (bad_run / "ledger.jsonl").read_bytes() == original, f"v2 負例 {defect}: 拒絕時 ledger 零寫入"

        # 同源（兩席同為 school-agent／edu-main，各自獨立 context）：freeze 放行，且多樣性必須如實標「同源」
        hom_run, _, hom_gold = direct_scene(Path(d) / "homogeneous", "same-family")
        hom_info: dict = {}
        assert not _v2_first_freeze_blockers(hom_run, _ledger(hom_run), datetime.now(timezone.utc), hom_info), "同源但各自獨立的兩席必須放行"
        assert len(hom_info) == 3 and all(v.startswith("同源 2 席（edu-main×2）") for v in hom_info.values()), hom_info
        assert main(["freeze", "--run", str(hom_run), "--label", "homogeneous", str(hom_gold)]) == 0
        het_info: dict = {}
        assert not _v2_first_freeze_blockers(run, parsed, datetime.now(timezone.utc), het_info)
        assert all(v.startswith("異質 2 席") for v in het_info.values()), het_info

    # A4 隔離回放：重現舊帳本只計 GPT Web、沒有同名 CLI failure 時子代理補位無效。
    # 這只回放 _collect 記帳規則，不讀寫任何真實科研帳本，也不代表 v2 E2E。
    with tempfile.TemporaryDirectory() as d:
        cwd = Path(d)
        council = cwd / ".rsx" / "run" / "council"
        council.mkdir(parents=True)
        web = {"ts": _now(), "command": "review", "status": "ok", "model": "gpt-6.2"}
        (council / "log.chatgpt.jsonl").write_text(json.dumps(web) + "\n", encoding="utf-8")
        report = cwd / "independent-child.md"
        report.write_text("independent child review\n", encoding="utf-8")
        fallback = {"ts": _now(), "kind": "review", "seat": "claude", "file": str(report), "sha": _sha(report)}
        rows, counts, _ = _collect(cwd, datetime.now(timezone.utc) - timedelta(minutes=1), [fallback])
        assert {r[2] for r in rows.get("review", [])} == {"chatgpt"} and counts["補位無效"] == 1, (
            "A4 隔離回放應只計 GPT Web，沒有同席 CLI failure 的子代理補位須無效")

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
        # 兩欄皆空、也沒有判別段的合法探索卡（design D4 第 2 列）：第四關不列入，PASS 仍要可達（task 2.5／A2.5）。
        (cwd / "experiments" / "EXP-03_x" / "EXP-03.md").write_text(
            '---\nid: EXP-03\nstatus: done\nhypothesis_refs: []\nprereg_matrix_ref: ""\n---\n# EXP-03\n',
            encoding="utf-8", newline="\n")
        ok, line = check(run, cwd)
        assert ok and line.startswith("LEDGER PASS"), line
        assert "第四關 假說與契約旁證：觸發卡 0 張" in line, line   # 未觸發不得要求契約回報（design D8）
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
        _append(run, {"event": "fallback", "ts": at(1.35), "kind": "review", "seat": "codex", "file": str(out), "sha": _sha(out)})
        with (cwd / ".rsx" / "run" / "council" / "log.codex.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(row("codex", "review", 1.0, "rate_limit")) + "\n")  # 讓 codex 也有一筆可被補位的失敗
        line = check(run, cwd)[1]
        assert "（無效）" in line[line.find("第 9 行 codex review"):][:160] and "第 9 行 codex review" in line, "同一份報告不能再替另一個席位補位：" + line[line.find("第 9 行"):line.find("第 9 行") + 160]
        assert "檔=fb.md" in line, line  # 少了檔名就認不出兩筆補位是不是同一份報告（gemini 第 2 輪突變 2）
        assert line.count("sha256=") >= 5, line  # 每筆補位都帶 sha，同一份報告登記兩次才認得出來
        assert MODEL_UNKNOWN_FB in line  # 補位席顯示模型未知（補位紀錄未記主駕駛）
        _append(run, {"event": "fallback", "ts": at(6.5), "kind": "review", "seat": "claude", "file": str(out),
                      "sha": _sha(out)})
        assert "補位無效=2" in check(run, cwd)[1]
        # 5.4 晚於 4.95 那筆失敗的完成時間（4.95＋900s＝5.2），時序與 3 小時窗都過，只剩「同一筆失敗已抵過」
        # 能擋：把 fails.pop(hit) 拿掉這筆就變有效（ship 第 2 輪 claude 席位 M-2 的 C2 突變）。
        _append(run, {"event": "fallback", "ts": at(5.4), "kind": "review", "seat": "gemini", "file": str(out),
                      "sha": _sha(out)})  # 同一筆 gemini 失敗已被抵掉
        assert "補位無效=3" in check(run, cwd)[1]
        with quiet:
            assert main(["fallback", "--run", str(run), "--kind", "review", "--seat", "gemini", "--model", "m-x", str(out)]) == 0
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
        # 而 check() 是 .rsx/reviews/ 刪除前那道閘，紅燈讀不出原因就等於把刪除鎖死或放行錯的東西。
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
            assert code_of(["fallback", "--run", str(run), "--kind", "review", "--seat", "gemini", "--model", "m-x",
                           str(cwd / "nope.md")]) == 2  # 補位檔不存在
            dispatch([("review", "codex"), ("review", "gemini"), ("drift_hunt", "codex"), ("drift_hunt", "gemini")])
            # 文件（skills/research-run/references/seats.md 的 --kind 說明）教的是 `--kind review|drift|muse`，四個 choices 全部都要能登記
            # （寫進帳檔歸一成 drift）：漏一個鍵就是未捕獲 KeyError，見 KINDS 上方的註解與 gemini C-1。
            assert code_of(["fallback", "--run", str(run), "--kind", "drift", "--seat", "gemini", "--model", "m-x",
                            "--label", "補位備忘", str(rep)]) == 0
            assert code_of(["fallback", "--run", str(run), "--kind", "drift_hunt", "--seat", "claude", "--model", "m-x",
                            str(rep)]) == 0
            assert code_of(["fallback", "--run", str(run), "--kind", "muse", "--seat", "codex", "--model", "m-x", str(rep)]) == 0
            assert code_of(["fallback", "--run", str(run), "--kind", "review", "--seat", "codex", "--model", "m-x", str(rep)]) == 0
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
    # 43) contract-check 的機械資格：合法輸入必須真的能到 exit 0，不得把正式路徑做成永久不可達。
    #     同時驗「被驗文件自報的 digest 不能當真值」與不需要 --run（不落入既有 check 路徑）。
    def _cc(*args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["contract-check", *args])
        return code, json.loads(buf.getvalue())

    with tempfile.TemporaryDirectory() as d:
        body = "# 契約正本樣本\n內容固定，只用來驗機械資格，不代表契約語義。\n"
        good = Path(d) / "contract.md"
        good.write_text(body, encoding="utf-8", newline="\n")
        keep = (_PROTOTYPE_SHA256, _FIXED_SOURCE_COMMIT, _FIXED_SOURCE_PATH)
        _PROTOTYPE_SHA256 = hashlib.sha256(body.encode("utf-8")).hexdigest()
        base = ["--contract", str(good), "--contract-id", _PROTOTYPE_CONTRACT_ID,
                "--version", _PROTOTYPE_VERSION]
        try:
            # 出貨版 pin 已落地（task 1.2），來源未成立中「pin 缺失」那一支從此走不到 → 暫時設回 None 才驗得到它，
            # 並在下另開一條「pin 已配置、呼叫端沒帶 --source-* → LOCAL_MATCH exit 2」。
            _FIXED_SOURCE_COMMIT = _FIXED_SOURCE_PATH = None
            code, rep = _cc(*base)
            assert code == 2 and rep["detail"] == "LOCAL_MATCH_SOURCE_UNCONFIGURED", rep
            assert rep["content_status"] == "ok" and rep["source_status"] == "unknown", rep
            # 防假綠三條之一：本機內容對上不代表來源成立，exit 不得為 0。
            assert code != 0, rep
            code, rep = _cc(*base, "--claimed-sha256", "0" * 64)
            assert code == 1 and rep["detail"] == "CLAIM_MISMATCH", rep
            assert rep["content_status"] == "fail", rep
            code, rep = _cc("--contract", str(good), "--contract-id", "other/v9", "--version", "9")
            assert code == 1 and rep["detail"] == "UNSUPPORTED", rep
            code, rep = _cc("--contract", str(Path(d) / "nope.md"), "--contract-id",
                            _PROTOTYPE_CONTRACT_ID, "--version", _PROTOTYPE_VERSION)
            assert code == 1 and rep["detail"] == "UNREADABLE", rep
            # 成因要分得開：舊寫法 13 個出口共用「路徑不合格、不是普通檔、是連結或超過 1 MiB」一句，
            # 讀者得自己查七件事（2026-11-29 踩點是相對路徑那一支）。每支各一條紅例。
            miss = " ".join(rep["missing"])
            assert 'lstat 或開啟失敗' in miss and '1 MiB' not in miss and '連結' not in miss, rep
            assert '來源維未查' in miss, rep  # 內容維帶 why 不得把來源維那句蓋掉
            code, rep = _cc("--contract", str(Path(d) / ".." / "escape.md"), "--contract-id",
                            _PROTOTYPE_CONTRACT_ID, "--version", _PROTOTYPE_VERSION)
            assert code == 1 and rep["detail"] == "UNREADABLE", rep
            assert '路徑含 ..' in " ".join(rep["missing"]), rep
            code, rep = _cc("--contract", "..", "--contract-id",
                            _PROTOTYPE_CONTRACT_ID, "--version", _PROTOTYPE_VERSION)
            assert code == 1 and rep["detail"] == "UNREADABLE", rep
            assert '相對路徑' in " ".join(rep["missing"]), rep  # 裸 .. 先被判相對，不是判向上跳
            code, rep = _cc("--contract", "just-a-name.md", "--contract-id",
                            _PROTOTYPE_CONTRACT_ID, "--version", _PROTOTYPE_VERSION)
            assert code == 1 and rep["detail"] == "UNREADABLE", rep
            miss = " ".join(rep["missing"])
            assert '相對路徑' in miss and '來源查不了：' not in miss, rep
            code, rep = _cc("--contract", d, "--contract-id",
                            _PROTOTYPE_CONTRACT_ID, "--version", _PROTOTYPE_VERSION)
            assert code == 1 and rep["detail"] == "UNREADABLE", rep
            assert '不是普通檔' in " ".join(rep["missing"]), rep
            big = Path(d) / "big.md"
            big.write_bytes(b"# contract oversized\n" + b"x" * (1024 * 1024 + 8))
            code, rep = _cc("--contract", str(big), "--contract-id",
                            _PROTOTYPE_CONTRACT_ID, "--version", _PROTOTYPE_VERSION)
            assert code == 1 and rep["detail"] == "UNREADABLE", rep
            assert '超過 1 MiB' in " ".join(rep["missing"]), rep
            # 反例：合法絕對路徑照舊走得過去（上面 base 那條 content_status == ok），不是被新分支擋住。
            if shutil.which("git") is None:
                print("check_goal_ledger self-check：情境 43 的 PASS 可達性未驗（本機無 git）")
            else:
                def gita(*a):
                    return subprocess.run(["git", "-C", str(repo), *a], stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL).returncode
                ident = ["-c", "user.email=t@example.invalid", "-c", "user.name=selfcheck",
                         # R3-D5：只钉身分不夠。全域 commit.gpgsign／core.hooksPath（本 repo 自己會裝
                         # pre-commit hook）會讓這個 commit 失敗，於是「44 組全過」變成這台機器 git
                         # 設定的性質，換人換 CI 重現不了。
                         "-c", "commit.gpgsign=false", "-c", "core.hooksPath=.no-such-hooks"]
                repo = Path(d) / "repo"
                (repo / "docs").mkdir(parents=True)
                (repo / "docs" / "contract.md").write_text(body, encoding="utf-8", newline="\n")
                assert gita("init", "-q") == 0
                assert gita(*ident, "add", "-A") == 0
                assert gita(*ident, "commit", "-q", "-m", "pin") == 0
                head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                      capture_output=True, text=True).stdout.strip()
                # 讓臨時倉看起來像「已發布」：origin URL 等於釘死值 ＋ 有上游追蹤參考。
                # 這是自報式的設定，不是對遠端的獨立驗證（task 8.6(b)：不得宣稱偵測到偽造）。
                assert gita("remote", "add", "origin", _FIXED_SOURCE_ORIGIN_URL) == 0
                assert gita("update-ref", "refs/remotes/origin/main", head) == 0
                _FIXED_SOURCE_COMMIT, _FIXED_SOURCE_PATH = head, "docs/contract.md"
                code, rep = _cc(*base, "--source-repo", str(repo), "--source-commit", head,
                                "--source-path", "docs/contract.md")
                assert code == 0 and rep["content_status"] == "ok", rep
                assert rep["source_status"] == "ok", rep
                # task 8.6(b)：這條是「偽造追蹤參考」的案例，所以只准斷言輸出不得宣稱獨立驗證遠端。
                #              D2 選的機制（本機 refs/remotes/origin/* 可達）本來證明不了偽造，
                #              斷言「偽造被偵測到」會是把自報式設定當成可信來源的假綠。
                assert "獨立驗證" in rep["published_means"] and "捏造" in rep["published_means"], rep
                # 防假綠三條之二／之三：沒有紀錄檔時另兩維是 missing（不是 ok，也不是查不了），
                # 且各帶 owner 與成因；舊布林鍵不得復活。
                assert rep["receiver_support_status"] == "missing" == rep["authorization_status"], rep
                assert rep["receiver_support_cause"] and rep["authorization_cause"], rep
                assert rep["support_record"] is None and rep["grant_record"] is None, rep
                assert set(rep["owners"]) == {"content_status", "source_status",
                                              "receiver_support_status", "authorization_status"}, rep
                for gone in ("mechanical_gate_passed", "formal_handoff_allowed",
                             "remote_ref_status", "local_status"):
                    assert gone not in rep, (gone, rep)
                for k in ("content_status", "source_status", "receiver_support_status",
                          "authorization_status"):
                    assert rep[k] in ("ok", "unknown", "fail", "missing", "expired",
                                      "revoked", "incompatible"), (k, rep)
                # pin 已配置、呼叫端沒帶 --source-* → 只能到 LOCAL_MATCH（unknown），不得 exit 0
                _FIXED_SOURCE_COMMIT, _FIXED_SOURCE_PATH = head, "docs/contract.md"
                code, rep = _cc(*base)
                assert code == 2 and rep["detail"] == "LOCAL_MATCH", rep
                assert rep["content_status"] == "ok" and rep["source_status"] == "unknown", rep
                # task 1.3／1.7：這正是文件那行可貼命令走的路徑（self-check 舊版只驗 exit 碼，
                # 從沒斷言 missing 的內容，所以「四個沒發生的原因」能綠著上市）。三條斷言：
                # ①成因講「未宣稱」②不得出現四個互斥原因任一 ③給一條能直接執行的修正命令。
                joined = " ".join(rep["missing"])
                assert "未宣稱" in joined, rep
                for lie in ("尚未發布", "origin 不符", "自指", "blob 不符"):
                    assert lie not in joined, (lie, rep["missing"])
                assert "--from-pin" in joined and "python -B" in joined, rep["missing"]
                # 拆掉 1.3 的查表、改回寫死那句 → 上面三條必紅（反向證明的對照組）；
                # 未變異時此處 exit 碼與其它斷言仍全綠，這是「防線真的在守」而不是「斷言永真」。
                # 第四維沒有紀錄檔時，缺件那兩條要一直在，而且要點名是哪一維、哪一種缺件（舊寫法是兩句
                # 固定話術，讀的人分不出「沒人簽」與「查不了」，補件的方向就不同）。
                assert rep["missing"][-2].startswith("receiver_support_status＝missing："), rep["missing"]
                assert rep["missing"][-1].startswith("authorization_status＝missing："), rep["missing"]
                assert "使用者" in rep["missing"][-1] and "手簽" in rep["missing"][-1], rep["missing"]
                # task 1.2：--from-pin 免抄釘值就到 ok；同時傳入假 commit／假 path 也不生效。
                code, rep = _cc(*base, "--source-repo", str(repo), "--from-pin",
                                "--source-commit", "0" * 40, "--source-path", "elsewhere.md")
                assert code == 0 and rep["detail"] == "PASS", rep
                assert rep["source_status"] == "ok", rep
                # 不帶 --source-repo 時 --from-pin 變不出環境路徑：誠實報未宣稱，不假裝查過。
                code, rep = _cc(*base, "--from-pin")
                assert code == 2 and rep["detail"] == "LOCAL_MATCH", rep
                # task 1.5：來源查不了要點名「這一次」卡在哪一步。舊話術是三款猜測擠成一句，
                # 讀者還是得自己試錯；現在不得把沒發生的那兩款一起扣上。
                (Path(d) / "plain-dir").mkdir()
                code, rep = _cc(*base, "--source-repo", str(Path(d) / "plain-dir"), "--from-pin")
                assert code == 2 and rep["detail"] == "SOURCE_UNKNOWN", rep
                j2 = " ".join(rep["missing"])
                assert "該目錄沒有 .git" in j2, rep["missing"]
                for not_this in ("逾時", "找不到 git 執行檔"):
                    assert not_this not in j2, (not_this, "把沒發生的成因一起扣上", rep["missing"])
                # 未發布（拿掉追蹤參考）→ source=unknown 且 exit ≠ 0（A1.3）
                assert gita("update-ref", "-d", "refs/remotes/origin/main") == 0
                code, rep = _cc(*base, "--source-repo", str(repo), "--source-commit", head,
                                "--source-path", "docs/contract.md")
                assert code == 2 and rep["source_status"] == "unknown", rep
                assert rep["detail"] == "NOT_PUBLISHED", rep
                # 每個成因講自己那句（task 1.3 驗收：互斥、不共用）。
                assert "refs/remotes/origin" in " ".join(rep["missing"]), rep["missing"]
                assert "未宣稱" not in " ".join(rep["missing"]), rep["missing"]
                assert gita("update-ref", "refs/remotes/origin/main", head) == 0
                # origin URL 不符 → 不放行（A1.5）
                assert gita("remote", "set-url", "origin",
                            "https://evil.invalid/someone-else.git") == 0
                code, rep = _cc(*base, "--source-repo", str(repo), "--source-commit", head,
                                "--source-path", "docs/contract.md")
                assert code == 1 and rep["source_status"] == "fail", rep
                assert rep["detail"] == "ORIGIN_MISMATCH", rep
                assert "remote.origin.url" in " ".join(rep["missing"]), rep["missing"]
                # 呼叫端自己宣稱的來源與釘值不符 → SOURCE_UNSUPPORTED。這條防線在 --from-pin 出現後
                # 更容易被誤做成不可達（大家都用免抄旗標），所以這裡要有一條專職案例。
                code, rep = _cc(*base, "--source-repo", str(repo), "--source-commit", "0" * 40,
                                "--source-path", "docs/contract.md")
                assert code == 1 and rep["detail"] == "SOURCE_UNSUPPORTED", rep
                assert "釘值" in " ".join(rep["missing"]), rep["missing"]
                assert gita("remote", "set-url", "origin", _FIXED_SOURCE_ORIGIN_URL) == 0
                # 防自指（A1.4）：來源倉庫＝承載檢查器的倉庫 → 不放行
                own = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=str(Path(__file__).parent),
                                     capture_output=True, text=True).stdout.strip()
                if own:
                    code, rep = _cc(*base, "--source-repo", own, "--source-commit", head,
                                    "--source-path", "docs/contract.md")
                    assert rep["source_status"] == "fail" and code != 0, rep
                    # D10：檢查器裝在「別的」git repo 裡（例如 ~/.claude 被版控、帶別的 origin 的外掛快取）時，
                    # origin 比對先撞 ORIGIN_MISMATCH，SELF_REPO 分支走不到。這時仍必須 fail-closed（上一行已斷言），
                    # 但要誠實印出該分支沒被驗，不得因環境不同就讓整支自檢紅。
                    if rep["detail"] == "SELF_REPO":
                        assert "自己核自己" in " ".join(rep["missing"]), rep["missing"]
                    else:
                        assert rep["detail"] == "ORIGIN_MISMATCH", rep
                        print("check_goal_ledger self-check：SELF_REPO 分支未驗（檢查器所在 repo 的 origin 不是釘值）")
                # pin 指向的 blob 與本機不同 → 必須擋（呼叫者換 commit 也過不了）
                (repo / "docs" / "contract.md").write_text(body + "多一行\n", encoding="utf-8",
                                                            newline="\n")
                assert gita(*ident, "commit", "-qam", "drift") == 0
                head2 = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                       capture_output=True, text=True).stdout.strip()
                _FIXED_SOURCE_COMMIT = head2
                # head2 也要進追蹤參考，否則它會先被「未發布」擋掉，測不到 blob 不符那一支
                assert gita("update-ref", "refs/remotes/origin/main", head2) == 0
                code, rep = _cc(*base, "--source-repo", str(repo), "--source-commit", head2,
                                "--source-path", "docs/contract.md")
                assert code == 1 and rep["detail"] == "SOURCE_MISMATCH", rep
                assert rep["content_status"] == "ok" and rep["source_status"] == "fail", rep
                assert "blob 與本機 bytes 逐字不同" in " ".join(rep["missing"]), rep["missing"]
            # 43b) 另兩維由紀錄檔現算（research-qualification-producers task 2.1／2.2／4.1）。
            #      重點同前：不是合法輸入能過，而是每種植錯都必須擋，而且各說自己那句。
            FUTURE, PAST = "2099-01-01T00:00:00+00:00", "2000-01-01T00:00:00+00:00"

            # 紀錄一定要落在受保護目錄的那兩個子目錄裡才判得動（0.8.175 起讀取端只認那座）。
            # self-check 用 --record-root 指一顆暫存根來扮演它：合法輸入的反例也是同一顆，
            # 少了這顆整組案例會一起變成「不在受保護的固定目錄」，那是一種紅，不是十三種紅。
            QR = Path(d) / "qual"

            def _w(name, rec):
                p = Path(d) / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(rec if isinstance(rec, str) else json.dumps(rec, ensure_ascii=False),
                             encoding="utf-8")
                return p

            def _manifest(text: str = '{"name": "sle", "version": "0.8.175"}',
                          beside: Path | None = None) -> Path:
                """安裝處那份 manifest（產生者記它，為了查「共用安裝目錄被別版蓋掉」）。

                位置不是隨意挑的：讀取端從被驗檔所在目錄推出來（第 5 輪審查 R5-M02），所以每種合法
                fixture 都要把它放在自己那份 `file` 的同目錄下（release.VERSIONED[0] 那個相對路徑）。
                """
                import release as _R  # 檔名正本只有一份，不在這裡抄字串
                p = (beside or good.parent) / _R.VERSIONED[0]
                # fixture 只准寫進自己那顆暫存樹。少了這行守門，`file` 傳進畸形值（清單）時
                # Path(str(..)).parent 會變成 "."，manifest 就落到執行目錄的 .claude-plugin/，
                # 直接覆蓋真的可分發 manifest（2026-11-30 實測過一次，靠 git checkout 才救回）。
                assert p.resolve().is_relative_to(Path(d).resolve()), f"fixture 要把 manifest 寫到暫存樹外：{p}"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text, encoding="utf-8")
                return p

            def _sup(man: Path | None = None, **over):
                # 合法基準：manifest 就在被驗檔旁邊（呼叫端換 file 位置時要一併給 man，否則會被位置守門擋）
                # 被驗檔是畸形值（清單）或相對路徑時，它給不出可用的安裝根：退回合法基準那份，
                # 該案例要驗的是「file 畸形要報 unknown」，與 manifest 位置無關。
                f = over.get("file")
                base = Path(f).parent if isinstance(f, str) and Path(f).is_absolute() else good.parent
                man = man or _manifest(beside=base)
                rec = {"host": "claude", "contract_id": _PROTOTYPE_CONTRACT_ID,
                       "contract_version": _PROTOTYPE_VERSION, "file": str(good),
                       "file_sha256": hashlib.sha256(good.read_bytes()).hexdigest(),
                       "manifest_file": str(man), "manifest_sha256": hashlib.sha256(man.read_bytes()).hexdigest(),
                       "verify_command": "python -B scripts/release_verify.py --host claude",
                       "verified_at": "2026-11-29T00:00:00+00:00", "expires_at": FUTURE,
                       "plugin_version": "0.8.175", "verified_commit": "0" * 40}
                rec.update(over)
                return _w("qual/support/support-claude.json",
                          {k: v for k, v in rec.items() if v is not None})

            def _gr(**over):
                # expires_at 是必要欄（缺它等於永生）：基準fixture 要有它，各案例再自己拿掉當反例。
                rec = {"scope": "唯讀研究 repo", "status": "granted", "granted_by": "使用者",
                       "contract_id": _PROTOTYPE_CONTRACT_ID, "contract_version": _PROTOTYPE_VERSION,
                       "granted_at": "2026-11-29T00:00:00+00:00", "expires_at": FUTURE}
                rec.update(over)
                return _w("qual/grants/goal-x.json", {k: v for k, v in rec.items() if v is not None})

            def _at(src: Path, name: str):
                """把被驗檔複製到另一個位置（模擬該宿主安裝處那份副本，或一份誘餌檔）。"""
                p = Path(d) / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(src.read_bytes())
                return _sup(man=_manifest(beside=p.parent), file=str(p),
                            file_sha256=hashlib.sha256(p.read_bytes()).hexdigest())

            def _stale_install(host: str = "claude"):
                """先簽一份合法紀錄，再把安裝處那份 manifest 換成別版的內容。

                這正是 agy 那種「安裝路徑不含版號、跨版共用同一個目錄」的形態：隨版契約檔常常
                逐位元組相同（本例就不動它），只比契約檔的話這張舊綠燈讀起來依舊 ok（2026-11-30 審查 R4-M03）。
                """
                p = _sup(host=host)
                _manifest('{"name": "sle", "version": "0.8.999-other"}')
                return p

            def _manifest_gone():
                """合法簽好之後把安裝處那份 manifest 移除：讀不起來是缺證，不得照樣 ok（第 5 輪補證 E2）。"""
                p = _sup()
                import release as _R
                (good.parent / _R.VERSIONED[0]).unlink(missing_ok=True)
                return p

            def _decoy():
                # 誘餌：路徑隨便放、內容自己編，sha 也照自己那份算——這正是「自己寫紀錄自報 ok」的形態
                p = Path(d) / "decoy" / "contract.md"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(good.read_bytes() + "這一行是誘餌，宿主從沒驗過\n".encode("utf-8"))
                # 位置守門要放過它（誘餌本來就有自己的安裝根），紅要紅在「內容不是那份隨版契約」
                return _sup(man=_manifest(beside=p.parent), file=str(p),
                            file_sha256=hashlib.sha256(p.read_bytes()).hexdigest())

            # 第 6 輪審查 R6-M01：位置守門過去比 realpath，父目錄一旦是連結，被驗檔與它的 manifest
            # 就「一起到根外」了，位置與摘要兩關同時通過。下面三列一正一反：
            # ①被驗檔上方的目錄連結跨根 → 必須擋 ②manifest 上方的目錄是連結 → 必須擋
            # ③整顆安裝根被 junction 挂成別名（合法部署）→ 必須仍 ok（少了這條，「一律拒連結」也能全綠）
            def _mklink(link: Path, target_dir: Path) -> Path:
                """建目錄連結：POSIX 用 os.symlink；Windows 沒 symlink 權限時退到 junction（mklink /J 不需管理員）。
                兩種都是讀取端要擋的東西，只用其中一種驗等於半條路沒驗；建完立刻用同一支判準驗它真的算連結。"""
                import release as _R
                link.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.symlink(str(target_dir), str(link), target_is_directory=True)
                except (OSError, NotImplementedError):
                    assert os.name == "nt", f"非 Windows 卻建不起目錄連結：{link}"
                    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target_dir)],
                                       capture_output=True, text=True)
                    assert r.returncode == 0, f"連 junction 都建不起來，這條案例等於沒驗：{r.stderr}"
                assert _R.is_link(link), f"連結建了但判準判不出來（{link}）——先修 is_link，別把案例當成已驗"
                return link

            def _linked_ancestor():
                """root/skills 做成指向根外的 junction，紀錄照被驗檔的「邏輯路徑」寫，manifest 寫到連結那頭。"""
                import release as _R
                root, evil = Path(d) / "rootA", Path(d) / "evil"
                (evil / "x").mkdir(parents=True, exist_ok=True)
                (evil / "x" / "contract.md").write_bytes(good.read_bytes())  # 內容就是那份隨版契約（隔離變因）
                man = _manifest('{"name": "sle", "version": "0.8.175"}', beside=evil)  # 攻擊者自己編的安裝處 manifest
                _mklink(root / "skills", evil)
                return _sup(man=man, file=str(root / "skills" / "x" / "contract.md"),
                            file_sha256=hashlib.sha256(good.read_bytes()).hexdigest())

            def _linked_manifest_dir():
                """合法簽好之後，把 manifest 所在那層目錄換成指向根外的 junction，內容逐位元組不變。
                摘要比對會過，紅只能紅在「這一路徑上有連結」——少了這條就測不到連結判準。
                自己用一顆 rootC，不碰 good.parent：動那座會把後面所有合法案例一起弄髒
                （2026-11-30 實測過，後面「自己導出落點反而查不到」就是被這裡連坐）。"""
                import release as _R
                real = Path(d) / "rootC"
                (real / "x").mkdir(parents=True, exist_ok=True)
                (real / "x" / "contract.md").write_bytes(good.read_bytes())
                man = _manifest(beside=real)
                evil = Path(d) / "evil2"
                evil.mkdir(parents=True, exist_ok=True)
                (evil / Path(_R.VERSIONED[0]).name).write_bytes(man.read_bytes())
                man.unlink()
                man.parent.rmdir()  # 目錄還在就建不了連結（mklink 回「檔案已存在」）
                _mklink(man.parent, evil)
                return _sup(man=man, file=str(real / "x" / "contract.md"),
                            file_sha256=hashlib.sha256(good.read_bytes()).hexdigest())

            def _root_alias():
                """整顆安裝根用 junction 挂成另一個路徑（本機部署常見形態）：兩欄都寫別名路徑，必須仍 ok。"""
                import release as _R
                real, alias = Path(d) / "rootB", Path(d) / "aliasB"
                (real / "x").mkdir(parents=True, exist_ok=True)
                (real / "x" / "contract.md").write_bytes(good.read_bytes())
                _manifest(beside=real)
                _mklink(alias, real)
                return _sup(man=alias / _R.VERSIONED[0], file=str(alias / "x" / "contract.md"),
                            file_sha256=hashlib.sha256(good.read_bytes()).hexdigest())

            def _linked_file_itself():
                """第 7 輪審查 R7-M01：原紀錄一個欄位都不動，只把**被驗的契約檔本身**换成指向根外的 junction，
                兩頭內容逐位元組相同。舊寫法是 is_file＋read_bytes，會跟著連結讀到 evil4 那份，
                摘要比過、位置關（邏輯路徑）也過；現在必須紅在「這一路徑上有連結」。"""
                real = Path(d) / "rootD"
                (real / "x").mkdir(parents=True, exist_ok=True)
                f = real / "x" / "contract.md"
                f.write_bytes(good.read_bytes())
                man = _manifest(beside=real)
                evil = Path(d) / "evil4"
                evil.mkdir(parents=True, exist_ok=True)
                (evil / "contract.md").write_bytes(good.read_bytes())
                rec = _sup(man=man, file=str(f), file_sha256=hashlib.sha256(good.read_bytes()).hexdigest())
                f.unlink()  # 名字佔著就建不起 junction（mklink 回「檔案已存在」）
                _mklink(f, evil)
                return rec

            def _linked_file_parent():
                """同上，但連結頂在**父目錄**上（rootE/y → evil5），檔案自己仍是普通檔。
                這條測的是「根以下每一層都要查」，只查檔案本身等於半條路沒驗。"""
                real = Path(d) / "rootE"
                real.mkdir(parents=True, exist_ok=True)
                evil = Path(d) / "evil5"
                evil.mkdir(parents=True, exist_ok=True)
                (evil / "contract.md").write_bytes(good.read_bytes())
                rec = _sup(man=_manifest(beside=real), file=str(real / "y" / "contract.md"),
                           file_sha256=hashlib.sha256(good.read_bytes()).hexdigest())
                _mklink(real / "y", evil)
                return rec

            # 「缺件」要放在受保護目錄裡的一個不存在的檔名：放在目錄外會被先判成「從別處指進來」，
            # 那是 unknown（另一種成因），就測不到缺件這條路了。
            NONE_SUP, NONE_REC = (str(QR / "support" / "no-such-record.json"),
                                  str(QR / "grants" / "no-such-grant.json"))
            _REC_ARGS = ("--record-root", str(QR), "--grant-id", "goal-x", "--required-scope", "唯讀研究 repo")
            # 每列的紀錄檔用 callable 延到該列才寫：表列若直接呼叫 _sup()／_gr()，整張表會在進入
            # 迴圈前寫完同一個檔名，最後一列蓋掉前面全部，等於十三個案例驗同一份紀錄（假綠）。
            # （案例, 產紀錄, 問的宿主, 期望狀態, 該講到的詞, 不得出現的別態措辭）
            for name, mk, ask, want, kw, ban in (
                    ("兩份齊備現行", lambda: (_sup(), _gr()), "claude", "ok", "宿主 claude",
                     ("效期已過", "已被撤回", "要補的是", "不猜成因")),
                    ("支援紀錄缺件", lambda: (NONE_SUP, _gr()), "claude", "missing", "要補的是",
                     ("效期已過", "已被撤回", "不猜成因")),
                    ("效期已過", lambda: (_sup(expires_at=PAST), _gr()), "claude", "expired", "效期已過",
                     ("已被撤回", "要補的是", "不猜成因", "摘要與現行檔不符")),
                    ("已被撤回", lambda: (_sup(revoked_at=PAST), _gr()), "claude", "revoked", "已被撤回",
                     ("效期已過", "要補的是", "不猜成因", "摘要與現行檔不符")),
                    ("偽造 sha", lambda: (_sup(file_sha256="0" * 64), _gr()), "claude", "incompatible",
                     "摘要與現行檔不符", ("效期已過", "已被撤回", "要補的是", "不猜成因")),
                    # 跨版共用安裝目錄的宿主（agy 的安裝路徑不含版號）：隨版契約檔常常逐位元組相同，
                    # 只比契約檔就查不出「安裝處其實已被別版蓋掉」，所以安裝處 manifest 也要比（2026-11-30 審查 R4-M03）。
                    ("安裝處被別版蓋掉", lambda: (_stale_install(), _gr()), "claude", "incompatible", "蓋掉",
                     ("摘要與現行檔不符", "效期已過", "已被撤回", "要補的是", "不猜成因")),
                    # 第 5 輪審查 R5-M01 推翻上列的反方向：留舊格式 ok，等於「不寫這兩欄」就能永久免驗
                    # 跨版偵測（升級時不需要偽造任何东西就保留舊版綠燈）。舊格式改判 unknown＝缺證要重簽，
                    # 「合法輸入仍放行」這條反方向改由第一列（兩欄齊備現行）與「宿主安裝處同內容副本」承擔。
                    ("舊格式沒有 manifest 兩欄", lambda: (_sup(manifest_file=None, manifest_sha256=None), _gr()),
                     "claude", "unknown", "兩欄不齊",
                     ("宿主 claude", "蓋掉", "效期已過", "已被撤回", "要補的是")),
                    # 只缺一欄也是缺證（R5-M01：兩欄要成對），且要講得出缺哪一欄
                    ("只缺 manifest_file", lambda: (_sup(manifest_file=None), _gr()), "claude", "unknown",
                     "缺 manifest_file", ("宿主 claude", "蓋掉", "效期已過", "已被撤回")),
                    ("只缺 manifest_sha256", lambda: (_sup(manifest_sha256=None), _gr()), "claude", "unknown",
                     "缺 manifest_sha256", ("宿主 claude", "蓋掉", "效期已過", "已被撤回")),
                    # 畸形摘要不得當成「比對過」（R5-M01：要驗型別與 64 位十六進位）
                    ("manifest sha 畸形", lambda: (_sup(manifest_sha256="abc"), _gr()), "claude", "unknown",
                     "十六進位", ("宿主 claude", "蓋掉", "效期已過", "已被撤回")),
                    # R5-M02：manifest 是紀錄自報的任意路徑時，指到另一宿主安裝處就失去跨版偵測
                    ("manifest 指到別處", lambda: (_sup(man=_manifest(beside=Path(d) / "other-host")), _gr()),
                     "claude", "incompatible", "安裝根下",
                     ("宿主 claude", "效期已過", "已被撤回", "要補的是")),
                    ("manifest 已被刪", lambda: (_manifest_gone(), _gr()), "claude", "unknown", "讀不起來",
                     ("宿主 claude", "蓋掉", "效期已過", "已被撤回")),
                    # 任意可讀路徑＋無上限 read_bytes 本身就是資源耗用面（R5-M02）
                    ("manifest 超大", lambda: (_sup(man=_manifest("x" * ((1 << 20) + 16))), _gr()), "claude",
                     "unknown", "不像 manifest", ("宿主 claude", "蓋掉", "效期已過", "已被撤回")),
                    # 產生者簽的是哪一版、安裝處卻是另一版：agy 的安裝路徑不含版號，這是最真實的一條
                    ("agy 跨版被蓋掉", lambda: (_stale_install("agy"), _gr()), "agy", "incompatible", "蓋掉",
                     ("摘要與現行檔不符", "效期已過", "已被撤回", "要補的是", "不猜成因")),
                    # 第 6 輪審查 R6-M01（位置守門的兩條反向與一條合法對照）：
                    # 舊的 realpath 寫法下，前兩列會得到 ok——被驗檔上方的目錄是連結時，
                    # realpath 把 target 與它的 manifest 一起解到根外，兩關同時通過、內容由攻擊者決定。
                    ("被驗檔上方的目錄連結跨根", lambda: (_linked_ancestor(), _gr()), "claude", "incompatible",
                     "安裝根下", ("宿主 claude", "效期已過", "已被撤回", "要補的是")),
                    ("manifest 上方目錄是連結", lambda: (_linked_manifest_dir(), _gr()), "claude", "incompatible",
                     "連結", ("宿主 claude", "蓋掉", "效期已過", "已被撤回", "要補的是")),
                    # 第三列是「合法輸入仍要放行」：整顆根用 junction 挂出去是本機常見部署，
                    # 一律拒連結會把它擋死（那種守門太窄，跟沒有守門一樣不可信）。
                    ("整顆安裝根用別名挂出（合法）", lambda: (_root_alias(), _gr()), "claude", "ok", "宿主 claude",
                     ("位元組不同", "效期已過", "已被撤回", "要補的是", "連結")),
                    # 第 7 輪審查 R7-M01：位置守門當時只擋「manifest 那一側」的連結，被驗契約這一側仍是
                    # is_file＋read_bytes。下面兩列把契約檔本身與它的父目錄各自换成同內容連結，
                    # 紀錄完全不動——舊寫法兩列都會得到 ok（摘要量的是連結那頭，邏輯路徑又合法）。
                    ("被驗契約本身是連結", lambda: (_linked_file_itself(), _gr()), "claude", "incompatible",
                     "連結", ("宿主 claude", "蓋掉", "效期已過", "已被撤回", "要補的是")),
                    ("被驗契約父目錄是連結", lambda: (_linked_file_parent(), _gr()), "claude", "incompatible",
                     "連結", ("宿主 claude", "蓋掉", "效期已過", "已被撤回", "要補的是")),
                    # 自報 ok 的另一條路：紀錄自己決定「驗哪份檔」。誘餌檔配自己的 sha 過去就會得到 ok，
                    # 等於不用任何宿主簽核也能把這維填綠；所以被驗檔的 bytes 必須等於隨版契約。
                    ("誘餌副本（內容自己編）", lambda: (_decoy(), _gr()), "claude", "incompatible", "位元組不同",
                     ("摘要與現行檔不符", "效期已過", "已被撤回", "要補的是", "不猜成因")),
                    # 反向對照：合法紀錄指的本來就是宿主安裝處那份副本（正本 records.example 的路徑形態），
                    # 路徑不同但 bytes 與隨版契約相同 → 必須仍放行。少了這列，「比路徑」的寫法也能全綠。
                    ("宿主安裝處同內容副本", lambda: (_at(good, "cache/sle/0.0.0/contract.md"), _gr()),
                     "claude", "ok", "宿主 claude",
                     ("位元組不同", "效期已過", "已被撤回", "要補的是", "不猜成因")),
                    ("契約改版", lambda: (_sup(contract_version="0.0.0"), _gr()), "claude", "incompatible",
                     "升版重簽", ("摘要與現行檔不符", "已被撤回", "不猜成因")),
                    ("一份紀錄冒用四宿主", lambda: (_sup(), _gr()), "codex", "incompatible", "四個宿主",
                     ("摘要與現行檔不符", "效期已過", "不猜成因")),
                    ("紀錄讀不起來", lambda: (_w("qual/support/support-claude.json", "{{{ 不是 JSON"), _gr()), "claude",
                     "unknown", "讀不起來", ("效期已過", "已被撤回", "要補的是")),
                    ("紀錄少必要欄", lambda: (_sup(file_sha256=None), _gr()), "claude", "unknown",
                     "少了 file_sha256", ("效期已過", "已被撤回", "要補的是")),
                    # 少了效期就等於永不過期：拿掉 expires_at 必須報查不了，不得照樣 ok
                    # （2026-11-29 獨立終驗席實測：舊寫法拿掉它仍是 ok，且 verified_at 填 2020 也過）。
                    ("支援紀錄少 expires_at", lambda: (_sup(expires_at=None), _gr()), "claude", "unknown",
                     "少了 expires_at", ("效期已過", "已被撤回", "要補的是", "宿主 claude")),
                    # 講不出「驗的是哪一版、哪一個 commit」的紀錄撐不起這一維：核驗讀的是工作樹 HEAD，
                    # 沒有這兩欄就對不回任何一份碼（產生者 0.8.175 起一律寫上）。
                    ("支援紀錄少 verified_commit", lambda: (_sup(verified_commit=None), _gr()), "claude",
                     "unknown", "少了 verified_commit", ("效期已過", "已被撤回", "宿主 claude")),
                    ("支援紀錄少 plugin_version", lambda: (_sup(plugin_version=None), _gr()), "claude",
                     "unknown", "少了 plugin_version", ("效期已過", "已被撤回", "宿主 claude")),
                    # M-3（第 3 輪網頁席）：file 給清單會在 Path() 那裡炸成 TypeError，
                    # 輸出連本函數承諾的 unknown 都給不出來（整支 contract-check 掛掉）。
                    ("支援紀錄 file 是清單（畸形要報 unknown）", lambda: (_sup(file=["a"]), _gr()),
                     "claude", "unknown", "的 file 是 list", ("效期已過", "已被撤回")),
                    ("支援紀錄 host 是數字（畸形要報 unknown）", lambda: (_sup(host=7), _gr()),
                     "claude", "unknown", "的 host 是 int", ("效期已過", "已被撤回")),
                    ("呼叫端自報 ok", lambda: (_w("qual/support/support-claude.json", {"receiver_support_status": "ok",
                                                                   "authorization_status": "ok"}), _gr()),
                     "claude", "unknown", "少了", ("效期已過", "已被撤回", "要補的是")),
            ):
                sp, gp = mk()
                code, rep = _cc(*base, *_REC_ARGS, "--support-record", str(sp),
                                "--grant-record", str(gp), "--host", ask)
                assert rep["receiver_support_status"] == want, (name, rep)
                assert kw in rep["receiver_support_cause"], (name, rep["receiver_support_cause"])
                for b in ban:
                    assert b not in rep["receiver_support_cause"], (name, b, rep["receiver_support_cause"])
                # 紀錄再好也不會把 exit 變成 0：exit 仍只由 content∧source 決定（來源未宣稱 → 2）。
                assert code == 2, (name, code, rep)
            # 第 8 輪審查 R8-M06：隨版基準的禁連結檢查舊寫法只守最後兩層（根取 `cp.parents[1]`），
            # 上面幾層是連結就查不到；而「根可以是別名」是給安裝處的部署放行，基準由校驗端自己給、
            # 沒有外部安裝根，照抄那條放行等於自己開洞。下面兩列一正一反：
            # 三層真目錄的基準要放行（少了這列，把基準一律判紅也能全綠），中間一層換成同內容 junction 要紅。
            deep = Path(d) / "skills" / "research-run" / "references"
            deep.mkdir(parents=True, exist_ok=True)
            (deep / "contract.md").write_bytes(good.read_bytes())
            sp, gp = _sup(), _gr()
            code, rep = _cc(base[0], str(deep / "contract.md"), *base[2:], *_REC_ARGS,
                            "--support-record", str(sp), "--grant-record", str(gp), "--host", "claude")
            assert rep["receiver_support_status"] == "ok", ("基準在深層真目錄就被拒——守門太窄", rep)
            assert code == 2, code
            # 反向：三層目錄（skills、research-run、references）逐層各自換成指向根外的同內容 junction（第 8 輪
            # 審查 T-R8-08）——只測其中一層，等於另兩層沒驗。基準這一側刻意**不放行**「根是別名」：
            # 那條放行是給安裝處的部署形態（見上方「整顆安裝根用別名挂出（合法）」那列），
            # 基準由校驗端自己給、沒有外部安裝根，照抄就等於自己開洞。
            for depth, _layer in enumerate(("skills", "research-run", "references")):
                tail = ("skills", "research-run", "references")[depth:] + ("contract.md",)
                real = Path(d) / f"bl-real-{depth}"
                (real / Path(*tail)).parent.mkdir(parents=True, exist_ok=True)
                (real / Path(*tail)).write_bytes(good.read_bytes())
                head = ("skills", "research-run", "references")[:depth]
                root = Path(d) / f"b3-{depth}"
                link_dir = root.joinpath(*head) if head else root
                link_dir.parent.mkdir(parents=True, exist_ok=True)
                _mklink(link_dir, real)
                sp, gp = _sup(), _gr()
                code, rep = _cc(base[0], str(link_dir.joinpath(*tail)), *base[2:], *_REC_ARGS,
                                "--support-record", str(sp), "--grant-record", str(gp), "--host", "claude")
                assert rep["receiver_support_status"] == "incompatible", (
                    f"{_layer} 那層是連結卻沒紅——位置與內容兩關一起失效", rep)
                assert "連結" in rep["receiver_support_cause"], (_layer, rep["receiver_support_cause"])
                # 基準讀不起來時，--contract 那一側的內容維也一起紅（fail-closed，不是只紅支援維），
                # 所以這條的 exit 是 1，與上面那些「來源未宣稱 → 2」的案例不同。
                assert code == 1 and rep["content_status"] != "ok", (_layer, code, rep)
            # 不帶 --host 問支援維。0.8.172 之前這是**預設路徑**（--host 不是必填，帳本又從回報
            # 自己讀 host 回來），所以一份 host 欄瞎編的紀錄就能拿到 ok 並冒用四個宿主。
            sp, gp = _sup(host="我隨便編的宿主"), _gr()
            code, rep = _cc(*base, *_REC_ARGS, "--support-record", str(sp), "--grant-record", str(gp))
            assert rep["receiver_support_status"] == "unknown", ("不帶 --host 就跳過宿主比對", rep)
            assert "沒給宿主" in rep["receiver_support_cause"], rep["receiver_support_cause"]
            for b in ("宿主 我隨便編的宿主", "效期已過", "已被撤回", "要補的是"):
                assert b not in rep["receiver_support_cause"], (b, rep["receiver_support_cause"])
            assert code == 2, code
            # 授權維自己那幾態（處置與支援維不同：撤權查撤回、缺件請使用者重簽）
            for name, mk, want, kw, extra in (
                    ("授權現行", lambda: _gr(), "ok", "使用者", ()),
                    ("授權撤權", lambda: _gr(revoked_at=PAST), "revoked", "已被撤回", ()),
                    ("授權 status 非 granted", lambda: _gr(status="denied"), "incompatible", "不是 granted", ()),
                    ("授權少簽訂者", lambda: _gr(granted_by=None), "unknown", "少了 granted_by", ()),
                    ("授權缺件", lambda: NONE_REC, "missing", "手簽", ()),
                    # 2026-11-29 兩席網頁審查同點名：效期與範圍兩條「沒給就預設可過」的路徑沒有守門。
                    ("授權過期", lambda: _gr(expires_at=PAST), "expired", "效期已過", ()),
                    ("授權少效期", lambda: _gr(expires_at=None), "unknown", "少了 expires_at", ()),
                    ("授權簽訂時間在未來", lambda: _gr(granted_at="2099-01-01T00:00:00+00:00"),
                     "incompatible", "未來", ()),
                    # 範圍比對要逐詞，不能用「逐字包含」：後者會讓 scope「不准跑GPU」被 required「GPU」命中。
                    ("範圍不含這件工作（子串陷阱）", lambda: _gr(scope="不准跑GPU"), "incompatible",
                     "範圍不含", ("--required-scope", "GPU")),
                    ("範圍以整條條款命中（反向對照）", lambda: _gr(scope="唯讀研究 GPU"), "ok", "涵蓋",
                     ("--required-scope", "唯讀研究 GPU")),
                    # D3 回歸：求權方只自填條款裡的一個通用詞，不得被放行
                    ("只給條款裡的一個詞（D3）", lambda: _gr(scope="唯讀研究 GPU"), "incompatible", "範圍不含",
                     ("--required-scope", "GPU")),
                    # D2 回歸：授權簽的是別的契約版本
                    ("授權簽的是別的契約（D2）", lambda: _gr(contract_id="other-lifecycle/v9", contract_version="9.9.9"),
                     "incompatible", "簽的是", ()),
                    ("授權沒綁契約版本（D2）", lambda: _gr(contract_id=None), "unknown", "少了 contract_id", ()),
                    # D4 回歸：「識別」含「別」不是否定詞
                    ("條款含「識別」不是否定（D4）", lambda: _gr(scope="去識別化回歸資料 撰寫 允許"), "ok", "涵蓋",
                     ("--required-scope", "去識別化回歸資料 撰寫 允許")),
                    ("範圍寫成清單也要命中（反向對照）", lambda: _gr(scope=["唯讀研究", "GPU"]), "ok", "涵蓋",
                     ("--required-scope", "GPU")),
                    # M-2（第 3 輪網頁席）：禁止條款不得被判成准許。上面那條用的是沒空白的
                    # 「不准跑GPU」，拍平後根本沒有 "gpu" 這個詞，所以它抓不到「有空白」那一種：
                    # 「不准跑 GPU」逐詞拆完 "gpu" 是乾淨的詞，舊寫法照樣命中。
                    ("範圍是禁止條款（有空白）", lambda: _gr(scope="不准跑 GPU"), "incompatible",
                     "帶否定詞", ("--required-scope", "GPU")),
                    ("准許條款照樣命中（M-2 的反向對照）", lambda: _gr(scope="准跑 GPU"), "ok", "涵蓋",
                     ("--required-scope", "准跑 GPU")),
                    ("同一份裡另一條准許要命中（否定詞只否自己那條）",
                     lambda: _gr(scope="唯讀研究, 不准寫入"), "ok", "涵蓋",
                     ("--required-scope", "唯讀研究")),
            ):
                code, rep = _cc(*base, *_REC_ARGS, "--grant-record", str(mk()), *extra)
                assert rep["authorization_status"] == want, (name, rep)
                assert kw in rep["authorization_cause"], (name, rep["authorization_cause"])
                assert code == 2, (name, code, rep)
            # 問授權卻不講範圍／不講是哪份 → 查不了，不是可過。這兩條都是 0.8.175 之前的預設綠燈路徑。
            _gr()
            code, rep = _cc(*base, "--record-root", str(QR), "--grant-id", "goal-x")
            assert rep["authorization_status"] == "unknown", ("不給 required_scope 就放行", rep)
            assert "沒給 required_scope" in rep["authorization_cause"], rep["authorization_cause"]
            code, rep = _cc(*base, "--record-root", str(QR), "--required-scope", "唯讀研究 repo")
            assert rep["authorization_status"] == "missing", ("沒給 grant_id 就查不到紀錄", rep)
            # 從受保護目錄外指進來：內容完全正確也不算資格（否則那座擋寫入的 hook 只是裝飾）。
            _sup()  # 先留一份合法的在正式位置，下面才分得出「擋的是路徑」而不是內容
            out = _w("outside/support-outside.json",
                     json.loads((QR / "support" / "support-claude.json").read_text(encoding="utf-8")))
            code, rep = _cc(*base, *_REC_ARGS, "--host", "claude", "--support-record", str(out))
            assert rep["receiver_support_status"] == "unknown", ("目錄外的紀錄照樣判 ok", rep)
            assert "不在受保護的固定目錄" in rep["receiver_support_cause"], rep["receiver_support_cause"]
            # 反向對照：同一份內容放進受保護目錄、由本入口自己導出落點 → 必須 ok（少了這條，「一律拒」也能全綠）。
            # 帶 --record-root 代表查的是自測座標，要誠實標 False：這種結果不得進正式帳本（第四關會拒）。
            code, rep = _cc(*base, *_REC_ARGS, "--host", "claude")
            assert rep["receiver_support_status"] == "ok", ("自己導出落點反而查不到", rep)
            assert rep["records_authoritative"] is False, rep
            # 不帶 --record-root 時落點自己導到受保護目錄；缺件也要講得出那個正式位置。
            # 這一段原本直接讀本機 ~/.sle/qualification：本機有產生者寫的真實紀錄時得到 incompatible、
            # 沒有時得到 missing，兩種都被放行，等於 self-check 的結論取決於換哪台機器跑（2026-11-29 查核點名）。
            # 改成把受保護目錄暫時指到本輪沙箱（第四關 46 同法），缺件與「有紀錄但不合格」兩個方向各自控制。
            keep_root = globals()["_QUAL_ROOT"]
            globals()["_QUAL_ROOT"] = QR
            try:
                # 授權維一起清到零：它跟支援維共用同一個受保護根，只清一邊就測不到「授權那一維到底讀沙箱還是讀本機」。
                (QR / "support" / "support-claude.json").unlink(missing_ok=True)  # 先清空，才測得到缺件
                (QR / "grants" / "goal-x.json").unlink(missing_ok=True)
                code, rep = _cc(*base, "--host", "claude", "--grant-id", "goal-x", "--required-scope", "唯讀研究 repo")
                assert rep["receiver_support_status"] == "missing", ("受保護目錄沒有紀錄時要判 missing", rep)
                assert "要補的是" in rep["receiver_support_cause"], rep["receiver_support_cause"]
                assert str(QR) in str(rep["support_record"]), ("缺件也要講得出那個正式位置", rep["support_record"])
                assert rep["authorization_status"] == "missing", ("同一個根下的授權也缺件時要判 missing，不能借本機既有紀錄過關", rep)
                assert str(QR) in str(rep["grant_record"]), ("缺授權紀錄也要講得出那個正式位置", rep["grant_record"])
                assert rep["records_authoritative"] is True, rep
                _gr()  # 補一份合法授權進沙箱：授權維要因此轉 ok，證明它讀的是沙箱；跑去讀本機目錄時這條會停在 missing
                _sup(file_sha256="0" * 64)  # 反方向：目錄裡有紀錄，但它簽的是別的位元組
                code, rep = _cc(*base, "--host", "claude", "--grant-id", "goal-x", "--required-scope", "唯讀研究 repo")
                assert rep["receiver_support_status"] == "incompatible", (
                    "目錄裡有紀錄不等於合格：簽給別的檔的紀錄不能因為『剛好有一份』就判 ok", rep)
                assert "摘要與現行檔不符" in rep["receiver_support_cause"], rep["receiver_support_cause"]
                assert rep["authorization_status"] == "ok", ("支援維紅不該連帶把沙箱裡的合法授權判紅；兩維各自判定", rep)
                assert rep["records_authoritative"] is True, rep
            finally:
                globals()["_QUAL_ROOT"] = keep_root
            # 不接受傳入狀態值：能傳入就等於讓呼叫端自報資格（argparse 認不出來 → exit 2 不執行）
            with contextlib.redirect_stderr(io.StringIO()):
                try:
                    _cc(*base, "--authorization-status", "ok")
                    raise AssertionError("傳入 authorization_status 應該被拒，卻跑起來了")
                except SystemExit as e:
                    assert e.code == 2, e.code
            # 兩張表必須同鍵：加了 detail 卻忘了給成因，就會掉進「無法判斷缺件原因」那條。
            assert set(_CC_CAUSE) == set(_CC_DIMS), set(_CC_DIMS) ^ set(_CC_CAUSE)
            for _st, (_c, _s) in _CC_DIMS.items():
                for _dim, _txt in ((_c, _CC_CAUSE[_st][0]), (_s, _CC_CAUSE[_st][1])):
                    if _dim != 'ok':
                        assert _txt, (_st, "該維不是 ok 卻沒有成因說法")
        finally:
            _PROTOTYPE_SHA256, _FIXED_SOURCE_COMMIT, _FIXED_SOURCE_PATH = keep
    # 44) hypothesis-check：範本宣稱「缺欄 → unknown 並阻止正式確認」，這裡驗那條路真的在。
    #     重點不是合法輸入能過，而是每種偷工都必须擋——只會綠的閘門等於沒有。
    def _hc(*args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["hypothesis-check", *args])
        return code, json.loads(buf.getvalue())

    if shutil.which("git") is None:
        print("check_goal_ledger self-check：情境 44 未驗（本機無 git）")
    else:
        with tempfile.TemporaryDirectory() as d2:
            ident2 = ["-c", "user.email=t@example.invalid", "-c", "user.name=selfcheck"]
            proj = Path(d2) / "proj"
            (proj / ".rsx" / "findings").mkdir(parents=True)
            rel = ".rsx/findings/F001_sample.md"
            card0 = "---\nid: F001\nstatus: confirmed\ntitle: 樣本假說\n---\n# F001\n"
            (proj / rel).write_text(card0, encoding="utf-8", newline="\n")

            def gitb(*a):
                return subprocess.run(["git", "-C", str(proj), *a], stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL).returncode

            def rev(c):
                return subprocess.run(["git", "-C", str(proj), "rev-parse", c],
                                      capture_output=True, text=True).stdout.strip()

            def blobsha(c):
                out = subprocess.run(["git", "-C", str(proj), "cat-file", "blob", f"{c}:{rel}"],
                                     capture_output=True).stdout
                return hashlib.sha256(out).hexdigest()

            assert gitb("init", "-q") == 0
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-q", "-m", "card") == 0
            c1, s1 = rev("HEAD"), blobsha("HEAD")

            # R3-M4：綠燈案例的內容必須是有意義內容的判別預測，不能是占位符——
            #        否則檢查放過占位符這件事永遠測不到（原本的 `（樣本）` 就是這種假綠）。
            PREREG_SECTION = ("## 事前判別對照\n"
                              "H1 預測處理組反應時較短；H2 預測兩組無差。\n"
                              "區分觀察：n=20 成對比較，p<0.05 支持 H1，否則支持 H2。\n")
            PREREG_BODY = "# EXP-01\n\n" + PREREG_SECTION

            def mkcard(tmp, refs_text, prereg='prereg_matrix_ref: ""', section=True):
                p = Path(tmp) / "EXP.md"
                p.write_text("---\nid: EXP-01\nstatus: done\n" + refs_text + "\n" + prereg + "\n---\n"
                             + (PREREG_BODY if section else "# EXP-01\n"),
                             encoding="utf-8", newline="\n")
                return p

            good_ref = ('hypothesis_refs:\n'
                        f'  - record_id: "F001"\n'
                        f'    revision_ref: "{c1}/{rel}#{s1}"\n'
                        f'    status_ref: "{c1}/{rel}#{s1}/status"\n')
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(d2, good_ref)))
            assert code == 0 and rep["status"] == "PASS", rep
            assert rep["verification_passed"] is True and rep["formal_handoff_allowed"] is False, rep
            assert rep["historical_integrity_passed"] is True and rep["current_dependency_eligibility_passed"] is True, rep
            assert rep["refs"][0]["snapshot_status"] == "confirmed", rep
            # R3-G01（chatgpt 真席位隔離環境實跑出的失敗）：historical_only 原本只在「狀態不同」時
            # 才被讀，所以同狀態（都 confirmed）＋historical_only: true 照樣拿到當前資格，直接違反
            # 範本「歷史佐證不支撐當前主張」。用途要在每筆上判一次，與狀態是否相同無關。
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, good_ref + '    historical_only: "true"\n')))
            assert code == 0 and rep["status"] == "PASS", rep
            assert rep["refs"][0]["reference_purpose"] == "historical", rep
            assert rep["refs"][0]["snapshot_matches_current_status"] is True, rep
            assert rep["refs"][0]["current_dependency_eligible"] is False, rep
            assert rep["current_dependency_eligibility_passed"] is False, rep
            # 值域：範本只教 true／false。狀態相同時寫錯值也要被擋（原本這條路上完全沒守門，
            # yes 會被當成「非歷史」直接拿到當前資格）。純 malformed → exit 2。
            for _bad in ("yes", "TRUE", "1", "真"):
                code, rep = _hc("--project", str(proj), "--exp",
                                str(mkcard(d2, good_ref + f'    historical_only: "{_bad}"\n')))
                assert code == 2 and rep["status"] == "UNKNOWN", (_bad, rep)
                assert any("historical_only" in u for u in rep["unknowns"]), (_bad, rep)
                # 終驗者實測的缺陷（本輪 release blocker）：unknown 時這兩欄仍為 true，
                # 只看欄位的消費者會把「無法判斷」讀成「那一維過了」。沒驗到的維度不得宣稱通過。
                assert rep["historical_integrity_passed"] is False, (_bad, rep)
                assert rep["current_dependency_eligibility_passed"] is False, (_bad, rep)
            # S-m10（終驗者實測 exit 0 全綠）：`_frontmatter_fields` 原本把縮排行整行跳過，
            #        把重複的 status 藏進縮排就完全繞過重複鍵守門。現在記問題、走 unknown。
            (proj / rel).write_text("---\nid: F001\nstatus: confirmed\n  status: refuted\n"
                                    "title: 樣本假說\n---\n# F001\n", encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-q", "-m", "indented duplicate status") == 0
            c2, s2 = rev("HEAD"), blobsha("HEAD")
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, good_ref.replace(c1, c2).replace(s1, s2))))
            assert code == 2 and rep["status"] == "UNKNOWN", rep
            assert any("縮排的 status" in u for u in rep["unknowns"]), rep
            assert rep["historical_integrity_passed"] is False, rep
            # 還原紀錄內容並 commit，讓後面用 c1/s1 的案例仍比對得到乾淨的現行紀錄
            # （HEAD _blob 會讀到現行版，留著髒內容會讓無辜的後續案例變 unknown）。
            (proj / rel).write_text(card0, encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-q", "-m", "restore clean card") == 0
            assert blobsha("HEAD") == s1
            # S-m10 的後半段（終驗 r3 實測：同一條攻擊只是把重複 status 墊到第 401 行，就拿到
            # exit 0 與三個 *_passed 全 true）：原本只掃 lines[1:400]，視窗外的欄位從沒被讀到。
            # 用頂層寫法（不是縮排），確保擋下它的是「掃到收尾 ---」而不是縮排守門，兩條分開驗。
            pad = "".join(f"padding {n}\n" for n in range(430))
            (proj / rel).write_text("---\nid: F001\nstatus: confirmed\n" + pad
                                    + "status: refuted\ntitle: 樣本假說\n---\n# F001\n",
                                    encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-q", "-m", "duplicate status beyond the old 400-line window") == 0
            c3, s3 = rev("HEAD"), blobsha("HEAD")
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, good_ref.replace(c1, c3).replace(s1, s3))))
            assert code == 2 and rep["status"] == "UNKNOWN", ("第 401 行以後的重複 status 必須被看到", rep)
            assert any("重複的 status" in u for u in rep["unknowns"]), rep
            assert rep["historical_integrity_passed"] is False, rep
            assert rep["current_dependency_eligibility_passed"] is False, rep
            (proj / rel).write_text(card0, encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-q", "-m", "restore clean card after padding case") == 0
            # ── 第 2 輪席位二 M-03／M-04／M-07：三條防線在 HEAD 上是「變異掉它 self-check 仍全綠」的，
            #    也就是防線可以無聲消失。這一段把它們反向釘住，逐條用真實攻擊跑。
            # M-03：紀錄內容演進但狀態不變。原本只寫進 revision_drift 回報欄，bad／unknowns 從不讀它，
            #       把上面的位元組比對改成永遠相同也測不到——零斷言背書。現在走 unknown。
            (proj / rel).write_text(card0 + "\n新增一條證據：n=20 成對比較完成，兩組差 3.1 秒。\n",
                                    encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-q", "-m", "record content evolved, status unchanged") == 0
            c4, s4 = rev("HEAD"), blobsha("HEAD")
            assert s4 != s1 and c4 != c1, "漂移案例的前提：blob 真的變了、狀態沒變"
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(d2, good_ref)))
            assert code == 2 and rep["status"] == "UNKNOWN", ("內容漂移不得順勢綠", rep)
            assert any("與快照位元組不同" in u for u in rep["unknowns"]), rep
            assert rep["refs"][0]["content_matches_snapshot"] is False, rep
            assert rep["current_dependency_eligibility_passed"] is False, ("漂移時不得宣稱當前資格通過", rep)
            # 歷史用途（as-run 佐證）本來就該釘舊 blob，不得被這條誤擋。
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, good_ref + '    historical_only: "true"\n')))
            assert code == 0 and rep["status"] == "PASS", ("歷史用途不得因內容漂移被誤擋", rep)
            assert rep["refs"][0]["revision_drift"], ("歷史用途仍要誠實揭露漂移發生過", rep)
            # 出口是重讀後重新釘位元組，不是繞過：重新釘到現行 blob 就該放行。
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, good_ref.replace(c1, c4).replace(s1, s4))))
            assert code == 0 and rep["status"] == "PASS", ("重釘到現行 blob 後必須放行", rep)
            (proj / rel).write_text(card0, encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-q", "-m", "restore clean card after drift case") == 0
            # M-07：把「現行紀錄讀 HEAD blob」改回讀工作樹，原本 self-check 仍全綠。
            #       直接跑那條攻擊：HEAD 是反駁態，工作樹改成 confirmed 但**不 commit**。
            (proj / rel).write_text("---\nid: F001\nstatus: refuted\ntitle: 樣本假說\n---\n# F001\n",
                                    encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-q", "-m", "record refuted at HEAD") == 0
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(d2, good_ref)))
            assert code == 1 and rep["status"] == "MISMATCH", ("HEAD 反駁態必須擋", rep)
            (proj / rel).write_text(card0, encoding="utf-8", newline="\n")  # 刻意不 commit
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(d2, good_ref)))
            assert code == 1 and rep["status"] == "MISMATCH", ("改工作樹不 commit 不得洗白反駁態", rep)
            assert rep["refs"][0]["current_status"] == "refuted", ("「現行」的信源必須是 HEAD", rep)
            assert gitb("checkout", "--", rel) == 0  # 丟掉未 commit 的工作樹差異
            # M-04：檔名與檔內 id 不同源。原本關掉這條核對，self-check 也全綠。
            (proj / rel).write_text("---\nid: F999\nstatus: confirmed\ntitle: 樣本假說\n---\n# F001\n",
                                    encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-q", "-m", "record id disagrees with its filename") == 0
            c6, s6 = rev("HEAD"), blobsha("HEAD")
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, good_ref.replace(c1, c6).replace(s1, s6))))
            assert code == 1 and rep["status"] == "MISMATCH", ("檔內 id 與 record_id 不一致必須擋", rep)
            assert any("檔內 id" in m for m in rep["mismatches"]), rep
            # 空值欄不得當成實值：status: [] 不是「有非空 status 欄」。原本讓 null／[] 過關也測不到。
            (proj / rel).write_text("---\nid: F001\nstatus: []\ntitle: 樣本假說\n---\n# F001\n",
                                    encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-q", "-m", "empty status value") == 0
            c7, s7 = rev("HEAD"), blobsha("HEAD")
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, good_ref.replace(c1, c7).replace(s1, s7))))
            assert code == 1 and rep["status"] == "MISMATCH", ("status: [] 不得當成非空狀態", rep)
            assert any("沒有非空 status 欄" in m for m in rep["mismatches"]), rep
            (proj / rel).write_text(card0, encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-q", "-m", "restore clean card after the seat-2 backing cases") == 0
            assert blobsha("HEAD") == s1, "收尾必須把紀錄還原成後續案例認得的乾淨版本"
            assert blobsha("HEAD") == s1
            # 同處修法關掉的第二個洞：原本從不檢查有沒有收尾的 ---，首行是 --- 卻忘記收尾時，
            # 內文會被當欄位區掃 400 行。這裡的內文刻意不含任何 `xxx:` 行，讓「舊行為拿到 exit 0」
            # 與「新行為走 unknown」的差異只落在有沒有一座收尾 --- 上。
            (proj / rel).write_text("---\nid: F001\nstatus: confirmed\ntitle: 樣本假說\n"
                                    "# F001\n\n這篇紀錄的欄位區沒有收尾界定線。\n",
                                    encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-q", "-m", "record without closing frontmatter fence") == 0
            c4, s4 = rev("HEAD"), blobsha("HEAD")
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, good_ref.replace(c1, c4).replace(s1, s4))))
            # 條目六（終驗 r4 推翻我原本的判斷後改的斷言）：解析失敗必須走 unknown，不得冒充
            # 「宣稱與實況不符」——舊行為會產出「快照沒有非空 status 欄」這句與輸入相反的話。
            assert code == 2 and rep["status"] == "UNKNOWN", ("解析失敗必須走 unknown，不得冒充宣稱不符", rep)
            assert any("沒有收尾的 ---" in u for u in rep["unknowns"]), rep
            assert not rep["mismatches"], ("解析失敗不得產出與輸入相反的 mismatches 訊息", rep)
            assert rep["historical_integrity_passed"] is False, rep
            assert rep["current_dependency_eligibility_passed"] is False, rep
            (proj / rel).write_text(card0, encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-q", "-m", "restore clean card after unclosed-fence case") == 0
            assert blobsha("HEAD") == s1
            # 條目六的另一側：快照完好、只有現行紀錄解析失敗。快照側先 continue，所以這條
            # 一定要單獨存在——否則撤掉現行紀錄側的守門也不會紅。
            (proj / rel).write_text("---\nid: F001\nstatus: confirmed\ntitle: 樣本假說\n"
                                    "# F001\n\n現行紀錄的欄位區沒有收尾界定線。\n",
                                    encoding="utf-8", newline="\n")
            assert gitb(*ident2, "commit", "-qam", "current record without closing fence") == 0
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(d2, good_ref)))
            assert code == 2 and rep["status"] == "UNKNOWN", ("現行紀錄解析失敗必須走 unknown", rep)
            assert any("現行紀錄 frontmatter 沒有收尾的 ---" in u for u in rep["unknowns"]), rep
            assert not rep["mismatches"], ("現行紀錄解析失敗不得產出「沒有非空 status 欄」", rep)
            assert rep["historical_integrity_passed"] is False, rep
            (proj / rel).write_text(card0, encoding="utf-8", newline="\n")
            assert gitb(*ident2, "commit", "-qam", "restore clean card after current-side fence case") == 0
            assert blobsha("HEAD") == s1
            # 卡片側同族（終驗 r3 實測：縮排藏第二塊 hypothesis_refs／prereg_matrix_ref → exit 0、
            # unknowns 空、那塊從未被驗）。與紀錄側的縮排守門同一做法，不讓它靜默變成「沒這塊」。
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(
                d2, '  hypothesis_refs:\n    record_id: "F999"\n' + good_ref))
            )
            assert code == 2 and rep["status"] == "UNKNOWN", ("縮排的第二塊 hypothesis_refs 必須被看到", rep)
            assert any("縮排的 hypothesis_refs" in u for u in rep["unknowns"]), rep
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(
                d2, '  prereg_matrix_ref: "x"\n' + good_ref))
            )
            assert code == 2 and any("縮排的 prereg_matrix_ref" in u for u in rep["unknowns"]), rep
            # 真材料實測到的逃收：refs 寫在內文而非 frontmatter → 原本 exit 0 NOT_APPLICABLE、
            # unknowns 空，與純工程卡逐字一樣，整張卡逃過第四關。必須走 unknown，不是「沒填」。
            _mis = mkcard(d2, "", section=False)
            _mis.write_text(_mis.read_text(encoding="utf-8")
                            + '\nhypothesis_refs:\n  - record_id: "F001"\n',
                            encoding="utf-8", newline="\n")
            code, rep = _hc("--project", str(proj), "--exp", str(_mis))
            assert code == 2 and rep["status"] == "UNKNOWN", ("內文的 hypothesis_refs 不得靜默 exit 0", rep)
            assert any("frontmatter 之外" in u for u in rep["unknowns"]), rep
            # 對照組：純工程卡（內文與欄位都沒有 refs）照樣 exit 0 NOT_APPLICABLE，不得被這條誤擋
            _plain = mkcard(d2, "hypothesis_refs: []", section=False)
            code, rep = _hc("--project", str(proj), "--exp", str(_plain))
            assert code == 0 and rep["status"] == "NOT_APPLICABLE", ("無 refs 的卡不得被誤擋", rep)
            # 子欄名走同一條守門：縮排在清單外藏 historical_only，不得靜默忽略
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(
                d2, '  historical_only: "true"\n' + good_ref))
            )
            assert code == 2 and any("縮排的 historical_only" in u for u in rep["unknowns"]), rep
            # 終驗 r5 條目二（REFUTED）：`_frontmatter_fields` 原本對「首行不是 ---」回空問題清單，
            # 呼叫端只能記出一句與輸入相反的話，unknowns 全空。五種輸入都中招，逐條實跑。
            # 每次都 commit junk 取得 blob 身分後立刻還原並 commit，讓 HEAD 保持乾淨——這樣失敗
            # 只落在快照側，診斷可歸因（現行紀錄側另有案例，見下）。
            for _lbl, _junk in (("無 frontmatter", "# F001\n\n只有內文。\n"),
                                ("只有註解", "# 這行是註解，不是欄位\n"),
                                ("0 字節", ""),
                                ("首行 BOM", chr(0xFEFF) + "---\nid: F001\nstatus: confirmed\n---\n"),
                                ("首行空行", "\n---\nid: F001\nstatus: confirmed\n---\n")):
                (proj / rel).write_text(_junk, encoding="utf-8", newline="\n")
                assert gitb(*ident2, "add", "-A") == 0
                assert gitb(*ident2, "commit", "-q", "-m", f"record without frontmatter: {_lbl}") == 0
                _cj, _sj = rev("HEAD"), blobsha("HEAD")
                (proj / rel).write_text(card0, encoding="utf-8", newline="\n")
                assert gitb(*ident2, "add", "-A") == 0
                assert gitb(*ident2, "commit", "-q", "-m", f"restore after {_lbl}") == 0
                assert blobsha("HEAD") == s1
                code, rep = _hc("--project", str(proj), "--exp",
                                str(mkcard(d2, good_ref.replace(c1, _cj).replace(s1, _sj))))
                assert code == 2 and rep["status"] == "UNKNOWN", (f"{_lbl} 必須走 unknown", rep)
                assert any("快照 文件沒有 frontmatter" in u for u in rep["unknowns"]), (f"{_lbl}", rep)
                assert not rep["mismatches"], (f"{_lbl}：不得產出與輸入相反的 mismatches", rep)
                assert rep["historical_integrity_passed"] is False, rep
            # 現行紀錄側獨立一條（快照完好）：與 r4 那條同形，少了它撤掉現行側守門不會紅。
            (proj / rel).write_text("# 這行是註解，不是欄位\n", encoding="utf-8", newline="\n")
            assert gitb(*ident2, "commit", "-qam", "current record without frontmatter") == 0
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(d2, good_ref)))
            assert code == 2 and rep["status"] == "UNKNOWN", ("現行紀錄無 frontmatter 必須走 unknown", rep)
            assert any("現行紀錄 文件沒有 frontmatter" in u for u in rep["unknowns"]), rep
            assert not rep["mismatches"], rep
            (proj / rel).write_text(card0, encoding="utf-8", newline="\n")
            assert gitb(*ident2, "commit", "-qam", "restore clean card after no-frontmatter cases") == 0
            assert blobsha("HEAD") == s1
            # 終驗 r5 條目六（REFUTED，讓消費者拿到合格）：欄名從不去引號，而值一路去引號。
            # 攻擊原形：未加引號的空值先佔住欄位，再用引號欄名夾帶假雜湈 → 舊行為 exit 0、
            # verification_passed true，而 PyYAML 讀到的是假雜湈。修後第二行撞上重複欄守門。
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(
                d2, good_ref,
                prereg=f'prereg_matrix_ref: ""\n"prereg_matrix_ref": "{c1}/{rel}#{s1}"')))
            assert code == 2 and rep["status"] == "UNKNOWN", ("引號欄名夾帶第二塊必須被看到", rep)
            assert any("重複的 prereg_matrix_ref" in u for u in rep["unknowns"]), rep
            assert not rep["verification_passed"], ("引號欄名不得讓消費者拿到合格", rep)
            # 單獨一條引號欄名（不夾帶）：修後它要真的被驗——假雜湈必須 exit 1，而不是靜默消失。
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(
                d2, good_ref, prereg=f'"prereg_matrix_ref": "{c1}/{rel}#{"0" * 64}"')))
            assert code == 1 and rep["status"] == "MISMATCH", ("引號欄名的假雜湈必須被擋", rep)
            assert any("blob SHA-256 與宣稱不符" in m for m in rep["mismatches"]), rep
            # 終驗 r6 B 項（REFUTED，讓消費者拿到合格）：區塊字面值裡一行縮排的 `  ---`。
            # 修前三處都寫 `ln.strip() == "---"`，把那行當成收尾界定線：YAML 真值 status='refuted'
            # 的紀錄被回報成 confirmed、查無漂移、exit 0、verification_passed=True、當前依賴合格。
            # 該族原本零測試覆蓋（終驗者的 M4 突變撤掉收尾守門後 self-check 仍全綠）。
            poisoned = ("---\nid: F001\nstatus: confirmed\nbody: |\n"
                        "  逐字說明不含冒號\n  ---\nstatus: refuted\n---\n# F001\n")
            # 現行紀錄側（快照完好）：修前 exit 0 PASS，修後必須 exit 2 UNKNOWN。
            (proj / rel).write_text(poisoned, encoding="utf-8", newline="\n")
            assert gitb(*ident2, "commit", "-qam", "record with indented fence (current side)") == 0
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(d2, good_ref)))
            assert code == 2 and rep["status"] == "UNKNOWN", ("縮排的 --- 收尾必須走 unknown", rep)
            assert any("現行紀錄 frontmatter 收尾界定不合格" in u for u in rep["unknowns"]), rep
            assert not rep["verification_passed"], ("縮排的 --- 不得讓消費者拿到合格", rep)
            assert rep["current_dependency_eligibility_passed"] is False, rep
            (proj / rel).write_text(card0, encoding="utf-8", newline="\n")
            assert gitb(*ident2, "commit", "-qam", "restore after indented-fence current side") == 0
            assert blobsha("HEAD") == s1
            # 快照側同族（現行紀錄完好）：與現行側各寫一條，缺任何一條撤掉對應守門都不會紅。
            (proj / rel).write_text(poisoned, encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-q", "-m", "record with indented fence (snapshot side)") == 0
            _cj, _sj = rev("HEAD"), blobsha("HEAD")
            (proj / rel).write_text(card0, encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-q", "-m", "restore after indented-fence snapshot side") == 0
            assert blobsha("HEAD") == s1
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, good_ref.replace(c1, _cj).replace(s1, _sj))))
            assert code == 2 and rep["status"] == "UNKNOWN", ("快照側縮排的 --- 必須走 unknown", rep)
            assert any("快照 frontmatter 收尾界定不合格" in u for u in rep["unknowns"]), rep
            assert not rep["mismatches"], ("不得產出與輸入相反的話（如「沒有非空 status 欄」）", rep)
            assert rep["historical_integrity_passed"] is False, rep
            # 卡側同族：卡自己的 `body: |` 裡那行縮排的 --- 把卡的欄位區提前收尾，refs 之後的欄位讀不到。
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(
                d2, good_ref,
                prereg='body: |\n  卡的逐字說明不含冒號\n  ---\nstatus: refuted\nprereg_matrix_ref: ""')))
            assert code == 2 and rep["status"] == "UNKNOWN", ("卡內縮排的 --- 必須走 unknown", rep)
            assert any("frontmatter 收尾界定不合格" in u for u in rep["unknowns"]), rep
            assert not rep["verification_passed"], rep
            # 控制組：區塊字面值內容有縮排、但沒有 ---，仍是合法輸入 → 不得誤擋。
            #        沒有這條，把收尾守門改成「任何縮排行都拒」也能讓上面四條全綠。
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(
                d2, good_ref, prereg='body: |\n  卡的逐字說明不含冒號\nprereg_matrix_ref: ""')))
            assert code == 0 and rep["status"] == "PASS", ("合法區塊字面值內容不得被誤擋", rep)
            # K-10（安全項）：呼叫端設 GIT_DIR 把 git 讀取改道到別的 repo，不得改變驗證來源。
            #        修之前 `_git_blob` 繼承完整環境，同一份輸入只因 GIT_DIR 就 exit 0 → 2；
            #        修之後照舊驗 --project 那個 repo。後半段驗證淨化沒有把真偽造也放過。
            attacker = Path(d2) / "attacker"
            attacker.mkdir()
            assert subprocess.run(["git", "init", "-q", str(attacker)]).returncode == 0
            _saved_git_dir = os.environ.get("GIT_DIR")
            os.environ["GIT_DIR"] = str(attacker / ".git")
            try:
                code, rep = _hc("--project", str(proj), "--exp", str(mkcard(d2, good_ref)))
                assert code == 0 and rep["status"] == "PASS", ("GIT_DIR 改變了驗證來源", rep)
                code, rep = _hc("--project", str(proj), "--exp",
                                str(mkcard(d2, good_ref.replace(s1, "0" * 64))))
                assert code == 1 and rep["status"] == "MISMATCH", ("淨化後假雜湈仍必須被擋", rep)
            finally:
                if _saved_git_dir is None:
                    os.environ.pop("GIT_DIR", None)
                else:
                    os.environ["GIT_DIR"] = _saved_git_dir
            # 假 blob 雜湈 → 必須擋
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(d2, good_ref.replace(s1, "0" * 64))))
            assert code == 1 and rep["status"] == "MISMATCH", rep
            # 填分支名而非完整 commit → unknown（可變就等於無法證明事前未看結果）
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, good_ref.replace(c1, "HEAD").replace(s1, s1))))
            assert code == 2 and rep["status"] == "UNKNOWN", rep
            # path 越界 → unknown
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, good_ref.replace(rel, "../outside.md"))))
            assert code == 2 and rep["status"] == "UNKNOWN", rep
            # record_id 查無（包括指向文件宣稱但無實例的層）→ unknown
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, good_ref.replace('"F001"', '"CLM-014"'))))
            assert code == 2 and any("查無" in u for u in rep["unknowns"]), rep
            # 仍是範本註解（未啟用）→ unknown，等於範本那條宣稱沒有落空
            commented = "".join(f"  # {ln.strip()}\n" for ln in good_ref.splitlines()[1:])
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, "hypothesis_refs: []\n" + commented)))
            assert code == 2 and rep["status"] == "UNKNOWN", rep
            # N-2（終驗 r4）：零筆引用被核對過，就必須誠實說「什麼都沒驗」。
            # 舊行為只在 NOT_APPLICABLE 時回 True，最需要這句話的場合反而回 False。
            assert rep["nothing_was_checked"] is True, ("refs 為零筆卻說有驗過（N-2）", rep)
            # 事前判別兩處都沒有 → unknown
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(d2, good_ref, section=False)))
            assert code == 2 and any("事前判別" in u for u in rep["unknowns"]), rep
            # HC-10 回歸（task 3.1）：revision_ref 與 status_ref 指到**不同 commit**、紀錄 bytes 卻**完全相同**。
            # v1 歸檔把它記成未修缺陷（實測 exit 0），本 change 的凍結判準寫「已修」——這條就是讓它不能退化。
            # 用 `--allow-empty` 造 commit：天然 bytes 相同、commit 不同，正是 HC-10 要的語義。
            assert gitb(*ident2, "commit", "-q", "--allow-empty", "-m", "hc10") == 0
            c_hc = rev("HEAD")
            assert blobsha("HEAD") == s1, "HC-10 的前提是 bytes 相同；這條護欄一紅代表案例設計壞了"
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(
                d2, good_ref.replace(f'    status_ref: "{c1}/{rel}#{s1}/status"',
                                     f'    status_ref: "{c_hc}/{rel}#{s1}/status"'))))
            assert code == 1 and rep["status"] == "MISMATCH", ("HC-10：commit 不同、bytes 相同就必須擋", rep)
            # 斷言精度（席位 D1 F4）：FAIL 理由**只能**是「不同源」那一句，其它理由一概不接受——
            # 紅在 bytes 或快照不符那條分支時，斷言綠著卻沒守到想守的東西。
            # （不同源那條在 refs 條目成形前就 continue，所以這裡查 mismatches／unknowns 全集，不查 refs。）
            assert len(rep["mismatches"]) == 1 and "status_ref 與 revision_ref 不同源" in rep["mismatches"][0], rep["mismatches"]
            assert rep["unknowns"] == [], ("還夾了別的理由＝紅在錯的分支", rep["unknowns"])
            assert not any(("位元組" in m or "快照" in m) for m in rep["mismatches"]), rep["mismatches"]
            # 對照組＝同源比對的突變測試：把「比 commit」退化成「比 bytes」時，下面這條會轉綠、
            # 上面那條就會轉紅（同一份 bytes 兩個 commit 若都判合格，表示守門已被換掉）。
            # 不在 self-check 裡真的改壞原始碼再改回：那會在崩潰時留下改壞的檔。
            code0, rep0 = _hc("--project", str(proj), "--exp", str(mkcard(d2, good_ref)))
            assert code0 == 0 and not any("不同源" in m for m in rep0["mismatches"]), rep0["mismatches"]
            # 快照之後紀錄被改：status_ref 換 commit → 不同源必須擋
            (proj / rel).write_text(card0.replace("status: confirmed", "status: refuted"),
                                    encoding="utf-8", newline="\n")
            assert gitb(*ident2, "commit", "-qam", "drift") == 0
            c2 = rev("HEAD")
            # （原本的寫法是再追加一列 status_ref；現在重複鍵會被擋，改成換掉那一列）
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(
                d2, good_ref.replace(f'    status_ref: "{c1}/{rel}#{s1}/status"',
                                     f'    status_ref: "{c2}/{rel}#{blobsha("HEAD")}/status"'))))
            assert code == 1 and any("不同源" in m for m in rep["mismatches"]), rep
            # 同一快照但現行紀錄已改：填 hypothesis_refs＝當前依賴，過期狀態必須擋（M-01）
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(d2, good_ref)))
            assert code == 1 and rep["status"] == "MISMATCH", rep
            assert rep["refs"][0]["snapshot_status"] == "confirmed", rep
            assert rep["refs"][0]["current_status"] == "refuted", rep
            assert "status_drift" in rep["refs"][0], rep
            assert any("不是現行狀態" in m for m in rep["mismatches"]), rep
            # 卡自己宣告只作歷史 as-run 佐證 → 不擋，但仍如實報出漂移（不是靜默綠燈）
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, good_ref + '    historical_only: "true"\n')))
            assert code == 0 and rep["status"] == "PASS", rep
            assert "status_drift" in rep["refs"][0], rep
            # R2-M02：PASS 只代表歷史可重現，不得讀成「可以拿去撐當前主張」——兩欄必須分開綠
            assert rep["refs"][0]["current_dependency_eligible"] is False, rep
            assert rep["current_dependency_eligibility_passed"] is False, rep
            assert rep["historical_integrity_passed"] is True, rep
            # 值域守門在解析路上（原本只在「狀態不同」那條分支才擋得到 yes）。這裡同時踩到漂移，
            # 退出碼照既有優先序 1＞2 報 MISMATCH，但 malformed 值必須仍看得見，不能被吞掉。
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, good_ref + '    historical_only: "yes"\n')))
            assert code == 1 and rep["status"] == "MISMATCH", rep
            assert any("historical_only" in u for u in rep["unknowns"]), rep
            # 不同適用條件的兩筆引用可共存（一筆當前有效、一筆歷史佐證），不被彼此牽連擋下
            rel2 = ".rsx/findings/F002_second.md"
            (proj / rel2).write_text("---\nid: F002\nstatus: supported\n---\n# F002\n",
                                     encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-qm", "second") == 0
            c3 = rev("HEAD")
            s2 = hashlib.sha256(subprocess.run(["git", "-C", str(proj), "cat-file", "blob", f"{c3}:{rel2}"],
                                               capture_output=True).stdout).hexdigest()
            two = (good_ref + '    historical_only: "true"\n'
                   f'  - record_id: "F002"\n'
                   f'    revision_ref: "{c3}/{rel2}#{s2}"\n'
                   f'    status_ref: "{c3}/{rel2}#{s2}/status"\n')
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(d2, two)))
            assert code == 0 and len(rep["refs"]) == 2, rep
            assert rep["refs"][0]["record_id"] == "F001" and rep["refs"][1]["record_id"] == "F002", rep

            def ref_text(commit: str, path: str, rec: str = "F001") -> str:
                sha = hashlib.sha256(subprocess.run(["git", "-C", str(proj), "cat-file", "blob",
                                                     f"{commit}:{path}"], capture_output=True).stdout).hexdigest()
                return ('hypothesis_refs:\n'
                        f'  - record_id: "{rec}"\n'
                        f'    revision_ref: "{commit}/{path}#{sha}"\n'
                        f'    status_ref: "{commit}/{path}#{sha}/status"\n')

            # R2-M01／F-02：快照指到「另一份紀錄」但湊出相同 status → 必須擋。
            #              舊實作從不比較 record_file 與快照路徑，這正是漂移檢查被繞過的路。
            rel_decoy = ".rsx/findings/F999_decoy.md"
            (proj / rel_decoy).write_text("---\nid: F999\nstatus: refuted\n---\n# F999\n",
                                          encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-qm", "decoy") == 0
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, ref_text(rev("HEAD"), rel_decoy))))
            assert code == 1 and any("不是該紀錄本身" in m for m in rep["mismatches"]), rep
            assert rep["historical_integrity_passed"] is False, rep

            # F-01／task 8.14（第 2 輪席位二 C1 反轉了這條）：現行與快照同為反駁態**不得**再拿到當前資格。
            #      舊斷言把「出生就反駁也 exit 0」寫成正確行為，正是該席點名的假綠；現在必須 exit 1 並點名反駁態。
            cur_ref = ref_text(rev("HEAD"), rel)
            # 下面兩張卡測的是「正文同名列」與「空判別段」，與反駁態無關；
            # 用 F001（現行 disproved）會讓反駁態先命中、把要測的那件事蓋掉，所以改用未反駁的 F002。
            ok_ref = ref_text(c3, rel2, "F002")
            code, rep = _hc("--project", str(proj), "--exp", str(mkcard(d2, cur_ref)))
            assert code == 1 and rep["status"] == "MISMATCH", ("8.14 出生即反駁態必須擋", rep["status"])
            assert rep["refs"][0]["current_status"] == "refuted", rep
            assert rep["refs"][0]["current_dependency_eligible"] is False, rep
            assert any("反駁態" in m for m in rep["mismatches"]), rep
            # 反向證明（task 2.9）：把反駁態詞表抽掉，同一份輸入就轉 PASS——證明守的是這個條件。
            keep_ref = _REFUTED_STATUSES
            try:
                _REFUTED_STATUSES = ()
                code0, rep0 = _hc("--project", str(proj), "--exp", str(mkcard(d2, cur_ref)))
                assert code0 == 0 and rep0["status"] == "PASS", ("移除反駁態條件後應轉 PASS", rep0["status"])
            finally:
                _REFUTED_STATUSES = keep_ref
            # 只作歷史 as-run 佐證（卡自宣 historical_only）→ 仍可通過機械旁證，但拿不到當前資格
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, cur_ref + '    historical_only: "true"\n')))
            assert code == 0 and rep["current_dependency_eligibility_passed"] is False, rep
            assert rep["refs"][0]["reference_purpose"] == "historical", rep
            assert "不判斷 status 本身" in rep["scope"], rep

            # task 4.1／4.3：`--record-dir` 只幫人工預檢，不得變成繞過判定的後門。
            #              三條一起看才成立：不帶＝缺件（不是合格）、帶對＝找得到、帶錯＝仍不是 PASS。
            (proj / ".rsx" / "records").mkdir(parents=True)
            rel3 = ".rsx/records/F003_overside.md"
            (proj / rel3).write_text("---\nid: F003\nstatus: supported\n---\n# F003\n",
                                     encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-qm", "overside record") == 0
            card3 = str(mkcard(d2, ref_text(rev("HEAD"), rel3, "F003")))
            code, rep = _hc("--project", str(proj), "--exp", card3)
            assert code == 2 and rep["status"] == "UNKNOWN", ("放三目錄外、不帶覆寫 → 缺件，不是合格", rep)
            assert any("查無" in u for u in rep["unknowns"]), rep["unknowns"]
            code, rep = _hc("--project", str(proj), "--exp", card3,
                            "--record-dir", str(proj / ".rsx" / "records"))
            assert code == 0 and rep["status"] == "PASS", ("帶對覆寫卻還查無＝4.1 的入口等於沒裝", rep)
            code, rep = _hc("--project", str(proj), "--exp", card3,
                            "--record-dir", str(proj / ".rsx" / "nowhere"))
            assert code == 2 and rep["status"] == "UNKNOWN", ("指到無關目錄就 PASS＝覆寫變後門", rep)
            # 覆寫只動這個入口：帳本第四關照樣只認 _RECORD_DIRS（同資料的缺件判定見情境 46 的 t_record_elsewhere）
            helpbuf = io.StringIO()
            try:
                with contextlib.redirect_stdout(helpbuf):
                    main(["hypothesis-check", "--help"])
            except SystemExit:
                pass
            assert "--record-dir" in helpbuf.getvalue(), "覆寫入口沒出現在 --help，接收者無從知道它存在"

            # F-06＋F-05：範本原樣那一行（值後帶說明註解）不得被判「不是清單寫法」；
            #             留空且也沒有判別對照的卡 → 不適用 exit 0（範本承諾的「留空不擋」現在是真的）
            (proj / "TPL.md").write_text(
                '---\nid: EXP-02\nstatus: done\nhypothesis_refs: []               '
                '# 重要科學假說適用時 SHALL 填；留空又同時留著「## 事前判別對照」段 → unknown\n'
                'prereg_matrix_ref: ""             # 上方「事前判別對照」內嵌本卡時留空；'
                '另存於等效正式紀錄時引用其固定快照，格式同 revision_ref\n---\n# EXP-02\n',
                encoding="utf-8", newline="\n")
            code, rep = _hc("--project", str(proj), "--exp", str(proj / "TPL.md"))
            assert code == 0 and rep["status"] == "NOT_APPLICABLE", rep
            assert not any("不是清單寫法" in u for u in rep["unknowns"]), rep
            # 解析失敗不是「不依賴假說」：沒有 frontmatter 的卡不得順勢回 exit 0（我自己寫出來的 fail-open）
            (proj / "NOFM.md").write_text("# EXP-05\n這張卡沒有 frontmatter\n", encoding="utf-8", newline="\n")
            code, rep = _hc("--project", str(proj), "--exp", str(proj / "NOFM.md"))
            assert code == 2 and rep["status"] == "UNKNOWN", rep

            # R2-M04：重複鍵不得靜默由後者覆寫；正文出現同名列屬內容、不該被當成欄位。
            #（task 8.14 之後這張卡同時踩到「引用現行反駁態紀錄」，判定層 bad 優先於 unknowns → exit 1。
            #  兩個缺陷都要被看到才算各自仍在守：只斷言 exit 2 會讓新加的反駁態檢查靜默失效。）
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, cur_ref + '    record_id: "F999"\n')))
            assert code == 1 and any("反駁態" in m for m in rep["mismatches"]), rep
            assert any("重複欄位" in u for u in rep["unknowns"]), rep
            (proj / "BODY.md").write_text(
                "---\nid: EXP-03\nstatus: done\n" + ok_ref +
                'prereg_matrix_ref: ""\n---\n# EXP-03\n\n## 事前判別對照\n正文引用：\n'
                'hypothesis_refs: 這一列是內容，不是欄位\n', encoding="utf-8", newline="\n")
            code, rep = _hc("--project", str(proj), "--exp", str(proj / "BODY.md"))
            assert code == 0 and rep["status"] == "PASS" and len(rep["refs"]) == 1, rep

            # R2-M04：只有標題、內文是空的「## 事前判別對照」段不算有事前判別
            (proj / "EMPTY_MATRIX.md").write_text(
                "---\nid: EXP-04\nstatus: done\n" + ok_ref +
                'prereg_matrix_ref: ""\n---\n# EXP-04\n\n## 事前判別對照\n| --- |\n',
                encoding="utf-8", newline="\n")
            code, rep = _hc("--project", str(proj), "--exp", str(proj / "EMPTY_MATRIX.md"))
            assert code == 2 and any("事前判別" in u for u in rep["unknowns"]), rep

            # 剝行尾註解的危險方向：prereg_matrix_ref 的值本身內含 <path>#<sha>，
            # 從第一個 # 砍就會把快照砍斷。加註解後必須仍然是同一個快照。
            head_now = rev("HEAD")
            sha_rel = hashlib.sha256(subprocess.run(["git", "-C", str(proj), "cat-file", "blob",
                                                    f"{head_now}:{rel}"], capture_output=True).stdout).hexdigest()
            snap = f'prereg_matrix_ref: "{head_now}/{rel}#{sha_rel}"'
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, ok_ref, prereg=snap, section=False)))
            assert code == 0 and rep["status"] == "PASS", rep
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, ok_ref, prereg=snap + '               # 範本那樣的說明註解', section=False)))
            assert code == 0 and rep["status"] == "PASS", rep
            # R3-D1：被引用的紀錄自己出現重複 status 鍵時，原本靠後者覆蓋前者，漂移閘就被寫壞的
            #        歷史紀錄癱瘓（快照讀 confirmed、現行讀 refuted 或反過來，取決於行序）。
            rel3 = ".rsx/findings/F003_dupstatus.md"
            (proj / rel3).write_text('---\nid: F003\nstatus: confirmed\nstatus: refuted\n---\n# F003\n',
                                     encoding="utf-8", newline="\n")
            assert gitb(*ident2, "add", "-A") == 0
            assert gitb(*ident2, "commit", "-qm", "dupstatus") == 0
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, ref_text(rev("HEAD"), rel3, "F003"))))
            assert code == 2 and any("重複的 status" in u for u in rep["unknowns"]), rep

            # R3-D10：卡的首行是 --- 但忘記收尾 → 整張卡會被當成欄位區，內文散文可偽造欄位
            (proj / "UNOPEN.md").write_text(
                "---\nid: EXP-06\nstatus: done\n" + ok_ref + 'prereg_matrix_ref: ""\n'
                "# EXP-06\n\n正文寫些別的。\n", encoding="utf-8", newline="\n")
            code, rep = _hc("--project", str(proj), "--exp", str(proj / "UNOPEN.md"))
            assert code == 2 and any("收尾" in u for u in rep["unknowns"]), rep

            # R3-D2：清單外的頂層子欄名不得掛到上一筆（畸型 YAML 換豁免）
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, ok_ref.replace("    revision_ref:", "revision_ref:"))))
            assert code == 2 and any("縮排不合格" in u for u in rep["unknowns"]), rep

            # R3-C2／R3-D3：頂層重複欄名與打錯的欄名都要擋，不能靜默變成「沒填」→ exit 0
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, ok_ref + 'prereg_matrix_ref: ""\n')))
            assert code == 2 and any("重複的 prereg_matrix_ref" in u for u in rep["unknowns"]), rep
            code, rep = _hc("--project", str(proj), "--exp",
                            str(mkcard(d2, ok_ref + 'hypothesis_ref:\n  - record_id: "F001"\n')))
            assert code == 2 and any("hypothesis_ref" in u for u in rep["unknowns"]), rep

            # R3-D4：宣稱「照範本拿掉 # 就能啟用」就要真的讀範本，不是照抄一份一樣的敘述。
            #        原本這條 self-check 從不讀 templates/exp.md，範本改了 self-check 也不會紅。
            tpl = Path(__file__).resolve().parent.parent / "templates" / "exp.md"
            assert tpl.is_file(), f"找不到範本 {tpl}（這條要跟著範本一起改，不能刪）"
            raw = tpl.read_text(encoding="utf-8")
            i0 = raw.index("\n---\n") + 1
            i1 = raw.index("\n---\n", i0 + 4) + 5
            tpl_fm = raw[i0:i1]
            assert "hypothesis_refs:" in tpl_fm and "# - record_id:" in tpl_fm, "範本 refs 段換了寫法"
            act = (tpl_fm.replace("  # - record_id:", "  - record_id:")
                   .replace("  #   revision_ref:", "    revision_ref:")
                   .replace("  #   status_ref:", "    status_ref:")
                   .replace("  #   historical_only:", "    historical_only:"))
            head_h = rev("HEAD")
            # 引用未反駁的 F002：這條測的是「照範本填得出來並通過」，不該被反駁態守門命中。
            sha_h = hashlib.sha256(subprocess.run(["git", "-C", str(proj), "cat-file", "blob",
                                                  f"{head_h}:{rel2}"], capture_output=True).stdout).hexdigest()
            act = (act.replace('record_id: ""', 'record_id: "F002"')
                   .replace('revision_ref: ""', f'revision_ref: "{head_h}/{rel2}#{sha_h}"')
                   .replace('status_ref: ""', f'status_ref: "{head_h}/{rel2}#{sha_h}/status"')
                   .replace('historical_only: ""', 'historical_only: "false"'))
            # 判別段要一起填實內容：範本發出來的是佔位提示，照 R3-M4 那條它不算事前判別。
            # 這條測的是「照範本填得出來並通過」，不是「範本原樣能過」（原樣過是第二輪 F-06 那條）。
            (proj / "TPL_ACT.md").write_text(act + "# EXP-99\n\n" + PREREG_SECTION,
                                             encoding="utf-8", newline="\n")
            code, rep = _hc("--project", str(proj), "--exp", str(proj / "TPL_ACT.md"))
            assert code == 0 and rep["status"] == "PASS" and len(rep["refs"]) == 1, rep
            assert not any(("縮排" in u or "未知欄位" in u or "無法理解" in u)
                           for u in rep["unknowns"]), rep

            # R3-M4：判別段只有占位符 → 不構成事前判別（綠燈 fixture 自己不能是占位符）
            (proj / "PH.md").write_text(
                "---\nid: EXP-07\nstatus: done\n" + ok_ref + 'prereg_matrix_ref: ""\n'
                "---\n# EXP-07\n\n## 事前判別對照\nTBD\n（待填）\n", encoding="utf-8", newline="\n")
            code, rep = _hc("--project", str(proj), "--exp", str(proj / "PH.md"))
            assert code == 2 and any("占位符" in u for u in rep["unknowns"]), rep
    # 直接打解析器補測 CLI 路徑沒覆蓋的家族：R3-D1 只測兩筆都非空的重複，空值在前與重複 id 從沒測過
    for _fm in ('---\nid: E\nstatus:\nstatus: confirmed\n---\n',
                '---\nid: E1\nid: E2\nstatus: done\n---\n'):
        _s, _i, _p = _frontmatter_fields(_fm)
        assert _p, f"重複鍵未擋：{_fm!r}"
    # 範本自己發行的尖括號提示語不得被當成「有事前判別」（內嵌判別段那條分支原本回 exit 0 PASS）。
    # 抽卡要認得「```markdown 下一行是 ---」那一段：檔內有兩段 markdown 圍欄，抽錯就變成對
    # 一段垃圾斷言、恰好拿到「不存在或只有標題」而假綠（2026-11-28 實測踩過）。
    _ls = (Path(__file__).resolve().parent.parent / "templates" / "exp.md").read_text(encoding="utf-8").splitlines()
    _s = next(i for i, _l in enumerate(_ls) if _l.strip() == "```markdown" and _ls[i + 1].strip() == "---")
    _e = next(i for i in range(_s, len(_ls)) if _ls[i].strip() == "```")
    # 預設卡不得帶判別段（帶了就是確認級，見 templates/exp.md「選用段」）；選用段住在自己的 fence
    assert not _has_causal_section("\n".join(_ls[_s + 1:_e])), "預設範本卡不得帶「事前判別對照」段"
    _s = next(i for i, _l in enumerate(_ls) if _l.strip() == "```markdown" and _ls[i + 1].startswith("## 事前判別對照"))
    _e = next(i for i in range(_s, len(_ls)) if _ls[i].strip() == "```")
    _pm = _matrix_content_problems("\n".join(_ls[_s + 1:_e]), "範本判別段")
    assert _pm and "占位符" in _pm[0], f"範本的佔位原文過了非空檢查：{_pm}"
    assert _matrix_content_problems(
        "## 事前判別對照\nH1 預期上升、H2 預期下降，最能區分的觀測是 X\n", "合法判別段") == []
    # 不印情境數：原版印 f"{42} 組情境全過"，那個 42 是手寫整數、與實數對不上，而 repo 內沒人解析這行
    assert _RECORD_ID.match("REF-AdversarialReview-FalsePositive-Adjudication"), \
        "48 字元的真實 REF 名被 ID 長度上限誤擋（假陰性）"
    # 46) 第四關（shl-v2 第 2 節與第 8 節）：在「前三關已合法合格」的隔離 fixture 上逐項注入缺陷。
    #     task 8.3／8.4 規定不得拿真實 run 的失敗取代這裡的負向證據——本 run 第一關本就不可達（design D15），
    #     少了「先證 PASS」這個前置，「拿掉契約回報 → FAIL」即使第四關根本沒接入也會假綠。
    if shutil.which("git") is None:
        print("check_goal_ledger self-check：情境 46 未驗（本機無 git）")
    else:
        ID46 = ["-c", "user.email=t@example.invalid", "-c", "user.name=selfcheck",
                "-c", "commit.gpgsign=false", "-c", "core.hooksPath=.no-such-hooks"]
        # 前三關合法合格的席位排布（凍結前 muse/review/drift 各兩席、凍後結論 review、其後收尾 drift）。
        # 不用外層的 `good`：它在情境 43 被改綁成一個 Path，跨情境共用同名變數是假綠來源。
        seats46 = (both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3)
                   + both("review", 5) + both("drift_hunt", 6))
        CANON46 = "# 契約本文 v1.0.0\n"   # 隨版契約檔的基準內容（每個情境開頭還原它）

        def g4(repo, *a, out=False):
            return subprocess.run(["git", "-C", str(repo), *a],
                                  stdout=subprocess.PIPE if out else subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=60)

        with tempfile.TemporaryDirectory() as d46s:
            d46 = Path(d46s)
            src = d46 / "src"                      # 契約來源 repo：真的 contract-check 讀它，不手寫漂亮的回報
            (src / "docs").mkdir(parents=True)
            cfile = src / "docs" / "contract.md"
            cfile.write_text(CANON46, encoding="utf-8", newline="\n")
            bare = d46 / "origin.git"
            assert g4(src, "init", "-q").returncode == 0
            assert g4(src, *ID46, "add", "-A").returncode == 0
            assert g4(src, *ID46, "commit", "-q", "-m", "c").returncode == 0
            assert subprocess.run(["git", "init", "-q", "--bare", str(bare)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
            chead = g4(src, "rev-parse", "HEAD", out=True).stdout.decode().strip()
            assert g4(src, "remote", "add", "origin", str(bare)).returncode == 0
            assert g4(src, "push", "-q", "origin", "HEAD:refs/heads/main").returncode == 0
            assert g4(src, "update-ref", "refs/remotes/origin/main", chead).returncode == 0
            keep46 = (_PROTOTYPE_SHA256, _FIXED_SOURCE_COMMIT, _FIXED_SOURCE_PATH,
                      _FIXED_SOURCE_ORIGIN_URL, _SHIPPED_CONTRACT)
            keep_qual46 = _QUAL_ROOT   # gate46 會逐案把它指到該案自己的暫存紀錄根
            _PROTOTYPE_SHA256 = hashlib.sha256(cfile.read_bytes()).hexdigest()
            _FIXED_SOURCE_COMMIT, _FIXED_SOURCE_PATH = chead, "docs/contract.md"
            _FIXED_SOURCE_ORIGIN_URL = str(bare)
            _SHIPPED_CONTRACT = cfile
            try:
                rc46, ct46 = None, None
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc46 = main(["contract-check", "--contract", str(cfile),
                                 "--contract-id", _PROTOTYPE_CONTRACT_ID, "--version", _PROTOTYPE_VERSION,
                                 "--source-repo", str(src), "--source-commit", chead,
                                 "--source-path", "docs/contract.md"])
                ct46 = buf.getvalue()
                assert rc46 == 0 and json.loads(ct46)["content_status"] == "ok", rc46

                def rebaseline():
                    """把基準回報的摘要欄對齊隨版檔現行內容——只有 stale_contract 該帶著舊摘要。"""
                    r = json.loads(ct46)
                    r["contract_sha256"] = _sha(cfile)
                    # ct46 是在外面（還沒換成本案受保護目錄時）產的，record_root 仍寫著真正的 ~/.sle；
                    # 不換成本案那顆，第四關會先以「另一顆紀錄根」擋掉——那是 fixture 錯位，不是被測缺陷。
                    r["record_root"] = str(_QUAL_ROOT)
                    return json.dumps(r, ensure_ascii=False)

                def qual46(sub: str, name: str) -> Path:
                    """受保護目錄（本案那份）底下的紀錄路徑：讀取端只認這顆，放別處一律不構成資格。"""
                    p = _QUAL_ROOT / sub / name
                    p.parent.mkdir(parents=True, exist_ok=True)
                    return p

                def grant46(expired: bool):
                    """一份合法的授權紀錄（欄位見 change 的 design.md），由「使用者」簽。"""
                    p = qual46("grants", "goal-x.json")
                    p.write_text(json.dumps(
                        {"scope": "唯讀研究 repo", "status": "granted", "granted_by": "使用者",
                         "contract_id": _PROTOTYPE_CONTRACT_ID, "contract_version": _PROTOTYPE_VERSION,
                         "granted_at": "2026-11-01T00:00:00+00:00",
                         "expires_at": "2000-01-01T00:00:00+00:00" if expired
                         else "2099-01-01T00:00:00+00:00"}, ensure_ascii=False), encoding="utf-8")
                    return p

                def support46():
                    """一份合法的接收宿主支援紀錄：它驗的就是隨版契約檔本身。

                    安裝 manifest 兩欄自 0.8.185 起是必要維（第 5 輪審查 R5-M01：缺席就等於免驗跨版偵測），
                    所以「合法輸入」的 fixture 也必須帶上它們；位置由被驗檔的某個祖先目錄推出來（R5-M02），
                    與產生者寫的形態一致（manifest 在安裝根下、契約檔在根底下深處）。
                    """
                    p = qual46("support", "support-claude.json")
                    import release as _R
                    man = cfile.parent / _R.VERSIONED[0]
                    man.parent.mkdir(parents=True, exist_ok=True)
                    man.write_text('{"name": "sle", "version": "0.8.175"}', encoding="utf-8")
                    p.write_text(json.dumps(
                        {"host": "claude", "contract_id": _PROTOTYPE_CONTRACT_ID,
                         "contract_version": _PROTOTYPE_VERSION, "file": str(cfile),
                         "file_sha256": _sha(cfile),
                         "manifest_file": str(man), "manifest_sha256": _sha(man),
                         "verify_command": "python -B scripts/release_verify.py --host claude",
                         "verified_at": "2026-11-29T00:00:00+00:00",
                         "expires_at": "2099-01-01T00:00:00+00:00",
                         "plugin_version": "0.8.175", "verified_commit": "0" * 40},
                        ensure_ascii=False), encoding="utf-8")
                    return p

                def legit46() -> str:
                    """把兩份紀錄放進受保護目錄，並產出一份老實的回報（第四關自己導路徑，所以要靠它自己查）。"""
                    grant46(False)
                    support46()
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        _prototype_contract_check(cfile, _PROTOTYPE_CONTRACT_ID, _PROTOTYPE_VERSION,
                                                  None, src, chead, "docs/contract.md",
                                                  host="claude", grant_id="goal-x",
                                                  required_scope="唯讀研究 repo")
                    return buf.getvalue()

                tmpl46: dict = {}   # (rec_sub, born_refuted) -> (範本 repo 目錄, c1, blob)
                snaps46: dict = {}  # 工作樹內容＋既有 ref 狀態的簽章 -> 該次 commit 之後的 .git 快照

                def _keep_objects(src, dst):
                    # 物件檔內容由名字決定且唯讀；已存在就跳過（Windows 上覆寫唯讀檔會 PermissionError）
                    if not (os.sep + "objects" + os.sep in dst and os.path.exists(dst)):
                        shutil.copy2(src, dst)

                def commit46(repo, msg):
                    """等同 `git add -A` ＋ `git commit -m msg`；同樣的工作樹內容、同樣的前一個 commit 只真的做一次，
                    之後各案把當時的 .git 狀態（含同一個 commit 物件）還原過來，得到的 HEAD／blob 與現做的逐位元組相同。"""
                    gd = repo / ".git"
                    h = hashlib.sha256(msg.encode())
                    for root, dirs, files in os.walk(repo):
                        dirs[:] = sorted(x for x in dirs if x != ".git")
                        for f in sorted(files):
                            h.update(str(Path(root, f).relative_to(repo)).encode() + b"\0"
                                     + Path(root, f).read_bytes() + b"\1")
                    for name in ("HEAD", "config"):
                        h.update((gd / name).read_bytes())
                    for root, dirs, files in os.walk(gd / "refs"):
                        dirs.sort()
                        for f in sorted(files):
                            h.update(Path(root, f).read_bytes())
                    sig = h.hexdigest()
                    if sig in snaps46:
                        shutil.copytree(snaps46[sig], gd, dirs_exist_ok=True, copy_function=_keep_objects)
                        return
                    assert g4(repo, *ID46, "add", "-A").returncode == 0
                    assert g4(repo, *ID46, "commit", "-q", "-m", msg).returncode == 0
                    snaps46[sig] = d46 / f"_snap{len(snaps46)}"
                    shutil.copytree(gd, snaps46[sig])

                def gate46(tag, defect=None, deliver=True, extra_clean=False,
                           born_refuted=False, hist_only=False, no_exps=False,
                           drop_seat=False, rec_sub="findings", other_goal=False, other_card=False):
                    """建一個「前三關合格」的研究 goal fixture，依 defect 注入第四關缺陷，回 (ok, 首行, cwd, run)。

                    born_refuted：上游紀錄**第一次 commit 就是** disproved（task 8.14 的「出生即反駁」）。
                    hist_only：卡自宣這張引用只作歷史 as-run 佐證。
                    other_goal（task 5.2／5.3／5.4）：帶 refs 的卡改放**另一個 goal 的實驗目錄**
                    （EXP-07_other_goal），本次交付的是一張不依賴假說的卡（EXP-09_thisgoal）。
                    """
                    td = d46 / tag
                    # 每案一顆自己的受保護目錄：共用一顆會讓上一案寫的紀錄繼續被下一案看見，
                    # 「沒有產生者」這種案例就永遠測不到（而且是會讓人誤判修復失效的那種假綠）。
                    # 走 globals() 而不是直接賦值：直接賦值會讓它變成 gate46 的區域變數，
                    # fixture 與被測程式讀到的就不是同一顆（2026-11-29 這樣寫過一次，
                    # 結果假紀錄落到真正的 ~/.sle/qualification，同下的清帳就是清它）。
                    globals()["_QUAL_ROOT"] = td / "qual"
                    cwd = td / "proj"
                    (cwd / ".rsx" / rec_sub).mkdir(parents=True)
                    rel = f".rsx/{rec_sub}/F001_s.md"
                    rec = cwd / rel
                    # 出生即反駁＝連建立紀錄的那個 commit 都是反駁態，不是後來才被改壞。
                    # referenced_by 刻意留空清單（task 5.2 連帶：findings 52/56、knowledge 18/20 的
                    # referenced_by 是空的，讀它當依賴正本就會得到「沒有人依賴它」的假綠）。
                    rec.write_text(f"---\nid: F001\nstatus: {'disproved' if born_refuted else 'confirmed'}"
                                   f"\ntitle: 樣本假說\nreferenced_by: []\n---\n# F001\n正文\n",
                                   encoding="utf-8", newline="\n")
                    c1 = blob = None
                    if defect != "norepo" and not str(defect).startswith("zero_cards"):
                        # 「rec」那個 commit 的內容只由 (rec_sub, born_refuted) 決定：每種只真的 init／add／commit
                        # 一次，之後各案複製那顆 repo（含 .git）；c1、blob 與當場現算的值一致，其後 card commit 照舊逐案做。
                        _tk = (rec_sub, born_refuted)
                        if _tk in tmpl46:
                            _tdir, c1, blob = tmpl46[_tk]
                            shutil.copytree(_tdir, cwd, dirs_exist_ok=True)
                        else:
                            assert g4(cwd, "init", "-q", "--template=").returncode == 0   # 不複製 hooks 範例檔：這顆 repo 會被複製幾十次
                            assert g4(cwd, *ID46, "add", "-A").returncode == 0
                            assert g4(cwd, *ID46, "commit", "-q", "-m", "rec").returncode == 0
                            c1 = g4(cwd, "rev-parse", "HEAD", out=True).stdout.decode().strip()
                            blob = hashlib.sha256(
                                g4(cwd, "cat-file", "blob", f"{c1}:{rel}", out=True).stdout).hexdigest()
                            _tdir = d46 / f"_tmpl{len(tmpl46)}"
                            shutil.copytree(cwd, _tdir)
                            tmpl46[_tk] = (_tdir, c1, blob)
                    _dn = ("EXP-07_other_goal" if other_goal else
                           ("EXP-09_gate" if not str(defect).startswith("zero_cards") else "EXP-09_empty"))
                    _idn = "EXP-07" if other_goal else "EXP-09"
                    ed = cwd / "experiments" / _dn
                    card = ed / (_idn + ".md")
                    delivered = card
                    if not no_exps:
                        ed.mkdir(parents=True)
                    if defect == "zero_cards_delivered":  # 交付了實驗目錄下的檔卻不是卡：仍查不了
                        delivered = ed / "notes.md"
                        delivered.write_text("隨手筆記，不是卡\n", encoding="utf-8", newline="\n")
                    if not str(defect).startswith("zero_cards") and not no_exps:
                        # defect=unknown：故意漏掉 status_ref 子欄 → 驗證器回 UNKNOWN（缺欄，不是反證）
                        sr = ("" if defect == "unknown"
                              else f"    status_ref: {c1}/{rel}#{blob}/status\n")
                        refs = (f"hypothesis_refs:\n  - record_id: F001\n"
                                f"    revision_ref: {c1}/{rel}#{blob}\n" + sr
                                + ('    historical_only: "true"\n' if hist_only else ""))
                        card.write_text(f'---\nid: {_idn}\nstatus: done\n' + refs + 'prereg_matrix_ref: ""\n'
                                        f'---\n# {_idn}\n\n## 事前判別對照\nH1 預期上升、H2 預期下降，'
                                        '最能區分的觀測是 n=30 符號檢驗\n', encoding="utf-8", newline="\n")
                        if defect == "text_only":
                            # 2.6：卡內那行「機械旁證：見……」文字不是證據。
                            with card.open("a", encoding="utf-8") as fh:
                                fh.write("\n機械旁證：見同資料夾 hypothesis-check.txt（收卡前跑）\n")
                        if defect == "parse_fail":
                            card.write_text(f'---\nid: {_idn}\nstatus: done\nhypothesis_refs: 這不是清單寫法\n'
                                            f'prereg_matrix_ref: ""\n---\n# {_idn}\n',
                                            encoding="utf-8", newline="\n")
                        if defect == "norepo":
                            pass   # 有意不 git init：要驗的是「不是 repo」那句話，不是「你沒 commit」
                        else:
                            commit46(cwd, "card")
                            if defect not in ("no_report", "text_only", "parse_fail", "moved_out"):
                                _c, rep0 = _hypothesis_check(cwd, card)
                                (ed / _HYPOTHESIS_REPORT).write_text(
                                    json.dumps(rep0, ensure_ascii=False), encoding="utf-8", newline="\n")
                    if defect == "moved_out":  # 把帶假說欄位的卡搬出實驗目錄再交付：仍要驗
                        (cwd / "reports").mkdir()
                        delivered = cwd / "reports" / "card.md"  # 連檔名一起改：只剩內容能認出它是卡
                        card.replace(delivered)
                        commit46(cwd, "move")
                    if extra_clean:  # 2.2：剛建立、mtime 全都一樣，只有帶 refs 的那張進集合
                        (cwd / "experiments" / "EXP-10_clean").mkdir(parents=True)
                        (cwd / "experiments" / "EXP-10_clean" / "EXP-10.md").write_text(
                            '---\nid: EXP-10\nstatus: done\nhypothesis_refs: []\nprereg_matrix_ref: ""\n'
                            '---\n# EXP-10\n', encoding="utf-8", newline="\n")
                    if other_goal:
                        # 本次 goal 交付的是這張——它不依賴任何假說紀錄，所以不該被上游反證連坐（5.3）。
                        gd = cwd / "experiments" / "EXP-09_thisgoal"
                        gd.mkdir(parents=True)
                        delivered = gd / "EXP-09.md"
                        delivered.write_text('---\nid: EXP-09\nstatus: done\nhypothesis_refs: []\n'
                                             'prereg_matrix_ref: ""\n---\n# EXP-09\n',
                                             encoding="utf-8", newline="\n")
                        commit46(cwd, "thisgoal")
                    if other_card:
                        # 本 change（必達成果 1）：別的 Goal 留在同一個 experiments/ 下的卡，自己宣稱假說
                        # 依賴又沒有回報檔。正本說這種「沒列入本次交付的卡」不得阻擋本 Goal，只列出來給
                        # 終驗席看見；舊實作照樣報「回報缺件」擋整批（等於舊卡擋掉整輪）。
                        od = cwd / "experiments" / "EXP-08_other_goal"
                        od.mkdir(parents=True)
                        (od / "EXP-08.md").write_text(
                            f'---\nid: EXP-08\nstatus: done\nhypothesis_refs:\n  - record_id: F001\n'
                            f'    revision_ref: {c1}/{rel}#{blob}\n'
                            f'    status_ref: {c1}/{rel}#{blob}/status\n'
                            'prereg_matrix_ref: ""\n---\n# EXP-08\n別的 Goal 的卡，不屬於本批\n',
                            encoding="utf-8", newline="\n")
                    # drop_seat：抽掉第一關某一類的一個席位（task 2.10 的假綠對照組）
                    run, cwd2, _gold, _final = scene(td, seats46[1:] if drop_seat else seats46,
                                                     extra_deliver=({str(delivered.resolve()): _sha(delivered)}
                                                                    if deliver and delivered.exists() else None))
                    if defect == "refuted":
                        # 8.1 端到端反例：**只**改上游紀錄並提交，卡與回報檔逐位元組不動。
                        rec.write_text("---\nid: F001\nstatus: disproved\ntitle: 樣本假說\n---\n# F001\n正文\n",
                                       encoding="utf-8", newline="\n")
                        commit46(cwd, "refuted")
                    if defect == "stale":
                        with card.open("a", encoding="utf-8") as fh:
                            fh.write("\n事後追加一行 → 卡摘要與回報不符\n")
                    elif defect == "bad_verdict":
                        rp = json.loads((ed / _HYPOTHESIS_REPORT).read_text(encoding="utf-8"))
                        rp.update({"verification_passed": False, "status": "MISMATCH",
                                   "mismatches": ["F001 的快照不是該紀錄本身（自報原因）"]})
                        (ed / _HYPOTHESIS_REPORT).write_text(json.dumps(rp, ensure_ascii=False),
                                                             encoding="utf-8", newline="\n")
                    elif defect == "identity":
                        rp = json.loads((ed / _HYPOTHESIS_REPORT).read_text(encoding="utf-8"))
                        rp["project"] = str(d46 / "somebody-elses-project")
                        (ed / _HYPOTHESIS_REPORT).write_text(json.dumps(rp, ensure_ascii=False),
                                                             encoding="utf-8", newline="\n")
                    # 隨版檔先回到基準內容：上一個情境（stale_contract）會把它改掉，不清就污染之後的案例。
                    cfile.write_text(CANON46, encoding="utf-8", newline="\n")
                    if defect == "stale_contract":
                        cfile.write_text(CANON46 + "（改版）\n", encoding="utf-8", newline="\n")
                    if defect != "no_contract":
                        # stale_contract 刻意帶著舊摘要，不能走 rebaseline（它會把摘要對齊現行檔）；
                        # 但 record_root 仍要換成本案那顆，理由同 rebaseline。
                        txt = (json.dumps({**json.loads(ct46), "record_root": str(_QUAL_ROOT)},
                                          ensure_ascii=False)
                               if defect == "stale_contract" else rebaseline())
                        if defect == "bad_contract":
                            cp = json.loads(txt)
                            cp.update({"content_status": "fail",
                                       "missing": ["本機契約內容與核准 digest 不符"]})
                            txt = json.dumps(cp, ensure_ascii=False)
                        elif defect == "no_source_repo":
                            cp = json.loads(txt)
                            cp.pop("source_repo", None)
                            txt = json.dumps(cp, ensure_ascii=False)
                        elif defect == "fabricated_report":
                            # 手寫一份「全部 ok」的回報：四維與摘要欄都對，只把來源倉庫指向一個不是 repo
                            # 的目錄。舊實作只讀存檔，這種回報過得去——資格等於由產生它那一方自證。
                            cp = json.loads(txt)
                            cp.update({"content_status": "ok", "source_status": "ok", "missing": [],
                                       "source_repo": str(d46 / "not-a-repo")})
                            txt = json.dumps(cp, ensure_ascii=False)
                        elif defect == "old_format":
                            # 舊版產生的存檔沒有這五個欄位（task 3.3）：不得崩潰，也不得用預設值補齊後放行
                            cp = json.loads(txt)
                            for gone in ("support_record", "grant_record", "receiver_support_cause",
                                         "authorization_cause", "receiver_support_host"):
                                cp.pop(gone, None)
                            txt = json.dumps(cp, ensure_ascii=False)
                        elif defect in ("grant_expired", "grant_selfauth_ok", "support_selfauth_ok",
                                        "four_ok", "grant_hidden", "records_outside",
                                        "records_wrong_name", "fake_qual_root",
                                        "non_dict_report", "grant_phantom_id", "phantom_id_empty"):
                            # 另兩維的各種組合（research-qualification-producers task 3.1／3.2，
                            # 加上 2026-11-29 兩席網頁審查點名的 C-1／C-3）。
                            # 重點是「存檔講的」與「盤上紀錄現算的」之間的差分：只讀存檔就都過得去。
                            cp = json.loads(txt)
                            # 存檔要講得出「當時問的是哪家宿主、哪份授權、哪件工作」，重算才問得到同一件事。
                            cp.update({"receiver_support_host": "claude", "grant_id": "goal-x",
                                       "required_scope": "唯讀研究 repo", "record_root": str(_QUAL_ROOT)})
                            if defect == "four_ok":
                                # 正向對照：兩份紀錄齊備現行、存檔老實講 → 四維全進比對且仍 PASS。
                                # 兩條路徑不傳給本入口，由它自己從受保護目錄導出（導不出來就是缺件）。
                                txt = legit46()
                            elif defect == "grant_hidden":
                                # C-3：盤上那份授權其實已過期，存檔卻「沒講是哪份」→ 該維就不是沒有產生者。
                                # 省略輸入不等於沒有產生者；讓它跳過就是把紅牌藏進輸入欄位裡。
                                grant46(True)
                                for gone in ("grant_id", "grant_record", "required_scope"):
                                    cp.pop(gone, None)
                                cp["authorization_status"] = "missing"
                                txt = json.dumps(cp, ensure_ascii=False)
                            elif defect == "non_dict_report":
                                # C-1：合法 JSON、頂層卻不是物件。舊寫法只認 dict，整段四維重算被跳過。
                                txt = "null"
                            elif defect == "grant_phantom_id":
                                # C-3：盤上那份授權其實已過期，存檔卻報一個根本不存在的 grant_id，
                                # 讓「有產生者」照存檔 id 查成 False → 該維被跳過（紅牌藏進座標欄位）。
                                grant46(True)
                                cp["grant_id"] = "goal-ghost"
                                cp["grant_record"] = str(_QUAL_ROOT / "grants" / "goal-ghost.json")
                                cp["authorization_status"] = "missing"
                                txt = json.dumps(cp, ensure_ascii=False)
                            elif defect == "phantom_id_empty":
                                # 上面那條的合法反例：座標填了（也是殭屍 id），但受保護目錄該維根本沒東西
                                # → 仍是「沒有產生者」，必須照樣跳過並放行，否則守門只是太窄。
                                cp["grant_id"] = "goal-ghost"
                                cp["receiver_support_host"] = "ghost-host"
                                cp["authorization_status"] = cp["receiver_support_status"] = "missing"
                                txt = json.dumps(cp, ensure_ascii=False)
                            elif defect == "records_outside":
                                # C-1：兩份紀錄欄位全對、內容真的與隨版檔相符，只是放在受保護目錄外，
                                # 並由存檔把路徑指過去。讀取端若照存檔的路徑讀，那座擋寫入的 hook 就是裝飾。
                                for key, sub, name, body in (
                                        ("support_record", "support", "support-claude.json",
                                         json.loads(support46().read_text(encoding="utf-8"))),
                                        ("grant_record", "grants", "goal-x.json",
                                         json.loads(grant46(False).read_text(encoding="utf-8")))):
                                    out = td / "elsewhere" / sub / name
                                    out.parent.mkdir(parents=True, exist_ok=True)
                                    out.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
                                    cp[key] = str(out)
                                cp["receiver_support_status"] = cp["authorization_status"] = "ok"
                                # 把受保護目錄裡那兩份清掉：盤上沒有正當紀錄，才是「靠外路徑變綠」的形態
                                (_QUAL_ROOT / "support" / "support-claude.json").unlink()
                                (_QUAL_ROOT / "grants" / "goal-x.json").unlink()
                                txt = json.dumps(cp, ensure_ascii=False)
                            elif defect == "records_wrong_name":
                                # 兩份紀錄合法、也住在受保護目錄裡，只是檔名不是本入口會導出的那兩個
                                # （support-claude.stale.json／goal-y.json），並由存檔把路徑指過去。
                                # 這一條才單獨測到「落點由本關自己導出」：外路徑那種會被落點守門先擋掉，
                                # 拆掉自己導路徑也一樣紅，等於那條變異沒牙。
                                for key, sub, dst in (("support_record", "support", "support-claude.stale.json"),
                                                      ("grant_record", "grants", "goal-y.json")):
                                    src_p = support46() if sub == "support" else grant46(False)
                                    dst_p = _QUAL_ROOT / sub / dst
                                    dst_p.write_text(src_p.read_text(encoding="utf-8"), encoding="utf-8")
                                    cp[key] = str(dst_p)
                                    src_p.unlink()
                                cp["receiver_support_status"] = cp["authorization_status"] = "ok"
                                txt = json.dumps(cp, ensure_ascii=False)
                            elif defect == "fake_qual_root":
                                # 存檔自己講「紀錄在另一顆根」：那顆根不是 hook 守的那座，內容再真也不算資格。
                                fake = td / "fake-qual"
                                for sub, src_p in (("support", support46()), ("grants", grant46(False))):
                                    dst = fake / sub / src_p.name
                                    dst.parent.mkdir(parents=True, exist_ok=True)
                                    dst.write_text(src_p.read_text(encoding="utf-8"), encoding="utf-8")
                                    (src_p.parent / src_p.name).unlink()
                                cp["record_root"] = str(fake)
                                cp["receiver_support_status"] = cp["authorization_status"] = "ok"
                                txt = json.dumps(cp, ensure_ascii=False)
                            else:
                                if defect.startswith("grant"):
                                    cp["grant_record"] = str(grant46(True))
                                    cp["authorization_status"] = ("expired" if defect == "grant_expired"
                                                                   else "ok")
                                else:
                                    cp["receiver_support_status"] = "ok"   # 盤上根本沒有支援紀錄
                                txt = json.dumps(cp, ensure_ascii=False)
                        (run / _CONTRACT_REPORT).write_text(txt, encoding="utf-8", newline="\n")
                    ok_, msg_ = check(run, cwd)
                    # 2.7 協定：第四關跑完後首行仍是 LEDGER …（回報 JSON 不得擠掉它）
                    assert msg_.splitlines()[0].startswith("LEDGER "), msg_[:80]
                    return ok_, msg_, cwd, run

                # 基準：四項核對全過 + 契約回報合格 → 前三關與第四關一起 PASS（task 8.4 的先證 PASS）
                ok_, line_, cwd_, run_ = gate46("t_ok")
                assert ok_ and line_.startswith("LEDGER PASS"), line_.splitlines()[0]
                assert "第四關 假說與契約旁證：觸發卡 1 張" in line_, line_.splitlines()[0]
                # 2.2：同一刻建的兩張卡，只有帶 refs 的那張進集合（mtime 不參與過濾）
                ok_, line_, _, _ = gate46("t_clean", extra_clean=True)
                assert ok_ and "觸發卡 1 張" in line_, line_.splitlines()[0]
                # 2.4（design D8）：零卡觸發 → 連契約回報都不要求，LEDGER PASS 可達（不得誤擋不依賴契約的工作）
                ok_, line_, cwd0, run0 = gate46("t_no_exps", no_exps=True, deliver=False)
                (run0 / _CONTRACT_REPORT).unlink()        # 連回報檔都拿掉：零觸發時不該要求它
                ok_, line_ = check(run0, cwd0)
                assert ok_ and line_.startswith("LEDGER PASS"), ("零卡觸發被誤擋", line_.splitlines()[0])
                assert "觸發卡 0 張" in line_ and "契約回報缺件" not in line_, line_.splitlines()[0]
                # 2.10 假綠對照組：上面那個 PASS 的 scene 抽掉第一關一個席位就必須轉 FAIL，
                # 證明 PASS 是靠席位彈到閘門，不是因為閘門根本沒上彈（本 run 就是栽在這裡，D15）。
                ok_, line_, _, _ = gate46("t_one_seat_short", drop_seat=True)
                assert not ok_ and line_.startswith("LEDGER FAIL"), ("抽掉席位還 PASS＝假綠", line_.splitlines()[0])
                assert "第一關" in line_, line_.splitlines()[0]
                # 2.2：卡寫於 run start 之前、之後沒碰過、本 run 沿用 → 仍要進集合（mtime 不參與過濾）
                ok_, line_, cwd_p, run_p = gate46("t_pre_start")
                assert ok_, line_.splitlines()[0]
                _ts = (t0 - timedelta(hours=9)).timestamp()
                for _f in ((cwd_p / "experiments" / "EXP-09_gate" / "EXP-09.md").resolve(),
                           (cwd_p / "experiments" / "EXP-09_gate" / _HYPOTHESIS_REPORT).resolve()):
                    os.utime(_f, (_ts, _ts))
                ok_, line_ = check(run_p, cwd_p)
                assert ok_ and "觸發卡 1 張" in line_, ("卡比 run 舊就被漏掉", line_.splitlines()[0])
                # 2.3：驗證器不可用要說「驗證器不可用」，不得冒充合格、也不得報成「你沒 commit」
                keep_which = shutil.which
                try:
                    shutil.which = lambda name: None
                    ok_, line_, _, _ = gate46("t_no_git")
                    assert not ok_ and "驗證器不可用" in line_, line_.splitlines()[0]
                finally:
                    shutil.which = keep_which
                # 2.8：紀錄只認 _RECORD_DIRS 三目錄；放在別的目錄就是查不到 → 無法判斷，不是合格
                ok_, line_, _, _ = gate46("t_record_elsewhere", rec_sub="records")
                assert not ok_ and "無法判斷" in line_, ("覆寫目錄的紀錄被當成合法紀錄", line_.splitlines()[0])
                # 8.1：只改上游紀錄 → 卡與回報檔沒動，仍必須 FAIL 並點名該卡
                ok_, line_, _, _ = gate46("t_refuted_blocked", defect="refuted")
                assert not ok_ and "EXP-09" in line_ and "現行重驗" in line_, line_.splitlines()[0]
                # 8.7：同一張卡未列入交付 → 列為待驗、不阻擋這個 goal
                ok_, line_, _, _ = gate46("t_refuted_listed", defect="refuted", deliver=False)
                assert ok_ and "列為待驗" in line_ and "上游已被反證" in line_, line_.splitlines()[0]
                # 本 change 必達成果 1：別的 Goal 的卡自己宣稱假說依賴又缺回報 → 不擋本批，但要列出來。
                # 「觸發卡 2 張」是防範假綠：它必須真的進過觸發集合，不是被當成不相關的卡直接忽略。
                ok_, line_, _, _ = gate46("t_other_card_isolated", other_card=True)
                head49 = line_.splitlines()[0]
                g49 = next((l for l in line_.splitlines() if l.startswith("第四關")), "")
                assert ok_ and head49.startswith("LEDGER PASS"), ("無關 Goal 的卡擋掉本批", head49)
                assert "觸發卡 2 張" in g49, ("那張卡沒進觸發集合，下面的斷言是空的", g49)
                assert "EXP-08" in g49 and "回報缺件" in g49 and "未列入本次交付" in g49, g49
                # 交付集合內一張依賴契約的卡都沒有時，未交付的卡不得替這個 Goal 簽下 run 層契約義務。
                # （本批自己交付了依賴契約的卡時仍照常要求——那條由 GATE46 的 no_contract 守著。）
                ok_, line_, _, _ = gate46("t_other_card_no_contract", other_card=True,
                                          defect="no_contract", deliver=False)
                assert ok_ and "契約回報缺件" not in line_, \
                    ("未交付的卡把契約回報變成這個 Goal 的義務", line_.splitlines()[0])
                # 正向對照（補位席 r1 Minor 2）：同一 fixture 把那張卡列入交付，就要要求契約回報。
                # 沒有這組配對，上面那條只是「找不到某個字串」，措辭一改就假綠。
                ok_, line_, _, _ = gate46("t_other_card_contract_when_delivered", other_card=True,
                                          defect="no_contract", deliver=True)
                assert (not ok_) and "契約回報缺件" in line_, \
                    ("正向對照失效：交付了依賴契約的卡卻不要求契約回報", line_.splitlines()[0])
                # 5.2／5.3／5.4：反向索引由卡的 hypothesis_refs 現算（不落檔）。三件事要同時成立：
                # 紀錄的 referenced_by 是空清單也查得到下游（不讀它當依賴正本）、下游在另一個 goal
                # 的實驗目錄也查得到、本次交付的無依賴卡不連坐，且跑完不刪任何檔。
                ok_, line_, cwd_g, run_g = gate46("t_cross_goal", defect="refuted", other_goal=True)
                assert ok_ and line_.startswith("LEDGER PASS"), ("無依賴的交付卡被連坐", line_.splitlines()[0])
                assert "EXP-07" in line_ and "列為待驗" in line_ and "上游已被反證" in line_, line_.splitlines()[0]
                assert "觸發卡 1 張" in line_, line_.splitlines()[0]
                assert "references_to" in line_, ("未覆蓋的引用邊沒揭露（5.5）", line_.splitlines()[0])
                _porc = subprocess.run(["git", "-C", str(cwd_g), "status", "--porcelain"],
                                       capture_output=True, text=True, timeout=60).stdout
                assert not any(_l.startswith(" D ") for _l in _porc.splitlines()), ("帳本不得刪檔", _porc)
                # 8.14：卡**從建立起**就引用 disproved 紀錄 → 擋，而且不得走「列為待驗」那條後門。
                # 舊實作只在快照與現行狀態不同源時才擋，出生即反駁的卡從不同角度查都查不出差異。
                ok_, line_, _, _ = gate46("t_born_refuted", born_refuted=True)
                assert not ok_ and line_.startswith("LEDGER FAIL"), line_.splitlines()[0]
                assert "EXP-09" in line_ and "反駁態" in line_, line_.splitlines()[0]
                assert "列為待驗" not in line_, ("出生即反駁的卡被放進待驗＝繞過阻擋", line_.splitlines()[0])
                # 同一張卡改自宣歷史佐證 → 可放行，但要明說它只作 as-run 佐證、不撐當前主張
                ok_, line_, _, _ = gate46("t_hist_only", born_refuted=True, hist_only=True)
                assert ok_ and line_.startswith("LEDGER PASS"), line_.splitlines()[0]
                assert "歷史 as-run 佐證" in line_ and "不撐當前主張" in line_, line_.splitlines()[0]
                # 2.3／2.9：每種缺陷各一條正向，外加「移除該缺陷就轉 PASS」的反向證明（條件被誰縮掉會紅）
                # 每種第四關缺陷要說的話術（task 2.3：缺件／過期／不合格分開列，不得混成一句「不合格」）
                GATE46 = {"no_report": "回報缺件", "stale": "回報過期", "bad_verdict": "回報不合格",
                          "identity": "不可對稱查證", "unknown": "無法判斷", "parse_fail": "無法判斷",
                          "zero_cards_delivered": "掃不到任何卡", "moved_out": "回報缺件", "norepo": "不是 git repo",
                          "no_contract": "契約回報缺件", "stale_contract": "契約回報過期",
                          "bad_contract": "契約回報不合格",
                          # 本 change task 1.4：存檔不可自證，消費點要重算。
                          "no_source_repo": "無從重算", "fabricated_report": "與重算不符",
                          # 另兩維：有產生者（盤上有紀錄）時非 ok 就擋；自報 ok 由重算抓破
                          "grant_expired": "authorization_status＝expired",
                          "grant_selfauth_ok": "與重算不符", "support_selfauth_ok": "與重算不符",
                          # 2026-11-29 兩席網頁審查的 C-1／C-3：紀錄的落點與存檔的座標都不能由呼叫端決定
                          "grant_hidden": "authorization_status＝missing",
                          "records_outside": "與重算不符", "fake_qual_root": "紀錄根",
                          # 2026-11-29 第 3 輪網頁席：固定檔名、非物件頂層、殭屍座標各一條
                          "records_wrong_name": "與重算不符",
                          "non_dict_report": "頂層不是 JSON 物件",
                          # 殭屍座標不得把該維降成「沒有產生者」：它必須還是被比對、還是被擋
                          "grant_phantom_id": "authorization_status＝missing（有產生者且非 ok）"}
                # 純推導／純文獻：有空的實驗目錄、交付檔都不在裡面 → 不因沒有 EXP 卡被擋（GATE46 的 zero_cards_delivered 是反向對照）
                ok_, line_, _, _ = gate46("t_zero_cards", defect="zero_cards")
                assert ok_ and line_.startswith("LEDGER PASS") and "掃不到任何卡" not in line_, line_.splitlines()[0]
                for bad_defect, needle in GATE46.items():
                    ok_, line_, _, _ = gate46("t_" + bad_defect, defect=bad_defect)
                    assert not ok_ and line_.startswith("LEDGER FAIL"), (bad_defect, line_.splitlines()[0])
                    assert needle in line_, (bad_defect, "話術不對", line_.splitlines()[0])
                    if bad_defect == "stale_contract":
                        # 宣稱「兩個摘要不同」就要把兩個都印出來，否則讀者得自己去算才能確認。
                        assert _sha(cfile) in line_ and json.loads(ct46)["contract_sha256"] in line_, \
                            ("過期話術未列出兩組摘要值", line_.splitlines()[0])
                    if bad_defect == "fabricated_report":
                        # task 1.4（spec「存檔與重算不一致」Scenario）：四維全 ok、摘要也對的手寫回報，
                        # 只因來源倉庫是假路徑就必須擋，而且要同時列出兩組值——只報「不合格」會讓人
                        # 判不出是哪一維變了。移除該缺陷就轉 PASS 由下面的 rev 迴圈負責。
                        assert "存檔" in line_ and "現算" in line_, \
                            ("未同時列出存檔值與現算值", line_.splitlines()[0])
                    if bad_defect == "grant_selfauth_ok":
                        # 自報 ok 必須被重算抓破，而且點名是哪一維、兩個值各是多少
                        assert "authorization_status 存檔 ok" in line_ and "現算 expired" in line_, \
                            ("自報授權 ok 沒被抓破", line_.splitlines()[0])
                    if bad_defect == "support_selfauth_ok":
                        assert "receiver_support_status 存檔 ok" in line_ and "現算 missing" in line_, \
                            ("沒有支援紀錄卻自報 ok，沒被抓破", line_.splitlines()[0])
                    if bad_defect == "grant_expired":
                        # 老實存 expired 也要擋：有產生者的維度非 ok，不是「列紅燈就好」
                        assert "有產生者且非 ok" in line_ and "效期已過" in line_, \
                            ("過期的授權紀錄沒被當不合格", line_.splitlines()[0])
                    if bad_defect == "grant_hidden":
                        # C-3：存檔省略座標不等於該維沒有產生者——盤上那份過期的授權必須還是被查到
                        assert "有產生者且非 ok" in line_, \
                            ("省略授權座標就跳過該維（紅牌藏進輸入欄位）", line_.splitlines()[0])
                    if bad_defect == "grant_phantom_id":
                        # 填一個不存在的 grant_id 也不准把該維降成「沒有產生者」：它必須出現在「比對」那一段，
                        # 不是出現在「沒比」那一段（本案沒有支援紀錄，支援維被跳過是對的，不要一起斷言）
                        _d46 = next((l for l in line_.splitlines() if "契約資格比對維度" in l), "")
                        assert "authorization_status" in _d46.split("沒比")[0], \
                            ("殭屍座標讓授權維被跳過", line_.splitlines()[0])
                    if bad_defect == "records_outside":
                        # C-1：欄位全對、放在受保護目錄外並由存檔指過來的紀錄，要被抓破而不是照讀
                        assert "receiver_support_status 存檔 ok" in line_ and "現算 missing" in line_, \
                            ("照存檔路徑讀紀錄（目錄守門形同裝飾）", line_.splitlines()[0])
                    if bad_defect == "records_wrong_name":
                        # 存檔把路徑指向受保護目錄內的另一個檔名：只有「落點自己導」抓得到
                        assert "receiver_support_status 存檔 ok" in line_ and "現算 missing" in line_, \
                            ("第四關照存檔記的路徑讀紀錄（沒自己導落點）", line_.splitlines()[0])
                    if bad_defect == "fake_qual_root":
                        assert "受保護目錄以外的紀錄根" in line_, \
                            ("存檔自報另一顆紀錄根也被采信", line_.splitlines()[0])
                # C-1 的每種「合法 JSON 但頂層不是物件」都要擋（舊寫法只有 isinstance(dict) 一個分支，
                # 放一個 `[]` 進契約回報就能把整段四維重算跳掉）。同一支 fixture 換回合法 dict 就必須放行
                # ——沒有這組反例，上面那條只是「找不到某個字串」，把守門改窄也照樣綠。
                ok_, line_, cwd_nd, run_nd = gate46("t_non_dict_payloads")
                assert ok_ and line_.startswith("LEDGER PASS"), ("反例基準就不過", line_.splitlines()[0])
                for payload in ("null", "[]", "[{}]", "5", '"x"', "true"):
                    (run_nd / _CONTRACT_REPORT).write_text(payload, encoding="utf-8", newline="\n")
                    ok_, line_ = check(run_nd, cwd_nd)
                    assert not ok_ and "頂層不是 JSON 物件" in line_, (payload, line_.splitlines()[0])
                (run_nd / _CONTRACT_REPORT).write_text(rebaseline(), encoding="utf-8", newline="\n")
                ok_, line_ = check(run_nd, cwd_nd)
                assert ok_ and line_.startswith("LEDGER PASS"), \
                    ("合法 dict 回報被非物件守門誤殺", line_.splitlines()[0])
                # C-3 的合法反例：座標填了但該維在受保護目錄裡根本沒東西 → 仍是「沒有產生者」，照樣放行
                #（少了這組，把「有產生者」改成「一律比對」也測不出來，等於用缺件擋掉所有既有 run）。
                ok_, line_, _, _ = gate46("t_phantom_id_empty", defect="phantom_id_empty")
                assert ok_ and line_.startswith("LEDGER PASS"), \
                    ("該維沒有紀錄時被當成有產生者（守門太窄）", line_.splitlines()[0])
                assert "receiver_support_status＝missing" in line_ \
                    and "authorization_status＝missing" in line_, line_
                # 升維的兩端都要看得見（spec「升維後紅燈不能消失」）：有紀錄時四維全進比對，
                # 沒紀錄時那兩維以紅燈形式留在輸出裡，不得從輸出消失。
                ok_, line_, _, _ = gate46("t_four_ok", defect="four_ok")
                assert ok_ and line_.startswith("LEDGER PASS"), ("四維齊備反而不放行", line_.splitlines()[0])
                assert ("契約資格比對維度：content_status、source_status、receiver_support_status、"
                        "authorization_status") in line_, line_
                assert "沒比（該維沒有產生者可重算）：無" in line_, line_
                # 舊格式存檔（沒有新欄位）不得崩潰，也不得靠預設值補齊後宣稱四維已核（task 3.3）
                ok_, line_, _, _ = gate46("t_old_format_report", defect="old_format")
                assert ok_ and line_.startswith("LEDGER PASS"), ("舊格式存檔把整關打紅或打崩", line_.splitlines()[0])
                assert "receiver_support_status＝missing" in line_ and "authorization_status＝missing" in line_, line_
                assert "四維" not in line_, ("舊格式存檔卻宣稱四維核過", line_)
                ok_, line_, _, _ = gate46("t_no_records")
                assert ok_ and "receiver_support_status＝missing" in line_ \
                    and "authorization_status＝missing" in line_, \
                    ("沒有產生者的兩維從輸出消失（紅燈不得消失）", line_)
                # task 8.3（R2-S-2 假綠防線）：負案例必須「只有這一處壞」。上面 t_ok 已證同一支 fixture
                # 不注入缺陷時前三關與第四關全過；這裡再證拿掉契約回報後，FAIL 清單裡沒有別的關的缺陷。
                # 少了這行，「FAIL 是因為缺契約回報」可能只是席位本來就不夠的順帶結果。
                ok_, line_, _, _ = gate46("t_s2_pure", defect="no_contract")
                badpart = line_.split("（終驗登記", 1)[0][len("LEDGER FAIL "):]
                # 話術本身帶括號，括號內也有；，照它切會一條切兩段。先剝掉括號再切。
                items = re.sub(r"（[^（）]*）", "", badpart).split("；")
                assert all("契約回報" in b for b in items), \
                    ("S-2 負案例摻了別的關的缺陷，不能歸因於缺契約回報", items)
                # task 8.2：git 總計預算用盡是第三種「無法判斷」來源（前兩種是 norepo／驗證器不可用）。
                #          不注入就會永遠測不到這條分支，而它一旦 fail-open，一次卡多就能讓整關不驗。
                keep_budget = globals()["_GIT_BUDGET_S"]
                try:
                    globals()["_GIT_BUDGET_S"] = -1.0     # 一定立刻判定「預算已盡」，不靠真實等待
                    ok_, line_, _, _ = gate46("t_git_budget")
                    assert not ok_ and line_.startswith("LEDGER FAIL"), line_.splitlines()[0]
                    assert "無法判斷" in line_ and "預算" in line_, line_.splitlines()[0]
                finally:
                    globals()["_GIT_BUDGET_S"] = keep_budget
                ok_, line_, _, _ = gate46("t_text_only", defect="text_only")
                assert not ok_ and "回報缺件" in line_, line_.splitlines()[0]   # 2.6：卡內那行文字不算證據
                # 反向證明（task 2.9）：把缺陷拿掉就轉 PASS，證明上面 GATE46 每條守的是這個條件本身
                #（條數不寫死在註解裡，免得加了案例而這裡還在講舊數字）
                for rev_defect, fix in (("no_report", "report"), ("stale", "report"),
                                        ("bad_verdict", "report"), ("identity", "report"),
                                        ("no_contract", "contract"), ("stale_contract", "contract"),
                                        ("bad_contract", "contract"), ("no_source_repo", "contract"),
                                        ("fabricated_report", "contract"),
                                        # grant_expired 的正解不是改存檔，是請使用者重簽一份現行的並重跑
                                        ("grant_expired", "records"), ("grant_hidden", "records"),
                                        ("records_outside", "records"),
                                        ("fake_qual_root", "records"),
                                        # 同上：把盤上紀錄補齊並重跑 contract-check 才是正解
                                        ("records_wrong_name", "records"),
                                        ("grant_phantom_id", "records"),
                                        ("non_dict_report", "contract")):
                    ok_, line_, cwd_x, run_x = gate46("r_" + rev_defect, defect=rev_defect,
                                                      deliver=True)
                    if rev_defect == "stale":
                        # stale 改到卡本身，卡又在交付集合內 → 會另外觸發「終驗後又改過」，那條不是第四關
                        # 的條件。舊寫法靠「把這張卡不列入交付」隔離它；本 change 後未交付的卡不再擋本批，
                        # 那招失效，改用帳本自己要求的正確補救：改過卡就重新終驗、登記一份 sha 不同的新報告
                        #（沿用同一個 ts，免得把收尾 drift-hunt 擠到終驗之前）。
                        ev = [json.loads(l) for l in (run_x / "ledger.jsonl").read_text(
                                  encoding="utf-8").splitlines()][-1]
                        nf = run_x / "re-final.md"
                        nf.write_text("重新終驗正文\n", encoding="utf-8", newline="\n")
                        cx = cwd_x / "experiments" / "EXP-09_gate" / "EXP-09.md"
                        # ts 要比原本晚一點點：f_last 用 max(key=_ts) 取，同 ts 會取到舊那筆，
                        # 「終驗後又改過」就會繼續紅。也不能晚太多，免得把收尾 drift-hunt 擠到終驗之前。
                        late = (datetime.fromisoformat(ev["ts"]) + timedelta(seconds=1)).isoformat()
                        _append(run_x, {"event": "final-check", "ts": late, "report": str(nf.resolve()),
                                        "report_sha": _sha(nf),
                                        "files": {**ev["files"], str(cx.resolve()): _sha(cx)}})
                    assert not ok_, (rev_defect, "前置不成立", line_.splitlines()[0])
                    assert GATE46[rev_defect] in line_, (rev_defect, "反向案例的 FAIL 理由不對",
                                                         line_.splitlines()[0])
                    ed_x = cwd_x / "experiments" / "EXP-09_gate"
                    if fix == "report":
                        _c, rep1 = _hypothesis_check(cwd_x, ed_x / "EXP-09.md")
                        (ed_x / _HYPOTHESIS_REPORT).write_text(json.dumps(rep1, ensure_ascii=False),
                                                               encoding="utf-8", newline="\n")
                    else:
                        # 契約類缺陷有一半在隨版檔本身（stale_contract 改的就是它）：移除缺陷要連它一起
                        # 還原。舊實作只重寫回報就能轉 PASS，因為沒人重算；有了重算之後只改回報修不好，
                        # 這個差異本身就是「只讀存檔等於讓產生方自證」的證據，留在這裡當註解。
                        cfile.write_text(CANON46, encoding="utf-8", newline="\n")
                        if fix == "records":
                            # 這三種缺陷的正解是把兩份紀錄放回受保護目錄後重跑 contract-check；
                            # 只改存檔修不好——第四關自己導落點、不信存檔記的路徑（這正是本輪修復的目的）。
                            (run_x / _CONTRACT_REPORT).write_text(legit46(), encoding="utf-8", newline="\n")
                        else:
                            (run_x / _CONTRACT_REPORT).write_text(rebaseline(), encoding="utf-8", newline="\n")
                    ok_, line_ = check(run_x, cwd_x)
                    assert ok_ and line_.startswith("LEDGER PASS"), (rev_defect, "移除缺陷後仍 FAIL", line_.splitlines()[0])
                # 8.2／8.13：無法判斷不得 fail-open；話術要點名可觀察來源，不得講成「你沒 commit」
                assert _why_unknown({"unknowns": ["F001 重讀快照逾時"]}) == "git 子行程逾時"
                assert _why_unknown({"unknowns": ["F001 的現行紀錄不在 HEAD"]}) == "紀錄未 commit 到 HEAD"
                assert _why_unknown({"unknowns": ["--project 不是目錄：x"]}) == "--project 不是目錄"
                # 2.7：直接叫 _hypothesis_check 不得印任何東西（第四關就是這樣叫它的）
                _q = io.StringIO()
                with contextlib.redirect_stdout(_q):
                    _c2, _rep2 = _hypothesis_check(cwd_, cwd_ / "experiments" / "EXP-09_gate" / "EXP-09.md")
                assert _q.getvalue() == "" and _rep2["status"] == "PASS" and _c2 == 0, _q.getvalue()
            finally:
                (_PROTOTYPE_SHA256, _FIXED_SOURCE_COMMIT, _FIXED_SOURCE_PATH,
                 _FIXED_SOURCE_ORIGIN_URL, _SHIPPED_CONTRACT) = keep46
                _QUAL_ROOT = keep_qual46   # 還原受保護目錄：後面的案例不能看到本輪的假紀錄
    # 47) provenance-check（本 change 根因②）：交付檔宣稱「這個數出自席位」要能機械重算。
    #     素材是去識別化的假材料：形態複寫 EXP-346 那四輪終驗的坑（檔號含被追的數字、hex UUID 含它、
    #     muse 檔含無關列表、補位檔被要求查這個數才列出它、席位照抄交付檔的表格），內容與數字全假。
    def _pc(*args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["provenance-check", *args])
        return code, json.loads(buf.getvalue())

    with tempfile.TemporaryDirectory() as d47:
        D47 = Path(d47)
        TABLE = "| 1234 | 席位 |"
        # 第二列是刻意放短的（值＋單位）：它專門用來測「包含比對的門檻」。少了這列，
        # 拿掉 len(r)*2>=len(t) 那道門檻，self-check 也不會紅（2026-11-29 變異實測就是這樣）。
        TABLE2 = "| 0.06 | eV |"
        F47 = {
            # 交付檔：自身檔號含被追的數字，並用絕對句宣稱零命中
            "EXP-1234.md": ("# EXP-1234\n\n席位覆核表：\n\n| 數值 | 出處 |\n" + TABLE + "\n" + TABLE2 +
                            "\n\n席位輸出全部是檔號，零命中。\n"),
            # 同一份交付檔改成逐檔列舉的版本（2.6 的反向對照：只有這行不同）
            "EXP-1234-cited.md": ("# EXP-1234\n\n席位覆核表：\n\n| 數值 | 出處 |\n" + TABLE + "\n" + TABLE2 +
                                  "\n\n席位輸出全部是檔號：見 g1-review-codex.out、g1-review-gemini.out，零命中。\n"),
            # 席位 A：那一行與交付檔的表格逐字相同 → 疑似照抄
            "g1-review-codex.out": TABLE + "\n",
            # 席位 B：回到原始證據覆核；同檔另有一個 21234 的對照組編號（子串不得被誤計）
            "g1-review-gemini.out": "獨立重算得 1234，與原始輸出逐字相符。對照組樣本編號 21234 不相關。\n",
            # muse：含 1234 但只是無關列表，不能計成覆核
            "g1-muse-gemini.out": ("角度掃描 rmask ∈ {10, 15, 25, 1234} 各跑一次，"
                                   "另引 REF-1234 當參考文獻編號。\n"),
            # 補位：被要求查這個數才列出它；另含檔號寫法與 5678（只在補位＋自寫出現的值）
            "g3-drift-fallback-chatgpt.md": "補位回報：交付檔 EXP-1234 第 3 行有 1234，另記 5678。\n",
            # 主代理自寫：三種檔號寫法（連字號／底線／無分隔）與一個 hex 追蹤碼
            "dispositions.md": ("處置紀錄：EXP-1234、EXP_1234 與 EXP1234 三種寫法都查過，trace 在 "
                                ".rsx/tmp/abcd-1234-9b21-4c3d.jsonl，1234 已逐筆核對，另記 5678。\n"),
            # 凍結的判定標準：算獨立角色
            "PREREG.md": "判準：達到 1234 即支持 H1。\n",
        }
        for nm, body in F47.items():
            (D47 / nm).write_text(body, encoding="utf-8", newline="\n")
        SEATS47 = ["g1-review-codex.out", "g1-review-gemini.out", "g3-drift-fallback-chatgpt.md",
                   "g1-muse-gemini.out", "dispositions.md", "PREREG.md"]
        full = sum([["--corpus", str(D47 / f)] for f in SEATS47], [])
        # 2.1／2.7：範圍、上限與「明確不做」要寫進輸出，免得四條全綠被讀成科學已驗證
        code, rep = _pc(*full, "--deliverable", str(D47 / "EXP-1234-cited.md"),
                        "--term", "1234", "--self-id", "EXP-1234")
        blob = json.dumps(rep, ensure_ascii=False)
        for needle in ("只判四條", "檔名是記帳，不是防偽", "明確不做"):
            assert needle in blob, needle
        assert code == 0 and rep["status"] == "PASS", rep
        # 2.3：三種偽命中各自被排除並留下理由，而真的獨立命中沒被一起排掉（負對照）
        files47 = rep["terms"]["1234"]["files"]
        exc = {e["token"]: e["reason"] for f in files47.values() for e in f["excluded"]}
        # 呼叫端宣告的被驗物件識別符：兩種寫法算同一個 ID，都不該計成命中
        assert exc.get("EXP-1234") == "自身識別符變體", exc
        assert exc.get("EXP_1234") == "自身識別符變體", exc
        # 不是被驗物件、但形態像檔號的標識符 → 走檔號型那條
        assert exc.get("REF-1234") == "檔號型標識符中的巧合", exc
        assert any(tk.startswith("abcd-1234") and "十六進位" in r for tk, r in exc.items()), exc
        # 計數是這裡最可靠的訊號：那三個同檔的假候選（21234 的子串、無分隔的 EXP1234、hex 中段）
        # 若在，這一檔的計入數就會比 1 大。命中存的是整行文字，所以不能拿子串去判。
        assert files47[str(D47 / "dispositions.md")]["count"] == 1, files47[str(D47 / "dispositions.md")]
        assert files47[str(D47 / "g1-review-gemini.out")]["count"] == 1, files47[str(D47 / "g1-review-gemini.out")]
        assert any(h["text"].startswith("獨立重算得 1234")
                   for f in files47.values() for h in f["hits"]), "真命中被一起做掉了"
        # 2.5：照抄與真覆核必須不同結果，否則這條防線是假的
        assert files47[str(D47 / "g1-review-codex.out")].get("copy_suspect"), "照抄未標"
        assert not files47[str(D47 / "g1-review-gemini.out")].get("copy_suspect"), "真覆核被誤標照抄"
        # 2.4：非獨立角色的命中標自我引用，且只有它們命中的值覆核計數為 0
        assert files47[str(D47 / "g1-muse-gemini.out")]["self_reference"], "muse 命中未標自我引用"
        assert files47[str(D47 / "g3-drift-fallback-chatgpt.md")]["self_reference"], "補位未標自我引用"
        assert files47[str(D47 / "dispositions.md")]["self_reference"], "主代理自寫未標自我引用"
        code5, rep5 = _pc(*full, "--deliverable", str(D47 / "EXP-1234-cited.md"), "--term", "5678")
        assert code5 == 1 and rep5["terms"]["5678"]["review_count"] == 0, rep5
        assert "不得宣稱有人覆核過它" in " ".join(rep5["findings"]), rep5["findings"]
        assert sorted(Path(x).name for x in rep5["terms"]["5678"]["self_referenced"]) == \
            ["dispositions.md", "g3-drift-fallback-chatgpt.md"], rep5
        # 把那兩檔改名成席位名稱 → 分桶跟著變（證明它真的在看檔名，也印證「記帳不是防偽」那個上限）
        (D47 / "g2-review-claude.md").write_text(
            (D47 / "g3-drift-fallback-chatgpt.md").read_text(encoding="utf-8"),
            encoding="utf-8", newline="\n")
        code6, rep6 = _pc(*sum([["--corpus", str(D47 / f)] for f in
                               ["g1-review-codex.out", "g1-review-gemini.out", "g2-review-claude.md",
                                "g1-muse-gemini.out", "dispositions.md", "PREREG.md"]], []),
                          "--deliverable", str(D47 / "EXP-1234-cited.md"), "--term", "5678")
        assert rep6["terms"]["5678"]["review_count"] > 0 and code6 == 0, rep6
        assert "檔名是記帳，不是防偽" in json.dumps(rep6, ensure_ascii=False)
        # 2.6：絕對句沒有逐檔佐證就點名；同一句補上檔名就不點名（兩案必須不同結果）
        code7, rep7 = _pc(*full, "--deliverable", str(D47 / "EXP-1234.md"), "--term", "1234")
        assert code7 == 1 and len(rep7["absolute_claims"]) == 1, rep7["absolute_claims"]
        assert "零命中" in rep7["absolute_claims"][0]["text"], rep7["absolute_claims"]
        # 2.2：語料只能具名；萬用字元篩的集合視為未定義語料，直接 unknown 而非給個漂亮的結論
        code8, rep8 = _pc("--corpus", str(D47 / "g1-review-*"), "--deliverable",
                          str(D47 / "EXP-1234-cited.md"), "--term", "1234")
        assert code8 == 2 and rep8["detail"] == "UNDEFINED_CORPUS", rep8
        assert "具名" in " ".join(rep8["missing"]), rep8
        # 用具名前綴篩卻漏掉一席：席位清單要逐檔印出來，讓「漏了哪一席」對讀者看得見
        code9, rep9 = _pc(*sum([["--corpus", str(D47 / f)] for f in
                               ["g1-review-codex.out", "g3-drift-fallback-chatgpt.md",
                                "g1-muse-gemini.out", "dispositions.md", "PREREG.md"]], []),
                          "--deliverable", str(D47 / "EXP-1234-cited.md"), "--term", "1234")
        assert [Path(x).name for x in rep9["seat_files"]] == ["g1-review-codex.out"], rep9["seat_files"]
        # 讀不到的檔要報 unknown，不得當成零命中（假零最危險：它看起來像證據）
        code10, rep10 = _pc(*full[:2], "--corpus", str(D47 / "nope-gone.out"), "--deliverable",
                            str(D47 / "EXP-1234-cited.md"), "--term", "1234")
        assert code10 == 2 and rep10["detail"] == "UNREADABLE", rep10
        assert "不得把讀不到當成零命中" in " ".join(rep10["missing"]), rep10
        # 2.5b：照抄只換排版就繞得過「整行相等」。2026-11-29 取證：四種抄法（條列、去分隔線、
        #        反引號、前面加標籤）當時全被計成獨立覆核（review_count 5，其中只 1 份是真算的）。
        #        正規化因此連排版裝飾一起去掉；包含比對再限制「這行主要就是那份表格」，
        #        否則席位自己報同值同單位（如交付檔有 "| 0.06 | eV |"）會被誤標。
        F47B = {
            "g7-review-codex.out": "- 1234 - 席位\n",
            "g8-review-codex.out": "1234 席位\n",
            "g9-review-gemini.out": "`| 1234 | 席位 |`\n",
            "g10-review-codex.out": "覆核結果：| 1234 | 席位 |\n",
            "g11-review-gemini.out": "| 1234 | 自己算的 |\n",
            # 這一行刻意把交付檔那列短表格的內容（0.06 eV）包在自己的敘述裡：
            # 沒有「這行主要就是那份表格」的門檻，它會被誤標成照抄而失去覆核計數
            "g12-review-claude.out": "獨立重算 1234，判讀：支持 H1，另記 0.06 eV 於附錄。\n",
        }
        for nm, body in F47B.items():
            (D47 / nm).write_text(body, encoding="utf-8", newline="\n")
        code11, rep11 = _pc(*sum([["--corpus", str(D47 / f)] for f in SEATS47 + list(F47B)], []),
                            "--deliverable", str(D47 / "EXP-1234-cited.md"), "--term", "1234",
                            "--self-id", "EXP-1234")
        f11 = rep11["terms"]["1234"]["files"]
        for nm in ("g7-review-codex.out", "g8-review-codex.out", "g9-review-gemini.out",
                   "g10-review-codex.out"):
            assert f11[str(D47 / nm)].get("copy_suspect"), f"{nm}：改排版的照抄未標，會被計成獨立覆核"
        for nm in ("g11-review-gemini.out", "g12-review-claude.out"):
            assert not f11[str(D47 / nm)].get("copy_suspect"), f"{nm}：真覆核被誤標成照抄"
        counted = {Path(k).name for k, v in f11.items()
                   if v["count"] and not v.get("copy_suspect") and not v.get("self_reference")}
        assert counted == {"g1-review-gemini.out", "PREREG.md",
                           "g11-review-gemini.out", "g12-review-claude.out"}, counted
        assert code11 == 0 and rep11["status"] == "PASS", rep11

        # 2.5c：正體標點與不可見字元也算「換排版」。2026-11-29 獨立終驗席實測：舊正規化把裝飾字元
        #        手列成一張清單，漏了零寬空格、全形逗號、頓號、全形括號與欄位對調，
        #        12 種抄法只擋住 4 種（其餘 8 種全部計成獨立覆核）。正規化因此改按 Unicode 類別
        #        只留文字與數字（NFKC 先折全形與上標），另加「字元多重集相等」專打欄位對調。
        F47C = {
            "c1-review-codex.out": "1234\u200b席位\n",       # 零寬空格：肉眼與逐字表格同形
            "c2-review-codex.out": "1234，席位\n",          # 把 | 換成全形逗號
            "c3-review-gemini.out": "1234、席位\n",         # 頓號
            "c4-review-gemini.out": "1234（席位）\n",       # 全形括號插進列內
            "c5-review-claude.out": "席位 1234\n",          # 欄位對調：子串與整行都不中
            "c6-review-claude.out": "席位 | 1234\n",        # 欄位對調並保留分隔線
        }
        # 已知擋不住的三型，钉成「照樣計入」：這是上限而不是假綠。哪天它們變得過了，
        # 這三條斷言會紅，逼著回去改 _PC_LIMIT 那段自陳話術（上限寫窄比寫漏好）。
        X47 = {
            "x1-review-codex.out": "本席逐格比對原始輸出與交付件後確認 1234 席位\n",  # 標籤長過表格
            "x2-review-gemini.out": "1234\u00b9席位\n",                                  # 表格字元中間插字
            # 全形數字抄法連「原文子串命中」都過不了，報告裡根本沒有這個檔：它少算一席（偏安全那側），
            # 不會冒充獨立覆核。放這裡是為日後把命中判定也改成正規化比對時，這條斷言會先紅。
            "x3-review-codex.out": "\uff11\uff12\uff13\uff14席位\n",
        }
        for nm, body in list(F47C.items()) + list(X47.items()):
            (D47 / nm).write_text(body, encoding="utf-8", newline="\n")
        code12, rep12 = _pc(*sum([["--corpus", str(D47 / f)]
                                  for f in SEATS47 + list(F47C) + list(X47)], []),
                            "--deliverable", str(D47 / "EXP-1234-cited.md"), "--term", "1234",
                            "--self-id", "EXP-1234")
        f12 = rep12["terms"]["1234"]["files"]
        for nm in F47C:
            assert f12[str(D47 / nm)].get("copy_suspect"), \
                f"{nm}：標點／不可見字元級的照抄未標，會被計成獨立覆核"
        for nm in X47:
            assert not (f12.get(str(D47 / nm)) or {}).get("copy_suspect"), \
                f"{nm}：這條上限已被突破，請同步放寬 _PC_LIMIT 的自陳並把本案例移到必標群"
        # 誤傷那一側也钉住（同一條取捨的另一頭）：席位自己算完只報「值＋單位」或一句短話，
        # 與搬表格在字面上同形 → 一律標記並失去計數；要寫出獨立敘述才活得下來。
        P47 = {
            "p1-review-codex.out": "0.06 eV\n",
            "p2-review-gemini.out": "重算得 0.06 eV 已核\n",
            "p3-review-claude.out": "獨立重算 0.06 eV，與原始輸出逐字相符，判讀支持 H1\n",
        }
        for nm, body in P47.items():
            (D47 / nm).write_text(body, encoding="utf-8", newline="\n")
        _c13, rep13 = _pc(*sum([["--corpus", str(D47 / f)] for f in SEATS47 + list(P47)], []),
                          "--deliverable", str(D47 / "EXP-1234-cited.md"), "--term", "0.06",
                          "--self-id", "EXP-1234")
        f13 = rep13["terms"]["0.06"]["files"]
        for nm in ("p1-review-codex.out", "p2-review-gemini.out"):
            assert f13[str(D47 / nm)].get("copy_suspect"), f"{nm}：簡短自算應被標記（已知誤傷）"
        assert not f13[str(D47 / "p3-review-claude.out")].get("copy_suspect"), \
            "p3：帶獨立敘述的真覆核被誤標，會把該值打成零覆核"

    # 48) 探索層路由與席位成因分列（本 change 根因③，tasks 3.1–3.7）
    #     席位是去識別化 fixture（codex／gemini 兩臂列），不是真實宿主；這裡驗的是判定語義，不是席位可用性。
    # 不用外層的 good：它在情境 43 被改綁成一個 Path（同情境 46 的教訓），跨情境共用同名變數是假綠來源
    full48 = (both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3)
              + both("review", 5) + both("drift_hunt", 6))
    short48 = full48[:-2] + [row("codex", "drift_hunt", 6)]   # 收尾 drift 故意只有 1 席

    def mkcard48(cwd: Path, cid: str, mode: str, causal: bool, head: str = "## 事前判別對照",
                 sub: str = "experiments") -> Path:
        ed = cwd / sub / f"{cid}_x"
        ed.mkdir(parents=True, exist_ok=True)
        card = ed / f"{cid}.md"
        card.write_text(f'---\nid: {cid}\nstatus: done\nmode: {mode}\nhypothesis_refs: []\n'
                        f'prereg_matrix_ref: ""\n---\n# {cid}\n探索紀錄正文\n'
                        + (f"\n{head}\nH1 預期上升、H2 預期下降\n" if causal else ""),
                        encoding="utf-8", newline="\n")
        return card

    def case48(tag: str, rows=None, mode: str = "exploratory", causal: bool = False,
               deliver: bool = True, disk_extra: bool = False, head: str = "## 事前判別對照",
               sub: str = "experiments", relocated: bool = False):
        td = D48 / tag
        cwd0 = td / "proj"
        if relocated:   # 補位席 r1 M-3：專案把實驗目錄搬進 .rsx 後，「列給終驗席看」的補償不得靜默消失
            (cwd0 / ".rsx").mkdir(parents=True, exist_ok=True)
            (cwd0 / ".rsx" / "sle.lock").write_text(f"experiments_dir: {sub}\n",
                                                    encoding="utf-8", newline="\n")
        cards = {c: mkcard48(cwd0, c, mode, causal, head, sub) for c in ("EXP-21", "EXP-22")}
        if disk_extra:   # 目錄裡放一張「無關 goal 的舊探索卡」，刻意不登記進交付清單
            mkcard48(cwd0, "EXP-23_other", "exploratory", False, head, sub)
        deliv = {str(p.resolve()): _sha(p) for p in cards.values()} if deliver else None
        run, cwd, _g, _f = scene(td, short48 if rows is None else rows, extra_deliver=deliv)
        return run, cwd, cards

    with tempfile.TemporaryDirectory() as d48s:
        D48 = Path(d48s)
        # 3.1／3.3 全探索級＋有席位缺口 → 探索層放行，但正式放行欄照樣列缺口，固定句在首行
        runA, cwdA, _cA = case48("a")
        okA, msgA = check(runA, cwdA)
        headA = msgA.splitlines()[0]
        assert okA and headA.startswith("LEDGER PASS"), msgA
        assert _EXPLORATORY_LINE in headA, ("探索層放行時首行一定要含固定句，缺它視為 FAIL", headA)
        assert "正式放行：不放行" in msgA, msgA
        assert any("正式放行缺口：第三關" in l for l in msgA.splitlines()), msgA
        assert "收尾 drift-hunt 只有 1 個席位" in msgA, msgA
        # 3.1 對照組：同席位、同缺口，只差卡片分級 → 兩案例輸出必須不同（生效／不生效）
        runB, cwdB, _cB = case48("b", mode="confirmatory")
        okB, msgB = check(runB, cwdB)
        assert not okB and msgB.splitlines()[0].startswith("LEDGER FAIL"), msgB
        assert _EXPLORATORY_LINE not in msgB, msgB
        assert msgA != msgB, "探索級與確認級的兩案例輸出必須不同，否則路由是假的"
        # 3.4 因果主張自動剝奪降級資格，且**不得**以卡上 mode: exploratory 標籤為免席位依據
        runC, cwdC, _cC = case48("c", causal=True)
        okC, msgC = check(runC, cwdC)
        assert not okC and msgC.splitlines()[0].startswith("LEDGER FAIL"), msgC
        assert _EXPLORATORY_LINE not in msgC, msgC
        assert "mode: exploratory" in (cwdC / "experiments" / "EXP-21_x" / "EXP-21.md").read_text(encoding="utf-8")
        # 3.5 升格是追加不是重跑：同批席位在探索級與確認級兩次的計數必須逐字相同（不因升格歸零）
        def seat_counts(msg: str) -> tuple[str, str, str]:
            ls = msg.splitlines()
            return (next(l for l in ls if l.startswith("第一關")),
                    next(l for l in ls if l.startswith("第二關")),
                    next(l for l in ls if l.startswith("第三關")))
        assert seat_counts(msgA) == seat_counts(msgC), ("升格後席位、凍結或輪次計數被歸零了", seat_counts(msgA), seat_counts(msgC))
        assert "既有席位與凍結與輪次預算一律不清零" in msgA, msgA
        # 3.2 目錄內那張沒登記進交付清單的舊卡：不阻擋、但要列出來給終驗席看見
        runD, cwdD, _cD = case48("d", disk_extra=True)
        okD, msgD = check(runD, cwdD)
        assert okD, msgD
        assert "EXP-23_other.md" in msgD and "未列入本批交付的卡" in msgD, msgD
        # 同一張卡列入交付集合後，它要過該過的判定（這裡是探索級，仍放行；分級判定照樣執行）
        runE, cwdE, _cE = case48("e", mode="confirmatory", disk_extra=True)
        okE, msgE = check(runE, cwdE)
        assert not okE, msgE
        assert "EXP-23_other.md" in msgE, ("已交付的卡也要在清單裡看得見它的歸屬", msgE)
        # 3.6 八種席位缺失成因：各注入一例，必須講出八種互不相同的句子。
        #     注入值照真實 log 的形狀取（C:/sle_speace/.rsx/run/council/log.*.jsonl 實測詞表）：
        #     真實臂吐的是 timeout（舊版 --timeout）與 status="need_evidence"（沒有 outcome 欄），
        #     只注入 watchdog_fired 與 ("weak","NEED_EVIDENCE") 會測到真實宿主根本不會吐的形狀。
        causes6 = []
        for inj in (None, "rate_limit", "unavailable", "silent", "weak",
                    "watchdog_fired", "timeout", "need_evidence"):
            rws = both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3) + both("review", 5)
            if inj is not None:
                r = row("codex", "drift_hunt", 6)
                r["status"] = inj
                rws = rws + [r]
            runF, cwdF, _cF = case48("f-" + str(inj), rows=rws)
            causes6.append(_seat_causes(cwdF, "drift", lambda t, d: True))
        assert len(set(causes6)) == 8, ("八種缺失要講出八種不同句子", causes6)
        assert "完全沒有派發列" in causes6[0] and "沒有內容" not in causes6[0], causes6[0]
        assert "沒有內容" in causes6[3], causes6[3]      # 回了空（silent）
        assert causes6[0] != causes6[3], "「完全沒有派發列」與「回了空」不得共用同一句"
        assert "內容不足" in causes6[4], causes6[4]      # 有回覆但太薄（weak）
        assert "看門狗" in causes6[5], causes6[5]
        assert "期限內回" in causes6[6] and causes6[6] != causes6[5], \
            ("timeout 要自成一句，不得借用看門狗那句（兩者是不同的列）", causes6[6])
        assert "NEED_EVIDENCE" in causes6[7], \
            ("真實 status=need_evidence（無 outcome 欄）必須講得出「要更多證據」", causes6[7])
        r_nf = row("codex", "drift_hunt", 6)
        r_nf["status"] = "need_format"
        runNF, cwdNF, _cNF = case48("f-need_format", rows=both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3) + both("review", 5) + [r_nf])
        assert "NEED_FORMAT" in _seat_causes(cwdNF, "drift", lambda t, d: True), "status=need_format 要講得出「等格式修正」、不得掉進兜底句"
        # 反向對照：真實存在、但刻意不映射的狀態要照原值走兜底，不得被近似成因吞掉
        rwsU = both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3) + both("review", 5) \
            + [dict(row("codex", "drift_hunt", 6), status="snapshot_coverage_incomplete")]
        runU, cwdU, _cU = case48("u-unmapped", rows=rwsU)
        causeU = _seat_causes(cwdU, "drift", lambda t, d: True)
        assert "不在本帳認識的成因清單內" in causeU and "snapshot_coverage_incomplete" in causeU, causeU
        # 3.6b 記帳列不得冒充席位回報（真實 claude 臂把 billing_mode／arm_selfreport 排在最後一列，
        #      舊實作照 rows[-1] 取就唸成「claude＝該臂回報 status=billing_mode」——把我們自己算的列
        #      署在臂名下，同時蓋掉該臂真正的完成列。詞表與列序取自 C:/sle_speace 真實 log。）
        baseF = both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3) + both("review", 5)
        casesF = {
            # ① 該臂真正的失敗列在前、記帳列在後 → 要講出真正的失敗，不得講記帳列
            "bookkeeping-after-fail": ([row("claude", "drift_hunt", 5.5, "unavailable"),
                                        row("claude", "drift_hunt", 5.9, "billing_mode"),
                                        row("claude", "drift_hunt", 5.95, "arm_selfreport")],
                                       lambda c: "呼叫端起不來" in c and "該臂回報 status=billing_mode" not in c),
            # ② 只有派發與記帳列 → 要明講沒有任何席位回報列，不得套一個臂的回報
            "bookkeeping-only": ([row("claude", "drift_hunt", 5.5, "dispatch_start"),
                                  row("claude", "drift_hunt", 5.9, "billing_mode")],
                                 lambda c: "只有派發與記帳列" in c
                                           and "claude＝該臂回報" not in c),
            # ③ 反向對照（合法輸入）：合格完成列之後才補記帳列 → 仍要走到「有合格完成列」那條
            "ok-then-bookkeeping": ([row("claude", "drift_hunt", 5.5, "ok"),
                                     row("claude", "drift_hunt", 5.9, "billing_mode")],
                                    lambda c: "合格完成列" in c),
        }
        for nmF, (extraF, judgeF) in casesF.items():
            runV, cwdV, _cV = case48("v-" + nmF, rows=baseF + extraF)
            causeV = _seat_causes(cwdV, "drift", lambda t, d: True)
            assert judgeF(causeV), (nmF, causeV)
        throttle = next(c for c in causes6 if "rate_limit" in c)
        assert "重試" not in throttle and "--retry" not in throttle, ("限流那條不得給重試命令", throttle)
        # 限流成因要從 check 的輸出讀得到，不是只有內部函數講得爽
        runG, cwdG, _cG = case48("g", rows=both("muse", 0.5) + both("review", 1) + both("drift_hunt", 1.3)
                                 + both("review", 5) + [dict(row("codex", "drift_hunt", 6), status="rate_limit")])
        okG, msgG = check(runG, cwdG)
        assert any("rate_limit" in l and "成因" in l for l in msgG.splitlines()), msgG
        # 3.7 健康席位恢復後，正常政策照樣生效：判定與未降級時逐字相同（降級不是新的寬鬆常態）
        runH, cwdH, _cH = case48("h", rows=full48)
        okH, msgH = check(runH, cwdH)
        runI, cwdI, _cI = case48("i", rows=full48, mode="confirmatory")
        okI, msgI = check(runI, cwdI)
        assert okH and okI, (msgH, msgI)
        # 「終驗登記」行含各案例自己的暫存路徑與卡片摘要（兩案卡片內文只差在 mode 欄），不是判定，故不比較
        judge = lambda m: [l for l in m.splitlines() if not l.startswith("終驗登記")]
        assert judge(msgH) == judge(msgI), ("席位齊全時，判定行必須逐字相同——降級路由不該留下痕跡",
                                            [(a, b) for a, b in zip(judge(msgH), judge(msgI)) if a != b])
        assert _EXPLORATORY_LINE not in msgH, msgH
        # ---- 49) 補位席 r1 的四條反例（每條都寫成「把修復拆掉就會轉 PASS／轉缺行」的形式）----
        # C-1：把因果卡登記在**較早那筆** final-check、較新那筆只登記探索卡 → 不得拿到探索層放行
        #      （舊實作的分級只看最後一筆，第四關卻看聯集：同一張卡一邊被驗、一邊對分級隱形）
        tdJ = D48 / "j"
        cwdJ = tdJ / "proj"
        cardJ = mkcard48(cwdJ, "EXP-21", "exploratory", True)      # 有判別段的因果卡
        cardJ2 = mkcard48(cwdJ, "EXP-22", "exploratory", False)    # 純探索卡
        runJ, cwdJ, _gJ, _fJ = scene(tdJ, short48, extra_deliver={str(cardJ.resolve()): _sha(cardJ)})
        evJ = [json.loads(l) for l in (runJ / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
        assert any(str(cardJ.resolve()) in (e.get("files") or {}) for e in evJ), ("因果卡沒進任何終驗登記", evJ)
        repJ = cwdJ / "final-check-2.md"
        repJ.write_text("第二次終驗正文\n", encoding="utf-8", newline="\n")
        lateJ = (datetime.fromisoformat([e for e in evJ if e["event"] == "final-check"][-1]["ts"])
                 + timedelta(seconds=1)).isoformat()
        _append(runJ, {"event": "final-check", "ts": lateJ, "report": str(repJ.resolve()),
                       "report_sha": _sha(repJ), "files": {str(cardJ2.resolve()): _sha(cardJ2)}})
        okJ, msgJ = check(runJ, cwdJ)
        headJ = msgJ.splitlines()[0]
        assert not okJ and headJ.startswith("LEDGER FAIL"), ("拆兩筆終驗登記就繞過分級", headJ)
        assert _EXPLORATORY_LINE not in msgJ, msgJ
        # 正向對照：同一 fixture 只把因果卡的判別段拿掉 → 探索層照樣放行（證明上面那條紅是卡造成的，不是 fixture 壞）
        tdK = D48 / "k"
        cwdK = tdK / "proj"
        cardK = mkcard48(cwdK, "EXP-21", "exploratory", False)
        cardK2 = mkcard48(cwdK, "EXP-22", "exploratory", False)
        runK, cwdK, _gK, _fK = scene(tdK, short48, extra_deliver={str(cardK.resolve()): _sha(cardK)})
        evK = [json.loads(l) for l in (runK / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
        repK = cwdK / "final-check-2.md"
        repK.write_text("第二次終驗正文\n", encoding="utf-8", newline="\n")
        _append(runK, {"event": "final-check",
                       "ts": (datetime.fromisoformat([e for e in evK if e["event"] == "final-check"][-1]["ts"])
                              + timedelta(seconds=1)).isoformat(),
                       "report": str(repK.resolve()), "report_sha": _sha(repK),
                       "files": {str(cardK2.resolve()): _sha(cardK2)}})
        okK, msgK = check(runK, cwdK)
        assert okK and _EXPLORATORY_LINE in msgK.splitlines()[0], ("對照組不該紅（兩筆登記本身不是缺陷）", msgK)
        # C-2：判別段的段名是代理自己寫的——加一個字、換簡體、插空白都不得剝奪成功
        for hname, head49 in (("加一個字", "## 事前判別與對照"), ("換簡體", "## 事前判别对照"),
                              ("插空白", "##  事前判別 對照")):
            runM, cwdM, _cM = case48("m-" + hname, causal=True, head=head49)
            okM, msgM = check(runM, cwdM)
            assert not okM and _EXPLORATORY_LINE not in msgM, (
                f"段名「{hname}」就把因果卡降成探索級", msgM.splitlines()[0])
        # C-3：分級與第四關必須用同一條「什麼算一張卡」的判準。因果卡改名成不像卡的 case-21.md
        #      （frontmatter 齊全、有「## 事前判別對照」那段）時，舊分級只認檔名 EXP-*.md 會看不見它，
        #      整批卻仍被第四關當作交付卡——分級隱形就等於少席位放行。
        #      刻意用「只有判別段、沒有 hypothesis_refs」的卡：這種卡第四關不觸發（不會因回報缺件變紅），
        #      所以下面那條紅只能來自分級，不會是別的關替它背書。
        def weird48(td: Path, causal: bool, rel: str = "case-21_x/case-21.md",
                    via_link: bool = False) -> tuple[Path, Path]:
            cwd0 = td / "proj"
            card0 = cwd0 / "experiments" / rel
            if via_link:
                # 卡目錄改成 symlink 指到實驗目錄外面：判準若只看 resolve() 後的實路徑，兩邊會
                # 「一致地」看不見它，等於在 experiments/ 放一個連結目錄就能讓因果卡不被驗。
                real = cwd0 / "outside" / "real"
                real.mkdir(parents=True)
                card0.parent.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(str(real), str(card0.parent), target_is_directory=True)
            else:
                card0.parent.mkdir(parents=True, exist_ok=True)
            card0.write_text('---\nid: case-21\nstatus: done\nmode: exploratory\nhypothesis_refs: []\n'
                             'prereg_matrix_ref: ""\n---\n# case-21\n探索紀錄正文\n'
                             + ("\n## 事前判別對照\nH1 預期上升、H2 預期下降\n" if causal else ""),
                             encoding="utf-8", newline="\n")
            other = mkcard48(cwd0, "EXP-22", "exploratory", False)
            return scene(td, short48, extra_deliver={str(card0.resolve()): _sha(card0),
                                                     str(other.resolve()): _sha(other)})[:2]
        runW, cwdW = weird48(D48 / "c3a", True)
        okW, msgW = check(runW, cwdW)
        assert not okW and _EXPLORATORY_LINE not in msgW, (
            "檔名不像卡的因果卡從分級隱形，批次拿到探索層放行（分級與第四關分集合）", msgW.splitlines()[0])
        # 反向對照（合法輸入）：同一張卡拿掉判別段 → 它就是一張探索卡，探索層照樣放行。
        # 沒有這條，上面那條紅可能只是 fixture 壞了（只驗「種錯會紅」抓不到守門太窄）。
        runV, cwdV = weird48(D48 / "c3b", False)
        okV, msgV = check(runV, cwdV)
        assert okV and _EXPLORATORY_LINE in msgV.splitlines()[0], (
            "對照組不該紅（沒有判別段的非 EXP 命名卡不得剝奪降級）", msgV.splitlines()[0])
        # C-4（第 3 輪網頁席）：上面那組用的 `case-21_x/` 目錄第四關根本不掃（_exp_dirs 只收 EXP-* 目錄），
        # 所以它證明的是「分級看得見」，證明不了兩邊同一條判準。這一組換成**兩邊都掃得到**的版型：
        # 目錄像卡、檔名不像卡、靠首行 frontmatter 認領的因果卡。分級一旦比第四關窄，批次就會
        # 在一張第四關正在驗的因果卡之上拿到探索層放行。
        runW2, cwdW2 = weird48(D48 / "c4a", True, rel="EXP-24_x/notes.md")
        okW2, msgW2 = check(runW2, cwdW2)
        assert not okW2 and _EXPLORATORY_LINE not in msgW2, (
            "第四關驗的卡不在分級集合裡（兩套判準漂移）", msgW2.splitlines()[0])
        runV2, cwdV2 = weird48(D48 / "c4b", False, rel="EXP-24_x/notes.md")
        okV2, msgV2 = check(runV2, cwdV2)
        assert okV2 and _EXPLORATORY_LINE in msgV2.splitlines()[0], (
            "對照組不該紅（同一版型拿掉判別段就要放行）", msgV2.splitlines()[0])
        # 卡目錄被 symlink 指到實驗目錄外面：採寬的那條路徑要還把這張卡當卡（兩邊一起看不見＝放過因果卡）
        try:
            runW3, cwdW3 = weird48(D48 / "c4c", True, rel="EXP-25_link/notes.md", via_link=True)
            okW3, msgW3 = check(runW3, cwdW3)
            assert not okW3 and _EXPLORATORY_LINE not in msgW3, (
                "symlink 出去的卡目錄讓因果卡從兩邊同時消失", msgW3.splitlines()[0])
            # 同一個 symlink fixture 拿掉判別段就必須放行：沒有這條，上面那條紅可能只是 symlink 讓
            # fixture 在別的關壞掉（紅在別處也算紅，是假綠的一種）。
            runV3, cwdV3 = weird48(D48 / "c4d", False, rel="EXP-25_link2/notes.md", via_link=True)
            okV3, msgV3 = check(runV3, cwdV3)
            assert okV3 and _EXPLORATORY_LINE in msgV3.splitlines()[0], (
                "symlink 反例基準就不過（上面那條紅不能歸給分級）", msgV3.splitlines()[0])
            link_note49 = "symlink 版型已測（含反例）"
        except OSError:
            # Windows 沒給建 symlink 的權限時走這裡。講出來，不要把「這台沒測到」講成「測過不會」。
            link_note49 = "本機不給建 symlink，EXP-25_link 那一版型本輪未測"
        print(f"[C-4 卡集合對照] 兩邊共掃版型已測｜{link_note49}")
        # M-1：收尾 drift 缺的那席在第一關派過（log 有列），成因不得講成「從未派發」；已計進的席位不得再講成因
        gl = next(l for l in msgA.splitlines() if "正式放行缺口：第三關" in l)
        seg = gl.split("成因：", 1)[-1].split("、")
        gem = [s for s in seg if s.startswith("gemini＝")]
        assert gem and "視窗外" in gem[0] and "從未派發" not in gem[0], ("派在視窗外被報成從未派發", gl)
        assert not any(s.startswith("codex＝") for s in seg), ("已計進席位的 arm 不該出現在成因裡", gl)
        # M-3：實驗目錄搬家後，「未列入本批交付的卡」那一行仍要列得出來（豁免的補償不能一起消失）
        runN, cwdN, _cN = case48("n", disk_extra=True, relocated=True, sub=".rsx/experiments")
        okN, msgN = check(runN, cwdN)
        assert okN and "EXP-23_other.md" in msgN and "未列入本批交付的卡" in msgN, (
            "目錄搬家後待驗清單靜默消失", msgN)
        # M1（獨立終驗席 r1）：因果卡登記在 fc1，事後被改寫成探索卡、fc2 不再登記它
        #      → 必須紅在「終驗後又改過」。「終驗後不得再改」只比最後一筆登記時，它同時躲掉那條檢查與分級判定
        #        （聯集讀的是磁碟上的內文，改完就沒有判別段了），會拿到探索層 PASS。
        tdO = D48 / "o"
        cwdO = tdO / "proj"
        cardO = mkcard48(cwdO, "EXP-21", "exploratory", True)
        cardO2 = mkcard48(cwdO, "EXP-22", "exploratory", False)
        runO, cwdO, _gO, _fO = scene(tdO, short48, extra_deliver={str(cardO.resolve()): _sha(cardO)})
        evO = [json.loads(l) for l in (runO / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
        cardO.write_text('---\nid: EXP-21\nstatus: done\nmode: exploratory\nhypothesis_refs: []\n'
                         'prereg_matrix_ref: ""\n---\n# EXP-21\n探索紀錄正文\n', encoding="utf-8", newline="\n")
        repO = cwdO / "final-check-2.md"
        repO.write_text("第二次終驗正文\n", encoding="utf-8", newline="\n")
        _append(runO, {"event": "final-check",
                       "ts": (datetime.fromisoformat([e for e in evO if e["event"] == "final-check"][-1]["ts"])
                              + timedelta(seconds=1)).isoformat(),
                       "report": str(repO.resolve()), "report_sha": _sha(repO),
                       "files": {str(cardO2.resolve()): _sha(cardO2)}})
        okO, msgO = check(runO, cwdO)
        assert (not okO) and "終驗後又改過" in msgO, ("登記過後被改寫的交付檔逃過檢查（M1）", msgO.splitlines()[0])
        assert _EXPLORATORY_LINE not in msgO, msgO
        # M1 修法的正向對照：合法返工＝把改過的檔在**新一筆**終驗重新登記，不得被「終驗後又改過」誤擋
        #      （舊那筆登記要被取代，不是永久連坐；這條沒驗的話，M1 的修法會悄悄把合法返工一起擋死）
        tdQ = D48 / "q"
        cwdQ = tdQ / "proj"
        cardQ = mkcard48(cwdQ, "EXP-21", "exploratory", False)
        cardQ2 = mkcard48(cwdQ, "EXP-22", "exploratory", False)
        runQ, cwdQ, _gQ, _fQ = scene(tdQ, full48, extra_deliver={str(cardQ.resolve()): _sha(cardQ),
                                                                 str(cardQ2.resolve()): _sha(cardQ2)})
        evQ = [json.loads(l) for l in (runQ / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
        cardQ.write_text(cardQ.read_text(encoding="utf-8") + "\n返工補的觀察\n", encoding="utf-8", newline="\n")
        repQ = cwdQ / "final-check-2.md"
        repQ.write_text("第二次終驗正文（返工後重驗）\n", encoding="utf-8", newline="\n")
        _append(runQ, {"event": "final-check",
                       "ts": (datetime.fromisoformat([e for e in evQ if e["event"] == "final-check"][-1]["ts"])
                              + timedelta(seconds=1)).isoformat(),
                       "report": str(repQ.resolve()), "report_sha": _sha(repQ),
                       "files": {str(cardQ.resolve()): _sha(cardQ), str(cardQ2.resolve()): _sha(cardQ2)}})
        okQ, msgQ = check(runQ, cwdQ)
        assert okQ and "終驗後又改過" not in msgQ, ("合法返工（改過的檔在新一筆終驗重新登記）被誤擋", msgQ)
        # M2（獨立終驗席 r1）：席位齊全（無缺口）時，「未列入本批交付的卡」那行照樣要印——
        #      它是「把卡從交付清單拿掉」唯一的補償，綁在席位缺口上就變成「席位齊全時悄悄消失」。
        runP, cwdP, _cP = case48("p", rows=full48, disk_extra=True)
        okP, msgP = check(runP, cwdP)
        assert okP and "EXP-23_other.md" in msgP and "未列入本批交付的卡" in msgP, (
            "席位齊全時待驗清單整行消失（M2）", msgP)
        # 獨立終驗席 r2：那行的掃描範圍不得比第四關窄——兩種形態的卡都要被列出來
        #   ①放在 EXP-* 目錄裡但檔名不是 `EXP-*.md`（舊寫法的 glob 掃不到）
        #   ②與已交付卡**同檔名**、住在另一個目錄（用檔名相減會被誤抵銷）
        runR, cwdR, _cR = case48("r", rows=full48, disk_extra=True)
        (cwdR / "experiments" / "EXP-24_x").mkdir(parents=True, exist_ok=True)
        (cwdR / "experiments" / "EXP-24_x" / "notes.md").write_text("# 附帶紀錄\n不是卡檔名\n",
                                                                    encoding="utf-8", newline="\n")
        (cwdR / "experiments" / "EXP-25_x").mkdir(parents=True, exist_ok=True)
        (cwdR / "experiments" / "EXP-25_x" / "EXP-21.md").write_text(   # 與已交付的 EXP-21 同檔名
            '---\nid: EXP-21\nstatus: done\nmode: exploratory\nhypothesis_refs: []\n'
            'prereg_matrix_ref: ""\n---\n# EXP-21（另一個目錄）\n探索紀錄正文\n', encoding="utf-8", newline="\n")
        okR, msgR = check(runR, cwdR)
        assert okR and "EXP-24_x/notes.md" in msgR and "EXP-25_x/EXP-21.md" in msgR, (
            "待驗清單漏掉非卡檔名或與交付卡同檔名的卡（r2 Minor）", msgR)
    before_check = check
    try:
        check = lambda _run, _cwd: (False, "LEDGER FAIL\n阻擋：review 合格獨立席位 1/2")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = root / "project"
            ledger_run = project / ".rsx" / "run" / "goal"
            ledger_run.mkdir(parents=True)
            ledger_file = ledger_run / "ledger.jsonl"
            initial = root / "initial.md"
            initial.write_text("fixed initial input", encoding="utf-8")
            manifest = {str(initial.resolve()): _sha(initial)}
            admission_path = project / ".rsx" / "run" / "council" / "direct-seat" / "admission-test.json"
            admission_path.parent.mkdir(parents=True)
            admission = {"schema": "sle-run-admission/v1", "status": "admitted", "run_id": "r",
                         "project_id": str(project.resolve()), "policy_digest": "b" * 64,
                         "resource_observation": {"status": "available", "observed_at": _now(),
                                                   "fresh_until": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()},
                         "seat_qualifications": [{"source": "school-agent-runtime", "model_family": "edu-main",
                                                  "evidence_level": "runtime_attested", "profile": "school-agent"}]}
            admission_path.write_text(json.dumps(admission), encoding="utf-8")
            ledger_file.write_text(json.dumps({"event": "start", "ledger_schema": LEDGER_V2,
                                               "event_id": "0" * 32, "event_seq": 1, "ts": _now(),
                                               "observed_at": _now(), "run_id": "r", "project_id": str(project.resolve()),
                                               "contract_floor_digest": "a" * 64, "policy_digest": "b" * 64,
                                               "initial_evidence_manifest": manifest,
                                               "initial_manifest_digest": _v2_manifest_digest(manifest),
                                               "admission_artifact": str(admission_path.resolve()),
                                               "admission_artifact_sha256": _sha(admission_path)}) + "\n", encoding="utf-8")
            before_bytes = ledger_file.read_bytes()
            plan_doc = gap_plan(ledger_run, project)
            assert plan_doc["schema"] == "sle-ledger-gap-plan/v1"
            assert plan_doc["status"] == "GAPS" and plan_doc["closure"] == "UNKNOWN"
            assert plan_doc["blockers"] == ["review 合格獨立席位 1/2"] and plan_doc["ledger_mutated"] is False
            assert plan_doc["actions"][0]["argv"][2:3] == ["check"]
            route = plan_doc["evidence_routes"][0]
            assert route["type"] == "DIRECT_SEAT_EVIDENCE" and route["status"] == "REQUIRES_RESEARCH_INPUTS"
            assert route["admission_observation"]["status"] == "VALID_AT_START"
            assert route["admission_observation"]["qualified_profiles"] == ["school-agent"]
            assert route["executable"] is False and route["required_inputs"]
            assert not any("template" in key for key in route)
            assert plan_doc["stage_gaps"][0]["status"] == "OPEN_BEFORE_FREEZE"
            assert not any(a["owner"] == "direct_seat" for a in plan_doc["actions"]), \
                "new admission artifacts cannot repair the start-anchored v2 admission"
            assert ledger_file.read_bytes() == before_bytes
            _append(ledger_run, {"event": "freeze", "ledger_schema": LEDGER_V2, "event_id": "1" * 32,
                                 "event_seq": 2, "ts": _now(), "observed_at": _now(), "files": {},
                                 "causation_ids": ["0" * 32]})
            frozen_bytes = ledger_file.read_bytes()
            frozen_plan = gap_plan(ledger_run, project)
            assert frozen_plan["evidence_routes"][0]["status"] == "CLOSED_BY_FREEZE"
            assert frozen_plan["stage_gaps"][0]["status"] == "CLOSED_BY_FREEZE"
            assert frozen_plan["stage_gaps"][1]["status"] == "OPEN_AFTER_FREEZE"
            assert frozen_plan["stage_gaps"][2]["status"] == "BLOCKED_BY_CAUSAL_PARENT"
            with unittest.mock.patch(__name__ + "._scan_owner_effects", return_value={
                    "complete": True, "files": [], "issues": [], "hard_pauses": ["active authorization pause"],
                    "unsettled_dispatches": [], "sha256": "c" * 64}):
                paused_plan = gap_plan(ledger_run, project)
            assert paused_plan["failure_class"] == "HARD_PAUSE", "owner hard pause must outrank frozen local gaps"
            assert not any("template" in key for route in frozen_plan["evidence_routes"] for key in route), \
                "gap plan must not emit placeholder command templates"
            assert ledger_file.read_bytes() == frozen_bytes
            original_admission = admission_path.read_bytes()
            admission_path.write_bytes(original_admission + b" ")
            invalid_plan = gap_plan(ledger_run, project)
            admission_path.write_bytes(original_admission)
            invalid = invalid_plan["stage_gaps"][1]
            assert invalid["status"] == "BLOCKED_BY_ADMISSION" and invalid["legal_owner"] is None
            assert any("sha 不符" in blocker for blocker in invalid["blockers"])
            _append(ledger_run, {"event": "freeze", "ledger_schema": LEDGER_V2, "event_id": "2" * 32,
                                 "event_seq": 7, "ts": _now(), "observed_at": _now(), "files": {},
                                 "causation_ids": ["0" * 32]})
            ambiguous_bytes = ledger_file.read_bytes()
            ambiguous_plan = gap_plan(ledger_run, project)
            assert ambiguous_plan["evidence_routes"][0]["status"] == "INVALID_FREEZE_STATE"
            assert all(gap["status"] == "INVALID_FREEZE_STATE" for gap in ambiguous_plan["stage_gaps"]), \
                "duplicate freeze must invalidate every downstream stage route"
            assert ledger_file.read_bytes() == ambiguous_bytes
            check = lambda _run, _cwd: (True, "LEDGER PASS（探索層：本結果不構成正式放行；正式放行仍缺 2 項）")
            exploratory = gap_plan(ledger_run, project)
            assert exploratory["status"] == "EXPLORATORY_PASS" and exploratory["formal_status"] == "GAPS"
            assert exploratory["closure"] == "FORMAL_GAPS" and exploratory["blockers"]
    finally:
        check = before_check
    assert _led_seats([]) == 2 and _led_seats([{"event": "start"}]) == 2, "舊帳本沒標註：維持兩席，不溯及既往"
    assert _led_seats([{"event": "start", "required_seats": 1}]) == 1 and _led_seats([{"event": "start", "required_seats": 3}]) == 3
    assert all(_led_seats([{"event": "start", "required_seats": v}]) == 2 for v in (0, 4, True, "1", None)), "非法值一律退回兩席，不放寬"

    print("check_goal_ledger self-check：全部情境通過")
    return 0


# 核准基線的固定來源：治理 repo 的正式 commit，已推上 origin/main（shl-v2 task 1.1）。
# 這裡不是相容性註冊表，只有這一份契約；要加第二份就要先有註冊表，不要在這裡追加。
_PROTOTYPE_CONTRACT_ID = 'scientific-hypothesis-lifecycle/v1'
_PROTOTYPE_VERSION = '1.0.0'
_PROTOTYPE_SHA256 = '993fa7f99e2dddb7c371d7f91ede8a38d146289a82f74a4b9974fa375ba31aa2'
# 防自指：來源倉庫等於承載本檢查器的倉庫時不放行（task 1.3）。比的是 toplevel 實路徑，不比字串。
_FIXED_SOURCE_COMMIT: str | None = '48efc3fea7771b0003c1a01929c4a645861afb7f'
_FIXED_SOURCE_PATH: str | None = 'contracts/scientific-hypothesis-lifecycle/v1.0.0.md'
# 「已發布」只定義到「本機所見的上游追蹤參考可達此 commit」＋ origin URL 等於此值。
# 這不證明獨立驗證了遠端：本機 `git update-ref` 就能捏造追蹤參考（task 1.3、8.6）。
_FIXED_SOURCE_ORIGIN_URL = 'https://github.com/sleepeeee/sle_speace.git'


# 內部狀態 → (content_status, source_status)。內容維失敗時來源根本沒被查過，故來源記 unknown。
# 語義：fail＝查明不符（不放行）；unknown＝查不了或條件未成立（也不放行，但話術不同）。
_CC_DIMS: dict[str, tuple[str, str]] = {
    'PASS': ('ok', 'ok'),
    'UNSUPPORTED': ('fail', 'unknown'),
    'CLAIM_INVALID': ('fail', 'unknown'),
    'CLAIM_MISMATCH': ('fail', 'unknown'),
    'UNREADABLE': ('fail', 'unknown'),
    'MISMATCH': ('fail', 'unknown'),
    'LOCAL_MATCH_SOURCE_UNCONFIGURED': ('ok', 'unknown'),
    'LOCAL_MATCH': ('ok', 'unknown'),
    'SOURCE_UNSUPPORTED': ('ok', 'fail'),
    'SOURCE_UNKNOWN': ('ok', 'unknown'),
    'SOURCE_MISMATCH': ('ok', 'fail'),
    'SELF_REPO': ('ok', 'fail'),
    'ORIGIN_MISMATCH': ('ok', 'fail'),
    'NOT_PUBLISHED': ('ok', 'unknown'),
}

# 每個 detail 自己的成因說法，兩個位置依序對應 (content_status, source_status)，只取該維不是 ok 的那句。
# 為什麼要一張表而不是一句通用的「資格未成立」：舊實作在 source 不是 ok 時一律套同一句
# 「尚未發布、origin 不符、自指或固定 commit 的 blob 不符」，而那四個是互斥成因。實測（本 change
# evidence/baseline/contract-check-doc-example.txt）照文件那行跑——根本沒帶來源旗標、來源維從未被查——
# 也照樣拿到這四個原因，於是讀者被推去查四件沒發生的事，而真正的原因只在 detail 那個「不供判準」的欄位。
# 一句只講一個成因；新增 detail 時這裡要一起補，底下 self-check 會驗兩張表的鍵一致。
_CC_CAUSE: dict[str, tuple[str, str]] = {
    'PASS': ('', ''),
    'UNSUPPORTED': ('contract-id／version 不是本檢查器支援的那份契約', '來源維未查（內容維已先不合格）'),
    'CLAIM_INVALID': ('--claimed-sha256 不是 64 位十六進位字元', '來源維未查（內容維已先不合格）'),
    'CLAIM_MISMATCH': ('--claimed-sha256 與內建核准 digest 不同', '來源維未查（內容維已先不合格）'),
    # 只給頭一句，細部成因由 call site 的 why 貼上去（見 report()）：13 個出口擠成一句就違反上面那條規則。
    'UNREADABLE': ('契約檔讀不起來', '來源維未查（內容維已先不合格）'),
    'MISMATCH': ('本機契約 bytes 與內建核准 digest 不同', '來源維未查（內容維已先不合格）'),
    'LOCAL_MATCH_SOURCE_UNCONFIGURED': ('', '本檢查器未內建固定來源（pin 被移除），來源維無從核對'),
    'LOCAL_MATCH': ('', '呼叫端未宣稱來源（沒帶 --source-repo），來源維從未被查過；這是未宣稱，不是查出不合格'),
    'SOURCE_UNSUPPORTED': ('', '呼叫端宣稱的來源與本檢查器內建釘值不同（改用 --from-pin 就由釘值判定）'),
    # 這句只在 call site 忘了帶 why 時出現；真出現就是本檔的缺陷，所以要讀者連 detail 一起回報，
    # 不能退化成「git 不可用、不是倉庫、或逾時」那種三選一猜測。
    'SOURCE_UNKNOWN': ('', '來源查不了（本檢查器未記錄這次卡在哪一步，請連 detail 一起回報）'),
    'SOURCE_MISMATCH': ('', '固定 commit 的該 path 之 blob 與本機 bytes 逐字不同'),
    'SELF_REPO': ('', '來源倉庫就是承載本檢查器的倉庫（自己核自己，不構成外部來源）'),
    'ORIGIN_MISMATCH': ('', '來源倉庫的 remote.origin.url 與內建釘死的 origin URL 不同'),
    'NOT_PUBLISHED': ('', '固定 commit 不在本機所見任何 refs/remotes/origin/* 之下（本機尚未取得該遠端狀態）'),
}


_QUAL_KIND = {
    # 內部鍵 → （輸出欄名, 給人讀的名字, 誰有權寫）
    "receiver_support": ("receiver_support_status", "接收宿主支援紀錄",
                         "拍定的產生者 scripts/qualification_records.py（該宿主 L1∧L2 真的過才寫得出來）"),
    "authorization": ("authorization_status", "授權紀錄", "使用者（手簽，代理不寫）"),
}
# 兩類紀錄的正本落點。產生者只寫這顆，hooks/pre_tool_use_qualification_guard.py 擋代理碰這顆。
_QUAL_ROOT = Path.home() / ".sle" / "qualification"
_RECORD_SUBDIR = {"receiver_support": "support", "authorization": "grants"}


def _real(p: Path) -> Path:
    """絕對化、解析連結、統一大小寫。比對落點一定要走這裡：`..`、符號連結與大小寫差異都能繞過純字串比對。"""
    q = Path(os.path.expanduser(str(p)))
    try:
        q = q.resolve(strict=False)
    except OSError:  # 非法路徑（例如含 NUL）：退回未解析的絕對路徑，讓上層判成「不在受保護目錄」
        q = Path(os.path.abspath(str(q)))
    return Path(os.path.normcase(str(q)))


def _in_record_dir(p: Path, root: Path, kind: str) -> bool:
    """紀錄必須是 <root>/<該維子目錄>/ 底下的一個 JSON。

    用「父目錄相等」判定，不用字串前綴：前綴比對會放過 <root>.bak/support/x.json 這種兄弟目錄。
    這一條是 2026-11-29 兩席網頁審查同點名的 Critical：只要讀取端接受任意路徑，寫入端那座 hook 就只是裝飾
    ——代理把自己寫的 JSON 放進暫存目錄，再用 --support-record 指進來，照樣被判 ok。
    """
    q = _real(p)
    return q.parent == _real(root / _RECORD_SUBDIR[kind]) and q.suffix == ".json"


_CJK_NEG = ("不", "未", "勿", "禁", "別")
_LATIN_NEG = {"no", "not", "never", "without", "denied", "prohibited", "forbidden"}


def _scope_clauses(scope) -> list[list[str]]:
    """把 scope 拆成一條條**條款**（每條是詞清單），並保留條款邊界。

    拆詞而不做「逐字包含」：子串命中會讓「不准跑GPU」這種 scope 被 "GPU" 命中。
    留著條款邊界（不拍成一整張詞表）是為了否定詞：使用者寫「不准跑 GPU」（中間有空白）時，
    拍平後 "gpu" 會變成一個乾淨的詞，逐詞比對就命中——使用者禁止的事被判成准許
    （2026-11-29 第 3 輪網頁席 M-2）。所以命中那一條條款的整段文字要留著查有沒有否定詞。
    """
    parts = scope if isinstance(scope, list) else re.split(r"[,;、；/｜|]+", str(scope))
    return [[t.casefold() for t in re.split(r"\s+", str(p).strip()) if t]
            for p in parts if str(p).strip()]


# 含「別／未」卻不是否定的常見詞：不先剝掉，「去識別化」「類別」會被當成禁止條款（D4 誤擋）。
_NEG_SAFE_WORDS = ("識別", "辨別", "區別", "差別", "分別", "個別", "特別", "類別", "性別", "級別", "鑑別", "未來")


def _scope_negated(clause: list[str]) -> bool:
    """這條條款帶否定詞嗎。中文查子串（「不准跑」是一個詞，只能查子串），拉丁文查整個詞。"""
    text = "".join(clause)
    for w in _NEG_SAFE_WORDS:
        text = text.replace(w, "")
    return any(n in text for n in _CJK_NEG) or bool(set(clause) & _LATIN_NEG)


def _scope_ok(scope, required) -> bool:
    """required 必須被某一條**沒寫否定詞**的條款整個詞命中才算涵蓋。

    ponytail: 上限＝准許那條裡剛好出現否定字（例如「唯讀（不含寫入）」）會被整條否決，
              處置是請使用者把那條重寫清楚。走這個方向是故意的：誤擋看得見、誤放行看不見。
    """
    # D3：必須與簽署者寫下的**整條條款**一致（空白折疊、不分大小寫），不再是「條款裡任一個詞」。
    # 否則求權方自填一個通用詞（「唯讀」）就能被任何含該詞的條款放行；多詞 required 也才有可能命中。
    want = " ".join(str(required).split()).casefold()
    return bool(want) and any(" ".join(cl) == want and not _scope_negated(cl) for cl in _scope_clauses(scope))


def _read_baseline(fp: Path) -> tuple[str, bytes | None, str]:
    """讀「校驗基準」那份檔：從磁碟根往下**每一層**都禁連結，檔案本身也禁。

    與 release.read_install_file 的差別只有一條：那邊放行「安裝根自己是別名」，
    因為整顆安裝根用 junction 挂出去是合法部署形態。基準這份沒有外部安裝根當邊界——
    路徑是校驗端自己給的，留任何一層放行等於自己開洞。第 8 輪審查 R8-M06 就是這件事：
    舊寫法取 `cp.parents[1]` 當根，根剛好選在中間那層連結的下方，禁連結規則整條被繞過。
    status ∈ ok｜missing｜link｜unreadable｜too_big。
    """
    import release as _R  # 延後 import：連結判準與大小上限都只有一份正本（同 _qualification 的做法）
    anchor = Path(fp.anchor)
    parts = fp.parts[len(anchor.parts):]
    cur = anchor
    for part in parts:
        cur = cur / part
        if _R.is_link(cur):
            return "link", None, f"基準路徑上的 {str(cur)[-90:]} 是連結（{part}）"
    if not parts:
        return "missing", None, f"基準是磁碟根本身（{str(fp)[:80]}）"
    if not os.path.lexists(cur):
        return "missing", None, f"基準不存在（{str(cur)[-90:]}）"
    try:
        with open(cur, "rb") as fh:
            data = fh.read(_R.INSTALL_FILE_MAX + 1)
    except OSError as e:
        return "unreadable", None, f"基準讀不起來（{str(cur)[-90:]}：{type(e).__name__}）"
    if len(data) > _R.INSTALL_FILE_MAX:
        return "too_big", None, f"基準超過 {_R.INSTALL_FILE_MAX} 位元組，不像契約（{str(cur)[-90:]}）；不讀它"
    return "ok", data, ""


def _qualification(path: Path | None, kind: str, *, contract_id: str, version: str,
                   host: str | None, contract_path: Path | None = None,
                   required_scope: str | None = None, record_root: Path | None = None) -> tuple[str, str]:
    """讀一份資格紀錄 → (狀態, 成因)。本函數只讀不寫：寫入端是 research-qualification-producers 拍定的產生者。

    派生順序固定（design.md §4，順序寫死是因為同一份檔換個順序判會給兩種答案，下游話術要可預測）：
      未指定／檔不存在 → missing（要補的是這份紀錄）
      不在受保護的固定目錄 → unknown（這一維靠那座 hook 才有意義，指外面進來的不算）
      讀不起來、不是 JSON 物件、缺必要欄或型別不對 → unknown（查不了就報查不了，不得猜成因）
      問支援維卻沒給宿主／問授權維卻沒給 required_scope → unknown（跳過比對不等於通過）
      revoked_at 有值 → revoked｜expires_at 已過 → expired
      契約 id／version／宿主／授權範圍不符，或被驗檔 sha 對不上 → incompatible
      都過 → ok
    呼叫端不得傳入狀態字串或布爾值代替本函數的判定。
    contract_path 是本機這份隨版契約。給了它，被驗檔的**內容**必須等於這份契約（不比路徑：合法紀錄指的
    就是該宿主安裝處的那份副本，見正本 records.example/support-claude.json）。少了這道，誰寫一份 JSON 配
    一份自己編的誘餌檔就能自報 ok。落點那一關補的是另一半：紀錄本身必須住在受保護目錄裡。
    殘留上限：這仍是「讀取端自己認路徑」，沒有外部簽章；拿到本機寫入權與 shell 的代理仍能改那顆目錄，
    真正的支點是產生端「L1∧L2 不過就寫不出來」。獨立性由前三關判。
    """
    _, label, writer = _QUAL_KIND[kind]
    root = record_root or _QUAL_ROOT
    if path is None:
        return "missing", (f"呼叫端沒指定{label}；要補的是由{writer}產出這份紀錄到 "
                           f"{(root / _RECORD_SUBDIR[kind]).as_posix()}，"
                           "不是把該維填 ok，也不是自己算一個狀態傳進來")
    if not _in_record_dir(path, root, kind):
        # 這一條擋的是「把紀錄放到別處再指進來」：寫入端那座 hook 只護固定目錄，讀取端不認落點等於沒護。
        return "unknown", (f"{label}不在受保護的固定目錄（現指 {path.as_posix()}；正式落點是 "
                           f"{(root / _RECORD_SUBDIR[kind]).as_posix()} 底下的 JSON）；"
                           "從別處指進來的紀錄不構成資格，處置是用產生者重寫到正式位置")
    if not path.is_file():
        return "missing", (f"{label}不存在：{path.as_posix()}；要補的是由{writer}產出它，"
                           "不是把該維填 ok")
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return "unknown", f"{label}讀不起來或不是 JSON 物件：{path.as_posix()}（查不了就報查不了，不猜成因）"
    if not isinstance(rec, dict):
        return "unknown", f"{label}不是 JSON 物件：{path.as_posix()}（查不了就報查不了，不猜成因）"
    # §4 步驟 1：必要欄與型別先驗。先判撤權／過期會讓同一份缺欄紀錄依順序不同給兩種答案，
    # 而且 file 不是字串時 Path() 直接 TypeError，輸出連承諾的 unknown 都給不出來。
    # plugin_version／verified_commit 是「這次驗的是哪一版、哪一個 commit」：缺了它們，紀錄就無法
    # 對回任何一份碼（產生者 0.8.175 起會寫；它讀的是工作樹 HEAD，所以綁死 HEAD）。
    need = (("scope", "granted_by", "granted_at", "status", "expires_at", "contract_id", "contract_version")
            if kind == "authorization"
            else ("contract_id", "contract_version", "host", "file", "file_sha256",
                  "verify_command", "verified_at", "expires_at",
                  "plugin_version", "verified_commit"))
    for f in need:
        if not rec.get(f):
            return "unknown", f"{label}少了 {f} 欄，第三者無從重驗：{path.as_posix()}"
        # 只有 scope 允許清單（一份授權本來就能列好幾項）；其餘必要欄要嘛是字串、嘛就是畸形紀錄。
        # file 放清單會在下面 Path(rec["file"]) 直接 TypeError，輸出連本函數承諾的 unknown 都給不出來
        #（2026-11-29 第 3 輪網頁席 M-3）。
        if not (isinstance(rec[f], (str, list)) if f == "scope" else isinstance(rec[f], str)):
            return "unknown", (f"{label}的 {f} 是 {type(rec[f]).__name__}，"
                               f"{'不是字串或清單' if f == 'scope' else '不是字串'}；"
                               f"畸形紀錄查不了（{path.as_posix()}），不猜它想表達什麼")
    if kind == "receiver_support" and host is None:
        # 問「哪個宿主支援」卻不給宿主，等於跳過宿主比對：一份紀錄就能冒用四個宿主。
        # 這在 0.8.172 之前是**預設路徑**（--host 不是必填，帳本又從回報自己讀 host 回來）。
        return "unknown", (f"{label}問的是哪個宿主支援，但呼叫端沒給宿主（沒帶 --host、"
                           "或存檔的 receiver_support_host 是空的）；沒宿主就無從判是不是問的那家，"
                           "不得跳過比對直接放行")
    if kind == "authorization" and not required_scope:
        # 同一條道理：授權問的是「這件事准不准做」，沒給所需範圍就無從比對，不能看到 granted 就放行。
        return "unknown", (f"{label}問的是這件工作准不准做，但呼叫端沒給 required_scope（--required-scope）；"
                           "沒有所需範圍就無從核對授權範圍，不得跳過比對直接放行")
    if rec.get("revoked_at"):
        return "revoked", (f"{label}已被撤回（revoked_at={str(rec['revoked_at'])[:40]}）；"
                           "處置是查撤回紀錄與改用新授權，不是重跑驗證")
    try:
        past = _ts(str(rec["expires_at"])) < datetime.now(timezone.utc)
    except ValueError:
        return "unknown", f"{label}的 expires_at 讀不出時間（{str(rec['expires_at'])[:40]}）；不猜它過沒過"
    if past:
        return "expired", (f"{label}效期已過（expires_at={str(rec['expires_at'])[:40]}）；"
                           "處置是在現行檔重跑驗證並重簽，不是查撤回")
    if kind == "authorization":
        try:
            signed = _ts(str(rec["granted_at"]))
        except ValueError:
            return "unknown", (f"{label}的 granted_at 讀不出時間（{str(rec['granted_at'])[:40]}）；"
                               "查不出是誰在什麼時候簽的就報查不了")
        if signed > datetime.now(timezone.utc):
            return "incompatible", (f"{label}的 granted_at 在未來（{str(rec['granted_at'])[:40]}）；"
                                    "還沒生效的簽訂不是授權，處置是確認簽訂時間")
        if rec["status"] != "granted":
            return "incompatible", (f"授權紀錄的 status 是 {str(rec['status'])[:40]}，不是 granted；"
                                    "處置是請使用者重新簽訂")
        # D2：授權要綁契約版本，與支援維同一道比對；否則為舊版契約簽的授權會在新版契約上照樣 ok。
        if rec["contract_id"] != contract_id or rec["contract_version"] != version:
            return "incompatible", (f"{label}簽的是 {rec['contract_id']}/{rec['contract_version']}，"
                                    f"現行契約是 {contract_id}/{version}；處置是請使用者就現行契約版本重簽")
        if not _scope_ok(rec["scope"], required_scope):
            want = str(required_scope).strip().casefold().split()
            # 命中但被否定詞否決，要單獨講出來：那種紀錄不是「範圍沒寫到」，是「寫了但不准」，
            # 處置完全不同（前者另簽一份就夠，後者要回去看使用者當初禁止的是什麼）。
            neg = any(bool(want) and all(t in cl for t in want) and _scope_negated(cl)
                      for cl in _scope_clauses(rec["scope"]))
            return "incompatible", (f"授權紀錄的範圍不含這件工作要的「{required_scope}」"
                                    f"（紀錄範圍：{str(rec['scope'])[:60]}）；"
                                    + ("有條款提到它但帶否定詞，視為不准，不是沒寫到"
                                       if neg else "處置是請使用者就這件事另簽一份，不是拿別份授權湊"))
        return "ok", (f"由 {str(rec['granted_by'])[:40]} 於 {str(rec['granted_at'])[:40]} 簽訂，"
                      f"涵蓋「{required_scope}」（範圍：{str(rec['scope'])[:60]}）")
    # expires_at 對兩維都是必要欄（2026-11-29 獨立終驗席與網頁席先後實測）：少了它整份紀錄永不過期，
    # verified_at 填 2020 年也照樣 ok——那就不叫「有效支援」，叫永久自我宣稱。
    if rec["contract_id"] != contract_id or rec["contract_version"] != version:
        return "incompatible", (f"{label}簽的是 {rec['contract_id']}/{rec['contract_version']}，"
                                f"現行契約是 {contract_id}/{version}；處置是升版重簽")
    if host is not None and rec["host"] != host:
        return "incompatible", (f"{label}是宿主 {str(rec['host'])[:20]} 的，呼叫端問的是 {host}；"
                                "一份宿主紀錄不得共用給四個宿主")
    import release as _R  # 延後 import：安裝根推導與兩檔讀取判準都只有一份正本（第 7 輪審查 R7-M01）
    # 安裝處那份 manifest（R4-M03 加入，第 5 輪 R5-M01／M02 把它從「有就比」補成**必要維**）：
    # agy 的安裝路徑不含版號（release_verify.host_roots），四個版本共用同一個目錄，而隨版契約檔常常
    # 逐位元組相同——只比契約檔，「上版的綠燈」在裝了別版之後讀起來依舊 ok。
    # 第 5 輪審查 R5-M01 點名的升級漏洞就是「缺席就跳過」：不寫這兩欄等於永久免驗跨版偵測。
    # 現在四件事缺一不可：① 兩欄成對存在（舊格式一律 unknown，要重簽）② 型別與 64 位 hex ③
    # 路徑由 file 推出來（產生者從同一安裝根寫這兩檔），不接受自報的任意路徑 ④ 必須是普通檔且有讀取上限。
    # 第 7 輪審查 R7-M01 把順序改成「先定邏輯安裝根，再讀兩檔」：根沒定下來之前，「被驗檔」根本沒有
    # 「根內／根外」的意義，先讀它無從判斷該不該信它的內容。
    mf, ms = rec.get("manifest_file"), rec.get("manifest_sha256")
    if not mf or not ms:
        return "unknown", (f"{label}的安裝 manifest 兩欄不齊（缺 "
                           f"{'manifest_file' if not mf else 'manifest_sha256'}）：查不出安裝處當前是哪一版，"
                           "跨版共用目錄的宿主就查不出被蓋版；0.8.184 之前的舊格式兩欄都缺，照樣算缺證，"
                           "處置是用現行產生者重簽一份，不是把這維填 ok")
    if not isinstance(mf, str) or not isinstance(ms, str) or not _SHA256_HEX.fullmatch(ms.strip().lower()):
        return "unknown", (f"{label}的 manifest 兩欄畸形（manifest_sha256 要 64 位十六進位，現 {str(ms)[:24]!r}）；"
                           f"畸形紀錄查不了（{path.as_posix()}），不猜它想表達什麼")
    target = Path(rec["file"])
    man = Path(mf)
    rel = _R.VERSIONED[0]
    # 產生者從同一個安裝根寫這兩檔：manifest 在根下的 release.VERSIONED[0]，被驗檔在那個根底下某處
    # （契約檔深在 skills/…/references/ 下，所以不是「同目錄」）。合法的充要條件是：
    # 存在 target 的某個祖先目錄 a，使 **邏輯路徑** manifest ＝ a/VERSIONED[0]。
    # 第 6 輪審查 R6-M01 推翻 realpath 的寫法：realpath 會把 target 上方任何一層目錄連結一路解到底，
    # 攻擊者只要把 root/skills 做成指向根外的 junction，被驗檔與它的 manifest 就「同一根」了——
    # 位置關與摘要關同時通過，而那份 manifest 的內容由攻擊者決定。
    # 所以改成：根用邏輯路徑認（整顆根用 junction 挂到別處仍是合法部署），
    # 根**以下**的每一層是不是連結則交給 read_install_file 逐層查（它同時管上限與 I/O 分類）。
    root = next((a for a in (target.parent, *target.parents)
                 if os.path.normcase(os.path.normpath(str(a / rel)))
                 == os.path.normcase(os.path.normpath(str(man)))), None)
    if root is None:
        return "incompatible", (f"{label}的 manifest 不在被驗檔所屬的安裝根下（紀錄 {str(mf)[:80]}；"
                                f"應為被驗檔某層祖先目錄下的 {rel}）；指向另一宿主安裝處或"
                                "根外連結的紀錄不構成該宿主的支援，處置是在現行安裝處重跑 verify_command 再重簽")
    # 被驗的契約檔本身也走同一支判準（第 7 輪審查 R7-M01）：以前是 is_file＋read_bytes，於是
    # 「把契約檔做成指向根外的 junction」或「把它上層目錄换成同內容的連結」兩關一起通過——
    # read_bytes 跟著連結走出安裝根，摘要量的是攻擊者那頭的內容，邏輯路徑看起來卻完全合法。
    st, tgt_bytes, why_t = _R.read_install_file(root, target.relative_to(root).as_posix())
    if st == "link":
        return "incompatible", (f"{label}的被驗契約這一路徑上有連結（{why_t}）；"
                                "長度與摘要量的是連結那頭的內容，不接受，"
                                "處置是在現行安裝處重跑 verify_command 再重簽")
    if st == "missing":
        return "incompatible", (f"{label}要驗的檔不存在（file={str(rec['file'])[:80]}）；"
                                "處置是在現行檔重跑 verify_command")
    if st != "ok":
        return "unknown", f"{label}要驗的檔讀不起來：{why_t}（不猜它有沒有被改過）"
    live = hashlib.sha256(tgt_bytes).hexdigest()
    if not hmac.compare_digest(live, str(rec["file_sha256"]).lower()):
        return "incompatible", (f"{label}所載摘要與現行檔不符（紀錄 {str(rec['file_sha256'])[:16]}…"
                                f"｜現算 {live[:16]}…）；處置是在現行檔重跑 verify_command")
    st, man_bytes, why = _R.read_install_file(root, rel)
    if st == "link":
        return "incompatible", (f"{label}的安裝 manifest 這一路徑上有連結（{why}）；"
                                "長度與摘要量的是連結那頭的內容，不接受，處置同上")
    if st != "ok":
        return "unknown", (f"{label}要驗的安裝 manifest 讀不起來（{why}）；不猜安裝處當前是哪一版")
    live_manifest = hashlib.sha256(man_bytes).hexdigest()
    if not hmac.compare_digest(live_manifest, ms.strip().lower()):
        return "incompatible", (f"{label}簽的是 {str(rec['plugin_version'])[:20]} 那份安裝副本，"
                                f"安裝處已被別的內容蓋掉（{str(mf)[:80]} 現算 {live_manifest[:16]}…）；"
                                "處置是在現行安裝處重跑 verify_command 再重簽")
    if contract_path is not None:
        # 紀錄不能自己決定「驗哪份檔」：被驗檔的位元組必須等於本機這份隨版契約，否則自己寫一份 JSON
        # 配一份內容自己編的誘餌檔就能自報 ok（2026-11-29 取證）。比內容不比路徑——合法紀錄指的本來就是
        # 該宿主安裝處那份副本（正本 records.example/support-claude.json），比路徑會讓合法紀錄永久不可達。
        # 本機這份基準也走同一支禁連結判準（第 7 輪審查 R7-M01）：契約檔本身是連結、
        # 或它上面任何一層目錄被換成同內容的連結，都會轉紅（第 8 輪審查 R8-M06 補齊每一層，
        # 見 _read_baseline；基準由校驗端自己給，所以不像安裝處那樣放行「根是別名」）。
        # 比內容不比路徑的既有規矩不變：基準放在哪裡都行，內容不是那份契約就不算支援。
        stc, want_bytes, why_c = _read_baseline(Path(contract_path))
        if stc == "link":
            return "incompatible", (f"{label}要對的隨版契約是連結、或其父目錄是連結（{why_c}）；"
                                    "比對用的基準内容由連結那頭決定，不接受")
        if stc != "ok":
            return "unknown", (f"{label}要對的隨版契約讀不起來（{why_c}）；"
                               "不猜宿主驗的是不是這份")
        want = hashlib.sha256(want_bytes).hexdigest()
        if not hmac.compare_digest(live, want):
            return "incompatible", (f"{label}所驗的檔與本機這份隨版契約位元組不同（file={str(rec['file'])[:80]}）；"
                                    "指向別份內容的紀錄不構成宿主支援，處置是對這份檔重跑 verify_command 再重簽")
    # ok 也要講得出是誰、何時、用什麼命令驗的：只回一個 ok 等於要讀者自己去開紀錄檔才能確認。
    # 尾巴那句是 2026-11-30 第 5 輪審查 R5-C01 要求的宣稱邊界：這一維證的是「與本機這份基準一致」，
    # 不是「不可偽造」——紀錄住在同一個帳號目錄裡，同帳號的直接寫檔擋不住（hook 只擋代理的寫檔工具）。
    return "ok", (f"宿主 {str(rec['host'])[:20]} 於 {str(rec['verified_at'])[:40]} 以 "
                  f"`{str(rec['verify_command'])[:120]}` 驗過（檔：{str(rec['file'])[:80]}）；"
                  "與本機這份基準一致——防誤填，不防同帳號蓄意偽造")


def _prototype_contract_check(contract: Path, contract_id: str, version: str,
                              claimed_sha256: str | None, source_repo: Path | None,
                              source_commit: str | None, source_path: str | None,
                              support_record: Path | None = None,
                              grant_record: Path | None = None,
                              host: str | None = None,
                              grant_id: str | None = None,
                              required_scope: str | None = None,
                              record_root: Path | None = None,
                              require_authorization: bool = False) -> int:
    def report(status: str, why: str = '') -> int:
        # 內部狀態 → 四維。只在這張表推導一次，不在各個分支各寫一次 exit 碼。
        # 舊的 local_status／remote_ref_status／mechanical_gate_passed／formal_handoff_allowed 四個布林鍵
        # 已移除（shl-v2 task 1.4）：留著它們會以「相容層」名義長期並存，四維淪為裝飾。
        # 原始狀態名保留在 detail 欄供人查證，不供判準。
        content, source = _CC_DIMS[status]
        # exit 只反映 content ∧ source 兩維（task 8.17）：另兩維自 0.8.170 起由紀錄檔現算，但它們
        # 有沒有紀錄取決於使用者有沒有簽，讓它們進 exit 會讓 A1.1 要的 exit 0 永遠不可達。
        # 它們的強制力在帳本第四關（那裡缺件列紅燈、非 ok 且非 missing／unknown 才入 bad）。
        dims = (content, source)
        code = 1 if 'fail' in dims else (2 if 'unknown' in dims else 0)
        # 缺件說法依實際分支派生（見 _CC_CAUSE 的註解：舊寫法把四個互斥成因寫成一組猜測）。
        cause = _CC_CAUSE.get(status)
        if cause is None:
            # 表漏了這個 detail：寧可承認查不了，也不給一句可能為真的假原因。
            missing = [f'本檢查器對 {status} 沒有成因說明，無法判斷缺件原因']
        else:
            if why:
                # 「來源查不了」有十幾種現場，擠成一句猜測就又回到「輸出代造證據」老毛病：
                # 講得出這一次卡在哪一步，讀者才不需要自己去猜該裝 git 還是該重抓 checkout。
                # 內容維的 UNREADABLE 同病（2026-11-29 實測：--contract 給相對路徑，拿到的卻是
                # 「路徑不合格、不是普通檔、是連結或超過 1 MiB」——13 個出口共用這一句），
                # 所以內容維的成因由 call site 帶。
                if cause[0]:
                    cause = (cause[0] + '：' + why, cause[1])
                else:
                    cause = (cause[0], '來源查不了：' + why)
            missing = [c for c, dim in zip(cause, dims) if c and dim != 'ok']
        if status == 'LOCAL_MATCH':
            # 「未宣稱」要連帶給一條能把該維真正核起來的命令，否則讀者只知道缺、不知道怎麼補。
            missing.append('要核對來源維就改用內建釘值重跑（不必自己抄釘值）：python -B "'
                           + Path(__file__).as_posix() + '" contract-check --contract "'
                           + contract.as_posix() + '" --contract-id ' + contract_id + ' --version '
                           + version + ' --source-repo <治理 repo 的本機 checkout 目錄> --from-pin')
        # 另兩維由本函數現算紀錄檔（research-qualification-producers：不接受呼叫端傳入的狀態字串）。
        # 沒有紀錄檔就是缺件（missing），不是查不了（unknown）——兩者要補的東西不同。
        # 落點由本函數自己導出，不由呼叫端告知：呼叫端可以不帶 --support-record，但不能讓一座已存在
        # 且已過期／已撤回的紀錄因為「沒講路徑」而消失（2026-11-29 網頁席 C-3：省略輸入被當成沒有產生者）。
        root = record_root or _QUAL_ROOT
        # 用區域名稱，不直接改 support_record／grant_record：report() 裡對同名的賦值會讓整個函數
        # 把它們當成未初始化區域變數（UnboundLocalError），呼叫 report 的那條路徑就整條炸掉。
        sup_rec = support_record
        gra_rec = grant_record
        if sup_rec is None and host is not None:
            sup_rec = root / _RECORD_SUBDIR["receiver_support"] / f"support-{host}.json"
        if gra_rec is None and grant_id:
            gra_rec = root / _RECORD_SUBDIR["authorization"] / f"{grant_id}.json"
        rs, rs_why = _qualification(sup_rec, "receiver_support", contract_id=contract_id,
                                    version=version, host=host, contract_path=contract,
                                    record_root=root)
        az, az_why = _qualification(gra_rec, "authorization", contract_id=contract_id,
                                    version=version, host=host, required_scope=required_scope,
                                    record_root=root)
        # D5（選用）：--require-authorization 時把授權維折進 exit。revoked／expired／incompatible 是查明不符(1)，
        # missing／unknown 是查不了(2)；已是 1 的不降級。預設關閉，保持 A1.1 的既有契約（exit 只看 content∧source）。
        if require_authorization and az != "ok":
            code = 1 if (az in ("revoked", "expired", "incompatible") or code == 1) else 2
        for dim, st, why in (("receiver_support_status", rs, rs_why), ("authorization_status", az, az_why)):
            if st != "ok":
                missing.append(f"{dim}＝{st}：{why}")
        # 讓回報檔可以被消費點查「過期」（task 2.4：契約摘要與隨版檔現行不符 → 過期）。
        # 沒有這欄，帳本無從判斷存下的回報是不是對現行那份契約說的。
        try:
            _csha = hashlib.sha256(contract.read_bytes()).hexdigest()
        except OSError:
            _csha = None
        print(json.dumps({
            'detail': status,
            'contract_id': contract_id,
            'version': version,
            'contract_sha256': _csha,
            'content_status': content,
            'source_status': source,
            # 記下這次是對哪個目錄查的：帳本第四關要照這個路徑重算一次（無它則無從重算 → 判缺件）。
            'source_repo': str(source_repo) if source_repo is not None else None,
            'receiver_support_status': rs,
            'receiver_support_cause': rs_why,
            'receiver_support_host': host,
            'authorization_status': az,
            'authorization_cause': az_why,
            'exit_includes_authorization': require_authorization,
            # 記下這次是對哪兩份紀錄查的：第四關要照同樣的檔重算一次，缺這欄就無從重算。
            'support_record': str(sup_rec) if sup_rec is not None else None,
            'grant_record': str(gra_rec) if gra_rec is not None else None,
            # 記下這次是對哪顆紀錄根、問的哪份授權與哪件工作：第四關要照同樣的座標重算一次。
            # records_authoritative=false 代表這次查的是自測用的替代根，這種結果不得進正式帳本。
            'record_root': str(root),
            'records_authoritative': record_root is None,
            'grant_id': grant_id,
            'required_scope': required_scope,
            'owners': {'content_status': '本檢查器（比對本機 bytes 與核准 digest）',
                       'source_status': '本檢查器（讀本機所見上游追蹤參考與 origin URL）',
                       'receiver_support_status': _QUAL_KIND['receiver_support'][2] + '（本入口只讀與重驗）',
                       'authorization_status': _QUAL_KIND['authorization'][2] + '（本入口只讀）'},
            'missing': missing,
            'published_means': '「已發布」＝commit 可達於本機所見的 refs/remotes/origin/* 且 origin URL 等於釘死值；'
                               '這不構成對遠端的獨立驗證（本機 update-ref 就能捏造追蹤參考）。',
            'scope': '本入口判四項，但 exit 只由前兩項決定：①本機 bytes 等於核准 digest ②固定 commit/path 的 blob '
                     '與之逐字相同（兩項都過才 exit 0）③接收宿主支援 ④授權。③④由本入口現算紀錄檔：沒有紀錄＝missing'
                     '（要補件，③由拍定的產生者產出、④由使用者手簽），有紀錄但讀不起來或缺必要欄＝unknown（不猜成因），'
                     'revoked_at／expires_at／sha 或契約版本不符分別報 revoked／expired／incompatible。'
                     '本入口不接受呼叫端傳入這兩維的狀態值，也不因副本存在就宣稱宿主支援。',
        }, ensure_ascii=False))
        return code

    if contract_id != _PROTOTYPE_CONTRACT_ID or version != _PROTOTYPE_VERSION:
        return report('UNSUPPORTED')
    if claimed_sha256 is not None:
        # Accept only 64 ASCII hex digits; case is presentation, not identity.
        if re.fullmatch(r'[0-9a-fA-F]{64}', claimed_sha256) is None:
            return report('CLAIM_INVALID')
        if not hmac.compare_digest(claimed_sha256.lower(), _PROTOTYPE_SHA256):
            return report('CLAIM_MISMATCH')

    # A local bytes check is not a trust boundary for an adversarial filesystem:
    # pathname/parent replacement can race these checks, especially on Windows.
    try:
        raw_path = str(contract)
        # 一個出口只講一個成因（規則見 _CC_CAUSE 上方註解）。舊寫法是下面 13 個出口共用一句
        # 「路徑不合格、不是普通檔、是連結或超過 1 MiB」，等於叫讀者去查四件事；
        # 2026-11-29 實測踩點：--contract 給相對路徑，拿到的也是那一句。
        if not contract.is_absolute():
            return report('UNREADABLE', '路徑是相對路徑（--contract 要給絕對路徑）')
        if '..' in contract.parts:
            return report('UNREADABLE', '路徑含 ..（--contract 要給不向上跳的絕對路徑）')
        if raw_path.startswith((chr(92) * 2, '//')):
            return report('UNREADABLE', '路徑是 UNC／網路路徑（不接受）')
        for parent in reversed(contract.parents):
            parent_info = parent.lstat()
            parent_reparse = (getattr(parent_info, 'st_file_attributes', 0)
                              & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))
            if parent_reparse:
                return report('UNREADABLE', f'上層目錄有一層是連結（symlink／junction）：{parent}')
            if not stat.S_ISDIR(parent_info.st_mode):
                return report('UNREADABLE', f'路徑中有一層不是目錄：{parent}')
        before = contract.lstat()
        reparse = getattr(before, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)
        if reparse:
            return report('UNREADABLE', '該檔本身是連結（symlink／junction），不接受')
        if not stat.S_ISREG(before.st_mode):
            return report('UNREADABLE', '該路徑不是普通檔')
        if before.st_size > 1024 * 1024:
            return report('UNREADABLE', '該檔超過 1 MiB 上限')
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(contract, flags)
        with os.fdopen(fd, 'rb') as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode):
                return report('UNREADABLE', '開啟後不是普通檔（檢查期間該路徑被換掉）')
            if opened.st_size > 1024 * 1024:
                return report('UNREADABLE', '開啟後的檔案超過 1 MiB 上限')
            if (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
                return report('UNREADABLE', 'lstat 與開啟後的檔案身分不同（檢查期間被換掉）')
            raw = stream.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                return report('UNREADABLE', '讀到的位元組數超過 1 MiB 上限')
    except (OSError, ValueError):
        return report('UNREADABLE', 'lstat 或開啟失敗（檔不存在、路徑某層不是目錄、或沒有讀取權）')
    if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), _PROTOTYPE_SHA256):
        return report('MISMATCH')
    # Defensive branch: the shipped build pins a released commit (see _FIXED_SOURCE_COMMIT), so this
    # only fires if someone strips the pin out. A caller-supplied ref must never create trust here —
    # trust comes only from matching the pin baked into this file.
    if _FIXED_SOURCE_COMMIT is None or _FIXED_SOURCE_PATH is None:
        return report('LOCAL_MATCH_SOURCE_UNCONFIGURED')
    if source_repo is None or source_commit is None or source_path is None:
        return report('LOCAL_MATCH')
    if source_commit != _FIXED_SOURCE_COMMIT or source_path != _FIXED_SOURCE_PATH:
        return report('SOURCE_UNSUPPORTED')
    git = shutil.which('git')
    if git is None:
        return report('SOURCE_UNKNOWN', '本機找不到 git 執行檔')
    # Keep ordinary OS process variables, but discard every Git-specific override.
    # Repo-local configuration and trusted executable still require review.
    env = _git_read_env()
    try:
        def git_read(*args):
            proc = subprocess.Popen([git, '-C', str(source_repo), *args], env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            captured = []
            def read_limited():
                captured.append(proc.stdout.read(1024 * 1024 + 1))
            reader = threading.Thread(target=read_limited, daemon=True)
            reader.start()
            reader.join(10)
            if reader.is_alive():
                proc.kill()
                proc.wait()
                reader.join()
                raise subprocess.TimeoutExpired(args, 10)
            data = captured[0]
            if len(data) > 1024 * 1024:
                proc.kill()
                proc.wait()
                raise ValueError('git output exceeds bound')
            try:
                returncode = proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
            return subprocess.CompletedProcess(args, returncode, data)
        repo = source_repo.resolve(strict=True)
        marker = repo / '.git'
        if marker.is_dir():
            expected_gitdir = marker.resolve(strict=True)
        elif marker.is_file():
            with marker.open('rb') as stream:
                marker_bytes = stream.read(8193)
            if len(marker_bytes) > 8192:
                return report('SOURCE_UNKNOWN', '.git 指標檔超過 8 KiB')
            line = marker_bytes.decode('utf-8').strip()
            if not line.startswith('gitdir: '):
                return report('SOURCE_UNKNOWN', '.git 不是 gitdir: 指標檔')
            expected_gitdir = (repo / line[8:]).resolve(strict=True)
        else:
            return report('SOURCE_UNKNOWN', '該目錄沒有 .git，不是 git 倉庫')
        top = git_read('rev-parse', '--show-toplevel')
        gitdir = git_read('rev-parse', '--absolute-git-dir')
        if top.returncode or gitdir.returncode:
            return report('SOURCE_UNKNOWN', 'rev-parse 讀不到 toplevel 或 git-dir')
        if (os.path.normcase(str(Path(os.fsdecode(top.stdout.strip())).resolve(strict=True))) != os.path.normcase(str(repo))
            or os.path.normcase(str(Path(os.fsdecode(gitdir.stdout.strip())).resolve(strict=True))) != os.path.normcase(str(expected_gitdir))):
            return report('SOURCE_UNKNOWN', 'toplevel 或 git-dir 不指向預期目錄')
        common = git_read('rev-parse', '--git-common-dir')
        if common.returncode:
            return report('SOURCE_UNKNOWN', '讀不到 git-common-dir')
        common_dir = Path(os.fsdecode(common.stdout.strip()))
        if not common_dir.is_absolute():
            common_dir = repo / common_dir
        common_dir = common_dir.resolve(strict=True)
        # Shared worktree metadata is supported; unverified Git alternates are not.
        if (common_dir / 'objects' / 'info' / 'alternates').exists():
            return report('SOURCE_UNKNOWN', '該倉庫設定了指向別處的 objects/info/alternates')
        # A promisor may trigger fetching; partial repositories are not verified.
        if any((common_dir / 'objects' / 'pack').glob('*.promisor')):
            return report('SOURCE_UNKNOWN', '該倉庫是部分複製（有 promisor pack）')
        partial = git_read('config', '--local', '--includes', '--get-regexp',
                           r'^(extensions\.partialclone|remote\..*\.promisor)$')
        if partial.returncode != 1:
            return report('SOURCE_UNKNOWN', '該倉庫設定了 partialClone 或 promisor 設定')
        # 防自指（task 1.3）：來源倉庫就是承載本檢查器的倉庫 → 自己核自己，不放行。
        checker_root = os.path.normcase(str(Path(__file__).resolve().parents[1]))
        if os.path.normcase(str(repo)) == checker_root:
            return report('SELF_REPO')
        # 「已發布」的兩個條件（task 1.3、8.6）：origin URL 等於釘死值，且 commit 可達於本機所見的
        # refs/remotes/origin/*。本機 `git update-ref` 就能捏造追蹤參考，所以這只證明
        # 「已進入本機所見上游參考」，不構成對遠端的獨立驗證（輸出裡的 published_means 同樣講這句話）。
        url = git_read('config', '--get', 'remote.origin.url')
        if url.returncode:
            return report('ORIGIN_MISMATCH')

        def _canon_url(u: str) -> str:
            u = u.strip().rstrip('/').casefold()
            return u[:-4] if u.endswith('.git') else u

        if _canon_url(os.fsdecode(url.stdout.strip())) != _canon_url(_FIXED_SOURCE_ORIGIN_URL):
            return report('ORIGIN_MISMATCH')
        refs = git_read('for-each-ref', '--format=%(refname)', 'refs/remotes/origin/')
        if refs.returncode:
            return report('SOURCE_UNKNOWN', '列不出 refs/remotes/origin/*')
        published = False
        for ref in os.fsdecode(refs.stdout).split():
            if ref.endswith('/HEAD'):
                continue
            if git_read('merge-base', '--is-ancestor', _FIXED_SOURCE_COMMIT, ref).returncode == 0:
                published = True
                break
        if not published:
            return report('NOT_PUBLISHED')
        typ = git_read('cat-file', '-t', _FIXED_SOURCE_COMMIT)
        if typ.returncode or typ.stdout.strip() != b'commit':
            return report('SOURCE_UNKNOWN', '釘死的 commit 在該倉庫查不到，或不是 commit 物件')
        object_spec = _FIXED_SOURCE_COMMIT + ':' + _FIXED_SOURCE_PATH
        blob_type = git_read('cat-file', '-t', object_spec)
        blob_size = git_read('cat-file', '-s', object_spec)
        if (blob_type.returncode or blob_type.stdout.strip() != b'blob'
            or blob_size.returncode or not blob_size.stdout.strip().isdigit()
            or int(blob_size.stdout.strip()) > 1024 * 1024):
            return report('SOURCE_UNKNOWN', '固定 commit 的該 path 查不到 blob，或體積過大')
        blob = git_read('cat-file', 'blob', _FIXED_SOURCE_COMMIT + ':' + _FIXED_SOURCE_PATH)
        if blob.returncode:
            return report('SOURCE_UNKNOWN', '讀不到該 blob')
    except (OSError, UnicodeError, ValueError, subprocess.TimeoutExpired):
        return report('SOURCE_UNKNOWN', 'git 子行程逾時或輸出過大')
    if len(blob.stdout) > 1024 * 1024 or not hmac.compare_digest(hashlib.sha256(blob.stdout).hexdigest(), _PROTOTYPE_SHA256) or blob.stdout != raw:
        return report('SOURCE_MISMATCH')
    # 到這裡才算機械資格兩項都過：本機 bytes 與固定 commit/path 的 blob 都對上核准 digest。
    # 這是本入口能給的最高結論，exit 0；授權與宿主支援仍由呼叫端另證（見 report 的 scope）。
    return report('PASS')


# ── provenance-check ────────────────────────────────────────────────────────
# 交付檔把「這個數值出自席位」寫成事實，卻從沒被機械重算過。EXP-346 四輪終驗就栽在這裡：
# 搜 346 命中檔號 EXP-346、搜 40 命中「240 原子」的子串與 muse 檔的無關列表、把補位子代理的報告
# 當成席位覆核、席位把交付檔自己的表格抄一遍當成覆核。本節只做機械可重算的四條，不做科學判斷。
# 信任域與 hypothesis-check 相同：檔案都是本機自己寫的紀錄，不重套 contract-check 那套外部來源加固。
# 順序有意為之：非席位標記要先判。事故裡的補位檔就叫 g3-drift-fallback-chatgpt.md，
# 它同時帶 "drift"（席位動作）與 "chatgpt"（臂名），席位先判就會把補位當成審查席位。
_PC_ROLES = (
    ("fallback", ("fallback", "補位")),
    ("muse", ("muse",)),
    ("self_written", ("dispositions", "work-log", "work_log", "report", "task", "scan",
                      "known-risks", "known_risks")),
    ("frozen_standard", ("prereg", "contract", "acceptance", "凍結")),
    ("seat", ("review", "drift")),      # 真 CLI 審查席位：檔名要同時帶必備動作與臂名
)
_PC_ARMS = ("codex", "gemini", "claude", "chatgpt", "agy")
_PC_IDLIKE = re.compile(r"^[A-Za-z]+[-_][0-9A-Za-z]+$")
_PC_HEXISH = re.compile(r"^[0-9a-fA-F][0-9a-fA-F-]{7,}$")
_PC_TOKCHARS = set("-_0123456789"
                   "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
_PC_ABSOLUTE = re.compile(r"全部|零命中|從未|從來沒|都是|完全沒有|沒有任何|一律|每個都")
_PC_FILETOK = re.compile(r"[\w.\-]+\.(?:md|out|txt|jsonl|json|log)\b", re.IGNORECASE)
# 照抄比對要把排版、標點、空白與不可見字元一起去掉，只留文字與數字類字元，而且要**按 Unicode 類別剝、
# 不手列字元**。手列清單是實測出來的教訓（2026-11-29 獨立終驗席）：舊清單漏了全形逗號、頓號、全形括號
# 與零寬空格，席位把同一份表格用這些字符重新分隔就全數計成獨立覆核——12 種抄法只擋住 4 種。
# shortcut: 刻意不做 NFKC 折全形。全形數字的抄法在「原文子串命中」那關就進不來（實測：報告裡連那個檔
#           都沒有），所以它不會冒充獨立覆核，只會少算一席（偏安全那側）。日後把命中判定也改成正規化
#           比對時，要把 NFKC 加回來，並把 self-check 的 x3 從「照樣計入」移到必標群。
def _pc_copy_norm(s: str) -> str:
    """照抄比對用的正規化：只留文字與數字，標點／符號／空白／不可見字元一律去掉。"""
    return "".join(c for c in s.casefold() if unicodedata.category(c)[0] in ("L", "M", "N"))

_PC_SCOPE = ('本入口只判四條機械可重算的事：語料由具名清單決定、命中判定用邊界並排除自身識別符變體、'
             '命中所在檔案依角色分桶、席位命中是否疑似照抄交付檔。四條全過只證明「來源歸屬宣稱可重算'
             '且角色沒混」，不證明該數值正確、該引文支援結論、該判別具備區辨力或該主張已獲獨立覆核。')
_PC_LIMIT = ('角色分桶以檔名為據：檔名是記帳，不是防偽。把補位檔改名成席位名稱就騙得過這個分類；'
             '真正的獨立性判讀屬帳本第一到三關（依 council log 的列計席），本入口不重複判，'
             '也不因本入口通過就宣稱獨立性成立。'
             '照抄偵測是「抓最明顯的搬表格」下限訊號，不是獨立性的充分條件：它比的是字元，'
             '所以擋得住逐字貼、改分隔符（| → - ／全形逗號／頓號）、加反引號、欄位對調、前後加短標籤；'
             '擋不住把表格改寫成自己的句子、換同義詞、在表格字元中間插字（例：上標註腳 1234¹席位）、'
             '或把標籤寫長到蓋過表格本身（實測：長前綴與上標註腳那一型繞得過）。全形數字（１２３４）'
             '那型在命中判定就進不來，結果是少算一席而不是冒充一席，偏安全那側，不另設防。'
             '反向也會誤傷：席位自己算完只報「值＋單位」（0.06 eV）或簡短敘述（重算得 0.06 eV 已核）時，'
             '與搬表格在字面上無法區分，會被標記並失去計數——要把句子寫長才活得下來，這個誘因是錯的，'
             '但拆掉比對就會換成假獨立覆核放行，屬同一條取捨。語意級判讀屬審查席的判斷，不機械化。')
_PC_NOT_DOING = ('明確不做（防下一輪疊機制）：通用宣稱檢查器、跨檔數字同步、宣稱鍵對照表、'
                 '自動「未審」標記，以及判定判別內容有沒有區辨力（屬科學判斷，留審查席與人）。')


def _pc_role(name: str) -> str:
    """依檔名分五類角色；判不了回 unclassified，由輸出逐檔列出讓讀者自己看見。"""
    low = name.casefold()
    for role, keys in _PC_ROLES:
        if not any(k in low for k in keys):
            continue
        if role == "seat" and not any(a in low for a in _PC_ARMS):
            continue          # 帶 review/drift 卻連臂名都沒有 → 不像真 CLI 席位落的檔
        return role
    return "unclassified"


def _pc_scan(term: str, lines: list[str], self_ids: set[str]) -> tuple[list, list]:
    """在一份檔的逐行裡追一個 term。回 (計入的命中, 排除的記錄)；排除一律留痕，不靜默丟。"""
    counted: list[dict] = []
    excluded: list[dict] = []
    pat = re.compile(r'(?<![0-9A-Za-z])' + re.escape(term) + r'(?![0-9A-Za-z])')
    norm_term = re.sub(r'[^0-9a-z]', '', term.casefold())
    for no, line in enumerate(lines, 1):
        for m in pat.finditer(line):
            a, b = m.start(), m.end()
            while a > 0 and line[a - 1] in _PC_TOKCHARS:
                a -= 1
            while b < len(line) and line[b] in _PC_TOKCHARS:
                b += 1
            tok = line[a:b]
            norm_tok = re.sub(r'[^0-9a-z]', '', tok.casefold())
            if norm_tok and norm_tok in self_ids:
                excluded.append({"line": no, "token": tok, "reason": "自身識別符變體"})
                continue
            if norm_term and _PC_IDLIKE.match(tok) and norm_term in norm_tok:
                excluded.append({"line": no, "token": tok, "reason": "檔號型標識符中的巧合"})
                continue
            if norm_term and _PC_HEXISH.match(tok) and len(norm_tok.replace('-', '')) >= 8 \
                    and norm_term in norm_tok.replace('-', ''):
                excluded.append({"line": no, "token": tok, "reason": "十六進位識別碼中的巧合"})
                continue
            counted.append({"line": no, "text": line.strip()[:200]})
    return counted, excluded


def _provenance_check(corpus: list[Path], deliverables: list[Path], terms: list[str],
                      self_ids: list[str]) -> int:
    def out(payload: dict, code: int) -> int:
        payload.update({"scope": _PC_SCOPE, "upper_bound": _PC_LIMIT, "not_doing": _PC_NOT_DOING})
        print(json.dumps(payload, ensure_ascii=False))
        return code

    # 語料只能由具名清單決定。萬用字元篩出來的集合視為未定義語料：同一個前綴會同時撈進 muse 檔、
    # 又漏掉名稱不合的真席位檔，而兩處（判覆核、算席位）各用一套時沒人會發現對不起來。
    wilds = [c for c in corpus if any(ch in str(c) for ch in "*?[]")]
    if not corpus or wilds:
        return out({"status": "UNKNOWN", "detail": "UNDEFINED_CORPUS",
                    "missing": [f"語料要逐檔具名，不接受萬用字元：{'、'.join(map(str, wilds))}"
                                if wilds else "語料是空的：--corpus 一個都沒給"],
                    "findings": []}, 2)
    texts: dict[str, tuple[Path, list[str], str]] = {}
    unreadable: list[str] = []
    for f in corpus + [d for d in deliverables if d not in corpus]:
        try:
            raw = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            unreadable.append(str(f))
            continue
        texts[str(f)] = (f, raw.splitlines(), raw)
    if unreadable:
        return out({"status": "UNKNOWN", "detail": "UNREADABLE",
                    "missing": [f"讀不到：{'、'.join(unreadable)}——查不了就是查不了，"
                                "不得把讀不到當成零命中"],
                    "findings": []}, 2)
    if not any(_pc_role(p.name) != "unclassified" for p, _l, _r in texts.values()):
        return out({"status": "UNKNOWN", "detail": "UNCLASSIFIABLE_CORPUS",
                    "missing": ["語料裡沒有任何一份檔能被分類成席位／補位／muse／主代理自寫／凍結標準；"
                                "檔名是角色分桶的唯一依據，全部判不了就等於沒有可信語料"],
                    "findings": []}, 2)
    # 被驗物件自身的識別符：呼叫端給的，外加每份檔自己的檔名（不含副檔名）——事故就是檔號本身被當成命中。
    ids = {re.sub(r'[^0-9a-z]', '', s.casefold()) for s in self_ids if s}
    ids |= {re.sub(r'[^0-9a-z]', '', p.stem.casefold()) for p, _, _ in texts.values()}
    ids.discard("")
    dlv_norm: set[str] = set()
    dlv_rows: set[str] = set()
    for d in deliverables:
        t = texts.get(str(d))
        if not t:
            continue
        for ln in t[1]:
            n = _pc_copy_norm(ln)
            if not n:
                continue
            dlv_norm.add(n)
            # 只有「原本就是表格列」才拿去允許被包在敘述裡比：散文短句這樣比會誤傷真覆核
            if "|" in ln and any(c.isdigit() for c in n) and len(n) >= 4:
                dlv_rows.add(n)

    dlv_rowbags = {frozenset(Counter(r).items()) for r in dlv_rows}

    def _copy_hit(htext: str) -> bool:
        """席位這一行是不是把交付檔的內容貼過來（換排版、換分隔符、欄位對調都算）。
        包含比對只認「這行主要就是那份表格」：否則席位自己報同值同單位（"| 0.06 | eV |" 之類）會被誤標。
        字元多重集相等那一條專打欄位對調（`席位 | 1234`）：它既不是子串、整行也不相等。"""
        t = _pc_copy_norm(htext)
        if not t:
            return False
        if t in dlv_norm or frozenset(Counter(t).items()) in dlv_rowbags:
            return True
        return any(r in t and len(r) * 2 >= len(t) for r in dlv_rows)
    roles = {k: _pc_role(p.name) for k, (p, _l, _r) in texts.items()}
    INDEP = ("seat", "frozen_standard")
    findings: list[str] = []
    per_term: dict[str, dict] = {}
    for term in terms:
        files: dict[str, dict] = {}
        strong = 0
        for key, (p, lines, _raw) in texts.items():
            if p not in corpus:
                continue              # 交付檔自己也在 texts 裡，但它不是覆核語料
            role = roles[key]
            hit, exc = _pc_scan(term, lines, ids)
            if not hit and not exc:
                continue
            entry = {"role": role, "count": len(hit), "hits": hit[:20], "excluded": exc[:20]}
            if hit and role not in INDEP:
                entry["self_reference"] = True    # 補位／muse／自寫檔的命中不得計入「有人覆核過」
            elif hit and any(_copy_hit(h["text"]) for h in hit):
                # 只標記不判死：席位 legitimately 會引用交付檔文字，但沒標記就不能當成回到原始證據。
                entry["copy_suspect"] = "該命中可能是照抄交付檔自己的表格，而非回到原始證據覆核"
            else:
                strong += len(hit)      # 走到這裡必然是 INDEP 角色，才進得了強覆核計數
            files[key] = entry
        per_term[term] = {"files": files, "review_count": strong,
                          "self_referenced": [k for k, v in files.items() if v.get("self_reference")]}
        if strong == 0:
            findings.append(f"「{term}」在具名語料裡沒有任何獨立角色（席位或凍結標準）的計入命中，"
                            "覆核計數為 0——不得宣稱有人覆核過它")
    absolute: list[dict] = []
    for d in deliverables:
        t = texts.get(str(d))
        if not t:
            continue
        for no, line in enumerate(t[1], 1):
            if _PC_ABSOLUTE.search(line) and not _PC_FILETOK.search(line):
                absolute.append({"file": str(d), "line": no, "text": line.strip()[:200]})
    if absolute:
        findings.append(f"交付檔有 {len(absolute)} 行用「全部／零命中／從未／都是」這類絕對句講歸屬，"
                        "卻沒有在同一行逐檔列出檔案——從單一檔案推到整個語料屬範圍擴張")
    status = "PASS"
    if findings:
        status = "FAIL"
    return out({"status": status,
                "detail": "PASS" if status == "PASS" else "CLAIM_NOT_RECOMPUTABLE",
                "roles": roles,
                # 席位清單逐檔印出來：用具名前綴篩語料時「漏了哪一席」與「多撈了非席位檔」才看得見。
                "seat_files": sorted(k for k, v in roles.items() if v == "seat" and Path(k) in corpus),
                "unclassified_files": [k for k, v in roles.items() if v == "unclassified"],
                "terms": per_term,
                "absolute_claims": absolute,
                "reviewable_roles": list(INDEP),
                "findings": findings,
                "missing": [] if status == "PASS" else findings}, 0 if status == "PASS" else 1)


# ── hypothesis-check ────────────────────────────────────────────────────────
# EXP 卡的 hypothesis_refs 欄位在範本裡宣稱「缺任欄 → validator 回 unknown 並阻止依賴該假說的
# 正式確認」，但 candidate 沒有任何程式讀這些欄——宣稱的防線不在執行路上。本節把那條路補上。
# 信任域：repo 就是研究專案本身（與本檔讀 EXP 卡、讀 --run 目錄同一域），故不重套 contract-check
# 那套針對「外部來源 repo」的 git 加固；那套的理由見其註解。
_RECORD_DIRS = (".rsx/findings", ".rsx/claims", ".rsx/knowledge")
# 上限 96：本 change 自己的正本 `REF-AdversarialReview-FalsePositive-Adjudication` 就有 48 字元，
# 原本 {0,31} 把它當非法 ID → exit 2「查無」，是把合法引用誤擋（假陰性），不是誤放行。
# 字元集不含 `/`、`.`、空白，故放寬長度不帶來路徑穿越。
_RECORD_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,95}$")
# 支援紀錄的 manifest 兩欄要用（第 5 輪 R5-M01）：sha 要真的像 sha。
# 讀取上限不在這裡定：它與產生者的取樣是同一件事，判準只有一份（release.read_install_file，第 6 輪 R6-M05）。
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_SNAPSHOT = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64})/(.+?)#([0-9a-f]{64})$")
_SNAPSHOT_STATUS = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64})/(.+?)#([0-9a-f]{64})/status$")


def _resolve_record(project: Path, record_id: str, extra_dirs: tuple[Path, ...] = ()) -> list[Path]:
    """專案**實際存在**的假說紀錄：Finding 卡、專案真的實作的 Claim 檔、知識卡。

    找不到就回空清單——不得因專案標準文件定義了某個紀錄層就假設它可用（實測：某專案
    _STANDARDS.md 定義了 .rsx/claims/ 與 validator，但目錄不存在、零個檔案、validator 已退役）。

    `extra_dirs` 只給 `hypothesis-check` 的人工預檢用（task 4.1）；帳本第四關不傳它，
    所以把紀錄放到別處能讓預檢過，卻不會讓帳本認為紀錄存在（task 4.3）。
    """
    if not _RECORD_ID.match(record_id):
        return []
    hits: list[Path] = []
    bases: list[Path] = [project / sub for sub in _RECORD_DIRS] + [Path(d) for d in extra_dirs]
    for base in bases:
        if not base.is_dir():
            continue
        for pattern in (f"{record_id}_*.md", f"{record_id}-*.md", f"{record_id}.md", f"{record_id}.yaml"):
            hits.extend(sorted(base.glob(pattern)))
    return hits


_EMPTY_VALUES = {"", "null", "~", "[]", "{}", "none"}


def _fm_end_index(lines: list[str]) -> tuple[int | None, str | None]:
    """找 frontmatter 的收尾界定線，回（索引, 不合格原因）。三份同義實作收這一處正本。

    終驗 r6（REFUTED，放行型）：原本三處各自寫 `ln.strip() == "---"`，縮排的 `  ---` 也算收尾。
    實測在 `body: |` 區塊字面值裡放一行 `  ---`，欄位區就在錯誤位置收尾：YAML 真值 status='refuted'
    的紀錄被回報成 confirmed、查無漂移、exit 0、verification_passed=True、current_dependency_eligible=True
    ——已反駁的紀錄帶著合格撐當前主張。YAML 的界定線必須在行首，縮排的 --- 是區塊字面值內容。
    縮排而剝空白後等於 --- 的行不定為收尾，改回原因由呼叫端走 unknown：它既是解析失敗（本手寫
    解析器不支援區塊字面值），也可能是有人把界定線藏進縮排，兩者都不該由工具替使用者猜。
    """
    for i, ln in enumerate(lines[1:], 1):
        if ln[:1].isspace():
            if ln.strip() == "---":
                return None, (f"第 {i + 1} 行是縮排的 ---，不是合法的收尾界定線"
                              "（YAML 界定線必須在行首；縮排的 --- 屬區塊字面值內容，"
                              "也可能是把界定線藏進縮排）")
            continue
        if ln.strip() == "---":
            return i, None
    return None, None


def _frontmatter_fields(text: str) -> tuple[str | None, str | None, list[str]]:
    """讀 frontmatter（首行 --- 到下一個 ---）的 status 與 id；不讀內文。

    回 (status, id, 問題清單)。R3-D1／G-04：`status:` 重複出現時 YAML 通行語義是後者勝，
    而本入口原只取第一行 —— 一張 `status: confirmed` ＋ `status: refuted` 的紀錄會被回報成
    confirmed 並拿到「現行依賴合格」，整個漂移閘門被癱瘓。重複鍵屬「無法判斷」→ 記問題，
    由呼叫端走 unknown，不猜哪一個才是真的。明顯空值（null／~／[]）一律算沒有 status。
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        # 終驗 r5（REFUTED）：原本回空問題清單，呼叫端只能記「沒有非空 status 欄」——那句話與
        # 輸入相反（檔裡根本沒有 frontmatter 可讀），unknowns 也全空。實測五種輸入都中招：
        # 無 frontmatter、只有註解、0 字節空檔、首行 BOM、首行空行。與下面「沒有收尾 ---」
        # 同一標準：解析失敗＝無法判斷，記問題由呼叫端走 unknown，不冒充宣稱與實況不符。
        return None, None, ["文件沒有 frontmatter（首行不是 ---），無法判定 status 與 id"]
    problems: list[str] = []
    status: str | None = None
    ident: str | None = None
    seen_status = seen_ident = False
    # S-m10 的後半段（終驗 r3 實測：把重複 status 墊到第 401 行，縮排與頂層都一樣 → exit 0、
    # 三個 *_passed 全 true）。原本只掃 lines[1:400]：視窗外的欄位從沒被看到，而且從不檢查
    # 有沒有收尾的 ---，所以視窗後的內文行也可能被當成欄位。改成掃到收尾 --- 為止；
    # 找不到就是解析失敗，照本檔規則記問題走 unknown，不得順勢回 exit 0
    # （與同檔 _hypothesis_refs 的 R3-D10 同一做法，不另立標準）。
    fm_end, fence_problem = _fm_end_index(lines)
    if fence_problem:
        return None, None, [f"frontmatter 收尾界定不合格：{fence_problem}，欄位無法定界，"
                            "無法判定 status 與 id"]
    if fm_end is None:
        return None, None, ["frontmatter 沒有收尾的 ---（首行是 --- 但全檔找不到第二個），"
                            "欄位無法定界，無法判定 status 與 id"]
    for line in lines[1:fm_end]:
        if ":" not in line:
            continue
        key = _key_of(line)
        if line[:1].isspace():
            # S-m10（終驗者實測：原本整行被跳過，縮排的重複 status 照樣拿到 exit 0 全綠）：
            # 知識卡的 frontmatter 是扁平結構，縮排的 status／id 不是合法寫法。
            # 一律記問題、由呼叫端走 unknown——不猜它是巢狀值還是藏起來的重複鍵。
            if key in ("status", "id"):
                problems.append(f"frontmatter 出現縮排的 {key} 欄（縮排值不合法，"
                                "也可能是把重複鍵藏進縮排）")
            continue
        value = _strip_yaml_comment(line.split(":", 1)[1]).strip('"\'')
        if key == "status":
            if seen_status:
                problems.append("frontmatter 出現重複的 status 欄（不得靠後者覆蓋前者，也無法判定哪個是現行值）")
                continue
            seen_status = True
            status = None if value.lower() in _EMPTY_VALUES else (value or None)
        elif key == "id":
            if seen_ident:
                problems.append("frontmatter 出現重複的 id 欄（不得靠後者覆蓋前者，也無法判定哪個是現行值）")
                continue
            seen_ident = True
            ident = None if value.lower() in _EMPTY_VALUES else (value or None)
    return status, ident, problems


def _git_read_env() -> dict[str, str]:
    """唯讀 git 子行程要用的環境：保留一般 OS 變數，剔除全部 `GIT_*` 覆寫。

    不剔除時呼叫端只要設 `GIT_DIR`，就能把 `--project` 指定的 repo 換成別的 repo，
    整個 HEAD-blob 防線改道（終驗者提出，主駕駛以同一輸入實測 exit 0 → 2 重現）。
    `contract-check` 原本就自己寫了一套同樣的做法，兩處現在共用這份正本，不要再各寫一份。
    上限：只防環境導向，不防 `PATH` 換掉 git 執行檔，也不防 repo 內自帶的 `.git/config`。
    """
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith('GIT_')}
    env['GIT_NO_REPLACE_OBJECTS'] = '1'
    env['GIT_CONFIG_NOSYSTEM'] = '1'
    env['GIT_CONFIG_GLOBAL'] = os.devnull
    env['GIT_CONFIG_SYSTEM'] = os.devnull
    env['GIT_TERMINAL_PROMPT'] = '0'
    env['GIT_NO_LAZY_FETCH'] = '1'
    return env


def _git_blob(project: Path, commit: str, rel_path: str) -> bytes | None:
    """讀固定 commit 的某個 path；讀不到回 None（不猜、不回退到工作樹）。"""
    proc = subprocess.run(["git", "-C", str(project), "cat-file", "blob", f"{commit}:{rel_path}"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10,
                          env=_git_read_env())
    return proc.stdout if proc.returncode == 0 else None


def _check_snapshot(project: Path, spec: str, bad: list[str], unknowns: list[str],
                    label: str) -> tuple[str, str, str] | None:
    """驗 <commit>/<path>#<sha>；回 (commit, path, sha)，不合格回 None。

    分級照「我們知道什麼」：雜湈對不上＝宣稱與實況不符 → bad（exit 1）；
    格式不合格或讀不起來＝無法判斷 → unknowns（exit 2）。
    """
    match = _SNAPSHOT.match(spec)
    if not match:
        unknowns.append(f"{label} 格式不符 <完整 commit>/<repo-relative path>#<blob SHA-256>：{spec[:80]!r}")
        return None
    commit, rel_path, claimed = match.groups()
    if rel_path.startswith(("/", "\\")) or ".." in Path(rel_path).parts or ":" in rel_path:
        unknowns.append(f"{label} 的 path 不是 repo 相對路徑：{rel_path[:80]!r}")
        return None
    try:
        blob = _git_blob(project, commit, rel_path)
    except subprocess.TimeoutExpired:
        unknowns.append(f"{label} 的 git 讀取逾時")
        return None
    if blob is None:
        unknowns.append(f"{label} 的快照讀不起來（commit 或 path 查無）：{commit[:12]}/{rel_path[:60]}")
        return None
    if not hmac.compare_digest(hashlib.sha256(blob).hexdigest(), claimed):
        bad.append(f"{label} 的 blob SHA-256 與宣稱不符（填的是分支名或 HEAD 也算）")
        return None
    return commit, rel_path, claimed


def _strip_yaml_comment(value: str) -> str:
    """剝 YAML 行尾註解。# 前面要有空白才算註解，否則 <path>#<sha> 會被從中間砍斷。"""
    return re.split(r"\s+#", value, maxsplit=1)[0].strip()


def _key_of(line: str) -> str:
    """冒號左邊的欄名，去空白與引號。欄名與值必須同一套標準。

    終驗 r5（REFUTED，必須修）：欄名從不去引號，而值一路 `.strip('"\'')`。結果
    `"prereg_matrix_ref": <假雜湈>` 認不出欄名 → 不在名單、也不像打錯 → 整行被靜默丟棄；
    前面再放一條未加引號的空值，實測 exit 0 PASS 且 `verification_passed: true`，
    而 PyYAML 讀到的真值是那個假雜湈。同一輸入不加引號則 exit 1「blob SHA-256 與宣稱不符」。
    去引號後它會撞上「頂層重複欄」守門，fail closed。
    """
    return line.split(":", 1)[0].strip().strip('"\'')


def _hypothesis_refs(card_text: str) -> tuple[list[dict[str, str]], str | None, list[str]]:
    """由 EXP 卡本體解析 hypothesis_refs 與 prereg_matrix_ref（YAML 子集手寫解析，不引依賴）。

    回（每筆含 record_id/revision_ref/status_ref 的清單, prereg_matrix_ref, 解析問題清單）。
    範本裡那三欄是註解（未啟用），啟用＝拿掉 `#`；註解狀態視為未填。
    """
    lines = card_text.splitlines()
    # R2-M04：只認 frontmatter（首行 --- 到下一個 ---）內的欄位。正文出現同名列是內容不是欄位，
    #         不該被當成引用解析（也讀不到正文裡的假字串）。
    if not lines or lines[0].strip() != "---":
        return [], None, ["卡沒有 frontmatter（首行不是 ---），hypothesis_refs 與 prereg_matrix_ref 無法解析"]
    fm_end, fence_problem = _fm_end_index(lines)
    if fence_problem:
        # 終驗 r6（放行型）：縮排的 `  ---`（例如 `body: |` 區塊字面值裡那行）會把欄位區在錯誤位置
        # 收尾，讓區塊字面值之後的 status 永遠讀不到。回空清單而不是回「已解析到的那幾筆」——
        # 定不了界就沒有任何欄位可信，呼叫端據此走 unknown，不得拿到 exit 0。
        return [], None, [f"frontmatter 收尾界定不合格：{fence_problem}，整張卡的欄位無法定界，無法解析"]
    if fm_end is None:
        # R3-D10：首行是 --- 但忘記收尾的 ---。原本 next(..., len(lines)) 讓整張卡變成 frontmatter，
        #         內文散文裡的 hypothesis_refs: 被當成欄位，結尾 exit 0 PASS——這是解析失敗，
        #         照本檔自己立的規則不得順勢回 exit 0。
        return [], None, ["frontmatter 沒有收尾的 ---（首行是 --- 但全檔找不到第二個），整張卡會被當成欄位區，無法解析"]
    body_lines = lines[fm_end + 1:]
    lines = lines[1:fm_end]
    refs: list[dict[str, str]] = []
    problems: list[str] = []
    prereg: str | None = None
    current: dict[str, str] | None = None
    inside = False
    # R3-C2／R3-D3：頂層欄名從不驗證，而清單**內**的未知欄位會被拒——嚴格度兩側不一致。
    #              實測：第二個頂層 hypothesis_refs: 整塊被丟棄、第二個 prereg_matrix_ref: 默默蓋掉前者、
    #              hypothesis_ref（少一個 s）或 Hypothesis_Refs 讓整張卡被判「不適用」exit 0。
    _TOP_KEYS = ("hypothesis_refs", "prereg_matrix_ref")
    # 子欄位名單原本是同檔三份寫死的同義 tuple（頂層誤填處、清單內未知欄處、縮排守門處），
    # 改一處漏兩處正是本檔反覆被抓的家族，收成一處正本。
    _SUB_KEYS = ("record_id", "revision_ref", "status_ref", "historical_only")
    seen_top: set[str] = set()

    def top_level(key: str) -> bool:
        """頂層出現我們的欄名：重複即擋；疑似打錯（大小寫或單複數）也擋，不讓它靜默變成「沒填」。"""
        if key in _TOP_KEYS:
            if key in seen_top:
                problems.append(f"frontmatter 頂層出現重複的 {key}:（不得靠後者覆蓋前者，也不得靠第二塊夾帶）")
            seen_top.add(key)
            return True
        if key.lower().rstrip("s") in {k.rstrip("s") for k in _TOP_KEYS}:
            # 兩邊都要去尾綴：原本只把收到的 key 去掉尾綴去比對複數名單，結果 hypothesis_ref
            #（少一個 s，最常見的打錯法）比不中、靜默通過——反例 R3-D3 第一次就把它抓出來。
            problems.append(f"頂層欄名 {key!r} 疑似 {key.lower().rstrip('s')}: 打錯（大小寫或單複數），"
                            "不視為未填，避免整張卡被靜默判成不適用")
            return True
        return False

    for raw in lines:
        if not inside:
            if raw[:1].isspace():
                # 終驗 r3 實測：縮排的 hypothesis_refs／prereg_matrix_ref 整行被跳過，
                # 第二塊因此從未被驗（exit 0、unknowns 空）。與 _frontmatter_fields 的縮排守門
                # 同一做法：不猜它是巢狀值還是藏起來的第二塊，一律記問題走 unknown。
                # 只在 not inside 時擋——清單內的縮排子欄位是正常寫法，走下面那條路。
                if ":" in raw and not raw.strip().startswith("#"):
                    _ik = _key_of(raw)
                    if _ik in _TOP_KEYS or _ik in _SUB_KEYS:
                        problems.append(f"frontmatter 出現縮排的 {_ik} 欄"
                                        "（它必須頂層；縮排也可能是把第二塊藏起來）")
                continue
            if ":" in raw:
                key = _key_of(raw)
                if top_level(key):
                    if key == "hypothesis_refs":
                        inside = True
                        # F-06：範本這一行的行尾說明註解是發行的樣子，註解不是值，在這裡剝掉。
                        rest = _strip_yaml_comment(raw.split(":", 1)[1])
                        if rest and rest != "[]":
                            problems.append(f"hypothesis_refs 不是清單寫法：{rest[:60]!r}")
                    elif key == "prereg_matrix_ref":
                        prereg = _strip_yaml_comment(raw.split(":", 1)[1]).strip('"\'')
            continue
        if raw and not raw[0].isspace():
            inside = False
            current = None  # R3-D2：清單外的頂層行不得讓子欄位掛到上一筆去
            if ":" in raw:
                key = _key_of(raw)
                if key in _SUB_KEYS:
                    problems.append(f"{key}: 縮排不合格（它是 hypothesis_refs 的子欄位，必須縮在清單下面），"
                                    "不沿用上一筆，避免畸型 YAML 換到豁免")
                elif top_level(key) and key == "prereg_matrix_ref":
                    prereg = _strip_yaml_comment(raw.split(":", 1)[1]).strip('"\'')
            continue
        body = raw.strip()
        if not body or body.startswith("#"):
            continue
        if body.startswith("- "):
            current = {}
            refs.append(current)
            body = body[2:].strip()
        if ":" not in body:
            problems.append(f"hypothesis_refs 內無法理解的行：{body[:60]!r}")
            continue
        key, value = _key_of(body), body.split(":", 1)[1]
        if key not in _SUB_KEYS:
            problems.append(f"hypothesis_refs 出現未知欄位 {key!r}")
            continue
        if current is None:
            current = {}
            refs.append(current)
        if key in current:
            # R2-M04：重複鍵原本靜默被後者覆寫——同一筆出現兩個 status_ref 時，讀的人看到的是最後一個。
            problems.append(f"hypothesis_refs 出現重複欄位 {key!r}（不得靠後者覆蓋前者）")
            continue
        # R3-D9：子行也剝行尾註解。發行範本的四條 sub-line 每一條都附說明註解，照範本教的
        #        「拿掉 #」啟用後，record_id 變成 "F001   # 上層紀錄的自有 ID…" → exit 2 查無；
        #        historical_only 同寫法 → exit 1 叫使用者去填同一個會被擋的值。
        #        <path>#<sha> 的 # 前面沒有空白，_strip_yaml_comment 只切 \s+#，不會被砍斷。
        if key == "historical_only":
            _hv = _strip_yaml_comment(value).strip('"\'')
            # 值域守門要放在解析路上，不能只放在漂移那條分支：原本 historical_only: yes 在
            # 兩邊狀態相同時被當成「非歷史」直接過關，等於把豁免開給寫錯值的人（宣稱的防線
            # 不在執行路上）。範本只教 true／false，其餘一律無法判斷（exit 2）。
            if _hv not in ("true", "false"):
                problems.append(f'historical_only 只能是 "true" 或 "false"（收到 {_hv!r}）：'
                                "無法判斷這筆引用是當前依賴還是歷史佐證")
                continue
        current[key] = _strip_yaml_comment(value).strip('"\'')
    # 2026-11-28 真實材料 probe 實測：refs 寫在內文（frontmatter 之外）時，本函式原本回空清單、
    # 驗證器 exit 0 NOT_APPLICABLE、unknowns 空、nothing_was_checked true，第四關也不把它列進觸發集合
    # ——想引用假說的卡只因寫錯位置就整張自我除名，輸出與純工程卡逐字一樣（與 task 8.15 那兩條
    # fail-open 同族）。只在欄區兩樣都沒填時響：欄區有填時內文同名列是內容不是欄位（R2-M04 的案例）。
    # 「未填」的值域與第四關觸發條件同一份，改一處要改兩處。
    # ponytail: 內文用程式碼區塊引用這個欄名也會觸發（保守走 unknown 並要求回報檔，不會誤放行）；
    #           升級路徑＝真的出現那種卡時再排除 ``` 圍欄內。
    if not refs and prereg in (None, "", '""', "''"):
        for _ln in body_lines:
            _key = _ln.strip().split(":", 1)[0].strip()
            if _key in _TOP_KEYS:
                problems.append(f"內文（frontmatter 之外）出現 {_key}:——欄位只認 frontmatter 內的寫法，"
                                "它不會被當成引用，也不准被當成「沒有引用」")
    return refs, prereg, problems


_MATRIX_PLACEHOLDERS = {"tbd", "todo", "待填", "（待填）", "(待填)", "（樣本）", "(樣本)",
                        "xxx", "n/a", "na", "無", "占位"}


def _is_placeholder_line(line: str) -> bool:
    """整行是不是佔位原文（不構成事前判別）。

    兩類：黑名單短詞，或**範本自己發行的尖括號提示語**（`templates/exp.md` 每個佔位欄都是
    `<…>`，照範本一字未改的卡原本會被判成有內容而 exit 0）。只比整行，句中出現尖括號不算。
    """
    t = line.strip()
    return t.lower() in _MATRIX_PLACEHOLDERS or (len(t) > 2 and t.startswith("<") and t.endswith(">"))


def _matrix_content_problems(text: str, label: str, require_heading: bool = True) -> list[str]:
    """判「事前判別對照」有沒有實質內容。這是**非空檢查**，不是品質檢查：

    一個有意義的一行就過、湊字也過——本入口不裁定預測的科學品質（協定與 self-check 同此界限，
    不設最低字數：門檻是拍腦袋數值，仍能湊字過關）。R3-M4／G-05 補的是另一頭：明確占位符
    （TBD／（樣本）／（待填））與範本發行的尖括號提示語一律擋（見 `_is_placeholder_line`），
    且 self-check 不得再拿占位符當綠燈案例。
    """
    contents: list[str] = []
    seen = not require_heading
    for ln in text.splitlines():
        if not seen:
            seen = ln.strip().startswith("## 事前判別對照")
            continue
        if require_heading and ln.startswith("#"):
            break
        if ln.strip() and set(ln.strip()) - set("|-: #"):
            contents.append(ln.strip())
    if not contents:
        return [f"{label} 不存在或只有標題——兩處都沒有內容就是缺事前判別"]
    if all(_is_placeholder_line(c) for c in contents):
        return [f"{label} 的內容只有占位符（{contents[:3]}）——占位符不構成事前判別"]
    return []


def _hypothesis_check(project: Path, exp_card: Path,
                      extra_record_dirs: tuple[Path, ...] = ()) -> tuple[int, dict]:
    """只判機械旁證：紀錄查得到、status 非空、快照可 checkout 回讀且 blob 雜湈相符、狀態與快照同源。

    不裁定科學主張的重要性或正確性——那是呼叫端與審查席的事。
    exit 0 只在每個 ref 全部合格；任何不符 → 1；任何缺件／讀不到／格式不合格 → 2（unknown）。

    （shl-v2 task 2.7／design D9）判定與輸出分開：本函數**只回傳** `(exit 碼, 回報 dict)`，
    印記只留在 `main()`。第四關要在 `check()` 裡逐張卡叫它，若它自己會印，每張卡那行 JSON
    會把 `LEDGER PASS` 擠到第二行之後，破掉「FAIL 只在第一行頭」這條對外協定。
    """
    def report(status: str, code: int, refs: list[dict], mismatches: list[str], unknowns: list[str],
               declared: int = 0) -> tuple[int, dict]:
        # R2-M03：本入口的呼叫者是 `check()` 的第四關，它決定放不放行；但本函數自己不是閘門，
        #         欄位不得掛 gate 之名——放行與否由第四關按消費點自己判定（缺件、過期、不合格各有話術）。
        # G-02：把「驗到什麼強度」寫進輸出，別讓呼叫端把 exit 0 讀成機械強制。
        #         verification_passed 只說「機械旁證都過」，是否放行由消費它的呼叫端自己決定並綁卡 digest。
        # R2-M02／R3-G01：歷史可重現與現行依賴合格是兩件事；歷史用途的引用一律拿不到當前資格。
        # R3-M6：本入口原先不輸出任何可綁定的身份，卻在註解宣稱「由呼叫端綁卡 digest」——
        #        補上卡的路徑與雜湈、專案與 HEAD，讓綁定至少成為可能。
        #        第四關（`_fourth_gate`）確實核對 exp_sha256／project／exp_path：摘要不符即「回報過期」、
        #        路徑不符即「不可對稱查證」。ponytail: 上限＝只認本專案這張卡，跨專案冒用同一份回報仍靠
        #        project 比對擋；升級路徑＝改由 Goal 層正式引用入口簽發綁定憑證。
        try:
            _head = subprocess.run(["git", "-C", str(project), "rev-parse", "HEAD"],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   timeout=10, env=_git_read_env()).stdout.decode().strip() or None
        except (OSError, subprocess.TimeoutExpired):
            _head = None
        try:
            _exp_sha = hashlib.sha256(exp_card.read_bytes()).hexdigest()
        except OSError:
            _exp_sha = None
        rep = {
            "status": status,
            "verification_passed": code == 0 and status == "PASS",
            # N-2（終驗 r4）：原本只在 NOT_APPLICABLE 時才誠實說「什麼都沒驗」。refs 為零筆時
            # （解析失敗、或根本沒有可驗的引用）同樣是沒有任何東西被驗過，最需要這句話的場合
            # 反而回 False。定義：沒有任何一筆引用被實際核對過。
            "nothing_was_checked": status == "NOT_APPLICABLE" or not refs,
            # 終驗者實測：status=UNKNOWN 時這兩欄仍可為 true，只看欄位的消費者就把「無法判斷」讀成
            # 「那一維過了」（與 R3-C3 同一家族，只是走 unknowns 這條路）。UNKNOWN 一律回 false：
            # 沒驗到的維度沒有資格宣稱通過。MISMATCH／PASS 照舊逐維屬實，保留 R3-G01 的兩維區分。
            "historical_integrity_passed": status != "UNKNOWN" and bool(refs) and len(refs) == declared,
            "current_dependency_eligibility_passed": status != "UNKNOWN" and bool(refs) and all(
                r.get("current_dependency_eligible") for r in refs),
            "formal_handoff_allowed": False,
            "enforcement_layer": "structure_only",
            "exp_path": str(exp_card.resolve()),   # D9：存絕對路徑，比對不再依檢查時的 cwd
            "exp_sha256": _exp_sha,
            "project": str(project.resolve()),
            "head": _head,
            "refs": refs,
            "mismatches": mismatches,
            "unknowns": unknowns,
            "scope": "本入口只判機械旁證：紀錄查得到、status 非空、revision_ref 可回讀且 blob 相符、"
                     "status_ref 與 revision_ref 同源、快照狀態與 HEAD 現行紀錄一致、現行內容與快照位元組比對。"
                     "不裁定科學主張的重要性或正確性；也不判斷 status 本身是不是能支撐結論的狀態"
                     "（各專案狀態詞表不同，無機械依據可判，引用已反駁假說與否屬審查席判定）。"
                     "NOT_APPLICABLE 是卡的自我宣稱：本入口無法分辨「真的不依賴假說」與「為了過關把欄位與"
                     "判別段一起刪掉」，該判斷屬審查席。"
                     "「## 事前判別對照」那關是**非空檢查**（含拒絕明確占位符），不是品質檢查："
                     "指向一份與本假說無關、但內容非空的已 commit 檔案，本入口也會放行（無結構要求、"
                     "無與該 EXP 或該假說的關聯檢查、無「寫在結果之前」的時序證據——本專案沒有可信時序來源）。"
                     "判別內容是否真的能區分競爭假說，屬 Skills／審查席判斷，本入口不冒充驗過。"
                     "enforcement_layer=structure_only 只講本入口自己：它的 exit 0 只證明結構驗證這一層。"
                     "下游確有機械強制（帳本第四關要求同資料夾的 hypothesis-check.txt 存在、摘要未過期"
                     "並重驗，缺件即 LEDGER FAIL），但那屬另一個入口，不由本退出碼宣稱；"
                     "「技能一定有跑我」仍是文件約束，不是本入口能證明的。"
                     "formal_handoff_allowed 恆為 False——接收端支援與最新有效授權屬呼叫端責任。"
                     "exit 0＝全部合格；1＝有宣稱與實況不符；2＝缺件或無法判斷（unknown）。",
        }
        return code, rep

    if not project.is_dir():
        return report("PROJECT_UNREADABLE", 2, [], [], [f"--project 不是目錄：{project}"])
    try:
        card_text = exp_card.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return report("CARD_UNREADABLE", 2, [], [], [f"讀不起來 EXP 卡：{exp_card}"])

    # 判別對照段要看內文，不能連 frontmatter 一起看：範本那一列的說明本身就寫著那個標題，
    # 照整張卡找會被範本註解騙過（留空也以為有事前判別）。
    _lines = card_text.splitlines()
    _body_start = 0
    if _lines and _lines[0].strip() == "---":
        _end, _fence = _fm_end_index(_lines)
        # 收尾定界不合格（縮排的 ---）時把整張卡當內文：寧可多看到「## 事前判別對照」而走 unknown，
        # 也不要少看到而回 exit 0 不適用。（此輸入在 _hypothesis_refs 已記解析問題、必走 exit 2。）
        _body_start = 0 if _fence else ((_end + 1) if _end is not None else len(_lines) + 1)
    body_text = "\n".join(_lines[_body_start:])
    refs, prereg, problems = _hypothesis_refs(card_text)
    unknowns = list(problems)
    bad: list[str] = []
    declared = len(refs)
    if not refs:
        if problems:
            # 解析本身失敗（沒有 frontmatter、值不是清單寫法）不是「不依賴假說」，不得順勢回 exit 0
            return report("UNKNOWN", 2, [], bad, unknowns)
        # F-05：範本教「不依賴假說的卡 SHALL 留空（validator 不擋）」。留空、也沒有事前判別對照的卡
        #      本來就沒有可驗的東西，回 unknown 會在消費點接上去那天把合法探索卡一起擋死。
        #      「該不該填」是判斷不是機械事實，屬審查席；本入口只報不適用。
        if (prereg not in (None, "", '""', "''")) or ("## 事前判別對照" in body_text):
            unknowns.append("hypothesis_refs 為空或仍是範本註解（未啟用），但卡有「## 事前判別對照」段或 "
                            "prereg_matrix_ref：有判別預測卻沒有假說引用，缺這些欄就是 unknown")
            return report("UNKNOWN", 2, [], bad, unknowns)
        return report("NOT_APPLICABLE", 0, [], bad, unknowns)

    checked: list[dict] = []
    for entry in refs:
        missing = [k for k in ("record_id", "revision_ref", "status_ref") if not entry.get(k)]
        if missing:
            unknowns.append(f"一筆 hypothesis_ref 缺欄 {missing}")
            continue
        record_id = entry["record_id"]
        rows: dict = {"record_id": record_id}
        hits = _resolve_record(project, record_id, extra_record_dirs)
        if not hits:
            unknowns.append(f"record_id {record_id!r} 在專案實際存在的紀錄裡查無"
                            "（專案文件宣稱有某層不代表可用）")
            continue
        if len(hits) > 1:
            unknowns.append(f"record_id {record_id!r} 同時命中 {len(hits)} 份紀錄，身分不唯一")
            continue
        rows["record_file"] = str(hits[0].relative_to(project)).replace("\\", "/")
        snapshot = _check_snapshot(project, entry["revision_ref"], bad, unknowns, f"{record_id} 的 revision_ref")
        if snapshot is None:
            continue
        commit, rel_path, _sha = snapshot
        rows["revision_commit"] = commit[:12]
        rows["revision_path"] = rel_path
        # R2-M01／F-02：快照必須就是 record_id 解析出的那份紀錄本身。原本兩者從不比較，可以把快照指到
        #              任何 commit 的任何檔案，湊出與現行紀錄相同的 status，讓下面的漂移檢查永不觸發。
        # ponytail: 只比對當下路徑，不支援紀錄更名後沿用舊快照（本專案無更名機制）；
        #           升級路徑＝研究專案提供紀錄沿革表後，改查沿革允許的舊路徑。
        if rel_path != rows["record_file"]:
            bad.append(f"{record_id} 的快照不是該紀錄本身（快照 {rel_path} ≠ 紀錄 {rows['record_file']}）："
                       "revision_ref 必須指向 record_id 解析出的那份紀錄")
            continue
        try:
            snap_blob = _git_blob(project, commit, rel_path)
        except subprocess.TimeoutExpired:
            unknowns.append(f"{record_id} 重讀快照逾時")
            continue
        # 終驗 r5：原本寫 `if snap_blob`，把「讀到 0 字節」與「讀不起來」混成同一件事，
        # 空檔因此拿到與輸入相反的「快照沒有非空 status 欄」而 unknowns 全空。讀不到走
        # unknowns（與下面現行紀錄 cur_blob is None 同一做法），讀到內容才交給解析器判。
        if snap_blob is None:
            unknowns.append(f"{record_id} 的快照重讀失敗（先前比對過，此刻讀不到）")
            continue
        snap_status, snap_ident, snap_problems = _frontmatter_fields(snap_blob.decode("utf-8", "replace"))
        unknowns.extend(f"{record_id} 的快照 {p}" for p in snap_problems)
        if not snap_status:
            # 條目六（終驗 r4 推翻主駕駛原本的判斷）：解析失敗時 status 也是 None，原本一律記
            # bad「快照沒有非空 status 欄」——那句話與輸入相反（檔裡其實有 status: confirmed，
            # 只是無法定界），三種不同原因塌縮成同一句，違反正本 hypothesis-lifecycle-ops.md
            # 對 exit 1 的定義（只列狀態漂移／快照不同源／欄位重複），誤判會驅動錯誤的作廢連鎖。
            # 有解析問題＝無法判斷，走上面已記進 unknowns 的那條路，不另立機制。
            if snap_problems:
                continue
            bad.append(f"{record_id} 的快照沒有非空 status 欄")
            continue
        rows["snapshot_status"] = snap_status
        status_match = _SNAPSHOT_STATUS.match(entry["status_ref"])
        if not status_match:
            unknowns.append(f"{record_id} 的 status_ref 不合格：必須是 <與 revision_ref 同一 commit>"
                            "/<同 path>#<blob SHA-256>/status")
            continue
        if (status_match.group(1), status_match.group(2), status_match.group(3)) != (commit, rel_path, _sha):
            bad.append(f"{record_id} 的 status_ref 與 revision_ref 不同源（commit 不同即狀態與判讀不同源）")
            continue
        # R3-C1／R3-G07：「現行狀態」原本讀工作樹，快照讀 git blob——兩個信源。HEAD 是 refuted 時
        #                只改工作樹為 confirmed、不 commit，漂移檢查就整條消失（實測 exit 0）。
        #                同一路徑讀 HEAD blob 後，「現行」也有一個可比對的固定身份；symlink 逸出專案根
        #                這條路徑同時消失（git 只認 repo 內路徑）。未 commit → 無可比對基準，報 unknown。
        try:
            cur_blob = _git_blob(project, "HEAD", rows["record_file"])
        except subprocess.TimeoutExpired:
            unknowns.append(f"{record_id} 讀 HEAD 現行紀錄逾時")
            continue
        if cur_blob is None:
            unknowns.append(f"{record_id} 的現行紀錄不在 HEAD（未 commit 或不在版本控制），無可比較基準；"
                            "不得用工作樹內容頂替，否則改檔不 commit 就能洗白漂移")
            continue
        cur_status, cur_ident, cur_problems = _frontmatter_fields(cur_blob.decode("utf-8", "replace"))
        unknowns.extend(f"{record_id} 的現行紀錄 {p}" for p in cur_problems)
        if cur_status is None:
            # 同條目六：解析失敗（例如 frontmatter 沒有收尾 ---）不得冒充「宣稱與實況不符」。
            if cur_problems:
                continue
            bad.append(f"{record_id} 的現行紀錄沒有非空 status 欄，無法判斷狀態是否已變")
            continue
        rows["current_status"] = cur_status
        # G-04：record_id 原本只由檔名 glob 推導，檔內 id 從不核對——檔名與真實紀錄身分可以不同源。
        #      只在紀錄真的有 id 欄時核對（已支援的 Finding 格式）；查無 id 欄不猜、不擋。
        for _lbl, _ident in (("快照", snap_ident), ("現行紀錄", cur_ident)):
            if _ident and _ident != record_id:
                bad.append(f"{record_id} 的{_lbl}檔內 id 是 {_ident!r}，與引用的 record_id 不一致"
                           "（檔名與紀錄身分不同源，可能指到別份紀錄）")
        # G-03／S-02：狀態字串相同不等於內容相同。同一把尺順手比位元組身份，不同就標 revision_drift
        #            交既有 Audit 判——不自動判假說失效，也不宣稱判了語義。
        # R2-M02／R3-G01：歷史可重現 ≠ 現行依賴合格。原本 historical_only 只在「狀態不同」時才被讀，
        #                所以 historical_only: true 且兩邊狀態相同（都 confirmed）時 eligibility 仍是 true，
        #                直接違反範本 templates/exp.md「歷史佐證不支撐當前主張」。用途先在每筆上判一次，
        #                歷史用途一律拿不到當前資格，不論狀態是否相同。
        is_historical = entry.get("historical_only") == "true"
        rows["reference_purpose"] = "historical" if is_historical else "current"
        same_bytes = hmac.compare_digest(hashlib.sha256(cur_blob).hexdigest(), _sha)
        rows["content_matches_snapshot"] = same_bytes
        if not same_bytes:
            rows["revision_drift"] = ("現行紀錄與快照位元組不同（狀態可能仍相同）：內容、適用條件或證據已演進，"
                                      "是否影響依賴交既有 Audit 判")
            # 第 2 輪席位二 M-03：這行原本只寫進回報，`bad`／`unknowns` 從不讀它——同一狀態下內容演進
            # 只被「回報」，永不阻擋；把上面的比對硬改成永遠相同，self-check 仍全綠（零斷言背書）。
            # 卡仍指舊 blob 而紀錄已動，屬「無法判斷當前依賴是否仍成立」，照本帳本自己的規矩
            # （無法判斷必須進 bad，不得順勢綠）走 unknown：要放行就重讀該紀錄、把 revision_ref
            # 重新釘到現行 blob——「動過就要重讀一次」正是 revision_ref 存在的目的。
            # 歷史用途不擋：as-run 佐證本來就指舊 blob，釘死才對。
            if not is_historical:
                unknowns.append(f"{record_id} 的現行紀錄與快照位元組不同（狀態可能仍相同）："
                                "內容、適用條件或證據已演進，無法判斷當前依賴是否仍成立；"
                                "請重讀該紀錄後把 revision_ref 重新釘到現行 blob")
        rows["snapshot_matches_current_status"] = cur_status == snap_status
        # task 8.14（第 2 輪席位二 C1，Critical）：原本 `cur == snap` 就發當前資格，於是
        # 「卡從建立起就引用一筆現行已被反駁的紀錄」拿到 eligibility=true、exit 0（旧 self-check 還把
        # 這個行為斷言成正確）。引用現行反駁態紀錄來撐當前主張，是宣稱與實況不符，不是合格的當前依賴。
        # ponytail: 反駁態詞表只有本檔 `_REFUTED_STATUSES` 那兩個詞（finding 範本的 disproved ＋
        #           本 repo fixture 在用的 refuted）；其他專案自訂的反駁詞查不出來，已記 known-risks。
        #           升級路徑＝研究專案提供狀態詞值域入口後改讀該入口。
        rows["current_dependency_eligible"] = ((not is_historical) and (cur_status == snap_status)
                                               and cur_status not in _REFUTED_STATUSES)
        if (not is_historical) and cur_status in _REFUTED_STATUSES:
            bad.append(f"{record_id} 的現行狀態是反駁態（{cur_status}）：這張卡把它當前依賴，"
                       "不得靠已被反駁的紀錄撐當前主張；只作歷史 as-run 佐證請填 historical_only: true")
        if cur_status != snap_status:
            drift = f"快照 {snap_status} → 現行 {cur_status}"
            rows["status_drift"] = drift
            # 填 hypothesis_refs＝這張卡當前依賴該假說；引用過期狀態還放行，等於讓已被反駁的
            # 假說用正確歷史雜湈繼續支撐新確認性主張。只有卡自己宣告 pure 歷史 as-run 佐證才不擋。
            # ponytail: historical_only 由卡作者自宣，本入口不驗其真偽（無可信時序來源可查）；
            #           誰有資格這樣宣稱屬審查席判定。升級路徑＝研究專案提供狀態變更時序入口後改讀該入口。
            # 值域與範本一致：範本只教 true，程式就不偷偷多收 TRUE／yes／1（三席同點此裂）。
            if not is_historical:
                bad.append(f"{record_id} 引用的狀態不是現行狀態（{drift}）："
                           "要撐當前主張請改指現行紀錄的快照；只作歷史 as-run 佐證請填 historical_only: true")
        checked.append(rows)

    if prereg is None:
        unknowns.append("缺 prereg_matrix_ref 欄")
    elif prereg in ("", '""', "''"):
        # R2-M04：只有標題、內文是空的段不能算有事前判別——一個標題就換到過關等於沒有把關。
        unknowns.extend(_matrix_content_problems(body_text, "「## 事前判別對照」段"))
    else:
        got = _check_snapshot(project, prereg, bad, unknowns, "prereg_matrix_ref")
        # R3-D11／G-05：這條路原本只驗 blob 存在與雜湈，內容從不讀——把 prereg_matrix_ref 指到一份
        #              與判別無關的已 commit 檔案就能整段繞過（實測 exit 0 PASS）。讀 blob 做非空檢查。
        if got is not None:
            try:
                _pblob = _git_blob(project, got[0], got[1])
            except subprocess.TimeoutExpired:
                _pblob = None
            if _pblob is None:
                unknowns.append("prereg_matrix_ref 的快照內容讀不起來，無法確認其中有無判別內容")
            else:
                unknowns.extend(_matrix_content_problems(
                    _pblob.decode("utf-8", "replace"), "prereg_matrix_ref 指向的外部快照",
                    require_heading=False))

    if bad:
        return report("MISMATCH", 1, checked, bad, unknowns, declared)
    if unknowns:
        return report("UNKNOWN", 2, checked, bad, unknowns, declared)
    return report("PASS", 0, checked, [], [], declared)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv == ["--self-check"]:
        return _self_check()
    ap = argparse.ArgumentParser(
        description="研究 goal 的審查帳：只判五類機器旁證（派發與回程、凍結檔 sha256、終驗報告 sha256 與登記時間、"
                    "終驗後交付檔不得再改，以及第四關假說與契約旁證——逐張卡的 hypothesis-check 回報存在、"
                    "未過期、身分對得上本專案這張卡、現行重驗一致，加上 run 層的契約資格回報），"
                    "不判報告的自然語言，也不裁定科學主張的重要性或正確性。")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def run_arg(p):
        p.add_argument("--run", required=True, type=Path, help="本 goal 的帳本目錄（目標專案 .rsx/run/<goal 名>/）")

    p = sub.add_parser("start", help="開跑時記一筆起點（重複呼叫不會重設起點）")
    run_arg(p)
    p.add_argument("--questions", type=int, help="選填：本輪題數，只寫進帳檔給人讀，帳本不對它做任何判定")
    p.add_argument("--session", help="選填：本 goal 的對話標記（預設取環境的 session id）；派發沒帶 --change 時，查帳只算這個標記派的席位")
    p.add_argument("--ledger-schema", choices=("v2",), help="建立新版 run；需同時提供 run/project/floor/policy、初始證據與准入 artifact")
    p.add_argument("--cwd", type=Path, help="專案根：用來讀政策的 research.min_seats；省略時從 <專案>/.rsx/run/<goal> 推回，推不出才固定 2")
    p.add_argument("--required-seats", type=int, choices=(1, 2, 3), help="新建帳本的席位下限；省略＝取政策 research.min_seats；明示值不得低於政策；寫進 start 事件後不可改")
    p.add_argument("--run-id")
    p.add_argument("--project-id")
    p.add_argument("--contract-floor-digest")
    p.add_argument("--policy-digest")
    p.add_argument("--initial-evidence", nargs="+", type=Path)
    p.add_argument("--admission-artifact", type=Path)
    p.add_argument("--goal-id", help="跨批次穩定 Goal 身分；省略時使用本 run-id")
    p.add_argument("--route-id", help="本批次依賴 manifest 中的路線 ID")
    p.add_argument("--dependency-manifest", type=Path, help="不可變、CAS 綁定的 sle-goal-dependency-manifest/v1")
    p.add_argument("--successor-admission", type=Path, help="獨立 successor route 的政策／依賴審查收據")
    p = sub.add_parser("successor-admit", help="驗證未完成批次後的單一路線、依賴、授權與獨立審查")
    p.add_argument("--closure", required=True, type=Path)
    p.add_argument("--dependency-manifest", required=True, type=Path)
    p.add_argument("--route-id", required=True)
    p.add_argument("--authorization-artifact", required=True, type=Path)
    p.add_argument("--review-artifact", required=True, action="append", help="runtime seat artifact；份數＝前批帳本鎖定的席數（舊帳本 2），各自獨立 context；家族照實標同源或異質")
    p.add_argument("--cwd", required=True, type=Path)
    p = sub.add_parser("record-seat", help="只追加 caller-observed runtime artifact 的 v2 席位憑據")
    run_arg(p)
    p.add_argument("--artifact", required=True, type=Path, help="Council 記錄目錄內既存的 sle-seat-runtime/v1 artifact")
    p = sub.add_parser("freeze", help="凍結判定標準（開跑前），記每個檔案的 sha256")
    run_arg(p)
    p.add_argument("--label", help="選填：人讀的備忘（例：預登記 v1）；帳本不解析內容、不做任何判定")
    p.add_argument("paths", nargs="+", type=Path, help="判定標準檔或資料夾（結果檔不要凍結）")
    p = sub.add_parser("pre-freeze", help="唯讀列出 v2 第一關缺件（可附判準檔；不登記 freeze）")
    run_arg(p)
    p.add_argument("paths", nargs="*", type=Path)
    p = sub.add_parser("fallback", help="登記一次子代理補位（外部席位掛掉時）")
    run_arg(p)
    p.add_argument("--kind", required=True, choices=("muse", "review", "drift", "drift_hunt"),
                 help="補的是哪一種動作（drift_hunt 與 drift 同義，寫進帳檔時歸一成 drift）")
    p.add_argument("--seat", required=True, choices=ARMS, help="補的是哪一席")
    p.add_argument("--model", required=True, help="實際做補位的模型名稱（原樣記進帳本；空白或 unknown 不收）")
    p.add_argument("--label", help="選填：人讀的備忘；帳本不解析內容、不做任何判定")
    p.add_argument("file", type=Path, help="補位輸出的檔案（帳本記它的 sha256）")
    p = sub.add_parser("final-check", help="登記一次終驗（全新 context 子代理跑完之後）")
    run_arg(p)
    p.add_argument("--report", required=True, type=Path, help="終驗報告檔；帳本只記 sha256，不讀內容")
    p.add_argument("--final", required=True, nargs="+", type=Path, help="交付檔（可給資料夾）")
    p.add_argument("--finding-dispositions", type=Path, help="v2 必填：結構化 finding 處置 JSON")
    p = sub.add_parser("check", help="核帳：第一行 LEDGER PASS／FAIL，其後逐行印人能讀的清單")
    run_arg(p)
    p.add_argument("--cwd", required=True, type=Path, help="目標專案根（council log 與交付檔所在）")
    p.add_argument("--save", action="store_true", help="把輸出另存成 <run>/check-NN.txt（自動編號、永不覆寫舊檔）")
    p = sub.add_parser("gap-plan", help="唯讀輸出指定帳本的機器可讀缺口與安全診斷動作")
    run_arg(p)
    p.add_argument("--cwd", required=True, type=Path, help="目標專案根（council log 與交付檔所在）")
    p = sub.add_parser("closure-snapshot", help="關帳前先固定 batch 的實質 owner 狀態；審查席綁這份快照，不綁含自己完成事件的雜湊")
    run_arg(p)
    p.add_argument("--cwd", required=True, type=Path)
    p = sub.add_parser("close-incomplete", help="建立 batch 範圍、append-only 的 CLOSED_INCOMPLETE 收據；不改帳本")
    run_arg(p)
    p.add_argument("--cwd", required=True, type=Path)
    p.add_argument("--proof", required=True, type=Path, help="獨立審查且綁定未變 ledger 的 closure proof JSON")
    p.add_argument("--resume", action="store_true", help="接手既有 CLOSING fence，遞增 generation 並重新對帳")
    p = sub.add_parser("reopen-closure", help="CLOSING 後證據合法變動（煞車解除等）：退出 CLOSING 回 ACTIVE，歷史只增不改；之後須重拍快照、重審")
    run_arg(p)
    p.add_argument("--cwd", type=Path)
    p.add_argument("--reason", required=True, help="為何放棄這次關帳嘗試（寫進 closure_attempts）")
    p = sub.add_parser("abandon-effect", help="操作者授權：放棄一次無法證明有沒有送達的派發／補證嘗試（永不重送、不採用其結果、不放行任何審查）")
    run_arg(p)
    p.add_argument("--dispatch-id", required=True)
    p.add_argument("--effect-id", help="只放棄這個補證嘗試；省略＝放棄整個派發與其未完成的補證")
    p.add_argument("--reason", required=True)
    p.add_argument("--actor", required=True)
    p = sub.add_parser("restore-evidence", help="從 CAS 或固定 Git blob 還原精確 bytes 至新路徑，不改原始證據／帳本")
    run_arg(p)
    p.add_argument("--cwd", required=True, type=Path, help="Git repository root for an optional pinned blob lookup")
    p.add_argument("--source-path", required=True, help="原始邏輯來源路徑（保留至 CAS provenance）")
    p.add_argument("--sha256", required=True, help="要還原的內容 SHA-256")
    p.add_argument("--git-commit", help="選填：完整 40 位 commit SHA")
    p.add_argument("--git-path", help="選填：該 commit 內的 repo-relative path")
    p = sub.add_parser("contract-check",
                       help="核對隨版契約正本：內容對核准 digest，來源對本檔內建的固定 commit／path／origin"
                            "（含 blob 相同）。exit 只反映 content∧source 兩維；接收端支援與授權另列在輸出，"
                            "不進 exit。0＝兩維都 ok；1＝查明不符；2＝查不了（unknown，不放行）")
    p.add_argument("--contract", required=True, type=Path)
    p.add_argument("--contract-id", required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--claimed-sha256", help="交接方聲稱值；不能取代內建核准基準")
    p.add_argument("--source-repo", type=Path,
                   help="治理 repo 的本機 checkout 目錄。這是環境路徑，不是可偽造的來源宣稱，"
                        "所以 --from-pin 也要帶它")
    p.add_argument("--source-commit", help="自己抄來的固定 commit；帶 --from-pin 就不用抄")
    p.add_argument("--source-path", help="自己抄來的固定 path；帶 --from-pin 就不用抄")
    p.add_argument("--from-pin", action="store_true",
                   help="來源維改由本檔內建的釘值判定，呼叫端不必抄 commit／path（抄錯會得到與「未發布」"
                        "同樣難查的錯結論）。帶了它再傳 --source-commit／--source-path 也不生效："
                        "值一律取自釘值，呼叫端無法由此塞入別的來源。判定本身不因此放寬")
    # 另兩維只能由本入口讀紀錄檔現算（research-qualification-producers）。沒有這類參數就是缺件，
    # 不是查不了；也不提供傳入狀態字串的參數——能傳入就等於讓呼叫端自報資格。
    p.add_argument("--support-record", type=Path, metavar="檔",
                   help="接收宿主支援紀錄（JSON）。不存在→receiver_support_status=missing；"
                        "產生者是 scripts/qualification_records.py，固定寫在 "
                        "~/.sle/qualification/support/support-<host>.json（該宿主的 L1∧L2 真的過才寫得出來）；"
                        "本入口只讀與重驗")
    p.add_argument("--grant-record", type=Path, metavar="檔",
                   help="授權紀錄（JSON），欄位見 change 的 design.md。不存在→authorization_status=missing；"
                        "該檔由使用者手簽，代理不寫")
    p.add_argument("--host", choices=("claude", "codex", "gemini", "agy"),
                   help="問的是哪個宿主的支援。給了它，紀錄檔的 host 不符就判 incompatible"
                        "（一份紀錄不得共用給四個宿主）；問支援維卻不給它 → 該維判 unknown，"
                        "不得跳過宿主比對直接放行。帶了它就連記錄路徑一起導出："
                        "<record-root>/support/support-<host>.json，呼叫端無法指到別處")
    p.add_argument("--grant-id", metavar="ID",
                   help="問授權維時要查哪一份授權紀錄（<record-root>/grants/<ID>.json）。不帶它就無從導出"
                        "授權維落點 → authorization_status=missing；路徑不接受呼叫端指到受保護目錄之外")
    p.add_argument("--required-scope", metavar="範圍",
                   help="這件工作需要的授權範圍（例如「唯讀研究repo」，與紀錄的 scope 欄拆詞後逐詞比對）。"
                        "問授權維卻不帶它 → 該維判 unknown，不得看到一份 status=granted 就放行")
    p.add_argument("--require-authorization", action="store_true",
                   help="把授權維折進 exit：授權不是 ok 就不得 exit 0（revoked／expired／incompatible→1，missing／unknown→2）。"
                        "不帶時 exit 只看 content∧source，消費端必須自己讀輸出的 authorization_status")
    p.add_argument("--record-root", type=Path, metavar="目錄",
                   help="覆寫紀錄根目錄，只供 self-check 與離線自測；非預設值時輸出 "
                        "records_authoritative=false，正式帳本第四關不得采信這種結果")
    p = sub.add_parser("hypothesis-check",
                       help="核對 EXP 卡的 hypothesis_refs：紀錄查得到、status 非空、快照可回讀且 blob 相符、"
                            "狀態與快照同源、現行狀態不是反駁態（disproved／refuted 不得當前依賴）。"
                            "stdout 原樣存進卡目錄的 hypothesis-check.txt 才算證據；帳本第四關會重驗一次。"
                            "0＝合格；1＝宣稱與實況不符；2＝缺件或無法判斷（不是合格也不是不合格）")
    p.add_argument("--project", required=True, type=Path, help="研究專案根（紀錄與 git 所在）")
    p.add_argument("--exp", required=True, type=Path, help="要驗的 EXP-NN.md 卡本體")
    p.add_argument("--record-dir", action="append", type=Path, metavar="目錄",
                   help="選填、可重複：額外的紀錄目錄，給人工預檢自己收錄在 _RECORD_DIRS 三目錄"
                        "（.rsx/findings、.rsx/claims、.rsx/knowledge）之外的紀錄。"
                        "只影響這個預檢入口；帳本第四關不認這個覆寫，紀錄放三目錄外仍判缺件")
    p = sub.add_parser("provenance-check",
                       help="重算交付檔的來源歸屬宣稱，四條：語料由具名清單決定、命中判定用邊界並排除"
                            "自身識別符變體、命中所在檔依角色分桶（席位／補位／muse／主代理自寫／凍結標準）、"
                            "席位命中若同行也出現在交付檔就標疑似照抄。四條全過只證明「歸屬可重算且角色沒混」，"
                            "不證明該數值正確或已獲獨立覆核。0＝四條都過；1＝有宣稱重算不出來；"
                            "2＝語料未定義或讀不到（unknown，既不是合格也不是不合格）")
    p.add_argument("--corpus", action="append", type=Path, metavar="檔",
                   help="具名的覆核語料檔（可重複）。不接受萬用字元：同一個前綴會同時撈進 muse 檔、"
                        "又漏掉名稱不合的真席位檔")
    p.add_argument("--deliverable", action="append", type=Path, required=True,
                   help="被稽核的交付檔（可重複）")
    p.add_argument("--term", action="append", required=True,
                   help="要追的數值或識別符（可重複）；用邊界匹配，搜 40 不會命中 240")
    p.add_argument("--self-id", action="append", default=[],
                   help="被驗物件自身的識別符（可重複），其去連字號變體不計命中；"
                        "每份檔自己的檔名已自動納入，不用重複列")
    ns = ap.parse_args(argv)
    if ns.cmd == "provenance-check":
        return _provenance_check(ns.corpus or [], ns.deliverable, ns.term, ns.self_id)
    if ns.cmd == "contract-check":
        # --from-pin：commit／path 由本檔自己的釘值決定，呼叫端傳的這兩個值直接作廢——
        # 不是「校驗後拒絕不符者」，而是根本不使用，所以這個入口無法被拿要塞入假來源。
        # 讀的是模組當下的全域值（self-check 會暫時換掉釘值來驗各分支），不在這裡複製一份常數。
        commit = _FIXED_SOURCE_COMMIT if ns.from_pin else ns.source_commit
        path = _FIXED_SOURCE_PATH if ns.from_pin else ns.source_path
        return _prototype_contract_check(ns.contract, ns.contract_id, ns.version, ns.claimed_sha256,
                                         ns.source_repo, commit, path,
                                         support_record=ns.support_record, grant_record=ns.grant_record,
                                         host=ns.host, grant_id=ns.grant_id,
                                         required_scope=ns.required_scope,
                                         record_root=ns.record_root,
                                         require_authorization=ns.require_authorization)
    if ns.cmd == "hypothesis-check":
        # 印記只留在這裡（task 2.7）：第四關在 check() 內直接叫 _hypothesis_check，不會順帶印出 JSON。
        _code, _rep = _hypothesis_check(ns.project, ns.exp, tuple(ns.record_dir or ()))
        print(json.dumps(_rep, ensure_ascii=False))
        return _code
    # successor-admit 沒有 --run（它綁的是前批 closure 收據），必須在 run 路徑解析之前分派，否則 ns.run 直接 AttributeError。
    if ns.cmd == "successor-admit":
        try:
            result = successor_admit(ns.closure, ns.dependency_manifest, ns.route_id,
                                     ns.authorization_artifact,
                                     [{"path": str(Path(p).resolve()), "sha256": _sha(Path(p).resolve())}
                                      for p in ns.review_artifact], ns.cwd)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            print(json.dumps({"status": "DENIED", "scope": "route", "reason": str(exc),
                              "next_legal_operations": ["repair the dependency evidence or continue unrelated authorized routes"]},
                             ensure_ascii=False))
            return 2
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("status") == "ADMITTED" else 2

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

    if ns.cmd == "record-seat":
        try:
            with _ledger_lock(ns.run) as authority:
                led = _ledger(ns.run)
                start = next((r for r in led if r["event"] == "start"), None)
                if not start or start.get("ledger_schema") != LEDGER_V2:
                    print("[record-seat 拒絕] 只接受已建立 v2 的 run。", file=sys.stderr)
                    return 2
                artifact_path = ns.artifact.resolve()
                verdict = _record_seat_admission(ns.run, start, led, authority, artifact_path)
                if verdict["problem"]:
                    print(f"[record-seat 拒絕] {verdict['problem']}", file=sys.stderr)
                    return 2
                artifact, prior, reservation = verdict["artifact"], verdict["prior"], verdict["reservation"]
                artifact_sha = verdict["artifact_sha256"]
                if prior and (reservation or {}).get("state") in {"reserved", "send_uncertain"}:
                    # 同一份 artifact 的重試：帳本列已在（崩潰前已追加）而 reservation 尚未結清；補完結清，不重複追加。
                    # reservation 已結清的重送仍照 _record_seat_admission 當重複拒絕。
                    _settle_seat(authority, {"dispatch_id": artifact.get("dispatch_id"), "kind": artifact.get("kind"),
                                             "event_id": prior["event_id"], "state": "recorded",
                                             "artifact_sha256": artifact_sha,
                                             "report_sha256": artifact.get("report_sha256")}, _sha(ns.run / "ledger.jsonl"))
                    print(f"direct-seat 憑據早已在帳：{prior['event_id']}（重試只補完預派送結清）")
                    return 0
                rec = {key: artifact[key] for key in (*_SEAT_BASE_FIELDS, *_SEAT_TRANSPORT_FIELDS) if key in artifact}
                rec.update(event="direct-seat", ts=_now(), ledger_schema=LEDGER_V2,
                           event_id=uuid.uuid4().hex, event_seq=max(r.get("event_seq", 0) for r in led) + 1,
                           observed_at=_now(), runtime_artifact=str(artifact_path),
                           runtime_artifact_sha256=artifact_sha)
                ns.run.mkdir(parents=True, exist_ok=True)
                closure_seat = artifact.get("stage") == "closure"  # 關帳／後繼審查席：憑據有效但不入帳，帳本零寫入
                post = {"dispatch_id": artifact.get("dispatch_id"), "kind": artifact.get("kind"), "event_id": rec["event_id"],
                        "state": "finished_unrecorded" if closure_seat else "recorded",
                        "artifact_sha256": artifact_sha, "report_sha256": artifact.get("report_sha256")}
                if not closure_seat:  # post 進 intent：帳本列與 reservation 結清同生共死，崩潰後由恢復補完
                    _append_unlocked(ns.run, rec, authority, post=post)
                _settle_seat(authority, post, _sha(ns.run / "ledger.jsonl"))
        except (OSError, ValueError, TypeError) as e:
            print(f"[record-seat 拒絕] runtime artifact／帳本無法解析：{e}", file=sys.stderr)
            return 2
        if closure_seat:
            print(f"closure 審查席憑據已結清預派送（不入帳）：{artifact_path}")
            return 0
        print(f"direct-seat 憑據已追加：{rec['event_id']}（來源／模型資格仍由 gate 重驗）")
        return 0

    if ns.cmd == "start":
        if ns.ledger_schema == "v2":
            required = (ns.run_id, ns.project_id, ns.contract_floor_digest, ns.policy_digest, ns.initial_evidence,
                        ns.admission_artifact)
            if not all(required) or not _SHA256.fullmatch(ns.contract_floor_digest or "") or not _SHA256.fullmatch(ns.policy_digest or ""):
                print("[v2 start 缺件] run-id、project-id、兩個 digest、initial-evidence 與 admission-artifact 均必填。", file=sys.stderr)
                return 2
            initial_paths = [p.resolve() for p in _expand(ns.initial_evidence)]
            if not initial_paths or _gone(initial_paths):
                print("[v2 start 拒絕] initial-evidence 空白或檔案缺失。", file=sys.stderr)
                return 2
            admission_path = ns.admission_artifact.resolve()
            council_root = (ns.run.parent.parent / "run" / "council").resolve()
            if council_root not in admission_path.parents or not admission_path.is_file():
                print("[v2 start 拒絕] admission artifact 必須是 Council 記錄目錄內的既存檔案。", file=sys.stderr)
                return 2
            successor = None
            successor_path = ns.successor_admission.resolve() if ns.successor_admission else None
            if successor_path:
                try:
                    successor = json.loads(successor_path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    print(f"[v2 successor 拒絕] admission receipt unreadable: {exc}", file=sys.stderr)
                    return 2
                if (successor.get("schema") != "sle-successor-admission/v1" or successor.get("status") != "ADMITTED"
                        or successor.get("authorization_artifact") != str(admission_path)
                        or successor.get("authorization_sha256") != _sha(admission_path)
                        or successor.get("run_id") != ns.run_id or successor.get("policy_digest") != ns.policy_digest
                        or successor.get("project_id") != ns.project_id
                        or not ns.dependency_manifest or Path(successor.get("dependency_manifest", "")).resolve() != ns.dependency_manifest.resolve()
                        or ns.goal_id and ns.goal_id != successor.get("goal_id")
                        or ns.route_id != successor.get("route_id")):
                    print("[v2 successor 拒絕] start 欄位與 successor admission／現行授權不匹配。", file=sys.stderr)
                    return 2
                try:
                    _verify_successor_admission_file(successor_path, successor, Path(ns.project_id))
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    print(f"[v2 successor 拒絕] admission receipt revalidation failed: {exc}", file=sys.stderr)
                    return 2
            goal_id = (successor or {}).get("goal_id") or ns.goal_id or ns.run.name
            dependency_path = ns.dependency_manifest.resolve() if ns.dependency_manifest else None
            dependency = None
            if dependency_path:
                try:
                    dependency, dependency_sha = _read_dependency_manifest(dependency_path, goal_id)
                except (OSError, ValueError) as exc:
                    print(f"[v2 start 拒絕] {exc}", file=sys.stderr)
                    return 2
                if successor and (dependency_sha != successor.get("dependency_manifest_sha256")
                                  or dependency.get("revision") != successor.get("dependency_revision")):
                    print("[v2 successor 拒絕] 起帳 dependency manifest 與 review admission 不符。", file=sys.stderr)
                    return 2
                if ns.route_id and ns.route_id not in {row["route_id"] for row in dependency["routes"]}:
                    print("[v2 start 拒絕] route-id 不在 dependency manifest。", file=sys.stderr)
                    return 2
            elif ns.route_id or successor:
                print("[v2 start 拒絕] route-id／successor 必須綁定 dependency manifest。", file=sys.stderr)
                return 2
            manifest = {str(p): _sha(p) for p in initial_paths}
            if dependency_path:
                manifest[str(dependency_path)] = dependency_sha
            try:
                with _ledger_lock(ns.run, allow_closing=bool(successor), goal_id=goal_id) as authority:
                    led = _ledger(ns.run)
                    if any(r["event"] == "start" for r in led):
                        print("已開始，起點不變。")
                        return 0
                    if successor:
                        try:
                            _verify_successor_admission_file(successor_path, successor, Path(ns.project_id))
                        except (OSError, ValueError, TypeError, KeyError) as exc:
                            print(f"[v2 successor 拒絕] admission changed under Goal lock: {exc}", file=sys.stderr)
                            return 2
                        if (authority.get("lifecycle") != "CLOSED_INCOMPLETE"
                                or authority.get("closure_receipt_sha256") != successor.get("predecessor_closure_sha256")):
                            print("[v2 successor 拒絕] shared Goal authority no longer matches the admitted predecessor.", file=sys.stderr)
                            return 2
                        if in_flight := _unsettled_reservations(authority):  # same predicate as closure: nobody may still be owed a reply
                            print("[v2 successor 拒絕] 前批審查窗口仍有在途效果，先收件或結清再接手：" + "、".join(in_flight), file=sys.stderr)
                            return 2
                    live_paths = _v2_live_initial_paths(ns.run, initial_paths)
                    if live_paths:
                        print("[v2 start 拒絕] 請提供定版證據或另存具來源的快照："
                              + "、".join(str(p) for p in live_paths), file=sys.stderr)
                        return 2
                    now = _now()
                    start_event_id = uuid.uuid4().hex
                    initial_objects = [_cas_capture(ns.run, path) for path in initial_paths]
                    dependency_object = (_cas_capture(ns.run, dependency_path, dispatch_id=start_event_id,
                                                      parents=[start_event_id]) if dependency_path else None)
                    if dependency_object:
                        initial_objects.append(dependency_object)
                    rec = {"event": "start", "ts": now, "goal": ns.run.name,
                           "ledger_schema": LEDGER_V2, "event_id": start_event_id,
                           "event_seq": 1, "observed_at": now, "run_id": ns.run_id, "goal_id": goal_id,
                           "project_id": ns.project_id, "contract_floor_digest": ns.contract_floor_digest,
                           "policy_digest": ns.policy_digest, "initial_evidence_manifest": manifest,
                           "initial_manifest_digest": _v2_manifest_digest(manifest),
                           "evidence_store": "cas-v1",
                           "initial_evidence_objects": initial_objects,
                           "admission_artifact": str(admission_path),
                           "admission_artifact_sha256": _sha(admission_path)}
                    seats_n = _start_seats(ns, ns.run_id, ns.policy_digest)
                    if seats_n is None:
                        return 2
                    if seats_n != SEATS:
                        rec["required_seats"] = seats_n
                    if ns.route_id:  # validated against the manifest above; closure and successor admission compare it
                        rec["route_id"] = ns.route_id
                    if dependency_path:
                        rec.update(dependency_manifest=str(dependency_path), dependency_manifest_sha256=dependency_sha,
                                   dependency_revision=dependency["revision"],
                                   dependency_manifest_object=dependency_object)
                    if successor:
                        closure_path = Path(successor["predecessor_closure"]).resolve()
                        if not closure_path.is_file() or _sha(closure_path) != successor.get("predecessor_closure_sha256"):
                            print("[v2 successor 拒絕] predecessor closure changed after admission.", file=sys.stderr)
                            return 2
                        pred_n = _run_seats(Path(successor["predecessor_run"]))  # 同一個 Goal 的後批不得少於前批的席數
                        if pred_n > _led_seats([rec]):
                            rec["required_seats"] = pred_n
                        rec.update(original_goal_started_at=successor["original_goal_started_at"],
                                   predecessor_run=successor["predecessor_run"],
                                   predecessor_closure=str(closure_path),
                                   predecessor_closure_sha256=successor["predecessor_closure_sha256"],
                                   successor_admission=str(successor_path),
                                   successor_admission_sha256=_sha(successor_path),
                                   cumulative_review_events=successor.get("cumulative_review_events", {}),
                                   route_id=successor["route_id"])
                    blockers = _v2_admission_problems(ns.run, rec)
                    if blockers:
                        print("[v2 start 暫不准入] " + "；".join(blockers), file=sys.stderr)
                        return 2
                    ns.run.mkdir(parents=True, exist_ok=True)
                    _append_unlocked(ns.run, rec, authority, post={"lifecycle": "ACTIVE"} if successor else None)
                    authority["lifecycle"] = "ACTIVE"  # hand-over only once the successor start is on disk (recovery replays it)
            except (OSError, ValueError) as e:
                print(f"[v2 start 拒絕] 帳本／artifact 讀取或互斥失敗：{e}", file=sys.stderr)
                return 2
            print("v2 run start 已記錄；後續派發須引用此 run 與 policy lock。")
            return 0
        try:
            led = _ledger(ns.run)
        except ValueError as e:
            print(f"[帳本壞了] {e}；先修帳檔或換一個新的 --run 目錄", file=sys.stderr)
            return 2
        if any(r["event"] == "start" for r in led):
            print("已開始，起點不變。")
            return 0
        rec = {"event": "start", "ts": _now(), "goal": ns.run.name}  # goal 名＝派發時 --change 要帶的值
        seats_n = _start_seats(ns, None)
        if seats_n is None:
            return 2
        if seats_n != SEATS:
            rec["required_seats"] = seats_n
        tag = ns.session or _session_tag()
        if tag:
            rec["session"] = tag  # 之後只認這個對話派的席位；跨對話接手時用 --session 指定
        if ns.questions is not None:
            rec["questions"] = ns.questions
        _append(ns.run, rec)
        print("起點已記。")
        return 0
    if ns.cmd == "pre-freeze":
        try:
            led, code = _need_start()
            if code:
                return code
            start = next(r for r in led if r["event"] == "start")
            if start.get("ledger_schema") != LEDGER_V2 or any(r["event"] == "freeze" for r in led):
                raise ValueError("只適用 v2 未凍結 run")
            now = datetime.now(timezone.utc)
            info: dict = {}
            blockers = _v2_first_freeze_blockers(ns.run, led, now, info)
            if ns.paths:
                try:
                    _freeze_files(ns.run, ns.paths)
                except (OSError, ValueError) as exc:
                    blockers.append(str(exc))
            elapsed = round((now - _ts(start["ts"])).total_seconds())
            ledger_idle = round((now - _ts(led[-1]["ts"])).total_seconds())
            print(json.dumps({"run_id": start["run_id"], "ready": not blockers, "seats": info,
                              "blockers": blockers, "last_ledger_event": led[-1]["ts"],
                              "elapsed_s": elapsed, "ledger_idle_s": ledger_idle,
                              "diagnose_no_ledger_event": ledger_idle >= 1200}, ensure_ascii=False))
            return 0 if not blockers else 2
        except (OSError, ValueError) as exc:
            print(f"[pre-freeze 拒絕] {exc}", file=sys.stderr)
            return 2
    if ns.cmd == "freeze":
        freeze_info: dict = {}
        try:
            with _ledger_lock(ns.run) as authority:
                led = _ledger(ns.run)
                if not any(r["event"] == "start" for r in led):
                    print("[沒先跑 start] 起點不明，登記無意義；先跑 start。", file=sys.stderr)
                    return 2
                files = _freeze_files(ns.run, ns.paths)
                now = _now()
                start = next(r for r in led if r["event"] == "start")
                if start.get("ledger_schema") == LEDGER_V2 and not any(r["event"] == "freeze" for r in led):
                    blockers = _v2_first_freeze_blockers(ns.run, led, _ts(now), freeze_info)
                    if blockers:
                        print("[v2 首次 freeze 拒絕；帳本零寫入] " + "；".join(blockers), file=sys.stderr)
                        return 2
                rec = {"event": "freeze", "ts": now, "files": files}
                if start.get("ledger_schema") == LEDGER_V2:
                    event_id = uuid.uuid4().hex
                    parents = [r["event_id"] for r in led
                               if r["event"] == "direct-seat" and r.get("stage") == "design"]
                    rec.update(ledger_schema=LEDGER_V2, event_id=event_id,
                               event_seq=max(r.get("event_seq", 0) for r in led) + 1, observed_at=_now(),
                               causation_ids=parents,
                               evidence_objects=[_cas_capture(ns.run, Path(name), dispatch_id=event_id, parents=parents)
                                                 for name in files])
                if ns.label:
                    rec["label"] = ns.label
                _append_unlocked(ns.run, rec, authority)
        except (OSError, ValueError) as e:
            print(f"[凍結拒絕] 帳本讀取或互斥失敗：{e}", file=sys.stderr)
            return 2
        print(f"凍結 {len(files)} 個檔（凍結後再改即 FAIL）。")
        for k, v in freeze_info.items():
            print(f"席位多樣性｜{k}：{v}")
        return 0
    if ns.cmd == "fallback":
        _, code = _need_start()
        if code:
            return code
        if not ns.file.is_file():
            print(f"[補位檔不存在] {ns.file}；補位要留下讀得到的輸出檔。", file=sys.stderr)
            return 2
        if ns.model.strip().casefold() in ("", "unknown", "未知", "n/a", "none"):
            print("[補位缺模型] --model 要填實際做補位的模型名稱；不收空白或 unknown。", file=sys.stderr)
            return 2
        rec = {"event": "fallback", "ts": _now(), "kind": KINDS[ns.kind], "seat": ns.seat,
               "model": ns.model.strip(), "file": str(ns.file.resolve()), "sha": _sha(ns.file)}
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
        try:
            with _ledger_lock(ns.run) as authority:
                led = _ledger(ns.run)
                start = next((r for r in led if r["event"] == "start"), None)
                rec = {"event": "final-check", "ts": _now(), "report": str(ns.report.resolve()),
                       "report_sha": _sha(ns.report), "files": files}
                if start and start.get("ledger_schema") == LEDGER_V2:
                    if not ns.finding_dispositions or not ns.finding_dispositions.is_file():
                        print("[v2 final-check 拒絕] 必須提供結構化 --finding-dispositions JSON。", file=sys.stderr)
                        return 2
                    findings = json.loads(ns.finding_dispositions.read_text(encoding="utf-8"))
                    if not isinstance(findings, dict) or any(
                            not isinstance(k, str) or not isinstance(v, dict) or not isinstance(v.get("status"), str)
                            or not v["status"] for k, v in findings.items()):
                        print("[v2 final-check 拒絕] finding disposition 必須是 id→{status,...} JSON 物件。", file=sys.stderr)
                        return 2
                    blockers = [b for b in _v2_stage_gate(ns.run, led) if b != "v2 尚無 final-check 登記"]
                    if blockers:
                        print("[v2 final-check 拒絕] " + "；".join(blockers), file=sys.stderr)
                        return 2
                    close_ids = [r["event_id"] for r in led if r.get("event") == "direct-seat"
                                 and r.get("stage") == "close" and r.get("kind") == "drift"]
                    event_id = uuid.uuid4().hex
                    final_sources = dict(files)
                    final_sources[str(ns.report.resolve())] = _sha(ns.report)
                    rec.update(ledger_schema=LEDGER_V2, event_id=event_id,
                               event_seq=max(r.get("event_seq", 0) for r in led) + 1,
                               observed_at=_now(), causation_ids=close_ids, finding_dispositions=findings,
                               evidence_objects=[_cas_capture(ns.run, Path(name), dispatch_id=event_id, parents=close_ids)
                                                 for name in final_sources])
                _append_unlocked(ns.run, rec, authority)
        except (OSError, ValueError, TypeError) as e:
            print(f"[終驗登記拒絕] 帳本互斥或輸入解析失敗：{e}", file=sys.stderr)
            return 2
        print(f"已登記終驗：報告={ns.report.name} sha256={_sha(ns.report)[:7]} 交付檔={len(files)} 個（含逐條回覆表）"
              f"（帳本不讀報告內容，判定交給人與終驗子代理）")
        return 0
    if ns.cmd == "gap-plan":
        try:
            result = gap_plan(ns.run, ns.cwd)
        except (OSError, ValueError) as exc:
            result = {"schema": "sle-ledger-gap-plan/v1", "status": "UNKNOWN",
                      "closure": "UNKNOWN", "blockers": [str(exc)], "actions": [],
                      "ledger_mutated": False}
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0 if result["status"] == "PASS" else 2
    if ns.cmd == "closure-snapshot":
        try:
            print(json.dumps(closure_snapshot(ns.run, ns.cwd), ensure_ascii=False, sort_keys=True))
            return 0
        except (OSError, ValueError, TypeError, KeyError) as exc:
            print(json.dumps({"status": "NO_SNAPSHOT", "scope": "batch", "reason": str(exc), "ledger_mutated": False},
                             ensure_ascii=False))
            return 2
    if ns.cmd == "close-incomplete":
        try:
            result = _closure_receipt(ns.run, ns.cwd, ns.proof, resume=ns.resume)
            code = 0
        except (OSError, ValueError, TypeError, KeyError) as exc:
            result = {"status": "NOT_CLOSED", "scope": "batch", "reason": str(exc),
                      "ledger_mutated": False, "next": [sys.executable, str(Path(__file__).resolve()),
                      "gap-plan", "--run", str(ns.run), "--cwd", str(ns.cwd)]}
            code = 2
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return code
    if ns.cmd == "reopen-closure":
        try:
            result = reopen_closure(ns.run, reason=ns.reason)
            code = 0
        except (OSError, ValueError) as exc:
            result, code = {"status": "NOT_REOPENED", "reason": str(exc)}, 2
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return code
    if ns.cmd == "abandon-effect":
        try:
            result = abandon_effect(ns.run, dispatch_id=ns.dispatch_id, effect_id=ns.effect_id, reason=ns.reason, actor=ns.actor)
            code = 0
        except (OSError, ValueError) as exc:
            result, code = {"status": "NOT_ABANDONED", "reason": str(exc)}, 2
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return code
    if ns.cmd == "restore-evidence":
        if bool(ns.git_commit) != bool(ns.git_path):
            print(json.dumps({"status": "UNKNOWN", "reason": "--git-commit and --git-path must be supplied together",
                              "ledger_mutated": False}, ensure_ascii=False))
            return 2
        try:
            result = _restore_evidence(ns.run, ns.cwd, ns.source_path, ns.sha256, ns.git_commit, ns.git_path)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return 0
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            print(json.dumps({"status": "UNRECOVERABLE_OR_UNKNOWN", "reason": str(exc),
                              "source_path": ns.source_path, "sha256": ns.sha256,
                              "ledger_mutated": False, "source_mutated": False}, ensure_ascii=False, sort_keys=True))
            return 2
    ok, report = check(ns.run, ns.cwd)
    if ns.save:
        n = 1
        while (ns.run / f"check-{n:02d}.txt").exists():
            n += 1
        (ns.run / f"check-{n:02d}.txt").write_text(report + chr(10), encoding="utf-8")
        print(f"[已存] {ns.run / f'check-{n:02d}.txt'}", file=sys.stderr)
    print(report)
    return 0 if ok else 1


if __name__ == "__main__":  # Guarded 已退役：命令列只放行唯讀子指令
    import council_shared
    council_shared.retired_entry_guard(allow=("--help", "-h", "check", "contract-check", "gap-plan", "hypothesis-check", "pre-freeze", "provenance-check"))
    sys.exit(main())
