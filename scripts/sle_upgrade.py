"""sle_init.py 的 upgrade migration 子模組（cap-hook-and-migration-split 2026-06-30）。

抽出 ensure_upgrade_structure 內部所有 migration helpers：
- latest.md → status.md + log.md atomic migration（cap-latest-md-zone-b）
- v0.6.0 `.rsx/guard/` + `.rsx/council/` + `.sle/` → `.rsx/run/`（functional-state-no-git）
- 既有 CLAUDE.md awareness directive 同步更新

對 sle_init.py 的依賴用 **late import**（避免 circular）。本模組只被 sle_init.py 呼叫，
不暴露公開 API；外部請走 `sle_init.ensure_upgrade_structure(root)`。
"""
from __future__ import annotations

import os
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


def _split_latest_md(text: str, date: str) -> tuple[str, str]:
    """把 latest.md 拆成 (status_md_content, log_md_content)。

    Zone A → status.md TACTICAL「現在在做什麼」段；MISSION 空 placeholder。
    Zone B 所有段（容忍 ## / ###）→ log.md，統一轉 ## 段格式、最新在最上。
    """
    from sle_init import LOG_HEADER, HANDOFF_SELF_SUFFICIENCY  # late import: 避免 circular

    # 抽 Zone A 內容（<!-- ZONE_A_START --> 至 <!-- ZONE_A_END --> 之間）
    zone_a_match = re.search(
        r"<!--\s*ZONE_A_START\s*-->(.*?)<!--\s*ZONE_A_END\s*-->",
        text, re.DOTALL
    )
    zone_a_raw = zone_a_match.group(1).strip() if zone_a_match else "（未找到 Zone A 內容）"
    # K-5 修法（ship review gemini M-2）：剝掉 Zone A 內 `## 現在在做什麼` / `## 進行中的 Changes` 等子標題
    # 避免跟新模板 TACTICAL 子段標題重疊；只保留實質條目內容。
    zone_a_content = re.sub(
        r"^#{1,3}\s+(現在在做什麼|進行中的\s*Changes[^\n]*|Zone A[^\n]*)\s*\n",
        "",
        zone_a_raw,
        flags=re.MULTILINE,
    ).strip()

    # 抽所有 Zone B 段（## 或 ### 開頭 + YYYY-MM-DD）
    segments = []
    for m in _ZONE_B_HEAD.finditer(text):
        start = m.start()
        # 找下一段的開始
        next_m = _ZONE_B_HEAD.search(text, m.end())
        end = next_m.start() if next_m else len(text)
        # 統一轉 ## 格式
        seg = "## " + m.group(2) + text[m.end():end]
        segments.append(seg.rstrip())

    # 過濾掉 Zone B 段中誤抽到的 Zone A 段（Zone A 內可能有日期 ## 但在 marker 之間）
    if zone_a_match:
        za_start, za_end = zone_a_match.start(), zone_a_match.end()
        segments = [
            seg for seg, m in zip(segments, _ZONE_B_HEAD.finditer(text))
            if not (za_start <= m.start() <= za_end)
        ]

    status_content = f"""# sle 狀態（status.md）

> 新視窗讀完此檔即懂當前現況。MISSION 段 ship 不洗、TACTICAL 段 ship 整段覆寫。
> 歷史問 `log.md`、待辦問 `BACKLOG.md`、其他不來此攬。

<!-- MISSION_START -->
## 大方向（milestone-scope、ship 不洗、由 explore 階段 offer 寫入）

- **目標**：未設定 milestone；長期方向可用 `/sle:explore` 浮出後決定、或暫看 BACKLOG / log.md 推測
- **為什麼**：—
- **完成判準**：—
- **開始於**：—
<!-- MISSION_END -->

---

<!-- TACTICAL_START -->
## 當前狀態（ship 整段覆寫；可獨立理解、新視窗讀完就懂）

> 最後更新：{date}（migration from latest.md）

### 現在在做什麼

（從 latest.md Zone A 承接）

{zone_a_content}

### 進行中的 Changes（未 ship）

（從 latest.md Zone A 已含、見上）

### 交接補充（user 喊「換視窗 / 寫交接到 status」時主代理塞當下 session 精華；交接內容 MUST NOT 寫入 MISSION，依性質分流到此段、findings 或 log.md；ship 收尾自動清空。{HANDOFF_SELF_SUFFICIENCY}）

（空）
<!-- TACTICAL_END -->
"""

    if segments:
        log_content = LOG_HEADER + "\n" + "\n\n".join(segments) + "\n"
    else:
        log_content = LOG_HEADER + f"\n## {date} migration\n\n- 從 latest.md 拆出、原 Zone B 無段或無法解析\n"

    return status_content, log_content


