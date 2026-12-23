#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""prepend_log.py — 把 stdin 內容 prepend 到 .rsx/notes/log.md 開頭並輪替超額日誌。

Why：AI 主代理直接 Read 整 log.md 再寫回有 context truncate 上限（~3200 行）、
大 log.md 反寫會 silent 抹除尾部歷史（cap-latest-md-zone-b review v2 gemini C-1）。
本腳本在 Python 層做檔案 IO、不經 LLM context、不受 truncate 限制。

用法：
    echo "## 2026-06-29 my-change\\n- 已完成：..." | python prepend_log.py .rsx/notes/log.md

    或 heredoc：
    cat <<'EOF' | python prepend_log.py .rsx/notes/log.md
    ## 2026-06-29 my-change
    - 已完成：...
    EOF

    self-check：
    python prepend_log.py --self-check
"""
from __future__ import annotations

import os
import sys
from contextlib import contextmanager, nullcontext
from datetime import datetime
from pathlib import Path

HEADER = "# sle 工作日誌（最新在最上、按需 grep、不主動載入）\n"


@contextmanager
def file_lock(path: Path):
    """跨平台非阻塞檔案鎖；行程結束即釋放。拿不到鎖時 yield False。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    locked = False
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError:
                yield False
                return
        else:
            import fcntl
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except OSError:
                yield False
                return
        yield True
    finally:
        if locked:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


@contextmanager
def notes_writer(notes: Path):
    """可信專案中，協作寫者從重讀到原子替換與輪替共用一把鎖。"""
    root = notes.parent.parent
    if not notes.is_dir() or not root.is_dir():
        raise FileNotFoundError(notes)
    if root.is_symlink() or getattr(root.lstat(), "st_file_attributes", 0) & 0x400:
        raise OSError(f"不經由連結或重解析點更新專案：{root}")
    _safe_directory_beneath(root, notes)
    run = _safe_directory_beneath(root, notes.parent / "run")
    lock = run / "notes.lock"
    _regular_file(lock)
    with file_lock(lock) as acquired:
        if not acquired:
            raise BlockingIOError("其他工作正在更新筆記，保留原件，稍後重讀再合併")
        yield


def _regular_file(path: Path):
    """拒絕副本中的連結、重解析點及多重硬連結。"""
    import stat
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or getattr(info, "st_file_attributes", 0) & 0x400:
        raise OSError(f"筆記路徑非獨立的一般檔：{path}")


def replace_note_line(path: Path, old: str, new: str):
    """在最新全文中只改唯一相符的自有整行，不拿可能截斷的節錄重建筆記。"""
    from sle_upgrade import _STATUS_MARKERS, _section
    path = path.absolute()
    if path.name not in ("status.md", "BACKLOG.md") or path.parent.parts[-2:] != (".rsx", "notes"):
        raise ValueError("局部更新僅支援 .rsx/notes 內的現況與待辦")
    if not old.strip() or not new.strip() or any(c in old or c in new for c in "\r\n"):
        raise ValueError("需指定完整的舊行與非空新內容")
    with notes_writer(path.parent):
        _regular_file(path)
        original = path.read_bytes()
        text = original.decode("utf-8")
        lines = list(re.finditer(r"(?m)^" + re.escape(old) + r"(?=\r?$)", text))
        if len(lines) != 1:
            raise ValueError("原行不唯一或已改動，請重讀後合併")
        start, end = lines[0].span()
        updated = text[:start] + new + text[end:]
        if path.name == "status.md" and any(rx.search(text) or rx.search(updated) for rx in _STATUS_MARKERS[:2]):
            markers = ("<!-- MISSION_START -->", "<!-- MISSION_END -->")
            if _section(text, *markers) != _section(updated, *markers):
                raise ValueError("交接不變更使命")
        _safe_directory_beneath(path.parent.parent.parent, path.parent)
        _regular_file(path)
        if path.read_bytes() != original:
            raise ValueError("寫入期間原件變動，請先確認所有寫者共用同一把鎖")
        _atomic_write(path, updated.encode("utf-8"))


def prepend(log_path: Path, new_content: str) -> None:
    """在標準 header 後插入新段，原正文 bytes 完整保留；非標準首段不切掉。"""
    _regular_file(log_path)
    original = log_path.read_bytes() if log_path.exists() else b""
    original.decode("utf-8")  # 無效 UTF-8 必須在寫入前報錯，不能修壞原檔。
    first_line, separator, body = original.partition(b"\n")
    newline = b"\r\n" if separator and first_line.endswith(b"\r") else b"\n"
    header = HEADER.rstrip("\n").encode("utf-8")
    if first_line.removesuffix(b"\r") != header:
        body = original  # 非標準 header：原首段也屬於歷史，不可切掉。
    entry = new_content.rstrip().replace("\r\n", "\n").replace("\r", "\n")
    entry_bytes = entry.encode("utf-8").replace(b"\n", newline)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(log_path, header + newline * 2 + entry_bytes + (newline * 2 + body if body.strip() else newline))


