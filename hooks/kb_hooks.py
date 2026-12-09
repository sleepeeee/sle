#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SLE 知識鉤子：在新任務、搜尋後、提問／寫卡前、新建工具前，把三份知識目錄的相關列提示給 agent；有實質成果沒寫卡時輕量提醒。

只提示、從不阻擋（不輸出 deny／block）。無命中、非 SLE 專案、審查臂內、任何例外 → 無輸出、exit 0。
一支腳本服務四個宿主，依 payload 判斷宿主與事件：
- Claude Code／Codex：UserPromptSubmit、PreToolUse、PostToolUse、SessionStart、Stop、PreCompact（hookSpecificOutput.additionalContext）
- Gemini CLI：BeforeAgent、AfterTool、SessionStart、PreCompress（hookSpecificOutput.additionalContext）
- Antigravity：PreInvocation、SessionStart（injectSteps）；PostToolUse 不能注入，只記錄，等下一個 PreInvocation 補注
去重：同一 session＋子代理身分，同一列文字只推一次；卡片改了列文字就變，會再推。狀態在 `.rsx/run/kb-hooks/`（不進 git）。
change：sle-native-knowledge-index。測試：hooks/test_kb_hooks.py。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import kb_index as K  # noqa: E402

NOTE = "[SLE 知識目錄] 以下是專案既有的相關條目（目錄列只是指針，不是證據；要引用或依賴前先開原檔讀）："
SEDIMENT = ("[SLE 知識沉澱] 上一段工作有實質產出但沒寫卡。若有新發現、排除的路線、可重用方法或使用者定案，"
            "寫進對應卡片（`.rsx/findings`、`.rsx/decisions`、`.rsx/user-decisions` 等）；沒有值得記的就略過。")
ENTRY_MARK = "`INDEX.md` 記既有知識"  # KB_ENTRY 的穩定片段；AGENTS.md 有這句就不補注
SEDIMENT_DECISION = ("[SLE 知識沉澱] 使用者剛回答了選項或核准了計畫。若這是會影響之後工作的定案，"
                     "照 `templates/user-decision.md` 寫進 `.rsx/user-decisions/`（保留使用者原話）；只是一次性小事就略過。")
SEDIMENT_AT = 3  # 自上次寫卡或提醒後，累積幾件實質動作才提醒
MAX_ROWS = 5  # 每次注入的總列數上限（跨三份目錄）

WRITE_TOOLS = {"write", "edit", "multiedit", "apply_patch", "write_file", "replace", "write_to_file",
               "replace_file_content", "multi_replace_file_content", "notebookedit"}
SHELL_TOOLS = {"bash", "powershell", "shell", "run_shell_command", "run_command", "exec_command"}
GREP_TOOLS = {"grep", "grep_search", "search_file_content", "codebase_search"}
ASK_TOOLS = {"askuserquestion", "exitplanmode"}
_SEARCH_CMDS = {"grep", "rg", "egrep", "findstr", "ag", "ack", "git"}
_NOTIFY_RE = re.compile(r"^\s*<(task-notification|side-sessions-event|ci-monitor-event|system-reminder)\b")


# ---------- 宿主與事件 ----------

_AGY_ARGS = {"preinvocationhookargs": "PreInvocation", "pretoolhookargs": "PreToolUse",
             "posttoolhookargs": "PostToolUse", "sessionstarthookargs": "SessionStart", "stophookargs": "Stop"}


def normalize(p: dict) -> dict:
    """AGY 的欄位可能在頂層、`common` 或 `<事件>HookArgs` 底下（protobuf JSON，大小寫兩種）：攤平成一層，頂層優先。"""
    nested = [(k, v) for k, v in p.items() if isinstance(v, dict) and k.replace("_", "").lower() in _AGY_ARGS]
    common = p.get("common") if isinstance(p.get("common"), dict) else None
    if not nested and not common:
        return p
    flat = dict(p)
    for d in ([common] if common else []) + [v for _k, v in nested]:
        for k, v in d.items():
            flat.setdefault(k, v)
    for k, v in list(flat.items()):  # snake_case 也收
        if "_" in k and k not in ("hook_event_name", "tool_name", "tool_input", "session_id", "agent_id", "agent_type"):
            flat.setdefault(re.sub(r"_(\w)", lambda m: m.group(1).upper(), k), v)
    if "hookEventName" not in flat and nested:
        flat["hookEventName"] = _AGY_ARGS[nested[0][0].replace("_", "").lower()]
    return flat


