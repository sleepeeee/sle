"""版號與 manifest 描述的唯一寫入口（取代「五份檔案手動一起改」）。

用法（在 C:/sle 根目錄）：
  python scripts/release.py bump [--to X.Y.Z] # 讀 HEAD 的版號 +1（或 --to 指定更高的版號，例 0.9.0），寫齊三份 version 與五處 description
  python scripts/release.py checks [--all] [--no-cache]  # 說明見 RELEASE.md「可跑的 self-check」
  python scripts/release.py check             # 工作樹：三份版號一致、描述正確、改了可分發檔就必須已升版
  python scripts/release.py check --staged    # 同上但讀 git index（pre-commit hook 用）
  python scripts/release.py check-commit REV  # 重播單一歷史提交：改了可分發檔卻沒升版 → exit 1
  python scripts/release.py install-hook      # 在本 repo 安裝 pre-commit：python scripts/release.py check --staged
  python scripts/release.py land [--source REV] [--target REF] [--review-pin FILE] [--repair-of SHA]
                                              # 受控整合：缺版時代配版號、當場跑全套自檢、帶舊值寫入。順序與條件見 RELEASE.md 的「整合」
  python scripts/release.py verify [--level 1|2|all] [--host H]... [--retry-failed] [--rev <完整 SHA>] [--home D] [--local D]
                                              # L1 產物 hash／L2 結構檢查（免費）；結果記入 <git common dir>/sle-release-state.json
                                              # （各 worktree 共用、不進版控；工作樹下的 .sle/release-state.json 是舊路徑殘留，沒人讀）
  python scripts/release.py status            # 已提交／遠端同步／已安裝（L1）／安裝結構核驗（L2）／已實呼（L3）
  python scripts/release.py l3 --from COMMIT  # 這次變更要不要實呼（只判斷；需祖先 commit；實呼需使用者授權）
  python scripts/release.py record-live HOST --evidence FILE   # 人工授權實呼後登記證據
  python scripts/release.py --self-check      # 暫存 git repo 故障注入＋歷史事故重播

版號正式配置在 `land`（受控整合入口）：工作 worktree 可只改內容不升版（SLE_RELEASE_DEFER=1 讓 pre-commit 只警告），
land 在 target 當下的舊值上 +1 並以 update-ref 帶舊值寫入，別線先到就拒絕、不寫任何 ref。pre-commit 只是早期防錯（可被 --no-verify 繞過）。
版號一律從 HEAD 讀再 +1，不沿用 plan 或實作時記下的號碼（2026-11-26 a2417ee／0.8.109 撞號實例）。
變更內容記在 git log，不寫進 manifest description（以前六處各抄 2,011 字的累積更新紀錄）。
"""
from __future__ import annotations

import contextlib
import fnmatch
import json
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
VERSIONED = (".claude-plugin/plugin.json", ".codex-plugin/plugin.json", "plugin.json")
MARKETPLACE = ".claude-plugin/marketplace.json"
CODEX_MARKETPLACE = ".agents/plugins/marketplace.json"
# 改這些路徑就是改了會分發給宿主的內容；宿主拿版號當快取鍵，沒升版就拉不到（F117）。
DIST_RE = re.compile(r"^((skills|scripts|hooks|prompts|templates|commands|agents)/|hooks\.json$|docs/dependencies\.json$)")
SUMMARY = ("SLE 研發流程外掛：explore → plan → ship，多席獨立審查（review；外部臂，網頁 ChatGPT 席位依政策派發）、連帶影響掃描（drift-hunt）、"
           "實驗卡（exp）與 .rsx/ 知識資產。各版變更見 git log。")
# 三份 manifest、marketplace 與 .mcp.json 也會被宿主載入，所以同屬「可分發變更」（第 7 輪審查 R7-C01：
# 以前 land 只比 DIST_RE、pre-push 比的是寬集合，於是「只改 manifest」或「把腳本改名搬出 skills/」
# 讓 land 認為沒動分發檔、不要求審查釘，而 pre-push 那邊才算它——同一件事兩套判準遲早漂）。
# 已退役的宿主 manifest（Gemini CLI，2026-12-10）：檔案被刪也是「宿主拿到的內容變了」，必須升版。
RETIRED_DIST = ("gemini-extension.json",)
DIST_EXTRA = VERSIONED + (MARKETPLACE, CODEX_MARKETPLACE, ".mcp.json") + RETIRED_DIST


def is_distributable(path: str) -> bool:
    """一顆路徑算不算「會分發給宿主的內容」——唯一判準，五個入口共用（land、tree_problems、
    check_commit、預檢、check_push）。呼叫者給的是 Git 相對路徑（正斜線、無前導 `./`）。"""
    return bool(DIST_RE.match(path)) or path in DIST_EXTRA


NULL_BLOB = "0" * 40


def change_set(cwd: Path, base: str, rev: str) -> tuple[list[dict], str | None]:
    """base..rev 的變更事實，**整條發布鏈只准讀這一份**（第 8 輪審查 R8-S01）。

    land、tree_problems、check_push、review_pin.verify 過去各自組自己的路徑清單，
    共用的是 `is_distributable` 這個布林，不是同一份事實：quoting、rename 判定、exit code 處理各走一套，
    於是 land 說「沒動分發檔」、pre-push 說「動了」，未審內容照樣拿到正式留痕。
    一份不可變的變更事實才真的止得住漂移，不需要新服務或第二套帳本。

    每條是 `{"path","status","old_mode","new_mode","old_blob","new_blob"}`（Git 相對路徑）：
    - `-z`：非 ASCII 檔名才不會被 `core.quotePath` 加上引號與八進位轉義。上一版 `--name-only` 把
      `scripts/測試.py` 輸出成 `"scripts/\\346\\270\\254…py"`，`^scripts/` 配不上 → 未審腳本被當成沒動分發檔。
    - `--no-renames`：改名拆成「舊路徑刪除＋新路徑新增」兩條，rename 偵測不再藏住被刪的舊分發路徑。
    - `--raw --abbrev=40`：同一條就給 old/new 的 mode 與完整 blob SHA，不必再回頭 `ls-tree`
      （舊 pin 從 HEAD 取 mode，新增檔永遠是 None，644↔755 的翻轉查不出來）。
    - 看 returncode 並回錯誤：查不了就是查不了，不得把空清單唸成「沒有變更」。
    """
    r = git("diff", "-z", "--raw", "--abbrev=40", "--no-renames", base, rev, cwd=cwd)
    if r.returncode != 0:
        return [], f"`git diff {base[:7]}..{rev[:7]}` 失敗（exit {r.returncode}：{r.stderr.strip()[:120]}）"
    recs = r.stdout.split(chr(0))
    if recs and recs[-1] == "":
        recs.pop()
    if len(recs) % 2:
        return [], f"`git diff -z --raw` 的輸出不是成對的（結尾少了路徑欄，得到 {len(recs)} 段）"
    out: list[dict] = []
    for i in range(0, len(recs), 2):
        head, path = recs[i], recs[i + 1]
        if not head.startswith(":") or not path:
            return [], f"解析不了 `git diff --raw` 的記錄（{head[:40]!r}／{path[:40]!r}）"
        fields = head[1:].split()
        if len(fields) != 5:
            return [], f"`git diff --raw` 記錄欄位不對（{head[:60]!r}，應為 old_mode new_mode old_blob new_blob status）"
        old_mode, new_mode, old_blob, new_blob, status = fields
        out.append({"path": path, "status": status[0], "old_mode": old_mode, "new_mode": new_mode,
                    "old_blob": old_blob, "new_blob": new_blob})
    return out, None


def dist_entries(entries: list[dict]) -> list[str]:
    """從變更事實挑出可分發的路徑（判準只有 `is_distributable` 這一份）。"""
    return [e["path"] for e in entries if is_distributable(e["path"])]


def changed_distributable_paths(cwd: Path, base: str, rev: str) -> tuple[list[str], str | None]:
    """base..rev 的可分發變更集合。回 `(檔案清單, 錯誤訊息)`；錯誤非 None 時清單不可信，呼叫端必須 fail-closed。"""
    entries, err = change_set(cwd, base, rev)
    if err:
        return [], err
    return dist_entries(entries), None


def describe(version: str) -> str:
    return f"v{version}：{SUMMARY}"


def git(*args: str, cwd: Path, input: str | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
    e = {**os.environ, **env} if env else None
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", input=input, env=e)


def hash_blob(cwd: Path, data: bytes) -> str:
    """寫入 blob 一律走 bytes：text=True 的 stdin 在 Windows 會把 \n 轉成 \r\n。"""
    r = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=cwd, input=data, capture_output=True)
    if r.returncode != 0:
        raise SystemExit(f"[release] hash-object 失敗：{r.stderr.decode(errors='replace').strip()}")
    return r.stdout.decode().strip()


def gz_ok(*args: str, cwd: Path) -> tuple[list[str], str | None]:
    """回傳 NUL 分隔的路徑清單（-z）**與錯誤**：檔名含空白或非 ASCII 也不會被切壞。

    為什麼不再留一個「只回清單」的版本（第 8 輪審查 R8-M03）：舊 `gz()` 完全不看 returncode，
    `git` 掛掉時它回空清單，而每個呼叫端都把空清單讀成「沒有變更」——查不了被講成沒變更，
    就是這整套閘門最怕的假綠。代價只是每個判定點多寫一行 `if err`，換掉的是整條 fail-open 路徑。
    """
    r = git(args[0], "-z", *args[1:], cwd=cwd)
    if r.returncode != 0:
        return [], f"`git {' '.join(args)[:60]}` 失敗（exit {r.returncode}：{r.stderr.strip()[:120]}）"
    return [x for x in r.stdout.split(chr(0)) if x], None


def _module_copies() -> list:
    """本檔案作為模組的**全部**已載入副本。

    `python scripts/release.py` 跑起來時本檔是 `__main__`，而 `release_verify` 走 `import release as R`
    會拿到另一個模組物件。只改一份會造成 land 讀得到注入、L1／L3 讀不到（實測過：L1 照樣綠），
    注入 therefore 必須一次蓋齊兩份，否則自測是假綠的。
    """
    out: list = []
    for name in ("release", __name__):
        m = sys.modules.get(name)
        if m is not None and not any(m is x for x in out):
            out.append(m)
    return out


class git_down:
    """故障注入（第 8 輪審查 T-R8-05）：讓所有走 `git()` 的讀取一律回「exit 128、stdout 為空」。

    不用「參數打錯」冒充失敗——那隻證明那個參數有被檢查；這裡要的是 **git 本身查不了** 時，每個判定點
    都把它講成讀不到，而不是唸成空清單、沒變更或不需要核驗。
    範圍只涵蓋 `git()`：`git_blob`／`hash_blob` 自己開 subprocess，要驗它們請用真實的壞 SHA 或目錄路徑。
    """

    def __init__(self, why: str = "注入：git 讀不了"):
        self.why = why
        self.saved: list = []

    def __enter__(self):
        def down(*args: str, cwd: Path | None = None, input: str | None = None,  # noqa: ARG001
                 env: dict | None = None) -> subprocess.CompletedProcess:
            return subprocess.CompletedProcess(["git", *args], 128, "", f"fatal: {self.why}")

        for m in _module_copies():
            if callable(getattr(m, "git", None)):
                self.saved.append((m, m.git))
                m.git = down
        assert self.saved, "[release] git_down：找不到可注入的 release.git，注入會變成假綠"
        return self

    def __exit__(self, *a) -> bool:
        for m, f in self.saved:
            m.git = f
        return False


_SHA40 = re.compile(r"[0-9a-f]{40}")