def _self_check() -> int:
    import io
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        log = Path(td) / "log.md"
        header = HEADER.rstrip("\n").encode("utf-8")

        # 新檔固定 LF，中文與多次插入的原始歷史均保留。
        prepend(log, "## 2026-06-29 test-1\n- 中文內容")
        assert log.read_bytes() == header + "\n\n## 2026-06-29 test-1\n- 中文內容\n".encode("utf-8")
        for i in range(2, 6):
            before = log.read_bytes()
            prepend(log, f"## 2026-06-29 test-{i}\n- entry")
            expected = header + f"\n\n## 2026-06-29 test-{i}\n- entry\n\n".encode("utf-8") + before.partition(b"\n")[2]
            assert log.read_bytes() == expected, "多次 prepend 遺失或改寫原正文"

        # LF／CRLF／混合正文：只依 header 行結尾格式化新增段落。
        entry = "## 新段落🙂\r\n- 第一行\r- 第二行\n"
        for name, newline, body in (
            ("lf", b"\n", "\n## 舊段落\n- 保留尾部\n".encode("utf-8")),
            ("crlf", b"\r\n", "\r\n## 舊段落\r\n- 保留尾部\r\n".encode("utf-8")),
            ("mixed", b"\r\n", "\n## 舊段落\r\n- 混合\n- 單獨CR\r尾部".encode("utf-8")),
        ):
            fixture = Path(td) / f"{name}.md"
            fixture.write_bytes(header + newline + body)
            prepend(fixture, entry)
            normalized = "## 新段落🙂\n- 第一行\n- 第二行".encode("utf-8").replace(b"\n", newline)
            assert fixture.read_bytes() == header + newline * 2 + normalized + newline * 2 + body, name

        # 非標準首行完整保留；標準 header 的文字前綴不算精確匹配。
        for name, body in (
            ("nonstandard", b"## first-section\r\n- some content\n"),
            ("header-prefix", header + b" extra\n- old content\n"),
        ):
            fixture = Path(td) / f"{name}.md"
            fixture.write_bytes(body)
            prepend(fixture, "## new-section\n- new content")
            newline = b"\r\n" if body.partition(b"\n")[0].endswith(b"\r") else b"\n"
            expected_entry = b"## new-section" + newline + b"- new content"
            assert fixture.read_bytes() == header + newline * 2 + expected_entry + newline * 2 + body, name

        # 超過 LLM 讀取上限的正文，連末尾無換行標記也必須逐 byte 保留。
        large_body = ("\n" + "歷史記錄\r\n" * 4205 + "尾部哨兵🙂").encode("utf-8")
        large = Path(td) / "large.md"
        large.write_bytes(header + b"\n" + large_body)
        prepend(large, "## newest")
        assert large.read_bytes() == header + b"\n\n## newest\n\n" + large_body

        # CLI 寫入後須立即執行三層預算；跨月舊段搬到月檔且內容保留。
        from datetime import datetime, timedelta
        notes = Path(td) / "notes"
        cli_log = notes / "log.md"
        cli_log.parent.mkdir()
        last_month = datetime.now().replace(day=1) - timedelta(days=1)
        old_section = f"## {last_month:%Y-%m-%d} 舊段"
        old_month_file = notes / f"log-{last_month:%Y-%m}.md"
        cli_log.write_text(HEADER + f"\n{old_section}\n- 可取回\n", encoding="utf-8")
        old_stdin = sys.stdin
        try:
            sys.stdin = io.StringIO("## 2026-11-17 新段\n- 本次寫入")
            assert main([str(cli_log)]) == 0
        finally:
            sys.stdin = old_stdin
        assert old_month_file.is_file() and "- 可取回" in old_month_file.read_text(encoding="utf-8")
        assert old_section not in cli_log.read_text(encoding="utf-8")

        # 無效 UTF-8 不得覆寫原檔。
        invalid = Path(td) / "invalid.md"
        invalid_bytes = header + b"\n\xff\xfe\n"
        invalid.write_bytes(invalid_bytes)
        before_mtime = invalid.stat().st_mtime_ns
        try:
            prepend(invalid, "## newest")
        except UnicodeDecodeError:
            pass
        else:
            raise AssertionError("無效 UTF-8 應拒絕寫入")
        assert invalid.read_bytes() == invalid_bytes
        assert invalid.stat().st_mtime_ns == before_mtime

        # 暫存檔寫到一半失敗時，既有 log 的 bytes 不得被截斷。
        from unittest.mock import patch
        failed = Path(td) / "failed-write.md"
        failed.write_bytes(b"existing history")
        foreign_tmp = failed.with_name(failed.name + ".sle-tmp")
        foreign_tmp.write_bytes(b"other session")
        original_fdopen = os.fdopen
        class PartialFile:
            def __init__(self, fd, mode):
                self.f = original_fdopen(fd, mode)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                self.f.close()
            def write(self, data):
                self.f.write(b"partial")
                raise OSError("injected partial write")
        with patch.object(os, "fdopen", PartialFile):
            try:
                prepend(failed, "new entry")
            except OSError:
                pass
            else:
                raise AssertionError("暫存檔寫失敗應回報")
        assert failed.read_bytes() == b"existing history"
        assert foreign_tmp.read_bytes() == b"other session"

        if os.name != "nt":
            # POSIX 既有 symlink／目錄不可被原子替換；來源檔與連結必須保留。
            target_file = Path(td) / "symlink-original.md"
            target_file.write_bytes(b"original")
            symbolic = Path(td) / "symlink-destination.md"
            symbolic.symlink_to(target_file)
            for nonregular in (symbolic, Path(td)):
                try:
                    _atomic_write(nonregular, b"must not install")
                except OSError:
                    pass
                else:
                    raise AssertionError("POSIX 非一般檔必須拒絕替換")
            assert symbolic.is_symlink() and target_file.read_bytes() == b"original"

            # 原本不存在的目標在安裝前被重建，不得被替換。
            race_target = Path(td) / "posix-new-race.md"
            def race_new(src, dst):
                Path(dst).write_bytes(b"concurrent")
                raise FileExistsError("injected concurrent target")
            with patch.dict(globals(), {"_rename_no_replace": race_new}):
                try:
                    _atomic_write(race_target, b"staged")
                except FileExistsError:
                    pass
                else:
                    raise AssertionError("POSIX 新檔撞名必須拒絕覆蓋")
            assert race_target.read_bytes() == b"concurrent"

        # 空 stdin 由真正 main 入口拒絕；既有檔不寫、新檔不建立。
        original_stdin = sys.stdin
        try:
            for target in (log, Path(td) / "missing.md"):
                before = target.read_bytes() if target.exists() else None
                before_mtime = target.stat().st_mtime_ns if target.exists() else None
                for empty in ("", " \n\t"):
                    sys.stdin = io.StringIO(empty)
                    assert main([str(target)]) == 2, "空 stdin 應 rc=2"
                    assert (target.read_bytes() if target.exists() else None) == before
                    assert (target.stat().st_mtime_ns if target.exists() else None) == before_mtime
        finally:
            sys.stdin = original_stdin

        # 兩個程序同時封存同名來源，目標建立必須是原子且不得覆蓋既有資料。
        import subprocess
        import time
        root = Path(td) / "move-race"
        dst = root / "archive"
        dst.mkdir(parents=True)
        (dst / "same.md").write_bytes(b"existing")
        srcs = [root / "a" / "same.md", root / "b" / "same.md"]
        for i, src in enumerate(srcs):
            src.parent.mkdir()
            src.write_bytes(f"source-{i}".encode())
        barrier = root / "go"
        worker = ("import sys,time; from pathlib import Path; "
                  "sys.path.insert(0,sys.argv[1]); import prepend_log; "
                  "src=Path(sys.argv[2]); ready=Path(sys.argv[3]); ready.touch(); "
                  "go=Path(sys.argv[4]); "
                  "exec('while not go.exists():\\n time.sleep(0.01)'); "
                  "prepend_log._move_into(src,Path(sys.argv[5]),Path(sys.argv[5]).parent)")
        workers = []
        try:
            for i, src in enumerate(srcs):
                workers.append(subprocess.Popen([sys.executable, "-c", worker, str(Path(__file__).resolve().parent),
                                                 str(src), str(root / f"ready{i}"), str(barrier), str(dst)]))
            deadline = time.monotonic() + 15
            while not all((root / f"ready{i}").exists() for i in range(2)) and time.monotonic() < deadline:
                time.sleep(0.01)
            assert all((root / f"ready{i}").exists() for i in range(2)), "併發測試未就緒"
            barrier.touch()
            for proc in workers:
                assert proc.wait(timeout=15) == 0, "併發封存失敗"
        finally:
            for proc in workers:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        assert (dst / "same.md").read_bytes() == b"existing"
        assert sorted(p.read_bytes() for p in dst.glob("same-dup*.md")) == [b"source-0", b"source-1"]
        assert not any(p.exists() for p in srcs)

        # 原子搬移不受支援時，來源和既有目標均不得變更。
        src = root / "unsupported.md"
        src.write_bytes(b"source")
        target = dst / "unsupported.md"
        target.write_bytes(b"target")
        old_rename = globals()["_rename_no_replace"]
        try:
            def unsupported(*args, **kwargs):
                raise OSError("atomic rename unsupported")
            globals()["_rename_no_replace"] = unsupported
            try:
                _move_into(src, dst, root)
            except OSError:
                pass
            else:
                raise AssertionError("不支援原子搬移應拒絕封存")
        finally:
            globals()["_rename_no_replace"] = old_rename
        assert src.read_bytes() == b"source" and target.read_bytes() == b"target"

        # 基底內的字面前綴不能容許 .. 實際逃出信任根。
        try:
            _move_into(src, root / "child" / ".." / "archive", root)
        except ValueError:
            pass
        else:
            raise AssertionError("含 .. 的目標路徑應拒絕")
        assert src.read_bytes() == b"source" and not (root / "child").exists()

        # macOS 缺少 renamex_np 時直接拒絕，不能靜默退回覆寫式 rename。
        from unittest.mock import patch
        import ctypes
        import errno
        from types import SimpleNamespace
        with patch.object(sys, "platform", "darwin"), patch.object(ctypes, "CDLL", return_value=SimpleNamespace()):
            try:
                _rename_no_replace(src, dst / "new.md")
            except OSError:
                pass
            else:
                raise AssertionError("未支援平台應拒絕封存")
        assert src.read_bytes() == b"source" and not (dst / "new.md").exists()

        # Linux 分支以 stub 核對 RENAME_NOREPLACE 旗標與 EEXIST 傳遞；非 Linux 實機證據。
        calls = []
        class FakeRename:
            def __call__(self, *args):
                calls.append(args)
                return -1
        fake = FakeRename()
        with patch.object(sys, "platform", "linux"), patch.object(ctypes, "CDLL", return_value=SimpleNamespace(renameat2=fake)), patch.object(ctypes, "get_errno", return_value=errno.EEXIST):
            try:
                _rename_no_replace(src, target)
            except FileExistsError:
                pass
            else:
                raise AssertionError("Linux EEXIST 必須原樣分類")
        assert calls and calls[0][0] == -100 and calls[0][2] == -100 and calls[0][4] == 1
        assert src.read_bytes() == b"source" and target.read_bytes() == b"target"

        # macOS 原生分支僅做 stub 測試；實機與不同檔案系統仍需驗證。
        class FakeMacRename:
            def __init__(self, code):
                self.code = code
                self.calls = []
            def __call__(self, *args):
                self.calls.append(args)
                return self.code
        fake_mac = FakeMacRename(0)
        with patch.object(sys, "platform", "darwin"), patch.object(ctypes, "CDLL", return_value=SimpleNamespace(renamex_np=fake_mac)):
            _rename_no_replace(src, dst / "mac-new.md")
        assert fake_mac.calls == [(os.fsencode(src), os.fsencode(dst / "mac-new.md"), 0x4)]
        for err in (errno.EEXIST, errno.ENOTSUP):
            fake_mac = FakeMacRename(-1)
            with patch.object(sys, "platform", "darwin"), patch.object(ctypes, "CDLL", return_value=SimpleNamespace(renamex_np=fake_mac)), patch.object(ctypes, "get_errno", return_value=err):
                try:
                    _rename_no_replace(src, target)
                except OSError as exc:
                    assert exc.errno == err
                    assert (isinstance(exc, FileExistsError)) == (err == errno.EEXIST)
                else:
                    raise AssertionError("macOS 錯誤不可被吞掉")
            assert fake_mac.calls and fake_mac.calls[0][2] == 0x4
            assert src.read_bytes() == b"source" and target.read_bytes() == b"target"

        # 真實 symlink／Windows junction 指到別處時，來源不動、目標不建立；不支援就明確印出缺口。
        elsewhere = root / "elsewhere"
        elsewhere.mkdir()
        redirect = root / "redirect"
        link_kind = ""
        try:
            os.symlink(elsewhere, redirect, target_is_directory=True)
            link_kind = "symlink"
        except OSError:
            if sys.platform == "win32":
                result = subprocess.run(["cmd", "/c", "mklink", "/J", str(redirect), str(elsewhere)],
                                        capture_output=True, text=True)
                if result.returncode == 0:
                    link_kind = "junction"
        if link_kind:
            link_src = root / "link-source.md"
            link_src.write_bytes(b"protected")
            try:
                try:
                    _move_into(link_src, redirect / "backlog", root)
                except OSError:
                    pass
                else:
                    raise AssertionError("不得跟隨 symlink／junction 搬移")
                assert link_src.read_bytes() == b"protected" and not (elsewhere / "backlog").exists()
                # 工作區本身的可信路徑可經系統連結（例如 macOS /var）；根內仍逐層檢查。
                moved_link = _move_into(link_src, redirect / "archive", redirect)
                assert moved_link.read_bytes() == b"protected" and not link_src.exists()
            finally:
                if link_kind == "junction":
                    os.rmdir(redirect)
                else:
                    redirect.unlink()
        else:
            print("prepend_log symlink/junction 實機負對照未執行：環境不允許建立連結", file=sys.stderr)

        if os.name == "nt":
            # 建立明確且不繼承的 DACL，實際比較替換前後的 SDDL（不是只看函式回傳值）。
            acl_path = Path(td) / "explicit-acl.md"
            acl_path.write_bytes(b"old")
            def dacl(path, set_acl=False):
                from ctypes import wintypes
                if set_acl:
                    who = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True,
                                         text=True, encoding="utf-8", errors="replace", check=True)
                    sid = re.search(r"S-1-[0-9-]+", who.stdout)
                    if not sid:
                        raise AssertionError("隔離 DACL 測試找不到目前使用者 SID")
                    subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", "*" + sid.group() + ":(F)"],
                                   capture_output=True, check=True)
                adv = ctypes.WinDLL("advapi32", use_last_error=True)
                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                get_info = adv.GetNamedSecurityInfoW
                get_info.argtypes = [wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                     ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                     ctypes.POINTER(ctypes.c_void_p)]
                get_info.restype = wintypes.DWORD
                convert = adv.ConvertSecurityDescriptorToStringSecurityDescriptorW
                convert.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                    ctypes.POINTER(ctypes.c_wchar_p), ctypes.POINTER(wintypes.DWORD)]
                convert.restype = wintypes.BOOL
                kernel.LocalFree.argtypes = [ctypes.c_void_p]
                kernel.LocalFree.restype = ctypes.c_void_p
                sd = ctypes.c_void_p()
                err = get_info(str(path), 1, 4, None, None, None, None, ctypes.byref(sd))
                if err:
                    raise ctypes.WinError(err)
                out = ctypes.c_wchar_p()
                try:
                    if not convert(sd, 1, 4, ctypes.byref(out), None):
                        raise ctypes.WinError(ctypes.get_last_error())
                    return out.value
                finally:
                    if out:
                        kernel.LocalFree(ctypes.cast(out, ctypes.c_void_p))
                    kernel.LocalFree(sd)
            acl_before = dacl(acl_path, True)
            _atomic_write(acl_path, b"new")
            assert acl_path.read_bytes() == b"new" and dacl(acl_path) == acl_before, "ReplaceFileW 未保留 DACL"
            import sle_upgrade
            acl_second = Path(td) / "explicit-acl-upgrade.md"
            acl_second.write_bytes(b"old")
            acl_second_before = dacl(acl_second, True)
            sle_upgrade._atomic_write(acl_second, b"new")
            assert acl_second.read_bytes() == b"new" and dacl(acl_second) == acl_second_before

            # 模擬官方列出的失敗態：1175 原路徑保留、1176 原路徑消失、1177 原路徑被並行重建。
            for code in (1175, 1176, 1177):
                victim = Path(td) / f"replace-error-{code}.md"
                victim.write_bytes(b"original")
                old_acl = dacl(victim, True)
                def fail_replace(path, tmp, code=code):
                    if code in (1176, 1177):
                        path.unlink()
                    if code == 1177:
                        path.write_bytes(b"concurrent")
                    raise OSError(code, "injected ReplaceFileW failure")
                with patch.dict(globals(), {"_windows_replace_file": fail_replace}):
                    try:
                        _atomic_write(victim, b"staged")
                    except OSError as exc:
                        assert str(victim) in str(exc) and "暫存" in str(exc)
                    else:
                        raise AssertionError("ReplaceFileW 錯誤必須回報")
                backups = list(victim.parent.glob(victim.name + ".recovery-*"))
                staged = list(victim.parent.glob(victim.name + ".tmp-*.sle-tmp"))
                assert len(staged) == 1 and staged[0].read_bytes() == b"staged"
                if code == 1177:
                    assert victim.read_bytes() == b"concurrent" and len(backups) == 1
                    assert backups[0].read_bytes() == b"original" and dacl(backups[0]) == old_acl
                else:
                    assert victim.read_bytes() == b"original" and dacl(victim) == old_acl
                    assert (len(backups) == 1) == (code == 1175)
                    if backups:
                        assert backups[0].read_bytes() == b"original" and dacl(backups[0]) == old_acl

            victim = Path(td) / "no-hardlink.md"
            victim.write_bytes(b"original")
            old_acl = dacl(victim, True)
            with patch.object(os, "link", side_effect=OSError("hard link unsupported")):
                try:
                    _atomic_write(victim, b"staged")
                except OSError as exc:
                    assert str(victim) in str(exc) and "暫存" in str(exc)
                else:
                    raise AssertionError("硬連結不支援時不可替換")
            assert victim.read_bytes() == b"original" and dacl(victim) == old_acl
            assert len(list(victim.parent.glob(victim.name + ".tmp-*.sle-tmp"))) == 1

            # 新檔建立時若目的地被其他程序搶先建立，只保留兩份，不覆寫目的地。
            new_path = Path(td) / "new-target-race.md"
            def race_rename(src, dst):
                Path(dst).write_bytes(b"concurrent")
                raise FileExistsError("injected concurrent target")
            with patch.object(os, "rename", side_effect=race_rename):
                try:
                    _atomic_write(new_path, b"staged")
                except OSError as exc:
                    assert "暫存" in str(exc)
                else:
                    raise AssertionError("新目標撞名不可覆蓋")
            assert new_path.read_bytes() == b"concurrent"
            staged = list(new_path.parent.glob(new_path.name + ".tmp-*.sle-tmp"))
            assert len(staged) == 1 and staged[0].read_bytes() == b"staged"

        # 同時取到舊版的兩線可各改一行，舊內容、半行與錯誤覆寫被拒。
        shared = Path(td) / ".rsx" / "notes"
        shared.mkdir(parents=True)
        status = shared / "status.md"
        mission = b"<!-- MISSION_START -->\r\nfixed\r\n<!-- MISSION_END -->\r\n"
        status.write_bytes(mission + b"A: old\r\nB: old\r\n")
        backlog = shared / "BACKLOG.md"
        backlog.write_bytes(b"pending\n" + b"x" * 32000)
        from contextlib import chdir
        with chdir(shared):
            try:
                replace_note_line(Path("status.md"), "A: old", "A: new\nB: forged")
            except ValueError:
                pass
            else:
                raise AssertionError("跨行替換應拒絕")
            replace_note_line(Path("status.md"), "A: old", "A: old")
        with notes_writer(shared):
            try:
                replace_note_line(status, "A: old", "lost")
            except BlockingIOError:
                pass
            else:
                raise AssertionError("並行持鎖時不得落筆")
        status.write_bytes("<!--MISSION_START-->\n甲\n<!--MISSION_END-->\n".encode())
        try:
            replace_note_line(status, "甲", "乙")
        except ValueError:
            pass
        else:
            raise AssertionError("使命的首字不可被局部替換")
        status.write_bytes(mission + b"A: old\r\nB: old\r\n")
        replace_note_line(status, "A: old", "A: log-2026-01.md")
        replace_note_line(status, "B: old", "B: new")
        for before in ("A: old", "B: ne", "fixed"):
            try:
                replace_note_line(status, before, "lost")
            except ValueError:
                pass
            else:
                raise AssertionError("過期、截斷及使命更新須保留原件")
        assert status.read_bytes() == mission + b"A: log-2026-01.md\r\nB: new\r\n"
        replace_note_line(backlog, "pending", "ready")
        assert backlog.read_bytes() == b"ready\n" + b"x" * 32000
        # 凍結引用保留行號，活日誌跨月後依既有日期與原句回查。
        legacy = shared / "log-legacy.md"
        original = b"## 2025-12-10 other\nunique negative\n"
        legacy.write_bytes(original)
        frozen = shared / "log-2025-12.md"
        frozen.write_bytes(b"## 2025-12-10 reference\nscope A only\n")
        (shared / "log.md").write_bytes(b"## 2026-01-01 test A\nnegative: reference excluded\n")
        with notes_writer(shared):
            rotate_notes(shared, today=datetime(2026, 2, 1))
        for current, next_step in (("new", "checked"), ("checked", "done")):
            entry = status.read_text(encoding="utf-8").split("A: ")[1].splitlines()[0]
            assert "negative: reference excluded" in (shared / entry).read_text(encoding="utf-8")
            with notes_writer(shared):
                prepend(shared / "log.md", "## 2026-02-03 update\n" + next_step)
                rotate_notes(shared, today=datetime(2026, 2, 4))
            assert legacy.read_bytes() == original and frozen.read_bytes().splitlines()[1] == b"scope A only"
            replace_note_line(status, "B: " + current, "B: " + next_step)
        replace_note_line(status, "B: done", "B: new")
        external = Path(td) / "copy.md"
        os.link(status, external)
        try:
            replace_note_line(status, "B: new", "lost")
        except OSError:
            pass
        else:
            raise AssertionError("拒絕把共享硬連結當孤立副本")
        assert b"B: new" in external.read_bytes()

    _self_check_rotate()
    print("prepend_log.py self-check OK（原始 bytes／換行／大檔／UTF-8／空輸入）")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if args and args[0] == "--self-check":
        return _self_check()
    if len(args) == 4 and args[0] == "--replace-line":
        try:
            replace_note_line(Path(args[1]), args[2], args[3])
        except (OSError, ValueError) as exc:
            print(f"局部更新中止。{exc}", file=sys.stderr)
            return 2
        return 0
    if len(args) != 1:
        print("Usage: prepend_log.py <log-file>  (content via stdin)", file=sys.stderr)
        print("       prepend_log.py --replace-line <note> <before> <after>", file=sys.stderr)
        print("       prepend_log.py --self-check", file=sys.stderr)
        return 2

    new_content = sys.stdin.read()
    if not new_content.strip():
        print("ERROR: empty stdin、不寫", file=sys.stderr)
        return 2

    log_path = Path(args[0]).absolute()
    notes = log_path.parent
    shared = notes.name.lower() == "notes" and notes.parent.name.lower() == ".rsx"
    try:
        if shared and log_path.name != "log.md":
            raise ValueError("專案日誌只前插至 .rsx/notes/log.md")
        with notes_writer(notes) if shared else nullcontext():
            prepend(log_path, new_content)
            print(f"prepended to {log_path} ({len(new_content)} chars)", file=sys.stderr)
            for action in rotate_notes(notes):
                print(action, file=sys.stderr)
    except (OSError, ValueError) as exc:
        print(f"日誌更新中止，先核對原件再續作。{exc}", file=sys.stderr)
        return 2
    return 0



