#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SLE 知識目錄：機械生成 `.rsx/notes/` 的 INDEX.md（知識）、ASSETS.md（可重用工具與文件）、DECISIONS.md（使用者定案），並提供檢索。

用法：
    python kb_index.py build  [--root <專案根>]          # 需要時才重建（簽章沒變就不讀檔）
    python kb_index.py build  --force                     # 無視快取全量重建
    python kb_index.py check  [--root <專案根>]          # 目錄過時 exit 1（不寫檔）
    python kb_index.py query  "<文字>" [--catalog index|assets|decisions] [-k 5]
                                                          # 連其他分支已提交、本工作樹沒有的卡一起比對，末行說明查詢範圍
    python kb_index.py --self-check

設計（change sle-native-knowledge-index）：
- 只掃固定來源（見 _sources），不走訪整個 repo；專案可在 `.rsx/sle.lock` 加平鋪鍵 `kb_index`／`kb_assets`／`kb_decisions`
  （分號分隔的相對 glob）擴充。跳出專案根的 glob 忽略。
- 非 hook 路徑的變動（shell、git、刪除、改名）靠「來源清單＋mtime＋大小」的簽章偵測；簽章沒變就不重讀任何來源檔，
  變了只重讀變動檔（快取在 `.rsx/run/kb-index/cache.json`，不進 git）。
- 一個寫入者：`O_EXCL` 鎖檔，搶不到就沿用現有目錄、不等待；輸出先寫暫存再 `os.replace`，內容相同不寫。
- 輸出沒有時間戳、排序固定：內容沒變就位元組不變，不製造 git 雜訊。三份目錄是可重建的衍生物，列是指針不是證據。
- 檢索用相對 idf（詞在越少列出現權重越高），門檻隨目錄大小縮放；研究專案原本的絕對 df 門檻在目錄長大後已失效。
只用標準函式庫。
"""
from __future__ import annotations

import argparse
import contextlib
import functools
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

NOTES = Path(".rsx/notes")
RUN = Path(".rsx/run/kb-index")
OUT = {"index": NOTES / "INDEX.md", "assets": NOTES / "ASSETS.md", "decisions": NOTES / "DECISIONS.md"}

# 知識入口一句話：sle_init 寫進 CLAUDE.md awareness 區塊與 AGENTS.md 標記區塊，唯一正本在這裡。
KB_ENTRY = ("專案知識入口在 `.rsx/notes/`：`INDEX.md` 記既有知識與研究成果，`ASSETS.md` 記可重用工具與產物，"
            "`DECISIONS.md` 記使用者決策；按任務需要 grep 相關目錄再讀原件，不要整份載入。目錄列只是指針，不是證據。")
KB_ENTRY_MARK = "`INDEX.md` 記既有知識"  # KB_ENTRY 的穩定片段：檔內有它就算已有入口句（措辭改了也不重複補）


def has_kb_entry(text: str) -> bool:
    """AGENTS.md 已有知識入口？只認 KB_ENTRY 的標記片段（關鍵字共現可能是否定或過時敘述，不可靠）。
    sle_init 補寫與知識鉤子開場補注共用這一個判斷，兩邊結果一致。"""
    return KB_ENTRY_MARK in text

TOOL_EXT = (".py", ".sh", ".ps1", ".js", ".mjs")
CARD_DIRS = (".rsx/findings", ".rsx/decisions", ".rsx/knowledge", ".rsx/literature", ".rsx/user-decisions")

_FM_RE = re.compile(r"\A﻿?---[ \t]*\r?\n(.*?)\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|\Z)", re.S)
_H1_RE = re.compile(r"^# +(.+)$", re.M)
_DOC_RE = re.compile(r'\A(?:\s*#[^\n]*\n)*\s*[rRuU]?("""|\'\'\')(.*?)\1', re.S)


# ---------- 來源 ----------

def find_root(start: Path | str | None) -> Path | None:
    """從 start 往上找含 `.rsx/sle.lock` 的目錄；找不到回 None。"""
    if not start:
        return None
    p = Path(start).resolve()
    for d in (p, *p.parents):
        if (d / ".rsx" / "sle.lock").is_file():
            return d
    return None


