#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sle auto-index helper — 單寫入者鎖 + 雙呼叫模式（hook 背景 / ship 前景 standalone）。

由 `post_tool_use_index.py` 以 `subprocess.Popen(..., detached)` spawn（argv[1] = JSON payload），
或由 `/sle:ship` 第 7 步前景直接呼叫（無 argv、自組 payload，此時 `mode=standalone`）。

鎖協定（`.rsx/run/index.lock`，O_CREAT|O_EXCL 原子建立、內容為本次執行 uuid）：
- hook 背景模式：鎖已存在（不論新舊）→ 直接 exit 0，不搶、不等、不觸碰 log
- standalone 模式：鎖 fresh（mtime < 600s）→ 每秒輪詢重試最多 60 次，仍撞 → exit 3（供 ship 判斷「撞鎖未跑」）；
  鎖 stale（>= 600s，crash 殘留）→ 刪除後取鎖執行
- 完成後 `finally` 讀鎖驗 uuid 相符才刪除（背景永不搶鎖，故執行期間鎖不會被同機其他 helper 竊走）

索引語意：hook 背景觸發是 best-effort 即時增量，ship 收尾的 standalone 呼叫才是完整性兜底。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import uuid as _uuid
from pathlib import Path

_LOCK_STALE_SECS = 600
_STANDALONE_RETRY_ATTEMPTS = 60  # 輪詢**次數**（每輪固定 sleep 1 秒），不是 sleep 秒數
_RSX_REF_SCAN_SUBDIRS = ("knowledge", "decisions", "findings", "drift-hunts")
_RAG_PROFILES = ("literature_cards", "literature_fulltext", "project")


def find_project_root(start: Path) -> Path | None:
    """向上遞迴找含 `.rsx/sle.lock` 的專案根。`cur.parent == cur` 自然終止，無層數硬限。"""
    cur = start.resolve()
    while True:
        if (cur / ".rsx" / "sle.lock").is_file():
            return cur
        if cur.parent == cur:
            return None
        cur = cur.parent


def resolve_mcall_entry() -> list[str] | None:
    """三層解析 mcall 入口：①`RSX_MCALL_PATH` env → ②PATH → ③`~/.local/bin`。三層皆 miss 回 None。"""
    env_path = os.environ.get("RSX_MCALL_PATH")
    if env_path:
        # .absolute()：若使用者設相對路徑，之後 subprocess 換 cwd 執行時仍要能解析
        p = Path(env_path).expanduser().absolute()
        if p.is_file():  # 非 exists()——指到目錄會在 subprocess.run 時才炸，這裡先擋掉
            if p.suffix.lower() == ".py":
                # Windows CreateProcess 不認得裸 .py（WinError 193），需包 python 直譯器
                return [sys.executable, str(p)]
            return [str(p)]
    is_windows = sys.platform == "win32"
    which = (shutil.which("mcall.cmd") or shutil.which("mcall.exe")) if is_windows else shutil.which("mcall")
    if which:
        return [which]
    home = Path.home()
    candidates = (
        (home / ".local" / "bin" / "mcall.cmd", home / ".local" / "bin" / "mcall.exe")
        if is_windows else (home / ".local" / "bin" / "mcall",)
    )
    for candidate in candidates:
        if candidate.is_file():
            return [str(candidate)]
    return None


def has_rag_profiles_contract(project_root: Path) -> bool:
    """專案是否有 `scripts/rag_profiles.py` 契約（新文獻圖片管線的索引入口）。

    有 → 文獻索引一律走它的三個 profile（literature_cards / literature_fulltext /
    project），不得回退呼叫 `mcall vec index --source-type literature`——那會把資產
    寫進與專案契約無關的 collection。無 → 略過文獻索引，不影響 rsx_ref 索引。
    """
    return (project_root / "scripts" / "rag_profiles.py").is_file()


def rsx_ref_scan_dirs(project_root: Path) -> list[Path]:
    """rsx_ref 靜態完整集合（不做存在性過濾——過濾會觸發 indexer manifest-delete 誤刪歷史記錄）。"""
    dirs = [project_root / ".rsx" / s for s in _RSX_REF_SCAN_SUBDIRS]
    dirs.append(project_root / "openspec" / "changes" / "archive")
    dirs.append(project_root / "openspec" / "specs")
    return dirs