class fast_reads:
    """只換「怎麼取得同一個結果」，不改任何判定。自檢、`land`、`verify` 都用（Windows 上每個 git 子行程約 26–90 ms，
    自檢啟動數千個，核對三宿主原本也要約 600 個）。

    - `git_blob`／`git show REV:path`／`git rev-parse --verify -q X`：每個 .git 目錄常駐一個 `git cat-file --batch`，
      命中 blob／物件才用；missing、非 blob、含換行或 `:path`（index）一律原樣交回真的函式，錯誤訊息與 missing 語意不變。
      只有 rev 是完整 40 位 sha 的 blob 成功結果才快取（不可變）；`HEAD:`／分支名每次都現讀。
    - 完整 sha 的唯讀查詢（`ls-tree`、`diff --raw`、`merge-base --is-ancestor`）：結果只依物件內容，成功才快取；
      `ls-tree` 一個 sha 只讀一次整棵樹，再導出 `-- rel`／`--name-only` 的輸出（只有 rel 在樹裡是檔案時才導出，否則交回真的）。
    - `hash_blob`：本機直接寫 loose object（同 `git hash-object -w` 的位元組），寫不進去就交回真的。
    帶 `input`／`env` 的呼叫、`git_down` 注入（它自己換掉 `git`）都不經這層。
    """

    def __enter__(self):
        self.procs: dict[str, subprocess.Popen] = {}
        self.cache: dict = {}
        self.saved: list = []
        # `git commit`／`merge` 結束時會多叫一個 `git maintenance run --auto` 子行程（暫存 repo 裡沒有東西可維護）；
        # 關掉它不改任何結果，但每次省一個子行程。只在沒人用 GIT_CONFIG_COUNT 時設，離開時原樣拿掉。
        self.cfg = "GIT_CONFIG_COUNT" not in os.environ
        if self.cfg:
            os.environ.update({"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "maintenance.auto", "GIT_CONFIG_VALUE_0": "false",
                               "GIT_CONFIG_KEY_1": "gc.auto", "GIT_CONFIG_VALUE_1": "0"})
        for m in _module_copies():
            self.saved.append((m, m.git, m.git_blob, m.hash_blob))
            m.git, m.git_blob, m.hash_blob = self._wrap(m.git, m.git_blob, m.hash_blob)
        return self

    def __exit__(self, *a) -> bool:
        for m, g, b, h in reversed(self.saved):
            m.git, m.git_blob, m.hash_blob = g, b, h
        for p in self.procs.values():
            p.kill()
            p.wait()
        if self.cfg:
            for k in ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GIT_CONFIG_KEY_1", "GIT_CONFIG_VALUE_1"):
                os.environ.pop(k, None)
        return False

    def _wrap(self, real_git, real_blob, real_hash):
        procs, cache = self.procs, self.cache
        neutral = tempfile.gettempdir()  # 常駐程序不佔住任何 repo 的目錄，暫存 repo 才刪得掉

        def gitdir(cwd) -> Path | None:
            if any(k in os.environ for k in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")):
                return None
            g = Path(cwd) / ".git"
            try:
                if g.is_dir():
                    return g
                m = re.match(r"gitdir:\s*(.+)", g.read_text(encoding="utf-8").strip()) if g.is_file() else None
            except (OSError, ValueError):
                return None
            if not m:
                return None
            p = Path(m.group(1))
            return p if p.is_absolute() else Path(cwd) / p

        def batch(cwd, spec: str):
            gd = gitdir(cwd)
            if gd is None or spec.startswith(":") or "\n" in spec or "\0" in spec:
                return None
            p = procs.get(str(gd))
            try:
                if p is None or p.poll() is not None:
                    p = procs[str(gd)] = subprocess.Popen(
                        ["git", f"--git-dir={gd}", "cat-file", "--batch"], cwd=neutral,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                p.stdin.write(spec.encode("utf-8") + b"\n")
                p.stdin.flush()
                head = p.stdout.readline().split()
                if len(head) == 3 and _SHA40.fullmatch(head[0].decode("ascii", "replace")) and head[2].isdigit():
                    data = p.stdout.read(int(head[2]))
                    p.stdout.read(1)
                    return head[0].decode(), head[1].decode(), data
                if head[-1:] == [b"missing"]:
                    return "", "missing", b""
                raise OSError("unexpected cat-file output")  # 程序狀態不可信，丟掉重開
            except (OSError, ValueError):
                p = procs.pop(str(gd), None)
                if p is not None:
                    p.kill()
            return None

        def listing(cwd, rev: str):
            """完整 sha 的整棵樹：{path: (mode, type, oid)}，順序＝`git ls-tree -r`。讀不出來回 None（交回真的 git）。"""
            try:
                got = batch(cwd, f"{rev}^{{tree}}")  # 每次現解析 rev（HEAD／分支名會動）；清單依樹的 oid 快取（樹不可變）
            except ValueError:
                return None
            if not (got and got[1] == "tree"):
                return None
            key = ("ls", str(cwd), got[0])
            if key not in cache:
                ent: dict | None = {}

                def walk(prefix: str, raw: bytes) -> bool:
                    i = 0
                    while i < len(raw):
                        sp, nul = raw.index(b" ", i), raw.index(b"\0", i)
                        mode, name = raw[i:sp].decode("ascii"), raw[sp + 1:nul].decode("utf-8")
                        oid = raw[nul + 1:nul + 21].hex()
                        i = nul + 21
                        if mode == "40000":
                            sub = batch(cwd, oid)
                            if not sub or sub[1] != "tree" or not walk(prefix + name + "/", sub[2]):
                                return False
                        else:
                            ent[prefix + name] = (mode.zfill(6), "commit" if mode == "160000" else "blob", oid)
                    return True

                try:
                    if not walk("", got[2]):
                        ent = None
                except (ValueError, UnicodeDecodeError):
                    ent = None
                if ent is not None:  # ls-tree -r 的順序＝完整路徑的位元組序
                    ent = dict(sorted(ent.items(), key=lambda kv: kv[0].encode("utf-8")))
                cache[key] = ent
            return cache[key]

        def raw_diff(cwd, a: str, b: str) -> str | None:
            """`git diff -z --raw --abbrev=40 --no-renames a b` 的輸出，由兩棵樹的清單推出；任何一棵讀不出來回 None。"""
            la, lb = listing(cwd, a), listing(cwd, b)
            if la is None or lb is None:
                return None
            out = []
            for path in sorted(set(la) | set(lb), key=lambda x: x.encode("utf-8")):
                old, new = la.get(path), lb.get(path)
                if old == new:
                    continue
                if old is None or new is None:
                    status = "A" if old is None else "D"
                else:
                    status = "T" if int(old[0], 8) & 0o170000 != int(new[0], 8) & 0o170000 else "M"
                out.append(f":{old[0] if old else '000000'} {new[0] if new else '000000'} "
                           f"{old[2] if old else '0' * 40} {new[2] if new else '0' * 40} {status}\0{path}\0")
            return "".join(out)

        def is_ancestor(cwd, a: str, b: str) -> bool | None:
            """`merge-base --is-ancestor a b`：沿 b 的 parent 往回找 a。解析不了或歷史太長回 None（交回真的 git）。"""
            ga, gb = batch(cwd, f"{a}^{{commit}}"), batch(cwd, f"{b}^{{commit}}")
            if not ga or not gb or ga[1] != "commit" or gb[1] != "commit":
                return None
            seen, todo = set(), [gb[0]]
            while todo:
                c = todo.pop()
                if c == ga[0]:
                    return True
                if c in seen:
                    continue
                if len(seen) >= 3000:
                    return None
                seen.add(c)
                if ("parents", str(cwd), c) not in cache:
                    got = batch(cwd, c)
                    if not got or got[1] != "commit":
                        return None
                    head = got[2].split(b"\n\n", 1)[0].decode("utf-8", "replace").split("\n")
                    cache[("parents", str(cwd), c)] = [ln[7:] for ln in head if ln.startswith("parent ")]
                todo.extend(cache[("parents", str(cwd), c)])
            return False

        def serve(args, cwd):
            cp = lambda out: subprocess.CompletedProcess(["git", *args], 0, out, "")  # noqa: E731
            if len(args) == 2 and args[0] == "show" and ":" in args[1]:
                got = batch(cwd, args[1])
                if got and got[1] == "blob":
                    try:
                        return cp(got[2].decode("utf-8").replace("\r\n", "\n").replace("\r", "\n"))
                    except UnicodeDecodeError:
                        return None
            elif len(args) == 4 and args[:3] == ("rev-parse", "--verify", "-q"):
                got = batch(cwd, args[3])
                if got and got[1] != "missing":
                    return cp(got[0] + "\n")
            elif len(args) == 4 and args[:2] == ("notes", "--ref=sle-land") and args[2] == "show":
                oid = batch(cwd, args[3])  # 只服務「有留痕」的命中；沒有留痕的 rc／訊息交回真的 git
                if oid and oid[1] != "missing":
                    for path in (oid[0], oid[0][:2] + "/" + oid[0][2:]):
                        note = batch(cwd, f"refs/notes/sle-land:{path}")
                        if note and note[1] == "blob":
                            try:
                                return cp(note[2].decode("utf-8").replace("\r\n", "\n").replace("\r", "\n"))
                            except UnicodeDecodeError:
                                return None
            elif args[0] == "ls-tree":
                if len(args) == 4 and args[2] == "--" and not args[1].startswith("-"):
                    ent = listing(cwd, args[1])
                    if ent and args[3] in ent and re.fullmatch(r"[A-Za-z0-9_./ -]+", args[3]):  # 其餘（非 ASCII）git 會加引號，交回真的
                        mode, typ, oid = ent[args[3]]
                        return cp(f"{mode} {typ} {oid}\t{args[3]}\n")
                elif args[:4] == ("ls-tree", "-z", "-r", "--name-only") and len(args) in (5, 7) \
                        and (len(args) == 5 or args[5] == "--"):
                    ent = listing(cwd, args[4])
                    if ent is not None:
                        ps = args[6] if len(args) == 7 else None
                        return cp("".join(p + "\0" for p in ent if ps is None or p == ps or p.startswith(ps + "/")))
            elif args[0] == "diff" and len(args) == 7 and args[1:5] == ("-z", "--raw", "--abbrev=40", "--no-renames"):
                out = raw_diff(cwd, args[5], args[6])
                if out is not None:
                    return cp(out)
            elif args[0] == "merge-base" and len(args) == 4 and args[1] == "--is-ancestor":
                hit = is_ancestor(cwd, args[2], args[3])
                if hit is not None:
                    return subprocess.CompletedProcess(["git", *args], 0 if hit else 1, "", "")
            elif len(args) == 2 and args[0] == "rev-parse" and not args[1].startswith("-"):
                got = batch(cwd, args[1])
                if got and got[1] != "missing":
                    return cp(got[0] + "\n")
            elif len(args) == 3 and args[:2] == ("rev-parse", "--symbolic-full-name") and re.fullmatch(r"refs/heads/[\w./-]+", args[2]):
                got = batch(cwd, args[2])  # 全名的本地分支存在就是它自己；短名可能是 tag 或多個 ref，交回真的 git 判
                if got and got[1] == "commit":
                    return cp(args[2] + "\n")
            return None

        def git(*args: str, cwd: Path, input: str | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
            if input is None and env is None:
                r = serve(args, cwd)
                if r is not None:
                    return r
            elif env is None and args == ("hash-object", "-w", "--stdin"):
                # 真的 git() 用 text 模式送 stdin：Windows 會把 \n 轉成 os.linesep，這裡照做才是同一個 oid
                return subprocess.CompletedProcess(["git", *args], 0, hash_blob(cwd, input.replace("\n", os.linesep).encode("utf-8")) + "\n", "")
            return real_git(*args, cwd=cwd, input=input, env=env)

        def git_blob(cwd: Path, spec: str) -> tuple[bytes | None, str | None]:
            key = ("blob", str(cwd), spec)
            if key in cache:
                return cache[key], None
            got = batch(cwd, spec)
            if got and got[1] == "missing" and ":" in spec and not spec.startswith(":"):
                # rev 能解析、路徑確實不在樹裡＝real 的 "does not exist"／"exists on disk, but not in"，都回 (None, None)；
                # rev 解析不了，或樹裡有這個檔但物件遺失，real 都當讀取失敗，交回真的
                rev, rel = spec.split(":", 1)
                ent = listing(cwd, rev)
                if ent is not None and rel not in ent:
                    return None, None
            if got is None or got[1] != "blob":
                return real_blob(cwd, spec)
            if re.match(r"[0-9a-f]{40}:", spec):
                cache[key] = got[2]
            return got[2], None

        def hash_blob(cwd: Path, data: bytes) -> str:
            gd = gitdir(cwd)
            try:
                if gd is not None:
                    common = (gd / "commondir")
                    objs = ((gd / common.read_text(encoding="utf-8").strip()).resolve() if common.is_file() else gd) / "objects"
                    oid = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
                    dest = objs / oid[:2] / oid[2:]
                    if not dest.exists():
                        dest.parent.mkdir(exist_ok=True)
                        tmp = dest.parent / f"tmp_obj_{os.getpid()}_{oid[2:12]}"
                        tmp.write_bytes(zlib.compress(b"blob %d\0" % len(data) + data))
                        os.replace(tmp, dest)
                    return oid
            except OSError:
                pass
            return real_hash(cwd, data)

        return git, git_blob, hash_blob


def git_blob(cwd: Path, spec: str) -> tuple[bytes | None, str | None]:
    """讀一個 blob，並把「不存在」跟「讀不了」分開講（第 8 輪審查 R8-M03：舊 git_bytes 兩者都回 None）。

    讀不了卻被當成不存在，L1 就會把來源讀取失敗唸成「這個宿主不需要這個檔」。
    """
    r = subprocess.run(["git", "cat-file", "blob", spec], cwd=cwd, capture_output=True)
    if r.returncode == 0:
        return r.stdout, None
    err = r.stderr.decode(errors="replace").strip()
    low = err.lower()
    if "does not exist" in low or "not a valid object name" in low or "exists on disk, but not in" in low:
        return None, None  # 真的不存在（呼叫端照 missing 處理）
    return None, f"讀 {spec} 失敗（{err[:120]}）"


INSTALL_FILE_MAX = 1 << 20  # 安裝處 manifest／契約檔的讀取上限（第 5 輪 R5-M02：無限 read_bytes 本身就是資源耗用面）


def is_link(p: Path) -> bool:
    """symlink 與 Windows junction 都算連結。3.11 沒有 os.path.isjunction，改看 reparse point。"""
    import stat
    try:
        st = os.lstat(p)
    except OSError:
        return False
    if os.name == "nt":
        return bool(getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return stat.S_ISLNK(st.st_mode)


def read_install_file(root: Path, rel: str) -> tuple[str, bytes | None, str]:
    """安裝處一顆檔的**唯一**讀取判準：產生者取樣與讀取端共用（第 6 輪審查 R6-M05——兩套接受條件遲早漂）。

    回 (status, data, why)，status ∈ ok｜missing｜outside_root｜link｜too_big｜unreadable。
    規則：
    - rel 是 root 相對路徑；絕對路徑或含 `..` 一律拒（不給藉口逃出安裝根）。
    - root **以下**每一層（含檔案本身）都不准是連結；根本身可以是別名。整顆安裝根用 junction
      挂到別處是合法部署，但根內的連結能把
      「摘要量到的內容」搬到根外，位置與內容兩關就一起失效（第 6 輪審查 R6-M01）。
    - 有大小上限，超限不讀，也不回傳內容。
    """
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts:
        return "outside_root", None, f"要讀的是絕對路徑或含 .. 的路徑（{str(rel)[:80]}），不在安裝根內"
    cur = Path(root)
    for part in p.parts[:-1]:
        cur = cur / part
        if is_link(cur):
            return "link", None, f"安裝根內的目錄 {str(cur)[-90:]} 是連結（{part}）"
    f = cur / p.parts[-1]
    if is_link(f):
        return "link", None, f"{rel} 本身是連結（{str(f)[-90:]}）：摘要量的是連結那頭的內容"
    if not os.path.lexists(f):
        return "missing", None, f"安裝處沒有 {rel}（{str(f)[-90:]}）"
    try:
        with open(f, "rb") as fh:
            data = fh.read(INSTALL_FILE_MAX + 1)
    except OSError as e:
        return "unreadable", None, f"{rel} 讀不起來（{str(f)[-90:]}：{type(e).__name__}）"
    if len(data) > INSTALL_FILE_MAX:
        return "too_big", None, f"{rel} 超過 {INSTALL_FILE_MAX} 位元組，不像 manifest（{str(f)[-90:]}）；不讀它"
    return "ok", data, ""


def read_json(rel: str, cwd: Path, rev: str | None) -> dict:
    """rev=None 讀工作樹；rev='' 讀 index（`git show :path`）；其他讀該提交。"""
    if rev is None:
        return json.loads((cwd / rel).read_text(encoding="utf-8"))
    r = git("show", f"{rev}:{rel}", cwd=cwd)
    if r.returncode != 0:
        raise SystemExit(f"[release] 讀不到 {rev or 'index'}:{rel}：{r.stderr.strip()}")
    return json.loads(r.stdout)


def read_codex_catalog(cwd: Path, rev: str | None) -> dict:
    """Codex catalog 在工作樹、index 或 commit 都用 strict_json，拒絕重複鍵。"""
    if rev is None:
        text = (cwd / CODEX_MARKETPLACE).read_text(encoding="utf-8")
    else:
        spec = f":{CODEX_MARKETPLACE}" if rev == "" else f"{rev}:{CODEX_MARKETPLACE}"
        r = git("show", spec, cwd=cwd)
        if r.returncode != 0:
            raise SystemExit(f"[release] 讀不到 {spec}：{r.stderr.strip()}")
        text = r.stdout
    return strict_json(text, CODEX_MARKETPLACE)


def codex_catalog_problems(data: object) -> list[str]:
    if not isinstance(data, dict) or data.get("name") != "sle":
        return ["頂層 name 必須是 sle"]
    interface = data.get("interface")
    if not isinstance(interface, dict) or interface.get("displayName") != "SLE":
        return ["interface.displayName 必須是 SLE"]
    plugins = data.get("plugins")
    if not isinstance(plugins, list) or len(plugins) != 1 or not isinstance(plugins[0], dict):
        return ["plugins 必須只包含一個 sle 項目"]
    plugin = plugins[0]
    problems = []
    if plugin.get("name") != "sle":
        problems.append("plugins[0].name 必須是 sle")
    source = plugin.get("source")
    if not isinstance(source, dict):
        problems.append("plugins[0].source 必須是 object")
    else:
        if source.get("source") != "local":
            problems.append("plugins[0].source.source 必須是 local")
        if source.get("path") != "./":
            problems.append('plugins[0].source.path 必須是 "./"')
    policy = plugin.get("policy")
    if not isinstance(policy, dict) or policy.get("installation") != "AVAILABLE" or policy.get("authentication") != "ON_INSTALL":
        problems.append("plugins[0].policy 必須是 AVAILABLE／ON_INSTALL")
    if plugin.get("category") != "Productivity":
        problems.append("plugins[0].category 必須是 Productivity")
    return problems


def vtuple(v: str) -> tuple[float, ...]:
    major, minor, patch = v.split(".")
    if (major, minor) == ("0", "9") and len(patch) > 2:  # 舊制 0.9.x 長版號按小數比：0.9.800001 視為 80.0001，低於 0.9.81
        return int(major), int(minor), float(f"{patch[:2]}.{patch[2:]}")
    return int(major), int(minor), int(patch)


def next_version(v: str) -> str:
    major, minor, patch = vtuple(v)
    if patch >= 99:  # 每段最多兩位數：0.9.99 → 0.10.0
        minor, patch = minor + 1, -1
        if minor > 99:
            major, minor = major + 1, 0
    return f"{major}.{minor}.{int(patch) + 1}"


def descriptions(rel: str, data: dict) -> list[str]:
    if rel == MARKETPLACE:
        return [data["description"]] + [p["description"] for p in data["plugins"]]
    return [data["description"]]


def bump(cwd: Path = ROOT, to: str | None = None) -> str:
    head = read_json(VERSIONED[0], cwd, "HEAD")["version"]
    new = next_version(head)
    if to is not None:  # 明確指定目標版（例：0.8.x → 0.9.0 的正式升版）；只准往上，不准同版或回退
        if not re.fullmatch(r"\d+\.\d{1,2}\.\d{1,2}", to) or vtuple(to) <= vtuple(head):
            raise SystemExit(f"[release] --to 必須是 X.Y.Z（Y、Z 最多兩位數）且高於 HEAD 版號 {head}：{to!r}")
        new = to
    for rel in VERSIONED + (MARKETPLACE,):
        p = cwd / rel
        data = json.loads(p.read_text(encoding="utf-8"))
        if rel in VERSIONED:
            data["version"] = new
        data["description"] = describe(new)
        for plugin in data.get("plugins", []) if rel == MARKETPLACE else []:
            plugin["description"] = describe(new)
        p.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return new


def problems(cwd: Path = ROOT, staged: bool = False) -> list[str]:
    src = "" if staged else None
    out: list[str] = []
    versions = {rel: read_json(rel, cwd, src)["version"] for rel in VERSIONED}
    if len(set(versions.values())) != 1:
        out.append(f"三份版號不一致：{versions}")
    version = versions[VERSIONED[0]]
    for rel in VERSIONED + (MARKETPLACE,):
        for d in descriptions(rel, read_json(rel, cwd, src)):
            if d != describe(version):
                out.append(f"{rel} 的 description 不是 release.py 生成的值（請跑 `python scripts/release.py bump`）")
                break
    try:
        catalog = read_codex_catalog(cwd, src)
        out.extend(f"{CODEX_MARKETPLACE}：{p}" for p in codex_catalog_problems(catalog))
    except (OSError, ValueError, SystemExit) as e:
        out.append(f"{CODEX_MARKETPLACE} 讀取失敗：{type(e).__name__}: {str(e)[:120]}")
    # 工作樹／index 的狀態讀不出來就明講，不能默默當成「沒改分發檔所以版號不用動」（第 8 輪審查 R8-M03）。
    diff, e1 = gz_ok("diff", "--cached" if staged else "HEAD", "--name-only", "--no-renames", cwd=cwd)
    if e1:
        return [f"{e1}；查不了就不判定「沒動可分發檔」"]
    if not staged:
        untracked, e2 = gz_ok("ls-files", "--others", "--exclude-standard", cwd=cwd)
        if e2:
            return [f"{e2}；未追蹤檔查不了，可能有分發檔被漏掉"]
        diff += untracked
    changed = [f for f in diff if is_distributable(f)]
    head_r = git("show", f"HEAD:{VERSIONED[0]}", cwd=cwd)
    if changed and head_r.returncode == 0:
        head = json.loads(head_r.stdout)["version"]
        if vtuple(version) <= vtuple(head):
            out.append(f"改了可分發檔（{', '.join(changed[:5])}…）但版號 {version} 未高於 HEAD 的 {head}："
                       "跑 `python scripts/release.py bump`")
    return out


def check_commit(rev: str, cwd: Path = ROOT) -> list[str]:
    if git("rev-parse", "--verify", "-q", f"{rev}^", cwd=cwd).returncode != 0:
        return []  # 初始提交沒有基準可比，本檢查不適用於它
    # 走共同事實而非自己 `show --name-only`：改名搬走的舊路徑也要看見，否則「把腳本搬出 scripts/」
    # 這種提交能同時躲開升版檢查與 land 的審查釘（第 8 輪審查 R8-C02）。
    entries, err = change_set(cwd, f"{rev}^", rev)
    if err:
        return [f"{err}；查不了就不能當成「沒改可分發檔」"]
    changed = dist_entries(entries)
    if not changed:
        return []
    try:
        now, before = (read_json(VERSIONED[0], cwd, r)["version"] for r in (rev, f"{rev}^"))
    except SystemExit:
        return []
    return [f"{rev[:7]} 改了 {len(changed)} 個可分發檔但版號停在 {now}"] if now == before else []


def tree_problems(cwd: Path, rev: str, base: str) -> list[str]:
    """對一個提交（不是工作樹）做 land 閘門檢查：三份版號一致、描述正確、base..rev 動了可分發檔就必須版號高於 base。"""
    out: list[str] = []
    versions = {rel: read_json(rel, cwd, rev)["version"] for rel in VERSIONED}
    if len(set(versions.values())) != 1:
        out.append(f"三份版號不一致：{versions}")
    version = versions[VERSIONED[0]]
    for rel in VERSIONED + (MARKETPLACE,):
        if any(d != describe(version) for d in descriptions(rel, read_json(rel, cwd, rev))):
            out.append(f"{rel} 的 description 不是 release.py 生成的值")
    try:
        catalog = read_codex_catalog(cwd, rev)
        out.extend(f"{CODEX_MARKETPLACE}：{p}" for p in codex_catalog_problems(catalog))
    except (OSError, ValueError, SystemExit) as e:
        out.append(f"{CODEX_MARKETPLACE} 讀取失敗：{type(e).__name__}: {str(e)[:120]}")
    tracked, terr = gz_ok("ls-tree", "-r", "--name-only", rev, cwd=cwd)
    if terr:
        out.append(f"讀不出 {rev[:7]} 的 .agents 追蹤清單：{terr}")
    else:
        unexpected = [p for p in tracked if ".agents" in p.split("/") and p != CODEX_MARKETPLACE]
        if unexpected:
            out.append(f".agents/ 只能追蹤 {CODEX_MARKETPLACE}：{unexpected[:5]}")
        mode, mode_err = tree_mode(cwd, rev, CODEX_MARKETPLACE)
        if mode_err:
            out.append(f"無法確認 {CODEX_MARKETPLACE} 的 Git mode：{mode_err}")
        elif mode != "100644":
            out.append(f"{CODEX_MARKETPLACE} 必須是一般檔案（100644），目前為 {mode}")
    changed, err = changed_distributable_paths(cwd, base, rev)
    if err:
        out.append(f"讀不出 base..rev 的可分發變更集合：{err}（查不了就是查不了，不放行）")
    base_v = read_json(VERSIONED[0], cwd, base)["version"]
    if vtuple(version) < vtuple(base_v):
        out.append(f"版號 {version} 低於 target 的 {base_v}（版號必須單調遞增，連只改文件的整合也一樣）")
    elif changed and vtuple(version) == vtuple(base_v):
        out.append(f"改了可分發檔（{', '.join(changed[:5])}…）但版號 {version} 未高於 target 的 {base_v}")
    return out


def tree_mode(cwd: Path, rev: str, rel: str) -> tuple[str | None, str | None]:
    """提交裡這顆檔的確切 Git mode（100644／100755／120000），並把「沒有這顆檔」與「查不了」分開回。

    第 8 輪審查 R8-M01／M03：`git ls-tree` 空輸出過去一律當成「不存在」，mode 綁不上也沒人知道；
    自動補版又把四份 manifest 一律寫死 100644，等於把候補樹原本的 mode 蓋掉還聲稱綁住了。
    """
    r = git("ls-tree", rev, "--", rel, cwd=cwd)
    if r.returncode != 0:
        return None, f"`git ls-tree {rev[:7]} -- {rel}` 失敗（exit {r.returncode}：{r.stderr.strip()[:100]}）"
    out = r.stdout.strip()
    return (out.split(" ", 1)[0] if out else None), None


def strict_json(text: str, where: str) -> dict:
    """解析 manifest 並拒絕重複鍵（第 8 輪審查 R8-M02：`json.loads` 讓後面的同名鍵蓋掉前面的，
    於是 `{"source":"evil","source":"safe"}` 跟 `{"source":"safe"}` 比起來「相同」，未審欄位就搭補版班車進 main）。"""
    def nodup(pairs):
        seen = set()
        for k, _ in pairs:
            if k in seen:
                raise ValueError(f"{where} 有重複鍵 {k}")
            seen.add(k)
        return dict(pairs)
    def reject_constant(value):
        raise ValueError(f"{where} 有非標準 JSON 常數 {value}")
    return json.loads(text, object_pairs_hook=nodup, parse_constant=reject_constant)


def same_json(a, b) -> bool:
    """比兩份 JSON，**型別也算差異**：dict 相等會把 True 當成 1、1.0 當成 1（第 8 輪審查 R8-M02）。"""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same_json(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(same_json(x, y) for x, y in zip(a, b))
    return a == b


def read_json_strict(rel: str, cwd: Path, rev: str) -> dict:
    """讀 manifest 並走 `strict_json`：讀不到或格式有問題一律丟例外，呼叫端按 fail-closed 處理。"""
    data, err = git_blob(cwd, f"{rev}:{rel}")
    if err:
        raise SystemExit(f"[release] {err}")
    if data is None:
        raise SystemExit(f"[release] {rev[:7]} 裡沒有 {rel}")
    return strict_json(data.decode("utf-8"), rel)


def _bump_commit(cwd: Path, parent: str, base_version: str) -> str:
    """在 parent 的樹上改寫版號檔、產生新提交；用暫存 index，不碰任何工作樹或 HEAD。"""
    new = next_version(base_version)
    with tempfile.TemporaryDirectory() as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        if git("read-tree", parent, cwd=cwd, env=env).returncode != 0:
            raise SystemExit("[release] read-tree 失敗")
        infos: list[str] = []  # 四顆一次 `update-index --index-info`（-z：text 模式 stdin 會把 \n 轉成 \r\n，進路徑）
        for rel in VERSIONED + (MARKETPLACE,):
            raw, rerr = git_blob(cwd, f"{parent}:{rel}")
            if rerr or raw is None:
                raise SystemExit(f"[release] 補版讀不到 {parent[:7]}:{rel}"
                                 f"（{rerr or '該提交裡沒有這顆檔'}）；讀不出來就不補版")
            data = strict_json(raw.decode("utf-8"), rel)
            if rel in VERSIONED:
                data["version"] = new
            data["description"] = describe(new)
            for plugin in data.get("plugins", []) if rel == MARKETPLACE else []:
                plugin["description"] = describe(new)
            oid = hash_blob(cwd, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
            mode, merr = tree_mode(cwd, parent, rel)
            if merr or mode is None:
                raise SystemExit(f"[release] 查不到 {parent[:7]} 裡 {rel} 的檔案模式"
                                 f"（{merr or '該提交裡沒有這顆檔'}）；補版不得把模式改寫成猜的值")
            infos.append(f"{mode} {oid}\t{rel}\0")
        if git("update-index", "-z", "--index-info", cwd=cwd, env=env, input="".join(infos)).returncode != 0:
            raise SystemExit("[release] update-index 失敗（補版四份 manifest）")
        tree = git("write-tree", cwd=cwd, env=env).stdout.strip()
    if not tree:
        raise SystemExit("[release] write-tree 失敗")
    r = git("commit-tree", tree, "-p", parent, "-m", f"release: {new}（整合階段配置版號）", cwd=cwd)
    if r.returncode != 0:
        raise SystemExit(f"[release] commit-tree 失敗：{r.stderr.strip()}")
    return r.stdout.strip()


def bump_only_problems(cwd: Path, work: str, new: str) -> list[str]:
    """自動補版必須只是「形式轉換」——以整合來源 work 為準，補出來的 new 若還改了別的，等於未審內容搭這班車進 main。

    查兩件事（第 7 輪審查 R7-M05）：
    ① `work..new` 只准出現三份 manifest 與 marketplace，別的路徑一個都不准出現；
    ② 每檔剥掉 `version`／`description`（marketplace 連 `plugins[*].description` 一起）後兩份 JSON 必須逐鍵相同。
    讀不起來也算問題：讀不到就不知道改了什麼，不能當成沒改（fail closed）。
    """
    # 讀取走共同事實：每條自帶 status 與 old/new mode，所以「順手改模式」「把 manifest 刪掉」
    # 這種事不再靠呼叫端自己去猜（第 8 輪審查 R8-M02）。
    entries, err = change_set(cwd, work, new)
    if err:
        return [f"讀不出 work..new 的變更集合（{err}）"]
    allowed = VERSIONED + (MARKETPLACE,)
    out = []
    extra = sorted({e["path"] for e in entries} - set(allowed))
    if extra:
        out.append(f"補版提交動到版號檔以外的檔案 {extra[:5]}")
    # 補版必須是整合來源直系下一顆：否則 new 可能來自別條線，`reviewed=` 留痕就成了錯的追溯（R8-M02）。
    par = git("rev-parse", "--verify", "-q", f"{new}^", cwd=cwd)
    if par.returncode != 0 or par.stdout.strip() != work:
        out.append(f"補版提交 {new[:7]} 的父提交不是整合來源 {work[:7]}"
                   f"（得到 {par.stdout.strip()[:12] or '無父提交'}）")
    for e in entries:
        if e["path"] not in allowed:
            continue
        if e["old_mode"] != e["new_mode"]:
            out.append(f"{e['path']} 在補版前後模式改變（{e['old_mode']}→{e['new_mode']}）："
                       "形式轉換不准動檔案模式")
        if e["status"] == "D":
            out.append(f"{e['path']} 在補版時被刪除")

    def _sans(d: dict, rel: str) -> dict:
        keep = {k: v for k, v in d.items() if k not in ("version", "description")}
        if rel == MARKETPLACE and isinstance(keep.get("plugins"), list):
            # 只有 marketplace 的 plugins[*].description 是 bump() 會改的。對別的 manifest 也剝這層，
            # 等於允許有人在別的 manifest 塞一個同名巢狀 description 而不被查（R8-M02）。
            keep["plugins"] = [{k: v for k, v in p.items() if k != "description"} for p in keep["plugins"]]
        return keep

    for rel in allowed:
        try:
            a, b = read_json_strict(rel, cwd, work), read_json_strict(rel, cwd, new)
        except (SystemExit, ValueError, OSError) as e:
            out.append(f"{rel} 在補版前後讀不起來（{type(e).__name__}: {str(e)[:90]}）：查不了就是查不了")
            continue
        if not same_json(_sans(a, rel), _sans(b, rel)):
            out.append(f"{rel} 動到 version／description 以外的欄位（含鍵型別與重複鍵差異）")
    return out


@contextlib.contextmanager
def _original_objects():
    """期間的 git（含子程序）不理會本機的 git replace 與 grafts：祖先判斷、受測內容、寫進 ref 的都是原物件。"""
    forced = {"GIT_NO_REPLACE_OBJECTS": "1", "GIT_GRAFT_FILE": os.devnull}
    before = {k: os.environ.get(k) for k in forced}
    os.environ.update(forced)
    try:
        yield
    finally:
        for k, v in before.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _checked_out_at(cwd: Path, target: str) -> list[Path]:
    found, cur = [], None
    for line in git("worktree", "list", "--porcelain", cwd=cwd).stdout.splitlines():
        if line.startswith("worktree "):
            cur = Path(line[9:])
        elif line == f"branch {target}":
            found.append(cur)
    return found


@_original_objects()
def land(cwd: Path = ROOT, source: str = "HEAD", target: str = "refs/heads/main", pin: str | None = None,
         _before_cas=None, no_pin_reason: str | None = None, repair_of: str | None = None,
         gate=None) -> tuple[int, str]:
    """受控整合：回傳 (exit code, 訊息)。0 成功／無事可做；3 競爭（target 已前進，什麼都沒寫）；2 其他拒絕。"""
    def rp(r: str) -> str:
        return git("rev-parse", "--verify", "-q", r + "^{commit}", cwd=cwd).stdout.strip()
    full = git("rev-parse", "--symbolic-full-name", target, cwd=cwd).stdout.strip()
    if not full.startswith("refs/heads/"):
        return 2, f"target 必須是本地分支（得到 {full or target!r}）；寫 refs/heads/<名> 或分支名"
    target = full  # 短名會讓 update-ref 寫出偽 ref
    old, work = rp(target), rp(source)
    if not old or not work:
        return 2, f"解析不到 target={target} 或 source={source}"
    if repair_of is not None:
        if not pin or no_pin_reason is not None or source != work or not re.fullmatch("[0-9a-f]{40}", repair_of):
            return 2, "審後修補須提供原釘、受審與已驗修補的完整 SHA，不可旁路"
    if old == work:
        return 0, "source 已是 target，無事可做"
    if git("merge-base", "--is-ancestor", old, work, cwd=cwd).returncode != 0:
        return 3, f"競爭：{target} 已前進到 {old[:7]}，source {work[:7]} 不是它的後代；核實新基準、重放並重驗後再整合"
    if repair_of:
        chain = git("rev-list", "--parents", "-n", "2", work, cwd=cwd)
        if chain.returncode or chain.stdout.split() != [work, repair_of, repair_of, old]:
            return 2, "目標、受審、修補須依序直接相接，不能夾帶其他歷史"
    entries, err = change_set(cwd, old, work)
    if err:
        # 讀不出來就當「動到了」處理：這裡回空清單會被當成「沒動分發檔」而免掉審查釘，那是假綠。
        return 2, f"讀不出可分發變更集合：{err}"
    changed = dist_entries(entries)
    if no_pin_reason is not None and (not no_pin_reason.strip() or no_pin_reason.startswith("--")):
        return 2, "--no-review-pin 需要一句理由（不能空白或是別的選項）"
    if changed and not pin and not no_pin_reason:  # 可分發檔變更必須有審查釘；旁路要明說理由
        return 2, "動了可分發檔卻沒給 --review-pin；要旁路請明寫 --no-review-pin <理由>"
    pin_sha = None
    if pin:
        import review_pin
        # pin 檔在核驗前讀一次就定案，之後的留痕用這份摘要（第 8 輪審查 R8-m02：以前 ref 更新後才重讀，
        # 中間被換檔會留下「留痕記的 pin 不是核驗的那份」，pin 檔消失時還會在 ref 已移動之後拋例外）。
        try:
            raw = Path(pin).read_bytes()
        except OSError as e:
            return 2, f"讀不到審查釘 {str(pin)[-80:]}（{type(e).__name__}）；查不了就不整合"
        res = review_pin.verify_bytes(raw, cwd, rev=repair_of or work, since=old)
        if not res["ok"]:
            return 2, "審查證據不符，拒絕整合（見 RELEASE.md「審後修補」）：" + "；".join(res["problems"])
        if repair_of:
            # 只驗結構。主持者仍須逐段核對用途，並在 source 上完成驗收。
            delta, err = change_set(cwd, repair_of, work)
            files = json.loads(raw)["files"]
            if err or not delta or any(e["path"] not in files or e["status"] != "M" or
                                       e["old_mode"] != e["new_mode"] or e["new_mode"] not in ("100644", "100755")
                                       for e in delta):
                return 2, "修補限原釘內普通檔的內容變更，缺差異或無法核實也不整合"
        pin_sha = res.get("pin_sha256")
        if not pin_sha:
            return 2, "審查釘核驗沒回傳摘要，留痕會變成查不了的宣稱；拒絕整合"
    base_v = read_json(VERSIONED[0], cwd, old)["version"]
    new = work
    if changed and vtuple(read_json(VERSIONED[0], cwd, work)["version"]) <= vtuple(base_v):
        new = _bump_commit(cwd, work, base_v)
        # work 是補版前的整合來源；自動補版出來的 new 是「第二顆 commit」，不查就等於讓未審內容搭班車（R7-M05）。
        bp = bump_only_problems(cwd, work, new)
        if bp:
            return 2, f"自動補版越界（整合來源 {work[:7]}，補出 {new[:7]}）：" + "；".join(bp)
    # 技能長度契約在整合閘門也擋（2026-11-30 審查 R3-M05）。判準只有一份：呼叫 release_verify 那個純函式，
    # 這裡不多寫一份規則（兩份遲早漂）。以前只有 verify 會紅，而 land 不查——「沒跑 verify 就 land」能把超標技能推出去。
    # 2026-11-30 審查 R4-C01：以前這裡用 `"讀不到" not in p` 放掉缺檔，註解還宣稱「缺檔由 tree_problems 負責」——
    # 查證後 tree_problems 只查版號與 description，那道兜底根本不存在，於是「刪掉或改名契約技能」能繞過整合閘門，
    # 把缺失核心科研技能的版本發布出去。現在全部 fail-closed，合成 repo 缺檔改由 _min_skill_files() 補合法基準檔。
    import release_verify
    lp = release_verify.length_contract_problems(cwd, rev=new)
    if lp:
        return 2, "整合閘門不過（技能長度契約）：" + "；".join(lp)
    errs = tree_problems(cwd, new, old)
    if errs:
        return 2, "整合閘門不過：" + "；".join(errs)
    def probe() -> tuple[Path | None, str]:
        """找出檢出 target 的工作樹並試跑同步。回 (工作樹, 拒絕理由)。"""
        found = _checked_out_at(cwd, target)
        if len(found) > 1:
            return None, (f"{target} 同時被 {len(found)} 個工作樹檢出；讓多的切走再重跑（ref 未動）："
                          + "、".join(map(str, found)))
        wt = found[0] if found else None
        if wt and not wt.is_dir():
            return wt, f"{wt}（target 檢出的工作樹）不存在，無法同步前進（ref 未動）"
        if wt:
            # 訊息要帶 read-tree 自己的話：它會點出是哪個檔案「將丟失本地修改」，只講「有衝突變更」
            # 等於叫使用者自己去猜（2026-11-30 第 5 輪自測卡兩次都卡在看不出是哪個檔）。
            rt = git("read-tree", "-m", "-u", "-n", old, new, cwd=wt)
            if rt.returncode != 0:
                why = ((rt.stderr or "") + (rt.stdout or "")).strip()[:400]
                return wt, (f"{wt} 的工作樹或 index 無法同步前進；先處理後重跑（ref 未動）"
                            f"｜read-tree {old[:7]}→{new[:7]}：{why or '無輸出，手動跑 git read-tree -m -u -n 看'}")
        return wt, ""

    if gate:  # 不論改了哪個檔都跑：清單讀得到的範圍不另列名單
        if why := probe()[1]:  # 先試一次：同步不了就別白跑全套
            return 2, why
        kept = _listed(cwd, new)
        for cmd in _listed(cwd, old):
            if cmd not in kept:
                print(f"[release] 這次拿掉：{cmd}", flush=True)
        if why := gate(new):  # 驗的是整合後會成為 target 的那顆
            return 2, "整合閘門不過：" + why
    # 全套要跑幾十秒，期間可能有人切分支或改檔：工作樹一定在這裡重找、重試，緊貼 update-ref 與同步
    wt, why = probe()
    if why:
        return 2, why
    if _before_cas:
        _before_cas()
    r = git("update-ref", "-m", f"sle land {new[:7]}", target, new, old, cwd=cwd)  # 第三參數＝預期舊值（CAS）
    if r.returncode != 0:
        return 3, f"競爭：寫入瞬間 {target} 已被別線移動，未寫入（{r.stderr.strip()}）；核實新基準、重放並重驗後再整合"
    # CAS 成功後才動工作樹：失敗不需要回滾別線的成果，只要明說。緊貼 update-ref，動手前確認它還在 target 上
    sync_bad, moved, raced = False, "", ""
    if wt:
        if git("symbolic-ref", "-q", "HEAD", cwd=wt).stdout.strip() != target:
            moved = f"；{wt} 的 HEAD 已不指向 {target}，沒有同步它"
        else:
            sync_bad = git("read-tree", "-m", "-u", old, new, cwd=wt).returncode != 0
            # 確認與同步之間的空窗防不掉（沒有鎖），事後再看一次抓出來
            now = git("symbolic-ref", "-q", "HEAD", cwd=wt).stdout.strip()
            if now != target:
                raced = (f"{wt} 在同步途中從 {target} 切到 {now or 'detached HEAD'}，同步可能寫進了那一邊；先 `git -C {wt} status`，"
                         f"出現不是你做的暫存變更就 `git -C {wt} read-tree -m -u {new[:7]} {old[:7]}` 還原")
    # 整合留痕：推送守門靠它確認「這個 tip 經過 land」；旁路理由也因此留存（以前只印 stderr）
    how = f"pin={pin_sha[:16]}" if pin else (f"bypass={no_pin_reason}" if changed else "no-dist")
    # 自動補版時留痕要寫出「審查原本驗的是哪顆」：不然事後只看到 new，查不出它前面還有沒有別人動過（R7-M05）。
    if repair_of:
        how += f"; repair-of={repair_of}"
    conv = "" if new == work or repair_of else f"; reviewed={work}"
    nr = git("notes", "--ref=sle-land", "add", "-f", "-m", f"{how}; base={old}; source={source}{conv}", new, cwd=cwd)
    msgs = []
    if nr.returncode != 0:  # 不可靜默：沒留痕的 tip 之後會被 pre-push 擋，使用者要知道為什麼
        msgs.append(f"land 留痕寫入失敗（{nr.stderr.strip()}）；請手動 `git notes --ref=sle-land add -m \"<理由>\" {new[:7]}`")
    if raced:
        msgs.append(raced)
    elif sync_bad:  # ref 已在 new、HEAD＝new，`reset --keep new` 什麼都不會更新；要用 old→new 的兩路合併保留本機變更
        msgs.append(f"{wt} 同步失敗：先處理衝突的本機變更（commit 或另存），再 `git -C {wt} read-tree -m -u {old[:7]} {new[:7]}`")
    if msgs:
        return 4, f"{target} 已前進到 {new[:7]}，但 " + "；".join(msgs) + moved
    conv_msg = "" if new == work else f"；整合來源 {work[:7]}，自動補版為 {new[:7]}"
    return 0, f"{target} {old[:7]} → {new[:7]}（版號 {read_json(VERSIONED[0], cwd, new)['version']}{conv_msg}）{moved}"


EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def check_push(lines: list[str], cwd: Path = ROOT) -> list[str]:
    """pre-push：推 main 時，範圍內動了可分發檔的每一段都必須有 land 留痕（tip 的 base 往回接，直到遠端已有的祖先）。
    只擋「忘了走 land／疊一個文件提交遮住前面的未審提交」這類誤操作；note 可手動補，惡意繞過靠遠端強制（見 RELEASE.md）。
    緊急旁路：SLE_ALLOW_UNLANDED_PUSH=<理由>（理由印出，不靜默）。"""
    errs = []
    for ln in lines:
        parts = ln.split()
        if len(parts) != 4 or parts[2] != "refs/heads/main" or set(parts[1]) == {"0"}:
            continue
        local, remote = parts[1], parts[3]
        new_remote = set(remote) == {"0"}
        cur = local
        for _ in range(100):  # 鏈長上限，防壞 note 造成迴圈
            if not new_remote and git("merge-base", "--is-ancestor", cur, remote, cwd=cwd).returncode == 0:
                break  # 這一段遠端已經有了
            # 讀取走與 land 同一份事實（第 8 輪審查 R8-C01：以前這邊用 `-z`、land 用非 `-z`，
            # 中文檔名兩側讀出不同結果，land 那側誤判「沒動分發檔」而蓋了 no-dist 留痕，
            # 這邊卻只查留痕存不存在，於是那枚與事實不符的留痕反過來成了放行憑證）。
            entries, cerr = change_set(cwd, EMPTY_TREE if new_remote else remote, cur)
            if cerr:  # 比不出範圍（例如遠端 sha 本機沒有）：fail closed，不放行
                errs.append(f"無法比對推送範圍 {(EMPTY_TREE if new_remote else remote)[:7]}..{cur[:7]}（{cerr}）；先 fetch；SHA-256 repo 不適用本守門，請用 SLE_ALLOW_UNLANDED_PUSH 明寫理由")
                break
            files = dist_entries(entries)
            if not files:
                break
            note = git("notes", "--ref=sle-land", "show", cur, cwd=cwd)
            if note.returncode != 0:
                # 上面算的是「遠端..cur」的**累積**差異，所以一段已合法 land 的分發變更會讓累積差異一直非空。
                # 直接提交到 main 的純文件提交（本 repo 的正常工作流，2026-11-30 實測 main 上 242 個提交有 216 個
                # 沒有 land 留痕）本身沒有留痕，也不該有；照累積差異判就會把它誤擋（第 10 輪審查 R10-M01）。
                # 只對**單親**提交放行這一步，且必須先證明「這一步自己」沒動可分發檔，然後沿 parent 繼續往上查 ——
                # 前面若真有未 land 的分發提交，走到那裡照樣紅（不是放整條鏈）。
                ps = git("rev-list", "--parents", "-n", "1", cur, cwd=cwd).stdout.split()
                if len(ps) == 2:
                    step, step_err = change_set(cwd, ps[1], cur)
                    if not step_err and not dist_entries(step):
                        cur = ps[1]
                        continue
                errs.append(f"推送 main 動了可分發檔（{files[0]} 等 {len(files)} 個），但 {cur[:7]} 沒有 land 留痕；請走 `release.py land`")
                break
            m = re.search(r"base=([0-9a-f]{40})", note.stdout)
            if not m:
                errs.append(f"{cur[:7]} 的 land 留痕沒有 base（舊版或手寫），無法確認前面的提交也經過 land；請重新 land")
                break
            seg = m.group(1)
            # 判這一段的留痕符不符事實，要用**留痕自己的 base..cur**，不能一路拿遠端當基準
            #（第 9 輪審查 R9-M02：多段 land 時，前一段動過分發檔、這一段合法 `no-dist`，
            #  拿遠端比就會把合法留痕讀成「與事實不符」，正常發布鏈被拒，反而把人推向旁路推送）。
            if seg == cur:
                errs.append(f"{cur[:7]} 的 land 留痕 base 指向自己，無法界定這一段的範圍；請重新 land")
                break
            if git("merge-base", "--is-ancestor", seg, cur, cwd=cwd).returncode != 0:
                errs.append(f"{cur[:7]} 的 land 留痕 base {seg[:7]} 不是它的祖先（手寫或錯基準的留痕）；請重新 land")
                break
            if note.stdout.startswith("no-dist"):
                # 兩側讀取同源之後，「這一段有分發變更卻拿到 no-dist 留痕」只可能來自手寫、過期或錯基準的留痕，
                # 那正是本守門要擋的東西，不能因為留痕存在就放行（第 8 輪審查 R8-C01 後半）。
                seg_entries, seg_err = change_set(cwd, seg, cur)
                if seg_err:  # 該段範圍查不了就不能放行：與外層同一規矩，查不了不能當成沒變更
                    errs.append(f"無法比對 {seg[:7]}..{cur[:7]}（{seg_err}）；先 fetch 再推")
                    break
                seg_files = dist_entries(seg_entries)
                if seg_files:
                    errs.append(f"{cur[:7]} 的留痕宣稱「沒動可分發檔」，但 {seg[:7]}..{cur[:7]} "
                                f"實際動了 {seg_files[0]} 等 {len(seg_files)} 個；留痕與事實不符，請重新走 land")
                    break
            cur = seg
        else:  # 鏈長超過上限（含 note 互指成環）：fail closed
            errs.append("land 留痕鏈超過 100 段或成環，無法確認；請重新 land")
    why = os.environ.get("SLE_ALLOW_UNLANDED_PUSH", "").strip()
    if errs and why:
        print(f"[release] 旁路推送守門：{why}", file=sys.stderr)
        return []
    return errs


HOOK = '#!/bin/sh\n# 由 scripts/release.py install-hook 安裝\nexec "$(command -v python || command -v python3)" scripts/release.py check --staged\n'
PUSH_HOOK = '#!/bin/sh\n# 由 scripts/release.py install-hook 安裝\nexec "$(command -v python || command -v python3)" scripts/release.py check-push\n'


def install_hook(cwd: Path = ROOT) -> Path:
    hooks = Path(git("rev-parse", "--git-path", "hooks", cwd=cwd).stdout.strip())
    want = {(hooks if hooks.is_absolute() else cwd / hooks) / name: body for name, body in (("pre-commit", HOOK), ("pre-push", PUSH_HOOK))}
    for hook, body in want.items():  # 先看完兩個再寫。沒改過的舊版掛勾是我們自己裝的，直接換新
        if hook.exists() and hook.read_text(encoding="utf-8") not in (body, body.replace('"$(command -v python || command -v python3)"', "python")):
            raise SystemExit(f"[release] {hook} 已有別的內容，不覆蓋；請手動合併")
    for hook, body in want.items():
        hook.write_text(body, encoding="utf-8", newline="\n")
        hook.chmod(0o755)
    return next(iter(want))


def self_check() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        g = lambda *a: git(*a, cwd=repo)  # noqa: E731
        g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
        (repo / ".gitignore").write_bytes((ROOT / ".gitignore").read_bytes())
        (repo / ".claude-plugin").mkdir(); (repo / ".codex-plugin").mkdir(); (repo / "skills").mkdir()
        for rel in VERSIONED:
            (repo / rel).write_text(json.dumps({"name": "sle", "version": "0.1.0", "description": describe("0.1.0")}), encoding="utf-8")
        (repo / MARKETPLACE).write_text(json.dumps({"description": describe("0.1.0"), "plugins": [{"description": describe("0.1.0")}]}), encoding="utf-8")
        (repo / CODEX_MARKETPLACE).parent.mkdir(parents=True)
        (repo / CODEX_MARKETPLACE).write_text(json.dumps({"name": "sle", "interface": {"displayName": "SLE"},
            "plugins": [{"name": "sle", "source": {"source": "local", "path": "./"},
                         "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                         "category": "Productivity"}]}), encoding="utf-8")
        (repo / "skills/a.md").write_text("a", encoding="utf-8")
        g("add", "-A"); g("commit", "-q", "-m", "init")
        assert problems(repo) == [], f"S1：乾淨基線不該報錯：{problems(repo)}"
        for rel, ignored in ((CODEX_MARKETPLACE, False), (".agents/local.json", True),
                             ("skills/test/.agents/local.json", True),
                             ("scripts/.agents/plugins/marketplace.json", True)):
            p = repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            if not p.exists():
                p.write_text("{}", encoding="utf-8")
            checked = g("check-ignore", "--no-index", "--quiet", rel)
            assert (checked.returncode == 0) == ignored, f"S1a：.gitignore 對 {rel} 判定錯誤"
        gate_repo = _mkrepo(tmp, "catalog-gates")
        gate = lambda *a: git(*a, cwd=gate_repo)  # noqa: E731
        dup_path = gate_repo / CODEX_MARKETPLACE
        canonical = dup_path.read_text(encoding="utf-8")
        duplicate = canonical.replace('"name": "sle"', '"name": "other", "name": "sle"', 1)
        dup_path.write_text(duplicate, encoding="utf-8")
        assert any("重複鍵" in p for p in problems(gate_repo)), "S1e：工作樹 catalog 重複鍵必須擋"
        gate("add", CODEX_MARKETPLACE)
        assert any("重複鍵" in p for p in problems(gate_repo, staged=True)), "S1f：index catalog 重複鍵必須擋"
        gate("commit", "-q", "-m", "duplicate catalog key")
        bad_rev = gate("rev-parse", "HEAD").stdout.strip()
        assert any("重複鍵" in p for p in tree_problems(gate_repo, bad_rev, f"{bad_rev}^")), \
            "S1g：commit catalog 重複鍵必須擋"
        for key, replacement in (( '"source": "local"', '"source": "other", "source": "local"'),
                                 ('"path": "./"', '"path": "../", "path": "./"')):
            raw = canonical.replace(key, replacement, 1)
            try:
                strict_json(raw, CODEX_MARKETPLACE)
            except ValueError:
                pass
            else:
                raise AssertionError(f"S1g：catalog parser 應拒絕重複／歧義鍵 {key}")
        rogue = gate_repo / ".agents" / "local.json"
        rogue.parent.mkdir(parents=True, exist_ok=True)
        rogue.write_text("{}", encoding="utf-8")
        gate("add", "-f", ".agents/local.json")
        gate("commit", "-q", "-m", "force add agent residue")
        rogue_rev = gate("rev-parse", "HEAD").stdout.strip()
        assert any("只能追蹤" in p for p in tree_problems(gate_repo, rogue_rev, f"{rogue_rev}^")), \
            "S1h：強制追蹤的 .agents 殘留必須由 tree gate 擋"
        gate("rm", "-q", "-f", ".agents/local.json")
        gate("commit", "-q", "-m", "remove root agent residue")
        gate_clean = gate("rev-parse", "HEAD").stdout.strip()
        nested_rogue = gate_repo / "skills" / "test" / ".agents" / "local.json"
        nested_rogue.parent.mkdir(parents=True, exist_ok=True)
        nested_rogue.write_text("{}", encoding="utf-8")
        gate("add", "-f", "skills/test/.agents/local.json")
        gate("commit", "-q", "-m", "force add nested agent residue")
        nested_rev = gate("rev-parse", "HEAD").stdout.strip()
        nested_problems = tree_problems(gate_repo, nested_rev, gate_clean)
        assert any("skills/test/.agents/local.json" in p for p in nested_problems), \
            "S1i：強制追蹤的巢狀 .agents 殘留必須由 tree gate 擋"
        def mode_case(rel, mode, oid, label):
            with tempfile.TemporaryDirectory() as index_dir:
                env = {"GIT_INDEX_FILE": str(Path(index_dir) / "index")}
                assert git("read-tree", gate_clean, cwd=gate_repo, env=env).returncode == 0
                assert git("update-index", "--add", "--cacheinfo", f"{mode},{oid},{rel}",
                           cwd=gate_repo, env=env).returncode == 0
                tree = git("write-tree", cwd=gate_repo, env=env).stdout.strip()
            bad = git("commit-tree", tree, "-p", gate_clean, "-m", label, cwd=gate_repo).stdout.strip()
            issues = tree_problems(gate_repo, bad, gate_clean)
            assert any(rel in issue for issue in issues), f"{label}：tree gate 必須拒絕 {rel}（mode={mode}）：{issues}"
        catalog_oid = hash_blob(gate_repo, canonical.encode("utf-8"))
        mode_case(CODEX_MARKETPLACE, "120000", catalog_oid, "S1j：Codex catalog symlink mode")
        mode_case("skills/test/.agents", "120000", catalog_oid, "S1k：末端 .agents symlink mode")
        mode_case("skills/test/.agents", "160000", gate_clean, "S1l：末端 .agents gitlink mode")
        catalog_path = repo / CODEX_MARKETPLACE
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        catalog["plugins"][0]["source"]["path"] = "../"
        catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
        assert any("source.path" in p for p in problems(repo)), "S1b：Codex marketplace 越界路徑必須擋"
        catalog["plugins"][0]["source"]["path"] = "./"
        catalog["plugins"][0]["name"] = "other"
        catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
        assert any("plugins[0].name" in p for p in problems(repo)), "S1c：Codex marketplace plugin 名稱錯誤必須擋"
        catalog["plugins"][0]["name"] = "sle"
        catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
        catalog_path.unlink()
        assert any(CODEX_MARKETPLACE in p for p in problems(repo)), "S1d：Codex marketplace 缺檔必須擋"
        catalog_path.parent.mkdir(parents=True, exist_ok=True)
        catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
        (repo / "skills/a.md").write_text("b", encoding="utf-8")
        assert any("未高於 HEAD" in p for p in problems(repo)), "S2：改可分發檔沒升版必須擋"
        (repo / "README.md").write_text("doc", encoding="utf-8")
        (repo / "skills/a.md").write_text("a", encoding="utf-8")
        assert problems(repo) == [], "S3：只改非分發檔不該擋"
        (repo / "skills/a.md").write_text("b", encoding="utf-8")
        # S4 撞號：工作樹手寫成「計畫時記下的」0.1.1，但他線已先把 HEAD 推到 0.1.1 → bump 必須給 0.1.2
        for rel in VERSIONED:
            (repo / rel).write_text(json.dumps({"name": "sle", "version": "0.1.1", "description": describe("0.1.1")}), encoding="utf-8")
        (repo / MARKETPLACE).write_text(json.dumps({"description": describe("0.1.1"), "plugins": [{"description": describe("0.1.1")}]}), encoding="utf-8")
        g("commit", "-q", "-m", "他線 0.1.1", "--", *VERSIONED, MARKETPLACE)
        assert any("未高於 HEAD" in p for p in problems(repo)), "S4a：版號等於 HEAD 仍要擋"
        assert bump(repo) == "0.1.2" and problems(repo) == [], "S4b：bump 必須讀 HEAD 再 +1"
        assert bump(repo) == "0.1.2", "S4c：重跑 bump 要冪等（讀 HEAD，不是讀工作樹再累加）"
        assert bump(repo, to="0.2.0") == "0.2.0" and problems(repo) == [], "S4d：bump --to 指定更高的版號（例 0.8.x → 0.9.0）"
        for old, new in (("0.9.800001", "0.9.81"), ("0.9.81", "0.9.82"), ("0.9.99", "0.10.0"), ("0.99.99", "1.0.0")):
            assert next_version(old) == new and vtuple(new) > vtuple(old), f"S4g：{old} 的下一版必須是較高的 {new}"
        assert vtuple("0.9.799999") < vtuple("0.9.800000") < vtuple("0.9.800001"), "S4h：舊制長版號之間的先後不變"
        for bad in ("0.1.1", "0.1.0", "abc", "1.2", "0.1.200"):
            try:
                bump(repo, to=bad)
                raise AssertionError(f"S4e：--to {bad} 必須拒絕（不高於 HEAD 或格式不對）")
            except SystemExit:
                pass
        assert bump(repo) == "0.1.2", "S4f：指定版號後再不帶 --to 仍回到 HEAD+1（讀 HEAD，不累加）"
        # S5 單份失同步
        d = json.loads((repo / VERSIONED[2]).read_text(encoding="utf-8")); d["version"] = "0.1.1"
        (repo / VERSIONED[2]).write_text(json.dumps(d), encoding="utf-8")
        assert any("不一致" in p for p in problems(repo)), "S5：三份版號不一致必須擋"
        bump(repo)
        # S6 marketplace 內層描述漂移（上一版真實漏改過 plugins[0]）
        d = json.loads((repo / MARKETPLACE).read_text(encoding="utf-8")); d["plugins"][0]["description"] = "v0.1.1：舊"
        (repo / MARKETPLACE).write_text(json.dumps(d), encoding="utf-8")
        assert any("description" in p for p in problems(repo)), "S6：marketplace plugins[0] 描述漂移必須擋"
        bump(repo)
        # S7 pre-commit 實際擋下：未升版的分發檔提交被拒、升版後放行；--only 路徑提交也走同一道
        (repo / "scripts").mkdir(exist_ok=True)
        (repo / "scripts/release.py").write_text(Path(__file__).read_text(encoding="utf-8"), encoding="utf-8")
        g("add", "--", "scripts/release.py", *VERSIONED, MARKETPLACE)
        g("commit", "-q", "-m", "release", "--no-verify")
        hook = install_hook(repo)
        hook.write_text(HOOK.replace('"$(command -v python || command -v python3)"', "python"), encoding="utf-8", newline="\n")
        assert install_hook(repo).read_text(encoding="utf-8") == HOOK, "S7：自己裝過的舊掛勾要能換新"
        hook.write_text(HOOK + "echo mine\n", encoding="utf-8", newline="\n")
        try:
            install_hook(repo)
            raise AssertionError("S7：使用者改過的掛勾不能覆蓋")
        except SystemExit:
            hook.write_text(HOOK, encoding="utf-8", newline="\n")
        (repo / "skills/a.md").write_text("c", encoding="utf-8")
        g("add", "--", "skills/a.md")
        r = g("commit", "-q", "--only", "-m", "no bump", "--", "skills/a.md")
        assert r.returncode != 0, f"S7a：pre-commit 應擋未升版提交：{r.stdout}{r.stderr}"
        bump(repo)
        g("add", "--", "skills/a.md", *VERSIONED, MARKETPLACE)
        r = g("commit", "-q", "--only", "-m", "bump", "--", "skills/a.md", *VERSIONED, MARKETPLACE)
        assert r.returncode == 0, f"S7b：升版後應放行：{r.stdout}{r.stderr}"
        # S8 重播：一個沒升版的歷史提交要被 check-commit 抓到，升過版的不抓
        (repo / "skills/a.md").write_text("d", encoding="utf-8")
        g("commit", "-q", "--no-verify", "-m", "漏升版", "--", "skills/a.md")
        assert check_commit("HEAD", repo) and not check_commit("HEAD^", repo), "S8：check-commit 判別錯誤"
    print("[release] self-check OK（S1–S8）")


_PARTS = ("base", "land", "fault")  # 三段各用自己的臨時 repo，可以同時跑


def _self_check_parts() -> int:
    """三段各開一個行程同時跑（時間幾乎都花在開 git），任一段紅就紅。"""
    from concurrent.futures import ThreadPoolExecutor
    run = lambda p: subprocess.run([sys.executable, __file__, "--self-check", p], stdin=subprocess.DEVNULL,  # noqa: E731
                                   capture_output=True, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    sys.stdout.reconfigure(errors="replace")
    ok = True
    with ThreadPoolExecutor(max_workers=len(_PARTS)) as pool:
        for name, cp in zip(_PARTS, pool.map(run, _PARTS)):
            out = cp.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
            print(out + cp.stderr.decode("utf-8", "replace"), end="")
            # 結束碼與最後一行都要是通過：中途用 0 離開的段不能算過
            ok &= cp.returncode == 0 and out.strip().splitlines()[-1:] == [f"[release] self-check {name}: PASS"]
    print(f"[release] self-check {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


def _self_check_part(part: str) -> int:
    before = (ROOT / ".claude-plugin/plugin.json").read_bytes()
    os.environ.pop("SLE_RELEASE_DEFER", None)  # 呼叫端設了延後配版號，會讓「沒升版要擋」那條假失敗
    for key in ("GIT_NO_REPLACE_OBJECTS", "GIT_GRAFT_FILE"):  # 閘門會帶進來，留著就測不出 land 弄丟保護
        os.environ.pop(key, None)
    import release_verify  # noqa: F401  讓 release_verify 用的那份 release 副本也進 _module_copies，fast_reads 才蓋得齊
    if part == "base":
        import io
        real_push, real_in = globals()["check_push"], sys.stdin
        try:  # 正式的 check-push 入口：檢查說不行就要擋
            globals()["check_push"], sys.stdin = (lambda lines: ["擋"] if lines == ["x"] else []), io.StringIO("x\n")
            assert main(["check-push"]) == 1, "check-push 入口要照檢查結果擋下"
        finally:
            globals()["check_push"], sys.stdin = real_push, real_in
        assert main(["bump", "--help"]) == 0 and (ROOT / ".claude-plugin/plugin.json").read_bytes() == before, "bump --help 不得升版"
        # 正式的 verify 與 land 也要走批次讀取（在 fast_reads 外面驗，裡面驗一定是真）
        seen: list = []
        gates: list = []
        note = lambda *a, **k: (gates.append(k.get("gate")) if "source" in k else None) or seen.append(all("fast_reads" in m.git.__qualname__ for m in _module_copies()))  # noqa: E731
        real = release_verify.main, globals()["land"]
        release_verify.main, globals()["land"] = (lambda a: note() or 0), (lambda **k: note(**k) or (0, "測試"))
        try:
            main(["verify"])
            main(["land", "--source", "HEAD"])
        finally:
            release_verify.main, globals()["land"] = real
        assert seen == [True, True] and "fast_reads" not in git.__qualname__, f"verify／land 要只開一個 git，結束要還原：{seen}"
        assert gates == [full_check_gate], "正式的 land 入口要掛發布前全套閘門"
        with tempfile.TemporaryDirectory() as td:  # 物件遺失要講成讀取失敗，不能講成檔案不存在
            repo = _mkrepo(td)
            oid = git("rev-parse", f"HEAD:{VERSIONED[0]}", cwd=repo).stdout.strip()
            obj = repo / ".git/objects" / oid[:2] / oid[2:]
            os.replace(obj, Path(td) / "moved")
            with fast_reads():
                lost, gone = git_blob(repo, f"HEAD:{VERSIONED[0]}"), git_blob(repo, "HEAD:沒有這個檔")
            assert lost[0] is None and lost[1] and gone == (None, None), f"物件遺失與檔案不存在要分開講：{lost} {gone}"
    with fast_reads():
        {"base": self_check, "land": land_self_check, "fault": fault_self_check}[part]()
    if part == "base":
        _checks_self_check()
    if part == "land":
        print("[release] land／歷史重播 OK（L1–L10、T-R8-01／02／04）")
    print(f"[release] self-check {part}: PASS")
    return 0



def _min_skill_files() -> dict[str, str]:
    """合成 repo 的最小合法契約技能。

    技能清單與段落要求一律取自 `release_verify.LENGTH_CONTRACTS`，不在這裡重寫一份判準（兩份遲早漂）。
    存在的理由：整合閘門現在對缺檔也 fail-closed（R4-C01），自測的合成 repo 得有合法基準檔，
    缺檔與改名才能當紅案例用（L10n／L10o），而不是靠正式程式開豁免。
    """
    import release_verify
    out: dict[str, str] = {}
    for name, c in release_verify.LENGTH_CONTRACTS.items():
        body = f"# {name}\n"
        if "critical_prefix_heading" in c:
            body += f"## {c['critical_prefix_heading']}\n占位\n"
        if "section_heading" in c:
            body += f"## {c['section_heading']}\n占位\n"
        if "fixed_block_max" in c:
            body += "研究專屬固定句（逐字）：\n\n```\n固定句占位\n```\n"
        out[f"skills/{name}/SKILL.md"] = body
    return out


def _mkrepo(tmp: str, name: str = "main") -> Path:
    repo = Path(tmp) / name
    repo.mkdir()
    g = lambda *a: git(*a, cwd=repo)  # noqa: E731
    g("init", "-q", "-b", "main"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
    for d in (".claude-plugin", ".codex-plugin", "skills"):
        (repo / d).mkdir()
    for rel in VERSIONED:
        (repo / rel).write_text(json.dumps({"name": "sle", "version": "0.1.0", "description": describe("0.1.0")}), encoding="utf-8")
    (repo / MARKETPLACE).write_text(json.dumps({"description": describe("0.1.0"), "plugins": [{"description": describe("0.1.0")}]}), encoding="utf-8")
    codex_marketplace = {"name": "sle", "interface": {"displayName": "SLE"}, "plugins": [{
        "name": "sle", "source": {"source": "local", "path": "./"},
        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}, "category": "Productivity"}]}
    (repo / CODEX_MARKETPLACE).parent.mkdir(parents=True)
    (repo / CODEX_MARKETPLACE).write_text(json.dumps(codex_marketplace), encoding="utf-8")
    (repo / "skills/a.md").write_text("a", encoding="utf-8")
    for rel, body in _min_skill_files().items():
        (repo / rel).parent.mkdir(exist_ok=True)
        (repo / rel).write_text(body, encoding="utf-8")
    g("add", "-A"); g("commit", "-q", "-m", "init")
    return repo


def land_self_check() -> None:
    """歷史事故重播：0.8.109 撞號、89d9e89 沒升版、a2417ee 掃進他線；外加 CAS 競爭的故障注入。"""
    def ver(repo: Path, rev: str = "main") -> str:
        return read_json(VERSIONED[0], repo, rev)["version"]
    with tempfile.TemporaryDirectory() as tmp:
        main = _mkrepo(tmp)
        g = lambda *a, c=main: git(*a, cwd=c)  # noqa: E731
        wa, wb = Path(tmp) / "wa", Path(tmp) / "wb"
        g("worktree", "add", "-q", "-b", "a", str(wa)); g("worktree", "add", "-q", "-b", "b", str(wb))
        # L1 撞號（0.8.109）：兩個 worktree 從同一基線各自「HEAD+1」＝都寫 0.1.1（舊流程）
        for w, f in ((wa, "x"), (wb, "y")):
            (w / f"skills/{f}.md").write_text(f, encoding="utf-8")
            bump(w)
            g("add", "-A", c=w); g("commit", "-q", "--no-verify", "-m", f"{f} 0.1.1", c=w)
        assert land(main, "a")[0] == 2, "L9：動可分發檔卻無 pin、無旁路理由必須拒"
        assert land(main, "a", no_pin_reason="selfcheck")[0] == 0 and ver(main) == "0.1.1"
        tip = g("rev-parse", "main").stdout.strip()
        assert "bypass=selfcheck" in git("notes", "--ref=sle-land", "show", tip, cwd=main).stdout, "L10：land 要留痕（含旁路理由）"
        assert check_push([f"refs/heads/main {tip} refs/heads/main {g('rev-parse', 'main~1').stdout.strip()}"], main) == [], "L10b：經 land 的 tip 可推"
        assert check_push([f"refs/heads/main {tip} refs/heads/main {'0' * 40}"], main), "L10e：新遠端 main 要整條歷史都經 land；此 repo 初始提交沒留痕，必須擋"
        assert "base=" in git("notes", "--ref=sle-land", "show", tip, cwd=main).stdout, "L10e2：留痕要記 base，守門才能沿鏈往回接"
        wr = Path(tmp) / "wr"
        g("worktree", "add", "-q", "-b", "raw", str(wr))
        (wr / "skills" / "raw.md").write_text("r", encoding="utf-8")
        g("add", "-A", c=wr); g("commit", "-q", "--no-verify", "-m", "raw", c=wr)
        rawtip = g("rev-parse", "raw").stdout.strip()
        assert check_push([f"refs/heads/main {rawtip} refs/heads/main {tip}"], main), "L10c：沒經 land 的可分發檔提交推 main 必須擋"
        assert check_push([f"refs/heads/main {tip} refs/heads/main {'1' * 40}"], main), "L10g：遠端 sha 本機沒有＝比不出範圍，必須 fail closed"
        os.environ["SLE_ALLOW_UNLANDED_PUSH"] = "selfcheck"
        try:
            assert check_push([f"refs/heads/main {rawtip} refs/heads/main {tip}"], main) == [], "L10d：明寫理由可旁路"
        finally:
            del os.environ["SLE_ALLOW_UNLANDED_PUSH"]
        code, msg = land(main, "b", no_pin_reason="selfcheck")
        assert code == 3 and ver(main) == "0.1.1", f"L1：第二個撞號者必須被拒、target 不動：{msg}"
        # L2 新流程：worker 不升版（延後），整合階段代配；rebase 後第二個拿到 0.1.2、不撞號
        wc = Path(tmp) / "wc"
        g("worktree", "add", "-q", "-b", "c", str(wc), "main")
        (wc / "skills/c.md").write_text("c", encoding="utf-8")
        g("add", "-A", c=wc); g("commit", "-q", "--no-verify", "-m", "c 不升版", c=wc)
        code, msg = land(main, "c", no_pin_reason="selfcheck")
        assert code == 0 and ver(main) == "0.1.2" and not tree_problems(main, "main", "main~1"), f"L2：整合階段應代配 0.1.2：{msg}"
        # L3 沒升版（89d9e89）：--no-verify 繞過 pre-commit 的提交，在整合閘門仍被補版號
        wd = Path(tmp) / "wd"
        g("worktree", "add", "-q", "-b", "d", str(wd), "main")
        (wd / "skills/a.md").write_text("改", encoding="utf-8")
        g("commit", "-q", "--no-verify", "-am", "漏升版", c=wd)
        assert check_commit("d", main), "L3：重播確認這個提交確實漏升版"
        assert land(main, "d", no_pin_reason="selfcheck")[0] == 0 and ver(main) == "0.1.3", "L3：land 必須補上版號"
        # L4 CAS 故障注入：驗完、寫 ref 的瞬間別線搶先 → 不寫、ref 維持別線的值
        we = Path(tmp) / "we"
        g("worktree", "add", "-q", "-b", "e", str(we), "main")
        (we / "skills/e.md").write_text("e", encoding="utf-8")
        g("add", "-A", c=we); g("commit", "-q", "--no-verify", "-m", "e", c=we)
        stolen = {}
        def steal() -> None:  # 在 CAS 前讓 main 前進一格
            tree = g("rev-parse", "main^{tree}").stdout.strip()
            stolen["oid"] = g("commit-tree", tree, "-p", "main", "-m", "別線搶先").stdout.strip()
            g("update-ref", "refs/heads/main", stolen["oid"])
        code, msg = land(main, "e", _before_cas=steal, no_pin_reason="selfcheck")
        assert code == 3 and g("rev-parse", "main").stdout.strip() == stolen["oid"], f"L4：CAS 失敗必須不覆蓋別線：{msg}"
        # L5 --no-verify 被繞過 pre-commit 不影響保障：upstream tip 若未升版就不會被 land 放行（tree_problems）
        assert tree_problems(main, g("rev-parse", "d").stdout.strip(), g("rev-parse", "d~1").stdout.strip()), "L5：d 相對其父動了分發檔但版號未高於 → 閘門要擋"
        # L6 a2417ee 掃進他線改動：pin 只含本線，commit 卻 add -A
        import review_pin
        (main / "scripts").mkdir(exist_ok=True)
        (main / "scripts/other.py").write_text("他線", encoding="utf-8")  # 他線未提交改動
        (main / "skills/a.md").write_text("本線", encoding="utf-8")
        pf = Path(tmp) / "pin.json"
        pf.write_text(json.dumps(review_pin.pin(main, scope=["skills"])), encoding="utf-8")
        g("add", "-A"); g("commit", "-q", "--no-verify", "-m", "git add -A")
        res = review_pin.verify(pf, main, rev="HEAD")
        assert not res["ok"] and "scripts/other.py" in res["delta"], f"L6：掃入他線改動要被抓到：{res}"
        # land --review-pin 同樣擋：把這個壞提交放在 g 分支上整合
        g("branch", "g"); g("reset", "-q", "--hard", "HEAD~1")
        code, msg = land(main, "g", pin=str(pf))
        assert code == 2 and "審查證據" in msg and g("rev-parse", "main").stdout.strip() != g("rev-parse", "g").stdout.strip(), f"L6b：land 帶 pin 必須拒：{msg}"
        # L8 審查回饋：短名 target 要正規化；exit 3 後 rebase 再帶 pin 重跑必須能過；CAS 失敗後 main 工作樹乾淨
        import review_pin
        wh = Path(tmp) / "wh"
        g("worktree", "add", "-q", "-b", "h", str(wh), "main")
        (wh / "skills/h.md").write_text("h", encoding="utf-8")
        pfh = Path(tmp) / "pinh.json"
        pfh.write_text(json.dumps(review_pin.pin(wh, scope=["skills"])), encoding="utf-8")
        g("add", "-A", c=wh); g("commit", "-q", "--no-verify", "-m", "h", c=wh)
        (main / "skills/z.md").write_text("z", encoding="utf-8"); g("add", "--", "skills/z.md"); g("commit", "-q", "--no-verify", "--only", "-m", "他線先到", "--", "skills/z.md")
        assert land(main, "h", pin=str(pfh))[0] == 3, "L8a：他線先到要 exit 3"
        g("rebase", "-q", "main", c=wh)
        code, msg = land(main, "h", target="main", pin=str(pfh))
        assert code == 0 and not g("status", "--porcelain", "--untracked-files=no").stdout.strip(), f"L8b：rebase 後帶 pin、短名 target 應成功且主工作樹乾淨：{msg}"
        # L7 target 被 worktree 檢出且有衝突的未提交變更 → 拒絕、ref 不動
        (main / "skills/e.md").write_text("髒", encoding="utf-8")
        (wd / "skills/e.md").write_text("e2", encoding="utf-8"); g("add", "-A", c=wd); g("commit", "-q", "--no-verify", "-m", "e2", c=wd)
        before = g("rev-parse", "main").stdout.strip()
        code, _ = land(main, "d", no_pin_reason="selfcheck")
        assert before == g("rev-parse", "main").stdout.strip() and code in (2, 3), "L7：工作樹衝突時 ref 不得移動"
        # L10h：留痕寫不進去（notes ref 被鎖）時 land 不得靜默回 0
        g("worktree", "add", "-q", "-b", "lk", str(Path(tmp) / "wl"))
        (Path(tmp) / "wl" / "skills" / "lk.md").write_text("l", encoding="utf-8")
        g("add", "-A", c=Path(tmp) / "wl"); g("commit", "-q", "--no-verify", "-m", "lk", c=Path(tmp) / "wl")
        lock = Path(g("rev-parse", "--path-format=absolute", "--git-path", "refs/notes/sle-land.lock").stdout.strip())
        lock.parent.mkdir(parents=True, exist_ok=True); lock.write_text("", encoding="utf-8")
        try:
            assert land(main, "lk", no_pin_reason="selfcheck")[0] == 4, "L10h：留痕寫失敗必須回非 0"
            assert not g("status", "--porcelain", "--untracked-files=no").stdout.strip(), "L10h2：留痕失敗也必須同步工作樹（不得留下反向差異）"
        finally:
            lock.unlink()
        g("reset", "-q", "--hard", "HEAD")  # 清掉 L7 留下的髒工作樹
        # L10j：先在 main 直接提交未審的 dist 檔 R，再疊一個只動文件的提交 D 並補「沒有 base 的」note——舊的只驗 tip 會放行
        remote0 = g("rev-parse", "HEAD").stdout.strip()
        (main / "skills" / "evil.md").write_text("e", encoding="utf-8"); g("add", "-A"); g("commit", "-q", "--no-verify", "-m", "evil")
        (main / "docs").mkdir(exist_ok=True); (main / "docs" / "d.md").write_text("d", encoding="utf-8"); g("add", "-A"); g("commit", "-q", "--no-verify", "-m", "doc")
        dtip = g("rev-parse", "HEAD").stdout.strip()
        git("notes", "--ref=sle-land", "add", "-f", "-m", "pin=fake", dtip, cwd=main)
        assert check_push([f"refs/heads/main {dtip} refs/heads/main {remote0}"], main), "L10j：tip 有 note 但沒 base，不得遮住前面未 land 的 dist 提交"
        git("notes", "--ref=sle-land", "add", "-f", "-m", f"pin=fake; base={g('rev-parse', 'HEAD~1').stdout.strip()}", dtip, cwd=main)
        assert check_push([f"refs/heads/main {dtip} refs/heads/main {remote0}"], main), "L10j2：base 接到的下一段（evil）沒有留痕，仍要擋"
        # L10m2：多段 land 要兩個方向都驗（第 9 輪審查 R9-M02）。以前每段都拿「遠端」當比較基準，
        # 於是前一段動過分發檔、後一段合法 `no-dist` 時，合法留痕會被讀成「與事實不符」，正常發布鏈被拒；
        # 只改判基準還不夠，所以要同時證明「合法兩段放行」與「假 no-dist 仍擋」，別把守門改成永真。
        g("reset", "-q", "--hard", remote0)
        wm1, wm2 = Path(tmp) / "wm1", Path(tmp) / "wm2"
        g("worktree", "add", "-q", "-b", "m1", str(wm1))
        (wm1 / "skills" / "m1.md").write_text("m1", encoding="utf-8")
        bump(wm1)  # 動了可分發檔就要升版，否則 land 的 tree_problems 會先擋在別處，驗不到這條路徑
        g("add", "-A", c=wm1); g("commit", "-q", "--no-verify", "-m", "m1", c=wm1)
        assert land(main, "m1", no_pin_reason="selfcheck")[0] == 0, "L10m2：第一段（動分發檔）land 必須成功"
        seg1 = g("rev-parse", "main").stdout.strip()
        g("worktree", "add", "-q", "-b", "m2", str(wm2))
        (wm2 / "docs").mkdir(exist_ok=True); (wm2 / "docs" / "m2.md").write_text("m2", encoding="utf-8")
        g("add", "-A", c=wm2); g("commit", "-q", "--no-verify", "-m", "m2", c=wm2)
        assert land(main, "m2", no_pin_reason="selfcheck")[0] == 0, "L10m2：第二段（只動文件）land 必須成功"
        tip_m = g("rev-parse", "main").stdout.strip()
        assert check_push([f"refs/heads/main {tip_m} refs/heads/main {remote0}"], main) == [], \
            "L10m2 正向：前一段動過分發檔、這一段合法 no-dist，兩段發布鏈必須放行（舊實作在這裡誤擋）"
        # 反向：第三段**真的有**分發變更，卻把 land 寫的留痕換成 `no-dist`——逐段比對後仍必須擋，
        # 否則「把基準改成逐段」就等於把守門改成永真（同一個反例也要能殺掉舊實作，兩邊都才算數）。
        wm3 = Path(tmp) / "wm3"
        g("worktree", "add", "-q", "-b", "m3", str(wm3))
        (wm3 / "skills" / "m3.md").write_text("m3", encoding="utf-8")
        bump(wm3)
        g("add", "-A", c=wm3); g("commit", "-q", "--no-verify", "-m", "m3", c=wm3)
        assert land(main, "m3", no_pin_reason="selfcheck")[0] == 0, "L10m2：第三段（又動分發檔）land 必須成功"
        tip_m3 = g("rev-parse", "main").stdout.strip()
        git("notes", "--ref=sle-land", "add", "-f", "-m", f"no-dist; base={tip_m}", tip_m3, cwd=main)
        assert check_push([f"refs/heads/main {tip_m3} refs/heads/main {remote0}"], main), \
            "L10m2 反向：該段真有分發變更卻拿 no-dist 留痕，必須擋"
        # 手寫留痕的另一種壞法：base 指向**別條線**（不是這段的祖先），意圖是跳過中間未審的段
        other = g("rev-parse", "refs/heads/b").stdout.strip()
        git("notes", "--ref=sle-land", "add", "-f", "-m", f"no-dist; base={other}", tip_m3, cwd=main)
        assert check_push([f"refs/heads/main {tip_m3} refs/heads/main {remote0}"], main), \
            "L10m2 反向二：留痕 base 不是該段的祖先（錯基準／手寫）必須擋"
        g("reset", "-q", "--hard", remote0)
        # L10y：已 land 的分發段之上，有人**直接**在 main 提交純文件變更（不起留痕），再起第二段 land。
        # 沿鏈每步算的是「遠端..cur」的累積差異，那個文件提交會被前面的分發變更帶著一起要求留痕而被誤擋
        #（第 10 輪審查 R10-M01；直接提交到 main 是本 repo 的正常工作流 —— 2026-11-30 實測 main 上
        #  242 個提交有 216 個沒有 land 留痕）。要兩個方向：文件提交放行、未 land 的分發提交照樣擋。
        g("reset", "-q", "--hard", remote0)
        wy = Path(tmp) / "wy"
        g("worktree", "add", "-q", "-b", "y1", str(wy))
        (wy / "skills" / "y1.md").write_text("y1", encoding="utf-8")
        bump(wy)
        g("add", "-A", c=wy); g("commit", "-q", "--no-verify", "-m", "y1", c=wy)
        assert land(main, "y1", no_pin_reason="selfcheck")[0] == 0, "L10y：第一段（動分發檔）land 必須成功"
        (main / "docs").mkdir(exist_ok=True); (main / "docs" / "y.md").write_text("y", encoding="utf-8")
        g("add", "-A"); g("commit", "-q", "--no-verify", "-m", "doc-direct")  # 直接提交：不走 land、不寫留痕
        ydoc = g("rev-parse", "HEAD").stdout.strip()
        assert check_push([f"refs/heads/main {ydoc} refs/heads/main {remote0}"], main) == [], \
            "L10y 正向：已 land 的分發段之上直接提交純文件，pre-push 必須放行（舊實作在這裡誤擋）"
        wy2 = Path(tmp) / "wy2"
        g("worktree", "add", "-q", "-b", "y2", str(wy2))
        (wy2 / "skills" / "y2.md").write_text("y2", encoding="utf-8")
        bump(wy2)
        g("add", "-A", c=wy2); g("commit", "-q", "--no-verify", "-m", "y2", c=wy2)
        assert land(main, "y2", no_pin_reason="selfcheck")[0] == 0, "L10y：第二段（base 是那個文件提交）land 必須成功"
        ytip = g("rev-parse", "main").stdout.strip()
        assert check_push([f"refs/heads/main {ytip} refs/heads/main {remote0}"], main) == [], \
            "L10y 正向二：兩段 land 之間夾一個無留痕的純文件提交，發布鏈必須放行"
        # 反向：把中間那步換成**未 land 的分發**提交，必須照樣紅 —— 證明「跳過文件提交」不等於放整條鏈
        g("reset", "-q", "--hard", remote0)
        g("worktree", "add", "-q", "-b", "z1", str(Path(tmp) / "wz"))
        (Path(tmp) / "wz" / "skills" / "z1.md").write_text("z1", encoding="utf-8")
        bump(Path(tmp) / "wz")
        g("add", "-A", c=Path(tmp) / "wz"); g("commit", "-q", "--no-verify", "-m", "z1", c=Path(tmp) / "wz")
        assert land(main, "z1", no_pin_reason="selfcheck")[0] == 0, "L10y 反向 setup：第一段 land 必須成功"
        (main / "skills" / "sneaky.md").write_text("s", encoding="utf-8")  # 未 land 的分發提交，無留痕
        g("add", "-A"); g("commit", "-q", "--no-verify", "-m", "sneaky")
        stub = g("rev-parse", "HEAD").stdout.strip()
        assert check_push([f"refs/heads/main {stub} refs/heads/main {remote0}"], main), \
            "L10y 反向：無留痕的**分發**提交必須擋（跳過文件提交不得放整條鏈）"
        g("reset", "-q", "--hard", remote0)
        # L10l：只改 manifest（不在 skills/scripts… 底下）也算動了可分發檔；note 互指成環要 fail closed
        g("reset", "-q", "--hard", remote0)
        (main / "plugin.json").write_text(json.dumps({**json.loads((main / "plugin.json").read_text(encoding="utf-8")), "description": "手改"}), encoding="utf-8")
        g("add", "-A"); g("commit", "-q", "--no-verify", "-m", "manifest-only")
        mtip = g("rev-parse", "HEAD").stdout.strip()
        assert check_push([f"refs/heads/main {mtip} refs/heads/main {remote0}"], main), "L10l：只改 manifest 沒有留痕必須擋"
        git("notes", "--ref=sle-land", "add", "-f", "-m", f"loop; base={mtip}", mtip, cwd=main)
        assert check_push([f"refs/heads/main {mtip} refs/heads/main {remote0}"], main), "L10l2：留痕 base 指回自己（成環）必須 fail closed"
        # L10k：把 skills/ 的檔改名搬到 docs/：--name-only 只會列新路徑，--no-renames 才看得到舊路徑被刪
        g("reset", "-q", "--hard", remote0)
        (main / "skills" / "mv.md").write_text("m", encoding="utf-8"); g("add", "-A"); g("commit", "-q", "--no-verify", "-m", "addmv")
        mv0 = g("rev-parse", "HEAD").stdout.strip()
        (main / "docs").mkdir(exist_ok=True); g("mv", "skills/mv.md", "docs/mv.md"); g("commit", "-q", "--no-verify", "-m", "mv")
        assert check_push([f"refs/heads/main {g('rev-parse', 'HEAD').stdout.strip()} refs/heads/main {mv0}"], main), "L10k：改名搬出 skills/ 也算動了可分發檔"
        g("reset", "-q", "--hard", remote0)
        # L10i：CAS 成功後工作樹同步失敗（exit 4）時，留痕也必須已寫（否則 pre-push 擋、重跑 land 又說「無事可做」＝死路）
        g("worktree", "add", "-q", "-b", "sy", str(Path(tmp) / "ws"))
        (Path(tmp) / "ws" / "skills" / "sy.md").write_text("s", encoding="utf-8")
        g("add", "-A", c=Path(tmp) / "ws"); g("commit", "-q", "--no-verify", "-m", "sy", c=Path(tmp) / "ws")
        code, _ = land(main, "sy", no_pin_reason="selfcheck", _before_cas=lambda: (main / "skills" / "sy.md").write_text("髒", encoding="utf-8"))
        assert code == 4 and git("notes", "--ref=sle-land", "show", g("rev-parse", "main").stdout.strip(), cwd=main).returncode == 0, "L10i：同步失敗的 exit 4 也要有留痕"
        (main / "skills" / "sy.md").unlink(missing_ok=True); g("reset", "-q", "--hard", "HEAD")
        # L10m：候選 commit 的技能超標，land 要自己擋下來（不能只靠「記得先跑 verify」這種口頭約定）。
        #        缺檔與改名由 L10n／L10o 驗：整合閘門現在對 length_contract_problems 的全部問題 fail-closed（R4-C01）。
        main0 = g("rev-parse", "main").stdout.strip()
        g("checkout", "-q", "-b", "fat")
        (main / "skills" / "rigor").mkdir(parents=True, exist_ok=True)
        (main / "skills" / "rigor" / "SKILL.md").write_text(
            "# r\n## 核心\n" + "a" * 800 + "\n## 附錄\n" + "y" * 3000, encoding="utf-8", newline="\n")
        g("add", "-A"); g("commit", "-q", "--no-verify", "-m", "超長技能")
        g("checkout", "-q", "main")
        code, msg = land(main, "fat", no_pin_reason="selfcheck")
        assert code == 2 and "超過上限" in msg, f"L10m：超標技能的候選必須被 land 拒（得到 exit {code}：{msg}）"
        assert g("rev-parse", "main").stdout.strip() == main0, "L10m：被拒的 land 不得移動 target"
        g("branch", "-D", "fat")
        # R5-M03（2026-11-30 第 5 輪審查）：下面這六行原本把 skills/rigor 整個清掉。那是為「rigor 不是追蹤檔」
        #        的舊情境寫的；`_min_skill_files()` 之後 rigor/SKILL.md 是**合法基準檔**，清掉它等於讓 L10n 在
        #        「已經少一個技能」的髒基準上跑——缺 research-run 的候選就算被放過，訊息裡還是有 rigor 的「讀不到」，
        #        斷言照樣綠。改法：① 變異前驗工作樹乾淨、基準零契約問題；② 断言指名被動的那個技能，
        #        並要求其他契約技能的名字不得出現（獨立性）；③ 變異改用 plumbing 造提交，不碰工作樹與 index。
        # 不在這裡 read-tree：拿真實 index 當草稿會寫進零 stat，後面 land 的同步守門就報
        # 「not uptodate. Cannot merge.」（見 mut_commit 註解）。乾淨與否由下面的 status 直接驗。
        assert g("status", "--porcelain").stdout.strip() == "", \
            f"L10m 收尾：工作樹必須回到乾淨，實際 {g('status', '--porcelain').stdout[:220]!r}"
        import release_verify  # land 內部也是 lazily import 這一模組，變異判準才共用得到同一份
        base_probs = release_verify.length_contract_problems(main, rev="main")
        assert base_probs == [], f"L10m 收尾：基準 main 的契約技能必須零問題（否則後續紅案例分不清誰缺），實際 {base_probs}"
        BODIES = _min_skill_files()

        def mut_commit(case: str, ops: list[tuple[str, str, str, str | None]],
                       parent: str | None = None) -> str:
            """在 main（或給定的 parent）之上用 plumbing 造一個變異提交並回傳 SHA，全程不動工作樹與 index。

            ops 每條是 (op, 路徑, Git 模式, 內容)；op=="rm" 時內容忽略。
            Windows 的工作樹連 symlink 都未必建得出來，而 land 讀的是 commit（ls-tree／show），
            用 index＋commit-tree 才把「symlink 模式的技能檔」這種非法 tree 真的造出來。
            """
            parent = parent or g("rev-parse", "main").stdout.strip()
            # 變異用暫存 index（GIT_INDEX_FILE），絕不拿 repo 的真實 index 當草稿：`read-tree <tree>` 為新條目
            # 寫的 stat 是零，之後 land 的同步守門 `read-tree -m -u -n old new` 會報
            # 「Entry '...' not uptodate. Cannot merge.」（2026-11-30 實測紅在 L10r 就是這個），
            # 等於讓紅案例紅在錯的地方。與 _bump_commit 同一個做法。
            with tempfile.TemporaryDirectory() as itmp:
                env = {"GIT_INDEX_FILE": str(Path(itmp) / "index")}
                if git("read-tree", parent, cwd=main, env=env).returncode != 0:
                    raise SystemExit(f"[release] {case}：變異 read-tree 失敗")
                for op, relp, mode, body in ops:
                    if op == "rm":
                        git("update-index", "--force-remove", relp, cwd=main, env=env)
                    else:
                        blob = git("hash-object", "-w", "--stdin", cwd=main, input=body or "").stdout.strip()
                        git("update-index", "--add", "--cacheinfo", f"{mode},{blob},{relp}", cwd=main, env=env)
                tree = git("write-tree", cwd=main, env=env).stdout.strip()
            new = git("commit-tree", tree, "-p", parent, "-m", case, cwd=main).stdout.strip()
            assert tree and new, f"[release] {case}：變異提交造不出來（tree={tree!r} commit={new!r}）"
            return new

        # L10n／L10o（2026-11-30 審查 R4-C01）＋ L10p／L10q（第 5 輪 R5-M03／M04 點名的兩個缺口）：
        #        以前 land 用字串過濾放掉「讀不到該技能檔」，註解卻宣稱 tree_problems 會兜底——查證後它只查
        #        版號與 description。於是「刪掉契約技能」「改名」「大小寫改名」或「把它變 symlink」
        #        就能把缺失核心科研能力的版本整合進 main。四個案例各自獨立必須被拒，且 target 不得移動。
        RR = "skills/research-run/SKILL.md"
        RG = "skills/rigor/SKILL.md"
        for case, skill, need, ops in (
            ("L10n 缺檔", "research-run", "讀不到", [("rm", RR, "100644", None)]),
            ("L10o 改名", "rigor", "讀不到",
             [("rm", RG, "100644", None), ("add", "skills/rigor/SKILL.md.bak", "100644", BODIES[RG])]),
            ("L10p 大小寫改名", "research-run", "讀不到",
             [("rm", RR, "100644", None), ("add", "skills/research-run/sKILL.md", "100644", BODIES[RR])]),
            ("L10q symlink", "research-run", "不是普通檔",
             [("rm", RR, "100644", None), ("add", RR, "120000", "../elsewhere.md")]),
        ):
            m0 = g("rev-parse", "main").stdout.strip()
            c = mut_commit(case, ops)
            g("branch", "-f", "miss", c)
            code, msg = land(main, "miss", no_pin_reason="selfcheck")
            assert code == 2 and need in msg, f"{case}：契約技能被動成這樣必須被 land 拒（得到 exit {code}：{msg}）"
            assert skill in msg, f"{case}：紅的成因必須點名被動的 {skill}，否則可能由別的缺失代為撐住（{msg}）"
            others = [n for n in release_verify.LENGTH_CONTRACTS if n != skill]
            leaked = [n for n in others if f"技能 {n} {need}" in msg or f"技能 {n} 讀不到" in msg]
            assert not leaked, f"{case}：訊息裡出現別的技能 {leaked} 的缺失 → 這一案例不再獨立，紅可能來自別處（{msg}）"
            assert g("rev-parse", "main").stdout.strip() == m0, f"{case}：被拒的 land 不得移動 target"
            g("branch", "-f", "miss", m0)  # 不 read-tree 還原真實 index，理由見 mut_commit 註解
        g("branch", "-D", "miss")
        # L10s／L10t／L10u（2026-11-30 第 7 輪審查 R7-C01）：「什麼算動到可分發內容」只准有一份判準。
        #        以前 land 只比 DIST_RE、pre-push 比的是寬集合，於是「把腳本改名搬出 scripts/」或「只改 manifest」
        #        讓 land 判定「沒動分發檔」：既不要求審查釘，還蓋上 no-dist 留痕，未審內容就此一路放行到推送。
        #        三條紅案例各自都必須在**未提供 pin** 時被拒，而且不得留下 no-dist 留痕（留痕與事實不符就是假綠）。
        #        L10v 是正向對照：只改文件（含改名）必須照常放行，證明判準沒有寬到把不發的東西也擋下來。
        # 基準要先讓 main 真的擁有那支腳本：`old..work` 是「相對 target 的淨變更」，
        #        若加入與搬走都發生在候選那側，淨 diff 就只剩 docs/（老實結果，不是繞過）。真實事故形狀是
        #        「已發布的腳本被改名搬出去」，所以基準檔必須在 main 那一側。
        (main / "scripts").mkdir(exist_ok=True)
        (main / "scripts" / "tool.py").write_text("print(1)\n", encoding="utf-8")
        g("add", "--", "scripts/tool.py")
        g("commit", "-q", "--no-verify", "-m", "基準：一支已發布的分發腳本")
        base183 = g("rev-parse", "main").stdout.strip()
        mv1 = mut_commit("L10s 變異：把腳本改名搬到 docs/",
                         [("rm", "scripts/tool.py", "100644", None), ("add", "docs/tool.py", "100644", "print(1)\n")])
        mj = json.loads(g("show", "main:plugin.json").stdout)
        mjc = json.loads(g("show", f"main:{VERSIONED[0]}").stdout)
        mf1 = mut_commit("L10t 變異：只改根 manifest",
                         [("add", "plugin.json", "100644",
                           json.dumps({**mj, "description": mj.get("description", "") + "（未審）"},
                                      ensure_ascii=False))])
        # L10u 刻意挑 VERSIONED[0]（land 拿來比對版號的那一份）：判準若漏掉它，land 除了免掉審查釘，
        #        還會連「動到分發檔卻沒升版」的檢查一起跳過——no-dist 留痕就此與事實不符。
        mf2 = mut_commit("L10u 變異：只改版號來源 manifest",
                         [("add", VERSIONED[0], "100644",
                           json.dumps({**mjc, "description": mjc.get("description", "") + "（未審）"},
                                      ensure_ascii=False))])
        pv1 = mut_commit("L10v 對照：只在 docs/ 加檔並改名",
                         [("add", "docs/a.md", "100644", "a\n"), ("add", "docs/b.md", "100644", "a\n")])
        r7refs = []
        for case, ref, sha_c in (("L10s 腳本搬出分發目錄", "r7mv", mv1),
                                 ("L10t 只改根 manifest", "r7mf", mf1),
                                 ("L10u no-dist 留痕與事實不符", "r7nd", mf2)):
            g("branch", "-f", ref, sha_c)
            r7refs.append(ref)
            code, msg = land(main, ref)  # 故意不給 pin，也不給旁路理由
            assert code == 2 and "review-pin" in msg, (
                f"{case}：動到可分發內容卻沒給 pin，land 必須拒（得到 exit {code}：{msg}）")
            assert g("rev-parse", "main").stdout.strip() == base183, f"{case}：被拒的 land 不得移動 target"
            assert git("notes", "--ref=sle-land", "show", sha_c, cwd=main).returncode != 0, (
                f"{case}：被誤判為「沒動分發檔」的 commit 不得拿到 no-dist 留痕（那是與事實不符的放行憑證）")
        g("branch", "-D", *r7refs)
        g("branch", "-f", "r7doc", pv1)
        code, msg = land(main, "r7doc")  # 正向對照：同樣沒給 pin，純文件變更必須放行
        assert code == 0, f"L10v：只改 docs/ 不該要求審查釘（判準過窄會假綠、過寬會誤擋）：exit {code}：{msg}"
        assert git("notes", "--ref=sle-land", "show", pv1, cwd=main).stdout.startswith("no-dist"), (
            "L10v：真正沒動分發檔的 land 才應該蓋 no-dist 留痕")
        g("reset", "-q", "--hard", base183)
        g("branch", "-D", "r7doc")
        assert g("rev-parse", "main").stdout.strip() == base183, "L10v 收尾：target 必須回到基準"
        assert g("status", "--porcelain").stdout.strip() == "", \
            f"L10s–L10v 收尾：工作樹必須回到乾淨，實際 {g('status', '--porcelain').stdout[:220]!r}"
        # L10w／L10x（2026-11-30 第 7 輪審查 R7-M05）：pin 核驗的是 work，land 之後可能再自動補出一顆 new。
        #        那顆 new 必須只是「改版號與描述」的形式轉換，否則未審內容就搭著補版進 main。
        #        L10w 是正向對照（正常補版要放行，且留痕寫得出審查原本驗的是哪顆）；
        #        L10x 注入一顆越界的補版（順手改一支技能檔），整合必須被拒、target 不得移動。
        def _bad_bump(c: Path, w: str, bv: str) -> str:
            mj_w = json.loads(git("show", f"{w}:{VERSIONED[0]}", cwd=c).stdout)
            return mut_commit("越界補版", [("add", VERSIONED[0], "100644",
                                           json.dumps({**mj_w, "version": "9.9.1"}, ensure_ascii=False)),
                                          ("add", "skills/a.md", "100644", "搭補版進 main\n")], parent=w)
        for case, bump_impl, want_code, want_kw in (
                ("L10w 正常補版", _bump_commit, 0, ""),
                ("L10x 補版順手改技能檔", _bad_bump, 2, "補版越界"),
        ):
            cand = mut_commit(f"{case} 候選（沒升版）", [("add", "skills/bb.md", "100644", "x\n")])
            g("branch", "-f", "bumpc", cand)
            saved_bump = globals()["_bump_commit"]
            globals()["_bump_commit"] = bump_impl  # land 呼叫的是模組層函式，故障注入就在這裡
            try:
                code, msg = land(main, "bumpc", no_pin_reason="selfcheck")
            finally:
                globals()["_bump_commit"] = saved_bump
            assert code == want_code and want_kw in msg, \
                f"{case}：期望 exit {want_code} 且訊息含「{want_kw}」，得到 exit {code}：{msg}"
            tip = g("rev-parse", "main").stdout.strip()
            if want_code == 0:
                nt = git("notes", "--ref=sle-land", "show", tip, cwd=main).stdout
                assert f"reviewed={cand}" in nt, f"{case}：補版後的留痕要寫出審查原本驗的是哪顆（{nt}）"
                assert "自動補版為" in msg, f"{case}：回報要講出補版前後兩顆 SHA（{msg}）"
                g("reset", "-q", "--hard", base183)
            else:
                assert tip == base183, f"{case}：被拒的 land 不得移動 target（{tip[:7]}≠{base183[:7]}）"
        g("branch", "-D", "bumpc")
        assert g("status", "--porcelain").stdout.strip() == "", \
            f"L10w/L10x 收尾：工作樹必須回到乾淨，實際 {g('status', '--porcelain').stdout[:220]!r}"
        # L10r（第 5 輪補證 E3「契約表縮減」）：把上限調高，同一份超標技能就必須被放過。
        #        這條驗的是「land 讀的確實是 release_verify.LENGTH_CONTRACTS 這一份表」，不是另一個常數；
        #        上限：**不防**候選自己改表（改表等於改判準），那一環由審查 pin 覆蓋 release_verify.py 把關。
        fat_body = "# r\n## 核心\n" + "a" * 800 + "\n## 附錄\n" + "y" * 3000
        fc = mut_commit("超長技能（L10r）", [("add", RG, "100644", fat_body)])
        g("branch", "-f", "fat2", fc)
        assert land(main, "fat2", no_pin_reason="selfcheck")[0] == 2, "L10r：變異前超標技能必須先被拒（基準不成立）"
        saved = release_verify.LENGTH_CONTRACTS["rigor"]["full_max"]
        try:
            release_verify.LENGTH_CONTRACTS["rigor"]["full_max"] = saved + 10 ** 6
            rc10r, msg10r = land(main, "fat2", no_pin_reason="selfcheck")
            assert rc10r == 0, (
                "L10r：把契約表上限調高後 land 必須放過——不放就代表 land 沒讀這份表、判準有第二份"
                f"（exit {rc10r}：{msg10r}｜status={g('status', '--porcelain').stdout[:300]!r}）")
        finally:
            release_verify.LENGTH_CONTRACTS["rigor"]["full_max"] = saved
        g("branch", "-D", "fat2")
        # L10f：直接在 main 提交 dist 檔（工作樹＝tip）再推到「新遠端」：舊的 --root 寫法此時 diff 為空而放行
        (main / "skills" / "direct.md").write_text("d", encoding="utf-8")
        g("add", "-A"); g("commit", "-q", "--no-verify", "-m", "direct")
        assert check_push([f"refs/heads/main {g('rev-parse', 'HEAD').stdout.strip()} refs/heads/main {'0' * 40}"], main), "L10f：新遠端 main 推未 land 的 dist 歷史必須擋"
        # ── 第 8 輪外來審查席：T-R8-01（中文檔名）／T-R8-02（rename 只釘目的地）──────────────
        import review_pin
        # `mut_commit` 走 text=True 的 stdin，Windows 會把 \n 寫成 \r\n，pin 的 sha256 就永遠對不上；
        # 需要「工作樹內容＝提交 blob」的案例（帶 pin 的正向對照）一律用這支 bytes 版。
        def r8_commit(case: str, ops: list[tuple[str, str, str, str | None]], parent: str) -> str:
            with tempfile.TemporaryDirectory() as it:
                env = {"GIT_INDEX_FILE": str(Path(it) / "index")}
                if git("read-tree", parent, cwd=main, env=env).returncode != 0:
                    raise SystemExit(f"[release] {case}：read-tree 失敗")
                for op, relp, mode, body in ops:
                    if op == "rm":
                        git("update-index", "--force-remove", relp, cwd=main, env=env)
                    else:
                        oid = hash_blob(main, (body or "").encode("utf-8"))
                        if git("update-index", "--add", "--cacheinfo", f"{mode},{oid},{relp}",
                               cwd=main, env=env).returncode != 0:
                            raise SystemExit(f"[release] {case}：update-index 失敗：{relp}")
                tree = git("write-tree", cwd=main, env=env).stdout.strip()
            c = git("commit-tree", tree, "-p", parent, "-m", case, cwd=main).stdout.strip()
            assert tree and c, f"[release] {case}：提交造不出來（tree={tree!r} commit={c!r}）"
            return c

        def r8_clean(who: str) -> None:
            assert g("status", "--porcelain").stdout.strip() == "", \
                f"{who} 收尾：main 的工作樹必須回到乾淨，實際 {g('status', '--porcelain').stdout[:220]!r}"

        # 基準回到 base183（L10m–L10r 之後的 main 帶著一顆超標的 rigor 技能，那是 L10r 故意 land 進去的），
        # 否則下面任何一次「通過 pin 閘門」的 land 都會先紅在長度契約上，紅在錯的地方。
        g("reset", "-q", "--hard", base183)
        r8_clean("T-R8 基準")
        r8base = g("rev-parse", "main").stdout.strip()
        assert release_verify.length_contract_problems(main, rev=r8base) == [], \
            f"T-R8 基準的契約技能必須零問題，實際 {release_verify.length_contract_problems(main, rev=r8base)}"
        g("config", "core.quotePath", "true")  # 釘住預設值：這條驗的就是「沒關 quotePath」時會怎樣

        # T-R8-01：只改一支已追蹤的中文檔名腳本。舊寫法用 `git diff --name-only`（非 -z）讀變更集合，
        #        非 ASCII 路徑會被加上引號與八進位轉義，`^scripts/` 配不上 → 未審腳本被唸成「沒動可分發檔」，
        #        land 免掉審查釘還蓋上 no-dist 留痕。三關都要紅：要求 pin、target 不動、不得留 no-dist 痕；
        #        check_push 對「留痕宣稱沒動、實際動了」的矛盾 note 也不可接受。
        zh = "scripts/測試.py"
        zh_old, zh_new = "print('舊')\n", "print('未審')\n"
        r8base = r8_commit("T-R8-01 基準：一支已追蹤的中文名腳本", [("add", zh, "100644", zh_old)], r8base)
        g("reset", "-q", "--hard", r8base)
        c_zh = r8_commit("T-R8-01 反例：只改這一支中文名腳本", [("add", zh, "100644", zh_new)], r8base)
        # 反例本身要先成立：quotePath=true 下舊寫法拿到的是帶引號的八進位轉義字串，它配不上分發判準。
        naive = g("diff", "--name-only", r8base, c_zh).stdout.strip()
        assert naive.startswith('"') and "\\3" in naive and naive != f'"{zh}"', \
            f"T-R8-01 反例不成立：--name-only 沒把中文檔名轉義成八進位（得到 {naive!r}）；本機設定可能關掉了 quotePath"
        # 舊寫法把 git 吐出的整行（含引號）直接交給判準：開頭的引號讓 `^scripts/` 配不上 → 未審腳本被唸成沒變更。
        assert is_distributable("gemini-extension.json"), "退役 manifest 被刪的 diff 仍須判為可分發變更"
        assert not is_distributable(naive), f"T-R8-01 反例不成立：轉義字串 {naive!r} 竟然還被判成分發檔"
        assert is_distributable(naive.strip('"')), \
            f"T-R8-01 反例的紅必須來自引號而不是路徑本身（剝掉引號後仍應算分發檔）：{naive!r}"
        assert is_distributable(zh), "T-R8-01：正確讀取下這顆必須算可分發檔，否則這條沒有東西在保"
        ents, zerr = change_set(main, r8base, c_zh)
        assert zerr is None and [e["path"] for e in ents] == [zh], \
            f"T-R8-01：共同變更事實要原讀到中文名（err={zerr}／{ents}）"
        g("branch", "-f", "r8zh", c_zh)
        code, msg = land(main, "r8zh")
        assert code == 2 and "review-pin" in msg, \
            f"T-R8-01：改中文名腳本必須被認定動了可分發檔並要求審查釘（得到 exit {code}：{msg}）"
        assert g("rev-parse", "main").stdout.strip() == r8base, "T-R8-01：被拒的 land 不得移動 target"
        assert git("notes", "--ref=sle-land", "show", c_zh, cwd=main).returncode != 0, \
            "T-R8-01：這顆 commit 不得拿到 no-dist 留痕（與事實不符的留痕會被 pre-push 當放行憑證）"
        line_zh = f"refs/heads/main {c_zh} refs/heads/main {r8base}"
        git("notes", "--ref=sle-land", "add", "-f", "-m", f"no-dist; base={r8base}", c_zh, cwd=main)
        assert check_push([line_zh], main), \
            "T-R8-01：留痕宣稱「沒動可分發檔」、實際動了中文名腳本，check_push 必須拒這種矛盾留痕"
        # 正向對照：同一顆 commit，留痕改成與事實相符（非 no-dist、base 正確）就必須照常放行
        git("notes", "--ref=sle-land", "add", "-f", "-m", f"pin={'0' * 16}; base={r8base}", c_zh, cwd=main)
        assert check_push([line_zh], main) == [], "T-R8-01 正向對照：與事實相符的留痕必須放行（守門不得寬到一律拒）"
        git("notes", "--ref=sle-land", "remove", c_zh, cwd=main)
        # 正向對照：帶真實 pin 的中文名腳本變更必須整合成功，留痕是 pin= 而不是 no-dist
        (main / "scripts" / "測試.py").write_text(zh_new, encoding="utf-8", newline="\n")
        pfzh = Path(tmp) / "pin-zh.json"
        pfzh.write_text(json.dumps(review_pin.pin(main, scope=["scripts"])), encoding="utf-8")
        (main / "scripts" / "測試.py").write_text(zh_old, encoding="utf-8", newline="\n")
        r8_clean("T-R8-01 拍 pin")
        code, msg = land(main, "r8zh", pin=str(pfzh))
        assert code == 0, f"T-R8-01 正向對照：帶正確 pin 的中文名變更必須整合成功（得到 exit {code}：{msg}）"
        nzh = git("notes", "--ref=sle-land", "show", g("rev-parse", "main").stdout.strip(), cwd=main).stdout
        assert nzh.startswith("pin=") and f"reviewed={c_zh}" in nzh, \
            f"T-R8-01 正向對照：留痕要寫 pin= 與自動補版的 reviewed=（{nzh}）"
        g("reset", "-q", "--hard", r8base)
        g("branch", "-D", "r8zh")
        r8_clean("T-R8-01")

        # T-R8-02：把一支已發布的腳本原樣搬到 docs/（git 判為 rename）。pin 只釘目的地、舊路徑落進
        #        excluded——這種 pin 過去能一路過關，被刪掉的 scripts/ 舊路徑從頭到尾沒受審。
        #        反例要證明兩件事：git 確實判它是 rename，且只看新路徑的舊讀取根本看不到舊路徑被刪。
        pub = "scripts/pub.py"
        pub_body = "print('已發布')\n"
        r8base = r8_commit("T-R8-02 基準：一支已發布的腳本", [("add", pub, "100644", pub_body)], r8base)
        g("reset", "-q", "--hard", r8base)
        c_mv = r8_commit("T-R8-02 反例：原樣搬到 docs/",
                         [("rm", pub, "100644", None), ("add", "docs/pub.py", "100644", pub_body)], r8base)
        ns = g("diff", "--name-status", "-M", r8base, c_mv).stdout
        assert ns.startswith("R1") and "docs/pub.py" in ns, f"T-R8-02 反例不成立：git 沒把它判成 rename（{ns!r}）"
        only_new = g("diff", "--name-only", "-M", r8base, c_mv).stdout.split()
        assert only_new == ["docs/pub.py"], \
            f"T-R8-02 反例不成立：只看新路徑的舊寫法竟然也看得到被刪的 {pub}（{only_new}）"
        ents, merr = change_set(main, r8base, c_mv)
        assert merr is None and sorted(e["path"] for e in ents) == sorted([pub, "docs/pub.py"]), \
            f"T-R8-02：--no-renames 的變更事實必須同時給出兩側（err={merr}／{ents}）"
        # 在工作樹還髒的時候拍兩份 pin：只審 docs/（紅）與兩側都審（正向對照）
        (main / pub).unlink()
        (main / "docs").mkdir(exist_ok=True)
        (main / "docs" / "pub.py").write_text(pub_body, encoding="utf-8", newline="\n")
        pf_half, pf_both = Path(tmp) / "pin-half.json", Path(tmp) / "pin-both.json"
        pf_half.write_text(json.dumps(review_pin.pin(main, scope=["docs"])), encoding="utf-8")
        pf_both.write_text(json.dumps(review_pin.pin(main)), encoding="utf-8")
        half = json.loads(pf_half.read_text(encoding="utf-8"))
        assert list(half["files"]) == ["docs/pub.py"] and half["excluded"] == [pub], \
            f"T-R8-02 情境沒做出來：pin 要只釘 rename 目的地、舊路徑落進 excluded（{list(half['files'])}／{half['excluded']}）"
        both = json.loads(pf_both.read_text(encoding="utf-8"))
        assert sorted(both["files"]) == sorted([pub, "docs/pub.py"]) and not both["excluded"], \
            f"T-R8-02 正向對照的 pin 沒蓋到 rename 兩側：{sorted(both['files'])}／{both['excluded']}"
        (main / pub).write_text(pub_body, encoding="utf-8", newline="\n")
        (main / "docs" / "pub.py").unlink()
        r8_clean("T-R8-02 拍 pin")
        res = review_pin.verify(pf_half, main, rev=c_mv, since=r8base)
        txt = "；".join(res["problems"])
        assert not res["ok"] and res["needs_incremental_review"] and pub in txt, \
            f"T-R8-02：只釘目的地的 pin 必須被拒，且成因要點名未審的 {pub}：{res}"
        assert "被推到審查範圍外" in txt, \
            f"T-R8-02：必須由「excluded 與待整合集合相交」這道抓出，不能靠別的紅撐住：{res}"
        g("branch", "-f", "r8mv", c_mv)
        code, msg = land(main, "r8mv", pin=str(pf_half))
        assert code == 2 and "審查證據" in msg and pub in msg, \
            f"T-R8-02：land 帶這種 pin 必須拒並點名舊路徑（得到 exit {code}：{msg}）"
        assert g("rev-parse", "main").stdout.strip() == r8base, "T-R8-02：被拒的 land 不得移動 target"
        # 正向對照：完整審過 rename 兩側的 pin 必須通過 verify，而且讓 land 真的整合成功
        assert review_pin.verify(pf_both, main, rev=c_mv, since=r8base)["ok"], \
            f"T-R8-02 正向對照：兩側都審過的 pin 必須通過：{review_pin.verify(pf_both, main, rev=c_mv, since=r8base)}"
        code, msg = land(main, "r8mv", pin=str(pf_both))
        assert code == 0, f"T-R8-02 正向對照：兩側都審過的 pin 必須讓 land 放行（得到 exit {code}：{msg}）"
        g("reset", "-q", "--hard", r8base)
        g("branch", "-D", "r8mv")
        r8_clean("T-R8-02")

        # T-R8-04：自動補版那顆 commit 必須只是「改版號與描述」的形式轉換。五種越界逐項注入，
        #        每種都只違反自己那一條（其餘照 `_bump_commit` 的正式寫法做），否則紅會由別的成因撐住。
        def inject_bump(case: str, w: str, bv: str, *, parent: str | None = None,
                        mode_of: dict[str, str] | None = None, patch: dict[str, dict] | None = None,
                        dup: str | None = None) -> str:
            major, minor, patch_v = vtuple(bv)
            nv = f"{major}.{minor}.{patch_v + 1}"
            with tempfile.TemporaryDirectory() as it:
                env = {"GIT_INDEX_FILE": str(Path(it) / "index")}
                if git("read-tree", w, cwd=main, env=env).returncode != 0:
                    raise SystemExit(f"[release] {case}：注入補版 read-tree 失敗")
                infos = []  # 四顆一次 `update-index -z --index-info`（同 _bump_commit）
                for rel in VERSIONED + (MARKETPLACE,):
                    raw, rerr = git_blob(main, f"{w}:{rel}")
                    if rerr or raw is None:
                        raise SystemExit(f"[release] {case}：注入補版讀不到 {w[:7]}:{rel}（{rerr or '缺檔'}）")
                    data = json.loads(raw.decode("utf-8"))
                    if rel in VERSIONED:
                        data["version"] = nv
                    data["description"] = describe(nv)
                    for pl in data.get("plugins", []) if rel == MARKETPLACE else []:
                        pl["description"] = describe(nv)
                    if patch and rel in patch:
                        data.update(patch[rel])
                    body = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
                    if dup == rel:  # 同鍵出現兩次：json.loads 讓後面蓋掉前面，dict 比對就看不出差異
                        i, j = body.index('"'), body.index(",", body.index('"'))
                        body = f'{body[:j + 1]} {body[i:j + 1]}{body[j + 1:]}'
                    mode = (mode_of or {}).get(rel)
                    if mode is None:
                        mode, merr = tree_mode(main, w, rel)
                        if merr or mode is None:
                            raise SystemExit(f"[release] {case}：查不到 {rel} 的模式（{merr or '缺檔'}）")
                    oid = hash_blob(main, body.encode("utf-8"))
                    infos.append(f"{mode} {oid}\t{rel}\0")
                if git("update-index", "-z", "--index-info", cwd=main, env=env, input="".join(infos)).returncode != 0:
                    raise SystemExit(f"[release] {case}：注入補版 update-index 失敗")
                tree = git("write-tree", cwd=main, env=env).stdout.strip()
            c = git("commit-tree", tree, "-p", parent or w, "-m", case, cwd=main).stdout.strip()
            assert tree and c, f"[release] {case}：注入補版造不出來（tree={tree!r} commit={c!r}）"
            # 注入本身要驗成：缺陷沒做進去的紅案例，等於這條回歸從頭到尾沒測任何东西
            if dup:
                raw, e1 = git_blob(main, f"{c}:{dup}")
                assert raw and raw.count(b'"name": "sle",') == 2, f"[release] {case}：重複鍵沒注進去（{raw!r}）"
            for rel, want in (mode_of or {}).items():
                got, e2 = tree_mode(main, c, rel)
                assert not e2 and got == want, f"[release] {case}：{rel} 的 mode 沒注入成 {want}（得到 {got}／{e2}）"
            for rel, kv in (patch or {}).items():
                raw, e3 = git_blob(main, f"{c}:{rel}")
                assert not e3 and raw is not None, f"[release] {case}：讀不到注入後的 {rel}（{e3}）"
                got = json.loads(raw.decode("utf-8"))
                for k, want in kv.items():
                    assert got.get(k) == want and type(got.get(k)) is type(want), \
                        f"[release] {case}：{rel} 的 {k} 沒注入成 {want!r}（得到 {got.get(k)!r}）"
            if parent:
                par = git("rev-parse", "--verify", "-q", f"{c}^", cwd=main).stdout.strip()
                assert par == parent, f"[release] {case}：父提交沒注入成 {parent[:7]}（得到 {par[:7]}）"
            return c

        m804 = json.loads(git_blob(main, f"{r8base}:{VERSIONED[0]}")[0].decode("utf-8"))

        def r8_bump_case(case: str, kw: str, *, work_patch: dict | None = None,
                         inj: dict | None = None, bad_parent: bool = False,
                         ok_control: bool = False) -> None:
            cand = r8_commit(f"T-R8-04 候選：{case}",
                             [("add", "skills/t804.md", "100644", f"{case}\n"),
                              ("add", VERSIONED[0], "100644", json.dumps({**m804, **(work_patch or {})},
                                                                         ensure_ascii=False))], r8base)
            g("branch", "-f", "r8bump", cand)
            kw_inj = dict(inj or {})
            if bad_parent:
                kw_inj["parent"] = r8base
            saved = globals()["_bump_commit"]
            globals()["_bump_commit"] = lambda c, w, bv: inject_bump(f"T-R8-04 {case}", w, bv, **kw_inj)
            try:
                code, msg = land(main, "r8bump", no_pin_reason="selfcheck")
            finally:
                globals()["_bump_commit"] = saved
            assert code == 2 and "自動補版越界" in msg and kw in msg, \
                f"T-R8-04 {case}：期望 exit 2 且訊息含「自動補版越界」與「{kw}」，得到 exit {code}：{msg}"
            assert g("rev-parse", "main").stdout.strip() == r8base, f"T-R8-04 {case}：被拒的 land 不得移動 target"
            if ok_control:  # 正向對照：同一顆候補把注入拿掉（走正式 `_bump_commit`）必須通過，
                #             證明紅的是注入那一個缺陷，不是 work_patch 或補版本身被守門判死。
                code, msg = land(main, "r8bump", no_pin_reason="selfcheck")
                assert code == 0, f"T-R8-04 {case} 正向對照：不加注入時補版必須放行（得到 exit {code}：{msg}）"
                g("reset", "-q", "--hard", r8base)
            g("branch", "-f", "r8bump", r8base)

        def _dup_ok(text: str) -> bool:
            try:
                strict_json(text, "T-R8-04 前提")
                return True
            except ValueError:
                return False

        # 先證明「為什麼需要 same_json／strict_json」本身：Python 的 dict 相等會把 True 當成 1，
        # json.loads 讓後面的同名鍵蓋掉前面的——這兩種舊比對都會把下面的缺陷唸成「沒改」。
        assert {"beta": True} == {"beta": 1} and not same_json({"beta": True}, {"beta": 1}), \
            "T-R8-04 前提：布林轉整數必須只有 same_json 抓得到（一般 dict 比較會放過）"
        assert json.loads('{"name": "sle", "name": "sle", "version": "1"}') == {"name": "sle", "version": "1"} \
            and not _dup_ok('{"name": "sle", "name": "sle"}'), \
            "T-R8-04 前提：重複鍵必須只有 strict_json 抓得到（json.loads 會自己蓋掉）"
        for constant in ("NaN", "Infinity", "-Infinity"):
            assert not _dup_ok('{"value": ' + constant + '}'), f"T-R8-04：strict_json 必須拒絕非標準 JSON 常數 {constant}"
        r8_bump_case("manifest 的 mode 被改", "不准動檔案模式", inj={"mode_of": {VERSIONED[0]: "100755"}})
        r8_bump_case("布林被寫成整數", "動到 version／description 以外的欄位",
                     work_patch={"beta": True}, inj={"patch": {VERSIONED[0]: {"beta": 1}}}, ok_control=True)
        r8_bump_case("manifest 有重複鍵", "重複鍵", inj={"dup": VERSIONED[0]})
        r8_bump_case("非 marketplace 檔的巢狀 description 被改", "動到 version／description 以外的欄位",
                     work_patch={"meta": {"description": "審過的"}},
                     inj={"patch": {VERSIONED[0]: {"meta": {"description": "未審的"}}}}, ok_control=True)
        r8_bump_case("補版掛在別的父提交上", "父提交不是整合來源", bad_parent=True)
        # 正向對照：正常補版在**真實 pin** 下必須通過，而且留痕寫得出審查原本驗的是哪顆（補版是第二顆 commit）。
        #        （L10w 那條用旁路理由走同一支補版，這條補上「帶 pin」的那一半。）
        (main / "skills" / "t804ok.md").write_text("審過的\n", encoding="utf-8", newline="\n")
        pfok = Path(tmp) / "pin-804.json"
        pfok.write_text(json.dumps(review_pin.pin(main, scope=["skills"])), encoding="utf-8")
        (main / "skills" / "t804ok.md").unlink()
        r8_clean("T-R8-04 拍 pin")
        cand_ok = r8_commit("T-R8-04 正向候選", [("add", "skills/t804ok.md", "100644", "審過的\n")], r8base)
        g("branch", "-f", "r8bump", cand_ok)
        code, msg = land(main, "r8bump", pin=str(pfok))
        assert code == 0 and "自動補版為" in msg, \
            f"T-R8-04 正向對照：正常補版在真實 pin 下必須通過並回報補版前後兩顆（得到 exit {code}：{msg}）"
        nt804 = git("notes", "--ref=sle-land", "show", g("rev-parse", "main").stdout.strip(), cwd=main).stdout
        assert nt804.startswith("pin=") and f"reviewed={cand_ok}" in nt804, \
            f"T-R8-04 正向對照：留痕要含真實 pin 摘要與 reviewed= SHA（{nt804}）"
        g("reset", "-q", "--hard", r8base)
        g("branch", "-D", "r8bump")
        r8_clean("T-R8-04")

    with tempfile.TemporaryDirectory() as tmp:
        repo = _mkrepo(tmp)
        def run(*args):
            return git(*args, cwd=repo).stdout.strip()

        def commit(text):
            (repo / "skills/example.md").write_text(text, encoding="utf-8")
            run("add", "-A")
            run("commit", "-qm", text)
            return run("rev-parse", "HEAD")

        base = run("rev-parse", "HEAD")
        run("branch", "integration")
        bump(repo)
        (repo / "skills/example.md").write_text("受審", encoding="utf-8")
        pf = Path(tmp) / "review.json"
        pf.write_text(json.dumps(review_pin.pin(repo)), encoding="utf-8")
        reviewed = commit("受審")
        fixed = commit("修正")
        opts = dict(target="integration", pin=str(pf))
        advanced = run("commit-tree", base + "^{tree}", "-p", base, "-m", "目標前進")
        run("branch", "advanced", advanced)
        assert land(repo, fixed, "advanced", str(pf), repair_of=reviewed)[0] == 3
        assert run("rev-parse", "advanced") == advanced
        assert land(repo, fixed, **opts)[0] == 2
        assert land(repo, "HEAD", repair_of=reviewed, **opts)[0] == 2
        assert land(repo, fixed, "integration", repair_of=reviewed, no_pin_reason="測試")[0] == 2
        assert land(repo, commit("夾帶"), repair_of=reviewed, **opts)[0] == 2
        run("switch", "--detach", reviewed)
        (repo / "extra.md").write_text("額外", encoding="utf-8")
        mixed = commit("混入其他檔")
        assert land(repo, mixed, repair_of=reviewed, **opts)[0] == 2
        # 插入草稿再還原，兩份樹和原釘都相同，仍不得把草稿帶進歷史。
        def replay(tree, parent):
            return run("commit-tree", tree + "^{tree}", "-p", parent, "-m", "重放")

        draft = replay(mixed, base)
        restored = replay(reviewed, draft)
        assert review_pin.verify(pf, repo, rev=restored)["ok"]
        assert land(repo, replay(fixed, restored), repair_of=restored, **opts)[0] == 2
        run("switch", "--detach", reviewed)
        run("update-index", "--chmod=+x", "skills/example.md")
        run("commit", "-qm", "只改模式")
        assert land(repo, run("rev-parse", "HEAD"), repair_of=reviewed, **opts)[0] == 2
        assert run("rev-parse", "integration") == base
        code, msg = land(repo, fixed, repair_of=reviewed, **opts)
        assert code == 0 and run("rev-parse", "integration") == fixed, msg
        note = run("notes", "--ref=sle-land", "show", fixed)
        assert note.startswith("pin=") and f"repair-of={reviewed}" in note and f"source={fixed}" in note


def fault_self_check() -> None:
    """T-R8-05（第 8 輪外來審查席）：給 pre-commit 判定、推送守門、L1 比對、L3 判定各自注入
    「git 回 exit 128、stdout 為空」。共同要求：不得把錯誤讀成空集合、沒變更或不需要核驗——
    要出現明確成因並 fail closed。pin 讀取那半在 `review_pin.self_check`（共用同一支 `git_down`）。
    """
    import contextlib
    import io
    import tarfile
    import release_verify
    with tempfile.TemporaryDirectory() as tmp:
        repo = _mkrepo(tmp)
        g = lambda *a, c=repo: git(*a, cwd=c)  # noqa: E731
        head = g("rev-parse", "HEAD").stdout.strip()

        def cplumb(case: str, parent: str, rel: str, body: str) -> str:
            """plumbing 造一顆只動 rel 的提交（不碰工作樹與 index，也不用 --no-verify）。"""
            with tempfile.TemporaryDirectory() as it:
                env = {"GIT_INDEX_FILE": str(Path(it) / "index")}
                if git("read-tree", parent, cwd=repo, env=env).returncode != 0:
                    raise SystemExit(f"[release] {case}：read-tree 失敗")
                oid = hash_blob(repo, body.encode("utf-8"))
                if git("update-index", "--add", "--cacheinfo", f"100644,{oid},{rel}",
                       cwd=repo, env=env).returncode != 0:
                    raise SystemExit(f"[release] {case}：update-index 失敗：{rel}")
                tree = git("write-tree", cwd=repo, env=env).stdout.strip()
            c = git("commit-tree", tree, "-p", parent, "-m", case, cwd=repo).stdout.strip()
            assert tree and c, f"[release] {case}：提交造不出來"
            return c

        # ① pre-commit 判定（`release.py check --staged` 走的同一支 problems()）：
        #    讀不到狀態時過去會唸成「沒動可分發檔 → 版號不用動」，那是這條最老的假綠。
        assert problems(repo, staged=True) == [], "T-R8-05 基準：乾淨 repo 不該讓 pre-commit 報錯"
        assert problems(repo) == [], "T-R8-05 基準：乾淨 repo 的工作樹判定不該報錯"
        def precommit_said(staged: bool) -> str:
            """git 查不了時 pre-commit 到底說了什麼；用例外逃出也算一種明確成因（照樣擋住提交）。"""
            try:
                return "；".join(problems(repo, staged=staged))
            except SystemExit as e:
                return f"[SystemExit] {e}"

        for staged in (True, False):
            with git_down():
                said = precommit_said(staged)
            assert "注入：git 讀不了" in said and ("查不了" in said or "讀不到" in said), (
                f"T-R8-05 pre-commit 判定（staged={staged}）：git 查不了要給明確成因並擋下，"
                f"不得唸成「沒動可分發檔、版號不用動」（實際出口：{said[:200]!r}）")
            assert "未高於 HEAD" not in said and "不一致" not in said, \
                f"T-R8-05 pre-commit 判定（staged={staged}）：出口的紅必須來自讀取失敗，不是別的判定湊巧：{said[:200]!r}"
        # ② 推送守門：範圍讀不了不得當成「這段沒動分發檔」而放行
        c_dist = cplumb("T-R8-05 dist 候選", head, "skills/z.md", "z\n")
        c_docs = cplumb("T-R8-05 docs 候選", c_dist, "docs/x.md", "x\n")
        c_hook = cplumb("T-R8-05 hooks 候選", c_docs, "hooks/x.json", "{}\n")
        line = f"refs/heads/main {c_dist} refs/heads/main {head}"
        assert check_push([line], repo), "T-R8-05 基準：沒留痕的 dist 提交推 main 必須先擋（否則下面的紅沒有對照）"
        with git_down():
            errs = check_push([line], repo)
        assert errs and "無法比對推送範圍" in " ".join(errs), \
            f"T-R8-05 推送守門：比不出範圍要 fail closed，不得當成沒變更放行：{errs}"
        with git_down():
            paths, perr = changed_distributable_paths(repo, head, c_dist)
        assert perr and paths == [], f"T-R8-05 變更事實：讀取失敗要回錯誤而不是空清單（{paths}／{perr}）"
        # ③ L1 逐檔比對：來源清單讀不了不得讀成「來源裡沒這些檔」
        ar = subprocess.run(["git", "archive", "--format=tar", head], cwd=repo, capture_output=True)
        assert ar.returncode == 0, f"T-R8-05：git archive 失敗（{ar.stderr.decode(errors='replace')[:120]}）"
        inst = Path(tmp) / "install"
        inst.mkdir()
        tarfile.open(fileobj=io.BytesIO(ar.stdout)).extractall(inst)
        ver = read_json(VERSIONED[0], repo, head)["version"]
        ok1 = release_verify.l1("claude", inst, repo, ver, rev=head)
        assert ok1["status"] == "ok", f"T-R8-05 L1 基準：安裝副本與來源逐檔相同時必須 ok（否則紅沒有正向對照）：{ok1}"
        with git_down():
            # 注入必須在「release_verify 實際讀的那份 release 副本」上也生效，否則 L1 會綠得毫無意義
            assert getattr(release_verify.R, "git", None).__name__ == "down", \
                "T-R8-05 L1：注入沒套到 release_verify 用的 release 副本（這關的綠是假的）"
            bad1 = release_verify.l1("claude", inst, repo, ver, rev=head)
        assert bad1["status"] == "fail" and "讀不出來源清單" in bad1.get("detail", ""), \
            f"T-R8-05 L1 比對：來源讀不了要 fail 並講出成因：{bad1}"
        assert not bad1.get("files"), f"T-R8-05 L1 比對：讀不了還算出檔數，代表它把錯誤當成比對過：{bad1}"
        # ④ L3 判定：範圍讀不了不得讀成「不需要實呼，L1+L2 足夠」
        copies = _module_copies()  # release_verify.main 用 R.ROOT 當工作目錄，兩份副本都要指到這顆暫存 repo
        saved_root = [(m, m.ROOT) for m in copies]
        for m in copies:
            m.ROOT = repo
        # 直接驗「release_verify 那一份副本」也被指過來：它才是 l3／l1 實際讀的 ROOT，沒指到就是在跑真 repo。
        assert release_verify.R.ROOT == repo, \
            f"T-R8-05 L3：release_verify 讀的 ROOT 仍是 {release_verify.R.ROOT}，這三條綠了也不算測過"
        try:
            def run_l3(*argv: str) -> tuple[int, str]:
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    rc = release_verify.main(list(argv))
                return rc, out.getvalue() + err.getvalue()

            g("update-ref", "refs/heads/main", c_docs)
            rc, txt = run_l3("l3")
            assert (rc == 2 and "必須以 --from" in txt), f"T-R8-05 L3 缺 --from 必須拒絕：{rc}／{txt}"
            for option in ("--cached", "--stat", "--quiet"):
                rc, txt = run_l3("l3", "--from", option)
                assert (rc == 2 and "不接受 Git 選項" in txt), f"T-R8-05 L3 不可把 {option} 當基準：{rc}／{txt}"
            rc, txt = run_l3("l3", "--from", "missing-commit-reference")
            assert (rc == 1 and "無法判定" in txt and "需要實呼" in txt), f"T-R8-05 L3 不存在的基準必須 fail closed：{rc}／{txt}"
            orphan_tree = g("rev-parse", "HEAD^{tree}").stdout.strip()
            orphan = git("commit-tree", orphan_tree, "-m", "unrelated L3 base", cwd=repo).stdout.strip()
            rc, txt = run_l3("l3", "--from", orphan)
            assert (rc == 1 and "不是 HEAD 的祖先" in txt and "需要實呼" in txt), f"T-R8-05 L3 非祖先基準必須拒絕：{rc}／{txt}"
            rc, txt = run_l3("l3", "--from", c_dist)
            assert rc == 0 and "不需要，L1+L2 足夠" in txt, f"T-R8-05 L3 正向對照（只動 docs/）：{rc}／{txt}"
            g("update-ref", "refs/heads/main", c_hook)
            rc, txt = run_l3("l3", "--from", c_docs)
            assert rc == 0 and "L3 實呼：需要" in txt and "hooks/x.json" in txt, \
                f"T-R8-05 L3 正向對照（動到 hooks/）：要點名需要實呼的檔案：{rc}／{txt}"
            c_market = cplumb("T-R8-05 marketplace 候選", c_hook, CODEX_MARKETPLACE, "{}\n")
            c_market_docs = cplumb("T-R8-05 marketplace 後續文件提交", c_market, "docs/y.md", "y\n")
            g("update-ref", "refs/heads/main", c_market_docs)
            rc, txt = run_l3("l3", "--from", c_hook)
            assert (rc == 0 and "L3 實呼：需要" in txt and CODEX_MARKETPLACE in txt), f"T-R8-05 L3 多提交範圍不可漏掉較早 marketplace 變更：{rc}／{txt}"
            with git_down():
                assert getattr(release_verify.R, "git", None).__name__ == "down", \
                    "T-R8-05 L3：注入沒套到 release_verify 用的 release 副本（這關的綠是假的）"
                rc, txt = run_l3("l3", "--from", c_docs)
            assert rc == 1 and "無法判定" in txt and "需要實呼" in txt, \
                f"T-R8-05 L3 判定：讀不了要 fail closed 按「需要實呼」處理，不得回「不需要」：{rc}／{txt}"
            assert all(m.ROOT == repo for m in copies), \
                "T-R8-05 L3：ROOT 沒指到暫存 repo 的話，這三條其實在跑真 repo，綠了也不算測過"
        finally:
            for m, v in saved_root:
                m.ROOT = v
    print("[release] 讀取失敗注入 OK（T-R8-05：pre-commit／推送／L1／L3）")


# ---------- 全套自檢：`release.py checks` 與發布前全跑 ----------
# 清單只有 RELEASE.md「可跑的 self-check」一份。日常跑法在期限（check_reuse.HOURS）內可沿用先前通過的結果；發布前一律重跑。

CHECK_HEADING = "## 可跑的 self-check"
CHECK_TIMEOUT = 15 * 60  # 每支自檢的時限（秒）
# 列在這裡＝輸入都在本庫、純離線，通過可沿用；值是它讀的路徑（fnmatch，`*` 跨資料夾）。
# 值 None＝鍵看整個庫加 HEAD 的 tree（要跑 git，或子行程對不了帳的）。
# 沒列的（新加的支預設如此）每次實跑：會讀使用者設定、已安裝的宿主、網路、庫外檔案，或沒核實過的。
# 執行時的 audit hook 只用來找漏宣告，不能證明清單完整：exists()／stat、被忽略的檔、
# 子行程換掉 PYTHONPATH 之後讀的東西都看不到。靠期限與發布前全跑補。
CHECK_INPUTS: dict[str, tuple[str, ...] | None] = {
    "scripts/check_reuse.py": ("scripts/*",),
    "scripts/sle_policy.py": ("scripts/*",),
    "scripts/sle_init.py": ("scripts/*", ".claude-plugin/*"),
    "scripts/lit_openalex.py": ("scripts/lit_openalex.py",),
    "scripts/prepend_log.py": ("scripts/*",),
    "scripts/sle_doctor.py": ("scripts/*", "docs/dependencies.json"),
    "scripts/design_history.py": ("scripts/design_history.py",),
    "scripts/design_reads.py": ("scripts/design_reads.py",),
    "scripts/review_pin.py": ("scripts/*",),
    "scripts/release.py": ("scripts/*", ".gitignore", ".claude-plugin/*"),
    "scripts/gen_codex_agents.py": ("scripts/*", "agents/*"),
    "scripts/kb_index.py": ("scripts/*",),
    "hooks/test_pre_tool_use_notes_guard.py": ("hooks/*", "scripts/*"),
    "hooks/test_kb_hooks.py": ("hooks/*", "scripts/*", ".claude-plugin/*", ".codex-plugin/*", ".mcp.json"),
    "companions/tests/check-goal-format.py": ("companions/*", "skills/research-goal/*"),
    "companions/tests/check-build.py": None,
    "scripts/seats.py": None,
    "scripts/release_verify.py": None,
    "scripts/stage_gemini_extension.py": None,
    "hooks/test_post_tool_use_index.py": None,
}
_AUDIT_HOOK = """import atexit, os, sys
_root, _log = os.environ.get("SLE_AUDIT_ROOT"), os.environ.get("SLE_AUDIT_LOG")
if _root and _log:
    _root = os.path.normcase(os.path.realpath(_root))
    _fd = os.open(_log, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
    def _rel(p):
        try:
            a = os.path.realpath(os.fsdecode(p))
        except (TypeError, ValueError, OSError):
            return None
        n = os.path.normcase(a)
        if n == _root:
            return "."
        return a[len(_root) + 1:].replace(os.sep, "/") if n.startswith(_root + os.sep) else None
    def _w(kind, what):
        if what and "__pycache__" not in what:
            os.write(_fd, (kind + " " + what.replace("\\n", " ") + "\\n").encode("utf-8", "replace"))
    def _hook(ev, args):
        if ev == "open" and isinstance(args[0], (str, bytes)):
            _w("R", _rel(args[0]))
        elif ev in ("os.listdir", "os.scandir") and args and isinstance(args[0], (str, bytes, os.PathLike)):
            _w("D", _rel(args[0]))
        elif ev == "subprocess.Popen":
            argv, cwd, env = args[1], args[2], args[3]
            line = argv if isinstance(argv, str) else " ".join(map(str, argv))
            words = line.replace('"', "").split()
            exe = os.path.basename(str(args[0] or (words[0] if words else ""))).lower()
            first = os.path.basename(words[0]).lower() if words else ""
            if exe.startswith("git") or first.startswith("git"):
                where = words[words.index("-C") + 1] if "-C" in words[:-1] else (cwd or os.getcwd())
                # 在別處開新庫（目標是庫外的絕對路徑）不讀本庫
                elsewhere = "init" in words and os.path.isabs(words[-1]) and _rel(words[-1]) is None
                if not elsewhere and _rel(where) is not None or any(w.startswith("--git-dir=") and _rel(w[10:]) is not None for w in words):
                    _w("G", " ".join(words[1:]))
            elif "python" in exe + first:
                blind = "-S" in words or "-I" in words or (env is not None and "SLE_AUDIT_LOG" not in env)
                if blind and os.path.normcase(_root) in os.path.normcase(line.replace("/", os.sep)):
                    _w("U", line[:200])
    sys.addaudithook(_hook)
    def _modules():
        for m in list(sys.modules.values()):
            _w("R", _rel(getattr(m, "__file__", None) or ""))
    atexit.register(_modules)
"""
# 只問版本或位置、不讀內容的 git 指令
_GIT_PLACE_ONLY = re.compile(r"^--version$|^(-C \S+ )?rev-parse( --path-format=absolute)? --(git-common-dir|show-toplevel|git-dir)$")


def check_commands(text: str) -> list[str]:
    """RELEASE.md 那個區塊裡的指令。解析不到任何一支就拒絕，不能當成「全部通過」。"""
    tail = ("\n" + text.replace("\r\n", "\n")).partition("\n" + CHECK_HEADING + "\n")[2]
    block = tail.partition("```powershell\n")[2].partition("\n```")[0]
    cmds = [line.strip() for line in block.split("\n") if line.startswith("python ")]
    if not cmds:
        raise SystemExit(f"[release] RELEASE.md「{CHECK_HEADING[3:]}」讀不到任何指令")
    return cmds


def _checks_dir(root: Path) -> Path:
    r = git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=root)
    if r.returncode or not r.stdout.strip():
        raise SystemExit(f"[release] 找不到 git common dir：{r.stderr.strip()}")
    return Path(r.stdout.strip()) / "sle-checks"


def _key_env(root: Path) -> tuple[str, ...]:
    """每支的鍵都一樣的那部分：SLE_*／PYTHON* 環境變數、git 設定、本檔內容。一批取一次。"""
    env = sorted((k, v) for k, v in os.environ.items() if k.startswith(("SLE_", "PYTHON")) and k not in ("SLE_RELEASE_DEFER", "PYTHONOPTIMIZE"))
    config = git("config", "--list", cwd=root).stdout  # 多支自檢在臨時 repo 跑 git，結果跟著使用者的 git 設定
    return json.dumps(env), config, hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _check_key(root: Path, cmd: str, inputs: tuple[str, ...] | None, snap, head_tree: str, env: tuple[str, ...]) -> str:
    """check_reuse 的鍵，外加這支指令與 _key_env；看整個庫的支再加 HEAD 的 tree。"""
    import check_reuse
    return check_reuse.fingerprint(root, inputs, (cmd, *env, head_tree if inputs is None else ""), snap)


def _check_inputs(cmd: str, whole: bool) -> tuple[str, ...] | None:
    return None if whole else CHECK_INPUTS.get(cmd.split()[1])


def _audit_gaps(lines: list[str], inputs: tuple[str, ...], tracked: set[str]) -> list[str]:
    import check_reuse
    covered = lambda n: any(check_reuse._match(n, p) for p in inputs)  # noqa: E731
    out = set()
    for kind, _, what in (line.partition(" ") for line in lines):
        if kind == "R" and what in tracked and not covered(what):
            out.add(f"讀了清單外的 {what}")
        elif kind == "D" and what not in (".", "scripts", "hooks", "companions", "companions/tests") \
                and not any(p.startswith(what + "/") for p in inputs):
            out.add(f"列了清單外的資料夾 {what}")
        elif kind == "G" and not _GIT_PLACE_ONLY.match(what):
            out.add(f"對本庫跑了 git {what}")
        elif kind == "U":
            out.add(f"起了對不了帳的子行程 {what}")
    return sorted(out)


def _run_check(root: Path, cmd: str, inputs: tuple[str, ...] | None, tracked: set[str]) -> tuple[int, str]:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    env.pop("PYTHONOPTIMIZE", None)  # 它讓 assert 全部失效，紅的會變綠
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:  # 漏網的子程序握著輸出檔時，刪不掉不能蓋掉結果
        log = Path(td) / "audit.log"
        if inputs is not None:
            (Path(td) / "sitecustomize.py").write_text(_AUDIT_HOOK, encoding="utf-8")
            env.update(PYTHONPATH=os.pathsep.join(filter(None, [td, env.get("PYTHONPATH")])), SLE_AUDIT_ROOT=str(root), SLE_AUDIT_LOG=str(log))
        import seats
        captured, late = Path(td) / "out", ""
        with captured.open("wb") as sink:  # 寫檔不接管線：孫程序握著管線時，逾時後讀管線會一直卡住
            p = subprocess.Popen([sys.executable, *cmd.split()[1:]], cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=sink,
                                 stderr=subprocess.STDOUT, **(seats._group_kw() if os.name != "nt" else {}))  # Windows 的 taskkill /T 不需要群組
            try:
                rc = p.wait(timeout=CHECK_TIMEOUT)
            except subprocess.TimeoutExpired:
                seats._kill_tree(p)
                rc, late = 124, f"\n[checks] 超過 {CHECK_TIMEOUT} 秒沒跑完，已停掉整串子程序：{cmd}"
        out = captured.read_bytes().decode("utf-8", "replace").replace("\r\n", "\n") + late
        if inputs is None or rc:
            return rc, out
        if not log.is_file():
            return 1, out + "\n[checks] 對帳掛勾沒有生效，不能當作清單沒漏"
        gaps = _audit_gaps(log.read_text(encoding="utf-8", errors="replace").splitlines(), inputs, tracked)
        if gaps:
            return 1, out + "\n[checks] release.py 的 CHECK_INPUTS 漏了：\n" + "\n".join(gaps[:30])
    return 0, out


def run_checks(root: Path = ROOT, whole: bool = False, use_cache: bool = True, strict: bool = False) -> int:
    """跑 root 的清單。回傳 exit code。strict＝跑的途中受測內容變了要算沒過（發布閘門）。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    import check_reuse
    root = Path(root)
    sys.stdout.reconfigure(errors="replace")
    cmds = check_commands((root / "RELEASE.md").read_text(encoding="utf-8"))
    store = _checks_dir(root) / "pass"

    def state() -> tuple[tuple, str]:
        return check_reuse.snapshot(root), git("rev-parse", "HEAD^{tree}", cwd=root).stdout.strip()

    snap, tree = state()
    env = _key_env(root)
    todo, reused, failed, ran = [], 0, [], {}
    for cmd in cmds:
        inputs = _check_inputs(cmd, whole)
        # 沒登記的支不沿用：不算鍵、不查紀錄
        key = _check_key(root, cmd, inputs, snap, tree, env) if cmd.split()[1] in CHECK_INPUTS else None
        if key and use_cache and check_reuse.fresh(store, cmd, key):
            reused += 1
            print(f"沿用（內容沒變、先前通過；發布前會全部重跑） {cmd}")
        else:
            todo.append((cmd, inputs, key))
    with ThreadPoolExecutor(max_workers=4) as pool:
        def one(item):
            began = time.monotonic()
            try:
                rc, out = _run_check(root, item[0], item[1], set(snap[0]))
            except Exception as e:  # noqa: BLE001  只算這支沒過，其他照收
                rc, out = 1, f"[checks] 執行時丟例外：{type(e).__name__}: {e}"
            return item, rc, out, time.monotonic() - began
        for done in as_completed([pool.submit(one, item) for item in todo]):
            (cmd, inputs, key), rc, out, took = done.result()
            if key:
                ran[cmd] = (key, rc == 0)
            if rc == 0:
                print(f"過 {took:.0f}s {cmd}", flush=True)
            else:
                failed.append(cmd)
                print(f"沒過 rc={rc} {cmd}\n" + "\n".join(out.split("\n")[-60:]), flush=True)
    seen: list = []

    def again(names: list[str]) -> dict[str, str]:
        seen.append(state())
        now = _key_env(root)
        return {cmd: _check_key(root, cmd, _check_inputs(cmd, whole), *seen[0], now) for cmd in names}

    moved = check_reuse.settle(store, ran, again)
    changed = bool(moved) or (seen[0] if seen else state()) != (snap, tree)
    if changed:
        print("[checks] 跑的途中檔案有變動，這次結果不代表現在的內容，請再跑一次")
    print(f"[checks] 共 {len(cmds)} 支：實跑 {len(todo)}、沿用 {reused}、沒過 {len(failed)}")
    return 1 if failed or (strict and changed) else 0


@_original_objects()
def full_check_gate(rev: str, cwd: Path = ROOT) -> str:
    """發布前全部跑一次：對 rev 開一棵乾淨工作樹當場跑，不沿用任何先前結果。回空字串＝放行。"""
    print(f"[release] 在乾淨工作樹對 {rev[:7]} 跑全套", flush=True)
    with tempfile.TemporaryDirectory() as td:
        tree = Path(td) / "candidate"
        r = git("worktree", "add", "-q", "--detach", str(tree), rev, cwd=cwd)
        if r.returncode:
            return f"開不了檢查用的工作樹：{r.stderr.strip()}"
        try:
            rc = run_checks(tree, whole=True, use_cache=False, strict=True)
        finally:
            git("worktree", "remove", "--force", str(tree), cwd=cwd)
    return "" if rc == 0 else "全套自檢沒過，或跑的途中受測內容變了（見上面的輸出）"


def _listed(cwd: Path, rev: str) -> list[str]:
    """rev 的清單；讀不到就當空的（只用來比對少了哪幾支，不決定放行）。"""
    r = git("show", f"{rev}:RELEASE.md", cwd=cwd)
    try:
        return check_commands(r.stdout)
    except SystemExit:
        return []


def _checks_self_check() -> None:
    """故障注入：不該沿用的情境一種一種試，外加對帳與發布閘門。"""
    import contextlib
    import io

    import check_reuse
    import seats
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td) / "r"
        (repo / "scripts").mkdir(parents=True)
        g = lambda *a: git(*a, cwd=repo)  # noqa: E731
        g("init", "-q", "-b", "main"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
        put = lambda rel, text: (repo / rel).write_text(text, encoding="utf-8", newline="\n")  # noqa: E731
        cmd = "python scripts/kb_index.py"  # 借用清單裡一支有列輸入的名字
        put("RELEASE.md", f"{CHECK_HEADING}\n\n```powershell\n{cmd}\n```\n")
        put("scripts/kb_index.py", "import os, sys\nsys.dont_write_bytecode = True\nimport dep\n"
            "sys.exit(int(os.path.exists(os.path.join(os.path.dirname(__file__), 'red')) or not dep.X))\n")
        put("scripts/dep.py", "X = 1\n")

        def run(**kw) -> tuple[int, str]:
            buf = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
            with contextlib.redirect_stdout(buf):
                rc = run_checks(repo, **kw)
            buf.flush()
            return rc, buf.buffer.getvalue().decode("utf-8")

        def ran(**kw) -> bool:
            rc, out = run(**kw)
            assert rc == 0, out
            return "實跑 1、沿用 0" in out

        g("add", "-A"); g("commit", "-q", "-m", "c1")
        assert ran() and not ran(), "C1 第一次實跑、內容沒變就沿用"
        assert "發布前會全部重跑" in run()[1], "C1a 沿用那行要講清楚發布前會重跑"
        os.environ["SLE_CHECKS_PROBE"] = "1"
        try:
            assert ran() and not ran(), "C1c 換 SLE_ 環境變數不得沿用"
        finally:
            del os.environ["SLE_CHECKS_PROBE"]
        g("config", "core.abbrev", "9")
        assert ran() and not ran(), "C1d 改 git 設定不得沿用"
        assert ran(use_cache=False), "C1b --no-cache 一定實跑"
        for why, rel, text in (("C2 改被測檔", "scripts/kb_index.py", (repo / "scripts/kb_index.py").read_text(encoding="utf-8") + "# 改\n"),
                               ("C3 改匯入檔", "scripts/dep.py", "X = 2\n"),
                               ("C4 新增未追蹤檔", "scripts/new.py", "Y = 1\n")):
            put(rel, text)
            assert ran() and not ran(), why + "不得沿用"
        put("scripts/dep.py", "X = 0\n")
        assert run()[0] == 1, "C3b 匯入檔改壞要紅"
        put("scripts/dep.py", "X = 2\n")
        real = sys.version
        try:
            sys.version = "0.0.0 換版本"
            assert ran(), "C5 換 Python 版本不得沿用"
        finally:
            sys.version = real
        for entry in (_checks_dir(repo) / "pass").glob("*.ok"):
            entry.write_text(str(time.time() - check_reuse.HOURS * 3600 - 1), encoding="utf-8")
        assert ran(), "C6 超過期限不得沿用"
        put("scripts/red", "")
        assert run()[0] == 1 and run()[0] == 1, "C7 紅了就是紅，下一次也不能沿用"
        (repo / "scripts/red").unlink()
        assert run(use_cache=False)[0] == 0
        put("scripts/red", "")
        (repo / ".git/info/exclude").write_text("scripts/red\n", encoding="utf-8")  # 鍵看不到這個檔：同一把鍵先綠後紅
        assert run(use_cache=False)[0] == 1
        (repo / "scripts/red").unlink()
        assert ran(), "C8 同一把鍵上次失敗，先前的通過紀錄要作廢"
        # 對帳：清單外的讀取、子行程的讀取、對本庫跑 git 都要紅
        put("other.txt", "x")
        for why, body in (("C9 本行程讀清單外的檔", "open(os.path.join(here, '..', 'other.txt')).read()"),
                          ("C10 子行程讀清單外的檔", "subprocess.run([sys.executable, '-c', 'open(\"other.txt\").read()'], cwd=os.path.join(here, '..'), check=True)"),
                          ("C11 對本庫跑 git", "subprocess.run(['git', 'log', '-1'], cwd=here, check=True)")):
            put("scripts/kb_index.py", f"import os, subprocess, sys\nhere = os.path.dirname(os.path.abspath(__file__))\n{body}\n")
            rc, out = run()
            assert rc == 1 and "CHECK_INPUTS 漏了" in out, f"{why}要紅：{out}"
        (repo / "other.txt").unlink()
        body = "import os, sys\nsys.dont_write_bytecode = True\nimport dep\nsys.exit(int(not dep.X))\n"
        put("scripts/kb_index.py", body)
        assert "途中檔案有變動" not in run(use_cache=False)[1], "C15a 沒變動不得出聲"
        put("scripts/kb_index.py", body.replace("import dep\n", "import dep\nopen(os.path.join(os.path.dirname(__file__), 'late.py'), 'w').close()\n"))
        rc, out = run(use_cache=False)
        assert rc == 0 and "途中檔案有變動" in out, f"C15b 跑的途中檔案變了要講出來、結束碼不變：{rc} {out}"
        (repo / "scripts/late.py").unlink()
        put("scripts/kb_index.py", body)
        # 例外只算那支沒過、舊紀錄作廢，其他照收
        put("scripts/seats.py", "import sys\nsys.exit(0)\n")
        put("RELEASE.md", f"{CHECK_HEADING}\n\n```powershell\n{cmd}\npython scripts/seats.py\n```\n")
        assert run()[0] == 0
        real_check = globals()["_run_check"]

        def boom(root, name, *a):
            if "seats" in name:
                raise OSError("起不來")
            return real_check(root, name, *a)

        globals()["_run_check"] = boom
        try:
            rc, out = run(use_cache=False)
        finally:
            globals()["_run_check"] = real_check
        assert rc == 1 and "OSError" in out and f"s {cmd}" in out, f"C16 丟例外只算那支沒過：{rc} {out}"
        assert "實跑 1、沿用 1" in run()[1], "C16b 丟例外那支的舊通過紀錄要作廢"
        # git 設定一批取一次；沒登記的支不算鍵
        calls, real_git, real_key = [], globals()["git"], globals()["_check_key"]
        globals()["git"] = lambda *a, **k: calls.append(a[0]) or real_git(*a, **k)
        try:
            run(use_cache=False)
        finally:
            globals()["git"] = real_git
        assert calls.count("config") == 2, f"C17 git 設定前後各取一次：{calls.count('config')}"
        put("RELEASE.md", f"{CHECK_HEADING}\n\n```powershell\npython scripts/unlisted.py\n```\n")
        put("scripts/unlisted.py", "import sys\nsys.exit(0)\n")
        calls.clear()
        globals()["_check_key"] = lambda *a: calls.append("key") or real_key(*a)
        try:
            run()
        finally:
            globals()["_check_key"] = real_key
        assert not calls, "C18 沒登記的支不算鍵"
        # 時限：孫程序握著輸出也要回得來
        flag = Path(td) / "grandchild"
        spawn = ("import subprocess, sys, time\n"
                 "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdout=sys.stdout, stderr=sys.stderr)\n"
                 f"open({str(flag)!r}, 'w').write(str(p.pid))\n")
        real_limit = globals()["CHECK_TIMEOUT"]
        try:
            for label, tail, limit, want in (("C19 逾時", "time.sleep(60)\n", 8, 1), ("C20 檢查結束但孫程序還握著輸出", "", 40, 0)):
                put("scripts/unlisted.py", spawn + tail)
                flag.unlink(missing_ok=True)
                globals()["CHECK_TIMEOUT"] = limit
                began = time.monotonic()
                rc, out = run()
                took = time.monotonic() - began
                pid = int(flag.read_text()) if flag.exists() else 0
                alive = pid and seats._alive(pid)
                gone_by = time.monotonic() + 5
                while want and pid and seats._alive(pid) and time.monotonic() < gone_by:
                    time.sleep(0.1)
                alive = bool(pid) and seats._alive(pid)
                if alive:
                    os.kill(pid, 9 if os.name != "nt" else 15)
                assert rc == want and took < 35 and pid, f"{label}：{rc} {took:.0f}s pid={pid} {out}"
                if want:
                    assert "超過 8 秒" in out and "unlisted.py" in out and not alive, f"{label}要點名並清掉整串：alive={alive} {out}"
        finally:
            globals()["CHECK_TIMEOUT"] = real_limit
        # 沒列輸入的支（讀使用者設定之類）每次實跑
        put("scripts/unlisted.py", "import sys\nsys.exit(0)\n")

        put("scripts/unlisted.py", "import sys\nsys.exit(0)\n")
        put("RELEASE.md", f"{CHECK_HEADING}\n\n```powershell\npython scripts/unlisted.py\n```\n")
        assert ran() and ran() and ran(whole=True) and ran(whole=True), "C13 不沿用的支每次都要實跑"
        put("scripts/seats.py", "import sys\nsys.exit(0)\n")  # 值 None 的支：鍵看整個庫
        put("RELEASE.md", f"{CHECK_HEADING}\n\n```powershell\npython scripts/seats.py\n```\n")
        assert ran() and not ran(), "C14 整庫鍵的支內容沒變要沿用"
        put("elsewhere.txt", "1")
        assert ran() and not ran(), "C14b 整庫鍵的支任何檔一改就重跑"
        (repo / "elsewhere.txt").unlink()
        put("RELEASE.md", f"{CHECK_HEADING}\n\n```powershell\n{cmd}\n```\n")
        # 發布閘門：不認任何先前結果，只認乾淨工作樹當場跑的
        flag = Path(td) / "flag"  # 庫外的檔：同一份內容可以先綠後紅

        def commit(body: str) -> str:
            put("scripts/kb_index.py", "import os, sys\nhere = os.path.dirname(os.path.abspath(__file__))\n" + body + "\n")
            g("add", "-A"); g("commit", "-q", "--allow-empty", "-m", "c")
            return g("rev-parse", "HEAD").stdout.strip()

        def gate(rev: str) -> str:
            with contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):
                return full_check_gate(rev, repo)

        rev = commit(f"sys.exit(int(os.path.exists({str(flag)!r})))")
        assert run()[0] == 0 and run(use_cache=False, whole=True)[0] == 0 and gate(rev) == "", "R1 全綠要放行"
        flag.write_text("", encoding="utf-8")
        assert gate(rev), "R2 同一份內容先前全綠、這次紅：要拒絕"
        for flag_name in ("--skip-worktree", "--assume-unchanged"):
            rev = commit("sys.exit(1)")
            g("update-index", flag_name, "scripts/kb_index.py")
            put("scripts/kb_index.py", "import sys\nsys.exit(0)\n")
            assert run(use_cache=False)[0] == 0 and gate(rev), f"R3 {flag_name} 讓工作樹變綠：紅提交仍要拒絕"
            g("update-index", flag_name.replace("--", "--no-", 1), "scripts/kb_index.py")
        rev = commit("sys.exit(0 if os.path.exists(os.path.join(here, 'green')) else 1)")
        put("scripts/green", "")
        (repo / ".git/info/exclude").write_text("scripts/green\n", encoding="utf-8")
        assert run(use_cache=False)[0] == 0 and gate(rev), "R4 靠被忽略的檔變綠：要拒絕"
        assert "candidate" not in g("worktree", "list").stdout, "R5 檢查用的工作樹要收掉"
        rev = commit("open(os.path.join(here, 'late.py'), 'w').close()")
        assert gate(rev), "R22 發布閘門跑的途中受測內容變了要算沒過"
        rev = commit("sys.exit(1)")
        put("scripts/green.py", "import sys\nsys.exit(0)\n")
        red = g("rev-parse", "HEAD:scripts/kb_index.py").stdout.strip()
        g("replace", red, g("hash-object", "-w", "scripts/green.py").stdout.strip())
        assert gate(rev), "R11 git replace 成綠檔：紅提交仍要拒絕"
        g("replace", "-d", red)
        optimize = os.environ.pop("PYTHONOPTIMIZE", None)
        try:
            commit("sys.exit(0)")
            assert ran(), "R14 前置：先全綠一次"
            rev = commit("assert False")
            os.environ["PYTHONOPTIMIZE"] = "1"
            assert run()[0] == 1 and gate(rev), "R14 PYTHONOPTIMIZE=1 不得讓 assert 失效"
            del os.environ["PYTHONOPTIMIZE"]
            commit("sys.exit(0)")
            assert run()[0] == 0
            os.environ["PYTHONOPTIMIZE"] = "1"
            assert not ran(), "R14b 沿用鍵不受 PYTHONOPTIMIZE 影響"
        finally:
            os.environ.pop("PYTHONOPTIMIZE", None)
            if optimize is not None:
                os.environ["PYTHONOPTIMIZE"] = optimize
        real_run = subprocess.run
        try:
            for tail, want in (("", 0), ("中途離開\n", 1)):
                subprocess.run = lambda argv, **k: subprocess.CompletedProcess(argv, 0, f"[release] self-check {argv[-1]}: PASS\n{tail}\n".encode("utf-8"), b"")
                with contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):
                    got = _self_check_parts()
                assert got == want, f"R21 分段自檢只認最後一個非空白行（{tail!r} → {got}）"
        finally:
            subprocess.run = real_run
        put("RELEASE.md", "沒有區塊\n")
        try:
            run()
        except SystemExit as e:
            assert "讀不到任何指令" in str(e)
        else:
            raise AssertionError("C12 解析到 0 支必須失敗")
    with tempfile.TemporaryDirectory() as td:  # land 本身：閘門紅就不寫 ref，閘門拿到的是整合後的提交
        repo = _mkrepo(td)
        g = lambda *a: git(*a, cwd=repo)  # noqa: E731
        listing = lambda *c: (repo / "RELEASE.md").write_text(  # noqa: E731
            f"{CHECK_HEADING}\n\n```powershell\n" + "".join(f"python {x}\n" for x in c) + "```\n", encoding="utf-8")
        listing("a.py", "b.py")
        g("add", "RELEASE.md"); g("commit", "-q", "-m", "list")
        old = g("rev-parse", "main").stdout.strip()
        g("checkout", "-q", "-b", "w")
        (repo / "skills/a.md").write_text("b", encoding="utf-8")
        g("commit", "-q", "-am", "w")
        work = g("rev-parse", "w").stdout.strip()
        g("checkout", "-q", "main")
        seen: list = []
        code, msg = land(cwd=repo, source="w", no_pin_reason="測試", gate=lambda x: seen.append(x) or "紅")
        assert (code, g("rev-parse", "main").stdout.strip()) == (2, old) and "紅" in msg, f"R6 閘門紅不得整合：{code} {msg}"
        assert seen[0] != work and g("rev-parse", seen[0] + "^").stdout.strip() == work, "R6b 驗的是補版後的整合提交"
        code, msg = land(cwd=repo, source="w", no_pin_reason="測試", gate=lambda x: "")
        assert code == 0 and g("rev-parse", "main").stdout.strip() != old, f"R7 閘門過才整合：{code} {msg}"
        g("checkout", "-q", "-b", "doc", "main")
        listing("a.py")
        g("commit", "-q", "-am", "只改 RELEASE.md")
        g("checkout", "-q", "main")
        seen.clear()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code, msg = land(cwd=repo, source="doc", gate=lambda x: seen.append(x) or "")
        assert code == 0 and len(seen) == 1, f"R8 只改 RELEASE.md 也要跑全套：{code} {msg}"
        assert "這次拿掉：python b.py" in buf.getvalue() and "python a.py" not in buf.getvalue(), f"R9 少掉的指令要逐條印出：{buf.getvalue()}"
        g("checkout", "-q", "-b", "tests", "main")
        (repo / "companions/tests").mkdir(parents=True, exist_ok=True)
        (repo / "companions/tests/x.py").write_text("x\n", encoding="utf-8")
        g("add", "companions"); g("commit", "-q", "-m", "只改不分發的測試")
        g("checkout", "-q", "main")
        seen.clear()
        code, msg = land(cwd=repo, source="tests", gate=lambda x: seen.append(x) or "紅")
        assert code == 2 and len(seen) == 1, f"R10 不分發的檔也要跑全套：{code} {msg}"
        # 全套要跑幾十秒，期間別人可能動 main 檢出的工作樹
        old = g("rev-parse", "main").stdout.strip()
        skill = repo / "skills/a.md"
        g("checkout", "-q", "-b", "late", "main")
        skill.write_text("late", encoding="utf-8")
        g("commit", "-q", "-am", "late")
        g("checkout", "-q", "main")
        code, msg = land(cwd=repo, source="late", no_pin_reason="測試", gate=lambda x: skill.write_text("改到一半", encoding="utf-8") and "")
        assert (code, g("rev-parse", "main").stdout.strip()) == (2, old), f"R12 閘門期間改了衝突檔：ref 不得動：{code} {msg}"
        assert skill.read_text(encoding="utf-8") == "改到一半", "R12b 別人的改動要原樣留著"
        g("checkout", "-q", "--", "skills/a.md")
        code, msg = land(cwd=repo, source="late", no_pin_reason="測試", gate=lambda x: g("checkout", "-q", "-b", "feature") and "")
        assert code == 0 and g("rev-parse", "main").stdout.strip() != old, f"R13 閘門期間切走：main 照樣前進：{code} {msg}"
        assert g("rev-parse", "HEAD").stdout.strip() == old and not g("status", "--porcelain").stdout.strip(), \
            f"R13b main 的改動不得灌進別的分支：{g('status', '--porcelain').stdout}"

        def ahead(name: str) -> str:
            """從 main 開一條多一個文件提交的分支，回到 main。"""
            g("checkout", "-q", "-b", name, "main")
            (repo / f"{name}.md").write_text(name, encoding="utf-8")
            g("add", f"{name}.md"); g("commit", "-q", "-m", name)
            sha = g("rev-parse", "HEAD").stdout.strip()
            g("checkout", "-q", "main")
            return sha

        g("checkout", "-q", "main")
        ahead("s1")
        old = g("rev-parse", "main").stdout.strip()
        code, msg = land(cwd=repo, source="s1", _before_cas=lambda: g("checkout", "-q", "-b", "elsewhere"))
        assert code == 0 and "沒有同步" in msg and not g("status", "--porcelain").stdout.strip(), \
            f"R15 寫 ref 前一刻切走：不得同步別的分支：{code} {msg}"
        g("checkout", "-q", "main")
        ahead("s2")
        calls, real = [], globals()["git"]

        def spy(*a, **k):
            if a[:3] == ("read-tree", "-m", "-u") and a[3] != "-n":
                calls.append("sync")
            elif a[0] == "notes" and "add" in a:
                calls.append("notes")
            return real(*a, **k)

        globals()["git"] = spy
        try:
            code, msg = land(cwd=repo, source="s2")
        finally:
            globals()["git"] = real
        assert code == 0 and calls == ["sync", "notes"], f"R16 同步要在寫留痕之前：{code} {calls}"
        ahead("s3")
        old = g("rev-parse", "main").stdout.strip()
        second = Path(td) / "second"
        g("worktree", "add", "-q", "-f", str(second), "main")
        code, msg = land(cwd=repo, source="s3")
        assert code == 2 and "second" in msg and g("rev-parse", "main").stdout.strip() == old, f"R17 兩個工作樹檢出 target 要拒絕：{code} {msg}"
        g("worktree", "remove", "--force", str(second))
        side = ahead("s4")
        g("checkout", "-q", "main")
        (repo / "x.md").write_text("x", encoding="utf-8")
        g("add", "x.md"); g("commit", "-q", "-m", "x")
        old = g("rev-parse", "main").stdout.strip()
        g("replace", "--graft", side, old)
        code, msg = land(cwd=repo, source=side)
        assert code == 3 and g("rev-parse", "main").stdout.strip() == old, f"R18 git replace --graft 不得騙過祖先判斷：{code} {msg}"
        g("replace", "-d", side)
        (repo / ".git/info").mkdir(exist_ok=True)
        (repo / ".git/info/grafts").write_text(f"{side} {old}\n", encoding="utf-8")
        code, msg = land(cwd=repo, source=side)
        assert code == 3 and g("rev-parse", "main").stdout.strip() == old, f"R19 info/grafts 不得騙過祖先判斷：{code} {msg}"
        (repo / ".git/info/grafts").unlink()
        g("checkout", "-q", "-b", "raced", "main")
        g("checkout", "-q", "main")
        ahead("s5")
        real = globals()["git"]

        def switching(*a, **k):
            if a[:3] == ("read-tree", "-m", "-u") and a[3] != "-n":
                real("checkout", "-q", "raced", cwd=repo)  # 確認過 HEAD 之後、同步之前
            return real(*a, **k)

        globals()["git"] = switching
        try:
            code, msg = land(cwd=repo, source="s5")
        finally:
            globals()["git"] = real
        undo = re.search(r"read-tree -m -u (\w+) (\w+)", msg)
        assert code == 4 and "refs/heads/raced" in msg and undo, f"R20 同步途中被切走要回 4 並說明：{code} {msg}"
        g("read-tree", "-m", "-u", *undo.groups())
        assert not g("status", "--porcelain").stdout.strip(), f"R20b 照訊息還原後那個分支要乾淨：{g('status', '--porcelain').stdout}"
    print("[release] checks OK（C1–C20、R1–R22）")


def main(argv: list[str]) -> int:
    if not argv or "-h" in argv or "--help" in argv:  # `bump --help` 也只印說明，不動版號
        print(__doc__)
        return 0
    cmd = argv[0]
    if cmd == "--self-check":
        if len(argv) == 1:
            return _self_check_parts()
        if argv[1] not in _PARTS:
            print(f"不認得的自檢段：{argv[1]}（{'／'.join(_PARTS)}）", file=sys.stderr)
            return 2
        return _self_check_part(argv[1])
    if cmd == "bump":
        to = argv[argv.index("--to") + 1] if "--to" in argv and argv.index("--to") + 1 < len(argv) else None
        print(f"[release] 版號 → {bump(to=to)}（三份 version 與五處 description 已寫齊）")
        return 0
    if cmd == "checks":
        if set(argv[1:]) - {"--all", "--no-cache"}:
            print("checks 只認得 --all 與 --no-cache", file=sys.stderr)
            return 2
        return run_checks(whole="--all" in argv, use_cache="--no-cache" not in argv)
    if cmd == "check":
        errs = problems(staged="--staged" in argv)
        if os.environ.get("SLE_RELEASE_DEFER") == "1":  # 漸進遷移：版號改在 land 配置，pre-commit 只警告
            warn = [e for e in errs if "未高於 HEAD" in e]
            errs = [e for e in errs if e not in warn]
            for e in warn:
                print(f"[release] 警告（延後到 land 配置版號）：{e}", file=sys.stderr)
        for e in errs:
            print(f"[release] {e}", file=sys.stderr)
        return 1 if errs else 0
    if cmd == "land":
        keys = argv[1::2]
        if len(argv) % 2 == 0 or len(set(keys)) != len(keys) or any(
                k not in ("--source", "--target", "--review-pin", "--no-review-pin", "--repair-of") for k in keys
        ) or any(v.startswith("--") for v in argv[2::2]):
            print("land 選項缺值、重複或無法辨識", file=sys.stderr)
            return 2
        opt = dict(zip(keys, argv[2::2]))
        import release_verify  # noqa: F401  先載入，fast_reads 才蓋得到它用的那份 release 副本
        with fast_reads():
            code, msg = land(source=opt.get("--source", "HEAD"), target=opt.get("--target", "refs/heads/main"),
                             pin=opt.get("--review-pin"), no_pin_reason=opt.get("--no-review-pin"), repair_of=opt.get("--repair-of"),
                             gate=full_check_gate)
        if opt.get("--no-review-pin"):
            print(f"[release] 旁路審查釘：{opt['--no-review-pin']}", file=sys.stderr)
        print(f"[release] {msg}", file=sys.stderr if code else sys.stdout)
        return code
    if cmd in ("verify", "status", "l3", "record-live"):
        import release_verify
        with fast_reads():
            return release_verify.main(argv)
    if cmd == "check-commit" and len(argv) == 2:
        errs = check_commit(argv[1])
        for e in errs:
            print(f"[release] {e}")
        return 1 if errs else 0
    if cmd == "check-push":
        errs = check_push(sys.stdin.read().splitlines())
        for e in errs:
            print(f"[release] {e}", file=sys.stderr)
        return 1 if errs else 0
    if cmd == "install-hook":
        print(f"[release] 已安裝 {install_hook()}")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
