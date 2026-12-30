#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SLE 知識鉤子：在新任務、搜尋後、提問／寫卡前、新建工具或主報告前，把三份知識目錄的相關列提示給 agent；寫出成果檔時提醒寫卡。

只提示、從不阻擋（不輸出 deny／block）。檢索無命中、非 SLE 專案、審查臂或名單外子代理、任何例外 → 無輸出、exit 0。
無角色只給一般方法，不檢索也不記狀態。一支腳本服務三個宿主，依 payload 判斷宿主與事件：
- Claude Code／Codex：UserPromptSubmit、PreToolUse、PostToolUse、SessionStart（hookSpecificOutput.additionalContext）
- Antigravity：PreInvocation、SessionStart（injectSteps）；PostToolUse 不能注入，只記錄，等可注入的事件補注
去重：同一提問內、同一代理身分，同一列在來源檔沒改時只推一次；新提問或明示壓縮、清除後重新提示。狀態在 `.rsx/run/kb-hooks/`（不進 git）。
change：sle-native-knowledge-index、sle-kb-hardening-gemini-cli-retirement。測試：hooks/test_kb_hooks.py。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import tempfile
import time
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


def _load_kb():
    """kb_index 用得到才匯入：多數工具事件（主代理沒有角色訊號、不是寫檔）什麼都不必查就結束。"""
    global K, WORK_AGENTS
    import kb_index as K
    WORK_AGENTS = K.WORK_AGENTS  # 正本在 kb_index；審查席不在名單內，所以保持靜默


def __getattr__(name: str):  # 外部（自檢）取 K／WORK_AGENTS 時才載入
    if name in ("K", "WORK_AGENTS"):
        _load_kb()
        return globals()[name]
    raise AttributeError(name)

NOTE = "[SLE 知識目錄] 相關線索不是證據，引用前請讀原件。"
SEDIMENT = "[SLE 知識沉澱] 讓接手者能從現況找到成果。可複用的發現、負結果或方法連回原卡及證據，沒有值得記的就略過。"
SEDIMENT_DECISION = "[SLE 知識沉澱] 影響後續工作的定案，請在 `.rsx/user-decisions/` 保留使用者原話。"
STRICT = "--strict" in sys.argv[1:]  # codex_search_service.py 代跑時帶：沒查成要拋錯，不能和「沒命中」一樣靜默
BUILD_WAIT_S = 25  # --strict 時等別人建目錄最多幾秒，要比 codex_search_service.py 的 LIMIT 短，才說得出原因
MAX_ROWS = 5  # 每次注入的總列數上限（跨三份目錄）
LOCK_WAIT_S = 2.0  # 等狀態鎖的上限；自檢調小，免得故意占鎖的情境白等
# 普通工作子代理名單（Q12，正本 kb_index.WORK_AGENTS）：只放實作與查找；verifier、general-purpose（審查補位席）與
# 任何評估、挑錯、證偽角色（plan、sle:falsifier 等）都不放。-terra 是 Codex 同角色的另一模型。

WRITE_TOOLS = {"write", "edit", "multiedit", "apply_patch", "write_file", "write_to_file",
               "replace_file_content", "multi_replace_file_content", "notebookedit"}
SHELL_TOOLS = {"bash", "powershell", "shell", "run_command", "exec_command"}
GREP_TOOLS = {"grep", "grep_search", "codebase_search"}
ASK_TOOLS = {"askuserquestion", "exitplanmode"}
_SEARCH_CMDS = {"grep", "rg", "egrep", "findstr", "ag", "ack", "git"}
_NOTIFY_RE = re.compile(r"^\s*<(task-notification|side-sessions-event|ci-monitor-event|system-reminder)\b")


# ---------- 宿主與事件 ----------

_AGY_ARGS = {"preinvocationhookargs": "PreInvocation", "pretoolhookargs": "PreToolUse",
             "posttoolhookargs": "PostToolUse", "sessionstarthookargs": "SessionStart"}


