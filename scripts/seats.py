#!/usr/bin/env python3
"""SLE 派席工具：查額度、照使用者路由選席、並行派發、降級、落檔。手冊：skills/about/references/seats.md。

  seats.py quota
  seats.py run --kind review|drift|muse --prompt <檔> [--read <目錄>]... [--cwd <專案>]
               [--host claude|codex|agy] [--only codex,agy,cc-sh] [--no-web] [--out <回程目錄>]
               [--difficulty easy|normal|hard] [--deadline <分鐘>] [--include-untracked|--exclude-untracked]
  seats.py --live-arm [--cwd <專案>]        # L3 實呼（花額度，須使用者授權）
  seats.py --self-check

回程一律落在 <回程目錄>/<席>.md。其他狀態檔的意思見手冊「讀回程與處置」。
同一個 --out 再跑一次就是續接：已有 .md／.pending 的席位不重派。
"""
from __future__ import annotations

import argparse
import json
import os
import re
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
from council_shared import file_lock  # noqa: E402
KIND_CMD = {"review": "review", "drift": "drift_hunt", "muse": "muse"}
CLI_ARMS = ("claude", "codex", "gemini")  # gemini 臂＝agy CLI
OTHERS = {"claude": ("codex", "gemini"), "codex": ("claude", "gemini"), "agy": ("claude", "codex")}
STRIP_PREFIX = ("ANTHROPIC_", "CLAUDE_CODE_", "OPENAI_")
NOT_SENT_EXIT = (6, 125)  # 無回文的額度牆或守護程序確認未啟動。3 也可能是送出後斷線。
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


SAME_CALL_MAX = 5  # 583 次學校對話：正常最多連續 2 次，出事的是 6、8、13 次（2026-12-24）


def _progress(msg: str) -> None:
    print(f"[cc-sh] {datetime.now():%H:%M:%S} {msg}", file=sys.stderr, flush=True)


def _follow(p: subprocess.Popen, max_s: float) -> int:
    """學校席的 stream-json：每個事件算一次活動，進度寫 stderr（<席>.log），最後的回文寫 stdout（<席>.md）。
    沒有進展就停：閒置沿用 codex／agy／claude 臂的 SLE_IDLE_TIMEOUT_S，同一個工具呼叫連做 SAME_CALL_MAX 次算原地打轉。
    一個事件都沒有就結束＝沒起跑，確認未送出：啟動事件早於連線（2026-12-24 用連不上的網址實測）。"""
    import council_arms as ca
    events, chars, tools, result, looped, end = 0, 0, 0, None, "", time.monotonic() + max_s
    texts = []

    def read():
        nonlocal events, chars, tools, result, looped
        shown, doing, last, same = 0.0, "已啟動", None, 0
        for line in p.stdout:
            try:
                e = json.loads(line)
                kind = e["type"]
                events += 1
                if kind == "result":
                    result = e
                    continue
                if kind == "assistant":
                    for b in e["message"]["content"]:
                        if b["type"] == "tool_use":
                            call = (b["name"], json.dumps(b["input"], sort_keys=True))
                            last, same = call, same + 1 if call == last else 1
                            if same >= SAME_CALL_MAX:
                                looped = b["name"]
                inner = e.get("event") or {}
                delta, block = inner.get("delta") or {}, inner.get("content_block") or {}
                chars += sum(len(delta.get(k) or "") for k in ("thinking", "text", "partial_json"))
                texts.append(delta.get("text") or "")
                tools += block.get("type") == "tool_use"
                doing = {"thinking": "思考中", "text": "寫回覆", "tool_use": f"呼叫 {block.get('name')}"}.get(block.get("type"), doing)
            except (ValueError, TypeError, KeyError, AttributeError):  # 看不懂的一行留在 log，不能讓讀取停掉
                print(line.rstrip(), file=sys.stderr, flush=True)
                continue
            if e.get("subtype") == "api_retry":
                doing = "閘道重試中"
            if time.monotonic() - shown >= 30:
                shown = time.monotonic()
                _progress(f"{doing}，累計輸出 {chars} 字、工具 {tools} 次")

    def wait(t):
        left = max(0.0, end - time.monotonic())
        try:
            p.wait(timeout=left if t is None else min(t, left))
            return True
        except subprocess.TimeoutExpired:
            return t is None

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    outcome = ca._wait_idle(lambda: p.poll() is not None or result or looped or time.monotonic() >= end, lambda: events, wait, ca.IDLE_TIMEOUT_S)
    if result:  # 回文到了：給它幾秒自己收尾，不退出就收掉，不等到閒置門檻
        wait(min(10, ca.IDLE_TIMEOUT_S))
    stopped = p.poll() is None
    _kill_tree(p)
    reader.join(timeout=5)
    if result and isinstance(result.get("result"), str):
        sys.stdout.write(result["result"])
        sys.stdout.flush()
    text = "".join(texts).strip()
    if text and (not result or text != str(result.get("result")).strip()):  # 有時審查寫在前一則，最後只說「前面已給」
        print(f"過程中寫過的文字（回程只收最後一則）：\n{text}", file=sys.stderr, flush=True)
    if stopped and result:
        _progress("回文已收到，行程沒有自己結束，已收掉")
        return int(bool(result.get("is_error")))
    if stopped and looped:
        _progress(f"同一個工具呼叫連做 {SAME_CALL_MAX} 次（{looped}），原地打轉，停止")
        return ca.EXIT_SILENT
    if stopped and outcome == "idle":
        _progress(f"超過 {ca.IDLE_TIMEOUT_S} 秒沒有任何事件，停止（已輸出 {chars} 字、工具 {tools} 次）")
        return ca.EXIT_SILENT
    if stopped:
        _progress("超過總上限，已停止")
        return 124
    if not events:
        _progress("沒有任何事件就結束：沒起跑，確認未送出")
        return 125
    _progress(f"結束，累計輸出 {chars} 字、工具 {tools} 次")
    return p.returncode or int(bool(result and result.get("is_error")))


