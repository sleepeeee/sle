"""審查對象固定：審查證據綁 base 提交、逐檔 sha256（含未追蹤檔）與 Git 檔案形態、diff 總 hash。

  python scripts/review_pin.py pin --out FILE [--scope PATH…]   # 審查前拍快照（--scope 外的髒檔記為 excluded，不算審過）
  python scripts/review_pin.py verify FILE [--rev REV [--since BASE]]          # 對照工作樹或某提交；掃入未審路徑／審後被改 → exit 1
  python scripts/review_pin.py --self-check

任何快照差異（含文件）都會拒絕。needs_incremental_review 保留相容，表示涉及分發差異或無法核實，
不指示加輪。輪滿後依 RELEASE.md「審後修補」核對原釘與已驗收提交。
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
from release import change_set, git, git_blob, git_down, gz_ok, hash_blob, is_distributable, tree_mode  # noqa: E402


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _dirty(cwd: Path) -> tuple[list[str], str | None]:
    """工作樹相對 HEAD 的髒檔（含未追蹤）。回 `(清單, 錯誤)`：查不了就回錯誤，不准回空清單當成「沒改」（R8-M03）。"""
    tracked, e1 = gz_ok("diff", "--name-only", "HEAD", "--no-renames", cwd=cwd)
    if e1:
        return [], e1
    untracked, e2 = gz_ok("ls-files", "--others", "--exclude-standard", cwd=cwd)
    if e2:
        return [], e2
    # --no-renames：改名要同時看見舊路徑（被刪）與新路徑（新增），只釘新路徑等於把分發檔的刪除留在未審區（R8-C02）。
    return sorted(set(tracked + untracked)), None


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


def _class_of(mode: str | None) -> str:
    """把提交裡的確切 mode 收成粗形態（file｜link｜missing｜mode:xxx）。純函式，不讀 Git。

    第 9 輪審查 R9-m01：這裡以前自己有 `_git_class`／`_tree_mode` 兩支各叫一次 `git ls-tree`，
    而且都不看 returncode——`git` 查不了時回空輸出，兩支都把「查不了」讀成「提交裡沒有這顆檔」。
    mode 的判準只准住在 `release.tree_mode` 一份；粗形態由它派生，不再自己讀第二次。
    粗形態把 100644 與 100755 收成同一個 "file"（Windows 的 executable 位元讀不準，比它只會假紅），
    但 pin 存的是確切 mode，verify 才分得出 644↔755 的翻轉（第 7 輪審查 R7-M05）。
    """
    if mode is None:
        return "missing"
    return "file" if mode in ("100644", "100755") else ("link" if mode == "120000" else f"mode:{mode}")


def _tree_mode(cwd: Path, rev: str, rel: str) -> tuple[str | None, str | None]:
    """提交裡這顆檔的確切 Git mode，轉接 `release.tree_mode`；回 `(mode, 錯誤)`，「不存在」與「查不了」分開。

    保留這個名字只為讓自測的反例斷言讀得順；它不自己叫 Git，因此不會和 land／verify 讀出兩套事實。
    """
    return tree_mode(cwd, rev, rel)


def _index_mode(cwd: Path, rel: str) -> tuple[str | None, str | None]:
    """index 裡這顆檔的確切 mode（`git ls-files -s`）；尚未暫存回 `(None, None)`。

    第 8 輪審查 R8-M01：pin 過去從 **HEAD** 取 mode，新增檔在 HEAD 裡根本不存在 → `git_mode` 必定是 None，
    而 verify 只比「兩側都有值」的 mode，於是審查後把新檔從 100644 改成 100755 完全查不出來。
    改讀 index 才對得上「我正在審的這份內容」——已暫存的新檔有確切 mode，未暫存的才退回工作樹推定。
    """
    r = git("ls-files", "-s", "--", rel, cwd=cwd)
    if r.returncode != 0:
        return None, f"`git ls-files -s -- {rel}` 失敗（{r.stderr.strip()[:100]}）"
    out = r.stdout.strip()
    return (out.split(" ", 1)[0] if out else None), None


def pin(cwd: Path, scope: list[str] | None = None) -> dict:
    base_r = git("rev-parse", "HEAD", cwd=cwd)
    if base_r.returncode != 0:
        raise SystemExit(f"[review_pin] 讀不到 HEAD（{base_r.stderr.strip()[:120]}）；查不了就不拍快照")
    base = base_r.stdout.strip()
    dirty, derr = _dirty(cwd)
    if derr:
        raise SystemExit(f"[review_pin] {derr}；讀不出髒檔清單就拍不出可信快照")
    files, excluded = {}, []
    for rel in dirty:
        if scope and not any(rel == s or rel.startswith(s.rstrip("/") + "/") for s in scope):
            excluded.append(rel)
            continue
        p = cwd / rel
        gm, gerr = _index_mode(cwd, rel)
        if gerr:
            raise SystemExit(f"[review_pin] {gerr}")
        src = "index"
        if gm is None:  # 未暫存（未追蹤的新檔）：從工作樹形態推，並記下來源，讓 verify 知道這不是從 index 釘的
            gm = "120000" if _fs_class(p) == "link" else "100644"
            src = "worktree"
        if p.is_file():
            data = p.read_bytes()
            oid = hash_blob(cwd, data)
            files[rel] = {"sha256": sha(data), "blob": oid, "mode": _fs_class(p), "git_mode": gm,
                          "git_mode_src": src}
        else:
            files[rel] = {"sha256": "<deleted>", "blob": None, "mode": _fs_class(p), "git_mode": gm,
                          "git_mode_src": src}
    snap = sha("\n".join(f"{k}\0{v['sha256']}\0{v['mode']}\0{v['git_mode']}"
                         for k, v in sorted(files.items())).encode())
    return {"base": base, "files": files, "excluded": excluded, "snapshot": snap}


NULL_BLOB = "0" * 40


def verify_bytes(raw: bytes, cwd: Path, rev: str | None = None, since: str | None = None) -> dict:
    """核驗一份審查釘（直接吃位元組）。pin 檔只准讀這一次：解析、snapshot 重算與摘要全綁在同一次讀取。

    第 8 輪審查 R8-m02：land 過去在 ref 更新「之後」才重讀 pin 檔算留痕摘要，中間檔被換掉，
    留痕記的 pin 就不是實際核驗的那份；pin 檔消失時還會在 ref 已移動後拋例外。
    """
    pin_sha = sha(raw)
    try:
        pf = json.loads(raw.decode("utf-8"))
        pinned = pf["files"]
    except (UnicodeDecodeError, ValueError, KeyError, AttributeError) as e:
        return {"ok": False, "problems": [f"pin 檔讀不起來（{type(e).__name__}: {str(e)[:90]}）：查不了就不放行"],
                "delta": [], "needs_incremental_review": True, "snapshot": None, "pin_sha256": pin_sha}
    probs = []
    # snapshot 自己重算，不信 pin 檔宣稱的那個（R8-m02）：欄位被改過、摘要欄照抄，過不了這一關。
    # 欄位不全（旧格式 pin、手寫 pin）要點名缺件，不能在這裡 KeyError 崩掉：
    # 崩掉讓上層看不到「哪一檔缺證據」，也等於用例外代替判定。
    incomplete = sorted(k for k, v in pinned.items()
                        if not isinstance(v, dict)
                        or any(f not in v for f in ("sha256", "mode", "git_mode")))
    if incomplete:
        probs.append(f"pin 記錄欄位不完整（缺 sha256／mode／git_mode）{incomplete[:6]}，請找回原釘並核對")
    want = sha("\n".join(f"{k}\0{v.get('sha256')}\0{v.get('mode')}\0{v.get('git_mode')}"
                         for k, v in sorted(pinned.items())).encode())
    if want != pf.get("snapshot"):
        probs.append("pin 檔的 snapshot 與內容不符（被改過或寫壞），請找回原釘並核對")
    if rev:  # 提交模式：讀取走與 land 同一份變更事實（第 8 輪審查 R8-C02——自己 diff 且沒帶 --no-renames，
        #        改名搬檔只看得到新路徑，被刪的舊分發路徑從頭到尾沒進過核驗範圍）
        entries, cerr = change_set(cwd, since or pf["base"], rev)
        if cerr:
            probs.append(f"讀不出變更集合：{cerr}")
            return {"ok": False, "problems": probs, "delta": [], "needs_incremental_review": True,
                    "snapshot": pf.get("snapshot"), "pin_sha256": pin_sha}
        cur = {}
        for e in entries:
            rel = e["path"]
            if e["new_blob"] == NULL_BLOB:  # 這一側是刪除
                cur[rel] = {"sha256": "<deleted>", "mode": "missing", "git_mode": None}
                continue
            b, berr = git_blob(cwd, f"{rev}:{rel}")
            if berr:  # 讀不了不等於不存在：把它當「沒有這個檔」放行，就是 R8-M03 的假綠
                probs.append(berr)
                return {"ok": False, "problems": probs, "delta": [], "needs_incremental_review": True,
                        "snapshot": pf.get("snapshot"), "pin_sha256": pin_sha}
            cur[rel] = {"sha256": sha(b), "mode": _class_of(e["new_mode"]), "git_mode": e["new_mode"]}
    else:
        dirty, derr = _dirty(cwd)
        if derr:
            probs.append(derr)
            return {"ok": False, "problems": probs, "delta": [], "needs_incremental_review": True,
                    "snapshot": pf.get("snapshot"), "pin_sha256": pin_sha}
        cur = {}
        for rel in dirty:
            p = cwd / rel
            # 工作樹沒有「Git mode」這回事，退而取 index／HEAD 裡的那一份：pin 之後被 commit 成 755 也查得出來。
            im, imerr = _index_mode(cwd, rel)
            if imerr:
                probs.append(imerr)
                return {"ok": False, "problems": probs, "delta": [], "needs_incremental_review": True,
                        "snapshot": pf.get("snapshot"), "pin_sha256": pin_sha}
            tm, tmerr = _tree_mode(cwd, "HEAD", rel)
            if tmerr:  # 讀不了就比不了形態：把它當成「HEAD 裡沒這顆檔」放行，就是 R9-m01 的假綠
                probs.append(tmerr)
                return {"ok": False, "problems": probs, "delta": [], "needs_incremental_review": True,
                        "snapshot": pf.get("snapshot"), "pin_sha256": pin_sha}
            cur[rel] = {"sha256": sha(p.read_bytes()) if p.is_file() else "<deleted>",
                        "mode": _fs_class(p), "git_mode": im or tm}
    swept = sorted(r for r in cur if r not in pinned)
    changed = sorted(r for r in cur if r in pinned and cur[r]["sha256"] != pinned[r]["sha256"])
    # 形態與內容分開比：mode-only 的改動（普通檔↔symlink）blob 不變，只比 sha256 查不出來。
    # 缺 git_mode 也算缺證（第 8 輪審查 R8-M01）：舊格式 pin 沒綁確切 mode，比不起來就等於沒查。
    nomode = sorted(r for r in cur if r in pinned
                    and (not pinned[r].get("mode") or not pinned[r].get("git_mode")))
    modediff = sorted(r for r in cur if r in pinned and pinned[r].get("mode")
                      and cur[r]["mode"] != pinned[r]["mode"])
    gitmode = sorted(r for r in cur if r in pinned and pinned[r].get("git_mode") and cur[r].get("git_mode")
                     and cur[r]["git_mode"] != pinned[r]["git_mode"])
    gone = sorted(set(pinned) - cur.keys())
    if swept:
        probs.append(f"掃入未審查路徑 {swept[:6]}")
    if changed:
        probs.append(f"審後內容已變 {changed[:6]}")
    if modediff:
        probs.append(f"審後檔案形態已變 {modediff[:6]}（內容沒變但已不是普通檔，或反過來）")
    if gitmode:
        probs.append(f"審後 Git 檔案模式已變 {gitmode[:6]}（例如 100644↔100755：blob 不變、sha256 查不出）")
    if nomode:
        probs.append(f"pin 沒綁檔案形態或確切 Git 模式（舊格式），證據不足，請找回原釘並核對 {nomode[:6]}")
    if gone:
        probs.append(f"目標差異缺少受審變更 {gone[:6]}")
    if rev:
        # pin 必須覆蓋「這次要整合的全部分發變更」，而且要把它們留在範圍內（第 8 輪審查 R8-C02 後半）：
        # 一份存在但只釘了改名目的地的 pin，過去能一路過關，被刪的舊分發檔從未受審。
        excluded = set(pf.get("excluded", []))
        uncov = sorted(f for f in cur if is_distributable(f) and f not in pinned and f not in excluded)
        if uncov:
            probs.append(f"待整合的可分發變更沒有被釘住 {uncov[:6]}（pin 覆蓋不足，等同未審）")
        # excluded 裡有分發路徑本身不是問題（他線改了但沒進這次整合）；問題是它**出現在待整合集合裡**，
        # 那等於把分發檔推到審查範圍外還照樣整合（第 8 輪審查 R8-C02：席位要的就是這個相交檢查）。
        exd = sorted(f for f in excluded if is_distributable(f) and f in cur)
        if exd:
            probs.append(f"被推到審查範圍外的可分發檔其實在待整合集合裡 {exd[:6]}：不准")
    delta = sorted(set(swept + changed + modediff + gitmode + nomode + gone))
    return {"ok": not probs, "problems": probs, "delta": delta,
            # 判準與 land／pre-push 同一份：只改 manifest 也算動到分發內容（第 7 輪審查 R7-C01）。
            "needs_incremental_review": any(is_distributable(f) for f in delta),
            "snapshot": pf.get("snapshot"), "pin_sha256": pin_sha}


def verify(pin_file: Path, cwd: Path, rev: str | None = None, since: str | None = None) -> dict:
    """since：比對起點（land 傳 target 當前值）；省略則用 pin 當時的 base。"""
    try:
        raw = Path(pin_file).read_bytes()
    except OSError as e:
        return {"ok": False, "problems": [f"讀不到 pin 檔 {str(pin_file)[-80:]}（{type(e).__name__}）：查不了就不放行"],
                "delta": [], "needs_incremental_review": True, "snapshot": None, "pin_sha256": None}
    return verify_bytes(raw, cwd, rev=rev, since=since)


def self_check() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        g = lambda *a: git(*a, cwd=repo)  # noqa: E731
        g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
        (repo / "skills").mkdir(); (repo / "scripts").mkdir()
        (repo / "skills/a.md").write_text("a", encoding="utf-8"); (repo / "scripts/y.py").write_text("y", encoding="utf-8")
        g("add", "-A"); g("commit", "-q", "-m", "init")
        base = g("rev-parse", "HEAD").stdout.strip()
        g("mv", "skills/a.md", "note.md")
        moved = json.dumps(pin(repo)).encode()
        g("commit", "-qm", "搬移")
        assert verify_bytes(moved, repo, rev="HEAD")["ok"]
        g("restore", "--source", base, "--staged", "--worktree", "skills/a.md")
        g("commit", "-qm", "漏刪")
        assert not verify_bytes(moved, repo, rev="HEAD")["ok"]
        g("reset", "--hard", base)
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
        assert not r["ok"] and r["delta"] == ["skills/a.md"] and r["needs_incremental_review"], f"審後分發差異須標出並拒絕：{r}"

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
        assert sha(git_blob(repo, f"{c}:skills/m.md")[0]) == sha(git_blob(repo, "HEAD:skills/m.md")[0]), \
            "反例必須是 mode-only（blob 要相同），否則驗的是內容"
        r = verify(pfm, repo, rev=c)
        assert not r["ok"] and r["delta"] == ["skills/m.md"] and "形態" in " ".join(r["problems"]), \
            f"mode-only 改動必須被抓到：{r}"
        # R7-M05（第 7 輪審查）：上面那條抓的是「普通檔↔symlink」；`_class_of` 把 100644 與 100755 都收成
        #        "file"，所以 644↔755 翻轉（hook 腳本變成可執行、技能檔莫名拿到執行位）兩關都查不出——
        #        blob 不變、sha256 不變。pin 現在另存提交裡的確切 mode（`git_mode`，與粗形態分開存，不合併）。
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
        assert sha(git_blob(repo, f"{c7}:scripts/h.py")[0]) == sha(
            git_blob(repo, f"{c6}:scripts/h.py")[0]), "反例必須是 mode-only（blob 要相同）"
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

        # R8-M01 端到端（T-R8-03，第 8 輪外來審查席）：新增檔在 HEAD 裡根本不存在，`git_mode` 只能來自 index。
        #        走「真的以 100644／100755 進 index、再以同一個 mode 進 commit」的完整路徑，三個方向都要驗：
        #        ① 釘住後照原 mode 提交 → 必須 ok（少了這條，「比 git_mode」寫成永真也能全綠）
        #        ② 釘住後翻轉 mode（blob 不變）→ 必須紅在「Git 檔案模式」
        #        ③ 舊格式 pin（缺 git_mode 欄，snapshot 一併重算）→ 必須由「欄位不完整」這一關擋下，
        #           不准默默補預設值，也不准讓 snapshot 相符就混過去
        def _commit_new(path: str, oid: str, mode: str, msg: str) -> str:
            """以暫存 index 造一顆「新增 path 於 mode」的提交；全程不碰工作樹與真實 index。"""
            with tempfile.TemporaryDirectory() as it:
                env = {"GIT_INDEX_FILE": str(Path(it) / "index")}
                git("read-tree", "HEAD", cwd=repo, env=env)
                git("update-index", "--add", "--cacheinfo", f"{mode},{oid},{path}", cwd=repo, env=env)
                tree = git("write-tree", cwd=repo, env=env).stdout.strip()
            c = git("commit-tree", tree, "-p", "HEAD", "-m", msg, cwd=repo).stdout.strip()
            assert tree and c, f"[review_pin] {msg}：提交造不出來"
            return c

        for base_mode, flip in (("100644", "100755"), ("100755", "100644")):
            rel, body = f"scripts/n{base_mode}.py", "#!/bin/sh\necho n\n"
            (repo / "scripts" / f"n{base_mode}.py").write_text(body, encoding="utf-8", newline="\n")
            oidn = hash_blob(repo, body.encode("utf-8"))  # 走 bytes：text=True 的 stdin 在 Windows 會改行尾
            # 用真實 index 暫存：pin 讀的是 index，而 `--cacheinfo` 是唯一能把 755 真的寫進去的方式
            #（Windows 工作樹的 executable 位元讀不準，靠 chmod 造不出可信的 755）。
            assert git("update-index", "--add", "--cacheinfo", f"{base_mode},{oidn},{rel}", cwd=repo).returncode == 0, \
                f"T-R8-03：新檔進 index（{base_mode}）失敗"
            pfn = repo.parent / f"pin-new{base_mode}.json"
            pfn.write_text(json.dumps(pin(repo, scope=[rel])), encoding="utf-8")
            rec = json.loads(pfn.read_text(encoding="utf-8"))["files"][rel]
            assert rec["git_mode"] == base_mode and rec.get("git_mode_src") == "index", \
                f"T-R8-03：新增檔的確切 mode 要從 index 釘住（得到 {rec['git_mode']!r}／來源 {rec.get('git_mode_src')}）"
            c_same = _commit_new(rel, oidn, base_mode, f"新檔照 {base_mode}")
            assert _tree_mode(repo, c_same, rel) == (base_mode, None), f"T-R8-03 反例基準沒做出來（{rel} 不是 {base_mode}）"
            ok_same = verify(pfn, repo, rev=c_same)
            assert ok_same["ok"], f"T-R8-03 正向對照：mode 沒翻轉就必須放行（{base_mode}）：{ok_same}"
            c_flip = _commit_new(rel, oidn, flip, f"新檔翻成 {flip}")
            assert _tree_mode(repo, c_flip, rel) == (flip, None), "T-R8-03 反例沒做成 mode 翻轉"
            assert sha(git_blob(repo, f"{c_flip}:{rel}")[0]) == sha(git_blob(repo, f"{c_same}:{rel}")[0]), \
                "T-R8-03 反例必須是 mode-only（blob 要相同），否則驗的是內容"
            r = verify(pfn, repo, rev=c_flip)
            assert not r["ok"] and r["delta"] == [rel] and "Git 檔案模式" in " ".join(r["problems"]), \
                f"T-R8-03：{base_mode}→{flip} 的 mode-only 翻轉必須被抓到：{r}"
            stale = json.loads(pfn.read_text(encoding="utf-8"))
            for v in stale["files"].values():
                v.pop("git_mode", None)
            stale["snapshot"] = sha("\n".join(f"{k}\0{v.get('sha256')}\0{v.get('mode')}\0{v.get('git_mode')}"
                                              for k, v in sorted(stale["files"].items())).encode())
            pfm2 = repo.parent / f"pin-nogm{base_mode}.json"
            pfm2.write_text(json.dumps(stale), encoding="utf-8")
            r = verify(pfm2, repo, rev=c_same)
            txt = " ".join(r["problems"])
            assert not r["ok"] and "欄位不完整" in txt and rel in txt \
                and rel in r["delta"] and r["needs_incremental_review"], \
                f"T-R8-03：缺 git_mode 的舊格式 pin 要點名缺件並要求補審（不准補預設值）：{r}"
            assert "snapshot 與內容不符" not in txt, \
                f"T-R8-03：這一條要驗「缺欄位」那道關，snapshot 已重算過，紅在別處就是沒測到：{r}"
            git("reset", "-q", "--", rel, cwd=repo)
            (repo / "scripts" / f"n{base_mode}.py").unlink()

        # T-R8-05（pin 讀取這半）：git 回 exit 128、stdout 為空時，pin／verify 都要講出成因並 fail closed，
        #        不得把錯誤讀成「髒檔清單是空的」「變更集合是空的」或「這顆 blob 不存在」。
        (repo / "scripts" / "down.py").write_text("print(1)\n", encoding="utf-8", newline="\n")
        try:
            with git_down("注入：git 讀不了（pin）"):
                try:
                    pin(repo)
                    raise AssertionError("T-R8-05 pin 讀取：git 查不了時 pin() 必須拒絕拍快照，不得回一份空快照")
                except SystemExit as e:
                    why = str(e)
                assert "注入：git 讀不了" in why and "髒檔" in why, f"T-R8-05 pin() 的出口要講出成因：{why!r}"
                rw = verify(pfm, repo)  # 工作樹模式
                assert (not rw["ok"]) and rw["needs_incremental_review"] \
                    and "注入：git 讀不了" in " ".join(rw["problems"]), \
                    f"T-R8-05 verify（工作樹）：讀不到髒檔要拒，不得當成沒變更：{rw}"
                rc = verify(pfm, repo, rev="HEAD")  # 提交模式
                assert (not rc["ok"]) and "讀不出變更集合" in " ".join(rc["problems"]) \
                    and "注入：git 讀不了" in " ".join(rc["problems"]), \
                    f"T-R8-05 verify（提交）：讀不出變更集合要 fail closed：{rc}"
        finally:
            (repo / "scripts" / "down.py").unlink(missing_ok=True)
        # blob 讀取要把「不存在」與「讀不了」分開講：讀不了被當成不存在，L1／verify 就會唸成「不需要這個檔」。
        b, e = git_blob(repo, "zzz:scripts/y.py")
        assert b is None and e and "zzz" in e, f"T-R8-05：壞物件名要回明確成因：{b}／{e}"
        b, e = git_blob(repo, "HEAD:scripts")
        assert b is None and e, f"T-R8-05：讀一棵目錄（讀不了）要回成因，不得唸成不存在：{b}／{e}"
        b, e = git_blob(repo, "HEAD:scripts/這顆檔不存在.py")
        assert b is None and e is None, f"T-R8-05 正向對照：真的不存在才准回 (None, None)：{b}／{e}"
    print("[review_pin] self-check OK（含 T-R8-03 mode 釘住／T-R8-05 pin 讀取注入）")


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
        import argparse
        parser = argparse.ArgumentParser(allow_abbrev=False)
        parser.add_argument("pin_file", type=Path)
        parser.add_argument("--rev")
        parser.add_argument("--since")
        opts = parser.parse_args(a[1:])
        if opts.since is not None and (not opts.rev or not opts.since):
            parser.error("--since 必須與 --rev 一起指定有效提交")
        res = verify(opts.pin_file, Path.cwd(), opts.rev, since=opts.since)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        sys.exit(0 if res["ok"] else 1)
    else:
        print(__doc__)
        sys.exit(2)