# ══════════════════════════════════════════════════════════════════════════
# log 三層預算（0.8.97，change add-rsx-record-budget-and-lifecycle）
#
# 判準：log*.md 是用來 grep 的，不是用來讀的。預算的目的是「任何一個檔都能整檔讀」，
# 不是「總量變小」——所以溢出的處理是**搬走**（os.rename／ prepend 到別檔），
# 任何情況下 MUST NOT 刪掉一段歷史。因此本節所有測試的共同不變條件是
# 「段級 sha256 多重集合前後相同」：段落是 atom，搬得再亂也不准少一段、改一個 byte。
#
# 三層同時成立（對照 journald：MaxFileSec／單檔上限／SystemMaxFiles）：
#   第一層 跨月 rotate：活檔 log.md 只准留當月 + 無法歸屬的段落
#   第二層 單檔上限：任何 log*.md > LOG_MAX_BYTES 就切 `-pN`
#   第三層 月檔群上限：超過 LOG_MAX_GROUPS 個**月檔群**就把最舊的整群移 archive/
#
# 歸屬斷言（最重要的一條）：段落標題不是 `## YYYY-MM-DD` 就**不猜**，留在原地。
# 猜錯的代價是把還在用的交接內容搬到沒人會 grep 的archive/，比不搬嚴重得多。
# ══════════════════════════════════════════════════════════════════════════

