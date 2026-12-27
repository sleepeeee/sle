"""在暫存副本驗證整批建包、重建與失敗保護，再核對倉庫裡的安裝包沒有過期、內容變了有升版號。"""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch
import zipfile

base = Path(__file__).resolve().parents[1]
holder = tempfile.TemporaryDirectory(prefix="companions-test-", ignore_cleanup_errors=True)
top = Path(holder.name).resolve()
repo, home, temp = top / "repo", top / "home", top / "temp"
temp.mkdir()
env = os.environ | dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(temp))      # 建包留下的暫存夾也一起清掉
copy = repo / "companions"
for part in ("companions/source", "skills", ".claude-plugin", "scripts"):
    shutil.copytree(base.parent / part, repo / part)
(copy / "tests").mkdir()
shutil.copy2(base / "tests/check-goal-format.py", copy / "tests")
shutil.copy2(base / "build.py", copy)
out = copy / "exports"


def build(*args) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run([sys.executable, "-X", "utf8", "build.py", *map(str, args)], cwd=copy, env=env, capture_output=True)


def snapshot() -> dict[Path, bytes]:
    return {p: hashlib.sha256(p.read_bytes()).digest() for p in out.iterdir()}


for directory in (out, copy / "staging"):
    directory.mkdir()
    (directory / "keep.txt").write_bytes(b"keep")
for _ in range(2):
    build().check_returncode()
    rows = json.loads((out / "MANIFEST.json").read_bytes())
    before, hashes = globals().get("hashes"), snapshot()
    assert before in (None, hashes), "內容沒變，重建的包也不能變"
    assert len(rows) == len(list(out.glob("*.zip"))) == 19
    assert all(hashes[out / r["file"]].hex() == r["sha256"] for r in rows)
    assert all((d / "keep.txt").read_bytes() == b"keep" for d in (out, copy / "staging"))

builder = runpy.run_path(str(copy / "build.py"))
work = copy / "retry"
batch = work / "exports"
work.mkdir()
builder["build"](work, batch)
rename = Path.rename
failure = OSError("模擬搬移清單失敗")
injected = False


def fail_once(src: Path, dest: Path) -> Path:
    global injected
    if src == batch / "MANIFEST.json" and not injected:
        injected = True
        assert (work / "previous/MANIFEST.json").is_file()
        assert len(list(out.glob("*.zip"))) == 19
        raise failure
    return rename(src, dest)


with patch.object(Path, "rename", fail_once):
    try:
        builder["publish"](batch, out)
    except OSError as exc:
        assert exc is failure
    else:
        raise AssertionError("發布應回報搬移失敗")
assert snapshot() == hashes
assert not any((work / "previous").iterdir())
assert len(list(batch.glob("*.zip"))) == 19

bad = copy / "source/productivity-toolkit/bad.md"
bad.write_bytes(b"[missing](missing.md)")
assert b"missing packaged reference" in build().stderr
assert snapshot() == hashes
assert (copy / "staging/keep.txt").read_bytes() == b"keep"
bad.unlink()

# 提示詞架構師：兩個技能，字數檢查程式在包裡能跑，包外的連結只留文字
with zipfile.ZipFile(next(out.glob("prompt-architect-*-claude.zip"))) as z:
    pack = repo / "pack"
    z.extractall(pack)
assert sorted(p.parent.name for p in pack.glob("skills/*/SKILL.md")) == ["prompt", "research-goal"]
goal = (pack / "skills/research-goal/SKILL.md").read_text(encoding="utf-8")
assert "](../prompt/references/design-method.md)" in goal and "seats.md)" not in goal and "只在電腦上的 SLE 有" in goal
subprocess.run([sys.executable, "scripts/check-goal-format.py", "SKILL.md"], cwd=pack / "skills/research-goal", check=True, capture_output=True)