def build_standalone_payload() -> dict:
    """standalone 模式（無 argv）自組 payload：find root + resolve mcall + 靜態 scan dirs。"""
    project_root = find_project_root(Path.cwd())
    if project_root is None:
        return {}
    mcall_argv = resolve_mcall_entry()
    literature_dir = project_root / ".rsx" / "literature"
    # 與 hook 同路由。無 mcall 仍可獨立執行已配置的文獻索引。
    if mcall_argv is None and not (literature_dir.is_dir() and has_rag_profiles_contract(project_root)):
        return {}
    return {
        "mode": "standalone",
        "mcall_argv": mcall_argv,
        "rsx_ref_scan_dirs": os.pathsep.join(d.as_posix() for d in rsx_ref_scan_dirs(project_root)),
        "literature_scan_dir": literature_dir.as_posix() if literature_dir.is_dir() else "",
        "cwd": str(project_root),
        "lock_path": str(project_root / ".rsx" / "run" / "index.lock"),
        "log_path": str(project_root / ".rsx" / "run" / "index.log"),
    }


def _try_acquire(lock_path: Path, my_uuid: str) -> bool:
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, my_uuid.encode())
        os.close(fd)
        return True
    except FileExistsError:
        return False


def _lock_age(lock_path: Path) -> float | None:
    try:
        return time.time() - lock_path.stat().st_mtime
    except OSError:
        return None


def _reclaim_if_stale(lock_path: Path, my_uuid: str) -> bool:
    """鎖已 stale（持有者 crash 殘留）就搶回來，取得回 True。

    兩段呼叫端（進場立刻試、輪詢耗盡後再試）本來各寫一份同樣的六行，2026-10-27
    refactor-python-side 7.2 收掉重複。unlink 失敗不檔路：已被別人清掉或權限刪不掉，
    都照樣再試一次 O_EXCL，讓它的語意自己判定成败。
    """
    age = _lock_age(lock_path)
    if age is None or age < _LOCK_STALE_SECS:
        return False
    try:
        lock_path.unlink()
    except OSError:  # 含 FileNotFoundError（已被清掉）與權限類，兩種都照樣往下試
        pass
    return _try_acquire(lock_path, my_uuid)


def acquire_lock(lock_path: Path, my_uuid: str, standalone: bool) -> int:
    """回 -1（已取得鎖）或應直接回傳的 exit code（0=hook 讓位、3=standalone 撞鎖未跑）。"""
    if _try_acquire(lock_path, my_uuid):
        return -1
    if not standalone:
        # 背景模式：鎖存在即讓，不論新舊、不重試（design D4：徹底不搶 stale 最簡單）
        return 0
    # standalone：先看是否已 stale（crash 殘留）
    if _reclaim_if_stale(lock_path, my_uuid):
        return -1
    # fresh：輪詢等待（非單次傻睡 60s——背景索引通常秒級完成，單次長 sleep 會讓 ship
    # 前景無謂卡滿整段時間；每秒探一次，背景一釋放就立刻取得，最多等滿一輪）
    for _ in range(_STANDALONE_RETRY_ATTEMPTS):
        time.sleep(1)
        if _try_acquire(lock_path, my_uuid):
            return -1
    if _reclaim_if_stale(lock_path, my_uuid):
        return -1
    return 3


def _release_lock(lock_path: Path, my_uuid: str) -> None:
    try:
        content = lock_path.read_text(encoding="utf-8")
    except OSError:
        return
    if content != my_uuid:
        return
    try:
        lock_path.unlink()
    except OSError:
        pass


def _log(fh, msg: str) -> None:
    try:
        fh.write(f"[{time.strftime('%Y-%m-%dT%H:%M:%S')}] {msg}\n")
        fh.flush()
    except Exception:  # noqa: BLE001
        pass