def cmd_guard(argv: list[str]) -> int:
    """_guard --max-min M --exit-file F [--stream 1] -- <臂指令>：跑臂、超過總上限就停，結束時把結束碼寫進 F（輸出已全部寫完）。
    --stream 1：臂吐 stream-json（學校席），另看事件判死活。"""
    i = argv.index("--")
    opts = dict(zip(argv[1:i:2], argv[2:i:2]))
    env = dict(os.environ)
    if argv[i + 3:i + 4] != ["_arm"]:  # 內部通行旗標只給 _arm；cc-sh 等審查席拿到它就能繞過巢狀防護
        env.pop("SLE_INTERNAL_CALL", None)
    stream = "--stream" in opts
    pipe = {}
    if stream:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        pipe = dict(stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    try:
        p = subprocess.Popen(argv[i + 1:], stdin=subprocess.DEVNULL, env=env, **pipe, **_group_kw())  # 自成一個行程群組，超時才砍得到整棵樹
    except OSError as e:  # 臂根本沒起來：確認沒送出（EXIT_UNAVAILABLE），可補席
        print(f"[seats] 臂啟動失敗：{e}", file=sys.stderr, flush=True)
        Path(opts["--exit-file"]).write_text("125", encoding="utf-8")
        return 125
    if stream:
        rc = _follow(p, float(opts["--max-min"]) * 60)
    else:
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


def _has_reply(md: Path) -> bool:
    if not md.is_file():
        return False
    if md.stem != "cc-sh":
        return md.stat().st_size > 0
    # 舊 PowerShell 啟動器曾把警告送入正文，原始回程保留供核對。
    with md.open(encoding="utf-8-sig", errors="replace") as stream:
        # 舊警告可能跨行，無法區分後續正文時整份留待核對。
        for line in stream:
            line = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
            if line:
                return not re.match(r"(?:WARNING|警告)\s*[:：]", line, re.I)
        return False


def exited_cli(out: Path, status: dict, procs: dict) -> None:
    """有結束碼＝已派過且結束，一律不重派（.pending 已收掉、.md 可能是空的）：沒送出→failed；結束碼 0 且有回程→done；其餘→partial。"""
    for f in out.glob("*.exit"):
        s, rc = f.stem, _exit_rc(f)
        if rc is None or s in procs or status.get(s) == "failed":
            continue
        md = out / f"{s}.md"
        if rc in NOT_SENT_EXIT and not (md.is_file() and md.stat().st_size):
            status[s] = "failed"
        else:
            status[s] = "done" if rc == 0 and _has_reply(md) else "partial"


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
    cmd = [sys.executable, str(Path(__file__)), "_guard", "--max-min", str(ARM_MAX_MIN), "--exit-file", str(out / f"{seat}.exit"),
           *(["--stream", "1"] if seat == "cc-sh" else []), "--", *cmd]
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
    if rc in NOT_SENT_EXIT and not has_text:
        pending.unlink(missing_ok=True)
        (out / f"{seat}.failed").write_text(f"exit={rc}\n", encoding="utf-8")
        md.unlink(missing_ok=True)
        return "failed"
    if rc is None or (rc == -1 and not has_text):
        return "pending"
    pending.unlink(missing_ok=True)
    if rc == 0 and _has_reply(md):
        return "done"
    if not ex.exists():  # 守護程序沒留結束碼（-1）：補記，之後再續接也維持 partial，不被 .md 有內容升格成完成
        ex.write_text(str(rc), encoding="utf-8")
    return "partial"


def _last_progress(out: Path) -> str:
    try:
        lines = (out / "cc-sh.log").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return next((x for x in reversed(lines) if x.startswith("[cc-sh] ")), "")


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
        print(f"--read 只收存在的目錄，單一檔案請指到它的目錄並在題目寫出路徑：{bad}"); return 2
    check = getattr(a, "web_check", None)
    if check and (a.no_web or a.kind != "muse" or a.prompt or not a.out):
        print("單席收發驗證須用 --kind muse、獨立 --out、固定題目且允許網頁。"); return 2
    if not check and not a.prompt:
        print("一般派遣需要 --prompt。"); return 2
    prompt = W.CHECK_PROMPT if check else Path(a.prompt).read_text(encoding="utf-8")
    if not prompt.strip():
        print("題目是空的，請補上要審的對象及問題。"); return 2
    out = (Path(a.out) if a.out else Path(a.cwd) / ".rsx" / "run" / "seats" / f"{_now()}-{a.kind}-{os.getpid()}").resolve()
    council = Path(a.cwd) / ".rsx" / "run" / "council"
    for path in (Path(a.cwd), out, council, council / "web", council / "traces"):
        base = path.resolve()
        for root in (base, *base.parents):
            if (root / ".git").exists() and (root / "scripts/seats.py").is_file() and (root / ".claude-plugin/plugin.json").is_file() and (root / "RELEASE.md").is_file():
                print("工作或回程目錄位於 SLE 來源庫，請依其 AGENTS.md 指定規格庫 --cwd，來源庫只用 --read。")
                return 2
    if not (out / "run.json").is_file():
        protected = Path(a.cwd) / ".rsx" / "run" / "seats"
        if protected not in out.parents and (not a.out or any(out.is_relative_to(p) for p in [a.cwd, *a.read])):
            print("工作或讀取範圍內的新回程須位於 --cwd 的 .rsx/run/seats/ 下，舊任務請在原目錄續接。")
            return 2
    out.mkdir(parents=True, exist_ok=True)
    with file_lock(out / ".run.lock", RuntimeError) as acquired:
        if not acquired:
            print(f"{out} 正在派發或收件，請等原指令結束。"); return 2
        return _dispatch(a, out, prompt, end)


def _dispatch(a, out: Path, prompt: str, end: float) -> int:
    a.prompt_full = out / "prompt.md"
    a.out_dir = str(out)
    full = "審查範圍（請只讀這些目錄；這是任務範圍，不是沙箱）：\n" + "".join(f"- {r}\n" for r in a.read) + "\n" + prompt
    a.prompt_text = prompt  # 網頁席用：它看不到本機目錄
    ident = {"kind": a.kind, "host": a.host, "cwd": a.cwd, "read": a.read, "prompt": full}
    check = getattr(a, "web_check", None)
    if check:
        ident["web_check"] = check
    meta = out / "run.json"
    stale = any(f.name != ".run.lock" for f in out.iterdir())
    try:
        old = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else None
    except ValueError:
        old = {}  # run.json 損壞：當成不同任務，不續接
    a.resume = old is not None
    if (a.resume and (not isinstance(old, dict) or old.get("web_check") != check or any(old.get(k) != v for k, v in ident.items()))) or (not a.resume and stale):
        print(f"{out} 是另一個任務的回程目錄，請核對原指令與狀態。"); return 2

    try:
        import sle_policy
        pol = sle_policy.resolve(a.cwd)["policy"]
    except BaseException as e:  # noqa: BLE001 — 讀不到就無法尊重使用者停用的席位，所以停
        print(f"政策讀不到：{e}\n修好再派：python {HERE / 'sle_policy.py'} validate"); return 2
    if check:
        if not a.resume:
            meta.write_text(json.dumps(ident, ensure_ascii=False), encoding="utf-8")
        notes = []
        status = W.run_web(a, pol, out, end, notes)
        print(status, *notes, sep="\n")
        passed = W.check_reply(out, check, status)
        print("單席原件與附件識別碼相符，僅驗收收發。" if passed else "尚未核實收發，查原派遣，勿重送。")
        return 0 if passed else 1
    seats_cfg = (pol.get("council") or {}).get("seats") or {}
    disabled = {s for s, c in seats_cfg.items() if isinstance(c, dict) and c.get("enabled") is False}
    if a.only is not None:
        allowed = {"gemini" if s.strip() == "agy" else s.strip() for s in a.only.split(",")} | {"subagent"}
        if allowed.difference((*CLI_ARMS, "cc-sh", "subagent", *W.WEB_SEATS)):
            print("--only 僅接受 claude、codex、agy、gemini、cc-sh、gemini_web、chatgpt。"); return 2
        a.web_only = [s for s in W.WEB_SEATS if s in allowed]  # 沒點名網頁席：網頁照平常派
        disabled |= {s for s in (*CLI_ARMS, "cc-sh") if s not in allowed}

    notes, procs, status = [], {}, {}
    if a.resume:
        plan = old.get("route")
        if not isinstance(plan, dict) or not {"disabled", "remaining", "no_web", "difficulty", "include_untracked"} <= plan.keys():
            plan = None
            notes.append("舊派發缺少原選席限制，只收件，不新增席位。")
        original = set(plan["disabled"]) if plan else set()
        remaining = dict((plan or {}).get("remaining", {}))
        a.no_web = a.no_web or bool((plan or {}).get("no_web"))
        a.difficulty = (plan or {}).get("difficulty", a.difficulty)
    else:
        remaining = {s: probe().get("remaining") for s, probe in
                     (("codex", quota_codex), ("gemini", quota_agy)) if s in OTHERS[a.host] and s not in disabled}
        original = disabled.copy()
        plan = dict(disabled=sorted(disabled), remaining=remaining.copy(), no_web=a.no_web,
                    include_untracked=a.include_untracked, difficulty=a.difficulty)
        meta.write_text(json.dumps(dict(ident, route=plan), ensure_ascii=False), encoding="utf-8")
    if not a.resume or not a.prompt_full.exists():
        a.prompt_full.write_text(full, encoding="utf-8")
    elif a.prompt_full.read_text(encoding="utf-8") != full:
        print("原派發的 prompt.md 已變更，請先核對原件。"); return 2
    rank = {".md": 0, ".pending": 1, ".failed": 2}  # 續接：同席多個狀態檔時 failed > pending > 有內容的 md
    for f in sorted(out.iterdir(), key=lambda f: rank.get(f.suffix, -1)):
        if f.suffix in rank and f.stem in (*OTHERS[a.host], "cc-sh", "subagent"):
            status[f.stem] = {".md": "done", ".pending": "pending", ".failed": "failed"}[f.suffix]
            if f.suffix == ".md" and not _has_reply(f):
                status[f.stem] = "partial"
    procs.update(resume_cli(out, status))
    exited_cli(out, status, procs)
    for s, st in status.items():
        if st == "failed" and s in OTHERS[a.host]:
            remaining[s] = 0  # 續接時才知道撞了額度牆：照路由補席
    ccsh = None
    web_status: dict = {}
    web_thread = None
    if a.no_web and (pol.get("consent") or {}).get("web_transfer") == "allow":
        notes.append("網頁席：已用 --no-web 關閉。使用者已常設同意外送，只有他明說這次不要才該關，否則下次派席拿掉這個旗標。")
    if not a.no_web and (not a.resume or (out / "web-state.json").is_file() or any(f.stem in W.WEB_SEATS for f in out.iterdir())):
        def web():
            try:
                web_status.update(W.run_web(a, pol, out, end, notes))
            except Exception as exc:
                (out / "web.error").write_text(str(exc), encoding="utf-8")
                notes.append("網頁席例外，查 web.error 與原派發，勿重送。")
        web_thread = threading.Thread(target=web, daemon=True)
        web_thread.start()
    while True:
        want = route(a.host, remaining, original, True) if plan else []
        if "cc-sh" in want and "cc-sh" not in status and "cc-sh" not in procs:
            if ccsh is None:
                ccsh = "cc-sh" not in disabled and ccsh_ready()
                if not ccsh and "cc-sh" not in disabled:
                    (out / "cc-sh.failed").write_text("找不到 cc-sh", encoding="utf-8")
                    status["cc-sh"] = "failed"
            if not ccsh:
                want.remove("cc-sh")
                notes.append("cc-sh 未啟用或不可用，僅宿主子代理。")
        retry = False
        for s in want:
            if time.monotonic() >= end:  # 期限過了不再補派：補席要等下一次續接
                break
            if s != "subagent" and s not in status and s not in procs:
                if s in disabled:
                    notes.append(f"{s}：本次已限制，不派。")
                    continue
                p = _launch(s, a, out)
                if p is None:
                    status[s] = "failed"
                    if s in OTHERS[a.host]:
                        remaining[s] = 0
                        retry = True
                else:
                    procs[s] = p
        if retry:
            continue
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
                if not getattr(p, "detached", True):
                    notes.append(f"{s}：宿主可能在指令結束時清除子行程，請核對原派發。")
                continue
            status[s] = _settle(s, rc, out)
            if status[s] == "failed" and s in OTHERS[a.host]:
                remaining[s] = 0

    if web_thread:
        web_thread.join()  # 持鎖到有界的網頁操作結束，避免續接搶先收件
    q_line = "、".join(f"{k} {('未知' if v is None else f'{round(v * 100)}%')}" for k, v in (plan or {}).get("remaining", {}).items())
    if q_line and not a.resume:
        print(f"額度：{q_line}（主持者 {a.host}）")
    print(f"回程目錄：{out}")
    label = {"done": "已收件", "pending": "還沒收回，用同一個 --out 再跑一次續收，勿重派", "failed": "沒有審查結果（原因見 .failed）", "error": "工具錯誤（不換家，見 .error）",
             "running": "還在跑：稍後用同一個 --out 再跑一次收件，勿重派",
             "partial": "回覆待核對，勿重派"}
    status.update(web_status)
    for s, st in status.items():
        md = out / f"{s}.md"
        print(f"- {s}：{label[st]}" + (f" → {md.name}" if st in ("done", "partial") and md.is_file() and md.stat().st_size > 0 else ""))
        if s == "cc-sh" and st in ("running", "partial") and (last := _last_progress(out)):
            print(f"  最後進度：{last}")
    if "subagent" in want and "subagent" not in status:
        ticket = out / "subagent.requested"
        if ticket.exists():
            print("- 宿主子代理：已請主持者派發，先核對進度，勿重派。")
        else:
            ticket.touch()
            print(f"- 宿主子代理：輪到你派。prompt：{a.prompt_full}；回程寫到 {out / 'subagent.md'}")
    if any(s != "subagent" and s not in status and s not in disabled for s in want):
        print("期限內未及派完，請用原 --out 續接。")
    for n in dict.fromkeys(notes):
        print(f"  註：{n}")
    return 0


def cmd_arm(a) -> int:
    """單臂子行程：council_arms 的狀態是模組全域，所以一臂一行程。"""
    os.environ.pop("SLE_INTERNAL_CALL", None)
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


def _school_cases(extra: int) -> list[tuple]:
    """(名稱, 假臂的程式, 總上限分鐘, 判定)。extra＝電腦很忙時整組時限一起放寬的秒數。"""
    start = "ev(type='system', subtype='init')\n"
    think = "ev(type='stream_event', event={'type': 'content_block_delta', 'delta': {'thinking': 'x'}})\n"
    call = "ev(type='assistant', message={'content': [{'type': 'tool_use', 'name': 'Grep', 'input': {'pattern': %s}}]})\n"
    say = "ev(type='stream_event', event={'type': 'content_block_delta', 'delta': {'text': '%s'}})\n"
    slow_loop = "for i in range(%d):\n    time.sleep(0.5); "
    return [
        ("學校席：起跑後沒有事件→閒置中止（7），已送出記半截",
         start + think + f"time.sleep({7 + extra})\nev(type='result', result='門檻沒照設定')", 0.2,
         lambda r: r.rc == 7 and r.st == "partial" and "沒有任何事件，停止" in r.log),
        ("學校席：總時間超過閒置門檻但一直有事件→不停，回文只留最後答案、log 看得到進度",
         start + slow_loop % (10 + 2 * extra) + think + "ev(type='result', result='審查回文')", 0.2 + extra / 60,
         lambda r: r.rc == 0 and r.st == "done" and r.md == "審查回文" and "累計輸出" in r.log),
        ("學校席：一直有事件但同一個呼叫重複→原地打轉中止（7），看得到原因",
         start + "for i in range(40):\n    time.sleep(0.3); " + call % "'x'", 0.2,
         lambda r: r.rc == 7 and r.st == "partial" and "原地打轉" in r.progress),
        ("學校席：不同的呼叫、偶爾重複→不停",
         start + "for i in range(8):\n    " + call % "str(i // 2)" + "ev(type='result', result='審查回文')", 0.2,
         lambda r: r.rc == 0 and r.st == "done"),
        ("學校席：看不懂的事件不影響後面收件",
         start + "ev(type='stream_event', event='odd')\nev(type='assistant', message=None)\n" + think + "ev(type='result', result='審查回文')", 0.2,
         lambda r: r.rc == 0 and r.st == "done" and r.md == "審查回文" and "odd" in r.log),
        ("學校席：回文到了但行程不退出→收掉並算完成",
         start + "ev(type='result', result='審查回文')\ntime.sleep(30)", 0.2,
         lambda r: r.rc == 0 and r.st == "done" and r.md == "審查回文" and r.gone),
        ("學校席：沒有最終回文→不算完成，寫到一半的留在 log",
         start + think.replace("thinking", "text").replace("'x'", "'半截意見'"), 0.2,
         lambda r: r.st == "partial" and r.md == "" and "半截意見" in r.log),
        ("學校席：審查寫在前一則→log 找得到",
         start + say % "真正的審查" + say % "前面已給" + "ev(type='result', result='前面已給')", 0.2,
         lambda r: r.rc == 0 and r.md == "前面已給" and "真正的審查" in r.log),
        ("學校席：啟動器沒起跑（結束碼 0、零事件）→確認沒送出，不叫人等或核對",
         "print('warning: not started', file=sys.stderr)", 0.2,
         lambda r: r.rc == 125 and r.st == "failed" and r.failed),
        ("學校席：回報錯誤→不當完成",
         start + "ev(type='result', result='API Error', is_error=True)", 0.2,
         lambda r: r.rc == 1 and r.st == "partial" and r.md == "API Error"),
        ("學校席：一直有事件也受總上限（124）",
         start + slow_loop % (12 + 2 * extra) + think + "ev(type='result', result='上限沒照設定')", 0.05,
         lambda r: r.rc == 124 and r.st == "partial" and r.progress.endswith("超過總上限，已停止")),
    ]


def _school_run(body: str, max_min: float, extra: int):
    """假 cc-sh 走真的 _guard 與 _settle。回傳判定要看的東西，外加假臂真的跑起來前等了幾秒。"""
    import tempfile
    from types import SimpleNamespace
    with tempfile.TemporaryDirectory() as d:
        o = Path(d)
        head = f"import json,os,time,sys\nopen({str(o / 'born')!r}, 'w').write(str(time.time()))\nopen({str(o / 'pid')!r}, 'w').write(str(os.getpid()))\ndef ev(**k): print(json.dumps(k), flush=True)\n"
        (o / "cc-sh.pending").write_text("x")
        asked = time.time()
        with (o / "cc-sh.md").open("wb") as md, (o / "cc-sh.log").open("wb") as log:
            rc = subprocess.run([sys.executable, __file__, "_guard", "--max-min", str(max_min + extra / 60), "--exit-file", str(o / "cc-sh.exit"),
                                 "--stream", "1", "--", sys.executable, "-c", head + body], stdin=subprocess.DEVNULL, stdout=md, stderr=log,
                                env={**os.environ, "SLE_INTERNAL_CALL": "1", "SLE_IDLE_TIMEOUT_S": str(3 + extra)}).returncode
        wait = float((o / "born").read_text()) - asked if (o / "born").exists() else 99
        st = _settle("cc-sh", rc, o)
        pid = int((o / "pid").read_text()) if (o / "pid").exists() else 0
        limit = time.monotonic() + 5
        while pid and _alive(pid) and time.monotonic() < limit:
            time.sleep(0.1)
        gone = bool(pid) and not _alive(pid)
        if pid and not gone:  # 沒收掉的假臂佔著 log，不清掉的話暫存目錄刪不了、看不到是哪條紅
            os.kill(pid, signal.SIGTERM)
            time.sleep(1)
        text = lambda f: (o / f).read_text(encoding="utf-8", errors="replace") if (o / f).exists() else ""  # noqa: E731
        return SimpleNamespace(rc=rc, st=st, md=text("cc-sh.md"), log=text("cc-sh.log"), progress=_last_progress(o),
                               failed=(o / "cc-sh.failed").exists(), wait=wait, gone=gone)


def _school_self_check(t) -> None:
    """學校席看事件判死活。各情境互不相干、大半時間在等假臂，所以同時跑。"""
    from concurrent.futures import ThreadPoolExecutor

    def run(extra: int, only=None) -> dict:
        cases = [c for c in _school_cases(extra) if only is None or c[0] in only]
        with ThreadPoolExecutor(max_workers=6) as pool:
            got = list(pool.map(lambda c: _school_run(c[1], c[2], extra), cases))
        return {c[0]: (bool(c[3](r)), r.wait) for c, r in zip(cases, got)}

    first = run(0)
    # 時限連 Python 啟動也算在內，電腦很忙時會誤判。自己啟動不慢的就是真的壞掉，不重跑
    slow = {name for name, (good, wait) in first.items() if not good and wait > 1}
    again: dict = {}
    if slow:
        print(f"學校席：{'、'.join(sorted(slow))}沒過，但 Python 啟動要等很久，時限多給 8 秒重跑")
        again = run(8, slow)
    for name, (good, _) in first.items():
        t(name, again[name][0] if name in slow else good)


_PARTS = ("core", "school", "web")


def _parts_verdict_self_check(t) -> None:
    """分段結果只認最後一個非空白行：中途印過通過字樣、之後才離開的段不算過。"""
    import contextlib
    import io
    real = subprocess.run
    try:
        for tail, want in (("", 0), ("中途離開\n", 1)):
            subprocess.run = lambda argv, **k: subprocess.CompletedProcess(argv, 0, f"seats self-check {argv[-1]}: PASS\n{tail}\n".encode("utf-8"), b"")
            with contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):
                got = self_check()
            t(f"分段自檢只認最後一行（{'有' if tail else '沒有'}多餘輸出）", got == want)
    finally:
        subprocess.run = real