def _migrate_latest_to_status_log(rsx: Path, date: str) -> None:
    """atomic transaction：拆 latest.md → status.md + log.md + timestamped bak。

    流程：
      1. 寫 status.md.tmp + log.md.tmp
      2. 備份 latest.md → latest.md.bak-YYYYMMDD-HHMMSS（timestamped、永不覆寫）
      3. os.replace（cross-platform atomic）：tmp → 正式
      4. os.unlink 刪原 latest.md（bak 已備份）
    任何 step 失敗 → 清 .tmp、印手動指令、exit non-zero。
    """
    from sle_init import phase, fail  # late import: 避免 circular

    notes = rsx / "notes"
    latest = notes / "latest.md"
    status = notes / "status.md"
    log = notes / "log.md"
    status_tmp = notes / "status.md.tmp"
    log_tmp = notes / "log.md.tmp"

    if not latest.exists():
        return

    # K-3 修法（ship review 雙臂共識）：rollback support。
    # 既有 status/log 若已存在、先搬 .pre 暫存；後續任一步驟失敗時 rollback。
    status_pre = notes / "status.md.pre-migration"
    log_pre = notes / "log.md.pre-migration"
    bak_created: Path | None = None
    status_replaced = False
    log_replaced = False

    try:
        text = latest.read_text(encoding="utf-8")
        status_content, log_content = _split_latest_md(text, date)

        # Step 0: 既有 status/log 先搬 .pre 暫存（防覆寫無 rollback）
        if status.exists():
            os.replace(str(status), str(status_pre))
        if log.exists():
            os.replace(str(log), str(log_pre))

        # Step 1: 寫 tmp
        status_tmp.write_text(status_content, encoding="utf-8")
        log_tmp.write_text(log_content, encoding="utf-8")

        # Step 2: timestamped bak（K-7 修法：collision-loop 處理同秒重跑/既有同名）
        ts_base = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        bak = notes / f"latest.md.bak-{ts_base}"
        suffix = 0
        while bak.exists():
            suffix += 1
            bak = notes / f"latest.md.bak-{ts_base}-{suffix}"
        shutil.copy2(latest, bak)
        bak_created = bak
        phase(f"  + {bak.name}(backup)")

        # Step 3: atomic rename（K-3：失敗時 rollback 已 replace 的）
        os.replace(str(status_tmp), str(status))
        status_replaced = True
        os.replace(str(log_tmp), str(log))
        log_replaced = True
        phase("  + .rsx/notes/status.md(從 latest.md 拆出)")
        phase("  + .rsx/notes/log.md(從 latest.md 拆出)")

        # Step 4: 刪原 latest.md（bak 已備份）
        os.unlink(str(latest))
        phase("  - .rsx/notes/latest.md(已刪、bak 保留)")

        # 成功：清 .pre 暫存
        for pre in (status_pre, log_pre):
            if pre.exists():
                try:
                    pre.unlink()
                except OSError:
                    pass
    except Exception as exc:
        # K-3 修法：rollback 順序 = 還原 status/log → 清 tmp → 刪剛建的 bak（不留半成品）
        if status_replaced and status_pre.exists():
            try:
                os.replace(str(status_pre), str(status))
            except OSError:
                pass
        if log_replaced and log_pre.exists():
            try:
                os.replace(str(log_pre), str(log))
            except OSError:
                pass
        if status_pre.exists():
            try:
                os.replace(str(status_pre), str(status))
            except OSError:
                pass
        if log_pre.exists():
            try:
                os.replace(str(log_pre), str(log))
            except OSError:
                pass
        for tmp in (status_tmp, log_tmp):
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        if bak_created and bak_created.exists():
            try:
                bak_created.unlink()
            except OSError:
                pass
        fail(
            f"latest.md migration 失敗：{exc}\n"
            f"  已 rollback 既有 status/log(如有)、清 tmp/bak。\n"
            f"  手動 migration：(a) 備份 {latest.as_posix()} → latest.md.bak-MANUAL\n"
            f"                  (b) 把 Zone A 內容剪到新檔 status.md(套 sle:init 模板)\n"
            f"                  (c) 把 Zone B 段(## YYYY-MM-DD ...)prepend 到新檔 log.md\n"
            f"                  (d) 刪原 latest.md"
        )