import hashlib
import os
import re

LOG_MAX_BYTES = 200_000
LOG_MAX_GROUPS = 12
_MONTH_FILE = re.compile(r"\Alog-(\d{4})-(\d{2})(?:-p\d+)?\.md\Z")
_SECTION_AT = re.compile(r"(?m)^## ")
_SECTION_DATE = re.compile(r"\A## (\d{4})-(\d{2})-\d{2}(?:\b|[^0-9])")


def _section_positions(text: str) -> tuple[list[int], bool]:
    """辨識 LF 行界與 Markdown 圍欄，並回報是否有未關閉的圍欄。"""
    starts = []
    fence_char, fence_len, pos = "", 0, 0
    # 只把 LF 視為行界；str.splitlines 也把裸 CR、U+2028 等當行界，
    # 會把同一段的內文錯誤拆成另一個日期段。
    for line in re.findall(r"[^\n]*\n|[^\n]+$", text):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line.rstrip("\r\n"))
        if marker:
            chars = marker.group(1)
            if not fence_char and (chars[0] != "`" or "`" not in marker.group(2)):
                fence_char, fence_len = chars[0], len(chars)
            elif fence_char == chars[0] and len(chars) >= fence_len and not marker.group(2).strip():
                fence_char, fence_len = "", 0
        elif not fence_char and _SECTION_AT.match(line):
            starts.append(pos)
        pos += len(line)
    return starts, bool(fence_char)


def _split_sections(text: str) -> tuple[str, list]:
    """切成 (檔頭, [段落原文…])；`檔頭 + "".join(段落) == text` 恆成立（不丢 bytes）。"""
    starts, _ = _section_positions(text)
    if not starts:
        return text, []
    bounds = starts + [len(text)]
    head = text[:starts[0]]
    return head, [text[bounds[i]:bounds[i + 1]] for i in range(len(starts))]


def _section_month(sec: str):
    m = _SECTION_DATE.match(sec)
    return f"{m.group(1)}-{m.group(2)}" if m else None


def _section_digests(*dirs) -> list:
    """所有 log*.md 的段級 sha256 多重集合（排序後）。rotate 前後必須完全相同。"""
    out = []
    for d in dirs:
        d = Path(d)
        if not d.is_dir():
            continue
        for p in sorted(d.glob("log*.md")):
            _, secs = _split_sections(_read_log_text(p))
            out += [hashlib.sha256(s.rstrip("\r\n").encode("utf-8")).hexdigest() for s in secs]  # 段落間的空行不算內容
    return sorted(out)


def _read_log_text(path: Path) -> str:
    """讀取時保留原始換行，搬遷不可把 CRLF 靜默改為 LF。"""
    _regular_file(path)
    with path.open(encoding="utf-8", newline="") as f:
        return f.read()


