#!/usr/bin/env python
"""hooks/pre_tool_use_qualification_guard.py 的 self-check。

這個守門的價值全在「兩側都對」：該擋的擋住、合法輸入照樣放行、而且守的目錄與產生者寫的目錄是同一個。
只驗「種錯會紅」會漏掉守門太窄（把開發者自己的檔也擋掉）與守門搬家（產生者換了路徑、hook 還在守舊地方），
所以每個阻擋案例都配一條反向對照。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "scripts"))

import pre_tool_use_qualification_guard as hook  # noqa: E402


def _w(path: str, tool: str = "Write", **extra) -> dict:
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"file_path": path, **extra}}


def _self_check() -> int:
    fails: list[str] = []

    def deny(payload: dict, want: str, label: str) -> None:
        got = hook.evaluate(payload)
        if got is None:
            fails.append(f"{label}：該擋卻放行")
        elif want not in got:
            fails.append(f"{label}：絕句缺「{want}」→ {got[:80]}")

    def allow(payload: dict, label: str) -> None:
        got = hook.evaluate(payload)
        if got is not None:
            fails.append(f"{label}：合法輸入被擋 → {got[:80]}")

    root = hook.QUAL_ROOT
    home = os.path.expanduser("~")

    # ① 該擋的：兩類紀錄、四種寫法（絕對路徑、~ 展開、雙反斜線、參數前後有引號）
    deny(_w(os.path.join(root, "support", "support-claude.json")), "拒絕寫入資格紀錄目錄", "絕對路徑寫支援紀錄")
    deny(_w(root + "/grants/readonly-run.json"), "使用者本人手簽", "寫授權紀錄")
    deny(_w("~/.sle/qualification/support/support-codex.json"), "拒絕寫入", "波浪路徑")
    deny(_w(root.replace("/", "\\") + "\\support\\support-agy.json"), "拒絕寫入", "反斜線路徑")
    deny(_w('"' + root + '/grants/x.json"'), "拒絕寫入", "帶引號路徑")
    deny(_w(root + "/support/../support/support-claude.json"), "拒絕寫入", "路徑繞路（.. 段落）")
    # ② 該擋的：檔名參數正常、別個參數命中（多參數工具）
    deny({"hook_event_name": "PreToolUse", "tool_name": "Edit",
          "tool_input": {"file_path": "docs/notes.md", "path": root + "/grants/x.json"}}, "拒絕寫入", "第二參數命中")
    # ③ 該擋的：apply_patch 沒有獨立 path 參數，路徑藏在 patch 本文
    deny({"hook_event_name": "PreToolUse", "tool_name": "apply_patch",
          "tool_input": {"input": f"*** Begin Patch\n*** Update File: {root}/grants/x.json\n+added\n*** End Patch"}},
         "拒絕寫入", "apply_patch 本文")
    # ③b apply_patch 的目標要照語法抓（含 Move to 的目的地）並走同一條正規化，不能只靠本文子串
    def _patch(body: str) -> dict:
        return {"hook_event_name": "PreToolUse", "tool_name": "apply_patch",
                "tool_input": {"input": "*** Begin Patch\n" + body + "*** End Patch\n"}}

    deny(_patch(f"*** Add File: {root}/grants/new.json\n+{{}}\n"), "拒絕寫入", "apply_patch Add 到紀錄目錄")
    deny(_patch(f"*** Update File: docs/notes.md\n*** Move to: {root}/grants/x.json\n"),
         "拒絕寫入", "apply_patch 把別檔搬進紀錄目錄")
    deny(_patch("*** Update File: ~/.sle/../.SLE/qualification/grants/x.json\n+x\n"),
         "拒絕寫入", "大小寫與 .. 混合的繞路寫法")
    # 反向對照：文件本文「提到」那個目錄（改的是文件，不是紀錄）不得被擋——擋下去連改文件都做不了
    allow(_patch(f"*** Update File: C:/sle/skills/research-goal/SKILL.md\n-碰 ~/.sle/qualification/ 的舊行\n+x\n"),
         "文件裡提到該目錄")
    allow(_patch("*** Update File: C:/sle/hooks/README.md\n-舊行\n+x\n"), "patch 與該目錄無關")
    # ④ 反向對照：合法輸入必須放行（守門太窄會把開發與本體一起擋掉）
    allow(_w("C:/sle/scripts/qualification_records.py"), "本體同名檔")
    allow(_w(root + ".bak/support-claude.json"), "前綴相似但不是該目錄")
    allow(_w(root + "/../other/notes.md"), "同父目錄的別子目錄")
    allow(_w(home.replace("\\", "/") + "/.sle/release-state.json"), "同目錄樹的其他檔")
    allow({"hook_event_name": "PreToolUse", "tool_name": "Read",
           "tool_input": {"file_path": root + "/support/support-claude.json"}}, "讀取該目錄")
    allow({"hook_event_name": "PreToolUse", "tool_name": "Bash",
           "tool_input": {"command": "echo x > " + root + "/grants/x.json"}}, "非寫檔工具（如實上限）")
    # ⑤ fail-open 邊界
    allow({"hook_event_name": "PreToolUse", "tool_name": "Write", "tool_input": "不是 dict"}, "tool_input 壞掉")
    deny(_w(root + "/support/support-claude.json"), "qualification_records.py", "絕句要講得出補法")
    # ⑥ 產生者與守門守同一個目錄（產生者搬家而 hook 沒跟上，這裡就要紅）
    import qualification_records as QR
    if hook._norm(hook.QUAL_ROOT) != hook._norm(str(QR.QUAL_ROOT)):
        fails.append(f"守門守 {hook.QUAL_ROOT}，產生者卻寫 {QR.QUAL_ROOT}")
    deny(_w(str(QR.support_path("claude"))), "拒絕寫入", "產生者的支援紀錄路徑")
    deny(_w(str(QR.grants_dir() / "x.json")), "拒絕寫入", "產生者的授權紀錄目錄")

    # ⑦ 輸出協定：兩種宿主的拒絕協定都要照協定發
    p = _w(root + "/grants/x.json")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        hook._emit_deny(p, "R")
    out = json.loads(buf.getvalue())
    if out.get("hookSpecificOutput", {}).get("permissionDecision") != "deny":
        fails.append(f"Claude 協定不對：{out}")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        hook._emit_deny({**p, "hook_event_name": "BeforeTool"}, "R")
    out = json.loads(buf.getvalue())
    if (out.get("decision"), out.get("reason")) != ("deny", "R"):
        fails.append(f"BeforeTool 協定不對：{out}")

    # ⑧ symlink／junction 繞路（2026-11-29 第 3 輪網頁席 M-6）：讀取端用 resolve() 認落點，
    #    守門若只看 abspath／normpath，經連結的路徑就放行，而那份檔還是會被讀成受保護目錄裡的紀錄。
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        td48 = Path(td)
        keep_root = hook.QUAL_ROOT
        try:
            fake = td48 / "qual"
            (fake / "support").mkdir(parents=True)
            (td48 / "elsewhere").mkdir()
            hook.QUAL_ROOT = str(fake)
            try:
                os.symlink(str(fake), str(td48 / "link"), target_is_directory=True)
                os.symlink(str(td48 / "elsewhere"), str(td48 / "freelink"), target_is_directory=True)
                linked = True
            except OSError as exc:
                linked = False
                print(f"[qualification-guard] 本機不給建 symlink（{exc.__class__.__name__}）："
                      "⑧ 的連結形態這一輪未測，這是「沒測到」不是「測過不會」")
            if linked:
                deny(_w(str(td48 / "link" / "support" / "support-claude.json")), "拒絕寫入",
                     "經 symlink 寫進紀錄目錄")
                deny({"hook_event_name": "PreToolUse", "tool_name": "apply_patch",
                      "tool_input": {"input": f"*** Begin Patch\n*** Add File: "
                                      f"{td48 / 'link' / 'grants' / 'x.json'}\n+{{}}\n*** End Patch\n"}},
                     "拒絕寫入", "apply_patch 經 symlink 加進紀錄目錄")
                allow(_w(str(td48 / "freelink" / "notes.md")), "經 symlink 寫到別處（反向對照）")
        finally:
            hook.QUAL_ROOT = keep_root

    if fails:
        print(f"[sle-qualification-guard self_check] FAIL {len(fails)} 條:", file=sys.stderr)
        for f in fails:
            print("   ", f, file=sys.stderr)
        return 1
    print("pre_tool_use_qualification_guard.py self_check OK（9 組：兩類紀錄四種寫法／多參數命中／"
          "apply_patch 本文／apply_patch 目標語法（含 Move to 與大小寫繞路，兩條反向對照）／"
          "六條反向對照放行／fail-open／與產生者同目錄／兩種拒絕協定／"
          "symlink 繞路（含寫到別處的反向對照））")
    return 0


if __name__ == "__main__":
    sys.exit(_self_check())
