"""版號與 manifest 描述的唯一寫入口（取代「五份檔案手動一起改」）。

用法（在 C:/sle 根目錄）：
  python scripts/release.py bump              # 讀 HEAD 的版號 +1，寫齊四份 version 與六處 description
  python scripts/release.py check             # 工作樹：四份版號一致、描述正確、改了可分發檔就必須已升版
  python scripts/release.py check --staged    # 同上但讀 git index（pre-commit hook 用）
  python scripts/release.py check-commit REV  # 重播單一歷史提交：改了可分發檔卻沒升版 → exit 1
  python scripts/release.py install-hook      # 在本 repo 安裝 pre-commit：python scripts/release.py check --staged
  python scripts/release.py --self-check      # 暫存 git repo 故障注入

版號一律從 HEAD 讀再 +1，不沿用 plan 或實作時記下的號碼（2026-11-26 a2417ee／0.8.109 撞號實例）。
變更內容記在 git log，不寫進 manifest description（以前六處各抄 2,011 字的累積更新紀錄）。
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSIONED = (".claude-plugin/plugin.json", ".codex-plugin/plugin.json", "gemini-extension.json", "plugin.json")
MARKETPLACE = ".claude-plugin/marketplace.json"
# 改這些路徑就是改了會分發給宿主的內容；宿主拿版號當快取鍵，沒升版就拉不到（F117）。
DIST_RE = re.compile(r"^(skills|scripts|hooks|prompts|templates|commands|agents)/")
SUMMARY = ("SLE 研發流程外掛：explore → plan → ship，異質雙臂審查（review）、連帶影響掃描（drift-hunt）、"
           "實驗卡（exp）與 .rsx/ 知識資產。各版變更見 git log。")


def describe(version: str) -> str:
    return f"v{version}：{SUMMARY}"


def git(*args: str, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")


def read_json(rel: str, cwd: Path, rev: str | None) -> dict:
    """rev=None 讀工作樹；rev='' 讀 index（`git show :path`）；其他讀該提交。"""
    if rev is None:
        return json.loads((cwd / rel).read_text(encoding="utf-8"))
    r = git("show", f"{rev}:{rel}", cwd=cwd)
    if r.returncode != 0:
        raise SystemExit(f"[release] 讀不到 {rev or 'index'}:{rel}：{r.stderr.strip()}")
    return json.loads(r.stdout)


def vtuple(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split("."))


def descriptions(rel: str, data: dict) -> list[str]:
    if rel == MARKETPLACE:
        return [data["description"]] + [p["description"] for p in data["plugins"]]
    return [data["description"]]


def bump(cwd: Path = ROOT) -> str:
    head = read_json(VERSIONED[0], cwd, "HEAD")["version"]
    major, minor, patch = vtuple(head)
    new = f"{major}.{minor}.{patch + 1}"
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
        out.append(f"四份版號不一致：{versions}")
    version = versions[VERSIONED[0]]
    for rel in VERSIONED + (MARKETPLACE,):
        for d in descriptions(rel, read_json(rel, cwd, src)):
            if d != describe(version):
                out.append(f"{rel} 的 description 不是 release.py 生成的值（請跑 `python scripts/release.py bump`）")
                break
    diff = git("diff", "--cached" if staged else "HEAD", "--name-only", cwd=cwd).stdout.split()
    if not staged:
        diff += git("ls-files", "--others", "--exclude-standard", cwd=cwd).stdout.split()
    changed = [f for f in diff if DIST_RE.match(f)]
    head_r = git("show", f"HEAD:{VERSIONED[0]}", cwd=cwd)
    if changed and head_r.returncode == 0:
        head = json.loads(head_r.stdout)["version"]
        if vtuple(version) <= vtuple(head):
            out.append(f"改了可分發檔（{', '.join(changed[:5])}…）但版號 {version} 未高於 HEAD 的 {head}："
                       "跑 `python scripts/release.py bump`")
    return out


def check_commit(rev: str, cwd: Path = ROOT) -> list[str]:
    files = git("show", "--name-only", "--format=", rev, cwd=cwd).stdout.split()
    changed = [f for f in files if DIST_RE.match(f)]
    if not changed or git("rev-parse", "--verify", "-q", f"{rev}^", cwd=cwd).returncode != 0:
        return []
    try:
        now, before = (read_json(VERSIONED[0], cwd, r)["version"] for r in (rev, f"{rev}^"))
    except SystemExit:
        return []
    return [f"{rev[:7]} 改了 {len(changed)} 個可分發檔但版號停在 {now}"] if now == before else []


HOOK = "#!/bin/sh\n# 由 scripts/release.py install-hook 安裝\nexec python scripts/release.py check --staged\n"


def install_hook(cwd: Path = ROOT) -> Path:
    hooks = Path(git("rev-parse", "--git-path", "hooks", cwd=cwd).stdout.strip())
    hook = (cwd / hooks / "pre-commit") if not hooks.is_absolute() else hooks / "pre-commit"
    if hook.exists() and hook.read_text(encoding="utf-8") != HOOK:
        raise SystemExit(f"[release] {hook} 已有別的內容，不覆蓋；請手動合併")
    hook.write_text(HOOK, encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    return hook


def self_check() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        g = lambda *a: git(*a, cwd=repo)  # noqa: E731
        g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
        (repo / ".claude-plugin").mkdir(); (repo / ".codex-plugin").mkdir(); (repo / "skills").mkdir()
        for rel in VERSIONED:
            (repo / rel).write_text(json.dumps({"name": "sle", "version": "0.1.0", "description": describe("0.1.0")}), encoding="utf-8")
        (repo / MARKETPLACE).write_text(json.dumps({"description": describe("0.1.0"), "plugins": [{"description": describe("0.1.0")}]}), encoding="utf-8")
        (repo / "skills/a.md").write_text("a", encoding="utf-8")
        g("add", "-A"); g("commit", "-q", "-m", "init")
        assert problems(repo) == [], f"S1：乾淨基線不該報錯：{problems(repo)}"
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
        # S5 單份失同步
        d = json.loads((repo / VERSIONED[2]).read_text(encoding="utf-8")); d["version"] = "0.1.1"
        (repo / VERSIONED[2]).write_text(json.dumps(d), encoding="utf-8")
        assert any("不一致" in p for p in problems(repo)), "S5：四份版號不一致必須擋"
        bump(repo)
        # S6 marketplace 內層描述漂移（上一版真實漏改過 plugins[0]）
        d = json.loads((repo / MARKETPLACE).read_text(encoding="utf-8")); d["plugins"][0]["description"] = "v0.1.1：舊"
        (repo / MARKETPLACE).write_text(json.dumps(d), encoding="utf-8")
        assert any("description" in p for p in problems(repo)), "S6：marketplace plugins[0] 描述漂移必須擋"
        bump(repo)
        # S7 pre-commit 實際擋下：未升版的分發檔提交被拒、升版後放行；--only 路徑提交也走同一道
        (repo / "scripts").mkdir()
        (repo / "scripts/release.py").write_text(Path(__file__).read_text(encoding="utf-8"), encoding="utf-8")
        g("add", "--", "scripts/release.py", *VERSIONED, MARKETPLACE)
        g("commit", "-q", "-m", "release", "--no-verify")
        install_hook(repo)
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


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd = argv[0]
    if cmd == "--self-check":
        self_check()
        return 0
    if cmd == "bump":
        print(f"[release] 版號 → {bump()}（四份 version 與六處 description 已寫齊）")
        return 0
    if cmd == "check":
        errs = problems(staged="--staged" in argv)
        for e in errs:
            print(f"[release] {e}", file=sys.stderr)
        return 1 if errs else 0
    if cmd == "check-commit" and len(argv) == 2:
        errs = check_commit(argv[1])
        for e in errs:
            print(f"[release] {e}")
        return 1 if errs else 0
    if cmd == "install-hook":
        print(f"[release] 已安裝 {install_hook()}")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