def _glue(sections: list[str], tail: str = "") -> str:
    """接起各段：段與段之間留一個空行，檔尾只留一個換行（git diff --check 會擋檔尾空行）。"""
    out = ""
    for s in [*sections, tail]:
        if s:
            nl = "\r\n" if "\r\n" in (out or s) else "\n"
            out += (nl if out and not out.endswith(("\n\n", "\n\r\n")) else "") + s
    body = out.rstrip("\r\n")
    return body + ("\r\n" if out[len(body):].startswith("\r") else "\n") if body else out


def _new_log_text(sections: list[str]) -> str:
    body = _glue(sections)
    first_newline = body.find("\n")
    newline = "\r\n" if first_newline > 0 and body[first_newline - 1] == "\r" else "\n"
    return HEADER.rstrip("\n") + newline * 2 + body


def _all_log_files(notes: Path) -> list:
    files = sorted(notes.glob("log*.md"))
    ar = notes / "archive"
    if ar.is_dir():
        files += sorted(ar.glob("log*.md"))
    return files


def _month_groups(notes: Path) -> set:
    """只數活區：archive/ 是溢出去處，把它算進預算會讓第三層搬完永不收斂。"""
    groups = set()
    for p in sorted(notes.glob("log*.md")):
        m = _MONTH_FILE.match(p.name)
        if m:
            groups.add(f"{m.group(1)}-{m.group(2)}")
    return groups