def classify(p: dict) -> tuple[str, str]:
    """回 (host, event)；event ∈ prompt／pre_tool／post_tool／session_start／stop／precompact／""。"""
    if "hookEventName" in p and "hook_event_name" not in p:
        ev = str(p.get("hookEventName"))
        return "agy", {"PreInvocation": "prompt", "PostToolUse": "post_tool", "PreToolUse": "pre_tool",
                       "SessionStart": "session_start", "Stop": "stop"}.get(ev, "")
    ev = str(p.get("hook_event_name") or "")
    if ev in ("BeforeAgent", "AfterTool", "BeforeTool", "PreCompress", "AfterAgent"):
        return "gemini", {"BeforeAgent": "prompt", "AfterTool": "post_tool", "BeforeTool": "pre_tool",
                          "PreCompress": "precompact", "AfterAgent": "stop"}[ev]
    return "claude", {"UserPromptSubmit": "prompt", "PreToolUse": "pre_tool", "PostToolUse": "post_tool",
                      "SessionStart": "session_start", "Stop": "stop", "PreCompact": "precompact"}.get(ev, "")


def emit(host: str, p: dict, text: str) -> str:
    if host == "agy":
        return json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": text}}]}, ensure_ascii=False)
    ev = p.get("hook_event_name") or ""
    return json.dumps({"hookSpecificOutput": {"hookEventName": ev, "additionalContext": text}}, ensure_ascii=False)


def _tool(p: dict) -> tuple[str, dict]:
    name = str(p.get("tool_name") or p.get("toolName") or (p.get("toolCall") or {}).get("name") or "")
    ti = p.get("tool_input") or p.get("toolInput") or (p.get("toolCall") or {}).get("args") or {}
    return name, ti if isinstance(ti, dict) else {}


def _paths(ti: dict) -> list[str]:
    out = [str(ti[k]) for k in ("file_path", "path", "TargetFile", "target_file", "filePath", "absolute_path") if isinstance(ti.get(k), str)]
    patch = ti.get("patch") or ti.get("input") or ti.get("command") or ""
    if isinstance(patch, str):
        out += re.findall(r"^\*\*\* (?:Add|Update) File: (.+)$", patch, re.M)
    return out


def project_root(p: dict) -> Path | None:
    _, ti = _tool(p)
    session = [p.get("cwd"), *((p.get("workspacePaths") or [])[:1]),
               os.environ.get("CLAUDE_PROJECT_DIR"), os.environ.get("GEMINI_PROJECT_DIR")]
    # 工具目標在另一個 SLE 專案時不能把鉤子切過去（只讀目前專案）；宿主沒給工作區才退用工具路徑
    cands = [c for c in session if c] or _paths(ti)
    for c in cands:
        if c:
            c = Path(c)
            r = K.find_root(c.parent if c.suffix and not c.is_dir() else c)
            if r:
                return r
    return None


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


def _h(row: str) -> str:
    return hashlib.sha1(row.encode("utf-8")).hexdigest()[:12]


# ---------- 文字擷取 ----------

def search_text(name: str, ti: dict) -> str:
    """搜尋工具的查詢字串；不是搜尋就回空字串。"""
    n = name.lower()
    if n in GREP_TOOLS:
        return str(ti.get("pattern") or ti.get("query") or ti.get("Query") or "")
    if n not in SHELL_TOOLS:
        return ""
    cmd = str(ti.get("command") or ti.get("CommandLine") or ti.get("cmd") or "")
    out = []
    for seg in re.split(r"\|\||&&|[|;\n]", cmd):
        try:
            toks = shlex.split(seg, posix=True)
        except ValueError:
            toks = seg.split()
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


def _rel(root: Path, raw: str) -> str | None:
    try:
        return Path(raw).resolve().relative_to(root).as_posix()
    except (ValueError, OSError):
        return None


def _is_card(rel: str) -> bool:
    return any(rel.startswith(d + "/") for d in K.CARD_DIRS)


def _is_new_tool(root: Path, rel: str, raw: str | None) -> bool:
    """raw=None 表示寫完才判斷（Gemini），不檢查檔案是否已存在。"""
    if (raw is not None and Path(raw).exists()) or not rel.endswith(K.TOOL_EXT) or Path(rel).name.startswith("test_"):
        return False
    globs = [g for _t, gs, kind in K._sources(root)["assets"] if kind == "tool" for g in gs]
    return any(Path(rel).match(g) for g in globs)


# ---------- 主流程 ----------

