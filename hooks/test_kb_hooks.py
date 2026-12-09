#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kb_hooks.py 的自檢：四宿主 payload、去重、更新後再推、靜默條件、從不阻擋、沉澱提醒。用法：python hooks/test_kb_hooks.py"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import kb_hooks as H  # noqa: E402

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
    base = {"session_id": "s1", "cwd": str(r)}
    claude_prompt = {**base, "hook_event_name": "UserPromptSubmit", "prompt": "蝕刻坑壁角的定義之前有做過嗎？"}

    out = H.handle(claude_prompt)
    t("Claude 新任務帶出既有卡", "F-001" in ctx(out) and "不是證據" in ctx(out))
    t("輸出是 additionalContext、不是 deny/block", out and "deny" not in out and '"block"' not in out)
    t("同一 session 重複不推", H.handle(claude_prompt) == "")
    t("子代理一律靜默（含 general-purpose 審查備援）",
      H.handle({**claude_prompt, "session_id": "s60", "agent_id": "a1", "agent_type": "general-purpose"}) == "")
    nosid = {k: v for k, v in claude_prompt.items() if k != "session_id"}
    t("沒有 session id 不去重（每次都推、不落狀態檔）",
      "F-001" in ctx(H.handle(nosid)) and "F-001" in ctx(H.handle(nosid))
      and not (r / ".rsx" / "run" / "kb-hooks" / "nosession.json").exists())

    f = r / ".rsx" / "findings" / "F-001.md"
    f.write_text("---\nid: F-001\nstatus: superseded\ntitle: 蝕刻坑壁角的定義與量測方法\n---\n", encoding="utf-8")
    t("卡片更新後再推", "superseded" in ctx(H.handle(claude_prompt)))

    t("無關提問無輸出", H.handle({**base, "session_id": "s2", "hook_event_name": "UserPromptSubmit", "prompt": "幫我寫一封請假信"}) == "")
    t("系統通知不檢索", H.handle({**base, "session_id": "s3", "hook_event_name": "UserPromptSubmit",
                              "prompt": "<task-notification>蝕刻坑壁角的定義</task-notification>"}) == "")

    grep = {**base, "session_id": "s4", "hook_event_name": "PostToolUse", "tool_name": "Grep", "tool_input": {"pattern": "蝕刻坑壁角定義"}}
    t("Grep 後附目錄", "F-001" in ctx(H.handle(grep)))
    bash = {**base, "session_id": "s5", "hook_event_name": "PostToolUse", "tool_name": "Bash",
            "tool_input": {"command": "cd x && rg -n '蝕刻坑壁角定義' .rsx | head"}}
    t("shell rg 後附目錄", "F-001" in ctx(H.handle(bash)))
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

    gem = {"session_id": "g1", "cwd": str(r), "hook_event_name": "BeforeAgent", "prompt": "蝕刻坑壁角的定義之前有做過嗎？"}
    t("Gemini BeforeAgent 注入", "F-001" in ctx(H.handle(gem)))
    gem_after = {"session_id": "g2", "cwd": str(r), "hook_event_name": "AfterTool", "tool_name": "grep_search",
                 "tool_input": {"pattern": "蝕刻坑壁角定義"}}
    t("Gemini AfterTool 注入", "F-001" in ctx(H.handle(gem_after)))

    agy_post = {"hookEventName": "PostToolUse", "conversationId": "c1", "workspacePaths": [str(r)],
                "toolCall": {"name": "run_command", "args": {"CommandLine": "rg 蝕刻坑壁角定義 ."}}}
    t("AGY PostToolUse 不輸出（不能注入）", H.handle(agy_post) == "")
    agy_pre = {"hookEventName": "PreInvocation", "conversationId": "c1", "workspacePaths": [str(r)], "lastUserInput": "繼續"}
    o = H.handle(agy_pre)
    t("AGY 下一次 PreInvocation 補注搜尋命中（injectSteps）", "injectSteps" in o and "F-001" in ctx(o))
    # 既有 scaffold guard 測資的巢狀形狀：工作區在 common、工具在 postToolHookArgs.toolCall、沒有頂層 hookEventName
    nested_post = {"common": {"workspacePaths": [str(r)], "conversationId": "c9"},
                   "postToolHookArgs": {"toolCall": {"name": "run_command", "args": {"CommandLine": "rg 蝕刻坑壁角定義 ."}}}}
    t("AGY 巢狀封包：解析成 agy／post_tool 且找得到專案根",
      H.classify(H.normalize(nested_post)) == ("agy", "post_tool") and H.project_root(H.normalize(nested_post)) is not None)
    H.handle(nested_post)
    o = H.handle({"common": {"workspacePaths": [str(r)], "conversationId": "c9"},
                  "preInvocationHookArgs": {"lastUserInput": "繼續"}})
    t("AGY 巢狀封包：延後搜尋在下一次 PreInvocation 補注", "injectSteps" in o and "F-001" in ctx(o))

    # 沉澱：三件實質動作沒寫卡 → 下一次提問提醒一次；寫卡後歸零
    sed = {**base, "session_id": "s20", "hook_event_name": "PostToolUse", "tool_name": "Write"}
    for i in range(3):
        H.handle({**sed, "tool_input": {"file_path": str(r / f"src{i}.py"), "content": "x"}})
    H.handle({**base, "session_id": "s20", "hook_event_name": "Stop"})
    t("Stop 不輸出、不擋", H.handle({**base, "session_id": "s20", "hook_event_name": "Stop"}) == "")
    o = H.handle({**base, "session_id": "s20", "hook_event_name": "UserPromptSubmit", "prompt": "下一步"})
    t("有實質成果沒寫卡 → 下一次提問提醒", "知識沉澱" in ctx(o))
    t("提醒過就不重複", "知識沉澱" not in ctx(H.handle({**base, "session_id": "s20", "hook_event_name": "UserPromptSubmit", "prompt": "再下一步"})))
    for i in range(3):
        H.handle({**sed, "session_id": "s21", "tool_input": {"file_path": str(r / f"src{i}.py"), "content": "x"}})
    H.handle({**sed, "session_id": "s21", "tool_input": {"file_path": str(r / ".rsx" / "findings" / "F-900.md"), "content": "x"}})
    t("寫過卡就不提醒", "知識沉澱" not in ctx(H.handle({**base, "session_id": "s21", "hook_event_name": "UserPromptSubmit", "prompt": "下一步"})))
    t("只讀檔不提醒", H.handle({**base, "session_id": "s22", "hook_event_name": "UserPromptSubmit", "prompt": "下一步"}) == "")

    t("缺入口句的舊專案在 SessionStart 補一句", "INDEX.md" in ctx(H.handle({**base, "session_id": "s30", "hook_event_name": "SessionStart"})))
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

print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