# 網頁包：私人檔只進倉庫外的那一份；公開包遇到私人內容要停
home.mkdir()
private = "https://docs.google.com/document/d/abcdefghijklmnop"
(home / "plm.md").write_text("# 章程摘要\n[紀錄](log.md)\n" + private, encoding="utf-8")
(home / "policy.json").write_text(json.dumps({"history": {"doc_url": private}}), encoding="utf-8")
config = home / "web-pack.json"
config.write_text(json.dumps({"out": str(home / "out"), "files": [{"path": str(home / "plm.md"), "name": "plm.md", "when": "某研究線"}]}), encoding="utf-8")
r = build("--web", config)
assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
version = json.loads((copy / "source/prompt-architect/plugin.json").read_bytes())["version"]
web = home / "out" / version / "prompt-architect/skills"
plm = (web / "prompt/references/plm.md").read_text(encoding="utf-8")
assert private in plm and "紀錄" in plm and "log.md" not in plm
assert "](../prompt/references/plm.md)" in (web / "research-goal/SKILL.md").read_text(encoding="utf-8") and private in (web / "prompt/SKILL.md").read_text(encoding="utf-8")
assert build("--web", config).returncode, "同一個版號不能悄悄蓋掉"
manifest = copy / "source/prompt-architect/plugin.json"
original = manifest.read_bytes()
manifest.write_bytes(original.replace(version.encode(), b"99.0.0"))
build("--web", config).check_returncode()                                  # 下一次改版要能直接再產生
assert (home / "out/99.0.0/prompt-architect/plugin.json").is_file() and web.is_dir()
manifest.write_bytes(original)
# 設計時要查的定義包裡要有，公開正本混進私人內容時網頁包也要停
run = (web / "prompt/references/research-run.md").read_text(encoding="utf-8")
assert "不可判定" in run and "](../prompt/references/research-run.md)" in (web / "research-goal/SKILL.md").read_text(encoding="utf-8")
skill = repo / "skills/prompt/SKILL.md"
clean = skill.read_bytes()
skill.write_bytes(clean + private.encode())
manifest.write_bytes(original.replace(version.encode(), b"99.0.1"))
assert b"private Google Docs ID" in build("--web", config).stderr and not (home / "out/99.0.1").exists()
skill.write_bytes(clean)
manifest.write_bytes(original)

# 從網頁包裡檢查真的 Goal：合格的過，太長、固定句被改、少資源句、完成條件沒寫收場的都要擋
checker = [sys.executable, "-X", "utf8", "scripts/check-goal-format.py", "SKILL.md"]
fixed = subprocess.run([*checker, "--print-fixed"], cwd=web / "research-goal", check=True, capture_output=True).stdout.decode("utf-8").replace("\r\n", "\n").strip()
resource = re.search(r"寫一句「(本 goal 不授權額外付費；[^」]+)」", (web / "research-goal/SKILL.md").read_text(encoding="utf-8")).group(1)
goal = f"/goal 逐題說明終態與證據，做完「收場」才算完成。\n背景。\n{resource}\n題 1：找反例。\n{fixed}"
for text, ok in ((goal, True), (goal.replace("背景。", "背" * 4000), False), (goal.replace("資格只看四件證據", "資格看席次"), False), (goal.replace(resource, ""), False), (goal.replace("，做完「收場」才算完成", ""), False)):
    (home / "goal.txt").write_text(text, encoding="utf-8")
    assert (subprocess.run([*checker, str(home / "goal.txt")], cwd=web / "research-goal", capture_output=True).returncode == 0) is ok, text[:40]
assert "寫入設定 `ask`" in (web / "prompt/SKILL.md").read_text(encoding="utf-8"), "沒設定就是先問"


def refuse(name: str, text: str, reason: str) -> None:
    """換一個壞設定，要拒絕、不留半份，使用者原本的檔也不能動。"""
    (home / "bad.md").write_text(text, encoding="utf-8")
    config.write_text(json.dumps({"out": str(home / "out2"), "files": [{"path": str(home / "bad.md"), "name": n, "when": "某研究線"} for n in name.split("|")]}), encoding="utf-8")
    r = build("--web", config)
    assert r.returncode and reason in r.stderr.decode("utf-8", "replace"), (name, r.stderr.decode("utf-8", "replace"))
    assert not (home / "out2").exists() or not any((home / "out2").iterdir())


(home / "victim.md").write_text("使用者原本的檔", encoding="utf-8")
for name in (str(home / "victim.md"), "../../../../../victim.md", "a.txt", "a.md|A.md"):
    refuse(name, "x", "私人檔名")
refuse("design-method.md", "x", "同名")
refuse("a.md", "token ghp_" + "a1" * 15, "credential")
for text in ("password: hunter2hunter2", 'password: "p@ssword123"', "AKIA" + "A1" * 8, "hf_" + "a1" * 15):
    refuse("a.md", text, "credential")
assert (home / "victim.md").read_text(encoding="utf-8") == "使用者原本的檔"
(home / "project/.git").mkdir(parents=True)
(home / "project/.git/HEAD").write_bytes(b"ref: refs/heads/main")
config.write_text(json.dumps({"out": str(home / "project/pack"), "files": []}), encoding="utf-8")
assert "git 專案".encode() in build("--web", config).stderr and not (home / "project/pack").exists()
config.write_text(json.dumps({"out": str(repo / "leak"), "files": []}), encoding="utf-8")
assert "公開倉庫".encode() in build("--web", config).stderr and not (repo / "leak").exists()
# 版號資料夾是連到別的 git 專案的連結，或版號被寫成路徑，都不能寫過去
(home / "linked").mkdir()
if sys.platform == "win32":
    import _winapi
    _winapi.CreateJunction(str(home / "project"), str(home / "linked" / version))
