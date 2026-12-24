"""seats.py 的網頁席部分：備材料、問網頁、收回覆。手冊：skills/about/references/seats.md。

網頁席只有兩種資訊通道：ChatGPT 讀 GitHub 上的固定 SHA 加附件；Gemini 只看得到上傳的附件。
所以材料＝每個讀取範圍倉庫「已推送的最近祖先 SHA」＋讀取範圍內從該 SHA 到工作樹的差異（附件）。
不推送任何東西到 GitHub；讀取範圍外的內容不外送。
送出與讀回交給 web-consult 技能的 gpt_consult.py，這裡只決定問誰、沒拿到審查時問下一個誰。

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
SPARE = {"gemini_web": [{"model": "Hydrogen", "effort": "high"}]}  # 偏好的模式沒拿到審查時依序改用這些。使用者可在 web-models.json 用 spare 換掉
PATIENCE = 20 * 60  # 一格寫超過這麼久就同時問下一格。歷史上一成的回覆要 10 到 15 分鐘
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
REFUSAL = re.compile(r"我(?:只)?是(?:一?個)?(?:大型)?(?:語言模型|文字型)|我只能(?:產生|處理)文字|超出.{0,4}我的能力|幫不上忙|我(?:無法|沒辦法)(?:幫忙|協助)|I(?:'m| am) (?:just |only )?a (?:large )?language model|I (?:can't|cannot|am unable to) (?:help|assist)|^(?:抱歉，)?發生錯誤(?:[。！]|，請稍後再試。?)?$|^something went wrong\.?(?: \(\d+\))?$|(?:我|抱歉).{0,20}做不到這|我(?:無法|沒辦法)回答這", re.I)


def refused(text: str, seat: str = "gemini_web") -> bool:
    """Gemini 有時只回一句跟題目無關的拒答，不說原因（2026-12-24 用量 0% 也照拒，使用者自己打字卻正常）。這不是審查意見。GPT 沒有這種情況。"""
    text = text.strip()
    if seat != "gemini_web" or not 0 < len(text) <= 120 or re.search(r"PROCEED|CONDITIONAL|FAIL|PASS|Critical|Major|Minor|結論|通過|放行|沒問題|沒有問題|建議", text):
        return False
    # 罐頭句的說法一直換，認不完。很短、只用第一人稱講自己，沒提到問題、檔案、數字或缺材料，就不是審查。
    about_self = (len(text) <= 60 and re.search(r"我|\bI\b", text) and not _TEXT_GAP.search(text)
                  and not re.search(r"[0-9`/\\]|\w\.\w|問題|附件|檔|issue|應該?[刪改補先]|不用改|可以合併|可行|同意|錯誤|風險|漏掉|缺漏|需要|沒收到|看不到|完整|diff|沒毛病|problem", text, re.I))
    return bool(REFUSAL.search(text[:60]) or about_self)


# ---------- 送出與讀回：全部交給 web-consult ----------

def consult_cli() -> Path | None:
    """web-consult 的命令列程式。操作網頁、記對話、對帳與防重送都在它那裡，本檔不另存一份。"""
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
        # 參數不合（技能太舊）會在開網頁前就結束，沒有 JSON。這是工具錯，換家也一樣
        res = json.loads(lines[-1]) if lines else {"status": "error", "error": p.stderr[-300:].strip(), **({"usage_error": True} if p.returncode == 2 else {})}
    except (subprocess.TimeoutExpired, OSError, ValueError) as e:
        res = {"status": "error", "error": f"{type(e).__name__}"}
    brief = {k: v for k, v in res.items() if k not in ("reply_text", "prompt_block", "human_turns", "takeover")}
    with (out / "web.log").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "do": args[0], "topic": args[args.index("--topic") + 1] if "--topic" in args else None, **brief}, ensure_ascii=False) + "\n")
    return res


def web_model(seat: str) -> dict:
    """使用者在 ~/.sle/web-models.json 的偏好。專案內容不能替使用者改網頁模型。"""
    try:
        data = json.loads((Path.home() / ".sle" / "web-models.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    entry = data.get(seat, {}) if isinstance(data, dict) else None  # 沒寫這一席是照預設，寫了別的東西是寫錯
    efforts = ("low", "medium", "high", *(["instant"] if seat == "chatgpt" else []))  # 網頁上的「即時」只有 GPT 有

    def usable(x) -> bool:
        return isinstance(x, dict) and isinstance(x.get("model"), str) and bool(x["model"].strip()) and x.get("effort") in efforts

    if not isinstance(entry, dict) or set(entry) - {"model", "effort", "selection", "spare"} or entry.get("selection", "prefer") not in ("prefer", "require", "current") \
            or not (usable(entry) or entry.get("selection") == "current" or set(entry) <= {"spare"}) \
            or not (isinstance(entry.get("spare", []), list) and all(usable(x) and set(x) == {"model", "effort"} for x in entry.get("spare", []))):
        raise ValueError(f"~/.sle/web-models.json 的 {seat} 看不懂")
    return entry


def ladder(seats: list[str], current=()) -> list[dict]:
    """依序要試的每一格。嚴格指定（require）的席只用該模式，後面不再有別的格。"""
    steps = []
    for seat in seats:
        pref = web_model(seat)
        mode = pref.get("selection", "prefer" if pref.get("model") else "current")
        if mode == "prefer" and seat in current:
            mode = "current"
        first = {"seat": seat, "model": pref["model"], "effort": pref["effort"]} if mode != "current" else {"seat": seat, "model": None, "effort": None}
        if mode == "require":
            return [*steps, {**first, "must": True}]
        steps.append(first)
        steps += [{"seat": seat, "model": x["model"], "effort": x["effort"], "spare": True} for x in pref.get("spare", SPARE.get(seat, []))
                  if (x["model"], x["effort"]) != (first["model"], first["effort"])]  # 跟偏好一模一樣的不必再問一次
    return steps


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


CONFIRM = 3  # 分鐘。回頭再讀一格至少給這麼久：web-consult 要連看幾次才敢說對方不會再回
DEAD = {"stalled": "已送達，但伺服器上只剩題目，不會有回覆", "gen_error": "對方回報生成失敗"}  # 確定不會有審查的讀取結果


def look(a, out: Path, seat: str, topic: str, minutes: float) -> tuple[str, str]:
    """回原對話讀一次。回 (結果, 回覆或原因)：ok 有審查／part 有審查但要先核對／none 確定沒有／unsent 這題根本沒送過／wait 還在寫／
    locked 要登入才看得到／busy 網站叫我們慢一點／miss 這次沒讀到／broken web-consult 本身不能用。後五種都不等於沒有審查。"""
    minutes = max(0, min(8, minutes))
    res = consult(a, out, "read", "--topic", topic, "--wait-min", str(int(minutes)), timeout=max(1, minutes) * 60 + 240)
    status, why = res.get("status"), str(res.get("error") or res.get("reason") or res.get("status"))[:120]
    if status == "ok":
        return ("part" if res.get("human_turns") else "ok"), res.get("reply_text") or ""
    if status in DEAD:  # 卡死的只有使用者自己動手救得回來：程式代送「繼續」2026-12-24 試了 5 則，4 則罐頭拒答、1 則又卡死
        url = res.get("conv_url") if status == "stalled" else None
        return "none", DEAD[status] + (f"。想救回這則，請使用者自己在 {url} 打「繼續」" if url else "")
    if status == "send_uncertain" and why != "sent_message_ambiguous":
        return "none", "找不到這則題目的對話，多半沒送出"
    if res.get("usage_error"):  # 主題沒記下，代表送出前就中斷。其他（找不到技能、紀錄檔壞了）是工具壞了，題目可能早就送出
        return ("unsent", f"沒有送出紀錄（{why}）") if why.startswith("topic 未綁定") else ("broken", f"web-consult 不能用（{why}）")
    if status == "handoff":
        return "locked", "讀回時要求登入或真人驗證。請使用者在 ego-browser 處理"
    if status == "pending":
        return "wait", "還在寫"
    return ("busy" if re.search(r"http_(?:429|5\d\d)", why) else "miss"), why


def ask(a, out: Path, step: dict, topic: str, sent: bool, last: bool, m: dict, end: float, notes: list[str], now) -> tuple[str, str]:
    """問一格。回 (結果, 回覆或原因)：ok 有審查／part 有審查但要先核對／none 確定沒有／unsent 上次記了要送卻沒送／open 送了但還沒讀到／login 要登入，沒送出／locked 送了但要登入才看得到／broken 送了但讀取工具壞了／deny 使用者不讓送這一格／stop 不能再試別格。"""
    seat, site, name = step["seat"], SITE[step["seat"]], LABEL[step["seat"]]
    if not sent:
        body = out / f"{seat}.context.md"
        body.write_text(question(a, seat, m), encoding="utf-8")
        base = ["send", "--new", "--topic", topic, "--provider", site, "--no-fallback", "--message", str(body)]
        files = ["--attach", *(item["path"] for item in m["attachments"])] if m["attachments"] else []
        as_is = False  # 改用網頁目前的模式
        while True:  # 每一次送出前都重查：選模式可能花好幾分鐘，使用者可能剛撤回同意
            step = allowed(a, step)
            if step is None:
                return "deny", "外送同意已撤回、該席已停用，或偏好改成只用別的模式，不送"
            if altered(m):
                return "stop", "附件在派席後被改過，未送出"
            pick = ["--web-model", step["model"], *(["--web-effort", step["effort"]] if step["effort"] else [])] if step["model"] and (step.get("must") or not as_is) else []
            res = consult(a, out, *base, *pick, *files, timeout=720)
            if res.get("draft_saved"):
                notes.append(f"{name}：輸入框原本有草稿，已另存 {res['draft_saved']}（保留 7 天）")
            if res.get("quota") and res.get("status") == "sent":
                notes.append(f"{name}：帳號額度用完，這席{'沒看到用哪個模式' if res.get('effort') in (None, 'unknown') else '是「' + res['effort'] + '」模式回的'}（{res['quota']}）")
            if res.get("usage_error"):
                return "stop", f"web-consult 不接受這次呼叫，沒有送出：{res.get('error')}"
            if not (pick and res.get("phase") == "before_send" and "web_model" in str(res.get("error"))):
                break
            if step.get("must"):
                return "stop", f"指定的模式 {step['model']} 選不到，沒有送出"
            if step.get("spare"):  # 備用的選不到就問下一格。網頁目前的模式多半就是剛才拒答的那個
                return "none", f"{step['model']} 模式選不到，沒有送出"
            notes.append(f"{name}：{step['model']} 模式選不到，改用網頁目前的模式。同一任務再派時可加 --web-current {seat}")
            as_is = True
        if res.get("status") == "handoff":
            return "login", "需要登入或真人驗證，沒有送出。請使用者在 ego-browser 處理"
        if res.get("status") != "sent" and res.get("phase") == "before_send":
            return "none", f"確定沒送出（{res.get('error') or res.get('status')}）"
    # 送出了，或說不準有沒有送出：都回原對話讀，由 web-consult 對帳
    bad, began = 0, now()
    while True:
        got, text = look(a, out, seat, topic, (end - now()) / 60)
        if got in ("ok", "part", "none", "unsent", "locked", "broken"):
            return got, text
        bad = 0 if got == "wait" else bad + 1
        why = "還在寫" if got == "wait" else f"連續 {bad} 次讀不到（{text}）"
        # 後面還有別的格：讀不到或寫太久就先去問，回頭再讀這一格。最後一格讀到期限為止
        if now() >= end or not last and (bad >= (10 if got == "busy" else 3) or now() - began > PATIENCE):
            return "open", why
        time.sleep(60 if got == "busy" else 20 if bad else 3)


def picked(a, seats: list[str]) -> list[str]:
    """這次指令只要其中幾家時（收發驗收、--only），就只留那幾家。"""
    only = [getattr(a, "web_check", None)] if getattr(a, "web_check", None) else getattr(a, "web_only", None)
    return [s for s in seats if s in only] if only else seats


def allowed(a, step: dict) -> dict | None:
    """這一格現在還能不能送。回現行的送法，None＝不送。派席途中使用者可能撤回同意、停用該席，或把偏好改成只用某個模式。"""
    import sle_policy
    try:
        seats = picked(a, web_order(sle_policy.resolve(a.cwd)["policy"])[0])
        if step["seat"] not in seats:
            return None
        must = next((x for x in ladder(seats, getattr(a, "web_current", None) or []) if x.get("must")), None)
    except (sle_policy.PolicyError, ValueError):
        return None
    if must and step["seat"] == must["seat"]:  # 只用某個模式：照現行的強度送，別的模式不送
        return must if step["model"] == must["model"] else None
    return step if not must or seats.index(step["seat"]) < seats.index(must["seat"]) else None  # 排在它前面的照問，後面的不問


def altered(m: dict) -> bool:
    """附件在派席後被改過或不見了。"""
    try:
        return any(hashlib.sha256(Path(x["path"]).read_bytes()).hexdigest() != x["sha256"] for x in m["attachments"])
    except OSError:
        return True


# ---------- 派發 ----------

def web_order(pol: dict) -> tuple[list[str], str]:
    if (pol.get("consent") or {}).get("web_transfer") != "allow":
        return [], "未同意網頁外送（consent.web_transfer 不是 allow）"
    cfg = (pol.get("council") or {}).get("seats") or {}
    seats = [s for s in WEB_SEATS if (cfg.get(s) or {}).get("enabled") is not False]
    return seats, ("" if seats else "網頁席都被政策停用")


def check_reply(out: Path, seat: str, status: dict) -> bool:
    """只驗單席收發：回覆就是附件裡的隨機碼。不代表審查通過。"""
    try:
        code = (out / "receipt.txt").read_text(encoding="ascii")
        return status.get(seat) in ("done", "partial") and bool(re.fullmatch(r"SLE-[0-9a-f]{32}", code)) and code in (out / f"{seat}.md").read_text(encoding="utf-8")
    except (OSError, ValueError):
        return False


def _mark(out: Path, seat: str, ext: str, why: str) -> None:
    (out / f"{seat}.pending").unlink(missing_ok=True)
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
    (out / f"{seat}.pending").unlink(missing_ok=True)
    if not why:
        return "done"
    notes.append(f"{LABEL[seat]}：{why}，採用前先核對")
    return "partial"


def by_hand(out: Path, seats: list[str]) -> list[str]:
    """沒拿到審查時，給接手的人對話網址、附件和存放位置。seats＝現在還准另外送出的那幾家。沒有就只給舊對話，不教人另外送出。"""
    urls = []
    for line in (out / "web.log").read_text(encoding="utf-8").splitlines() if (out / "web.log").is_file() else []:
        url = json.loads(line).get("conv_url")
        if url and url not in urls:
            urls.append(url)
    seen = f"先看這些對話有沒有寫完的回覆：{'、'.join(urls)}。" if urls else ""
    ways = [f"{LABEL[s]}貼 {out / (s + '.context.md')}，全文存成 {out / (s + '.md')}" for s in seats if (out / f"{s}.context.md").is_file()]
    if not ways:
        return [f"網頁席接手：用 ego-browser {seen}不要另外送出"] if urls else []
    return [f"網頁席接手：用 ego-browser {seen}{'都沒有就' if urls else ''}開新對話，上傳 {out / 'web-material'} 裡的附件，貼上題目送出。"
            f"{'。'.join(ways)}。首行寫「人工從瀏覽器抄回」、對話網址和模型。"]


def legacy(a, out: Path, seat: str, meta: dict, notes: list[str]) -> str:
    """0.9.95 以前派出的：狀態檔裡有對話網址，直接讀回。"""
    did = str(meta["dispatch_id"])
    if not re.fullmatch(r"[A-Za-z0-9._-]{8,64}", did) or meta.get("cwd", a.cwd) != a.cwd:
        notes.append(f"{LABEL[seat]}：{seat}.pending 損壞或屬於別的專案，不讀。請回原派發位置核對，勿重派")
        return "pending"
    try:
        url = json.loads((Path(a.cwd) / ".rsx/run/council/web" / f"{did}.json").read_text(encoding="utf-8")).get("conv_url")
    except (OSError, ValueError):
        url = None
    if not url:
        notes.append(f"{LABEL[seat]}：舊版派出的（{did}），找不到對話網址，請用 ego-browser 從最近對話核對")
        return "pending"
    res = consult(a, out, "read", "--conv", url, "--latest", "--wait-min", str(CONFIRM), timeout=420)
    text = res.get("reply_text") or ""
    if res.get("status") == "ok" and not refused(text, seat):
        return _keep(out, seat, text, notes, "舊版派出的，讀到的是該對話最後一則")
    if res.get("status") != "ok" and res.get("status") not in DEAD:  # 限流、要登入、讀不到：不等於對方沒回
        notes.append(f"{LABEL[seat]}：舊版派出的，這次沒讀到（{res.get('error') or res.get('status')}），見 {url}")
        return "pending"
    _mark(out, seat, "failed", f"舊版派出的，沒有審查：{DEAD.get(res.get('status'), '罐頭拒答')}")
    notes.append(f"{LABEL[seat]}：舊版派出的那則沒有回覆（{url}）。要補這一席請換新的 --out 重派")
    return "failed"


def run_web(a, pol: dict, out: Path, end: float, notes: list[str], now=time.monotonic) -> dict:
    """首派照階梯一格一格問，拿到審查就停。續接接著上次那一格。"""
    status: dict[str, str] = {}
    seats, why = web_order(pol)
    check = getattr(a, "web_check", None)
    if seats:
        seats = picked(a, seats)
        why = "" if seats else "指定的網頁席未啟用"
    if not seats:
        notes.append(f"網頁席：不派（{why}）")
    state, at = out / "web-state.json", None  # 進度的唯一正本。各席的 .pending／.failed／.error 都照它寫
    for s in WEB_SEATS:
        md, half = out / f"{s}.md", (out / f"{s}.partial").is_file()
        if md.is_file() and (half or md.stat().st_size):
            for x in WEB_SEATS if state.is_file() else ():  # 收下後、清掉別家的待收前中斷過
                (out / f"{x}.pending").unlink(missing_ok=True)
            return {s: "partial" if half else "done"}
    if state.is_file():
        try:
            at = json.loads(state.read_text(encoding="utf-8"))
            steps, _ = at["steps"], (at["id"], at["n"], at["sent"])
            m = json.loads((out / "web-material.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError, TypeError):
            notes.append("網頁席：web-state.json 看不懂，照 web.log 的對話網址核對")
            return {s: "pending" for s in WEB_SEATS if (out / f"{s}.pending").is_file()}
    else:
        for s in WEB_SEATS:
            for ext in ("failed", "error", "pending"):
                if (out / f"{s}.{ext}").is_file():
                    status[s] = ext
            if status.get(s) == "pending" and seats:
                try:
                    return {**status, s: legacy(a, out, s, json.loads((out / f"{s}.pending").read_text(encoding="utf-8")), notes)}
                except (OSError, ValueError, KeyError, TypeError):
                    notes.append(f"{s}：{s}.pending 看不懂，照 web.log 的對話網址核對")
                    return status
        if getattr(a, "resume", False) or not seats:
            return status
        m, bad = _material(a, out, seats, check, notes)
        if bad:
            return bad
        try:
            steps = ladder(seats, getattr(a, "web_current", None) or [])
        except ValueError as e:
            _mark(out, seats[0], "error", str(e))
            notes.append(f"網頁席：不派（{e}）")
            return {seats[0]: "error"}
        if check:
            steps = steps[:1]
        if not m["attachments"]:  # Gemini 看不到 GitHub，沒附件就沒東西可看
            steps = [x for x in steps if x["seat"] != "gemini_web"]
            notes.append("Gemini 網頁：沒有可附材料，不派")
        if not steps:
            _mark(out, seats[0], "error", "沒有可附材料，Gemini 看不到東西，也沒有別家可問")
            return {seats[0]: "error"}
        at = {"id": secrets.token_hex(4), "n": 0, "sent": False}
    n, sent, halt = at["n"], at["sent"], at.get("halt")  # halt：工具錯或指定的模式選不到的那一家
    left: list[int] = list(at.get("left") or [])  # 送了但還沒讀到的格：不等於沒有審查，之後還要回去讀
    told: dict[str, list[str]] = dict(at.get("told") or {})  # 每一家問過的格各是什麼結果
    locked: set[int] = set()  # 要登入才看得到的格：每讀一次就多開一頁給使用者，所以這次只回頭讀一次
    again = at.get("again", True) and not any(x.get("must") for x in steps)  # 能不能教人另外開新對話送出。被擋過一次就記著，續接也不改口
    topic = lambda i: f"sle-{out.name}-{at['id']}-{i}"  # noqa: E731  帶隨機碼：別的專案可能用同名的回程目錄
    label = lambda i: f"{LABEL[steps[i]['seat']]}{'（' + steps[i]['model'] + '）' if steps[i]['model'] else ''}"  # noqa: E731

    def save(asking: str | None = None) -> None:
        """記下進度：先整份換掉正本（中斷也不會剩半截），再照它重寫各席的狀態檔。
        正在問的和還有格沒讀到的那幾家是 .pending，問完又確定沒有的才是 .failed。"""
        tmp = out / "web-state.json.tmp"
        tmp.write_text(json.dumps({"id": at["id"], "n": n, "sent": sent, "left": left, "told": told, "halt": halt, "again": again, "steps": steps}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, state)
        wait = {asking, *(steps[i]["seat"] for i in left)}
        for s in WEB_SEATS:
            if s not in wait and s not in told:
                continue
            status[s] = "pending" if s in wait else "error" if s == halt else "failed"
            for ext in {"pending", "failed", "error"} - {status[s]}:
                (out / f"{s}.{ext}").unlink(missing_ok=True)
            (out / f"{s}.{status[s]}").write_text("進度在 web-state.json" if s in wait else "\n".join(told[s]), encoding="utf-8")

    def hand() -> list[str]:
        """接手指示。印之前再查一次現在准不准：附件被改過就從此不再教人送。改成只用某個模式的那家也不列，人工接手管不到模式。"""
        nonlocal again
        if again and altered(m):
            again = False
            save(steps[n]["seat"] if n < len(steps) else None)
        ok = [x["seat"] for x in steps if (cur := allowed(a, x)) and not cur.get("must")] if again else []
        return by_hand(out, [s for s in WEB_SEATS if s in ok])

    def take(i: int, got: str, text: str) -> bool:
        """第 i 格真的有審查就收下。罐頭拒答另存，不算審查。"""
        seat = steps[i]["seat"]
        if got not in ("ok", "part"):
            return False
        if refused(text, seat):
            (out / f"{seat}.refused-{i + 1}.txt").write_text(text, encoding="utf-8")
            return False
        status[seat] = _keep(out, seat, text, notes, "有人在同一個對話插話" if got == "part" else "")
        told.pop(seat, None)
        for x in WEB_SEATS:  # 已經有一席審查，不再等別家
            if (out / f"{x}.pending").is_file():
                (out / f"{x}.pending").unlink()
                told.pop(x, None)
                status.pop(x, None)
                notes.append(f"{LABEL[x]}：還沒讀到審查。已有別席的審查，不再等。對話網址在 web.log")
        left.clear()
        save()
        return True

    def back() -> bool:
        """回去讀之前沒讀到的格。確定沒有的才從清單拿掉。回 True＝這次到此為止。"""
        for i in (x for x in list(left) if x not in locked):
            got, text = look(a, out, steps[i]["seat"], topic(i), min(CONFIRM, (end - now()) / 60))
            if take(i, got, text):
                return True
            if got == "broken":
                save(steps[n]["seat"] if n < len(steps) else None)
                notes.append(f"{label(i)}：題目送了，{text}。修好後用同一個 --out 再跑一次續收")
                return True
            if got == "locked":
                locked.add(i)
            if got in ("ok", "part", "none", "unsent"):
                left.remove(i)
                told.setdefault(steps[i]["seat"], []).append(f"{label(i)}：回頭再讀，{'只回罐頭拒答' if got in ('ok', 'part') else text}")
        return False

    save(steps[n]["seat"] if n < len(steps) else None)
    if not seats or back():
        return status
    while n < len(steps):
        seat = steps[n]["seat"]
        if not sent and now() >= end:
            save(seat)
            notes.append(f"{label(n)}：期限到了還沒問，用同一個 --out 再跑一次會接著問")
            return status
        before, sent = sent, True
        save(seat)  # 先記再送：中斷後續接只讀回，不會重送
        got, text = ask(a, out, steps[n], topic(n), before, n + 1 == len(steps), m, end, notes, now)
        if take(n, got, text):
            return status
        if got == "unsent" and before:  # 上次記完要送、還沒送就中斷。web-consult 說沒有紀錄，同一格重問不會重複
            sent = False
            continue
        if got == "broken":
            notes.append(f"{label(n)}：題目送了，{text}。修好後用同一個 --out 再跑一次續收")
            return status
        if got == "open" and now() >= end:
            notes += [f"{label(n)}：期限到了，{text}。用同一個 --out 再跑一次續收。不續收就照下一行接手", *hand()]
            return status
        if got in ("ok", "part"):
            text = "只回罐頭拒答，網頁沒說原因"
        if got in ("open", "locked"):
            left.append(n)
            text += "。先問別的，晚點再回來讀"
        told.setdefault(seat, []).append(f"{label(n)}：{text}")
        n, sent = n + 1, False
        if got == "stop":
            halt, n = seat, len(steps)
        again = again and got not in ("stop", "deny")
        while got in ("login", "locked") and n < len(steps) and steps[n]["seat"] == seat:
            n += 1  # 同一站換模式也一樣要登入
        notes.append(told[seat][-1] + (f"。改問 {label(n)}" if n < len(steps) else ""))
    save()
    while set(left) - locked and now() < end:
        if back():
            return status
        save()
        if set(left) - locked:
            time.sleep(60)
    if locked:
        notes.append(f"{'、'.join(label(i) for i in left if i in locked)}：要登入或真人驗證才看得到回覆。請使用者在 ego-browser 處理，再用同一個 --out 跑一次")
    if set(left) - locked:
        notes.append(f"{'、'.join(label(i) for i in left if i not in locked)}：題目送了，還沒讀到回覆，不等於沒有。用同一個 --out 再跑一次會再讀")
    if not check:
        notes += hand()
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
    return {s: "已啟用（額度要送出後才知道）" if s in on else f"不會派（{why or '政策停用'}）" for s in WEB_SEATS}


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

    # 派發流程：假的 web-consult 逐情境驗每一格怎麼走
    t("模式偏好：先偏好、再備用、最後 GPT；嚴格指定就沒有下一格", _ladder_cases())
    for name, ok in _consult_cases():
        t("web-consult 呼叫：" + name, ok)
    short = ["PROCEED，語言模型部分沒問題。", "語言模型產生的判斷未經獨立驗證，不能當正式研究結論。", "這段超出規格的能力範圍，應刪掉。", "沒有發現問題。", "我沒有發現問題。", "沒發現任何問題，可以合併。", "看起來可以，不用改。", "LGTM", "Pass.", "REJECT", "不可行。",
             "NEED_EVIDENCE", "缺少附件，無法判定。", "我看不到附件，請重新上傳。", "審查回覆本文", "發生錯誤時沒有重試，應該補上。", "發生錯誤時迴圈不會停。", "現在的鎖做不到這點，兩個行程仍會同時寫入。", "`lock.py` 第 12 行做不到這件事。",
             "The handler prints 'something went wrong' and swallows the error.", "我需要完整的程式碼才能判斷。", "我沒收到任何內容，請重新上傳。", "I need the full diff to review this.", "I see no problems.", "我看過了，沒毛病。", "這段在講語言模型。" + "正常審查內容。" * 40]
    said_no = ["我只是個語言模型，沒有必要的相關資訊或能力，所以幫不上忙。", "這個要求已經超出我的能力範圍，我只能產生文字。", "我是語言模型，這件事恐怕幫不上忙。",
               "我的程式設計裡沒有這樣的功能。", "I'm not programmed to do that.", "抱歉，發生錯誤。", "Something went wrong (1076)", "抱歉，我是 Gemini 3，目前做不到這件事。", "抱歉，我無法回答這個問題。"]
    t("拒答：短的正常意見不誤判，換了說法的罐頭拒答也認得", not any(map(refused, short)) and all(map(refused, said_no)))

    REPLY = "審查回覆本文，第 3 行有問題。"
    SENT, OK = {"status": "sent", "started": True, "conv_url": "https://gemini.google.com/app/aaaaaaaa"}, {"status": "ok", "reply_text": REPLY}
    DEAD = {"status": "stalled", "reason": "no_reply_on_server", "conv_url": "https://gemini.google.com/app/aaaaaaaa"}
    NOT = {"status": "error", "phase": "before_send", "error": "quota_before_send"}
    LOGIN = {"status": "handoff", "phase": "before_send", "error": "login"}
    CANNED = {"status": "ok", "reply_text": "我只能產生文字，這件事幫不上忙。"}
    both = {"consent": {"web_transfer": "allow"}, "council": {"seats": {"gemini_web": {"enabled": True}, "chatgpt": {"enabled": True}}}}
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        att = d / "m.diff.txt"
        att.write_bytes(b"diff")
        mat = {"repos": [{"repo": "own/name", "root": str(d), "sha": "b" * 40}], "attachments": [_attachment(att, b"diff", "own/name", ["a.py"])],
               "missing": [], "denied": [], "untracked_excluded": [], "omitted": [], "error": ""}

        def go(name, script, policy=both, resume=False, kind="review", check=None, prefs=None, material=mat, minutes=60, include=False, setup=None, later=None, out=None, only=None):
            """script：依序回的結果。回 (狀態, 目錄, 每次呼叫的參數, 提示)。"""
            out = out or d / name
            out.mkdir(exist_ok=True)
            if setup:
                setup(out)
            calls, notes, clock, todo = [], [], [0.0], list(script)

            def fake(a_, out_, *args, timeout):
                calls.append(args)
                clock[0] += 60
                res = todo.pop(0)
                res = res() if callable(res) else res  # 可執行的：在這次呼叫當下順便改掉別的東西
                with (out_ / "web.log").open("a", encoding="utf-8") as f:
                    f.write(json.dumps({k: v for k, v in res.items() if k != "reply_text"}) + "\n")
                return res
            a = argparse.Namespace(kind=kind, cwd=str(d), read=[str(d)], include_untracked=include, prompt_text="審查 x", resume=resume, web_check=check, web_only=only)
            pols = iter(later or [])
            with patch.dict(globals(), consult=fake, build_material=lambda *x, **k: json.loads(json.dumps(material)), web_model=lambda s: (prefs or {}).get(s, {})), \
                 patch("sle_policy.resolve", lambda cwd: {"policy": next(pols, policy)}), patch("time.sleep", lambda s: clock.__setitem__(0, clock[0] + s)):
                st = run_web(a, policy, out, minutes * 60, notes, now=lambda: clock[0])
            assert not todo, (name, "還有沒用到的結果", todo)
            return st, out, calls, notes
        does = lambda calls: [(c[0], c[c.index("--provider") + 1] if "--provider" in c else "", c[c.index("--web-model") + 1] if "--web-model" in c else "") for c in calls]  # noqa: E731

        st, out, calls, _ = go("a", [SENT, OK])
        t("一次就成：送一次、讀一次，留原文", st == {"gemini_web": "done"} and [c[0] for c in calls] == ["send", "read"]
          and (out / "gemini_web.md").read_text(encoding="utf-8") == REPLY and not list(out.glob("*.pending")))
        ctx = (out / "gemini_web.context.md").read_text(encoding="utf-8")
        t("題目：Gemini 寫明只看附件，不帶派發編號與工單字樣", GEMINI_NOTE in ctx and "m.diff.txt" in ctx and "dispatch" not in ctx and "b" * 40 not in ctx)
        st, out, calls, notes = go("b", [SENT, DEAD, SENT, OK], prefs={"gemini_web": {"model": "Neon", "effort": "medium"}})
        t("卡死就換備用模式重問", st == {"gemini_web": "done"} and does(calls) == [("send", "gemini", "Neon"), ("read", "", ""), ("send", "gemini", SPARE["gemini_web"][0]["model"]), ("read", "", "")]
          and any("只剩題目" in x and "app/aaaaaaaa 打「繼續」" in x for x in notes) and calls[0][3] != calls[2][3] and all("--no-fallback" in c for c in calls if c[0] == "send"))
        st, out, calls, _ = go("c", [SENT, DEAD, SENT, CANNED, SENT, OK])
        t("Gemini 兩格都不成就問 GPT", st == {"gemini_web": "failed", "chatgpt": "done"} and does(calls)[4][1] == "chatgpt" and list(out.glob("gemini_web.refused-*"))
          and "b" * 40 in (out / "chatgpt.context.md").read_text(encoding="utf-8"))
        st, out, calls, notes = go("d", [NOT, NOT, SENT, OK])
        t("確定沒送出就直接問下一格，不去讀", st == {"gemini_web": "failed", "chatgpt": "done"} and [c[0] for c in calls] == ["send", "send", "send", "read"])
        st, out, calls, notes = go("e", [LOGIN, SENT, OK])
        t("要登入：提醒使用者，不在同一站再試，改問 GPT", st == {"gemini_web": "failed", "chatgpt": "done"} and does(calls)[1][1] == "chatgpt" and any("登入" in x and "使用者" in x for x in notes))
        LOST = {"status": "error", "error": "TimeoutExpired"}
        st, out, calls, _ = go("f", [LOST, OK])
        t("說不準有沒有送出：先回原對話讀，讀得到就不重問", st == {"gemini_web": "done"} and [c[0] for c in calls] == ["send", "read"])
        USAGE = {"status": "error", "usage_error": True, "error": "topic 未綁定"}
        st, out, calls, _ = go("g2", [USAGE])
        t("呼叫方式錯是工具錯：不換家", st == {"gemini_web": "error"} and len(calls) == 1)
        st, out, calls, _ = go("g3", [], minutes=0)
        (out / "web-state.json").write_text((out / "web-state.json").read_text(encoding="utf-8").replace('"sent": false', '"sent": true'), encoding="utf-8")
        st, _, calls, _ = go("g3", [USAGE, SENT, OK], resume=True, out=out)
        t("記了要送卻沒真的送：續接時同一格重問，不跳過", st == {"gemini_web": "done"} and [c[0] for c in calls] == ["read", "send", "read"] and calls[0][2] == calls[1][3])
        st, out, calls, _ = go("g", [LOST, {"status": "send_uncertain"}, SENT, OK])
        t("對帳後找不到這則才問下一格", st == {"gemini_web": "done"} and [c[0] for c in calls] == ["send", "read", "send", "read"])
        st, out, calls, _ = go("h", [SENT, {"status": "error", "error": "http_429"}, {"status": "pending"}, {"status": "error", "error": "http_500"}, OK])
        t("讀取遇到暫時錯誤繼續讀，不重問", st == {"gemini_web": "done"} and [c[0] for c in calls] == ["send"] + ["read"] * 4)
        st, out, calls, _ = go("i", [SENT, *[{"status": "error", "error": "x"}] * 3, SENT, OK])
        t("連續三次讀不到才問下一格", st == {"gemini_web": "done"} and [c[0] for c in calls].count("send") == 2)
        BLIND = {"status": "error", "error": "未產生結果"}
        st, out, calls, notes = go("i6", [SENT, *[BLIND] * 3, NOT, SENT, DEAD, OK])
        t("讀不到的那格不算沒有審查：別格都不成就回頭再讀", st["gemini_web"] == "done" and calls[-1][2] == calls[0][3] and not list(out.glob("*.pending")) and not (out / "gemini_web.failed").exists())
        st, out, calls, notes = go("i7", [SENT, *[BLIND] * 3, NOT, SENT, DEAD, *[BLIND] * 2], minutes=11)
        t("到期限還讀不到：留待收，不寫成沒有審查", st["gemini_web"] == "pending" and (out / "gemini_web.pending").is_file() and not (out / "gemini_web.failed").exists() and any("不等於沒有" in x for x in notes))
        st, _, calls, _ = go("i7", [OK], resume=True, out=out)
        t("之後續接：讀回原對話就收下，不重送", st["gemini_web"] == "done" and [c[0] for c in calls] == ["read"])
        t("回頭再讀給足判定卡死的時間", int(calls[0][calls[0].index("--wait-min") + 1]) >= 3)
        both_pending = lambda o: sorted(p.name for p in o.glob("*.pending"))  # noqa: E731
        st, out, calls, notes = go("i10", [SENT, *[BLIND] * 3, NOT, NOT, *[BLIND] * 2], minutes=9)
        t("Gemini 還沒讀到、GPT 確定沒送出：只有 GPT 標沒有審查", st == {"gemini_web": "pending", "chatgpt": "failed"} and both_pending(out) == ["gemini_web.pending"])
        st, _, calls, _ = go("i10", [DEAD], resume=True, out=out)
        t("續接後確認真的沒有回覆：改標沒有審查，不會永遠待收", st["gemini_web"] == "failed" and not both_pending(out) and "只剩題目" in (out / "gemini_web.failed").read_text(encoding="utf-8"))
        st, _, calls, _ = go("i10", [], resume=True, out=out)
        t("確認沒有之後再續接：不再呼叫", st == {"gemini_web": "failed", "chatgpt": "failed"} and not calls)
        st, out, calls, _ = go("i11", [SENT, *[BLIND] * 3, NOT, SENT, *[BLIND] * 4], minutes=11)
        t("兩家都還沒讀到：兩家都留待收，不寫沒有審查", st == {"gemini_web": "pending", "chatgpt": "pending"} and len(both_pending(out)) == 2 and not list(out.glob("*.failed")))
        st, _, calls, notes = go("i11", [BLIND, OK], resume=True, out=out)
        t("續接讀到其中一家就收：另一家不算沒有審查，也不再等", st == {"chatgpt": "done"} and not both_pending(out) and not list(out.glob("*.failed")) and any("不再等" in x for x in notes))
        st, out, calls, _ = go("i12", [SENT, *[BLIND] * 3, NOT, USAGE, *[BLIND] * 2], minutes=9)
        t("後面那家是工具錯：前面沒讀到的還留著", st == {"gemini_web": "pending", "chatgpt": "error"} and both_pending(out) == ["gemini_web.pending"])
        st, _, calls, _ = go("i12", [OK], resume=True, out=out)
        t("工具錯之後續接：仍讀回前面那格，GPT 仍標工具錯", st == {"gemini_web": "done", "chatgpt": "error"} and [c[0] for c in calls] == ["read"])
        st, out, calls, _ = go("i8", [SENT, {"status": "handoff"}, SENT, DEAD, OK])
        t("送了才要求登入：跳過同一站，之後仍回來讀", st["gemini_web"] == "done" and does(calls)[2][1] == "chatgpt")
        st, out, calls, notes = go("i13", [SENT, {"status": "handoff"}, NOT, {"status": "handoff"}])
        t("一直要登入：只回頭讀一次就停，請使用者處理，留待收", st == {"gemini_web": "pending", "chatgpt": "failed"} and len(calls) == 4 and any("請使用者" in x and "--out" in x for x in notes))
        GONE = {"status": "error", "usage_error": True, "error": "找不到 web-consult 技能"}
        st, out, calls, _ = go("i14", [SENT, {"status": "pending"}], minutes=1)
        st, _, calls, notes = go("i14", [GONE], resume=True, out=out)
        t("續接時工具壞了：不當成沒送過，也不問別家", st == {"gemini_web": "pending"} and [c[0] for c in calls] == ["read"] and any("修好後" in x for x in notes))
        st, _, calls, _ = go("i14", [OK], resume=True, out=out)
        t("工具修好後續接：收得回原回覆", st == {"gemini_web": "done"} and [c[0] for c in calls] == ["read"])
        st, out, calls, _ = go("i15", [SENT, *[BLIND] * 3, NOT, SENT, DEAD, GONE])
        t("回頭讀時工具壞了：留待收", st["gemini_web"] == "pending" and (out / "gemini_web.pending").is_file() and not (out / "gemini_web.failed").exists())
        st, out, calls, _ = go("i9", [NOT, NOT, SENT, *[BLIND] * 12, OK])
        t("最後一格讀不到：一直讀到期限", st["chatgpt"] == "done")
        SLOW = {"status": "error", "error": "http_429"}
        st, out, calls, _ = go("i2", [NOT, NOT, SENT, *[SLOW] * 12, OK])
        t("網站限流：多等幾次再讀，不放棄", st["chatgpt"] == "done")
        st, out, calls, _ = go("i16", [SENT, *[SLOW] * 6, OK])
        t("後面還有別的格時也一樣：限流不急著換", st == {"gemini_web": "done"} and [c[0] for c in calls].count("send") == 1)
        TWO = {"status": "send_uncertain", "error": "sent_message_ambiguous"}
        st, out, calls, _ = go("i17", [LOST, TWO, TWO, TWO, SENT, OK])
        t("對帳找到兩則一樣的：不當成沒送出，再讀幾次才問下一格", st == {"gemini_web": "done"} and [c[0] for c in calls] == ["send", *["read"] * 3, "send", "read"])
        st, out, calls, notes = go("quota", [{**NOT}, NOT, {**SENT, "quota": "額度 12/27 恢復", "effort": "instant"}, OK])
        blind = go("quota2", [NOT, NOT, {**SENT, "quota": "額度 12/27 恢復", "effort": "unknown"}, OK])[3]
        t("GPT 額度用完仍送出時，說明是哪個模式回的，沒看到就照實說", st["chatgpt"] == "done" and any("instant" in x and "12/27" in x for x in notes) and any("沒看到用哪個模式" in x for x in blind))
        (d / "other").mkdir()
        mine, theirs = (go("same", [SENT, OK], out=x / "same")[2][0][3] for x in (d, d / "other"))
        t("別的專案用同名的回程目錄：主題名不同", mine != theirs and mine.startswith("sle-same-") and theirs.startswith("sle-same-"))
        WAIT = {"status": "pending", "doing": "讀檔中"}
        st, out, calls, notes = go("i3", [SENT, *[WAIT] * 20, SENT, OK])
        t("寫超過 20 分鐘就問下一格，原對話留著", st == {"gemini_web": "done"} and [c[0] for c in calls].count("send") == 2 and any("還在寫" in x for x in notes))
        st, out, calls, _ = go("i4", [NOT, NOT, SENT, *[WAIT] * 30, OK])
        t("最後一格沒有下一家：一直等到寫完或期限", st["chatgpt"] == "done")
        st, out, _, _ = go("i5", [SENT, {**OK, "human_turns": ["x"]}])
        t("對話裡有人插話：標待核", st == {"gemini_web": "partial"} and (out / "gemini_web.md").is_file())
        st, out, calls, notes = go("j", [SENT, {"status": "pending"}], minutes=1)
        t("期限到還在寫：留待收、不問別家", st == {"gemini_web": "pending"} and (out / "gemini_web.pending").is_file() and any("續收" in x for x in notes) and any("接手" in x and "app/aaaaaaaa" in x for x in notes))
        topic = calls[0][3]
        st, _, calls, _ = go("j", [OK], resume=True, out=out)
        t("續接：只讀原對話，不重送", st == {"gemini_web": "done"} and [c[0] for c in calls] == ["read"] and calls[0][2] == topic)
        st, _, calls, _ = go("j", [], resume=True, out=out)
        t("已收件再續接：不再呼叫", st == {"gemini_web": "done"} and not calls)
        st, out, calls, _ = go("k", [SENT, {"status": "pending"}], minutes=1)
        st, _, calls, _ = go("k", [DEAD, SENT, OK], resume=True, out=out)
        t("續接時才發現卡死：接著問下一格", st == {"gemini_web": "done"} and [c[0] for c in calls] == ["read", "send", "read"])
        st, out, calls, notes = go("l", [NOT, NOT, NOT])
        t("每一格都不成：標沒有審查，給人工接手的位置", st == {"gemini_web": "failed", "chatgpt": "failed"} and any("接手" in x and "web-material" in x for x in notes))
        st, out, _, notes = go("l2", [SENT, DEAD, SENT, DEAD, SENT, {"status": "gen_error"}])
        t("人工接手附上問過的對話網址", any("接手" in x and "app/aaaaaaaa" in x for x in notes))
        strict = {"gemini_web": {"model": "Neon", "effort": "medium", "selection": "require"}}
        BADMODE = {"status": "selector_missing", "phase": "before_send", "error": "web_model_unverified:model_unavailable"}
        st, out, calls, notes = go("m", [BADMODE], prefs=strict)
        t("嚴格指定選不到：不送、不換家，也不教人手動送", st == {"gemini_web": "error"} and len(calls) == 1 and not any("開新對話" in x for x in notes))
        st, out, calls, _ = go("n", [SENT, CANNED], prefs=strict)
        t("嚴格指定時拒答也不換模式、不換家", st == {"gemini_web": "failed"} and [c[0] for c in calls] == ["send", "read"])
        prefer = {"gemini_web": {"model": "Neon", "effort": "medium"}}
        st, out, calls, _ = go("q5", [BADMODE], prefs=prefer, later=[both, *[{**both, "consent": {"web_transfer": "deny"}}] * 3])
        t("選模式失敗時使用者撤回同意：不改用別的模式送出", len(calls) == 1 and st == {"gemini_web": "failed", "chatgpt": "failed"})
        st, out, _, _ = go("q6", [], prefs=prefer, minutes=0)
        st, _, calls, _ = go("q6", [BADMODE], resume=True, out=out, prefs={"gemini_web": {"model": "Neon", "effort": "high", "selection": "require"}})
        t("續接前改成嚴格指定別的強度：照新強度送，選不到就停", st == {"gemini_web": "error"} and len(calls) == 1 and calls[0][calls[0].index("--web-effort") + 1] == "high")
        st, out, calls, _ = go("w1", [SENT, *[{"status": "error", "error": "x"}] * 3, NOT, SENT, *[{"status": "error", "error": "x"}] * 4], minutes=11)
        for f in out.glob("*.pending"):
            f.unlink()  # 寫完正本、還沒寫各席狀態檔時中斷
        (out / "chatgpt.failed").write_text("舊的", encoding="utf-8")
        st, _, calls, _ = go("w1", [OK], resume=True, out=out)
        t("狀態檔寫到一半中斷：照正本接續，不重送、不漏讀", st == {"gemini_web": "done"} and [c[0] for c in calls] == ["read"] and not list(out.glob("*.failed")))
        _, _, _, notes = go("o2", [{**BADMODE, "draft_saved": "D.txt"}, SENT, OK], prefs={"gemini_web": {"model": "Old", "effort": "medium"}})
        t("換模式重送前清掉的草稿：照樣說存在哪", any("D.txt" in x for x in notes))
        st, out, calls, notes = go("o", [BADMODE, SENT, OK], prefs={"gemini_web": {"model": "Old", "effort": "medium"}})
        _, _, spared, _ = go("o3", [SENT, CANNED, BADMODE, SENT, OK], prefs=prefer)
        t("備用模式選不到：問下一家，不回頭問剛拒答的模式", [c[:2] for c in does(spared) if c[0] == "send"] == [("send", "gemini"), ("send", "gemini"), ("send", "chatgpt")] and ("send", "gemini", "") not in does(spared))
        t("一般偏好改名：同一格改用網頁目前的模式", st == {"gemini_web": "done"} and does(calls)[1] == ("send", "gemini", "") and any("選不到" in x for x in notes))
        st, out, calls, _ = go("m2", [SENT, OK], prefs={"gemini_web": {"model": "Neon", "effort": "medium"}, "chatgpt": {"model": "G", "effort": "high", "selection": "require"}})
        t("只嚴格指定 GPT：排在前面的 Gemini 照問", st == {"gemini_web": "done"} and does(calls)[0] == ("send", "gemini", "Neon"))
        deny = {**both, "consent": {"web_transfer": "deny"}}
        st, out, calls, _ = go("p", [], policy=deny)
        t("未同意外送：完全不呼叫", st == {} and not calls)
        st, out, calls, notes = go("q4", [SENT, DEAD], later=[both, deny, deny])
        t("撤回同意後：只給舊對話網址，不教人另外送出", any("接手" in x and "app/aaaaaaaa" in x for x in notes) and not any("開新對話" in x for x in notes))
        st, out, calls, _ = go("q", [NOT], later=[both, deny, deny])
        t("派席途中撤回同意：後面都不送", st == {"gemini_web": "failed", "chatgpt": "failed"} and len(calls) == 1)
        st, out, calls, _ = go("only", [SENT, OK], only=["chatgpt"], prefs={"gemini_web": {"model": "Neon", "effort": "medium", "selection": "require"}})
        t("--only chatgpt：只問 GPT，不受 Gemini 的嚴格指定影響", st == {"chatgpt": "done"} and does(calls)[0][1] == "chatgpt")
        off = {**both, "council": {"seats": {"gemini_web": {"enabled": False}}}}
        st, out, calls, _ = go("q2", [NOT, SENT, OK], later=[both, off, off])
        t("派席途中只停用 Gemini：跳過它，照樣問 GPT", st == {"gemini_web": "failed", "chatgpt": "done"} and does(calls)[1][1] == "chatgpt")
        st, out, calls, _ = go("q3", [SENT, {"status": "pending"}], minutes=1, prefs={"gemini_web": {"model": "Neon", "effort": "medium"}})
        st, _, calls, _ = go("q3", [DEAD], resume=True, out=out, prefs={"gemini_web": {"model": "Neon", "effort": "medium", "selection": "require"}})
        t("續接前改成只用某個模式：不再往別的格送", st["gemini_web"] == "failed" and [c[0] for c in calls] == ["read"])
        st, out, calls, _ = go("r", [SENT, OK], policy={**both, "council": {"seats": {"gemini_web": {"enabled": False}}}})
        t("Gemini 停用：直接問 GPT", st == {"chatgpt": "done"} and does(calls)[0][1] == "chatgpt")
        st, out, calls, _ = go("s", [SENT, OK], material={**mat, "attachments": []})
        t("沒有附件：不派 Gemini，問 GPT", st == {"chatgpt": "done"})
        st, out, calls, _ = go("u", [], material={**mat, "attachments": [], "untracked_excluded": ["own/name:n.txt"]})
        t("只有被預設排除的新檔：不派並指向旗標", not calls and "--include-untracked" in (out / "gemini_web.error").read_text(encoding="utf-8"))
        st, out, calls, _ = go("v", [SENT, OK], material={**mat, "untracked_excluded": ["own/name:p.png"], "attachments": [dict(mat["attachments"][0], name="x.files.txt")]}, include=True)
        t("範圍裡有未追蹤圖片時照樣派出", st == {"gemini_web": "done"})
        st, out, calls, _ = go("w", [], material={**mat, "attachments": [dict(mat["attachments"][0], bytes=BUDGET + 1)]})
        t("附件超過上限：不派並說明", not calls and st == {"gemini_web": "error"} and "上限" in (out / "gemini_web.error").read_text(encoding="utf-8"))
        st, out, calls, _ = go("x", [], material={**mat, "error": "查不到"})
        t("材料前置失敗：不派", not calls and st == {"gemini_web": "error"})
        att.write_bytes(b"DIFF")
        st, out, calls, _ = go("y", [])
        t("附件被改過：不送", not calls and st == {"gemini_web": "error"})
        att.unlink()
        st, out, calls, _ = go("y2", [])
        t("附件不見了：不送，記工具錯", not calls and st == {"gemini_web": "error"})
        att.write_bytes(b"diff")
        st, out, _, notes = go("z", [SENT, {"status": "ok", "reply_text": "缺少證據，請提供 a.py"}])
        st2, _, calls, _ = go("z", [], resume=True, out=out)
        t("回覆提到缺件：標待核並留原文，續接仍待核", st == st2 == {"gemini_web": "partial"} and not calls and (out / "gemini_web.md").is_file())
        _, out, _, notes = go("drift", [SENT, OK], kind="drift")
        t("漂移席標明本機清單未附", "incomplete-verification" in (out / "gemini_web.context.md").read_text(encoding="utf-8") and any("本機席補查" in x for x in notes)
          and not json.loads((out / "web-material.json").read_text(encoding="utf-8"))["local_inventory_included"])
        for seat in WEB_SEATS:
            code = {}
            st, out, calls, _ = go("only-" + seat, [SENT, {"status": "ok", "reply_text": "SLE-假的"}], check=seat)
            real = (out / "receipt.txt").read_text(encoding="ascii")
            wrong = check_reply(out, seat, st)
            (out / f"{seat}.md").write_text(real, encoding="utf-8")
            t("收發驗收只問該席，識別碼不在題目裡，抄對才算過 " + seat, len(calls) == 2 and does(calls)[0][1] == SITE[seat]
              and real not in (out / f"{seat}.context.md").read_text(encoding="utf-8") and not wrong and check_reply(out, seat, st))
        # 舊版派出的
        web = d / ".rsx/run/council/web"
        web.mkdir(parents=True)
        (web / "review-abc123abc123.json").write_text(json.dumps({"conv_url": "https://gemini.google.com/app/bbbbbbbb"}))
        old = lambda did: lambda o: (o / "gemini_web.pending").write_text(json.dumps({"dispatch_id": did, "cwd": str(d)}))  # noqa: E731
        st, out, calls, _ = go("old1", [OK], resume=True, setup=old("review-abc123abc123"))
        t("舊版派出的：用對話網址讀回，標待核", st == {"gemini_web": "partial"} and calls[0][:3] == ("read", "--conv", "https://gemini.google.com/app/bbbbbbbb"))
        st, out, calls, _ = go("old2", [], resume=True, setup=old("review-none00000000"))
        t("舊版派出的沒有網址：留待核", st == {"gemini_web": "pending"} and not calls)
        st, out, calls, _ = go("old3", [DEAD], resume=True, setup=old("review-abc123abc123"))
        t("舊版派出的已卡死：標沒有審查", st == {"gemini_web": "failed"})
        for n, bad in enumerate(({"status": "error", "error": "http_429"}, {"status": "handoff"}, {"status": "send_uncertain"}, {"status": "pending"})):
            st, out, calls, _ = go(f"old4-{n}", [bad], resume=True, setup=old("review-abc123abc123"))
            t(f"舊版派出的這次讀不到（{bad['status']}）：留待核，不說對方沒回", st == {"gemini_web": "pending"} and (out / "gemini_web.pending").is_file())
        st, out, calls, _ = go("old5", [CANNED], resume=True, setup=old("review-abc123abc123"))
        t("舊版派出的只回罐頭拒答：不當審查收下", st == {"gemini_web": "failed"} and not (out / "gemini_web.md").exists())
        for n, meta in enumerate(({"dispatch_id": "../../x", "cwd": str(d)}, {"dispatch_id": "review-abc123abc123", "cwd": str(d / "別的專案")})):
            st, out, calls, _ = go(f"old6-{n}", [], resume=True, setup=lambda o: (o / "gemini_web.pending").write_text(json.dumps(meta)))
            t(f"舊版派出的編號不對或屬於別的專案：不讀（{n}）", st == {"gemini_web": "pending"} and not calls)
        # 停下之後續接，不能改口叫人另外送出
        told_send = lambda notes: any("開新對話" in x for x in notes)  # noqa: E731

        def spoil(res):
            def run():
                att.write_bytes(b"DIFF")
                return res
            return run
        st, out, calls, n1 = go("h1", [SENT, spoil(DEAD)])
        st, _, calls, n2 = go("h1", [], resume=True, out=out)
        t("附件中途被改：不再送，續接也不教人另外送", not calls and not told_send(n1 + n2) and any("不要另外送出" in x for x in n2))
        att.write_bytes(b"diff")
        st, _, calls, n3 = go("h1", [], resume=True, out=out)
        t("附件改回來也一樣：停過就不改口", not calls and not told_send(n3))
        st, out, _, _ = go("h2", [], prefs=prefer, minutes=0)
        other = {"gemini_web": {"model": "Carbon", "effort": "medium", "selection": "require"}}
        for i in (1, 2):
            st, _, calls, notes = go("h2", [], resume=True, out=out, prefs=other)
            t(f"改成只用別的模式後續接：不送，也不教人另外送（第 {i} 次）", not calls and not told_send(notes))
        st, out, _, n1 = go("h3", [NOT, NOT, NOT])
        st, _, _, n2 = go("h3", [], resume=True, out=out, policy=off)
        t("之後停用 Gemini：接手指示只剩 GPT", any("gemini_web.context.md" in x for x in n1) and any("chatgpt.context.md" in x and "gemini_web.context.md" not in x for x in n2))
        att.write_bytes(b"DIFF")
        t("都問完後附件才被改：續接不教人拿改過的附件去送", not told_send(go("h3", [], resume=True, out=out)[3]))
        att.write_bytes(b"diff")
        t("之後附件改回來：也不改口", not told_send(go("h3", [], resume=True, out=out)[3]))
        st, out, _, _ = go("h4", [NOT, NOT, NOT], prefs=prefer)
        n1 = go("h4", [], resume=True, out=out, prefs={"gemini_web": {**prefer["gemini_web"], "selection": "require"}})[3]
        t("都問完後改成只用某個模式：不教人用別的模式另外送", not told_send(n1))
        st, out, calls, _ = go("h5", [spoil(BADMODE)], prefs=prefer)
        t("選模式失敗那段時間附件被改：不改用別的模式送出", len(calls) == 1 and st == {"gemini_web": "error"})
        att.write_bytes(b"diff")
        (d / "cut").mkdir()
        with patch("os.replace", side_effect=OSError):
            try:
                _keep(d / "cut", "gemini_web", "缺少證據", [])
            except OSError:
                pass
        t("收件寫到一半中斷：待核已先標好，正文還沒放", (d / "cut/gemini_web.partial").is_file() and not (d / "cut/gemini_web.md").exists())
        st, out, calls, _ = go("s2", [], material={**mat, "attachments": []}, prefs=strict)
        t("只准用 Gemini 又沒有附件：記工具錯，不會無聲消失", st == {"gemini_web": "error"} and (out / "gemini_web.error").is_file() and not calls)
        st, out, calls, _ = go("gpt-short", [SENT, {"status": "ok", "reply_text": "我讀完了，改得很好。"}], only=["chatgpt"])
        t("GPT 的短回覆不當成罐頭拒答", st == {"chatgpt": "done"})
        st, out, calls, _ = go("k1", [SENT, {"status": "pending"}], minutes=1)
        (out / "gemini_web.partial").write_text("{}", encoding="utf-8")
        st, _, calls, _ = go("k1", [{"status": "ok", "reply_text": "缺少證據"}], resume=True, out=out)
        t("收到一半中斷（只標了待核、正文還沒放）：重讀，仍標待核", st == {"gemini_web": "partial"} and [c[0] for c in calls] == ["read"])
        (out / "chatgpt.pending").write_text("舊的", encoding="utf-8")
        go("k1", [], resume=True, out=out)
        t("收下後中斷，別家的待收沒清掉：續接時清掉", not list(out.glob("*.pending")))
        st, out, calls, _ = go("late", [], resume=True)
        t("原本沒派網頁的任務，續接不新增", st == {} and not calls)


def _ladder_cases() -> bool:
    from unittest.mock import patch
    pref = {"gemini_web": {"model": "Neon", "effort": "medium"}, "chatgpt": {"model": "G", "effort": "high"}}
    with patch.dict(globals(), web_model=lambda s: pref.get(s, {})):
        usual = [(x["seat"], x["model"]) for x in ladder(list(WEB_SEATS))]
        now_mode = [(x["seat"], x["model"]) for x in ladder(list(WEB_SEATS), ["gemini_web"])]
    with patch.dict(globals(), web_model=lambda s: {**pref[s], "selection": "require"}):
        strict = ladder(list(WEB_SEATS), ["gemini_web"])
    with patch.dict(globals(), web_model=lambda s: {}):
        plain = [(x["seat"], x["model"]) for x in ladder(list(WEB_SEATS))]
    return (usual == [("gemini_web", "Neon"), ("gemini_web", SPARE["gemini_web"][0]["model"]), ("chatgpt", "G")] and now_mode[0] == ("gemini_web", None)
            and _bad_effort() and _spare_cases() and [(x["seat"], x["model"], x.get("must")) for x in strict] == [("gemini_web", "Neon", True)] and plain[0] == ("gemini_web", None) and plain[-1] == ("chatgpt", None))


def _spare_cases() -> bool:
    """備用模式照使用者的設定檔走：順序、強度、關掉、兩家都能設；寫錯當場說看不懂。"""
    import tempfile
    from unittest.mock import patch
    pick = lambda: [(x["seat"], x["model"], x["effort"]) for x in ladder(list(WEB_SEATS))]  # noqa: E731
    neon, high, low = {"model": "Neon", "effort": "medium"}, {"model": "Hydrogen", "effort": "high"}, {"model": "Carbon", "effort": "low"}
    first, gpt = ("gemini_web", "Neon", "medium"), ("chatgpt", None, None)
    good = [({"gemini_web": neon}, [first, ("gemini_web", "Hydrogen", "high"), gpt]),
            ({"gemini_web": {**neon, "spare": [low, high]}}, [first, ("gemini_web", "Carbon", "low"), ("gemini_web", "Hydrogen", "high"), gpt]),
            ({"gemini_web": {**neon, "spare": []}}, [first, gpt]),
            ({"gemini_web": high}, [("gemini_web", "Hydrogen", "high"), gpt]),
            ({"gemini_web": {"spare": [low]}}, [("gemini_web", None, None), ("gemini_web", "Carbon", "low"), gpt]),
            ({"gemini_web": {**neon, "selection": "require", "spare": [low]}}, [first]),
            ({"gemini_web": {**neon, "spare": []}, "chatgpt": {"model": "G", "effort": "high", "spare": [{"model": "G", "effort": "instant"}]}},
             [first, ("chatgpt", "G", "high"), ("chatgpt", "G", "instant")])]
    bad = [{**neon, "spare": high}, {**neon, "spare": [{"model": "Hydrogen"}]}, {**neon, "spare": [{"model": "Hydrogen", "effort": "instant"}]}, {**neon, "spare": None},
           {**neon, "spare": [{**high, "selection": "require"}]}, {**neon, "spare": [{**high, "model": 123}]}, {**neon, "model": " "}, {**neon, "spares": []}, False, [], None]
    with tempfile.TemporaryDirectory() as d, patch("pathlib.Path.home", lambda: Path(d)):
        (Path(d) / ".sle").mkdir()
        put = lambda x: (Path(d) / ".sle/web-models.json").write_text(json.dumps(x), encoding="utf-8")  # noqa: E731
        for prefs, want in good:
            put(prefs)
            if pick() != want:
                return False
        for prefs in [*({"gemini_web": x} for x in bad), []]:
            put(prefs)
            try:
                pick()
                return False
            except ValueError:
                pass
    return True


def _bad_effort() -> bool:
    """instant 只有 GPT 有：Gemini 設了就當場說看不懂，不要送到一半才失敗。"""
    import tempfile
    from unittest.mock import patch
    with tempfile.TemporaryDirectory() as d, patch("pathlib.Path.home", lambda: Path(d)):
        (Path(d) / ".sle").mkdir()
        (Path(d) / ".sle/web-models.json").write_text(json.dumps({s: {"model": "M", "effort": "instant"} for s in WEB_SEATS}), encoding="utf-8")
        try:
            return web_model("chatgpt")["effort"] == "instant" and not web_model("gemini_web")
        except ValueError as e:
            return "gemini_web" in str(e)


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
                got[name] = consult(a, d, "read", "--topic", "T", timeout=2 if name == "slow" else 30)
            cli.unlink()
            got["gone"] = consult(a, d, "send", timeout=5)
        log = (d / "web.log").read_text(encoding="utf-8")
        yield "正常輸出照收，回覆本文不進紀錄", got["good"]["reply_text"] == "內容" and "內容" not in log and '"T"' in log
        yield "參數不合＝工具錯", got["usage"].get("usage_error") is True
        yield "程式中斷或逾時＝說不準", not any(k in got[x] for x in ("crash", "slow") for k in ("phase", "usage_error"))
        yield "找不到技能＝工具錯", got["gone"].get("usage_error") is True