def _mk(path: Path, sections: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(HEADER.rstrip("\n") + "\n\n" + "".join(sections), encoding="utf-8")


def _sec(day: str, body: str = "- 內容") -> str:
    return f"## {day} 段落 {body}\n{body}\n\n"


def _self_check_rotate() -> int:
    import tempfile
    from datetime import datetime

    with tempfile.TemporaryDirectory() as td:
        notes = Path(td)
        today = datetime(2026, 11, 10)

        # ── 第一層：跨月 rotate ＋ 歸屬斷言 ────────────────────────────
        live = notes / "log.md"
        _mk(live, [_sec("2026-11-03"), _sec("2026-10-15"), _sec("2026-09-02"),
                   "## 沒有日期的段落\n- 留在活檔，不猜\n\n"])
        before = _section_digests(notes)
        acts = rotate_notes(notes, today=today)
        assert acts, "第一層應有動作"
        kept = live.read_text(encoding="utf-8")
        assert "2026-11-03" in kept and "沒有日期的段落" in kept, "當月段與無法歸屬段必須留在活檔"
        assert "2026-10-15" not in kept and "2026-09-02" not in kept, "跨月段未搬走"
        assert "2026-10-15" in (notes / "log-2026-10.md").read_text(encoding="utf-8")
        assert "2026-09-02" in (notes / "log-2026-09.md").read_text(encoding="utf-8")
        assert _section_digests(notes) == before, "第一層搬遷丟失或改寫段落"

        # 既有月檔含前綴相同或完全相同的事件，也不能把活檔的獨立事件當重試丟掉。
        with tempfile.TemporaryDirectory() as collision_dir:
            n = Path(collision_dir)
            short = "## 2026-10-15 同日\n- 已完成 X\n"
            longer = short + "- 備註 Y\n"
            _mk(n / "log.md", [short, short])
            _mk(n / "log-2026-10.md", [longer, short])
            original = _section_digests(n)
            rotate_notes(n, today=today)
            assert _section_digests(n) == original, "前綴或同文事件被誤認重複而遺失"
            rotate_notes(n, today=today)
            assert _section_digests(n) == original, "成功後重跑改變段落多重集合"

        with tempfile.TemporaryDirectory() as missing_newline_dir:
            n = Path(missing_newline_dir)
            _mk(n / "log.md", ["## 2026-10-15 無結尾換行\n原文"])
            _mk(n / "log-2026-10.md", [_sec("2026-10-16")])
            before_bytes = {p.name: p.read_bytes() for p in n.glob("log*.md")}
            result = rotate_notes(n, today=today)
            assert any("SKIP" in x for x in result), "缺少換行須停止搬遷"
            assert {p.name: p.read_bytes() for p in n.glob("log*.md")} == before_bytes, "停止時不可改寫原檔"
            (n / "log.md").write_bytes(b"# log\n\n## 2026-10-15 X\noriginal\r")
            before_bytes = {p.name: p.read_bytes() for p in n.glob("log*.md")}
            result = rotate_notes(n, today=today)
            assert any("SKIP" in x for x in result), "裸 CR 不能當成段落分隔"
            assert {p.name: p.read_bytes() for p in n.glob("log*.md")} == before_bytes, "裸 CR 須保留原檔"

        with tempfile.TemporaryDirectory() as split_dir:
            n = Path(split_dir)
            part = n / "log-2026-10-p2.md"
            _mk(part, ["## 2026-10-15 大段\n" + "x" * 201000 + "\n", _sec("2026-10-16")])
            original = _section_digests(n)
            _split_one_oversized(n, part)
            assert _section_digests(n) == original, "重切分檔須保留全部段落"
            assert "2026-10-15" in part.read_text(encoding="utf-8"), "首個大段須留在原檔"
            assert (n / "log-2026-10-p3.md").exists(), "分檔應使用同月 pN 命名"
            old = n / "log-2026-10-p10.md"
            _mk(old, ["## 2026-10-17 大段\n" + "x" * 201000 + "\n", _sec("2026-10-18")])
            _mk(n / "log-2026-10-p12.md", [_sec("2026-10-19")])
            before_bytes = {p.name: p.read_bytes() for p in n.glob("log*.md")}
            assert any("SKIP" in a for a in _split_one_oversized(n, old)), "有後續分檔不可改變順序"
            assert {p.name: p.read_bytes() for p in n.glob("log*.md")} == before_bytes, "跳過時原檔不變"
            mother = n / "log-2026-10.md"
            _mk(mother, ["## 2026-10-20 大段\n" + "x" * 201000 + "\n", _sec("2026-10-21")])
            before_bytes = {p.name: p.read_bytes() for p in n.glob("log*.md")}
            assert any("SKIP" in a for a in _split_one_oversized(n, mother)), "母檔有後續分檔不可改變順序"
            assert {p.name: p.read_bytes() for p in n.glob("log*.md")} == before_bytes, "母檔跳過時原檔不變"
            _mk(n / "log.md", [_sec("2026-10-15")])
            (n / "log-2026-10.md").write_text("既有檔頭沒有換行", encoding="utf-8")
            before_bytes = {p.name: p.read_bytes() for p in n.glob("log*.md")}
            result = rotate_notes(n, today=today)
            assert any("檔頭缺少結尾換行" in x for x in result), "檔頭缺少換行須停止搬遷"
            assert {p.name: p.read_bytes() for p in n.glob("log*.md")} == before_bytes, "停止時不可改寫原檔"

        with tempfile.TemporaryDirectory() as crlf_dir:
            n = Path(crlf_dir)
            section = b"## 2026-10-15 CRLF\r\noriginal\r\n"
            (n / "log.md").write_bytes(b"# log\r\n\r\n" + section)
            before = _section_digests(n)
            rotate_notes(n, today=today)
            assert _section_digests(n) == before, "搬遷不可改寫 CRLF 段落位元組"
            assert section in (n / "log-2026-10.md").read_bytes(), "原始 CRLF 段落必須保留"

        with tempfile.TemporaryDirectory() as fence_dir:
            n = Path(fence_dir)
            section = "## 2026-10-15 紀錄\n```markdown\n## 2026-09-01 範例\ncode\n```\n"
            _mk(n / "log.md", [section])
            rotate_notes(n, today=today)
            assert section in _read_log_text(n / "log-2026-10.md").replace("\r\n", "\n"), "code fence 內標題不得拆離日誌"
            assert not (n / "log-2026-09.md").exists(), "code fence 的範例日期不得變成月檔"
            for marker in ("~~~", "````"):
                text = f"## 2026-10-15 事件\n{marker}markdown\n## 2026-09-01 範例\n{marker}\n## 2026-11-01 另一事件\n"
                _, parts = _split_sections(text)
                assert len(parts) == 2 and "2026-09-01" in parts[0], f"{marker} 內標題不可拆段"
            for separator in ("\r", "\v", "\f", "\x85", "\u2028", "\u2029"):
                text = f"## 2026-10-15 事件\n文字{separator}## 2026-09-01 內文\n"
                _, parts = _split_sections(text)
                assert len(parts) == 1 and parts[0] == text, f"{separator!r} 不可視為行界"
            weird = "## 2026-10-15 異常換行\n文字\r## 2026-09-01 內文\n"
            (n / "log.md").write_bytes((HEADER + "\n" + weird).encode("utf-8"))
            rotate_notes(n, today=today)
            assert weird in _read_log_text(n / "log-2026-10.md"), "裸 CR 不得使同一段被拆移"
            assert not (n / "log-2026-09.md").exists(), "裸 CR 後的日期不是新段落"
        for html in ("<pre>\n## 2026-09-01 範例\n</pre>", "<!--\n## 2026-09-01 範例\n-->"):
            with tempfile.TemporaryDirectory() as html_dir:
                n = Path(html_dir)
                html_live = n / "log.md"
                html_live.write_bytes((HEADER + "\n## 2026-10-15 事件\n" + html + "\n").encode("utf-8"))
                original = html_live.read_bytes()
                assert any("HTML 區塊" in a for a in rotate_notes(n, today=today)), "HTML 區塊不可猜測拆段"
                assert html_live.read_bytes() == original and len(list(n.glob("log*.md"))) == 1, "跳過時須保留原檔"
            with tempfile.TemporaryDirectory() as target_html_dir:
                n = Path(target_html_dir)
                _mk(n / "log.md", [_sec("2026-10-15")])
                (n / "log-2026-10.md").write_bytes((HEADER + "\n" + html + "\n").encode("utf-8"))
                original = {p.name: p.read_bytes() for p in n.glob("log*.md")}
                assert any("HTML 區塊" in a for a in rotate_notes(n, today=today)), "目的月檔 HTML 區塊不可改寫"
                assert {p.name: p.read_bytes() for p in n.glob("log*.md")} == original, "目的月檔不安全時須保留兩檔"
        with tempfile.TemporaryDirectory() as target_fence_dir:
            n = Path(target_fence_dir)
            _mk(n / "log.md", [_sec("2026-10-15")])
            (n / "log-2026-10.md").write_bytes((HEADER + "\n```text\n未閉合\n").encode("utf-8"))
            original = {p.name: p.read_bytes() for p in n.glob("log*.md")}
            assert any("圍欄未關閉" in a for a in rotate_notes(n, today=today)), "目的月檔的未閉合圍欄不可改寫"
            assert {p.name: p.read_bytes() for p in n.glob("log*.md")} == original, "未閉合圍欄須保留原檔"
        with tempfile.TemporaryDirectory() as source_fence_dir:
            n = Path(source_fence_dir)
            (n / "log.md").write_bytes((HEADER + "\n## 2026-10-15 新事件\n```text\n未閉合\n").encode("utf-8"))
            _mk(n / "log-2026-10.md", [_sec("2026-10-16")])
            original = {p.name: p.read_bytes() for p in n.glob("log*.md")}
            assert any("圍欄未關閉" in a for a in rotate_notes(n, today=today)), "來源未閉合圍欄不可搬移"
            assert {p.name: p.read_bytes() for p in n.glob("log*.md")} == original, "來源未閉合圍欄須保留原檔"

        # ── 第二層：單檔逾量切 -pN（段級守恒；單段超量准許留超限並標 ponytail）──
        fat = notes / "log-2026-08.md"
        _mk(fat, [_sec(f"2026-08-{(i % 28) + 1:02d}", "- " + "長" * 600) for i in range(90)])
        assert fat.stat().st_size > LOG_MAX_BYTES, " fixture 沒造出逾量檔"
        before = _section_digests(notes)
        rotate_notes(notes, today=today)
        over = [p for p in notes.glob("log-2026-08*.md") if p.stat().st_size > LOG_MAX_BYTES]
        assert not over, f"第二層未切分：{[(p.name, p.stat().st_size) for p in over]}"
        assert _section_digests(notes) == before, "第二層切分丟失或改寫段落"
        assert any(p.name == "log-2026-08-p2.md" for p in notes.glob("log-2026-08*.md")), "未產生 -pN"

        # ── 第三層：月檔群上限，整群移 archive/（os.rename，不刪）────────
        for i in range(1, 15):
            _mk(notes / f"log-2026-{i:02d}.md", [_sec(f"2026-{i:02d}-05")])
        before = _section_digests(notes, notes / "archive")
        rotate_notes(notes, today=today)
        groups = _month_groups(notes)
        assert len(groups) <= LOG_MAX_GROUPS, f"第三層未收斂：{len(groups)} 群"
        assert (notes / "archive" / "log-2026-01.md").is_file(), "最舊群未整群移入 archive/"
        assert not (notes / "log-2026-01.md").exists(), "移走後活區還留有同名檔"
        assert live.exists(), "活檔不得被第三層移走"
        assert _section_digests(notes, notes / "archive") == before, "第三層移群丟失段落"

        # ── 歸屬斷言（3.1）：活檔只准當月段、每份月檔內的段全屬該月 ──────────
        #   sha256 多重集合抓不到「內容一 byte 不丟、只是放錯檔」，所以要另外斷言。
        for p in sorted(notes.glob("log*.md")):
            m = _MONTH_FILE.match(p.name)
            want = "2026-11" if m is None else f"{m.group(1)}-{m.group(2)}"
            for s in _split_sections(p.read_text(encoding="utf-8"))[1]:
                got = _section_month(s)
                assert got in (None, want), f"{p.name} 混入 {got} 段（應全屬 {want}）"

        # ── 第三層按「檔名日期序」不按 mtime（3.2）：讓兩者故意互相矛盾 ──────
        with tempfile.TemporaryDirectory() as td2:
            n2 = Path(td2)
            for i in range(1, 14):                        # 13 群 → 逾 12，該移走最舊的 2026-01
                _mk(n2 / f"log-2026-{i:02d}.md", [_sec(f"2026-{i:02d}-05")])
            os.utime(n2 / "log-2026-13.md", (1_000, 1_000))   # 日期最新的卻有最舊 mtime
            os.utime(n2 / "log-2026-01.md", (2_000, 2_000))
            before2 = _section_digests(n2, n2 / "archive")
            assert rotate_notes(n2, today=datetime(2026, 12, 1)), "第三層未動作"
            assert (n2 / "archive" / "log-2026-01.md").is_file(), "未移走檔名日期最舊的群"
            assert not (n2 / "log-2026-01.md").exists()
            assert (n2 / "log-2026-13.md").exists(), "按 mtime 排序了（該按檔名日期序）"
            assert _section_digests(n2, n2 / "archive") == before2, "移群丟失段落"

        # ── 冪等：連跑第二次必須零動作、零位元組變動 ────────────────────
        snapshot = {p: p.read_bytes() for p in _all_log_files(notes)}
        again = rotate_notes(notes, today=today)
        assert again == [], f"第二次不該有動作，卻有 {again}"
        assert {p: p.read_bytes() for p in _all_log_files(notes)} == snapshot, "第二次改到檔"

        # ── 負對照：故意抽掉一段，不變條件必須變紅（證明測試不是空轉）────
        victim = notes / "log-2026-05.md"
        good = _section_digests(notes, notes / "archive")
        original = victim.read_bytes()
        head, secs = _split_sections(victim.read_text(encoding="utf-8"))
        assert len(secs) == 1
        victim.write_text(head, encoding="utf-8")
        assert _section_digests(notes, notes / "archive") != good, "不變條件抓不到抽段＝測試是空的"
        victim.write_bytes(original)
        assert _section_digests(notes, notes / "archive") == good

    print("prepend_log.py rotate self-check OK（跨月／單檔切分／月檔群／冪等／負對照）")
    return 0


def _windows_replace_file(path: Path, tmp: Path) -> None:
    """用 ReplaceFileW 保留目標 DACL，不忽略 ACL 或屬性合併錯誤。"""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    fn = kernel.ReplaceFileW
    fn.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                   wintypes.LPVOID, wintypes.LPVOID]
    fn.restype = wintypes.BOOL
    if not fn(str(path), str(tmp), None, 0, None, None):
        raise ctypes.WinError(ctypes.get_last_error())


