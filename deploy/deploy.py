#!/usr/bin/env python3
"""把 SLE 部署到 RELEASE.md「部署」那張表的每一處。一律更新原本那個，不新建、不刪除外掛。

  python deploy/deploy.py                    全部部署並核對。已經是這一版的會跳過，中斷了直接再跑一次
  python deploy/deploy.py --check            只看每一處是不是這一版，不改
  python deploy/deploy.py --only agy …       只做指定的幾處
  python deploy/deploy.py --adopt chatgpt-sle …  把線上現況記成基準。第一次用，或網頁上的修改已經收回本庫時才跑
  python deploy/deploy.py --private          連提示詞架構師的私人附件一起換成本機那份。平常沿用線上的，不外送
  python deploy/deploy.py --self-check       離線自檢，不開瀏覽器、不碰安裝。頁面程式用假網頁跑，要有 node

網頁那三處用使用者已登入的 ego-browser 操作，頁面動作在 web_plugin.mjs。
線上內容、編號和版號的上次紀錄在 ~/.sle/deploy/。結束碼：0 全部是這一版，1 有一處不是，2 還不能部署。
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
from release_verify import host_roots  # noqa: E402
from seats import _alive, _group_kw, _kill_tree  # noqa: E402

HOME = Path.home()
GROUP = {} if os.name == "nt" else _group_kw()  # Linux 要自成一組才關得乾淨。Windows 不用，自成一組反而收不到 Ctrl+C
SITE = {  # 網頁上的三處：哪個網站、清單上顯示的名稱
    "claude-account": ("claude", "Sle"),
    "chatgpt-sle": ("chatgpt", "SLE"),
    "chatgpt-architect": ("chatgpt", "提示詞架構師"),
}
TARGETS = ("claude", "codex", "agy", *SITE)
# 帳號那份只帶這些。整包送時 claude.ai 說沒有外掛（2026-12-26），根目錄的 plugin.json 等是給別的宿主的
CLAUDE_PARTS = (".claude-plugin/plugin.json", "LICENSE", "THIRD_PARTY.md", "agents", "companions", "docs", "hooks", "prompts", "scripts", "skills", "templates")
GENERATED = ".codex-plugin/plugin.json"  # ChatGPT 每次自己重寫這個檔
TRUST = "請使用者先完全關掉再重開 Codex（開著的會記住舊的外掛），再到「設定 → Hooks」（終端機版輸入 /hooks）重新信任 SLE 的每一條檢查，沒按之前都不會跑"
RESEND = 600  # 秒。送出後讀不到新版，這段時間內再跑也只讀回，不送第二次
Files = dict[str, bytes]


class Stop(Exception):
    """這一處不能往下做。訊息直接給人看。"""


class NotSent(Stop):
    """網頁步驟停在送出之前，線上沒有動到。"""


def run(*cmd: str, timeout: int = 300, cwd: Path | None = None) -> str:
    exe = shutil.which(cmd[0])
    if not exe:
        raise Stop(f"找不到 {cmd[0]}")
    p = subprocess.Popen([exe, *cmd[1:]], cwd=cwd or ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", **GROUP)
    try:
        out, err = p.communicate(timeout=timeout)
    except BaseException as e:  # 逾時，或有人按了 Ctrl+C
        _kill_tree(p)  # codex、claude 在 Windows 上外面包一層，只關最外層會一直等
        if isinstance(e, subprocess.TimeoutExpired):
            raise Stop(f"{' '.join(cmd[:4])} 超過 {timeout} 秒沒回應") from None
        raise
    if p.returncode:
        raise Stop(f"{' '.join(cmd[:4])} 失敗：{(err or out).strip()[-400:]}")
    return out


def manifest(files: Files) -> dict:
    for name in ("plugin.json", ".claude-plugin/plugin.json"):
        if name in files:
            return json.loads(files[name])
    raise Stop("包裡沒有 plugin.json")


def version_of(files: Files) -> str:
    return manifest(files)["version"]


def vtuple(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split("."))


# ---------- 比對 ----------

def meaning(name: str, data: bytes):
    """同一份內容的不同寫法要算相同：claude.ai 會重排技能開頭的設定區，換行也可能不同。"""
    def flat(x) -> str:  # 轉成文字再比。Python 直接比會把 true 和 1 當成一樣
        return json.dumps(x, sort_keys=True, default=str)
    if name.endswith(".json"):
        return flat(json.loads(data))
    text = data.replace(b"\r\n", b"\n")
    head = re.match(rb"---\n(.*?)\n---\n", text, re.S) if name.endswith(".md") else None
    if head:
        import yaml
        return flat(yaml.safe_load(head[1])), text[head.end():]
    return text


def differ(want: Files, got: Files) -> list[str]:
    out = [f"少了 {n}" for n in want if n not in got] + [f"多出 {n}" for n in got if n not in want]
    out += [f"不同 {n}" for n in want if n in got and want[n] != got[n] and meaning(n, want[n]) != meaning(n, got[n])]
    return sorted(x for x in out if not x.endswith(" " + GENERATED))


def brief(diff: list[str]) -> str:
    return "、".join(diff[:6]) + (f"，共 {len(diff)} 個" if len(diff) > 6 else "")


def read_zip(path: Path) -> Files:
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n) for n in z.namelist() if not n.endswith("/")}


def write_zip(path: Path, files: Files) -> None:
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for n in sorted(files):
            z.writestr(zipfile.ZipInfo(n), files[n], zipfile.ZIP_DEFLATED)
    tmp.replace(path)


# ---------- 要送的內容 ----------

def account_pack() -> Files:
    raw = subprocess.run(["git", "-c", "core.autocrlf=false", "archive", "--format=tar", "HEAD", "--", *CLAUDE_PARTS], cwd=ROOT, capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:  # claude.ai 不收「壓縮檔裡還有壓縮檔」
        return {m.name: tar.extractfile(m).read() for m in tar if m.isfile() and not m.name.endswith(".zip")}


def folder(root: Path) -> Files:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def sle_pack(live: Files) -> Files:
    from companions import build
    paths = run("git", "-c", "core.quotepath=false", "ls-files", "skills").splitlines()
    with tempfile.TemporaryDirectory() as tmp:
        build.assemble_sle(Path(tmp) / "sle", paths, json.loads(live["plugin.json"])["extensions"])
        return folder(Path(tmp) / "sle")


def architect_pack(live: Files, private: bool, notes: list[str], config: Path | None = None) -> Files:
    from companions import build
    cfg, lines = build.web_config(config or HOME / ".sle/web-pack.json")
    with tempfile.TemporaryDirectory() as tmp:
        build.assemble_web(Path(tmp) / "new", cfg["files"], lines)
        new = folder(Path(tmp) / "new")
    if not private:
        kept = [build.P + f["name"] for f in cfg["files"]]
        if missing := [n for n in kept if n not in live]:
            raise Stop(f"線上沒有這幾份私人附件：{brief(missing)}。要第一次送上去就加 --private")
        if old := [Path(n).name for n in kept if meaning(n, new[n]) != meaning(n, live[n])]:
            notes.append(f"私人附件沿用線上那份，和本機不同的有：{'、'.join(old)}")
        new.update({n: live[n] for n in kept})
    # 技能開頭印著產生它的 SLE 版號。架構師自己沒升版時，只差這個不算要更新
    stamp = re.compile(rb"\xe7\x94\xb1 SLE \d+\.\d+\.\d+ \xe7\x94\xa2\xe7\x94\x9f")  # 由 SLE x.y.z 產生
    if version_of(new) == version_of(live):
        new = {n: live[n] if n in live and not differ({n: stamp.sub(b"", d)}, {n: stamp.sub(b"", live[n])}) else d for n, d in new.items()}
    return new


# ---------- 網頁那三處 ----------

class Web:
    """一處網頁外掛。page 是操作網頁的函式，自檢時換成假的。"""

    def __init__(self, key: str, store: Path, build, page=None, wait: float = 90):
        self.key, self.store, self.build, self.wait = key, store, build, wait
        self.site, self.name = SITE[key]
        self.page = page or self._ego
        self.state_file = store / "state.json"

    def _ego(self, op: str, **req) -> dict:
        d = Path(tempfile.mkdtemp(prefix=f"{self.key}-{op}-", dir=self.store))
        (d / "req.json").write_text(json.dumps({"site": self.site, "name": self.name, "op": op, **req}, ensure_ascii=False), encoding="utf-8")
        js = (Path(__file__).parent / "web_plugin.mjs").as_uri()
        # 瀏覽器沒開著時，第一次會連不上，但會把它叫起來。查看和下載可以再試一次，換新版不行，可能已經送出
        for again in ((True, False) if op != "push" else (False,)):
            err = ""
            try:
                run("ego-browser", "nodejs", "-e", f"globalThis.REQ_URI='{d.as_uri()}'; await import('{js}')", timeout=180)
            except Stop as e:  # 收拾分頁時出錯，已經寫好的結果照樣算數
                err = str(e)
            if not again or (d / "res.json").is_file():
                break
            time.sleep(min(5, self.wait))
        try:
            res = json.loads((d / "res.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise Stop(f"瀏覽器沒有回結果。{err}") from None
        if not res["ok"]:
            raise (Stop if res.get("sent", True) else NotSent)(f"網頁步驟停住：{res['error']}。分頁還開著，先看截圖 {res.get('screen', '（沒拍到）')}，再決定怎麼做。沒登入就請使用者登入")
        shutil.rmtree(d, ignore_errors=True)
        return res

    def saved(self) -> dict:
        return json.loads(self.state_file.read_text(encoding="utf-8")).get(self.key, {}) if self.state_file.is_file() else {}

    def save(self, **new) -> None:
        state = json.loads(self.state_file.read_text(encoding="utf-8")) if self.state_file.is_file() else {}
        state[self.key] = {**state.get(self.key, {}), **new, "at": datetime.now().isoformat(timespec="seconds")}
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.state_file)

    def only_one(self) -> str:
        ids = self.page("find")["ids"]
        if len(ids) != 1:
            raise Stop(f"同名的「{self.name}」有 {len(ids)} 個，應該剛好一個。打開網頁看是哪裡多了或少了，程式不新建也不刪除")
        return ids[0]

    def pull(self, pid: str) -> Files:
        with tempfile.TemporaryDirectory(dir=self.store) as tmp:
            self.page("pull", id=pid, file=str(Path(tmp) / "live.zip"))
            return read_zip(Path(tmp) / "live.zip")

    def baseline(self, tag: str) -> Path:
        return self.store / f"{self.key}.{tag}.zip"

    def accept(self, pid: str, live: Files) -> None:
        write_zip(self.baseline("live"), live)
        self.save(id=pid, version=version_of(live), commit=run("git", "rev-parse", "HEAD").strip())
        self.baseline("sent").unlink(missing_ok=True)

    def adopt(self) -> str:
        pid = self.only_one()
        live, last = self.pull(pid), self.baseline("live")
        diff = differ(read_zip(last), live) if last.is_file() else []
        self.accept(pid, live)
        return f"記下線上現況 {version_of(live)}，{len(live)} 個檔" + (f"。和上次基準不同：{brief(diff)}" if diff else "")

    def beyond(self, base: Files, live: Files) -> list[str]:
        """和 base 差在哪。網站沒清掉的舊檔不算，它們要和上次讀回的每個位元組都一樣才叫舊檔，別的都當成有人加的。"""
        last = read_zip(self.baseline("live"))
        old = {n for n in live.keys() - base.keys() if last.get(n) == live[n]}
        return differ(base, {n: d for n, d in live.items() if n not in old})

    def deploy(self, check: bool) -> str:
        pid, old = self.only_one(), self.saved()
        if not old or not self.baseline("live").is_file():
            raise Stop(f"還沒有基準。先確認線上那份沒有獨有的修改，再跑 --adopt {self.key}")
        if pid != old["id"]:
            raise Stop(f"線上的編號是 {pid}，上次是 {old['id']}，不是同一個外掛")
        live = self.pull(pid)
        want = self.build(live)
        have, new = version_of(live), version_of(want)
        diff = differ(want, live)
        self.now = live  # 給 mirror 比對用
        if not diff:
            if not check:
                self.accept(pid, live)
            return f"已經是 {new}"
        if check:
            raise Stop(f"線上是 {have}，這一版是 {new}：{brief(diff)}")
        left = f"{new} 已在線上，但網站還留著這一版拿掉的檔：{{}}。到外掛的編輯頁刪掉，再跑一次"
        last = read_zip(self.baseline("live"))
        if not self.beyond(want, live) and version_of(last) != new:  # 上次讀回就是這個版號的話，是本庫刪了檔沒升版，往下會說
            raise Stop(left.format(brief(diff)))
        sent = read_zip(self.baseline("sent")) if self.baseline("sent").is_file() else None
        if sent is not None and not self.beyond(sent, live):  # 上次送的那包已經在線上。先記成基準，下一包沒送成才不會忘了它
            self.accept(pid, live)
            sent = None
        elif edits := self.beyond(last, live):
            raise Stop(f"線上內容和上次讀回的不同，可能有人在網頁上改過：{brief(edits)}。先把修改收回本庫，再跑 --adopt {self.key}")
        if vtuple(new) <= vtuple(have):
            raise Stop(f"內容變了但版號沒有比線上高（{new}，線上 {have}）：{brief(diff)}")
        if (a := manifest(want)["name"]) != (b := manifest(live)["name"]):  # claude.ai 靠名稱決定取代哪一個，不同就會多一個
            raise Stop(f"要送的外掛叫 {a}，線上那個叫 {b}")
        ago = time.time() - old.get("sent_at", 0)
        if sent is not None and ago < RESEND:
            raise Stop(f"{ago / 60:.0f} 分鐘前送過一次，線上還是 {have}，可能還在處理。滿 {RESEND // 60} 分鐘再跑")
        # 從這裡起就會改到線上。ChatGPT 選檔就等於發布，所以上面每一項都要先過
        self.save(sent_at=time.time())
        write_zip(self.baseline("sent"), want)
        try:
            stuck = self.page("push", id=pid, file=str(self.baseline("sent"))).get("note", "")
        except NotSent:  # 這包沒送出去，紀錄退回送之前的樣子
            write_zip(self.baseline("sent"), sent) if sent else self.baseline("sent").unlink()
            self.save(sent_at=old.get("sent_at", 0))
            raise
        except Stop as e:  # 送出之後才停，照樣去讀
            stuck = str(e)
        try:
            live = self.read_back(pid, want, left)
        except Stop as e:
            raise Stop(f"{e}" + (f"。送出時網頁說：{stuck}" if stuck else "")) from None
        if (now := self.only_one()) != pid:
            raise Stop(f"換版後編號變成 {now}，原本是 {pid}")
        self.accept(pid, live)
        self.now = live
        return f"{have} → {new}，同一個外掛，{len(want)} 個檔讀回相符"

    def read_back(self, pid: str, want: Files, left: str) -> Files:
        """送出後反覆下載，直到讀到要的內容。讀不到就停，絕不重送。"""
        new, end = version_of(want), time.monotonic() + self.wait
        later = f"不重送。過 {RESEND // 60} 分鐘再跑一次，會先讀回"
        while True:
            try:
                live = self.pull(pid)
            except Stop as e:
                raise Stop(f"已送出，但讀不回來：{e}。{later}") from None
            if not (diff := differ(want, live)):
                return live
            if time.monotonic() > end:
                self.only_one()  # 真的多出一個同名時，先說這件事
                if not self.beyond(want, live):
                    raise Stop(left.format(brief(diff)))
                raise Stop(f"送出後讀回的還不是 {new}（線上 {version_of(live)}，{brief(diff)}）。{later}")
            time.sleep(min(5, self.wait))

    def mirror(self, check: bool, cache: Path | None = None, refresh=None) -> str:
        """Codex 裡也有一份網頁外掛的副本。它不一定會自己跟上，所以叫它抓，再逐檔核對。"""
        name, new = manifest(self.now)["name"], version_of(self.now)
        root = (cache or HOME / ".codex/plugins/cache/created-by-me-remote") / name

        def behind() -> str:
            have = max((p.name for p in root.iterdir() if p.is_dir()), key=vtuple, default="") if root.is_dir() else ""
            if have != new:  # 舊版夾可能還留著，Codex 用最高的那版
                return f"Codex 裡的網頁副本是 {have or '（沒有）'}，線上是 {new}"
            diff = differ(self.now, folder(root / new))
            return f"Codex 裡的網頁副本和線上不同：{brief(diff)}" if diff else ""
        if behind() and not check:
            (refresh or refresh_codex)()
        if why := behind():
            raise Stop(why if check else f"{why}。叫 Codex 抓過了還是這樣，先看它是不是用 ChatGPT 帳號登入。版號對但內容不同，就把 {root / new} 丟進回收筒再跑")
        return f"Codex 裡的網頁副本也是 {new}"

    def try_out(self, version: str) -> str:
        """開一個新對話問它讀到的版號。問網頁的程式只有 web-consult 的 ask，這裡只呼叫。"""
        if self.saved().get("tried") == version:
            return f"新對話讀到 {version}（之前試過）"
        from seats_web import consult_cli
        cli = consult_cli()
        if not cli:
            raise Stop("找不到 web-consult 技能，沒試新對話")
        ref = "skills/about/references/seats.md"
        title = (ROOT / ref).read_text(encoding="utf-8").splitlines()[0].lstrip("# ")
        ask = f"請讀這個外掛裡的兩個檔，照原文回答兩件事：research-goal 技能檔開頭「由 SLE x.y.z 產生」那一行寫的版號，還有 {ref} 第一行的標題。讀不到就說讀不到，不要猜。"
        # 同一個主題會接著收，不重問，所以沒拿到答案前都沿用它。答錯了，或 30 分鐘還沒結果，才換新主題開新對話
        old = self.saved()
        topic = old.get("asking", "")
        if not topic.startswith(f"sle-deploy-{version}-") or time.time() - old.get("asked_at", 0) > 1800:
            topic = f"sle-deploy-{version}-{secrets.token_hex(3)}"
            self.save(asking=topic, asked_at=time.time())
        with tempfile.TemporaryDirectory(dir=self.store) as tmp:
            (Path(tmp) / "ask.md").write_text(ask, encoding="utf-8")  # --message 收的是檔案路徑
            for _ in range(3):
                out = run(sys.executable, str(cli), "ask", "--topic", topic, "--sites", "chatgpt", "--mention", "SLE:research-goal", "--message", str(Path(tmp) / "ask.md"), "--wait-min", "4", timeout=780)
                res = json.loads([x for x in out.splitlines() if x.startswith("{")][-1])
                if res["status"] != "pending":
                    break
            else:
                raise Stop("檔案已核對，新對話還沒答完。30 分鐘內再跑會接著收，不會重問")
        self.save(asking="")
        if not all(x in res.get("reply_text", "") for x in (version, title)):
            raise Stop(f"檔案已核對，但新對話沒答出 {version} 和「{title}」：{(res.get('reply_text') or res.get('error') or res['status'])[:200]}")
        self.save(tried=version)
        return f"新對話讀到 {version} 和一份參考檔"


def refresh_codex(cmd: list[str] | None = None, limit: float = 90) -> None:
    """叫 Codex 把網頁外掛的副本對齊線上。用它自己的程式介面，不經過模型，不改設定。"""
    exe = shutil.which("codex")
    if not cmd and not exe:
        raise Stop("找不到 codex")
    p = subprocess.Popen(cmd or [exe, "app-server"], cwd=HOME, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", **GROUP)
    timer = threading.Timer(limit, _kill_tree, [p])
    timer.start()
    try:
        for i, (method, params) in enumerate((("initialize", {"clientInfo": {"name": "sle_deploy", "title": "SLE deploy", "version": "1"}}), ("plugin/reconcile", {"reason": "SLE deploy"}))):
            p.stdin.write(json.dumps({"id": i, "method": method, "params": params}) + "\n")
            p.stdin.flush()
            reply = next((x for x in map(json.loads, p.stdout) if x.get("id") == i and "method" not in x), {"error": f"{limit:.0f} 秒內沒有回應，或中途斷線"})
            if "error" in reply:
                raise Stop(f"叫 Codex 更新網頁副本時，{method} 沒成功：{reply['error']}")
            if not i:
                p.stdin.write('{"method": "initialized"}\n')
    except OSError as e:
        raise Stop(f"叫 Codex 更新網頁副本時斷線：{e}") from None
    finally:
        timer.cancel()
        try:  # 說完了，先讓它自己收尾
            p.stdin.close()
            p.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            pass
        _kill_tree(p)


# ---------- 本機那三處 ----------

def verify(host: str, home: Path | None = None) -> str:
    """回空字串就是相符。判準只有 release.py verify 那一份。"""
    try:
        run(sys.executable, "scripts/release.py", "verify", "--level", "all", "--host", host, *(["--home", str(home), "--rev", "HEAD"] if home else []))  # 看備好的那份時帶 --rev，才不會記成已安裝
        return ""
    except Stop as e:
        return str(e)


def recycle(p: Path) -> None:
    if p.exists():
        run("trash", p.as_posix())
        if p.exists():
            raise Stop(f"舊資料夾沒進回收筒：{p}")


def codex_git(version: str) -> Path:
    """Codex 每跑一次外掛的檢查，都先把整個外掛資料夾讀一遍核對指紋，而它安裝時連 .git 也複製。

    2026-12-30 照它的算法量：5353 檔裡有 5177 檔是 .git，讀一遍約 0.5 秒處理器時間，拿掉後 0.02 秒。"""
    return host_roots(version, HOME, HOME)["codex"] / ".git"


def own_copy(git: Path) -> None:
    """安裝處要是連到別處的捷徑（例如連回來源庫），重裝會寫進那裡，拿掉的 .git 也是別人的版本紀錄，都不能動。"""
    if git.resolve() != HOME.resolve() / git.relative_to(HOME):
        raise Stop(f"Codex 的安裝處連到別的地方，不動那裡：{git.parent} 其實在 {git.parent.resolve()}")


def local(host: str, check: bool, version: str) -> str:
    git = codex_git(version) if host == "codex" else None
    if git:
        own_copy(git)
    bad = verify(host)
    if git and git.exists() and not bad:
        if check:
            raise Stop(f"Codex 那份還帶著 .git，每次檢查都要多讀一遍：{git}")
        recycle(git)
        if bad := verify(host):
            raise Stop(f"拿掉 .git 之後核對沒過：{bad}")
        return f"已經是 {version}，拿掉了 .git。{TRUST}"
    if not bad:
        return f"已經是 {version}" + (f"。更新後還沒按過信任的話，{TRUST}" if git else "")  # 上次可能停在提醒之前
    if check:
        raise Stop(bad)
    if host == "claude":
        run("claude", "plugin", "marketplace", "update", "sle")
        run("claude", "plugin", "update", "sle@sle")
    elif host == "codex":
        run("codex", "plugin", "add", "sle@sle")
        own_copy(git)
        recycle(git)
    else:
        swap_agy(version)  # 裡面已經核對過
        return f"更新到 {version}"
    if bad := verify(host):
        raise Stop(f"裝完核對沒過：{bad}")
    return f"更新到 {version}" + (f"。{TRUST}" if git else "")


def swap_agy(version: str, gemini: Path | None = None, check=verify) -> None:
    """先在旁邊備好新版並核對，通過才對調。對調後核對失敗就換回原本那份。備份等新版在正式位置核對過才丟。"""
    g = gemini or HOME / ".gemini"
    live, stage = g / "config/plugins/sle", g / f"sle-stage-{version}"
    if not live.exists() and (spare := sorted(g.glob("sle-prev*"))):  # 上次對調到一半斷了，名稱帶時間，最後一個最新
        spare[-1].rename(live)
    if not live.exists():
        raise Stop(f"原本沒有裝：{live}")
    recycle(stage)
    new = stage / ".gemini/config/plugins/sle"
    new.parent.mkdir(parents=True)
    run(sys.executable, "scripts/stage_gemini_extension.py", str(new))
    if bad := check("agy", stage):
        raise Stop(f"備好的新版核對沒過，舊版還在用：{bad}")
    # 以前留下的備份先不丟。現用那份剛好是壞的時，那可能是唯一好的一份
    prev = g / f"sle-prev-{datetime.now():%Y%m%d-%H%M%S}"
    live.rename(prev)
    try:
        new.rename(live)
        if bad := check("agy", None if gemini is None else gemini.parent):
            try:
                live.rename(new)
            except OSError as e:
                raise Stop(f"對調後核對沒過（{bad}），又換不回去：{e}。原本那份在 {prev}") from None
            raise Stop(f"對調後核對沒過，已換回原本那份：{bad}")
    finally:
        if not live.exists():
            prev.rename(live)
    for p in (*g.glob("sle-prev*"), *g.glob("sle-stage-*")):
        recycle(p)


# ---------- 主流程 ----------

def not_ready() -> str:
    """只部署已經推上去的乾淨版本。"""
    try:
        run("git", "fetch", "-q", "origin", "main")
        if run("git", "status", "--porcelain").strip():
            return "工作夾有沒提交的改動"
        here, there = run("git", "rev-parse", "HEAD", "origin/main").split()
    except Stop as e:
        return str(e)
    return "" if here == there else f"目前版本 {here[:7]} 和遠端主線 {there[:7]} 不同，先整合並推送"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--only", nargs="+", choices=TARGETS, default=TARGETS)
    ap.add_argument("--adopt", nargs="+", choices=tuple(SITE))
    ap.add_argument("--private", action="store_true")
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args(argv)
    if a.self_check:
        return self_check()
    if not a.check and not a.adopt and (why := not_ready()):
        print(f"還不能部署：{why}")
        return 2
    from council_shared import file_lock
    store = HOME / ".sle/deploy"
    store.mkdir(parents=True, exist_ok=True)
    version = json.loads((ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))["version"]
    failed: set[str] = set()
    with file_lock(store / "lock", Stop) as got:
        if not got:
            print("另一個程序正在部署，等它做完再跑")
            return 2
        for key in a.adopt or [t for t in TARGETS if t in a.only]:
            notes: list[str] = []
            build = {"claude-account": lambda live: account_pack(), "chatgpt-sle": sle_pack,
                     "chatgpt-architect": lambda live, n=notes: architect_pack(live, a.private, n)}
            steps = [lambda: local(key, a.check, version)]
            if key in SITE:
                web = Web(key, store, build[key])
                steps = [web.adopt] if a.adopt else [lambda: web.deploy(a.check)]
                if SITE[key][0] == "chatgpt" and not a.adopt:
                    steps.append(lambda: web.mirror(a.check))
                if key == "chatgpt-sle" and not a.check and not a.adopt:
                    steps.append(lambda: web.try_out(version))
            for step in steps:
                try:
                    print(f"[好]   {key}：{step()}", flush=True)
                except Exception as e:  # 一處出錯不影響別處，什麼錯都一樣
                    failed.add(key)
                    print(f"[沒過] {key}：{e if isinstance(e, Stop) else f'{type(e).__name__}: {e}'}", flush=True)
                    if step is steps[0]:  # 線上那份沒更新成，後面不用看。後面幾步彼此無關，一個沒過也照跑
                        break
            for n in notes:
                print(f"       {n}", flush=True)
    rest = [t for t in TARGETS if t not in a.only]
    done = f"{len(failed)} 處沒過" if failed else f"這 {len(a.only)} 處是 {version}" if rest else f"全部都是 {version}（提示詞架構師另有自己的版號）"
    print("全部完成" if a.adopt and not failed else done + (f"，還沒看：{'、'.join(rest)}" if rest and not a.adopt else ""))
    return 1 if failed else 0


# ---------- 離線自檢 ----------

def self_check() -> int:
    """假網站照實測到的行為演：選檔就發布、下載會重排設定區。每條規則都有會紅的反例。"""
    def pack(v: str, body: str = "內容", **more: str) -> Files:
        return {"plugin.json": json.dumps({"name": "sle", "version": v}).encode(),
                "skills/a/SKILL.md": f'---\nname: a\ntools: ["x","y"]\n---\n{body}{v}\n'.encode(), **{k: t.encode() for k, t in more.items()}}

    class Site:
        def __init__(self, files: Files, ids=("p1",)):
            self.files, self.ids, self.pushed, self.after = files, list(ids), 0, lambda s: None

        def __call__(self, op: str, **req) -> dict:
            if op == "find":
                return {"ids": list(self.ids)}
            if op == "pull":
                f = {n: d.replace(b'tools: ["x","y"]', b'tools:\n- "x"\n- "y"') for n, d in self.files.items()}
                write_zip(Path(req["file"]), {**f, GENERATED: b'{"version": "?"}'})
            else:
                self.pushed += 1
                self.files = read_zip(Path(req["file"]))
                self.after(self)
            return {}

    bad: list[str] = []

    def t(name: str, ok: bool) -> None:
        print(("ok  " if ok else "FAIL"), name)
        if not ok:
            bad.append(name)

    def go(site: Site, want: Files, adopt=True, check=False, edit=lambda w: None) -> tuple[str, Site]:
        with tempfile.TemporaryDirectory() as tmp:
            w = Web("chatgpt-sle", Path(tmp), lambda live: want, site, wait=0)
            try:
                if adopt:
                    w.adopt()
                edit(w)
                said = "好 " + w.deploy(check)
                return said if not differ(want, w.now) else f"留給副本比對的不是線上現況（{version_of(w.now)}）", site
            except Stop as e:
                return f"停 {e}", site

    def same(a: str, b: str, name="a.json") -> bool:
        return not differ({name: a.encode()}, {name: b.encode()})
    t("只有寫法不同算相同：JSON 排版與順序、換行", same('{"a":1,"b":2}', '{ "b": 2,\r\n"a": 1}') and same("甲\r\n乙", "甲\n乙", "a.md"))
    t("真的不同要抓到：值、型別、設定區、少檔", not same('{"a":1}', '{"a":2}') and not same('{"a":1}', '{"a":true}') and not same("---\na: 1\n---\n", "---\na: true\n---\n", "a.md")
      and differ({"a": b"", "b": b""}, {"a": b""}) == ["少了 b"])
    old, new = pack("1.0.0"), pack("1.0.1")
    r, s = go(Site(old), new)
    t("正常更新：送一次、讀回相符、編號不變", r.startswith("好 1.0.0 → 1.0.1") and s.pushed == 1 and s.ids == ["p1"])
    r, s = go(Site(new), new)
    t("已經是這一版：不送", "已經是 1.0.1" in r and s.pushed == 0)
    kept: list[bool] = []

    def by_hand(w: Web) -> None:  # 別人先換好了，這裡的基準還是舊的
        w.page.files = new
        real_accept, w.accept = w.accept, lambda *x: (kept.append(True), real_accept(*x))
    go(Site(old), new, edit=by_hand)
    go(Site(old), new, check=True, edit=by_hand)
    t("已經是這一版：部署時補記基準，只看時不寫", kept == [True])
    for ids in ((), ("p1", "p2")):
        r, s = go(Site(old), new, edit=lambda w, i=ids: setattr(w.page, "ids", list(i)))
        t(f"同名 {len(ids)} 個：停，沒送", r.startswith("停") and f"有 {len(ids)} 個" in r and s.pushed == 0)
    r, s = go(Site(old), new, edit=lambda w: setattr(w.page, "ids", ["p9"]))
    t("換成別的外掛：停，沒送", "不是同一個外掛" in r and s.pushed == 0)
    r, s = go(Site(old), new, edit=lambda w: setattr(w.page, "files", pack("1.0.0", "有人改過")))
    t("有人在網頁上改過：停，沒送", "有人在網頁上改過" in r and "skills/a/SKILL.md" in r and s.pushed == 0)
    r, s = go(Site(old), pack("1.0.0", "內容不同"))
    t("內容變了沒升版：停，沒送", "版號沒有比線上高" in r and s.pushed == 0)
    r, s = go(Site({**old, "skills/在用的.md": b"x"}), old)
    t("本庫刪了檔沒升版：說版號，不叫人去網頁刪", "版號沒有比線上高" in r and "刪掉" not in r and s.pushed == 0)
    r, s = go(Site(old), new, adopt=False)
    t("沒有基準：停，沒送", "還沒有基準" in r and s.pushed == 0)
    r, s = go(Site(old), new, check=True)
    t("只看不改：落後要說，沒送", r.startswith("停 線上是 1.0.0") and s.pushed == 0)
    site = Site(old)
    site.after = lambda x: setattr(x, "files", old)
    r, s = go(site, new)
    t("送了讀不回新版：只送一次，說不重送", "不重送" in r and s.pushed == 1)
    gone = {"skills/舊的.md": b"x"}
    site = Site({**old, **gone})
    site.after = lambda x: x.files.update(gone)
    r, s = go(site, new)
    t("網站留著已拿掉的舊檔：說出檔名和怎麼做", "已在線上" in r and "多出 skills/舊的.md" in r)
    r, s = go(Site({**old, **gone}), new, edit=lambda w: setattr(w.page, "files", {**new, **gone}))
    t("舊檔還沒刪又跑一次：不說成有人改過，也不送", "已在線上" in r and s.pushed == 0)
    gone = {"skills/舊的.md": b"---\na: 1\n---\n"}
    for mine in ({"skills/網頁上加的.md": b"y"}, {"skills/舊的.md": b"---\na: 1\n# \xe5\x88\xa5\xe5\x88\xaa\n---\n"}):  # 全新的檔，或只加了一行註解的舊檔
        r, s = go(Site({**old, **gone}), new, edit=lambda w, m=mine: setattr(w.page, "files", {**new, **m}))
        t(f"網頁上多出的 {next(iter(mine))} 不是原來那份：當成有人改過，不叫人刪", "有人在網頁上改過" in r and "刪掉" not in r and s.pushed == 0)
    r, s = go(Site(old), {**new, "plugin.json": b'{"name": "other", "version": "1.0.1"}'})
    t("包裡的外掛名稱不同：停，沒送", "要送的外掛叫 other" in r and s.pushed == 0)

    def twice(w: Web) -> None:
        w.page.after = lambda x: setattr(x, "files", old)
        try:
            w.deploy(False)
        except Stop:
            pass
    r, s = go(Site(old), new, edit=twice)
    t("送達不明後馬上再跑：不送第二次", "可能還在處理" in r and s.pushed == 1)

    def much_later(w: Web) -> None:
        twice(w)
        w.page.after = lambda x: None
        w.save(sent_at=time.time() - RESEND - 1)
    r, s = go(Site(old), new, edit=much_later)
    t("過了時限還是舊版：可以再送", r.startswith("好 1.0.0 → 1.0.1") and s.pushed == 2)

    def newborn(x: Site) -> None:  # 網站沒取代，另外建了一個
        x.files = old
        x.ids.append("p2")
    site = Site(old)
    site.after = newborn
    r, s = go(site, new)
    t("沒取代而是多建一個：先說有兩個", "有 2 個" in r)
    site = Site(old)
    site.after = lambda x: x.ids.append("p2")
    r, s = go(site, new)
    t("換完多出一個同名：說出來", "有 2 個" in r)

    def lost(w: Web) -> None:  # 上次送出後沒讀到就斷了，其實剛剛換好，舊檔還留著，本庫又出了新版
        w.save(sent_at=time.time())
        write_zip(w.baseline("sent"), new)
        w.page.files = {**new, **gone}
    r, s = go(Site({**old, **gone}), pack("1.0.2"), edit=lost)
    t("上次送達不明、其實送到了：不當成有人改過，也不用等", r.startswith("好 1.0.1 → 1.0.2"))

    def stop_at(kind: type[Stop], sent: bool):
        def page(w: Web) -> None:
            site = w.page

            def f(op: str, **req) -> dict:
                if op == "push":
                    if sent:
                        site(op, **req)
                    raise kind("按鈕不見了")
                if op == "pull" and site.pushed:
                    raise Stop("沒登入")
                return site(op, **req)
            w.page = f
        return page
    r, s = go(Site(old), new, edit=stop_at(NotSent, False))
    t("還沒送出就停：直接說，不等也不鎖", r == "停 按鈕不見了")

    def broken(w: Web) -> None:  # 送之前選單打不開
        site = w.page
        stop_at(NotSent, False)(w)
        try:
            w.deploy(False)
        except NotSent:
            pass
        w.page = site

    def late(w: Web) -> None:  # 上一包送達不明又過了時限，這一包沒送成，上一包這時才生效
        write_zip(w.baseline("sent"), new)
        w.save(sent_at=1.0)
        broken(w)
        w.page.files = new
    for how, name in ((lambda w: (lost(w), broken(w)), "剛送到"), (late, "晚一點才生效")):
        r, s = go(Site({**old, **gone}), pack("1.0.2"), edit=how)
        t(f"這一包沒送成、上一包{name}，再跑：不當成有人改過", r.startswith("好 1.0.1 → 1.0.2"))
    r, s = go(Site(old), new, edit=lambda w: (late(w), setattr(w.page, "files", old)))
    t("過了時限重送卻沒送成：馬上可以再試", r.startswith("好 1.0.0 → 1.0.1"))
    r, s = go(Site(old), new, edit=stop_at(Stop, True))
    t("送出後讀不回來：兩個原因都說，不重送", all(x in r for x in ("已送出", "沒登入", "按鈕不見了", "不重送")))

    def boom(x: Site) -> None:
        raise Stop("按鈕不見了")
    site = Site(old)
    site.after = boom
    r, s = go(site, new)
    t("送出那一步報錯但其實送到：讀回為準", r.startswith("好 1.0.0 → 1.0.1") and s.pushed == 1)

    # 叫瀏覽器：前 dead 次連不上，之後才寫結果
    def wake(op: str, dead: int) -> tuple[str, int]:
        global run
        real, tried = run, []

        def fake(*cmd: str, **kw) -> str:
            tried.append(cmd)
            if len(tried) <= dead:
                raise Stop("連不上")
            folder_ = re.search(r"REQ_URI='([^']+)'", cmd[-1])[1]
            next(x for x in Path(tmp).iterdir() if x.as_uri() == folder_).joinpath("res.json").write_text('{"ok": true, "ids": ["p1"]}', encoding="utf-8")
            return ""
        with tempfile.TemporaryDirectory() as tmp:
            try:
                run = fake
                return str(Web("chatgpt-sle", Path(tmp), None, wait=0).page(op).get("ids")), len(tried)
            except Stop as e:
                return f"停 {e}", len(tried)
            finally:
                run = real
    t("瀏覽器沒開著：查看和下載等一下再試一次", wake("find", 0) == ("['p1']", 1) and wake("find", 1) == wake("pull", 1) == ("['p1']", 2))
    t("瀏覽器一直連不上：試兩次就停", wake("find", 9) == ("停 瀏覽器沒有回結果。連不上", 2))
    t("換新版那步連不上：不重試", wake("push", 1) == ("停 瀏覽器沒有回結果。連不上", 1))

    # Codex 裡的網頁副本
    def copy(have: Files | None, check=False, works=True, spare="") -> tuple[str, int]:
        asked: list[int] = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "sle"

            def put(files: Files) -> None:
                shutil.rmtree(root, ignore_errors=True)
                for n, data in files.items():
                    at = root / version_of(files) / n
                    at.parent.mkdir(parents=True, exist_ok=True)
                    at.write_bytes(data)
            if have:
                put(have)
            w = Web("chatgpt-sle", Path(tmp), lambda live: new, Site(new))
            w.now = new
            (root / spare if spare else Path(tmp) / "x").mkdir(parents=True)
            try:
                return "好 " + w.mirror(check, Path(tmp), lambda: (asked.append(1), works and put(new))), len(asked)
            except Stop as e:
                return f"停 {e}", len(asked)
    t("Codex 副本落後或沒有：叫它抓，核對過才算", all(copy(x) == ("好 Codex 裡的網頁副本也是 1.0.1", 1) for x in (old, None)))
    t("Codex 副本已是新版：不叫，旁邊留著舊版夾也算", copy(new) == copy(new, spare="0.9.9") == ("好 Codex 裡的網頁副本也是 1.0.1", 0))
    t("Codex 副本有新版夾但還有更高的：不算", copy(new, spare="1.0.10", works=False)[0].startswith("停 Codex 裡的網頁副本是 1.0.10"))
    t("Codex 副本只看不改：落後要說，不叫它抓", copy(old, check=True) == ("停 Codex 裡的網頁副本是 1.0.0，線上是 1.0.1", 0))
    t("Codex 抓了還是舊的、或版號對但內容不同：沒過", copy(old, works=False)[0].startswith("停") and "skills/a/SKILL.md" in copy({**pack("1.0.1", "別的")}, works=False)[0])
    with tempfile.TemporaryDirectory() as tmp:
        fake, pid = Path(tmp) / "server.py", Path(tmp) / "pid"
        fake.write_text("""import json, os, pathlib, sys, time