def handle(p: dict) -> str:
    if os.environ.get("SLE_COUNCIL_NESTED") == "1":
        return ""
    p = normalize(p)
    if p.get("agent_id") or p.get("agent_type"):
        return ""  # 子代理（含 general-purpose 審查備援席）一律靜默、也不建目錄；主代理已拿到提示
    host, ev = classify(p)
    if not ev:
        return ""
    root = project_root(p)
    if not root:
        return ""
    K.ensure(root)
    sp = _state_path(root, p)
    st = _load(sp)
    pushed = set(st.get("pushed", []))
    name, ti = _tool(p)
    queries: list[tuple[str, str, int]] = []  # (文字, 目錄, 列數)
    extra: list[str] = []

    if ev in ("prompt", "session_start"):
        prompt = str(p.get("prompt") or p.get("lastUserInput") or "")
        if _NOTIFY_RE.match(prompt):
            return ""
        if prompt:
            queries += [(prompt, "index", 3), (prompt, "decisions", 2), (prompt, "assets", 2)]
        for q in st.pop("queued", []):  # AGY：工具事件不能注入，留到這裡補（跟一般搜尋查同兩份）
            queries += [(q, "index", 3), (q, "decisions", 1)]
        pend = st.pop("pending", False)
        if pend:
            extra.append(SEDIMENT_DECISION if pend == "decision" else SEDIMENT)
            st["act"] = 0
        if ev == "session_start" and str(p.get("source") or "") in ("compact", "clear"):
            pushed.clear()
        if ev == "session_start" and not _has_entry(root):
            extra.append("[SLE] " + K.KB_ENTRY)
    elif ev == "pre_tool":
        n = name.lower()
        if n in ASK_TOOLS:
            t = ask_text(name, ti)
            queries += [(t, "decisions", 2), (t, "index", 2)]
        elif n in WRITE_TOOLS:
            for raw in _paths(ti):
                rel = _rel(root, raw)
                if not rel:
                    continue
                if _is_card(rel):
                    t = Path(rel).stem + "\n" + _content(ti)
                    queries += [(t, "decisions", 2), (t, "index", 2)]
                elif _is_new_tool(root, rel, raw):
                    queries.append((Path(rel).stem.replace("_", " ") + "\n" + _content(ti), "assets", 3))
    elif ev == "post_tool":
        n = name.lower()
        if n in ASK_TOOLS:
            st["pending"] = "decision"
        s = search_text(name, ti)
        if s:
            if host == "agy":
                st["queued"] = (st.get("queued", []) + [s[:500]])[-3:]  # 只留最近三次搜尋
            else:
                queries.append((s, "index", 3))
                queries.append((s, "decisions", 1))
        if n in WRITE_TOOLS:
            for raw in _paths(ti):
                rel = _rel(root, raw)
                if not rel or rel.startswith(".rsx/notes/") or rel.startswith(".rsx/run/"):
                    continue
                if _is_card(rel):
                    st["act"] = 0
                    if st.get("pending") != "decision" or rel.startswith(".rsx/user-decisions/"):
                        st["pending"] = False
                else:
                    st["act"] = st.get("act", 0) + 1
                    if host == "gemini" and n == "write_file" and _is_new_tool(root, rel, None):  # Gemini BeforeTool 不能注入，寫完再提示
                        queries.append((Path(rel).stem.replace("_", " ") + "\n" + _content(ti), "assets", 3))
        elif n in SHELL_TOOLS and re.search(r"\b(python|pytest|node|Rscript|julia|bash)\b.*\.(py|js|mjs|r|jl|sh)\b|\bpytest\b",
                                            str(ti.get("command") or ti.get("CommandLine") or "")):
            st["act"] = st.get("act", 0) + 1
        if st.get("act", 0) >= SEDIMENT_AT and not st.get("pending"):
            st["pending"] = True
    elif ev in ("stop", "precompact"):
        if st.get("act", 0) >= SEDIMENT_AT:
            st["pending"] = st.get("pending") or True  # 不擋、不在這裡輸出：下一次提問或 compact 後的 SessionStart 才注入

    rows: list[str] = []
    for text, cat, k in queries:
        if not text.strip():
            continue
        for r in [x for x in K.query(root, text, cat, k + len(pushed)) if _h(x) not in pushed][:k]:
            if r not in rows and len(rows) < MAX_ROWS:
                rows.append(r)
    for r in rows:
        pushed.add(_h(r))
    st["pushed"] = sorted(pushed)[-2000:]
    _save(sp, st)
    body = []
    if rows:
        body += [NOTE, *(_short(r) for r in rows)]
    body += extra
    if not body or host == "agy" and ev not in ("prompt", "session_start"):
        return ""
    if host == "gemini" and ev not in ("prompt", "post_tool", "session_start"):
        return ""
    if host == "claude" and ev not in ("prompt", "pre_tool", "post_tool", "session_start"):
        return ""
    return emit(host, p, "\n".join(body))


def _short(row: str, limit: int = 240) -> str:
    """列太長時截標題、保留結尾的來源路徑（路徑才是要開的東西）。"""
    if len(row) <= limit:
        return row
    head, sep, path = row.rpartition(" → `")
    return (head[: max(80, limit - len(path) - 6)] + "…" + sep + path) if sep else row[:limit] + "…"


def _has_entry(root: Path) -> bool:
    """AGENTS.md（四宿主共讀的入口）已有知識入口句？init 只在新建 AGENTS.md 時寫入，既有檔不改，所以舊專案靠這裡補注。"""
    try:
        return ENTRY_MARK in (root / "AGENTS.md").read_text(encoding="utf-8", errors="replace")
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
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
