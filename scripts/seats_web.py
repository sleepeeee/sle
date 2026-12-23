"""seats.py 的網頁席部分：材料固定、派發、送達判定、收件、額度。手冊：skills/about/references/seats.md。

網頁席只有兩種資訊通道：ChatGPT 讀 GitHub 上的固定 SHA 加附件；Gemini 只看得到上傳的附件。
所以材料＝每個讀取範圍倉庫「已推送的最近祖先 SHA」＋讀取範圍內從該 SHA 到工作樹的差異（附件）。
不推送任何東西到 GitHub；讀取範圍外的內容不外送（設計 D2，change trust-lean-internals）。

本檔只由 seats.py 呼叫；自檢在 seats.py --self-check 內呼叫 self_check_cases()。
"""
from __future__ import annotations

import fnmatch
import functools
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEB_SEAT = HERE / "web_seat.py"
WEB_SEATS = ("gemini_web", "chatgpt")  # 順序即預設優先序：Gemini 網頁優先，額度用盡才換 GPT 網頁
ADAPTER = {"gemini_web": HERE / "gemini_web_seat.py", "chatgpt": HERE / "chatgpt_seat.py"}
LABEL = {"gemini_web": "Gemini 網頁", "chatgpt": "GPT 網頁"}
STAGE = {"review": "review", "drift": "drift_hunt", "muse": "muse"}
SLE_REPO = "sleepeeee/sle"
# 兩家網頁席的附件總量上限（Gemini 與 GPT 都用上傳檔案，不貼進輸入框）。
# shortcut: 1.5 MB 是估計值（約 40–50 萬 token），沒實測過更大的成功案例；遇到更大的成功實例再調高。
BUDGET = 1_500_000
CHECK_PROMPT = "這是單席附件收發測試。只讀取 receipt.txt，僅回覆檔中的完整識別碼。無須查詢倉庫或審查程式。"
DENY = ("*.env", ".env*", "*.pem", "*secret*", "*credential*", "*token*", "settings.local*", "*.bak*",
        ".npmrc", ".netrc", "id_rsa*", "id_ed25519*", "id_ecdsa*", "*.key", "*.p12", "*.pfx", "*.kdbx",
        ".pypirc", ".pgpass", "kubeconfig", "*password*", "*.keystore", "*.jks", "*.ppk", "service-account*.json")
DENY_DIRS = ("secrets", ".ssh", ".aws", ".gnupg")
GH_RE = re.compile(r"github\.com[:/]+([^/]+)/([^/]+?)(?:\.git)?/?$", re.I)
UNTRACKED_CAP = 1_000_000  # 單一未追蹤檔上限；超過只列名不送
WHOLE_BUDGET = 600_000  # 已推送原檔附全文的總量，和差異共用 BUDGET
WHOLE_CAP = 200_000  # 單一原檔上限，避免一個大表吃掉整份附件
WHOLE_FIRST = (".md", ".tex", ".py", ".ts", ".js", ".txt", ".yaml", ".yml", ".toml", ".ps1", ".sh")
GEMINI_NOTE = "你沒辦法看 GitHub，只看得到我上傳的附件。沒附上的檔案就不要猜，缺什麼直接跟我說。\n"
# 各種派席的開場一句，口吻照使用者（drift 沿用漂移獵人的問法）
ASK = {"review": "這次想請你幫忙審查，找會出錯或沒想清楚的地方。",
       "drift": "幫我找找哪些地方還在說舊的話、做舊的事，哪件事寫在好幾處、下次會有人漏改，順著實際用到的地方去追。",
       "muse": "這題想聽聽你的想法，多給幾個不同方向，也可以挑戰我們的假設。"}


# ---------- git ----------

def _git(repo: str | Path, *args: str, stdin: bytes | None = None, timeout: int = 300) -> tuple[int, bytes]:
    try:
        p = subprocess.run(["git", "--literal-pathspecs", "-C", str(repo), *args], input=stdin, capture_output=True, timeout=timeout)
        return p.returncode, p.stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        return 99, str(e).encode()


def _txt(b: bytes) -> str:
    return b.decode("utf-8", errors="replace").strip()


def github_remote(root: str | Path) -> tuple[str, str] | None:
    """回傳 (remote 名, owner/name)；找不到指向 GitHub 的 remote 回 None。"""
    rc, out = _git(root, "remote")
    for name in _txt(out).split() if rc == 0 else []:
        rc, url = _git(root, "remote", "get-url", name)
        m = GH_RE.search(_txt(url)) if rc == 0 else None
        if m:
            return name, f"{m.group(1)}/{m.group(2)}"
    return None


def pinned_sha(root: str | Path, remote: str) -> tuple[str | None, str]:
    """HEAD 與遠端分支的 merge-base＝已推送的最近祖先。fetch 失敗先重試一次，仍失敗回 (None, 原因)。"""
    for attempt in (0, 1):
        rc, out = _git(root, "fetch", "-q", "--prune", remote)
        if rc == 0:
            break
        if attempt:
            return None, f"git fetch {remote} 失敗：{_txt(out)[-200:]}"
    cands = []
    rc, up = _git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if rc == 0 and _txt(up).startswith(remote + "/"):
        cands.append(_txt(up))
    rc, head = _git(root, "symbolic-ref", "--short", f"refs/remotes/{remote}/HEAD")
    if rc == 0:
        cands.append(_txt(head))
    cands += [f"{remote}/main", f"{remote}/master"]
    for c in cands:
        rc, mb = _git(root, "merge-base", "HEAD", c)
        if rc == 0 and re.fullmatch(r"[0-9a-f]{40}", _txt(mb)):
            return _txt(mb), ""
    return None, f"找不到 HEAD 與 {remote} 遠端分支的共同祖先（還沒推送過？）"


def sle_pin() -> tuple[str | None, str | None, str]:
    """SLE 契約的 (SHA, 本機倉庫目錄或 None, 錯誤)。plugin 根是 sleepeeee/sle 的 checkout 就取已推送祖先，否則問遠端 main。"""
    root = HERE.parent
    rc, top = _git(root, "rev-parse", "--show-toplevel")
    gh = github_remote(_txt(top)) if rc == 0 else None
    if gh and gh[1].lower() == SLE_REPO:
        sha, why = pinned_sha(_txt(top), gh[0])
        if sha:
            return sha, _txt(top), ""
    try:
        p = subprocess.run(["git", "ls-remote", f"https://github.com/{SLE_REPO}", "refs/heads/main"],
                           capture_output=True, timeout=120)
        sha = _txt(p.stdout).split()[0] if p.returncode == 0 and p.stdout.strip() else ""
    except (OSError, subprocess.TimeoutExpired, IndexError):
        sha = ""
    return (sha, None, "") if re.fullmatch(r"[0-9a-f]{40}", sha) else (None, None, "查不到 SLE 契約倉庫的 SHA")


# ---------- 材料 ----------

def denied(path: str) -> bool:
    parts = path.replace("\\", "/").lower().split("/")
    if "/.rsx/run/" in "/" + "/".join(parts) + "/":
        return True
    return any(fnmatch.fnmatch(parts[-1], pat) for pat in DENY) or any(d in parts[:-1] for d in DENY_DIRS)


def _seat_identity(data: bytes) -> bool:
    try:
        obj = json.loads(data)
    except (ValueError, RecursionError):
        return True  # 識別檔損壞，無法確認可送
    return isinstance(obj, dict) and {"kind", "host", "cwd", "read", "prompt"} <= obj.keys()


ME = Path.home().name
PRIVATE = (
    *([(re.compile(rb"(?i)(?:(?<![a-z0-9])|(?<=%5c)|(?<=%2f))" + re.escape(ME.encode()) + rb"(?![a-z0-9])"), "<帳號已遮>")]
      if len(ME) >= 4 and ME.lower() not in ("user", "users", "admin", "root", "home", "ubuntu", "runner", "administrator") else []),
    # 要有磁碟代號，或開頭就是 /home、/Users，才算本機路徑；api/users/list、app/home/page.tsx 不動
    (re.compile(rb"(?i)(?:\b[a-z]:|/mnt/[a-z]|(?<![\w./-])/[a-z])[\\/]+users[\\/]+[^\\/\s\"'<>|`:*?]+"), "<使用者資料夾>"),
    (re.compile(rb"(?<![\w./-])/(?:home|Users)/[^\\/\s\"'<>|`:*?]+"), "<使用者資料夾>"),
    (re.compile(rb"(?i)\b(?:sk-[a-z0-9_-]{20,}|gh[pousr]_[a-z0-9]{20,}|github_pat_[a-z0-9_]{20,}|akia[0-9a-z]{16}|aiza[0-9a-z_-]{30,}"
                rb"|ya29\.[0-9a-z_-]{20,}|hf_[a-z0-9]{20,}|xox[abprs]-[0-9a-z-]{10,})"), "<金鑰已遮>"),
    (re.compile(rb"(?i)(?<=bearer )[a-z0-9._~+/=-]{20,}"), "<金鑰已遮>"),
    (re.compile(rb"(?i)\b(?:password|passwd|secret|api[_-]?key|token)[\"']?\s*[:=]\s*[\"'](?=[^\"'\s]*\d)[^\"'\s]{8,}[\"']"), "<密碼或金鑰已遮>"),
    (re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S), "<金鑰已遮>"),
    # 結尾要是網域字母，套件版本 pkg@1.2.3 和 @AGENTS.md 這種檔名不算信箱
    (re.compile(rb"(?<![\\\w.%+-])[\w.%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.(?!(?:md|py|js|ts|mjs|json|txt|ya?ml|toml|tex|csv|sh|ps1)\b)[A-Za-z]{2,}\b"), "<帳號已遮>"),
    # 一律四段，10.2.3 這種章節號不算
    (re.compile(rb"(?<![\d.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))(?:\.\d{1,3}){2}(?![\d.])"), "<內網位址>"),
)


def redact(data: bytes) -> bytes:
    """外送前遮掉本機帳號與路徑、信箱、內網位址與常見金鑰。只換掉命中的字，其他內容不動。"""
    for pat, word in PRIVATE:
        data = pat.sub(word.encode(), data)
    return data


