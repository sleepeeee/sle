#!/usr/bin/env python3
"""SLE 派席工具：查額度、照使用者路由選席、並行派發、降級、落檔。手冊：skills/about/references/seats.md。

  seats.py quota
  seats.py run --kind review|drift|muse --prompt <檔> [--read <目錄>]... [--cwd <專案>]
               [--host claude|codex|agy] [--only codex,agy,cc-sh] [--no-web] [--out <回程目錄>]
               [--difficulty easy|normal|hard] [--deadline <分鐘>] [--include-untracked|--exclude-untracked]
  seats.py --live-arm [--cwd <專案>]        # L3 實呼（花額度，須使用者授權）
  seats.py --self-check

回程一律落在 <回程目錄>/<席>.md；送出後未完成留 <席>.pending，確認未送出留 <席>.failed，工具錯誤留 <席>.error（不換家）。
同一個 --out 再跑一次就是續接：已有 .md／.pending 的席位不重派。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import seats_web as W  # noqa: E402
KIND_CMD = {"review": "review", "drift": "drift_hunt", "muse": "muse"}
CLI_ARMS = ("claude", "codex", "gemini")  # gemini 臂＝agy CLI
OTHERS = {"claude": ("codex", "gemini"), "codex": ("claude", "gemini"), "agy": ("claude", "codex")}
STRIP_PREFIX = ("ANTHROPIC_", "CLAUDE_CODE_", "OPENAI_")
NOT_SENT_EXIT = (2, 3, 6)  # 用法錯誤、EXIT_UNAVAILABLE、EXIT_RATE_LIMIT：確認沒送出，可換席
NESTED = "SLE_COUNCIL_NESTED"


def _now() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def strip_env(env: dict, keep_openai: bool = False) -> dict:
    """剝宿主憑證與身分，各臂需要的變數由臂自己補回。"""
    out = {k: v for k, v in env.items()
           if not (k.startswith(STRIP_PREFIX) and not (keep_openai and k.startswith("OPENAI_"))) and k != "CLAUDECODE"}
    out[NESTED] = "1"
    out["SLE_INTERNAL_CALL"] = "1"
    return out


# ---------- 額度 ----------

def quota_codex(timeout: float = 20) -> dict:
    """官方 app-server `account/rateLimits/read`，不花額度。失敗＝未知。"""
    exe = shutil.which("codex") or shutil.which("codex.cmd")
    if not exe:
        return {"remaining": None, "note": "找不到 codex"}
    p = subprocess.Popen([exe, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                         **_group_kw())
    try:
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"clientInfo": {"name": "sle-seats", "version": "0"}}},
                {"jsonrpc": "2.0", "method": "initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read"}]
        p.stdin.write("".join(json.dumps(m) + "\n" for m in msgs)); p.stdin.flush()
        end = time.monotonic() + timeout
        import threading
        box: dict = {}

        def reader():
            for line in p.stdout:
                try:
                    m = json.loads(line)
                except ValueError:
                    continue
                if m.get("id") == 2:
                    box["m"] = m
                    return
        t = threading.Thread(target=reader, daemon=True); t.start(); t.join(max(0, end - time.monotonic()))
        rl = ((box.get("m") or {}).get("result") or {}).get("rateLimits") or {}
        wins = [w for w in (rl.get("primary"), rl.get("secondary")) if isinstance(w, dict)]
        if not wins:
            return {"remaining": None, "note": "app-server 沒回額度"}
        now = time.time()
        rem = min(1.0 if (w.get("resetsAt") or 0) <= now else max(0.0, 1 - w.get("usedPercent", 0) / 100) for w in wins)
        reset = min(w.get("resetsAt") or 0 for w in wins)
        return {"remaining": round(rem, 4), "resets": datetime.fromtimestamp(reset).isoformat(timespec="minutes") if reset else None}
    except OSError as e:
        return {"remaining": None, "note": f"app-server 失敗：{e}"}
    finally:
        _kill_tree(p)


def quota_agy() -> dict:
    """`agy -p /quota`，只看 Gemini 群組（Claude/GPT 群組對 Claude 主持者是同源，不當異質臂）。"""
    try:
        import council_arms
        groups = council_arms._quota_agy().get("groups") or []
    except BaseException as e:  # noqa: BLE001 — 匯入失敗也只是額度未知
        return {"remaining": None, "note": f"agy 額度查詢失敗：{e}"}
    g = [x for x in groups if "Gemini" in str(x.get("group"))]
    if not g:
        return {"remaining": None, "note": "agy 沒回 Gemini 群組"}
    return {"remaining": g[0].get("remaining"), "resets": g[0].get("resets")}


def ccsh_ready() -> bool:
    pwsh = shutil.which("pwsh")
    if not pwsh:
        return False
    try:
        return subprocess.run([pwsh, "-NoLogo", "-Command", "if (Get-Command cc-sh -ErrorAction SilentlyContinue) { exit 0 } else { exit 1 }"],
                              capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def quota_all() -> dict:
    return {"codex": quota_codex(), "gemini": quota_agy()}


# ---------- 路由（純函式，self-check 直接測） ----------

def route(host: str, remaining: dict, disabled: set, ccsh: bool) -> list[str]:
    """使用者路由（2026-12-17）：兩家異質臂都可用→兩家；缺一→宿主子代理＋剩下那家；
    兩家都不可用→子代理＋cc-sh；cc-sh 也不行→只派子代理。額度未知（None）照可用。"""
    avail = [a for a in OTHERS[host] if a not in disabled and remaining.get(a) != 0]
    if len(avail) == 2:
        return avail
    if avail:
        return ["subagent", avail[0]]
    return ["subagent", "cc-sh"] if ccsh and "cc-sh" not in disabled else ["subagent"]


def detect_host(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    return "claude" if os.environ.get("CLAUDECODE") == "1" else None


# ---------- 派發 ----------

def _group_kw() -> dict:
    return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}


def _kill_tree(p: subprocess.Popen) -> None:
    if p.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, timeout=30)
        else:
            os.killpg(p.pid, signal.SIGKILL)
        p.wait(timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        p.kill()
        p.wait(timeout=15)


def _alive(pid: int) -> bool:
    """shortcut: 只看 pid 是否還活著，pid 被重用會誤判成還在跑（最多多等到期限），要精確再比對行程啟動時間。"""
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        k.OpenProcess.restype = ctypes.c_void_p
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        k.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:  # 行程存在、只是屬別的使用者
        return True
    except OSError:
        return False


def _exit_rc(f: Path) -> int | None:
    try:
        return int(f.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


class _Running:
    """先前派出、仍在跑的臂（不是本行程的子行程）：守護程序結束時寫的 <席>.exit 就是真實結束碼。"""
    def __init__(self, pid: int, exit_file: Path):
        self.pid, self.exit_file = pid, exit_file

    def poll(self):
        rc = _exit_rc(self.exit_file)
        if rc is not None:
            return rc
        return None if _alive(self.pid) else -1  # 守護程序被外力殺掉、沒留結束碼


ARM_MAX_MIN = float(os.environ.get("SLE_ARM_MAX_MIN", "120"))  # 臂的總時長上限：期限到不殺臂，這是防失控的最後一道


def cmd_guard(argv: list[str]) -> int:
    """_guard --max-min M --exit-file F -- <臂指令>：跑臂、超過總上限就停，結束時把結束碼寫進 F（輸出已全部寫完）。"""
    i = argv.index("--")
    opts = dict(zip(argv[1:i:2], argv[2:i:2]))
    env = dict(os.environ)
    if argv[i + 3:i + 4] != ["_arm"]:  # 內部通行旗標只給 _arm；cc-sh 等審查席拿到它就能繞過巢狀防護
        env.pop("SLE_INTERNAL_CALL", None)
    try:
        p = subprocess.Popen(argv[i + 1:], stdin=subprocess.DEVNULL, env=env, **_group_kw())  # 自成一個行程群組，超時才砍得到整棵樹
    except OSError as e:  # 臂根本沒起來：確認沒送出（EXIT_UNAVAILABLE），可補席
        print(f"[seats] 臂啟動失敗：{e}", file=sys.stderr, flush=True)
        Path(opts["--exit-file"]).write_text("3", encoding="utf-8")
        return 3
    try:
        rc = p.wait(timeout=float(opts["--max-min"]) * 60)
    except subprocess.TimeoutExpired:
        _kill_tree(p)
        rc = 124
        print(f"[seats] 臂超過 {opts['--max-min']} 分鐘總上限，已停止", file=sys.stderr, flush=True)
    Path(opts["--exit-file"]).write_text(str(rc), encoding="utf-8")
    return rc


def _pending_pid(f: Path) -> int | None:
    """守護程序的 pid；格式不對、或派發已超過總上限（守護程序必已結束，pid 可能被別的行程重用）都回 None。"""
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        pid = int(d.get("pid"))
        age = time.time() - datetime.strptime(d["ts"], "%Y%m%d-%H%M%S").timestamp()
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return None
    return pid if pid > 0 and age < (ARM_MAX_MIN + 5) * 60 else None


def resume_cli(out: Path, status: dict) -> dict:
    """續接時 CLI 席的 pending：有結束碼→照結束碼判定；行程還在跑（即使 .md 已有內容，可能還沒寫完）→回傳去等；
    行程已不在又沒結束碼→ .md 有內容算半截，否則維持 pending。"""
    procs = {}
    for s, st in list(status.items()):
        if st != "pending":
            continue
        md, pend, ex = out / f"{s}.md", out / f"{s}.pending", out / f"{s}.exit"
        if (rc := _exit_rc(ex)) is not None:
            status[s] = _settle(s, rc, out)
        elif (pid := _pending_pid(pend)) and _alive(pid):
            procs[s] = _Running(pid, ex)
            del status[s]
        elif pid:  # 行程不在、又沒結束碼：有回程算半截（不能證明完整），沒有就維持待核對
            status[s] = _settle(s, -1, out)
        # 沒有 pid（舊格式、損壞、超過總上限的舊派發）：無從判斷，維持待核對
    return procs


def exited_cli(out: Path, status: dict, procs: dict) -> None:
    """有結束碼＝已派過且結束，一律不重派（.pending 已收掉、.md 可能是空的）：沒送出→failed；結束碼 0 且有回程→done；其餘→partial。"""
    for f in out.glob("*.exit"):
        s, rc = f.stem, _exit_rc(f)
        if rc is None or s in procs or status.get(s) == "failed":
            continue
        md = out / f"{s}.md"
        if rc in NOT_SENT_EXIT:
            status[s] = "failed"
        else:
            status[s] = "done" if rc == 0 and md.is_file() and md.stat().st_size > 0 else "partial"


def _detach_kw() -> dict:
    """臂要活過 seats.py 本身（期限到或呼叫端的指令逾時都不能帶走它）：Windows 另脫離呼叫端的 job。"""
    if os.name != "nt":
        return {"start_new_session": True}
    return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_BREAKAWAY_FROM_JOB}


def _launch(seat: str, a, out: Path) -> subprocess.Popen | None:
    md, log = (out / f"{seat}.md").open("w", encoding="utf-8"), (out / f"{seat}.log").open("w", encoding="utf-8")
    if seat == "cc-sh":
        cmd = [shutil.which("pwsh") or "pwsh", "-NoLogo", "-File", str(HERE / "seats_ccsh.ps1"),
               "-PromptFile", str(a.prompt_full), "-AddDir", ";".join(a.read)]
        env = strip_env(os.environ)
    else:
        cmd = [sys.executable, str(Path(__file__)), "_arm", "--arm", seat, "--prompt", str(a.prompt_full),
               "--cwd", a.cwd, "--kind", a.kind, "--difficulty", a.difficulty, *sum((["--read", r] for r in a.read), [])]
        env = strip_env(os.environ, keep_openai=seat == "codex")
    (out / f"{seat}.exit").unlink(missing_ok=True)
    cmd = [sys.executable, str(Path(__file__)), "_guard", "--max-min", str(ARM_MAX_MIN), "--exit-file", str(out / f"{seat}.exit"), "--", *cmd]
    (out / f"{seat}.pending").write_text(json.dumps({"ts": _now()}), encoding="utf-8")  # 先記派發意圖：啟動途中中斷，續接也不會重派
    detached = True
    try:
        try:
            p = subprocess.Popen(cmd, stdout=md, stderr=log, stdin=subprocess.DEVNULL, cwd=a.cwd, env=env, **_detach_kw())
        except PermissionError:  # 呼叫端的 job 不准脫離：退回一般行程群組（呼叫端結束時臂可能一起被帶走）
            detached = False
            p = subprocess.Popen(cmd, stdout=md, stderr=log, stdin=subprocess.DEVNULL, cwd=a.cwd, env=env, **_group_kw())
    except OSError as e:
        (out / f"{seat}.pending").unlink(missing_ok=True)
        (out / f"{seat}.failed").write_text(f"啟動失敗：{e}", encoding="utf-8")
        md.close(); (out / f"{seat}.md").unlink(missing_ok=True)
        return None
    finally:
        md.close(); log.close()
    (out / f"{seat}.pending").write_text(json.dumps({"pid": p.pid, "ts": _now()}), encoding="utf-8")
    p.detached = detached
    return p


def _settle(seat: str, rc: int | None, out: Path) -> str:
    """回傳 done／partial／failed／pending。只有確認沒送出（啟動失敗、額度牆）才 failed，可換席。
    只有結束碼 0 且有回程才算 done；其餘已結束的（回覆偏弱、閒置中止、暫停、超過總上限、沒留結束碼）都是 partial：
    已送出不補席，回程不能證明完整，由主代理核對。"""
    md, pending, ex = out / f"{seat}.md", out / f"{seat}.pending", out / f"{seat}.exit"
    has_text = md.is_file() and md.stat().st_size > 0
    if rc in NOT_SENT_EXIT:
        pending.unlink(missing_ok=True)
        (out / f"{seat}.failed").write_text(f"exit={rc}\n" + (md.read_text(encoding="utf-8", errors="replace")[-500:] if has_text else ""), encoding="utf-8")
        md.unlink(missing_ok=True)
        return "failed"
    if rc is None or (rc == -1 and not has_text):
        return "pending"
    pending.unlink(missing_ok=True)
    if rc == 0 and has_text:
        return "done"
    if not ex.exists():  # 守護程序沒留結束碼（-1）：補記，之後再續接也維持 partial，不被 .md 有內容升格成完成
        ex.write_text(str(rc), encoding="utf-8")
    return "partial"


def cmd_run(a) -> int:
    a.host = detect_host(a.host)
    if not a.host:
        print("不知道主持者是誰：請帶 --host claude|codex|agy。"); return 2
    a.cwd = str(Path(a.cwd).resolve())
    explicit_read = bool(a.read)
    a.read = [str(Path(r).resolve()) for r in (a.read or [a.cwd])]
    a.include_untracked = a.include_untracked or (explicit_read and not a.exclude_untracked)
    end = time.monotonic() + a.deadline * 60  # 從指令一開始算：額度查詢等前置也在期限內
    if bad := [r for r in a.read if not Path(r).is_dir()]:
        print(f"--read 目錄不存在：{bad}"); return 2
    prompt = Path(a.prompt).read_text(encoding="utf-8")
    out = Path(a.out) if a.out else Path(a.cwd) / ".rsx" / "run" / "seats" / f"{_now()}-{a.kind}"
    out.mkdir(parents=True, exist_ok=True)
    a.prompt_full = out / "prompt.md"
    a.out_dir = str(out)
    full = "審查範圍（請只讀這些目錄；這是任務範圍，不是沙箱）：\n" + "".join(f"- {r}\n" for r in a.read) + "\n" + prompt
    a.prompt_text = prompt  # 網頁席用：它看不到本機目錄
    ident = {"kind": a.kind, "host": a.host, "cwd": a.cwd, "read": a.read, "prompt": full}
    meta = out / "run.json"
    stale = [f for f in out.iterdir() if f.suffix in (".md", ".pending", ".failed", ".error") and f.stem != "prompt" and not f.name.endswith(".context.md")]
    try:
        old = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else None
    except ValueError:
        old = {}  # run.json 損壞：當成不同任務，不續接
    if (old is not None and old != ident) or (old is None and stale):
        print(f"{out} 是另一個任務的回程目錄（kind、主持者、讀取範圍或 prompt 不同），不能拿來續接；換一個 --out。"); return 2
    meta.write_text(json.dumps(ident, ensure_ascii=False), encoding="utf-8")
    a.prompt_full.write_text(full, encoding="utf-8")

    try:
        import sle_policy
        pol = sle_policy.resolve(a.cwd)["policy"]
    except BaseException as e:  # noqa: BLE001 — 讀不到就無法尊重使用者停用的席位，所以停
        print(f"政策讀不到：{e}\n修好再派：python {HERE / 'sle_policy.py'} validate"); return 2
    seats_cfg = (pol.get("council") or {}).get("seats") or {}
    disabled = {s for s, c in seats_cfg.items() if isinstance(c, dict) and c.get("enabled") is False}
    if a.only:
        allowed = {"gemini" if s.strip() == "agy" else s.strip() for s in a.only.split(",")} | {"subagent"}
        disabled |= {s for s in (*CLI_ARMS, "cc-sh") if s not in allowed}

    q = quota_all()
    remaining = {k: v.get("remaining") for k, v in q.items()}
    notes, procs, status = [], {}, {}
    rank = {".md": 0, ".pending": 1, ".failed": 2}  # 續接：同席多個狀態檔時 failed > pending > 有內容的 md
    for f in sorted(out.iterdir(), key=lambda f: rank.get(f.suffix, -1)):
        if f.suffix in rank and f.stem != "prompt" and not f.name.endswith(".context.md") and f.stem not in W.WEB_SEATS and not (f.suffix == ".md" and f.stat().st_size == 0):
            status[f.stem] = {".md": "done", ".pending": "pending", ".failed": "failed"}[f.suffix]
            if f.suffix == ".failed" and f.stem in OTHERS[a.host]:
                remaining[f.stem] = 0
    procs.update(resume_cli(out, status))
    exited_cli(out, status, procs)
    for s, st in status.items():
        if st == "failed" and s in OTHERS[a.host]:
            remaining[s] = 0  # 續接時才知道撞了額度牆：照路由補席
    ccsh = None
    web_status: dict = {}
    web_thread = None
    if not a.no_web:  # 網頁席與 CLI 席並行；同意與停用由 run_web 依政策核對
        web_thread = threading.Thread(target=lambda: web_status.update(W.run_web(a, pol, out, end, notes)), daemon=True)
        web_thread.start()
    while True:
        if ccsh is None and route(a.host, remaining, disabled, True)[-1] == "cc-sh":
            ccsh = ccsh_ready()
        want = route(a.host, remaining, disabled, bool(ccsh))
        for s in want:
            if time.monotonic() >= end:  # 期限過了不再補派：補席要等下一次續接
                break
            if s != "subagent" and s not in status and s not in procs:
                p = _launch(s, a, out)
                if p is None:
                    status[s] = "failed"; remaining[s] = 0 if s in OTHERS[a.host] else remaining.get(s)
                    notes.append(f"{s}：啟動失敗，改照路由補席")
                else:
                    procs[s] = p
        if not procs:
            break
        time.sleep(2)
        for s, p in list(procs.items()):
            rc = p.poll()
            if rc is None and time.monotonic() < end:
                continue
            del procs[s]
            if rc is None:  # 期限到但臂還在跑：不殺（殺了回程就沒了），它跑完會自己寫 <席>.md
                status[s] = "running"
                notes.append(f"{s}：還在跑（守護程序 pid {p.pid}）；之後用同一個 --out 再跑一次收件，不要重派。最晚 {ARM_MAX_MIN:g} 分鐘總上限會被停下"
                             + ("" if getattr(p, "detached", True) else "；這個宿主不准臂脫離呼叫端，呼叫端結束時若連子行程一起清掉，這席會遺失"))
                continue
            status[s] = _settle(s, rc, out)
            if status[s] == "failed":
                if s in OTHERS[a.host]:
                    remaining[s] = 0
                    notes.append(f"{s}：確認沒送出，改照路由補席")

    if web_thread:
        web_thread.join(max(0, end - time.monotonic()) + 30)  # 網頁子行程最少 30 秒逾時，給它收尾
    q_line = "、".join(f"{k} {('未知' if v is None else f'{round(v * 100)}%')}" for k, v in remaining.items())
    print(f"額度：{q_line}（主持者 {a.host}）")
    print(f"回程目錄：{out}")
    label = {"done": "完成", "pending": "已送出、結果未到：回原派發位置核對，勿重派", "failed": "確認沒送出", "error": "工具錯誤（不換家，見 .error）",
             "running": "還在跑：稍後用同一個 --out 再跑一次收件，勿重派",
             "partial": "已結束但回程不能證明完整（回覆偏弱、中止、超過總上限或沒留結束碼）：採信前核對，勿重派"}
    status.update(web_status)
    for s, st in status.items():
        md = out / f"{s}.md"
        print(f"- {s}：{label[st]}" + (f" → {md}" if st in ("done", "partial") and md.is_file() and md.stat().st_size > 0 else ""))
    if "subagent" in route(a.host, remaining, disabled, bool(ccsh)):
        print(f"- 宿主子代理：輪到你派。prompt：{a.prompt_full}；回程寫到 {out / 'subagent.md'}")
    for n in notes:
        print(f"  註：{n}")
    return 0


def cmd_arm(a) -> int:
    """單臂子行程：council_arms 的狀態是模組全域，所以一臂一行程。"""
    os.environ["SLE_POLICY_CWD"] = a.cwd
    import council_arms as ca
    ca.COMMAND = KIND_CMD[a.kind]
    ca.TIER = ca.tier_for_difficulty(a.arm, a.difficulty)
    ca.SCAN_ROOTS[:] = [Path(r).resolve() for r in a.read]
    ca.MIN_VERDICT_CHARS = 0
    if ca.COMMAND == "muse":
        ca.EARLY_FAIL_S = 0
    ca.DISPATCH.update(dispatch_id="", change="", round=None)
    return ca.run_arm(a.arm, Path(a.prompt).read_text(encoding="utf-8"), Path(a.cwd))


def cmd_quota(_a) -> int:
    for k, v in quota_all().items():
        r = v.get("remaining")
        print(f"{k}：{'未知（' + v.get('note', '') + '）' if r is None else f'{round(r * 100)}%'}"
              + (f"，重置 {v['resets']}" if v.get("resets") and r is not None else ""))
    print(f"cc-sh：{'可呼叫' if ccsh_ready() else '叫不到'}")
    for s, v in W.quota_web().items():
        print(f"{W.LABEL[s]}：{v}")
    return 0


def self_check() -> int:
    ok = True

    def t(name, cond):
        nonlocal ok
        ok &= bool(cond)
        print(("PASS " if cond else "FAIL ") + name)
    r = lambda rem, dis=set(), cc=True, h="claude": route(h, rem, set(dis), cc)  # noqa: E731
    t("兩家都夠→codex+agy", r({"codex": .5, "gemini": .5}) == ["codex", "gemini"])
    t("agy 0%→子代理+codex", r({"codex": .5, "gemini": 0}) == ["subagent", "codex"])
    t("兩家 0%→子代理+cc-sh", r({"codex": 0, "gemini": 0}) == ["subagent", "cc-sh"])
    t("cc-sh 叫不到→只派子代理", r({"codex": 0, "gemini": 0}, cc=False) == ["subagent"])
    t("未知照可用", r({"codex": None, "gemini": None}) == ["codex", "gemini"])
    t("停用 codex 不派", r({"codex": .9, "gemini": .9}, {"codex"}) == ["subagent", "gemini"])
    t("Codex 主持→claude+agy", r({}, h="codex") == ["claude", "gemini"])
    t("agy 主持不派 agy", "gemini" not in r({}, h="agy"))
    env = strip_env({"ANTHROPIC_BASE_URL": "x", "CLAUDE_CODE_SESSION": "y", "CLAUDECODE": "1", "OPENAI_API_KEY": "z", "PATH": "p"})
    t("環境剝除", set(env) == {"PATH", NESTED, "SLE_INTERNAL_CALL"})
    t("codex 保留自己的 OPENAI_", "OPENAI_API_KEY" in strip_env({"OPENAI_API_KEY": "z"}, keep_openai=True))
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        o = Path(d)
        (o / "codex.pending").write_text("x"); t("無回程又沒 exit→待核對", _settle("codex", None, o) == "pending")
        (o / "codex.md").write_text("答"); t("有回程→完成", _settle("codex", 0, o) == "done" and not (o / "codex.pending").exists())
        (o / "gemini.pending").write_text("x"); (o / "gemini.md").write_text("")
        t("額度牆無回程→確認沒送出", _settle("gemini", 6, o) == "failed" and (o / "gemini.failed").exists())
        (o / "claude.pending").write_text("x"); (o / "claude.md").write_text("部分")
        t("臂自報暫停（8）但有輸出→半截，不改派", _settle("claude", 8, o) == "partial")
        (o / "x.pending").write_text("x"); (o / "x.md").write_text("")
        t("臂已結束（8）但沒輸出→半截（已送出不補席）", _settle("x", 8, o) == "partial" and (o / "x.exit").read_text() == "8")
        (o / "y.pending").write_text("x"); (o / "y.md").write_text("用法錯")
        t("用法錯誤→確認沒送出", _settle("y", 2, o) == "failed")
        (o / "z.pending").write_text("x"); (o / "z.md").write_text("半截")
        t("期限截斷（rc=None）有部分輸出→仍待核對", _settle("z", None, o) == "pending")
        try:
            live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], **_detach_kw())
        except PermissionError:
            live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], **_group_kw())
        dead = subprocess.Popen([sys.executable, "-c", "pass"]); dead.wait()
        try:
            t("_alive：活的行程是真、已結束的是假", _alive(live.pid) and not _alive(dead.pid))
            r2 = o / "r"; r2.mkdir()
            P = lambda pid, ts=None: json.dumps({"pid": pid, "ts": ts or _now()})  # noqa: E731
            (r2 / "a.pending").write_text(P(dead.pid)); (r2 / "a.md").write_text("沒留結束碼的回程")
            (r2 / "b.pending").write_text(P(live.pid)); (r2 / "b.md").write_text("")
            (r2 / "c.pending").write_text(P(dead.pid)); (r2 / "c.md").write_text("")
            (r2 / "d.pending").write_text("20261217-120000")  # 舊格式（只有時間）
            (r2 / "e.pending").write_text(P(dead.pid)); (r2 / "e.md").write_text(""); (r2 / "e.exit").write_text("6")
            (r2 / "f.pending").write_text(P(live.pid)); (r2 / "f.md").write_text("寫到一半")
            (r2 / "g.pending").write_text(P(dead.pid)); (r2 / "g.md").write_text("完整回程"); (r2 / "g.exit").write_text("0")
            (r2 / "h.pending").write_text("20261217-120000"); (r2 / "h.md").write_text("舊版留下的半截")
            (r2 / "i.pending").write_text(P(dead.pid)); (r2 / "i.md").write_text("半截"); (r2 / "i.exit").write_text("124")
            (r2 / "j.pending").write_text(P(live.pid, "20200101-000000")); (r2 / "j.md").write_text("")  # 超過總上限的舊派發：pid 可能被重用
            (r2 / "k.pending").write_text(json.dumps({"ts": _now()})); (r2 / "k.md").write_text("")  # 只有派發意圖（啟動途中中斷）
            st = {x: "pending" for x in "abcdefghijk"}
            pr = resume_cli(r2, st)
            t("續接：有結束碼 0→完成；沒結束碼又不在、有回程→半截；沒回程或舊格式→待核對",
              {k: st[k] for k in "acdg"} == {"a": "partial", "c": "pending", "d": "pending", "g": "done"})
            t("續接：舊格式 pending 配上有內容的回程→仍待核對，不當完成", st.get("h") == "pending" and (r2 / "h.pending").exists())
            t("續接：超過總上限（124）→半截，不當完成", st.get("i") == "partial")
            t("續接：期限後才撞額度牆（結束碼 6）→確認沒送出、可補席", st.get("e") == "failed" and (r2 / "e.failed").is_file())
            t("續接：.md 已有內容但行程還在→接著等，不收半截", sorted(pr) == ["b", "f"] and "f" not in st and (r2 / "f.pending").exists())
            t("續接：派發早於總上限→不信 pid（可能被重用），維持待核對", st.get("j") == "pending")
            t("續接：只有派發意圖沒有 pid→待核對，不重派", st.get("k") == "pending")
            (r2 / "m.pending").write_text("x"); (r2 / "m.md").write_text("半截")
            t("續接等到的臂：有結束碼照結束碼；被外力殺掉沒結束碼→沒回程待核對、有回程算半截",
              _Running(dead.pid, r2 / "e.exit").poll() == 6 and _settle("c", _Running(dead.pid, r2 / "none.exit").poll(), r2) == "pending"
              and _settle("m", _Running(dead.pid, r2 / "none.exit").poll(), r2) == "partial")
            gx = o / "g1.exit"
            cp = subprocess.run([sys.executable, __file__, "_guard", "--max-min", "0.02", "--exit-file", str(gx), "--",
                                 sys.executable, "-c", "import time; time.sleep(8)"], capture_output=True, text=True, encoding="utf-8")
            t("守護程序：超過總上限→停下、結束碼 124 寫進 .exit", cp.returncode == 124 and _exit_rc(gx) == 124 and "總上限" in cp.stderr)
            gx3 = o / "g3.exit"
            kid = ("import subprocess, sys, time\n"
                   "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])\n"
                   "print(g.pid, flush=True); time.sleep(20)")
            cp = subprocess.run([sys.executable, __file__, "_guard", "--max-min", "0.05", "--exit-file", str(gx3), "--",
                                 sys.executable, "-c", kid], capture_output=True, text=True, encoding="utf-8")
            gpid = int((cp.stdout.split() or ["0"])[0])
            t("守護程序：總上限到時連孫行程一起停", cp.returncode == 124 and gpid > 0 and not _alive(gpid))
            st_m: dict = {}
            exited_cli(r2, st_m, {}); exited_cli(r2, st_m, {})
            t("續接多次：半截維持半截，不被有內容的 .md 升格成完成", st_m.get("m") == "partial" and st_m.get("i") == "partial")
            r3 = o / "r3"; r3.mkdir()
            (r3 / "codex.exit").write_text("124"); (r3 / "codex.md").write_text("")  # 超過總上限、沒回程、.pending 已收掉
            (r3 / "gemini.exit").write_text("0"); (r3 / "gemini.md").write_text("完整")
            st3: dict = {}
            exited_cli(r3, st3, {})
            t("續接：有結束碼的席不重派（124 空回程→半截；0 有回程→完成）", st3 == {"codex": "partial", "gemini": "done"})
            gx4 = o / "g4.exit"
            cp = subprocess.run([sys.executable, __file__, "_guard", "--max-min", "1", "--exit-file", str(gx4), "--",
                                 str(o / "no-such-arm.exe")], capture_output=True, text=True, encoding="utf-8")
            t("守護程序：臂起不來→結束碼 3（確認沒送出，可補席）", cp.returncode == 3 and _exit_rc(gx4) == 3 and _settle("zz", 3, o) == "failed")
            gx5 = o / "g5.exit"
            cp = subprocess.run([sys.executable, __file__, "_guard", "--max-min", "1", "--exit-file", str(gx5), "--",
                                 sys.executable, "-c", "import os; print(os.environ.get('SLE_INTERNAL_CALL', '無'))"],
                                capture_output=True, text=True, encoding="utf-8", env={**os.environ, "SLE_INTERNAL_CALL": "1"})
            t("守護程序：內部通行旗標不傳給 _arm 以外的審查席（如 cc-sh）", cp.stdout.strip() == "無")
            gx2 = o / "g2.exit"
            cp = subprocess.run([sys.executable, __file__, "_guard", "--max-min", "1", "--exit-file", str(gx2), "--",
                                 sys.executable, "-c", "import sys; print('回程'); sys.exit(6)"], capture_output=True, text=True, encoding="utf-8")
            t("守護程序：臂的輸出原樣傳出、真實結束碼寫進 .exit", cp.returncode == 6 and _exit_rc(gx2) == 6 and "回程" in cp.stdout)
        finally:
            _kill_tree(live)
    env_nested = {**os.environ, NESTED: "1"}
    cp = subprocess.run([sys.executable, __file__, "quota"], env=env_nested, capture_output=True, text=True, encoding="utf-8")
    t("巢狀呼叫被拒", cp.returncode == 2 and "巢狀" in cp.stdout)
    cp = subprocess.run([sys.executable, __file__, "--live-arm"], env=env_nested, capture_output=True, text=True, encoding="utf-8")
    t("巢狀時實叫臂（--live-arm）也被拒", cp.returncode == 2 and "巢狀" in cp.stdout)
    import tempfile as _tf
    with _tf.TemporaryDirectory() as d:
        pf = Path(d) / "p.md"; pf.write_text("x", encoding="utf-8")
        ns = argparse.Namespace(kind="review", prompt=str(pf), cwd=d, read=[], host="claude", difficulty="easy",
                                deadline=1, only="", no_web=True, out=str(Path(d) / "o"), include_untracked=False, exclude_untracked=False)
        Path(d, "o").mkdir(); Path(d, "o", "run.json").write_text('{"kind": "muse"}', encoding="utf-8")
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cmd_run(ns)
        t("續接目錄屬於別的任務→拒絕", rc == 2 and "另一個任務" in buf.getvalue())
        Path(d, "o2").mkdir(); Path(d, "o2", "codex.md").write_text("舊回覆", encoding="utf-8")
        ns.out = str(Path(d) / "o2"); buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cmd_run(ns)
        t("沒有身分檔卻有舊回程→拒絕", rc == 2)
    W.self_check_cases(t)
    fake = HERE / "seats_ccsh.ps1"
    t("cc-sh 啟動腳本存在", fake.is_file() and "Remove-Item" in fake.read_text(encoding="utf-8"))
    print("seats self-check:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--self-check"]:
        return self_check()
    internal = argv[:1] in (["_arm"], ["_guard"]) and os.environ.get("SLE_INTERNAL_CALL") == "1"
    if os.environ.get(NESTED) == "1" and not internal:  # 自檢不花額度放行；--live-arm 會實叫臂，要擋
        print(f"巢狀呼叫被拒：審查席內不得再派席（{NESTED}=1）。"); return 2
    if argv[:1] == ["--live-arm"]:  # L3 實呼：claude 臂 spawn／憑證／plugin 載入（花額度，須使用者授權）
        import council_arms
        cwd = argv[argv.index("--cwd") + 1] if "--cwd" in argv else "."
        return council_arms._live_arm_probe(Path(cwd).resolve())
    if argv[:1] == ["_guard"]:
        return cmd_guard(argv)
    ap = argparse.ArgumentParser(prog="seats.py", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("quota")
    for name in ("run", "_arm"):
        p = sub.add_parser(name)
        p.add_argument("--kind", choices=sorted(KIND_CMD), required=True)
        p.add_argument("--prompt", required=True)
        p.add_argument("--cwd", default=".")
        p.add_argument("--read", action="append", default=[])
        p.add_argument("--host", choices=("claude", "codex", "agy"))
        p.add_argument("--difficulty", choices=("easy", "normal", "hard"), default="normal")
        p.add_argument("--deadline", type=int, default=40)
        if name == "run":
            p.add_argument("--only"); p.add_argument("--no-web", action="store_true"); p.add_argument("--out")
            p.add_argument("--include-untracked", action="store_true"); p.add_argument("--exclude-untracked", action="store_true")
        if name == "_arm":
            p.add_argument("--arm", choices=CLI_ARMS, required=True)
    a = ap.parse_args(argv)
    return {"quota": cmd_quota, "run": cmd_run, "_arm": cmd_arm}[a.cmd](a)


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    sys.exit(main())