def normalize(p: dict) -> dict:
    """AGY 的欄位可能在頂層、`common` 或 `<事件>HookArgs` 底下（protobuf JSON，大小寫兩種）：攤平成一層，頂層優先。"""
    # 只展開宿主事件封套，絕不把工具內容當成代理身分。
    layers = [p]
    flat = {}
    event = None
    for d in layers:
        for k, v in d.items():
            kind = _AGY_ARGS.get(k.replace("_", "").lower())
            if k == "common" or kind:
                if not isinstance(v, dict) or (kind and event and event != kind):
                    return {}
                event = kind or event
                layers.append(v)
            if k in _BOUNDARY and k in flat and flat[k] != v:
                return {}
            flat.setdefault(k, v)
    for camel, snake in (*_ALIASES.items(), ("workspacePaths", "workspace_paths")):
        if camel in flat and flat.setdefault(snake, flat[camel]) != flat[camel]:
            return {}
    for k, v in list(flat.items()):  # snake_case 也收
        if "_" in k and k not in ("hook_event_name", "tool_name", "tool_input", "session_id", "agent_id", "agent_type"):
            flat.setdefault(re.sub(r"_(\w)", lambda m: m.group(1).upper(), k), v)
    if event and flat.setdefault("hookEventName", event) != event:
        return {}
    return flat


_ALIASES = {"agentId": "agent_id", "agentType": "agent_type", "threadSource": "thread_source", "agentRole": "agent_role"}
_IDENTITY = set(_ALIASES) | set(_ALIASES.values())
_BOUNDARY = _IDENTITY | {"cwd", "workspacePaths", "workspace_paths"}


def _can_hint(p: dict) -> bool:
    """只採宿主傳來的角色訊號。對話編號、題幹和工作目錄都無法區別主持與審查。"""
    if any(p[k] is None for k in _IDENTITY.intersection(p)):
        return False
    source, role = p.get("thread_source"), p.get("agent_role")
    if "agent_id" not in p and "agent_type" not in p:
        return source == "user" and role is None
    aid, kind = p.get("agent_id"), p.get("agent_type")
    _load_kb()
    return (isinstance(aid, str) and bool(aid.strip()) and isinstance(kind, str)
            and kind.lower() in WORK_AGENTS and role in (None, kind) and source in (None, "subagent"))


def classify(p: dict) -> tuple[str, str]:
    """回 (host, event)；event ∈ prompt／pre_tool／post_tool／session_start／""。"""
    if "hookEventName" in p and "hook_event_name" not in p:
        ev = str(p.get("hookEventName"))
        return "agy", {"PreInvocation": "prompt", "PostToolUse": "post_tool", "PreToolUse": "pre_tool",
                       "SessionStart": "session_start"}.get(ev, "")
    ev = str(p.get("hook_event_name") or "")
    return "claude", {"UserPromptSubmit": "prompt", "PreToolUse": "pre_tool", "PostToolUse": "post_tool",
                      "SessionStart": "session_start"}.get(ev, "")


def emit(host: str, p: dict, text: str) -> str:
    if host == "agy":
        return json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": text}}]}, ensure_ascii=False)
    ev = p.get("hook_event_name") or ""
    return json.dumps({"hookSpecificOutput": {"hookEventName": ev, "additionalContext": text}}, ensure_ascii=False)


def _tool(p: dict) -> tuple[str, dict]:
    name = str(p.get("tool_name") or p.get("toolName") or (p.get("toolCall") or {}).get("name") or "")
    ti = p.get("tool_input") or p.get("toolInput") or (p.get("toolCall") or {}).get("args") or {}
    return name, ti if isinstance(ti, dict) else {}


# 碩班 scripts/project_governance.py 的 patch_text 有同樣用途：宿主換欄位名時兩邊都要改。
def _patch_text(ti: dict) -> str:
    patch = ti.get("patch") or ti.get("input") or ti.get("command")
    return patch if isinstance(patch, str) else ""


def _paths(ti: dict) -> list[str]:
    out = [str(ti[k]) for k in ("file_path", "path", "TargetFile", "target_file", "filePath", "absolute_path") if isinstance(ti.get(k), str)]
    if patch := _patch_text(ti):
        out += [x.rstrip("\r") for x in re.findall(r"^\*\*\* (?:Add|Update) File: (.+)$", patch, re.M)]  # CRLF 的 patch
    return out