def _update_existing_claude_awareness(root: Path, ver: str) -> None:
    """更新既有 CLAUDE.md awareness block 指向 status.md（migration scenario）。

    重用既有 _BEGIN_RE / _END_RE / _classify FSM。
    """
    from sle_init import phase, _classify, _awareness_block, _BEGIN_RE, _END_RE  # late import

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
    block = _awareness_block(ver)
    pattern = re.compile(r"\n?" + _BEGIN_RE.pattern + r".*?" + _END_RE.pattern + r"\n?", re.DOTALL)
    updated = pattern.sub("\n" + block.strip("\n") + "\n", text, count=1)
    if updated != text:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
        backup = claude.with_name(f"CLAUDE.md.sle-bak-{ts}")
        shutil.copy2(claude, backup)
        claude.write_text(updated, encoding="utf-8")
        phase(f"  ~ CLAUDE.md(awareness directive 更新 latest→status；backup {backup.name})")


def _next_bak_name(parent: Path, base: str) -> Path:
    """產生 `<parent>/<base>-N`、N 從 1 起、找第一個不存在的；防同秒重跑同名衝突
    （plan review Gemini C1 採納、functional-state-no-git v0.7.0）。"""
    n = 1
    while True:
        candidate = parent / f"{base}-{n}"
        if not candidate.exists():
            return candidate
        n += 1
        if n > 9999:  # 極端保險
            raise SystemExit(f"_next_bak_name: 找不到可用 bak 後綴({parent}/{base}-1..9999 全占)")