def _lock_keys(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        for line in (root / ".rsx" / "sle.lock").read_text(encoding="utf-8").splitlines():
            k, sep, v = line.partition(":")
            if sep and k.strip() and not line[:1].isspace():
                out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def _safe_globs(root: Path, raw: str) -> list[str]:
    """擴充 glob：相對、不可含 `..`、不可是絕對路徑。"""
    out = []
    for g in (x.strip() for x in (raw or "").split(";")):
        if g and not Path(g).is_absolute() and ".." not in Path(g).parts and not g.startswith(("/", "\\")):
            out.append(g)
    return out


def _sources(root: Path) -> dict[str, list[tuple[str, list[str], str]]]:
    """catalog -> [(段落標題, globs, 種類)]；種類：card_id（id 遞減）／card／exp／tool／doc。"""
    keys = _lock_keys(root)
    exp = ["experiments/*/EXP-*.md", ".rsx/experiments/*/EXP-*.md", "experiments/*/README.md", ".rsx/experiments/*/README.md"]
    ed = keys.get("experiments_dir", "").strip("/\\")
    if ed and _safe_globs(root, ed) and ed not in ("experiments", ".rsx/experiments"):
        exp = [f"{ed}/*/EXP-*.md", f"{ed}/*/README.md", *exp]
    index = [
        ("Findings（.rsx/findings）", [".rsx/findings/*.md"], "card_id"),
        ("ADR（.rsx/decisions）", [".rsx/decisions/*.md"], "card_id"),
        ("知識卡（.rsx/knowledge）", [".rsx/knowledge/*.md"], "card"),
        ("實驗（experiments）", exp, "exp"),
        ("文獻卡（.rsx/literature）", [".rsx/literature/*.md"], "card"),
        ("漂移掃描報告（.rsx/drift-hunts）", [".rsx/drift-hunts/*.md"], "doc"),
    ]
    if ext := _safe_globs(root, keys.get("kb_index", "")):
        index.append(("專案擴充", ext, "card"))
    tools = [f"{d}/*{e}" for d in ("scripts", "tools") for e in TOOL_EXT]
    assets = [("工具腳本", tools, "tool"), ("報告（reports/ 頂層）", ["reports/*"], "doc"), ("文件（docs/ 頂層）", ["docs/*"], "doc"),
              ("交接資料（reports/_handoff 第一層）", ["reports/_handoff/*"], "doc")]
    if ext := _safe_globs(root, keys.get("kb_assets", "")):
        assets.append(("專案擴充", ext, "tool"))
    decisions = [("使用者定案（.rsx/user-decisions）", [".rsx/user-decisions/*.md"], "card_date")]
    if ext := _safe_globs(root, keys.get("kb_decisions", "")):
        decisions.append(("專案擴充", ext, "card_date"))
    return {"index": index, "assets": assets, "decisions": decisions}


# 像金鑰的字串：已知前綴、全大寫英數的存取鍵、大小寫與數字混雜的長串、帶帳密的連線字串、PEM 起始。
# shortcut: 樣式偵測擋不住任意形式的秘密，只擋常見外形；秘密不該寫在文件標題，交接資料要保密就放進 .gitignore。
_KEYPATH = (r"(?:AKIA|ASIA)[A-Z0-9]{16}|AIza[-_A-Za-z0-9]{20,}|gh[pous]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|glpat-[-_A-Za-z0-9]{15,}"
            r"|xox[abpsr]-[-A-Za-z0-9]{10,}|ya29\.[-_A-Za-z0-9]{20,}"
            # sk／pk／rk 只認服務商實際發的外形：環境字樣之後有一段含數字的 16 個以上連續英數，或 sk- 接 32 個以上。
            # 「編號_pk_test_長描述」這種用底線分詞的資料夾名不算。
            r"|(?<![A-Za-z0-9])(?:sk|pk|rk)[-_](?:live|test|proj|ant|svcacct|or)[-_][-_A-Za-z0-9]*?(?=[A-Za-z]*\d)[A-Za-z0-9]{16,}"
            r"|(?<![A-Za-z0-9])sk-[A-Za-z0-9]{32,}")
_KEYPATH_RE = re.compile(_KEYPATH)  # 路徑用最窄的這組：資料夾名常是「編號_描述」，sk_／pk_ 開頭的長描述不是金鑰
_KEYMARK = (_KEYPATH + r"|(?<![A-Za-z0-9])(?:sk|pk|rk)[-_][-_A-Za-z0-9]{16,}"
            r"|://[^/\s:@]+:[^/\s@]+@|-----BEGIN ")
_KEYMARK_RE = re.compile(_KEYMARK)  # 特徵明確的外形：卡片標題用這個（具名卡常是大小寫混雜的長詞，不能用下面的泛用規則）
_KEYLIKE_RE = re.compile(
    _KEYMARK +
    r"|(?<![A-Za-z0-9])(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{20,}(?![A-Za-z0-9])"
    r"|(?<![A-Za-z0-9+/=])(?=(?:[A-Za-z0-9+/=]*\d){3})(?=[A-Za-z0-9+/=]*[a-z])(?=[A-Za-z0-9+/=]*[A-Z])[A-Za-z0-9+/=]{32,}")
_SENSITIVE_RE = re.compile(r"(secret|credential|token|passw|\.env$|\.env\.|\.pem$|\.key$|id_rsa)", re.IGNORECASE)


@functools.lru_cache(maxsize=None)
def _real(p: Path) -> Path:
    """實際路徑。Windows 上 resolve 很慢（每次兩個系統呼叫），同一次 ensure 內同一路徑只解析一次；ensure 開頭清空，連結改了下一次就看得到。"""
    return p.resolve()


def inside(root: Path, p: Path) -> bool:
    """實際路徑（解析所有連結，含父目錄）在專案根內才 True。讀寫目錄、快取、鎖、狀態檔前都用這一個判準。"""
    try:
        _real(p).relative_to(_real(root))
        return True
    except (OSError, ValueError):
        return False


def _is_output(root: Path, p: Path) -> bool:
    """三份目錄自己不能被擴充 glob 收成來源（否則自引用、每次都重建）。"""
    try:
        return _real(p) in {_real(root / f) for f in OUT.values()}
    except OSError:
        return True


def _unsafe(root: Path, p: Path) -> bool:
    """擴充 glob 是專案自己寫的：仍要擋連結跳出專案根、`.rsx/run` 執行期檔與敏感檔名（Q6：目錄隨專案同步）。"""
    try:
        rel = _real(p).relative_to(_real(root)).as_posix()
    except (OSError, ValueError):
        return True
    return (rel == ".rsx/run" or rel.startswith(".rsx/run/")
            or bool(_SENSITIVE_RE.search(p.name)) or bool(_SENSITIVE_RE.search(rel.rsplit("/", 1)[-1]))
            or bool(_KEYPATH_RE.search(rel)))  # 路徑本身帶金鑰外形的不列（標題退回檔名時才不會把它寫進目錄）


def _skip(p: Path, kind: str) -> bool:
    n = p.name
    if n.startswith(".") or n == ".gitkeep":
        return True
    if kind == "tool":
        return n.startswith(("test_", "_")) or n == "__init__.py" or not p.is_file()
    if kind == "doc":
        return n.endswith(".json")
    return not p.is_file() or n.startswith("_")


def _expand(root: Path, sources) -> list[tuple[str, str, Path]]:
    """回傳 [(catalog, 段落序號, kind, path)]，實驗目錄一個只收一筆（EXP 卡優先）。"""
    out, seen = [], set()
    for cat, secs in sources.items():
        for si, (_title, globs, kind) in enumerate(secs):
            exp_dirs: set[Path] = set()
            for g in globs:
                for p in sorted(root.glob(g)):
                    if _skip(p, kind) or (cat, p) in seen or _unsafe(root, p) or _is_output(root, p):
                        continue
                    if kind == "exp":
                        if p.parent in exp_dirs or p.parent.name.startswith("."):
                            continue
                        if p.name != "README.md" and not re.fullmatch(r"EXP-\d+", p.stem):
                            continue
                        exp_dirs.add(p.parent)
                    seen.add((cat, p))
                    out.append((cat, si, kind, p))
    ignored = _git_ignored(root, [p for *_r, p in out])
    out = [t for t in out if t[3] not in ignored]
    _prefetch_dirs(root, [p for *_r, p in out if p.is_dir()])
    return out


class IgnoreUnverified(Exception):
    """git 專案裡 gitignore 查不出來（逾時、git 起不來、壞掉）：不能當作沒有排除，呼叫端要失敗關閉。"""


def _in_git(root: Path) -> bool:
    """根或任一上層有 .git（gitfile，或含 HEAD 的目錄），與 git 自身語意一致：沒有 HEAD 的雜散 .git 目錄（如 C:\\.git）git 自己也不認。"""
    return any((d / ".git").is_file() or (d / ".git" / "HEAD").exists() for d in (root, *root.parents))


def _git_ignored(root: Path, paths: list[Path]) -> set[Path]:
    """被 .gitignore 排除的來源不進目錄（本機私有檔）。不是 git 專案就不過濾；git 專案內查不出來拋 IgnoreUnverified。"""
    if not paths:
        return set()
    rr = _real(root)
    pairs = []
    for p in paths:
        raw = p.relative_to(root).as_posix()
        try:
            real = _real(p).relative_to(rr).as_posix()
        except (OSError, ValueError):
            real = raw
        pairs.append((p, raw, real))
    asked = sorted({x for _p, a, b in pairs for x in (a, b)})
    in_git = _in_git(root)
    try:
        r = subprocess.run(["git", "-C", str(root), "check-ignore", "-z", "--stdin"], input="\0".join(asked).encode("utf-8"),
                           capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as e:
        if in_git:
            raise IgnoreUnverified(str(e)) from e
        return set()
    if r.returncode in (0, 1):
        hit = {x for x in r.stdout.decode("utf-8", "replace").split("\0") if x}
        return {p for p, a, b in pairs if a in hit or b in hit}
    if not in_git:
        return set()  # 不是 git 專案：沒有 gitignore 可依
    out, answered = set(), False
    for p, a, b in pairs:  # 批次出錯（例如路徑穿過連結）：逐檔問；個別檔回 0／1 以外當作被排除，逾時或起不來整批無法核實
        for x in {a, b}:
            try:
                rc = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", "--", x], capture_output=True, timeout=10).returncode
            except (OSError, subprocess.SubprocessError) as e:
                raise IgnoreUnverified(str(e)) from e
            answered |= rc in (0, 1)
            if rc != 1:
                out.add(p)
                break
    if not answered:
        raise IgnoreUnverified("git check-ignore 全部回非 0／1")  # git 整個壞掉（例如 dubious ownership）
    return out


# ---------- 解析 ----------

def parse_frontmatter(text: str) -> tuple[dict, str]:
    """極簡 frontmatter：頂層 `key: value`、行內 `[a, b]`、區塊 `- a` 清單。回 (欄位, 錯誤)。重複鍵算錯。"""
    m = _FM_RE.match(text)
    if not m:
        return {}, ""
    out: dict = {}
    cur = None
    for line in m.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[:1] in " \t" or line.startswith("- "):
            s = line.strip()
            if cur is not None and s.startswith("- "):
                if not isinstance(out[cur], list):
                    out[cur] = []
                out[cur].append(_scalar(s[2:]))
            continue
        k, sep, v = line.partition(":")
        if not sep:
            return out, f"無法解析的行：{line[:60]}"
        k = k.strip()
        if k in out:
            return out, f"重複鍵：{k}"
        v = v.split("  #", 1)[0].strip()
        if v.startswith("[") and v.endswith("]"):
            out[k] = [_scalar(x) for x in v[1:-1].split(",") if x.strip()]
        else:
            out[k] = _scalar(v)
        cur = k
    return out, ""


def _scalar(v: str) -> str:
    v = v.strip().strip('"').strip("'")
    return "" if v.lower() in ("null", "~", "none") else v  # YAML 空值；當成卡號會造出假的取代環路


def _as_list(v) -> list[str]:
    if v in (None, ""):
        return []
    return [x for x in (v if isinstance(v, list) else [v]) if x]


def norm_id(v: str) -> str:
    return re.sub(r"^([A-Z]+)-(\d+)$", r"\1\2", str(v).strip().upper())


def _text(p: Path, limit: int = 200_000) -> str:
    try:
        with p.open("r", encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def _first_doc_line(p: Path) -> str:
    text = _text(p, 20_000)
    if p.suffix == ".py":
        m = _DOC_RE.match(text)
        body = m.group(2) if m else ""
    else:
        body = "\n".join(l.lstrip("#/ ").strip() for l in text.splitlines()[:6]
                         if l.lstrip().startswith(("#", "//")) and not l.startswith("#!"))
    return next((l.strip() for l in body.splitlines() if l.strip()), "").replace("|", "／")[:110]


def _doc_title(p: Path, root: Path | None = None) -> str:
    if p.is_dir():
        docs = _dir_docs(p, root) if root else []
        # 集合的標題先信入口；沒有入口就借第一份並標明是幾份的合集，內容詞還在、也看得出不是單篇。
        entry = ("readme.md", "index.md", "index.html")
        if root and p.name == "_handoff" and p.parent.name == "reports" and _real(p.parent.parent) == _real(root):
            return "交接資料（各項見下方逐列）"  # 逐項另列（見 _sources），這一列不借任何一份的題名
        for f in sorted(docs, key=lambda f: f.name.lower() not in entry):  # 穩定排序：入口在前，其餘照原順序
            if title := _doc_title(f):
                if f.name.lower() in entry:
                    return title
                return title if len(docs) == 1 else f"{title}（等 {len(docs)} 份）"
        return ""
    if p.suffix == ".md":
        m = _H1_RE.search(_FM_RE.sub("", _text(p, 20_000), count=1))
    elif p.suffix in (".html", ".htm"):
        m = re.search(r"<title>(.*?)</title>", _text(p, 20_000), re.S | re.I)
    else:
        return ""
    title = re.sub(r"\s+", " ", m.group(1)).strip().replace("|", "／") if m else ""
    return "" if _KEYLIKE_RE.search(title) else title[:110]  # 標題會寫進目錄：截斷前先看，像金鑰的不抄，列退回檔名


def _read_entry(root: Path, kind: str, p: Path) -> dict:
    rel = p.relative_to(root).as_posix()
    if kind == "tool":
        return {"rel": rel, "name": p.name, "desc": _first_doc_line(p)}
    if kind == "doc":
        return {"rel": rel + ("/" if p.is_dir() else ""), "name": p.name, "desc": _doc_title(p, root) or p.stem}
    return _card_entry(rel, p.parent.name if p.name == "README.md" else p.stem, _text(p))


def _card_entry(rel: str, fallback: str, text: str) -> dict:
    fm, err = parse_frontmatter(text)
    title = fm.get("title") if isinstance(fm.get("title"), str) else ""
    if not title:
        h1 = _H1_RE.search(_FM_RE.sub("", text, count=1))
        title = h1.group(1).strip() if h1 else ""
    date = next((fm[k] for k in ("date", "date_updated", "date_created", "created", "year", "last_updated")
                 if isinstance(fm.get(k), str) and fm.get(k)), "")
    tags = fm.get("tags", "")
    tags = "[" + ", ".join(tags) + "]" if isinstance(tags, list) else tags
    rid = fm.get("id") if isinstance(fm.get("id"), str) and fm.get("id") else fallback
    return {"rel": rel, "id": rid, "status": fm.get("status") if isinstance(fm.get("status"), str) else "?",
            "date": date, "title": "" if _KEYMARK_RE.search(title) else title.replace("|", "／"), "tags": tags,
            "sup_by": _as_list(fm.get("superseded_by")), "sups": _as_list(fm.get("supersedes")),
            "corr": bool(_as_list(fm.get("corrections"))), "err": err}


# ---------- 組裝 ----------

def _markers(entries: list[dict]) -> dict[str, str]:
    """rel -> 標記：取代（本卡 superseded_by 或他卡 supersedes 指向本卡）、部分更正、狀態解析失敗（含取代環路）。"""
    cards = [e for e in entries if "id" in e]
    paths: dict[str, set[str]] = {}
    for e in cards:
        paths.setdefault(norm_id(e["id"]), set()).add(e["rel"])
    duplicate = {key for key, rels in paths.items() if key and len(rels) > 1}
    uncertain: dict[str, dict[str, str]] = {}
    sup: dict[str, dict[str, str]] = {}

    own: dict[str, dict[str, str]] = {}

    def link(old: str, new: str, rel: str = "") -> None:
        src, dst = norm_id(old), norm_id(new)
        if rel and src in duplicate:  # 本檔自己寫的 superseded_by 只屬於這個路徑，不靠 ID 傳給同號的另一份
            own.setdefault(rel, {})[dst] = new
        elif src in duplicate:  # 別張卡的 supersedes 指到同號，分不出是哪一份：只標被指的那端待核
            uncertain.setdefault(src, {})[dst] = new
        else:
            sup.setdefault(src, {})[dst] = new

    for e in cards:
        if e["err"]:
            continue
        for raw in e["sup_by"]:
            link(e["id"], raw, e["rel"])
        for raw in e["sups"]:
            link(raw, e["id"])
    # 同號卡以路徑為節點、其餘以 ID 為節點；邊指到同號 ID 時分不出是哪一份，保守視為可能指到任一份。
    def fan(dst: str) -> list[str]:
        return sorted(paths[dst]) if dst in duplicate else [dst]

    graph: dict[str, list[str]] = {k: [n for d in v for n in fan(d)] for k, v in sup.items()}
    for rel, v in own.items():
        graph[rel] = [n for d in v for n in fan(d)]
    for src, v in uncertain.items():  # 別張卡宣稱取代某個同號：每一份都可能是被取代的那份
        for rel in fan(src):
            graph.setdefault(rel, []).extend(n for d in v for n in fan(d))
    cyc: set[str] = set()  # 能沿取代邊走回自己的節點（ID 或同號卡的路徑）
    for start in graph:
        seen, todo = set(), list(graph[start])
        while todo:
            node = todo.pop()
            if node == start:
                cyc.add(start)
                break
            if node not in seen and len(seen) < 500:
                seen.add(node)
                todo += graph.get(node, [])
    out = {}
    for e in cards:
        k, parts = norm_id(e["id"]), []
        if k in duplicate:
            parts.append("[同號，核對路徑]")
        if k in uncertain:
            parts.append("[取代關係待核：" + "、".join(uncertain[k][x] for x in sorted(uncertain[k])) + " 宣稱取代此號]")
        if e["err"] or k in cyc or e["rel"] in cyc:
            parts.append("[狀態解析失敗]")
        else:
            names = {**sup.get(k, {}), **own.get(e["rel"], {})}
            if names:
                parts.append("[已被 " + "、".join(names[x] for x in sorted(names)) + " 取代]")
            if e["corr"]:
                parts.append("[部分更正]")
        if parts:
            out[e["rel"]] = " ".join(parts)
    return out


def _card_row(e: dict, marker: str = "") -> str:
    status = e["status"] + (f" {marker}" if marker else "")
    tail = f" · tags {e['tags']}" if e["tags"] else ""
    return f"- `{e['id']}` · {status} · {e['date']} · {e['title']}{tail} → `{e['rel']}`"


def _id_num(s: str) -> int:
    m = re.search(r"(\d+)", s or "")
    return int(m.group(1)) if m else -1


MARK = "<!-- sle:kb-index -->"
KB_FORMAT = 5  # 改 render／來源規則／解析就 +1
# 知識 hook 會注入知識的子代理型別（只含實作與查找類）。會注入知識的代理不得當正式審查席（seats.md 的宿主子代理資格檢查據此拒絕）。
WORK_AGENTS = frozenset({"executor", "executor-terra", "mech-executor", "mech-executor-terra", "explore", "scout", "scout-terra"})
HEADERS = {
    "index": [MARK, "# 知識索引（機械生成，勿手編）", "",
              "> 由 SLE `kb_index.py` 從卡片 frontmatter 產生。不要整份載入：`grep -i 關鍵字` 找列，再開原檔。",
              "> 每列：`id · status · 日期 · 標題 · tags → 路徑`。列只是指針，不是證據。工具與文件在同目錄 `ASSETS.md`，使用者定案在 `DECISIONS.md`。", ""],
    "assets": [MARK, "# 可重用資產清單（機械生成，勿手編）", "",
               "> 由 SLE `kb_index.py` 產生。寫新工具或新報告前先 `grep -i 關鍵字` 這份，看有沒有現成的。",
               "> 說明取自腳本 docstring／檔頭註解、文件的第一個標題。", ""],
    "decisions": [MARK, "# 使用者定案清單（機械生成，勿手編）", "",
                  "> 由 SLE `kb_index.py` 從 `.rsx/user-decisions/` 產生。拍板或重問使用者前先 `grep -i 關鍵字` 這份。",
                  "> `valid`＝有效；`ai-proxy-unconfirmed`＝AI 代決、使用者未確認，不能當使用者的決定；`superseded`＝已被取代，改看取代者。",
                  "> 列只是指針；卡內有使用者原話與適用範圍。", ""],
}


def render(root: Path, entries_by_path: dict[str, dict], sources, snapshot=None) -> dict[str, str]:
    expanded = [(c, si, k, p.relative_to(root).as_posix()) for c, si, k, p in (snapshot or _expand(root, sources))]
    markers = _markers([entries_by_path[f"{k}:{rel}"] for c, si, k, rel in expanded
                        if c != "assets" and f"{k}:{rel}" in entries_by_path and "id" in entries_by_path[f"{k}:{rel}"]])
    texts = {}
    for cat, secs in sources.items():
        lines = list(HEADERS[cat])
        for si, (title, _globs, kind) in enumerate(secs):
            rows = [entries_by_path[f"{k}:{rel}"] for c, s, k, rel in expanded if c == cat and s == si and f"{k}:{rel}" in entries_by_path]
            if kind == "card_id":
                rows.sort(key=lambda r: (-_id_num(r["id"]), r["rel"]))
            elif kind == "card_date":
                rows.sort(key=lambda r: (r["date"], r["id"], r["rel"]), reverse=True)
            else:
                rows.sort(key=lambda r: r["rel"].lower())
            lines.append(f"## {title} — {len(rows)} 項")
            lines.append("")
            for r in rows:
                if kind in ("tool", "doc"):
                    lines.append(f"- `{r['name']}` · {r['desc'] or '（無說明）'} → `{r['rel']}`")
                else:
                    lines.append(_card_row(r, markers.get(r["rel"], "")))
            lines.append("")
        texts[cat] = "\n".join(lines).rstrip() + "\n"
    return texts


# ---------- 增量、鎖、原子寫 ----------

_DIR_DOCS: dict[Path, list[Path]] = {}  # 同一次 ensure 內的資料夾子檔快取（ensure 開頭清空）


def _dir_cands(p: Path, root: Path) -> list[Path]:
    try:
        base = _real(p)
        return [f for f in sorted(p.glob("*.md")) + sorted(p.glob("*.html"))
                if f.is_file() and base in _real(f).parents and not _unsafe(root, f)]
    except OSError:
        return []


def _prefetch_dirs(root: Path, dirs: list[Path]) -> None:
    """所有資料夾型來源的子檔一次問 git（每個資料夾各問一次在大專案要好幾秒）。"""
    cands = {d: _dir_cands(d, root) for d in dirs}
    ignored = _git_ignored(root, [f for fs in cands.values() for f in fs])
    _DIR_DOCS.update({d: [f for f in fs if f not in ignored] for d, fs in cands.items()})


def _dir_docs(p: Path, root: Path) -> list[Path]:
    """資料夾型文件只看第一層 md／html：實際路徑不能跳出資料夾，並過跟頂層來源同一套過濾（敏感檔名、執行期、gitignore）。"""
    if p not in _DIR_DOCS:
        _prefetch_dirs(root, [p])
    return _DIR_DOCS[p]


def _stat_key(p: Path, root: Path | None = None) -> list:
    """來源版本：檔案＝修改時間＋大小；資料夾＝過濾後子檔的名稱＋各自版本（改名、增刪、改內容都會變）。知識鉤子的去重鍵也用這一份。"""
    if p.is_dir() and root:
        return [x for f in _dir_docs(p, root) for x in (f.name, *_stat_key(f))]
    try:
        st = p.stat()
        return [st.st_mtime_ns, st.st_size]
    except OSError:
        return [0, 0]


def _signature(root: Path, expanded, src_stats: dict | None = None) -> str:
    """src_stats：建置開始時拍的來源 stat。建置中途有檔變動，簽章仍是舊 stat，下一次 ensure 會重建（不會錯標 fresh）。"""
    h = hashlib.sha1()
    h.update(f"format={KB_FORMAT}\n".encode("utf-8"))  # 輸出格式或來源規則改版，升級後要重建
    h.update(_text(root / ".rsx" / "sle.lock").encode("utf-8"))
    for cat, _si, kind, p in expanded:
        stk = src_stats[p] if src_stats is not None else _stat_key(p, root)
        h.update(f"{cat}|{kind}|{p.relative_to(root).as_posix()}|{stk}\n".encode("utf-8"))
    for f in OUT.values():  # 有人手改或刪了目錄也要重寫
        h.update(f"{f}|{_stat_key(root / f)}\n".encode("utf-8"))
    return h.hexdigest()


def _acquire(lock: Path) -> int | None:
    """作業系統的非阻塞排他鎖，回傳持有的檔案描述符；搶不到回 None。持有者結束（含被殺）由作業系統釋放，沒有逾時接管。"""
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock), os.O_CREAT | os.O_RDWR)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        os.close(fd)
        return None


def _release(fd: int) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    finally:
        os.close(fd)


def _atomic_write(path: Path, text: str, tmp_dir: Path | None = None) -> bool:
    """暫存檔放 tmp_dir（預設同目錄）：寫目錄時放 `.rsx/run/`，行程被硬殺也不會在 notes/ 留下會被判紅牌的殘檔。"""
    data = text.encode("utf-8")
    try:
        if path.read_bytes() == data:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = tmp_dir or path.parent
    tmp_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(tmp_dir), prefix=".kb-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return True


def _scoped(fn):
    """路徑與子檔快取只活在一次 ensure／check／query 裡：進出都清，別的呼叫不會沿用過時的實際路徑。"""
    @functools.wraps(fn)
    def run(*a, **kw):
        _real.cache_clear()
        _DIR_DOCS.clear()
        try:
            return fn(*a, **kw)
        finally:
            _real.cache_clear()
            _DIR_DOCS.clear()
    return run


@_scoped
def ensure(root: Path | str, force: bool = False) -> str:
    """需要時才重建三份目錄。回 'fresh'（沒變）／'built'／'busy'（別人在建）／'no-project'／'unverified'（gitignore 查不出來：不寫任何目錄，60 秒內不再問 git）。"""
    root = Path(root)
    stamp = root / RUN / "ignore-unverified"
    try:
        if 0 <= time.time() - stamp.stat().st_mtime < 60:  # 戳記在未來（時鐘回撥、同步搬機）不算冷卻
            return "unverified"
    except OSError:
        pass
    try:
        res = _ensure(root, force)
    except IgnoreUnverified:
        try:
            if inside(root, stamp):
                stamp.parent.mkdir(parents=True, exist_ok=True)
                stamp.touch()
        except OSError:
            pass
        return "unverified"
    if res in ("fresh", "built"):
        try:
            if inside(root, stamp):
                stamp.unlink(missing_ok=True)
        except OSError:
            pass
    return res


def _ensure(root: Path, force: bool) -> str:
    if not (root / ".rsx" / "sle.lock").is_file():
        return "no-project"
    run = root / RUN
    if not all(inside(root, x) for x in (run, *(root / f for f in OUT.values()))):
        return "unsafe"  # notes／run 被換成連到專案外的連結：不讀不寫
    sources = _sources(root)
    expanded = _expand(root, sources)
    src_stats = {p: _stat_key(p, root) for _c, _s, _k, p in expanded}
    sig = _signature(root, expanded, src_stats)
    cache_p = run / "cache.json"
    try:
        if not inside(root, cache_p):
            raise OSError("cache 連到專案外")
        cache = json.loads(cache_p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    if not force and cache.get("sig") == sig:
        return _conflict(root) or "fresh"
    lock = run / "build.lock"
    held = _acquire(lock)
    if held is None:
        return "busy"
    try:
        # 取得鎖之後重拍快照：等鎖期間別人可能已重建、來源也可能又變
        _real.cache_clear()
        _DIR_DOCS.clear()
        expanded = _expand(root, sources)
        src_stats = {p: _stat_key(p, root) for _c, _s, _k, p in expanded}
        old = cache.get("files", {}) if not force and cache.get("format") == KB_FORMAT else {}
        files, entries = {}, {}
        for cat, _si, kind, p in expanded:
            rel = p.relative_to(root).as_posix()
            key = f"{kind}:{rel}"
            st = src_stats[p]
            hit = old.get(key)
            e = hit["e"] if hit and hit.get("st") == st else _read_entry(root, kind, p)
            files[key] = {"st": st, "e": e}
            entries[key] = e
        texts = render(root, entries, sources, expanded)
        for cat, text in texts.items():
            if _owned(root / OUT[cat]):
                _atomic_write(root / OUT[cat], text, run)
        new_sig = _signature(root, expanded, src_stats)
        _atomic_write(cache_p, json.dumps({"sig": new_sig, "format": KB_FORMAT, "files": files}, ensure_ascii=False))
        return _conflict(root) or "built"
    finally:
        _release(held)  # 鎖檔留著，鎖的是作業系統層的持有權


def _conflict(root: Path) -> str:
    """有非 SLE 管理的同名目錄檔時回 'conflict:<檔名>'：原檔保留，SLE 不寫，也不假稱已建好。"""
    bad = [OUT[c].name for c in OUT if not _owned(root / OUT[c])]
    return "conflict:" + "、".join(bad) if bad else ""


def _owned(path: Path) -> bool:
    """不存在或第一行是 SLE 標記才算 SLE 的；其他同名檔（專案舊 writer、使用者手寫）保留原檔不覆寫。"""
    try:
        with path.open("rb") as f:
            return f.readline().decode("utf-8", "replace").strip() == MARK
    except FileNotFoundError:
        return True
    except OSError:
        return False


@_scoped
def check(root: Path | str) -> list[str]:
    """回傳過時的目錄名（不寫檔）。別人的同名檔不算 SLE 過時。"""
    root = Path(root)
    if not all(inside(root, root / f) for f in OUT.values()):
        return [f.name + "（連到專案外，不讀）" for f in OUT.values()]
    sources = _sources(root)
    try:
        snap = _expand(root, sources)
        entries = {f"{k}:{p.relative_to(root).as_posix()}": _read_entry(root, k, p) for c, _s, k, p in snap}
        texts = render(root, entries, sources, snap)
    except IgnoreUnverified:
        return ["（gitignore 無法核實，目錄未檢查）"]
    return [OUT[c].name + ("" if _owned(root / OUT[c]) else "（非 SLE 管理：移走或改名後才會由 SLE 生成）")
            for c, t in texts.items() if not _owned(root / OUT[c]) or _text(root / OUT[c], -1) != t]  # 讀整檔：大專案目錄超過預設 20 萬字


# ---------- 檢索 ----------

_ID_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{1,6}-?\d+(?:-\d+)?(?![A-Za-z0-9])")
_NAMED_ID_RE = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z][A-Za-z0-9_]*(?:-[A-Za-z0-9_]+)+(?![A-Za-z0-9_-])")
_DASH_RE = re.compile(r"(?<![a-z0-9])([a-z]+)-(\d)")  # F-104 與 F104 視為同一個詞；前面是中文也成立
_EN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,}")
_CJK_RE = re.compile(r"[㐀-鿿豈-﫿]+")
STOP_EN = {"the", "and", "for", "with", "this", "that", "from", "are", "was", "not", "you", "can", "use",
           "md", "py", "rsx", "notes", "status", "tags", "title", "json", "http", "https", "www", "com"}