def main() -> int:
    if len(sys.argv) >= 2:
        try:
            payload = json.loads(sys.argv[1])
        except json.JSONDecodeError:
            return 2
        standalone = payload.get("mode") == "standalone"
    else:
        # standalone 自組 payload 期間（Path.cwd()/Path.home() 等）沒有外層防護——
        # 未預期例外 SHALL 安全跳過（exit 0，非阻塞 ship 收尾），不得裸拋 traceback。
        try:
            payload = build_standalone_payload()
        except Exception as e:  # noqa: BLE001
            sys.stderr.write(f"[sle-auto-index] standalone: 自組 payload 未預期錯誤、略過: {e!r}\n")
            return 0
        standalone = True
        if not payload:
            sys.stderr.write("[sle-auto-index] standalone: 找不到專案根或可用索引入口，略過\n")
            return 0

    mcall_argv = payload.get("mcall_argv")
    rsx_ref_dirs = payload.get("rsx_ref_scan_dirs", "")
    literature_dir = payload.get("literature_scan_dir", "")
    cwd = payload.get("cwd")
    lock_path_str = payload.get("lock_path", "")
    log_path_str = payload.get("log_path", "")
    # mcall_argv 不再是硬性必要——有 `scripts/rag_profiles.py` 契約的專案，文獻索引
    # 全走該腳本、與 mcall 無關；rsx_ref 索引才需要 mcall，缺 mcall 時該段自行略過。
    if not cwd or not lock_path_str:
        return 2
    lock_path = Path(lock_path_str)
    log_path = Path(log_path_str)

    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        sys.stderr.write(f"[sle-auto-index] 無法建立 {lock_path.parent}，略過本次索引: {e!r}\n")
        return 0
    my_uuid = str(_uuid.uuid4())
    # 只有 -1 是「已取得鎖」；0（背景讓位）與 3（撞鎖沒跑）都是直接回傳的 exit code，
    # 所以判定只能比對 -1，用 bool() 會把 3 當成成功。
    lock_or_exit_code = acquire_lock(lock_path, my_uuid, standalone)
    if lock_or_exit_code != -1:
        return lock_or_exit_code

    # 取鎖成功後才開 log（取鎖前開檔會在並行時 Windows PermissionError／POSIX 截斷對方 log）
    try:
        log_fh = open(log_path, "w", encoding="utf-8")
    except OSError:
        log_fh = None

    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    # log 開不了時（如檔案被鎖）子進程輸出 SHALL 導 DEVNULL，不可留 None 讓子進程繼承
    # 父進程的 stdout/stderr——那樣 standalone 前景模式會被大量 mcall 輸出污染終端。
    out_stream = log_fh if log_fh else subprocess.DEVNULL
    try:
        if log_fh:
            _log(log_fh, f"index start mode={payload.get('mode')} cwd={cwd}")

        rc_rsx = 0
        if mcall_argv:
            rsx_env = os.environ.copy()
            if rsx_ref_dirs:
                rsx_env["RSX_RAG_SCAN_DIRS"] = rsx_ref_dirs
            rsx_ref_cmd = [*mcall_argv, "vec", "index", "--source-type", "rsx_ref", "--incremental"]
            try:
                rc_rsx = subprocess.run(
                    rsx_ref_cmd, cwd=cwd, env=rsx_env, creationflags=no_window,
                    stdout=out_stream, stderr=out_stream,
                ).returncode
            except Exception as e:  # noqa: BLE001
                if log_fh:
                    _log(log_fh, f"ERROR rsx_ref spawn failed: {e!r}")
                rc_rsx = 1
            if rc_rsx != 0 and log_fh:
                _log(log_fh, f"WARN rsx_ref indexer exit {rc_rsx}")
        elif log_fh:
            _log(log_fh, "WARN mcall not found，rsx_ref 索引略過（不阻擋，知識仍可 grep）")

        # 文獻索引為專案感知分派：有 `scripts/rag_profiles.py` 契約 → 用它索引三個
        # profile；無 → 略過，MUST NOT 回退呼叫 `mcall vec index --source-type literature`
        # （那會把資產寫進與專案契約無關的 collection，見 has_rag_profiles_contract）。
        rc_lit = 0
        if literature_dir:
            project_root = Path(cwd)
            if has_rag_profiles_contract(project_root):
                rag_profiles_script = project_root / "scripts" / "rag_profiles.py"
                for profile in _RAG_PROFILES:
                    rag_cmd = [sys.executable, str(rag_profiles_script), "index", profile]
                    try:
                        rc_p = subprocess.run(
                            rag_cmd, cwd=cwd, env=os.environ.copy(), creationflags=no_window,
                            stdout=out_stream, stderr=out_stream,
                        ).returncode
                    except Exception as e:  # noqa: BLE001
                        if log_fh:
                            _log(log_fh, f"ERROR rag_profiles index {profile} spawn failed: {e!r}")
                        rc_p = 1
                    if rc_p != 0:
                        rc_lit = 1
                        if log_fh:
                            _log(log_fh, f"WARN rag_profiles index {profile} exit {rc_p}")
            elif log_fh:
                _log(log_fh, "本專案無 RAG profile 契約，已略過索引")

        if log_fh:
            _log(log_fh, f"index done rc_rsx={rc_rsx} rc_lit={rc_lit}")

        rsx_failed = rc_rsx != 0
        lit_failed = bool(literature_dir) and rc_lit != 0
        if (rsx_failed and (lit_failed or not literature_dir)) or (not mcall_argv and lit_failed):
            return 1
        return 0
    finally:
        if log_fh:
            try:
                log_fh.close()
            except Exception:  # noqa: BLE001
                pass
        _release_lock(lock_path, my_uuid)


if __name__ == "__main__":
    sys.exit(main())