def _attachment(path: Path, data: bytes, repo: str, sources: list[str]) -> dict:
    return {"name": path.name, "path": str(path), "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data), "repo": repo, "sources": sources}


def mentioned(root: str, sha: str, prompt: str) -> list[str]:
    """題目裡寫到、而且倉庫真的有的檔或目錄。"""
    rc, o = _git(root, "ls-tree", "-r", "-t", "-z", "--name-only", "--full-tree", sha)
    known = set(o.decode("utf-8", "replace").split("\0")) - {""} if not rc else set()
    base = root.replace("\\", "/").rstrip("/").lower()
    found = {}
    for word in re.split(r"[\s`\"'()\[\]<>（）「」『』，。、；：！？*|]+", prompt.replace("\\", "/")):
        word = re.sub(r":\d+(?:-\d+)?$", "", word.strip(".,;:")).rstrip("/")
        if word.lower().startswith(base + "/"):
            word = word[len(base) + 1:]
        word = word.removeprefix("./")
        if word in known:
            found[word] = None
    return list(found)


def whole_files(root: str, remote: str, sha: str, rel: list[str], skip: set[str], blocked, held: list[str], room: int, prompt: str = "") -> tuple[bytes, list[str], list[str]]:
    """Gemini 看不到 GitHub，把已推送且沒改動的文字檔附全文。回傳（內容、已附、沒附）。只讀 sha 裡的版本，不碰工作樹。"""
    named = mentioned(root, sha, prompt) if prompt else []
    scope = rel
    if "." in rel:  # 整個倉庫太大，只取題目提到的，和這個分支改過的檔
        scope = list(named)
        for base in (f"{remote}/HEAD", f"{remote}/main", f"{remote}/master"):
            rc, mb = _git(root, "merge-base", base, sha)
            if not rc:
                rc, o = _git(root, "diff", "--no-renames", "-z", "--name-only", "--diff-filter=d", _txt(mb), sha)
                scope += [n for n in o.decode("utf-8", "replace").split("\0") if n] if not rc else []
                break
        if not scope:
            return b"", [], []
    first = {*rel, *named}
    rows = {}
    for i in range(0, len(scope), 60):
        rc, o = _git(root, "ls-tree", "-r", "-l", "-z", "--full-tree", sha, "--", *scope[i:i + 60])
        if rc:
            return b"", [], []
        for entry in o.decode("utf-8", "replace").split("\0"):
            meta, sep, n = entry.partition("\t")
            f = meta.split()
            if sep and len(f) == 4 and f[0] in ("100644", "100755") and f[3].isdigit() and n not in skip:
                if blocked(n):
                    held.append(n)
                else:
                    rows[n] = (f[2], int(f[3]))
    room = min(room, WHOLE_BUDGET)
    parts, sources, omitted = [], [], []
    for n in sorted(rows, key=lambda n: (n not in first, not n.lower().endswith(WHOLE_FIRST), rows[n][1], n)):
        oid, size = rows[n]
        if size > (room if n in first else min(room, WHOLE_CAP)):
            omitted.append(n)
            continue
        rc, data = _git(root, "cat-file", "blob", oid)
        if rc or b"\0" in data:
            omitted.append(n)
            continue
        head = f"\n===== {n}（已推送版本全文）=====\n".encode()
        parts.append(head + data)
        room -= len(head) + len(data)
        sources.append(n)
    if not parts:
        return b"", [], sorted(omitted)
    top = f"以下是 {sha[:12]} 版的原檔全文，這些檔這次沒有改動。\n"
    if omitted:
        top += f"另有 {len(omitted)} 個檔沒附上（太大、二進位或超過總量），不要猜內容：\n" + "\n".join(sorted(omitted)[:200]) + "\n"
    return top.encode() + b"".join(parts), sources, sorted(omitted)


def build_material(read: list[str], out: Path, include_untracked: bool, prompt: str = "") -> dict:
    """讀取範圍 → 每個 GitHub 倉庫的固定 SHA 與差異附件。error 非空＝工具前置失敗（不換家）。"""
    m = {"repos": [], "attachments": [], "missing": [], "denied": [], "untracked_excluded": [], "deleted": [], "omitted": [], "redacted": False, "error": ""}
    by_root: dict[str, list[str]] = {}
    missing_repo = False
    for r in read:
        rc, top = _git(r, "rev-parse", "--show-toplevel")
        if rc != 0 or not _txt(top):
            missing_repo = True
            m["missing"].append(f"{r}（讀不到 git 倉庫）")
            continue
        by_root.setdefault(_txt(top), []).append(str(Path(r).resolve()))
    mat_dir = out / "web-material"
    # 每棵工作樹先定一個不重複的附件名，差異檔和全文檔共用，對方才配得對。同一倉庫讀到兩棵樹才加資料夾名。
    label: dict[str, str] = {}
    owner = {r: gh_[1] for r in by_root if (gh_ := github_remote(r))}
    for r, repo in owner.items():
        name = repo.replace("/", "__")
        if [x.lower() for x in owner.values()].count(repo.lower()) > 1:
            name += "__" + re.sub(r"[^\w.-]", "_", redact(Path(r).name.encode()).decode())
        n, base = 2, name
        while name.lower() in {x.lower() for x in label.values()}:
            name, n = f"{base}__v{n}", n + 1
        label[r] = name
    for root, paths in by_root.items():
        gh = github_remote(root)
        if not gh:
            missing_repo = True
            m["missing"].append(f"{root}（無可用 GitHub remote）")
            continue
        sha, why = pinned_sha(root, gh[0])
        if not sha:
            m["error"] = why
            return m
        m["repos"].append({"repo": gh[1], "root": root, "sha": sha, "read": paths})
        rel = []
        for p in paths:
            r_ = os.path.relpath(p, root).replace("\\", "/")
            rel.append("." if r_ == "." else r_)
        def names(*args: str, scope=rel) -> list[str]:
            rc, o = _git(root, *args, "--", *scope)
            if rc or (o and not o.endswith(b"\0")):
                m["error"] = f"{gh[1]} git {args[0]} 讀取檔案清單失敗"
                return []
            return [n for n in o.decode("utf-8", "replace").split("\0") if n]
        tracked = names("diff", "--no-renames", "-z", "--name-only", "--diff-filter=d", sha)
        deleted = names("diff", "--no-renames", "-z", "--name-only", "--diff-filter=D", sha)
        untracked = names("ls-files", "-z", "-o", "--exclude-standard")
        if m["error"]:
            return m
        # 舊標記可能只剩在本機提交或索引。範圍外只看路徑，範圍內區分同名設定。
        past = set()
        signals = ("run.json", ".run.lock", "subagent.requested")
        markers = {(p / name).as_posix() for r in rel for p in Path(r).parents for name in signals}
        def remember(n: str, mode: str, oid: str) -> None:
            path = Path(root) / n
            if path.name.lower() not in signals or path.parent in past:
                return
            if (path.name.lower() == "run.json" and not denied(n)
                    and any(path.is_relative_to(p) for p in paths)
                    and mode in ("100644", "100755") and re.fullmatch(r"[a-f0-9]{40}", oid)):
                rc, size = _git(root, "cat-file", "-s", oid)
                if not rc and size.strip().isdigit() and int(size) <= BUDGET:
                    rc, data = _git(root, "cat-file", "blob", oid)
                    if not rc and not _seat_identity(data):
                        return
            past.add(path.parent)

        # skip-worktree 可隱藏刪除。直接核對索引，再往回查已替換或移除的版本。
        scope = [*rel, *markers]
        for entry in names("ls-files", "--stage", "-z", scope=scope):
            meta, sep, n = entry.partition("\t")
            fields = meta.split()
            if not sep or len(fields) != 3:
                m["error"] = "無法核對索引清單"
                return m
            remember(n, fields[0], fields[1])
        for query in (("diff", "--cached", "HEAD"),
                      ("log", "--format=", "-m", "--full-history", f"{sha}..HEAD")):
            changed = names(*query, "--no-renames", "-z", "--raw", "--no-abbrev", "--diff-filter=MDT",
                            scope=scope)
            if m["error"] or len(changed) % 2:
                m["error"] = m["error"] or "無法核對舊回程變動清單"
                return m
            for header, n in zip(changed[::2], changed[1::2]):
                fields = header.split()
                if len(fields) != 5 or not header.startswith(":"):
                    m["error"] = "無法核對舊回程版本"
                    return m
                remember(n, fields[0][1:], fields[2])
        dest = out.resolve()

        @functools.cache
        def private_dir(folder: Path) -> bool:
            if folder != Path(root) and private_dir(folder.parent):
                return True
            if folder.is_relative_to(dest) or folder in past:
                return True
            marker = folder / signals[0]
            inside = any(folder.is_relative_to(p) for p in paths)
            try:
                info = folder.lstat()
                if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    return True
                for name in signals[1:]:
                    try:
                        (folder / name).lstat()
                        return True
                    except FileNotFoundError:
                        continue
                info = marker.lstat()
            except FileNotFoundError:
                return False
            except OSError:
                return True
            # --read 只含子目錄時，祖先只查標記存在，不開檔。
            if (not inside or not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1 or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or info.st_size > BUDGET):
                return True
            try:
                return _seat_identity(marker.read_bytes())
            except OSError:
                return True

        candidates = tracked + deleted + untracked
        blocked = {n for n in candidates if denied(n) or private_dir((Path(root) / n).parent)}
        m["denied"] += [f"{gh[1]}:{n}" for n in sorted(blocked)]
        keep = [n for n in tracked if n not in blocked]
        deleted = [n for n in deleted if n not in blocked]
        m["deleted"] += [f"{gh[1]}:{n}" for n in deleted]
        chunks, sources = [], []
        for i in range(0, len(keep), 60):
            batch = keep[i:i + 60]
            # 同一次 diff 取檔名與內文，避免列檔後工作樹改變，或把二進位提示當成已附內容。
            rc, diff = _git(root, "diff", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color",
                            "--numstat", "-z", "--patch", sha, "--", *batch)
            stats, _, patch = diff.partition(b"\0\0")
            rows = [row.split(b"\t", 2) for row in stats.split(b"\0")]
            if (rc or not patch.strip() or any(len(row) != 3 for row in rows)
                    or [row[-1].decode("utf-8", "replace") for row in rows] != batch):
                m["error"] = f"{gh[1]} git diff 失敗或檔名與清單不符"
                return m
            for added, _, raw_name in rows:
                name = raw_name.decode("utf-8", "replace")
                if added == b"-":
                    m["missing"].append(f"{gh[1]}:{name}（二進位差異未附內容）")
                else:
                    sources.append(name)
            chunks.append(patch.decode("utf-8", "replace"))
        for n in untracked:
            if n in blocked:
                continue
            if not include_untracked:
                m["untracked_excluded"].append(f"{gh[1]}:{n}")
            else:
                fp = Path(root) / n
                try:
                    rp = fp.resolve()  # 符號連結、junction 都會解析到範圍外；--out 內是本次回程檔
                    if fp.is_symlink() or fp.stat().st_nlink > 1 or not any(rp.is_relative_to(Path(sp).resolve()) for sp in paths) or out.resolve() in rp.parents:
                        m["untracked_excluded"].append(f"{gh[1]}:{n}（符號連結、硬連結或回程目錄內）")
                        continue
                    raw = fp.read_bytes()
                except OSError:
                    m["missing"].append(f"{gh[1]}:{n}（讀取失敗）")
                    continue
                if b"\0" in raw:
                    m["untracked_excluded"].append(f"{gh[1]}:{n}（二進位檔）")
                    continue
                if len(raw) > UNTRACKED_CAP:
                    m["untracked_excluded"].append(f"{gh[1]}:{n}（逾 {UNTRACKED_CAP // 1000} KB）")
                    continue
                sources.append(n)
                chunks.append(f"--- /dev/null\n+++ b/{n}\n(新檔，尚未追蹤)\n" + raw.decode("utf-8", "replace") + "\n")
        if deleted:
            chunks.append("（讀取範圍內已刪除的檔，只列檔名）\n" + "\n".join(deleted) + "\n")
        if chunks:
            mat_dir.mkdir(parents=True, exist_ok=True)
            f = mat_dir / f"{label[root]}.diff.txt"  # Gemini 網頁收 .diff 上傳卻拒答，.txt 才讀
            raw = "".join(chunks).encode("utf-8")
            data = redact(raw)
            m["redacted"] |= data != raw
            f.write_bytes(data)
            m["attachments"].append(_attachment(f, data, gh[1], sources))
        room = BUDGET - 20_000 - sum(item["bytes"] for item in m["attachments"])
        held: list[str] = []
        data, sources, omitted = whole_files(root, gh[0], sha, rel, set(tracked) | set(deleted),
                                             lambda n: denied(n) or private_dir((Path(root) / n).parent), held, room, prompt)
        m["denied"] += [f"{gh[1]}:{n}" for n in sorted(set(held))]
        m["omitted"] += [f"{gh[1]}:{n}" for n in omitted]
        if data:
            raw, data = data, redact(data)
            m["redacted"] |= data != raw
            mat_dir.mkdir(parents=True, exist_ok=True)
            f = mat_dir / f"{label[root]}.files.txt"
            f.write_bytes(data)
            m["attachments"].append(_attachment(f, data, gh[1], sources))
    repos = {r["repo"].lower() for r in m["repos"]}
    spec_repo = "sleepeeee/sle_speace"
    if not repos:
        m["error"] = "讀取範圍內沒有 remote 指向 GitHub 的 git 倉庫，網頁席讀不到任何材料"
    elif missing_repo and spec_repo in repos and SLE_REPO not in repos:
        m["error"] = "跨庫材料缺件，不能以規格庫代替待審來源庫"
    elif repos == {SLE_REPO, spec_repo}:
        m["repos"].sort(key=lambda r: r["repo"].lower() != SLE_REPO)
    return m


# ---------- 判定 ----------

def state_of(cwd: str, did: str) -> dict | None:
    p = Path(cwd) / ".rsx" / "run" / "council" / "web" / f"{did}.json"
    try:
        s = json.loads(p.read_text(encoding="utf-8"))
        return s if isinstance(s, dict) else {}
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}


