#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Codex 下指令後的目錄提示由這支常駐服務代跑。Codex 直接跑 hook 指令時，每次都要先開一個 PowerShell 再開 python。

要不要提示、提示什麼，全在 kb_hooks.py，這裡不另寫規則。Codex 會等這支服務回話，所以回話那條線只比對文字、交出算好的提示，
不讀任何檔。是搜尋才排進背景：認出是誰在問，是可以收提示的工作代理，才開一個 python 照原樣跑 kb_hooks.py，一次一支。
大專案要算好幾秒，算完在同一個對話的下一次呼叫交回。Codex 原本的背景 hook 也是晚一步才送到。改檔後也會呼叫一次，只為了早點交回。
沒查成也在下一次呼叫標成失敗，Codex 只會顯示這條檢查沒過，不擋操作。

Codex 的 mcp_tool 傳不了代理型別（主對話沒有那欄，範本會失敗），改讀 Codex 給的對話紀錄檔第一行。
走 MCP（Codex 呼叫外部服務的協定）：標準輸入輸出一行一個 JSON。每個對話、每個子代理各開一份，結束就關。只用標準函式庫。
註冊在 .codex-plugin/plugin.json（服務）與 hooks/codex-search-hooks.json（何時呼叫）。測試在 test_kb_hooks.py。
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import kb_hooks as H  # noqa: E402

# visibility 沒有 model：工具不進 AI 的工具清單，只有 hook 叫得到
NAME = "sle_search_hint"  # 同 .codex-plugin/plugin.json 與 codex-search-hooks.json，自檢會核對
TOOL = {"name": "after_command", "description": "SLE 搜尋後的目錄提示，只給 hook 呼叫", "inputSchema": {"type": "object"},
        "_meta": {"ui": {"visibility": ["app"]}}}
# 不是工作代理的對話種類，照 Codex 原始碼的 SessionSource、SubAgentSource 全列。沒列到的一律當沒看過
NOT_WORKERS = {"cli", "vscode", "exec", "mcp", "unknown", "custom", "internal",
               "subagent review", "subagent compact", "subagent memory_consolidation", "subagent other"}
LIMIT = 30  # 秒。查一次最久跑多久，同 Claude 那條檢查的上限
jobs: queue.Queue = queue.Queue(maxsize=8)  # 排隊的搜尋。滿了就說沒查，不無限堆積
ready: dict[str, list[str]] = {}  # 對話編號 → 算好還沒交回的提示
broken: dict[str, list[str]] = {}  # 對話編號 → 沒查成的原因，還沒說出去的
roles: dict[str, str | None] = {}  # 對話紀錄檔 → 代理型別
lock = threading.Lock()
gate = threading.Lock()  # 「開始查」和「收工」不能同時發生，不然剛開的那支沒有人關。回話那條線平常不碰它
running = None  # 正在查的那一支
closing = False  # 對話結束了，排隊的不再開始查


def _tag(x) -> tuple:
    """Codex 寫種類的方式：沒有附資料時是一個字，有附資料時是只有一個鍵的物件。"""
    return (x, None) if isinstance(x, str) else next(iter(x.items())) if isinstance(x, dict) and len(x) == 1 else (None, None)


def role_of(transcript: str) -> str | None:
    """子代理的型別，寫在它自己的對話紀錄第一行。主對話和 Codex 內建的審查、壓縮回 None，規則同 Codex 給一般 hook 的 agent_type。

    沒看過的寫法一律拋錯，也不記住：當成主對話的話，提示會整批消失又沒人知道。"""
    if transcript not in roles:
        with open(transcript, encoding="utf-8") as f:
            first = json.loads(f.readline())
        name, inner = _tag(first["payload"]["source"]) if first["type"] == "session_meta" else (None, None)
        if name == "subagent":
            name, inner = _tag(inner)
            name = f"subagent {name}"
        role = inner["agent_role"] if name == "subagent thread_spawn" else ""
        if name not in NOT_WORKERS | {"subagent thread_spawn"} or not isinstance(role, (str, type(None))):
            raise ValueError(f"對話紀錄檔第一行的寫法沒看過：{str(first)[:80]}")
        roles[transcript] = None if name in NOT_WORKERS else role or "default"
    return roles[transcript]