# 卡片標題很少用口語虛字，所以「可以」「建議」在目錄裡 df 很低、會被誤當成稀有詞。頭尾是虛字的 gram 直接丟，
# 再擋一小份通用口語詞；都是一般中文，不含任何專案領域詞。
FUNC_ZH = set("的了是在和與及或也就都要會能可把被讓給對於從到嗎呢吧啊呀喔這那哪個些不沒很再還並且如但因所而若則之其該此每各等")
STOP_ZH = {"怎麼", "什麼", "如何", "為什", "為何", "可以", "建議", "需要", "應該", "一下", "一次", "一個", "問題", "方法", "使用",
           "現在", "時候", "還是", "要不", "不要", "處理", "一起", "分鐘", "多久", "看看", "幫我", "我們", "你們", "他們",
           "已經", "目前", "然後", "如果", "因為", "所以", "但是", "或是", "或者", "比較", "直接", "最好", "簡單", "一般",
           "知道", "覺得", "可能", "不能", "沒有", "這樣", "那樣", "這個", "那個", "選項", "原因", "說明", "其他", "東西"}


def _terms(text: str) -> set[str]:
    text = text[:4000]
    t: set[str] = {norm_id(m.group(0)).lower() for m in _ID_RE.finditer(text)}
    t |= {w.lower() for w in _EN_RE.findall(text) if w.lower() not in STOP_EN}
    for run in _CJK_RE.findall(text):
        for n in (2, 3, 4):
            for i in range(len(run) - n + 1):
                g = run[i:i + n]
                if g[0] not in FUNC_ZH and g[-1] not in FUNC_ZH and g not in STOP_ZH and not any(s in g for s in STOP_ZH):
                    t.add(g)
    return t