def project_root(p: dict) -> Path | None:
    """只採宿主提供的工作區。不可從目標檔或繼承的環境變數猜專案。"""
    paths = p.get("workspacePaths")
    if "workspacePaths" in p and (not isinstance(paths, list) or not paths):
        return None
    root = None
    for raw in ([p["cwd"]] if "cwd" in p else []) + (paths or []):
        if not isinstance(raw, str) or not Path(raw).is_absolute() or not Path(raw).is_dir():
            return None
        here = K.find_root(raw)
        if not here or (root and here != root) or (here / ".rsx/sle.lock").resolve() != here / ".rsx/sle.lock":
            return None
        root = here
    return root


# ---------- 狀態 ----------

def _state_path(root: Path, p: dict) -> Path | None:
    """沒有 session id 就沒有狀態：不去重、不記沉澱活動（共用一份會讓不相干的對話互相壓掉提示）。"""
    sid = str(p.get("session_id") or p.get("conversationId") or "")
    if not sid:
        return None
    aid = str(p.get("agent_id") or "")
    key = hashlib.sha256(f"{sid}:{aid}".encode()).hexdigest()[:16]
    sp = root / ".rsx" / "run" / "kb-hooks" / f"{key}.json"
    return sp if K.inside(root, sp) else None  # .rsx/run 被連到專案外：不落狀態


def _load(sp: Path | None) -> dict:
    if sp is None:
        return {}
    try:
        return json.loads(sp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(sp: Path | None, st: dict) -> None:
    if sp is None:
        return
    sp.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(sp.parent), prefix=".st-", suffix=".tmp")  # 排他建立的新檔，不會沿著既有連結寫
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(st, ensure_ascii=False))
        os.replace(tmp, sp)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _lock(sp: Path | None) -> int | None:
    """狀態交易鎖（每個狀態檔一把）：非阻塞鎖自己重試最多 LOCK_WAIT_S 秒；等不到回 None，呼叫端照常輸出但不去重、不寫狀態。"""
    if sp is None:
        return None
    end = time.monotonic() + LOCK_WAIT_S
    while True:
        fd = K._acquire(sp.with_suffix(".lock"))
        if fd is not None or time.monotonic() > end:
            return fd
        time.sleep(0.05)


def _sweep(root: Path) -> None:
    """SessionStart 順手刪 7 天沒動的狀態檔：子代理各一份，不清會只增不減。
    只刪 .json，而且要先拿到它的鎖、在鎖內重查時間；鎖檔本身不刪（刪了別人手上的鎖會失去互斥）。"""
    d = root / ".rsx" / "run" / "kb-hooks"
    if not K.inside(root, d):
        return
    old = time.time() - 7 * 86400
    for f in d.glob("*.json"):
        try:
            if f.stat().st_mtime >= old:
                continue
            fd = K._acquire(f.with_suffix(".lock"))
            if fd is None:
                continue
            try:
                if f.stat().st_mtime < old:
                    f.unlink()
            finally:
                K._release(fd)
        except OSError:
            pass


def _h(root: Path, row: str) -> str:
    """去重鍵＝列文字＋索引器的來源版本（大小、修改時間；資料夾含過濾後子檔）：正文改了、標題沒變，也會再推。"""
    _head, sep, path = row.rpartition(" → `")
    ver = K._stat_key(root / path.rstrip("`"), root) if sep else []
    return hashlib.sha1(f"{row}\0{ver}".encode("utf-8")).hexdigest()[:12]


# ---------- 文字擷取 ----------

def _shell(esc: str) -> tuple[re.Pattern, re.Pattern]:
    """一種殼的拆字規則。esc 是讓引號不算數的符號：Bash 用反斜線，PowerShell 用反引號，它的反斜線只是路徑。"""
    quoted = rf"""'([^']*)'|"((?:{esc}.|[^"{esc}])*)"|{esc}([^\n])"""
    # 依序是：註解、隔開前後兩段的符號、一個字、落單的引號
    return re.compile(rf"""(?<![^\s|;&])#[^\n]*|[|;&\n]+|(?:{quoted}|[^\s|;&'"])+|['"]""", re.S), re.compile(quoted, re.S)


_SHELLS = (_shell(r"\\"), _shell("`"))  # Bash、PowerShell