else:
    (home / "linked" / version).symlink_to(home / "project", target_is_directory=True)
config.write_text(json.dumps({"out": str(home / "linked"), "files": []}), encoding="utf-8")
assert "git 專案".encode() in build("--web", config).stderr and not (home / "project/prompt-architect").exists()
manifest.write_bytes(original.replace(version.encode(), b"../project"))
assert "版號格式".encode() in build("--web", config).stderr and not (home / "project/prompt-architect").exists()
manifest.write_bytes(original)
# 反過來，輸出夾在 git 專案裡、版號資料夾連到外面，也不行，因為暫存檔會先寫在輸出夾
(home / "outside").mkdir()
if sys.platform == "win32":
    _winapi.CreateJunction(str(home / "outside"), str(home / "project" / version))
else:
    (home / "project" / version).symlink_to(home / "outside", target_is_directory=True)
config.write_text(json.dumps({"out": str(home / "project"), "files": []}), encoding="utf-8")
assert "git 專案".encode() in build("--web", config).stderr and not any((home / "outside").iterdir())
# 相對路徑從設定檔的位置算，沒設定歷史文件也能產生
(home / "policy.json").write_text('{"history": null}', encoding="utf-8")
config.write_text(json.dumps({"out": "rel", "files": []}), encoding="utf-8")
build("--web", config).check_returncode()
assert (home / "rel" / version / "prompt-architect/plugin.json").is_file()
# 包裡的程式也要掃
checker_src = repo / "companions/tests/check-goal-format.py"
clean = checker_src.read_bytes()
checker_src.write_bytes(clean + b"\n# password = 'example-secret-password'\n")
assert b"credential" in build().stderr
checker_src.write_bytes(clean)
# 研究線名稱夾在中文字裡也要抓到
history = repo / "skills/prompt/references/history.md"
clean = history.read_bytes()
for text, reason in (("做PLM影像的研究", "research-line name"), ("用KMC模擬", "research-line name"), ("SiC蝕刻坑", "research-line name"),
                     ("/home/someone/private", "使用者資料夾"), ("person@lab.example.org", "帳號"), ("C:/.sle/web-pack.json", "absolute local path")):
    history.write_bytes(clean + text.encode())
    assert reason.encode() in build().stderr, text
history.write_bytes(clean)
# 公開的訪談包寫使用者的文件前要先問
with zipfile.ZipFile(next(out.glob("gemini-grilling-*.zip"))) as z:
    text = z.read("SKILL.md").decode("utf-8")
assert "先問一次" in text and "不另建文件" in text and "標題 1" in text and "preauthorized" not in text
# 只裝一般提示詞那個技能時，不要連整套研究規則一起載入
with zipfile.ZipFile(next(out.glob("gemini-prompt-*.zip"))) as z:
    text = z.read("SKILL.md").decode("utf-8")
assert "trust-goal" not in text and "四件都有才叫確認" not in text and "怎麼寫" in text and "怎麼存" in text
with (repo / "skills/prompt/references/history.md").open("a", encoding="utf-8") as f:
    f.write(private)
assert b"private Google Docs ID" in build().stderr
assert snapshot() == hashes


HEADER = re.compile("(?m)^> 由 SLE [0-9.]+ 產生".encode())      # 包頭的 SLE 版號不算內容，正文提到的版號算


def members(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: HEADER.sub(b"", z.read(n).replace(b"\r\n", b"\n")) for n in z.namelist()}


def git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *args], cwd=root, capture_output=True)