LEN_EXP = 1.0  # 長查詢抬門檻的指數；校準紀錄見 change sle-native-knowledge-index 的證據


def _rows(root: Path, catalog: str) -> list[str]:
    p = root / OUT[catalog]
    if not inside(root, p) or not p.is_file() or not _owned(p):
        return []  # 根外連結或非 SLE 管理的同名檔（舊 writer、手寫）不進自動檢索
    rows = [l for l in _text(p, 5_000_000).splitlines() if l.startswith("- ")]
    if catalog in ("index", "decisions"):
        local = {norm_id(_row_id(r)) for r in rows}
        there = elsewhere(root)["rows"].get(catalog, [])
        files: dict[str, set[str]] = {}
        for e in there:
            files.setdefault(norm_id(e["id"]), set()).add(e["rel"])
        for e in there:
            k = norm_id(e["id"])
            clash = "；本工作樹有同號不同檔" if e["new"] and k in local else "；他處另有同號不同檔" if len(files[k]) > 1 else ""
            rows.append(f"{e['row']}{_ELSE_TAG}{e['ref']}@{e['sha']}，{'新卡' if e['new'] else '同路徑內容不同'}{clash}；"
                        f"讀 `git show \"{e['sha']}:./{e['rel']}\"`，併入前不是本工作樹的結論〕")
    return rows


# ---------- 其他分支已提交、本工作樹沒有的卡 ----------
# 只讀同一個 git 倉庫已提交的物件：不 fetch、不進其他工作樹的資料夾、看不到未提交與被忽略的內容。
# 沒有常駐程序或另一份帳：結果快取以「HEAD＋未併入的 ref 尖端」為鍵，ref 沒動就不重掃。

_ELSE_TAG = " 〔他處未整合："
_ODD_PATH_RE = re.compile(r'["`$\\\x00-\x1f]')  # 這些字元會讓列尾的 git show 指令被 shell 展開或斷開：這種路徑的他處卡不列
_FAIL_COOLDOWN = 120  # git 逾時或出錯後這段秒數內不再重試，免得每次提問都卡在同一個逾時上
MAX_REFS = 40  # shortcut: 只掃最近提交的 40 個未併入 ref，其餘在查詢範圍那行標「沒掃」；分支更多且舊分支仍重要時再調
_EMPTY = {"head": "", "refs": 0, "cut": 0, "shallow": False, "rows": {}}


def _git(root: Path, *args: str, timeout: int = 20) -> str | None:
    try:
        r = subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(root), *args], capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None


_ELSE_MEMO: dict[Path, dict] | None = None


@contextlib.contextmanager
def reuse_elsewhere():
    """一次掛勾觸發內，多個查詢共用同一份他處卡掃描（每次掃描要開好幾個 git）。出了這個範圍就丟掉。"""
    global _ELSE_MEMO
    keep, _ELSE_MEMO = _ELSE_MEMO, {}
    try:
        yield
    finally:
        _ELSE_MEMO = keep


def elsewhere(root: Path | str) -> dict:
    if _ELSE_MEMO is None:
        return _elsewhere(root)
    if Path(root) not in _ELSE_MEMO:
        _ELSE_MEMO[Path(root)] = _elsewhere(root)
    return _ELSE_MEMO[Path(root)]


def _elsewhere(root: Path | str) -> dict:
    """其他分支／遠端追蹤分支／分離頭工作樹已提交、HEAD 沒有的卡。
    回 {"head","refs","cut","shallow","rows":{catalog:[{row,id,rel,ref,sha,new}]}}。
    git 不可用、不是 git 專案、或專案在 `.rsx/sle.lock` 設 `kb_elsewhere: off`（或環境變數 SLE_KB_ELSEWHERE=0）時回空。"""
    root = Path(root)
    if os.environ.get("SLE_KB_ELSEWHERE") == "0" or _lock_keys(root).get("kb_elsewhere", "").lower() in ("off", "false", "0", "no"):
        return _EMPTY
    if (root / RUN / "elsewhere.off").exists():  # 只關這個工作樹（執行期目錄不進版控），例如需要盲測隔離的重現
        return _EMPTY
    if not _in_git(root) or not (head := (_git(root, "rev-parse", "HEAD", timeout=10) or "").strip()):
        return _EMPTY
    stamp = root / RUN / "elsewhere.failed"
    try:
        if time.time() - stamp.stat().st_mtime < _FAIL_COOLDOWN:
            return {**_EMPTY, "head": head[:8], "failed": True}
    except OSError:
        pass
    listed = _git(root, "for-each-ref", "--no-merged", "HEAD", "--sort=-committerdate", "--format=%(objectname) %(refname)",
                  "refs/heads", "refs/remotes")
    if listed is None:
        _touch(stamp)
        return {**_EMPTY, "head": head[:8], "failed": True}
    refs: dict[str, str] = {}  # sha -> 顯示名（最近提交在前；同一提交本地分支優先於遠端追蹤）
    for line in listed.splitlines():
        sha, _, name = line.partition(" ")
        if name and not name.endswith("/HEAD") and (sha not in refs or name.startswith("refs/heads/")):
            refs[sha] = name.replace("refs/heads/", "").replace("refs/remotes/", "")
    for blk in (_git(root, "worktree", "list", "--porcelain") or "").replace("\r", "").split("\n\n"):  # 分離頭的工作樹不在任何分支上
        f = dict(x.partition(" ")[::2] for x in blk.splitlines())
        if "detached" in f and f.get("HEAD") and f["HEAD"] != head and f["HEAD"] not in refs:
            if _git(root, "merge-base", "--is-ancestor", f["HEAD"], "HEAD", timeout=10) is None:
                refs = {f["HEAD"]: "分離頭工作樹", **refs}  # 活著的工作樹排前面，不被 MAX_REFS 切掉
    src = {c: secs for c, secs in _sources(root).items() if c != "assets"}
    shallow = (_git(root, "rev-parse", "--is-shallow-repository", timeout=10) or "").strip() == "true"
    key = hashlib.sha1(json.dumps([KB_FORMAT, head, list(refs.items()), sorted(str(v) for v in src.items()), shallow]).encode()).hexdigest()
    cache = root / RUN / "elsewhere.json"
    try:
        got = json.loads(cache.read_text(encoding="utf-8")) if inside(root, cache) else None
        if isinstance(got, dict) and got.get("key") == key and isinstance(got.get("rows"), dict):
            return got
    except (OSError, ValueError):
        pass
    scan = list(refs)[:MAX_REFS]
    out = {"key": key, "head": head[:8], "refs": len(refs), "cut": len(refs) - len(scan), "rows": {},
           "shallow": shallow}
    globs = [(c, kind, g) for c, secs in src.items() for _t, gs, kind in secs for g in gs]
    log = _git(root, "log", "--no-renames", "--diff-filter=AM", "--name-only", "--relative", "--source", "--format=@@%S",
               *scan, "--not", "HEAD", "--", *[f":(glob){g}" for _c, _k, g in globs], timeout=30) if scan else ""
    failed = log is None
    cand: dict[tuple[str, str], None] = {}  # (相對專案根的路徑, 帶來它的 ref)；同一路徑可由不同 ref 各帶一版
    cur = ""
    for line in (log or "").splitlines():
        if line.startswith("@@"):
            cur = line[2:]
        elif line and cur:
            cand[(line, cur)] = None
    keep = []
    for rel, ref in cand:
        name = rel.rsplit("/", 1)[-1]
        hit = next(((c, k) for c, k, g in globs if Path(rel).match(g)), None)
        if (not hit or name.startswith((".", "_")) or _SENSITIVE_RE.search(name) or rel.startswith(".rsx/run/")
                or _ODD_PATH_RE.search(rel) or any(x.startswith(".") and x != ".rsx" for x in rel.split("/")[:-1])
                or (hit[1] == "exp" and name != "README.md" and not re.fullmatch(r"EXP-\d+\.md", name))):
            continue
        keep.append((rel, ref, hit[0]))
    blobs = _cat(root, [x for rel, ref, _c in keep for x in (f"{ref}:./{rel}", f"HEAD:./{rel}")]) if keep else []
    failed = failed or blobs is None
    # 只需看 HEAD 有而那些 ref 沒有的提交（整合提交必在其中）。
    # 這個版本若曾經在 HEAD 的歷史裡出現過（squash、cherry-pick、rebase 整合後 HEAD 又往前改），就不是他處未整合的東西。
    paths = sorted({rel for rel, _r, _c in keep})
    seen_here = _git(root, "log", "--no-renames", "--raw", "--no-abbrev", "--format=", "--relative", "HEAD", "--not", *scan, "--",
                     *(paths if len(paths) <= 300 else [f":(glob){g}" for _c, _k, g in globs]), timeout=30) if keep else ""
    failed = failed or seen_here is None
    was_here = {x for line in (seen_here or "").splitlines() if line.startswith(":") for x in line.split()[2:4]}
    done: set[tuple[str, str]] = set()
    for (rel, ref, cat), there, here in zip(keep, (blobs or [])[0::2], (blobs or [])[1::2]):
        if there is None or (here is not None and there[0] == here[0]) or there[0] in was_here or (rel, there[0]) in done:
            continue  # 尖端已刪、內容與 HEAD 相同、HEAD 歷史裡有過這一版、或別的 ref 已帶來同一版
        done.add((rel, there[0]))
        fallback = Path(rel).parent.name if rel.endswith("/README.md") else Path(rel).stem
        e = _card_entry(rel, fallback, there[1][:200_000].decode("utf-8", "replace"))
        if e["err"] or _KEYPATH_RE.search(rel) or _KEYMARK_RE.search(_card_row(e).rsplit(" → ", 1)[0]):
            continue  # 與本工作樹同一套：路徑用窄規則，其餘欄位用寬規則
        mark = ("[已被 " + "、".join(e["sup_by"]) + " 取代]") if e.get("sup_by") else ""
        out["rows"].setdefault(cat, []).append({"row": _card_row(e, mark), "id": e["id"], "rel": rel, "new": here is None,
                                               "ref": _ODD_PATH_RE.sub("_", refs.get(ref, ref))[:60], "sha": ref[:8]})
    if failed:  # git 逾時或出錯：這次的結果不完整，不寫快取；留一個戳記，冷卻過後再重掃
        _touch(stamp)
        return {**out, "failed": True}
    try:
        if inside(root, cache):
            cache.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(cache, json.dumps(out, ensure_ascii=False))
    except OSError:
        pass
    return out


def _touch(p: Path) -> None:
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("", encoding="utf-8")
    except OSError:
        pass