def _windows_install(path: Path, tmp: Path, previous) -> None:
    """可信目錄、單寫者前提；新檔安裝及失敗還原 no-clobber，不保證非合作並行更新。"""
    import stat
    import uuid
    if previous is None:
        try:
            os.rename(tmp, path)  # Windows no-replace；新目標若並行出現就失敗。
        except OSError as exc:
            raise OSError(f"新檔未能安全安裝；保留暫存 {tmp}：{exc}") from exc
        return
    if not stat.S_ISREG(previous.st_mode) or getattr(previous, "st_file_attributes", 0) & 0x400:
        raise OSError(f"拒絕替換非一般檔或重解析點；保留原檔 {path} 與暫存 {tmp}")
    backup = path.with_name(path.name + ".recovery-" + uuid.uuid4().hex)
    try:
        os.link(path, backup, follow_symlinks=False)  # no-clobber；不支援則不替換。
    except OSError as exc:
        raise OSError(f"無法建立安全復原連結；保留原檔 {path} 與暫存 {tmp}：{exc}") from exc
    try:
        _windows_replace_file(path, tmp)
    except OSError as exc:
        # ReplaceFileW 1176/1177 可能移走目標；只在無目標時嘗試 no-replace 還原。
        if not os.path.lexists(path):
            try:
                os.rename(backup, path)
            except OSError:
                pass  # 目標被重建或無法還原：備份仍在，交人處理。
        locations = f"原路徑 {path}；復原連結 {backup}；新暫存 {tmp}"
        raise OSError(f"ReplaceFileW 失敗，保留可用資料（{locations}）：{exc}") from exc
    # 僅成功後移除本次 hard link；原路徑已是完整新檔。
    try:
        backup.unlink()
    except OSError as exc:
        print(f"WARN 無法清理復原連結 {backup}：{exc}", file=sys.stderr)


def _atomic_write(path: Path, data: bytes) -> None:
    """寫檔走 tmp→replace：崩在寫一半也不會留下半截 log（備援：原檔仍在 replace 前完整）。

    `finally` 清掉自己造的 tmp：留著它會被 `--check-notes` 判成「notes/ 內非白名單檔」，
    而那條紅牌沒有任何 fix 動作（工具自己留下的垃圾卻要人清）。只準刪這個副檔名。
    """
    import tempfile
    import stat
    try:
        previous = path.lstat()
    except FileNotFoundError:
        previous = None
    if os.name != "nt" and previous is not None and (
            not stat.S_ISREG(previous.st_mode) or getattr(previous, "st_file_attributes", 0) & 0x400):
        raise OSError(f"拒絕替換非一般檔或重解析點：{path}")
    fd, name = tempfile.mkstemp(prefix=path.name + ".tmp-", suffix=".sle-tmp", dir=path.parent)
    tmp = Path(name)
    retain_tmp = False
    try:
        # POSIX 原有一般檔沿用 rwx 權限；特殊位元不沿用。Windows 不以 chmod 模擬 ACL。
        if os.name != "nt" and previous is not None and stat.S_ISREG(previous.st_mode):
            os.fchmod(fd, stat.S_IMODE(previous.st_mode) & 0o777)
        with os.fdopen(fd, "wb") as f:
            fd = None
            f.write(data)
        if os.name == "nt":
            try:
                _windows_install(path, tmp, previous)
            except OSError:
                retain_tmp = True
                raise
        elif previous is None:
            # 新檔仍須 no-clobber：檢查之後可能已有另一個程序建立目標。
            _rename_no_replace(tmp, path)
        else:
            os.replace(tmp, path)
    finally:
        if fd is not None:
            os.close(fd)
        if not retain_tmp and tmp.exists():
            tmp.unlink()


def _part_no(name: str) -> int:
    """切分檔編號；沒有 `-pN` 視為 1（`log.md` 與月檔本體都是最新的一份）。"""
    m = re.search(r"-p(\d+)\.md\Z", name)
    return int(m.group(1)) if m else 1


def _live_parts(notes: Path) -> list:
    """活檔群 = `log.md` 與它的切分檔 `log-pN.md`（沒有月份名的那些）。

    排序 SHALL 照 `-pN` **數值**：字典序會把 `log-p10` 排在 `log-p2` 前面，而第一層照這個
    順序把段落餵進月檔（實測 12 份切分檔 → 月檔段序 01,02,03,28…36,04…27，
    「最新在最上」的慣例被弄亂；段級 sha256 守恒，屬順序錯、不是遺失）。
    """
    parts = [p for p in notes.glob("log*.md") if re.fullmatch(r"log(?:-p\d+)?\.md", p.name)]
    return sorted(parts, key=lambda p: (p.name != "log.md", _part_no(p.name), p.name))


def _rename_no_replace(src: Path, dst: Path) -> None:
    """單次原子搬移且不覆寫：Windows、Linux 或 macOS；不支援時 fail closed。"""
    import errno
    if sys.platform == "win32":
        # Windows 的 os.rename 對既存目標報 FileExistsError，不使用 replace。
        os.rename(src, dst)
        return
    if sys.platform.startswith("linux"):
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        fn = getattr(libc, "renameat2", None)
        if fn is None:
            raise OSError(errno.ENOTSUP, "renameat2 不可用，拒絕不安全的封存", str(src))
        fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        fn.restype = ctypes.c_int
        if fn(-100, os.fsencode(src), -100, os.fsencode(dst), 1) != 0:  # AT_FDCWD, RENAME_NOREPLACE
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), str(src), None, str(dst))
        return
    if sys.platform == "darwin":
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        fn = getattr(libc, "renamex_np", None)
        if fn is None:
            raise OSError(errno.ENOTSUP, "renamex_np 不可用，拒絕不安全的封存", str(src))
        fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        fn.restype = ctypes.c_int
        if fn(os.fsencode(src), os.fsencode(dst), 0x4) != 0:  # RENAME_EXCL
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), str(src), None, str(dst))
        return
    raise OSError(errno.ENOTSUP, "平台缺少已驗證的原子不覆寫搬移，拒絕封存", str(src))


def _safe_directory_beneath(trusted_root: Path, dst_dir: Path) -> Path:
    """可解析可信根的祖先；根內逐層拒絕連結或重解析點。"""
    import stat
    if any(part in (".", "..") for part in dst_dir.parts):
        raise ValueError(f"封存路徑不可包含 dot-segment：{dst_dir}")
    base = trusted_root.absolute()
    relative = dst_dir.absolute().relative_to(base)
    directory = base.resolve(strict=True)
    if not directory.is_dir():
        raise OSError(f"信任根不是目錄：{base}")
    for part in relative.parts:
        directory = directory / part
        try:
            info = directory.lstat()
        except FileNotFoundError:
            directory.mkdir(exist_ok=True)
            info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise OSError(f"拒絕使用連結、重解析點或非目錄：{directory}")
    return directory