def self_check(part: str | None = None) -> int:
    """不帶段名：三段各開一個行程同時跑（多數時間在等子行程，彼此不共用狀態），任一段紅就紅。"""
    if part is None:
        from concurrent.futures import ThreadPoolExecutor
        run = lambda p: subprocess.run([sys.executable, __file__, "--self-check", p], stdin=subprocess.DEVNULL,  # noqa: E731
                                       capture_output=True, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        sys.stdout.reconfigure(errors="replace")
        ok = True
        with ThreadPoolExecutor(max_workers=len(_PARTS)) as pool:
            for name, cp in zip(_PARTS, pool.map(run, _PARTS)):
                out = cp.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
                print(out + cp.stderr.decode("utf-8", "replace"), end="")
                # 結束碼與最後一行都要是通過：中途用 0 離開的段不能算過
                ok &= cp.returncode == 0 and out.strip().splitlines()[-1:] == [f"seats self-check {name}: PASS"]
        print("seats self-check:", "PASS" if ok else "FAIL")
        return 0 if ok else 1
    if part not in _PARTS:
        print(f"不認得的自檢段：{part}（{'／'.join(_PARTS)}）")
        return 2
    import sle_policy
    sle_policy.assert_isolated()
    ok = True

    def t(name, cond):
        nonlocal ok
        ok &= bool(cond)
        print(("PASS " if cond else "FAIL ") + name)

    {"core": _core_self_check, "school": _school_self_check, "web": W.self_check_cases}[part](t)
    if part == "core":
        _parts_verdict_self_check(t)
    print(f"seats self-check {part}:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def _core_self_check(t) -> None:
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
        for body, expected in (("WARNING: blocked\n", "partial"), ("  \n", "partial"), ("WARNING: blocked\n答", "partial"), ("\x1b[33mWARNING：blocked\n continued", "partial"), ("答", "done"), ("", "partial")):
            (o / "cc-sh.md").write_text(body, encoding="utf-8")
            (o / "cc-sh.exit").write_text("0")
            t("學校席首收 " + repr(body), _settle("cc-sh", 0, o) == expected)
            resumed = {}
            exited_cli(o, resumed, {})
            t("學校席續接 " + repr(body), resumed["cc-sh"] == expected)
        (o / "codex.pending").write_text("x"); t("無回程又沒 exit→待核對", _settle("codex", None, o) == "pending")
        (o / "codex.md").write_text("答"); t("有回程→完成", _settle("codex", 0, o) == "done" and not (o / "codex.pending").exists())
        (o / "gemini.pending").write_text("x"); (o / "gemini.md").write_text("")
        t("額度牆無回程→確認沒送出", _settle("gemini", 6, o) == "failed" and (o / "gemini.failed").exists())
        (o / "claude.pending").write_text("x"); (o / "claude.md").write_text("部分")
        t("臂自報暫停（8）但有輸出→半截，不改派", _settle("claude", 8, o) == "partial")
        (o / "x.pending").write_text("x"); (o / "x.md").write_text("")
        t("臂已結束（8）但沒輸出→半截（已送出不補席）", _settle("x", 8, o) == "partial" and (o / "x.exit").read_text() == "8")
        (o / "y.pending").write_text("x"); (o / "y.md").write_text("用法錯")
        t("非派發證據的結束碼不刪原文", _settle("y", 2, o) == "partial" and (o / "y.md").exists())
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
                   "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                   "print(g.pid, flush=True); time.sleep(20)")
            for slow in (1, 4):  # 電腦很忙時 Python 要好幾秒才起得來，孫行程還沒生就到上限；放寬再試一次
                cp = subprocess.run([sys.executable, __file__, "_guard", "--max-min", str(0.05 * slow), "--exit-file", str(gx3), "--",
                                     sys.executable, "-c", kid], capture_output=True, text=True, encoding="utf-8")
                gpid = int((cp.stdout.split() or ["0"])[0])
                if gpid:
                    break
            gone = time.monotonic() + 2  # Linux 上孫行程停了還要等系統收走，才查不到
            while gpid and _alive(gpid) and time.monotonic() < gone:
                time.sleep(0.1)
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
            t("守護程序：臂起不來→結束碼 125（確認沒送出，可補席）", cp.returncode == 125 and _exit_rc(gx4) == 125 and _settle("zz", 125, o) == "failed")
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
    ps = (HERE / "seats_ccsh.ps1").read_text(encoding="utf-8")
    t("學校席要逐段事件", all(x in ps for x in ("stream-json", "--verbose", "--include-partial-messages")))
    import council_arms as _ca
    t("claude 臂也要逐段事件", "--include-partial-messages" in _ca._claude_argv("claude"))
    env_nested = {**os.environ, NESTED: "1"}
    cp = subprocess.run([sys.executable, __file__, "quota"], env=env_nested, capture_output=True, text=True, encoding="utf-8")
    t("巢狀呼叫被拒", cp.returncode == 2 and "巢狀" in cp.stdout)
    cp = subprocess.run([sys.executable, __file__, "--live-arm"], env=env_nested, capture_output=True, text=True, encoding="utf-8")
    t("巢狀時實叫臂（--live-arm）也被拒", cp.returncode == 2 and "巢狀" in cp.stdout)
    import tempfile as _tf
    with _tf.TemporaryDirectory() as d:
        pf = Path(d) / "p.md"; pf.write_text("x", encoding="utf-8")
        ns = argparse.Namespace(kind="review", prompt=str(pf), cwd=d, read=[], host="claude", difficulty="easy",
                                deadline=1, only=None, no_web=True, out=str(Path(d) / "o"), include_untracked=False, exclude_untracked=False)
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
        from unittest.mock import patch
        src = Path(d, "source")
        for marker in (".git", "scripts/seats.py", ".claude-plugin/plugin.json", "RELEASE.md"):
            (src / marker).parent.mkdir(exist_ok=True, parents=True)
            (src / marker).touch()
        for cwd, output in ((src, None), (d, str(src / ".rsx/out"))):
            guarded = argparse.Namespace(**{**vars(ns), "cwd": str(cwd), "out": output})
            with contextlib.redirect_stdout(buf):
                t_rc = cmd_run(guarded)
            t("來源庫錯置在建立回程前拒絕", t_rc == 2 and not (src / ".rsx").exists())
        repo = Path(d, "project")
        (repo / ".git").mkdir(parents=True)
        unsafe = repo / "old"
        request = argparse.Namespace(**{**vars(ns), "cwd": str(repo), "out": str(unsafe)})
        with contextlib.redirect_stdout(buf), patch(__name__ + "._dispatch", return_value=0) as dispatch:
            t("庫內新回程拒絕一般路徑", cmd_run(request) == 2 and not unsafe.exists())
            unsafe.mkdir()
            (unsafe / "run.json").write_text("{}")
            t("舊回程仍交原身分核對", cmd_run(request) == 0 and dispatch.called)
            request.out = str(repo / ".rsx/run/seats/new")
            t("庫內受保護回程可用", cmd_run(request) == 0 and dispatch.call_count == 2)
        receipts = Path(d) / ".rsx/run/seats"
        def check_run(name, *opts):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = main(["run", "--kind", "review", "--host", "claude", "--cwd", d, "--prompt", str(pf),
                           "--out", str(receipts / name), *opts])
            return rc, buf.getvalue()

        def fail(seat, args, out):
            (out / f"{seat}.failed").touch()

        with patch("sle_policy.resolve", return_value={"policy": {}}), patch.object(W, "run_web") as web, \
             patch(__name__ + ".quota_codex", return_value={"remaining": None}) as codex, \
             patch(__name__ + ".quota_agy", return_value={"remaining": 0}) as agy, \
             patch(__name__ + ".ccsh_ready", return_value=True), patch(__name__ + "._launch", side_effect=fail) as launch:
            rc, msg = check_run("failed", "--no-web")
            t("唯一 CLI 起不來立刻補學校席，保留原額度", rc == 0 and "codex 未知" in msg
              and [c.args[0] for c in launch.call_args_list] == ["codex", "cc-sh"])
            agy.return_value = {"remaining": .5}
            launch.reset_mock()
            check_run("both", "--no-web")
            t("雙啟動失敗只補一次", [c.args[0] for c in launch.call_args_list] == ["codex", "gemini", "cc-sh"])
            launch.reset_mock()
            check_run("restricted", "--only", "codex", "--no-web")
            folder = receipts / "restricted"
            (folder / "subagent.md").write_text("ok")
            codex.reset_mock(); agy.reset_mock()
            rc, msg = check_run("restricted")
            t("漏帶限制續接不重派、不重查、不外送", rc == 0 and "輪到你派" not in msg and not web.called
              and not codex.called and not agy.called and launch.call_count == 1)
            with file_lock(folder / ".run.lock", RuntimeError):
                t("同目錄競跑拒絕第二個派遣", check_run("restricted")[0] == 2)
            check_run("failed")
            t("學校席失敗不重派", launch.call_count == 1)
            old = folder / "run.json"
            old.write_text(json.dumps({k:v for k,v in json.loads(old.read_text(encoding="utf-8")).items() if k != "route"}))
            t("舊目錄只收件", "只收件" in check_run("restricted")[1] and launch.call_count == 1 and not web.called)
            (receipts / "stale").mkdir(); (receipts / "stale/codex.exit").write_text("0")
            t("遺留結束碼拒絕接錯", check_run("stale")[0] == 2)
            (folder / "gemini.md").write_text("partial")
            st = _settle("gemini", 3, folder)
            t("傳輸斷線不能當未送出", st == "partial" and (folder / "gemini.md").exists())
    import council_arms as ca
    with patch.object(ca, "_run_one", side_effect=ca._NotStarted("no executable")):
        _, rc, _ = ca._run_rung("claude", "q", Path.cwd(), "", "", {"n": 0})
        t("底層執行檔缺失可補位", rc == 125)
    t("斷線耗時不是額度牆", not ca._is_rate_limited("connection dropped after 4290 ms")
      and not ca._is_rate_limited("after 429 ms") and ca._is_rate_limited("HTTP 429"))
    result = ca._ArmResult()
    result.in_flight = True
    t("已派後斷線或靜默不換級", not any(ca._should_advance_rung(rc, result) for rc in (3, 5, 7, 8)))
    t("額度牆無回覆可換級", ca._should_advance_rung(6, result))
    result.verdict_text = "partial"
    t("已有部分回答不再傳送", not ca._should_advance_rung(6, result))
    with tempfile.TemporaryDirectory() as td:
        def agy_ends(status: str) -> bool:  # 假 agy：寫了半截文字，最後回這個終止狀態
            lines = [{"event": "step_update", "step_update": {"state": "ACTIVE", "text": "半截報告"}}, {"event": "result", "result": {"status": status, "response": "半截報告"}}]
            code = "import json;[print(json.dumps(x), flush=True) for x in " + repr(lines) + "]"
            r = ca._ArmResult()
            with patch.object(ca, "_resolve_trusted_binary", return_value=sys.executable), patch.object(ca, "_gemini_argv", return_value=[sys.executable, "-c", code]):
                ca._run_gemini_workspace("q", Path(td), Path(td), r)
            return r.turn_failed
        t("AGY 四種失敗狀態都不能當成審完", all(agy_ends(x) for x in ("ERROR", "CANCELED", "INTERRUPTED", "INVALID")) and not agy_ends("SUCCESS"))
    with patch.dict(os.environ, {"SLE_INTERNAL_CALL":"1"}), patch.object(ca, "run_arm", return_value=0), patch.object(ca, "tier_for_difficulty"):
        ns.arm, ns.prompt = "codex", __file__
        cmd_arm(ns)
        t("內部旗標不傳給模型", "SLE_INTERNAL_CALL" not in os.environ)
    fake = HERE / "seats_ccsh.ps1"
    t("cc-sh 啟動腳本存在", fake.is_file() and "Remove-Item" in fake.read_text(encoding="utf-8"))


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--self-check"]:
        import sle_policy
        with sle_policy.isolated_global():
            return self_check(*argv[1:2])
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
        p.add_argument("--prompt", required=name != "run")
        p.add_argument("--cwd", default=".")
        p.add_argument("--read", action="append", default=[])
        p.add_argument("--host", choices=("claude", "codex", "agy"))
        p.add_argument("--difficulty", choices=("easy", "normal", "hard"), default="normal")
        p.add_argument("--deadline", type=int, default=40)
        if name == "run":
            p.add_argument("--web-check", choices=W.WEB_SEATS, help="隔離驗收，只送合成隨機碼附件至指定網頁席")
            p.add_argument("--web-current", action="append", choices=W.WEB_SEATS, default=[], help="這幾家先用網頁目前的模式，這次不看偏好")
            p.add_argument("--only"); p.add_argument("--no-web", action="store_true"); p.add_argument("--out")
            p.add_argument("--include-untracked", action="store_true"); p.add_argument("--exclude-untracked", action="store_true")
        if name == "_arm":
            p.add_argument("--arm", choices=CLI_ARMS, required=True)
    a = ap.parse_args(argv)
    return {"quota": cmd_quota, "run": cmd_run, "_arm": cmd_arm}[a.cmd](a)


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    sys.exit(main())
