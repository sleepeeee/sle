#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""council.py — sle 雙臂對抗審查（harden v2）。

兩個原則同時補：**觀察**（codex --json streaming + live tee + 60s 報告卡 + structured
trace）+ **韌性**（Popen 並行 reader thread 防死鎖 + 60s 0 event 早夭 + rate-limit
自動 retry 一次 + gemini prompt 長度預檢防 ARG_MAX + size cap 防 trace 撐爆）。

## CLI 調用
- codex：`codex exec --json --skip-git-repo-check -` 吃 stdin。Popen + 兩條 daemon thread
  各讀 stdout/stderr 並行 drain（**stderr 不可不讀**：E-2 實證會死鎖 ≥ 2 分鐘+；
  `proc.wait()` 後 SHALL `thread.join()` 防 race condition 切斷尾巴 events）。
  verdict text = join 所有 `item.completed` 含 `item.text` 的 events（不挑 item.type、
  forward-compat reasoning / thinking 等）。token usage 從 `turn.completed.usage` 取。
- gemini：`agy -p <prompt> --print-timeout` via pywinpty ConPTY。chunks 即時 tee 到
  live log。`pty.exitstatus` / `pty.wait()` 拿真實 rc。**prompt 超 16000 字元預檢**：
  Windows CreateProcess UTF-16 wchar_t 32767 上限 + subprocess escape 1.5-2x 膨脹、
  留 buffer 後 16k 字元為穩定門檻；超過直接 raise _ArmUnavailable、不嘗試 spawn。

## Exit codes
- 0  = ok（verdict ≥ 50 字）
- 3  = CLI/runtime 不可用（codex/agy missing、pywinpty 缺、prompt 過長、spawn fail、
       transport fail = rc != 0 且 stdout 空）
- 4  = timeout
- 5  = weak verdict（rc 0 但 verdict < MIN_VERDICT_CHARS）
- 6  = rate-limit（retry 一次仍 match `rate.?limit|429|quota.?exceed`）
- 7  = silent-arm（60s 0 event/chunk、提早 fail、不浪費 20 min timeout）

## env vars（README 有小表）
- SLE_EARLY_FAIL_S=60        60s 早夭門檻；設 0 關閉
- SLE_RATE_LIMIT_RETRY_S=30  rate-limit 偵測到 sleep 多久 retry；設 0 關 retry
- SLE_COUNCIL_TRACE=1        structured trace 開關；設 0 為隱私逃生口（trace 可能含 prompt 回顯）
- SLE_GEMINI_PROMPT_LIMIT=16000  gemini prompt 字元數預檢；設 0 關預檢

## 用法
    python council.py --arm codex  --prompt-file PROMPT.md [--cwd DIR] [--timeout 1200]
    python council.py --arm gemini --prompt-file PROMPT.md [--cwd DIR]
    python council.py --self-check

主代理在 commands/{review,drift-hunt}.md 內派發；雙臂並行用 background Bash + TaskOutput
block=true 收尾（ADR-01）；mid-run 用 TaskOutput block=false 看 .rsx/run/council/live.<arm>.log。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

# ---- Constants ----
MIN_VERDICT_CHARS = 50
TRACE_CAP_BYTES = 1024 * 1024

EXIT_OK = 0
EXIT_UNAVAILABLE = 3
EXIT_TIMEOUT = 4
EXIT_WEAK = 5
EXIT_RATE_LIMIT = 6
EXIT_SILENT = 7

# ---- env config ----
def _safe_env_int(key: str, default: int) -> int:
    """env 空字串 / 非整數 → 回 default（ship review gemini M-2 防 ValueError crash）。"""
    val = os.environ.get(key, "").strip()
    if not val:
        return default
    try:
        return int(val)
    except ValueError:
        return default


EARLY_FAIL_S = _safe_env_int("SLE_EARLY_FAIL_S", 60)
RATE_LIMIT_RETRY_S = _safe_env_int("SLE_RATE_LIMIT_RETRY_S", 30)
COUNCIL_TRACE = os.environ.get("SLE_COUNCIL_TRACE", "1") != "0"
GEMINI_PROMPT_LIMIT = _safe_env_int("SLE_GEMINI_PROMPT_LIMIT", 16000)
# switch-review-to-file-path-mode：file-path mode 後 prompt 該 ≤ 8000、兩臂共用機械 gate
SLE_PROMPT_LIMIT_DEFAULT = _safe_env_int("SLE_PROMPT_LIMIT", 8000)
# 跨 root 場景：user 用 env 加額外 workspace dir（agy --add-dir 多次）
SLE_GEMINI_EXTRA_DIRS = [d.strip() for d in os.environ.get("SLE_GEMINI_EXTRA_DIRS", "").split(os.pathsep) if d.strip()]