def _segments(cmd: str, shells: tuple) -> list[list[str]]:
    """把指令切成一段一段的字。引號裡的 | ; && 換行是內容，不切。

    shell、run_command 這類工具名看不出是哪種殼，所以照順序試，引號都成對才算數。"""
    tries = []
    for token, quoted in shells:
        segs, paired = [[]], True
        for m in token.finditer(cmd):
            if m[0] in ("'", '"'):
                paired = False
            elif m[0][0] in "#|;&\n":
                segs.append([])
            else:
                segs[-1].append(quoted.sub(r"\1\2\3", m[0]))
        if paired:
            return segs
        tries.append(segs)
    if "\n" in cmd:  # 多半是內嵌的文字裡有落單的引號，逐行再試，別行就不受影響
        return [seg for line in cmd.split("\n") for seg in _segments(line, shells)]
    return tries[0]


def search_text(name: str, ti: dict) -> str:
    """搜尋工具的查詢字串；不是搜尋就回空字串。"""
    n = name.lower()
    if n in GREP_TOOLS:
        return str(ti.get("pattern") or ti.get("query") or ti.get("Query") or "")
    if n not in SHELL_TOOLS:
        return ""
    cmd = str(ti.get("command") or ti.get("CommandLine") or ti.get("cmd") or "")
    out = []
    for toks in _segments(cmd, _SHELLS[::-1] if n == "powershell" else _SHELLS):
        for i, tk in enumerate(toks):
            base = os.path.basename(tk).lower().removesuffix(".exe")
            if base in _SEARCH_CMDS:
                rest = toks[i + 1:]
                if base == "git":
                    if not rest or rest[0] != "grep":
                        break
                    rest = rest[1:]
                pat = next((x for j, x in enumerate(rest) if not x.startswith("-") and (j == 0 or rest[j - 1] not in ("-e", "-f", "-g", "--glob", "-t", "--type", "-A", "-B", "-C", "-m"))), "")
                if "-e" in rest:
                    pat = rest[rest.index("-e") + 1] if rest.index("-e") + 1 < len(rest) else pat
                out.append(pat)
                break
            if base == "select-string":
                rest = toks[i + 1:]
                if "-Pattern" in rest and rest.index("-Pattern") + 1 < len(rest):
                    out.append(rest[rest.index("-Pattern") + 1])
                break
    return " ".join(x for x in out if x)


def ask_text(name: str, ti: dict) -> str:
    if name.lower() == "exitplanmode":
        return str(ti.get("plan") or "")[:2500]
    parts = []
    for q in ti.get("questions") or []:
        if isinstance(q, dict):
            parts += [str(q.get("question") or ""), str(q.get("header") or "")]
            for o in q.get("options") or []:
                if isinstance(o, dict):
                    parts += [str(o.get("label") or ""), str(o.get("description") or "")]
    return "\n".join(x for x in parts if x)


def _content(ti: dict) -> str:
    return str(ti.get("content") or ti.get("new_string") or ti.get("CodeContent") or ti.get("ReplacementContent") or "")[:2500]


def _rel(root: Path, raw: str, cwd: str | None = None) -> str | None:
    """相對路徑以宿主給的 cwd 為基準（不用鉤子行程自己的工作目錄）。"""
    try:
        p = Path(raw)
        if not p.is_absolute():
            p = Path(cwd or root) / p
        rel = p.relative_to(root)
        if ".." in rel.parts or p.resolve() != p or K.find_root(p.parent) != root:
            return None
        return rel.as_posix()
    except (ValueError, OSError):
        return None


def _is_card(root: Path, rel: str) -> bool:
    """卡：CARD_DIRS 底下，或命中索引器的實驗卡來源（EXP-*.md、實驗 README）——和索引器用同一份規則。"""
    if any(rel.startswith(d + "/") for d in K.CARD_DIRS):
        return True
    return any(Path(rel).match(g) for _t, gs, kind in K._sources(root)["index"] if kind == "exp" for g in gs)


def _is_output(root: Path, rel: str) -> bool:
    """成果檔：`reports/` 或實驗目錄底下、不是卡、不是工具腳本或測試（沉澱提醒的觸發點）。"""
    ed = K._lock_keys(root).get("experiments_dir", "").strip("/\\")
    dirs = {"reports", "experiments", ".rsx/experiments"} | ({ed} if ed else set())
    path = Path(rel)
    name = path.name
    return (Path("reports/_handoff") not in path.parents and any(Path(d) in path.parents for d in dirs)
            and not _is_card(root, rel)
            and not rel.endswith(K.TOOL_EXT) and not name.startswith("test_"))


