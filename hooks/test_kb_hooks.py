#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kb_hooks.py 的自檢：三宿主（Claude Code／Codex／AGY）payload、去重、更新後再推、靜默條件、從不阻擋、沉澱提醒。用法：python hooks/test_kb_hooks.py"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import codex_search_service as S  # noqa: E402
import kb_hooks as H  # noqa: E402

DEFAULT_LOCK_WAIT = H.LOCK_WAIT_S
H.LOCK_WAIT_S = 0.3  # 只影響本行程；併發那段起的子行程仍用正式值

ok = True


def t(name, cond):
    global ok
    print(("PASS " if cond else "FAIL ") + name)
    ok &= bool(cond)


def ctx(out: str) -> str:
    if not out:
        return ""
    d = json.loads(out)
    if "injectSteps" in d:
        return d["injectSteps"][0]["systemMessage"]["systemMessage"]
    return d["hookSpecificOutput"]["additionalContext"]


def make_project(td: Path) -> Path:
    r = td / "proj"
    (r / ".rsx" / "findings").mkdir(parents=True)
    (r / ".rsx" / "user-decisions").mkdir(parents=True)
    (r / "scripts").mkdir()
    (r / ".rsx" / "sle.lock").write_text('contract: "x"\n', encoding="utf-8")
    (r / ".rsx" / "findings" / "F-001.md").write_text(
        "---\nid: F-001\nstatus: confirmed\ntitle: 蝕刻坑壁角的定義與量測方法\n---\n", encoding="utf-8")
    (r / ".rsx" / "user-decisions" / "UD-1.md").write_text(
        "---\nid: UD-1\nstatus: valid\ndate: 2026-12-09\ntitle: 審查輪數上限設計三輪實作兩輪\n---\n", encoding="utf-8")
    (r / "scripts" / "wait_arms.py").write_text('"""等待審查臂完成的輪詢工具"""\n', encoding="utf-8")
    for i in range(20):
        (r / ".rsx" / "findings" / f"F-1{i:02d}.md").write_text(
            f"---\nid: F-1{i:02d}\nstatus: ok\ntitle: 一般紀錄第{i}號\n---\n", encoding="utf-8")
    return r