def _cat(root: Path, specs: list[str]) -> list[tuple[str, bytes] | None] | None:
    """一次 `git cat-file --batch` 讀多個物件；每個回 (物件 sha, 內容) 或 None（不存在或不是檔案）。git 失敗回 None。"""
    try:
        r = subprocess.run(["git", "-C", str(root), "cat-file", "--batch"], input=("\n".join(specs) + "\n").encode("utf-8"),
                           capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    out, buf, pos = [], r.stdout, 0
    while len(out) < len(specs) and pos < len(buf):
        nl = buf.find(b"\n", pos)
        if nl < 0:
            break
        hdr = buf[pos:nl].split()
        if len(hdr) == 3 and hdr[2].isdigit():  # 目錄或子模組也帶內容，要照大小跳過才不會錯位
            n = int(hdr[2])
            out.append((hdr[0].decode(), buf[nl + 1:nl + 1 + n]) if hdr[1] == b"blob" else None)
            pos = nl + 2 + n
        else:
            out.append(None)
            pos = nl + 1
    return out + [None] * (len(specs) - len(out))


def scope_line(root: Path | str, catalog: str = "index") -> str:
    """一行說清這次查的是哪個版本、可能漏什麼。"""
    tail = "目錄只比對題名與標籤，零命中不等於沒做過"
    if catalog == "assets":
        head = (_git(Path(root), "rev-parse", "HEAD", timeout=10) or "").strip()
        version = f"HEAD={head[:8]}；" if head else ""
        return f"〔查詢範圍〕{version}工具與文件目錄只查本工作樹，沒有比對其他分支；" + tail
    e = elsewhere(Path(root))
    if not e["head"]:
        return "〔查詢範圍〕只有本工作目錄（不是 git 專案或已關閉他處查詢）；" + tail
    if e.get("failed"):
        return f"〔查詢範圍〕HEAD={e['head']}；這次比對其他分支時 git 逾時或出錯，他處的卡可能沒列全（失敗後約兩分鐘內不重試，之後再查）；" + tail
    n = len(e["rows"].get(catalog, []))
    cut = f"，另有 {e['cut']} 個較舊的沒掃" if e["cut"] else ""
    shallow = "；淺層 clone，未併入的判斷不可靠" if e["shallow"] else ""
    return (f"〔查詢範圍〕HEAD={e['head']}；{e['refs']} 個未併入的分支{cut}，帶來本工作樹沒有的卡 {n} 張"
            f"（已一併比對，列尾標「他處未整合」；只看得出內容相同的整合，改寫後才併入的仍會列出）{shallow}；未提交與未 fetch 的他處內容看不到；" + tail)


@_scoped
def query(root: Path | str, text: str, catalog: str = "index", k: int = 5, exclude: set[str] | None = None) -> list[str]:
    """回傳最相關的 ≤k 列（原文）。至少 2 個稀有詞命中、且分數過門檻才算；門檻隨目錄大小縮放。"""
    root = Path(root)
    rows = _rows(root, catalog)
    n = len(rows)
    if not n:
        return []
    norm = [_DASH_RE.sub(r"\1\2", r.split(_ELSE_TAG, 1)[0].lower()) for r in rows]  # 他處尾註是樣板字，不參與比對
    ids = {_DASH_RE.sub(r"\1\2", m.group(0).lower()) for m in _ID_RE.finditer(text[:4000])}
    # 具名卡可直接點名。只比對完整 ID，避免把報告或工具名當成卡號。
    if catalog != "assets":
        ids.update(_DASH_RE.sub(r"\1\2", m.group(0).lower()) for m in _NAMED_ID_RE.finditer(text[:4000]))
    exact = [i for i, r in enumerate(norm) if ids and _row_id(r) in ids and (not exclude or rows[i] not in exclude)]
    cap = max(3, int(n * 0.2))  # 出現在兩成以上列的詞不算（太常見）
    weights: dict[str, float] = {}
    for t in _terms(text):
        df = sum(1 for r in norm if t in r)
        if 0 < df <= cap:
            weights[t] = math.log((n + 1) / df)  # 小目錄（幾列）也要是正數
    if not weights:
        return [rows[i] for i in exact][:k]
    # 重疊 gram 只算最長：「球差焦深」命中時不再加「球差」「焦深」的分
    longest = {t for t in weights if not any(t != u and t in u for u in weights)}
    rare = math.log((n + 1) / max(1.0, n * 0.01))  # 「稀有詞」＝出現在 1% 以內的列
    # 查詢越長、候選詞越多，純巧合撞到兩個詞的機會越大，門檻跟著候選詞數抬高
    min_score = 2 * rare * max(1.0, (len(longest) / 12) ** LEN_EXP)
    scored = []
    for i, r in enumerate(norm):
        hit = [t for t in longest if t in r]
        # 只有兩個雙字中文詞命中多半是巧合（「執行」＋「先分」）；至少一個較長的詞，或三個以上的詞
        if len(hit) < 2 or (len(hit) == 2 and all(len(t) == 2 and _CJK_RE.fullmatch(t) for t in hit)):
            continue
        s = sum(weights[t] for t in hit)
        if s >= min_score and (not exclude or rows[i] not in exclude):
            scored.append((s, i))
    scored.sort(key=lambda x: (-x[0], x[1]))
    out = [rows[i] for i in exact]
    return (out + [rows[i] for _, i in scored if i not in exact])[:k]


def _row_id(norm_row: str) -> str:
    m = re.match(r"- `([^`]+)`", norm_row)
    return m.group(1) if m else ""


# ---------- self-check ----------

def _self_check() -> int:
    import threading
    ok = True

    def t(name, cond):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name)
        ok &= bool(cond)

    with tempfile.TemporaryDirectory() as td:
        r = Path(td)
        (r / ".rsx" / "findings").mkdir(parents=True)
        (r / ".rsx" / "user-decisions").mkdir(parents=True)
        (r / "scripts").mkdir()
        (r / "experiments" / "e1").mkdir(parents=True)
        (r / ".rsx" / "sle.lock").write_text('contract: "x"\nkb_assets: "../evil/*.py;lib/*.py"\n', encoding="utf-8")
        (r / "lib").mkdir()
        (r / "lib" / "helper.py").write_text('"""共用小工具"""\n', encoding="utf-8")
        f1 = r / ".rsx" / "findings" / "F-001-alpha.md"
        f1.write_text("---\nid: F-001\nstatus: confirmed\ntitle: 球差焦深對表面訊號的影響\nsuperseded_by: F-002\n---\nbody\n", encoding="utf-8")
        (r / ".rsx" / "findings" / "F-002-beta.md").write_text(
            "---\nid: F-002\nstatus: confirmed\ntitle: 新版球差修正\ncorrections:\n  - 數字更正\n---\n", encoding="utf-8")
        (r / ".rsx" / "findings" / "F-003-bad.md").write_text("---\nid: F-003\nid: F-003\n---\n", encoding="utf-8")
        (r / ".rsx" / "user-decisions" / "UD-1.md").write_text("---\nid: UD-1\nstatus: valid\ndate: 2026-12-09\ntitle: 審查輪數上限\n---\n", encoding="utf-8")
        (r / "scripts" / "tool_a.py").write_text('"""計算焦深的工具"""\n', encoding="utf-8")
        (r / "scripts" / "test_x.py").write_text("", encoding="utf-8")
        (r / "experiments" / "e1" / "EXP-7.md").write_text("---\nid: EXP-7\nstatus: done\n---\n# 實驗七\n", encoding="utf-8")
        (r / "experiments" / "e1" / "README.md").write_text("# 不該出現\n", encoding="utf-8")

        t("首次建置", ensure(r) == "built")
        idx = (r / OUT["index"]).read_text(encoding="utf-8")
        t("取代標記", "[已被 F-002 取代]" in idx)
        t("更正標記", "[部分更正]" in idx)
        t("壞 frontmatter 只標該列", "[狀態解析失敗]" in idx and "F-002" in idx)
        t("實驗一資料夾一筆且 EXP 優先", idx.count("experiments/e1/") == 1 and "EXP-7" in idx)
        assets = (r / OUT["assets"]).read_text(encoding="utf-8")
        t("工具列含 docstring、略過 test_", "計算焦深的工具" in assets and "test_x" not in assets)
        t("擴充 glob 生效、跳出根者忽略", "helper.py" in assets and "evil" not in assets)
        t("決策目錄", "UD-1" in (r / OUT["decisions"]).read_text(encoding="utf-8"))
        t("沒有時間戳", not re.search(r"20\d\d-\d\d-\d\dT", idx))
        t("簽章沒變不重建", ensure(r) == "fresh")
        m0 = (r / OUT["index"]).stat().st_mtime_ns
        t("強制重建內容相同不寫檔", ensure(r, force=True) == "built" and (r / OUT["index"]).stat().st_mtime_ns == m0)
        f1.rename(r / ".rsx" / "findings" / "F-001-renamed.md")
        (r / ".rsx" / "findings" / "F-002-beta.md").unlink()
        time.sleep(0.01)
        ensure(r)
        idx = (r / OUT["index"]).read_text(encoding="utf-8")
        t("改名反映", "F-001-renamed.md" in idx and "F-001-alpha.md" not in idx)
        t("刪除反映", "F-002-beta.md" not in idx)
        t("check 最新", check(r) == [])
        (r / OUT["index"]).write_text(MARK + "\n手改\n", encoding="utf-8")
        t("手改目錄（仍有 SLE 標記）被偵測並重寫", ensure(r) == "built" and "手改" not in (r / OUT["index"]).read_text(encoding="utf-8"))
        (r / OUT["index"]).write_text("# 別人的索引\n", encoding="utf-8")
        res = ensure(r, force=True)
        t("沒有 SLE 標記的同名檔：原檔逐字保留、ensure 回 conflict、check 明確回報",
          (r / OUT["index"]).read_text(encoding="utf-8") == "# 別人的索引\n" and res == "conflict:INDEX.md"
          and any(x.startswith("INDEX.md（非 SLE 管理") for x in check(r)) and ensure(r) == "conflict:INDEX.md")
        (r / OUT["index"]).unlink()
        ensure(r, force=True)
        # 資料夾型文件：敏感檔名與 gitignore 排除的子檔不取標題
        pk = r / "reports" / "secretpack"
        pk.mkdir(parents=True, exist_ok=True)
        (pk / "credentials.md").write_text("# 憑證外洩標題\n", encoding="utf-8")
        (pk / "zz.md").write_text("# 公開標題\n", encoding="utf-8")
        t("資料夾子檔過敏感檔名過濾", "憑證外洩標題" not in _doc_title(pk, r) and _doc_title(pk, r) == "公開標題")
        # 卡號貼著中文
        t("卡號貼著中文也直查得到", any("F-001" in h for h in query(r, "查F001")) and any("F-001" in h for h in query(r, "看一下F-001")))
        # 目錄超過 20 萬字：check 仍要讀整檔比對
        for i in range(2600):
            (r / ".rsx" / "findings" / f"F-9{i:04d}.md").write_text(
                f"---\nid: F-9{i:04d}\nstatus: ok\ntitle: 大型目錄壓力測試第{i}號，標題故意寫長一點好讓整份目錄超過二十萬字的上限\n---\n", encoding="utf-8")
        ensure(r)
        t("大目錄（>20 萬字）check 不誤報", len((r / OUT["index"]).read_text(encoding="utf-8")) > 200_000 and check(r) == [])
        for i in range(2600):
            (r / ".rsx" / "findings" / f"F-9{i:04d}.md").unlink()
        ensure(r)
        # 搶鎖：殘留的鎖檔（沒人持有）可直接取得；持有期間另外 8 個搶都失敗；釋放後可再取得
        lk = r / RUN / "race.lock"
        lk.write_text("old", encoding="utf-8")
        first = _acquire(lk)
        got = []
        th = [threading.Thread(target=lambda: got.append(_acquire(lk))) for _ in range(8)]
        [x.start() for x in th]
        [x.join() for x in th]
        t("持有期間 8 個併發搶鎖全部失敗、殘留鎖檔不擋第一個", first is not None and all(g is None for g in got))
        _release(first)
        again = _acquire(lk)
        t("釋放後可再取得", again is not None)
        _release(again)
        # 子檔是普通名稱的連結、實際指向敏感檔名：不取標題
        pk2 = r / "reports" / "linkpack"
        pk2.mkdir(parents=True, exist_ok=True)
        (r / "reports" / "api_token_notes.md").write_text("# 連結洩漏標題\n", encoding="utf-8")
        try:
            os.symlink(r / "reports" / "api_token_notes.md", pk2 / "a.md")
            t("子檔連到敏感檔名不取標題", "連結洩漏標題" not in _doc_title(pk2, r))
        except OSError:
            print("SKIP 本機不能建 symlink，連結指向敏感檔案例未跑")
        # 單位數卡號
        (r / ".rsx" / "findings" / "F-7.md").write_text("---\nid: F-7\nstatus: ok\ntitle: 單位數卡\n---\n", encoding="utf-8")
        ensure(r)
        # 資料夾子檔改名（大小、時間都一樣）也要重建
        pk3 = r / "reports" / "renpack"
        pk3.mkdir(parents=True, exist_ok=True)
        (pk3 / "a.md").write_text("# AAA\n", encoding="utf-8")
        (pk3 / "b.md").write_text("# BBB\n", encoding="utf-8")
        ensure(r)
        (pk3 / "a.md").rename(pk3 / "z.md")
        t("資料夾子檔改名會重建", ensure(r) == "built" and check(r) == [])
        # 擴充 glob 指回輸出本身不收（不自引用、第二次是 fresh）
        lock_txt2 = (r / ".rsx" / "sle.lock").read_text(encoding="utf-8")
        (r / ".rsx" / "sle.lock").write_text(lock_txt2 + 'kb_index: ".rsx/notes/INDEX.md"\n', encoding="utf-8")
        ensure(r)
        t("擴充 glob 指回輸出不收、冪等", ensure(r) == "fresh" and "notes/INDEX.md`" not in (r / OUT["index"]).read_text(encoding="utf-8"))
        (r / ".rsx" / "sle.lock").write_text(lock_txt2, encoding="utf-8")
        ensure(r)
        t("單位數卡號 F-7 直查得到", any("`F-7`" in h for h in query(r, "F-7")))
        # 非 SLE 管理的同名檔不進自動檢索
        keep = (r / OUT["decisions"]).read_bytes()
        (r / OUT["decisions"]).write_text("# 手寫\n- `UD-1` · valid · 2026 · 手寫的定案 → `x`\n", encoding="utf-8")
        t("非 SLE 管理的目錄列不進檢索", query(r, "UD-1", "decisions") == [])
        (r / OUT["decisions"]).write_bytes(keep)
        # 輸出目錄被換成連到專案外：ensure 不讀不寫、query 不讀
        outside = Path(td) / "outside_notes"
        outside.mkdir()
        (outside / "INDEX.md").write_text(MARK + "\n- `X-999` · ok · 2026 · 外部列 → `x`\n", encoding="utf-8")
        r2 = Path(td) / "proj_link"
        (r2 / ".rsx").mkdir(parents=True)
        (r2 / ".rsx" / "sle.lock").write_text("contract: x\n", encoding="utf-8")
        try:
            os.symlink(outside, r2 / ".rsx" / "notes", target_is_directory=True)
            t("notes 連到專案外：ensure 回 unsafe、query 讀不到外部列",
              ensure(r2) == "unsafe" and query(r2, "X-999") == [])
        except OSError:
            print("SKIP 本機不能建 symlink（Windows 未開開發者模式），連結越界案例未跑")
        # 來源安全：.rsx/run 與敏感檔名即使被擴充 glob 點名也不收
        (r / ".rsx" / "run").mkdir(parents=True, exist_ok=True)
        (r / ".rsx" / "run" / "leak.py").write_text('"""執行期"""\n', encoding="utf-8")
        (r / "scripts").mkdir(exist_ok=True)
        (r / "scripts" / "api_token_dump.py").write_text('"""敏感"""\n', encoding="utf-8")
        lock_txt = (r / ".rsx" / "sle.lock").read_text(encoding="utf-8")
        (r / ".rsx" / "sle.lock").write_text(lock_txt + 'kb_assets: ".rsx/run/*.py"\n', encoding="utf-8")
        ensure(r, force=True)
        a = (r / OUT["assets"]).read_text(encoding="utf-8")
        t("擴充 glob 點名 .rsx/run 也不收、敏感檔名不收", "leak.py" not in a and "api_token_dump" not in a)
        (r / ".rsx" / "sle.lock").write_text(lock_txt, encoding="utf-8")
        ensure(r, force=True)
        # 併發：兩個執行緒同時強制重建，結果完整、沒有殘留鎖
        res = []
        th = [threading.Thread(target=lambda: res.append(ensure(r, force=True))) for _ in range(4)]
        [x.start() for x in th]
        [x.join() for x in th]
        t("併發不壞檔", check(r) == [] and "built" in res)
        held = _acquire(r / RUN / "build.lock")
        t("鎖被佔用時沿用現有目錄", ensure(r, force=True) == "busy")
        _release(held)
        t("鎖釋放後可重建（殘留鎖檔不擋）", (r / RUN / "build.lock").exists() and ensure(r, force=True) == "built")
        # 檢索
        for i in range(30):
            (r / ".rsx" / "findings" / f"F-1{i:02d}.md").write_text(
                f"---\nid: F-1{i:02d}\nstatus: ok\ntitle: 一般實驗紀錄第{i}號 分析流程\n---\n", encoding="utf-8")
        ensure(r)
        hits = query(r, "球差焦深對訊號的影響之前有沒有人做過？")
        t("稀有詞命中", any("F-001" in h for h in hits))
        t("只有兩個雙字詞不算命中", query(r, "球差和焦深") == [])
        t("無關提問無命中", query(r, "幫我寫一封請假信給老闆") == [])
        t("只撞常見詞不命中", query(r, "一般實驗紀錄分析流程") == [] or len(query(r, "一般實驗紀錄分析流程")) <= 5)
        t("排除已推列", query(r, "球差焦深", exclude=set(hits)) == [] if hits else True)
        t("不存在的專案", ensure(r / "nope") == "no-project")
        t("只給卡號也直查得到（F-115 與 F115）", any("F-115" in h for h in query(r, "F-115")) and any("F-115" in h for h in query(r, "看一下 F115")))
        (r / ".rsx" / "user-decisions").mkdir(parents=True, exist_ok=True)
        (r / ".rsx" / "user-decisions" / "UD-20261209-01.md").write_text(
            "---\nid: UD-20261209-01\nstatus: valid\ndate: 2026-12-09\ntitle: 測試定案\n---\n", encoding="utf-8")
        ensure(r)
        t("多段卡號 UD-20261209-01 直查得到", any("UD-20261209-01" in h for h in query(r, "UD-20261209-01 是什麼", "decisions")))
        # 同一張卡被擴充 glob 同時收進 ASSETS（tool 種類）不得讓 INDEX 崩潰
        lock_txt = (r / ".rsx" / "sle.lock").read_text(encoding="utf-8")
        (r / ".rsx" / "sle.lock").write_text(lock_txt + 'kb_assets: ".rsx/findings/*.md"\n', encoding="utf-8")
        t("跨目錄重疊來源不崩潰", ensure(r, force=True) == "built" and "F-001" in (r / OUT["index"]).read_text(encoding="utf-8"))
        (r / ".rsx" / "sle.lock").write_text(lock_txt, encoding="utf-8")
        # 資料夾型文件：改子檔標題要重建
        (r / "reports" / "pack").mkdir(parents=True, exist_ok=True)
        (r / "reports" / "pack" / "a.md").write_text("# 舊標題\n", encoding="utf-8")
        ensure(r)
        (r / "reports" / "pack" / "a.md").write_text("# 新標題換掉了\n", encoding="utf-8")
        t("資料夾子檔改內容會重建", ensure(r) == "built" and "新標題換掉了" in (r / OUT["assets"]).read_text(encoding="utf-8"))
        t("不存在的卡號不亂推", query(r, "F-999") == [])
        # .gitignore 排除的本機檔不進目錄（spec：MUST NOT 收錄被 gitignore 排除的檔）
        (r / "scripts").mkdir(exist_ok=True)
        (r / "scripts" / "private_probe.py").write_text('"""本機私有工具"""\n', encoding="utf-8")
        (r / "scripts" / "shared_probe.py").write_text('"""共用工具"""\n', encoding="utf-8")
        if subprocess.run(["git", "init", "-q", str(r)], capture_output=True).returncode == 0:
            (r / ".gitignore").write_text("scripts/private_probe.py\n", encoding="utf-8")
            ensure(r, force=True)
            a = (r / OUT["assets"]).read_text(encoding="utf-8")
            t("gitignore 排除的檔不收、其他照收", "private_probe" not in a and "shared_probe" in a)
            # 資料夾型來源的子檔也要過 gitignore（走 _prefetch_dirs 的批次路徑）
            (r / "reports" / "pack" / "a.md").write_text("# 公開子檔標題\n", encoding="utf-8")
            (r / "reports" / "pack" / "0private.md").write_text("# 私有子檔標題\n", encoding="utf-8")
            with (r / ".gitignore").open("a", encoding="utf-8") as fh:
                fh.write("reports/pack/0private.md\n")
            ensure(r, force=True)
            a = (r / OUT["assets"]).read_text(encoding="utf-8")
            t("資料夾子檔被 gitignore 排除就不取標題", "私有子檔標題" not in a and "公開子檔標題" in a)
            # 資料夾再多也一次問完：每個資料夾各開一次 git，大專案光檢查就要多好幾秒
            for i in range(3):
                (r / "reports" / f"pack{i}").mkdir()
                (r / "reports" / f"pack{i}" / "a.md").write_text(f"# 第 {i} 包\n", encoding="utf-8")
            real_run, asked = subprocess.run, []
            subprocess.run = lambda cmd, *a, **k: (asked.append(cmd) if "check-ignore" in cmd else None, real_run(cmd, *a, **k))[1]
            try:
                stale = check(r)
            finally:
                subprocess.run = real_run
            t("檢查目錄時，不管幾個資料夾都只問兩次 gitignore", len(asked) == 2 and OUT["assets"].name in stale)
            ensure(r)
            t("重建之後檢查就沒有過時的", check(r) == [])
            # 快取只活在一次呼叫：上一次 query 解析過的路徑，換掉後下一次 query 要重新解析
            q1 = query(r, "蝕刻坑壁角定義")
            _real(r / OUT["index"])
            t("query 結束後路徑快取已清空", _real.cache_info().currsize == 1 and query(r, "蝕刻坑壁角定義") == q1
              and _real.cache_info().currsize == 0)
        _self_check_unverified(Path(td), t)
    with tempfile.TemporaryDirectory() as td:
        _self_check_discovery(Path(td), t)
    with tempfile.TemporaryDirectory() as td:
        _self_check_elsewhere(Path(td), t)
    _self_check_elsewhere_edges(t)
    print("ALL PASS" if ok else "SOME FAILED")
    return 0 if ok else 1