def asker(event: dict, transcript: str | None, thread: str) -> dict | None:
    """要查就回補上身分的事件，不必查回 None，認不出是誰在問就拋錯。"""
    H._load_kb()
    if not H.project_root(event):
        return None
    if not transcript:
        if thread == event["session_id"]:  # 主對話的編號就是 session_id，不留紀錄時沒有紀錄檔
            return None
        raise ValueError("Codex 沒給子代理的對話紀錄檔")
    kind = role_of(transcript)  # 主對話沒有型別。Codex 不說它是主持者，kb_hooks 對它一律不提示
    asked = {**event, "agent_id": thread, "agent_type": kind}
    return asked if kind and H._can_hint(asked) else None


def look_up(asked: dict) -> str:
    global running
    # 現成的整組關閉：連它開的 git 一起管。用到才載入，scripts/ 由 asker 裡的 H._load_kb() 加進搜尋路徑
    from council_arms import _ClaudeProcessLease as Lease
    with gate:
        if closing:
            return ""
        running = mine = Lease.start([sys.executable, os.path.join(HERE, "kb_hooks.py"), "--strict"], Path(asked["cwd"]),
                                     {**os.environ, "PYTHONIOENCODING": "utf-8"}, getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        out, err = mine.proc.communicate(json.dumps(asked), timeout=LIMIT)
        if mine.proc.returncode:
            raise RuntimeError(err.strip().rpartition("\n")[2] or f"結束碼 {mine.proc.returncode}")
    finally:
        with gate:
            running = None
            mine.terminate_tree()
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


def work() -> None:
    while True:
        event, transcript, thread = jobs.get()
        try:
            asked = asker(event, transcript, thread)
            box, said = ready, look_up(asked) if asked else ""
        except Exception as e:  # noqa: BLE001  這裡沒有人在等，記下來，下一次呼叫再說
            box, said = broken, f"{type(e).__name__}: {e}"
        if said:
            with lock:
                box.setdefault(thread, []).append(said)
        jobs.task_done()


def after_command(p: dict, thread: str) -> str:
    if os.environ.get("SLE_COUNCIL_NESTED") == "1":
        return ""
    event = {k: p.get(k) for k in ("hook_event_name", "session_id", "cwd", "tool_name", "tool_input")}
    if H.search_text(*H._tool(event)).strip():
        if not thread:
            raise ValueError("Codex 沒給對話編號，認不出是誰在問")
        try:
            jobs.put_nowait((event, p.get("transcript_path"), thread))
        except queue.Full:
            raise RuntimeError(f"已有 {jobs.maxsize} 次搜尋在排隊") from None
    with lock:
        why = broken.pop(thread, [])
        texts = [] if why else ready.pop(thread, [])
    if why:  # 算好的提示留到再下一次
        raise RuntimeError("先前的搜尋：" + "；".join(why))
    return H.emit("codex", event, "\n".join(texts)) if texts else ""


def answer(method: str, params: dict) -> dict | None:
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                "serverInfo": {"name": NAME, "version": "1"}}
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "tools/call":
        try:
            text, bad = after_command(params["arguments"], (params.get("_meta") or {}).get("threadId", "")), False
        except Exception as e:  # noqa: BLE001  少一次提示沒關係，但要讓 Codex 標成失敗，不能默默壞掉
            text, bad = f"[SLE 搜尋提示] 沒有查成：{type(e).__name__}: {e}", True
        return {"content": [{"type": "text", "text": text}], "isError": bad}
    return {} if method == "ping" else None


def main() -> int:
    global closing
    os.chdir(os.path.abspath(os.sep))  # 啟動時站在外掛資料夾裡，不離開的話 Windows 更新外掛時刪不掉它
    threading.Thread(target=work, daemon=True).start()
    try:
        serve()
    finally:  # 對話結束，或 Codex 那頭先斷了：沒有人會收，不留在背景跑
        with gate:
            closing = True
            if running:
                running.terminate_tree()
    return 0


def serve() -> None:
    for line in sys.stdin.buffer:  # 服務死了 Codex 不會重開，一行壞資料不值得賠掉整個對話
        try:
            message = json.loads(line)
            ident, method = message.get("id"), message.get("method")
        except (ValueError, AttributeError):
            continue
        if ident is None or method is None:  # 通知不用回
            continue
        try:
            result = answer(method, message.get("params") or {})
            reply = {"error": {"code": -32601, "message": f"沒有這個方法：{method}"}} if result is None else {"result": result}
        except Exception as e:  # noqa: BLE001
            reply = {"error": {"code": -32603, "message": f"{type(e).__name__}: {e}"}}
        sys.stdout.buffer.write(json.dumps({"jsonrpc": "2.0", "id": ident, **reply}).encode() + b"\n")
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    sys.exit(main())