def _report_query(raw: str, ti: dict) -> str:
    """短標題避免長正文稀釋命中，多檔補丁只取本檔新增段。"""
    body = _content(ti)
    if patch := _patch_text(ti):
        added = re.search(r"^\*\*\* Add File: " + re.escape(raw) + r"(?:\r?\n|\Z)", patch, re.M)
        if not added:
            return ""
        block = re.split(r"^\*\*\* ", patch[added.end():added.end() + 2500], maxsplit=1, flags=re.M)[0]
        body = re.sub(r"^\+", "", block, flags=re.M)
    title = K._H1_RE.search(K._FM_RE.sub("", body, count=1))
    return Path(raw).stem.replace("_", " ") + (" " + title[1].strip()[:120] if title else "")


def _is_new_tool(root: Path, rel: str, raw: str) -> bool:
    if (root / rel).exists() or not rel.endswith(K.TOOL_EXT) or Path(rel).name.startswith("test_"):
        return False
    globs = [g for _t, gs, kind in K._sources(root)["assets"] if kind == "tool" for g in gs]
    return any(Path(rel).match(g) for g in globs)


def _pick(root: Path, queries: list[tuple[str, str, int]], pushed: set[str], limit: int = MAX_ROWS) -> list[str]:
    """每個查詢只看前 k 名（推過的丟掉，不拿排名外的列遞補）；先輪流每個有命中的查詢各取一列，再依序補到 MAX_ROWS。"""
    cands = []
    for text, cat, k in queries:
        if text.strip():
            cands.append([r for r in K.query(root, text, cat, k) if _h(root, r) not in pushed])
    rows: list[str] = []
    for i in range(max((len(c) for c in cands), default=0)):
        for c in cands:
            if i < len(c) and c[i] not in rows and len(rows) < limit:
                rows.append(c[i])
    return rows


# ---------- 主流程 ----------

def _method(host: str, ev: str, p: dict, root: Path) -> str:
    """純方法只靠本次事件，不查資料、不建立匿名提醒紀錄。"""
    if ev == "session_start":
        return emit(host, p, "[SLE] 按需查現況與原件，沿用同題成果。")
    name, ti = _tool(p)
    patch = name.lower() == "apply_patch"
    if patch:
        headers = re.findall(r"^\*\*\* (.+?)\r?$", _patch_text(ti), re.M)
        if len(headers) != 3 or headers[0] != "Begin Patch" or headers[2] != "End Patch" or not headers[1].startswith("Add File: "):
            return ""
        raw = headers[1][len("Add File: "):]
    else:
        raw = ti.get("file_path")
    if not isinstance(raw, str) or not (rel := _rel(root, raw, p.get("cwd"))):
        return ""
    path = Path(rel)
    report = path.parent == Path("reports") and path.suffix.lower() == ".md"
    if ev == "pre_tool" and not (root / path).exists():
        if report or (path.parent in (Path("scripts"), Path("tools")) and path.suffix in K.TOOL_EXT and not path.name.startswith("test_")):
            return emit(host, p, "[SLE] 新建前先查有無同題成果或可重用工具。")
    if ev == "post_tool" and report:
        result = p.get("tool_response")
        if not isinstance(result, dict) or result.get("success", True) is not True:
            return ""
        if any(result.get(k) for k in ("error", "is_error", "isError", "exit_code", "exitCode")):
            return ""
        if result.get("status", "success") not in ("success", "completed", "ok"):
            return ""
        created = result.get("type", "create" if patch else None) == "create" and (not patch or result.get("success") is True)
        if created:
            return emit(host, p, "[SLE] 有可複用的發現就連回原始證據，沒有就略過。")
    return ""


def _tool_queries(ev: str, name: str, ti: dict, root: Path, cwd: str | None, main_agent: bool) -> list[tuple[str, str, int]]:
    """這次工具事件要查什麼：(文字, 目錄, 列數)。空清單＝不查。只看事件本身，不碰狀態。"""
    n, out = name.lower(), []
    if ev == "post_tool":
        s = search_text(name, ti)
        out = [(s, "index", 3), (s, "assets", 2), (s, "decisions", 1)]
    elif ev == "pre_tool" and n in ASK_TOOLS:
        t = ask_text(name, ti)
        out = [(t, "decisions", 2), (t, "index", 2)]
    elif ev == "pre_tool" and n in WRITE_TOOLS:
        for raw in _paths(ti):
            rel = _rel(root, raw, cwd)
            if not rel:
                continue
            if _is_card(root, rel):
                t = Path(rel).stem + "\n" + _content(ti)
                out += [(t, "decisions", 2), (t, "index", 2)]
            elif (main_agent and n in ("write", "apply_patch") and Path(rel).parent == Path("reports")
                  and rel.lower().endswith(".md") and not (root / rel).exists()):
                out.append((_report_query(raw, ti), "assets", 3))
            elif _is_new_tool(root, rel, raw):
                out.append((Path(rel).stem.replace("_", " ") + "\n" + _content(ti), "assets", 3))
    return [q for q in out if q[0] and q[0].strip()]