with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    r = make_project(td)
    os.environ.pop("SLE_COUNCIL_NESTED", None)
    # 只在宿主明示主持脈絡時測注入。這些是合成事件，不代表宿主必然轉交這個欄位。
    base = {"session_id": "s1", "cwd": str(r), "thread_source": "user"}
    claude_prompt = {**base, "hook_event_name": "UserPromptSubmit", "prompt": "蝕刻坑壁角的定義之前有做過嗎？"}

    unknown = {k: v for k, v in claude_prompt.items() if k != "thread_source"}
    for identity in ({}, {"thread_source": "subagent"}, {"threadSource": "user", "agentRole": "verifier"},
                     {"thread_source": "user", "agentId": ""}, {"thread_source": "user", "agent_type": None},
                     {"thread_source": "user", "common": {"thread_source": "subagent"}},
                     {"agentType": "executor", "agentId": "a1", "common": {"agentType": "verifier"}}):
        t(f"角色缺漏或矛盾時不注入 {identity}", H.handle(unknown | identity) == "")
    start = dict(unknown, hook_event_name="SessionStart", source="compact")
    create = dict(unknown, hook_event_name="PreToolUse", tool_name="Write", tool_input={"file_path":"reports/new.md"})
    after = dict(create, hook_event_name="PostToolUse", tool_response={"type":"create"})
    patch_add = "*** Begin Patch\n*** Add File: reports/a.md\n+# 測試\n"
    def anon_patch(text, result=None):
        return H.handle(dict(after, tool_name="apply_patch", tool_input={"input":text+"*** End Patch\n"}, tool_response=result))

    for bad in ({"agent_id":""}, {"agentType":"verifier"}, {"agent_role":None}, {"agentType":"Explore"},
                {"threadSource":"user","agentRole":None}, {"thread_source":"user","threadSource":"subagent"},
                {"agent_type":"executor","agent_id":"a","threadSource":None},
                {"common":{"agentType":"verifier"}}, {"thread_source":"user","common":{"agentRole":"verifier"}}):
        t("無效或審查角色不投遞 " + str(bad), not H.handle(start | bad) and not H.handle(create | bad))
    from unittest.mock import Mock, patch as mock
    with mock.object(H.K, "_lock_keys", side_effect=AssertionError), mock.object(H.K, "ensure", side_effect=AssertionError), \
         mock.object(H, "_sweep", side_effect=AssertionError), mock.object(H, "_has_entry", side_effect=AssertionError):
        hint = ctx(H.handle(start))
        t("匿名只給方法", "[SLE" in hint and not any(x in hint for x in ("INDEX", "F-001", ".rsx", "蝕刻坑")))
        t("匿名 AGY 只注入開場", hint == ctx(H.handle({"common":{"workspacePaths":[str(r)]},"sessionStartHookArgs":{}})))
        t("匿名新建有方法", ctx(H.handle(create)) and ctx(H.handle(dict(create, tool_input={"file_path":"scripts/new.py"}))))
        t("匿名修改不重播", not H.handle(dict(create, tool_name="Edit")) and not H.handle(dict(create, tool_input={"file_path":"scripts/wait_arms.py"})))
        t("匿名確認新建才給寫後提示", ctx(H.handle(after)) and not H.handle(dict(after,tool_response={"type":"update"})))
        t("匿名補丁須有成功訊號", not anon_patch(patch_add) and not anon_patch(patch_add, {}) and
          not anon_patch(patch_add, {"success":False}) and anon_patch(patch_add, {"success":True}))
        t("混合補丁不誤判", all(not anon_patch(patch_add+x, {"success":True}) for x in (
            "*** Update File: .rsx/findings/F-001.md\n", "*** Update File: foo.md\n*** Move to: .rsx/findings/F-3.md\n",
            "*** Add File: experiments/e/EXP-1.md\n")))
        for failure in ({"exit_code":1}, {"exitCode":1}, {"isError":True}, {"status":"failed"}, {"type":"update"}, {"error":"failed"}):
            t("矛盾結果不沉澱 "+str(failure), not anon_patch(patch_add, {"success":True, **failure}) and
              not H.handle(dict(after,tool_response={"type":"create", **failure})))
        for inner in ({"agentRole":"verifier"}, {"cwd":str(td)}, {"threadSource":None}):
            t("事件內層 common 不能遮住審查或衝突 "+str(inner),
              not H.handle({"threadSource":"user", "cwd":str(r), "sessionStartHookArgs":{"common":inner}}))
        t("匿名搜尋不注入", not H.handle(dict(unknown,hook_event_name="PostToolUse",tool_name="Grep",tool_input={"pattern":"蝕刻坑壁角定義"})))
        with mock.dict(os.environ, SLE_COUNCIL_NESTED="1"):
            t("巢狀不提供方法", not any(map(H.handle,(start,create,after))))
        with mock.dict(os.environ, CLAUDE_PROJECT_DIR=str(r)):
            for extra in ({"cwd":str(td)}, {"cwd":None}, {"cwd":""}, {"cwd":"."}, {"workspacePaths":[str(r),str(td)]},
                          {"common":{"cwd":str(td)}}, {"workspacePaths":[str(r)],"workspace_paths":[str(td)]}):
                t("不能改選根 "+str(extra), not H.handle(start|extra) and not H.handle(claude_prompt|extra))
            t("只有目標不能選根", not H.handle({k:v for k,v in dict(create,tool_input={"file_path":str(r/"reports/x.md")}).items() if k!="cwd"}))
    t("身分未明不建目錄或記錄狀態", not (r / ".rsx" / "notes").exists() and not (r / ".rsx" / "run").exists())

    out = H.handle(claude_prompt)
    t("Claude 新任務帶出既有卡", "F-001" in ctx(out) and "不是證據" in ctx(out))
    t("輸出是 additionalContext、不是 deny/block", out and "deny" not in out and '"block"' not in out)
    t("同文字再問一次（新提問）會重推", "F-001" in ctx(H.handle(claude_prompt)))
    t("同一提問週期內的搜尋不重推已推過的列", "F-001" not in ctx(H.handle({**claude_prompt, "hook_event_name": "PostToolUse",
                                                                 "tool_name": "Grep", "tool_input": {"pattern": "蝕刻坑壁角定義"}})))
    sub = {**base, "thread_source": "subagent", "hook_event_name": "PostToolUse", "tool_name": "Grep", "tool_input": {"pattern": "蝕刻坑壁角定義"}, "agent_id": "a1"}
    t("名單內子代理（executor）搜尋有提示", "F-001" in ctx(H.handle({**sub, "session_id": "s61", "agent_type": "executor"})))
    t("Codex 同角色 -terra 也在名單", "F-001" in ctx(H.handle({**sub, "session_id": "s62", "agent_type": "scout-terra"})))
    t("general-purpose 子代理靜默", H.handle({**sub, "session_id": "s60", "agent_type": "general-purpose"}) == "")
    t("型別不明的子代理靜默", H.handle({**sub, "session_id": "s63"}) == "")
    t("未列名的子代理靜默", H.handle({**sub, "session_id": "s64", "agent_type": "security-executor"}) == "")
    only_type = {k: v for k, v in sub.items() if k != "agent_id"}
    t("只有型別、沒有 id 的子代理靜默", H.handle({**only_type, "session_id": "s65", "agent_type": "executor"}) == "")
    t("頂層 camelCase 審查子代理靜默", H.handle({**only_type, "session_id": "s66", "agentId": "a9", "agentType": "verifier"}) == "")
    t("頂層 camelCase 名單內子代理有提示", "F-001" in ctx(H.handle({**only_type, "session_id": "s67", "agentId": "a9", "agentType": "executor"})))
    nested_sub = H.normalize({"common": {"workspacePaths": [str(r)], "agentId": "a1", "agentType": "verifier"},
                              "preInvocationHookArgs": {"lastUserInput": "蝕刻坑壁角的定義"}})
    t("巢狀 camelCase 身分欄位統一成 agent_id／agent_type", nested_sub.get("agent_id") == "a1" and nested_sub.get("agent_type") == "verifier")
    t("巢狀 camelCase 審查子代理的提問靜默", H.handle({"common": {"workspacePaths": [str(r)], "conversationId": "c68", "agentId": "a1", "agentType": "verifier"},
                                             "preInvocationHookArgs": {"lastUserInput": "蝕刻坑壁角的定義"}}) == "")
    nosid = {k: v for k, v in claude_prompt.items() if k != "session_id"}
    t("沒有 session id 不去重（每次都推、不落狀態檔）",
      "F-001" in ctx(H.handle(nosid)) and "F-001" in ctx(H.handle(nosid))
      and not (r / ".rsx" / "run" / "kb-hooks" / "nosession.json").exists())

    f = r / ".rsx" / "findings" / "F-001.md"
    f.write_text("---\nid: F-001\nstatus: superseded\ntitle: 蝕刻坑壁角的定義與量測方法\n---\n", encoding="utf-8")
    t("卡片更新後再推", "superseded" in ctx(H.handle(claude_prompt)))
    g_same = {**claude_prompt, "hook_event_name": "PostToolUse", "tool_name": "Grep", "tool_input": {"pattern": "蝕刻坑壁角定義"}}
    t("同週期搜尋先確認不重推", "F-001" not in ctx(H.handle(g_same)))
    time.sleep(0.02)
    f.write_text(f.read_text(encoding="utf-8") + "\n正文補一段\n", encoding="utf-8")
    t("同一提問週期內只改正文（列文字不變）：下一次搜尋再推", "F-001" in ctx(H.handle(g_same)))
    t("名單正好是 D1 的七個角色", H.WORK_AGENTS == {"executor", "executor-terra", "mech-executor", "mech-executor-terra", "explore", "scout", "scout-terra"})
    for role in ("plan", "sle:knowledge", "sle:prior-art", "sle:lit-scout", "sle:falsifier"):
        t(f"{role} 子代理靜默", H.handle({**base, "session_id": "s5x" + role, "hook_event_name": "PostToolUse", "tool_name": "Grep",
                                     "tool_input": {"pattern": "蝕刻坑壁角定義"}, "agent_id": "a1", "agent_type": role}) == "")
    t("snake 與 camel 身分互相矛盾時靜默", H.handle({**base, "session_id": "s5y", "hook_event_name": "PostToolUse", "tool_name": "Grep",
                                            "tool_input": {"pattern": "蝕刻坑壁角定義"}, "agent_id": "a1", "agent_type": "executor",
                                            "agentType": "verifier"}) == "")
    os.environ["SLE_COUNCIL_NESTED"] = "1"
    t("審查臂環境優先：名單內子代理也靜默", H.handle({**base, "session_id": "s5z", "hook_event_name": "PostToolUse", "tool_name": "Grep",
                                             "tool_input": {"pattern": "蝕刻坑壁角定義"}, "agent_id": "a1", "agent_type": "executor"}) == "")
    os.environ.pop("SLE_COUNCIL_NESTED")

    t("無關提問無輸出", H.handle({**base, "session_id": "s2", "hook_event_name": "UserPromptSubmit", "prompt": "幫我寫一封請假信"}) == "")
    t("系統通知不檢索", H.handle({**base, "session_id": "s3", "hook_event_name": "UserPromptSubmit",
                              "prompt": "<task-notification>蝕刻坑壁角的定義</task-notification>"}) == "")

    grep = {**base, "session_id": "s4", "hook_event_name": "PostToolUse", "tool_name": "Grep", "tool_input": {"pattern": "蝕刻坑壁角定義"}}
    t("Grep 後附目錄", "F-001" in ctx(H.handle(grep)))
    bash = {**base, "session_id": "s5", "hook_event_name": "PostToolUse", "tool_name": "Bash",
            "tool_input": {"command": "cd x && rg -n '蝕刻坑壁角定義' .rsx | head"}}
    t("shell rg 後附目錄", "F-001" in ctx(H.handle(bash)))
    # 一次搜多個字：引號裡的 | ; && 是要找的內容，管線後面的指令不是
    for name, tool, cmd, want in (
            ("單引號", "Bash", "rg 'A|B|C' .", "A|B|C"), ("雙引號", "Bash", 'grep -E "A|B"', "A|B"), ("管線後面不算", "Bash", "rg A | head", "A"),
            ("一行好幾段", "Bash", "cd x&&rg -n 'A;B && C' . 2>&1 | head -5; grep D y", "A;B && C D"),
            ("別的指令和搜尋同一行", "Bash", "git status;rg 'A B|C' .", "A B|C"), ("前一個成功才搜尋", "Bash", "git status&&rg 'A B|C' .", "A B|C"),
            ("沒加引號的全形空格", "Bash", "rg 蝕刻　坑 .", "蝕刻　坑"),
            ("Bash 的引號跳脫", "Bash", r'rg "a \"A|B\"" . | head', r'a \"A|B\"'),
            ("PowerShell 的引號跳脫", "PowerShell", 'rg "a `"A|B`"" . | Select-Object -First 3', 'a `"A|B`"'),
            ("PowerShell 路徑結尾的反斜線", "PowerShell", r'rg "A B|C" "C:\x\" | Select-String -Pattern "D|E"', "A B|C D|E"),
            ("工具名看不出是 Bash", "shell", r'rg "a \"A|B\"" . | head', r'a \"A|B\"'),
            ("工具名看不出是 PowerShell", "shell", r'rg "A B|C" "C:\x\" | Select-Object -First 3', "A B|C"),
            ("換行也是分段", "Bash", "git status\nrg 'A B|C' .\nls", "A B|C"), ("前一行用反斜線收尾", "Bash", "cd C:\\x\\\nrg 'A B|C' .", "A B|C"),
            ("前後註解各有一個撇號", "Bash", "# don't\nrg 'A B|C' . # won't", "A B|C"),
            ("內嵌文字有落單的引號", "Bash", "cat > a <<E\ndon't\nE\nrg 'A B|C' . | head", "A B|C"),
            ("同一行有落單的引號", "Bash", "rg 'A B|C' . | head; echo \"x", "A B|C")):
        got = H.search_text(tool, {"command": cmd})
        t(f"抽搜尋的字：{name}", got == want or print(f"  要 {want!r}，抽到 {got!r}"))
    for tool, cmd in (("Bash", "git status --short | head"), ("Bash", "git commit -m \"修 rg 'A|B'; grep C\""), ("Bash", "ssh host 'cd x && grep A y | head'"),
                      ("Bash", "python -c \"print('a|grep b'); x = 1\" && ls"), ("PowerShell", r'Get-ChildItem "C:\x\" | Select-Object Name')):
        t(f"不是搜尋就抽不到字：{cmd}", H.search_text(tool, {"command": cmd}) == "")
    t("同一提問內同一搜尋不重推", H.handle(grep) == "")
    asked, real_q = [], H.K.query
    H.K.query = lambda root, text, cat="index", k=5, exclude=None: asked.append(k) or real_q(root, text, cat, k)
    H.handle(grep)  # 此時已推過幾列：舊版會改查 k + 已推數
    H.K.query = real_q
    t("不拿排名外的列遞補（只查前 k 名）", asked and max(asked) <= 3)
    H.handle({**grep, "session_id": "s4c", "hook_event_name": "UserPromptSubmit", "prompt": "第一題"})
    H.handle({**grep, "session_id": "s4c"})
    H.handle({**grep, "session_id": "s4c", "hook_event_name": "UserPromptSubmit", "prompt": "第二題"})
    t("換題後同卡再出現", "F-001" in ctx(H.handle({**grep, "session_id": "s4c"})))
    t("搜尋後帶出工具（ASSETS）", "wait_arms.py" in ctx(H.handle({**grep, "session_id": "s4d", "tool_input": {"pattern": "等待審查臂完成 輪詢"}})))
    t("不同主題不同命中", H.handle({**grep, "session_id": "s6", "tool_input": {"pattern": "審查輪數上限設計"}}).find("UD-1") >= 0)

    ask = {**base, "session_id": "s7", "hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion",
           "tool_input": {"questions": [{"question": "審查輪數上限要設幾輪？", "header": "輪數",
                                         "options": [{"label": "設計三輪實作兩輪", "description": "照舊"}]}]}}
    o = H.handle(ask)
    t("提問前帶出使用者定案", "UD-1" in ctx(o) and "permissionDecision" not in o)

    new_tool = {**base, "session_id": "s8", "hook_event_name": "PreToolUse", "tool_name": "Write",
                "tool_input": {"file_path": str(r / "scripts" / "poll_arms.py"), "content": '"""輪詢等待審查臂完成"""'}}
    t("新建工具前提示既有工具", "wait_arms.py" in ctx(H.handle(new_tool)))
    edit_existing = {**new_tool, "session_id": "s9", "tool_input": {"file_path": str(r / "scripts" / "wait_arms.py"), "content": "x"}}
    t("改既有工具不提示", H.handle(edit_existing) == "")

    os.environ["SLE_COUNCIL_NESTED"] = "1"
    t("審查臂內靜默", H.handle({**claude_prompt, "session_id": "s10"}) == "")
    os.environ.pop("SLE_COUNCIL_NESTED")
    t("審查型子代理靜默", H.handle({**grep, "session_id": "s11", "agent_type": "verifier"}) == "")
    t("非 SLE 專案靜默", H.handle({**claude_prompt, "session_id": "s12", "cwd": str(td)}) == "")

    t("Gemini CLI 事件不再處理", H.handle({"session_id": "g1", "cwd": str(r), "hook_event_name": "BeforeAgent", "prompt": "蝕刻坑壁角的定義"}) == "")

    agy_post = {"threadSource": "user", "hookEventName": "PostToolUse", "conversationId": "c1", "workspacePaths": [str(r)],
                "toolCall": {"name": "run_command", "args": {"CommandLine": "rg 蝕刻坑壁角定義 ."}}}
    t("AGY PostToolUse 不輸出（不能注入）", H.handle(agy_post) == "")
    agy_pre = {"threadSource": "user", "hookEventName": "PreInvocation", "conversationId": "c1", "workspacePaths": [str(r)], "lastUserInput": "繼續"}
    o = H.handle(agy_pre)
    t("AGY 下一次 PreInvocation 補注搜尋命中（injectSteps）", "injectSteps" in o and "F-001" in ctx(o))
    # 既有 scaffold guard 測資的巢狀形狀：工作區在 common、工具在 postToolHookArgs.toolCall、沒有頂層 hookEventName
    nested_post = {"common": {"workspacePaths": [str(r)], "conversationId": "c9", "threadSource": "user"},
                   "postToolHookArgs": {"toolCall": {"name": "run_command", "args": {"CommandLine": "rg 蝕刻坑壁角定義 ."}}}}
    t("AGY 巢狀封包：解析成 agy／post_tool 且找得到專案根",
      H.classify(H.normalize(nested_post)) == ("agy", "post_tool") and H.project_root(H.normalize(nested_post)) is not None)
    H.handle(nested_post)
    o = H.handle({"common": {"workspacePaths": [str(r)], "conversationId": "c9", "threadSource": "user"},
                  "preInvocationHookArgs": {"lastUserInput": "繼續"}})
    t("AGY 巢狀封包：延後搜尋在下一次 PreInvocation 補注", "injectSteps" in o and "F-001" in ctx(o))

    # 沉澱：每個提示週期一次，寫卡取消待送
    (r / "reports").mkdir(exist_ok=True)
    sed = {**base, "session_id": "s20", "hook_event_name": "PostToolUse", "tool_name": "Write"}
    H.handle({**base, "session_id": "s20", "hook_event_name": "UserPromptSubmit", "prompt": "寫報告"})
    t("改程式不提醒", "知識沉澱" not in ctx(H.handle({**sed, "tool_input": {"file_path": str(r / "src0.py"), "content": "x"}})))
    t("寫出報告當下提醒", "知識沉澱" in ctx(H.handle({**sed, "tool_input": {"file_path": str(r / "reports" / "a.md"), "content": "x"}})))
    t("同一提問寫第二個成果不再提醒", "知識沉澱" not in ctx(H.handle({**sed, "tool_input": {"file_path": str(r / "reports" / "b.md"), "content": "x"}})))
    t("Stop 不輸出、不擋", H.handle({**base, "session_id": "s20", "hook_event_name": "Stop"}) == "")
    H.handle({**sed, "tool_input": {"file_path": str(r / ".rsx" / "findings" / "F-900.md"), "content": "x"}})
    H.handle({**base, "session_id": "s20", "hook_event_name": "UserPromptSubmit", "prompt": "做實驗"})
    t("寫卡後新提問的新成果再提醒", "知識沉澱" in ctx(H.handle({**sed, "tool_input": {"file_path": str(r / "experiments" / "e1" / "result.json"), "content": "x"}})))
    t("只讀檔不提醒", H.handle({**base, "session_id": "s22", "hook_event_name": "UserPromptSubmit", "prompt": "下一步"}) == "")
    w = lambda sid, *paths, **kw: ctx(H.handle({**base, "session_id": sid, "hook_event_name": "PostToolUse", "tool_name": "apply_patch",
                                                 "tool_input": {"input": "".join(f"*** Add File: {x}\n" for x in paths)}, **kw}))
    t("寫實驗卡 EXP-*.md 不算成果", "知識沉澱" not in w("s23", str(r / "experiments" / "e2" / "EXP-7.md")))
    t("實驗目錄裡的工具腳本不算成果", "知識沉澱" not in w("s24", str(r / "experiments" / "e2" / "run.py")))
    t(".rsx/experiments 的結果算成果", "知識沉澱" in w("s25", str(r / ".rsx" / "experiments" / "e3" / "out.csv")))
    t("相對路徑以 payload cwd 解析", "知識沉澱" in w("s26", "reports/rel.md"))
    t("同一次呼叫寫卡＋報告不提醒", "知識沉澱" not in w("s27", str(r / "reports" / "d.md"), str(r / ".rsx" / "findings" / "F-901.md")))
    t("子代理寫成果不提醒", "知識沉澱" not in w("s28", str(r / "reports" / "e.md"), thread_source="subagent", agent_id="a2", agent_type="executor"))
    H.handle({**base, "session_id": "s29", "hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "tool_input": {"questions": []}})
    w("s29", str(r / "reports" / "f.md"))
    o = ctx(H.handle({**base, "session_id": "s29", "hook_event_name": "UserPromptSubmit", "prompt": "繼續"}))
    t("定案提醒在下一次提問輸出（報告當下已提醒過）", "user-decisions" in o)
    t("提醒輸出即消費，不重複", "user-decisions" not in ctx(H.handle({**base, "session_id": "s29", "hook_event_name": "UserPromptSubmit", "prompt": "再繼續"})))
    # busy：別人正在重建時只跳過檢索與輸出，提問重置照做、待辦提醒保留
    H.handle({**claude_prompt, "session_id": "s32"})  # 第一題推過 F-001
    H.handle({**base, "session_id": "s32", "hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "tool_input": {"questions": []}})
    real_ensure = H.K.ensure
    H.K.ensure = lambda root, force=False: "busy"
    t("busy 時提問不輸出", H.handle({**claude_prompt, "session_id": "s32"}) == "")
    H.K.ensure = real_ensure
    o = ctx(H.handle({**claude_prompt, "session_id": "s32", "hook_event_name": "PostToolUse", "tool_name": "Grep",
                      "tool_input": {"pattern": "蝕刻坑壁角定義"}}))
    t("busy 後同週期搜尋仍推（重置沒被跳過）", "F-001" in o)
    t("busy 時待辦提醒保留到下次", "user-decisions" in ctx(H.handle({**claude_prompt, "session_id": "s32", "prompt": "下一題"})))
    H.handle({**base, "session_id": "s33", "hook_event_name": "UserPromptSubmit", "prompt": "寫報告"})
    H.K.ensure = lambda root, force=False: "busy"
    t("busy 時寫成果不輸出", w("s33", str(r / "reports" / "busy.md")) == "")
    t("busy 時 SessionStart 也不輸出（含入口句）", H.handle({**base, "session_id": "s34", "hook_event_name": "SessionStart"}) == "")
    H.K.ensure = real_ensure
    o = ctx(H.handle({**base, "session_id": "s33", "hook_event_name": "UserPromptSubmit", "prompt": "繼續"}))
    t("busy 時的成果提醒在恢復後下一次提問補一次", o.count("知識沉澱") == 1)
    t("補過就不再補", "知識沉澱" not in ctx(H.handle({**base, "session_id": "s33", "hook_event_name": "UserPromptSubmit", "prompt": "再繼續"})))
    # 只在新建主報告前找同題候選；跨檔補丁不能挪用別份文件的標題。
    title = "晶格偏振實驗觀測條件"
    prior = r / "reports" / "prior.md"
    prior.write_text("# " + title + "\n", encoding="utf-8")
    report = {**base, "session_id": "report", "hook_event_name": "PreToolUse", "tool_name": "Write",
              "tool_input": {"file_path": "reports/new.md", "content": "# " + title + "\n" + "不同的長正文" * 800}}
    t("查詢完全排除正文", H._report_query("reports/new.md", report["tool_input"]) == "new " + title)
    t("長正文只用短標題查報告", "prior.md" in ctx(H.handle(report)))
    t("重複候選靜默", not H.handle(report))
    for path in ("reports/prior.md", "reports/_handoff/draft.md", "notes/new.md"):
        t("已有稿與非頂層報告不觸發 " + path, not H.handle({**report, "session_id": path, "tool_input": {**report["tool_input"], "file_path": path}}))
    patch = {**report, "session_id": "patchnew", "tool_name": "apply_patch"}
    first = "*** Add File: reports/new.md\r\n+文字\r\n"
    t("不拿另一檔標題", not H.handle({**patch, "tool_input": {"input": first + "*** Add File: other.md\r\n+# " + title}}))
    empty = "*** Add File: reports/new.md\n*** Add File: other.md\n+# " + title
    t("無換行的空新檔保留檔名", H._report_query("reports/new.md", {"input": "*** Add File: reports/new.md"}) == "new")
    t("修改舊稿不算新建", not H._report_query("reports/new.md", {"input": "*** Update File: reports/new.md\n+# " + title}))
    t("空檔不借用下一份文件標題", not H.handle({**patch, "tool_input": {"input": empty}}))
    t("新報告補丁可查標題", "prior.md" in ctx(H.handle({**patch, "tool_input": {"input": first + "+# " + title}})))
    for kind in ("executor", "verifier"):
        t("寫前報告候選只給主持 " + kind, not H.handle({**report, "session_id": kind, "thread_source": "subagent", "agent_id": "t", "agent_type": kind}))
    t("無主持身分不查報告", not H.handle({**report, "session_id": "nosource", "thread_source": None}))
    t("AGY 未呈現寫前候選", not H.handle({"threadSource": "user", "workspacePaths": [str(r)], "hookEventName": "PreToolUse", "conversationId": "agy-pre", "toolName": "Write", "toolInput": report["tool_input"]}))
    t("AGY 未消耗候選", "prior.md" in ctx(H.handle({**report, "session_id": "agy-pre"})))
    t("交接不搶主稿提示", not w("doc", "reports/_handoff/a.md") and "知識沉澱" in w("doc", "reports/a.md"))
    for src in ("compact", "clear", "resume"):
        sid = "session-" + src
        start = {**base, "session_id": sid, "hook_event_name": "SessionStart", "source": src}
        t(src + " 之前只提醒一次", "知識沉澱" in w(sid, "reports/a.md") and not w(sid, "reports/b.md"))
        t(src + " 不重播已送", "知識沉澱" not in ctx(H.handle(start)))
        t(src + " 之後下一次寫入", ("知識沉澱" in w(sid, "reports/c.md")) == (src != "resume"))
        t(src + " 再寫靜默", not w(sid, "reports/d.md"))
    H.K.ensure = lambda root, force=False: "busy"
    try:
        w("defer", "reports/a.md")
        w("wait", "reports/a.md")
        H.handle({**base, "session_id": "wait", "hook_event_name": "SessionStart", "source": "compact"})
    finally:
        H.K.ensure = real_ensure
    t("下一提問補送", "知識沉澱" in ctx(H.handle({**claude_prompt, "session_id": "defer"})))
    t("補送後當輪不重複", not w("defer", "reports/b.md"))
    t("忙碌跨壓縮後直接寫可送", "知識沉澱" in w("wait", "reports/b.md"))
    t("直接送後不留待送項", "知識沉澱" not in ctx(H.handle({**claude_prompt, "session_id": "wait"})))
    # 沒有要查也不會提醒的工具事件，不得檢查目錄（大專案一次要好幾秒）
    asked = []
    H.K.ensure = lambda root, force=False: asked.append(1) or "fresh"
    work = {**base, "session_id": "quick", "thread_source": "subagent", "agent_id": "a9", "agent_type": "executor"}
    try:
        plain = {"file_path": str(r / "src" / "a.py"), "content": "x"}
        for who in (work, {**base, "session_id": "quick"}):
            for ev, name, ti in (("PostToolUse", "Bash", {"command": "git status --short"}), ("PostToolUse", "Write", plain),
                                 ("PreToolUse", "Write", plain), ("PostToolUse", "AskUserQuestion", {"questions": []})):
                H.handle({**who, "hook_event_name": ev, "tool_name": name, "tool_input": ti})
        t("沒有要查的工具事件不檢查目錄", asked == [])
        H.handle({**work, "hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "grep -rn 蝕刻坑 ."}})
        t("有搜尋才檢查一次目錄", asked == [1])
    finally:
        H.K.ensure = real_ensure
    # 註冊：搜尋後的提示不擋指令。Claude 在背景跑，Codex 只問常駐服務、不開程式。要趕在寫檔、提問當下的不能進背景
    after_search = {}
    for host, search in (("claude", {"Bash", "Grep", "PowerShell"}), ("codex", {"Bash", "PowerShell", "shell", "exec_command"})):
        manifest = json.loads((HERE.parent / f".{host}-plugin" / "plugin.json").read_text(encoding="utf-8"))
        nodes = [(ev, set(n.get("matcher", "").split("|")), h) for f in manifest["hooks"]
                 for ev, ns in json.loads((HERE.parent / f).read_text(encoding="utf-8"))["hooks"].items() for n in ns for h in n["hooks"]]
        found = [(m, h) for ev, m, h in nodes if ev == "PostToolUse" and m & search]
        t(f"{host}：搜尋工具後的掛勾剛好一條", len(found) == 1 and found[0][0] >= search)
        after_search[host] = (*found[0], manifest)
        t(f"{host}：其餘掛勾都不在背景", not any(h.get("async") or h["type"] != "command" for _ev, _m, h in nodes if h is not found[0][1]))
    _, claude_hook, _ = after_search["claude"]
    t("claude：指令不等它，最久 30 秒", claude_hook["async"] is True and claude_hook["timeout"] == S.LIMIT == 30)
    matcher, hook, manifest = after_search["codex"]
    ask_for = ("hook_event_name", "session_id", "transcript_path", "cwd", "tool_name", "tool_input")
    t("codex：叫的是這支服務的這個工具，服務壞了最多等 3 秒，改檔後也叫一次",
      (hook["type"], hook["server"], hook["tool"], hook["timeout"]) == ("mcp_tool", S.NAME, S.TOOL["name"], 3) and "apply_patch" in matcher)
    t("codex：欄位剛好這六個（少了服務會壞，多要 agent_type 主對話會失敗）", hook["input"] == {k: "${%s}" % k for k in ask_for})
    spec = manifest["mcpServers"][hook["server"]]
    switches = {x for f in (S.__file__, H.__file__, H.K.__file__)
                for x in re.findall(r"""(?:environ(?:\.get\(|\[)|getenv\()["'](SLE_\w+)""", Path(f).read_text(encoding="utf-8"))}
    t("codex：三支程式會看的開關都有傳給服務", "SLE_COUNCIL_NESTED" in switches and set(spec["env_vars"]) == switches)
    t("根目錄沒有 .mcp.json（Claude 會自動載入它）", not (HERE.parent / ".mcp.json").exists())
    # Codex 的常駐服務：該不該提示、提示什麼都和直接跑 kb_hooks.py 一樣，差別只在晚一次呼叫交回
    def record(name: str, source, kind: str = "session_meta") -> str:
        f = td / f"{name}.jsonl"
        f.write_text(json.dumps({"type": kind, "payload": {"source": source}}) + "\n{}\n", encoding="utf-8")
        return str(f)
    logs = {k: record(str(k), {"subagent": {"thread_spawn": {"agent_role": k}}} if k else "cli") for k in ("executor", "verifier", None)}
    call = lambda cmd, kind="executor", tool="Bash", **k: {"hook_event_name": "PostToolUse", "session_id": "main", "cwd": str(r), "transcript_path": logs[kind],
                                                           "tool_name": tool, "tool_input": {"command": cmd}, **k}
    find = "grep -rn 蝕刻坑壁角定義 ."

    def says(args: dict, thread: str = "sub") -> tuple[str, bool]:
        got = S.answer("tools/call", {"arguments": args, "_meta": {"threadId": thread}})
        return got["content"][0]["text"], got["isError"]

    def flagged(word: str, got: tuple[str, bool]) -> bool:
        return word in got[0] and got[1] is True

    def later(args: dict, thread: str = "sub") -> tuple[str, bool]:
        """搜尋當下一定馬上回空白，等背景那支處理完，回下一次呼叫拿到的。"""
        first = says(args, thread)
        S.jobs.join()
        return says(call("git status"), thread) if first == ("", False) else first
    limit = S.jobs.maxsize
    with mock.object(S, "jobs", queue.Queue(1)):
        t("常駐服務：排隊滿了就說沒查，不無限堆積", limit == 8 and says(call(find)) == ("", False) and flagged("在排隊", says(call(find))))
    asked = []
    with mock.object(S, "look_up", side_effect=lambda event: asked.append(event) or ""):
        threading.Thread(target=S.work, daemon=True).start()
        for name, args, thread in (("普通指令", call("git status --short"), "sub"), ("改檔", call("*** Begin Patch", tool="apply_patch"), "sub"),
                                   ("主對話搜尋", call(find, None), "main"), ("不留紀錄的主對話搜尋", call(find, transcript_path=None), "main"),
                                   ("主對話開的另一個對話搜尋", call(find, None), "sub"), ("審查代理搜尋", call(find, "verifier"), "sub"),
                                   ("Codex 內建審查搜尋", call(find, transcript_path=record("review", {"subagent": "review"})), "sub"),
                                   ("別的程式開的對話搜尋", call(find, transcript_path=record("custom", {"custom": "x"})), "sub"),
                                   ("不是 SLE 專案", call(find, cwd=str(td)), "sub")):
            t(f"常駐服務：{name}不查、不提示", later(args, thread) == ("", False) and not asked)
        with mock.dict(os.environ, {"SLE_COUNCIL_NESTED": "1"}):
            t("常駐服務：巢狀審查不查", later(call(find)) == ("", False) and not asked)
        later(call(find))
        t("常駐服務：工作代理搜尋才查，身分照樣帶到", [(e["agent_id"], e["agent_type"], e["session_id"]) for e in asked] == [("sub", "executor", "main")])
        t("常駐服務：沒給對話編號就標成失敗", flagged("對話編號", says(call(find), "")))
        t("常駐服務：子代理沒有對話紀錄檔就標成失敗", flagged("對話紀錄檔", later(call(find, transcript_path=None))))
        for name, source, kind in (("種類不對", "cli", "other"), ("子代理少了型別那層", {"subagent": {}}, "session_meta"), ("沒看過的來源", {"new": {}}, "session_meta"),
                                   ("沒看過的來源字", "new", "session_meta"), ("沒看過的子代理字", {"subagent": "new"}, "session_meta"),
                                   ("型別不是字", {"subagent": {"thread_spawn": {"agent_role": []}}}, "session_meta")):
            odd = call(find, transcript_path=record("odd", source, kind))
            asked.clear()
            text, failed = later(odd)
            record("odd", {"subagent": {"thread_spawn": {"agent_role": "executor"}}})
            t(f"常駐服務：紀錄檔{name}就標成失敗，修好後認得回來", failed and "沒看過" in text and later(odd) == ("", False) and len(asked) == 1)
            S.roles.clear()
    S.ready["sub"], S.broken["sub"] = ["算好的"], ["第一次壞了", "第二次壞了"]
    t("常駐服務：別的對話拿不到", says(call("git status"), "other") == ("", False))
    text, failed = says(call("git status"))
    t("常駐服務：沒查成的每一次都先說，算好的提示留到再下一次，各交一次",
      failed and "第一次壞了" in text and "第二次壞了" in text and ctx(says(call("git status"))[0]) == "算好的" and says(call("git status")) == ("", False))
    from seats import _alive

    def gone(folder: Path) -> bool:
        """假的查詢程式和它再開的那支都關了。關掉要一點時間，最多等 5 秒。"""
        pids = [int(x) for x in (folder / "pids").read_text().split()]
        for _ in range(100):
            if not any(map(_alive, pids)):
                return True
            time.sleep(0.05)
        return False
    fake = {}
    for name, body in (("程式出錯", "sys.exit('程式自己壞了' if '--strict' in sys.argv else 0)"),
                       ("查太久", "kid = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdin=-3, stdout=-3, stderr=-3)\n"
                                  "pathlib.Path(__file__).with_name('pids').write_text(f'{os.getpid()} {kid.pid}')\ntime.sleep(60)")):
        fake[name] = td / name
        fake[name].mkdir()
        (fake[name] / "kb_hooks.py").write_text("import os, pathlib, subprocess, sys, time\n" + body + "\n", encoding="utf-8")
    with mock.object(S, "HERE", str(fake["程式出錯"])), mock.dict(os.environ, {"PYTHONIOENCODING": "cp950"}):
        for _ in range(2):
            S.jobs.put((call(find), logs["executor"], "sub"))
        S.jobs.join()
        text, failed = says(call("git status"))
        t("常駐服務：查詢程式連錯兩次，下一次呼叫標成失敗，兩次都說", failed and text.count("程式自己壞了") == 2)
    with mock.multiple(S, HERE=str(fake["查太久"]), LIMIT=3):
        t("常駐服務：查太久就連它開的程式一起關掉，下一次呼叫標成失敗", flagged("TimeoutExpired", later(call(find))) and gone(fake["查太久"]) and S.running is None)
    (fake["查太久"] / "pids").unlink()
    with mock.multiple(S, HERE=str(fake["查太久"]), closing=True):
        t("常駐服務：收工之後，排隊的不再開始查", S.look_up(call(find)) == "" and not (fake["查太久"] / "pids").exists())
    cut = Mock(**{"buffer.write.side_effect": BrokenPipeError})
    with mock.multiple(S, running=Mock(), closing=False), mock.object(os, "chdir"), mock.object(S.threading, "Thread"), \
            mock.object(sys, "stdin", Mock(buffer=[b'{"id": 1, "method": "ping"}'])), mock.object(sys, "stdout", cut):
        try:
            S.main()
        except BrokenPipeError:
            pass
        ended = S.running.terminate_tree.called and S.closing
    t("常駐服務：Codex 那頭先斷了，正在查的照樣關掉", ended)
    # kb_hooks 的 --strict：沒查成要拋錯。平常照舊靜默
    work = {**call(find), "agent_id": "strict", "agent_type": "executor"}
    states, waits = [], []

    def waited(_s) -> None:
        waits.append(1)
        if len(waits) == 3:
            H.K._release(building)
    with mock.object(H.K, "ensure", side_effect=lambda root, force=False: states.pop(0)), mock.object(H.time, "sleep", side_effect=waited):
        def handled(strict: bool, *order: str) -> str:
            states[:] = order
            with mock.object(H, "STRICT", strict):
                try:
                    return H.handle(work)
                except Exception as e:  # noqa: BLE001
                    return f"拋錯 {e}"
        building = H.K._acquire(r / H.K.RUN / "build.lock")
        with mock.object(H, "BUILD_WAIT_S", -1):
            t("kb_hooks：別人建目錄建太久，--strict 拋錯，不一直等", handled(True, "busy").startswith("拋錯") and not waits)
        t("kb_hooks：等的時間比服務的上限短，說得出原因", H.BUILD_WAIT_S < S.LIMIT)
        t("kb_hooks：別人正在建目錄時，平常靜默，--strict 等鎖放了才再查，中間不重掃",
          handled(False, "busy") == "" and "F-001" in handled(True, "busy", "fresh") and len(waits) == 3)
        t("kb_hooks：gitignore 無法核實時，平常靜默，--strict 拋錯", handled(False, "unverified") == "" and handled(True, "unverified").startswith("拋錯"))
        with mock.object(H, "_pick", side_effect=H.K.IgnoreUnverified("x")):
            t("kb_hooks：查到一半無法核實時，平常靜默，--strict 拋錯", handled(False, "fresh") == "" and handled(True, "fresh").startswith("拋錯"))
    broke = [subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(HERE)!r}); import kb_hooks as H; H.handle = lambda p: 1 / 0; sys.exit(H.main())", *flag],
                            input=b"{}", capture_output=True) for flag in ([], ["--strict"])]
    t("kb_hooks 自己壞掉：平常靜默，--strict 拋錯",
      broke[0].returncode == 0 and not broke[0].stderr and broke[1].returncode != 0 and b"ZeroDivisionError" in broke[1].stderr)
    # 照設定檔寫的啟動方式真的跑：Claude 那條的輸出就是標準答案，Codex 的服務要一樣
    direct = subprocess.run([shutil.which(claude_hook["command"]), *(a.replace("${CLAUDE_PLUGIN_ROOT}", str(HERE.parent)) for a in claude_hook["args"])],
                            input=json.dumps({**call(find), "agent_id": "direct", "agent_type": "executor"}).encode(), capture_output=True, cwd=td).stdout
    server = subprocess.Popen([shutil.which(spec["command"]), *spec["args"]], cwd=HERE.parent / spec["cwd"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def ask(method: str, thread: str = "", **params) -> dict:
        server.stdin.write(json.dumps({"id": 1, "method": method, "params": {**params, "_meta": {"threadId": thread}}}).encode() + b"\n")
        server.stdin.flush()
        return json.loads(server.stdout.readline())

    def after(args: dict, thread: str) -> tuple[str, bool]:
        got = ask("tools/call", thread, name=S.TOOL["name"], arguments=args)["result"]
        return got["content"][0]["text"], got["isError"]
    try:
        server.stdin.write("壞資料\n[]\n".encode())
        t("常駐服務：壞資料不會弄死它，工具不給 AI 看", ask("tools/list")["result"]["tools"][0]["_meta"]["ui"]["visibility"] == ["app"])
        t("常駐服務：不認得的方法回錯誤", ask("resources/list").get("error", {}).get("code") == -32601)
        server.stdin.write(b'{"id": 1, "method": "initialize", "params": [1]}\n')
        server.stdin.flush()
        t("常駐服務：參數不對只回錯誤，不會死", json.loads(server.stdout.readline())["error"]["code"] == -32603 and "result" in ask("ping"))
        first, got = after(call(find), "sub"), ("", False)
        for _ in range(100):  # 算好之前每次都要馬上回空白
            got = after(call("git status"), "sub")
            if got[0]:
                break
            time.sleep(0.1)
        t("常駐服務：算完在下一次呼叫交回，內容和 Claude 那條相同", first == ("", False) and "F-001" in ctx(got[0]) and json.loads(got[0]) == json.loads(direct))
        t("常駐服務：只交一次", after(call("git status"), "sub") == ("", False))
    finally:
        server.stdin.close()
        t("常駐服務：對話結束就關", server.wait(10) == 0)
    server = subprocess.Popen([sys.executable, "-S", "-c", f"import sys; sys.path.insert(0, {str(HERE)!r}); import codex_search_service as S; S.HERE = {str(fake['查太久'])!r}; S.main()"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        stuck = [after(call(find), "sub")]
        for _ in range(200):
            if (fake["查太久"] / "pids").exists():
                break
            time.sleep(0.05)
        stuck.append(after(call("git status"), "sub"))
        t("常駐服務：查詢卡住時，搜尋和普通指令照樣馬上回", stuck == [("", False)] * 2)
    finally:
        server.stdin.close()
        t("常駐服務：查到一半對話結束，查詢和它開的程式都關掉", server.wait(10) == 0 and gone(fake["查太久"]))
    # gitignore 無法核實：ensure 回 unverified 當 busy 靜默；檢索途中拋 IgnoreUnverified 也整次不輸出
    H.K.ensure = lambda root, force=False: "unverified"
    t("unverified 時提問不輸出", H.handle({**claude_prompt, "session_id": "s37"}) == "")
    t("unverified 時 SessionStart 不輸出", H.handle({**base, "session_id": "s38", "hook_event_name": "SessionStart"}) == "")
    H.K.ensure = real_ensure
    real_pick = H._pick
    def _boom(*a, **k):
        raise H.K.IgnoreUnverified("x")
    H._pick = _boom
    t("檢索途中 gitignore 無法核實：整次不輸出", H.handle({**claude_prompt, "session_id": "s39"}) == "")
    H._pick = real_pick
    t("相對路徑用 payload cwd（cwd≠專案根）", "知識沉澱" in w("s35", "rel2.md", cwd=str(r / "reports")))
    t("CRLF patch 的實驗卡不算成果", "知識沉澱" not in ctx(H.handle({**base, "session_id": "s36", "hook_event_name": "PostToolUse", "tool_name": "apply_patch",
                                                               "tool_input": {"input": f"*** Add File: {r / 'experiments' / 'e2' / 'EXP-5.md'}\r\n"}})))
    H.handle({**base, "session_id": "s37", "hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "tool_input": {"questions": []}})
    w("s37", str(r / ".rsx" / "user-decisions" / "UD-9.md"))
    t("寫定案卡清掉定案提醒", "user-decisions" not in ctx(H.handle({**base, "session_id": "s37", "hook_event_name": "UserPromptSubmit", "prompt": "繼續"})))
    agy = lambda cid, tool, args: H.handle({"threadSource": "user", "hookEventName": "PostToolUse", "conversationId": cid, "workspacePaths": [str(r)],
                                            "toolCall": {"name": tool, "args": args}})
    agy("c31", "write_to_file", {"TargetFile": str(r / "reports" / "g.md")})
    agy("c31", "write_to_file", {"TargetFile": str(r / ".rsx" / "findings" / "F-902.md")})
    t("AGY 之後寫了卡就不補成果提醒", "知識沉澱" not in ctx(H.handle({"threadSource": "user", "hookEventName": "PreInvocation", "conversationId": "c31",
                                                              "workspacePaths": [str(r)], "lastUserInput": "繼續"})))
    def agy_hint(key, event="PreInvocation", **kw):
        return "知識沉澱" in ctx(H.handle({"threadSource": "user", "hookEventName": event,
            "conversationId": key, "workspacePaths": [str(r)], "lastUserInput": "同題", **kw}))
    agy("start", "write_to_file", {"TargetFile": str(r / "reports" / "g.md")})
    t("AGY 開始時補送一次", agy_hint("start", "SessionStart", source="compact") and not agy_hint("start"))
    agy_hint("same")
    agy("same", "write_to_file", {"TargetFile": str(r / "reports" / "g.md")})
    t("AGY 同題補送一次", agy_hint("same") and not agy_hint("same"))
    agy_hint("same", "SessionStart", source="resume", lastUserInput="另一段舊上下文")
    agy("same", "write_to_file", {"TargetFile": str(r / "reports" / "g.md")})
    t("普通恢復夾帶文字不重置", not agy_hint("same"))
    agy_hint("same", "SessionStart", source="compact")
    agy("same", "write_to_file", {"TargetFile": str(r / "reports" / "g.md")})
    t("AGY 壓縮後再次寫出成果可補送", agy_hint("same"))
    H.K.ensure = lambda root, force=False: "busy"
    try:
        for sid in ("session-pending", "session-card"):
            w(sid, "reports/a.md")
        w("session-card", ".rsx/findings/F-901.md")
    finally:
        H.K.ensure = real_ensure
    compact = {**base, "hook_event_name": "SessionStart", "source": "compact", "session_id": "session-pending"}
    t("寫卡取消待送後壓縮", "知識沉澱" not in ctx(H.handle({**compact, "session_id": "session-card"})))
    t("子代理不消耗主持者待送", "知識沉澱" not in ctx(H.handle({**compact, "thread_source": "subagent", "agent_id": "worker", "agent_type": "executor"})))
    pending = H._state_path(r, compact)
    original = (pending.read_bytes(), pending.stat().st_mtime_ns)
    H.handle(dict(unknown,hook_event_name="SessionStart",session_id="session-pending",source="compact"))
    t("匿名壓縮不消耗也不刷新待送", original == (pending.read_bytes(), pending.stat().st_mtime_ns))
    t("可注入的壓縮事件補一次", "知識沉澱" in ctx(H.handle(compact)) and not w("session-pending", "reports/b.md"))
    # AGY 延後搜尋只用當次提問剩下的列數
    real_q = H.K.query
    row = lambda x: f"- `{x}` · ok · 2026 · 測試列 → `.rsx/findings/{x}.md`"
    def fake_q(root, text, cat="index", k=5, exclude=None):
        if text.startswith("滿"):
            return [row(f"P{cat}{i}") for i in range(k)][:k]
        if text.startswith("少"):
            return [row("P1")] if cat == "index" else []
        return [row(f"Q{i}") for i in range(1, 7)] if cat == "index" else []  # 延後搜尋命中很多：只能補到剩餘列數
    H.K.query = fake_q
    try:
        for cid, ptxt, want in (("c40", "滿額提問", False), ("c41", "少量提問", True)):
            agy(cid, "grep_search", {"Query": "舊搜尋"})
            o = ctx(H.handle({"threadSource": "user", "hookEventName": "PreInvocation", "conversationId": cid, "workspacePaths": [str(r)], "lastUserInput": ptxt}))
            t(f"AGY 延後搜尋{'補剩餘列' if want else '不擠掉當次提問'}", ("Q1" in o) == want and o.count("- `") == H.MAX_ROWS)
    finally:
        H.K.query = real_q
    # 鎖逾時：只輸出檢索列，不輸出寫不進狀態的沉澱提醒
    H.handle({**base, "session_id": "s38", "hook_event_name": "UserPromptSubmit", "prompt": "寫報告"})
    held = H.K._acquire(H._state_path(r, {**base, "session_id": "s38"}).with_suffix(".lock"))
    try:
        t("鎖逾時時寫成果不提醒", "知識沉澱" not in w("s38", str(r / "reports" / "locked.md")))
    finally:
        H.K._release(held)
    agy_w = {"threadSource": "user", "hookEventName": "PostToolUse", "conversationId": "c30", "workspacePaths": [str(r)],
             "toolCall": {"name": "write_to_file", "args": {"TargetFile": str(r / "reports" / "c.md")}}}
    t("AGY 寫成果當下不輸出", H.handle(agy_w) == "")
    t("AGY 下一次提問補沉澱提醒", "知識沉澱" in ctx(H.handle({"threadSource": "user", "hookEventName": "PreInvocation", "conversationId": "c30",
                                                       "workspacePaths": [str(r)], "lastUserInput": "繼續"})))

    t("缺入口句的舊專案在 SessionStart 補一句", "INDEX.md" in ctx(H.handle({**base, "session_id": "s30", "hook_event_name": "SessionStart"})))
    linked = td / "linked"
    (linked / ".rsx").mkdir(parents=True)
    (linked / ".rsx/sle.lock").write_text("contract: x", encoding="utf8")
    outside = td / "other-entry.md"
    outside.write_text(H.K.KB_ENTRY, encoding="utf8")
    try:
        (linked / "AGENTS.md").symlink_to(outside)
    except OSError:
        print("SKIP 主機不支援測試用符號連結")
    else:
        with mock.object(Path, "read_text", side_effect=AssertionError):
            t("不讀連出工作區的入口", not H._has_entry(linked))
    (r / "AGENTS.md").write_text("# x\n\n" + H.K.KB_ENTRY + "\n", encoding="utf-8")
    t("已有入口句就不補", H.handle({**base, "session_id": "s31", "hook_event_name": "SessionStart"}) == "")

    (r / ".rsx" / "notes" / "INDEX.md").unlink()
    (r / ".rsx" / "findings").chmod(0o755)
    t("目錄被刪會自動重建", "F-001" in ctx(H.handle({**claude_prompt, "session_id": "s40"})))

    ask = {**base, "session_id": "s70", "hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion",
           "tool_input": {"questions": [{"question": "要用哪個方案？"}]}}
    H.handle(ask)
    t("使用者回答選項後，下一次提問提醒寫定案卡",
      "user-decisions" in ctx(H.handle({**claude_prompt, "session_id": "s70", "prompt": "好，繼續"})))
    H.handle(ask | {"session_id": "s72"})
    H.handle({**base, "session_id": "s72", "hook_event_name": "PostToolUse", "tool_name": "Write",
              "tool_input": {"file_path": str(r / ".rsx" / "findings" / "F-777.md"), "content": "x"}})
    t("寫別的卡不會清掉定案提醒",
      "user-decisions" in ctx(H.handle({**claude_prompt, "session_id": "s72", "prompt": "好，繼續"})))
    H.handle({**claude_prompt, "session_id": "s71"})
    t("compact 後去重重置、同列會再推",
      "F-001" in ctx(H.handle({**base, "session_id": "s71", "hook_event_name": "SessionStart", "source": "compact",
                                 "prompt": claude_prompt["prompt"]})))
    t("每次注入不超過 MAX_ROWS 列", all(ctx(H.handle({**claude_prompt, "session_id": f"s8{i}"})).count("\n- `") <= H.MAX_ROWS for i in range(2)))

    # 跨專案：在 A 的 session 裡操作 B 專案的檔，不能查 B、也不能在 B 落狀態
    rb = Path(td) / "projB"
    (rb / ".rsx" / "findings").mkdir(parents=True)
    (rb / ".rsx" / "sle.lock").write_text("contract: x\n", encoding="utf-8")
    (rb / ".rsx" / "findings" / "F-900.md").write_text("---\nid: F-900\nstatus: ok\ntitle: 乙專案專屬的蝕刻坑壁角定義\n---\n", encoding="utf-8")
    H.K.ensure(rb)
    cross = {**base, "session_id": "s90", "hook_event_name": "PreToolUse", "tool_name": "Write",
             "tool_input": {"file_path": str(rb / ".rsx" / "findings" / "F-901.md"), "content": "蝕刻坑壁角定義"}}
    o = H.handle(cross)
    t("跨專案：工具目標在 B，不推 B 的卡、不在 B 落狀態",
      "F-900" not in o and not (rb / ".rsx" / "run" / "kb-hooks").exists())

    long = "- `F9` · ok · 2026 · " + "很長的標題" * 100 + " → `.rsx/findings/F9.md`"
    t("長列截標題但保留路徑", H._short(long).endswith("→ `.rsx/findings/F9.md`") and len(H._short(long)) < 300)

    # 經過真正的行程：stdin 壞 JSON、無 stdin 都 exit 0
    for payload in ("{not json", ""):
        cp = subprocess.run([sys.executable, str(HERE / "kb_hooks.py")], input=payload.encode(), capture_output=True)
        t(f"壞輸入 exit 0 且 stdout、stderr 都空（{payload!r}）", cp.returncode == 0 and cp.stdout == b"" and cp.stderr == b"")
    cp = subprocess.run([sys.executable, str(HERE / "kb_hooks.py")],
                        input=json.dumps({**claude_prompt, "session_id": "s50"}, ensure_ascii=False).encode("utf-8"), capture_output=True)
    t("行程輸出 UTF-8 JSON", cp.returncode == 0 and "F-001" in json.loads(cp.stdout.decode("utf-8"))["hookSpecificOutput"]["additionalContext"])

    # 主代理沒有角色訊號的工具事件、非提問事件：直接結束，不匯入 kb_index
    probe = ("import json, sys; sys.path.insert(0, sys.argv[1]); import kb_hooks as H; "
             "out = H.handle(json.loads(sys.argv[2])); print('F-001' in out); print('kb_index' in sys.modules)")
    search = {"cwd": str(r), "session_id": "s-probe", "hook_event_name": "PostToolUse", "tool_name": "Grep", "tool_input": {"pattern": "蝕刻坑壁角定義"}}
    for label, ev, loaded in (("主代理沒有角色訊號", search, "False"),
                              ("工作子代理", {**search, "agent_id": "a1", "agent_type": "executor"}, "True")):
        cp = subprocess.run([sys.executable, "-c", probe, str(HERE), json.dumps(ev)], capture_output=True, text=True, encoding="utf-8")
        said, imported = (cp.stdout.split() + ["", ""])[:2]
        t(f"{label}：{'不' if loaded == 'False' else ''}匯入 kb_index", cp.returncode == 0 and imported == loaded)
        t(f"{label}：{'不提示' if loaded == 'False' else '照樣提示命中的卡'}", said == loaded)

    # 併發：同一 session 8 個行程同時搜尋，狀態交易有鎖 → 同一列只輸出一次、狀態檔仍是合法 JSON
    pay = json.dumps({**base, "session_id": "s99", "hook_event_name": "PostToolUse", "tool_name": "Grep",
                      "tool_input": {"pattern": "蝕刻坑壁角定義"}}, ensure_ascii=False).encode("utf-8")
    H.K.ensure(r)  # 先建好：行程只搶狀態鎖，不搶重建
    gate = H.K._acquire(H._state_path(r, json.loads(pay)).with_suffix(".lock"))  # 先占住狀態鎖，8 個行程都送完輸入才同時放行
    procs = [subprocess.Popen([sys.executable, str(HERE / "kb_hooks.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE) for _ in range(8)]
    for p_ in procs:
        p_.stdin.write(pay)
        p_.stdin.close()
    time.sleep(0.8)  # 讓 8 個行程都跑到等鎖那一步（等鎖上限 2 秒）
    H.K._release(gate)
    outs = [p_.stdout.read().decode("utf-8") for p_ in procs]
    for p_ in procs:
        p_.wait()
    t("8 行程同時搶同一 session 的狀態鎖：F-001 剛好輸出一次", sum("F-001" in o_ for o_ in outs) == 1)
    t("併發後狀態檔都是合法 JSON", all(json.loads(f_.read_text(encoding="utf-8")) is not None for f_ in (r / ".rsx" / "run" / "kb-hooks").glob("*.json")))
    # 確定性的鎖測試：測試先占住 s97 的狀態鎖，鉤子要等滿上限、逾時後照常輸出但不寫狀態
    g97 = {**base, "session_id": "s97", "hook_event_name": "PostToolUse", "tool_name": "Grep", "tool_input": {"pattern": "蝕刻坑壁角定義"}}
    sp97 = H._state_path(r, g97)
    held = H.K._acquire(sp97.with_suffix(".lock"))
    t0 = time.monotonic()
    o97 = H.handle(g97)
    waited = time.monotonic() - t0
    H.K._release(held)
    t("狀態鎖被占用：等滿上限、照常輸出、不寫狀態", waited >= H.LOCK_WAIT_S * 0.9 and "F-001" in ctx(o97) and not sp97.exists())
    t("正式的鎖等待上限是 2 秒", DEFAULT_LOCK_WAIT == 2.0)

    active = dict(base, session_id="used",hook_event_name="PostToolUse",tool_name="Write",
                  tool_input={"file_path":"reports/prior.md"},tool_response={"type":"update"})
    t("主持覆寫沿用原提醒", "知識沉澱" in ctx(H.handle(active)))
    active_file = H._state_path(r, active)
    os.utime(active_file,(time.time()-8*86400,)*2)
    with mock.object(H,"_save",side_effect=AssertionError):
        t("內容未變不重寫，保留使用時間", not H.handle(active) and active_file.stat().st_mtime > time.time()-60)
    H.handle(dict(active,hook_event_name="SessionStart",source="resume"))
    t("持續使用普通恢復不重播", active_file.exists() and not H.handle(active))
    t("AGY Stop 靜默", not H.handle({"threadSource":"user","hookEventName":"Stop","workspacePaths":[str(r)]}))
    inner = r/"reports"/"nested"
    (inner/".rsx").mkdir(parents=True)
    (inner/".rsx/sle.lock").write_text("contract: x",encoding="utf8")
    t("巢狀專案不觸發", not H.handle(dict(active,session_id="inside",tool_input={"file_path":"reports/nested/a.md"})))
    # 7 天沒動的狀態檔在 SessionStart 清掉，新的留著
    kd = r / ".rsx" / "run" / "kb-hooks"
    stale, fresh = kd / "old.json", kd / "new.json"
    stale.write_text(json.dumps({"pend_output": True}), encoding="utf-8")
    fresh.write_text("{}", encoding="utf-8")
    os.utime(stale, (time.time() - 8 * 86400,) * 2)
    H.handle({**base, "session_id": "s98", "hook_event_name": "SessionStart"})
    t("SessionStart 清掉 7 天前的狀態檔、留新的", not stale.exists() and fresh.exists())
    busy_s, old_lock = kd / "busy.json", kd / "fresh.lock"
    busy_s.write_text("{}", encoding="utf-8")
    old_lock.write_text("", encoding="utf-8")
    (kd / "fresh.json").write_text("{}", encoding="utf-8")
    for x in (busy_s, old_lock):
        os.utime(x, (time.time() - 8 * 86400,) * 2)
    hold = H.K._acquire(busy_s.with_suffix(".lock"))
    try:
        H.handle({**base, "session_id": "s96", "hook_event_name": "SessionStart"})
    finally:
        H.K._release(hold)
    t("清理不動正被鎖住的狀態檔", busy_s.exists())
    t("清理不刪鎖檔（鎖檔老、狀態新也一樣）", old_lock.exists() and (kd / "fresh.json").exists())

# 多工作樹：別隊已提交的卡在開場提示數量，提問時跟本地列一起比對
with tempfile.TemporaryDirectory() as td:
    r = make_project(Path(td))
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

    def g(*a):
        subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", *a], cwd=r, env=env, check=True, capture_output=True, timeout=60)
    try:
        g("init", "-q", "-b", "main")
    except (OSError, subprocess.SubprocessError):
        g = None
        print("skip 多工作樹鉤子測試：git 不可用")
    if g:
        (r / ".gitignore").write_text(".rsx/run/\n.rsx/notes/\n", encoding="utf-8")
        g("add", "-A"), g("commit", "-q", "-m", "base"), g("checkout", "-q", "-b", "teamA")
        (r / ".rsx" / "findings" / "F-900.md").write_text("---\nid: F-900\nstatus: verified\ntitle: 側壁粗糙度的頻譜判準已驗證\n---\n", encoding="utf-8")
        g("add", "-A"), g("commit", "-q", "-m", "A"), g("checkout", "-q", "main")
        base = {"session_id": "wt1", "cwd": str(r), "thread_source": "user"}
        start = ctx(H.handle({**base, "hook_event_name": "SessionStart"}))
        t("開場提示他處卡數量與查法", "還沒有的知識卡 1 張" in start and "kb_index.py" in start)
        hit = ctx(H.handle({**base, "hook_event_name": "UserPromptSubmit", "prompt": "側壁粗糙度的頻譜判準有人驗證過嗎？"}))
        t("提問時他處卡一起命中並標來源", "F-900" in hit and "他處未整合：teamA@" in hit)
        # 一次觸發查三份目錄，他處卡只掃一次；下一次觸發要重掃，不能沿用
        scans, real_git = [], H.K._git

        def scan(i: int) -> tuple[str, int]:
            before = scans.count("for-each-ref")
            H.K._git = lambda root, *a, **k: scans.append(a[0]) or real_git(root, *a, **k)
            try:
                out = ctx(H.handle({**base, "session_id": f"wt-scan{i}", "hook_event_name": "UserPromptSubmit", "prompt": "側壁粗糙度的頻譜判準有人驗證過嗎？"}))
            finally:
                H.K._git = real_git
            return out, scans.count("for-each-ref") - before

        first = scan(1)
        g("checkout", "-q", "-b", "teamB")
        (r / ".rsx" / "findings" / "F-902.md").write_text("---\nid: F-902\nstatus: verified\ntitle: 側壁粗糙度的頻譜判準另一次驗證\n---\n", encoding="utf-8")
        g("add", "-A"), g("commit", "-q", "-m", "B"), g("checkout", "-q", "main")
        second = scan(2)
        t("同一次觸發只掃一次他處卡", first[1] == 1)
        t("下一次觸發重掃，找得到剛出現的他處卡", second[1] == 1 and "F-902" not in first[0] and "F-902" in second[0])
        g("branch", "-q", "-D", "teamB")
        g("merge", "-q", "--no-edit", "teamA")
        t("併入後開場不再提示", "還沒有的知識卡" not in ctx(H.handle({**base, "session_id": "wt2", "hook_event_name": "SessionStart"})))

print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