def _migrate_to_run(root: Path) -> bool:
    """functional-state-no-git v0.7.0（ADR-08 supersede ADR-07）：

    把 v0.6.0 functional state 搬出 git：
      Step A：`.rsx/guard/` + `.rsx/council/` 下實檔 → `.rsx/run/`（git 自動 mark deleted）
      Step B：若 `.sle/` 存在 → live/tmp 搬 `.rsx/run/`、`.sle/` rename `.sle.bak-<ts>-retired-N/`

    idempotent：`.rsx/run/guard.jsonl` 已存在 + 舊路徑都不存在 → skip。
    失敗 fail-loud + rollback（bak.exists() 條件化 rmtree、防誤刪）。

    回 True 代表執行了遷移、False 代表 skip。
    """
    from sle_init import phase  # late import: 避免 circular

    rsx = root / ".rsx"
    sle = root / ".sle"
    old_guard = rsx / "guard"  # v0.6.0
    old_council = rsx / "council"  # v0.6.0
    run = rsx / "run"
    run_council = run / "council"
    run_tmp = run / "tmp"
    run_guard_jsonl = run / "guard.jsonl"

    # 偵測：是否有東西要搬？
    has_v06_state = (
        (old_guard / "guard.jsonl").exists()
        or (old_guard / ".gitkeep").exists()
        or any(old_council.glob("log*.jsonl") if old_council.is_dir() else [])
        or (old_council / "traces").is_dir()
        or (old_council / ".gitkeep").exists()
    )
    has_sle = sle.is_dir()

    if not has_v06_state and not has_sle:
        if run_guard_jsonl.exists():
            return False
        return False  # 全新專案、無事可做

    phase("跑 functional-state-no-git migration(搬 functional state 出 git → .rsx/run/)")

    # 確保目標 run 子目錄存在
    run_council.mkdir(parents=True, exist_ok=True)
    run_tmp.mkdir(parents=True, exist_ok=True)

    moved: list[tuple[Path, Path]] = []  # (src, dst) for rollback

    try:
        # === Step A：搬 v0.6.0 路徑（.rsx/guard/ + .rsx/council/）===
        if (old_guard / "guard.jsonl").exists():
            src = old_guard / "guard.jsonl"
            dst = run_guard_jsonl
            if dst.exists():
                ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
                dst = run / f"guard.jsonl.from-v06-{ts}"
            shutil.move(str(src), str(dst))
            moved.append((src, dst))
            phase(f"  + 搬 .rsx/guard/guard.jsonl → {dst.relative_to(root).as_posix()}")
        if old_council.is_dir():
            for f in old_council.glob("log*.jsonl"):
                if not f.is_file():
                    continue
                dst = run_council / f.name
                if dst.exists():
                    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
                    dst = dst.with_name(f"{dst.stem}.from-v06-{ts}{dst.suffix}")
                shutil.move(str(f), str(dst))
                moved.append((f, dst))
            # 搬 traces/
            old_traces = old_council / "traces"
            new_traces = run_council / "traces"
            if old_traces.is_dir():
                new_traces.mkdir(parents=True, exist_ok=True)
                for f in old_traces.iterdir():
                    if f.is_file() and f.name != ".gitkeep":
                        dst = new_traces / f.name
                        if dst.exists():
                            ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
                            dst = dst.with_name(f"{dst.stem}.from-v06-{ts}{dst.suffix}")
                        shutil.move(str(f), str(dst))
                        moved.append((f, dst))
            phase("  + 搬 .rsx/council/ → .rsx/run/council/")
            try: shutil.rmtree(old_council)
            except OSError: pass
        if old_guard.is_dir():
            try: shutil.rmtree(old_guard)
            except OSError: pass

        # === Step B：.sle/ retire（live/tmp 搬走、整個 rename 為 bak）===
        if has_sle:
            ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            bak = _next_bak_name(root, f".sle.bak-{ts}-retired")
            for live in sle.glob("live.*"):
                if live.is_file():
                    dst = run_council / live.name
                    if dst.exists():
                        dst = dst.with_name(f"{dst.stem}.from-sle-{ts}{dst.suffix}")
                    shutil.move(str(live), str(dst))
                    moved.append((live, dst))
            tmp_src = sle / "tmp"
            if tmp_src.is_dir():
                for f in tmp_src.iterdir():
                    if f.is_file():
                        dst = run_tmp / f.name
                        if dst.exists():
                            dst = dst.with_name(f"{dst.stem}.from-sle-{ts}{dst.suffix}")
                        shutil.move(str(f), str(dst))
                        moved.append((f, dst))
            sle.rename(bak)
            phase(f"  ~ .sle/ retire → {bak.name}(user 自審刪)")
        return True
    except Exception as exc:  # rollback
        phase(f"  ! migration 失敗：{exc!r}、跑 rollback")
        for src, dst in reversed(moved):
            try:
                if dst.exists() and not src.exists():
                    src.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(dst), str(src))
            except OSError:
                pass
        raise SystemExit(
            f"sle_init _migrate_to_run 失敗：{exc!r}\n"
            f"手動 migration 指令：mv .rsx/guard/guard.jsonl .rsx/run/ && "
            f"mv .rsx/council/* .rsx/run/council/ && mv .sle .sle.bak-manual"
        )


# alias 保留 backward-compat（v0.6.0 名稱）
_migrate_sle_to_rsx = _migrate_to_run