pathlib.Path(__file__).with_name("pid").write_text(str(os.getpid()))
if sys.argv[1] == "hang":
    time.sleep(40)
seen = []
for line in sys.stdin:
    m = json.loads(line)
    seen.append(m["method"])
    if m["method"] == "initialize":
        print(json.dumps({"method": "note"}), flush=True)
        print(json.dumps({"id": m["id"], "result": {}}), flush=True)
    if m["method"] == "plugin/reconcile":
        good = seen == ["initialize", "initialized", "plugin/reconcile"] and sys.argv[1] != "bad"
        print(json.dumps({"id": m["id"], **({"result": {}} if good else {"error": "no"})}), flush=True)
        time.sleep(40)  # 答完不肯走
""", encoding="utf-8")
        shell = [sys.executable, "-c", "import subprocess, sys; subprocess.run(sys.argv[1:])", sys.executable, str(fake)]  # 像 codex.CMD 那樣外面包一層

        def ask(how: str, call=lambda how: refresh_codex([*shell, how], limit=3)) -> tuple[str, bool]:
            began = time.monotonic()
            try:
                call(how)
                said = "好"
            except Stop as e:
                said = str(e)
            for _ in range(30):  # 裡面那層也要不在了
                if not _alive(int(pid.read_text())):
                    break
                time.sleep(.1)
            else:
                said += "，還留著程序"
            return said, time.monotonic() - began < 15
        t("叫 Codex 對齊：照順序說話，它答完不走也收得掉", ask("ok") == ("好", True))
        said, quick = ask("bad")
        t("叫 Codex 對齊：它說不行就停", "plugin/reconcile 沒成功：no" in said and quick)
        said, quick = ask("hang")
        t("叫 Codex 對齊：它卡住就到時間停，不會一直等", said.endswith("initialize 沒成功：3 秒內沒有回應，或中途斷線") and quick)
        said, quick = ask("hang", lambda how: run(*shell, how, timeout=2))
        t("一般指令卡住：到時間停，裡面那層也收掉", said.endswith("超過 2 秒沒回應") and quick)

    # 主流程：每一處跑哪幾步、哪一步沒過會怎樣
    def flow(*argv: str, broken: str = "") -> tuple[int, list[str], str]:
        g, did, out = globals(), [], io.StringIO()
        was = {k: g[k] for k in ("HOME", "local", "not_ready")}, {k: getattr(Web, k) for k in ("deploy", "mirror", "try_out")}

        def step(what: str):
            def f(w, arg):
                did.append(f"{w.key} {what}{'（只看）' if arg is True else ''}")
                if broken == what:
                    raise Stop("壞了")
                return "好"
            return f
        with tempfile.TemporaryDirectory() as tmp:
            try:
                g.update(HOME=Path(tmp), not_ready=lambda: "", local=lambda host, check, version: did.append(host) or "好")
                for k in was[1]:
                    setattr(Web, k, step(k))
                with contextlib.redirect_stdout(out):
                    code = main(list(argv))
            finally:
                g.update(was[0])
                for k, f in was[1].items():
                    setattr(Web, k, f)
        return code, did, out.getvalue().strip().splitlines()[-1]
    sle, arch = "chatgpt-sle", "chatgpt-architect"
    code, did, last = flow()
    t("全部部署：每一處和 Codex 副本都做到", code == 0 and last.startswith("全部都是") and did == ["claude", "codex", "agy", "claude-account deploy", f"{sle} deploy", f"{sle} mirror", f"{sle} try_out", f"{arch} deploy", f"{arch} mirror"])
    code, did, last = flow("--check", "--only", sle)
    t("只看一處：副本也看，不問新對話，說出還沒看的", code == 0 and did == [f"{sle} deploy（只看）", f"{sle} mirror（只看）"] and "還沒看：claude、" in last)
    code, did, last = flow("--only", sle, broken="mirror")
    t("副本沒過：新對話照試，只算一處", code == 1 and did[-1] == f"{sle} try_out" and last.startswith("1 處沒過，還沒看"))
    code, did, last = flow("--only", sle, broken="deploy")
    t("線上沒更新成：後面不做", code == 1 and did == [f"{sle} deploy"])

    # Codex 那份不留 .git：裝好就拿掉，之後又出現也抓得到，不必重裝
    with tempfile.TemporaryDirectory() as tmp:
        g, was = globals(), (HOME, run, verify)
        copy, ran = Path(tmp) / ".codex/plugins/cache/sle/sle/1.0.1", []

        def fake(*cmd: str) -> str:
            ran.append(cmd[0])
            if cmd[0] == "codex":
                (copy / ".git").mkdir(parents=True)
            else:
                Path(cmd[1]).rename(Path(tmp) / f"bin{len(ran)}")
            return ""

        def look(check: bool) -> str:
            try:
                return local("codex", check, "1.0.1")
            except Stop as e:
                return f"停 {e}"
        try:
            g.update(HOME=Path(tmp), run=fake, verify=lambda host: "" if copy.exists() else "還沒裝")
            t("Codex：只看不裝", look(True) == "停 還沒裝" and not ran)
            said = look(False)
            t("Codex：裝好就拿掉 .git，提醒重新信任", ran == ["codex", "trash"] and copy.exists() and not (copy / ".git").exists() and TRUST in said)
            t("Codex：已經是這一版就不動，照樣提醒（上次可能停在提醒之前）", TRUST in look(False) and len(ran) == 2)
            (copy / ".git").mkdir()
            t("Codex：又帶著 .git 時只看會說", "還帶著 .git" in look(True) and len(ran) == 2)
            t("Codex：又帶著 .git 時只拿掉，不重裝", TRUST in look(False) and ran[2:] == ["trash"] and copy.exists() and not (copy / ".git").exists())
            (copy / ".git").mkdir()
            g["verify"] = lambda host: "" if (copy / ".git").exists() else "少了檔"
            t("Codex：拿掉 .git 後核對沒過就停", look(False) == "停 拿掉 .git 之後核對沒過：少了檔")
            source = Path(tmp) / "source"
            (source / ".git").mkdir(parents=True)
            copy.rename(Path(tmp) / "old")

            def link(*cmd) -> str:
                ran.append(cmd[0])
                if not copy.exists():
                    if os.name == "nt":
                        import _winapi
                        _winapi.CreateJunction(str(source), str(copy))
                    else:
                        copy.symlink_to(source)
                return ""
            g.update(verify=lambda host: "還沒裝", run=link)
            ran.clear()
            t("Codex：裝出來的是連回來源庫的捷徑，不動來源庫的 .git", "連到別的地方" in look(False) and ran == ["codex"] and (source / ".git").exists())
            for name, first in (("內容相符", ""), ("內容不符", "還沒裝")):
                g["verify"] = lambda host: first
                t(f"Codex：安裝處早就是捷徑，{name}，看和裝都先停，不重裝也不動 .git",
                  all("連到別的地方" in look(check) for check in (True, False)) and ran == ["codex"] and (source / ".git").exists())
        finally:
            g.update(zip(("HOME", "run", "verify"), was))

    # 新對話試用：假的問網頁程式照真的收法，每次照 plan 的下一行回答
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "cli.py").write_text("""import argparse, json, pathlib
p = argparse.ArgumentParser()
p.add_argument("do", choices=["ask"])
p.add_argument("--sites", choices=["chatgpt"], required=True)
p.add_argument("--mention", choices=["SLE:research-goal"], required=True)
for x in ("--topic", "--message", "--wait-min"):
    p.add_argument(x, required=True)
