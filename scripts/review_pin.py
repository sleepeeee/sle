"""審查對象固定：審查證據綁 base 提交、逐檔 sha256（含未追蹤檔）與 Git 檔案形態、diff 總 hash。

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
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release import git, git_bytes, gz, hash_blob, is_distributable  # noqa: E402


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _dirty(cwd: Path) -> list[str]:
    tracked = gz("diff", "--name-only", "HEAD", cwd=cwd)
    return sorted(set(tracked + gz("ls-files", "--others", "--exclude-standard", cwd=cwd)))


def _fs_class(p: Path) -> str:
    """工作樹上這顆檔的「形態」：file｜link｜missing。

    只分普通檔與非普通檔，不分 100644／100755：executable 位元在 Windows（core.filemode=false）
    本來就讀不準，比它只會假紅。120000（symlink）與 160000（gitlink）才是差別所在——
    同樣的 blob 換成連結後，摘要查不動，內容卻能被人搬到別處（第 6 輪審查 R6-M03）。
    """
    if not os.path.lexists(p):
        return "missing"
    from release import is_link  # 同一支連結判準（Windows junction 也算），不在這裡重寫一份
    return "link" if is_link(p) else "file"


def _git_class(cwd: Path, rev: str, rel: str) -> str:
    """提交裡這顆檔的形態：看 tree entry 的 mode，不看 blob 內容（內容由 sha256 那欄管）。"""
    out = git("ls-tree", rev, "--", rel, cwd=cwd).stdout.strip()
    if not out:
        return "missing"
    mode = out.split(" ", 1)[0]
    return "file" if mode == "100644" or mode == "100755" else ("link" if mode == "120000" else f"mode:{mode}")


def _tree_mode(cwd: Path, rev: str, rel: str) -> str | None:
    """提交裡這顆檔的**確切** Git mode（100644／100755／120000／160000）；該提交裡沒有它就回 None。

    `_git_class` 把 100644 與 100755 一起收成 "file"（Windows 的 executable 位元讀不準，比它只會假紅），
    但「存起來」不必跟著丢精度：pin 存確切 mode，verify 才分得出 644↔755 的翻轉——鉤子腳本被改成可執行、
    或技能檔莫名其妙變成 755，blob 不變、sha256 查不出（第 7 輪審查 R7-M05）。
    兩種形态不合并成一個欄位：`mode` 講工作樹/ tree 的粗形態，`git_mode` 講提交裡的確切 mode。
    """
    out = git("ls-tree", rev, "--", rel, cwd=cwd).stdout.strip()
    return out.split(" ", 1)[0] if out else None


def pin(cwd: Path, scope: list[str] | None = None) -> dict:
    base = git("rev-parse", "HEAD", cwd=cwd).stdout.strip()
    files, excluded = {}, []
    for rel in _dirty(cwd):
        if scope and not any(rel == s or rel.startswith(s.rstrip("/") + "/") for s in scope):
            excluded.append(rel)
            continue
        p = cwd / rel
        gm = _tree_mode(cwd, "HEAD", rel)  # 未追蹤檔在 HEAD 裡沒有 mode → None（比對時跳過，不猜）
        if p.is_file():
            data = p.read_bytes()
            oid = hash_blob(cwd, data)
            files[rel] = {"sha256": sha(data), "blob": oid, "mode": _fs_class(p), "git_mode": gm}
        else:
            files[rel] = {"sha256": "<deleted>", "blob": None, "mode": _fs_class(p), "git_mode": gm}
    snap = sha("\n".join(f"{k}\0{v['sha256']}\0{v['mode']}\0{v['git_mode']}"
                         for k, v in sorted(files.items())).encode())
    return {"base": base, "files": files, "excluded": excluded, "snapshot": snap}


def verify(pin_file: Path, cwd: Path, rev: str | None = None, since: str | None = None) -> dict:
    """since：比對起點（land 傳 target 當前值）；省略則用 pin 當時的 base。"""
    pf = json.loads(Path(pin_file).read_text(encoding="utf-8"))
    pinned = pf["files"]
    if rev:  # 提交模式：以 pin.base..rev 的變更為準
        cur = {}
        for rel in gz("diff", "--name-only", since or pf["base"], rev, cwd=cwd):
            b = git_bytes("show", f"{rev}:{rel}", cwd=cwd)
            cur[rel] = {"sha256": sha(b) if b is not None else "<deleted>",
                        "mode": _git_class(cwd, rev, rel), "git_mode": _tree_mode(cwd, rev, rel)}
    else:
        cur = {}
        for rel in _dirty(cwd):
            p = cwd / rel
            # 工作樹沒有「Git mode」這回事，退而取 HEAD 裡的那一份：pin 之後被 commit 成 755 也查得出來。
            cur[rel] = {"sha256": sha(p.read_bytes()) if p.is_file() else "<deleted>",
                        "mode": _fs_class(p), "git_mode": _tree_mode(cwd, "HEAD", rel)}
    swept = sorted(r for r in cur if r not in pinned)
    changed = sorted(r for r in cur if r in pinned and cur[r]["sha256"] != pinned[r]["sha256"])
    # 形態與內容分開比：mode-only 的改動（普通檔↔symlink）blob 不變，只比 sha256 查不出來。
    nomode = sorted(r for r in cur if r in pinned and not pinned[r].get("mode"))
    modediff = sorted(r for r in cur if r in pinned and pinned[r].get("mode")
                      and cur[r]["mode"] != pinned[r]["mode"])
    gitmode = sorted(r for r in cur if r in pinned and pinned[r].get("git_mode") and cur[r].get("git_mode")
                     and cur[r]["git_mode"] != pinned[r]["git_mode"])
    gone = sorted(r for r in pinned if r not in cur and pinned[r]["sha256"] != "<deleted>")
    probs = []
    if swept:
        probs.append(f"掃入未審查路徑 {swept[:6]}")
    if changed:
        probs.append(f"審後內容已變 {changed[:6]}")
    if modediff:
        probs.append(f"審後檔案形態已變 {modediff[:6]}（內容沒變但已不是普通檔，或反過來）")
    if gitmode:
        probs.append(f"審後 Git 檔案模式已變 {gitmode[:6]}（例如 100644↔100755：blob 不變、sha256 查不出）")
    if nomode:
        probs.append(f"pin 沒綁檔案形態（0.8.187 之前的舊格式），證據不足，重新釘住 {nomode[:6]}")
    if gone:
        probs.append(f"審過的檔不在目標裡 {gone[:6]}")
    delta = sorted(set(swept + changed + modediff + gitmode + nomode + gone))
    return {"ok": not probs, "problems": probs, "delta": delta,
            # 判準與 land／pre-push 同一份：只改 manifest 也算動到分發內容，得要求補審（第 7 輪審查 R7-C01）。
            "needs_incremental_review": any(is_distributable(f) for f in delta), "snapshot": pf["snapshot"]}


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

        # R6-M03（第 6 輪審查）：pin 過去只綁 blob，不綁 Git 檔案形態。普通檔換成 symlink（120000）
        # 時 blob 一模一樣，只比 sha256 的 verify 照樣綠，等於審查過的是普通檔、落地的是連結。
        # 一正一反：①內容與形態都沒變 → 必須 ok（少了這條，「形態比對」寫成永真也能全綠）
        #            ②同 blob 換 symlink → 必須紅在「形態」
        #            ③舊 pin（沒有 mode 欄）→ 必須判證據不足，不得當成比對過
        g("reset", "-q", "--hard", base)
        (repo / "skills/m.md").write_text("a", encoding="utf-8")
        pfm = repo.parent / "pin-mode.json"
        pfm.write_text(json.dumps(pin(repo, scope=["skills"])), encoding="utf-8")
        assert json.loads(pfm.read_text(encoding="utf-8"))["files"]["skills/m.md"]["mode"] == "file", \
            "工作樹普通檔要釘成 file"
        g("add", "--", "skills/m.md"); g("commit", "-q", "--only", "-m", "普通檔 m", "--", "skills/m.md")
        r = verify(pfm, repo, rev="HEAD")
        assert r["ok"], f"內容與形態都沒變就必須放行（正向對照）：{r}"
        # 用 plumbing 造「同內容、換形態」的提交：本機不一定有建 symlink 的權限，不能靠 os.symlink
        oid = git("hash-object", "-w", "--stdin", cwd=repo, input="a").stdout.strip()
        with tempfile.TemporaryDirectory() as itmp:
            env = {"GIT_INDEX_FILE": str(Path(itmp) / "index")}
            git("read-tree", "HEAD", cwd=repo, env=env)
            git("update-index", "--add", "--cacheinfo", f"120000,{oid},skills/m.md", cwd=repo, env=env)
            tree = git("write-tree", cwd=repo, env=env).stdout.strip()
        c = git("commit-tree", tree, "-p", "HEAD", "-m", "同內容改成 symlink", cwd=repo).stdout.strip()
        assert git("ls-tree", c, "--", "skills/m.md", cwd=repo).stdout.startswith("120000"), "反例沒做成 symlink"
        assert sha(git_bytes("show", f"{c}:skills/m.md", cwd=repo)) == sha(git_bytes("show", f"HEAD:skills/m.md", cwd=repo)), \
            "反例必須是 mode-only（blob 要相同），否則驗的是內容"
        r = verify(pfm, repo, rev=c)
        assert not r["ok"] and r["delta"] == ["skills/m.md"] and "形態" in " ".join(r["problems"]), \
            f"mode-only 改動必須被抓到：{r}"
        # R7-M05（第 7 輪審查）：上面那條抓的是「普通檔↔symlink」；`_git_class` 把 100644 與 100755 都收成
        #        "file"，所以 644↔755 翻轉（hook 腳本變成可執行、技能檔莫名拿到執行位）兩關都查不出——
        #        blob 不變、sha256 不變。pin 現在另存提交裡的確切 mode（`git_mode`，與粗形態分开存，不合并）。
        #        走真實流程：改一支已追蹤的腳本 → 拍 pin（此時 HEAD 裡是 100644）→ 提交。
        #        一正一反：①照樣 100644 提交 → 必須 ok（少了這條，「比 git_mode」寫成永真也能全綠）
        #                  ②同 blob 改 100755 提交 → 必須紅在「Git 檔案模式」
        (repo / "scripts" / "h.py").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
        g("add", "--", "scripts/h.py")
        g("commit", "-q", "--only", "-m", "hook 100644", "--", "scripts/h.py")
        (repo / "scripts" / "h.py").write_text("#!/bin/sh\necho hi2\n", encoding="utf-8")  # 本輪要改的就是這支
        pfh = repo.parent / "pin-hook.json"
        pfh.write_text(json.dumps(pin(repo, scope=["scripts"])), encoding="utf-8")
        got_mode = json.loads(pfh.read_text(encoding="utf-8"))["files"]["scripts/h.py"]["git_mode"]
        assert got_mode == "100644", f"已追蹤的腳本要把提交裡的確切 mode 釘下來（得到 {got_mode!r}）"
        oidh = git("hash-object", "-w", "--stdin", cwd=repo, input="#!/bin/sh\necho hi2\n").stdout.strip()

        def _commit_hook(mode: str, msg: str) -> str:
            with tempfile.TemporaryDirectory() as itmp2:
                env2 = {"GIT_INDEX_FILE": str(Path(itmp2) / "index")}
                git("read-tree", "HEAD", cwd=repo, env=env2)
                git("update-index", "--add", "--cacheinfo", f"{mode},{oidh},scripts/h.py", cwd=repo, env=env2)
                tree = git("write-tree", cwd=repo, env=env2).stdout.strip()
            return git("commit-tree", tree, "-p", "HEAD", "-m", msg, cwd=repo).stdout.strip()

        c6 = _commit_hook("100644", "照樣 644")
        assert git("ls-tree", c6, "--", "scripts/h.py", cwd=repo).stdout.startswith("100644")
        assert verify(pfh, repo, rev=c6)["ok"], "內容與模式都沒變就必須放行（正向對照）"
        c7 = _commit_hook("100755", "同內容改成 755")
        assert git("ls-tree", c7, "--", "scripts/h.py", cwd=repo).stdout.startswith("100755"), "反例沒做成 755"
        assert sha(git_bytes("show", f"{c7}:scripts/h.py", cwd=repo)) == sha(
            git_bytes("show", f"{c6}:scripts/h.py", cwd=repo)), "反例必須是 mode-only（blob 要相同）"
        r = verify(pfh, repo, rev=c7)
        assert not r["ok"] and r["delta"] == ["scripts/h.py"] and "Git 檔案模式" in " ".join(r["problems"]), \
            f"644→755 的 mode-only 改動必須被抓到：{r}"
        old = json.loads(pfm.read_text(encoding="utf-8"))
        for v in old["files"].values():
            v.pop("mode", None)
        pfo = repo.parent / "pin-old.json"
        pfo.write_text(json.dumps(old), encoding="utf-8")
        r = verify(pfo, repo, rev="HEAD")
        assert not r["ok"] and "pin 沒綁檔案形態" in " ".join(r["problems"]), f"舊格式 pin 要判證據不足：{r}"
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
