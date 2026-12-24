"""seats.py 的網頁席部分：備材料、問網頁、收回覆。手冊：skills/about/references/seats.md。

網頁席只有兩種資訊通道：ChatGPT 讀 GitHub 上的固定 SHA 加附件；Gemini 只看得到上傳的附件。
所以材料＝每個讀取範圍倉庫「已推送的最近祖先 SHA」＋讀取範圍內從該 SHA 到工作樹的差異（附件）。
不推送任何東西到 GitHub；讀取範圍外的內容不外送。
問網頁整件事交給 web-consult 技能的 ask，先問誰、換誰、怎麼認出拒答只寫在那裡。這裡只備材料、出題、收答案。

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
from datetime import datetime
from pathlib import Path

from council_shared import WEB_SEATS  # 順序即優先序：Gemini 網頁先，GPT 網頁後

SITE = {"gemini_web": "gemini", "chatgpt": "chatgpt"}  # web-consult 的站別名
LABEL = {"gemini_web": "Gemini 網頁", "chatgpt": "GPT 網頁"}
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
CLOSING = "照你自己的判斷就好。看完跟我說你實際讀了哪些、發現什麼問題（附檔名和行號），還有哪裡你沒把握或沒讀到。"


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
    turn = lambda n: next((i for i, r in enumerate(rel) if n == r or n.startswith(r.rstrip("/") + "/")), len(rel))  # noqa: E731  裝不下時，先列的 --read 先收
    for n in sorted(rows, key=lambda n: (n not in first and n not in named, turn(n), not n.lower().endswith(WHOLE_FIRST), rows[n][1], n)):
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


# ---------- 判讀回覆 ----------

# 只攔明確的缺件與截斷訊號，內容能否回答仍由主持者判斷。
_TEXT_GAP = re.compile(r"\b(?:NEED_EVIDENCE|INCOMPLETE|missing evidence|missing attachments?|reply truncated)\b"
                       r"|(?:缺少?|未收到|未提供|未附上|看不到|讀不到|無法讀取|無法存取)(?:必要的?)?(?:證據|附件|材料|檔案)"
                       r"|(?:證據|材料|附件)(?:不足|缺失)|(?:回覆|文字|內容)(?:不完整|不全|被截斷|遭截斷)", re.I)


# ---------- 送出與讀回：全部交給 web-consult 的 ask ----------
#
# 先問誰、用哪個模式、沒拿到換誰、怎麼認出拒答、還沒寫完怎麼續收，都在 web-consult 的 gpt_consult.py，只有那一份。
# 這裡只出題、給附件、告訴它現在准問哪幾家，再把答案收進回程目錄。要改行為去改那裡，不要在這裡另寫。

def consult_cli() -> Path | None:
    """web-consult 的命令列程式。"""
    env = os.environ.get("SLE_WEB_CONSULT", "").strip()
    spots = [Path(env)] if env else [Path.home() / root / "web-consult/scripts/gpt_consult.py"
                                     for root in (".claude/skills", ".agents/skills", ".codex/skills", ".gemini/config/skills")]
    return next((p for p in spots if p.is_file()), None)


def consult(a, out: Path, *args: str, timeout: float) -> dict:
    """呼叫一次，回它印的那行 JSON。每次的結果都留在 web.log，事後查得到。"""
    cli = consult_cli()
    if cli is None:
        return {"status": "error", "usage_error": True, "error": "找不到 web-consult 技能"}
    try:
        p = subprocess.run([sys.executable, str(cli), *args], cwd=a.cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        lines = [x for x in p.stdout.splitlines() if x.startswith("{")]
        # 參數不合（技能太舊）會在開網頁前就結束，沒有 JSON
        res = json.loads(lines[-1]) if lines else {"status": "error", "error": p.stderr[-300:].strip(), **({"usage_error": True} if p.returncode == 2 else {})}
    except (subprocess.TimeoutExpired, OSError, ValueError) as e:
        res = {"status": "error", "error": f"{type(e).__name__}"}
    brief = {k: v for k, v in res.items() if k not in ("reply_text", "prompt_block", "human_turns", "takeover")}
    with (out / "web.log").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "do": args[0], "topic": args[args.index("--topic") + 1] if "--topic" in args else None, **brief}, ensure_ascii=False) + "\n")
    return res


def question(a, seat: str, m: dict) -> str:
    """口吻照使用者平常說話。工單式題目（派發編號、「依 context-file」）會被 Gemini 當成機器人而回罐頭拒答（2026-12-18 統計）。"""
    if getattr(a, "web_check", None):
        return CHECK_PROMPT
    main, *more = m["repos"]
    head = f"嗨，幫我看一下我們在 {main['repo']} 這次的改動（版本 {main['sha'][:7]}）。"
    text = a.prompt_text
    if a.kind == "drift":
        text = "網頁席只核對可取得的材料。本機漂移清單未隨附，請標 incomplete-verification 並列未查範圍。\n" + text
    text = redact(text.encode("utf-8")).decode("utf-8")
    if m.get("redacted") or "已遮>" in text:
        text = "附件裡 <帳號已遮>、<使用者資料夾> 這類字是我遮掉的私人資訊，不是原文寫錯。\n" + text
    if seat == "gemini_web":
        text = GEMINI_NOTE + "\n" + text
    else:
        head += f"GitHub 上要看的是 {main['sha']} 這個版本" + "".join(f"，還有 {r['repo']} 的 {r['sha']}" for r in more) + "。"
    files = [f"（附件 {item['name']} 我上傳了，麻煩打開完整讀過。）" for item in m["attachments"]]
    return "\n\n".join([head, ASK[a.kind], text, *files, CLOSING])


def web_order(pol: dict) -> tuple[list[str], str]:
    if (pol.get("consent") or {}).get("web_transfer") != "allow":
        return [], "未同意網頁外送（consent.web_transfer 不是 allow）"
    cfg = (pol.get("council") or {}).get("seats") or {}
    seats = [s for s in WEB_SEATS if (cfg.get(s) or {}).get("enabled") is not False]
    return seats, ("" if seats else "網頁席都被政策停用")


def picked(a, seats: list[str]) -> list[str]:
    """這次指令只要其中幾家時（收發驗收、--only），就只留那幾家。"""
    only = [getattr(a, "web_check", None)] if getattr(a, "web_check", None) else getattr(a, "web_only", None)
    return [s for s in seats if s in only] if only else seats


def allowed(a) -> list[str]:
    """現在准問哪幾家。派席途中使用者可能撤回同意或停用某一席，所以每次送出前都重查。"""
    import sle_policy
    try:
        return picked(a, web_order(sle_policy.resolve(a.cwd)["policy"])[0])
    except sle_policy.PolicyError:
        return []


def altered(m: dict) -> bool:
    """附件在派席後被改過或不見了。"""
    try:
        return any(hashlib.sha256(Path(x["path"]).read_bytes()).hexdigest() != x["sha256"] for x in m["attachments"])
    except OSError:
        return True


def check_reply(out: Path, seat: str, status: dict) -> bool:
    """只驗單席收發：回覆就是附件裡的隨機碼。不代表審查通過。"""
    try:
        code = (out / "receipt.txt").read_text(encoding="ascii")
        return status.get(seat) in ("done", "partial") and bool(re.fullmatch(r"SLE-[0-9a-f]{32}", code)) and code in (out / f"{seat}.md").read_text(encoding="utf-8")
    except (OSError, ValueError):
        return False


def _mark(out: Path, seat: str, ext: str, why: str) -> None:
    for old in {"pending", "failed", "error"} - {ext}:
        (out / f"{seat}.{old}").unlink(missing_ok=True)
    (out / f"{seat}.{ext}").write_text(why, encoding="utf-8")


def _keep(out: Path, seat: str, text: str, notes: list[str], check: str = "") -> str:
    """收下回覆。要先核對的（check、看起來缺件、空白）另記 .partial，仍留原文。"""
    gap = _TEXT_GAP.search(text)
    why = check or (f"回覆提到「{gap.group()}」" if gap else "空白回覆" if not text.strip() else "")
    if why:  # 先標再放正文：中斷在中間，續接只會重讀，不會把要核對的當成完成
        (out / f"{seat}.partial").write_text(json.dumps({"check": why}, ensure_ascii=False), encoding="utf-8")
    tmp = out / f"{seat}.md.tmp"
    tmp.write_bytes(text.encode("utf-8"))
    os.replace(tmp, out / f"{seat}.md")
    for ext in ("pending", "failed", "error"):
        (out / f"{seat}.{ext}").unlink(missing_ok=True)
    if not why:
        return "done"
    notes.append(f"{LABEL[seat]}：{why}，採用前先核對")
    return "partial"


# ---------- 派發 ----------

def run_web(a, pol: dict, out: Path, end: float, notes: list[str], now=time.monotonic) -> dict:
    """出題、一直叫 ask 到有答案或到期限、收答案。續接用同一個主題再叫，ask 會接著上次的進度，不會重送。"""
    for s in WEB_SEATS:
        md, half = out / f"{s}.md", (out / f"{s}.partial").is_file()
        if md.is_file() and (half or md.stat().st_size):
            for x in WEB_SEATS:  # 收下後、清掉別家的待收前中斷過
                (out / f"{x}.pending").unlink(missing_ok=True)
            return {s: "partial" if half else "done"}
    seats, why = web_order(pol)
    if seats:
        seats = picked(a, seats)
        why = "" if seats else "指定的網頁席未啟用"
    if not seats:
        notes.append(f"網頁席：不派（{why}）")
    check, state = getattr(a, "web_check", None), out / "web-state.json"
    waiting = {s: "pending" for s in WEB_SEATS if (out / f"{s}.pending").is_file()}
    old = {s: ext for s in WEB_SEATS for ext in ("failed", "error") if (out / f"{s}.{ext}").is_file()}
    if state.is_file() or waiting:
        try:
            at = json.loads(state.read_text(encoding="utf-8"))
            topic, m = at["topic"], json.loads((out / "web-material.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError, TypeError):
            notes.append("網頁席：這是舊版派出的，或進度檔壞了。照 web.log 的對話網址用 ego-browser 核對，不要重送。要重問就換新的 --out")
            return {**old, **waiting}
    else:
        if getattr(a, "resume", False) or not seats:
            return old
        m, bad = _material(a, out, seats, check, notes)
        if bad:
            return bad
        if not m["attachments"]:  # Gemini 看不到 GitHub，沒附件就沒東西可看
            notes.append("Gemini 網頁：沒有可附材料，不派")
            if "chatgpt" not in seats:
                _mark(out, seats[0], "error", "沒有可附材料，Gemini 看不到東西，也沒有別家可問")
                return {seats[0]: "error"}
        for s in WEB_SEATS:
            (out / f"{s}.context.md").write_text(question(a, s, m), encoding="utf-8")
        topic = f"sle-{out.name}-{secrets.token_hex(4)}"  # 帶隨機碼：別的專案可能用同名的回程目錄
        tmp = out / "web-state.json.tmp"
        tmp.write_text(json.dumps({"topic": topic}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, state)
        for s in seats[:1]:
            _mark(out, s, "pending", "進度由 web-consult 記，主題在 web-state.json")
        waiting = {s: "pending" for s in seats[:1]}
    if altered(m):
        notes.append("網頁席：附件在派席後被改過或不見了，不再送出，只收已送出的。要重問就換新的 --out")
    res, tries, lost, seen = {}, [], 0, None
    while now() < end:
        ok = [] if altered(m) else allowed(a)  # 空的＝不再送新的，只收已送出的
        res = consult(a, out, "ask", "--topic", topic, "--message", str(out / "gemini_web.context.md"), "--chatgpt-message", str(out / "chatgpt.context.md"),
                      "--wait-min", f"{max(0.0, min(8.0, (end - now()) / 60)):.2f}", "--sites", *(SITE[s] for s in ok), "--skip", *([] if m["attachments"] else ["gemini"]),
                      "--current", *(SITE[s] for s in getattr(a, "web_current", None) or []), "--attach", *(x["path"] for x in m["attachments"]), timeout=720)
        tries = res.get("tries", tries)
        lost = lost + 1 if res.get("status") == "error" else 0
        if res.get("status") != "pending" and (not lost or res.get("usage_error") or lost == 3):  # 沒有結果的呼叫（逾時、被砍）：再叫會接著讀，不會重送
            break
        if tries and all(t.get("state") in ("dead", "login") for t in tries) and end - now() < 120:  # 再叫就是送新的一則，剩不到兩分鐘來不及
            break
        here = [(t["who"], t.get("state")) for t in tries]
        if here == seen:
            time.sleep(20)
        seen = here
    if old and not waiting and not tries and res.get("status") in (None, "error"):  # 早就有結論，這次沒時間叫或工具壞了：照舊
        if res:
            notes.append(f"網頁席：web-consult 出錯（{res.get('error')}），結果跟上次一樣")
        return old
    maybe = bool(tries) if "tries" in res else bool(tries) or bool(waiting) and getattr(a, "resume", False) or lost > 1
    return _collect(a, out, m, res, tries, maybe, next(iter(waiting or old), seats[0] if seats else WEB_SEATS[0]), old, notes, check)


def _collect(a, out: Path, m: dict, res: dict, tries: list[dict], maybe: bool, home: str, old: dict, notes: list[str], check: str | None) -> dict:
    """把 ask 的結果寫成各席的狀態檔與提示。maybe：可能送出過。home：說不出是哪一家時記在誰名下。"""
    st, seat_of = res.get("status"), {v: k for k, v in SITE.items()}
    by: dict[str, set] = {}
    for t in tries:
        by.setdefault(seat_of[t["provider"]], set()).add(t.get("state"))
        home = seat_of[t["provider"]]
        if t.get("state") != "ok" and st != "ok":  # 有答案時 warning 已經說了誰回的、前面為什麼沒成
            notes.append(f"網頁席：{t['who']}{t.get('why', '')}")
        if t.get("quota"):
            notes.append(f"網頁席：{t['who']}帳號額度用完，這則{'沒看到用哪個模式' if t.get('seen') in (None, 'unknown') else '是「' + t['seen'] + '」模式回的'}（{t['quota']}）")
        if t.get("draft_saved"):
            notes.append(f"網頁席：輸入框原本有草稿，已另存 {t['draft_saved']}（保留 7 天）")
    # 要登入、還沒送出的：還要繼續問就算待收，已經有結論就算沒有審查
    over = {"dead", "ok"} | ({"login"} if st in ("ok", "failed") else set())
    status = {s: "pending" if states - over else "failed" for s, states in by.items()}
    if st == "ok":
        won = seat_of[res["provider"]]
        if res.get("warning"):
            notes.append(f"網頁席：{res['warning']}")
        status = {s: v for s, v in status.items() if v == "failed" and s != won}  # 還在寫的那家不再等，也不算沒有審查
        for s in WEB_SEATS:  # 檔案跟這次的結果一致，不留舊標記
            for ext in ("pending", "failed", "error"):
                (out / f"{s}.{ext}").unlink(missing_ok=True)
        for s in status:
            _mark(out, s, "failed", "沒有審查，每一次的結果在 web.log")
        return {**status, won: _keep(out, won, res.get("reply_text") or "", notes, "有人在同一個對話插話" if res.get("human_turns") else "")}
    if st == "failed":
        if not tries:
            status = {home: "failed"}
            notes.append(f"網頁席：沒有送出（{res.get('error') or st}）")
    elif st == "error" and not maybe:  # 一次都沒送出：找不到技能、設定檔寫錯
        status = {home: "error"}
        notes.append(f"網頁席：沒有送出（{res.get('error')}）")
    else:
        if "pending" not in status.values():
            status[home] = "pending"
        notes.append("網頁席：" + (f"web-consult 出錯（{res.get('error')}），題目可能已經送出。修不好就照 web.log 的對話網址核對，要重問就換新的 --out。修好後" if st == "error" else
                                 "還沒讀到回覆，不等於沒有。請使用者在 ego-browser 登入或完成真人驗證，再" if st == "handoff" else
                                 "還沒讀到回覆，不等於沒有。" if any(states - over for states in by.values()) else "期限到了還沒問完。")
                     + "用同一個 --out 再跑一次，會接著上次的進度，不會重送")
    for s, v in status.items():
        _mark(out, s, v, "進度由 web-consult 記，主題在 web-state.json" if v == "pending" else str(res.get("error") or "沒有審查，每一次的結果在 web.log"))
    for s in WEB_SEATS:
        if s not in status:
            for ext in ("pending", "failed", "error"):
                (out / f"{s}.{ext}").unlink(missing_ok=True)
    hand = res.get("takeover") or {}
    urls = list(hand.get("conv_urls") or [])
    look = f"先看這些對話有沒有寫完的回覆：{'、'.join(urls)}。" if urls else ""
    # 印之前再查一次現在准送哪幾家：同意可能剛被撤回
    ways = [s for s in ([] if altered(m) else allowed(a)) if SITE[s] in hand.get("may_send_to", ())] if st == "failed" and not check else []
    if ways:
        notes.append(f"網頁席接手：{look}{'都沒有就' if urls else ''}照 web-consult「程式卡住時」手動送一次，附件在 {out / 'web-material'}。"
                     + "。".join(f"{LABEL[s]}貼 {out / (s + '.context.md')}，全文存成 {out / (s + '.md')}" for s in ways) + "。首行寫「人工從瀏覽器抄回」、對話網址和模型。")
    elif urls and not check:
        notes.append(f"網頁席接手：{look}不要另外送出")
    return status


def _material(a, out: Path, seats: list[str], check: str | None, notes: list[str]) -> tuple[dict, dict | None]:
    """備妥附件與清單。回 (材料, None)，或 (材料, 不派的狀態)。"""
    if check:  # 收發驗收不碰工作樹：隨機碼只放附件，題目裡沒有
        receipt, data = out / "receipt.txt", ("SLE-" + secrets.token_hex(16)).encode("ascii")
        receipt.write_bytes(data)
        m = {"repos": [], "attachments": [_attachment(receipt, data, "", [])], "missing": [], "denied": [], "untracked_excluded": [], "error": ""}
    else:
        m = build_material(a.read, out, a.include_untracked, a.prompt_text)
    if a.kind == "drift":
        notes.append("網頁席未附本機漂移清單，僅作部分核對，請由可讀清單的本機席補查。")
        m["local_inventory_included"] = False
    no_diff = not any(item["name"].endswith(".diff.txt") for item in m["attachments"])
    if not check and not m["error"] and no_diff and m["untracked_excluded"] and (not m["attachments"] or not a.include_untracked):
        m["error"] = "無可附內容，請核對排除清單和 --include-untracked 設定"
    size = sum(item["bytes"] for item in m["attachments"])
    if not m["error"] and size > BUDGET:
        m["error"] = f"附件 {size // 1000} KB 超過上限 {BUDGET // 1000} KB，請縮小 --read"
    (out / "web-material.json").write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
    if m["error"]:
        _mark(out, seats[0], "error", m["error"])
        notes.append(f"網頁席：不派（{m['error']}，見 web-material.json）")
        return m, {seats[0]: "error"}
    notes.append(f"網頁材料：附件 {len(m['attachments'])}，沒附上的原檔 {len(m.get('omitted', []))}，排除 {len(m['denied']) + len(m['untracked_excluded'])}，"
                 f"缺件 {len(m['missing'])}，詳見 web-material.json")
    return m, None


def quota_web() -> dict:
    """網頁額度要送出後才知道，這裡只說有沒有啟用，不開網頁。"""
    import sle_policy
    try:
        on, why = web_order(sle_policy.resolve(os.getcwd())["policy"])
    except sle_policy.PolicyError as e:
        on, why = [], f"政策讀不到：{e}"
    if consult_cli() is None:
        on, why = [], "找不到 web-consult 技能"
    note = {"chatgpt": "照派。高階額度用完會自動改用即時模式，上面 codex 是 0% 也能用"}  # 規則正本在 web-consult 的「開新的一題」
    return {s: note.get(s, "已啟用（額度要送出後才知道）") if s in on else f"不會派（{why or '政策停用'}）" for s in WEB_SEATS}


# ---------- 自檢 ----------

def self_check_cases(t) -> None:
    import argparse
    import tempfile
    from unittest.mock import patch
    t("拒絕清單命中敏感檔名", all(denied(x) for x in (".env", "a/.env.local", "x/secret.json", "k.pem", "a/settings.local.json", "f.bak-2", "my_token.txt"))
      and not denied("seats.py") and not denied("a/design.md"))
    t("拒絕清單：.npmrc、id_rsa、*.key、secrets/ 目錄", all(denied(x) for x in (".npmrc", "a/id_rsa", "x.key", "secrets/prod.yaml", "a/.ssh/config")))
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
                    "/home/someone/x", "/c/Users/someone/x", "C:\\\\Users\\\\someone\\\\x", *([f"C--Users-{ME}-p", f"C%3A%5CUsers%5C{ME}%5Cx"] if PRIVATE[0][1] == "<帳號已遮>" else [])]  # ubuntu 這類通用帳號名不遮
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

    # 派發流程：假的 web-consult 逐情境驗出題、收件、狀態檔。先問誰、換誰、怎麼認出拒答的測試在技能庫 tests/test_web_consult_ask.py
    t("問網頁的規則只有 web-consult 那一份，這裡沒有另寫", _one_copy())
    for name, ok in _consult_cases():
        t("web-consult 呼叫：" + name, ok)

    REPLY, URL = "審查回覆本文，第 3 行有問題。", "https://gemini.google.com/app/aaaaaaaa"
    TAKE = {"takeover": {"conv_urls": [URL], "next": "用同一行 ask 再跑", "may_send_to": ["gemini", "chatgpt"]}}

    def tried(state, who="Gemini（Neon 中）", site="gemini", why="只回拒答", **more):
        return {"who": who, "provider": site, "state": state, "why": why, "conv_url": URL, **more}
    OK = {"status": "ok", "provider": "gemini", "reply_text": REPLY, "human_turns": [], "tries": [tried("ok", why="有回覆")]}
    SWITCHED = {**OK, "warning": "這則是 Gemini（Hydrogen 高）回的。Gemini（Neon 中）只回拒答", "tries": [tried("dead"), tried("ok", "Gemini（Hydrogen 高）", why="有回覆")]}
    GPT = {**OK, "provider": "chatgpt", "tries": [tried("dead"), tried("ok", "ChatGPT（網頁目前的模式）", "chatgpt", "有回覆")]}
    WAIT = {"status": "pending", "tries": [tried("asking", why="還在寫")], **TAKE}
    NONE = {"status": "failed", "tries": [tried("dead"), tried("dead", "ChatGPT（網頁目前的模式）", "chatgpt")], **TAKE}
    LOST = {"status": "error", "error": "TimeoutExpired"}
    USAGE = {"status": "error", "usage_error": True, "error": "找不到 web-consult 技能"}
    both = {"consent": {"web_transfer": "allow"}, "council": {"seats": {"gemini_web": {"enabled": True}, "chatgpt": {"enabled": True}}}}
    off = {**both, "council": {"seats": {"gemini_web": {"enabled": False}}}}
    deny = {**both, "consent": {"web_transfer": "deny"}}
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        att = d / "m.diff.txt"
        att.write_bytes(b"diff")
        mat = {"repos": [{"repo": "own/name", "root": str(d), "sha": "b" * 40}], "attachments": [_attachment(att, b"diff", "own/name", ["a.py"])],
               "missing": [], "denied": [], "untracked_excluded": [], "omitted": [], "error": ""}

        def go(name, script, policy=both, resume=False, kind="review", check=None, material=mat, minutes=60, include=False, setup=None, later=None, out=None, only=None, current=None):
            """script：ask 依序回的結果。回 (狀態, 目錄, 每次呼叫的參數, 提示)。"""
            out = out or d / name
            out.mkdir(exist_ok=True)
            if setup:
                setup(out)
            calls, notes, clock, todo = [], [], [0.0], list(script)

            def fake(a_, out_, *args, timeout):
                calls.append(args)
                clock[0] += 60
                return todo.pop(0)
            a = argparse.Namespace(kind=kind, cwd=str(d), read=[str(d)], include_untracked=include, prompt_text="審查 x", resume=resume, web_check=check, web_only=only, web_current=current)
            pols = iter(later or [])
            with patch.dict(globals(), consult=fake, build_material=lambda *x, **k: json.loads(json.dumps(material))), \
                 patch("sle_policy.resolve", lambda cwd: {"policy": next(pols, policy)}), patch("time.sleep", lambda s: clock.__setitem__(0, clock[0] + s)):
                st = run_web(a, policy, out, minutes * 60, notes, now=lambda: clock[0])
            assert not todo, (name, "還有沒用到的結果", todo)
            return st, out, calls, notes

        def arg(call, flag):
            """某個旗標後面的值，到下一個旗標為止。"""
            rest = call[call.index(flag) + 1:]
            return list(rest[:next((i for i, x in enumerate(rest) if x.startswith("--")), len(rest))])
        files = lambda o, ext: sorted(p.stem for p in o.glob(f"*.{ext}"))  # noqa: E731

        st, out, calls, _ = go("a", [OK])
        t("一次就成：只叫一次 ask，留原文", st == {"gemini_web": "done"} and calls[0][0] == "ask" and len(calls) == 1 and (out / "gemini_web.md").read_text(encoding="utf-8") == REPLY and not files(out, "pending"))
        t("兩家各用自己的題目，附件、站別照給，不指定模式", arg(calls[0], "--message") == [str(out / "gemini_web.context.md")] and arg(calls[0], "--chatgpt-message") == [str(out / "chatgpt.context.md")]
          and arg(calls[0], "--sites") == ["gemini", "chatgpt"] and arg(calls[0], "--attach") == [str(att)] and arg(calls[0], "--current") == [])
        ctx, gpt = ((out / f"{s}.context.md").read_text(encoding="utf-8") for s in WEB_SEATS)
        t("題目：Gemini 寫明只看附件，GPT 給固定版本，不帶派發編號", GEMINI_NOTE in ctx and "m.diff.txt" in ctx and "b" * 40 not in ctx and "b" * 40 in gpt and "dispatch" not in ctx + gpt)
        st, out, _, notes = go("b", [WAIT, SWITCHED])
        t("ask 自己換了模式：收下，提示寫明換掉的是誰、為什麼", st == {"gemini_web": "done"} and any("Neon 中" in x and "只回拒答" in x for x in notes))
        st, out, _, _ = go("c", [GPT])
        t("換到 GPT：Gemini 標沒有審查，GPT 收下", st == {"gemini_web": "failed", "chatgpt": "done"} and files(out, "failed") == ["gemini_web"] and (out / "chatgpt.md").is_file())
        st, out, _, _ = go("c2", [{**GPT, "tries": [tried("open", why="還在寫"), GPT["tries"][1]]}])
        t("另一家還在寫就有答案：不等它，也不說它沒有審查", st == {"chatgpt": "done"} and not files(out, "failed") and not files(out, "pending"))
        st, out, calls, _ = go("d", [WAIT] * 5 + [OK])
        t("還在寫：用同一行一直叫到有答案", st == {"gemini_web": "done"} and len({c[c.index("--topic") + 1] for c in calls}) == 1 and len(calls) == 6)
        st, out, calls, notes = go("e", [WAIT, WAIT], minutes=2)
        t("期限到還在寫：留待收，給對話網址", st == {"gemini_web": "pending"} and files(out, "pending") == ["gemini_web"] and any("同一個 --out" in x for x in notes) and any(URL in x for x in notes))
        topic = arg(calls[0], "--topic")
        st, _, calls, _ = go("e", [OK], resume=True, out=out)
        t("續接：同一個主題再叫", st == {"gemini_web": "done"} and arg(calls[0], "--topic") == topic)
        st, _, calls, _ = go("e", [], resume=True, out=out)
        t("已收件再續接：不再呼叫", st == {"gemini_web": "done"} and not calls)
        st, out, _, notes = go("f", [], minutes=0)
        t("期限到了還沒問：留待收", st == {"gemini_web": "pending"} and any("還沒問完" in x for x in notes) and go("f", [OK], resume=True, out=out)[0] == {"gemini_web": "done"})
        st, out, _, notes = go("f2", [{**WAIT, "tries": [tried("dead")]}], minutes=1)
        t("上一個沒成、下一個還沒問就到期限：留待收，說再跑會接著問", st == {"gemini_web": "pending"} and files(out, "pending") == ["gemini_web"] and any("還沒問完" in x for x in notes))
        st, _, _, notes = go("f2", [{**WAIT, "tries": [tried("dead")]}], minutes=1, resume=True, out=out)
        t("續接後又遇到一次也一樣", st == {"gemini_web": "pending"} and go("f2", [GPT], resume=True, out=out)[0] == {"gemini_web": "failed", "chatgpt": "done"})
        st, out, _, notes = go("g", [NONE])
        t("每一家都沒有：標沒有審查，給接手的做法和網址", st == {"gemini_web": "failed", "chatgpt": "failed"} and any("接手" in x and all(w in x for w in (URL, "gemini_web.context.md", "chatgpt.context.md", "web-material")) for x in notes) and not any("同一行 ask" in x for x in notes) and files(out, "failed") == ["chatgpt", "gemini_web"])
        st, _, calls, _ = go("g2", [LOST, LOST, OK])
        t("呼叫逾時或被砍：再叫會接著讀", st == {"gemini_web": "done"} and len(calls) == 3)
        st, out, _, notes = go("g3", [LOST] * 3)
        t("連續三次沒結果就停：可能送過，留待收", st == {"gemini_web": "pending"} and any("修好後" in x for x in notes))
        st, out, calls, _ = go("h", [USAGE])
        t("呼叫方式錯、設定檔寫錯、找不到技能：工具錯", st == {"gemini_web": "error"} and "找不到" in (out / "gemini_web.error").read_text(encoding="utf-8") and len(calls) == 1)
        st, out, _, _ = go("i", [WAIT], minutes=1)
        st, _, _, notes = go("i", [USAGE], resume=True, out=out)
        t("續接時工具才壞：不當成沒送過，修好再收", st == {"gemini_web": "pending"} and any("修好後" in x for x in notes) and go("i", [OK], resume=True, out=out)[0] == {"gemini_web": "done"})
        st, out, _, notes = go("j", [{"status": "handoff", "tries": [tried("login", why="需要登入，沒有送出")], **TAKE}])
        t("要登入：請使用者處理，留待收", st == {"gemini_web": "pending"} and any("使用者" in x and "登入" in x for x in notes))
        st, out, _, notes = go("k", [{**OK, "human_turns": ["x"]}])
        t("對話裡有人插話：標待核", st == {"gemini_web": "partial"} and (out / "gemini_web.md").is_file())
        st, out, _, notes = go("l", [{**GPT, "tries": [tried("ok", "ChatGPT（G 高）", "chatgpt", "有回覆", quota="額度 12/27 恢復", seen="instant", draft_saved="D.txt")]}])
        blind = go("l2", [{**GPT, "tries": [tried("ok", "ChatGPT（G 高）", "chatgpt", "有回覆", quota="額度 12/27 恢復")]}])[3]
        t("GPT 額度用完仍送出時說明是哪個模式回的，沒看到就照實說；草稿說存在哪", any("instant" in x and "12/27" in x for x in notes) and any("D.txt" in x for x in notes) and any("沒看到用哪個模式" in x for x in blind))
        st, out, calls, _ = go("m", [WAIT, {**NONE, "tries": [tried("dead")]}], later=[both, deny])
        t("派席途中撤回同意：改成不准再送，只收已送出的", [arg(c, "--sites") for c in calls] == [["gemini", "chatgpt"], []] and st == {"gemini_web": "failed"})
        st, out, calls, _ = go("m2", [WAIT, GPT], later=[both, off])
        t("派席途中只停用 Gemini：之後只准問 GPT", arg(calls[1], "--sites") == ["chatgpt"])
        st, out, calls, _ = go("m3", [{"status": "failed", "error": "nothing_to_ask", "tries": []}], later=[deny])
        t("還沒送就被撤回：標沒有審查", st == {"gemini_web": "failed"} and not files(out, "pending"))
        t("未同意外送：完全不呼叫", go("p", [], policy=deny)[0] == {} and not go("p2", [], policy=deny)[2])
        t("Gemini 停用、--only、--web-current：照著給 ask", arg(go("r", [GPT], policy=off)[2][0], "--sites") == ["chatgpt"] and arg(go("r2", [GPT], only=["chatgpt"])[2][0], "--sites") == ["chatgpt"]
          and arg(go("r3", [OK], current=["gemini_web"])[2][0], "--current") == ["gemini"])
        t("沒有附件：叫 ask 跳過 Gemini，但它的 require 仍算數", arg(go("s", [GPT], material={**mat, "attachments": []})[2][0], "--skip") == ["gemini"] and arg(go("s1", [OK])[2][0], "--skip") == [])
        told = lambda notes: any("手動送一次" in x for x in notes)  # noqa: E731
        st, out, _, notes = go("h1", [NONE], later=[both, off])
        t("問完才停用 Gemini：接手指示只剩 GPT", told(notes) and not any("gemini_web.context.md" in x for x in notes))
        st, out, _, notes = go("h2", [NONE], later=[both, deny])
        t("問完才撤回同意：只給舊對話，不教人另外送", not told(notes) and any(URL in x and "不要另外送出" in x for x in notes))
        st, out, _, notes = go("h3", [{**NONE, "takeover": {**TAKE["takeover"], "may_send_to": []}}])
        t("ask 說不准再送：照辦", not told(notes) and any("不要另外送出" in x for x in notes))
        st, out, _, _ = go("h4", [], minutes=0)
        att.write_bytes(b"DIFF")
        st, _, calls, notes = go("h4", [{"status": "failed", "error": "nothing_to_ask", "tries": []}], resume=True, out=out)
        t("還沒送、附件就被改過：不准送，也不教人送", arg(calls[0], "--sites") == [] and st == {"gemini_web": "failed"} and any("被改過" in x for x in notes) and not told(notes))
        att.write_bytes(b"diff")
        LOGIN = tried("login", why="需要登入，沒有送出")
        st, out, _, _ = go("h5", [{**GPT, "tries": [LOGIN, GPT["tries"][1]]}])
        t("Gemini 要登入、GPT 有答案：Gemini 標沒有審查", st == {"gemini_web": "failed", "chatgpt": "done"} and files(out, "failed") == ["gemini_web"])
        st, out, _, _ = go("h6", [{**LOST, "tries": [tried("dead"), tried("asking", "ChatGPT（網頁目前的模式）", "chatgpt")]}] * 3)
        t("出錯時已知沒有審查的那家不會變回待收", st == {"gemini_web": "failed", "chatgpt": "pending"})
        st, out, _, _ = go("h7", [{**USAGE, "error": "設定檔看不懂", "tries": []}])
        st, _, _, _ = go("h7", [{**USAGE, "error": "設定檔看不懂", "tries": []}], resume=True, out=out)
        t("設定檔寫錯、續接仍錯：還是工具錯，不會從結果消失", st == {"gemini_web": "error"} and files(out, "error") == ["gemini_web"])
        st, out, _, _ = go("h8", [NONE])
        t("都沒有審查後又沒時間續接：照舊回報", go("h8", [], resume=True, out=out, minutes=0)[0] == {"gemini_web": "failed", "chatgpt": "failed"})
        st, _, _, _ = go("h8", [OK], resume=True, out=out)
        t("後來問到了：舊標記要清掉，檔案跟回報一致", st == {"gemini_web": "done"} and not files(out, "failed"))
        st, out, _, _ = go("h10", [NONE])
        before = (out / "gemini_web.failed").read_text(encoding="utf-8")
        for bad in ([LOST] * 3, [USAGE]):
            st, _, _, _ = go("h10", bad, resume=True, out=out)
            t("已知沒有審查，續接時工具壞了：不會變回待收，原因也不蓋掉", st == {"gemini_web": "failed", "chatgpt": "failed"} and (out / "gemini_web.failed").read_text(encoding="utf-8") == before and not files(out, "pending"))
        st, _, _, notes = go("h11", [{**SWITCHED, "warning": "這則是 Gemini（Neon 要高，網頁顯示不明）回的"}])
        t("ask 的提醒照樣說出來", any("網頁顯示不明" in x for x in notes))
        st, out, calls, _ = go("h9", [{**WAIT, "tries": [tried("dead")]}], minutes=2.5)
        t("剩不到兩分鐘不再送新的一則，留待收", st == {"gemini_web": "pending"} and len(calls) == 1)
        st, out, calls, _ = go("s2", [], material={**mat, "attachments": []}, only=["gemini_web"])
        t("只准用 Gemini 又沒有附件：記工具錯，不會無聲消失", st == {"gemini_web": "error"} and (out / "gemini_web.error").is_file() and not calls)
        st, out, calls, _ = go("u", [], material={**mat, "attachments": [], "untracked_excluded": ["own/name:n.txt"]})
        t("只有被預設排除的新檔：不派並指向旗標", not calls and "--include-untracked" in (out / "gemini_web.error").read_text(encoding="utf-8"))
        st, out, calls, _ = go("v", [OK], material={**mat, "untracked_excluded": ["own/name:p.png"], "attachments": [dict(mat["attachments"][0], name="x.files.txt")]}, include=True)
        t("範圍裡有未追蹤圖片時照樣派出", st == {"gemini_web": "done"})
        st, out, calls, _ = go("w", [], material={**mat, "attachments": [dict(mat["attachments"][0], bytes=BUDGET + 1)]})
        t("附件超過上限：不派並說明", not calls and st == {"gemini_web": "error"} and "上限" in (out / "gemini_web.error").read_text(encoding="utf-8"))
        st, out, calls, _ = go("x", [], material={**mat, "error": "查不到"})
        t("材料前置失敗：不派", not calls and st == {"gemini_web": "error"})
        st, out, _, _ = go("z", [{**OK, "reply_text": "缺少證據，請提供 a.py"}])
        st2, _, calls, _ = go("z", [], resume=True, out=out)
        t("回覆提到缺件：標待核並留原文，續接仍待核", st == st2 == {"gemini_web": "partial"} and not calls and (out / "gemini_web.md").is_file())
        _, out, _, notes = go("drift", [OK], kind="drift")
        t("漂移席標明本機清單未附", "incomplete-verification" in (out / "gemini_web.context.md").read_text(encoding="utf-8") and any("本機席補查" in x for x in notes)
          and not json.loads((out / "web-material.json").read_text(encoding="utf-8"))["local_inventory_included"])
        for seat in WEB_SEATS:
            st, out, calls, _ = go("only-" + seat, [{**OK, "provider": SITE[seat], "reply_text": "SLE-假的", "tries": [tried("ok", site=SITE[seat])]}], check=seat)
            real = (out / "receipt.txt").read_text(encoding="ascii")
            wrong = check_reply(out, seat, st)
            (out / f"{seat}.md").write_text(real, encoding="utf-8")
            t("收發驗收只問該席，識別碼不在題目裡，抄對才算過 " + seat, arg(calls[0], "--sites") == [SITE[seat]]
              and real not in (out / f"{seat}.context.md").read_text(encoding="utf-8") and not wrong and check_reply(out, seat, st))
        (d / "other").mkdir()
        mine, theirs = (arg(go("same", [OK], out=x / "same")[2][0], "--topic")[0] for x in (d, d / "other"))
        t("別的專案用同名的回程目錄：主題名不同", mine != theirs and mine.startswith("sle-same-") and theirs.startswith("sle-same-"))
        for n, old in enumerate(({"id": "x", "n": 0, "sent": True, "steps": []}, None)):
            def setup(o, old=old):
                (o / "gemini_web.pending").write_text("舊的", encoding="utf-8")
                if old:
                    (o / "web-state.json").write_text(json.dumps(old), encoding="utf-8")
            st, out, calls, notes = go(f"old{n}", [], resume=True, setup=setup)
            t(f"舊版派出的：留待核，指到對話網址，不重送（{n}）", st == {"gemini_web": "pending"} and not calls and any("web.log" in x and "不要重送" in x for x in notes))
        (d / "cut").mkdir()
        with patch("os.replace", side_effect=OSError):
            try:
                _keep(d / "cut", "gemini_web", "缺少證據", [])
            except OSError:
                pass
        t("收件寫到一半中斷：待核已先標好，正文還沒放", (d / "cut/gemini_web.partial").is_file() and not (d / "cut/gemini_web.md").exists())
        st, out, _, _ = go("k1", [WAIT], minutes=1)
        (out / "gemini_web.partial").write_text("{}", encoding="utf-8")
        st, _, _, _ = go("k1", [{**OK, "reply_text": "缺少證據"}], resume=True, out=out)
        t("收到一半中斷（只標了待核、正文還沒放）：再收一次，仍標待核", st == {"gemini_web": "partial"})
        (out / "chatgpt.pending").write_text("舊的", encoding="utf-8")
        go("k1", [], resume=True, out=out)
        t("收下後中斷，別家的待收沒清掉：續接時清掉", not files(out, "pending"))
        st, out, calls, _ = go("late", [], resume=True)
        t("原本沒派網頁的任務，續接不新增", st == {} and not calls)


def _one_copy(root: Path = Path(__file__).resolve().parents[1]) -> bool:
    """本體要問網頁，只有一條路：run_web 叫 web-consult 的 ask。別的地方碰到網頁工具、諮詢程式或網站就紅。
    要不同的行為，去改 web-consult 的 ask 或替它加參數，不要在這裡另寫。"""
    import ast
    words = ("gpt_consult", "SLE_WEB_CONSULT", "ego-browser", "web-models.json", "://chatgpt.com", "://gemini.google.com")
    tests = {"self_check_cases", "_consult_cases", "_one_copy"}
    may_say = {"consult_cli", "run_web", "_collect"} | tests  # 找程式的位置，和印給人看的提示
    may_find = {"consult", "quota_web"} | tests  # quota_web 只看裝了沒

    def bad(f: Path) -> str:
        src = f.read_text(encoding="utf-8", errors="replace")
        if f.suffix != ".py":
            return next((f"提到 {w}" for w in words if w in src), "")
        home = f.name == "seats_web.py" and f.parent.name == "scripts"
        tree = ast.parse(src)
        docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}  # 說明文字怎麼寫都行
        asks = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call) and len(n.args) > 2 and getattr(n.args[2], "value", "") == "ask"}
        for top in tree.body:
            name = getattr(top, "name", "")
            for n in ast.walk(top):
                if id(n) in docs:
                    continue
                said = next((w for w in words if isinstance(n, ast.Constant) and isinstance(n.value, str) and w in n.value), "")
                if said and not (home and name in may_say) and not (f.name == "sle_doctor.py" and said == "ego-browser"):  # 體檢只查有沒有裝
                    return f"第 {n.lineno} 行提到 {said}"
                used = n.attr if isinstance(n, ast.Attribute) else n.id if isinstance(n, ast.Name) and home else ""
                if used == "consult" and not (home and name == "run_web" and id(n) in asks) and name not in tests:  # 只准直接叫，不准取別名
                    return f"第 {n.lineno} 行用了 consult，而且不是在 run_web 裡叫 ask"
                if used == "consult_cli" and not (home and name in may_find):
                    return f"第 {n.lineno} 行自己去找諮詢程式"
                if home and name in ("run_web", "_collect") and getattr(n, "id", "") == "subprocess":
                    return f"第 {n.lineno} 行自己叫子行程"
        return ""
    for f in sorted(x for d in ("scripts", "hooks", "skills") for x in (root / d).rglob("*") if x.suffix in (".py", ".mjs", ".js", ".ps1", ".sh", ".json")):
        if why := bad(f):
            print(f"{f.relative_to(root)} {why}。問網頁只准經過 seats_web.py 的 run_web 叫 web-consult 的 ask")
            return False
    return True


def _consult_cases():
    """真的起一個假的命令列程式，驗輸出解析。"""
    import argparse
    import tempfile
    from unittest.mock import patch
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        cli = d / "gpt_consult.py"
        a = argparse.Namespace(cwd=str(d))
        body = {"good": "print('雜訊'); print('{\"status\": \"ok\", \"reply_text\": \"內容\", \"conv_url\": \"U\"}')", "usage": "import sys; sys.exit('usage: x') if 0 else (sys.stderr.write('unrecognized arguments'), sys.exit(2))",
                "crash": "raise SystemExit(1)", "slow": "import time; time.sleep(30)"}
        got = {}
        with patch.dict(os.environ, {"SLE_WEB_CONSULT": str(cli)}):
            for name, code in body.items():
                cli.write_text("import sys; sys.stdout.reconfigure(encoding='utf-8')\n" + code, encoding="utf-8")
                got[name] = consult(a, d, "ask", "--topic", "T", timeout=0.5 if name == "slow" else 30)
            cli.unlink()
            got["gone"] = consult(a, d, "ask", timeout=5)
        log = (d / "web.log").read_text(encoding="utf-8")
        yield "正常輸出照收，回覆本文不進紀錄", got["good"]["reply_text"] == "內容" and "內容" not in log and '"T"' in log
        yield "參數不合＝工具錯", got["usage"].get("usage_error") is True
        yield "程式中斷或逾時＝說不準", not any(k in got[x] for x in ("crash", "slow") for k in ("phase", "usage_error"))
        yield "找不到技能＝工具錯", got["gone"].get("usage_error") is True