def unbumped(root: Path, shipped: dict) -> list[str]:
    """和已發布的上一版比，檔名（版號）相同、內容卻變了的。找不到上一版就報錯，不當成通過。"""
    def rev(ref: str) -> str:
        return git(root, "rev-parse", "--verify", "--quiet", ref + "^{commit}").stdout.decode().strip()

    head, mains = rev("HEAD"), {rev("refs/heads/main"), rev("refs/remotes/origin/main")} - {""}
    bases = mains - {head}
    if head in mains or not bases:      # 就在主線上：和目前這筆、上次動到安裝包之前發布的那一版比
        touched = git(root, "log", "-1", "--format=%H", "HEAD", "--", "companions/exports").stdout.decode().strip()
        # 找的是發布過的版本，不是前一筆提交：審後修補是受審、修補兩筆，中間那筆沒有發布過
        released = git(root, "log", "-1", "--format=%H", touched + "^", "--", ".claude-plugin/plugin.json").stdout.decode().strip()
        bases |= {head, released}
    assert all(bases), "找不到上一版，沒辦法檢查有沒有升版號"
    bad = set()
    for base in bases:
        listed = git(root, "ls-tree", "-r", "--name-only", base, "--", "companions/exports/")
        listed.check_returncode()
        for name in (n.rsplit("/", 1)[-1] for n in listed.stdout.decode().splitlines()):
            if name in shipped:
                old = git(root, "show", f"{base}:companions/exports/{name}")
                old.check_returncode()
                bad |= {name} if members(old.stdout) != shipped[name] else set()
    return sorted(bad)


# 沒升版號的檢查本身：在主線上、在別的分支（只有遠端主線），都要抓得到
def pack(text: str) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("SKILL.md", text)
    return data.getvalue()


lab = top / "lab"
(lab / "companions/exports").mkdir(parents=True)
(lab / ".claude-plugin").mkdir()
releases = 0


def commit(name: str, text: str, release: bool = True) -> dict:
    global releases
    (lab / "companions/exports" / name).write_bytes(pack(text))
    if release:
        releases += 1
        (lab / ".claude-plugin/plugin.json").write_text(str(releases), encoding="utf-8")
    git(lab, "add", "-A").check_returncode()
    git(lab, "-c", "user.name=t", "-c", "user.email=t", "commit", "-qm", "x", "--no-verify").check_returncode()
    return {name: members(pack(text))}


git(lab, "init", "-qb", "main").check_returncode()
first = commit("a-1.0.0.zip", "> 由 SLE 1.0 產生。甲")
try:
    unbumped(lab, first)
except AssertionError:
    pass
else:
    raise AssertionError("沒有上一版時要報錯")
same = commit("a-1.0.0.zip", "> 由 SLE 1.1 產生。甲")
assert unbumped(lab, same) == [], "只有包頭的 SLE 版號不同不算改內容"
changed = commit("a-1.0.0.zip", "> 由 SLE 1.1 產生。只支援 SLE 1.1")
assert unbumped(lab, changed) == ["a-1.0.0.zip"], "在主線上也要抓到"
git(lab, "-c", "user.name=t", "-c", "user.email=t", "commit", "-qm", "只補 SLE 版號", "--allow-empty", "--no-verify").check_returncode()
assert unbumped(lab, changed) == ["a-1.0.0.zip"], "後面多一筆沒動安裝包的提交，也要抓到"
git(lab, "checkout", "-q", "--detach").check_returncode()
git(lab, "update-ref", "refs/remotes/origin/main", "HEAD~2").check_returncode()
git(lab, "branch", "-D", "main").check_returncode()
assert unbumped(lab, changed) == ["a-1.0.0.zip"], "只有遠端主線時也要抓到"
assert unbumped(lab, commit("a-1.0.1.zip", "乙")) == []
git(lab, "checkout", "-qB", "main").check_returncode()
git(lab, "update-ref", "-d", "refs/remotes/origin/main").check_returncode()
commit("a-1.0.2.zip", "受審版", release=False)
assert unbumped(lab, commit("a-1.0.2.zip", "修補版")) == [], "同一次發布裡的受審、修補兩筆，不算改了內容沒升版"
assert unbumped(lab, commit("a-1.0.2.zip", "發布後又改")) == ["a-1.0.2.zip"], "發布過的版號再改內容，要抓到"

# 倉庫裡的安裝包：和原始檔重建的一樣，清單對得上，改了內容有升版號
fresh = {p.name: members(p.read_bytes()) for p in out.glob("*.zip")}
shipped = {p.name: members(p.read_bytes()) for p in (base / "exports").glob("*.zip")}
stale = sorted(n for n in fresh.keys() | shipped.keys() if fresh.get(n) != shipped.get(n))
assert not stale, f"安裝包和原始檔不一致，跑 python companions/build.py 重建：{stale}"
listed = {r["file"]: r["sha256"] for r in json.loads((base / "exports/MANIFEST.json").read_bytes())}
assert listed == {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (base / "exports").glob("*.zip")}, "MANIFEST.json 和安裝包對不上"
assert all(h in (base / "exports/FILE-LIST.md").read_text(encoding="utf-8") for h in listed.values()), "FILE-LIST.md 和安裝包對不上"
assert not (bad := unbumped(base.parent, shipped)), f"內容變了要升 plugin.json 的版號：{bad}"
print("PASS")
