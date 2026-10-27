"""sle_init.py 的 upgrade 子模組（cap-hook-and-migration-split 2026-06-30）。

抽出 ensure_upgrade_structure 用到的兩類 helper：
- status.md／log.md 合規檢查（K-4：fenced code 內的 marker 不算數）
- 既有 CLAUDE.md awareness directive 同步更新

0.8.85（refactor-python-side）拔除兩支一次性遷移工：舊版 notes 單檔的自動拆檔，
以及 v0.6.0 functional state 的自動搬遷。舊專案改由使用者手動建 status.md 與 log.md
（plan 已知風險 R-1，代價已獲使用者接受）。

對 sle_init.py 的依賴用 **late import**（避免 circular）。本模組只被 sle_init.py 呼叫，
不暴露公開 API；外部請走 `sle_init.ensure_upgrade_structure(root)`。
"""
from __future__ import annotations

import re
import shutil
from datetime import datetime, timezone
from pathlib import Path


# ───── status.md marker 規格（K-4 修法：fenced code 內 marker 不算數） ─────

_STATUS_MARKERS = (
    re.compile(r"<!--\s*MISSION_START\s*-->"),
    re.compile(r"<!--\s*MISSION_END\s*-->"),
    re.compile(r"<!--\s*TACTICAL_START\s*-->"),
    re.compile(r"<!--\s*TACTICAL_END\s*-->"),
)
# Zone B 段界（容忍 ### 或 ## 兩格式）
_ZONE_B_HEAD = re.compile(r"^(#{2,3})\s+(\d{4}-\d{2}-\d{2}.*)$", re.MULTILINE)


_FENCE_RE = re.compile(r"^```", re.MULTILINE)


def _fenced_ranges(text: str) -> list[tuple[int, int]]:
    """回 fenced code block 的 (start, end) 範圍清單。

    K-4 修法（ship review 雙臂 M-1 共識）：marker 在 fenced code 內不算數。
    用 ^``` 配對切 ranges；奇數個 fence → 最後一個視為到 EOF。
    """
    fences = [m.start() for m in _FENCE_RE.finditer(text)]
    ranges = []
    for i in range(0, len(fences), 2):
        start = fences[i]
        end = fences[i + 1] if i + 1 < len(fences) else len(text)
        ranges.append((start, end))
    return ranges


def _in_fence(pos: int, ranges: list[tuple[int, int]]) -> bool:
    return any(s <= pos <= e for s, e in ranges)


def _status_md_valid(path: Path) -> bool:
    """檢查 status.md 是否含 4 marker（exactly-once、順序正確、非 fenced code 內）。

    K-4 修法：過濾 fenced code block 內的 marker matches。
    """
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    fences = _fenced_ranges(text)
    positions = []
    for rx in _STATUS_MARKERS:
        # 只計非 fence 內的 matches
        matches = [m for m in rx.finditer(text) if not _in_fence(m.start(), fences)]
        if len(matches) != 1:
            return False
        positions.append(matches[0].start())
    return positions == sorted(positions)


def _log_md_valid(path: Path) -> bool:
    """檢查 log.md 是否含 header 行。"""
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    return text.startswith("# sle 工作日誌")


def _update_existing_claude_awareness(root: Path, ver: str) -> None:
    """更新既有 CLAUDE.md awareness block 指向 status.md（migration scenario）。

    重用既有 _BEGIN_RE / _END_RE / _classify FSM。
    """
    from sle_init import phase, _classify, _awareness_block, _experiments_dir, _BEGIN_RE, _END_RE  # late import

    claude = root / "CLAUDE.md"
    if not claude.exists():
        return
    text = claude.read_text(encoding="utf-8")
    state = _classify(text)
    if state == "A":
        # K-2 修法（ship review gemini C-2）：state A 不可靜默 return、SHALL fail-loud
        phase("  WARN: CLAUDE.md 無 sle:awareness block(state A)；directive 未自動加入")
        phase("  範例：手動把以下加到 CLAUDE.md 末尾：")
        phase("    <!-- sle:awareness:begin v=" + ver + " -->")
        phase("    > 本專案用 sle。新對話載入：本檔 → .rsx/notes/status.md → .rsx/notes/BACKLOG.md")
        phase("    <!-- sle:awareness:end -->")
        return
    if state in ("C", "D"):
        phase(f"  WARN: CLAUDE.md sle:awareness marker 殘缺(Case {state})；directive 未更新、請手動修")
        return
    # state == "B"：合法 awareness block，替換成新版指 status.md
    block = _awareness_block(ver, _experiments_dir(root))
    pattern = re.compile(r"\n?" + _BEGIN_RE.pattern + r".*?" + _END_RE.pattern + r"\n?", re.DOTALL)
    updated = pattern.sub("\n" + block.strip("\n") + "\n", text, count=1)
    if updated != text:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
        backup = claude.with_name(f"CLAUDE.md.sle-bak-{ts}")
        shutil.copy2(claude, backup)
        claude.write_text(updated, encoding="utf-8")
        phase(f"  ~ CLAUDE.md(awareness directive 更新到本版格式；backup {backup.name})")
