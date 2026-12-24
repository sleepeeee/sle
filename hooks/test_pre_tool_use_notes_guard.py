#!/usr/bin/env python
"""hooks/pre_tool_use_notes_guard.py 的 self-check。

守衛集合只有兩類（``log*.md`` 含當月活檔與 archive 同名檔、``backlog/<ID>.md``）；
``status.md`` 與 ``BACKLOG.md`` 明確不守衛（寫入端已封頂）。本測試的重點是那些
「換個壞輸入就永遠不會失敗」的案例：舊版 glob 写成 ``log-*.md`` 時，
``log.md`` 落在安全網之外，而只造 ``log-2026-11.md`` 案例的測試永遠抓不到。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pre_tool_use_notes_guard as hook  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sle_upgrade  # noqa: E402

BIG, SMALL = 31 * 1024, 29 * 1024   # 31KB / 29KB（門檻 30,000 bytes）


def _read_payload(root: Path, rel: str, **extra) -> dict:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    size = extra.pop("_size", BIG)
    p.write_bytes(b"x" * size)
    return {"hook_event_name": "PreToolUse", "tool_name": "Read",
            "tool_input": {"file_path": str(p), **extra}}


def _self_check() -> int:
    fails: list[str] = []

    def check(tag: str, cond: bool, extra: str = "") -> None:
        if not cond:
            fails.append(f"{tag}{': ' + extra if extra else ''}")

    check("0 讀取門檻與寫入端的明細上限同值", hook.MAX_BYTES == sle_upgrade.DETAIL_MAX,
          f"MAX_BYTES={hook.MAX_BYTES} DETAIL_MAX={sle_upgrade.DETAIL_MAX}")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)

        # (1) 月檔 31KB 擋、29KB 放
        r = hook.evaluate(_read_payload(root, ".rsx/notes/log-2026-11.md", _size=BIG))
        check("1a 31KB 月檔必須被擋", r is not None, "放行了")
        r = hook.evaluate(_read_payload(root, ".rsx/notes/log-2026-11.md", _size=SMALL))
        check("1b 29KB 月檔必須放行", r is None, str(r)[:80])

        # (2) 當月活檔 log.md 同樣要擋（舊版 glob 帶連字號就是在這裡永遠不會失敗）
        r = hook.evaluate(_read_payload(root, ".rsx/notes/log.md", _size=BIG))
        check("2a 31KB 的 log.md 必須被擋", r is not None, "放行了——活檔不在守衛集合")
        r = hook.evaluate(_read_payload(root, ".rsx/notes/log.md", _size=SMALL))
        check("2b 29KB 的 log.md 必須放行", r is None, str(r)[:80])

        # (3) 守衛集合的正面斷言：直接問 regex，不靠 case 湊
        for rel in (".rsx/notes/log.md", ".rsx/notes/log-2026-11.md",
                    ".rsx/notes/log-2026-11-p2.md", ".rsx/notes/archive/log-2025-12.md",
                    ".rsx/notes/backlog/A-1.md", ".rsx/notes/archive/backlog/A-1.md"):
            check(f"3 守衛集合含 {rel}", bool(hook._GUARDED_RE.search(rel)))
        for rel in ("status.md", "BACKLOG.md", ".rsx/notes/status.md", ".rsx/notes/BACKLOG.md",
                    ".rsx/notes/report-2026-11-01.md", "notes/log.md", ".rsx/knowledge/REF-001.md"):
            check(f"3 守衛集合不含 {rel}", not hook._GUARDED_RE.search(rel))

        # (4) 兩側集合交集為空（寫入端放行的檔不得被讀取端擋死）
        check("4 兩側交集為空",
              not any(hook._GUARDED_RE.search("x/.rsx/notes/" + n) for n in hook.NOT_GUARDED),
              str(hook.NOT_GUARDED))

        # (5) 一個約 40KB、每格都 ≤200 bytes 的合法 BACKLOG 必須放行（兩道閘不得互相矛盾）
        legal = ["| 來源 ID | 優先級 | 主題 | 一行現況證據 |", "|---|---|---|---|"]
        cell = "長" * 60                                   # 180 bytes ≤ 200
        while sum(len(x.encode("utf-8")) for x in legal) < 40 * 1024:
            legal.append(f"| SLE-{len(legal):03d} | 高 | {cell} | {cell} |")
        bl = root / ".rsx" / "notes" / "BACKLOG.md"
        bl.parent.mkdir(parents=True, exist_ok=True)
        bl.write_text("\n".join(legal), encoding="utf-8")
        check("5a 合法 40KB BACKLOG 必須放行",
              hook.evaluate({"hook_event_name": "PreToolUse", "tool_name": "Read",
                             "tool_input": {"file_path": str(bl)}}) is None,
              f"{bl.stat().st_size} bytes 被擋")
        check("5b 該檔確實超過 guard 門檻", bl.stat().st_size > hook.MAX_BYTES,
              f"{bl.stat().st_size}")
        check("5c 每格 ≤200 bytes（合法性前提）",
              max(len(c.strip().encode("utf-8")) for ln in legal if ln.startswith("| SLE")
                  for c in ln.strip().strip("|").split("|")) <= 200)

        # (6) 明細檔 31KB 擋
        r = hook.evaluate(_read_payload(root, ".rsx/notes/backlog/A-1.md", _size=BIG))
        check("6 31KB 的 backlog/A-1.md 必須被擋", r is not None, "放行了")

        # (7) 被擋時的提示要給可用的 grep 範例與取段寫法
        check("7 提示含 grep 範例", r is not None and "grep -rn" in r and "log*.md" in r
              and "limit" in r, str(r)[:120])
        archive_r = hook.evaluate(_read_payload(root, ".rsx/notes/archive/backlog/A-2.md", _size=BIG))
        check("7b 歸檔明細的搜尋涵蓋活區與歸檔", archive_r is not None
              and f'"{root / ".rsx" / "notes"}"' in archive_r, str(archive_r)[:300])

        # (8) 取段讀是出口，必須放行；Write 一律不擋
        p = root / ".rsx" / "notes" / "log.md"
        check("8a 帶 offset/limit 的取段讀放行",
              hook.evaluate({"hook_event_name": "PreToolUse", "tool_name": "Read",
                             "tool_input": {"file_path": str(p), "offset": 1,
                                            "limit": 120}}) is None)
        check("8b Write 大檔不擋",
              hook.evaluate({"hook_event_name": "PreToolUse", "tool_name": "Write",
                             "tool_input": {"file_path": str(p), "content": "y" * BIG}}) is None)

        # (9) 非 notes 路徑與未知工具一律放行（fail-open 邊界）
        check("9a 非 notes 路徑放行",
              hook.evaluate({"hook_event_name": "PreToolUse", "tool_name": "Read",
                             "tool_input": {"file_path": str(root / "big.md")}}) is None)
        check("9b 未知工具放行",
              hook.evaluate({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                             "tool_input": {"command": "cat " + str(p)}}) is None)
        check("9c 讀不存在的檔放行（交給 Read 自己報錯）",
              hook.evaluate({"hook_event_name": "PreToolUse", "tool_name": "Read",
                             "tool_input": {"file_path": str(root / ".rsx" / "notes" / "log-1999-01.md")}}) is None)

    if fails:
        print(f"[sle-notes-guard self_check] FAIL {len(fails)} 條:", file=sys.stderr)
        for f in fails:
            print("   ", f, file=sys.stderr)
        return 1
    print("pre_tool_use_notes_guard.py self_check OK（9 組：月檔／活檔 log.md／守衛集合正反例／"
          "兩側交集為空／合法 40KB BACKLOG 放行／明細檔／提示含 grep 範例／取段與 Write 放行／fail-open 邊界）")
    return 0


if __name__ == "__main__":
    sys.exit(_self_check())
