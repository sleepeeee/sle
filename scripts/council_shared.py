#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""council.py 拆檔後的共用底層——從 council.py 搬出（系統性重構 0.8.85）。

只放「兩個以上模組都要用」的頂層名字：退出碼常數、臂別環境變數與模型名、
`_ArmUnavailable`、`_is_reparse_entry` 這類共用協作者。依賴單向：
本檔不 import 任何其他 council 檔，葉模組只 import 本檔，入口 import 葉模組與本檔。

另外兩群邊界守門也在本檔：(1)「把一個目錄變成只有本使用者能動」的純機制——reparse point
偵測、私有 temp 根、Windows security descriptor／ACL 驗證、POSIX 權限驗證；(2) 掃描根目錄
的攔截——敏感路徑、dot-segment、跨不到的工作樹、Windows 不支援的根。它們原本各打算開一檔，
實測分派後只剩 1 個函式自成一群，為一個函式開一支檔不是架構更清晰，所以一併進本檔（design D8a）。
`_verify_windows_private_temp_acl` 不在這裡——它只被 self-check 用，tasks 3.1
已把它搬進 `_self_check` 內。

被 self-check 換掉的名字若住在這一欄，fake MUST 打在本模組（`council_shared.<name> = fake`），
且入口 MUST NOT 用 `from council_shared import <name>` 取它——from-import 是拷貝綁定，
會拿到換掉之前的那個，測試就靜默失效。逐條宣告見本腳本的 PATCH_SITES。