def _self_check_discovery(r: Path, t) -> None:
    def put(rel, text):
        p = r / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    put(".rsx/sle.lock", 'contract: "x"\nkb_index: ".rsx/knowledge/*.md"\n')
    put("reports/_handoff/aaa.md", "# 舊題\n")
    put("reports/papers/a.md", "# 第一篇\n")
    put("reports/papers/b.md", "# 第二篇\n")
    put("experiments/a/EXP-7.md", "---\nid: EXP-7\nsuperseded_by: F8\n---\n# 甲\n")
    put("experiments/b/EXP-7.md", "---\nid: EXP7\ncorrections: 修正\n---\n# 乙\n")
    put(".rsx/findings/F8.md", "---\nid: F8\nsupersedes: EXP7\n---\n")
    put(".rsx/findings/F9.md", "---\nid: F9\nsuperseded_by: EXP-7\n---\n")
    put(".rsx/knowledge/DERIV-Window.md", "# 一個推導\n")
    ensure(r)
    a = (r / OUT["assets"]).read_text(encoding="utf-8")
    t("交接目錄不借題名、逐項另列；多篇合集標明份數", "交接資料（各項見下方逐列）" in a and "`aaa.md` · 舊題 → `reports/_handoff/aaa.md`" in a
      and "`_handoff` · 舊題" not in a and "第一篇（等 2 份）" in a)
    put("reports/_handoff/README.md", "# 當期入口\n")
    put("reports/papers/index.html", "<title>合輯</title>")
    put("reports/_handoff/key.md", "# sk-live-0123456789abcdef0123456789abcdef0123\n")
    put("docs/_handoff/x.md", "# 別處的同名資料夾\n")
    put("docs/_handoff/y.md", "# 第二份\n")
    a2 = (r / OUT["assets"]).read_text(encoding="utf-8") if ensure(r) == "built" else ""
    t("新增入口後增量更新；交接目錄有入口也不借題名，入口在逐項清單", "`_handoff` · 交接資料（各項見下方逐列） → `reports/_handoff/`" in a2
      and "`README.md` · 當期入口" in a2 and "合輯" in a2)
    t("像金鑰的標題不抄進目錄；別處同名資料夾不套交接特例", "sk-live" not in a2 and "`key.md` · key →" in a2
      and "別處的同名資料夾（等 2 份）" in a2)
    hits = query(r, "查EXP7", k=2)
    t("同號保留兩個路徑，截成一列仍警示", len(hits) == 2 and len(set(hits)) == 2
      and all("[同號" in row for row in hits) and query(r, "EXP-7", k=1) == hits[:1])
    a_row = next(row for row in hits if "experiments/a/" in row)
    b_row = next(row for row in hits if "experiments/b/" in row)
    t("同號時自己宣告的取代留在自己的路徑，不傳給另一份", "[已被 F8 取代]" in a_row and "[已被" not in b_row
      and "[部分更正]" in b_row and "[部分更正]" not in a_row)
    t("別張卡指向同號只標被指端待核，指向同號的新卡不被誤標", all("[取代關係待核：F8 宣稱取代此號]" in row for row in hits)
      and "[已被 EXP-7 取代]" in query(r, "F9", k=1)[0] and "待核" not in query(r, "F9", k=1)[0]
      and "待核" not in query(r, "F8", k=1)[0])
    put(".rsx/knowledge/DERIV-4H-Window-2.md", "# 帶數字段的具名卡\n")
    put("reports/_handoff/slug.md", "# 2026-12-16_research-knowledge-reuse 與 experiments/2026-12/plm_dislocation_detection_v2\n")
    put("reports/_handoff/dsn.md", "# 連線 postgres://user:pass@host:5432/db\n")
    a4 = (r / OUT["assets"]).read_text(encoding="utf-8") if ensure(r) == "built" else ""
    t("數字開頭的段也能點名；長 slug 與路徑標題保留，帶帳密的連線字串不抄", "DERIV-4H-Window-2" in query(r, "請看 deriv-4h-window-2", k=1)[0]
      and "research-knowledge-reuse" in a4 and "user:pass" not in a4)
    named = query(r, "看deriv-window的原文", k=1)
    t("具名卡精確命中，重疊來源同一路徑不報同號", len(named) == 1 and "DERIV-Window" in named[0]
      and "[同號" not in named[0] and not query(r, "DERIV-Window", exclude=set(named)))
    put("reports/_handoff/short.md", "# 存取鍵 AKIAIOSFODNN7EXAMPLE 已輪替\n")
    put("reports/_handoff/tail.md", "# " + "說明" * 50 + " ghp_0123456789abcdefghijklmnopqrstuvwxyz0123\n")
    put(".rsx/findings/F8.md", "---\nid: F8\nsupersedes: EXP7\nsuperseded_by: EXP-7\n---\n")
    a3 = (r / OUT["assets"]).read_text(encoding="utf-8") if ensure(r) == "built" else ""
    t("短金鑰與落在截斷邊界的金鑰都不進目錄", "AKIA" not in a3 and "ghp_" not in a3 and "`short.md` · short →" in a3 and "`tail.md` · tail →" in a3)
    loop = query(r, "EXP7", k=2) + query(r, "F8", k=1)
    t("同號卡的取代繞回自己的號時標解析失敗，不輸出確定的取代", "[狀態解析失敗]" in next(x for x in loop if "experiments/a/" in x)
      and "[已被" not in next(x for x in loop if "experiments/a/" in x) and "[狀態解析失敗]" in loop[-1] and "[已被" not in loop[-1])
    put(".rsx/findings/F8.md", "---\nid: F8\nsuperseded_by: F10\n---\n")
    put(".rsx/findings/F10.md", "---\nid: F10\nsuperseded_by: F11\n---\n")
    put(".rsx/findings/F11.md", "---\nid: F11\nsuperseded_by: EXP-7\n---\n")
    put("experiments/c/EXP-8.md", "---\nid: EXP-8\nsuperseded_by: EXP-9\n---\n")
    put("experiments/d/EXP-8.md", "---\nid: EXP-8\n---\n")
    put("experiments/e/EXP-9.md", "---\nid: EXP-9\nsuperseded_by: EXP-8\n---\n")
    put("experiments/f/EXP-9.md", "---\nid: EXP-9\n---\n")
    put("experiments/g/EXP-20.md", "---\nid: EXP-20\nsuperseded_by: F21\n---\n")
    put(".rsx/findings/F21.md", "---\nid: F21\n---\n# 正常取代不受連坐\n")
    put(".rsx/knowledge/K1.md", "# idAKIAIOSFODNN7EXAMPLE 卡片標題\n")
    ensure(r)
    idx = (r / OUT["index"]).read_text(encoding="utf-8")
    row = lambda frag: next(x for x in idx.splitlines() if frag in x)
    t("長鏈繞回同號時環上每一張都標解析失敗", all("[狀態解析失敗]" in row(f) and "[已被" not in row(f)
      for f in ("experiments/a/EXP-7.md", "findings/F8.md", "findings/F10.md", "findings/F11.md")))
    t("兩組同號互相取代也標解析失敗，沒宣告的那份與正常取代不受連坐", all("[狀態解析失敗]" in row(f) for f in ("experiments/c/EXP-8.md", "experiments/e/EXP-9.md"))
      and all("解析失敗" not in row(f) for f in ("experiments/d/EXP-8.md", "experiments/f/EXP-9.md", "findings/F21.md"))
      and "[已被 F21 取代]" in row("experiments/g/EXP-20.md"))
    t("緊貼字母的金鑰前綴也擋，卡片標題同樣不抄", "AKIA" not in idx and "`K1`" in idx)
    put("reports/_handoff/AKIAIOSFODNN7EXAMPLE.md", "# 檔名帶金鑰\n")
    t("檔名帶金鑰外形的檔不進目錄", ensure(r) in ("fresh", "built") and "AKIA" not in (r / OUT["assets"]).read_text(encoding="utf-8"))
    (r / "reports/_handoff/AKIAIOSFODNN7EXAMPLE.md").unlink()
    for name in ("sk-live-0123456789abcdef0123", "sk_proj_abcdefgh1jklmnopqrstuv", "sk-or-v1-" + "0a1f" * 16, "sk-" + "a1B2" * 9):
        put(f"reports/_handoff/{name}.md", "# 檔名帶金鑰\n")
        t(f"檔名是 {name[:8]}… 外形的檔不進目錄", ensure(r) in ("fresh", "built") and name not in (r / OUT["assets"]).read_text(encoding="utf-8"))
        (r / f"reports/_handoff/{name}.md").unlink()
    put("experiments/EXP-60_pk_design_matrix_analysis/EXP-60.md", "---\nid: EXP-60\n---\n# 資料夾名帶 pk_ 的正常實驗\n")
    t("資料夾名像 sk_／pk_ 加長描述的正常卡照收", ensure(r) and "`EXP-60`" in (r / OUT["index"]).read_text(encoding="utf-8"))
    t("環境字樣加分詞描述的路徑不算金鑰", not any(_KEYPATH_RE.search(x) for x in (
        "experiments/EXP-61_pk_test_design_matrix_analysis/EXP-61.md", "experiments/EXP-62_sk_test_split_validation_data/a.md",
        "experiments/EXP-64_rk_proj_regression_manifold_fit/a.md", "experiments/EXP-65_sk-ant-colony-optimization-run/a.md",
        "experiments/EXP-66_pk_test_run_20261216_results/a.md")))
    import contextlib, io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = main(["query", "資料夾名帶 pk_ 的正常實驗", "--root", str(r)])
    t("CLI query 跑得完並以查詢範圍收尾", not rc and "EXP-60" in buf.getvalue() and buf.getvalue().rstrip().splitlines()[-1].startswith("〔查詢範圍〕"))
    import shutil
    shutil.rmtree(r / "experiments/EXP-60_pk_design_matrix_analysis")
    put("experiments/h/EXP-50.md", "---\nid: EXP-50\nsupersedes: F51\n---\n")
    put("experiments/i/EXP-50.md", "---\nid: EXP-50\n---\n")
    put(".rsx/findings/F51.md", "---\nid: F51\nsupersedes: EXP-50\n---\n")
    ensure(r)
    t("用 supersedes 宣告、經同號卡的環也不輸出確定的取代", "[已被" not in next(x for x in (r / OUT["index"]).read_text(encoding="utf-8").splitlines() if "findings/F51.md" in x))
    for f in ("experiments/h/EXP-50.md", "experiments/i/EXP-50.md", ".rsx/findings/F51.md"):
        (r / f).unlink()
    for f in ("c/EXP-8", "d/EXP-8", "e/EXP-9", "f/EXP-9", "b/EXP-7"):
        (r / f"experiments/{f}.md").unlink()
    for f in ("F10", "F11"):
        (r / f".rsx/findings/{f}.md").unlink()
    put(".rsx/findings/F8.md", "---\nid: F8\nsupersedes: EXP7\n---\n")
    t("同號解消即恢復明確取代", ensure(r) == "built" and "[已被 F8 取代]" in query(r, "EXP7", k=1)[0]
      and ensure(r) == "fresh" and check(r) == [])