def parse_out(text: str) -> dict:
    for line in reversed(text.strip().splitlines()):
        try:
            d = json.loads(line)
            if isinstance(d, dict):
                return d
        except ValueError:
            continue
    return {}


def classify_dispatch(rc: int, out: dict, state: dict | None) -> str:
    """sent／not_sent／error／unknown。只有確認沒送出才可換家；參數錯誤是工具錯誤，不是沒送出（設計 D3）。"""
    oc = out.get("outcome")
    if oc == "SENT":
        return "sent"
    from web_seat_core import delivery_possible
    if delivery_possible(out) or delivery_possible(state or {}):
        return "unknown"
    if rc == 4:  # 參數或前置錯誤是工具錯誤；但狀態檔顯示可能已送出時，不當沒送出也不當單純錯誤
        return "error"
    if state is not None and state.get("send_state") == "not_sent" and state.get("send_uncertain") is False:
        return "not_sent"
    if rc == 3 and oc == "RETRY_LATER" and state is None:
        return "not_sent"
    return "unknown"


def classify_collect(out: dict) -> str:
    """done 只代表收到，待核的回覆另記 partial。"""
    oc = out.get("outcome")
    if oc in ("OK_PARTIAL", "NEED_EVIDENCE", "INCOMPLETE") or out.get("check_before_use"):
        return "partial"
    if oc == "COMPLETE":
        return "partial" if any(out.get(k) for k in ("evidence_requests", "not_for_verdict", "truncated")) else "done"
    if oc in ("PENDING", "ACK_PENDING", "RETRY_LATER", "UNAVAILABLE"):
        return "retry"
    if oc == "HUMAN_INPUT":
        return "human"
    return "check"


def reply_text(out: dict) -> str:
    for k in ("report", "reply_file"):
        p = out.get(k)
        if isinstance(p, str) and p:
            try:
                text = Path(p).read_bytes().decode("utf-8", errors="replace")
                if text.strip():
                    return text
            except (OSError, ValueError):
                continue
    for k in ("report_markdown", "preliminary_report_markdown"):
        if isinstance(out.get(k), str) and out[k].strip():
            return out[k]
    return ""


# 只攔明確的缺件與截斷訊號，內容能否回答仍由主持者判斷。
_TEXT_GAP = re.compile(r"\b(?:NEED_EVIDENCE|INCOMPLETE|missing evidence|missing attachments?|reply truncated)\b"
                       r"|(?:缺少?|未收到|未提供|未附上|看不到|讀不到|無法讀取|無法存取)(?:必要的?)?(?:證據|附件|材料|檔案)"
                       r"|(?:證據|材料|附件)(?:不足|缺失)|(?:回覆|文字|內容)(?:不完整|不全|被截斷|遭截斷)", re.I)


# ---------- 派發 ----------

def web_order(pol: dict) -> tuple[list[str], str]:
    if (pol.get("consent") or {}).get("web_transfer") != "allow":
        return [], "未同意網頁外送（consent.web_transfer 不是 allow）"
    cfg = (pol.get("council") or {}).get("seats") or {}
    seats = [s for s in WEB_SEATS if (cfg.get(s) or {}).get("enabled") is not False]
    return seats, ("" if seats else "網頁席都被政策停用")


def _run(cmd: list[str], env: dict, cwd: str, timeout: float) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=max(30, timeout))
        return p.returncode, p.stdout
    except subprocess.TimeoutExpired as e:
        return 98, (e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or ""))
    except OSError as e:
        return 99, json.dumps({"outcome": "ERROR", "error": f"啟動失敗：{e}"})


def dispatch_cmd(seat: str, a, did: str, m: dict, sle: tuple, token_env: dict) -> list[str]:
    target = m["repos"][0]
    # 網頁席看不到本機路徑：給不含「審查範圍」目錄清單的題目；Gemini 另把「只看附件」放在開頭
    ctxp = Path(a.out_dir) / f"{seat}.context.md"
    text = a.prompt_text
    ask = CHECK_PROMPT if getattr(a, "web_check", None) else ASK[a.kind]
    if a.kind == "drift":
        text = "網頁席只核對可取得的材料。本機漂移清單未隨附，請標 incomplete-verification 並列未查範圍。\n" + text
    text = redact(text.encode("utf-8")).decode("utf-8")
    if m.get("redacted") or "已遮>" in text:
        text = "附件裡 <帳號已遮>、<使用者資料夾> 這類字是我遮掉的私人資訊，不是原文寫錯。\n" + text
    ctxp.write_text((GEMINI_NOTE + "\n" if seat == "gemini_web" else "") + text, encoding="utf-8")
    ctx = str(ctxp)
    cmd = [sys.executable, str(WEB_SEAT), seat, "dispatch", "--cwd", a.cwd, "--repo-dir", target["root"],
           "--command", STAGE[a.kind], "--dispatch-id", did, "--target-repo", target["repo"], "--head-sha", target["sha"],
           "--sle-repo", SLE_REPO, "--sle-sha", sle[0], "--mission", ask,
           "--task", ask, "--stage", STAGE[a.kind], "--focus", ask,
           "--change", f"seats-{Path(a.out_dir).name}", "--round", "1", "--context-file", ctx]
    if seat in (getattr(a, "web_current", None) or []):
        cmd.append("--web-current")
    if sle[1]:
        cmd += ["--sle-repo-dir", sle[1]]
    for r in m["repos"][1:]:
        cmd += ["--authorized-repo", f"{r['repo']}@{r['sha']}"]
    if m["attachments"]:
        cmd += ["--attach", *(item["path"] for item in m["attachments"])]
    return cmd


def new_id(kind: str) -> str:
    return f"{STAGE[kind]}-{uuid.uuid4().hex[:12]}"


