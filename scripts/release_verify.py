"""release.py 的 verify／status／l3／record-live 實作（L1 產物驗證、L2 本地載入驗證皆免費）。

狀態分五段、分開記錄在 <git common dir>/sle-release-state.json（各 worktree 共用、不進版控）：
  已提交（git，即時算）／遠端同步（本地 origin/main 是否含此提交，不連網）／
  已安裝（L1，逐宿主）／安裝結構核驗（L2，逐宿主：查安裝目錄的檔與 hash，宿主真的載入要靠 L3）／
  已實呼（L3，只接受使用者授權後登記的證據）。
部分宿主失敗不影響其他宿主的記錄；`verify --retry-failed` 只重跑尚未通過的宿主。
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

import release as R
from stage_gemini_extension import excluded, stage

# shortcut: 狀態檔讀改寫無鎖（並行 verify 可能互蓋，原子 replace 只保證不留半截檔）；真的並行用時加 msvcrt/fcntl 鎖。
# 放 git common dir：所有 worktree 共用一份（不受 .gitignore／清理 worktree 影響），不進版控
STATE = Path(R.git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=R.ROOT).stdout.strip() or R.ROOT / ".git") / "sle-release-state.json"
HOSTS = ("claude", "codex", "agy")
TOP_FILES = R.VERSIONED + (R.MARKETPLACE, "hooks.json")
# 該宿主安裝副本裡某檔內容 = 來源的哪個檔（目前沒有宿主需要覆寫：AGY staging 只是複製來源）
OVERRIDES: dict[str, dict[str, str]] = {}
HOOK_EVENTS = {"PreToolUse", "PostToolUse", "SessionStart", "Stop", "UserPromptSubmit", "PreCompact", "PreInvocation"}
_W = ("Write", "Edit", "MultiEdit", "apply_patch")
_AW = ("write_file", "write_to_file", "replace_file_content", "multi_replace_file_content")
# 每個鉤子腳本在各事件至少要涵蓋的工具（matcher 以 | 分隔；多了可以，少了就判紅）
_SHARED = (("PreToolUse", "kb_hooks.py", ("AskUserQuestion", *_W)),
           ("PreToolUse", "pre_tool_use_notes_guard.py", ("Read",)),
           ("SessionStart", "kb_hooks.py", ("startup", "resume", "clear", "compact")))
HOOK_MATCHERS = {
    "claude": (("PostToolUse", "kb_hooks.py", ("Grep", "Bash", "PowerShell", *_W, "AskUserQuestion", "ExitPlanMode")), *_SHARED),
    "codex": (("PostToolUse", "kb_hooks.py", _W), ("PostToolUse", "hooks/codex_search_service.py", ("Bash", "PowerShell", "shell", "exec_command", "apply_patch")), *_SHARED),
    "agy": (("PostToolUse", "kb_hooks.py", ("run_command", "grep_search", *_AW)),),
}
SRC_EXT = (".py", ".md", ".json", ".sh", ".ps1", ".bat", ".cmd", ".js", ".mjs", ".toml", ".yaml", ".yml")  # 比對時副檔名轉小寫
SKIP_DIRS = ("__pycache__", ".ruff_cache", ".pytest_cache", ".mypy_cache", "node_modules", ".git", ".sle")  # .sle＝宿主複製時帶進來的發布狀態檔，不是原始碼
LIVE_SCOPES = ("council-route", "host-skill-load", "host-workflow")  # 實呼證據的範圍，status 逐宿主顯示；council-route 的證據來自 `python scripts/seats.py --live-arm --cwd C:/sle_speace`
JUNK_TOP = (".claude", ".vscode", ".codex", ".agents", ".playwright-mcp", ".rsx")
# 需要實呼才知道有沒有壞的變更（模型路由、council 派發與權限、宿主整合）；其餘本地驗證已足夠
L3_RE = re.compile(r"^(scripts/sle_policy(?:\.py|_defaults\.json)$|agents/|scripts/gen_codex_agents\.py|scripts/council[^/]*\.(py|json)|scripts/seats[^/]*|prompts/|hooks/|skills/about/references/(council[^/]*|seats)\.md|hooks\.json|\.agents/plugins/marketplace\.json)")
# 技能的長度契約（數字正本在 openspec specs 的 sle-research-run／sle-rigor／sle-research-goal）；全文＝反膨脹上限，前綴／段＝自動補回窗內的關鍵規則
LENGTH_CONTRACTS: dict[str, dict] = {
    "research-run": {"full_max": 12500, "critical_prefix_heading": "審查與路線關閉", "critical_prefix_max": 8000},
    "rigor": {"full_max": 2500, "section_heading": "核心", "section_max": 1200},
    "research-goal": {"fixed_block_max": 1200},
}


def host_roots(version: str, home: Path, local: Path) -> dict[str, Path]:
    return {
        "claude": home / ".claude/plugins/cache/sle/sle" / version,
        "codex": home / ".codex/plugins/cache/sle/sle" / version,
        "agy": home / ".gemini/config/plugins/sle",
    }


MCP_FILE = ".mcp.json"


def source_files(cwd: Path, rev: str = "HEAD", install_root: Path | None = None, host: str | None = None) -> list[str]:
    """L1 逐檔比對要看的來源檔清單。

    來源清單讀不出來就丟例外：把「查不了」當成「來源裡沒這些檔」，L1 會綠給你看（第 8 輪審查 R8-M03）。

    `install_root` 給定時一併納入 `.mcp.json`（第 8 輪審查 R8-M07）：它過去既不在逐檔清單
    （不在 DIST_RE、也不在 TOP_FILES），又被 extra 檢查的「來源有追蹤就不算夾帶」放過，
    於是來源與安裝副本內容不同時沒有任何一關會紅。只對「來源有追蹤、安裝處也確實有這顆檔」的宿主比內容，
    不安裝它的宿主（安裝處沒有）照樣跳過，不誤殺。

    shortcut: 缺檔判定分兩種規則，上限只在第二種。第一種（`DIST_RE` 與 `TOP_FILES`）以**來源清單**為準，
    安裝副本缺了会被 `l1` 列進 `missing`（第 10 輪審查 R10-m02 指正：這句話過去被写成整個 L1 的上限，
    實際低估了現有關卡）。第二種是 `.mcp.json`：只在「來源有追蹤**且**安裝處確實有」時比內容，
    因此該宿主整顆缺掉時不會紅。「該宿主本來就該有這顆檔」目前無從判定（第 9 輪審查 R9-M04 前半要的
    是每宿主一份 required／optional／forbidden 產物契約）；要升級時先有那份可查證的部署契約，
    再由它決定缺檔該不該紅。
    """
    names, err = R.gz_ok("ls-tree", "-r", "--name-only", rev, cwd=cwd)
    if err:
        raise RuntimeError(f"{err}；讀不出來源清單就不做 L1 判定")
    out = [n for n in names if R.DIST_RE.match(n) or n in TOP_FILES]
    if host == "agy":
        out = [n for n in out if not any(excluded(part) for part in Path(n).parts)]
    if host in ("claude", "codex"):
        try:
            source_version = R.read_json(R.VERSIONED[0], cwd, rev)["version"]
        except (OSError, ValueError, KeyError, SystemExit) as e:
            raise RuntimeError(f"讀取來源版號失敗，無法判定 Codex catalog 是否為必要檔：{e}") from e
        if R.CODEX_MARKETPLACE in names or R.vtuple(source_version) >= R.vtuple("0.9.33"):
            out.append(R.CODEX_MARKETPLACE)
    if install_root is not None and MCP_FILE in names and R.read_install_file(install_root, MCP_FILE)[0] != "missing":
        out.append(MCP_FILE)
    return sorted(out)


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def l1(host: str, root: Path, cwd: Path, version: str, rev: str = "HEAD") -> dict:
    """逐檔 hash：缺檔、內容不同、版本不符、頂層夾帶本機殘留。換行差異另列（不算失敗）。"""
    res = {"missing": [], "diff": [], "eol_only": [], "junk": [], "extra": [], "files": 0}
    if not root.is_dir():
        return {"status": "absent", **res, "detail": f"{root} 不存在"}
    over = OVERRIDES.get(host, {})
    inst_v = None
    catalog_ok = False
    try:
        wanted = source_files(cwd, rev, install_root=root, host=host)
    except RuntimeError as e:
        return {"status": "fail", **res, "detail": str(e)}
    for rel in wanted:
        src, serr = R.git_blob(cwd, f"{rev}:{over.get(rel, rel)}")
        if serr:  # 來源讀不了是「查不了」，不是「這個宿主不需要這個檔」——兩者必須分開（第 8 輪審查 R8-M03）
            res["diff"].append(rel)
            res.setdefault("unreadable", []).append(f"{rel}：{serr}")
            continue
        res["files"] += 1
        if src is None:
            # 清單是同一個 rev 的 `git ls-tree` 讀出來的，它列了這顆檔卻 cat-file 不到＝自相矛盾，
            # 靜默跳過等於把「來源自己列出的檔」從驗收範圍裡弄丢（第 9 輪審查 R9-M04 後半）。
            res["diff"].append(rel)
            res.setdefault("unreadable", []).append(f"{rel}：來源清單列了它，但 {rev[:7]} 裡 cat-file 不到")
            continue
        status, got, reason = R.read_install_file(root, rel)
        if status == "missing":
            res["missing"].append(rel)
            continue
        if status != "ok":
            res["diff"].append(rel)
            res.setdefault("unreadable", []).append(f"{rel}：{status} {reason}")
            continue
        if rel == R.CODEX_MARKETPLACE:
            catalog_ok = True
        if rel == R.VERSIONED[0]:
            try:
                inst_v = json.loads(got.decode("utf-8"))["version"]
            except (ValueError, KeyError, TypeError):
                pass
        if got != src:
            (res["eol_only"] if got.replace(b"\r\n", b"\n") == src.replace(b"\r\n", b"\n") else res["diff"]).append(rel)
    # 供應鏈溯源：宿主副本裡有「來源 commit 沒有」的原始碼檔＝未發布程式正在被載入（directory-source 整目錄複製工作樹會夾帶未追蹤檔）
    tracked_list, terr = R.gz_ok("ls-tree", "-r", "--name-only", rev, cwd=cwd)
    if terr:  # 來源追蹤清單讀不出來時，extra 檢查會把來源自己的檔唸成「宿主夾帶」，或反過來放過真的夾帶
        res["extra"].append(f"<來源清單讀不出來：{terr}；不做夾帶判定>")
        tracked_list = []
    tracked = set(tracked_list)

    def scan_error(err):
        res["extra"].append(f"安裝目錄無法核對：{err}")

    for directory, dirs, files in os.walk(root, onerror=scan_error):
        for name in dirs[:] + files:
            path = Path(directory) / name
            rel = path.relative_to(root).as_posix()
            if R.is_link(path):
                res["extra"].append(rel)
                if name in dirs:
                    dirs.remove(name)
                continue
            if catalog_ok and rel in (".agents", ".agents/plugins", R.CODEX_MARKETPLACE):
                continue
            if rel.startswith(".agents/"):
                if ".agents" not in res["junk"]:
                    res["junk"].append(".agents")
            elif host == "agy" and name in files and name.endswith(".pyc") and path.parent.name == "__pycache__":
                continue  # 宿主執行後產生的快取
            elif rel in JUNK_TOP or (host == "agy" and excluded(name) and name != "__pycache__"):
                res["junk"].append(rel)
            elif name in dirs:
                if host == "agy" or name not in SKIP_DIRS:
                    continue
            elif rel not in tracked and rel not in over and (host == "agy" or path.suffix.lower() in SRC_EXT):
                res["extra"].append(rel)
            if name in dirs:
                dirs.remove(name)
    res["installed_version"] = inst_v
    # claude／codex 的快取是宿主 CLI 整目錄複製來源（含本機殘留如 .vscode），我們管不到：只回報不算失敗（SLE-143）；
    # agy 走 stage_gemini_extension.py，夾帶就是我們的錯。
    owned_junk = res["junk"] if host == "agy" else []
    ok = not (res["missing"] or res["diff"] or res["extra"] or owned_junk) and inst_v == version
    return {"status": "ok" if ok else "fail", **res}


def _script_refs(cmd: str) -> list[str]:
    # python -c "...join(p,'hooks','x.py')..." 與 "…/hooks/x.py" 兩種寫法
    cmd = cmd.replace("\\", "/")
    refs = [f"hooks/{m}" for m in re.findall(r"""['"]hooks['"]\s*,\s*['"]([\w.-]+\.py)['"]""", cmd)]
    return refs + re.findall(r"((?:hooks|scripts)/[\w.-]+\.py)", cmd)


def hook_config(host: str, read) -> dict:
    """把一個宿主的檢查設定併成一份。read(路徑) 回檔案文字。

    服務型檢查（mcp_tool）沒有 command，補上那個服務的啟動指令，後面的核對就能一視同仁。"""
    manifest = json.loads(read(f".{host}-plugin/plugin.json")) if host != "agy" else {"hooks": "hooks.json"}
    listed = [manifest["hooks"]] if isinstance(manifest["hooks"], str) else manifest["hooks"]  # 少列一份，該有的 matcher 就會缺
    cfgs = []
    for f in listed:
        try:
            cfgs.append(json.loads(read(f.removeprefix("./"))))
        except ValueError as e:
            raise ValueError(f"{f}：{e}") from e
    if not all(isinstance(c, dict) for c in cfgs):
        raise ValueError("hook 設定必須是物件")
    if host == "agy":
        return cfgs[0]
    out: dict = {"hooks": {}}
    servers = manifest.get("mcpServers", {})
    for ev, groups in (x for c in cfgs for x in c["hooks"].items()):
        for h in (h for g in groups for h in g["hooks"]):
            run = servers.get(h.get("server"), {}) if h.get("type") == "mcp_tool" else h
            h["command"] = " ".join([run.get("command", ""), *run.get("args", [])]).strip()
        out["hooks"].setdefault(ev, []).extend(groups)
    return out


def hook_registration_problems(host: str, cfg, has_kb: bool) -> list[str]:
    """逐事件節點核對鉤子註冊：知識鉤子掛對事件、守門鉤子掛對 matcher、向量索引鉤子不得預設註冊。"""
    nodes: list[tuple[str, str, list[str]]] = []  # (事件, matcher, 該節點的 command 們)
    def walk(x, key=None):
        if isinstance(x, dict):
            for k, v in x.items():
                walk(v, k if k in HOOK_EVENTS or re.fullmatch(r"[A-Z][A-Za-z]+", k) else key)  # 未知事件名也收：掛錯事件才看得到
        elif isinstance(x, list):
            for v in x:
                if key and isinstance(v, dict) and ("command" in v or "hooks" in v):
                    hs = [v] + [h for h in v.get("hooks", []) if isinstance(h, dict)]
                    nodes.append((key, str(v.get("matcher", "")), [h["command"] for h in hs if isinstance(h.get("command"), str)]))
                else:
                    walk(v, key)
    walk(cfg)
    f, probs = "hook 設定", []
    def has(ev: str, script: str) -> list[str] | None:
        return [m for e, m, cs in nodes if e == ev and any(script in c for c in cs)] or None
    if any("post_tool_use_index.py" in c for _, _, cs in nodes for c in cs):
        probs.append(f"{host}：{f} 註冊了 post_tool_use_index.py（向量索引鉤子不得預設註冊）")
    if not has_kb:
        return probs
    kb_events = ("PreInvocation", "SessionStart", "PostToolUse") if host == "agy" else         ("UserPromptSubmit", "PreToolUse", "PostToolUse", "SessionStart")
    if host != "agy":
        for g in ("pre_tool_use_notes_guard.py",):
            if not has("PreToolUse", g):
                probs.append(f"{host}：{f} 的 PreToolUse 缺 {g}")
    for ev in kb_events:
        if not has(ev, "kb_hooks.py"):
            probs.append(f"{host}：{f} 的 {ev} 缺 kb_hooks.py 節點（知識鉤子會靜默失效）")
    for ev, script, need in HOOK_MATCHERS[host]:
        ms = has(ev, script) or []  # 整條被刪掉也算缺
        got = {t for m in ms for t in m.split("|")}
        if not {"", "*", ".*"} & set(ms) and not set(need) <= got:  # 空、*、.* 都＝全部工具
            probs.append(f"{host}：{f} 的 {ev} {script} matcher 缺 {sorted(set(need) - got)}")
    return probs


def l2(host: str, root: Path, cwd: Path, rev: str = "HEAD") -> dict:
    """本地載入驗證：技能可被發現（frontmatter 完整、名稱＝目錄名、數量同來源）、hook 設定可解析且引用的腳本存在並可編譯。"""
    if not root.is_dir():
        return {"status": "absent", "problems": [f"{root} 不存在"]}
    probs: list[str] = []
    skill_files, serr = R.gz_ok("ls-tree", "-r", "--name-only", rev, "--", "skills", cwd=cwd)
    if serr:  # 來源技能清單讀不出來 → 不能拿空清單去比「安裝處少了哪幾張」
        return {"status": "fail", "problems": [f"{serr}；讀不出來源技能清單就不做 L2 判定"]}
    want = {n.split("/")[1] for n in skill_files if n.endswith("/SKILL.md") and n.count("/") == 2}
    found = set()
    skills = root / "skills"
    if R.is_link(skills):
        probs.append("skills 是連結")
    else:
        try:
            for folder in skills.iterdir():
                if R.is_link(folder):
                    probs.append(f"技能目錄 {folder.name} 是連結")
                elif folder.is_dir() and os.path.lexists(folder / "SKILL.md"):
                    found.add(folder.name)
        except OSError as e:
            probs.append(f"技能目錄無法核對：{e}")

    def installed_text(rel):
        status, data, reason = R.read_install_file(root, rel)
        if status != "ok":
            raise OSError(f"{status} {reason}")
        return data.decode("utf-8")

    for skill in sorted(found):
        try:
            content = installed_text(f"skills/{skill}/SKILL.md")
        except (OSError, UnicodeError) as e:
            probs.append(f"技能 {skill} 讀不到：{e}")
            continue
        m = re.match(r"---\r?\n(.*?)\r?\n---", content, re.S)
        fm = m.group(1) if m else ""
        name = re.search(r"^name:\s*(.+)$", fm, re.M)
        if not (name and re.search(r"^description:", fm, re.M)) or name.group(1).strip() != skill:
            probs.append(f"技能 {skill} 的 frontmatter 缺 name/description 或 name 與目錄不符")
    if want - found:
        probs.append(f"技能未被發現：{sorted(want - found)}")
    if found - want:
        probs.append(f"安裝副本有來源已沒有的舊技能：{sorted(found - want)}")
    try:
        cfg = hook_config(host, installed_text)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        probs.append(f"hook 設定讀不到或格式不對：{type(e).__name__}: {e}")
        cfg = None
    if cfg is not None:
        cmds: list[str] = []
        stack = [cfg]
        while stack:
            x = stack.pop()
            if isinstance(x, dict):
                if isinstance(x.get("command"), str):
                    cmds.append(x["command"])
                stack += list(x.values())
            elif isinstance(x, list):
                stack += x
        known = {"PreToolUse", "PostToolUse", "SessionStart", "Stop",
                 "UserPromptSubmit", "PreCompact", "PreInvocation"}
        ev: set[str] = set()
        def walk(x, key=None):  # 收集「直接掛 command 的 hook 陣列」所屬的事件名
            if isinstance(x, dict):
                for k, v in x.items():
                    walk(v, k if k in known else key)
            elif isinstance(x, list):
                for v in x:
                    walk(v, key)
                if key and any(isinstance(v, dict) and (isinstance(v.get("command"), str) or any(isinstance(h, dict) and "command" in h for h in v.get("hooks", []))) for v in x):
                    ev.add(key)
        walk(cfg)
        want_ev = {"PreInvocation", "SessionStart", "PostToolUse"} if host == "agy" else {"PreToolUse"}  # agy 無 PreToolUse 守門
        if cfg and not (ev & want_ev):
            probs.append(f"hook 設定 沒有在 {sorted(want_ev)} 事件下註冊 command（找到事件：{sorted(ev)}）")
        if not cmds:
            probs.append(f"hook 設定 沒有任何 command：hook 沒有註冊")
        # 安裝副本帶了知識鉤子，就必須逐事件真的註冊（否則整組知識提示靜默失效，L2 也不會紅）
        kb, _, reason = R.read_install_file(root, "hooks/kb_hooks.py")
        if kb not in ("missing", "ok"):
            probs.append(f"kb_hooks.py：{kb} {reason}")
        probs += hook_registration_problems(host, cfg, kb == "ok")
        for c in cmds:
            if not _script_refs(c) and re.search(r"\.py", c):
                probs.append(f"hook command 看得到 .py 卻抽不出腳本路徑（驗證空轉風險）：{c[:80]}")
        for rel in sorted({r for c in cmds for r in _script_refs(c)}):
            try:
                ast.parse(installed_text(rel))
            except (OSError, UnicodeError) as e:
                probs.append(f"hook 引用的 {rel} 讀不到：{e}")
            except SyntaxError as e:
                probs.append(f"hook 腳本 {rel} 語法錯：{e}")
    return {"status": "ok" if not probs else "fail", "problems": probs, "skills": len(found)}


def utf16_units(text: str) -> int:
    # 計量慣例正本：openspec/specs/sle-rigor/spec.md「核心段仍受……≤1200 碼元預算約束（換行計 CRLF）」——換行一律先轉成 CRLF 再計，與檔案實際換行無關
    return len(text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-16-le")) // 2


def _h2(text: str) -> list[tuple[str, int, int]]:
    """`## ` 層級小節：(標題, 起, 迄)，迄＝下一個 `## ` 標題或檔尾。"""
    ms = list(re.finditer(r"(?m)^## +(.+?)\s*$", text))
    return [(m.group(1), m.start(), ms[i + 1].start() if i + 1 < len(ms) else len(text)) for i, m in enumerate(ms)]


def length_contract_problems(root: Path, rev: str | None = None) -> list[str]:
    """逐檔比 LENGTH_CONTRACTS。兩個入口的語意**不同**，不要把其中一個說成另一個（第 6 輪審查 R6-m01）：

    - rev 有值＝出貨判準：讀那個提交的 tree entry（認 Git 模式 100644）。verify／land／支援紀錄產生者
      走這條，量的是要發布的 commit，不是本機剛好改到一半的工作樹。
    - rev=None＝工作樹預檢：只給自測的臨時技能樹與 land 前的快速預檢用，讀檔案系統。
      它同樣是「非普通檔就拒」（symlink 與 Windows junction 都算，用 release.is_link 同一支判準），
      但**它不是出貨判準**：工作樹與提交可能不同，正式放行一律看 rev 有值的那條。
    """
    probs: list[str] = []
    for name, c in LENGTH_CONTRACTS.items():
        rel = f"skills/{name}/SKILL.md"
        # 2026-11-30 第 5 輪審查 R5-M04：只量 blob 的文字長度，等於承認「任何 tree 項目都算技能檔」。
        # symlink 指向別處一份長文時，blob 本身只有幾個字、長度全綠，裝到宿主載入的卻是超標內容；
        # gitlink（子模組）根本沒有內容可讀。所以先認檔案模式：契約技能必須是 100644 普通檔。
        # 判準放在這裡（不是 land 裡），三個入口 verify／land／支援紀錄產生者才共用同一份。
        if rev is None:
            f = root / rel
            if R.is_link(f):  # 同一支連結判準：Windows 的 junction 不是 symlink，is_symlink() 查不出來
                probs.append(f"技能 {name} 的 {rel} 不是普通檔（工作樹上是 symlink／junction，指向 "
                             f"{(f.readlink() if hasattr(f, 'readlink') else '?')}）：長度契約只認普通檔")
                continue
            if not f.is_file():
                probs.append(f"技能 {name} 讀不到 {f}")
                continue
            with f.open(encoding="utf-8", newline="") as fh:  # 保留原始換行；計量時一律按 CRLF
                text = fh.read()
        else:
            entry = (R.git("ls-tree", rev, "--", rel, cwd=root).stdout or "").strip()
            # 預設輸出形如「100644 blob <sha>\t<path>」；空字串代表該路徑在該提交不存在（下面的讀不到分支接）。
            mode = entry.split(" ", 1)[0] if entry else ""
            if mode and mode != "100644":
                probs.append(f"技能 {name} 的 {rel} 不是普通檔（Git 模式 {mode}）：長度契約只認 100644，"
                             "symlink（120000）與 gitlink（160000）一律拒")
                continue
            raw, berr = R.git_blob(root, f"{rev}:{rel}")
            if berr or raw is None:  # 「讀不了」與「不存在」都算問題：契約檔查不到就無法證明長度合規
                probs.append(f"技能 {name} 在 {rev} 讀不到 {rel}（{berr or '該提交裡沒有這顆檔'}）")
                continue
            text = raw.decode("utf-8")  # 走 bytes：換行不被翻譯，CRLF 原樣進計量
        if "full_max" in c:
            n = utf16_units(text)
            if n > c["full_max"]:
                probs.append(f"技能 {name} 全文 {n} 碼元，超過上限 {c['full_max']}")
        if "critical_prefix_heading" in c:
            h = c["critical_prefix_heading"]
            sec = [s for s in _h2(text) if s[0] == h]
            if not sec:
                probs.append(f"技能 {name} 找不到關鍵前綴結束標題「## {h}」，無法判定補回窗內容量")
            else:
                n = utf16_units(text[:sec[0][2]])
                if n > c["critical_prefix_max"]:
                    probs.append(f"技能 {name} 關鍵前綴（檔案開頭到「## {h}」節結束）{n} 碼元，超過上限 {c['critical_prefix_max']}")
        if "section_heading" in c:
            h = c["section_heading"]
            sec = [s for s in _h2(text) if s[0] == h]
            if not sec:
                probs.append(f"技能 {name} 找不到「## {h}」小節，無法判定該節容量")
            else:
                n = utf16_units(text[sec[0][1]:sec[0][2]])
                if n > c["section_max"]:
                    probs.append(f"技能 {name}「## {h}」段 {n} 碼元，超過上限 {c['section_max']}")
        if "fixed_block_max" in c:
            mark = "研究專屬固定句（逐字）"
            i = text.find(mark)
            if i < 0:
                probs.append(f"技能 {name} 找不到「{mark}」，無法定位固定句")
            else:
                fence = r"^```({})\n(.*?)\n?^```"  # 只取 block 內容，不含包圍的 ``` 行
                # 有專屬標籤就全檔找（不靠「標記之後、下個 ## 之前」切段，否則區塊內的 ## 行或較早的同名提及會讓超標漏網）；
                # 沒有才退回舊版：標記所在小節的第一般 block
                blocks = re.findall(fence.format("goal-template|trust-goal"), text.replace("\r\n", "\n"), re.S | re.M)
                if not blocks:
                    tail = re.split(r"(?m)^## ", text[i:].replace("\r\n", "\n"), maxsplit=1)[0]
                    blocks = re.findall(fence.format("[^\n]*"), tail, re.S | re.M)
                if not blocks:
                    probs.append(f"技能 {name} 在「{mark}」之後找不到 fenced code block，無法定位固定句")
                # 上限量的是接收者實際貼上的「成品」：goal-template 前兩行是 guarded／trust 首行、只取其一，
                # 再加第三行起的共用段；其他 block（trust-goal、舊版單段）整段就是一種成品。與 check-goal-format.py 同一計量。
                for tag, body in blocks:
                    parts = body.split("\n", 2)
                    products = ([(f"{tag}／{p.split('。', 1)[0]}", p + "\n" + parts[2]) for p in parts[:2]]
                                if tag == "goal-template" and len(parts) == 3 else [(tag or "text", body)])
                    for label, prod in products:
                        n = utf16_units(prod)
                        if n > c["fixed_block_max"]:
                            probs.append(f"技能 {name} 研究專屬固定句（{label}）{n} 碼元，超過上限 {c['fixed_block_max']}")
    return probs


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


class _Lock:
    """跨行程簡易鎖（O_EXCL 建檔；超過 60 秒視為死鎖移除）。持鎖期間重讀、合併、寫回，避免並行 verify 互蓋。"""
    def __enter__(self):
        self.p = STATE.with_suffix(".lock")
        STATE.parent.mkdir(exist_ok=True)
        for _ in range(100):
            try:
                os.close(os.open(self.p, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                return self
            except FileExistsError:
                try:
                    if time.time() - self.p.stat().st_mtime > 60:
                        self.p.unlink()
                except OSError:
                    pass
                time.sleep(0.1)
        raise SystemExit(f"[release] 拿不到狀態鎖 {self.p}")

    def __exit__(self, *a):
        self.p.unlink(missing_ok=True)


def live_evidence_problems(ev: Path, host: str, commit: str) -> str:
    """證據檔必須是 JSON：host、commit 對得上現在的 HEAD，且 result=="pass"（失敗或過期的證據不能當成功）。"""
    try:
        d = json.loads(ev.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        return f"不是可解析的 JSON（{e}）"
    if not isinstance(d, dict):
        return "JSON 頂層必須是物件"
    errs = []
    if d.get("scope") not in LIVE_SCOPES:
        errs.append(f"scope={d.get('scope')!r}（須為 {'／'.join(LIVE_SCOPES)} 之一：council 路由實呼≠宿主內載入≠宿主內工作流）")
    if d.get("host") != host:
        errs.append(f"host={d.get('host')!r}≠{host}")
    if d.get("commit") != commit:
        errs.append(f"commit={str(d.get('commit'))[:7]}≠HEAD {commit[:7]}")
    if d.get("result") != "pass":
        errs.append(f"result={d.get('result')!r}（須為 'pass'）")
    return "；".join(errs)


def merge_state(version: str, commit: str, mutate) -> dict:
    """在鎖內重讀最新狀態、套用 mutate(st)、原子寫回；回傳寫入的狀態。"""
    with _Lock():
        st = _fresh(load_state(), version, commit)
        mutate(st)
        save_state(st)
    return st


def save_state(st: dict) -> None:
    STATE.parent.mkdir(exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=STATE.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        json.dump(st, f, indent=2, ensure_ascii=False)
    os.replace(tmp, STATE)  # 原子替換，中途失敗不留半截檔


def _fresh(st: dict, version: str, commit: str) -> dict:
    if st.get("version") != version or st.get("commit") != commit:
        return {"version": version, "commit": commit, "installed": {}, "loaded": {}, "live": {}}  # 實呼證據綁 commit：任何新提交都要重新實呼
    return st


def run_verify(cwd: Path, level: str, hosts: list[str], retry_failed: bool, home: Path, local: Path,
               record: bool = True, rev: str | None = None) -> dict:
    # 入口只解析一次 rev（預設 HEAD），之後版本、長度、L1、L2 全用同一個完整 SHA。
    # 各自傳 "HEAD" 時，中途有人在這個 repo commit 就會量到兩個提交（長度讀新的、L1 讀舊的），那不是不可變快照。
    # rev 由呼叫端顯式傳入是 2026-11-30 審查 R3-M05：發布候選還沒 land 成 HEAD 之前也要能預檢同一份碼，
    # 而且核驗身分（哪一版、哪一個 commit）要跟著結果一起交出去，產生端才不需要自己再猜一次。
    commit = R.git("rev-parse", rev or "HEAD", cwd=cwd).stdout.strip()
    version = R.read_json(R.VERSIONED[0], cwd, commit)["version"]
    st = _fresh(load_state(), version, commit)
    roots = host_roots(version, home, local)
    out: dict = {}
    out["_meta"] = {"commit": commit, "version": version, "rev": rev or "HEAD"}
    lp = length_contract_problems(cwd, rev=commit)  # 量要發布的那個 commit（與 l1／l2 同一個 rev），不是各宿主安裝副本、也不是本機工作樹；不進狀態檔（不是宿主）
    out["source"] = {"length": {"status": "ok" if not lp else "fail", "problems": lp}}
    for h in hosts:
        if retry_failed and st["installed"].get(h, {}).get("status") == "ok" and st["loaded"].get(h, {}).get("status") == "ok":
            continue
        out[h] = {}
        if level in ("1", "all"):
            out[h]["installed"] = {**l1(h, roots[h], cwd, version, rev=commit), "at": time.strftime("%FT%T")}
        if level in ("2", "all"):
            out[h]["loaded"] = {**l2(h, roots[h], cwd, rev=commit), "at": time.strftime("%FT%T")}
        if record:  # 每個宿主做完就合併落盤：中途掛掉已完成的不丟，並行的別處結果不被蓋掉
            def put(s, h=h, r=out[h]):
                s["installed"].update({h: r["installed"]} if "installed" in r else {})
                s["loaded"].update({h: r["loaded"]} if "loaded" in r else {})
            st = merge_state(version, commit, put)
    return out


def l3_required(changed: list[str]) -> list[str]:
    return [f for f in changed if L3_RE.match(f)]


def status(cwd: Path) -> list[str]:
    version = R.read_json(R.VERSIONED[0], cwd, "HEAD")["version"]
    commit = R.git("rev-parse", "HEAD", cwd=cwd).stdout.strip()
    st = _fresh(load_state(), version, commit)
    dirty = bool(R.git("status", "--porcelain", "--untracked-files=no", cwd=cwd).stdout.strip())
    pushed = R.git("merge-base", "--is-ancestor", commit, "refs/remotes/origin/main", cwd=cwd).returncode == 0
    lines = [f"版本 {version}（{commit[:7]}）",
             f"{'✓' if not dirty else '△'} 已提交{'' if not dirty else '（工作樹仍有未提交的追蹤檔變更）'}",
             f"{'✓' if pushed else '○'} 遠端同步（依本地 origin/main，未連網）{'' if pushed else '：尚未推送'}"]
    # 2026-11-30 審查 R4-m01：status 之前只報 L1／L2／L3，來源長度契約紅時它照樣一片 ✓，
    # 等於用一個看起來像總覽的出口瞞過 verify 的紅燈。長度維從 HEAD 現算，與 verify 同一個純函式。
    lp = length_contract_problems(cwd, rev=commit)
    lines.append(f"{'✓' if not lp else '✗'} 來源長度契約：{'合規' if not lp else '；'.join(lp)[:200]}"
                 + ("" if not lp else "（補法：縮到上限內再重跑 verify）"))
    # 第 6 輪審查 R6-m02：L2 是「安裝目錄的結構核驗」，不是宿主真的載入了技能；
    # 「已載入」三個字會被讀成宿主內實測（那要 L3）。人類可見標籤改準，機器欄位名（loaded）不動。
    for key, label in (("installed", "已安裝（L1 hash）"), ("loaded", "安裝結構核驗（L2）")):
        for h in HOSTS:
            r = st[key].get(h)
            mark, note = ("○", "尚未驗證") if not r else (("✓", r["at"]) if r["status"] == "ok" else ("✗", f"{r['status']}（重跑 verify --host {h}）"))
            lines.append(f"{mark} {label} {h}：{note}")
    live = st.get("live", {})
    if live:
        lines.append("✓ 已實呼：" + ", ".join(f"{h}[{v.get('scope') or 'scope 未知（舊證據，不得當成宿主內實呼）'}]" for h, v in live.items()))
        if not any(v.get("scope") in ("host-skill-load", "host-workflow") for v in live.values()):
            lines.append("○ 宿主內實呼（plugin 載入後在宿主裡實際跑）：未驗證——上面只證明 council 路由與政策載入")
    else:
        lines.append("○ 已實呼（L3）：未驗證（需使用者授權才做）")
    return lines


def main(argv: list[str]) -> int:
    cwd, cmd, rest = R.ROOT, argv[0], argv[1:]

    def opt(name: str, default=None):
        return rest[rest.index(name) + 1] if name in rest and rest.index(name) + 1 < len(rest) else default
    home = Path(opt("--home") or Path.home())
    local = Path(opt("--local") or os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
    if cmd == "status":
        print("\n".join(status(cwd)))
        return 0
    if cmd == "l3":
        base_arg = opt("--from")
        if not base_arg or base_arg.startswith("-"):
            print("[release] L3 是否必要：必須以 --from 指定整合前 commit，不接受 Git 選項；不猜 HEAD~1，避免漏掉必要實呼",
                  file=sys.stderr)
            return 2
        base_r = R.git("rev-parse", "--verify", "--end-of-options", f"{base_arg}^{{commit}}", cwd=cwd)
        head_r = R.git("rev-parse", "--verify", "--end-of-options", "HEAD^{commit}", cwd=cwd)
        if base_r.returncode != 0 or head_r.returncode != 0:
            print("[release] L3 是否必要：無法判定（無法解析基準或 HEAD）；按「需要實呼」處理，先修讀取路徑或由使用者明確授權跳過",
                  file=sys.stderr)
            return 1
        base, head = base_r.stdout.strip(), head_r.stdout.strip()
        ancestor = R.git("merge-base", "--is-ancestor", base, head, cwd=cwd)
        if ancestor.returncode != 0:
            print("[release] L3 是否必要：無法判定（基準不是 HEAD 的祖先或 Git 無法確認）；按「需要實呼」處理",
                  file=sys.stderr)
            return 1
        # 讀取走共同事實並看 exit code（第 8 輪審查 R8-M03）：以前 `--from` 打錯或 git 失敗時清單是空的，
        # 空清單經 l3_required 就變成「不需要實呼，L1+L2 足夠」——查不了被講成不用做，正是要禁的假綠。
        entries, cerr = R.change_set(cwd, base, head)
        if cerr:
            print(f"[release] L3 是否必要：無法判定（{cerr}）；按「需要實呼」處理，先修讀取路徑或由使用者明確授權跳過",
                  file=sys.stderr)
            return 1
        need = l3_required([e["path"] for e in entries])
        print(f"[release] L3 實呼：{'需要（' + ', '.join(need[:5]) + '）。花額度，須使用者授權後人工執行並用 record-live 登記' if need else '不需要，L1+L2 足夠'}")
        return 0
    if cmd == "record-live":
        ev = Path(opt("--evidence", ""))
        if len(rest) < 1 or rest[0] not in HOSTS or not ev.is_file():
            print("[release] 用法：record-live HOST --evidence FILE（JSON：host、commit＝HEAD、result=pass、scope∈council-route／host-skill-load／host-workflow）", file=sys.stderr)
            return 2
        version = R.read_json(R.VERSIONED[0], cwd, "HEAD")["version"]
        commit = R.git("rev-parse", "HEAD", cwd=cwd).stdout.strip()
        bad = live_evidence_problems(ev, rest[0], commit)
        if bad:
            print(f"[release] 實呼證據不合格，拒登記：{bad}", file=sys.stderr)
            return 2
        scope = json.loads(ev.read_text(encoding="utf-8-sig"))["scope"]  # live_evidence_problems 已驗過
        rec = {"evidence": str(ev), "sha256": sha(ev.read_bytes()), "at": time.strftime("%FT%T"), "scope": scope}
        merge_state(version, commit, lambda s: s.setdefault("live", {}).update({rest[0]: rec}))
        return 0
    # verify
    level = opt("--level", "all")
    if level not in ("1", "2", "all"):
        print(f"[release] --level 只接受 1、2、all（得到 {level!r}）；L3 實呼不由 verify 執行", file=sys.stderr)
        return 2
    hosts = [rest[i + 1] for i, a in enumerate(rest) if a == "--host" and i + 1 < len(rest)] or list(HOSTS)
    rev = opt("--rev")   # 發布前預檢：拿候選 commit（還沒 land 成 HEAD）驗同一份碼，出口與正式 verify 同一個
    # 2026-11-30 審查 R4-M02：`--rev <候選 commit>` 是預檢，驗的不是 HEAD。以前照樣落盤，
    # 而狀態檔以 (version, commit) 為鍵，於是預檢把正式 HEAD 的 L1／L2／L3 索引整份換掉，
    # 之後 status 講的是候選的狀態、land 後的正式核驗也失去基準。預檢一律唯讀。
    res = run_verify(cwd, level, hosts, "--retry-failed" in rest, home, local,
                     record=(rev is None), rev=rev)
    bad = 0
    meta = res.get("_meta", {})
    if meta:
        print(f"[release] 核驗對象 {meta['version']}（{meta['commit'][:7]}，rev={meta['rev']}）"
              + ("　← 這不是 HEAD，land 之後要再驗一次 HEAD" if meta["rev"] != "HEAD" else ""))
    for h, r in res.items():
        if h == "_meta":
            continue
        for k, v in r.items():
            ok = v["status"] == "ok"
            bad += not ok
            detail = "" if ok else " " + json.dumps({a: b for a, b in v.items() if a not in ("status", "at", "files", "skills") and b}, ensure_ascii=False)
            print(f"[release] {h} {k}: {v['status']}{detail}")
    return 1 if bad else 0


def self_check() -> None:
    """故障注入：用 HEAD 的 git archive 偽造三宿主安裝副本，逐項破壞，確認 L1/L2 抓得到、部分失敗可只重試壞的。"""
    import contextlib
    import io
    import shutil
    import subprocess
    import tarfile
    cwd = R.ROOT
    version = R.read_json(R.VERSIONED[0], cwd, "HEAD")["version"]
    global STATE

    class _Tmp(tempfile.TemporaryDirectory):
        """清 temp 目錄時把全域 STATE 一起指回原位（2026-11-30 審查 R3-m01）。

        少了這個，中途任何 assert 變紅就會讓全域 STATE 留在一個已被刪掉的目錄裡；同一行程之後的
        正式 verify 會把 L1／L2 證據寫進一個沒人讀的地方，`status` 則顯示全部尚未驗證。
        """
        keep: Path

        def cleanup(self):
            global STATE
            STATE, self.keep = self.keep, STATE
            super().cleanup()

    t0 = _Tmp()
    t0.keep = STATE
    with t0 as tmp:
        t = Path(tmp)
        c0 = R.git("rev-parse", "HEAD", cwd=cwd).stdout.strip()
        for name, body, want_bad in (
            ("ok", {"host": "codex", "commit": c0, "result": "pass", "scope": "council-route"}, False),
            ("noscope", {"host": "codex", "commit": c0, "result": "pass"}, True),
            ("badscope", {"host": "codex", "commit": c0, "result": "pass", "scope": "all-good"}, True),
            ("fail", {"host": "codex", "commit": c0, "result": "fail", "scope": "council-route"}, True),
            ("stale", {"host": "codex", "commit": "0" * 40, "result": "pass", "scope": "council-route"}, True),
            ("wronghost", {"host": "agy", "commit": c0, "result": "pass", "scope": "council-route"}, True),
        ):
            f = t / f"ev-{name}.json"; f.write_text(json.dumps(body), encoding="utf-8")
            assert bool(live_evidence_problems(f, "codex", c0)) == want_bad, f"R1 實呼證據 {name} 判定錯"
        (t / "ev-junk.json").write_text("任意文字", encoding="utf-8")
        assert live_evidence_problems(t / "ev-junk.json", "codex", c0), "R1 非 JSON 證據必須拒"
        STATE = t / "state" / "s.json"
        subprocess.run(["git", "archive", "-o", str(t / "a.tar"), "HEAD"], cwd=cwd, check=True)
        home, local = t / "home", t / "local"
        for h, root in host_roots(version, home, local).items():
            root.mkdir(parents=True)
            with tarfile.open(t / "a.tar") as tf:
                tf.extractall(root)
            if h == "agy":  # 模擬 staging
                shutil.rmtree(root / ".agents", ignore_errors=True)  # staging 不包含 Codex 專用 marketplace catalog
        roots = host_roots(version, home, local)
        run = lambda **k: run_verify(cwd, "all", list(HOSTS), k.get("retry", False), home, local)  # noqa: E731
        r = run()
        assert all(v["status"] == "ok" for h, hr in r.items() if h not in ("source", "_meta") for v in hr.values()), f"V1 乾淨安裝應全過：{r}"
        codex_catalog = R.CODEX_MARKETPLACE
        assert codex_catalog in source_files(cwd, "HEAD", install_root=roots["codex"], host="codex"), \
            "V1c Codex 安裝副本必須比對 marketplace catalog"
        assert codex_catalog in source_files(cwd, "HEAD", install_root=roots["claude"], host="claude"), \
            "V1c Claude 安裝副本必須比對 marketplace catalog"
        assert codex_catalog not in source_files(cwd, "HEAD", install_root=roots["agy"], host="agy"), \
            "V1c AGY 安裝副本不應要求 Codex marketplace catalog"
        assert ".agents" not in l1("codex", roots["codex"], cwd, version)["junk"], \
            "V1c Codex 正式 marketplace catalog 不得被誤列成殘留"
        (roots["codex"] / codex_catalog).write_text("{}", encoding="utf-8")
        changed_catalog = l1("codex", roots["codex"], cwd, version)
        assert changed_catalog["status"] == "fail" and codex_catalog in changed_catalog["diff"], \
            "V1c Codex marketplace catalog 被改必須讓 L1 失敗"
        (roots["codex"] / codex_catalog).write_bytes(R.git_blob(cwd, f"HEAD:{codex_catalog}")[0])
        (roots["codex"] / codex_catalog).unlink()
        missing_catalog = l1("codex", roots["codex"], cwd, version)
        assert missing_catalog["status"] == "fail" and codex_catalog in missing_catalog["missing"], \
            "V1c Codex marketplace catalog 缺檔必須讓 L1 失敗"
        (roots["codex"] / codex_catalog).parent.mkdir(parents=True, exist_ok=True)
        (roots["codex"] / codex_catalog).write_bytes(R.git_blob(cwd, f"HEAD:{codex_catalog}")[0])
        for host in ("agy",):
            unexpected_catalog = roots[host] / codex_catalog
            unexpected_catalog.parent.mkdir(parents=True, exist_ok=True)
            unexpected_catalog.write_bytes(R.git_blob(cwd, f"HEAD:{codex_catalog}")[0])
            unexpected = l1(host, roots[host], cwd, version)
            assert unexpected["status"] == "fail" and ".agents" in unexpected["junk"], \
                f"V1c {host} staging 意外夾帶 Codex catalog 必須失敗"
            shutil.rmtree(roots[host] / ".agents")
        extra_catalog_file = roots["codex"] / ".agents" / "local.json"
        extra_catalog_file.write_text("{}", encoding="utf-8")
        assert ".agents" in l1("codex", roots["codex"], cwd, version)["junk"], \
            "V1c Codex .agents marketplace 目錄夾帶殘留時必須列為 junk"
        extra_catalog_file.unlink()
        safe_read_install_file = R.read_install_file
        R.read_install_file = lambda root, rel: ("link", None, "self-check external link") if rel == codex_catalog else safe_read_install_file(root, rel)
        try:
            linked_catalog = l1("codex", roots["codex"], cwd, version)
            assert linked_catalog["status"] == "fail" and codex_catalog in linked_catalog["diff"], \
                "V1c Codex marketplace catalog symlink／junction 必須讓 L1 失敗"
        finally:
            R.read_install_file = safe_read_install_file
        agy = roots["agy"]
        hook = agy / "hooks.json"
        original = hook.read_bytes()
        hook.write_bytes(original.ljust(R.INSTALL_FILE_MAX + 1))
        assert any("too_big" in p for p in l1("agy", agy, cwd, version)["unreadable"])
        assert any("too_big" in p for p in l2("agy", agy, cwd)["problems"])
        hook.write_bytes(original)
        for rel in ("scripts/.env.local", "scripts/run.bak", "local.txt"):
            (agy / rel).write_text("fixture", encoding="utf-8")
        contaminated = l1("agy", agy, cwd, version)
        assert contaminated["status"] == "fail" and "local.txt" in contaminated["extra"]
        assert {"scripts/.env.local", "scripts/run.bak"} <= set(contaminated["junk"])
        for rel in ("scripts/.env.local", "scripts/run.bak", "local.txt"):
            (agy / rel).unlink()
        blocked = {R.VERSIONED[0], "skills/ship/SKILL.md", "hooks.json", "hooks/kb_hooks.py"}
        R.read_install_file = lambda root, rel: ("link", None, rel) if rel in blocked else safe_read_install_file(root, rel)
        try:
            denied = l1("agy", agy, cwd, version)
            assert blocked <= set(denied["diff"]) and denied["installed_version"] is None
            assert l2("agy", agy, cwd)["status"] == "fail"
            assert l2("claude", roots["claude"], cwd)["status"] == "fail"
        finally:
            R.read_install_file = safe_read_install_file
        historical = R._mkrepo(str(t), "historical-catalog")
        R.git("rm", R.CODEX_MARKETPLACE, cwd=historical)
        R.git("commit", "-q", "--no-verify", "-m", "historical without Codex catalog", cwd=historical)
        assert R.CODEX_MARKETPLACE not in source_files(historical, "HEAD", host="codex"), \
            "V1c 舊版來源沒有 catalog 時保留歷史 L1 相容性"
        # V1b 只守「run_verify 有沒有把來源長度契約原樣帶出來」（不另立輸出欄位）；rev 該不該是 HEAD 由 V12 守，別把這裡當成覆蓋
        src = length_contract_problems(cwd, rev="HEAD")
        assert r["source"]["length"]["status"] == ("fail" if src else "ok") and r["source"]["length"]["problems"] == src, f"V1b run_verify 要彙報來源樹長度契約：{r.get('source')}"
        (roots["codex"] / "scripts/seats.py").write_text("# 被改\n", encoding="utf-8")        # diff
        (roots["claude"] / "skills/ship/SKILL.md").unlink()                                       # 缺檔
        (roots["agy"] / "hooks.json").write_text("{}", encoding="utf-8")                          # hook 沒註冊
        (roots["agy"] / ".rsx").mkdir()                                                           # 夾帶本機殘留
        (roots["claude"] / "scripts/rogue.py").write_text("print(1)", encoding="utf-8")   # 未追蹤的原始碼被複製進宿主
        (roots["claude"] / "scripts/.ruff_cache").mkdir(); (roots["claude"] / "scripts/.ruff_cache/x.json").write_text("{}", encoding="utf-8")  # 快取殘留不算
        r = run()
        assert "scripts/seats.py" in r["codex"]["installed"]["diff"], "V2 內容被改要抓到"
        assert "skills/ship/SKILL.md" in r["claude"]["installed"]["missing"] and r["claude"]["loaded"]["status"] == "fail", "V3 缺檔要抓到、技能未被發現"
        assert r["agy"]["loaded"]["status"] == "fail", "V4 hook 沒註冊要抓到"
        assert r["agy"]["installed"]["junk"] == [".rsx"], "V5 夾帶殘留要抓到"
        assert r["claude"]["installed"]["extra"] == ["scripts/rogue.py"] and r["claude"]["installed"]["status"] == "fail", f"V5b 未發布原始碼進宿主要失敗（快取目錄不算）：{r['claude']['installed']}"
        st = load_state()
        assert st["installed"]["claude"]["status"] == "fail", "V6 狀態要落盤"
        # V5c：其他都乾淨時，只多一個未發布檔，l1 也必須 fail（V5b 的宿主同時缺檔，測不到 extra 本身對 status 的影響）
        (roots["claude"] / "skills/ship/SKILL.md").write_bytes(R.git_blob(cwd, "HEAD:skills/ship/SKILL.md")[0])
        (roots["claude"] / "scripts/rogue.py").unlink()
        assert l1("claude", roots["claude"], cwd, version)["status"] == "ok", "V5c：還原後應全綠"
        for bad in ("evil.py", ".mcp.json", ".claude-plugin/evil.json", "scripts/Rogue.PY", "scripts/r.bat"):
            (roots["claude"] / bad).write_text("x", encoding="utf-8")
            assert l1("claude", roots["claude"], cwd, version)["status"] == "fail", f"V5c：{bad} 夾帶必須 fail"
            (roots["claude"] / bad).unlink()
        assert l1("claude", roots["claude"], cwd, version)["status"] == "ok", "V5c：清掉後回到 ok"
        (roots["claude"] / "skills/ship/SKILL.md").unlink()  # 還原 V3 的缺檔，後面 V7 要 claude 仍壞
        # V7 只修好 codex，retry-failed 只重跑壞的宿主（claude 仍壞）
        (roots["codex"] / "scripts/seats.py").write_bytes(R.git_blob(cwd, "HEAD:scripts/seats.py")[0])
        r = run(retry=True)
        assert r["codex"]["installed"]["status"] == "ok" and "codex" in r, "V7 修好的宿主重跑後轉綠"
        assert load_state()["installed"]["codex"]["status"] == "ok" and load_state()["installed"]["claude"]["status"] == "fail", "V7 其他宿主的記錄不被覆蓋"
        # V8 L3 只對模型路由／council／hook 類變更要求實呼
        assert l3_required(["skills/ship/SKILL.md", "scripts/council_arms.py"]) == ["scripts/council_arms.py"], "V8"
        assert l3_required([R.CODEX_MARKETPLACE]) == [R.CODEX_MARKETPLACE], "V8 Codex marketplace 必須要求實呼"
        assert l3_required(["scripts/seats_web.py"]) == ["scripts/seats_web.py"], "V8 網頁席改動不得靜默略過 L3"
        # 只改原生角色、Codex 角色產生器或拆出的 council 文件，也要實呼（審查 M-6：L1＋L2 看不到角色載入與工具權限）
        for _p in ("scripts/sle_policy.py", "scripts/sle_policy_defaults.json", "agents/falsifier.md", "scripts/gen_codex_agents.py"):
            assert l3_required([_p]) == [_p], ("V8 角色／產生器／council 拆檔必須要求實呼", _p)
        assert (R.ROOT / "skills/about/references/seats.md").is_file(), "V8 seats.md 必須存在"
        # 工作理念只有一份正本，每個技能都要連過去；新技能漏連在這裡就會紅
        _way = (R.ROOT / "skills/about/references/principles.md").resolve()
        _no = [p.parent.name for p in sorted((R.ROOT / "skills").glob("*/SKILL.md"))
               if _way not in [(p.parent / x).resolve() for x in re.findall(r"\]\(([^)#\s]*principles\.md)(?:#[^)\s]*)?\)", p.read_text(encoding="utf-8"))]]
        assert _way.is_file() and not _no, ("V8 技能沒連到工作理念，或連結點不開", _no)
        assert not any("已實呼：" in x and "✓" in x for x in status(cwd)), "V9 未登記實呼不得顯示成功"
        # V10 舊證據（state 裡沒有 scope）不得被當成宿主內實呼；有 scope 時逐宿主顯示
        merge_state(version, R.git("rev-parse", "HEAD", cwd=cwd).stdout.strip(), lambda s: s.setdefault("live", {}).update({"codex": {"evidence": "x", "sha256": "y", "at": "z"}}))
        ln = " ".join(status(cwd))
        assert "scope 未知" in ln and "宿主內實呼" in ln and "未驗證" in ln, f"V10 舊證據要標 scope 未知、且提示宿主內實呼未驗證：{ln}"
        # V11 技能長度契約：以臨時技能樹故障注入（門檻取自 LENGTH_CONTRACTS，不另寫死數字）
        assert utf16_units("a\nb") == 4 and utf16_units("a\nb") == utf16_units("a\r\nb"), "V11 計量慣例：換行一律計 CRLF，LF 與 CRLF 必須同數"
        lc_root = t / "lc"
        GOOD = {"research-run": "## 審查與路線關閉\nx\n## 其後\ny\n",
                "rigor": "## 核心\nx\n",
                "research-goal": "研究專屬固定句（逐字）\n```text\nabc\n```\n"}
        def lc(**over):  # 未點名的技能一律寫成合規最小樣本
            for nm, body in GOOD.items():
                d = lc_root / "skills" / nm
                d.mkdir(parents=True, exist_ok=True)
                (d / "SKILL.md").write_text(over.get(nm, body), encoding="utf-8", newline="\n")
            return length_contract_problems(lc_root)
        assert lc() == [], f"V11 合規技能不應回報：{lc()}"
        p = lc(rigor="## 核心\nx\n## 附錄\n" + "y" * (LENGTH_CONTRACTS["rigor"]["full_max"] + 1))
        assert len(p) == 1 and "rigor" in p[0] and "全文" in p[0], f"V11 全文超標要抓到且訊息含技能名：{p}"
        p = lc(rigor="## 核心\n" + "x" * (LENGTH_CONTRACTS["rigor"]["section_max"] + 1))
        assert len(p) == 1 and "rigor" in p[0] and "核心" in p[0], f"V11 核心段超標要抓到：{p}"
        p = lc(**{"research-goal": "研究專屬固定句（逐字）\n```text\n" + "x" * (LENGTH_CONTRACTS["research-goal"]["fixed_block_max"] + 1) + "\n```\n"})
        assert len(p) == 1 and "research-goal" in p[0] and "固定句" in p[0], f"V11 固定句超標要抓到：{p}"
        # V11b 雙模式模板量「各模式成品」：兩個首行合計超標但各自成品合規時不得誤報；任一成品或 trust-goal 超標都要抓到
        cap = LENGTH_CONTRACTS["research-goal"]["fixed_block_max"]
        def tpl(g, tr, common, natural="接收者任務：trust。z"):
            return ("研究專屬固定句（逐字）\n```goal-template\n接收者任務：guarded。" + g + "\n接收者任務：trust。" + tr
                    + "\n" + common + "\n```\n\n```trust-goal\n" + natural + "\n```\n\n## 下一節\n```text\n" + "q" * (cap + 5) + "\n```\n")
        half = cap // 2
        assert lc(**{"research-goal": tpl("g" * 300, "t" * 300, "c" * (cap - 400))}) == [], "V11b 合計超標但各成品合規不得誤報（0.9.786 的 1219 誤報）"
        p = lc(**{"research-goal": tpl("g" * half, "t", "c" * half)})
        assert len(p) == 1 and "guarded" in p[0], f"V11b guarded 成品超標要抓到：{p}"
        p = lc(**{"research-goal": tpl("g", "t", "c", natural="接收者任務：trust。" + "n" * cap)})
        assert len(p) == 1 and "trust-goal" in p[0], f"V11b trust-goal 成品超標要抓到：{p}"
        # V11c 核對人構造的兩個漏網：區塊內有 ## 行、較早小節先提到標記並帶小 block
        p = lc(**{"research-goal": "```trust-goal\nz\n```\n研究專屬固定句（逐字）\n```goal-template\n接收者任務：guarded。g\n接收者任務：trust。t\n## 共用\n" + "c" * cap + "\n```\n"})
        assert len(p) == 2, f"V11c 區塊內 ## 行不得截斷量測：{p}"
        p = lc(**{"research-goal": "## 前言\n研究專屬固定句（逐字）見下\n```text\nx\n```\n## 固定句\n研究專屬固定句（逐字）\n```trust-goal\n" + "n" * (cap + 1) + "\n```\n"})
        assert len(p) == 1 and "trust-goal" in p[0], f"V11c 較早的同名提及不得遮住真正的固定句：{p}"
        p = lc(**{"research-run": "## 別的東西\nx\n"})
        assert len(p) == 1 and "research-run" in p[0] and "關鍵前綴結束標題" in p[0], f"V11 找不到關鍵前綴結束標題要報問題、不得靜默：{p}"
        lc(); (lc_root / "skills/rigor/SKILL.md").unlink()  # 還原合規後再抽掉一個檔，確認只報缺失
        p = length_contract_problems(lc_root)
        assert len(p) == 1 and "rigor" in p[0], f"V11 技能檔缺失要報問題、不拋例外：{p}"
        # V12 出貨驗證量的是「要發布的那個 commit」：HEAD 與工作樹分兩側注入，兩個方向都要抓到
        vr = t / "revrepo"; vr.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=vr, check=True)
        OVER = "## 核心\nx\n## 附錄\n" + "y" * (LENGTH_CONTRACTS["rigor"]["full_max"] + 1)  # 塞在附錄段，只撐爆全文、不碰核心段上限

        def put(**over):
            for nm, body in GOOD.items():
                d = vr / "skills" / nm
                d.mkdir(parents=True, exist_ok=True)
                (d / "SKILL.md").write_text(over.get(nm, body), encoding="utf-8", newline="\n")

        def snap():
            subprocess.run(["git", "add", "-A"], cwd=vr, check=True)
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "t"], cwd=vr, check=True)

        put(rigor=OVER); snap()  # HEAD 超標
        put()                    # 工作樹改回合規，但沒提交
        p = length_contract_problems(vr, rev="HEAD")
        assert len(p) == 1 and "rigor" in p[0] and "全文" in p[0], f"V12 HEAD 超標而工作樹已被改回合規時，對 HEAD 的判定不能跟著變綠：{p}"
        assert length_contract_problems(vr) == [], "V12 rev=None 仍要能量工作樹，否則自測的臨時技能樹測不到"
        snap(); put(rigor=OVER)  # HEAD 合規，工作樹被改壞但沒提交
        assert length_contract_problems(vr, rev="HEAD") == [], "V12 本機改到一半的工作樹，不得把要發布的 commit 拖成紅"
        assert length_contract_problems(vr), "V12 rev=None 要抓到工作樹自己的超標"
        # V13 走正式出貨入口（release.py verify → main）的兩側回歸。V12 只直接呼叫 helper：
        # 「main 不把 source 計入 exit」與「入口的 rev 退回讀工作樹」兩種變異，V12 與 V1b 都不會紅，這條補的就是那個洞。
        e = t / "entry"; e.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=e, check=True)
        home2, local2 = t / "e_home", t / "e_local"
        RIGOR = e / "skills/rigor/SKILL.md"

        def ship():  # 提交目前的工作樹，並把它重裝進三宿主位置：宿主副本永遠等於 HEAD，紅才只會來自長度契約
            subprocess.run(["git", "add", "-A"], cwd=e, check=True)
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "t"], cwd=e, check=True)
            subprocess.run(["git", "archive", "-o", str(t / "e.tar"), "HEAD"], cwd=e, check=True)
            with tarfile.open(t / "e.tar") as tf:
                want = {m.name: tf.extractfile(m).read() for m in tf if m.isfile()}
            for h, root in host_roots(version, home2, local2).items():
                sync(root, {n: b for n, b in want.items() if not (h == "agy" and n.startswith(".agents/"))})

        def sync(root: Path, want: dict):
            """讓 root 跟 want 完全一樣，只動不一樣的檔。整份刪掉重解壓要寫幾千個檔，是這支自檢最慢的地方。"""
            have = {}
            for d, dirs, files in os.walk(root, topdown=False):
                for n in files:
                    f = Path(d) / n
                    have[f.relative_to(root).as_posix()] = f
                for n in dirs:  # 多出來的空資料夾也算殘留
                    sub = Path(d) / n
                    if not any(k.startswith(sub.relative_to(root).as_posix() + "/") for k in want):
                        for k in [k for k, f in have.items() if sub in f.parents]:
                            have.pop(k).unlink()
                        sub.rmdir()
            for name, f in have.items():
                if name not in want and f.exists():
                    f.unlink()
            for name, body in want.items():
                f = root / name
                if name not in have or f.read_bytes() != body:
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_bytes(body)

        def cli():
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = main(["verify", "--home", str(home2), "--local", str(local2)])
            return rc, buf.getvalue()

        keep = R.ROOT
        try:
            R.ROOT = e  # main 的工作目錄寫死本體；這裡只換這一個讀取點，讓正式入口量臨時樹
            subprocess.run(["git", "archive", "-o", str(t / "e.tar"), "HEAD"], cwd=cwd, check=True)
            with tarfile.open(t / "e.tar") as tf:
                tf.extractall(e)  # 用本體 HEAD 的真結構起頭（manifest、hooks、全部技能），才不會把 L1/L2 的紅混進來
            # 只在真技能後面塞長附錄：frontmatter 留在原位，紅才只會來自長度契約，不會被 L2 的 skill 發現檢查搶走
            REAL = R.git_blob(cwd, "HEAD:skills/rigor/SKILL.md")[0].decode("utf-8").replace("\r\n", "\n")
            BLOAT = "\n## 附錄\n" + "y" * (LENGTH_CONTRACTS["rigor"]["full_max"] + 1)
            ship()
            rc, out = cli()
            assert rc == 0, f"V13 基準：HEAD 合規、三宿主與 HEAD 一致時，正式入口必須 exit 0：{rc}\n{out}"
            # status 也要看得見來源維（R4-m01）：合規時打勾，超標時打叉——兩個方向都要，缺一邊都可能是永綠或永紅
            assert "✓ 來源長度契約" in " ".join(status(e)), f"V13 status 要報來源長度維合規：{status(e)}"
            RIGOR.write_text(REAL + BLOAT, encoding="utf-8", newline="\n")
            ship()
            rc, out = cli()
            assert rc == 1, f"V13 三宿主全綠、唯獨來源長度紅時，正式入口必須 exit 1（main 忽略 source 的變異要在這裡紅）：{rc}\n{out}"
            assert "[release] source length: fail" in out, f"V13 來源長度要從正式入口報出來：{out}"
            assert not [l for l in out.splitlines() if ": fail" in l and not l.startswith("[release] source")], f"V13 此時三宿主必須全綠，否則測不到 source 自己撐起 exit：{out}"
            stln = " ".join(status(e))
            assert "✗ 來源長度契約" in stln and "rigor" in stln, \
                f"V13 來源超標時 status 必須打叉並講出是哪個技能（三宿主全綠不該掩住它）：{stln}"
            RIGOR.write_text(REAL, encoding="utf-8", newline="\n")  # 工作樹改回合規，HEAD 仍超標
            rc, out = cli()
            assert rc == 1, f"V13 本機把工作樹改回合規，不得讓要發布的 commit 變綠（入口 rev 退回工作樹的變異要在這裡紅）：{rc}\n{out}"
            ship(); RIGOR.write_text(REAL + BLOAT, encoding="utf-8", newline="\n")  # HEAD 合規（已提交），工作樹被改壞但沒提交
            rc, out = cli()
            assert rc == 0, f"V13 未提交的工作樹超標，不得把出貨驗證拖紅：{rc}\n{out}"

            def cli2(*extra):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc2 = main(["verify", "--home", str(home2), "--local", str(local2), *extra])
                return rc2, buf.getvalue()

            # V13b 選項矩陣（2026-11-30 審查 R3-m01）：上面只走過預設全量，main 的選項解析從沒被測過。
            rc, out = cli2("--host", "codex")
            assert rc == 0 and not [l for l in out.splitlines() if l.startswith("[release] claude ")], \
                f"V13b --host 沒過濾掉別的宿主：{out}"
            rc, out = cli2("--level", "1")
            assert rc == 0 and " codex loaded:" not in out, f"V13b --level 1 不該跑 L2：{out}"
            rc, out = cli2("--level", "2")
            assert rc == 0 and " codex installed:" not in out, f"V13b --level 2 不該跑 L1：{out}"
            rc, out = cli2("--level", "nope")
            assert rc == 2, f"V13b 不認識的 --level 必須 exit 2，不能默默當成 all：{rc}"
            rc, out = cli2("--rev", "HEAD")    # 只測「選項被解析、會回報身分」；真正的預檢（不同 SHA、不動狀態檔）在 V13c
            assert rc == 0 and "核驗對象" in out, f"V13b --rev 要能預檢並回報核驗身分：{rc}\n{out}"
            # 全部宿主被狀態檔判 ok 時 --retry-failed 會整個跳過；那一瞬間只剩來源維撐 exit。
            # 若那時候來源紅卻回 0，「只重試壞的」這條路就變成出貨驗證的假綠入口。
            RIGOR.write_text(REAL + BLOAT, encoding="utf-8", newline="\n")
            ship()                            # 把超標提交成 HEAD：先讓完整 verify 跑過一次，狀態檔才会有全綠的宿主
            bloated = R.git("rev-parse", "HEAD", cwd=e).stdout.strip()
            rc, out = cli()
            assert rc == 1, f"V13b 基準（來源紅）要紅，否則 --retry-failed 那條測不到東西：{rc}\n{out}"
            rc, out = cli2("--retry-failed")
            assert rc == 1, f"V13b 宿主全被 --retry-failed 跳過時，來源維要獨自撐住 exit 1：{rc}\n{out}"
            assert not [l for l in out.splitlines() if ": fail" in l and not l.startswith("[release] source")], \
                f"V13b 此處必須是「真的全跳過」（無宿主級 fail 行），否則測的不是來源維撐場：{out}"
            # 2026-11-30 審查 R4-M05：只斷言「沒有 fail 行」不夠——把 --retry-failed 當成「全部重跑」也會通過。
            # 這裡要的是零宿主核驗：狀態檔已判 ok 的宿主一個都不該再被量過。
            assert not [l for l in out.splitlines() if any(f"[release] {h} " in l for h in HOSTS)], \
                f"V13b --retry-failed 應該零宿主核驗，卻出現宿主行（代表它把好的也重跑了）：{out}"
            # V13c 預檢要拿「與 HEAD 不同的 SHA」來驗（2026-11-30 審查 R4-M02／R4-M05）。
            # 上面那條 `--rev HEAD` 與預設同解：查不出「預檢根本沒換 commit」，也查不出「預檢覆寫正式狀態檔」。
            RIGOR.write_text(REAL, encoding="utf-8", newline="\n")
            ship()                            # 把工作樹（改回合規）提交成 HEAD＝合規版，與超標的候選 SHA 不同
            rc, out = cli()
            assert rc == 0, f"V13c 基準：合規的 HEAD 要 exit 0：{rc}\n{out}"
            state_ok = STATE.read_bytes()
            rc, out = cli2("--rev", bloated)  # 預檢那筆超標的候選，它與 HEAD 是兩個 SHA
            assert rc == 1 and "source length: fail" in out, \
                f"V13c 預檢非 HEAD 的候選 commit 要抓到來源紅（與 HEAD 同解的變異要在這裡紅）：{rc}\n{out}"
            assert f"rev={bloated[:7]}" in out and "這不是 HEAD" in out, \
                f"V13c 預檢要講清楚量的是非 HEAD 的 SHA：{out}"
            assert STATE.read_bytes() == state_ok, \
                "V13c 預檢覆寫了正式狀態檔：狀態以 (version, commit) 為鍵，land 之後的正式核驗會失去基準"
            RIGOR.write_text(REAL, encoding="utf-8", newline="\n")
            # V14 `.mcp.json`（第 8 輪審查 R8-M09）：這顆檔既不在 DIST_RE 也不在 TOP_FILES，過去 L1 完全沒比它，
            # 宿主副本被改也照樣宣稱一致；而它是宿主真的會讀的設定檔。本體 HEAD 沒有追蹤它，所以「來源有追蹤」
            # 這一側的假提交用 plumbing 建在 e（tempfile 的隔離 repo），不經工作樹、不碰正式 index、也不用 --no-verify。
            MCP_BYTES = b'{"mcpServers":{"sle-demo":{"command":"sle"}}}\n'
            TAMPERED = b'{"mcpServers":{"tampered":{"command":"evil"}}}\n'
            head0 = R.git("rev-parse", "HEAD", cwd=e).stdout.strip()
            roots2 = host_roots(version, home2, local2)

            def plumb(*args: str, stdin: bytes | None = None) -> str:
                r = subprocess.run(["git", *args], cwd=e, capture_output=True, input=stdin,
                                   env={**os.environ, "GIT_INDEX_FILE": str(t / "v14.index")})
                if r.returncode:
                    raise SystemExit(f"[release_verify] V14 假提交失敗：git {' '.join(args)}："
                                     f"{r.stderr.decode(errors='replace').strip()}")
                return r.stdout.decode().strip()

            # 正向基準：來源有追蹤、三宿主都裝了這顆檔且內容一致 → 必須全綠（把它納入清單之後不能反過來誤殺）
            plumb("read-tree", head0)
            plumb("update-index", "--add", "--cacheinfo", f"100644,{R.hash_blob(e, MCP_BYTES)},.mcp.json")
            head_mcp = plumb("commit-tree", plumb("write-tree"), "-p", head0, "-m", "V14")
            plumb("update-ref", "HEAD", head_mcp)
            for root in roots2.values():
                (root / MCP_FILE).write_bytes(MCP_BYTES)
            assert MCP_FILE in source_files(e, head_mcp, install_root=roots2["codex"]), \
                "V14 來源有追蹤、安裝處也確實有這顆檔時，它必須進 L1 的逐檔比對清單"
            rc, out = cli()
            assert rc == 0, f"V14 來源有追蹤 .mcp.json、安裝副本內容一致時必須 exit 0（{head_mcp[:7]}）：{rc}\n{out}"
            # 反向：安裝副本的內容被改 → L1 必須紅，而且要點名這一顆檔（不得仍宣稱該安裝副本一致）
            (roots2["codex"] / MCP_FILE).write_bytes(TAMPERED)
            r14 = l1("codex", roots2["codex"], e, version)
            assert r14["status"] == "fail" and r14["diff"] == [MCP_FILE], \
                f"V14 安裝副本的 .mcp.json 被改，L1 必須紅並點名該檔：{r14}"
            rc, out = cli2("--host", "codex")
            assert rc == 1 and "codex installed: fail" in out and MCP_FILE in out, \
                f"V14 同一件事從正式入口也必須紅並講出檔名：{rc}\n{out}"
            # 正向對照：來源有追蹤、但這個宿主根本沒裝這顆檔 → 缺檔與夾帶都不算，必須仍通過
            (roots2["codex"] / MCP_FILE).unlink()
            r14 = l1("codex", roots2["codex"], e, version)
            assert r14["status"] == "ok" and not r14["missing"] and not r14["extra"], \
                f"V14 不安裝 .mcp.json 的宿主不得被誤殺：{r14}"
            # 正向：來源完全沒追蹤 .mcp.json（回到 V14 之前的 HEAD）→ 不納入清單，安裝處也沒有時不紅
            plumb("update-ref", "HEAD", head0)
            (roots2["codex"] / MCP_FILE).write_bytes(MCP_BYTES)  # 安裝處有檔，排除它的理由才只剩「來源沒追蹤」
            assert MCP_FILE not in source_files(e, "HEAD", install_root=roots2["codex"]), \
                "V14 來源沒追蹤 .mcp.json 時不該把它塞進比對清單"
            (roots2["codex"] / MCP_FILE).unlink()  # 真的不安裝該檔的宿主（有檔卻來源沒追蹤是夾帶，V5c 已守）
            rc, out = cli2("--host", "codex")
            assert rc == 0, f"V14 來源沒追蹤、安裝處也沒有時必須 exit 0：{rc}\n{out}"
            # fail-closed：git exit 非 0 時「查不了」不得被讀成「沒有差異」。兩條讀取點分開測：
            # ① 來源清單就讀不出來（ls-tree exit 128）→ 整個判定必須紅，不得綠給你看
            gone = l1("codex", roots2["codex"], e, version, rev=R.NULL_BLOB)
            assert gone["status"] == "fail" and "讀不出來源清單" in gone.get("detail", ""), \
                f"V14 來源清單讀不出來必須紅，不得唸成沒差異：{gone}"
            # ② ls-tree 讀得到清單、只有單顆 blob 讀不出來（mktree --missing 塞一顆不存在的內容物件）
            #    → 必須進 diff／unreadable，不能被 git_blob 的「不存在」分支當成「這宿主不需要這顆檔」跳過
            ent = "\n".join(f"100644 blob {R.NULL_BLOB}\t{MCP_FILE}" if ln.endswith("\t" + MCP_FILE) else ln
                            for ln in R.git("ls-tree", head_mcp, cwd=e).stdout.splitlines() if ln) + "\n"
            broken = plumb("commit-tree", plumb("mktree", "--missing", stdin=ent.encode()), "-p", head0, "-m", "V14-broken")
            (roots2["codex"] / MCP_FILE).write_bytes(MCP_BYTES)  # 宿主有裝這顆檔，紅才只可能來自來源讀取失敗
            bad = l1("codex", roots2["codex"], e, version, rev=broken)
            assert bad["status"] == "fail" and bad["diff"] == [MCP_FILE] and bad.get("unreadable"), \
                f"V14 單顆 blob 讀不出來必須進 diff／unreadable，不得解讀成沒差異：{bad}"
            (roots2["codex"] / MCP_FILE).unlink()
        finally:
            R.ROOT = keep
    # V15 L2 鉤子註冊逐事件核對：真實設定原版綠，每種突變各自紅（只在記憶體突變，不寫檔）
    import copy
    hs = {h: hook_config(h, lambda f: (R.ROOT / f).read_text(encoding="utf-8")) for h in HOSTS}
    for h in hs:
        assert not hook_registration_problems(h, hs[h], True), f"V15 原版 {h} 必須綠：{hook_registration_problems(h, hs[h], True)}"
    def mut(h, fn):
        c = copy.deepcopy(hs[h]); fn(c); return hook_registration_problems(h, c, True)
    def drop(c, ev, script):
        for g in ([c["hooks"]] if "hooks" in c else c.values()):
            g[ev] = [n for n in g.get(ev, []) if script not in json.dumps(n)]
    def set_m(c, ev, script, m):
        for g in ([c["hooks"]] if "hooks" in c else c.values()):
            for n in g.get(ev, []):
                if script in json.dumps(n):
                    n["matcher"] = m
    def move_kb(c):
        n = c["hooks"].pop("UserPromptSubmit"); c["hooks"]["Stop"] = n
    def add_idx(c):
        c["hooks"]["PostToolUse"].append({"hooks": [{"type": "command", "command": "python hooks/post_tool_use_index.py"}]})
    def strip_wf(c):
        n = c["sle-kb-hooks"]["PostToolUse"][0]; n["matcher"] = "|".join(t for t in n["matcher"].split("|") if t != "write_file")
    for name, h, fn in (("刪 claude PostToolUse kb", "claude", lambda c: drop(c, "PostToolUse", "kb_hooks.py")),
                        ("kb 移離 UserPromptSubmit", "claude", move_kb),
                        ("PostToolUse 加回 post_tool_use_index", "claude", add_idx),
                        ("刪 codex 搜尋服務", "codex", lambda c: drop(c, "PostToolUse", "codex_search_service.py")),
                        ("codex 搜尋服務 matcher 少 Bash", "codex", lambda c: set_m(c, "PostToolUse", "codex_search_service.py", "shell|exec_command|apply_patch")),
                        ("codex 搜尋服務 matcher 少 PowerShell", "codex", lambda c: set_m(c, "PostToolUse", "codex_search_service.py", "Bash|shell|exec_command|apply_patch")),
                        ("claude 搜尋提示 matcher 少 PowerShell", "claude", lambda c: set_m(c, "PostToolUse", "kb_hooks.py", "Grep|Bash|Write|Edit|MultiEdit|apply_patch|AskUserQuestion|ExitPlanMode")),
                        ("agy PostToolUse 拿掉 write_file", "agy", strip_wf),
                        ("agy 刪 PreInvocation", "agy", lambda c: drop(c, "PreInvocation", "kb_hooks.py")),
                        ("kb PostToolUse matcher 改 NeverMatch", "claude", lambda c: set_m(c, "PostToolUse", "kb_hooks.py", "NeverMatch")),
                        ("向量鉤子掛在 PostToolUseFailure", "claude", lambda c: c["hooks"].setdefault("PostToolUseFailure", []).append(
                            {"hooks": [{"type": "command", "command": "python hooks/post_tool_use_index.py"}]})),
                        ):
        assert mut(h, fn), f"V15 突變「{name}」必須讓 L2 判紅"
    for name, h, fn in (("notes 守門 matcher 改 Nothing", "claude", lambda c: set_m(c, "PreToolUse", "pre_tool_use_notes_guard.py", "Nothing")),):
        assert mut(h, fn), f"V15 突變「{name}」必須讓 L2 判紅"
    assert not mut("claude", lambda c: set_m(c, "PostToolUse", "kb_hooks.py", "*")), "V15 萬用 matcher * 應視為全部工具"
    # 經正式 l2() 入口：安裝副本的 matcher 被改壞要判 fail
    with tempfile.TemporaryDirectory() as td:
        inst = Path(td) / "inst"
        stage(inst, R.ROOT)
        import subprocess as sp
        sample = Path(td) / "sample"
        sample.mkdir()
        for name in (R.VERSIONED[0], "scripts/test.bak", "scripts/.env.local", "scripts/.sle.bak-old/file.py"):
            f = sample / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text('{"version":"0.0.1"}', encoding="utf-8")
        for args in (["init", "-q"], ["add", "-f", "."], ["-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "sample", "--no-gpg-sign"]):
            sp.run(["git", *args], cwd=sample, check=True)
        clean = stage(Path(td) / "clean", sample)
        assert not (clean / "scripts").exists()
        verified = l1("agy", clean, sample, "0.0.1")
        assert verified["status"] == "ok", verified
        assert l2("claude", inst, R.ROOT)["status"] == "ok", f"V15 l2 原版副本應 ok：{l2('claude', inst, R.ROOT)}"
        assert l2("codex", inst, R.ROOT)["status"] == "ok", f"V15 l2 原版副本應 ok：{l2('codex', inst, R.ROOT)}"
        for h, f in (("claude", "hooks/claude-search-hooks.json"), ("codex", "hooks/codex-search-hooks.json"), ("claude", "hooks/claude-codex-hooks.json")):
            whole = (inst / f).read_text(encoding="utf-8")
            c = json.loads(whole); c["hooks"]["PostToolUse"][0]["matcher"] = "NeverMatch"
            (inst / f).write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
            assert l2(h, inst, R.ROOT)["status"] != "ok", f"V15 l2 入口：{f} 的 matcher 改壞仍判 ok"
            (inst / f).write_text(whole, encoding="utf-8")
        for h, name, fn in (("codex", "檢查叫的服務不存在", lambda m: m.update(mcpServers={"renamed": m["mcpServers"]["sle_search_hint"]})),
                            ("codex", "設定檔只剩共用那份", lambda m: m.update(hooks=m["hooks"][:1])),
                            ("claude", "設定檔寫回舊的單一檔名", lambda m: m.update(hooks=m["hooks"][0]))):
            manifest = inst / f".{h}-plugin/plugin.json"
            whole = manifest.read_text(encoding="utf-8")
            m = json.loads(whole); fn(m)
            manifest.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
            assert l2(h, inst, R.ROOT)["status"] != "ok", f"V15 l2 入口：{h} {name}仍判 ok"
            manifest.write_text(whole, encoding="utf-8")
        assert l2("codex", inst, R.ROOT)["status"] == "ok", "V15 l2 入口：改回來要恢復 ok，否則上面的紅是別的原因"
    print("[release_verify] self-check OK（V1–V15）")


if __name__ == "__main__" and "--self-check" in sys.argv:
    with R.fast_reads():
        self_check()