a, d = p.parse_args(), pathlib.Path(__file__).parent
assert "seats.md" in pathlib.Path(a.message).read_text(encoding="utf-8")
with (d / "topics").open("a") as f:
    f.write(a.topic + "\\n")
now, *rest = (d / "plan").read_text(encoding="utf-8").splitlines()
(d / "plan").write_text("\\n".join(rest), encoding="utf-8")
if now == "error":
    raise SystemExit("送出後斷線")
print(json.dumps({"status": now} if now == "pending" else {"status": "ok", "reply_text": now}))
""", encoding="utf-8")
        title = (ROOT / "skills/about/references/seats.md").read_text(encoding="utf-8").splitlines()[0].lstrip("# ")
        (d / "plan").write_text("\n".join([f"1.0.0 {title}", "1.0.1 別的標題", *["pending"] * 4, "error", "error", f"1.0.1 {title}"]), encoding="utf-8")
        (d / "topics").write_text("")
        was = os.environ.get("SLE_WEB_CONSULT")
        os.environ["SLE_WEB_CONSULT"] = str(d / "cli.py")
        said = []
        try:
            for i in range(7):
                w = Web("chatgpt-sle", d, None, Site(new))
                if i == 4:  # 同一題拖過 30 分鐘
                    w.save(asked_at=time.time() - 1801)
                try:
                    said.append(w.try_out("1.0.1"))
                except Stop as e:
                    said.append(f"停 {e}")
        finally:
            os.environ.pop("SLE_WEB_CONSULT") if was is None else os.environ.update(SLE_WEB_CONSULT=was)
        asked = (d / "topics").read_text().split()
    # 依序：答錯版號、答錯標題、等三次沒好、又等一次後斷線、過了 30 分鐘換題又斷線、答對、不再問
    t("新對話答錯版號或標題：沒過，下次開新對話", "沒答出" in said[0] and "沒答出" in said[1] and len(set(asked[:3])) == 3)
    t("新對話還沒答完：用同一題接著收，不重問", "接著收" in said[2] and "斷線" in said[3] and len(set(asked[2:7])) == 1)
    t("新對話同一題拖過 30 分鐘：換新題，斷線也不多問", "斷線" in said[4] and asked[7] != asked[6] and asked[8] == asked[7] and said[5].startswith("新對話讀到 1.0.1"))
    t("新對話答對過：不再問", "之前試過" in said[6] and len(asked) == 9)

    # agy 對調：真的在暫存夾搬資料夾。reject 是哪個位置的新版會被核對打回
    def agy(reject="", at="config/plugins/sle", spare="") -> tuple[str, str, list[str]]:
        global run, recycle
        real = run, recycle
        with tempfile.TemporaryDirectory() as tmp:
            g = Path(tmp) / ".gemini"
            (g / "config/plugins").mkdir(parents=True)
            for where, text in ((at, "舊"), ("sle-prev" if spare else "", spare)):
                if where:
                    (g / where).mkdir()
                    (g / where / "v").write_text(text, encoding="utf-8")

            def fake(*cmd, **kw):
                Path(cmd[-1]).mkdir(parents=True)
                (Path(cmd[-1]) / "v").write_text("新", encoding="utf-8")
                return ""

            def look(host: str, home: Path) -> str:
                where = "現用" if home == Path(tmp) else "備好"
                now = (home / ".gemini/config/plugins/sle/v").read_text(encoding="utf-8")
                return "" if now == "新" and where != reject else f"{where}的不合格"
            run, recycle = fake, lambda p: shutil.rmtree(p, ignore_errors=True)
            try:
                swap_agy("1.0.1", g, look)
                said = "好"
            except Stop as e:
                said = f"停 {e}"
            finally:
                run, recycle = real
            return said, (g / "config/plugins/sle/v").read_text(encoding="utf-8"), sorted(p.name for p in g.iterdir())
    t("agy 正常對調：換新、備份清掉", agy() == ("好", "新", ["config"]))
    said, now, left = agy("備好", spare="更舊")
    t("agy 備好的新版不合格：舊版沒動，上次的備份也還在", "備好的不合格" in said and now == "舊" and "sle-prev" in left)
    said, now, left = agy("現用", spare="唯一好的")
    t("agy 對調後不合格：換回原本那份，以前的備份也還在", "已換回原本那份" in said and now == "舊" and "sle-prev" in left)
    t("agy 對調成功：以前的備份一起清掉", agy(spare="更舊") == ("好", "新", ["config"]))
    t("agy 上次斷在一半：先還原再更新", agy(at="sle-prev")[:2] == ("好", "新"))

    def ready(status: str, heads: str) -> str:
        global run
        real, run = run, lambda *cmd, **kw: status if "status" in cmd else heads
        try:
            return not_ready()
        finally:
            run = real
    t("有沒提交的改動、或和遠端不同：還不能部署", "沒提交" in ready(" M a", "1 1") and "不同" in ready("", "1 2") and not ready("", "1 1"))

    # 要送的內容用真的建包程式產生
    pub = account_pack()
    t("帳號包有技能、沒有壓縮檔、沒有別家宿主的描述檔", "skills/plan/SKILL.md" in pub and not any(n.endswith(".zip") or n in ("plugin.json", GENERATED) for n in pub))
    web = sle_pack({"plugin.json": b'{"extensions": {"k": 1}}'})
    t("網頁版 SLE 沿用線上介面欄位、技能數和本庫相同", json.loads(web["plugin.json"])["extensions"] == {"k": 1}
      and sum(n.endswith("/SKILL.md") for n in web) == len(list(ROOT.glob("skills/*/SKILL.md"))))
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "mine.md").write_text("第一版", encoding="utf-8")
        cfg = d / "web-pack.json"
        cfg.write_text(json.dumps({"out": "o", "files": [{"path": "mine.md", "name": "mine.md", "when": "測試"}]}), encoding="utf-8")
        at = "skills/prompt/references/mine.md"
        first = architect_pack({"plugin.json": b'{"version": "0.0.1"}'}, True, [], cfg)
        (d / "mine.md").write_text("第二版，多了不外送的內容", encoding="utf-8")
        said_: list[str] = []
        t("私人附件預設沿用線上，只提醒", architect_pack(first, False, said_, cfg)[at] == first[at] and "mine.md" in "".join(said_))
        t("加 --private 才換成本機那份", "第二版".encode() in architect_pack(first, True, [], cfg)[at])
        k = "skills/prompt/SKILL.md"
        older = {**first, k: re.sub(rb"SLE \d+\.\d+\.\d+ ", b"SLE 0.0.1 ", first[k])}
        t("架構師沒升版、只差印著的 SLE 版號：不算要更新", older[k] != first[k] and not differ(architect_pack(older, False, [], cfg), older))
        try:
            architect_pack({"plugin.json": b'{"version": "0.0.1"}'}, False, [], cfg)
            t("線上沒有的私人附件：不自動送", False)
        except Stop:
            t("線上沒有的私人附件：不自動送", True)
    node = shutil.which("node")
    p = node and subprocess.run([node, str(Path(__file__).parent / "web_plugin.check.mjs")], capture_output=True, text=True, encoding="utf-8", timeout=60)
    print((p.stdout + p.stderr).strip() if p else "找不到 node")
    t("頁面程式用假網頁跑過", bool(p) and p.returncode == 0)
    print(f"{len(bad)} 項沒過" if bad else "PASS")
    return 1 if bad else 0


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main(sys.argv[1:]))