def _move_into(src: Path, dst_dir: Path, trusted_root: Path) -> Path:
    """搬檔進 dst_dir，永不覆寫：目的地已有同名檔就加 `-dupN` 讓它搬得動。

    實測指紋：`archive/` 已有 `log-2026-01.md` 時 `os.rename` 在 Windows 拋
    `FileExistsError` → `--fix-notes` 之後每次都 rc=2，它後面的封存步驟全部不再執行，
    而 `--check-notes` 仍 rc=0 並保證那條 AUTO 有出口。撞名要搬得動，不准把整條出口弄死。
    """
    import stat
    st = src.lstat()
    if not stat.S_ISREG(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
        raise OSError(f"拒絕封存非一般檔案或重解析點：{src}")
    # 信任根以外的系統祖先（例如 macOS /var）允許連結；根內各層不得跟隨。
    # ponytail: 逐層檢查不能防檢查後被並行替換；呼叫者仍須確保資料目錄可信且單寫者。
    dst_dir = _safe_directory_beneath(trusted_root, dst_dir)
    dst = dst_dir / src.name
    k = 2
    while True:
        try:
            _rename_no_replace(src, dst)
            break
        except FileExistsError:
            dst = dst_dir / f"{src.stem}-dup{k}{src.suffix}"
            k += 1
    return dst


def _group_parts(notes: Path, month: str) -> list:
    pat = re.compile(rf"\Alog-{re.escape(month)}(?:-p(\d+))?\.md\Z")
    hits = [(pat.match(p.name).group(1), p) for p in notes.glob("log*.md") if pat.match(p.name)]
    return [p for _, p in sorted(hits, key=lambda t: (int(t[0] or 1), t[1].name))]


def _next_part_index(notes: Path, stem: str) -> int:
    """只新增切分檔、永不合併回收：避免「重切後遺留舊 -pN」造成同一段出現兩次。"""
    pattern = re.compile(rf"^{re.escape(stem)}-p(\d+)\.md$")
    indices = [int(m.group(1)) for p in notes.glob(f"{stem}-p*.md")
               if (m := pattern.fullmatch(p.name))]
    return max([1, *indices]) + 1


def _split_one_oversized(notes: Path, path: Path) -> list:
    """第二層：把一個逾 LOG_MAX_BYTES 的檔就地切出 -pN（只動這一個檔＋新增檔，不刪不併）。"""
    part = re.fullmatch(r"(log(?:-\d{4}-\d{2})?)-p(\d+)\.md", path.name)
    if part:
        stem, number = part.group(1), int(part.group(2))
        pattern = re.compile(rf"^{re.escape(stem)}-p(\d+)\.md$")
        if any((m := pattern.fullmatch(p.name)) and int(m.group(1)) > number
               for p in notes.glob(f"{stem}-p*.md")):
            return [f"SKIP {path.name}：已有後續分檔，安全重切需先確認段落順序"]
    else:
        stem = path.name[:-3]
        if any(re.fullmatch(rf"{re.escape(stem)}-p\d+\.md", p.name)
               for p in notes.glob(f"{stem}-p*.md")):
            return [f"SKIP {path.name}：已有後續分檔，安全重切需先確認段落順序"]
    text = _read_log_text(path)
    if re.search(r"(?m)^ {0,3}<[A-Za-z!/?]", text):
        return [f"SKIP {path.name}：包含 HTML 區塊，請先人工確認日誌段落邊界"]
    if _section_positions(text)[1]:
        return [f"SKIP {path.name}：程式圍欄未關閉，請先人工確認日誌段落邊界"]
    head, secs = _split_sections(text)
    if len(secs) < 2:
        # shortcut: 單段就超過上限時不切（切了也沒用），上限由寫入端預算守住；
        #              要升級就改成按行硬切，但會破掉「一段一事件」的 grep 單位。
        # 報告文字 SHALL 講清「這一步不會發生、要誰做」：只印「不切」會讓 --check-notes
        # 那條 AUTO（保證有出口）變成報了卻永不收斂的幽靈承諾。
        return [f"SKIP {path.name} 單段逾 {LOG_MAX_BYTES} bytes：腳本不切（切了也沒用），"
                "需人工把該段拆成兩個 `## YYYY-MM-DD` 段落——驗證器不猜段落邊界"]
    batches = [[]]
    cur = len(head.encode("utf-8"))
    for s in secs:
        b = len(s.encode("utf-8"))
        if batches[-1] and cur + b > LOG_MAX_BYTES:
            batches.append([])
            cur = 0
        batches[-1].append(s)
        cur += b
    actions = []
    stem = re.sub(r"-p\d+$", "", path.name[:-3])
    # 與第一層同一條紀律：**先寫切出的 -pN，全部落地後才縮小原檔**。
    # 反過來的話，寫 -pN 中途失敗就兩邊都沒有那個批次（同 rotate 的實測失敗窗口）。
    for batch in batches[1:]:
        p = notes / f"{stem}-p{_next_part_index(notes, stem)}.md"
        _atomic_write(p, _new_log_text(batch).encode("utf-8"))
        actions.append(f"split {path.name} → {p.name}")
    _atomic_write(path, (head + _glue(batches[0])).encode("utf-8"))
    return actions


def rotate_notes(notes, today=None) -> list:
    """log 三層預算（唯一執行者；由 prepend CLI、`sle_upgrade.py --fix-notes` 與 self-check 呼叫）。

    只做搬移，永不刪：搬掉的段落一律能在 `notes/log*.md` 或 `notes/archive/log*.md`
    用同一個 ID／日期 grep 回來。回傳做過的事，沒做事回空清單（冪等）。
    """
    notes = Path(notes)
    today = today or datetime.now()
    this_month = f"{today:%Y-%m}"
    actions: list = []

    # ── 第一層：跨月 rotate。活檔群只准留當月 + 無法歸屬的段落 ─────────────
    #
    # 寫入順序是這條路徑上唯一會永久丟歷史的地方，所以**先寫月檔、全部寫成功之後才砍活檔**。
    # 舊順序（先砍、再寫月檔）在中間任何一步失敗時兩邊都沒有該段：實測把目標月檔做成含
    # 0xff 的壞檔 → UnicodeDecodeError、把目標月檔做成目錄 → Permission denied，兩種都讓
    # 「只在活檔裡出現過一次」的關鍵段消失，而 tool 之後再跑 rc 回到 0，遺失是無聲的。
    # 现在的失敗方向是「兩邊都有同一份」（重複，可 grep 看出、不遺失），這才是可接受的殘局。
    moved_by_month: dict = {}
    pending: dict = {}                  # 活檔 → (head, keep)：月檔全部落地後才動它
    for path in _live_parts(notes):
        text = _read_log_text(path)
        # shortcut: HTML block 也能包含不屬於 Markdown 的 ##；在支援完整解析前不猜邊界。
        if re.search(r"(?m)^ {0,3}<[A-Za-z!/?]", text):
            return [f"SKIP {path.name}：包含 HTML 區塊，請先人工確認日誌段落邊界"]
        if _section_positions(text)[1]:
            return [f"SKIP {path.name}：程式圍欄未關閉，請先人工確認日誌段落邊界"]
        head, secs = _split_sections(text)
        keep, past = [], []
        for s in secs:
            m = _section_month(s)
            if m is None or m == this_month:
                keep.append(s)          # 歸屬斷言：日期讀不出來就留在原地，不猜
            else:
                past.append((m, s))
        if not past:
            continue
        for m, s in past:
            moved_by_month.setdefault(m, []).append(s)
        pending[path] = (head, keep, len(past))

    if any(not s.endswith("\n") for secs in moved_by_month.values() for s in secs):
        # shortcut: 無換行的段落接到其他內容會黏在一起；保留原檔，人工補分隔後再搬。
        return ["SKIP 跨月搬遷：待搬段落缺少結尾換行，保留原檔並請人工確認"]
    for month in moved_by_month:
        target = notes / f"log-{month}.md"
        if target.exists():
            target_text = _read_log_text(target)
            if re.search(r"(?m)^ {0,3}<[A-Za-z!/?]", target_text):
                return [f"SKIP {target.name}：包含 HTML 區塊，請先人工確認日誌段落邊界"]
            if _section_positions(target_text)[1]:
                return [f"SKIP {target.name}：程式圍欄未關閉，請先人工確認日誌段落邊界"]
            head, _ = _split_sections(target_text)
            if head and not head.endswith("\n"):
                return [f"SKIP 跨月搬遷：{target.name} 檔頭缺少結尾換行，保留原檔並請人工確認"]

    for month in sorted(moved_by_month):
        target = notes / f"log-{month}.md"
        secs = moved_by_month[month]
        if target.exists():
            head, body = _split_sections(_read_log_text(target))
            joined = "".join(body)
            # shortcut: 中途失敗後重跑可能留下重複段落；沒有搬遷交易記錄時，無法區分
            # 真正重複事件與上次已寫入的段落。保留全部，升級需可驗證的交易記錄。
            _atomic_write(target, (head + _glue(secs, joined)).encode("utf-8"))
        else:
            _atomic_write(target, _new_log_text(secs).encode("utf-8"))
        actions.append(f"prepend {len(secs)} 段 → log-{month}.md（新段在前）")

    for path, (head, keep, n_past) in pending.items():
        _atomic_write(path, (head + _glue(keep) if keep else _glue([head])).encode("utf-8"))
        actions.append(f"rotate {path.name} → 月檔 {n_past} 段")

    # 僅切分已知活檔和受管月檔。未識別的歷史原件保持原位。
    for path in sorted(_live_parts(notes) + [p for p in notes.glob("log*.md") if _MONTH_FILE.match(p.name)]):
        if path.stat().st_size > LOG_MAX_BYTES:
            actions += _split_one_oversized(notes, path)

    # ── 第三層：月檔群上限，最舊的整群 os.rename 進 archive/（不刪）────────
    months = set()
    for p in notes.glob("log*.md"):
        mm = _MONTH_FILE.match(p.name)
        if mm:
            months.add(f"{mm.group(1)}-{mm.group(2)}")   # 一群＝同月的所有 -pN，不按 mtime
    groups = sorted(months)
    excess = len(groups) - LOG_MAX_GROUPS
    if excess > 0:
        archive = notes / "archive"
        archive.mkdir(parents=True, exist_ok=True)
        for month in groups[:excess]:
            for p in _group_parts(notes, month):
                _move_into(p, archive, notes)       # 同盤原子 move，不覆寫目的地
            actions.append(f"archive 整群 log-{month}*.md")

    return actions

if __name__ == "__main__":
    sys.exit(main())