"""
from __future__ import annotations

import contextlib
import os
import stat
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import BinaryIO

SENSITIVE_SCAN_DIRS = frozenset({
    ".git", ".ssh", ".aws", ".azure", ".kube", ".gnupg", ".config", ".gemini", ".claude", ".codex",
    ".agents", ".docker", ".venv", "venv", "node_modules", "__pycache__", "appdata", "user data",
    ".mozilla", "opera software", "chromedebug-data",
})


def _is_reparse_entry(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError as exc:
        raise _ArmUnavailable(f"council seat could not inspect {path}: {exc}") from exc
    attrs = getattr(info, "st_file_attributes", 0)
    return stat.S_ISLNK(info.st_mode) or bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


class _SecureDirectory:
    def __init__(self, path: Path, handle: int, close_handle: Callable[[int], None],
                 create_child: Callable[[int, str], int], create_file: Callable[[int, str], BinaryIO],
                 create_temporary_file: Callable[[int], BinaryIO],
                 open_child: Callable[[int, str], int] | None = None):
        self.path = path
        self.handle = handle
        self._close_handle = close_handle
        self._create_child = create_child
        self._create_file = create_file
        self._create_temporary_file = create_temporary_file
        self._open_child = open_child

    @contextlib.contextmanager
    def child(self, name: str) -> Iterator["_SecureDirectory"]:
        if name in {"", ".", ".."} or "/" in name or "\\" in name:
            raise _ArmUnavailable(f"Secure private temp refuses an unsafe entry name: {name!r}")
        handle = self._create_child(self.handle, name)
        child = _SecureDirectory(self.path / name, handle, self._close_handle,
                                  self._create_child, self._create_file, self._create_temporary_file,
                                  self._open_child)
        try:
            yield child
        finally:
            self._close_handle(handle)

    @contextlib.contextmanager
    def ensure_child(self, name: str) -> Iterator["_SecureDirectory"]:
        if name in {"", ".", ".."} or "/" in name or "\\" in name:
            raise _ArmUnavailable(f"Secure private temp refuses an unsafe entry name: {name!r}")
        if self._open_child is None:
            raise _ArmUnavailable("Secure directory cannot reopen a child relative to its pinned handle")
        try:
            handle = self._open_child(self.handle, name)
        except FileNotFoundError:
            try:
                handle = self._create_child(self.handle, name)
            except FileExistsError:
                try:
                    handle = self._open_child(self.handle, name)
                except OSError as exc:
                    raise _ArmUnavailable(f"Secure private temp child open failed for {self.path / name}: {exc}") from exc
            except _ArmUnavailable:
                raise
            except OSError as exc:
                raise _ArmUnavailable(f"Secure private temp child creation failed for {self.path / name}: {exc}") from exc
        except _ArmUnavailable:
            raise
        except OSError as exc:
            raise _ArmUnavailable(f"Secure private temp child open failed for {self.path / name}: {exc}") from exc
        child = _SecureDirectory(self.path / name, handle, self._close_handle,
                                 self._create_child, self._create_file, self._create_temporary_file,
                                 self._open_child)
        try:
            yield child
        finally:
            self._close_handle(handle)

    def create_file(self, name: str) -> BinaryIO:
        if name in {"", ".", ".."} or "/" in name or "\\" in name:
            raise _ArmUnavailable(f"Secure private temp refuses an unsafe entry name: {name!r}")
        return self._create_file(self.handle, name)

    def create_temporary_file(self) -> BinaryIO:
        return self._create_temporary_file(self.handle)


@contextlib.contextmanager
def _secure_directory(path: Path, *, read_control: bool = False,
                      creation_security_descriptor: int | None = None) -> Iterator[_SecureDirectory]:
    """Open/create a directory tree without following reparse points or path-switched parents."""
    if not path.is_absolute() or any(part in {".", ".."} for part in path.parts[1:]):
        raise _ArmUnavailable(f"Secure directory path must be absolute and normalized: {path}")

    if os.name == "nt":
        import ctypes
        import msvcrt
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ntdll = ctypes.WinDLL("ntdll")
        create_file = kernel32.CreateFileW
        create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        create_file.restype = wintypes.HANDLE
        get_info = kernel32.GetFileInformationByHandleEx
        get_info.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        get_info.restype = wintypes.BOOL
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL

        class _FileAttributeTagInfo(ctypes.Structure):
            _fields_ = [("FileAttributes", wintypes.DWORD), ("ReparseTag", wintypes.DWORD)]

        class _UnicodeString(ctypes.Structure):
            _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT),
                        ("Buffer", wintypes.LPWSTR)]

        class _ObjectAttributes(ctypes.Structure):
            _fields_ = [("Length", wintypes.ULONG), ("RootDirectory", wintypes.HANDLE),
                        ("ObjectName", ctypes.POINTER(_UnicodeString)), ("Attributes", wintypes.ULONG),
                        ("SecurityDescriptor", wintypes.LPVOID), ("SecurityQualityOfService", wintypes.LPVOID)]

        class _IoStatusBlockValue(ctypes.Union):
            _fields_ = [("Status", wintypes.LONG), ("Pointer", wintypes.LPVOID)]

        class _IoStatusBlock(ctypes.Structure):
            _fields_ = [("Value", _IoStatusBlockValue), ("Information", ctypes.c_size_t)]

        nt_create_file = ntdll.NtCreateFile
        nt_create_file.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.ULONG,
                                   ctypes.POINTER(_ObjectAttributes), ctypes.POINTER(_IoStatusBlock),
                                   ctypes.c_void_p, wintypes.ULONG, wintypes.ULONG, wintypes.ULONG,
                                   wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG]
        nt_create_file.restype = wintypes.LONG
        status_to_error = ntdll.RtlNtStatusToDosError
        status_to_error.argtypes = [wintypes.LONG]
        status_to_error.restype = wintypes.ULONG

        invalid_handle = ctypes.c_void_p(-1).value
        file_read_attributes = 0x0080
        file_list_directory = 0x0001
        file_add_file = 0x0002
        file_add_subdirectory = 0x0004
        directory_access = file_read_attributes | file_list_directory | file_add_file | file_add_subdirectory | 0x00100000
        if read_control:
            directory_access |= 0x00020000

        def close(handle: int) -> None:
            if not close_handle(handle):
                raise OSError(ctypes.get_last_error(), "CloseHandle failed")

        def inspect_directory(handle: int, entry: Path) -> None:
            info = _FileAttributeTagInfo()
            if not get_info(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
                raise OSError(ctypes.get_last_error(), f"GetFileInformationByHandleEx failed for {entry}")
            if info.FileAttributes & 0x400:
                raise _ArmUnavailable(f"Secure private temp refuses a reparse-point destination: {entry}")
            if not info.FileAttributes & 0x10:
                raise _ArmUnavailable(f"Secure private temp destination is not a directory: {entry}")

        def open_directory(entry: Path, access: int) -> int:
            handle = create_file(str(entry), access, 0x1 | 0x2, None, 3,
                                 0x02000000 | 0x00200000, None)
            if handle is None or handle == invalid_handle:
                raise OSError(ctypes.get_last_error(), f"CreateFileW failed for {entry}")
            try:
                inspect_directory(int(handle), entry)
                return int(handle)
            except BaseException:
                close(int(handle))
                raise

        def create_relative(parent: int, name: str, access: int, share: int,
                            disposition: int, attributes: int, options: int,
                            security_descriptor: int | None = None) -> int:
            name_buffer = ctypes.c_wchar_p(name)
            unicode_name = _UnicodeString(len(name.encode("utf-16-le")),
                                          len(name.encode("utf-16-le")) + 2, name_buffer)
            object_attributes = _ObjectAttributes(
                ctypes.sizeof(_ObjectAttributes), wintypes.HANDLE(parent), ctypes.pointer(unicode_name),
                0x40, ctypes.c_void_p(security_descriptor) if security_descriptor is not None else None, None,
            )
            io_status = _IoStatusBlock()
            handle = wintypes.HANDLE()
            status = nt_create_file(ctypes.byref(handle), access, ctypes.byref(object_attributes),
                                    ctypes.byref(io_status), None, attributes, share, disposition,
                                    options, None, 0)
            if status < 0:
                error = status_to_error(status)
                if disposition == 2 and error == 183:
                    raise FileExistsError(error, f"NtCreateFile failed for existing child {name}")
                raise OSError(error, f"NtCreateFile failed for child {name}")
            if handle.value is None or handle.value == invalid_handle:
                raise OSError("NtCreateFile returned an invalid handle")
            return int(handle.value)

        handles: list[int] = []
        try:
            anchor = Path(path.anchor)
            current = anchor
            handles.append(open_directory(anchor, file_read_attributes | file_list_directory))
            for part in path.parts[1:]:
                current = current / part
                try:
                    child_handle = open_directory(current, file_read_attributes | file_list_directory)
                except OSError as exc:
                    if getattr(exc, "winerror", None) not in {2, 3} and exc.errno not in {2, 3}:
                        raise
                    parent_write = open_directory(current.parent,
                                                  file_read_attributes | file_list_directory | file_add_subdirectory)
                    try:
                        child_handle = create_relative(
                            parent_write, part, directory_access, 0x1 | 0x2, 3, 0x10,
                            0x1 | 0x00200000 | 0x20,
                            creation_security_descriptor if current == path else None,
                        )
                        inspect_directory(child_handle, current)
                    finally:
                        close(parent_write)
                handles.append(child_handle)

            final_handle = open_directory(path, directory_access)
            handles.append(final_handle)

            def make_child(parent: int, name: str) -> int:
                handle = create_relative(parent, name, directory_access, 0x1 | 0x2, 2, 0x10,
                                         0x1 | 0x00200000 | 0x20)
                try:
                    inspect_directory(handle, path / name)
                    return handle
                except BaseException:
                    close(handle)
                    raise

            def open_child(parent: int, name: str) -> int:
                handle = create_relative(parent, name, directory_access, 0x1 | 0x2, 1, 0x10,
                                         0x1 | 0x00200000 | 0x20)
                try:
                    inspect_directory(handle, path / name)
                    return handle
                except BaseException:
                    close(handle)
                    raise

            def make_file(parent: int, name: str) -> BinaryIO:
                handle = create_relative(parent, name, 0x40000000 | 0x00100000, 0x1, 2, 0x80,
                                         0x40 | 0x00200000 | 0x20)
                try:
                    fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
                except BaseException:
                    close(handle)
                    raise
                return os.fdopen(fd, "wb")

            def make_temporary_file(parent: int) -> BinaryIO:
                name = f"sle-capture-{os.urandom(16).hex()}.tmp"
                handle = create_relative(
                    parent, name, 0xC0110000, 0, 2, 0x100,  # share=0 blocks competing read/write/delete opens
                    0x40 | 0x00200000 | 0x20 | 0x1000,
                )
                try:
                    fd = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
                except BaseException:
                    close(handle)
                    raise
                return os.fdopen(fd, "w+b")

        except _ArmUnavailable:
            for handle in reversed(handles):
                close(handle)
            raise
        except OSError as exc:
            for handle in reversed(handles):
                close(handle)
            raise _ArmUnavailable(f"Secure Windows directory operation failed for {path}: {exc}") from exc
        try:
            yield _SecureDirectory(path, final_handle, close, make_child, make_file, make_temporary_file, open_child)
        finally:
            for handle in reversed(handles):
                close(handle)
        return

    if (not hasattr(os, "O_NOFOLLOW") or os.open not in os.supports_dir_fd
            or os.mkdir not in os.supports_dir_fd or os.unlink not in os.supports_dir_fd):
        raise _ArmUnavailable("Secure directory creation has no handle-relative no-follow support on this platform")

    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW
    handles: list[int] = []
    try:
        current_fd = os.open(path.anchor or "/", flags)
        handles.append(current_fd)
        current = Path(path.anchor or "/")
        for part in path.parts[1:]:
            current = current / part
            try:
                next_fd = os.open(part, flags, dir_fd=current_fd)
            except FileNotFoundError:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=current_fd)
                except FileExistsError:
                    pass
                next_fd = os.open(part, flags, dir_fd=current_fd)
            if not stat.S_ISDIR(os.fstat(next_fd).st_mode):
                os.close(next_fd)
                raise _ArmUnavailable(f"Secure destination is not a directory: {current}")
            handles.append(next_fd)
            current_fd = next_fd

        def close(fd: int) -> None:
            os.close(fd)

        def make_child(parent_fd: int, name: str) -> int:
            os.mkdir(name, mode=0o700, dir_fd=parent_fd)
            fd = os.open(name, flags, dir_fd=parent_fd)
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                os.close(fd)
                raise _ArmUnavailable(f"Secure destination child is not a directory: {path / name}")
            return fd

        def open_child(parent_fd: int, name: str) -> int:
            fd = os.open(name, flags, dir_fd=parent_fd)
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                os.close(fd)
                raise _ArmUnavailable(f"Secure destination child is not a directory: {path / name}")
            return fd

        def make_file(parent_fd: int, name: str) -> BinaryIO:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=parent_fd)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                os.close(fd)
                raise _ArmUnavailable(f"Secure destination file is not regular: {path / name}")
            return os.fdopen(fd, "wb")

        def make_temporary_file(parent_fd: int) -> BinaryIO:
            name = f".sle-capture-{os.urandom(16).hex()}"
            try:
                fd = os.open(
                    name,
                    os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
                    0o600,
                    dir_fd=parent_fd,
                )
            except OSError as exc:
                raise _ArmUnavailable(f"Secure capture tempfile creation failed: {exc}") from exc
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise _ArmUnavailable("Secure capture tempfile is not a regular file")
                os.unlink(name, dir_fd=parent_fd)
            except BaseException:
                os.close(fd)
                try:
                    os.unlink(name, dir_fd=parent_fd)
                except OSError:
                    pass
                raise
            return os.fdopen(fd, "w+b")

    except _ArmUnavailable:
        for fd in reversed(handles):
            os.close(fd)
        raise
    except OSError as exc:
        for fd in reversed(handles):
            os.close(fd)
        raise _ArmUnavailable(f"Secure directory operation failed for {path}: {exc}") from exc
    try:
        yield _SecureDirectory(path, current_fd, close, make_child, make_file, make_temporary_file, open_child)
    finally:
        for handle in reversed(handles):
            os.close(handle)


def _path_overlaps(first: Path, second: Path) -> bool:
    try:
        common = os.path.commonpath([os.path.normcase(str(first)), os.path.normcase(str(second))])
        return common in {os.path.normcase(str(first)), os.path.normcase(str(second))}
    except ValueError:
        return False


# 守的是 `.rsx/run/<子目錄>`：這兩個子目錄放考題與暫存 prompt，席位讀到等於看答案。
# 名字不帶 SNAPSHOT——它與本次已退役的複製快照機制無關，帶上會讓人以為是殭屍常數。
_FORBIDDEN_RUN_SUBDIRS = frozenset({"council", "tmp"})


def _worktree_container_at(parts: tuple[str, ...], index: int) -> bool:
    """`<repo>/.claude/worktrees/<branch>` 那個 `.claude` 段——Claude Code 自己的工作樹容器，不是秘密。

    家目錄正下方的 `~/.claude/worktrees/` **不算**：它跟 `.credentials.json` 同層相鄰，放行它等於把
    家目錄的 agent 憑證容器送進席位可讀範圍（2026-10-26 四席：codex 審查 Critical C-1）。
    """
    if parts[index].casefold() != ".claude":
        return False
    if index + 1 >= len(parts) or parts[index + 1].casefold() != "worktrees":
        return False
    if index + 2 >= len(parts):
        return False  # `worktrees` 後面要有分支名：容器根本身涵蓋**所有**分支，不算是正當工作區（2026-10-26 codex Major 1）
    home = _safe_home()
    if not home:
        return False  # 查不到家目錄就 fail closed：寧可擋
    parent = str(Path(*parts[:index])) if index else ""
    return os.path.normcase(parent) != os.path.normcase(str(Path(home).resolve()))


def _is_sensitive_scan_path(path: Path) -> bool:
    """敏感路徑**唯一**的一條檢查：任何路徑段命中 `SENSITIVE_SCAN_DIRS` 就擋，只放行兩種正當形狀——
      1. 暫存區裡的 `AppData`／`User Data` 段：`%TEMP%` 本來就住在 `~\\AppData\\Local\\Temp` 底下，
         路徑「經過」AppData 不等於該目錄是秘密（自檢的暫存執行目錄靠這條）；
      2. `<repo>/.claude/worktrees/<branch>`：Claude Code 自己的工作樹容器，見 `_worktree_container_at`。

    以前 `--cwd` 另走一條「較窄的」檢查，結果 worktree 席位只放行一半：cwd 過關、同一條路徑宣告成
    SCAN_ROOTS 又被這條擋掉，整席照樣 exit 3（2026-10-26 gemini 飄移席 blocker D-1）。兩條已合併成
    這一條，要收緊或放寬都只改這裡——分成兩條必然再次漂移。

    收緊的代價（改這裡前要想到）：`--cwd` 或掃描根指到 `.venv`／`node_modules`／`.config`／`.docker`
    深處也會被擋（codex 飄移席）。它們本來就不該是工作區；真要把依賴目錄當工作區，先想清楚要席位讀什麼。
    """
    parts = path.parts
    folded = tuple(part.casefold() for part in parts)
    if not (frozenset(folded) & SENSITIVE_SCAN_DIRS):
        return False
    temp_root = Path(tempfile.gettempdir()).resolve()
    in_temp = path == temp_root or path.is_relative_to(temp_root)
    for index, name in enumerate(folded):
        if name not in SENSITIVE_SCAN_DIRS:
            continue
        if in_temp and name in ("appdata", "user data"):
            continue
        if _worktree_container_at(parts, index):
            continue
        return True
    return False


def _check_scan_root(root: Path, snapshot_root: Path | None = None) -> Path:
    """守門：這條根目錄能不能給唯讀席位讀。三臂（codex／gemini／claude）與 `--merge-log`、
    `--live-arm` 都經 `_checked_cwd_arg` 走這裡驗 cwd；宣告的 SCAN_ROOTS 由 `_run_gemini` 驗。
    席位就地讀真實目錄（2026-10-26 起不複製），派發單把敏感路徑寫進 SCAN_ROOTS 就真的會送出去，
    所以這道宣告階段的檢查是**唯一在派發前就攔下來**的關卡（席位那邊的 deny 只擋它點名的路徑，
    見 `_GEMINI_DENY_SUBDIRS` 上方的對照）。
    `snapshot_root` 是複製快照時代留下的參數，**目前沒有任何生產路徑會給它**（複製快照的機制已整個
    拔除，席位一律就地讀真實目錄）：五個呼叫端只有 self-check 第 96 例順手傳了 `Path.cwd()`，
    而那條在更前面就因 UNC 被擋掉，所以下方的重疊檢查（`_path_overlaps`）**現況走不到、也沒有任何
    測試蓋它**。拔不拔（連同這個未用參數）由第 3 步 drift-hunt 判，本輪不擅自縮簽名——
    已登記 BACKLOG `SLE-137`。"""
    if os.name == "nt" and _is_unsupported_windows_scan_root(root):
        raise _ArmUnavailable(f"council seat refuses an unsupported UNC/device root: {root}")
    if not root.is_absolute() or len(root.parts) < 2:
        raise _ArmUnavailable(f"council seat refuses a drive root or non-absolute root: {root}")
    for candidate in (root, *root.parents):
        if _is_reparse_entry(candidate):
            raise _ArmUnavailable(f"council seat refuses a reparse-point path: {candidate}")
    if not root.is_dir():
        raise _ArmUnavailable(f"council seat root is not a directory: {root}")
    try:
        resolved = root.resolve(strict=True)
        snapshot = snapshot_root.resolve(strict=True) if snapshot_root is not None else None
    except OSError as exc:
        raise _ArmUnavailable(f"council seat path resolution failed: {exc}") from exc
    # `.rsx/run` 是 SLE 自己的執行期目錄，不能整包給席位讀；但「整包」不等於「全部子目錄」：
    # 呼叫端自己放的東西（研究證據 `.rsx/run/<goal>/evidence` 是 research-run 釘死的慣例）
    # 宣告成 SCAN_ROOTS 就是要給席位讀。只有裝考題與答案的兩個子目錄堅持不放：
    # council（prompt／各席 verdict／log／trace）、tmp（暫存 prompt 檔）。
    folded_parts = tuple(part.casefold() for part in resolved.parts)
    for _i in range(len(folded_parts) - 1):
        if folded_parts[_i:_i + 2] != (".rsx", "run"):
            continue
        inside = folded_parts[_i + 2:]
        if inside and inside[0] not in _FORBIDDEN_RUN_SUBDIRS:
            break
        label = f".rsx/run/{inside[0]}" if inside else ".rsx/run"
        raise _ArmUnavailable(f"council seat refuses a root inside {label}: {root}")
    home = _safe_home()
    if not home:
        # 查不到家目錄就**不放行**：家目錄根本身不含敏感段，跳過這條等於把
        # `C:/Users/name` 整個當工作區送給席位（2026-10-26 codex Major 2）。
        raise _ArmUnavailable("council seat refuses to dispatch: the user home directory cannot be resolved")
    home_path = Path(home).resolve()
    if resolved == home_path or resolved in home_path.parents:
        raise _ArmUnavailable("council seat refuses a user-home root or its ancestor")
    # `--cwd` 與宣告的掃描根走**同一條**敏感度判斷（見 `_is_sensitive_scan_path`）：
    # 分兩條會讓 worktree 席位只放行一半，整席照樣 exit 3（飄移席 blocker D-1）。
    if _is_sensitive_scan_path(resolved):
        raise _ArmUnavailable(f"council seat refuses a sensitive root: {root}")
    if snapshot is not None and _path_overlaps(resolved, snapshot):
        raise _ArmUnavailable(f"council seat root overlaps the arm temporary directory: {root}")
    return resolved


def _is_unsupported_windows_scan_root(root: Path | str) -> bool:
    raw = str(root).replace("/", "\\")
    return raw.startswith(("\\\\", "\\??\\"))


ROUTE_SSOT = os.environ.get("SLE_HEADROOM_ROUTE_SSOT", "").strip()


CLAUDE_ARM_API_KEY_ENV = "SLE_CLAUDE_ARM_API_KEY"


def _claude_arm_key_from_registry() -> str:
    """os.environ 查無 key 時補讀 User 層註冊表（HKCU\\Environment）。
    實測 2026-10-25：桌面 app（Code tab）在金鑰建立前就開著了，User 層環境變數進不到它、也進不到它之後
    開的每個 session；只讀 os.environ 就會判定「沒設 key」、照扣訂閱額度並留下 billing=shim_oauth＝假綠。"""
    if os.name != "nt":
        return ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            return str(winreg.QueryValueEx(key, CLAUDE_ARM_API_KEY_ENV)[0] or "")
    except OSError:  # 查無該值／無權限／非 Windows：視為沒設，走訂閱那條
        return ""


def _claude_arm_api_key() -> str:
    """顯式 pin 的官方 API key。設了＝叫 claude 臂吃訂閱附的 Claude Platform API 額度（Max 5x 每月 $100 促銷額度，
    2026-10-25 實測從該額度扣、非訂閱 OAuth），不走訂閱 OAuth／Headroom。
    讀序：process env → User 層註冊表；**設成空字串是明言關掉**，此時不回查註冊表（不必重開 app 就能切回訂閱）。
    只認這一個專屬變數、不直接放行 `ANTHROPIC_API_KEY`：後者在本機可能是 driver 自己的 proxy 憑證，
    放行等於讓審查臂回到駕駛的後端=自審（ADR-22 剝 ANTHROPIC_* 的理由照舊成立）。"""
    # 正規化只放在這個唯一消費點：兩個來源（env／註冊表）都收斂到這裡，stub 掉來源也漏不掉
    if CLAUDE_ARM_API_KEY_ENV in os.environ:
        return (os.environ.get(CLAUDE_ARM_API_KEY_ENV) or "").strip()
    return _claude_arm_key_from_registry().strip()


def _usable_base_dir(value: str | None) -> str | None:
    """Return an absolute local-looking base directory, else ``None``."""
    if not value:
        return None
    candidate = Path(value)
    if not candidate.is_absolute():
        return None
    if str(candidate).startswith(("\\\\", "//")):
        return None
    return value


def _safe_home() -> str | None:
    """Return a trusted local home path without allowing home lookup exceptions."""
    try:
        home = str(Path.home())
    except (RuntimeError, OSError):
        return None
    return _usable_base_dir(home)


class _ArmUnavailable(Exception):
    """CLI / runtime / 預檢 fail → 主代理依降級鏈處理（drift-hunt 序列 / review 補 subagent）"""


def _validate_posix_capture_directory(owner: int, mode: int, expected_owner: int, path: Path) -> None:
    if owner != expected_owner:
        raise _ArmUnavailable(f"POSIX capture directory is not owned by the current user: {path}")
    if not stat.S_ISDIR(mode) or stat.S_IMODE(mode) != 0o700:
        raise _ArmUnavailable(f"POSIX private temp directory must be mode 0700: {path}")


def _private_temp_root(*, windows_sid: str | None = None) -> Path:
    """Return the canonical OS temp root with a private namespace for this council."""
    try:
        temp_root = Path(tempfile.gettempdir()).resolve(strict=True)
    except OSError as exc:
        raise _ArmUnavailable(f"Could not canonicalize OS temp root: {exc}") from exc
    if os.name == "nt":
        if windows_sid is None:
            with _windows_private_temp_security() as (_user_sid, _descriptor, windows_sid):
                return temp_root / "claude" / f"sle-council-{windows_sid}"
        return temp_root / "claude" / f"sle-council-{windows_sid}"
    if not hasattr(os, "geteuid"):
        raise _ArmUnavailable("POSIX private temp root cannot verify the current user")
    return temp_root / "claude" / f"sle-council-{os.geteuid()}"


@contextlib.contextmanager
def _windows_security_descriptor(sddl: str) -> Iterator[int]:
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    convert = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p),
                        ctypes.POINTER(wintypes.DWORD)]
    convert.restype = wintypes.BOOL
    local_free = kernel32.LocalFree
    local_free.argtypes = [ctypes.c_void_p]
    local_free.restype = ctypes.c_void_p

    descriptor = ctypes.c_void_p()
    if not convert(sddl, 1, ctypes.byref(descriptor), None):
        raise _ArmUnavailable(f"Could not create Windows private-temp security descriptor: {ctypes.get_last_error()}")
    try:
        yield int(descriptor.value)
    finally:
        if local_free(descriptor):
            raise _ArmUnavailable("Could not release Windows private-temp security descriptor")


@contextlib.contextmanager
def _windows_private_temp_security() -> Iterator[tuple[int, int, str]]:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    get_current_process = kernel32.GetCurrentProcess
    get_current_process.restype = wintypes.HANDLE
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL
    open_process_token = advapi32.OpenProcessToken
    open_process_token.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    open_process_token.restype = wintypes.BOOL
    get_token_information = advapi32.GetTokenInformation
    get_token_information.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                     ctypes.POINTER(wintypes.DWORD)]
    get_token_information.restype = wintypes.BOOL
    convert_sid = advapi32.ConvertSidToStringSidW
    convert_sid.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    convert_sid.restype = wintypes.BOOL
    local_free = kernel32.LocalFree
    local_free.argtypes = [ctypes.c_void_p]
    local_free.restype = ctypes.c_void_p

    token = wintypes.HANDLE()
    if not open_process_token(get_current_process(), 0x0008, ctypes.byref(token)):
        raise _ArmUnavailable(f"Could not open current Windows token: {ctypes.get_last_error()}")
    try:
        required = wintypes.DWORD()
        get_token_information(token, 1, None, 0, ctypes.byref(required))
        if not required.value:
            raise _ArmUnavailable(f"Could not size current Windows token information: {ctypes.get_last_error()}")
        token_info = ctypes.create_string_buffer(required.value)
        if not get_token_information(token, 1, token_info, required.value, ctypes.byref(required)):
            raise _ArmUnavailable(f"Could not read current Windows token information: {ctypes.get_last_error()}")

        class _TokenUser(ctypes.Structure):
            _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

        user = ctypes.cast(token_info, ctypes.POINTER(_TokenUser)).contents
        if not user.Sid:
            raise _ArmUnavailable("Current Windows token has no user SID")
        sid_text = wintypes.LPWSTR()
        if not convert_sid(user.Sid, ctypes.byref(sid_text)):
            raise _ArmUnavailable(f"Could not format current Windows SID: {ctypes.get_last_error()}")
        try:
            current_sid = sid_text.value
            if not current_sid:
                raise _ArmUnavailable("Could not format current Windows SID")
            with _windows_security_descriptor(f"D:P(A;OICI;FA;;;{sid_text.value})") as descriptor:
                yield int(user.Sid), descriptor, current_sid
        finally:
            if local_free(ctypes.cast(sid_text, ctypes.c_void_p)):
                raise _ArmUnavailable("Could not release current Windows SID string")
    finally:
        if not close_handle(token):
            raise _ArmUnavailable(f"Could not close current Windows token: {ctypes.get_last_error()}")


def _validate_windows_private_temp_acl(handle: int, user_sid: int, *, require_protected: bool,
                                      is_directory: bool = True) -> None:
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    get_security_info = advapi32.GetSecurityInfo
    get_security_info.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.DWORD,
                                  ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p,
                                  ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p,
                                  ctypes.POINTER(ctypes.c_void_p)]
    get_security_info.restype = wintypes.DWORD
    get_control = advapi32.GetSecurityDescriptorControl
    get_control.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.WORD), ctypes.POINTER(wintypes.DWORD)]
    get_control.restype = wintypes.BOOL
    get_dacl = advapi32.GetSecurityDescriptorDacl
    get_dacl.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(ctypes.c_void_p),
                         ctypes.POINTER(wintypes.BOOL)]
    get_dacl.restype = wintypes.BOOL
    equal_sid = advapi32.EqualSid
    equal_sid.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    equal_sid.restype = wintypes.BOOL
    is_valid_sid = advapi32.IsValidSid
    is_valid_sid.argtypes = [ctypes.c_void_p]
    is_valid_sid.restype = wintypes.BOOL
    get_acl_info = advapi32.GetAclInformation

    owner = ctypes.c_void_p()
    dacl = ctypes.c_void_p()
    security_descriptor = ctypes.c_void_p()
    error = get_security_info(handle, 1, 0x1 | 0x4, ctypes.byref(owner), None,
                              ctypes.byref(dacl), None, ctypes.byref(security_descriptor))
    if error:
        raise _ArmUnavailable(f"Could not inspect Windows private-temp ACL: {error}")
    try:
        if not owner or not equal_sid(owner, user_sid):
            raise _ArmUnavailable("Windows private-temp directory is not owned by the current user")
        control = wintypes.WORD()
        revision = wintypes.DWORD()
        if not get_control(security_descriptor, ctypes.byref(control), ctypes.byref(revision)):
            raise _ArmUnavailable(f"Could not inspect Windows private-temp ACL control: {ctypes.get_last_error()}")
        if require_protected and not control.value & 0x1000:
            raise _ArmUnavailable("Windows private-temp root DACL is not protected from inheritance")

        present = wintypes.BOOL()
        defaulted = wintypes.BOOL()
        if not get_dacl(security_descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)):
            raise _ArmUnavailable(f"Could not read Windows private-temp DACL: {ctypes.get_last_error()}")
        if not present.value or not dacl:
            raise _ArmUnavailable("Windows private-temp DACL is absent or NULL")

        class _AclSizeInformation(ctypes.Structure):
            _fields_ = [("AceCount", wintypes.DWORD), ("AclBytesInUse", wintypes.DWORD),
                        ("AclBytesFree", wintypes.DWORD)]

        acl_info = _AclSizeInformation()
        get_acl_info.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD]
        get_acl_info.restype = wintypes.BOOL
        if not get_acl_info(dacl, ctypes.byref(acl_info), ctypes.sizeof(acl_info), 2):
            raise _ArmUnavailable(f"Could not inspect Windows private-temp DACL entries: {ctypes.get_last_error()}")
        if acl_info.AceCount != 1:
            raise _ArmUnavailable("Windows private-temp DACL has unexpected principals or entries")

        ace_pointer = ctypes.c_void_p()
        get_ace = advapi32.GetAce
        get_ace.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
        get_ace.restype = wintypes.BOOL
        if not get_ace(dacl, 0, ctypes.byref(ace_pointer)):
            raise _ArmUnavailable(f"Could not read Windows private-temp DACL entry: {ctypes.get_last_error()}")

        class _AceHeader(ctypes.Structure):
            _fields_ = [("AceType", ctypes.c_ubyte), ("AceFlags", ctypes.c_ubyte),
                        ("AceSize", wintypes.WORD)]

        ace = ctypes.cast(ace_pointer, ctypes.POINTER(_AceHeader)).contents
        if ace.AceType != 0 or ace.AceSize < 16:
            raise _ArmUnavailable("Windows private-temp DACL contains a non-simple allow entry")
        ace_address = ctypes.cast(ace_pointer, ctypes.c_void_p).value
        assert ace_address is not None
        access_mask = ctypes.c_uint32.from_address(ace_address + 4).value
        ace_sid = ctypes.c_void_p(ace_address + 8)
        if not is_valid_sid(ace_sid) or not equal_sid(ace_sid, user_sid):
            raise _ArmUnavailable("Windows private-temp DACL does not grant only the current user")
        if access_mask != 0x001F01FF:
            raise _ArmUnavailable("Windows private-temp DACL does not grant the expected full-access mask")
        if is_directory:
            if ace.AceFlags not in {0x03, 0x13}:
                raise _ArmUnavailable("Windows private-temp directory ACL does not safely inherit to descendants")
        elif ace.AceFlags not in {0x00, 0x10}:
            raise _ArmUnavailable("Windows private-temp file ACL has unexpected inheritance flags")
    finally:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        local_free = kernel32.LocalFree
        local_free.argtypes = [ctypes.c_void_p]
        local_free.restype = ctypes.c_void_p
        if local_free(security_descriptor):
            raise _ArmUnavailable("Could not release Windows private-temp ACL descriptor")


@contextlib.contextmanager
def _private_temp_subdirectory(name: str) -> Iterator[_SecureDirectory]:
    if name in {"", ".", ".."} or "/" in name or "\\" in name:
        raise _ArmUnavailable(f"Unsafe private temp directory name: {name!r}")
    if os.name == "nt":
        with _windows_private_temp_security() as (user_sid, security_descriptor, sid_text):
            base = _private_temp_root(windows_sid=sid_text)
            with _secure_directory(base, read_control=True,
                                  creation_security_descriptor=security_descriptor) as base_directory:
                _validate_windows_private_temp_acl(base_directory.handle, user_sid, require_protected=False)
                with base_directory.ensure_child(name) as directory:
                    _validate_windows_private_temp_acl(directory.handle, user_sid, require_protected=False)
                    yield directory
        return

    base = _private_temp_root()
    expected_owner = os.geteuid()
    with _secure_directory(base) as base_directory:
        base_info = os.fstat(base_directory.handle)
        _validate_posix_capture_directory(base_info.st_uid, base_info.st_mode, expected_owner, base)
        with base_directory.ensure_child(name) as directory:
            directory_info = os.fstat(directory.handle)
            _validate_posix_capture_directory(
                directory_info.st_uid, directory_info.st_mode, expected_owner, directory.path,
            )
            yield directory
