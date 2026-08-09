#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sle PostToolUse hook — 知識卡寫入即自動向量索引（best-effort 即時增量）。

三重 guard：(1) tool_name 為 Write/Edit/MultiEdit (2) file_path 命中知識卡路徑
(3) 從 file_path 自身目錄向上找得到 `.rsx/sle.lock`（sle 專案；不用 payload 的 cwd——
agent 的 session cwd 可能與實際寫入的專案不同，見 should_index docstring）。皆滿足才
spawn detached helper（`_run_index.py`）背景執行索引；本體不碰鎖、<1s 內返回。

引擎（mcall/RAG）未裝 → 印一行 WARNING、exit 0，不阻擋寫入（見 `_run_index.resolve_mcall_entry`）。
索引語意：本 hook 為 best-effort 即時增量、`/sle:ship` 第 7 步的前景呼叫才是完整性兜底
（鎖協定詳見 `_run_index.py`）。
"""
from __future__ import annotations

import fnmatch
import json
import os
import subprocess
import sys
from pathlib import Path

_KNOWLEDGE_GLOBS = [
    f"*/.rsx/{sub}/*.md"
    for sub in ("knowledge", "decisions", "findings", "literature", "drift-hunts")
] + [
    "*/openspec/changes/archive/*/proposal.md",
    "*/openspec/changes/archive/*/design.md",
    "*/openspec/changes/archive/*/tasks.md",
    "*/openspec/changes/archive/*/specs/*/spec.md",
    "*/openspec/specs/*/spec.md",
]


def find_project_root(start: Path) -> Path | None:
    """向上遞迴找含 `.rsx/sle.lock` 的專案根。`cur.parent == cur` 自然終止，無層數硬限。"""
    cur = start.resolve()
    while True:
        if (cur / ".rsx" / "sle.lock").is_file():
            return cur
        if cur.parent == cur:
            return None
        cur = cur.parent


def matches_knowledge_path(file_path: str) -> bool:
    """判斷 file_path 是否為知識卡。排除 `_*.md`。resolve 成絕對路徑後比對。"""
    resolved = Path(file_path).resolve()
    if resolved.name.startswith("_"):
        return False
    posix = resolved.as_posix()
    return any(fnmatch.fnmatch(posix, g) for g in _KNOWLEDGE_GLOBS)


def should_index(tool_name: str, file_path: str) -> Path | None:
    """三重 guard：符合則回 project_root，否則回 None（不觸發索引）。

    專案根 SHALL 從 `file_path` 自身的目錄向上找（而非 payload 的 `cwd`）——
    Write/Edit/MultiEdit 的 file_path 保證絕對路徑，用它才能正確處理「agent 目前
    session cwd 在 A 專案、實際寫入 B 專案知識卡」的跨專案場景（apply 階段 review
    codex M-1 發現：本 change 自身 dogfood 過程即持續發生此模式——主 cwd 在 C:/sle、
    知識卡寫進 C:/sle_speace，用 cwd 找 root 會永遠找不到、hook 永遠不觸發）。
    """
    if tool_name not in ("Write", "Edit", "MultiEdit"):
        return None
    if not file_path or not matches_knowledge_path(file_path):
        return None
    return find_project_root(Path(file_path).resolve().parent)


def build_helper_payload(project_root: Path, mcall_argv: list[str], rsx_ref_scan_dirs) -> dict:
    """組 spawn 給 `_run_index.py` 的 hook 模式 payload。"""
    literature_dir = project_root / ".rsx" / "literature"
    return {
        "mode": "hook",
        "mcall_argv": mcall_argv,
        "rsx_ref_scan_dirs": os.pathsep.join(d.as_posix() for d in rsx_ref_scan_dirs(project_root)),
        "literature_scan_dir": literature_dir.as_posix() if literature_dir.is_dir() else "",
        "cwd": str(project_root),
        "lock_path": str(project_root / ".rsx" / "run" / "index.lock"),
        "log_path": str(project_root / ".rsx" / "run" / "index.log"),
    }


def spawn_kwargs_for_platform(platform: str) -> dict:
    """依平台組 detach spawn kwargs（兩平台參數互不支援，MUST NOT 混傳）。"""
    if platform == "win32":
        flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        return {"creationflags": flags}
    return {"start_new_session": True}


def spawn_helper(helper: Path, project_root: Path, helper_payload: dict) -> None:
    subprocess.Popen(
        [sys.executable, str(helper), json.dumps(helper_payload)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=str(project_root),
        **spawn_kwargs_for_platform(sys.platform),
    )


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:  # noqa: BLE001
        return 0

    # 整段 guard/解析/spawn 用同一個 try 包住——任何未預期例外（Path.resolve() 失敗、
    # import 失敗等）都 SHALL exit 0 + WARNING，不得讓寫入已完成的事實被非零碼誤判為 hook failure。
    try:
        tool_name = str(payload.get("tool_name", ""))
        tool_input = payload.get("tool_input", {})
        tool_input = tool_input if isinstance(tool_input, dict) else {}
        file_path = str(tool_input.get("file_path", ""))

        project_root = should_index(tool_name, file_path)
        if project_root is None:
            return 0

        # 引擎解析沿用 _run_index 同一份實作，避免兩處各寫一份 resolve_mcall_entry 漂移。
        helper = Path(__file__).parent / "_run_index.py"
        if not helper.exists():
            print(f"[sle-auto-index] WARNING: helper not found: {helper}", file=sys.stderr)
            return 0

        sys.path.insert(0, str(helper.parent))
        from _run_index import (  # noqa: E402
            has_rag_profiles_contract,
            resolve_mcall_entry,
            rsx_ref_scan_dirs,
        )

        mcall_argv = resolve_mcall_entry()
        # 有 `scripts/rag_profiles.py` 契約的專案，文獻索引不依賴 mcall——mcall 缺席
        # 只影響 rsx_ref 索引，不該連帶讓文獻索引也不觸發。兩者皆無才整段略過。
        if mcall_argv is None and not has_rag_profiles_contract(project_root):
            print(
                "[sle-auto-index] WARNING: mcall not found in env/PATH/~/.local/bin，"
                "自動索引略過（知識仍可 grep；要建手動跑 mcall vec index）",
                file=sys.stderr,
            )
            return 0
        if mcall_argv is None:
            print(
                "[sle-auto-index] WARNING: mcall not found，rsx_ref 索引略過；"
                "本專案有 scripts/rag_profiles.py，仍嘗試文獻 profile 索引",
                file=sys.stderr,
            )

        helper_payload = build_helper_payload(project_root, mcall_argv, rsx_ref_scan_dirs)
        spawn_helper(helper, project_root, helper_payload)
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"[sle-auto-index] WARNING: unexpected error, skip: {e!r}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    sys.exit(main())