def check_reply(cwd, out, seat, status):
    """只驗單席收發。保留原件待核標記，不判審查通過。"""
    import web_seat_core as core
    if status != {seat: "partial"}:
        return False
    try:
        meta = json.loads((out / f"{seat}.partial").read_text(encoding="utf-8"))
        did = meta["dispatch_id"]
        if not re.fullmatch(r"muse-[a-f0-9]{12}", did):
            return False
        state = state_of(cwd, did) or {}
        final = state["final"]
        original = final.get("extra") or final
        code = (out / "receipt.txt").read_bytes()
        reply = (out / f"{seat}.md").read_bytes()
        digest = state["input_digests"][str((out / "receipt.txt").resolve())]
        return (meta["outcome"] == final["outcome"] == "OK_PARTIAL" and meta["rc"] == 0
                and (seat == "gemini_web" or meta["reason"] == final["reason"] == "trust_original_received")
                and not state.get("collect_notes") and digest == hashlib.sha256(code).hexdigest()
                and not any(meta.get(k) for k in ("notes", "truncated", "check_before_use", "not_for_verdict"))
                and state["provider"] == seat and state["request"]["dispatch_id"] == did
                and state["send_state"] == "sent" and state["send_uncertain"] is False
                and not state.get("ack_pending") and not original.get("late")
                and len(state.get("reply_hashes") or state.get("replies") or []) == 1
                and core.replay_original(Path(cwd), state, original)
                and hashlib.sha256(reply).hexdigest() == original["reply_sha256"]
                and bool(re.fullmatch(rb"SLE-[0-9a-f]{32}", code))
                and reply.strip().splitlines() in ([code], [code, b"receipt.txt"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def run_web(a, pol: dict, out: Path, end: float, notes: list[str], now=time.monotonic) -> dict:
    """首派依序試網頁席，續接只讀既有回程或收件。"""
    status: dict[str, str] = {}
    seats, why = web_order(pol)
    check = getattr(a, "web_check", None)
    if check:
        seats = [check] if check in seats else []
        why = why or "指定驗收席未啟用"
    if not seats:
        notes.append(f"網頁席：不派（{why}）")
    for s in ([check] if check else WEB_SEATS):
        md, pend, fail, err, partial = (out / f"{s}.{x}" for x in ("md", "pending", "failed", "error", "partial"))
        if partial.is_file():
            notes.append(f"{LABEL[s]}：待核，見 {partial.name}")
            return {**status, s: "partial"}
        if md.is_file() and md.stat().st_size > 0:
            return {**status, s: "done"}
        if err.is_file():
            return {**status, s: "error"}
        if pend.is_file():
            status[s] = "pending"
            if s not in seats:
                notes.append(f"{LABEL[s]}：政策未允許收件，保留原派發")
                return status
            try:
                meta = json.loads(pend.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {}
            did = meta.get("dispatch_id") if isinstance(meta, dict) else None
            if not isinstance(did, str) or not re.fullmatch(r"[A-Za-z0-9._-]{8,64}", did) or meta.get("cwd", a.cwd) != a.cwd:
                notes.append(f"{s}：{pend.name} 損壞或專案不符，請用 web_seat.py {s} status 回原派發位置核對，勿重派")
                return status
            status[s] = collect(s, a, did, out, end, notes, now)
            if refused(out, s):  # 續接不重組材料，只清掉假回覆並請主持者重派
                set_aside(out, s, "續接")
                _mark(out, s, "failed", "已送達，但只回罐頭拒答，不算審查")
                status[s] = "failed"
                notes.append(f"{LABEL[s]}：只收到罐頭拒答，不算審查，多半是該模式額度用完。請換新的 --out 重派一次，會自動改用 {SPARE_MODEL} 或 GPT。")
            return status
        if fail.is_file():
            seats = [x for x in seats if x != s]
            status[s] = "failed"
    if getattr(a, "resume", False) or not seats:
        return status
    if check:
        # 獨立驗收不掃描工作樹，識別碼只進附件，禁止跨投。
        sle = sle_pin()
        if not sle[0] or not sle[1]:
            notes.append("收發驗證須在已推送的 SLE 來源庫執行")
            return {check: "error"}
        receipt = out / "receipt.txt"
        data = ("SLE-" + secrets.token_hex(16)).encode("ascii")
        try:
            with receipt.open("xb") as f:
                f.write(data)
        except OSError:
            notes.append("無法建立驗收附件，保留原件並停止")
            return {check: "error"}
        m = {"repos": [{"root": sle[1], "repo": SLE_REPO, "sha": sle[0]}],
             "attachments": [_attachment(receipt, data, SLE_REPO, [])],
             "missing": [], "denied": [], "untracked_excluded": [], "error": ""}
    else:
        m = build_material(a.read, out, a.include_untracked, a.prompt_text)
    if a.kind == "drift":
        notes.append("網頁席未附本機漂移清單，僅作部分核對，請由可讀清單的本機席補查。")
        m["local_inventory_included"] = False
    tracked_empty = not m["attachments"]
    no_diff = not any(item["name"].endswith(".diff.txt") for item in m["attachments"])
    if not m["error"] and no_diff and m["untracked_excluded"] and (tracked_empty or not a.include_untracked):
        m["error"] = "無可附內容，請核對排除清單和 --include-untracked 設定"
    if not m["error"]:
        if not check:
            sle = sle_pin()
        m["sle"] = {"repo": SLE_REPO, "sha": sle[0]}
        if not sle[0]:
            m["error"] = sle[2]
    manifest = out / "web-material.json"
    manifest.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
    if m["error"]:
        _mark(out, seats[0], "error", "工具前置失敗：" + m["error"])
        notes.append(f"網頁席：不派（{m['error']}，見 {manifest.name}）")
        return {seats[0]: "error"}
    excluded = len(m["denied"]) + len(m["untracked_excluded"])
    notes.append(f"網頁材料：附件 {len(m['attachments'])}，沒附上的原檔 {len(m.get('omitted', []))}，排除 {excluded}，缺件 {len(m['missing'])}，詳見 {manifest.name}")
    size = sum(item["bytes"] for item in m["attachments"])
    queue, turned_down, dids, tries = [(s, None) for s in seats], set(), {}, 0
    while queue:
        seat, model = queue.pop(0)
        if size > BUDGET:  # 兩家都上傳同一批附件：太大就兩家都不派，不因大小換家
            _mark(out, seat, "failed", f"附件 {size // 1000} KB 超過上限 {BUDGET // 1000} KB")
            notes.append(f"{LABEL[seat]}：附件 {size // 1000} KB 超過上限 {BUDGET // 1000} KB，確認沒送出")
            status[seat] = "failed"
            continue
        if seat == "gemini_web":
            if tracked_empty:
                import web_seat_core as core
                try:
                    strict = core.web_selection(core.web_model(seat)) == "require"
                except (ValueError, OSError):
                    strict = True
                if strict:
                    _mark(out, seat, "error", "嚴格指定或設定無法核實，缺附件不改派")
                    return {**status, seat: "error"}
                _mark(out, seat, "failed", "無可附材料，Gemini 看不到 GitHub")
                notes.append("Gemini 網頁：無可附材料，確認沒送出，改 GPT 網頁")
                status[seat] = "failed"
                continue
            notes.append("Gemini 網頁只能看附件，沒附上的檔列在 web-material.json 的 omitted")
        elif any(r["root"] and r["repo"].lower() == "sleepeeee/sle_speace" for r in m["repos"]):
            notes.append("GPT 網頁：私有倉庫 sle_speace 的固定 SHA 能否被讀取未驗證，覆蓋以附件為準")
        did = new_id(a.kind)
        dids[seat] = did
        token = secrets.token_hex(16)  # 只放在這個子行程的環境，不寫檔（審查臂讀得到專案內的檔）
        env = {**os.environ, "SLE_WEB_DISPATCH_TOKEN": token, "SLE_COUNCIL_TRACE": "1", "SLE_COUNCIL_NESTED": "1", "SLE_INTERNAL_CALL": "1"}
        cmd = dispatch_cmd(seat, a, did, m, sle, env) + (["--web-model", model] if model else [])
        try:
            if json.loads(manifest.read_text(encoding="utf-8")) != m or any(
                    hashlib.sha256(Path(item["path"]).read_bytes()).hexdigest() != item["sha256"]
                    for item in m["attachments"]):
                raise ValueError("材料已變更")
        except (OSError, ValueError):
            _mark(out, seat, "error", "材料清單或附件核對失敗，未送出")
            return {**status, seat: "error"}
        (out / f"{seat}.pending").write_text(json.dumps({"dispatch_id": did, "cwd": a.cwd}), encoding="utf-8")
        rc, text = _run(cmd, env, a.cwd, max(end - now(), 300))  # 送出途中被砍會變成送了收不回；adapter 單頁上限 240 s
        try:  # 送達不明時回頭查派發當下的回報；寫不出來不影響送達判定
            (out / f"{seat}.dispatch.log").write_text(f"rc={rc}\n{text[-4000:]}".replace(token, "***"), encoding="utf-8")
        except OSError as e:
            notes.append(f"{LABEL[seat]}：派發回報寫檔失敗（{e}），不影響判定")
        res = parse_out(text)
        state = state_of(a.cwd, did)
        st = classify_dispatch(rc, res, state)
        if state and state.get("model_deviation"):
            notes.append(f"{LABEL[seat]}：選模偏離，核對原派遣 model_deviation；同任務若為一般偏好失效，下次可用 --web-current {seat}")
        if st == "not_sent" and ((res.get("block_fallback") and not (model and "web_model_" in str(res.get("error") or res.get("reason") or ""))) or res.get("handoff_required")
                                 or res.get("outcome") == "HUMAN_INPUT" or rc == 2
                                 or ((state or {}).get("web_model_preferred") or {}).get("selection") == "require"):
            _mark(out, seat, "error", "確認未送，禁止改派，核對原派遣與派席手冊")
            notes.append(f"{LABEL[seat]}：確認未送，不換家。依派席手冊排錯，登入或真人驗證交使用者。")
            return {**status, seat: "error"}
        if st == "not_sent":
            (out / f"{seat}.pending").unlink(missing_ok=True)
            _mark(out, seat, "failed", f"確認沒送出：{res.get('outcome')} {res.get('reason') or res.get('error') or ''}")
            notes.append(f"{LABEL[seat]}：確認沒送出，查原派遣與派席手冊，依本次路由處理")
            status[seat] = "failed"
            continue
        if st == "error":
            (out / f"{seat}.pending").unlink(missing_ok=True)
            (out / f"{seat}.error").write_text(text[-1500:], encoding="utf-8")
            notes.append(f"{LABEL[seat]}：工具錯誤，不換家（原文在 {seat}.error）；保留本次回程，用 web_seat.py {seat} status --cwd {a.cwd} 核對，勿整輪重派")
            status[seat] = "error"
            return status
        if st == "unknown":
            (out / f"{seat}.pending").write_text(json.dumps({"dispatch_id": did, "cwd": a.cwd}), encoding="utf-8")
            notes.append(f"{LABEL[seat]}：送達不明，不改派；回原派發位置核對（dispatch_id={did}）")
            notes.append(by_hand(seat, out, a.cwd, did))
            status[seat] = "pending"
            return status
        status[seat] = collect(seat, a, did, out, end, notes, now)
        if check or not refused(out, seat) or ((state or {}).get("web_model_preferred") or {}).get("selection") == "require":
            return status
        used = (state or {}).get("model") or model or "目前"
        set_aside(out, seat, used)
        tries += 1  # 備用模式帶附件偶爾也會拒答，重開新對話常就成功，所以最多給它兩次
        again = tries < 3
        notes.append(f"{LABEL[seat]}：{used} 模式只回罐頭拒答，不算審查。改用{'新對話的 ' + SPARE_MODEL + ' 模式' if again else ' GPT 網頁'}。")
        if again:
            queue.insert(0, (seat, SPARE_MODEL))
        else:
            _mark(out, seat, "failed", "已送達，但只回罐頭拒答，不算審查")
            turned_down.add(seat)
            status[seat] = "failed"
    lost = [s for s in seats if s in dids and s not in turned_down and status.get(s) == "failed"]
    if lost and m["attachments"] and not check:
        notes.append(by_hand(lost[0], out, a.cwd, dids[lost[0]]))  # 沒有任何一席收到：像人一樣自己送一次
    return status


SPARE_MODEL = "Hydrogen"  # 偏好的 Gemini 模式額度用完時改用這個
REFUSAL = re.compile(r"我(?:只)?是(?:一?個)?(?:大型)?(?:語言模型|文字型)|我只能(?:產生|處理)文字|超出.{0,4}我的能力|幫不上忙|我(?:無法|沒辦法)(?:幫忙|協助)|I(?:'m| am) (?:just |only )?a (?:large )?language model|I (?:can't|cannot|am unable to) (?:help|assist)|^(?:抱歉，)?發生錯誤(?:[。！]|，請稍後再試。?)?$|^something went wrong\.?(?: \(\d+\))?$|(?:我|抱歉).{0,20}做不到這|我(?:無法|沒辦法)回答這", re.I)


def refused(out: Path, seat: str) -> bool:
    """Gemini 的模式額度用完時不明說，只回一句跟題目無關的拒答（2026-12-23 實測連 1+1 也拒）。這不是審查意見。"""
    try:
        text = (out / f"{seat}.md").read_text(encoding="utf-8").strip()
    except OSError:
        return False
    if seat != "gemini_web" or not 0 < len(text) <= 120 or re.search(r"PROCEED|CONDITIONAL|FAIL|PASS|Critical|Major|Minor|結論|通過|放行|沒問題|沒有問題|建議", text):
        return False
    # 罐頭句的說法一直換，認不完。很短、只用第一人稱講自己，沒提到問題、檔案、數字或缺材料，就不是審查。
    about_self = (len(text) <= 60 and re.search(r"我|\bI\b", text) and not _TEXT_GAP.search(text)
                  and not re.search(r"[0-9`/\\]|\w\.\w|問題|附件|檔|issue|應該?[刪改補先]|不用改|可以合併|可行|同意|錯誤|風險|漏掉|缺漏|需要|沒收到|看不到|完整|diff|沒毛病|problem", text, re.I))
    return bool(REFUSAL.search(text[:60]) or about_self)


def set_aside(out: Path, seat: str, used: str) -> None:
    """拒答原句留檔，但不佔該席的回程檔。"""
    (out / f"{seat}.md").replace(out / f"{seat}.refused-{len(list(out.glob(seat + '.refused-*'))) + 1}-{re.sub(r'[^0-9A-Za-z一-鿿-]', '_', used)}.txt")
    (out / f"{seat}.partial").unlink(missing_ok=True)


def cool_wait(last: dict) -> float | None:
    """冷卻還剩幾秒。沒給可用的時間就回 None。"""
    try:
        t = datetime.fromisoformat(str(last.get("retry_at")).replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0.0, t.timestamp() - time.time()) if t.tzinfo else None


def by_hand(seat: str, out: Path, cwd: str, did: str) -> str:
    """程式做不下去時，給接手的人對話網址、附件和存放位置，不必自己找。有沒有送出只看派發狀態檔，不明就先看原對話。"""
    state = state_of(cwd, did) or {}
    sent = "unknown" if state.get("send_uncertain") else {"sent": "yes", "not_sent": "no"}.get(state.get("send_state"), "unknown")
    ask = state.get("request_file") or out / (seat + ".context.md")
    url = state.get("conv_url")
    look = (f"用 ego-browser 打開 {url}" if url else f"用 ego-browser 到 {LABEL[seat]}的最近對話找這一題") + f"（題目見 {ask}）"
    save = f"核對題目和附件是這一題、回覆已寫完，再把全文存成 {out / (seat + '.md')}，首行寫「人工從瀏覽器抄回」、對話網址和模型"
    if sent == "yes":
        return f"{LABEL[seat]}接手：{look}，還在寫就等，寫完{save}。勿重送。"
    send = f"開新對話，上傳 {out / 'web-material'} 裡的附件，貼上 {ask} 的內容送出，寫完{save}"
    if sent == "no":
        return f"{LABEL[seat]}接手：確定沒送出。{send}。登入或真人驗證交使用者。"
    return f"{LABEL[seat]}接手：{look}。有這一題就等它寫完，{save}。生成中的題目可能要寫完才顯示，隔幾分鐘再看一次，確定沒有才{send}。"


def collect(seat: str, a, did: str, out: Path, end: float, notes: list[str], now=time.monotonic) -> str:
    """輪詢 collect 直到終態或期限。終態原文存 .md，待核提示存 .partial，未收到則保留 .pending。"""
    env = {**os.environ, "SLE_COUNCIL_TRACE": "1"}
    cmd = [sys.executable, str(WEB_SEAT), seat, "collect", "--cwd", a.cwd, "--dispatch-id", did, "--wait-min", "2"]
    recovery = []
    retry_reason = ""
    kind = "retry"
    while True:
        rc, text = _run(cmd + recovery, env, a.cwd, end - now())
        last = parse_out(text)
        if seat == "chatgpt":
            oc, why = last.get("outcome"), str(last.get("reason", ""))
            if oc == "DUPLICATE" and why == "already_finalized" and not recovery and not retry_reason and now() < end:
                recovery = ["--replay"]
                continue
            if oc == "UNAVAILABLE":
                if retry_reason or now() >= end or not re.fullmatch(r"timeout|bridge_error:(http_(429|5\d\d|fetch_failed)|bridge_timeout)", why):
                    break
                retry_reason = why
                recovery = ["--retry"]
                continue
            if oc == "PENDING" and why in ("cooldown", "cooldown_lock"):
                # 每次讀取後固定冷卻 30 秒，429 才更久。期限內就等到時間再收，不因冷卻放棄。
                left = cool_wait(last)
                if left is None or now() + left + 1 >= end:
                    break
                time.sleep(max(left + 1, 5))  # 重試時間已過卻仍說冷卻時，不要每秒打一次
                continue
            # 重播待核時，保留原派發供下次續收。
            if oc == "PENDING" and recovery == ["--replay"]:
                break
            recovery = []
        kind = classify_collect(last)
        if kind in ("done", "partial"):
            body = reply_text(last)
            gap = _TEXT_GAP.search(body)
            if kind == "partial" or gap or not body.strip() or "\ufffd" in body or rc != 0:
                kind = "partial"
                reason = (gap.group() if gap else "缺回覆文字" if not body.strip() else
                          "回覆文字解碼不全" if "\ufffd" in body else "請核對原對話")
                info = {k: last[k] for k in ("outcome", "reason", "check_before_use", "notes", "evidence_requests",
                                              "truncated", "not_for_verdict", "reply_file", "report") if k in last}
                info.update(dispatch_id=did, rc=rc, check=reason)
                (out / f"{seat}.partial").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
                notes.append(f"{LABEL[seat]}：{reason}（{seat}.partial），勿重派")
            if body:
                (out / f"{seat}.md").write_bytes(body.encode("utf-8"))
            (out / f"{seat}.pending").unlink(missing_ok=True)
            return kind
        if kind == "human":
            notes.append(f"{LABEL[seat]}：需要登入或驗證，完成後同一個 --out 再跑一次就會續收")
            break
        if kind == "check" or now() >= end:
            break
        time.sleep(5)
    if retry_reason:
        last["retry_reason"] = retry_reason
    (out / f"{seat}.log").write_text(json.dumps(last, ensure_ascii=False), encoding="utf-8")
    if last.get("reason") in ("cooldown", "cooldown_lock"):
        notes.append(f"{LABEL[seat]}：冷卻結束後以同一 --out 續收，時間見 {seat}.log 的 retry_at")
    reason = last.get("reason") or last.get("outcome") or f"rc={rc}"
    notes.append(by_hand(seat, out, a.cwd, did))
    notes.append(f"{LABEL[seat]}：尚未收回（{reason}），先用同一 --out 再跑一次續收，還是收不回就核對原對話並人工接手，勿重派（dispatch_id={did}，細節 {seat}.log）")
    return "pending"


def _mark(out: Path, seat: str, ext: str, why: str) -> None:
    (out / f"{seat}.pending").unlink(missing_ok=True)
    (out / f"{seat}.{ext}").write_text(why, encoding="utf-8")


# ---------- 額度 ----------

def quota_web() -> dict:
    """直接問 adapter probe（≥45 秒）；網頁額度預查不到的標未知，照可用。不送任何字。"""
    res = {}
    env = {**os.environ}
    for seat in WEB_SEATS:
        if not ADAPTER[seat].is_file():
            res[seat] = "叫不到（缺 adapter）"
            continue
        rc, text = _run([sys.executable, str(ADAPTER[seat]), "probe"], env, str(HERE), 60)
        d = parse_out(text)
        if rc == 98:
            res[seat] = "未知（探測逾時，照可用處理）"
        elif d.get("ready"):
            res[seat] = "可用" + ("（額度要送出後才知道）" if seat == "chatgpt" else "")
        elif "quota" in str(d.get("reason", "")):
            res[seat] = "額度用盡"
        elif d.get("reason") in ("login_required", "human_verification"):
            res[seat] = "需登入或驗證"
        else:
            res[seat] = f"叫不到（{d.get('reason') or d.get('error') or rc}）"
    return res


# ---------- 自檢 ----------

_FAKE = r'''
import json, os, sys
from pathlib import Path
seat, action = sys.argv[1], sys.argv[2]
args = sys.argv[3:]
def opt(k):
    return args[args.index(k) + 1] if k in args else None
sc = json.loads(os.environ["FAKE_SCENARIO"])
cwd = opt("--cwd")
did = opt("--dispatch-id")
Path(os.environ["FAKE_CALLS"]).open("a").write(f"{seat} {action} token={'SLE_WEB_DISPATCH_TOKEN' in os.environ} trace={os.environ.get('SLE_COUNCIL_TRACE')}\n")
step = sc.get(seat, {}).get(next((k for k in ("--retry", "--replay") if k in args), action), {})
if action == "dispatch" and step.get("state"):
    d = Path(cwd) / ".rsx" / "run" / "council" / "web"; d.mkdir(parents=True, exist_ok=True)
    (d / f"{did}.json").write_text(json.dumps(step["state"]))
out = dict(step.get("out", {}))
if out.get("report") == "@report":
    p = Path(cwd) / "fake-report.md"; p.write_text("審查回覆本文", encoding="utf-8"); out["report"] = str(p)
print(json.dumps(out))
sys.exit(step.get("rc", 0))
'''


def self_check_cases(t) -> None:
    import argparse
    import tempfile
    from unittest.mock import patch
    t("拒絕清單命中敏感檔名", all(denied(x) for x in (".env", "a/.env.local", "x/secret.json", "k.pem", "a/settings.local.json", "f.bak-2", "my_token.txt"))
      and not denied("seats.py") and not denied("a/design.md"))
    dc = classify_dispatch
    t("SENT→sent", dc(0, {"outcome": "SENT"}, None) == "sent")
    t("狀態檔 not_sent→確認沒送出", dc(3, {"outcome": "UNAVAILABLE"}, {"send_state": "not_sent", "send_uncertain": False}) == "not_sent")
    t("RETRY_LATER 且無狀態檔→確認沒送出", dc(3, {"outcome": "RETRY_LATER"}, None) == "not_sent")
    t("ENV_ERROR 缺原狀態不可推斷沒送出", dc(3, {"outcome": "ENV_ERROR"}, None) == "unknown")
    t("未決意圖不得換家", dc(3, {"send_state": "intent"}, {"send_state": "not_sent", "send_uncertain": False}) == "unknown")
    for k in ("sent", "after_send", "send_message_id", "conv_url"):
        failed = {"send_state": "not_sent", "send_uncertain": False}
        t("送達衝突 " + k, dc(3, {k: True}, failed) == dc(3, {}, {**failed, k: True}) == "unknown")
    t("ENV_ERROR 但有狀態檔→不明", dc(3, {"outcome": "ENV_ERROR"}, {"send_state": "sending"}) == "unknown")
    t("BUSY 不算沒送出", dc(3, {"outcome": "BUSY"}, None) == "unknown")
    t("rc 4 且狀態檔寫 not_sent→仍是工具錯誤；狀態檔不明→待核對", dc(4, {"outcome": "ERROR"}, {"send_state": "not_sent", "send_uncertain": False}) == "error"
      and dc(4, {"outcome": "ERROR"}, {"send_state": "uncertain", "send_uncertain": True}) == "unknown")
    t("拒絕清單：.npmrc、id_rsa、*.key、secrets/ 目錄", all(denied(x) for x in (".npmrc", "a/id_rsa", "x.key", "secrets/prod.yaml", "a/.ssh/config")))
    t("參數錯誤（rc 4）是工具錯誤，不是沒送出", dc(4, {"outcome": "ERROR", "error": "參數錯誤：x"}, None) == "error")
    t("rc 4 即使輸出像沒送出也不換家", dc(4, {"outcome": "ERROR", "send_state": "not_sent"}, None) == "error")
    t("例外或讀不到→不明", dc(1, {}, None) == "unknown")
    cc = classify_collect
    t("OK_PARTIAL 帶 report→待核", cc({"outcome": "OK_PARTIAL", "report": "x"}) == "partial")
    t("PENDING／ACK_PENDING→retry", cc({"outcome": "PENDING"}) == "retry" and cc({"outcome": "ACK_PENDING"}) == "retry")
    t("HUMAN_INPUT→human", cc({"outcome": "HUMAN_INPUT"}) == "human")
    t("INSPECT／RESULT_LOST→待核對", cc({"outcome": "INSPECT"}) == "check" and cc({"outcome": "RESULT_LOST"}) == "check")
    pol = {"consent": {"web_transfer": "allow"}, "council": {"seats": {"gemini_web": {"enabled": True}, "chatgpt": {"enabled": True}}}}
    t("路由：預設 Gemini 網頁優先、GPT 網頁次之", web_order(pol)[0] == ["gemini_web", "chatgpt"])
    t("未同意外送→不派網頁席", web_order({**pol, "consent": {"web_transfer": "unasked"}})[0] == [])
    t("停用 Gemini 網頁→只剩 GPT", web_order({**pol, "council": {"seats": {"gemini_web": {"enabled": False}, "chatgpt": {}}}})[0] == ["chatgpt"])

    # 材料：暫存倉庫＋本機 bare remote（GitHub 判定用 monkeypatch）
    real_gh = globals()["github_remote"]
    globals()["github_remote"] = lambda root: ("origin", "own/name")
    try:
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)

            def g(*x, cwd=None):
                subprocess.run(["git", *x], cwd=str(cwd or d / "w"), check=True, capture_output=True)
            g("init", "-q", "--bare", str(d / "bare.git"), cwd=d)
            g("clone", "-q", str(d / "bare.git"), str(d / "w"), cwd=d)
            for k, v in (("user.email", "t@t"), ("user.name", "t")):
                g("config", k, v)
            (d / "w" / "sub").mkdir(); (d / "w" / "outside").mkdir()
            private = d / "w" / "sub" / ".rsx" / "run"
            private.mkdir(parents=True)
            ordinary = d / "w" / "outside" / "run.json"
            ordinary.write_text('{"kind":"job"}')
            for f in ("sub/.rsx/run/tracked.md", "sub/b.txt", "outside/o.txt", "sub/key.pem"):
                (d / "w" / f).write_text("v1\n")
            old = d / "w" / "sub" / "old"
            (old / "nested").mkdir(parents=True)
            (old / "nested" / "tracked.md").write_text("v1")
            (old / "deleted.md").write_text("v1")
            (old / "run.json").write_text(json.dumps(dict(kind="review", host="codex", cwd="w", read=["w"], prompt="PRIVATE-RUN")))
            g("add", "."); g("commit", "-q", "-m", "c1"); g("push", "-q", "origin", "HEAD")
            base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(d / "w"), capture_output=True, text=True).stdout.strip()
            (d / "w" / "sub" / "c.txt").write_text("本機未推送提交\n"); g("add", "."); g("commit", "-q", "-m", "c2")
            (d / "w" / "sub" / "b.txt").write_text("v2 已修改\n")
            (d / "w" / "sub" / "key.pem").write_text("SECRET\n")
            (d / "w" / "outside" / "o.txt").write_text("範圍外的修改\n")
            ordinary.write_text('{"kind":"updated"}')
            (d / "w" / "sub" / "new.txt").write_text("新計畫檔\n")
            (d / "w" / "sub" / ".env").write_text("TOKEN=1\n")
            for name in ("tracked.md", "new.md"):
                (private / name).write_text("PRIVATE-RUN\n")
            out = d / "o"; out.mkdir()
            m = build_material([str(d / "w" / "sub")], out, True)
            body = Path(m["attachments"][0]["path"]).read_text(encoding="utf-8") if m["attachments"] else ""
            t("材料：排除已追蹤與未追蹤回程", "PRIVATE-RUN" not in body and sum(".rsx/run/" in x for x in m["denied"]) == 2)
            t("材料：固定 SHA＝已推送祖先", bool(m["repos"]) and m["repos"][0]["sha"] == base and not m["error"])
            t("材料：含未推送提交、未提交修改與（明給範圍的）未追蹤新檔", "c.txt" in body and "v2 已修改" in body and "新計畫檔" in body)
            t("材料：讀取範圍外的髒檔不在附件內", "範圍外的修改" not in body and "o.txt" not in body)
            t("材料：列實際附件來源", sorted(m["attachments"][0]["sources"]) == ["sub/b.txt", "sub/c.txt", "sub/new.txt"])
            g("clone", "-q", str(d / "bare.git"), str(d / "spec"), cwd=d)
            normal_change = build_material([str(ordinary.parent)], out, False)
            t("材料：一般任務設定修改仍附同目錄差異", not normal_change["error"]
              and any("outside/o.txt" in a["sources"] and "outside/run.json" in a["sources"] for a in normal_change["attachments"]))
            (d / "spec" / "sub" / "b.txt").write_bytes(b"\0binary")
            with patch(__name__ + ".github_remote", lambda root: ("origin", SLE_REPO if Path(root).name == "w" else "sleepeeee/sle_speace")):
                roots = [str(d / "spec"), str(d / "w")]
                for order in (roots, roots[::-1]):
                    pair = build_material(order, out, False)
                    t("材料：二進位缺件與雙庫調序不影響主庫", pair["missing"] and not pair["error"] and pair["repos"][0]["repo"] == SLE_REPO
                      and pair["repos"][0]["sha"] == base and len(pair["repos"]) == 2)
            with patch(__name__ + ".github_remote", lambda root: None if Path(root).name == "w" else ("origin", "sleepeeee/sle_speace")):
                for order in (roots, roots[::-1]):
                    t("材料：來源庫無法辨識時不以規格庫替代", bool(build_material(order, out, False)["error"]))
                t("材料：單獨審規格庫仍可用", not build_material(roots[:1], out, False)["error"])
            with patch(__name__ + ".github_remote", lambda root: ("origin", "other/project" if Path(root).name == "w" else "sleepeeee/sle_speace")):
                for order in (roots, roots[::-1]):
                    t("材料：第三庫不能掩蓋來源缺失", bool(build_material([*order, str(d / "missing")], out, False)["error"]))
            (old / "nested" / "tracked.md").write_text("PRIVATE-RUN")
            (old / "subagent.md").write_text("PRIVATE-RUN")
            (old / "deleted.md").rename(d / "deleted.md")
            fresh = old.parent / "previous"
            fresh.mkdir()
            for signal in (".run.lock", "subagent.requested"):
                orphan = old.parent / ("orphan" + signal)
                (orphan / "nested").mkdir(parents=True)
                (orphan / signal).touch()
                (orphan / "nested/subagent.md").write_text("PRIVATE-ORPHAN")
                result = build_material([str(orphan / "nested")], out, True)
                t(f"材料：遺失識別檔仍依 {signal} 排除回程", not result["error"] and not result["attachments"] and bool(result["denied"]))
            (fresh / "run.json").write_bytes((old / "run.json").read_bytes())
            (fresh / "subagent.md").write_text("PRIVATE-RUN")
            normal = old.parent / "ordinary"
            normal.mkdir()
            (normal / "run.json").write_text('{"kind":"review"}')
            def check_old(label: str, dest: Path) -> None:
                result = build_material([str(old.parent)], dest, True)
                data = Path(result["attachments"][0]["path"]).read_text(encoding="utf-8")
                t(label, not result["error"] and "sub/old/" not in data and "sub/previous/" not in data
                  and "sub/ordinary/run.json" in data
                  and not result["deleted"] and not any("sub/old/" in x for x in result["attachments"][0]["sources"]))
            check_old("材料：排除舊自訂回程與下層，保留一般 run.json", out)
            narrow = build_material([str(old / "nested")], out, True)
            t("材料：只讀舊回程下層也不送", not narrow["attachments"] and bool(narrow["denied"]))
            (old / "run.json").rename(d / "saved.json")
            check_old("材料：已刪除回程識別檔時仍排除舊回程", out)
            narrow = build_material([str(old / "nested")], out, True)
            t("材料：祖先識別檔已刪除仍不送下層", not narrow["attachments"] and bool(narrow["denied"]))
            g("update-index", "--skip-worktree", "sub/old/run.json")
            for scope in (old, old / "nested"):
                sparse = build_material([str(scope)], out, True)
                t(f"材料：稀疏工作樹仍隔離 {scope.name} 回覆",
                  not sparse["error"] and not sparse["attachments"] and bool(sparse["denied"]))
            g("update-index", "--no-skip-worktree", "sub/old/run.json")
            for layer in ("intermediate", "HEAD", "index"):
                local = old.parent / layer
                (local / "nested").mkdir(parents=True)
                (local / "run.json").write_bytes((d / "saved.json").read_bytes())
                (local / "nested/subagent.md").write_text("PRIVATE-LOCAL")
                g("add", f"sub/{layer}")
                if layer != "index":
                    g("commit", "-q", "-m", "local receipt")
                (local / "run.json").rename(d / f"{layer}.json")
                if layer == "intermediate":
                    g("commit", "-q", "-m", "remove marker", "--", f"sub/{layer}/run.json")
                for scope in (local, local / "nested"):
                    result = build_material([str(scope)], out, True)
                    t(f"材料：僅 {layer} 留有識別檔時排除 {scope.name} 回覆",
                      not result["error"] and not result["attachments"]
                      and any(x.endswith("/nested/subagent.md") for x in result["denied"]))
            active = build_material([str(old.parent)], old.parent, True)
            private_only = build_material([str(fresh)], out, False)
            t("材料：不附新檔也先辨識敏感回程", bool(private_only["denied"]) and not private_only["untracked_excluded"])
            t("材料：當前回程的追蹤檔不送", not active["attachments"] and not active["error"]
              and any("sub/b.txt" in x for x in active["denied"]))
            real_git = _git
            for op in ("--name-only", "--patch", "ls-files"):
                with patch(__name__ + "._git", lambda root, *args: (1, b"") if op in args else real_git(root, *args)):
                    t(f"材料：{op} 失敗不送", bool(build_material([str(d / "w" / "sub")], out, True)["error"]))
            (d / "w" / "sub" / "binary.dat").write_bytes(b"\0abc")
            g("add", "sub/binary.dat")
            binary = build_material([str(d / "w" / "sub")], out, True)
            t("材料：二進位差異列缺件，不列為已附來源", any("binary.dat" in n for n in binary["missing"])
              and "sub/binary.dat" not in binary["attachments"][0]["sources"])
            (d / "w" / "outside" / "ext.txt").write_text("TOPSECRET-OUTSIDE\n")
            try:
                os.symlink(d / "w" / "outside" / "ext.txt", d / "w" / "sub" / "link.txt")
                inner = d / "o3"; inner.mkdir()
                m2 = build_material([str(d / "w" / "sub")], inner, True)
                b2 = Path(m2["attachments"][0]["path"]).read_text(encoding="utf-8") if m2["attachments"] else ""
                t("材料：未追蹤符號連結不跟進、範圍外內容不外送", "TOPSECRET-OUTSIDE" not in b2 and any("link.txt" in x for x in m2["untracked_excluded"]))
            except (OSError, NotImplementedError):
                print("SKIP 材料：符號連結（本機無建立權限）")
            try:
                os.link(d / "w" / "outside" / "ext.txt", d / "w" / "sub" / "hard.txt")
                inner5 = d / "o5"; inner5.mkdir()
                m5 = build_material([str(d / "w" / "sub")], inner5, True)
                b5 = Path(m5["attachments"][0]["path"]).read_text(encoding="utf-8") if m5["attachments"] else ""
                t("材料：未追蹤硬連結不外送", "TOPSECRET-OUTSIDE" not in b5 and any("hard.txt" in x for x in m5["untracked_excluded"]))
            except OSError:
                print("SKIP 材料：硬連結（本機無法建立）")
            if os.name == "nt":
                jd = d / "w" / "sub" / "junc"
                r = subprocess.run(["cmd", "/c", "mklink", "/J", str(jd), str(d / "w" / "outside")], capture_output=True)
                if r.returncode == 0:
                    inner4 = d / "o4"; inner4.mkdir()
                    m3 = build_material([str(d / "w" / "sub")], inner4, True)
                    b3 = Path(m3["attachments"][0]["path"]).read_text(encoding="utf-8") if m3["attachments"] else ""
                    t("材料：junction 不跟進、範圍外內容不外送", "TOPSECRET-OUTSIDE" not in b3 and "範圍外的修改" not in b3)
                    subprocess.run(["cmd", "/c", "rmdir", str(jd)], capture_output=True)  # 只拆連接點，不動目標
            t("材料：命中拒絕清單的檔不在附件內且列在輸出", "SECRET" not in body and "TOKEN=1" not in body and any("key.pem" in x for x in m["denied"]) and any(".env" in x for x in m["denied"]))
            m2 = build_material([str(d / "w" / "sub")], d / "o2", False)
            body2 = Path(m2["attachments"][0]["path"]).read_text(encoding="utf-8")
            t("材料：未追蹤檔預設不送、列為排除", "新計畫檔" not in body2 and any("new.txt" in x for x in m2["untracked_excluded"]) and "v2 已修改" in body2)
            texts = lambda mm: "".join(Path(x["path"]).read_text(encoding="utf-8") for x in mm["attachments"])
            (d / "w" / "pub").mkdir()
            (d / "w" / "pub" / "same.md").write_text("已推送沒改的內容\n", encoding="utf-8")
            (d / "w" / "pub" / "paths.md").write_text("C:\\Users\\someone\\a.md /home/someone/b me@example.com 100.70.1.2 10.0.0.5 版本 0.10.1.2 間距 10.25 μm\n", encoding="utf-8")
            (d / "w" / "pub" / "big.csv").write_text("9" * (WHOLE_CAP + 1))
            (d / "w" / "pub" / "api_token.md").write_text("SECRET-WHOLE\n")
            g("add", "pub"); g("commit", "-q", "-m", "c3", "--", "pub"); g("push", "-q", "origin", "HEAD")
            mw = build_material([str(d / "w" / "pub")], d / "o6", False)
            bw = texts(mw)
            t("材料：已推送沒改動的檔附全文（Gemini 看不到 GitHub）", not mw["error"] and "已推送沒改的內容" in bw)
            t("材料：太大的原檔不附但列名", any("big.csv" in x for x in mw["omitted"]) and "big.csv" in bw and "9999" not in bw)
            t("材料：外送前遮掉使用者資料夾、帳號與內網位址", not any(x in bw for x in ("someone", "me@example", "100.70.1.2", "10.0.0.5")) and "0.10.1.2" in bw and "10.25 μm" in bw)
            g("worktree", "add", "-q", "--detach", str(d / "w-b"), "HEAD")
            (d / "w" / "pub" / "same.md").write_text("主樹改過\n", encoding="utf-8")
            (d / "w-b" / "pub" / "same.md").write_text("另一樹改過\n", encoding="utf-8")
            twin = build_material([str(d / "w" / "pub"), str(d / "w-b" / "pub")], d / "o11", False)
            names_ = [x["name"] for x in twin["attachments"]]
            t("材料：同一倉庫的兩個工作樹都附得出去，檔名分得開", not twin["error"] and len(names_) == len(set(names_)) == 4
              and all(any(f"__{w}.{k}.txt" in n for n in names_) for w in ("w", "w-b") for k in ("diff", "files"))
              and "主樹改過" in texts(twin) and "另一樹改過" in texts(twin))
            g("worktree", "remove", "--force", str(d / "w-b"))
            (d / "alt").mkdir(); g("worktree", "add", "-q", "--detach", str(d / "alt" / "w"), "HEAD")
            g("checkout", "-q", "--", "pub/same.md")
            (d / "alt" / "w" / "pub" / "same.md").write_text("另一樹改過\n", encoding="utf-8")
            same = build_material([str(d / "w" / "pub"), str(d / "alt" / "w" / "pub")], d / "o12", False)
            pairs = {x["name"]: Path(x["path"]).read_text(encoding="utf-8") for x in same["attachments"]}
            t("材料：兩棵樹資料夾同名時，差異和全文仍配同一棵", len(pairs) == 3
              and [n for n, body in pairs.items() if "另一樹改過" in body] == ["own__name__w__v2.diff.txt"] and "own__name__w__v2.files.txt" in pairs)
            g("worktree", "remove", "--force", str(d / "alt" / "w"))
            keep = "GET api/users/list app/home/page.tsx '../home/Component' section 10.2.3 token = 'WEB_TOKEN_ENV' /users/list '\\n@AGENTS.md' sle@0.9.88 react@18.2.0"
            t("材料：遮蔽不改壞一般程式碼與章節號", redact(keep.encode()).decode() == keep)
            leak = ["github_pat_" + "a1" * 12, "AIza" + "b2" * 18, "hf_" + "c3" * 12, "xoxb-1234567890-ab", "Bearer " + "d4" * 12, "password='hunter2222'",
                    "/home/someone/x", "/c/Users/someone/x", "C:\\\\Users\\\\someone\\\\x", f"C--Users-{ME}-p", f"C%3A%5CUsers%5C{ME}%5Cx"]
            t("材料：遮掉常見金鑰與本機帳號", all(redact(x.encode()).decode() != x for x in leak) and not any("someone" in redact(x.encode()).decode() for x in leak))
            (d / "w" / "pub" / "pic.png").write_bytes(b"\x89PNG\0")
            wb = argparse.Namespace(read=[str(d / "w" / "pub")], include_untracked=True)
            mb = build_material(wb.read, d / "o10", True)
            t("材料：多一張未追蹤圖片時，已推送的檔仍附得出去", "已推送沒改的內容" in texts(mb) and any("pic.png" in x for x in mb["untracked_excluded"]))
            t("材料：被擋的敏感原檔有列名", any("api_token.md" in x for x in mb["denied"]))
            t("材料：附全文時仍擋敏感檔名", "SECRET-WHOLE" not in bw)
            t("材料：附全文不帶舊回程與範圍外的檔", "PRIVATE-RUN" not in texts(build_material([str(d / "w" / "sub")], d / "o7", False)) and "o.txt" not in bw)
            ask = f"請看 `pub/same.md:3` 和 {d / 'w' / 'pub' / 'big.csv'}，還有不存在的 nope/x.md。"
            t("材料：整個倉庫當範圍時附題目提到的檔", sorted(mentioned(str(d / "w"), "HEAD", ask)) == ["pub/big.csv", "pub/same.md"]
              and "已推送沒改的內容" in texts(build_material([str(d / "w")], d / "o8", False, ask)))
            (d / "w" / "only").mkdir(); (d / "w" / "only" / "n.txt").write_text("只有新檔\n")
            m3 = build_material([str(d / "w" / "only")], d / "o3", False)
            t("材料：範圍只有未追蹤新檔→附件空、列排除檔名", not m3["attachments"] and any("n.txt" in x for x in m3["untracked_excluded"]))
    finally:
        globals()["github_remote"] = real_gh
    with tempfile.TemporaryDirectory() as d:
        m5 = build_material([d], Path(d) / "o", True)
        t("材料：讀取範圍沒有 GitHub 倉庫→工具前置失敗", bool(m5["error"]))

    # 派發流程：假 web_seat 逐情境驗送達判定與換家
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        fake = d / "fake_web_seat.py"; fake.write_text(_FAKE, encoding="utf-8")
        prompt = d / "prompt.md"; prompt.write_text("審查 x", encoding="utf-8")
        real = (globals()["WEB_SEAT"], globals()["build_material"], globals()["sle_pin"], os.environ.get("FAKE_SCENARIO"), os.environ.get("FAKE_CALLS"))
        globals()["WEB_SEAT"] = fake
        att = d / "m.diff"; att.write_text("diff", encoding="utf-8")
        mat = {"repos": [{"repo": "own/name", "root": str(d), "sha": "b" * 40}], "attachments": [_attachment(att, att.read_bytes(), "own/name", ["a.py"])], "missing": [],
               "denied": [], "untracked_excluded": [], "deleted": [], "error": ""}
        globals()["build_material"] = lambda *a, **k: mat
        globals()["sle_pin"] = lambda: ("c" * 40, None, "")
        SENT = {"out": {"outcome": "SENT"}}
        DONE = {"out": {"outcome": "COMPLETE", "report": "@report"}}
        NOTSENT = {"rc": 3, "out": {"outcome": "UNAVAILABLE"}, "state": {"send_state": "not_sent", "send_uncertain": False}}

        def scenario(name, sc, polx=None, mutate=None, resume=False, kind="review", check=None, include=False):
            out = d / name; out.mkdir()
            calls = d / f"{name}.calls"; calls.write_text("")
            os.environ["FAKE_SCENARIO"] = json.dumps(sc); os.environ["FAKE_CALLS"] = str(calls)
            a = argparse.Namespace(kind=kind, cwd=str(d), read=[str(d)], include_untracked=include, prompt_full=prompt, prompt_text=prompt.read_text(encoding="utf-8"), out_dir=str(out), resume=resume, web_check=check)
            if mutate:
                mutate(out)
            notes: list[str] = []
            st = run_web(a, polx or pol, out, time.monotonic() + 60, notes, now=time.monotonic)
            return st, out, calls.read_text(), notes
        try:
            with patch.dict(globals(), sle_pin=lambda: ("c" * 40, str(d), ""), build_material=None):
                for seat in WEB_SEATS:
                    st, out, calls, _ = scenario("only-" + seat, {seat: {"dispatch": NOTSENT}}, check=seat)
                    t("隔離驗收不跨投 " + seat, st == {seat: "failed"} and calls.count("dispatch") == 1)
                    code = (out / "receipt.txt").read_text(encoding="ascii")
                    (out / f"{seat}.md").write_text(code, encoding="ascii")
                    t("隨機碼只在附件且待核不通過", code not in (out / f"{seat}.context.md").read_text(encoding="utf-8")
                      and not check_reply(d, out, seat, {seat: "partial"}))
            for tag, detail in (("strict", {"block_fallback": True}), ("login", {"handoff_required": True})):
                first = {**NOTSENT, "out": {**NOTSENT["out"], **detail}}
                st, _, calls, _ = scenario(tag, {"gemini_web": {"dispatch": first}})
                t("未送但禁止跨投 " + tag, st == {"gemini_web": "error"} and "chatgpt" not in calls)
            t("矛盾證據不換家", dc(3, {"message_id": "x"}, NOTSENT["state"]) == "unknown")
            st, out, calls, _ = scenario("a", {"gemini_web": {"dispatch": NOTSENT}, "chatgpt": {"dispatch": SENT, "collect": DONE}})
            t("網頁：Gemini 確認沒送出→改 GPT 並收回", st == {"gemini_web": "failed", "chatgpt": "done"} and (out / "chatgpt.md").read_text(encoding="utf-8") == "審查回覆本文" and (out / "gemini_web.failed").is_file())
            record = json.loads((out / "web-material.json").read_text(encoding="utf-8"))
            t("網頁：清單記錄倉庫、版本、附件與來源", record["repos"][0]["sha"] == "b" * 40
              and record["sle"]["sha"] == "c" * 40 and record["attachments"][0]["sources"] == ["a.py"]
              and record["attachments"][0]["sha256"] == hashlib.sha256(att.read_bytes()).hexdigest())
            _, drift, _, notes = scenario("local-inventory", {"gemini_web": {"dispatch": SENT, "collect": DONE}}, kind="drift")
            t("漂移網頁席標明本機清單未附", "incomplete-verification" in (drift / "gemini_web.context.md").read_text(encoding="utf-8")
              and any("本機席補查" in note for note in notes) and not json.loads((drift / "web-material.json").read_text())["local_inventory_included"])
            att.write_bytes(b"DIFF")
            blocked, _, sent, _ = scenario("tamper", {})
            t("網頁：同長度竄改也擋下，不派任一席", blocked == {"gemini_web": "error"} and not sent)
            att.write_bytes(b"diff")
            ctxs = list(out.glob("gemini_web.context.md"))
            t("網頁：Gemini 收到的 prompt 開頭有「只看附件」說明", len(ctxs) == 1 and ctxs[0].read_text(encoding="utf-8").startswith(GEMINI_NOTE))
            t("網頁：子行程帶權杖與 TRACE，且權杖沒落在回程目錄", "token=True" in calls and "trace=1" in calls and not any("SLE_WEB_DISPATCH_TOKEN" in p.read_text(errors="ignore") for p in out.rglob("*") if p.is_file()))
            st, out, calls, _ = scenario("b", {"gemini_web": {"dispatch": {"rc": 4, "out": {"outcome": "ERROR", "error": "參數錯誤：--x"}}}, "chatgpt": {"dispatch": SENT, "collect": DONE}})
            t("網頁：參數錯誤→工具錯誤，不換家、不派 GPT", st == {"gemini_web": "error"} and "chatgpt" not in calls and (out / "gemini_web.error").is_file())
            st, out, calls, _ = scenario("c", {"gemini_web": {"dispatch": SENT, "collect": {"rc": 3, "out": {"outcome": "INSPECT"}}}, "chatgpt": {"dispatch": SENT, "collect": DONE}})
            t("網頁：送出後收不到→待核對，不改派", st == {"gemini_web": "pending"} and "chatgpt dispatch" not in calls and (out / "gemini_web.pending").is_file())
            no = {"out": {"outcome": "OK_PARTIAL", "report_markdown": "這個要求已經超出我的能力範圍，我只能產生文字。"}}
            real_collect, turns = collect, iter([no["out"]["report_markdown"], "審查回覆本文", *[no["out"]["report_markdown"]] * 3, "審查回覆本文"])

            def scripted(seat, a_, did, o_, *rest):
                (o_ / f"{seat}.pending").unlink(missing_ok=True)
                (o_ / f"{seat}.md").write_text(next(turns), encoding="utf-8")
                return "done"
            globals()["collect"] = scripted
            try:
                st, out, calls, notes = scenario("quota1", {"gemini_web": {"dispatch": SENT}, "chatgpt": {"dispatch": SENT}})
                t("網頁：罐頭拒答不當審查，換模式重送一次", st == {"gemini_web": "done"} and calls.count("gemini_web dispatch") == 2 and "chatgpt" not in calls
                  and (out / "gemini_web.md").read_text(encoding="utf-8") == "審查回覆本文" and any("罐頭拒答" in x for x in notes) and list(out.glob("gemini_web.refused-*")))
                st, out, calls, notes = scenario("quota2", {"gemini_web": {"dispatch": SENT}, "chatgpt": {"dispatch": SENT}})
                t("網頁：換模式後連兩次仍拒答才換 GPT", st == {"gemini_web": "failed", "chatgpt": "done"} and calls.count("gemini_web dispatch") == 3 and len(list(out.glob("gemini_web.refused-*"))) == 3
                  and not (out / "gemini_web.md").exists() and not any("確定沒送出" in x for x in notes))
            finally:
                globals()["collect"] = real_collect
            def mk_pending(o):
                (o / "gemini_web.pending").write_text(json.dumps({"dispatch_id": "review-abc123abc123", "cwd": str(d)}))
            (d / "talk").mkdir(); (d / "talk" / "gemini_web.md").write_text("這段在講語言模型。" + "正常審查內容。" * 40, encoding="utf-8")
            t("網頁：長回覆提到語言模型不誤判成拒答", not refused(d / "talk", "gemini_web"))
            short = ["PROCEED，語言模型部分沒問題。", "語言模型產生的判斷未經獨立驗證，不能當正式研究結論。", "這段超出規格的能力範圍，應刪掉。", "沒有發現問題。", "我沒有發現問題。", "沒發現任何問題，可以合併。", "看起來可以，不用改。", "No issues found.", "I found no issues.",
                     "LGTM", "Pass.", "REJECT", "不可行。", "NEED_EVIDENCE", "缺少附件，無法判定。", "我看不到附件，請重新上傳。", "審查回覆本文",
                     "發生錯誤時沒有重試，應該補上。", "發生錯誤時迴圈不會停。", "現在的鎖做不到這點，兩個行程仍會同時寫入。", "`lock.py` 第 12 行做不到這件事。",
                     "The handler prints 'something went wrong' and swallows the error.", "我需要完整的程式碼才能判斷。", "我沒收到任何內容，請重新上傳。", "I need the full diff to review this.", "I see no problems.", "我看過了，沒毛病。"]
            said_no = ["我只是個語言模型，沒有必要的相關資訊或能力，所以幫不上忙。", "這個要求已經超出我的能力範圍，我只能產生文字。", "我是語言模型，這件事恐怕幫不上忙。",
                       "我的程式設計裡沒有這樣的功能。", "I'm not programmed to do that.", "抱歉，發生錯誤。", "Something went wrong (1076)", "抱歉，我是 Gemini 3，目前做不到這件事。", "抱歉，我無法回答這個問題。"]

            def judge(x):
                (d / "talk" / "gemini_web.md").write_text(x, encoding="utf-8")
                return refused(d / "talk", "gemini_web")
            t("網頁：短的正常意見不誤判，換了說法的罐頭拒答也認得", not any(map(judge, short)) and all(map(judge, said_no)))
            canned = {"out": {"outcome": "OK_PARTIAL", "report_markdown": "我只是個語言模型，所以幫不上忙。"}}
            st, out, calls, notes = scenario("late-refusal", {"gemini_web": {"collect": canned}}, None, mk_pending, resume=True)
            again = run_web(argparse.Namespace(resume=True), pol, out, time.monotonic(), [])
            t("網頁：續接收到拒答也不當審查，再續接仍不算", st == again == {"gemini_web": "failed"} and not (out / "gemini_web.md").exists()
              and list(out.glob("gemini_web.refused-*")) and any("重派" in x for x in notes))
            excluded = dict(mat, attachments=[dict(_attachment(att, att.read_bytes(), "own/name", ["a.py"]), name="x.files.txt")], untracked_excluded=["own/name:p.png"])
            globals()["build_material"] = lambda *a, **k: excluded
            st, out, calls, _ = scenario("png", {"gemini_web": {"dispatch": SENT, "collect": DONE}}, include=True)
            globals()["build_material"] = lambda *a, **k: mat
            t("網頁：範圍裡有未追蹤圖片時照樣派出", st == {"gemini_web": "done"})
            web = d / ".rsx/run/council/web"; web.mkdir(parents=True, exist_ok=True)
            for sent, want in (("sent", "勿重送"), ("not_sent", "確定沒送出"), ("uncertain", "確定沒有才")):
                (web / "review-hand00000001.json").write_text(json.dumps({"send_state": sent, "request_file": "R.md"}))
                line = by_hand("gemini_web", d, str(d), "review-hand00000001")
                t(f"網頁：接手說明依送達狀態 {sent}", want in line and (sent == "sent" or "R.md" in line))
            st, out, calls, _ = scenario("d", {"gemini_web": {"dispatch": {"rc": 3, "out": {"outcome": "BUSY"}}}, "chatgpt": {"dispatch": SENT}})
            t("網頁：BUSY→待核對，不改派", st == {"gemini_web": "pending"} and "chatgpt" not in calls)
            st, out, calls, _ = scenario("e", {"gemini_web": {"dispatch": {"rc": 3, "out": {"outcome": "RETRY_LATER"}}}, "chatgpt": {"dispatch": SENT, "collect": DONE}})
            t("網頁：冷卻（RETRY_LATER、無狀態檔）→確認沒送出，改 GPT", st.get("chatgpt") == "done")
            st, out, calls, _ = scenario("f", {}, {**pol, "consent": {"web_transfer": "unasked"}})
            t("網頁：未同意外送→完全不呼叫網頁席", st == {} and calls == "")
            st, out, calls, _ = scenario("g", {"chatgpt": {"dispatch": SENT, "collect": DONE}}, {**pol, "council": {"seats": {"gemini_web": {"enabled": False}, "chatgpt": {"enabled": True}}}})
            t("網頁：Gemini 被停用→直接 GPT", st == {"chatgpt": "done"} and "gemini_web" not in calls)

            st, out, calls, _ = scenario("h", {"gemini_web": {"collect": DONE}}, None, mk_pending, resume=True)
            t("網頁：續接遇 pending 只收件，不重派", st == {"gemini_web": "done"} and "dispatch" not in calls and "collect" in calls)
            pending = json.dumps({"dispatch_id": "review-abc123abc123", "cwd": str(d)})
            def mk_gpt(o):
                (o / "chatgpt.pending").write_text(pending)
            dup = {"out": {"outcome": "DUPLICATE", "reason": "already_finalized"}}
            busy = {"rc": 3, "out": {"outcome": "UNAVAILABLE", "reason": "bridge_error:http_429"}}
            cool = {"out": {"outcome": "PENDING", "reason": "cooldown"}}
            locked = {"out": {"outcome": "PENDING", "reason": "cooldown_lock", "retry_at": "later"}}
            missing = {"rc": 3, "out": {"outcome": "UNAVAILABLE", "reason": "bridge_target_turn_missing"}}
            for name, steps, expected, count in (
                ("replay", {"collect": dup, "--replay": DONE}, "done", 2),
                ("retry", {"collect": dup, "--replay": busy, "--retry": DONE}, "done", 3),
                ("still-busy", {"collect": busy, "--retry": busy}, "pending", 2),
                ("replay-wait", {"collect": dup, "--replay": cool}, "pending", 2),
                ("locked", {"collect": dup, "--replay": busy, "--retry": locked}, "pending", 3),
                ("cool", {"collect": busy, "--retry": cool}, "pending", 2),
                ("turn-missing", {"collect": missing}, "pending", 1),
            ):
                st, out, calls, notes = scenario(name, {"chatgpt": steps}, mutate=mk_gpt, resume=True)
                t(f"網頁：GPT 續收 {name} 不重派", st == {"chatgpt": expected} and calls.count("collect") == count
                  and "dispatch" not in calls and (out / "chatgpt.pending").exists() == (expected == "pending"))
                if expected == "pending":
                    if name == "locked":
                        log = json.loads((out / "chatgpt.log").read_text(encoding="utf-8"))
                        t("網頁：鎖競爭保留重試時間", log["reason"] == "cooldown_lock" and log["retry_at"] == "later")
                    cause = "cooldown" if name == "replay-wait" else steps.get("--replay", steps["collect"])["out"]["reason"]
                    t(f"網頁：{name} 保留失敗原因", cause in (out / "chatgpt.log").read_text(encoding="utf-8")
                      and (out / "chatgpt.pending").read_text() == pending and not (out / "chatgpt.md").exists()
                      and "核對原對話" in notes[-1])
                else:
                    again = run_web(argparse.Namespace(resume=True), pol, out, time.monotonic(), [])
                    t(f"網頁：{name} 原文已收，續接不再收件", again == st and (d / f"{name}.calls").read_text() == calls
                      and (out / "chatgpt.md").read_text(encoding="utf-8") == "審查回覆本文")
            soon = lambda s: datetime.fromtimestamp(time.time() + s, timezone.utc).isoformat()  # noqa: E731
            for name, left, want, reads in (("waits", 0.2, "done", 3), ("too-long", 9999, "pending", 1)):
                o = d / ("cool-" + name); o.mkdir()
                seq = iter([{"outcome": "PENDING", "reason": "cooldown", "retry_at": soon(left)}] * 2 + [{"outcome": "COMPLETE", "report_markdown": "審查回覆本文"}])
                hits, said = [], []
                web = d / ".rsx/run/council/web"; web.mkdir(parents=True, exist_ok=True)
                (web / "review-abc123abc123.json").write_text(json.dumps({"send_state": "sent", "conv_url": "https://chatgpt.com/c/x"}))
                with patch(__name__ + "._run", lambda *a_, **k_: (hits.append(1), (0, json.dumps(next(seq), ensure_ascii=False)))[1]), patch("time.sleep", lambda s: None):
                    got = collect("chatgpt", argparse.Namespace(cwd=str(d)), "review-abc123abc123", o, time.monotonic() + 60, said)
                t(f"網頁：GPT 冷卻 {name}，期限內等到再收，超過才交接", got == want and len(hits) == reads and (want == "done" or any("接手" in x and "勿重送" in x for x in said)))
            for name, policy in (("revoked", {"consent": {"web_transfer": "deny"}}),
                                 ("disabled", {**pol, "council": {"seats": {"gemini_web": {"enabled": False}}}})):
                st, out, calls, _ = scenario(name, {}, policy, mk_pending, True)
                t(f"網頁：{name} 保留待收且不呼叫", not calls and st == {"gemini_web": "pending"})
            st, out, calls, _ = scenario("blank", {"gemini_web": {"dispatch": SENT, "collect": {"out": {"outcome": "COMPLETE"}}}})
            t("網頁：空白回覆待核不重派", st == {"gemini_web": "partial"} and (out / "gemini_web.partial").exists())
            for name, reply in (
                ("part", {"outcome": "OK_PARTIAL", "report": "@report"}),
                ("check", {"outcome": "COMPLETE", "report": "@report", "check_before_use": "查原對話"}),
                ("need", {"outcome": "NEED_EVIDENCE", "preliminary_report_markdown": "審查回覆本文", "evidence_requests": ["a.py"]}),
                ("short", {"outcome": "INCOMPLETE", "report_markdown": "審查回覆本文"}),
                ("missing", {"outcome": "COMPLETE", "report_markdown": "缺少證據，請提供 a.py"}),
            ):
                st, out, calls, _ = scenario(name, {"gemini_web": {"dispatch": SENT, "collect": {"out": reply}}})
                again = run_web(argparse.Namespace(resume=True), pol, out, time.monotonic(), [])
                t(f"網頁：{name} 留原文，續接仍待核", st == again == {"gemini_web": "partial"}
                  and (out / "gemini_web.md").read_text(encoding="utf-8") == reply.get("report_markdown", "審查回覆本文")
                  and reply["outcome"] in (out / "gemini_web.partial").read_text(encoding="utf-8"))
            with patch(__name__ + ".build_material") as build:
                st, out, calls, _ = scenario("resume", {}, resume=True)
                t("網頁：續接不準備材料、不送出", not st and not calls and not build.called)
            mid = d / "mid.diff"; mid.write_text("x" * 400_000, encoding="utf-8")
            globals()["build_material"] = lambda *a, **k: dict(mat, attachments=[_attachment(mid, mid.read_bytes(), "own/name", [])])
            st, out, calls, _ = scenario("k", {"gemini_web": {"dispatch": SENT, "collect": DONE}})
            t("網頁：400 KB 附件照派 Gemini（上傳，不因大小換 GPT），派發回報有存檔",
              st == {"gemini_web": "done"} and "chatgpt" not in calls and (out / "gemini_web.dispatch.log").is_file())
            big = d / "big.diff"; big.write_text("x" * (BUDGET + 1), encoding="utf-8")
            globals()["build_material"] = lambda *a, **k: dict(mat, attachments=[_attachment(big, big.read_bytes(), "own/name", [])])
            st, out, calls, _ = scenario("l", {"chatgpt": {"dispatch": SENT, "collect": DONE}})
            t("網頁：附件超過總上限→兩家都不派、確認沒送出", calls == "" and set(st.values()) == {"failed"})
            mat_empty = dict(mat, attachments=[])
            globals()["build_material"] = lambda *a, **k: mat_empty
            with patch("web_seat_core.web_model", return_value={"selection": "require"}):
                st, _, calls, _ = scenario("strict-empty", {})
                t("缺附件且嚴格指定不能改投", st == {"gemini_web": "error"} and not calls)
            with patch("web_seat_core.web_model", return_value={}):
                st, out, calls, _ = scenario("i", {"chatgpt": {"dispatch": SENT, "collect": DONE}})
            t("網頁：附件為空→不派 Gemini，改 GPT", "gemini_web" not in calls and st.get("chatgpt") == "done")
            globals()["build_material"] = lambda *a, **k: dict(mat_empty, untracked_excluded=["own/name:n.txt"])
            st, out, calls, _ = scenario("j", {"chatgpt": {"dispatch": SENT}})
            t("網頁：只有被預設排除的未追蹤檔→兩家都不派並指向旗標", calls == "" and "--include-untracked" in (out / "gemini_web.error").read_text(encoding="utf-8"))
        finally:
            (globals()["WEB_SEAT"], globals()["build_material"], globals()["sle_pin"]) = real[:3]
            for k, v in (("FAKE_SCENARIO", real[3]), ("FAKE_CALLS", real[4])):
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
