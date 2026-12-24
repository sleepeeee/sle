#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「讀的東西沒變就沿用上次通過的結果」的快取鍵、讀取、寫入（正本；別的專案匯入本檔）。只用標準庫。

  key = fingerprint(root, paths, extra)      # git 出錯會丟例外：呼叫端要改成照跑
  if not fresh(store, name, key): 跑檢查，最後一起 settle(store, {name: (key, 過了沒)}, 重算鍵的函式)

看不到的東西：被 git 忽略的檔、庫外的檔，以及換行轉換或 git filter 讓 git 認為沒變的位元組差別。
本檔自己不讀任何環境變數，鍵只看得到呼叫端放進 extra 的，放了哪些看各呼叫端。漏掉的靠期限與發布前全跑補。
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path


def _git(root, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True)
    return r.stdout.decode("utf-8", "surrogateescape")


def _blob(path: Path) -> str:
    """跟 git 的 blob id 同算法：改過的檔提交前後算出同一個值。"""
    if path.is_dir() and not path.is_symlink():
        return _nested(path)
    try:
        data = os.fsencode(os.readlink(path)) if path.is_symlink() else path.read_bytes()
    except FileNotFoundError:
        return "gone"
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _nested(path: Path) -> str:
    """子模組或巢狀庫：它的 HEAD 加上它自己的快照。不是 git 庫的資料夾丟例外（不能當作沒變）。"""
    if not (path / ".git").exists():  # 沒有這道，git -C 會往上找到外層的庫
        raise OSError(f"看不出內容有沒有變：{path}")
    files, _ = snapshot(path)
    head = _git(path, "rev-parse", "HEAD")
    return hashlib.sha1(json.dumps([head, sorted(files.items())]).encode("utf-8")).hexdigest()


def snapshot(root) -> tuple[dict[str, str], str]:
    """(工作樹每個檔的 blob id（含未追蹤、刪除記 gone）, git 版本)。同一批要算很多把鍵時先拍一次傳給 fingerprint。"""
    root = Path(root)
    files, reread = {}, set(filter(None, _git(root, "diff-files", "-z", "--name-only").split("\0")))
    for entry in filter(None, _git(root, "ls-files", "-z", "-s", "-v").split("\0")):
        meta, name = entry.split("\t", 1)
        flag, mode, oid, stage = meta.split()
        files[name] = f"{mode} {oid}"
        if mode == "160000":  # 子模組一律往裡面看（設定可能讓 git 不報它髒了）；沒初始化的只有索引記的版本
            if (root / name / ".git").exists():
                files[name] = f"{mode} {_nested(root / name)}"
        elif flag != "H" or stage != "0":  # assume-unchanged／skip-worktree／衝突中：索引不代表工作樹
            reread.add(name)
    for name in filter(None, _git(root, "ls-files", "-z", "--others", "--exclude-standard").split("\0")):
        name = name.rstrip("/")  # 巢狀庫列成 "資料夾/"
        files[name] = "160000" if (root / name).is_dir() else "100644"
        reread.add(name)
    for name in reread - {n for n, v in files.items() if v.startswith("160000 ")}:
        files[name] = f"{files.get(name, '100644').split()[0]} {_blob(root / name)}"
    return files, _git(root, "--version")


def _match(name: str, pattern: str) -> bool:
    return fnmatch.fnmatchcase(name, pattern) if any(c in pattern for c in "*?[") else name.startswith(pattern)


def fingerprint(root, paths=None, extra=(), snap=None) -> str:
    """paths：路徑開頭或 glob 的清單（相對庫根，`*` 跨資料夾）；None＝整個庫。"""
    files, git_version = snap or snapshot(root)
    picked = sorted((n, v) for n, v in files.items() if paths is None or any(
        _match(n, p) or (v.startswith("160000") and p.startswith(n + "/")) for p in paths))  # 指進子模組裡的路徑，整個子模組都算
    seed = [sys.version, sys.executable, sys.platform, platform.platform(), git_version, [str(x) for x in extra],
            hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), picked]
    return hashlib.sha256(json.dumps(seed).encode("utf-8")).hexdigest()


