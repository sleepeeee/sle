"""審查對象固定：審查證據綁 base 提交、逐檔 sha256（含未追蹤檔）、diff 總 hash。

  python scripts/review_pin.py pin --out FILE [--scope PATH…]   # 審查前拍快照（--scope 外的髒檔記為 excluded，不算審過）
  python scripts/review_pin.py verify FILE [--rev REV]          # 對照工作樹或某提交；掃入未審路徑／審後被改 → exit 1
  python scripts/review_pin.py --self-check

增量審查判準（審後變更）：被釘住的檔 hash 變了，或出現未釘住的路徑；其中凡屬可分發路徑（skills|scripts|hooks|prompts|
templates…）一律要求對「變更清單」做增量審查；只動文件類檔案只記錄、不擋。
shortcut: 只比 sha256、不存行級 delta；blob 寫進 git object db 供人工 `git diff <blob>` 對照，gc 前（預設 2 週）有效；
要長期保存審查證據時改存 refs/sle-review/*。
"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release import DIST_RE, git, git_bytes, hash_blob  # noqa: E402


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _dirty(cwd: Path) -> list[str]:
    tracked = git("diff", "--name-only", "HEAD", cwd=cwd).stdout.split()
    return sorted(set(tracked + git("ls-files", "--others", "--exclude-standard", cwd=cwd).stdout.split()))


def pin(cwd: Path, scope: list[str] | None = None) -> dict:
    base = git("rev-parse", "HEAD", cwd=cwd).stdout.strip()
    files, excluded = {}, []
    for rel in _dirty(cwd):
        if scope and not any(rel == s or rel.startswith(s.rstrip("/") + "/") for s in scope):
            excluded.append(rel)
            continue
        p = cwd / rel
        if p.is_file():
            data = p.read_bytes()
            oid = hash_blob(cwd, data)
            files[rel] = {"sha256": sha(data), "blob": oid}
        else:
            files[rel] = {"sha256": "<deleted>", "blob": None}
    snap = sha("\n".join(f"{k}\0{v['sha256']}" for k, v in sorted(files.items())).encode())
    return {"base": base, "files": files, "excluded": excluded, "snapshot": snap}


def verify(pin_file: Path, cwd: Path, rev: str | None = None, since: str | None = None) -> dict:
    """since：比對起點（land 傳 target 當前值）；省略則用 pin 當時的 base。"""
    pf = json.loads(Path(pin_file).read_text(encoding="utf-8"))
    pinned = pf["files"]
    if rev:  # 提交模式：以 pin.base..rev 的變更為準
        cur = {}
        for rel in git("diff", "--name-only", since or pf["base"], rev, cwd=cwd).stdout.split():
            b = git_bytes("show", f"{rev}:{rel}", cwd=cwd)
            cur[rel] = sha(b) if b is not None else "<deleted>"
    else:
        cur = {}
        for rel in _dirty(cwd):
            p = cwd / rel
            cur[rel] = sha(p.read_bytes()) if p.is_file() else "<deleted>"
    swept = sorted(r for r in cur if r not in pinned)
    changed = sorted(r for r in cur if r in pinned and cur[r] != pinned[r]["sha256"])
    gone = sorted(r for r in pinned if r not in cur and pinned[r]["sha256"] != "<deleted>")
    probs = []
    if swept:
        probs.append(f"掃入未審查路徑 {swept[:6]}")
    if changed:
        probs.append(f"審後內容已變 {changed[:6]}")
    if gone:
        probs.append(f"審過的檔不在目標裡 {gone[:6]}")
    delta = sorted(set(swept + changed + gone))
    return {"ok": not probs, "problems": probs, "delta": delta,
            "needs_incremental_review": any(DIST_RE.match(f) for f in delta), "snapshot": pf["snapshot"]}


def self_check() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        g = lambda *a: git(*a, cwd=repo)  # noqa: E731
        g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
        (repo / "skills").mkdir(); (repo / "scripts").mkdir()
        (repo / "skills/a.md").write_text("a", encoding="utf-8"); (repo / "scripts/y.py").write_text("y", encoding="utf-8")
        g("add", "-A"); g("commit", "-q", "-m", "init")
        base = g("rev-parse", "HEAD").stdout.strip()
        # 本線改 skills/a.md；他線同時改了 scripts/y.py（a2417ee 的情境）
        (repo / "skills/a.md").write_text("a2", encoding="utf-8"); (repo / "scripts/y.py").write_text("y2", encoding="utf-8")
        pf = repo.parent / "pin-test.json"
        pf.write_text(json.dumps(pin(repo, scope=["skills"])), encoding="utf-8")
        assert json.loads(pf.read_text(encoding="utf-8"))["excluded"] == ["scripts/y.py"], "他線改動必須記為 excluded"
        g("add", "-A"); g("commit", "-q", "-m", "git add -A 掃進他線")
        r = verify(pf, repo, rev="HEAD")
        assert not r["ok"] and r["needs_incremental_review"] and "scripts/y.py" in r["delta"], f"掃入他線改動必須被抓到：{r}"
        g("reset", "-q", "--soft", base); g("reset", "-q")
        g("add", "--", "skills/a.md"); g("commit", "-q", "--only", "-m", "只收本線", "--", "skills/a.md")
        assert verify(pf, repo, rev="HEAD")["ok"], "只收審過的路徑應通過"
        (repo / "skills/a.md").write_text("a3", encoding="utf-8"); g("commit", "-q", "--only", "-m", "審後又改", "--", "skills/a.md")
        r = verify(pf, repo, rev="HEAD")
        assert not r["ok"] and r["delta"] == ["skills/a.md"] and r["needs_incremental_review"], f"審後變更要要求增量審查：{r}"
    print("[review_pin] self-check OK")


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["--self-check"]:
        self_check()
    elif a[:1] == ["pin"] and "--out" in a:
        out = Path(a[a.index("--out") + 1])
        scope = None
        if "--scope" in a:
            scope = []
            for x in a[a.index("--scope") + 1:]:
                if x.startswith("--"):
                    break
                scope.append(x.replace("\\", "/"))
        out.write_text(json.dumps(pin(Path.cwd(), scope), indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"[review_pin] 已釘住 → {out}")
    elif a[:1] == ["verify"] and len(a) >= 2:
        res = verify(Path(a[1]), Path.cwd(), a[a.index("--rev") + 1] if "--rev" in a else None)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        sys.exit(0 if res["ok"] else 1)
    else:
        print(__doc__)
        sys.exit(2)