def _self_check_elsewhere_edges(t) -> None:
    """審查找到的邊界：squash 後 HEAD 再改、兩隊改同一路徑、git 失敗不快取、壞快取、路徑是目錄。"""
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        r = Path(td) / "repo"
        r.mkdir()

        def g(*a, cwd=r):
            subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)

        def put(rel, s, base=r):
            (base / rel).parent.mkdir(parents=True, exist_ok=True)
            (base / rel).write_text(s, encoding="utf-8")

        g("init", "-q", "-b", "main")
        g("config", "user.email", "t@example.invalid")
        g("config", "user.name", "t")
        put(".rsx/sle.lock", 'contract: "x"\n')
        put(".gitignore", ".rsx/run/\n.rsx/notes/\n")
        put(".rsx/findings/F1.md", "---\nid: F1\n---\n# 薄膜應力第一版\n")
        g("add", "-A")
        g("commit", "-qm", "base")
        g("checkout", "-qb", "feat")
        put(".rsx/findings/F1.md", "---\nid: F1\n---\n# 薄膜應力第二版\n")
        put(".rsx/findings/F8.md", "---\nid: F8\n---\n# 邊界層量測草案\n")
        g("add", "-A")
        g("commit", "-qm", "feat")
        g("checkout", "-q", "main")
        g("merge", "-q", "--squash", "feat")
        g("commit", "-qm", "squash")
        put(".rsx/findings/F1.md", "---\nid: F1\n---\n# 薄膜應力第三版\n")
        (r / ".rsx/findings/F8.md").unlink()
        g("add", "-A")
        g("commit", "-qm", "main moves on")
        t("squash 整合後 HEAD 再改，舊版不列為他處", not elsewhere(r)["rows"])
        for name, body in (("teamA", "甲隊的光學邊界推導"), ("teamB", "乙隊的光學邊界推導")):
            g("checkout", "-qb", name, "main")
            put(".rsx/findings/F6.md", f"---\nid: F6\n---\n# {body}\n")
            put(f".rsx/findings/F10-{name}.md", f"---\nid: F10\n---\n# {name} 的熱傳估算\n")
            put("experiments/EXP-70_pk_design_matrix_analysis/EXP-70.md", f"---\nid: EXP-70\n---\n# {name} 的設計矩陣\n")
            put(".rsx/findings/sk-live-0123456789abcdef0123.md", f"---\nid: F77\n---\n# {name} 的檔名帶金鑰\n")
            g("add", "-A")
            g("commit", "-qm", name)
        g("checkout", "-q", "main")
        rows = _rows(r, "index") if ensure(r) else []
        t("兩隊各改同一路徑時兩版都列", sum("光學邊界推導" in x for x in rows) == 2)
        t("他處之間同號不同檔有警示", sum("他處另有同號不同檔" in x for x in rows) == 2)
        t("他處卡的路徑規則與本工作樹一致", any("`EXP-70`" in x for x in rows) and not any("sk-live" in x for x in rows))
        cache = r / RUN / "elsewhere.json"
        for junk in ("[]", "null", '{"key": 1}', "{"):
            cache.write_text(junk, encoding="utf-8")
            t(f"壞快取（{junk}）不崩且重掃", bool(elsewhere(r)["rows"]))
        cache.unlink()
        real = globals()["_git"]
        globals()["_git"] = lambda root, *a, **k: None if a[0] == "log" else real(root, *a, **k)
        try:
            bad = elsewhere(r)
        finally:
            globals()["_git"] = real
        cool = elsewhere(r)
        (r / RUN / "elsewhere.failed").unlink()
        t("git 失敗時標失敗、不寫快取；冷卻內不重試，過後看得到", bool(bad.get("failed")) and not cache.exists() and bool(cool.get("failed")) and bool(elsewhere(r)["rows"]))
        hits = query(r, "併入前確認本工作樹的結論 git show", k=5)
        t("尾註的樣板字不會讓無關的他處卡命中", not any("他處未整合" in x for x in hits))
        from unittest.mock import patch
        import contextlib, io
        with patch.dict(globals(), elsewhere=lambda *_: 1 / 0):
            t("資產查詢不掃其他分支", "只查本工作樹" in scope_line(r, "assets"))
        for status in ("busy", "fresh", "unverified"):
            err, out = io.StringIO(), io.StringIO()
            with patch.dict(globals(), ensure=lambda *_: status, query=lambda *_: ["row"], find_root=lambda *_: r), contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
                rc = main(["query", "x", "--catalog", "assets"])
            t(f"查詢狀態 {status}", rc == 0 and ("row" in out.getvalue()) == (status != "unverified")
              and ("過期" in err.getvalue()) == (status == "busy") and ("無法核實" in err.getvalue()) == (status == "unverified"))
        t("範圍行依目錄說：assets 不宣稱比對過他處", "只查本工作樹" in scope_line(r, "assets") and "已一併比對" in scope_line(r, "index"))
        t("列尾指令加了引號", all('git show "' in x for x in rows if "他處未整合" in x))
        (r / RUN / "elsewhere.off").write_text("", encoding="utf-8")
        t("單一工作樹可用執行期目錄的開關關閉", not elsewhere(r)["rows"])
        (r / RUN / "elsewhere.off").unlink()
        g("checkout", "-qb", "dirside", "main")
        put(".rsx/knowledge/zzz.md", "# 目錄旁的正常卡\n")
        put(".rsx/knowledge/dir.md", "# 這裡是檔\n")
        g("add", "-A")
        g("commit", "-qm", "dirside")
        g("checkout", "-q", "main")
        put(".rsx/knowledge/dir.md/inner.md", "# 這裡是目錄\n")
        g("add", "-A")
        g("commit", "-qm", "dir on main")
        t("HEAD 同路徑是目錄時後面的卡不被丟掉", any("目錄旁的正常卡" in x["row"] for x in elsewhere(r)["rows"].get("index", [])))