_RATE_LIMIT_RE = re.compile(r"rate.?limit|429|quota.?exceed", re.I)

# ---- ANSI / terminal sequence strip ----
_ANSI_CSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
_ANSI_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_OSC_BARE = re.compile(r"\x1b?\]0;[^\x07\n]*\x07?")


def _strip_terminal(raw: str) -> str:
    s = _ANSI_OSC.sub("", raw)
    s = _ANSI_CSI.sub("", s)
    s = _OSC_BARE.sub("", s)
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def _truncate_cap(s: str, cap: int = TRACE_CAP_BYTES) -> str:
    """Cap to `cap` bytes; SHALL break at last newline boundary (防 JSONL 行截斷壞 parser、
    gemini m-2 修法）。"""
    if not s:
        return s
    b = s.encode("utf-8", errors="replace")
    if len(b) <= cap:
        return s
    head = b[:cap]
    nl = head.rfind(b"\n")
    if nl > 0:
        head = head[:nl]
    truncated = len(b) - len(head)
    return head.decode("utf-8", errors="replace") + f"\n... [truncated {truncated} bytes]"


# ---- Exceptions ----
class _ArmUnavailable(Exception):
    """CLI / runtime / 預檢 fail → 主代理依降級鏈處理（drift-hunt 序列 / review 補 Explore）"""


class _ArmTimeout(Exception):
    """逾時。"""


class _ArmResult:
    """Mutable bag passed to _run_* fillers, consumed by run_arm."""

    def __init__(self) -> None:
        self.verdict_text = ""
        self.raw_stdout = ""
        self.raw_stderr = ""
        self.exit = -1
        self.elapsed_s = 0.0
        self.token_usage: dict | None = None
        self.retry_count = 0
        self.report60s_chars: int | None = None
        self.early_failed = False
        self.unknown_event_lines = 0


def _setup_live_log(cwd: Path, arm: str, suffix: str = ""):
    """Open live log file (truncate per run、不 append)。

    v0.7.0：path 改 `.rsx/run/council/`（functional-state-no-git；ADR-08 supersede ADR-07）。
    mkdir(parents=True) 自舉、init 不預建 ignored 空目錄。
    """
    d = cwd / ".rsx" / "run" / "council"
    d.mkdir(parents=True, exist_ok=True)
    name = f"live.{arm}{suffix}.log"
    return (d / name).open("w", encoding="utf-8", errors="replace")