def handle(p: dict) -> str:
    with contextlib.ExitStack() as scope:  # 這次觸發內共用的東西，離開就丟
        return _handle(p, scope)


def _handle(p: dict, scope: contextlib.ExitStack) -> str:
    if os.environ.get("SLE_COUNCIL_NESTED") == "1":
        return ""
    p = normalize(p)
    anonymous = _IDENTITY.isdisjoint(p)
    if not anonymous and not _can_hint(p):
        return ""
    host, ev = classify(p)
    if not ev or (host == "agy" and ev == "pre_tool"):
        return ""
    if anonymous and ev != "session_start" and (
            host == "agy" or ev == "prompt" or _tool(p)[0].lower() not in ("write", "apply_patch")):
        return ""
    _load_kb()
    root = project_root(p)
    if not root:
        return ""
    if anonymous:
        return _method(host, ev, p, root)
    scope.enter_context(K.reuse_elsewhere())
    name, ti = _tool(p)
    n = name.lower()
    main_agent = "agent_id" not in p
    tool_queries = _tool_queries(ev, name, ti, root, p.get("cwd"), main_agent)
    rels = [r for r in (_rel(root, raw, p.get("cwd")) for raw in _paths(ti)) if r] if ev == "post_tool" and n in WRITE_TOOLS else []
    made = main_agent and any(_is_output(root, r) for r in rels)  # 主代理剛寫出成果檔，可能要提醒沉澱
    # 大專案檢查目錄一次要好幾秒：沒有要查、也不會提醒的工具事件（多數指令）不檢查。
    # busy＝別人正在重建、或 gitignore 無法核實：這次只更新狀態，不檢索、不輸出。要在拿狀態鎖之前算完，免得佔著鎖。
    state = K.ensure(root) if ev in ("prompt", "session_start") or tool_queries or made else ""
    end = time.monotonic() + BUILD_WAIT_S
    while STRICT and state == "busy":  # 沒有人在等這支，等別人建好再查。只問鎖放了沒，不然每問一次都把整個專案重掃一遍
        if time.monotonic() > end:
            raise RuntimeError("別人建目錄建太久，沒有查")
        time.sleep(0.5)
        held = K._acquire(root / K.RUN / "build.lock")
        if held is not None:
            K._release(held)
            state = K.ensure(root)
    if STRICT and state == "unverified":
        raise RuntimeError("gitignore 無法核實，不檢索")
    busy = state in ("busy", "unverified")
    prompt = str(p.get("prompt") or p.get("lastUserInput") or "") if ev in ("prompt", "session_start") else ""
    if _NOTIFY_RE.match(prompt):
        return ""
    if ev == "session_start":
        _sweep(root)

    sp = _state_path(root, p)
    held = _lock(sp)
    st = _load(sp) if held is not None else {}  # 等不到鎖：不去重、不寫狀態、不帶待辦提醒（避免重複消費）
    try:
        before = st.copy()
        pushed = set(st.get("pushed", []))
        queries = [] if host == "agy" else tool_queries
        later: list[tuple[str, str, int]] = []  # AGY 延後搜尋：當次提問選完後才用剩餘列數
        extra: list[str] = []
        can_send = ev in ("prompt", "session_start")

        if ev in ("prompt", "session_start"):
            new_turn = False
            if prompt:
                queries += [(prompt, "index", 3), (prompt, "decisions", 2), (prompt, "assets", 2)]
                if host == "agy" and ev == "prompt":  # AGY 同一提問可能觸發多次 PreInvocation、沒有回合 id：用文字雜湊近似（已知風險 9）
                    ph = hashlib.sha1(prompt.encode("utf-8")).hexdigest()[:12]
                    new_turn = ph != st.get("prompt")
                    st["prompt"] = ph
                else:
                    new_turn = ev == "prompt"  # Claude／Codex：每個提問事件都是新週期，文字相同也一樣
            if new_turn or (ev == "session_start" and p.get("source") in ("compact", "clear")):
                st.pop("sed_done", None)
                pushed.clear()
            if not busy and held is not None:
                for q in st.pop("queued", [])[-1:]:  # AGY 延後搜尋：排在提問之後，有餘裕才補，補不到就算了
                    later += [(q, "index", 3), (q, "assets", 2), (q, "decisions", 1)]
                if st.pop("pend_decision", False):
                    extra.append(SEDIMENT_DECISION)
            if ev == "session_start" and not busy and not _has_entry(root):
                extra.append("[SLE] " + K.KB_ENTRY)
            if ev == "session_start" and not busy and (n_else := sum(len(v) for v in K.elsewhere(root)["rows"].values())):
                extra.append(f"[SLE] 其他分支已提交、本工作樹還沒有的知識卡 {n_else} 張。查既有成果時用 "
                             f"`python \"{Path(K.__file__).as_posix()}\" query \"<問題>\" --root <專案根>`，會一併比對並標出來源（grep 目錄只看得到本工作樹的）。它們併入前只是線索，不是本工作樹的結論。")
        elif ev == "post_tool":
            if n in ASK_TOOLS and main_agent:
                st["pend_decision"] = True
            if host == "agy" and tool_queries:
                st["queued"] = [tool_queries[0][0][:500]]  # 只留最近一次搜尋
            cards = [r for r in rels if _is_card(root, r)]
            if cards:  # 同一次呼叫有寫卡：已沉澱，不提醒成果
                st.pop("pend_output", None)
                if any(r.startswith(".rsx/user-decisions/") for r in cards):
                    st.pop("pend_decision", None)
            elif made and not st.get("sed_done"):
                st["pend_output"] = True
                can_send = host != "agy"

        try:
            rows = [] if busy else _pick(root, queries, pushed)
            if later and not busy and len(rows) < MAX_ROWS:
                rows += _pick(root, later, pushed | {_h(root, r) for r in rows}, MAX_ROWS - len(rows))
            if main_agent and can_send and not busy and held is not None and st.pop("pend_output", False):
                extra.append(SEDIMENT)
                st["sed_done"] = True
            if held is not None:
                pushed.update(_h(root, r) for r in rows)
                if pushed:
                    st["pushed"] = sorted(pushed)[-2000:]
                else:
                    st.pop("pushed", None)
                if st != before:
                    _save(sp, st)
                elif sp.is_file() and not sp.is_symlink() and sp.stat().st_nlink == 1:
                    os.utime(sp)  # 七日清理看最後使用時間
        except K.IgnoreUnverified:
            if STRICT:
                raise
            return ""  # 檢索中 gitignore 無法核實：整次不輸出
    finally:
        if held is not None:
            K._release(held)
    body = []
    if rows:
        body += [NOTE, *(_short(r) for r in rows)]
    body += extra
    if not body or host == "agy" and ev not in ("prompt", "session_start"):
        return ""
    return emit(host, p, "\n".join(body))


def _short(row: str, limit: int = 240) -> str:
    """列太長時截標題、保留結尾的來源路徑（路徑才是要開的東西）。"""
    if len(row) <= limit:
        return row
    head, sep, path = row.rpartition(" → `")
    return (head[: max(80, limit - len(path) - 6)] + "…" + sep + path) if sep else row[:limit] + "…"


def _has_entry(root: Path) -> bool:
    """AGENTS.md（各宿主共讀的入口）已有知識入口或等價說明？判斷和升級補寫共用 kb_index.has_kb_entry。"""
    try:
        path = root / "AGENTS.md"
        return path.resolve() == path and K.has_kb_entry(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return False


def main() -> int:
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        p = json.loads(raw) if raw.strip() else {}
        out = handle(p) if isinstance(p, dict) else ""
        if out:
            sys.stdout.buffer.write(out.encode("utf-8"))  # 不經主控台編碼：cp950 會把中文輸出炸掉
    except Exception:  # 鉤子壞掉只回到沒有鉤子的現狀：stdout、stderr 都不輸出（有些宿主會把 stderr 顯示給使用者）
        if STRICT:
            raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