def _self_check_elsewhere(td: Path, t) -> None:
    """多工作樹：別隊已提交的卡查得到並標來源；未提交、已併入、同內容的不列；ref 沒動不重掃。"""
    global _git
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

    def g(cwd: Path, *a: str) -> None:
        subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", *a], cwd=cwd, env=env, check=True, capture_output=True, timeout=60)

    def put(base: Path, rel: str, text: str) -> None:
        f = base / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")

    def commit(base: Path, msg: str) -> None:
        g(base, "add", "-A")
        g(base, "commit", "-q", "-m", msg)

    r, wa, wb, wd = td / "main", td / "wa", td / "wb", td / "wd"
    r.mkdir()
    try:
        g(r, "init", "-q", "-b", "main")
    except (OSError, subprocess.SubprocessError):
        print("skip 多工作樹自檢：git 不可用")
        return
    put(r, ".rsx/sle.lock", 'contract: "x"\n')
    put(r, ".gitignore", ".rsx/run/\n.rsx/notes/\nprivate/\n")
    put(r, ".rsx/findings/F1.md", "---\nid: F1\nstatus: draft\n---\n# 邊界條件初稿\n")
    commit(r, "base")
    g(r, "worktree", "add", "-q", "-b", "teamA", str(wa))
    g(r, "worktree", "add", "-q", "-b", "teamB", str(wb))
    put(wa, ".rsx/findings/F2.md", "---\nid: F2\nstatus: verified\n---\n# 窗口平衡推導完成\n")
    put(wa, ".rsx/findings/F1.md", "---\nid: F1\nstatus: withdrawn\n---\n# 邊界條件初稿已撤回\n")
    put(wa, ".rsx/findings/F3.md", "---\nid: F3\n---\n# 兩邊各自寫出相同內容\n")
    put(wa, ".rsx/knowledge/DERIV-視窗.md", "# 視窗列數推導\n")
    put(wa, "experiments/x/EXP-9.md", "---\nid: EXP-9\nstatus: aborted\n---\n# 能量法路線中止\n")
    put(wa, "experiments/x/notes.md", "# 不是卡\n")
    commit(wa, "A 隊成果")
    put(wa, ".rsx/findings/F99.md", "---\nid: F99\n---\n# 未提交草稿窗口平衡\n")
    put(wa, "private/blind.md", "# 盲測資料\n")
    put(wb, ".rsx/findings/F2-other.md", "---\nid: F2\n---\n# 另一題撞到同號\n")
    commit(wb, "B 隊成果")
    put(r, ".rsx/findings/F3.md", "---\nid: F3\n---\n# 兩邊各自寫出相同內容\n")
    commit(r, "main 同內容")
    g(r, "worktree", "add", "-q", "--detach", str(wd))
    put(wd, ".rsx/findings/F7.md", "---\nid: F7\n---\n# 分離頭工作樹的結果\n")
    commit(wd, "detached")

    ensure(r), ensure(wb)
    hit = query(r, "窗口平衡推導完成", k=3)
    t("別隊已提交的新卡查得到並標來源", any("`F2`" in x and "他處未整合：teamA@" in x and "新卡" in x and "git show" in x for x in hit))
    allrows = "\n".join(_rows(r, "index"))
    t("未提交、被忽略與非卡檔案不外流", "F99" not in allrows and "blind" not in allrows and "notes.md" not in allrows)
    t("同內容不重列，修訂卡標同路徑內容不同", "F3.md` 〔" not in allrows and
      any("已撤回" in x and "同路徑內容不同" in x for x in query(r, "F1", k=3)))
    t("具名卡、中文檔名、中止的實驗與分離頭工作樹都列得到", any("DERIV-視窗" in x and "他處" in x for x in query(r, "DERIV-視窗", k=2))
      and any("aborted" in x and "他處" in x for x in query(r, "EXP-9", k=1)) and any("分離頭工作樹@" in x for x in query(r, "F7", k=1)))
    b = query(wb, "F2", k=3)
    t("他處同號不同檔有警示，各工作樹只看得到已提交的", any("本工作樹有同號不同檔" in x for x in b) and any("F2-other.md`" in x and "他處" not in x for x in b)
      and "F99" not in "\n".join(_rows(wb, "index")))
    line = scope_line(r)
    t("查詢範圍說明版本與未併入數", "HEAD=" in line and "3 個未併入的分支" in line and "零命中不等於沒做過" in line)
    real, calls = _git, []

    def spy(root, *a, **kw):
        calls.append(a[0])
        return real(root, *a, **kw)
    _git = spy
    try:
        elsewhere(r)
        t("ref 沒動就不重掃歷史", "log" not in calls)
        put(wa, ".rsx/findings/F5.md", "---\nid: F5\n---\n# 後續補充的對照結果\n")
        commit(wa, "A 隊新卡")
        calls.clear()
        t("別隊再提交後下一次查詢就看得到", any("F5" in x for x in query(r, "F5", k=1)) and "log" in calls)
    finally:
        _git = real
    os.environ["SLE_KB_ELSEWHERE"] = "0"
    try:
        t("可關閉：不列他處卡", "他處" not in "\n".join(_rows(r, "index")) and "只有本工作目錄" in scope_line(r))
    finally:
        del os.environ["SLE_KB_ELSEWHERE"]
    g(r, "merge", "-q", "--no-edit", "teamA")
    t("併入後回到本地列，不再標他處", ensure(r) in ("built", "fresh") and
      all("他處" not in x for x in query(r, "窗口平衡推導完成", k=1)) and "2 個未併入的分支" in scope_line(r))
    nogit = td / "plain"
    put(nogit, ".rsx/sle.lock", 'contract: "x"\n')
    put(nogit, ".rsx/findings/F1.md", "---\nid: F1\n---\n# 純目錄專案\n")
    t("不是 git 專案照常查詢", ensure(nogit) == "built" and len(query(nogit, "F1", k=1)) == 1 and elsewhere(nogit)["rows"] == {})


def _self_check_unverified(td: Path, t) -> None:
    """gitignore 無法核實時失敗關閉：用假 subprocess.run 模擬逾時、git 起不來、git 壞掉。"""
    t("KB_FORMAT＝5：升版重建目錄標題與同號提示", KB_FORMAT == 5)
    def mk(path: Path) -> Path:
        (path / ".rsx" / "findings").mkdir(parents=True)
        (path / "scripts").mkdir()
        (path / ".rsx" / "sle.lock").write_text("contract: x\n", encoding="utf-8")
        (path / "scripts" / "public_probe.py").write_text('"""公開工具"""\n', encoding="utf-8")
        return path

    def fake(mode: str, calls: list):
        def run(*a, **kw):
            calls.append(a)
            if mode == "timeout":
                raise subprocess.TimeoutExpired(a[0], 1)
            if mode == "oserror":
                raise FileNotFoundError("git")
            rc = 128
            if mode == "partial" and "--stdin" not in a[0]:
                rc = 128 if "bad" in a[0][-1] else 1
            return subprocess.CompletedProcess(a[0], rc, b"", b"")
        return run

    def snap(pr: Path) -> list:
        return [(pr / f).read_bytes() if (pr / f).exists() else None for f in (*OUT.values(), RUN / "cache.json")]

    real_run, calls = subprocess.run, []
    pg = mk(td / "ign_git")
    if subprocess.run(["git", "init", "-q", str(pg)], capture_output=True).returncode == 0:
        (pg / ".gitignore").write_text("scripts/private_*.py\n", encoding="utf-8")
        t("gitignore 失敗關閉：基準建置", ensure(pg) == "built")
        (pg / "scripts" / "private_new.py").write_text('"""私有工具"""\n', encoding="utf-8")
        base = snap(pg)
        stamp = pg / RUN / "ignore-unverified"
        for mode in ("timeout", "oserror", "128"):
            stamp.unlink(missing_ok=True)
            subprocess.run = fake(mode, calls)
            try:
                res, bad = ensure(pg), check(pg)
            finally:
                subprocess.run = real_run
            t(f"git 專案 {mode}：回 unverified、目錄與 cache 位元組不變、寫冷卻戳記、check 說無法核實",
              res == "unverified" and snap(pg) == base and stamp.exists() and bad == ["（gitignore 無法核實，目錄未檢查）"])
        calls.clear()
        subprocess.run = fake("timeout", calls)
        try:
            res = ensure(pg)
        finally:
            subprocess.run = real_run
        t("冷卻 60 秒內第二次 ensure 不呼叫 subprocess", res == "unverified" and calls == [])
        os.utime(stamp, (time.time() + 3.2e7,) * 2)
        t("戳記在未來（時鐘回撥）不算冷卻；git 恢復：重建、私有檔不收、戳記清掉",
          ensure(pg) in ("built", "fresh") and "private_new" not in (pg / OUT["assets"]).read_text(encoding="utf-8") and not stamp.exists())
        # 逐檔部分 128、部分 1：只排除 128 的
        subprocess.run = fake("partial", calls)
        try:
            got = _git_ignored(pg, [pg / "scripts" / "ok_a.py", pg / "scripts" / "bad_b.py", pg / "scripts" / "ok_c.py"])
        finally:
            subprocess.run = real_run
        t("批次 128、逐檔部分 128：只排除回 128 的", got == {pg / "scripts" / "bad_b.py"})
        # 子目錄專案：根沒有 .git、上層有
        sub = mk(pg / "subproj")
        t("子目錄專案（上層有 .git）視為 git 樹", _in_git(sub) and not (sub / ".git").exists())
        subprocess.run = fake("timeout", calls)
        try:
            res = ensure(sub)
        finally:
            subprocess.run = real_run
        t("子目錄專案批次逾時也是 unverified、不寫目錄", res == "unverified" and not (sub / OUT["index"]).exists())
    else:
        print("SKIP 本機沒有 git，gitignore 失敗關閉案例未跑")
    with tempfile.TemporaryDirectory() as td2:  # td 本身是 git 樹（上面 git init 過），非 git 案例要另開
        pn = mk(Path(td2) / "ign_nogit")
        if _in_git(pn):
            print("SKIP 暫存目錄的上層有 git，非 git 案例未跑")
            return
        subprocess.run = fake("timeout", calls)
        try:
            res = ensure(pn)
        finally:
            subprocess.run = real_run
        t("非 git 專案 git 逾時照常建置", res == "built" and (pn / OUT["index"]).exists())
        from unittest.mock import patch
        with patch(__name__ + ".ensure", lambda *a, **k: "unverified"):
            t("build 無法核實 gitignore 時結束碼 3", main(["build", "--root", str(pn)]) == 3)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", nargs="?", choices=["build", "check", "query"])
    ap.add_argument("text", nargs="?")
    ap.add_argument("--root", default=".")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--catalog", default="index", choices=list(OUT))
    ap.add_argument("-k", type=int, default=5)
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args(argv)
    if a.self_check:
        return _self_check()
    root = find_root(a.root)
    if not root:
        print("找不到 .rsx/sle.lock（不是 SLE 專案）", file=sys.stderr)
        return 2
    if a.cmd == "build":
        res = ensure(root, force=a.force)
        print(res)
        if res == "unverified":
            print("gitignore 無法核實（git 逾時、起不來或整個出錯），目錄未重建；60 秒冷卻內 --force 也不會重跑 git", file=sys.stderr)
            return 3
        return 0
    if a.cmd == "check":
        stale = check(root)
        print("過時：" + "、".join(stale) if stale else "最新")
        return 1 if stale else 0
    if a.cmd == "query":
        status = ensure(root)
        if status == "busy":
            print("索引正在重建，結果可能過期或不完整，稍後請重查", file=sys.stderr)
        if status == "unverified":
            print("gitignore 無法核實，目錄未更新，不輸出任何列", file=sys.stderr)
            return 0
        for line in query(root, a.text or "", a.catalog, a.k):
            print(line)
        print(scope_line(root, a.catalog))
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