# ---- codex 臂（--json mode）----
def _run_codex_json(prompt: str, cwd: Path, timeout: int, result: _ArmResult) -> None:
    """Run `codex exec --json` + Popen 並行 reader、parse JSONL events、fill result。

    See ADR-02 for design rationale.
    """
    exe = shutil.which("codex")
    if exe is None:
        raise _ArmUnavailable("codex CLI 不在 PATH")

    # v0.7.0：commands 統一輪詢 `.rsx/run/council/live.<arm>.log`、所以 codex stdout
    # 寫 `.rsx/run/council/live.codex.log`；stderr 單獨 `.rsx/run/council/live.codex.err.log`。
    # 兩臂 mid-run 觀察介面統一（gemini 也是 `live.gemini.log`）。
    live_out = _setup_live_log(cwd, "codex")
    live_err = _setup_live_log(cwd, "codex", ".err")

    try:
        proc = subprocess.Popen(
            [exe, "exec", "--json", "--skip-git-repo-check", "-"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", cwd=str(cwd),
        )
    except Exception as exc:  # noqa: BLE001 — spawn fail
        live_out.close(); live_err.close()
        raise _ArmUnavailable(f"codex Popen 失敗（{exc}）") from exc

    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    verdict_texts: list[str] = []
    # nonlocal-capture via list-of-1 for token_usage / unknown_lines
    state = {"token_usage": None, "unknown_lines": 0}

    def _stdout_reader() -> None:
        for line in proc.stdout:  # iterates until EOF
            stdout_lines.append(line)
            try:
                live_out.write(line); live_out.flush()
            except Exception:  # noqa: BLE001
                pass
            stripped = line.strip()
            if not stripped:
                continue
            try:
                evt = json.loads(stripped)
            except json.JSONDecodeError:
                state["unknown_lines"] += 1
                continue
            t = evt.get("type")
            if t == "item.completed":
                item = evt.get("item") or {}
                # gemini C-2 修法：不挑 item.type、所有含 text 的都收（forward-compat
                # reasoning / thinking 等未來 type）
                if isinstance(item, dict) and "text" in item and isinstance(item["text"], str):
                    verdict_texts.append(item["text"])
            elif t == "turn.completed":
                usage = evt.get("usage")
                if isinstance(usage, dict):
                    state["token_usage"] = usage

    def _stderr_reader() -> None:
        for line in proc.stderr:
            stderr_lines.append(line)
            try:
                live_err.write(line); live_err.flush()
            except Exception:  # noqa: BLE001
                pass

    # codex impl-review C-1 修法：reader threads SHALL 啟動於 stdin.write 之前。
    # 否則若 codex/hook 在讀 stdin 前就先寫 stderr 大量訊息（HOOKS、debug log、版本檢查），
    # stderr pipe 塞滿 → 子程序卡寫 stderr → 父程序卡寫 stdin → 死鎖窗口出現於 reader 啟動前
    # （E-2 雖驗了「stderr 灌滿後 stdout readline 不卡」、但沒驗「stdin 寫前就壅塞」這條路徑）。
    t_out = threading.Thread(target=_stdout_reader, daemon=True)
    t_err = threading.Thread(target=_stderr_reader, daemon=True)
    t_out.start()
    t_err.start()

    # 啟動 reader 後才寫 stdin（保證 stderr 有持續 drain）
    try:
        proc.stdin.write(prompt)
        proc.stdin.close()
    except (BrokenPipeError, OSError) as exc:
        proc.kill()
        t_out.join(timeout=2); t_err.join(timeout=2)
        live_out.close(); live_err.close()
        raise _ArmUnavailable(f"codex stdin write 失敗（{exc}）") from exc

    # 60s timer
    timer: threading.Timer | None = None
    if EARLY_FAIL_S > 0:
        def _report60s() -> None:
            chars = sum(len(s) for s in verdict_texts)
            event_count = len(stdout_lines)
            tail_head = (stdout_lines[-1][:200] if stdout_lines else "")
            result.report60s_chars = chars
            print(
                f"[REPORT60s: codex] chars={chars} events={event_count} (early-fail-if-0={EARLY_FAIL_S}s)",
                file=sys.stderr,
            )
            # codex impl-review M-2 修法：寫 structured log rec（非僅 print stderr 揮發），
            # 給後驗排查、雙臂衝突攤牌時有中段觀察證據。
            _log(cwd, {
                "ts": datetime.now(timezone.utc).isoformat(), "arm": "codex",
                "status": "report60s", "chars": chars, "events": event_count,
                "tail_head": tail_head,
            })
            if event_count == 0:
                result.early_failed = True
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        timer = threading.Timer(EARLY_FAIL_S, _report60s)
        timer.start()

    try:
        rc = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        if timer:
            timer.cancel()
        # join reader threads to drain remaining buffer
        t_out.join(timeout=5)
        t_err.join(timeout=5)
        live_out.close(); live_err.close()
        raise _ArmTimeout

    if timer:
        timer.cancel()

    # gemini M-1 修法：proc.wait() 後 SHALL thread.join() 等兩條 reader 收 EOF 完成、
    # 才能讀 stdout_lines/stderr_lines/verdict_texts（防 race condition 切斷尾巴 events）
    t_out.join(timeout=5)
    t_err.join(timeout=5)

    live_out.close()
    live_err.close()

    result.exit = rc
    result.raw_stdout = "".join(stdout_lines)
    result.raw_stderr = "".join(stderr_lines)
    result.verdict_text = "".join(verdict_texts)
    result.token_usage = state["token_usage"]
    result.unknown_event_lines = state["unknown_lines"]


# ---- gemini 臂（pywinpty ConPTY）----
def _run_gemini(prompt: str, cwd: Path, timeout: int, result: _ArmResult) -> None:
    """Run agy via pywinpty。Prompt 長度預檢 → spawn → pty stream → wait + 真實 rc。"""
    # prompt 長度預檢（字元數、近似 UTF-16 wchar）
    if GEMINI_PROMPT_LIMIT > 0 and len(prompt) > GEMINI_PROMPT_LIMIT:
        raise _ArmUnavailable(
            f"prompt 太長（{len(prompt)} 字元 > {GEMINI_PROMPT_LIMIT} 字元限制）、"
            f"agy 命令列吃 argv + Windows ARG_MAX 32767 wchar_t + subprocess escape 1.5-2x "
            f"膨脹 → spawn 必 fail；降級 Explore"
        )

    if shutil.which("agy") is None:
        raise _ArmUnavailable("agy CLI 不在 PATH")
    agy = shutil.which("agy")

    try:
        import winpty  # pywinpty
    except ImportError as exc:
        raise _ArmUnavailable(f"pywinpty 不可用（{exc}）；pip install pywinpty") from exc

    # switch-review-to-file-path-mode（v2 codex C-2 + gemini C-3 + v3 C-2 採納、ship m-1 共識）：
    # (a) --dangerously-skip-permissions：file-path mode 下 agy 跨 root 讀檔可能彈 y/n 卡死
    # (b) --add-dir <cwd> + SLE_GEMINI_EXTRA_DIRS：workspace 顯式含 cwd + user 加額外 root
    # (c) os.chdir(cwd) best-effort + finally restore（PtyProcess.spawn 無 cwd kwarg）
    argv = [agy, "--dangerously-skip-permissions", "--add-dir", str(cwd)]
    for extra in SLE_GEMINI_EXTRA_DIRS:
        argv += ["--add-dir", extra]
    argv += ["-p", prompt, "--print-timeout", f"{max(timeout - 10, 30)}s"]
    _orig_cwd = os.getcwd()
    try:
        os.chdir(str(cwd))
        try:
            pty = winpty.PtyProcess.spawn(argv, dimensions=(50, 220))
        except Exception as exc:  # noqa: BLE001
            raise _ArmUnavailable(f"ConPTY spawn 失敗（{exc}）") from exc
    finally:
        os.chdir(_orig_cwd)

    live_fp = _setup_live_log(cwd, "gemini")
    chunks: list[str] = []
    done = threading.Event()

    def _reader() -> None:
        try:
            while True:
                c = pty.read(4096)
                if c:
                    chunks.append(c)
                    try:
                        live_fp.write(c); live_fp.flush()
                    except Exception:  # noqa: BLE001
                        pass
        except EOFError:
            done.set()
        except Exception:  # noqa: BLE001
            done.set()

    t = threading.Thread(target=_reader, daemon=True)
    t.start()

    timer: threading.Timer | None = None
    if EARLY_FAIL_S > 0:
        def _report60s() -> None:
            chars = sum(len(c) for c in chunks)
            chunk_count = len(chunks)
            tail_head = (chunks[-1][:200] if chunks else "")
            result.report60s_chars = chars
            print(
                f"[REPORT60s: gemini] chars={chars} chunks={chunk_count} (early-fail-if-0={EARLY_FAIL_S}s)",
                file=sys.stderr,
            )
            # codex impl-review M-2 修法（同 codex 臂）：寫 structured log rec
            _log(cwd, {
                "ts": datetime.now(timezone.utc).isoformat(), "arm": "gemini",
                "status": "report60s", "chars": chars, "chunks": chunk_count,
                "tail_head": tail_head,
            })
            if chunk_count == 0:
                result.early_failed = True
                try:
                    pty.terminate()
                except Exception:  # noqa: BLE001
                    pass
        timer = threading.Timer(EARLY_FAIL_S, _report60s)
        timer.start()

    finished = done.wait(timeout)
    if timer:
        timer.cancel()
    if not finished:
        try:
            pty.terminate()
        except Exception:  # noqa: BLE001
            pass
        t.join(timeout=5)
        live_fp.close()
        raise _ArmTimeout

    t.join(timeout=5)
    live_fp.close()

    raw = _strip_terminal("".join(chunks))

    # 真實 rc（codex impl-review M-1 修法）：顯式 `pty.wait()` 確保 exit status 被 reap、
    # 不能只信任 EOF 後 exitstatus 屬性已 populated。fallback 到 exitstatus 屬性。
    rc = 0
    try:
        if hasattr(pty, "wait"):
            rc = int(pty.wait())
        elif hasattr(pty, "get_exitstatus"):
            ex = pty.get_exitstatus()
            if ex is not None:
                rc = int(ex)
        elif hasattr(pty, "exitstatus") and pty.exitstatus is not None:
            rc = int(pty.exitstatus)
    except Exception:  # noqa: BLE001
        # wait 失敗 fallback 到屬性
        try:
            if hasattr(pty, "exitstatus") and pty.exitstatus is not None:
                rc = int(pty.exitstatus)
        except Exception:  # noqa: BLE001
            rc = 0

    result.exit = rc
    result.raw_stdout = raw
    result.raw_stderr = ""  # pty 預設 stderr/stdout 合流、stderr 留空
    result.verdict_text = raw


# ---- rate-limit 偵測 ----
def _is_rate_limited(stdout: str, stderr: str) -> bool:
    """掃 stdout + stderr 末尾 2000 字找 rate-limit pattern。"""
    tail = (stdout[-2000:] if stdout else "") + "\n" + (stderr[-2000:] if stderr else "")
    return bool(_RATE_LIMIT_RE.search(tail))


# ---- log + trace ----
def _log(cwd: Path, rec: dict) -> None:
    """寫 per-arm jsonl 防雙臂並行 race；主代理整合階段合併到 master `.rsx/run/council/log.jsonl`。

    v0.7.0：functional state 全 ignored、路徑改 `.rsx/run/council/`（functional-state-no-git、
    ADR-08 supersede ADR-07）。mkdir(parents=True) 自舉、init 不預建。
    """
    d = cwd / ".rsx" / "run" / "council"
    d.mkdir(parents=True, exist_ok=True)
    arm = rec.get("arm", "unknown")
    with (d / f"log.{arm}.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _write_trace(cwd: Path, arm: str, prompt: str, result: _ArmResult, status: str) -> str:
    """寫 structured trace；可調 SLE_COUNCIL_TRACE=0 關（隱私逃生口）。

    v0.7.0：trace 落 `.rsx/run/council/traces/`（functional-state-no-git）。
    """
    if not COUNCIL_TRACE:
        return ""
    d = cwd / ".rsx" / "run" / "council" / "traces"
    d.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    path = d / f"{ts}-{arm}.log"
    prompt_head = prompt[:2000]
    token_usage_str = json.dumps(result.token_usage, ensure_ascii=False) if result.token_usage else "null"
    parts = [
        f"# council_trace arm={arm} status={status}",
        f"# ts={ts} exit={result.exit} elapsed_s={result.elapsed_s:.2f} retry_count={result.retry_count}",
        f"# token_usage={token_usage_str}",
        f"# prompt_total_len={len(prompt)} prompt_head_len={len(prompt_head)}",
        f"# unknown_event_lines={result.unknown_event_lines}",
        "",
        "## PROMPT HEAD (first 2000 chars)",
        prompt_head,
        "",
        "## STDOUT (cap 1MB, newline-bounded)",
        _truncate_cap(result.raw_stdout),
        "",
        "## STDERR (cap 1MB, newline-bounded)",
        _truncate_cap(result.raw_stderr),
    ]
    try:
        path.write_text("\n".join(parts), encoding="utf-8")
        return str(path)
    except Exception as exc:  # noqa: BLE001
        print(f"[TRACE-WRITE-FAIL: {arm}] {exc}", file=sys.stderr)
        return ""


# ---- 主 dispatch ----
def _run_one(arm: str, prompt: str, cwd: Path, timeout: int, result: _ArmResult) -> None:
    if arm == "codex":
        _run_codex_json(prompt, cwd, timeout, result)
    elif arm == "gemini":
        _run_gemini(prompt, cwd, timeout, result)
    else:
        raise _ArmUnavailable(f"未知 arm {arm}")


def run_arm(arm: str, prompt: str, cwd: Path, timeout: int) -> int:
    ts = datetime.now(timezone.utc).isoformat()
    t0 = time.monotonic()
    result = _ArmResult()
    retry_count = 0
    status = "unknown"

    try:
        _run_one(arm, prompt, cwd, timeout, result)

        # rate-limit 偵測 → retry 1 次
        if result.exit != 0 and _is_rate_limited(result.raw_stdout, result.raw_stderr):
            if RATE_LIMIT_RETRY_S > 0:
                print(
                    f"[RATE-LIMIT: {arm}] 偵測到 rate-limit pattern、sleep {RATE_LIMIT_RETRY_S}s retry 1 次",
                    file=sys.stderr,
                )
                time.sleep(RATE_LIMIT_RETRY_S)
                retry_count = 1
                # fresh result for retry
                result = _ArmResult()
                try:
                    _run_one(arm, prompt, cwd, timeout, result)
                    if result.exit != 0 and _is_rate_limited(result.raw_stdout, result.raw_stderr):
                        result.exit = EXIT_RATE_LIMIT
                except _ArmUnavailable as exc:
                    print(f"[RETRY-UNAVAILABLE: {arm}] {exc}", file=sys.stderr)
                    result.exit = EXIT_UNAVAILABLE
                except _ArmTimeout:
                    print(f"[RETRY-TIMEOUT: {arm}]", file=sys.stderr)
                    result.exit = EXIT_TIMEOUT
            else:
                result.exit = EXIT_RATE_LIMIT

        result.retry_count = retry_count
        result.elapsed_s = time.monotonic() - t0

        # 早夭優先（_run_* 已設 early_failed）
        if result.early_failed:
            result.exit = EXIT_SILENT
            status = "silent"
        elif result.exit == EXIT_RATE_LIMIT:
            status = "rate_limit"
        elif result.exit == 0:
            if len(result.verdict_text) < MIN_VERDICT_CHARS:
                result.exit = EXIT_WEAK
                status = "weak"
            else:
                status = "ok"
        else:
            # 非 0 rc + 沒 stdout = transport_fail → 視同 unavailable
            if not result.raw_stdout.strip() and not result.verdict_text.strip():
                result.exit = EXIT_UNAVAILABLE
                status = "transport_fail"
            else:
                # 有部分 output 但失敗、視同 weak
                result.exit = EXIT_WEAK
                status = "weak"

        # 印 verdict
        if result.verdict_text:
            print(result.verdict_text)

        # transport-fail / silent / rate-limit：印 stderr_head 給主代理看根因
        if result.exit in (EXIT_UNAVAILABLE, EXIT_SILENT, EXIT_RATE_LIMIT):
            # codex impl-review m-1 修法：strip terminal codes 防 ANSI/OSC 汙染主代理可讀性
            head = _strip_terminal(result.raw_stderr or "")[:500]
            print(
                f"[ARM-{status.upper()}: {arm}] exit={result.exit} stderr_head={head!r}",
                file=sys.stderr,
            )

    except _ArmUnavailable as exc:
        print(f"[ARM-UNAVAILABLE: {arm}] {exc}", file=sys.stderr)
        result.exit = EXIT_UNAVAILABLE
        status = "unavailable"
        result.elapsed_s = time.monotonic() - t0
    except _ArmTimeout:
        print(f"[ARM-TIMEOUT: {arm}] {timeout}s", file=sys.stderr)
        result.exit = EXIT_TIMEOUT
        status = "timeout"
        result.elapsed_s = time.monotonic() - t0

    trace_path = _write_trace(cwd, arm, prompt, result, status)

    rec = {
        "ts": ts, "arm": arm, "status": status,
        "exit": result.exit, "elapsed_s": round(result.elapsed_s, 1),
        "chars": len(result.verdict_text),
        "retry_count": result.retry_count,
        # codex impl-review m-1 修法：stderr_head SHALL strip terminal codes
        "stderr_head": _strip_terminal(result.raw_stderr or "")[:500],
        "trace_path": trace_path,
        "token_usage": result.token_usage,
        "report60s_chars": result.report60s_chars,
        "unknown_event_lines": result.unknown_event_lines,
    }
    _log(cwd, rec)
    return result.exit


# ---- self-check ----
def _self_check() -> int:
    """Inline tests，不調 real codex/agy。"""
    import tempfile

    # 1. log per-arm 分流
    with tempfile.TemporaryDirectory() as td:
        cwd = Path(td)
        _log(cwd, {"ts": "t", "arm": "test", "status": "ok"})
        logf = cwd / ".rsx" / "run" / "council" / "log.test.jsonl"
        assert logf.exists() and logf.read_text(encoding="utf-8").count("\n") == 1, "per-arm log 寫入 .rsx/run/council/"
        # 反向驗：functional 不在舊路徑 .sle/ 或 .rsx/council/
        assert not (cwd / ".sle" / "council_log.test.jsonl").exists(), "log 不應寫 .sle/"
        assert not (cwd / ".rsx" / "council" / "log.test.jsonl").exists(), "log 不應寫 .rsx/council/（v0.6.0 已廢、ADR-08）"

    # 1b. _write_trace 反向 assert（plan review Codex Major #1 採納）
    import tempfile as _tmp
    with _tmp.TemporaryDirectory() as td:
        cwd = Path(td)
        result = _ArmResult()
        result.exit = 0
        result.elapsed_s = 0.1
        path = _write_trace(cwd, "test", "p", result, "ok")
        if COUNCIL_TRACE:
            assert path and (cwd / ".rsx" / "run" / "council" / "traces").is_dir(), "trace 寫 .rsx/run/council/traces/"
            assert not (cwd / ".sle" / "council_traces").exists(), "trace 不應寫 .sle/council_traces/"
            assert not (cwd / ".rsx" / "council" / "traces").exists(), "trace 不應寫 .rsx/council/traces/（v0.6.0 已廢）"

    # 2. 終端碼 strip
    assert _strip_terminal("\x1b]0;title\x07\x1b[31mPASS\x1b[0m\r\n") == "PASS", "ANSI/OSC strip"

    # 3. truncate_cap newline boundary（gemini m-2）
    text = ("hello\n" * 1000) + ("X" * (2 * TRACE_CAP_BYTES))
    truncated = _truncate_cap(text, cap=100)
    assert "\n" in truncated and "[truncated" in truncated, "size cap newline boundary"
    # 確保不在 X 中間切（最後字元應該是 newline 或文字、非 'X'）
    assert truncated.endswith(" bytes]") or not truncated.split("\n")[-2].endswith("X"), \
        "size cap 不切壞 line"

    # 4. rate-limit 偵測
    assert _is_rate_limited("", "Rate limit exceeded for org-xxx"), "rate-limit stderr"
    assert _is_rate_limited("HTTP/1.1 429 Too Many Requests", ""), "429 stdout"
    assert _is_rate_limited("", "quota exceeded"), "quota stderr"
    assert not _is_rate_limited("normal output", "normal stderr"), "normal not flagged"

    # 5. 未知 arm → unavailable
    with tempfile.TemporaryDirectory() as td:
        assert run_arm("nonexistent-arm", "x", Path(td), 1) == EXIT_UNAVAILABLE, "unknown arm"

    # 6. gemini prompt 長度預檢
    with tempfile.TemporaryDirectory() as td:
        long_prompt = "x" * (GEMINI_PROMPT_LIMIT + 100)
        # 直接呼 _run_gemini 拿 _ArmUnavailable
        try:
            r = _ArmResult()
            _run_gemini(long_prompt, Path(td), 10, r)
            print("  WARN: 預檢沒擋住 25k prompt（agy 可能不裝、後續 spawn 才掛）", file=sys.stderr)
        except _ArmUnavailable as exc:
            assert "太長" in str(exc), f"預檢訊息應含「太長」、實際 {exc}"

    # 7. case A: stderr-only flood 200KB（防 Popen stderr deadlock、E-2 修法）
    with tempfile.TemporaryDirectory() as td:
        flood = Path(td) / "flood.py"
        flood.write_text(
            "import sys\n"
            "for i in range(2048): sys.stderr.write('X'*100+'\\n'); sys.stderr.flush()\n"
            "sys.stdout.write('DONE\\n'); sys.stdout.flush()\n",
            encoding="utf-8",
        )
        # 用 Popen 兩條 daemon reader 跑（仿 _run_codex_json 邏輯精簡版）
        proc = subprocess.Popen(
            [sys.executable, str(flood)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        out_lines: list[str] = []
        err_lines: list[str] = []
        t_o = threading.Thread(target=lambda: out_lines.extend(proc.stdout), daemon=True)
        t_e = threading.Thread(target=lambda: err_lines.extend(proc.stderr), daemon=True)
        t_o.start(); t_e.start()
        t0 = time.monotonic()
        rc = proc.wait(timeout=10)
        t_o.join(timeout=2); t_e.join(timeout=2)
        elapsed = time.monotonic() - t0
        assert rc == 0, f"flood exit code {rc}"
        assert elapsed < 8, f"並行 reader 卡住、elapsed {elapsed:.1f}s（>= 8s 視為失敗）"
        assert "DONE" in "".join(out_lines), "stdout DONE missing"
        assert len("".join(err_lines)) >= 200000, "stderr drain 不完整"

    # 8. case B: rate-limit retry 完整路徑（codex impl-review M-3 修法）
    # 透過 monkey-patch `_run_one` + `time.sleep` 注入 fake runner，驗 run_arm 真的會：
    # (a) 偵測到 rate-limit pattern → sleep + retry 1 次
    # (b) 第二次仍 rate-limit → 回 EXIT_RATE_LIMIT + retry_count=1
    global _run_one  # noqa: PLW0603 — 故意暫時 rebind 跑測試
    _orig_run_one = _run_one
    _orig_sleep = time.sleep
    call_count = [0]

    def _fake_run_one(arm: str, prompt: str, cwd: Path, timeout: int, result: _ArmResult) -> None:
        call_count[0] += 1
        result.exit = 1
        result.raw_stdout = ""
        result.raw_stderr = "Rate limit exceeded for org-xxx\nplease retry later\n"
        result.verdict_text = ""

    _run_one = _fake_run_one
    time.sleep = lambda _s: None  # type: ignore[assignment]
    try:
        with tempfile.TemporaryDirectory() as td:
            rc = run_arm("codex", "fake prompt", Path(td), 10)
            assert rc == EXIT_RATE_LIMIT, f"rate-limit retry path: expected {EXIT_RATE_LIMIT}, got {rc}"
            assert call_count[0] == 2, f"expected 2 dispatch calls (initial + retry), got {call_count[0]}"
            # 驗 log rec 有 retry_count=1
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            log_lines = [json.loads(l) for l in log_text.strip().split("\n") if l]
            final_rec = log_lines[-1]
            assert final_rec["retry_count"] == 1, f"log rec retry_count expected 1, got {final_rec['retry_count']}"
            assert final_rec["status"] == "rate_limit", f"status expected rate_limit, got {final_rec['status']}"
    finally:
        _run_one = _orig_run_one
        time.sleep = _orig_sleep  # type: ignore[assignment]

    # 9. live log file 命名（v0.7.0 改 `.rsx/run/council/live.<arm>.log`；functional-state-no-git）
    with tempfile.TemporaryDirectory() as td:
        fp_codex = _setup_live_log(Path(td), "codex")
        fp_codex.write("test"); fp_codex.close()
        assert (Path(td) / ".rsx" / "run" / "council" / "live.codex.log").exists(), "codex live log 落 .rsx/run/council/"
        assert not (Path(td) / ".sle" / "live.codex.log").exists(), "live log MUST NOT 寫 .sle/（v0.7.0 已廢）"
        fp_codex_err = _setup_live_log(Path(td), "codex", ".err")
        fp_codex_err.write("err"); fp_codex_err.close()
        assert (Path(td) / ".rsx" / "run" / "council" / "live.codex.err.log").exists(), "codex stderr 落 .rsx/run/council/"

    print("council.py self-check OK (9 cases passed)")
    return EXIT_OK


def main() -> int:
    ap = argparse.ArgumentParser(description="sle 雙臂對抗審查（harden v2）")
    ap.add_argument("--arm", choices=["codex", "gemini"])
    ap.add_argument("--prompt-file")
    ap.add_argument("--cwd", default=".")
    ap.add_argument("--timeout", type=int, default=1200)
    ap.add_argument("--prompt-limit", type=int, default=None,
                    help="prompt-file 字元數上限（CLI > env SLE_PROMPT_LIMIT > 8000）；switch-review-to-file-path-mode v2 加")
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args()
    if a.self_check:
        return _self_check()
    if not a.arm or not a.prompt_file:
        ap.error("--arm 與 --prompt-file 必填")
    prompt = Path(a.prompt_file).read_text(encoding="utf-8")
    # switch-review-to-file-path-mode：mechanical gate（CLI > env > default）
    limit = a.prompt_limit if a.prompt_limit is not None else SLE_PROMPT_LIMIT_DEFAULT
    if limit > 0 and len(prompt) > limit:
        print(
            f"[ARM-UNAVAILABLE: {a.arm}] prompt-file 字元數 {len(prompt)} > {limit} "
            f"上限；file-path mode 該列路徑 + 摘要、不貼全文。修法：縮摘要 / 列檔案路徑讓 reviewer 自讀 / "
            f"--prompt-limit N 覆寫（debug only）",
            file=sys.stderr,
        )
        return EXIT_UNAVAILABLE
    return run_arm(a.arm, prompt, Path(a.cwd).resolve(), a.timeout)


if __name__ == "__main__":
    sys.exit(main())