def _entry(store, name: str, key: str) -> Path:
    return Path(store) / (hashlib.sha256(f"{name}\0{key}".encode("utf-8")).hexdigest() + ".ok")


HOURS = 24  # 通過紀錄的期限，各呼叫端共用


def fresh(store, name: str, key: str, hours: float = HOURS) -> bool:
    try:
        age = time.time() - float(_entry(store, name, key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return 0 <= age < hours * 3600


def record(store, name: str, key: str) -> None:
    """只有通過才可呼叫。"""
    Path(store).mkdir(parents=True, exist_ok=True)
    _entry(store, name, key).write_text(str(time.time()), encoding="utf-8")


def forget(store, name: str, key: str) -> None:
    """同一把鍵這次失敗了（例如強制重跑），之前的通過紀錄作廢。"""
    _entry(store, name, key).unlink(missing_ok=True)


def settle(store, ran: dict, again) -> set[str]:
    """跑完收尾。ran：{名稱: (鍵, 過了沒)}；again(名稱清單)：重新算鍵，回 {名稱: 鍵}。
    沒過就作廢舊紀錄；過了而且內容沒變才記。回傳跑的途中內容變了的名稱，它們的結果不代表現在的內容，呼叫端要講出來。"""
    for name, (key, passed) in ran.items():
        if not passed:
            forget(store, name, key)
    now = again(list(ran)) if ran else {}
    moved = {name for name, (key, _) in ran.items() if now[name] != key}
    for name, (key, passed) in ran.items():
        if passed and name not in moved:
            record(store, name, key)
    return moved


def self_check() -> int:
    import tempfile
    bad = []

    def t(name: str, cond) -> None:
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            bad.append(name)

    with tempfile.TemporaryDirectory() as td:
        repo, store = Path(td) / "r", Path(td) / "store"
        (repo / "d").mkdir(parents=True)
        g = lambda *a: _git(repo, *a)  # noqa: E731
        put = lambda rel, text: (repo / rel).write_bytes(text.encode("utf-8"))  # noqa: E731
        g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t"); g("config", "core.autocrlf", "false")
        put("a.py", "a\n"); put("d/b.py", "b\n"); g("add", "-A"); g("commit", "-q", "-m", "1")
        seen = [fingerprint(repo)]

        def changed(label: str) -> None:
            key = fingerprint(repo)
            t(label, key not in seen)
            seen.append(key)

        t("沒動就是同一把鍵", fingerprint(repo) == seen[0])
        put("a.py", "a2\n"); changed("改已追蹤的檔")
        dirty = fingerprint(repo)
        g("add", "a.py"); t("暫存不改內容，鍵不變", fingerprint(repo) == dirty)
        g("commit", "-q", "-m", "2"); t("提交不改內容，鍵不變", fingerprint(repo) == dirty)
        put("new.py", "n\n"); changed("新增未追蹤的檔")
        put("new.py", "n2\n"); changed("改未追蹤的檔")
        (repo / "d/b.py").unlink(); changed("刪掉已追蹤的檔")
        put("d/b.py", "b\n")
        for flag in ("--assume-unchanged", "--skip-worktree"):
            g("update-index", flag, "d/b.py")
            before = fingerprint(repo)
            put("d/b.py", f"改 {flag}\n")
            t(f"{flag} 的檔改了也看得到", fingerprint(repo) != before)
            g("update-index", flag.replace("--", "--no-", 1), "d/b.py")
            put("d/b.py", "b\n")
        for paths, label in ((["d/"], "路徑開頭"), (["d/*.py"], "glob")):
            before = fingerprint(repo, paths)
            put("a.py", label + "\n")
            t(f"{label}：範圍外的改動不影響", fingerprint(repo, paths) == before)
            put("d/b.py", label + "\n")
            t(f"{label}：範圍內的改動影響", fingerprint(repo, paths) != before)
        for label, name, tracked in (("子模組", "sub", True), ("未追蹤的巢狀庫", "nest", False)):
            sub = repo / name
            sub.mkdir()
            sg = lambda *a: _git(sub, "-c", "user.email=t@t", "-c", "user.name=t", *a)  # noqa: E731
            sg("init", "-q"); put(f"{name}/s.py", "s\n"); sg("add", "-A"); sg("commit", "-q", "-m", "s")
            if tracked:
                g("-c", "advice.addEmbeddedRepo=false", "add", name); g("commit", "-q", "-m", "gitlink")
            seen.append(fingerprint(repo))
            t(f"{label}：沒動就是同一把鍵", fingerprint(repo) == seen[-1])
            put(f"{name}/s.py", "s2\n"); changed(f"{label}：裡面改了已追蹤的檔")
            inside = fingerprint(repo, [f"{name}/s.py"])
            put(f"{name}/u.py", "u\n"); changed(f"{label}：裡面多了未追蹤的檔")
            t(f"{label}：指進裡面的路徑也看得到改動", fingerprint(repo, [f"{name}/s.py"]) != inside)
            sg("add", "-A"); sg("commit", "-q", "-m", "s2"); changed(f"{label}：裡面提交了")
        base = fingerprint(repo)
        t("extra 進鍵", fingerprint(repo, extra=("x",)) != base)
        real = sys.version
        try:
            sys.version = "0.0.0 換版本"
            t("換 Python 版本", fingerprint(repo) != base)
        finally:
            sys.version = real
        real = sys.executable
        try:
            sys.executable = str(Path(td) / "venv" / "python")
            t("換直譯器（虛擬環境）", fingerprint(repo) != base)
        finally:
            sys.executable = real
        try:
            fingerprint(td)
            t("不是 git 庫要丟例外", False)
        except subprocess.CalledProcessError:
            t("不是 git 庫要丟例外", True)
        t("沒紀錄不沿用", not fresh(store, "n", base))
        record(store, "n", base)
        t("通過紀錄可沿用；換名稱或鍵不行", fresh(store, "n", base) and not fresh(store, "m", base) and not fresh(store, "n", seen[0]))
        t("過期不沿用", not fresh(store, "n", base, hours=0))
        _entry(store, "n", base).write_text(str(time.time() + 3600), encoding="utf-8")
        t("紀錄時間在未來不沿用", not fresh(store, "n", base))
        record(store, "n", base); forget(store, "n", base)
        t("作廢後不沿用", not fresh(store, "n", base))
        for name in ("過", "沒過", "過了但變了"):
            forget(store, name, base)
        record(store, "沒過", base)
        moved = settle(store, {"過": (base, True), "沒過": (base, False), "過了但變了": (base, True)},
                       lambda names: {n: "新鍵" if n == "過了但變了" else base for n in names})
        t("收尾：過了才記、沒過作廢、途中變了不記也講出來",
          (fresh(store, "過", base), fresh(store, "沒過", base), fresh(store, "過了但變了", base), moved) == (True, False, False, {"過了但變了"}))

        def boom(names):
            raise OSError("算不出鍵")
        record(store, "沒過", base)
        try:
            settle(store, {"沒過": (base, False), "過2": (base, True)}, boom)
        except OSError:
            pass
        t("收尾：重算鍵失敗時，沒過的照樣作廢、過的不記", not fresh(store, "沒過", base) and not fresh(store, "過2", base))
    print("check_reuse self-check:", "FAIL" if bad else "PASS")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--self-check"]:
        sys.stdout.reconfigure(errors="replace")
        sys.exit(self_check())
    print(__doc__)
    sys.exit(2)
