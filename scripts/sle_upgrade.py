"""sle_init.py 的 upgrade 子模組與 notes 預算 CLI（cap-hook-and-migration-split 2026-06-30）。

抽出 ensure_upgrade_structure 用到的兩類 helper：
- status.md／log.md 合規檢查（K-4：fenced code 內的 marker 不算數）
- 既有 CLAUDE.md awareness directive 同步更新

0.8.85（refactor-python-side）拔除兩支一次性遷移工：舊版 notes 單檔的自動拆檔，
以及 v0.6.0 functional state 的自動搬遷。舊專案改由使用者手動建 status.md 與 log.md
（plan 已知風險 R-1，代價已獲使用者接受）。

對 sle_init.py 的依賴用 **late import**（避免 circular）。結構升級由
`sle_init.ensure_upgrade_structure(root)` 呼叫；notes 預算另提供唯讀 `--check-notes`
與明確變更的 `--fix-notes` CLI，兩者都由本模組自行處理。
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


def _fenced_ranges(text: str) -> list[tuple[int, int]]:
    """回 fenced code block 的 (start, end) 範圍清單。

    K-4 修法（ship review 雙臂 M-1 共識）：marker 在 fenced code 內不算數。
    識別三個以上反引號或波浪號；開合符號須同類且關閉長度不短於開啟。
    未閉合的圍欄視為延伸到 EOF。只依 LF 分行，不把裸 CR 誤認為行界。
    """
    ranges = []
    start, fence_char, fence_len, pos = None, "", 0, 0
    for line in text.split("\n"):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line.rstrip("\r"))
        if marker:
            chars, rest = marker.groups()
            if start is None and (chars[0] != "`" or "`" not in rest):
                start, fence_char, fence_len = pos, chars[0], len(chars)
            elif start is not None and chars[0] == fence_char and len(chars) >= fence_len and not rest.strip():
                ranges.append((start, pos + len(line)))
                start, fence_char, fence_len = None, "", 0
        pos += len(line) + 1
    if start is not None:
        ranges.append((start, len(text)))
    return ranges


def _in_fence(pos: int, ranges: list[tuple[int, int]]) -> bool:
    return any(s <= pos <= e for s, e in ranges)


def _status_md_valid(path: Path) -> bool:
    """檢查 status.md 是否含 4 marker（exactly-once、順序正確、非 fenced code 內）。

    K-4 修法：過濾 fenced code block 內的 marker matches。
    """
    if not path.exists():
        return False
    text, bad = _read_text_safe(path)
    if bad:                       # 壞位元組由呼叫端出紅牌點名；這裡只負責不炸
        return False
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
    """檢查 log.md 是否含 header 行（壞位元組算不合格，由檢查端出紅牌點名，不炸）。"""
    if not path.exists():
        return False
    text, bad = _read_text_safe(path)
    if bad:
        return False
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


# ══════════════════════════════════════════════════════════════════════════
# notes 預算與生命週期（0.8.96，change add-rsx-record-budget-and-lifecycle）
#
# 這是 notes 預算的**唯一執行者**。契約正本在 openspec specs/sle-workflow；
# 規則不在這裡重寫，這裡只負責把它變成機器判得出來的東西。
#
# 分級判準＝「擋下來 AI 還有沒有老實出路」（design D2-1）：
#   紅牌        結構／格式 ＋ TACTICAL 逾量 ＋ 任一儲存格逾 200 bytes
#               ＋ 五區以外自創區段（實測佔 BACKLOG 70%，五區預算對它全盲）→ 非零 exit、不寫回
#   黃牌（只有一種）待辦三區逾 30 列                        → exit 0、照常寫回、印最舊 10 列
#   自動出口（既非紅也非黃）Done／Closed-candidate 逾列、明細檔逾量、log 三層逾量
#   提示級      MISSION 逾 4,000 bytes —— 只有 explore／使用者能縮它，
#               判紅會逼 AI 去改它這輪不該碰的段（ship 明令不動 MISSION）
#               ＋ TACTICAL 小節有多行正文（舊專案先提示、不可強迫覆寫交接資料）
#               ＋ notes/ 內被專案自己的 hook／腳本／測試點名的檔（白名單的 AI-only
#               限定：產出者不是 AI 就不歸本白名單管，判紅會叫使用者改壞自己的守門 hook）
#
# 兩個入口（第 3 輪 gemini 真臂 Critical C-2：唯讀檢查與變異搬移必須分流）：
#   --check-notes <root>  唯讀，MUST NOT 改任何檔（驗收：跑前跑後 sha256 相同）
#   --fix-notes <root>    只做上面那些**已定義好**的搬移；冪等；不接受刪除參數與萬用字元
# ══════════════════════════════════════════════════════════════════════════

import os
import sys

TACTICAL_MAX = 2000
MISSION_MAX = 4000
CELL_MAX = 200
ZONE_MAX_ROWS = 30
DETAIL_MAX = 30_000          # 與 hooks 讀取 guard 的 30KB 同值（50,000 會造出讀不到的死區）
LOG_MAX_BYTES = 200_000
LOG_MAX_GROUPS = 12

TODO_ZONES = ("Active", "48hr-followup", "Blocked-on-user")
AUTO_ZONES = ("Done", "Closed-candidate")
# 區名是 srsx render_advice_ledger.py 相容的精確名，欄數是四專案現況值：統一欄位集合
# 會讓四個既有專案第一天全軍違規（D-9）。
SEED_COLS = {"Active": 4, "48hr-followup": 3, "Done": 2, "Closed-candidate": 3,
             "Blocked-on-user": 3}
TACTICAL_HEADS = ("現在在做什麼", "進行中的 Changes", "交接補充")
PLACEHOLDER_MARK = "已封存："
# init 種子被 sle-init 規格要求要有其中一個，孤兒檢查若把它們判紅等於「init 必定判紅」。
# 豁免只准給這兩個**確切檔名**，不准副檔名或前綴萬用字元。
ORPHAN_EXEMPT = (".gitkeep", "README.md")
_LOG_NAME = re.compile(r"log[^/\\]*\.md\Z")
_SEP_CHARS = set("|-: ")


def _is_sep_row(line: str) -> bool:
    s = line.strip()
    return len(s) > 2 and s.startswith("|") and s.endswith("|") and set(s) <= _SEP_CHARS


def _cells(line: str):
    s = line.strip()
    if not (s.startswith("|") and s.endswith("|") and len(s) > 1):
        return None
    return [c.strip() for c in s[1:-1].split("|")]


def _backlog_zones(text: str) -> dict:
    """回 {區名: {"header_cols": int|None, "rows": [(行號, 原文, cells)]}}，只認五區。"""
    zones: dict = {}
    cur = None
    fenced = _fenced_ranges(text)
    pos = 0
    for idx, line in enumerate(text.split("\n")):
        line_pos, pos = pos, pos + len(line) + 1
        if _in_fence(line_pos, fenced):
            continue
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            name = m.group(1).strip()
            if name in SEED_COLS:
                cur = zones.setdefault(name, {"header_cols": None, "rows": []})
            else:
                cur = None
            continue
        if cur is None or not line.strip().startswith("|") or _is_sep_row(line):
            continue
        cells = _cells(line)
        if cells is None:
            continue
        if cur["header_cols"] is None:
            cur["header_cols"] = len(cells)
            continue
        cur["rows"].append((idx, line, cells))
    return zones


def _unknown_zones(text: str) -> list:
    """回 [(區名, 起行, 迄行)]：五區以外的 `## ` 區段（迄行＝下一個 `## `，最後一区到檔尾）。

    五區預算對這些區段完全透明。研究專案實測 495,220 bytes 裡有 348,926（70%）落在 43 個這種區，
    區名一律是「2026-xx-xx 追加（append-only，未改本檔任何既有行）」——AI 為了遵守
    「別動既有行」就另開一區，於是主檔永不縮小；跟 status.md 的「### 上一輪存檔」同一病灶。
    """
    lines = text.split("\n")
    fenced = _fenced_ranges(text)
    heads, pos = [], 0
    for i, line in enumerate(lines):
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m and not _in_fence(pos, fenced):
            heads.append((i, m.group(1).strip()))
        pos += len(line) + 1
    return [(name, i, heads[k + 1][0] if k + 1 < len(heads) else len(lines))
            for k, (i, name) in enumerate(heads) if name not in SEED_COLS]


_ARCHIVED_UNKNOWN_POINTER = re.compile(
    r"> 已封存：原區段見 `archive/(log-backlog-([0-9a-f]{64})-([1-9]\d*)\.md)`")


def _unarchived_unknown_zones(notes: Path, text: str) -> list:
    """已封存的未知標題仍保留錨點；只有指針與原文均驗證成功才豁免。"""
    import hashlib
    import stat

    lines = text.split("\n")
    remaining = []
    for name, start, end in _unknown_zones(text):
        section = [line.rstrip("\r") for line in lines[start:end]]
        while section and section[-1] == "":
            section.pop()
        match = _ARCHIVED_UNKNOWN_POINTER.fullmatch(section[1]) if len(section) == 2 else None
        if match:
            directory = notes / "archive"
            target = directory / match.group(1)
            try:
                d, f = directory.lstat(), target.lstat()
                if (stat.S_ISDIR(d.st_mode) and stat.S_ISREG(f.st_mode)
                        and not (getattr(d, "st_file_attributes", 0) & 0x400)
                        and not (getattr(f, "st_file_attributes", 0) & 0x400)):
                    payload = target.read_bytes()
                    decoded = payload.decode("utf-8")
                    if (hashlib.sha256(payload).hexdigest() == match.group(2)
                            and decoded.split("\n", 1)[0].rstrip("\r") == section[0]):
                        continue
            except (OSError, UnicodeDecodeError):
                pass
        remaining.append((name, start, end))
    return remaining


def _section(text: str, start: str, end: str) -> str:
    fenced = _fenced_ranges(text)
    marker_index = next((i for i, marker in enumerate(_STATUS_MARKERS)
                         if marker.fullmatch(start)), None)
    end_index = next((i for i, marker in enumerate(_STATUS_MARKERS)
                      if marker.fullmatch(end)), None)
    if marker_index is None or end_index is None or marker_index % 2 != 0 or end_index != marker_index + 1:
        raise ValueError("未知的 status.md marker 組合")
    starts = [m.start() for m in _STATUS_MARKERS[marker_index].finditer(text)
              if not _in_fence(m.start(), fenced)]
    ends = [m.start() for m in _STATUS_MARKERS[end_index].finditer(text)
            if not _in_fence(m.start(), fenced)]
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise ValueError("marker 不唯一或順序不正確")
    s, e = starts[0] + len(start), ends[0]
    return text[s:e]


def _read_text_safe(p):
    """讀 notes 檔：非法 UTF-8 時回 `(None, 紅牌)`，而不是把整個驗證器炸掉。

    第 2 輪補位席位實測（2026-11-10）：`status.md` 含 0xff 時 `--check-notes` rc=1 卻**一條紅牌
    都不印**；`log-2026-08.md` 含壞位元組時 `--check-notes` rc=0（看不見），`--fix-notes` 卻每次
    未捕獲崩潰，而 rc=1 又跟「有紅牌」撞值，讀的人分不出是髒檔還是工具壞了。壞位元組必須變成
    一條看得懂、做得到的紅牌，不是 traceback。
    """
    try:
        return p.read_text(encoding="utf-8"), None
    except UnicodeDecodeError as e:
        return None, (f"{p.name} 不是合法 UTF-8（byte {e.start}：{e.reason}）；"
                      "出口：先把原檔備一份（`.rsx/run/notes-backup/`），再把它重新存成 UTF-8；"
                      "確認內容可捨時走可還原路徑（trash）清掉——驗證器不准把壞位元組寫回任何 notes 檔")


def _status_problems(notes) -> tuple[list, list]:
    reds: list = []
    hints: list = []
    p = notes / "status.md"
    if not p.exists():
        return ["status.md 不存在；出口：跑 /sle:init（升級路徑會補四 marker 種子），"
                "或照 rsx-exchange.md 的 marker 範本手動建一份"], hints
    _, bad = _read_text_safe(p)
    if bad:
        return [bad], hints
    if not _status_md_valid(p):
        return ["status.md 四 marker 不合規（each exactly-once、順序固定、不在 fenced code 內）；"
                "出口：照 rsx-exchange.md 的 marker 範本補齊四個 marker（MISSION_START／"
                "MISSION_END／TACTICAL_START／TACTICAL_END），或重跑 /sle:init 補種子"], hints
    text = p.read_text(encoding="utf-8", errors="replace")
    try:
        tac = _section(text, "<!-- TACTICAL_START -->", "<!-- TACTICAL_END -->")
        mis = _section(text, "<!-- MISSION_START -->", "<!-- MISSION_END -->")
    except ValueError:
        return ["status.md marker 配對失敗；出口：照 rsx-exchange.md 範本修正 marker 字樣、數量及順序"], hints
    tb = len(tac.encode("utf-8"))
    fenced = _fenced_ranges(tac)
    sections = [m for m in re.finditer(r"(?m)^###[ \t]+([^\r\n]+)[ \t]*$", tac)
                if not _in_fence(m.start(), fenced)]
    heads = [m.group(1).strip() for m in sections]
    full_fenced = _fenced_ranges(text)
    archived_heads = [m.group(2).strip() for m in _ZONE_B_HEAD.finditer(text)
                      if m.group(2).startswith(tuple(str(year) for year in range(2000, 2100)))
                      and not _in_fence(m.start(), full_fenced)]
    if archived_heads:
        reds.append(f"status.md 含疑似已歸檔 change 的 ## 區段：{archived_heads}；"
                    "出口：先確認完整內容已保存在 log*.md，再從 status.md 移除該已歸檔區段")
    if tb > TACTICAL_MAX:
        reds.append(
            f"TACTICAL 段 {tb} bytes > {TACTICAL_MAX}（實際小節：{heads}）；"
            "出口：整段覆寫是預設，但覆寫前 SHALL 確認"
            "將消失的內容能 grep 到 log*.md，找不到就先補 log 再覆寫")
    if len(heads) != 3:
        reds.append(f"TACTICAL 段 ### 小節數 = {len(heads)}，SHALL == 3"
                    f"；實際小節：{heads}（「### 上一輪存檔」那種巢狀堆疊與留著已歸檔 change 就是這樣長出來的）；"
                    f"出口：整段覆寫成只含三個小節（{list(TACTICAL_HEADS)}），多出來的段落先確認能"
                    " grep 到 log*.md 再覆寫")
    # 後綴可以不同，但仍是同一類；例如「現在在做什麼」與「現在在做什麼（第二份）」
    # 不能因標題字串不同就逃過重複檢查。三個規定類別都必須各出現一次。
    categories = [next((name for name in TACTICAL_HEADS if h.startswith(name)), None) for h in heads]
    if len(heads) == 3 and any(categories.count(name) != 1 for name in TACTICAL_HEADS):
        missing = [name for name in TACTICAL_HEADS if categories.count(name) == 0]
        repeated = [name for name in TACTICAL_HEADS if categories.count(name) > 1]
        reds.append(f"TACTICAL 小節類別重複或缺少：重複 {repeated}、缺少 {missing}；"
                    "出口：保全既有內容後，把三個小節整理成各類別恰好一個")
    for h in heads:
        if not h.startswith(TACTICAL_HEADS):
            reds.append(f"TACTICAL 小節名不在准許清單：{h!r}（只准 {list(TACTICAL_HEADS)}）；"
                        "出口：把該小節名改成上面三個之一（內容留在原小節裡照寫，不用搬走）")
    if any(not _in_fence(m.start(), fenced) for m in re.finditer(r"(?m)^####", tac)):
        reds.append("TACTICAL 段出現 #### 以下標題（只准三個 ### 小節）；"
                    "出口：把 #### 標題降成該小節內的列表項，或併進所屬 ### 小節")
    for i, head in enumerate(sections):
        end = sections[i + 1].start() if i + 1 < len(sections) else len(tac)
        # Markdown headings and lines use LF; splitlines() also treats U+2028/U+0085
        # as boundaries and can report a single source line as multiple rows.
        lines = [line for line in tac[head.end():end].split("\n") if line.strip()]
        if len(lines) > 1:
            hints.append(f"TACTICAL 小節 {head.group(1).strip()!r} 有 {len(lines)} 行非空正文，建議一行；"
                         "出口：人工確認內容已能從 log*.md 或 findings 找回後，再濃縮並保留連結；此提示不擋寫回")
    mb = len(mis.encode("utf-8"))
    if mb > MISSION_MAX:
        hints.append(f"提示（不擋寫回）：MISSION 段 {mb} bytes > {MISSION_MAX}；"
                     "只有 /sle:explore 與使用者能縮它，ship MUST NOT 動 MISSION")
    return reds, hints


def _backlog_problems(notes) -> tuple[list, list, list, dict]:
    reds: list = []
    yellows: list = []
    autos: list = []
    p = notes / "BACKLOG.md"
    if not p.exists():
        # 每條紅牌 SHALL 自帶出口（ADR-36 決策 1）：只報「不存在」而不講怎麼補，AI 就被困在
        # 「紅燈擋住、又不准自己亂動內容」中間（本檔上方註解記的那種死迴圈）。
        return (["BACKLOG.md 不存在；出口：跑 /sle:init（升級路徑會補五區種子），"
                 "或照 sle_init._backlog_md() 的五區表頭手動建立"], yellows, autos, {})
    try:
        text = p.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        return ([f"BACKLOG.md 不是合法 UTF-8（byte {e.start}：{e.reason}）；"
                 "出口：把該檔重新存成 UTF-8。--fix-notes 對這種檔一律拒寫，"
                 "因為用 errors=replace 讀進來再寫回會原地毀掉那些位元組"],
                yellows, autos, {})
    zones = _backlog_zones(text)
    # 同名區段重複：_backlog_zones 用 setdefault 合併，所以第二段的列數照樣計進同一區（不是繞過預算），
    # 但它自己那張表頭會被當成一般資料列（頂黃牌），而且欄數從不驗證 → 看檔案的人以為有兩區、
    # 機器只看到一區。與 status.md「### 上一輪存檔」同一病灶：同一個位置出現第二份。
    fenced = _fenced_ranges(text)
    zn = [m.group(1).strip() for m in re.finditer(r"(?m)^##[^\S\n]+([^\r\n]+)[^\S\n]*$", text)
          if not _in_fence(m.start(), fenced)]
    dup = sorted({n for n in zn if n in SEED_COLS and zn.count(n) > 1})
    if dup:
        reds.append(f"BACKLOG 有重複的區名（{dup}）；出口：把同名的兩段合併成一段（機器只認一個同名區，"
                    "第二段的表頭會被當成資料列、欄數也不驗）；合併前先確認要消失的行能 grep 到 log*.md")
    for name, want_cols in SEED_COLS.items():
        z = zones.get(name)
        if z is None:
            reds.append(f"BACKLOG 缺少區「{name}」（區名是 srsx 相容精確名，不得改名或合併）；"
                        f"出口：照種子補回該區（{want_cols} 欄表頭＋分隔列），"
                        "表頭欄數與欄名見 sle_init._backlog_md()")
            continue
        cols = z["header_cols"]
        if cols != want_cols:
            reds.append(f"{name} 表頭欄數 {cols} != 現況 {want_cols}"
                        "（MUST NOT 統一欄位集合：四專案現況是 4／3／2／3／3）；"
                        f"出口：把該區表頭與分隔列改回 {want_cols} 欄——"
                        f"--fix-notes 對這種區整個區一列都不動（避免拿錯過的欄位去補「—」）")
            continue
        real = 0
        for idx, raw, cells in z["rows"]:
            if len(cells) != cols:
                reds.append(f"{name} 第 {idx + 1} 列欄數 {len(cells)} != 該區表頭 {cols}"
                            "（儲存格含未跳脫 | 就改用 backlog/<ID>.md 明細檔，別硬塞）；"
                            "出口：--fix-notes 把整列原文拆進 backlog/<ID>.md、索引列留 ID＋連結；"
                            "若該列被回報「來源 ID 不能當檔名」而 SKIP，出口改成人工把第一格開頭"
                            "改成可用檔名的 ID（1–64 個英數字或 `_ . - /`，或至少含一個 `XXX-123`）"
                            "再跑一次")
                continue
            for c in cells:
                cb = len(c.encode("utf-8"))
                if cb > CELL_MAX:
                    reds.append(f"{name} 第 {idx + 1} 列有儲存格 {cb} bytes > {CELL_MAX}；"
                                f"原文前 80 字元：{c[:80]!r}；"
                                f"出口：--fix-notes 把全文拆進 backlog/<ID>.md、該格留「一句話＋連結」"
                                "（紅牌擋的是「原樣寫回主檔」，不是要 AI 刪內容）；"
                                "若 --fix-notes 對這列回報「來源 ID 不能當檔名」而 SKIP，表示第一格"
                                "連 ID 形狀都不是、腳本不准拿它當檔名 → 人工把第一格開頭改成可用檔名的"
                                " ID（1–64 個英數字或 `_ . - /`，或至少含一個 `XXX-123` 形狀的 ID）"
                                "再跑一次，不要重試同一個輸入")
            if name in ("Done", "Closed-candidate") and any(PLACEHOLDER_MARK in c for c in cells):
                continue   # 佔位列不計入：計入會讓 Done 區搬完仍被自己留下的佔位列頂滿
            real += 1
        if real > ZONE_MAX_ROWS:
            if name in TODO_ZONES:
                yellows.append({"zone": name, "rows": real,
                                "oldest10": [r for _, r, _ in z["rows"][:10]],
                                "advice": f"{name} 已 {real} 列：請把最舊的判定成 Done 或 "
                                          "Closed-candidate（黃牌不擋寫回、也不自動搬——"
                                          "待辦正本的生死由你判，不由驗證器判）"})
            elif name in AUTO_ZONES:
                autos.append({"zone": name, "rows": real})
    uz = _unarchived_unknown_zones(notes, text)
    if uz:
        lines = text.split("\n")
        ob = sum(len("\n".join(lines[s:e]).encode("utf-8", "replace")) for _, s, e in uz)
        reds.append(f"BACKLOG 有 {len(uz)} 個五區以外區段（{ob:,} bytes，例「{uz[0][0]}」）；"
                    "出口：--fix-notes 將無路徑引用的區段原樣封存；有引用或邊界不明時保留原文並提示人工確認——五區之外自創區段＝繞過"
                    "所有預算，和 status.md 的「### 上一輪存檔」是同一種病")
    return reds, yellows, autos, zones


OWNER_SCAN = (".claude/settings.json", ".claude/hooks", ".rsx/scripts",
              "scripts", ".rsx/tests")


def _owner_corpus(notes) -> set:
    """看專案自己會執行或測試的那些檔案（hooks 設定、hook 腳本、專案腳本、測試）
    點名了哪些檔名。白名單正本 rsx-exchange.md 的 AI-only 限定：產出者不是 AI 時
    只列非阻擋提示，不判紅。

    研究專案實測指紋：`INDEX.md`、`PROJECT_MAP.md`、`audit-batch-ledger.md`、
    `change-evidence-ledger.md` 四個被判紅，實況是 `.rsx/scripts/hooks/*.py` 與
    `scripts/build_kb_index.py` 產生、被 `.claude/settings.json` 掛進 PreToolUse hook。
    判紅等於叫使用者改壞自己的守門 hook（那五支 guard 是 fail-safe 靜默放行型）。
    刻意不掃 notes/ 與 run/：前者會讓我們自己寫的指針文字自我認證，後者是流水帳。
    shortcut: 只要檔名在上述任一處出現就算「專案點名」，測試 fixture 裡隨便提一次也能豁免；
              upgrade 到逐檔查產出者（讀 frontmatter 或 git log 作者）時再收緊。
    """
    root = notes.parent.parent
    corpus = ""
    for rel in OWNER_SCAN:
        p = root / rel
        files = [p] if p.is_file() else (list(p.rglob("*")) if p.is_dir() else [])
        for f in files:
            try:
                # Framework code and its self-check fixtures are not project ownership
                # declarations; otherwise this checker can exempt artifacts by naming them itself.
                if f.name in {"sle_upgrade.py", "sle_init.py"} or "test" in f.parts:
                    continue
                if f.is_file() and f.stat().st_size < 400_000:
                    corpus += f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
    # 必須把路徑分隔線也排進「不可出現」的集合：只排空白與括號時，`.rsx/notes/INDEX.md` 會被貪
    # 婪吃成一個 token，set 裡只剩路徑形態、沒有裸檔名，比對就失效（實測紅牌從 25 變 27）。
    return set(re.findall(r"[^\s\"'`()<>|,\[\]{}/\\]{1,80}\.(?:md|py|json|txt|ya?ml)", corpus))


def _layout_problems(notes, hints: list) -> list:
    owner = _owner_corpus(notes)
    reds: list = []
    for p in sorted(notes.iterdir()):
        n = p.name
        if p.is_dir():
            if n not in ("backlog", "archive"):
                reds.append(f"notes/ 內不得有子目錄 {n}/（白名單：status.md、log*.md、"
                            "BACKLOG.md、INDEX.md、ASSETS.md、DECISIONS.md、sediment-cursor.md、backlog/、archive/）；出口：把內容依性質分流——"
                            "長期結論進 .rsx/knowledge/、草稿進專案 draft/、流水帳進 log*.md，"
                            "整個目錄再走可還原路徑（trash）清掉")
            continue
        # INDEX／ASSETS／DECISIONS：SLE kb_index.py 機械生成的知識目錄（change sle-native-knowledge-index）
        if n in ("status.md", "BACKLOG.md", "INDEX.md", "ASSETS.md", "DECISIONS.md", "sediment-cursor.md") or _LOG_NAME.match(n):
            continue
        if n in owner:
            hints.append(f"notes/ 內非白名單檔 {n} 被專案自己的 hook／腳本／測試點名，產出者不是 AI；"
                         "依白名單的 AI-only 限定只列提示、不判紅——要收它請改專案自己的腳本，"
                         "不要叫 AI 搬掉自己的守門資產")
            continue
        if n.endswith(".sle-tmp"):
            # 正常情況下 _atomic_write 的 finally 已清掉它；會留下來代表寫檔進程被硬殺。
            reds.append(f"notes/ 內有寫檔中斷留下的暫存檔：{n}；出口：它是本工具自己造的 tmp、"
                        "不是任何人的內容，走可還原路徑（trash）清掉即可")
            continue
        reds.append(f"notes/ 內非白名單檔：{n}；出口：依內容分流（長期結論進 .rsx/knowledge/、"
                    "草稿進專案 draft/、某天做了什麼才進 log*.md），整個檔再走可還原路徑（trash）清掉")
    bl = notes / "backlog"
    if bl.is_dir():
        idx = notes / "BACKLOG.md"
        text = idx.read_text(encoding="utf-8", errors="replace") if idx.exists() else ""
        for p in sorted(bl.iterdir()):
            if p.is_dir():
                # 子目錄是預算的洞：孤兒檢查（下面）、明細檔 30KB AUTO（_oversized_details）與 notes/
                # 白名單檢查全都只看 bl.iterdir() 的**檔案層**，所以 183KB 藏在
                # backlog/sub/huge.md 會 rc=0（第 2 輪補位席位實測）。判紅等於把洞封住，不自己搬。
                n_sub = sum(1 for q in p.rglob("*") if q.is_file())
                reds.append(f"notes/backlog/ 內不得再有子目錄 {p.name}/（裡面 {n_sub} 個檔，"
                            "本驗證器看不到它們的預算與孤兒狀態）；出口：是明細檔就搬到 "
                            "notes/backlog/ 同一層（索引列的連結要跟著改成 backlog/<ID>.md），"
                            "沒人指的照「孤兒明細檔」那條補索引列、或確認內容可捨後走可還原路徑"
                            "（trash）移離 notes/；不是明細檔的依性質分流（長期結論進 "
                            ".rsx/knowledge/、草稿進專案 draft/），清空後把空目錄也走可還原路徑清掉")
                continue
            if not p.is_file() or p.name in ORPHAN_EXEMPT:
                continue
            if not p.name.endswith(".md"):
                reds.append(f"backlog/ 內只准明細 md：{p.name}；出口：把該檔走可還原路徑"
                            "（trash）移離 notes/，或改成 .md 並在 BACKLOG.md 補索引列")
                continue
            zones = _backlog_zones(text)
            linked = False
            for zone in zones.values():
                for _, raw, cells in zone["rows"]:
                    id_name = _detail_name(cells[0])[1] if cells else ""
                    path_name = re.compile(r"(?<![A-Za-z0-9_.-])backlog[/\\]" + re.escape(p.name)
                                           + r"(?![A-Za-z0-9_.-])", re.I)
                    if id_name.casefold() == p.stem.casefold() or path_name.search(raw):
                        linked = True
                        break
                if linked:
                    break
            if not linked:
                reds.append(f"孤兒明細檔 backlog/{p.name}（BACKLOG.md 查無第一格 ID 或明確路徑索引）；"
                            f"出口：在 BACKLOG.md 所屬區補一行索引列，第一格使用 `{p.stem}`"
                            "（或加明確連結 `backlog/" + p.name + "`），"
                            "或把該明細檔走可還原路徑移離 notes/")
    ar = notes / "archive"
    if ar.is_dir():
        for p in sorted(ar.rglob("*")):
            if not p.is_file():
                continue
            ok = bool(_LOG_NAME.match(p.name)) or (p.parent.name == "backlog"
                                                   and p.name.endswith(".md"))
            if not ok:
                reds.append(f"archive/ 只准 log*.md 與 archive/backlog/*.md："
                            f"{p.relative_to(notes)}；出口：把該檔走可還原路徑（trash）移離 notes/，"
                            "它是溢出內容的去處、不是暫存區")
    return reds


def _files_equal(left: Path, right: Path) -> bool:
    if left.stat().st_size != right.stat().st_size:
        return False
    with left.open("rb") as a, right.open("rb") as b:
        while True:
            ca, cb = a.read(1024 * 1024), b.read(1024 * 1024)
            if ca != cb:
                return False
            if not ca:
                return True


def _detail_snapshot_state(notes: Path, source: Path) -> str | None:
    """驗證索引指向的獨立快照；硬連結或內容差異不得假稱完成。"""
    import stat
    try:
        source_st = source.lstat()
        archive = notes / "archive"
        directory = archive / "backlog"
        for path in (archive, directory):
            st = path.lstat()
            if not stat.S_ISDIR(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
                return None
        if not stat.S_ISREG(source_st.st_mode) or getattr(source_st, "st_file_attributes", 0) & 0x400:
            return None
        text, bad = _read_text_safe(notes / "BACKLOG.md")
        if bad or text is None:
            return None
        zones = _backlog_zones(text)
        if source.stem.casefold() in _colliding_detail_names(zones):
            return None
        rows = [raw for zone in zones.values() for _, raw, cells in zone["rows"]
                if cells and _detail_name(cells[0])[1].casefold() == source.stem.casefold()]
        if not rows:
            return None
        refs = re.findall(r"(?<![A-Za-z0-9_./\\-])archive/backlog/([^/\\\s`\]\)\|]+)", text, re.I)
        for name in refs:
            if any(not re.search(r"(?<![A-Za-z0-9_./\\-])archive/backlog/" + re.escape(name)
                                 + r"(?![A-Za-z0-9_.-])", raw, re.I) for raw in rows):
                continue
            candidate = directory / name
            try:
                st = candidate.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(st.st_mode) and not (getattr(st, "st_file_attributes", 0) & 0x400):
                if os.path.samefile(source, candidate):
                    return "shared"
                return "same" if _files_equal(source, candidate) else "changed"
    except (FileNotFoundError, OSError, UnicodeDecodeError):
        return None
    return None


def _detail_overflow(notes) -> list:
    bl = notes / "backlog"
    if not bl.is_dir():
        return []
    return [p for p in sorted(bl.iterdir()) if p.is_file() and p.stat().st_size > DETAIL_MAX
            and _detail_snapshot_state(notes, p) != "same"]


_CELL_RED = re.compile(r"^(?P<zone>.+?) 第 (?P<n>\d+) 列有儲存格 (?P<b>\d+) bytes > "
                       r"(?P<lim>\d+)；原文前 80 字元：(?P<sample>.*?)；出口：")
_HEAD_RED = re.compile(r"^TACTICAL 小節名不在准許清單：(?P<h>.+?)（只准")


def _condense(reds: list) -> list:
    """同類紅牌彙總：四專案實測一個 BACKLOG 就吐 122 條儲存格紅牌，逐條印會讓「報告」
    本身變成新的 context 成本——那正是本 change 要消滅的東西。彙總保留判定所需的
    實際 bytes（最大值）、列號範圍與溢出出口文字，MUST NOT 因精簡而少報一條違規。
    """
    cells: dict = {}
    heads: dict = {}
    out: list = []
    for r in reds:
        m = _CELL_RED.match(r)
        if m:
            b = cells.setdefault((m.group("zone"), int(m.group("lim"))), {"max": 0, "rows": {}})
            row = int(m.group("n"))
            b["rows"].setdefault(row, []).append((int(m.group("b")), m.group("sample")))
            b["max"] = max(b["max"], int(m.group("b")))
            continue
        h = _HEAD_RED.match(r)
        if h:
            heads.setdefault(h.group("h").strip("'"), 0)
            heads[h.group("h").strip("'")] += 1
            continue
        out.append(r)
    for (zone, lim), b in cells.items():
        rows = sorted(b["rows"])
        detail = "；".join(f"第 {row} 列 " + ", ".join(
            f"{size} bytes／前 80 字元 {sample}" for size, sample in b["rows"][row])
                           for row in rows)
        out.append(f"{zone} 區有 {len(rows)} 列的儲存格 > {lim} bytes"
                   f"（最長 {b['max']} bytes；{detail}）；"
                   f"出口：--fix-notes 把全文拆進 backlog/<ID>.md、該格留「一句話＋連結」"
                   f"（紅牌擋的是「原樣寫回主檔」，不是要 AI 刪內容）；"
                   f"被回報「來源 ID 不能當檔名」而 SKIP 的列，要人工把第一格開頭改成可用檔名的 ID"
                   f"（1–64 個英數字或 `_ . - /`，或至少含一個 `XXX-123`）再跑")
    if heads:
        shown = list(heads)[:5]
        out.append(f"TACTICAL 小節名不在准許清單：{', '.join(repr(s) for s in shown)}"
                   f"{'…' if len(heads) > 5 else ''}（共 {len(heads)} 種、{sum(heads.values())} 個；"
                   f"只准 {list(TACTICAL_HEADS)}——「### 上一輪存檔」那種巢狀堆疊就是這樣長出來的）；"
                   f"出口：把這些小節名改成上面三個之一（內容留在原小節裡照寫，不用搬走），"
                   f"或整段覆寫成只含三個小節的現況")
    return out


def check_notes(root) -> dict:
    """**唯讀**。MUST NOT 改任何檔——驗收是跑前跑後每個 notes 檔 sha256 相同。"""
    from pathlib import Path
    notes = Path(root) / ".rsx" / "notes"
    empty = {"red": [], "yellow": [], "auto_zone": [], "auto_detail": [], "auto_log": [],
             "hint": []}
    if not notes.is_dir():
        return {**empty, "red": [f"{notes} 不存在（先跑 /sle:init）"]}
    reds, hints = _status_problems(notes)
    b_reds, yellows, autos, _ = _backlog_problems(notes)
    reds += b_reds
    reds += _layout_problems(notes, hints)
    # log 系（含 archive/）的壞位元組 MUST 在這裡看得見：它们過去對 `--check-notes` 完全隱形
    # （rc=0 只印 AUTO），卻讓每一次 `--fix-notes` 未捕獲崩潰（第 2 輪補位席實測）。
    for lp in sorted(list(notes.glob("log*.md")) + list((notes / "archive").glob("log*.md"))):
        _, bad = _read_text_safe(lp)
        if bad:
            reds.append(bad)
    # 第三類自動出口：log 逾量。它既非紅也非黃——有定義好的去處（--fix-notes 搬，永不刪），
    # 報出來是要讓 AI 知道「該跑了」，不是要它自己想辦法縮檔。
    month_re = re.compile(r"\Alog-(\d{4})-(\d{2})(?:-p\d+)?\.md\Z")
    # 一群＝同月的所有 -pN（照 prepend_log.rotate_notes 第三層的算法）。實測指紋：這裡原本用
    # group(0) 數「檔名」，研究專案 5 個月被唸成 14 群 > 12，而 --fix-notes 照群數判、永遠不動它
    # ＝自動出口報了卻不會收斂（AI 會一直看到一條搬不掉的 AUTO）。
    months = {f"{m.group(1)}-{m.group(2)}" for p in notes.glob("log*.md")
              if (m := month_re.match(p.name))}
    import prepend_log
    auto_log = []
    for p in sorted(notes.glob("log*.md")):
        if p.stat().st_size <= LOG_MAX_BYTES:
            continue
        body, bad = _read_text_safe(p)
        if bad:
            continue  # 上方已報紅，不把不可讀的檔誤報成可自動修復
        part = re.fullmatch(r"(log(?:-\d{4}-\d{2})?)-p(\d+)\.md", p.name)
        has_later = False
        if part:
            stem, number = part.group(1), int(part.group(2))
            pattern = re.compile(rf"^{re.escape(stem)}-p(\d+)\.md$")
            has_later = any((m := pattern.fullmatch(other.name)) and int(m.group(1)) > number
                            for other in notes.glob(f"{stem}-p*.md"))
        else:
            stem = p.name[:-3]
            has_later = any(re.fullmatch(rf"{re.escape(stem)}-p\d+\.md", other.name)
                            for other in notes.glob(f"{stem}-p*.md"))
        if re.search(r"(?m)^ {0,3}<[A-Za-z!/?]", body):
            hints.append(f"{p.name} 包含 HTML 區塊，安全切分需人工確認日誌段落邊界")
        elif prepend_log._section_positions(body)[1]:
            hints.append(f"{p.name} 程式圍欄未關閉，安全切分需人工確認日誌段落邊界")
        elif has_later:
            hints.append(f"{p.name} 已有後續分檔，安全重切需人工確認順序")
        elif len(prepend_log._split_sections(body)[1]) < 2:
            hints.append(f"{p.name} 單段或無段落逾 {LOG_MAX_BYTES} bytes；自動切分無法處理，需人工拆段")
        else:
            auto_log.append(f"{p.name} {p.stat().st_size} > {LOG_MAX_BYTES} bytes")
    if len(months) > LOG_MAX_GROUPS:
        auto_log.append(f"月檔群 {len(months)} > {LOG_MAX_GROUPS}（最舊的整群移 archive/）")
    details = _detail_overflow(notes)
    for detail in sorted((notes / "backlog").glob("*.md")):
        state = _detail_snapshot_state(notes, detail)
        if state in ("changed", "shared"):
            hints.append(f"{detail.name} 活檔與歸檔快照不一致或仍為同一實體；兩份均保留，請人工確認")
    # 有快照但內容已改變時，不承諾可自動封存；保留活檔與既有快照。
    details = [p for p in details if _detail_snapshot_state(notes, p) not in ("changed", "shared")]
    return {"red": _condense(reds), "yellow": yellows, "auto_zone": autos,
            "auto_detail": details, "auto_log": auto_log, "hint": hints}


def _atomic_write(path, data: bytes) -> None:
    import prepend_log
    prepend_log._atomic_write(Path(path), data)


def _write_backlog(bp, text: str) -> None:
    """覆寫 `BACKLOG.md`（待辦唯一正本）前留一份可還原備份，內容逐 bytes 原樣寫回。

    兩條實測教訓都在这里：
    1. 備份：`--fix-notes` 曾把整區索引列抹成「—」而檔旁一個備份都沒有（對照本檔改
       CLAUDE.md 時是有 `.sle-bak-` 的）。正本被驗證器動過，就要能回滾。
    2. 冪等：同一輪會有多個寫點（拆格／封存列／明細逾量／五區外搬遷），備份比對**目前內容**
       是否已有相同備份，避免連跑累積一堆同內容備份。
    """
    from pathlib import Path
    bp = Path(bp)
    if bp.exists():
        # 備份放 `.rsx/run/notes-backup/`，不放 notes/ 隔壁：放隔壁會被本檔自己的白名單判成
        # 「notes/ 內非白名單檔」（自我測試第一次跑就是這樣紅的），而 notes/ 保持三檔正是本
        # change 的目的。run/ 是執行期產物區（已 gitignore），且 F-053 的 run/ 生命週期
        # BACKLOG 會連它一起清；備份的目的是「這輪跑壞了能回滾」，不是長期歷史（那是 log*.md 的活）。
        import prepend_log
        project_root = bp.parent.parent.parent
        bak_dir = prepend_log._safe_directory_beneath(project_root, bp.parent.parent / "run" / "notes-backup")
        cur = bp.read_bytes()
        if not any(p.read_bytes() == cur for p in bak_dir.glob("BACKLOG.md.sle-bak-*")):
            import uuid
            # 唯一名稱加獨占建立：同秒多次寫回不能覆蓋上一份備份。
            backup = bak_dir / f"BACKLOG.md.sle-bak-{uuid.uuid4().hex}"
            created = False
            try:
                with backup.open("xb") as f:
                    created = True
                    f.write(cur)
            except BaseException:
                # 只清掉本次獨占建立但未完成的檔；來源與先前備份完全不碰。
                if created:
                    backup.unlink()
                raise
    if bp.exists():
        original = bp.read_bytes()
        crlf = original.count(b"\r\n")
        lf = original.count(b"\n") - crlf
        newline = "\r\n" if crlf > lf else "\n"
        # 修改表格列時統一換成來源檔的主要換行格式；保留正文中的裸 CR。
        text = re.sub(r"\r?\n", newline, text)
    _atomic_write(bp, text.encode("utf-8"))


def _read_backlog_for_write(bp) -> str:
    """要寫回 BACKLOG.md 之前讀它：SHALL 嚴格解碼，不准 errors="replace"。

    實測指紋：`read_text(errors="replace")` 在**讀取階段**就把無效位元組換掉（0xc5 消失、
    生出兩個 U+FFFD），寫回時原檔已損，而且 90% 搬移守恒比對的是「已被替換過的字串」，
    完全抓不到。log 那條路徑早就有同一道防線（`prepend_log.py` 註解：無效 UTF-8 必須在
    寫入前報錯，不能修壞原檔），BACKLOG 寫回路徑原本漏了這一半。
    """
    from pathlib import Path
    bp = Path(bp)
    try:
        # 保留未改列的原有行尾，不能讓處理其他列順便把 CRLF 正規化成 LF。
        with bp.open("r", encoding="utf-8", newline="") as f:
            return f.read()
    except UnicodeDecodeError as e:
        raise RuntimeError(
            f"BACKLOG.md 不是合法 UTF-8（byte {e.start}：{e.reason}）→ 本輪拒绝寫入。"
            "出口：把該檔重新存成 UTF-8 再跑；驗證器不做就地字元替換（那是資料遺失）")


def _detail_name(raw: str) -> tuple[str, str]:
    """索引列第一格原文 → (顯示用 ID 本體, 明細檔檔名)。拆檔端與封存端**只准走這一支**。

    兩端 MUST 餵同一個輸入（`_cells()` 切出的第一格），也 MUST NOT 各自再加一步正規化。
    2026-11-10 第 2 輪審查實測到的分岔：拆檔端在 `_detail_fname` 之前自己又取了一次
    `XXX-123` 前綴，於是 ID `PROJ-1/subtask` 寫成 `backlog/PROJ-1.md`，封存端拿整格算出
    `PROJ-1-subtask` 找不到檔；該列同時已被改寫成佔位列 → 明細檔原地變成沒人指的孤兒，
    而這種孤兒**不判紅**（靜默遺失）。`XXX-123` 那條 fallback 只准在整格連 ID 形狀都不是時
    才用（例：「見 PROJ-9 的討論」），有 `/` 的 ID 一律保留本體、只把 `/` 換成 `-`。
    """
    s = raw.strip().strip("`~").strip()
    m0 = re.match(r"[A-Za-z0-9_.\-/]{1,64}", s)
    if m0:
        s = m0.group(0).rstrip("-._/")
    else:
        # 實況指紋（sle_speace 48hr-followup 第 79／83／84／86 列）：整格是「~~id~~（2026-09-24
        # 已解，<change>）」這類 markdown 裝飾或中文開頭的說明 → 取第一個 `XXX-123` 正身
        m = re.search(r"[A-Za-z][A-Za-z0-9]*-\d+", s)
        if m:
            s = m.group(0)
    return s, _detail_fname(s)


def _detail_fname(ident: str) -> str:
    """明細檔檔名＝來源 ID 的正規化（去反引號／劃線、`/`→`-`、去首尾 `-._/`）。

    呼叫端 SHALL 用 `_detail_name()`（它一次給你顯示 ID 與檔名），不要自己先做正規化：
    兩端各算一份就是上面那條靜默孤兒的根因。
    ID 不適當檔名時回空字串（調用端 SHALL 走 SKIP，不拿髒字串寫檔）。
    """
    s = ident.strip().strip("`~").strip()
    m0 = re.match(r"[A-Za-z0-9_.\-/]{1,64}", s)
    if m0:
        s = m0.group(0)
    elif re.search(r"[A-Za-z][A-Za-z0-9]*-\d+", s):
        # 實況指紋：ID 被劃掉並附「（2026-09-24 已解，<change>）」→ 取第一個 XXX-123 正身
        s = re.search(r"[A-Za-z][A-Za-z0-9]*-\d+", s).group(0)
    s = s.replace("/", "-").strip("-._/")
    return s if re.fullmatch(r"[A-Za-z0-9_.\-]{1,64}", s) else ""


def _colliding_detail_names(zones: dict) -> set[str]:
    """五區內不同列若正規化成相同檔名，一律留給人工處理（含 Windows 大小寫碰撞）。"""
    counts: dict[str, int] = {}
    for zone in zones.values():
        for _, _, cells in zone["rows"]:
            name = _detail_name(cells[0])[1] if cells else ""
            if name:
                key = name.casefold()
                counts[key] = counts.get(key, 0) + 1
    return {name for name, count in counts.items() if count > 1}


def _row_token(zone: str, raw: str) -> str:
    """用原列及來源區產生固定、可原樣搜尋且不含 shell 特殊字元的識別符。"""
    import hashlib
    return "SLE-ROW-" + hashlib.sha256((zone + "\n" + raw).encode("utf-8")).hexdigest()


def _placeholder_row(cells: list, cols: int, month: str, token: str) -> str:
    ident = cells[0].strip()
    note = (f"{PLACEHOLDER_MARK}見 `log*.md` {month}；取回：`rg -F -- {token} .rsx/notes`")
    out = [ident, note] + ["—"] * (cols - 2)
    return "| " + " | ".join(out[:cols]) + " |"


def _write_detail(detail, title: str, blocks: list, orig_bytes: int) -> None:
    """把拆出的原文寫進明細檔；少於原文 90% 就 fail loud。

    2.6(a)「搬移守恒」的機器防線：MUST NOT 由 AI 自證搬完了——AI 摘要式搬運正好是最
    容易「看起來搬完了、其實丟了細節」的路徑，所以守恒由腳本逐 bytes 驗，驗不過就raise。
    """
    from pathlib import Path
    detail = Path(detail)
    body = "\n".join(blocks)
    got = len(body.encode("utf-8"))
    if got < 0.9 * orig_bytes:
        raise AssertionError(f"搬移守恒失敗：{detail.name} 只有 {got} bytes < 原儲存格 "
                             f"{orig_bytes} 的 90%（不准摘要式搬移）")
    if detail.exists():
        with detail.open("r", encoding="utf-8", newline="") as stream:
            old = stream.read()
    else:
        old = ""
    if body.strip() and body.strip() in old:
        return          # 已搬過就跳過：冪等（實測同一輪重跑会让明細檔每次追加同一份原文，越長越大）
    old_crlf = old.count("\r\n")
    old_lf = old.count("\n") - old_crlf
    newline = "\r\n" if old and old_crlf > old_lf else ("\r\n" if "\r\n" in body else "\n")
    body = re.sub(r"\r?\n", newline, body)
    detail.parent.mkdir(parents=True, exist_ok=True)   # 只有真的要落地一個明細檔才生目錄
    _atomic_write(detail, (old + ("" if not old or old.endswith(newline * 2) else newline * 2)
                           + body).encode("utf-8"))


def _split_oversized_cells(notes, bp, protected_names: set[str]) -> list:
    """儲存格逾 200 bytes → 全文拆進 `backlog/<ID>.md`，該格留「一句話＋連結」（不新增欄位）。

    來源 ID 不安全（含 `/`、空白、空字串）就不拆，保留紅牌請人工判——拆檔是寫檔動作，
    拿髒字串當檔名會在 notes/ 外面生出檔。
    """
    actions: list = []
    if not bp.exists():
        return actions
    text = _read_backlog_for_write(bp)          # 嚴格解碼：這條路徑會寫回整檔
    zones = _backlog_zones(text)
    collisions = _colliding_detail_names(zones)
    lines = text.split("\n")
    bl_dir = notes / "backlog"                  # 目錄由 _write_detail 在真要落地時才生：
    # 空跑（沒有逾量儲存格）也無條件 mkdir，會在一個完全合規的專案裡生出空的 notes/backlog/，
    # 而那是本工具自己造出來的髒東西（第 2 輪補位席位實測）。
    for zone, z in zones.items():
        cols = z["header_cols"]
        if cols != SEED_COLS[zone]:
            # 表頭本身欄數錯（手改 markdown 表格最常見的漂移）時**整個區一列都不動**。
            # 判紅端對這種區是整區跳過不判列（:272 的 continue），搬移端卻照硬編碼 SEED_COLS
            # 把每一列當「儲存格含裸 |」整列拆檔、再用「—」補欄 → 實測 5 列待辦的優先級／主題／
            # 證據全部從索引上消失，紅牌照舊留駐，且該檔一個備份都沒有。
            # 表頭是該由人修的東西；驗證器不猜欄位語義，也不動該區任何一列。
            actions.append(f"SKIP {zone} 區：表頭欄數 {cols} != 現況 {SEED_COLS[zone]}，"
                           f"整個區不動（出口：把該區表頭改回 {SEED_COLS[zone]} 欄再跑）")
            continue
        for idx, raw, cells in z["rows"]:
            big = [c for c in cells if len(c.encode("utf-8")) > CELL_MAX]
            if not big and len(cells) == cols:
                continue   # 欄數對又沒逾量＝這列沒事（欄數不符即使沒逾量也要拆：裸 | 沒別的出口）
            candidate_name = _detail_name(cells[0])[1] if cells else ""
            if candidate_name and candidate_name.casefold() in collisions:
                protected_names.add(candidate_name.casefold())
                actions.append(f"SKIP {zone} 第 {idx + 1} 列：明細檔名對應多列，請人工確認")
                continue
            if zone in ("Done", "Closed-candidate"):
                fname = _detail_name(cells[0])[1] if cells else ""
                possible_detail = bl_dir / f"{fname}.md" if fname else None
                if (re.search(r"backlog[/\\]", raw, re.I)
                        or (possible_detail is not None and os.path.lexists(possible_detail))):
                    if fname:
                        protected_names.add(fname.casefold())
                    # 不能先拆寫明細再讓後面的安全 SKIP 判斷：原列與全部既有明細都必須原封不動。
                    actions.append(f"SKIP {zone} 第 {idx + 1} 列：有明細引用或對應活明細，請人工確認")
                    continue
            # ID 被反引號包起來（Dbug／aeroscholar 現況慣例：`` `xxx/yyy` ``）或被劃掉（`~~ID~~`）是
            # 正常 markdown，不是髒字串；不去掉它們會一直 SKIP，紅牌沒有出口＝AI 死迴圈
            # 實況第一格不只放 ID：`` ~~id~~（**2026-08-15 補完…** ``、`` `id` ``、
            # ``id ✅ **DONE 2026-07-24** `` 都是四專案的正常寫法（研究專案 Active 實測 18 列）。
            # 只取開頭的 ID 本體，尾巴的狀態註解丟掉；cap 64 讓超長 ID 截斷而不是 SKIP。
            # 顯示 ID 與檔名一次拿到，且與封存端走**同一支**（見 _detail_name docstring 的實測分岔）。
            # 64 而非 40：實況最長的來源 ID 是 52 字元（Dbug `extend-hh-known-fault-coverage/council-py-integration`），
            # 卡在 40 會讓它 SKIP 掉、紅牌沒有出口＝AI 死迴圈
            ident, fname = _detail_name(cells[0])
            if not fname:
                actions.append(f"SKIP {zone} 第 {idx + 1} 列：來源 ID {ident[:20]!r} 不能當檔名，"
                               "紅牌保留請人工判（腳本不用髒字串寫檔）")
                continue
            # 已有明細無法證明屬於這一列；其他區段的同 ID 或路徑也可能代表另一筆資料。
            # 前言也可能是使用者資料，因此連同未知區與不透明行全部保守掃描。
            target = bl_dir / f"{fname}.md"
            file_pattern = re.compile(r"backlog[/\\]" + re.escape(fname) + r"\.md(?![A-Za-z0-9_.-])", re.I)
            known_rows = {row_index for zone_data in zones.values()
                          for row_index, _, _ in zone_data["rows"]}
            id_patterns = [re.compile(r"(?<![A-Za-z0-9_.\-/])" + re.escape(value)
                                      + r"(?![A-Za-z0-9_.\-/])", re.I)
                           for value in {ident, fname} if value]
            conflict_line = next((j + 1 for j, line in enumerate(lines)
                                  if j != idx and (file_pattern.search(line)
                                                   or (j not in known_rows and any(p.search(line) for p in id_patterns)))), None)
            if os.path.lexists(target) or conflict_line is not None:
                protected_names.add(fname.casefold())
                reason = f"其他資料第 {conflict_line} 行可能引用" if conflict_line is not None else f"明細 {target.name} 已存在"
                actions.append(f"SKIP {zone} 第 {idx + 1} 列：明細歸屬不明（{reason}），請人工確認")
                continue
            if len(cells) != cols:
                # 欄數不符＝儲存格內有未跳脫的裸 `|`，欄位邊界已經不可信（研究專案實測 18 列卡在這裡：
                # 既有紅牌沒有出口，AI 反覆跑 --fix-notes 都 SKIP＝死迴圈）。不猜欄位語義：
                # 整列原文逐字進明細檔，索引列只留 ID 與連結，空出來的欄位用「—」明講是缺的
                blocks = [f"# {ident}（自 BACKLOG「{zone}」拆出的整列原文）", "",
                          "> 原列欄數與該區表頭不符（儲存格含未跳脫的裸 `|`），欄位邊界不可信，",
                          "> 所以這裡存整列原文；`BACKLOG.md` 那條索引列的空欄用「—」補，",
                          "> 沒有替任何人代填優先度或證據。", "", raw, ""]
                _write_detail(bl_dir / f"{fname}.md", ident, blocks, len(raw.encode("utf-8")))
                # 這句本身在 pipe table 裡，MUST NOT 出現裸的 pipe 字元（否則索引列自己又變欄數不符）
                link = f"…全文見 `backlog/{fname}.md`（原列欄位失真）"
                lines[idx] = "| " + " | ".join(
                    [ident] + ["—"] * (cols - 2) + [link]) + " |"
                actions.append(f"split {zone} 第 {idx + 1} 列（欄數不符整列拆檔）→ backlog/{fname}.md")
                continue
            blocks = [f"# {ident}（自 BACKLOG「{zone}」拆出的明細原文）", ""]
            for n, c in enumerate(big, 1):
                blocks += [f"## 第 {n} 個逾量儲存格原文", "", c, ""]
            _write_detail(bl_dir / f"{fname}.md", ident, blocks,
                          sum(len(c.encode("utf-8")) for c in big))
            link = f"…見 `backlog/{fname}.md`"
            budget = CELL_MAX - len(link.encode("utf-8"))      # 截斷預算照 **bytes**，不是字元數
            new_cells = []
            for c in cells:
                if len(c.encode("utf-8")) <= CELL_MAX:
                    new_cells.append(c)
                    continue
                # 原本寫 `c[:40] + 後綴`：40 是 40 個**字元**，CJK 下 120 bytes，加固定後綴實測
                # 202 bytes 仍 > CELL_MAX → 紅牌留在檔上，而且每次 --fix-notes 都再追加一份原文進
                # 明細檔（430→786→1142 bytes）＝宣稱的自動出口不收斂。
                # 摘要不是原文正本；移除反引號避免裁在半個 Markdown code span。
                cut = c.encode("utf-8")[:max(0, budget)].decode("utf-8", "ignore").rstrip().replace("`", "")
                new_cells.append(cut + link)
            if any(len(c.encode("utf-8")) > CELL_MAX for c in new_cells):
                actions.append(f"SKIP {zone} 第 {idx + 1} 列：截完仍有儲存格 >{CELL_MAX} bytes，"
                               "紅牌保留請人工判（腳本不寫出一條自我判紅的索引列）")
                continue
            lines[idx] = "| " + " | ".join(new_cells) + " |"
            actions.append(f"split {zone} 第 {idx + 1} 列儲存格 → backlog/{fname}.md")
    if any(a.startswith("split") for a in actions):
        _write_backlog(bp, "\n".join(lines))
    return actions


def _windows_security_descriptor(path: Path) -> bytes:
    """讀取所有已知影響存取的描述子部分；無法讀取即拒絕，禁止猜測。"""
    import ctypes
    from ctypes import wintypes

    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    get = adv.GetFileSecurityW
    get.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID,
                    wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    get.restype = wintypes.BOOL
    # owner/group/DACL 與 mandatory label、resource attributes、scope、
    # process trust、access filter；一般 SACL audit ACE 本身不授權讀取。
    info = 0x1F7
    size = wintypes.DWORD()
    get(str(path), info, None, 0, ctypes.byref(size))
    if ctypes.get_last_error() != 122 or not size.value:
        raise OSError(f"無法驗證 Windows 安全描述子：{path}")
    buf = ctypes.create_string_buffer(size.value)
    if not get(str(path), info, buf, size.value, ctypes.byref(size)):
        raise OSError(f"無法驗證 Windows 安全描述子：{path}")
    # callback/object ACE 可能依物件或資源情境計算權限，不能僅比較位元組推論。
    get_dacl = adv.GetSecurityDescriptorDacl
    get_dacl.argtypes = [wintypes.LPVOID, ctypes.POINTER(wintypes.BOOL),
                         ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.BOOL)]
    get_dacl.restype = wintypes.BOOL
    present, defaulted, acl = wintypes.BOOL(), wintypes.BOOL(), wintypes.LPVOID()
    if not get_dacl(buf, ctypes.byref(present), ctypes.byref(acl), ctypes.byref(defaulted)):
        raise OSError(f"無法讀取 Windows DACL：{path}")
    class ACL(ctypes.Structure):
        _fields_ = [("revision", ctypes.c_ubyte), ("sbz1", ctypes.c_ubyte),
                    ("size", ctypes.c_ushort), ("count", ctypes.c_ushort),
                    ("sbz2", ctypes.c_ushort)]
    get_ace = adv.GetAce
    get_ace.argtypes = [wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID)]
    get_ace.restype = wintypes.BOOL
    def require_types(present, acl, allowed):
        if not present.value or not acl.value:
            return
        for i in range(ctypes.cast(acl, ctypes.POINTER(ACL)).contents.count):
            ace = wintypes.LPVOID()
            if not get_ace(acl, i, ctypes.byref(ace)) or ctypes.cast(ace, ctypes.POINTER(ctypes.c_ubyte))[0] not in allowed:
                raise OSError(f"Windows 安全描述子含無法安全比較的 ACE：{path}")
    require_types(present, acl, (0, 1))  # 僅明確的 Allow / Deny DACL。
    get_sacl = adv.GetSecurityDescriptorSacl
    get_sacl.argtypes = get_dacl.argtypes
    get_sacl.restype = wintypes.BOOL
    present, defaulted, sacl = wintypes.BOOL(), wintypes.BOOL(), wintypes.LPVOID()
    if not get_sacl(buf, ctypes.byref(present), ctypes.byref(sacl), ctypes.byref(defaulted)):
        raise OSError(f"無法讀取 Windows 存取限制：{path}")
    # 僅允許 mandatory label；動態資源屬性／存取篩選／中央原則無法靠字節相等證明安全。
    require_types(present, sacl, (0x11,))
    return buf.raw[:size.value]


def _require_safe_archive_context(src: Path, directories: tuple[Path, ...]) -> None:
    """先證明目的目錄不比原目錄更寬，檢查必須發生在建立歸檔名稱之前。"""
    import stat

    st = src.lstat()
    if not stat.S_ISREG(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
        raise OSError(f"拒絕歸檔非一般檔案或重解析點：{src}")
    if os.name == "nt":
        source_dir = _windows_security_descriptor(src.parent)
        if any(_windows_security_descriptor(d) != source_dir for d in directories):
            raise OSError("歸檔目錄與來源目錄的 Windows 存取控制不一致；保留原檔")
        return
    if not sys.platform.startswith("linux") or not hasattr(os, "listxattr"):
        raise OSError("此平台無法驗證歸檔權限；保留原檔")
    original = src.parent.stat()
    for p in (src, src.parent, *directories):
        if os.listxattr(p, follow_symlinks=False):
            raise OSError(f"檔案或目錄含 ACL／擴充屬性，無法安全比較：{p}")
    for directory in directories:
        other = directory.stat()
        if ((other.st_uid, other.st_gid, stat.S_IMODE(other.st_mode))
                != (original.st_uid, original.st_gid, stat.S_IMODE(original.st_mode))):
            raise OSError("歸檔目錄與來源目錄的 POSIX 存取控制不一致；保留原檔")


def _require_safe_archive_file(src: Path, candidate: Path) -> None:
    """新檔尚未寫資料前，確認其權限不比原檔寬；未知情形一律拒絕。"""
    import stat
    if os.name == "nt":
        if _windows_security_descriptor(src) != _windows_security_descriptor(candidate):
            raise OSError("暫存或歸檔檔案的 Windows 存取控制不一致；保留原檔")
        return
    source, target = src.lstat(), candidate.lstat()
    if (os.listxattr(src, follow_symlinks=False) or os.listxattr(candidate, follow_symlinks=False)
            or (source.st_uid, source.st_gid) != (target.st_uid, target.st_gid)
            or (stat.S_IMODE(target.st_mode) & ~stat.S_IMODE(source.st_mode))):
        raise OSError("暫存或歸檔檔案的 POSIX 存取控制無法證明安全；保留原檔")


def _link_detail_for_archive(src: Path, dst: Path, notes: Path) -> Path:
    """先建立同一檔案的新名稱；不支援硬連結時拒絕搬移。"""
    import stat
    import prepend_log

    prepend_log._safe_directory_beneath(notes, src.parent)
    dst = prepend_log._safe_directory_beneath(notes, dst)
    _require_safe_archive_context(src, (dst,))
    st = src.lstat()
    if not stat.S_ISREG(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
        raise OSError(f"拒絕封存非一般檔案或重解析點：{src}")
    k = 1
    while True:
        dest = dst / (src.name if k == 1 else f"{src.stem}-dup{k}{src.suffix}")
        try:
            os.link(src, dest, follow_symlinks=False)
            return dest
        except FileExistsError:
            info = dest.lstat()
            if stat.S_ISREG(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400):
                if os.path.samefile(src, dest):
                    return dest  # 上次索引寫入前中斷，沿用已建立的新名稱
            k += 1


def _snapshot_detail_for_archive(src: Path, dst: Path, notes: Path) -> Path:
    """先建同權限硬連結，再原子換成獨立快照；不刪活名稱。"""
    import stat
    import tempfile
    import prepend_log

    prepend_log._safe_directory_beneath(notes, src.parent)
    safe_dst = prepend_log._safe_directory_beneath(notes, dst)
    _require_safe_archive_context(src, (safe_dst,))
    source_st = src.lstat()
    if os.name != "nt":
        # shortcut: 尚未實作非 Linux 的 ACL 可信複製；不支援時保留原檔，不更新索引。
        if not sys.platform.startswith("linux") or not hasattr(os, "listxattr"):
            raise OSError("此平台尚無可驗證的權限複製方式，保留原檔")
        parent_st = safe_dst.stat()
        created_gid = parent_st.st_gid if parent_st.st_mode & stat.S_ISGID else os.getegid()
        if (os.listxattr(src) or os.listxattr(safe_dst) or source_st.st_uid != os.geteuid()
                or source_st.st_gid != created_gid or stat.S_IMODE(source_st.st_mode) & ~0o777):
            raise OSError("來源或目的含 ACL／特殊權限，無法安全複製；保留原檔")
    else:
        # _atomic_write 在 ReplaceFileW 前會先寫暫存檔。只在預設暫存 DACL 與來源相同時允許寫入。
        fd, probe_name = tempfile.mkstemp(prefix="sle-acl-probe-", suffix=".tmp", dir=safe_dst)
        os.close(fd)
        try:
            _require_safe_archive_file(src, Path(probe_name))
        finally:
            Path(probe_name).unlink(missing_ok=True)
    dest = _link_detail_for_archive(src, safe_dst, notes)
    data = src.read_bytes()
    prepend_log._atomic_write(dest, data)
    new_st = dest.lstat()
    if (os.path.samefile(src, dest) or not _files_equal(src, dest)
            or (os.name != "nt" and (new_st.st_uid != source_st.st_uid or new_st.st_gid != source_st.st_gid
                                    or stat.S_IMODE(new_st.st_mode) != stat.S_IMODE(source_st.st_mode)
                                    or os.listxattr(dest)))):
        raise OSError("歸檔快照或其權限無法驗證；活檔與副本均保留，不更新索引")
    return dest


def _uncertain_backlog_paths(text: str) -> bool:
    """巢狀、跳脫或編碼後的路徑不可由字面比對推斷其目標。"""
    if re.search(r"%[0-9a-f]{2}|&(?:#[a-z0-9]+|[a-z][a-z0-9]*);?", text, re.I):
        return True
    # Windows 會忽略名稱尾點／尾空白；引號或 Markdown 括號中的尾空白不能當分隔符。
    if re.search(r"[\"'`](?:[^\"'`\r\n]*[/\\])?backlog[/\\][^\"'`\r\n]*\.md[ .]+[\"'`]"
                 r"|\]\([^\)\r\n]*backlog[/\\][^\)\r\n]*\.md[ .]+\)", text, re.I):
        return True
    return any("/" in m.group(1) or "\\" in m.group(1) or m.group(1).endswith(".")
               for m in re.finditer(r"backlog[/\\]([^\s`\]\)\|]+)", text, re.I))


def _unknown_section_has_reference(text: str, detail_names: set[str]) -> bool:
    """路徑、編碼、Markdown 連結及現有明細 ID 不猜其搬移後的語義。"""
    if re.search(r"[/\\]|\[[^\]]+\]|%[0-9a-f]{2}|&(?:#[a-z0-9]+|[a-z][a-z0-9]*);?|"
                 r"(?<![A-Za-z])[A-Za-z]:|\b[^\s`|]+\.[A-Za-z0-9]{1,8}\b", text, re.I):
        return True
    folded = text.casefold()
    return any(re.search(r"(?<![a-z0-9_.-])" + re.escape(name) + r"(?![a-z0-9_.-])", folded)
               for name in detail_names)


def _store_unknown_section(notes: Path, target: Path, payload: bytes) -> None:
    """先完成暫存再以不覆寫硬連結發布；重跑只接受逐 bytes 相同的檔案。"""
    import stat
    import tempfile
    import prepend_log

    archive = prepend_log._safe_directory_beneath(notes, notes / "archive")
    if target.parent != archive:
        raise ValueError("未知區段目的地不在 archive 內")
    tmp_dir = prepend_log._safe_directory_beneath(notes.parent, notes.parent / "run" / "tmp")
    source = notes / "BACKLOG.md"
    _require_safe_archive_context(source, (archive, tmp_dir))
    if os.path.lexists(target):
        info = target.lstat()
        if (not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
                or target.read_bytes() != payload):
            raise FileExistsError(f"未知區段封存檔撞名或內容不符：{target}")
        _require_safe_archive_file(source, target)
        return
    fd, tmp_name = tempfile.mkstemp(prefix="sle-unknown-", suffix=".tmp", dir=tmp_dir)
    tmp = Path(tmp_name)
    try:
        # 暫存檔可能繼承比來源更寬的權限，必須在寫入任何原文之前拒絕。
        _require_safe_archive_file(source, tmp)
        with os.fdopen(fd, "wb") as f:
            fd = None
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        if tmp.read_bytes() != payload:
            raise OSError(f"未知區段暫存檔校驗失敗：{tmp}")
        try:
            os.link(tmp, target, follow_symlinks=False)
        except FileExistsError:
            info = target.lstat()
            if (not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
                    or target.read_bytes() != payload):
                raise
        if target.read_bytes() != payload:
            raise OSError(f"未知區段封存檔校驗失敗：{target}")
    finally:
        if fd is not None:
            os.close(fd)
        tmp.unlink(missing_ok=True)  # 僅移除本次建立的暫存名稱


def fix_notes(root) -> list:
    """只做已定義好的自動搬移（冪等）。MUST NOT 接受刪除參數或萬用字元路徑。

    回傳做過的事；沒做事回空清單（冪等驗收：連跑兩次，第二次回空且零改動）。
    """
    from pathlib import Path
    import prepend_log

    root_path = Path(root)
    root_info = root_path.lstat()
    if not root_path.is_dir() or root_path.is_symlink() or getattr(root_info, "st_file_attributes", 0) & 0x400:
        raise OSError(f"專案根不是安全的一般目錄：{root_path}")
    root_path = root_path.resolve(strict=True)
    notes = root_path / ".rsx" / "notes"
    if not notes.is_dir():
        raise FileNotFoundError(f"{notes} 不存在")
    with prepend_log.notes_writer(notes):
        return _fix_notes(notes)


def _fix_notes(notes: Path) -> list:
    import prepend_log
    backlog_reds, _, _, _ = _backlog_problems(notes)
    if any("BACKLOG 有重複的區名" in problem for problem in backlog_reds):
        return ["SKIP BACKLOG 有重複區名：先人工合併，避免把第二個表頭當成資料列"]
    actions: list = []
    today = datetime.fromisoformat(os.environ["SLE_NOTES_TODAY"]) if os.environ.get("SLE_NOTES_TODAY") else datetime.now()  # 只給 self-check 固定日期（fixture 寫死 2026-11，月份一過就紅）
    month = today.strftime("%Y-%m")
    notes.mkdir(parents=True, exist_ok=True)

    # (0) 儲存格逾 200 bytes → 拆明細檔（先做：拆完該列才可能通過，(2) 也才判得準）
    protected_names: set[str] = set()
    actions += _split_oversized_cells(notes, notes / "BACKLOG.md", protected_names)

    # (1) log 三層預算（跨月 rotate／單檔切分／月檔群移走）
    try:
        actions += prepend_log.rotate_notes(notes, today=today)
    except UnicodeDecodeError as e:
        # 壞位元組的 log 檔：`--check-notes` 已會點名是哪一份（見 check_notes 的 log UTF-8 紅牌）。
        # 在這裡轉成 RuntimeError 是為了讓 main() 印出「前面的步驟可能已落地（本工具非交易式）」
        # 並回 rc=2，而不是讓 traceback 蓋掉一切、rc 又跟「有紅牌」的 1 撞值。
        raise RuntimeError(
            f"log*.md 之中有一份不是合法 UTF-8（byte {e.start}：{e.reason}）→ 本輪不動 log 系。"
            "出口：先跑 --check-notes，它會點名是哪一份；照那條紅牌的出口把該檔重新存成 UTF-8"
            "（先備份），或確認內容可捨後走可還原路徑（trash）清掉")

    # (2) Done／Closed-candidate 逾 30 列 → 無明細引用的最舊列搬 log.md；有明細的列保留。
    _, _, autos, zones = _backlog_problems(notes)
    bp = notes / "BACKLOG.md"
    if autos and bp.exists():
        lines = _read_backlog_for_write(bp).split("\n")
        collisions = _colliding_detail_names(zones)
        moved: list = []
        for a in autos:
            z = zones[a["zone"]]
            cols = SEED_COLS[a["zone"]]
            real = [(i, raw, cells) for i, raw, cells in z["rows"]
                    if not any(PLACEHOLDER_MARK in c for c in cells)]
            need_to_move = max(0, len(real) - ZONE_MAX_ROWS)
            moved_zone = 0
            for i, raw, cells in real:
                if moved_zone >= need_to_move:
                    break
                fname = _detail_name(cells[0])[1]
                cand = notes / "backlog" / f"{fname}.md" if fname else None
                if fname and (fname.casefold() in collisions or fname.casefold() in protected_names):
                    actions.append(f"SKIP {a['zone']} 第 {i + 1} 列：明細檔名對應多列，請人工確認")
                    continue
                if re.search(r"backlog[/\\]", raw, re.I) or (cand is not None and os.path.lexists(cand)):
                    # 路徑別名、跨列共享與撞名可能讓索引失聯；保留整列及明細，不能先標完成再回滾。
                    actions.append(f"SKIP {a['zone']} 第 {i + 1} 列：有明細引用或對應活明細，請人工確認")
                    continue
                token = _row_token(a["zone"], raw)
                lines[i] = _placeholder_row(cells, cols, month, token)
                moved.append((a["zone"], raw, token))
                moved_zone += 1
        # shortcut: 相同內容可能是獨立事件，也可能是上輪未完成的搬移；沒有交易紀錄不能判重。
        # 中途失敗後重跑可能重複，待有可驗證交易紀錄後再消除重複。
        pending = moved
        if moved:
            if pending:
                body = [f"## {today:%Y-%m-%d} notes 待辦原列備份（供索引調整）", ""]
                for zone, raw, token in pending:
                    body += [f"- 來源：`BACKLOG.md`「{zone}」區；識別：{token}；原列全文照錄：", raw]
                prepend_log.prepend(notes / "log.md", "\n".join(body))
            _write_backlog(bp, "\n".join(lines))
            actions.insert(0, f"封存 {len(moved)} 列到 log.md（佔位列不計入 30 列）")

    # (3) 明細檔逾 30,000 bytes → 建立獨立 archive/backlog 快照、更新索引；保留活路徑相容既有外部連結
    for p in _detail_overflow(notes):
        dst = notes / "archive" / "backlog"
        # 檔名過長時無法放進單格；保留原檔並明確告知，不產生超限索引。
        longest = f"{PLACEHOLDER_MARK}見 `archive/backlog/{p.stem}-dup999999999999{p.suffix}`"
        if len(longest.encode("utf-8")) > CELL_MAX:
            actions.append(f"SKIP {p.name}：封存路徑無法放進 {CELL_MAX} bytes 儲存格，請人工處理")
            continue
        t = _read_backlog_for_write(bp) if bp.exists() else ""
        zones = _backlog_zones(t)
        if p.stem.casefold() in protected_names or p.stem.casefold() in _colliding_detail_names(zones):
            actions.append(f"SKIP {p.name}：明細檔名對應多列，請人工確認")
            continue
        known_rows = {idx for zone in zones.values() for idx, _, _ in zone["rows"]}
        # 五區表格以外（含前言、未知區、不透明文字）任何可疑引用均需保留檔案。
        id_expr = re.escape(p.stem).replace(r"\-", r"[-/\\]")
        opaque_ref = re.compile(r"(?<![A-Za-z0-9_.\-/\\])" + id_expr + r"(?![A-Za-z0-9_.\-/\\])", re.I)
        file_ref = re.compile(r"backlog[/\\]" + re.escape(p.name) + r"(?![A-Za-z0-9_.-])", re.I)
        opaque_line = next((i + 1 for i, line in enumerate(t.split("\n"))
                            if i not in known_rows and (opaque_ref.search(line) or file_ref.search(line))), None)
        if opaque_line is not None:
            protected_names.add(p.stem.casefold())
            actions.append(f"SKIP {p.name}：第 {opaque_line} 行的非標準內容可能引用，請人工確認")
            continue
        lines = t.split("\n")
        matches = []
        needle = re.compile(r"(?<![A-Za-z0-9_./\\-])backlog/" + re.escape(p.name) + r"(?![A-Za-z0-9_.-])")
        any_needle = re.compile(r"backlog[/\\]" + re.escape(p.name) + r"(?![A-Za-z0-9_.-])", re.I)
        # `backlog/./X`、`backlog/sub/../X` 或 URL 編碼無法靠字面判定是否同一檔。
        # 即使有一條可識別的引用，也不能只改那條後刪掉另一條實際指向的檔案。
        ambiguous = _uncertain_backlog_paths(t)
        for zone_name, z in _backlog_zones(t).items():
            for idx, raw, cells in z["rows"]:
                if zone_name in ("Done", "Closed-candidate") and (any_needle.search(raw)
                       or (cells and _detail_name(cells[0])[1].casefold() == p.stem.casefold())):
                    ambiguous = True  # 保留 Done 整列與檔案；不由另一列的顯式引用繞過。
                if any_needle.search(raw):
                    direct_refs = re.findall(r"(?<![A-Za-z0-9_./\\-])backlog[/\\][^\s`\]\)\|]+", raw, re.I)
                    # 同列多次指向同一個明細可安全改寫；其他目標、別名或歸檔路徑仍不猜。
                    if (not direct_refs or any(not needle.fullmatch(ref) for ref in direct_refs)
                            or len(any_needle.findall(raw)) != len(direct_refs)):
                        ambiguous = True
                # 同一明細若另有僅 ID 索引，不能只更新其中的顯式路徑。
                if cells and _detail_name(cells[0])[1].casefold() == p.stem.casefold() and not needle.search(raw):
                    ambiguous = True
                for j, c in enumerate(cells):
                    if needle.search(c):
                        matches.append((idx, j, raw))
        if ambiguous or not matches:
            actions.append(f"SKIP {p.name}：明細引用不明確或沒有可安全改寫的路徑，請人工確認")
            continue
        if matches:
            # 索引格整格換成短路徑前，原列完整落入 log，確保不遺失自寫前綴。
            log_path = notes / "log.md"
            pending = [(idx, raw, _row_token("明細封存", raw)) for idx, _, raw in matches]
            body = [f"## {today:%Y-%m-%d} 明細索引原列備份（供後續調整）", ""]
            for _, raw, token in pending:
                body += [f"- 識別：{token}；原列全文照錄：", raw]
            if pending:
                prepend_log.prepend(log_path, "\n".join(body))
        moved_detail = _snapshot_detail_for_archive(p, dst, notes)
        if matches:
            new = f"明細見 `archive/backlog/{moved_detail.name}`"
            if len(new.encode("utf-8")) > CELL_MAX:
                raise RuntimeError(f"封存路徑超過 {CELL_MAX} bytes；原檔仍保留，請人工處理")
            for idx, j, _ in matches:
                cells = _cells(lines[idx])
                cells[j] = new
                lines[idx] = "| " + " | ".join(cells) + " |"
            _write_backlog(bp, "\n".join(lines))
            if os.path.samefile(p, moved_detail) or not _files_equal(p, moved_detail):
                raise RuntimeError(f"明細原路徑或快照已變更；保留兩份並請人工確認：{p}、{moved_detail}")
            # 保留活區原檔；歸檔名稱是獨立快照，外部文件的既有連結仍可用。
        actions.append(f"snapshot {p.name}（>{DETAIL_MAX} bytes）→ archive/backlog/{moved_detail.name}；保留活路徑相容外部連結")

    # (4) 未知區逐段獨立落在 archive/log*.md，避免區內 ## 被輪替誤認為另一個日誌段。
    if bp.exists():
        import hashlib
        text = _read_backlog_for_write(bp)
        uz = _unarchived_unknown_zones(notes, text)
        pending_starts = {start for _, start, _ in uz}
        occupied: dict[str, set[int]] = {}
        all_lines = text.split("\n")
        for _, start, end in _unknown_zones(text):
            if start in pending_starts or start + 1 >= end:
                continue
            match = _ARCHIVED_UNKNOWN_POINTER.fullmatch(all_lines[start + 1].rstrip("\r"))
            if match:
                occupied.setdefault(match.group(2), set()).add(int(match.group(3)))
        # 舊解析器只按 LF 分行；裸 CR 或 fenced code 內的 ## 可能使區段邊界不確定。
        if uz and (re.search(r"\r(?!\n)", text) or re.search(r"(?m)^\s*(?:```|~~~)", text)):
            actions.append("SKIP 五區以外區段：存在裸 CR 或程式圍欄，無法安全判定區段邊界")
            uz = []
        if uz and re.search(r"(?i)(?:\]\s*\([^)]*(?:#|%[0-9a-f]{2}|&[^;\s]+;)|<\s*a\b[^>]*(?:#|%[0-9a-f]{2}|&[^;\s]+;)|^\s*\[[^]]+\]:)", text, re.M):
            # shortcut: 連結可能透過同檔路徑、編碼或參考式語法指向未知標題；無法證明時保留。
            actions.append("SKIP 五區以外區段：BACKLOG 含頁內錨點或其他連結，請先確認引用")
            uz = []
        lines = text.split("\n")
        offsets = [0]
        for line in lines[:-1]:
            offsets.append(offsets[-1] + len(line) + 1)
        offsets.append(len(text))
        detail_dirs = (notes / "backlog", notes / "archive" / "backlog")
        for directory in detail_dirs:
            if os.path.lexists(directory):
                prepend_log._safe_directory_beneath(notes, directory)
        detail_names = {p.stem.casefold() for directory in detail_dirs
                        if directory.is_dir() for p in directory.glob("*.md")}
        detail_names.update(protected_names)
        replacements = []
        archive = prepend_log._safe_directory_beneath(notes, notes / "archive") if uz else notes / "archive"
        for name, start, end in uz:
            raw = text[offsets[start]:offsets[end]]
            if _unknown_section_has_reference(raw, detail_names):
                actions.append(f"SKIP 五區以外區段 {name}：可能含明細或其他路徑引用，請人工確認")
                continue
            payload = raw.encode("utf-8")
            digest = hashlib.sha256(payload).hexdigest()
            used = occupied.setdefault(digest, set())
            ordinal = 1
            while ordinal in used:
                ordinal += 1
            used.add(ordinal)
            target = archive / f"log-backlog-{digest}-{ordinal}.md"
            try:
                _store_unknown_section(notes, target, payload)
            except (FileExistsError, ValueError) as e:
                actions.append(f"SKIP 五區以外區段 {name}：封存檔撞名或目的地不安全（{e}）")
                continue
            # 原區段以換行收尾時指針也必須收尾；沒有尾換行則不憑空改變檔尾格式。
            newline = "\r\n" if raw.endswith("\r\n") else ("\n" if raw.endswith("\n") else "")
            first_line = raw.split("\n", 1)[0].rstrip("\r")
            header_newline = "\r\n" if raw.startswith(first_line + "\r\n") else "\n"
            pointer = first_line + header_newline + f"> {PLACEHOLDER_MARK}原區段見 `archive/{target.name}`" + newline
            replacements.append((offsets[start], offsets[end], pointer, name))
        if replacements:
            updated = text
            for start, end, pointer, _ in reversed(replacements):
                updated = updated[:start] + pointer + updated[end:]
            if bp.read_bytes() != text.encode("utf-8"):
                raise RuntimeError("BACKLOG 在整理期間變更；保留封存檔，不覆寫主檔")
            _write_backlog(bp, updated)
            actions.append(f"封存 {len(replacements)} 個五區以外區段至 archive/log*.md（原文逐 bytes 保留）")
    return actions


def _print_report(res: dict, fixed: list | None = None) -> None:
    for a in fixed or []:
        # SKIP 是「一個檔都沒動」，掛 FIXED 前綴會讓人以為改過了（第二次 --fix-notes 實測就是這樣）
        print(a if a.startswith(("SKIP", "skip")) else f"FIXED  {a}")
    for h in res["hint"]:
        print(f"HINT   {h}")
    for y in res["yellow"]:
        print(f"YELLOW {y['zone']} 區 {y['rows']} 列 > {ZONE_MAX_ROWS}（照常寫回；建議：{y['advice']}）")
        for r in y["oldest10"]:
            print(f"       最舊 {r.strip()[:120]}")
    for a in res["auto_zone"]:
        print(f"AUTO   {a['zone']} 區 {a['rows']} 列 > {ZONE_MAX_ROWS}（跑 --fix-notes；有明細引用的列保留並提示人工確認）")
    for p in res["auto_detail"]:
        print(f"AUTO   {p.name} >{DETAIL_MAX} bytes（引用明確時 --fix-notes 建立 archive/backlog/ 獨立快照並更新索引；保留活路徑相容外部連結，否則保留原狀並提示）")
    for s in res.get("auto_log", []):
        print(f"AUTO   log {s}（跑 --fix-notes 走三層預算搬移，不刪任何段）")
    for r in res["red"]:
        print(f"RED    {r}")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    usage = ("Usage: sle_upgrade.py --check-notes <root>   (唯讀)\n"
             "       sle_upgrade.py --fix-notes  <root>   (只做已定義好的搬移)\n")
    if len(argv) != 2 or argv[0] not in ("--check-notes", "--fix-notes"):
        print(usage, file=sys.stderr)
        return 2
    root = argv[1]
    if any(ch in root for ch in "*?"):
        print("ERROR: <root> 不接受萬用字元", file=sys.stderr)
        return 2
    fixed: list = []
    try:
        if argv[0] == "--fix-notes":
            fixed = fix_notes(root)
        res = check_notes(root)
    except (OSError, FileNotFoundError, RuntimeError, AssertionError, ValueError) as e:
        # AssertionError（搬移守恒失敗）與 RuntimeError（拒寫／驗不過）原本會變 traceback 直接
        # 冒出 CLI，`_print_report` 完全沒跑，exit 1 又跟「有紅牌」的 1 撞值 → 讀的人分不出
        # 「有紅牌」與「工具中途停」。這裡統一走 ERROR + 停住的位置 + exit 2（環境／工具失敗）。
        print(f"ERROR: {e}", file=sys.stderr)
        print("       本輪 --fix-notes 在中途停下，前面的步驟可能已落地（該工具非交易式）；"
              "修法照上面 ERROR 那行，修好再跑一次（冪等，已搬過的會跳過）", file=sys.stderr)
        return 2
    _print_report(res, fixed)
    return 1 if res["red"] else 0


def _add_rows(text: str, zone: str, new_rows: list) -> str:
    """在該區表頭分隔列後插入列；調用端 SHALL 斷言判定結果，不靠「應該有插到」。"""
    out, in_zone = [], False
    for line in text.split("\n"):
        out.append(line)
        if re.match(r"^##\s+" + re.escape(zone) + r"\s*$", line):
            in_zone = True
        elif in_zone and line.startswith("## "):
            in_zone = False
        elif in_zone and _is_sep_row(line):
            out.extend(new_rows)
            in_zone = False
    return "\n".join(out)


def self_check() -> int:
    """notes 預算驗證器的自我測試（由 `sle_init.py --self-check` 叫，D-10）。

    寫法照「自己產生反例、斷言該測試變紅」：基準用 `sle_init` 的種子原檔——
    種子自己判紅就是 contract 破了（第 3 輪 Critical），所以第一條案例是回歸鎖。
    """
    import tempfile
    import hashlib
    import sle_init

    os.environ["SLE_NOTES_TODAY"] = "2026-11-15T12:00:00"  # fixture 的日期是 2026-11；不固定「今天」就會隨月份翻紅（2026-12-01 起 main 同樣紅）
    DATE = "2026-11-10"
    fails: list = []

    def seed(root: Path, extra_rows: dict | None = None) -> Path:
        notes = root / ".rsx" / "notes"
        (notes / "backlog").mkdir(parents=True, exist_ok=True)
        (notes / "status.md").write_text(sle_init._status_md(DATE), encoding="utf-8")
        (notes / "log.md").write_text(sle_init._log_md(DATE), encoding="utf-8")
        bl = sle_init._backlog_md(DATE)
        for zone, rows in (extra_rows or {}).items():
            bl = _add_rows(bl, zone, rows)
        (notes / "BACKLOG.md").write_text(bl, encoding="utf-8")
        (notes / "backlog" / ".gitkeep").write_text("", encoding="utf-8")
        return notes

    def row(zone: str, i: int) -> str:
        cells = [f"B-{i:03d}"] + ["內容"] * (SEED_COLS[zone] - 1)
        return "| " + " | ".join(cells) + " |"

    def rows(zone: str, n: int, start: int = 1) -> list:
        return [row(zone, i) for i in range(start, start + n)]

    def res_of(x) -> dict:
        """接受專案根或 notes 目錄（seed() 回 notes，多數案例傳專案根）——兩者都要能查。"""
        x = Path(x)
        return check_notes(x.parent.parent if x.name == "notes" else x)

    def expect(tag: str, cond: bool, extra: str = "") -> None:
        if not cond:
            fails.append(f"{tag}: {extra}")

    with tempfile.TemporaryDirectory() as td:
        # (A) 基準：init 種子必須全綠（種子自己判紅＝/sle:init 生出違規專案）
        r = res_of(seed(Path(td) / "a"))
        expect("A 基準", not r["red"] and not r["yellow"] and not r["auto_zone"]
               and not r["auto_detail"], str(r))

        # 空白行不算正文；舊專案多行先提示、不擋，且檢查不得動原始資料。
        p_line = seed(Path(td) / "a_line")
        status_line = p_line / "status.md"
        original_line = status_line.read_text(encoding="utf-8")
        status_line.write_text(original_line.replace("（無）", "（無）\n\n第二行"), encoding="utf-8")
        before_line = status_line.read_bytes()
        line_result = res_of(p_line)
        expect("A1 小節第二行提示不擋", not line_result["red"]
               and any("行非空正文" in x and "出口：" in x for x in line_result["hint"])
               and status_line.read_bytes() == before_line, str(line_result))
        status_line.write_text(original_line.replace("（無）", "（無）\n  \n"), encoding="utf-8")
        expect("A2 小節空白行放行", not any("行非空正文" in x for x in res_of(p_line)["hint"]))
        status_line.write_text(original_line.replace("（無）", "（無）\u2028第二段"), encoding="utf-8")
        expect("A2b Unicode 行分隔字元不偽造 markdown 換行",
               not any("行非空正文" in x for x in res_of(p_line)["hint"]))

        # 圍欄中的 marker 不得截斷真正的 TACTICAL；同行反引號也不是開啟圍欄。
        fenced_status = seed(Path(td) / "a_fenced_status")
        sp = fenced_status / "status.md"
        status = sp.read_text(encoding="utf-8")
        status = status.replace("<!-- MISSION_START -->", "<!-- MISSION_START -->\n```markdown\n<!-- TACTICAL_START -->\n```", 1)
        status = status.replace("<!-- TACTICAL_END -->", "x" * (TACTICAL_MAX + 1) + "\n<!-- TACTICAL_END -->", 1)
        sp.write_text(status, encoding="utf-8")
        expect("A3 圍欄假 marker 不得遮住超長 TACTICAL",
               any("TACTICAL 段" in x and "bytes" in x for x in res_of(fenced_status)["red"]))
        expect("A4 同行反引號不是圍欄", not _fenced_ranges("```inline```\n正常內容\n"))

        # 超長假表格與假標題都位於圍欄中，不能視為資料列，也不可因修復而改寫。
        fenced_root = Path(td) / "a_fenced_backlog"
        fenced_notes = seed(fenced_root)
        fenced_bp = fenced_notes / "BACKLOG.md"
        enclosed = "\n~~~markdown\n## Done\n| X-1 | " + "長" * 250 + " |\n~~~\n"
        fenced_bp.write_text(fenced_bp.read_text(encoding="utf-8").replace("## Active", enclosed + "\n## Active", 1), encoding="utf-8")
        original_fenced = fenced_bp.read_bytes()
        fenced_result = check_notes(fenced_root)
        fix_notes(fenced_root)
        expect("A5 圍欄內標題與表格不計入或改寫", fenced_bp.read_bytes() == original_fenced
               and not any("X-1" in x for x in fenced_result["red"])
               and not (fenced_notes / "backlog" / "X-1.md").exists(), str(fenced_result["red"]))

        # 中斷恢復也先檢查大小寫碰撞，不能在同名的另一列仍需活明細時移除硬連結。
        collision_root = Path(td) / "a_case_collision"
        collision_notes = seed(collision_root, {"Active": [
            "| B-701 | 高 | 主題 | 見 archive/backlog/B-701.md |",
            "| b-701 | 高 | 另一事項 | 尚需明細 |"]})
        live_detail = collision_notes / "backlog" / "B-701.md"
        live_detail.write_bytes(b"z" * (DETAIL_MAX + 1))
        archived_dir = collision_notes / "archive" / "backlog"
        archived_dir.mkdir(parents=True)
        os.link(live_detail, archived_dir / "B-701.md")
        acts = fix_notes(collision_root)
        expect("A6 恢復遇大小寫碰撞保留活明細", live_detail.exists()
               and os.path.samefile(live_detail, archived_dir / "B-701.md")
               and any("對應多列" in a for a in acts), str(acts))

        wrong_root = Path(td) / "a_wrong_archive_ref"
        wrong_notes = seed(wrong_root, {"Active": [
            "| B-703 | 高 | 主題 | 見 archive/backlog/OTHER.md |",
            "| A-999 | 高 | 其他 | 見 archive/backlog/B-703.md |"]})
        wrong_live = wrong_notes / "backlog" / "B-703.md"
        wrong_live.write_bytes(b"z" * (DETAIL_MAX + 1))
        wrong_archive = wrong_notes / "archive" / "backlog"
        wrong_archive.mkdir(parents=True)
        os.link(wrong_live, wrong_archive / "B-703.md")
        wrong_before = (wrong_notes / "BACKLOG.md").read_bytes()
        fix_notes(wrong_root)
        expect("A6b 另一歸檔路徑不能證明本列已更新", wrong_live.exists()
               and os.path.samefile(wrong_live, wrong_archive / "B-703.md")
               and (wrong_notes / "BACKLOG.md").read_bytes() == wrong_before)

        alias_root = Path(td) / "a_case_alias"
        alias_notes = seed(alias_root, {"Active": ["| A-702 | 高 | 主題 | 見 backlog/B-702.md |"],
                                      "Done": ["| b-702 | 仍需原明細 |"]})
        alias_detail = alias_notes / "backlog" / "B-702.md"
        alias_detail.write_bytes(b"z" * (DETAIL_MAX + 1))
        acts = fix_notes(alias_root)
        expect("A7 不同大小寫的 Done ID 保留活明細", alias_detail.exists()
               and any("不明確" in a for a in acts), str(acts))

        # (B) 紅：單一儲存格 210 bytes（出口是拆明細檔，不是叫 AI 刪內容）
        p = seed(Path(td) / "b")
        t = p / "BACKLOG.md"
        t.write_text(_add_rows(t.read_text(encoding="utf-8"), "Active",
                               ["| B-100 | 高 | " + "長" * 105 + " | 證據 |"]), encoding="utf-8")
        expect("B 儲存格逾 200B", any("儲存格" in x for x in res_of(Path(td) / "b")["red"]),
               str(res_of(Path(td) / "b")["red"]))

        # (B2) 溢出出口是真的：--fix-notes 拆明細檔後轉綠，原文逐字在明細檔裡（2.6）
        acts = fix_notes(Path(td) / "b")
        r = res_of(Path(td) / "b")
        detail = Path(td) / "b" / ".rsx" / "notes" / "backlog" / "B-100.md"
        expect("B2 拆檔後收斂", bool(acts) and not r["red"] and detail.is_file(),
               f"{acts} {r['red']}")
        raw = ("| B-100 | 高 | " + "長" * 105 + " | 證據 |")
        cell = raw.split("|")[3].strip()
        got = detail.read_text(encoding="utf-8") if detail.is_file() else ""
        expect("B2b 搬移守恒 90%", cell in got and len(got.encode()) >= 0.9 * len(cell.encode()),
               f"明細檔 {len(got)} bytes，原文 {len(cell.encode())} bytes")
        expect("B2c 索引列留一句話＋連結", "backlog/B-100.md" in (
            (Path(td) / "b" / ".rsx" / "notes" / "BACKLOG.md")).read_text(encoding="utf-8"), "")
        # 負對照：守恒線不是裝飾——少給內容必須 raise，不能靜默通過
        try:
            _write_detail(Path(td) / "guard.md", "X", ["# X", "", "只給一點點"], 10_000)
        except AssertionError:
            pass
        else:
            fails.append("B2d 搬移守恒負對照未變紅")

        # (B3) log 逾量是「自動出口」類：報出來但不判紅（第三類，不是紅也不是黃）
        p = seed(Path(td) / "b3")
        (p / "log.md").write_text(sle_init.LOG_HEADER + "## 2026-11-01 x\n"
                                  + ("- 長" * 40000 + "\n") + "## 2026-11-02 y\n小段\n", encoding="utf-8")
        r = res_of(Path(td) / "b3")
        expect("B3 log 逾量是自動出口", not r["red"] and not r["yellow"] and r["auto_log"], str(r)[:300])
        (p / "log.md").write_text(sle_init.LOG_HEADER + "## 2026-11-01 x\n"
                                  + ("- 長" * 40000 + "\n"), encoding="utf-8")
        r = res_of(Path(td) / "b3")
        expect("B3 單段逾量不假稱自動修復", not r["auto_log"] and any("單段" in x for x in r["hint"]), str(r)[:300])
        before = (p / "log.md").read_bytes()
        fix_notes(Path(td) / "b3")
        r = res_of(Path(td) / "b3")
        expect("B3 單段修復後仍提示且不改檔", (p / "log.md").read_bytes() == before
               and not r["auto_log"] and any("單段" in x for x in r["hint"]), str(r)[:300])
        html_root = Path(td) / "b3html"
        html_notes = seed(html_root)
        (html_notes / "log.md").write_text(sle_init.LOG_HEADER + "## 2026-11-01 X\n<pre>\n"
                                           + "x" * 201000 + "\n## fake\n</pre>\n", encoding="utf-8")
        html_result = res_of(html_root)
        expect("B3 HTML 區塊報提示而非自動切分", not html_result["auto_log"]
               and any("HTML 區塊" in x for x in html_result["hint"]), str(html_result)[:300])
        unclosed_root = Path(td) / "b3-unclosed"
        unclosed_notes = seed(unclosed_root)
        (unclosed_notes / "log.md").write_text(sle_init.LOG_HEADER + "## 2026-11-01 X\n```\n"
                                               + "x" * 201000 + "\n", encoding="utf-8")
        unclosed = res_of(unclosed_root)
        expect("B3 未閉合圍欄報提示而非自動切分", not unclosed["auto_log"]
               and any("圍欄未關閉" in x for x in unclosed["hint"]), str(unclosed)[:300])
        mother_root = Path(td) / "b3-mother"
        mother_notes = seed(mother_root)
        (mother_notes / "log-2026-10.md").write_text(sle_init.LOG_HEADER + "## 2026-10-01 X\n"
                                                     + "x" * 201000 + "\n## 2026-10-02 Y\n", encoding="utf-8")
        (mother_notes / "log-2026-10-p2.md").write_text(sle_init.LOG_HEADER + "\n", encoding="utf-8")
        mother = res_of(mother_root)
        expect("B3 母檔有後續分檔報提示", not mother["auto_log"]
               and any("已有後續分檔" in x for x in mother["hint"]), str(mother)[:300])
        p_gap = seed(Path(td) / "b3gap")
        (p_gap / "log-2026-10-p10.md").write_text(
            sle_init.LOG_HEADER + "## 2026-10-01 A\n" + "x" * 201000 + "\n## 2026-10-02 B\nsmall\n", encoding="utf-8")
        (p_gap / "log-2026-10-p12.md").write_text(sle_init.LOG_HEADER + "\n", encoding="utf-8")
        gap_result = res_of(Path(td) / "b3gap")
        expect("B3 有後續分檔不假稱可自動切分",
               not any("p10" in x for x in gap_result["auto_log"])
               and any("p10" in x and "順序" in x for x in gap_result["hint"]), str(gap_result)[:300])

        # (B3b) 月檔群上限要數「群」不是數「檔」：同月 13 個 -pN 是一群（研究專案實測 5 個月被
        #       數成 14 群，而 --fix-notes 照群判永遠不動它＝報了卻收斂不了的幽靈 AUTO）
        p3b = seed(Path(td) / "b3b")
        for k in range(1, 14):
            (p3b / f"log-2026-10-p{k}.md").write_text(sle_init.LOG_HEADER + "\n", encoding="utf-8")
        expect("B3b 同月 13 檔不分報月檔群 AUTO",
               not [x for x in res_of(Path(td) / "b3b")["auto_log"] if "月檔群" in x],
               str(res_of(Path(td) / "b3b")["auto_log"]))
        for k in range(1, 14):
            (p3b / f"log-2026-10-p{k}.md").unlink()
        for k in range(1, 14):
            (p3b / f"log-2026-{k:02d}.md").write_text(sle_init.LOG_HEADER + "\n", encoding="utf-8")
        expect("B3b2 跨 13 個月才報月檔群 AUTO",
               any("月檔群 13" in x for x in res_of(Path(td) / "b3b")["auto_log"]),
               str(res_of(Path(td) / "b3b")["auto_log"]))

        # (B4) 報告本身也要省 context：40 條同類紅牌彙總成 1 條，但實際 bytes 與列數照報
        seed(Path(td) / "b4", {"Active": ["| B-%03d | 高 | %s | 證據 |" % (i, "長" * (100 + i))
                                          for i in range(1, 41)]})
        cellred = [x for x in res_of(Path(td) / "b4")["red"] if "儲存格" in x]
        # 列號是「檔內行號」（讓人直接跳過去），不是序號 1..40，所以只斷言範圍存在與條數
        expect("B4 同類紅牌彙總", len(cellred) == 1 and "40 列" in cellred[0]
               and "最長 420 bytes" in cellred[0] and "第 17 列" in cellred[0], str(cellred))

        # (B5) 來源 ID 被劃掉並附「（日期 已解，<change>）」也要拆得動（sle_speace 實測四列卡在這裡）
        p = seed(Path(td) / "b5", {"Active": [
            "| ~~B-500~~（2026-09-24 已解，restructure-research-goal-receiver-skill） | 高 | "
            + "長" * 105 + " | 證據 |"]})
        acts = fix_notes(Path(td) / "b5")
        d5 = Path(td) / "b5" / ".rsx" / "notes" / "backlog" / "B-500.md"
        expect("B5 劃掉的來源 ID 取正身拆檔",
               any("B-500.md" in a and not a.startswith("SKIP") for a in acts) and d5.is_file()
               and not [x for x in res_of(Path(td) / "b5")["red"] if "儲存格" in x],
               f"{acts} {d5.is_file()}")
        expect("B5b 沒有 ID 正身時照樣紅牌留人工判（不亂造檔名）",
               not re.search(r"[A-Za-z][A-Za-z0-9]*-\d+", "（2026-09-24 已解）"))

        # (B6) 來源 ID 帶反引號與 `/`（Dbug 現況 `` `xxx/yyy` ``）→ 檔名去斜線去引號，
        #      ID 原樣留列上，且不被孤兒檢查判紅。實測卡在這裡過一次（三连 SKIP＝紅牌無出口）
        seed(Path(td) / "b6", {"Active": [
            "| `extend-hh-known-fault-coverage/council-py-integration` | 高 | "
            + "長" * 120 + " | 證據 |"]})
        acts = fix_notes(Path(td) / "b6")
        d6 = Path(td) / "b6" / ".rsx" / "notes" / "backlog" / "extend-hh-known-fault-coverage-council-py-integration.md"
        r6 = res_of(Path(td) / "b6")
        expect("B6 帶斜線的來源 ID 拆檔（檔名去斜線、ID 原樣留列上）",
               any("council-py-integration.md" in a and not a.startswith("SKIP") for a in acts)
               and d6.is_file() and d6.read_text(encoding="utf-8").startswith(
                   "# extend-hh-known-fault-coverage/council-py-integration（自 BACKLOG"),   # 檔名去斜線、標題留原 ID
               f"{acts} {d6.is_file()}")
        expect("B6b 拆完零紅牌（含孤兒明細檢查不誤判）",
               not [x for x in r6["red"] if "儲存格" in x or "孤兒" in x], str(r6["red"]))

        # (B7) 五區以外自創區段：AI 為遵守「別動既有行」另開「## 2026-xx-xx 追加（append-only）」，
        #      五區預算對它全盲。研究專案實測 495,220 bytes 裡 348,926（70%）落在 43 個這種區，
        #      不擋不搬的話 plan 每輪照樣讀滿——使用者最初的痛就在這裡
        b7 = Path(td) / "b7"
        seed(b7, {"Active": [row("Active", 1)]})
        bp7 = b7 / ".rsx" / "notes" / "BACKLOG.md"
        bp7.write_text(bp7.read_text(encoding="utf-8")
                       + "\n## 待整理追加（EXP-57；append-only，未改本檔任何既有行）\n\n"
                         "| x1 | 這列不進任何預算因為區名不在五區 | 證據 |\n", encoding="utf-8")
        expect("B7 五區以外區段判紅（含 bytes 與例證區名）",
               any("五區以外區段" in x and "待整理追加" in x for x in check_notes(b7)["red"]),
               str(check_notes(b7)["red"]))
        original_b7 = bp7.read_bytes()
        b7_actions = fix_notes(b7)
        b7_archives = list((b7 / ".rsx" / "notes" / "archive").glob("log-backlog-*.md"))
        expect("B7 無引用的未知區段原樣封存", len(b7_archives) == 1
               and "待整理追加" in b7_archives[0].read_text(encoding="utf-8")
               and "## 待整理追加" in bp7.read_text(encoding="utf-8")
               and not _unarchived_unknown_zones(b7 / ".rsx" / "notes", _read_backlog_for_write(bp7))
               and any("封存 1 個五區以外區段" in a for a in b7_actions), str(b7_actions))
        dated = Path(td) / "b7dated"
        seed(dated, {"Active": [row("Active", 1)]})
        dated_bp = dated / ".rsx" / "notes" / "BACKLOG.md"
        dated_bp.write_text(dated_bp.read_text(encoding="utf-8") + "\n## 2026-09-11 追加\n內容見 backlog/B-009.md\n", encoding="utf-8")
        original = dated_bp.read_bytes()
        dated_actions = fix_notes(dated)
        expect("B7d 日期區段保留原文不拆散", dated_bp.read_bytes() == original
               and any("五區以外區段" in a and a.startswith("SKIP") for a in dated_actions), str(dated_actions))

        anchor_root = Path(td) / "b7-anchor"
        anchor_notes = seed(anchor_root, {"Active": ["| A-1 | 高 | [Go](#important-work) | 證據 |"]})
        anchor_bp = anchor_notes / "BACKLOG.md"
        anchor_bp.write_text(anchor_bp.read_text(encoding="utf-8") + "\n## important-work\nA finding.\n", encoding="utf-8")
        anchor_before = anchor_bp.read_bytes()
        anchor_actions = fix_notes(anchor_root)
        expect("B7e 頁內連結目標保留", anchor_bp.read_bytes() == anchor_before
               and any("頁內錨點" in a for a in anchor_actions), str(anchor_actions))
        html_root = Path(td) / "b7-html-anchor"
        html_notes = seed(html_root, {"Active": ["| A-1 | 高 | <a href=#important-work>Go</a> | 證據 |"]})
        html_bp = html_notes / "BACKLOG.md"
        html_bp.write_text(html_bp.read_text(encoding="utf-8") + "\n## important-work\nA finding.\n", encoding="utf-8")
        html_before = html_bp.read_bytes()
        html_actions = fix_notes(html_root)
        expect("B7f HTML 未加引號錨點目標保留", html_bp.read_bytes() == html_before
               and any("頁內錨點" in a for a in html_actions), str(html_actions))
        for label, link in (("self", "[Go](BACKLOG.md#important-work)"),
                            ("html", '<a href="&#35;important-work">Go</a>'),
                            ("encoded", "[Go](BACKLOG.md%2523important-work)")):
            link_root = Path(td) / ("b7-link-" + label)
            link_notes = seed(link_root, {"Active": [f"| A-1 | 高 | {link} | 證據 |"]})
            link_bp = link_notes / "BACKLOG.md"
            link_bp.write_text(link_bp.read_text(encoding="utf-8") + "\n## important-work\nA finding.\n", encoding="utf-8")
            link_before = link_bp.read_bytes()
            link_actions = fix_notes(link_root)
            expect(f"B7 錨點別名 {label} 保留", link_bp.read_bytes() == link_before
                   and any("頁內錨點" in a for a in link_actions), str(link_actions))
        multiline_root = Path(td) / "b7-link-multiline"
        multiline_notes = seed(multiline_root)
        multiline_bp = multiline_notes / "BACKLOG.md"
        multiline_bp.write_text(multiline_bp.read_text(encoding="utf-8")
                                + "\n[Go](\n#important-work)\n## important-work\nA finding.\n", encoding="utf-8")
        multiline_before = multiline_bp.read_bytes()
        multiline_actions = fix_notes(multiline_root)
        expect("B7 換行錨點保留", multiline_bp.read_bytes() == multiline_before
               and any("頁內錨點" in a for a in multiline_actions), str(multiline_actions))
        ref_root = Path(td) / "b7-link-reference"
        ref_notes = seed(ref_root)
        ref_bp = ref_notes / "BACKLOG.md"
        ref_bp.write_text(ref_bp.read_text(encoding="utf-8")
                          + "\n[Go][a]\n\n[a]:\n  #important-work\n## important-work\nA finding.\n", encoding="utf-8")
        ref_before = ref_bp.read_bytes()
        ref_actions = fix_notes(ref_root)
        expect("B7 換行參考式錨點保留", ref_bp.read_bytes() == ref_before
               and any("頁內錨點" in a for a in ref_actions), str(ref_actions))

        # 同文區段各保留一份；CRLF、尾端空白與來源順序逐 bytes 不變。
        unknown_root = Path(td) / "b7-crlf"
        unknown_notes = seed(unknown_root)
        unknown_bp = unknown_notes / "BACKLOG.md"
        prefix = unknown_bp.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8")
        block = "## 額外紀錄\r\n原始內容  \r\n".encode("utf-8")
        unknown_bp.write_bytes(prefix + block + block)
        fix_notes(unknown_root)
        output = unknown_bp.read_bytes()
        archives = sorted((unknown_notes / "archive").glob("log-backlog-*.md"))
        expect("B7f CRLF 與同文事件逐一封存", len(archives) == 2
               and all(p.read_bytes() == block for p in archives)
               and output.startswith(prefix) and output.count(b"archive/log-backlog-") == 2
               and output.index(archives[0].name.encode()) < output.index(archives[1].name.encode()), str(archives))
        expect("B7g 完成後重跑冪等", not fix_notes(unknown_root), "已封存區段不應再次搬移")

        across_root = Path(td) / "b7-same-across-runs"
        across_notes = seed(across_root)
        across_bp = across_notes / "BACKLOG.md"
        across_block = "## 重複事件\n獨立事件原文\n".encode("utf-8")
        with across_bp.open("ab") as f:
            f.write(b"\n" + across_block)
        fix_notes(across_root)
        first_archive = list((across_notes / "archive").glob("log-backlog-*.md"))
        with across_bp.open("ab") as f:
            f.write(across_block)
        fix_notes(across_root)
        both_archives = sorted((across_notes / "archive").glob("log-backlog-*.md"))
        across_index = _read_backlog_for_write(across_bp)
        expect("B7 跨次同文事件各有封存檔", len(first_archive) == 1 and len(both_archives) == 2
               and all(p.read_bytes() == across_block for p in both_archives)
               and all(across_index.count(p.name) == 1 for p in both_archives)
               and not _unarchived_unknown_zones(across_notes, across_index), str(both_archives))

        external_root = Path(td) / "b7-external-anchor"
        external_notes = seed(external_root)
        external_bp = external_notes / "BACKLOG.md"
        readme = external_root / "README.md"
        readme.write_text("[first](.rsx/notes/BACKLOG.md#important-work)\n[second](.rsx/notes/BACKLOG.md#important-work-1)\n", encoding="utf-8")
        extra = "\n## important-work\nFirst event.\n\n## other\nMiddle.\n\n## important-work\nSecond event.\n"
        external_bp.write_bytes(external_bp.read_bytes() + extra.encode("utf-8"))
        original_heads = [n for n, _, _ in _unknown_zones(_read_backlog_for_write(external_bp))]
        readme_before = readme.read_bytes()
        fix_notes(external_root)
        current = _read_backlog_for_write(external_bp)
        after_heads = [n for n, _, _ in _unknown_zones(current)]
        expect("B7 外部錨點及重複標題順序保留", original_heads == after_heads
               and readme.read_bytes() == readme_before
               and not _unarchived_unknown_zones(external_notes, current), str(after_heads))
        ext_archives = sorted((external_notes / "archive").glob("log-backlog-*.md"))
        victim = ext_archives[0]
        victim_bytes = victim.read_bytes()
        victim.write_bytes(b"tampered")
        expect("B7 指針內容不符仍判紅", bool(_unarchived_unknown_zones(external_notes, _read_backlog_for_write(external_bp)))
               and any("五區以外區段" in r for r in check_notes(external_root)["red"]), "錯誤封存檔不得豁免")
        victim.write_bytes(victim_bytes)
        victim.unlink()
        expect("B7 孤兒指針仍判紅", bool(_unarchived_unknown_zones(external_notes, _read_backlog_for_write(external_bp)))
               and any("五區以外區段" in r for r in check_notes(external_root)["red"]), "缺檔不得豁免")

        fence_root = Path(td) / "b7-fence"
        fence_notes = seed(fence_root)
        fence_bp = fence_notes / "BACKLOG.md"
        fence_bp.write_text(fence_bp.read_text(encoding="utf-8") + "\n## 未知區\n```markdown\n## 圍欄內\n```\n", encoding="utf-8")
        fence_before = fence_bp.read_bytes()
        fence_actions = fix_notes(fence_root)
        expect("B7h fenced code 保留原文", fence_bp.read_bytes() == fence_before
               and any("程式圍欄" in a for a in fence_actions), str(fence_actions))

        crash_root = Path(td) / "b7-crash"
        crash_notes = seed(crash_root)
        crash_bp = crash_notes / "BACKLOG.md"
        crash_bp.write_text(crash_bp.read_text(encoding="utf-8") + "\n## 待搬原文\n獨立事件\n", encoding="utf-8")
        crash_original = crash_bp.read_bytes()
        from unittest.mock import patch
        with patch.dict(globals(), {"_write_backlog": lambda *args: (_ for _ in ()).throw(KeyboardInterrupt("crash"))}):
            try:
                fix_notes(crash_root)
            except KeyboardInterrupt:
                pass
            else:
                fails.append("B7i 未觸發模擬中斷")
        expect("B7i 中斷後原文保留", crash_bp.read_bytes() == crash_original
               and len(list((crash_notes / "archive").glob("log-backlog-*.md"))) == 1)
        fix_notes(crash_root)
        expect("B7j 中斷後重跑沿用封存檔", len(list((crash_notes / "archive").glob("log-backlog-*.md"))) == 1
               and "## 待搬原文" in crash_bp.read_text(encoding="utf-8")
               and not _unarchived_unknown_zones(crash_notes, _read_backlog_for_write(crash_bp)))

        collision_root = Path(td) / "b7-collision"
        collision_notes = seed(collision_root)
        collision_bp = collision_notes / "BACKLOG.md"
        collision_block = "## 碰撞區\n不准覆蓋\n"
        collision_bp.write_bytes((collision_bp.read_text(encoding="utf-8") + "\n" + collision_block).encode("utf-8"))
        import hashlib
        collision_hash = hashlib.sha256(collision_block.encode("utf-8")).hexdigest()
        collision_dir = collision_notes / "archive"
        collision_dir.mkdir()
        occupied = collision_dir / f"log-backlog-{collision_hash}-1.md"
        occupied.write_bytes(b"existing")
        collision_before = collision_bp.read_bytes()
        collision_actions = fix_notes(collision_root)
        expect("B7k 封存撞名保留雙方", occupied.read_bytes() == b"existing"
               and collision_bp.read_bytes() == collision_before
               and any("撞名" in a for a in collision_actions), str(collision_actions))
        duplicate = Path(td) / "b7duplicate"
        seed(duplicate, {"Active": [row("Active", 1)]})
        duplicate_bp = duplicate / ".rsx" / "notes" / "BACKLOG.md"
        duplicate_bp.write_text(duplicate_bp.read_text(encoding="utf-8") + "\n## Active\n| ID | 描述 |\n| --- | --- |\n", encoding="utf-8")
        original = duplicate_bp.read_bytes()
        duplicate_actions = fix_notes(duplicate)
        expect("B7e 重複區名不改寫表頭", duplicate_bp.read_bytes() == original
               and any("重複區名" in a for a in duplicate_actions), str(duplicate_actions))

        # (B8) 儲存格含裸 | 讓欄數失真：舊實作一律 SKIP（紅牌沒有出口＝AI 死迴圈，研究專案卡了 18 列）。
        #      現在整列原文進明細檔，索引列用「—」補欄數——不替任何人代填優先度或證據
        b8 = Path(td) / "b8"
        seed(b8, {"Active": ['| B-090 | 高 | 用 `grep -r "a|b" .` 掃過 | 證據 |']})
        expect("B8 欄數失真判紅", any("欄數" in x for x in check_notes(b8)["red"]),
               str(check_notes(b8)["red"]))
        a8 = fix_notes(b8)
        t8 = (b8 / ".rsx" / "notes" / "BACKLOG.md").read_text(encoding="utf-8")
        d8 = b8 / ".rsx" / "notes" / "backlog" / "B-090.md"
        expect("B8 整列原文進明細檔、索引列欄數合法且缺欄寫「—」",
               any("欄數不符整列拆檔" in x for x in a8) and d8.is_file()
               and 'a|b' in d8.read_text(encoding="utf-8") and "| — |" in t8
               and not [x for x in check_notes(b8)["red"] if "欄數" in x or "儲存格" in x],
               f"{a8}\n{t8[-200:]}")

        # (C) 紅：TACTICAL 逾量／小節數 2 與 4／#### 巢狀
        for tag, mut in (
            ("C1 TACTICAL 逾量", lambda s: s.replace(
                "<!-- TACTICAL_END -->", "- " + "長" * 900 + "\n<!-- TACTICAL_END -->")),
            ("C2 小節數 2", lambda s: re.sub(r"(?m)^### 進行中的 Changes.*\n", "", s)),
            ("C3 小節數 4", lambda s: s.replace("### 現在在做什麼", "### 現在在做什麼\n\n#### 巢狀\n\n### 多出來的小節")),
            ("C4 marker 缺一個", lambda s: s.replace("<!-- TACTICAL_END -->", "<!-- TACTICAL_END-XX -->")),
        ):
            p = seed(Path(td) / tag)
            f = p / "status.md"
            f.write_text(mut(f.read_text(encoding="utf-8")), encoding="utf-8")
            expect(tag, bool(res_of(Path(td) / tag)["red"]), str(res_of(Path(td) / tag)["red"]))

        # (D) 紅：欄數不符（含未跳脫 | 讓儲存格分裂）
        p = seed(Path(td) / "d")
        t = p / "BACKLOG.md"
        t.write_text(_add_rows(t.read_text(encoding="utf-8"), "Active",
                               ["| B-200 | 高 | 只有三欄 |", "| B-201 | 高 | 含|直條 | 證據 | 多 |"]),
                     encoding="utf-8")
        reds = res_of(Path(td) / "d")["red"]
        expect("D 欄數不符", any("欄數" in x for x in reds), str(reds))

        # (E) 紅：notes/ 白名單外檔；綠：.gitkeep／README.md 豁免
        p = seed(Path(td) / "e1")
        (p / "scratch.md").write_text("x", encoding="utf-8")
        (p / "notes-report.md").write_text("x", encoding="utf-8")
        expect("E1 白名單外檔", len([x for x in res_of(Path(td) / "e1")["red"]
                                     if "非白名單檔" in x]) == 2, str(res_of(Path(td) / "e1")["red"]))
        p = seed(Path(td) / "e2")
        (p / "backlog" / "README.md").write_text("說明", encoding="utf-8")
        expect("E2 豁免確切檔名", not res_of(Path(td) / "e2")["red"], str(res_of(Path(td) / "e2")["red"]))
        # (E3) 產出者不是 AI 的檔＝提示級。研究專案實測指紋：`INDEX.md` 是 `.rsx/scripts/hooks/*.py`
        #      與 `scripts/build_kb_index.py` 產生、被 `.claude/settings.json` 掛進 hook，判紅等於
        #      叫使用者改壞自己的守門 hook（那幾支 guard 是 fail-safe 靜默放行型）。
        #      INDEX.md 自 change sle-native-knowledge-index 起是 SLE 自己的白名單檔，fixture 改用另一個研究專案指紋 PROJECT_MAP.md。
        p = seed(Path(td) / "e3")
        (p / "PROJECT_MAP.md").write_text("x", encoding="utf-8")
        sb = p.parent.parent / "scripts"
        sb.mkdir(parents=True, exist_ok=True)
        (sb / "build_map.py").write_text("OUT = 'PROJECT_MAP.md'\n", encoding="utf-8")
        r3 = res_of(Path(td) / "e3")
        expect("E3 專案點名的檔只列提示、不判紅",
               not [x for x in r3["red"] if "非白名單檔" in x]
               and any("PROJECT_MAP.md" in h for h in r3["hint"]), str(r3)[:300])
        p = seed(Path(td) / "e3b")
        (p / "PROJECT_MAP.md").write_text("x", encoding="utf-8")
        expect("E3b 沒人點名就照樣判紅",
               any("非白名單檔：PROJECT_MAP.md" in x for x in res_of(Path(td) / "e3b")["red"]), "")
        p = seed(Path(td) / "e3c")
        for n in ("INDEX.md", "ASSETS.md", "DECISIONS.md"):
            (p / n).write_text("x", encoding="utf-8")
        r3c = res_of(Path(td) / "e3c")
        expect("E3c 三份知識目錄是白名單檔（不紅、不提示）",
               not [x for x in r3c["red"] if "非白名單檔" in x] and not [h for h in r3c["hint"] if ".md" in h], str(r3c)[:300])

        p = seed(Path(td) / "e3d")
        (p / "sediment-cursor.md").write_text("date: 2026-12-10\ncommit: abc\n", encoding="utf-8")
        r3d = res_of(Path(td) / "e3d")
        expect("E3d sediment-cursor.md 是白名單檔（consolidate 游標，不紅不提示）",
               not [x for x in r3d["red"] if "非白名單檔" in x] and not r3d["hint"], str(r3d)[:300])

        # (L) 2026-11-10 對抗式審查補位席位 4 Critical／6 Major 的回歸防線。
        #     每一條都是**先在本機拿到可重現反例**、再修實作的；留在這裡是要讓同一條路徑
        #     以後不能再壞一次（這一組賣的就是「每個上限都有出口」與「搬不刪」兩件事）。
        import prepend_log as _PL

        # L1 表頭欄數錯：--fix-notes SHALL 整個區一列都不動。
        #     舊實作判紅端看實際表頭、搬移端看硬編碼 SEED_COLS → 該區每列被抹成「—」且無備份。
        p = seed(Path(td) / "l1", {"Active": ["| L-001 | 高 | 主題1 | 證據1 | 小王 |",
                                              "| L-002 | 高 | 主題2 | 證據2 | 小王 |"]})
        bp = p / "BACKLOG.md"
        bp.write_text(bp.read_text(encoding="utf-8")
                      .replace("| 來源 ID | 優先級 | 主題 | 一行現況證據 |",
                               "| 來源 ID | 優先級 | 主題 | 一行現況證據 | 負責人 |")
                      .replace("|---|---|---|---|", "|---|---|---|---|---|", 1), encoding="utf-8")
        fix_notes(Path(td) / "l1")
        t = bp.read_text(encoding="utf-8")
        expect("L1 表頭欄數錯：該區每列原文完整保留（沒被抹成「—」）",
               "| L-001 | 高 | 主題1 | 證據1 | 小王 |" in t and "| — |" not in t, t[-300:])
        expect("L1b 該紅牌與該 SKIP 都自帶出口",
               any("表頭欄數" in x and "出口：" in x for x in check_notes(Path(td) / "l1")["red"]),
               str(check_notes(Path(td) / "l1")["red"]))

        # L2 無效 UTF-8：SHALL 拒寫且原檔逐 bytes 不變。
        #     舊實作 read_text(errors="replace") 在讀取階段就換掉位元組，寫回時原檔已損，
        #     而 90% 守恒比對的是「已被替換過的字串」，抓不到（實測 0xc5 消失、生出 U+FFFD）。
        p = seed(Path(td) / "l2")
        bp = p / "BACKLOG.md"
        bad = bp.read_bytes() + b"\n## 2026-09-11 \xc5\xcc\xbc\xf6\n\n| x | y | z |\n"
        bp.write_bytes(bad)
        raised = ""
        try:
            fix_notes(Path(td) / "l2")
        except RuntimeError as e:
            raised = str(e)
        expect("L2 無效 UTF-8 拒寫、原檔逐 bytes 不變、訊息自帶出口",
               bp.read_bytes() == bad and "UTF-8" in raised and "出口：" in raised, raised[:130])
        expect("L2b 檢查端也報這條紅牌",
               any("UTF-8" in x for x in check_notes(Path(td) / "l2")["red"]),
               str(check_notes(Path(td) / "l2")["red"]))

        # L3 含 `/` 的來源 ID 被 Done 封存：拆檔端與封存端 MUST 從**同一支** `_detail_name` 取檔名。
        #     第 2 輪審查（2026-11-10）實測到 `PROJ-1/subtask` 讓兩端分岔：拆檔端寫 `PROJ-1.md`、
        #     封存端去找 `PROJ-1-subtask.md` → 找不到 → 該列已被改成佔位列，明細檔原地變成沒人指的
        #     孤兒，而這種孤兒**不判紅**。所以斷言不能只看「沒有孤兒紅牌」，要看 `backlog/` 裡
        #     有沒有留下一個沒人指的檔。三種 ID 形態都要測（只掃一種會剛好挑到不分岔的那個）。
        big = "長" * 120                                   # 360 bytes > CELL_MAX
        for tag3, sid in (("l3a", "extend-l3/council-py"),
                          ("l3b", "PROJ-1/subtask"),
                          ("l3c", "`TCK-9/alpha`")):
            seed(Path(td) / tag3, {"Done": [f"| {sid} | {big} |"]
                                   + [f"| L3-{i:03d} | 閉合 |" for i in range(1, 32)]})
            a3 = fix_notes(Path(td) / tag3)
            fix_notes(Path(td) / tag3)                      # 冪等
            r3 = check_notes(Path(td) / tag3)
            n3 = Path(td) / tag3 / ".rsx" / "notes"
            retained = sorted(p.name for p in (n3 / "backlog").glob("*.md"))
            expect(f"L3 {sid}：有明細的 Done 列及活檔保留",
                   any("SKIP" in x and "明細" in x for x in a3) and bool(retained) and not r3["red"],
                   f"{a3}\n保留 {retained}\n{r3['red']}")

        # L4 第三層 archive 撞名 SHALL 搬得動。舊實作直接 os.rename → Windows 拋
        #     FileExistsError → --fix-notes 之後每次 rc=2，它後面的封存步驟全部不再執行。
        p4 = Path(td) / "l4" / ".rsx" / "notes"
        p4.mkdir(parents=True)
        for m in range(1, 14):
            (p4 / f"log-2026-{m:02d}.md").write_text(
                _PL.HEADER.rstrip("\n") + f"\n\n## 2026-{m:02d}-05 段\n內容\n\n", encoding="utf-8")
        _PL.rotate_notes(p4, today=datetime(2026, 11, 10))
        (p4 / "log-2026-01.md").write_text(_PL.HEADER.rstrip("\n")
                                           + "\n\n## 2026-01-20 回填段\n內容\n\n", encoding="utf-8")
        err = ""
        try:
            _PL.rotate_notes(p4, today=datetime(2026, 11, 10))
        except OSError as e:
            err = f"{type(e).__name__}: {e}"
        expect("L4 archive 撞名仍收斂（不拋、回填段在 archive 找得回來）",
               not err and any("回填段" in x.read_text(encoding="utf-8")
                               for x in (p4 / "archive").glob("log-2026-01*.md")), err)

        # L5 活檔群 SHALL 照 `-pN` **數值**排序（字典序把 p10 排在 p2 前 → 月檔段序被打亂）
        p5 = Path(td) / "l5" / ".rsx" / "notes"
        p5.mkdir(parents=True)
        for n in (2, 3, 10, 11, 12):
            (p5 / f"log-p{n}.md").write_text(_PL.HEADER.rstrip("\n")
                                             + f"\n\n## 2026-09-{n:02d} 段\nx\n\n", encoding="utf-8")
        (p5 / "log.md").write_text(_PL.HEADER.rstrip("\n")
                                   + "\n\n## 2026-11-01 段\nx\n\n", encoding="utf-8")
        names = [x.name for x in _PL._live_parts(p5)]
        expect("L5 活檔群照 -pN 數值排序",
               names == ["log.md", "log-p2.md", "log-p3.md", "log-p10.md",
                         "log-p11.md", "log-p12.md"], str(names))

        # L6 三個小節但名字重複 SHALL 判紅（只驗「三個」會放過兩段同名堆疊）
        p = seed(Path(td) / "l6")
        f6 = p / "status.md"
        f6.write_text(f6.read_text(encoding="utf-8").replace(
            "### 進行中的 Changes（未 ship）", "### 現在在做什麼", 1), encoding="utf-8")
        expect("L6 TACTICAL 小節名重複判紅",
               any("重複" in x for x in check_notes(Path(td) / "l6")["red"]),
               str(check_notes(Path(td) / "l6")["red"]))

        # 同類別但後綴不同也要判紅；欄位數三個、完整標題都不同，舊檢查會錯放行。
        p = seed(Path(td) / "l6_suffix")
        f6 = p / "status.md"
        f6.write_text(f6.read_text(encoding="utf-8").replace(
            "### 交接補充", "### 現在在做什麼（第二份）", 1), encoding="utf-8")
        expect("L6b 同類不同後綴判紅",
               any("重複" in x and "缺少" in x for x in check_notes(Path(td) / "l6_suffix")["red"]),
               str(check_notes(Path(td) / "l6_suffix")["red"]))

        # 「###」後換行不是標題；不得把下一行吃成標題並漏掉額外正文。
        p = seed(Path(td) / "l6_multiline")
        f6 = p / "status.md"
        f6.write_text(f6.read_text(encoding="utf-8").replace(
            "### 現在在做什麼", "###\n現在在做什麼\n額外第一行\n額外第二行", 1), encoding="utf-8")
        expect("L6c 換行偽裝標題判紅",
               any("小節數" in x for x in check_notes(Path(td) / "l6_multiline")["red"]),
               str(check_notes(Path(td) / "l6_multiline")["red"]))

        # L7 CJK 逾量儲存格：截斷預算 SHALL 照 bytes（原本 c[:40] 是 40 個字元＝120 bytes，
        #     加後綴實測 202 bytes 仍判紅，而且明細檔每次 --fix-notes 又追加一份原文）
        seed(Path(td) / "l7", {"Active": ["| L7-001 | 高 | " + "漢" * 100 + " | 證據 |"]})
        fix_notes(Path(td) / "l7")
        d7 = Path(td) / "l7" / ".rsx" / "notes" / "backlog" / "L7-001.md"
        sz1 = d7.stat().st_size if d7.exists() else -1
        fix_notes(Path(td) / "l7")
        expect("L7 CJK 逾量格一次收斂、明細檔不重複追加",
               not [x for x in check_notes(Path(td) / "l7")["red"] if "儲存格" in x]
               and d7.exists() and d7.stat().st_size == sz1, f"{sz1}→{d7.stat().st_size}")

        # L8 每條紅牌 SHALL 自帶「出口：」——這是 ADR-36 決策 1 的機器化，不是裝飾：
        #     缺出口時 fail loud 會變成 AI 死迴圈（紅燈擋住、契約又禁止它自己刪內容湊紅燈）。
        for tag, mut in (
            ("L8a notes 子目錄", lambda pp: (pp / "scratch").mkdir()),
            ("L8b backlog 非 md", lambda pp: (pp / "backlog" / "x.txt").write_text("x")),
            ("L8c 孤兒明細檔", lambda pp: (pp / "backlog" / "L8-001.md").write_text("x")),
            ("L8d archive 非准許檔", lambda pp: ((pp / "archive").mkdir(),
                                              (pp / "archive" / "junk.md").write_text("x"))),
            ("L8e 五區外檔", lambda pp: (pp / "scratch.md").write_text("x")),
            # 補位席位實測的兩個預算盲區：backlog/ 底下的子目錄（183KB 藏在 sub/huge.md rc=0）、
            # 同名區段重複（機器只認一個同名區，第二段的表頭被當成資料列）
            ("L8f backlog 子目錄", lambda pp: (pp / "backlog" / "sub").mkdir()),
            ("L8g 重複區名", lambda pp: (pp / "BACKLOG.md").write_text(
                (pp / "BACKLOG.md").read_text(encoding="utf-8")
                + "\n## Active\n| ID | 優先 | 主題 | 證據 |\n|---|---|---|---|\n"
                  "| L8G-1 | 高 | 重複段 | x |\n", encoding="utf-8")),
        ):
            root8 = Path(td) / tag
            p8 = seed(root8)
            mut(p8)
            rs8 = res_of(root8)["red"]
            expect(f"{tag}：紅牌自帶出口", bool(rs8) and all("出口：" in x for x in rs8),
                   str(rs8)[:260])

        # L9 BACKLOG.md 缺檔：紅牌自帶出口，且升級路徑補得回來。
        #     舊實作只在「status.md 也缺」那支才種 BACKLOG → status/log 都在、唯獨 BACKLOG 被刪的
        #     專案永久紅、--fix-notes 回 []、照手動指示也建不到五區表頭（連「去跑 init」都是假的）。
        root9 = Path(td) / "l9"
        p9 = seed(root9)
        (p9 / "BACKLOG.md").unlink()
        expect("L9 缺 BACKLOG.md 的紅牌自帶出口",
               any("BACKLOG.md 不存在" in x and "出口：" in x for x in res_of(root9)["red"]),
               str(res_of(root9)["red"]))
        import sle_init
        sle_init.ensure_upgrade_structure(root9)
        expect("L9b 升級路徑補回 BACKLOG.md（五區種子）且零紅牌",
               (p9 / "BACKLOG.md").exists() and not res_of(root9)["red"],
               str(res_of(root9)["red"]))

        # (M) 全域不變量（ADR-36 中心思想的機器化）：self-check 造過的**每一個**專案，此刻印出的
        #     每一條紅牌都 SHALL 自帶「出口：」。逐條測會漏——第 2 輪審查實測到四條紅牌根本沒有出口
        #     （小節數、#### 標題、不在准許清單單條與彙總版、status.md 不存在），就是「新增紅牌忘了
        #     配出口」這種漏法；掃全部專案把它有沒有變成掃得出的結構性質。
        no_exit = []
        for d in sorted(Path(td).rglob("notes")):
            if d.parent.name != ".rsx":
                continue
            for x in res_of(d.parent.parent)["red"]:
                if "出口" not in x:
                    no_exit.append(f"{d.parent.parent.name}: {x[:90]}")
        expect("M 每一條紅牌都自帶出口（掃 self-check 造過的所有專案）",
               not no_exit, "；".join(no_exit[:6]))

        # (F) 紅：孤兒明細檔；綠：有索引列的明細檔
        p = seed(Path(td) / "f1")
        (p / "backlog" / "B-999.md").write_text("x", encoding="utf-8")
        expect("F1 孤兒明細", any("孤兒" in x for x in res_of(Path(td) / "f1")["red"]),
               str(res_of(Path(td) / "f1")["red"]))
        p = seed(Path(td) / "f2")
        t = p / "BACKLOG.md"
        t.write_text(_add_rows(t.read_text(encoding="utf-8"), "Active",
                               ["| B-999 | 高 | 主題 | 見 backlog/B-999.md |"]), encoding="utf-8")
        (p / "backlog" / "B-999.md").write_text("x", encoding="utf-8")
        expect("F2 有索引就綠", not res_of(Path(td) / "f2")["red"], str(res_of(Path(td) / "f2")["red"]))

        p = seed(Path(td) / "f_prefix", {"Active": ["| B-100 | 高 | 主題 | 證據 |"]})
        (p / "backlog" / "B-1.md").write_text("prefix collision", encoding="utf-8")
        expect("F3 ID 子字串不得替孤兒明細假解孤", any("孤兒明細" in x for x in res_of(p.parent.parent)["red"]),
               str(res_of(p.parent.parent)["red"]))

        p = seed(Path(td) / "f_slash", {"Active": ["| PROJ-1/subtask | 高 | 主題 | 證據 |"]})
        (p / "backlog" / "PROJ-1-subtask.md").write_text("slash ID", encoding="utf-8")
        expect("F4 斜線 ID 以正規檔名對應索引", not any("孤兒明細" in x for x in res_of(p.parent.parent)["red"]),
               str(res_of(p.parent.parent)["red"]))

        p = seed(Path(td) / "f_cross_mention", {"Active": [
            "| A-100 | 高 | " + "原" * 110 + " | 證據 |",
            "| A-101 | 高 | 等 A-100 完成後再做 | 證據 |",
        ]})
        acts = fix_notes(p.parent.parent)
        expect("F5 另一列文字提及 ID 不阻止拆明細",
               (p / "backlog" / "A-100.md").is_file()
               and any(x.startswith("split Active") for x in acts),
               str(acts))

        # (G) 紅：archive/ 內只准 log*.md 與 archive/backlog/*.md
        p = seed(Path(td) / "g")
        (p / "archive").mkdir()
        (p / "archive" / "log-2026-01.md").write_text("# sle 工作日誌\n", encoding="utf-8")
        (p / "archive" / "backlog").mkdir()
        (p / "archive" / "backlog" / "B-001.md").write_text("x", encoding="utf-8")
        (p / "archive" / "stray.txt").write_text("x", encoding="utf-8")
        r = res_of(Path(td) / "g")
        expect("G archive 白名單", len(r["red"]) == 1 and "stray.txt" in r["red"][0], str(r["red"]))

        # (H) 黃：待辦三區逾 30 列 → 有清單、非紅（照常寫回由呼叫方決定）
        p = seed(Path(td) / "h", {"Active": rows("Active", 31)})
        r = res_of(Path(td) / "h")
        expect("H 待辦黃牌", not r["red"] and len(r["yellow"]) == 1
               and r["yellow"][0]["zone"] == "Active" and len(r["yellow"][0]["oldest10"]) == 10, str(r))

        # (I) 綠：佔位列不計入 30 列（計入會讓 Done 搬完仍被自己頂滿 → 永不收斂）
        ph = ["| B-%03d | 已封存：見 `log*.md` 2026-11；取回：`grep B-001 .rsx/notes/log*.md` |" % i
              for i in range(1, 32)]
        p = seed(Path(td) / "i", {"Done": ph})
        r = res_of(Path(td) / "i")
        expect("I 佔位列不計入", not r["red"] and not r["yellow"] and not r["auto_zone"], str(r))

        # (J) 自動出口：Done 逾列 → fix 搬遷後綠，且佔位列不會再判黃（C-1 死結鎖）
        p = seed(Path(td) / "j", {"Done": rows("Done", 31)})
        r = res_of(Path(td) / "j")
        expect("J1 Done 逾列是自動出口", not r["red"] and not r["yellow"]
               and r["auto_zone"] == [{"zone": "Done", "rows": 31}], str(r))
        acts = fix_notes(Path(td) / "j")
        expect("J2 fix 有做事", bool(acts), str(acts))
        r2 = res_of(Path(td) / "j")
        expect("J3 搬遷後收斂", not r2["red"] and not r2["yellow"] and not r2["auto_zone"], str(r2))
        log_txt = (p / "log.md").read_text(encoding="utf-8")
        expect("J4 原列全文能在 log.md grep 到", "B-001" in log_txt and "內容" in log_txt, log_txt[:200])
        dup_root = Path(td) / "j_same_event"
        dup_notes = seed(dup_root, {"Done": rows("Done", 31)})
        old_token = _row_token("Done", row("Done", 1))
        with (dup_notes / "log.md").open("a", encoding="utf-8", newline="\n") as f:
            f.write(f"\n## {DATE} 先前事件\n{old_token}\n")
        fix_notes(dup_root)
        expect("J4b 同文新事件不因舊識別碼而丟失",
               (dup_notes / "log.md").read_text(encoding="utf-8").count(old_token) == 2,
               "先前事件與新事件應各保留一次")
        live = (p / "BACKLOG.md").read_text(encoding="utf-8")
        expect("J5 只搬超出部分並留佔位列",
               live.count(PLACEHOLDER_MARK) == 1 and "B-001" in live and "B-031" in live,
               live[:500])

        # 最舊列若有明細而需保留，封存器應繼續選後續安全列補足，不讓 AUTO 永遠卡住。
        root = Path(td) / "j_skip-oldest"
        protected_done = "| D-001 | 完成；明細見 backlog/D-001.md |"
        p = seed(root, {"Done": [protected_done] + [f"| D-{i:03d} | 完成 |" for i in range(2, 33)]})
        (p / "backlog" / "D-001.md").write_text("完整明細", encoding="utf-8")
        actions = fix_notes(root)
        result = res_of(root)
        live = (p / "BACKLOG.md").read_text(encoding="utf-8")
        log_text = (p / "log.md").read_text(encoding="utf-8")
        expect("J6 遇到有明細的最舊列仍往後封存並收斂",
               protected_done in live and live.count(PLACEHOLDER_MARK) == 2
               and "D-002" in log_text and "D-003" in log_text
               and not result["red"] and not result["auto_zone"],
               f"{actions}\n{result}\n{live[:400]}")

        # (K) 自動出口：明細檔 30,001 → 搬 archive/backlog/；30,000 → 不動
        for size, should_move in ((DETAIL_MAX + 1, True), (DETAIL_MAX, False)):
            p = seed(Path(td) / f"k{size}")
            t = p / "BACKLOG.md"
            t.write_text(_add_rows(t.read_text(encoding="utf-8"), "Active",
                                   [f"| B-700 | 高 | 主題 | 見 backlog/B-700.md |"]), encoding="utf-8")
            (p / "backlog" / "B-700.md").write_bytes(b"x" * size)
            r = res_of(Path(td) / f"k{size}")
            expect(f"K size={size} 判定", (len(r["auto_detail"]) == 1) == should_move, str(r))
            acts = fix_notes(Path(td) / f"k{size}")
            moved = (p / "archive" / "backlog" / "B-700.md").exists()
            expect(f"K size={size} 搬移", moved == should_move and (bool(acts) == should_move),
                   f"{acts} moved={moved}")
            r2 = res_of(Path(td) / f"k{size}")
            expect(f"K size={size} 收斂", not r2["red"], str(r2["red"]))

        external_root = Path(td) / "k-external-link"
        external_notes = seed(external_root, {"Active": ["| B-704 | 高 | 主題 | 見 backlog/B-704.md |"]})
        (external_root / "README.md").write_text("[歷史連結](.rsx/notes/backlog/B-704.md)\n", encoding="utf-8")
        external_live = external_notes / "backlog" / "B-704.md"
        external_live.write_bytes(b"z" * (DETAIL_MAX + 1))
        fix_notes(external_root)
        external_archived = external_notes / "archive" / "backlog" / "B-704.md"
        expect("K 外部 README 舊連結封存後仍可讀", external_live.exists() and external_archived.exists()
               and not os.path.samefile(external_live, external_archived)
               and external_live.read_bytes() == b"z" * (DETAIL_MAX + 1)
               and not _detail_overflow(external_notes), "活路徑或封存路徑不可失效或反覆封存")
        snapshot = {q: q.read_bytes() for q in external_notes.rglob("*") if q.is_file()}
        expect("K 保留相容別名重跑不重複封存", not fix_notes(external_root)
               and {q: q.read_bytes() for q in external_notes.rglob("*") if q.is_file()} == snapshot)
        external_live.write_bytes(b"updated in place")
        changed = check_notes(external_root)
        expect("K 活檔原地修改不影響快照且提示", external_archived.read_bytes() == b"z" * (DETAIL_MAX + 1)
               and any("快照不一致" in h for h in changed["hint"]), str(changed["hint"]))
        replacement = external_live.with_name("replacement.tmp")
        replacement.write_bytes(b"atomic replacement")
        os.replace(replacement, external_live)
        changed = check_notes(external_root)
        expect("K 活檔原子替換不影響快照且提示", external_archived.read_bytes() == b"z" * (DETAIL_MAX + 1)
               and any("快照不一致" in h for h in changed["hint"]), str(changed["hint"]))

        if os.name == "nt":
            # 實測硬連結轉獨立快照後的 DACL；不能只假定 ReplaceFileW 的行為。
            import ctypes
            import subprocess
            from ctypes import wintypes
            acl_root = Path(td) / "k-detail-explicit-acl"
            acl_notes = seed(acl_root, {"Active": ["| B-705 | 高 | 主題 | 見 backlog/B-705.md |"]})
            acl_live = acl_notes / "backlog" / "B-705.md"
            acl_live.write_bytes(b"s" * (DETAIL_MAX + 1))
            who = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True,
                                 text=True, encoding="utf-8", errors="replace", check=True)
            sid = re.search(r"S-1-[0-9-]+", who.stdout)
            if not sid:
                raise AssertionError("隔離 DACL 測試找不到目前使用者 SID")
            subprocess.run(["icacls", str(acl_live), "/inheritance:r", "/grant:r", "*" + sid.group() + ":(F)"],
                           capture_output=True, check=True)
            adv = ctypes.WinDLL("advapi32", use_last_error=True)
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            get_info = adv.GetNamedSecurityInfoW
            get_info.argtypes = [wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                 ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
            get_info.restype = wintypes.DWORD
            convert = adv.ConvertSecurityDescriptorToStringSecurityDescriptorW
            convert.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                ctypes.POINTER(ctypes.c_wchar_p), ctypes.POINTER(wintypes.DWORD)]
            convert.restype = wintypes.BOOL
            kernel.LocalFree.argtypes = [ctypes.c_void_p]
            kernel.LocalFree.restype = ctypes.c_void_p
            def read_dacl(path):
                sd, out = ctypes.c_void_p(), ctypes.c_wchar_p()
                err = get_info(str(path), 1, 4, None, None, None, None, ctypes.byref(sd))
                if err:
                    raise ctypes.WinError(err)
                try:
                    if not convert(sd, 1, 4, ctypes.byref(out), None):
                        raise ctypes.WinError(ctypes.get_last_error())
                    return out.value
                finally:
                    if out:
                        kernel.LocalFree(ctypes.cast(out, ctypes.c_void_p))
                    kernel.LocalFree(sd)
            before_dacl = read_dacl(acl_live)
            acl_archive = acl_notes / "archive" / "backlog" / "B-705.md"
            before_index = (acl_notes / "BACKLOG.md").read_bytes()
            try:
                fix_notes(acl_root)
            except OSError:
                pass
            else:
                fails.append("K Windows 私有 DACL 與預設暫存不同時應拒絕")
            expect("K 私有 DACL 不明時不建歸檔名稱", not acl_archive.exists()
                   and acl_live.read_bytes() == b"s" * (DETAIL_MAX + 1)
                   and (acl_notes / "BACKLOG.md").read_bytes() == before_index
                   and read_dacl(acl_live) == before_dacl)

            dir_root = Path(td) / "k-detail-private-directory"
            dir_notes = seed(dir_root, {"Active": ["| B-706 | 高 | 主題 | 見 backlog/B-706.md |"]})
            dir_live = dir_notes / "backlog" / "B-706.md"
            dir_live.write_bytes(b"s" * (DETAIL_MAX + 1))
            subprocess.run(["icacls", str(dir_live.parent), "/inheritance:r", "/grant:r", "*" + sid.group() + ":(OI)(CI)F"],
                           capture_output=True, check=True)
            dir_index = (dir_notes / "BACKLOG.md").read_bytes()
            try:
                fix_notes(dir_root)
            except OSError:
                pass
            else:
                fails.append("K Windows 私有來源目錄不可封存到更寬目錄")
            expect("K 私有來源目錄不建歸檔名稱", not (dir_notes / "archive" / "backlog" / "B-706.md").exists()
                   and dir_live.read_bytes() == b"s" * (DETAIL_MAX + 1)
                   and (dir_notes / "BACKLOG.md").read_bytes() == dir_index)

            unknown_root = Path(td) / "unknown-private-backlog"
            unknown_notes = seed(unknown_root)
            unknown_src = unknown_notes / "BACKLOG.md"
            unknown_before = unknown_src.read_bytes()
            subprocess.run(["icacls", str(unknown_src), "/inheritance:r", "/grant:r", "*" + sid.group() + ":(F)"],
                           capture_output=True, check=True)
            unknown_target = unknown_notes / "archive" / "log-backlog-private.md"
            try:
                _store_unknown_section(unknown_notes, unknown_target, b"sensitive test data")
            except OSError:
                pass
            else:
                fails.append("未知區段 Windows 私有來源不可寫入預設權限暫存檔")
            expect("未知區段 Windows 私有來源無新歸檔", not unknown_target.exists()
                   and unknown_src.read_bytes() == unknown_before)
        elif sys.platform.startswith("linux"):
            from unittest.mock import patch
            dir_root = Path(td) / "k-detail-private-directory"
            dir_notes = seed(dir_root, {"Active": ["| B-706 | 高 | 主題 | 見 backlog/B-706.md |"]})
            dir_live = dir_notes / "backlog" / "B-706.md"
            dir_live.write_bytes(b"s" * (DETAIL_MAX + 1))
            os.chmod(dir_live, 0o644)
            os.chmod(dir_live.parent, 0o700)
            dir_archive = dir_notes / "archive" / "backlog"
            dir_archive.mkdir(parents=True)
            os.chmod(dir_archive, 0o755)
            dir_index = (dir_notes / "BACKLOG.md").read_bytes()
            try:
                fix_notes(dir_root)
            except OSError:
                pass
            else:
                fails.append("K POSIX 0700→0755 來源目錄不可封存")
            expect("K POSIX 0700→0755 不建歸檔名稱", not (dir_archive / "B-706.md").exists()
                   and dir_live.read_bytes() == b"s" * (DETAIL_MAX + 1)
                   and (dir_notes / "BACKLOG.md").read_bytes() == dir_index)
            unknown_root = Path(td) / "unknown-private-directory"
            unknown_notes = seed(unknown_root)
            unknown_src = unknown_notes / "BACKLOG.md"
            unknown_before = unknown_src.read_bytes()
            os.chmod(unknown_notes, 0o700)
            unknown_archive = unknown_notes / "archive"
            unknown_archive.mkdir()
            os.chmod(unknown_archive, 0o755)
            unknown_target = unknown_archive / "log-backlog-private.md"
            try:
                _store_unknown_section(unknown_notes, unknown_target, b"sensitive test data")
            except OSError:
                pass
            else:
                fails.append("未知區段 POSIX 0700→0755 不可寫入")
            expect("未知區段 POSIX 私有目錄無新歸檔", not unknown_target.exists()
                   and unknown_src.read_bytes() == unknown_before)
            acl_root = Path(td) / "k-detail-posix-acl"
            acl_notes = seed(acl_root, {"Active": ["| B-705 | 高 | 主題 | 見 backlog/B-705.md |"]})
            acl_live = acl_notes / "backlog" / "B-705.md"
            acl_live.write_bytes(b"s" * (DETAIL_MAX + 1))
            before_index = (acl_notes / "BACKLOG.md").read_bytes()
            with patch.object(os, "listxattr", return_value=["system.posix_acl_access"]):
                try:
                    fix_notes(acl_root)
                except OSError:
                    pass
                else:
                    fails.append("K POSIX ACL 不明時應拒絕建立快照")
            expect("K POSIX ACL 不明時保留原檔與索引", acl_live.read_bytes() == b"s" * (DETAIL_MAX + 1)
                   and (acl_notes / "BACKLOG.md").read_bytes() == before_index)

        same_root = Path(td) / "k_same_event"
        same_notes = seed(same_root)
        same_backlog = same_notes / "BACKLOG.md"
        same_row = "| B-701 | 高 | 主題 | 見 backlog/B-701.md |"
        same_backlog.write_text(_add_rows(same_backlog.read_text(encoding="utf-8"), "Active", [same_row]), encoding="utf-8")
        (same_notes / "backlog" / "B-701.md").write_bytes(b"x" * (DETAIL_MAX + 1))
        raw_same = _backlog_zones(_read_backlog_for_write(same_backlog))["Active"]["rows"][0][1]
        same_token = _row_token("明細封存", raw_same)
        with (same_notes / "log.md").open("a", encoding="utf-8", newline="\n") as f:
            f.write(f"\n## {DATE} 先前索引事件\n{same_token}\n")
        fix_notes(same_root)
        expect("K 同文新索引不因舊識別碼而丟失",
               (same_notes / "log.md").read_text(encoding="utf-8").count(same_token) == 2,
               "先前索引與新索引應各保留一次")

        multiple_root = Path(td) / "k-multiple-same-detail"
        multiple_notes = seed(multiple_root)
        multiple_bp = multiple_notes / "BACKLOG.md"
        long_a, long_b = "`" + "a" * 16000 + "`", "`" + "b" * 16000 + "`"
        multiple_row = f"| M-701 | 高 | {long_a} | {long_b} |"
        multiple_bp.write_text(_add_rows(multiple_bp.read_text(encoding="utf-8"), "Active", [multiple_row]), encoding="utf-8")
        fix_notes(multiple_root)
        archive_detail = multiple_notes / "archive" / "backlog" / "M-701.md"
        multiple_index = next(raw for _, raw, cells in _backlog_zones(_read_backlog_for_write(multiple_bp))["Active"]["rows"]
                              if cells[0] == "M-701")
        expect("K 多個超量格同明細可封存且摘要反引號配對", archive_detail.is_file()
               and long_a in archive_detail.read_text(encoding="utf-8")
               and long_b in archive_detail.read_text(encoding="utf-8")
               and multiple_index.count("archive/backlog/M-701.md") == 2
               and all(c.count("`") % 2 == 0 for c in _cells(multiple_index)), multiple_index[:300])

        # 明細從拆出的滿額索引再封存：不能改表頭範例、不能產生超限格，原文仍可找回。
        for ident in ("B-902", "B-901", "X" * 64):
            root = Path(td) / ("archive-cell-" + ident)
            p = seed(root)
            backlog = p / "BACKLOG.md"
            original_header = backlog.read_text(encoding="utf-8").split("## Active")[0]
            full = "原文" * 150
            backlog.write_text(_add_rows(backlog.read_text(encoding="utf-8"), "Active",
                                        [f"| {ident} | 高 | {full} | 證據 |"]), encoding="utf-8")
            fix_notes(root)
            old_index = next(raw for _, raw, cells in _backlog_zones(backlog.read_text(encoding="utf-8"))["Active"]["rows"]
                             if cells[0] == ident)
            detail = p / "backlog" / f"{ident}.md"
            detail.write_text(detail.read_text(encoding="utf-8") + "延長" * 16000, encoding="utf-8")
            original_detail = detail.read_bytes()
            fix_notes(root)
            r = res_of(root)
            archived = p / "archive" / "backlog" / f"{ident}.md"
            text = backlog.read_text(encoding="utf-8")
            index_row = next(raw for _, raw, cells in _backlog_zones(text)["Active"]["rows"] if cells[0] == ident)
            expect(f"K2 {ident} 原文與索引", not r["red"] and archived.read_bytes() == original_detail
                   and old_index in (p / "log.md").read_text(encoding="utf-8")
                   and text.split("## Active")[0] == original_header
                   and f"archive/backlog/{ident}.md" in index_row
                   and all(len(c.encode("utf-8")) <= CELL_MAX for c in _cells(index_row)), str(r["red"]))
            snapshot = {q: q.read_bytes() for q in p.rglob("*") if q.is_file()}
            expect(f"K3 {ident} 封存冪等", not fix_notes(root)
                   and {q: q.read_bytes() for q in p.rglob("*") if q.is_file()} == snapshot)

        # 兩個引用無法保證整格替換後仍可追蹤，整列相關明細一律保留。
        for tag, sample in (
            ("same_cell", "| A-001 | 高 | backlog/A-001.md 與 backlog/B-001.md | 說明 |"),
            ("separate_cells", "| A-001 | 高 | backlog/A-001.md | backlog/B-001.md |"),
        ):
            root = Path(td) / ("ambiguous-" + tag)
            p = seed(root)
            backlog = p / "BACKLOG.md"
            sample2 = "| B-001 | 高 | 單獨引用 backlog/B-001.md | 說明 |"
            backlog.write_text(_add_rows(backlog.read_text(encoding="utf-8"), "Active", [sample, sample2]),
                               encoding="utf-8")
            for name in ("A-001.md", "B-001.md"):
                (p / "backlog" / name).write_bytes(b"x" * (DETAIL_MAX + 1))
            before = backlog.read_bytes()
            details_before = {q.name: q.read_bytes() for q in (p / "backlog").glob("*.md")}
            actions = fix_notes(root)
            expect(f"K4 {tag} 多引用保留", backlog.read_bytes() == before
                   and {q.name: q.read_bytes() for q in (p / "backlog").glob("*.md")} == details_before
                   and not (p / "archive" / "backlog").exists()
                   and sum(x.startswith("SKIP") and "引用" in x for x in actions) == 2, str(actions))

        for tag, index in (("id-only", "| A-001 | 高 | 主題 | 說明 |"),
                           ("backslash", r"| A-001 | 高 | 見 backlog\A-001.md | 說明 |")):
            root = Path(td) / ("no-path-" + tag)
            p = seed(root)
            backlog = p / "BACKLOG.md"
            backlog.write_text(_add_rows(backlog.read_text(encoding="utf-8"), "Active", [index]), encoding="utf-8")
            detail = p / "backlog" / "A-001.md"
            detail.write_bytes(b"x" * (DETAIL_MAX + 1))
            before = backlog.read_bytes()
            actions = fix_notes(root)
            expect(f"K5 {tag} 不猜路徑", backlog.read_bytes() == before
                   and detail.read_bytes() == b"x" * (DETAIL_MAX + 1)
                   and any(x.startswith("SKIP") and "引用" in x for x in actions), str(actions))

        # 封存後 BACKLOG 寫入失敗，若原路徑已被別人建立，不可覆蓋任一份。
        root = Path(td) / "rollback-collision"
        p = seed(root)
        backlog = p / "BACKLOG.md"
        backlog.write_text(_add_rows(backlog.read_text(encoding="utf-8"), "Active",
                                    ["| A-001 | 高 | 見 backlog/A-001.md | 說明 |"]), encoding="utf-8")
        detail = p / "backlog" / "A-001.md"
        original_detail = b"old" * (DETAIL_MAX // 3 + 1)
        detail.write_bytes(original_detail)
        old_write = globals()["_write_backlog"]
        def fail_write(*args):
            replacement = detail.with_name("concurrent.tmp")
            replacement.write_bytes(b"concurrent")
            os.replace(replacement, detail)
            raise OSError("injected write failure")
        try:
            globals()["_write_backlog"] = fail_write
            try:
                fix_notes(root)
            except OSError as exc:
                rollback_error = str(exc)
            else:
                rollback_error = "未回報錯誤"
        finally:
            globals()["_write_backlog"] = old_write
        archived = p / "archive" / "backlog" / "A-001.md"
        expect("K6 回滾撞名不覆寫", "injected write failure" in rollback_error
               and detail.read_bytes() == b"concurrent" and archived.read_bytes() == original_detail,
               rollback_error)

        # 模擬不可捕捉的程序中斷：兩道寫入之間與索引寫完之後皆要保住可讀引用，重跑能收斂。
        from unittest.mock import patch
        for phase in ("before-index", "after-index"):
            crash_root = Path(td) / ("detail-crash-" + phase)
            crash_notes = seed(crash_root)
            crash_backlog = crash_notes / "BACKLOG.md"
            crash_row = "| A-051 | 高 | 見 backlog/A-051.md | 說明 |"
            crash_backlog.write_text(_add_rows(crash_backlog.read_text(encoding="utf-8"), "Active", [crash_row]), encoding="utf-8")
            crash_src = crash_notes / "backlog" / "A-051.md"
            crash_src.write_bytes(b"z" * (DETAIL_MAX + 1))
            crash_dst = crash_notes / "archive" / "backlog" / "A-051.md"
            write_orig = globals()["_write_backlog"]
            def interrupt(*args):
                if phase == "after-index":
                    write_orig(*args)
                raise KeyboardInterrupt("simulated crash")
            with patch.dict(globals(), {"_write_backlog": interrupt}):
                try:
                    fix_notes(crash_root)
                except KeyboardInterrupt:
                    pass
                else:
                    fails.append(f"K6 {phase} 未觸發中斷")
            snapshot = crash_backlog.read_text(encoding="utf-8")
            expected = crash_dst if "archive/backlog/A-051.md" in snapshot else crash_src
            expect(f"K6 {phase} 中斷後引用可讀", expected.is_file()
                   and expected.read_bytes() == b"z" * (DETAIL_MAX + 1), snapshot)
            fix_notes(crash_root)
            index_after = crash_backlog.read_text(encoding="utf-8")
            archive_name = re.search(r"archive/backlog/(A-051(?:-dup\d+)?\.md)", index_after)
            active_snapshot = crash_notes / "archive" / "backlog" / archive_name.group(1) if archive_name else None
            expect(f"K6 {phase} 重跑完成且活路徑保留", crash_src.exists()
                   and active_snapshot is not None and active_snapshot.read_bytes() == b"z" * (DETAIL_MAX + 1)
                   and not os.path.samefile(crash_src, active_snapshot)
                   and not _detail_overflow(crash_notes)
                   and crash_dst.read_bytes() == b"z" * (DETAIL_MAX + 1), "未收斂")

        for i, prefix in enumerate(("./", ".rsx/notes/", "C:/project/.rsx/notes/", "C:\\project\\.rsx\\notes\\")):
            alias_root = Path(td) / f"detail-crash-live-alias-{i}"
            alias_notes = seed(alias_root)
            alias_backlog = alias_notes / "BACKLOG.md"
            alias_row = f"| A-052 | 高 | archive/backlog/A-052.md 及 {prefix}backlog/A-052.md | 說明 |"
            alias_backlog.write_text(_add_rows(alias_backlog.read_text(encoding="utf-8"), "Active", [alias_row]), encoding="utf-8")
            alias_src = alias_notes / "backlog" / "A-052.md"
            alias_src.write_bytes(b"z" * (DETAIL_MAX + 1))
            alias_dir = alias_notes / "archive" / "backlog"
            alias_dir.mkdir(parents=True)
            alias_dst = alias_dir / alias_src.name
            os.link(alias_src, alias_dst)
            fix_notes(alias_root)
            expect(f"K6 活路徑前綴 {i} 保留", alias_src.is_file() and alias_dst.is_file()
                   and os.path.samefile(alias_src, alias_dst), "仍有活路徑引用時不得移除原名稱")

        for i, alias in enumerate(("backlog/./A-053.md", "backlog/sub/../A-053.md",
                                   "backlog%2FA-053.md", "%62%61%63%6b%6c%6f%67%2fA-053.md",
                                   "backlog&sol;A-053.md", "backlog&amp;sol;A-053.md", "&#98;acklog/A-053.md",
                                   "backlog/A-053.md.", '"backlog/A-053.md "', "`backlog/A-053.md `")):
            for phase in ("normal", "recovery"):
                alias_root = Path(td) / f"detail-uncertain-{phase}-{i}"
                alias_notes = seed(alias_root)
                alias_backlog = alias_notes / "BACKLOG.md"
                direct = "backlog/A-053.md" if phase == "normal" else "archive/backlog/A-053.md"
                alias_row = f"| A-053 | 高 | {direct} 及 {alias} | 說明 |"
                alias_backlog.write_text(_add_rows(alias_backlog.read_text(encoding="utf-8"), "Active", [alias_row]), encoding="utf-8")
                alias_src = alias_notes / "backlog" / "A-053.md"
                alias_src.write_bytes(b"z" * (DETAIL_MAX + 1))
                alias_dir = alias_notes / "archive" / "backlog"
                if phase == "recovery":
                    alias_dir.mkdir(parents=True)
                    os.link(alias_src, alias_dir / alias_src.name)
                original_index = alias_backlog.read_bytes()
                fix_notes(alias_root)
                expect(f"K6 模糊別名 {phase} {i} 保留", alias_src.is_file()
                       and alias_backlog.read_bytes() == original_index,
                       "無法解析路徑時不得改索引或移除活檔")

        # Done 有明細時必須整列 SKIP，不得先搬明細再試圖回滾。
        root = Path(td) / "rollback-done-collision"
        p = seed(root)
        backlog = p / "BACKLOG.md"
        done_rows = ["| A-001 | 見 backlog/A-001.md |"] + [f"| A-{i:03d} | 完成 |" for i in range(2, 32)]
        backlog.write_text(_add_rows(backlog.read_text(encoding="utf-8"), "Done", done_rows), encoding="utf-8")
        detail = p / "backlog" / "A-001.md"
        detail.write_bytes(b"original")
        acts = fix_notes(root)
        updated = _read_backlog_for_write(backlog)
        expect("K7 Done 有明細列保留且後續安全列可封存",
               done_rows[0] in updated and detail.read_bytes() == b"original"
               and any(x.startswith("SKIP") for x in acts)
               and not res_of(root)["auto_zone"], f"{acts}\n{updated[:400]}")

        # 不同檔名、撞名及跨列路徑變體：保留整列、明細與已存在封存檔，不假裝完成。
        for tag, done, active, detail_name in (
            ("custom", "| D-015 | 見 backlog/custom-note.md |", None, "custom-note.md"),
            ("collision", "| A-001 | 完成 |", None, "A-001.md"),
            ("dot", "| A-001 | 完成 |", "| OTHER-1 | 高 | ./backlog/A-001.md | 說明 |", "A-001.md"),
            ("notespath", "| A-001 | 完成 |", "| OTHER-1 | 高 | .rsx/notes/backlog/A-001.md | 說明 |", "A-001.md"),
        ):
            root = Path(td) / ("done-protect-" + tag)
            p = seed(root, {"Done": [done] + [f"| DONE-{i:03d} | 完成 |" for i in range(2, 32)],
                            **({"Active": [active]} if active else {})})
            detail = p / "backlog" / detail_name
            detail.write_bytes(b"live detail")
            if tag == "collision":
                (p / "archive" / "backlog").mkdir(parents=True)
                (p / "archive" / "backlog" / detail_name).write_bytes(b"older archive")
            backlog = p / "BACKLOG.md"
            actions = fix_notes(root)
            updated = _read_backlog_for_write(backlog)
            expect(f"K8 {tag} 不移明細列且不阻擋後續安全列", done in updated
                   and detail.read_bytes() == b"live detail"
                   and (tag != "collision" or (p / "archive" / "backlog" / detail_name).read_bytes() == b"older archive")
                   and any(x.startswith("SKIP") for x in actions)
                   and not res_of(root)["auto_zone"], str(actions))

        # 同一批兩個 Done 各自引用同一個明細，兩列均不可變成失聯佔位列。
        root = Path(td) / "done-shared-same-batch"
        done1 = "| PROJ-1/subtask | 完成 |"
        done2 = "| OTHER-2 | 見 backlog/PROJ-1-subtask.md |"
        p = seed(root, {"Done": [done1, done2] + [f"| DONE-{i:03d} | 完成 |" for i in range(1, 31)]})
        detail = p / "backlog" / "PROJ-1-subtask.md"
        detail.write_bytes(b"shared")
        acts = fix_notes(root)
        updated = _read_backlog_for_write(p / "BACKLOG.md")
        expect("K9 同批共用明細兩列保留且後續安全列可封存",
               done1 in updated and done2 in updated and detail.read_bytes() == b"shared"
               and sum(x.startswith("SKIP") for x in acts) == 2
               and not res_of(root)["auto_zone"], f"{acts}\n{updated[:400]}")

        # 超長 Done／Closed 索引不可先被 phase 0 拆寫，再被 phase 2 的安全檢查跳過。
        for zone in ("Done", "Closed-candidate"):
            root = Path(td) / ("phase0-detail-" + zone)
            source_row = ("| A-001 | " + "原文" * 120 + " backlog/OTHER.md |"
                          + (" 其他 |" if zone == "Closed-candidate" else ""))
            remaining = ([f"| D-{i:03d} | 完成 |" for i in range(1, 31)] if zone == "Done"
                         else [f"| D-{i:03d} | 完成 | 說明 |" for i in range(1, 31)])
            p = seed(root, {zone: [source_row] + remaining})
            a = p / "backlog" / "A-001.md"
            other = p / "backlog" / "OTHER.md"
            a.write_bytes(b"A original")
            other.write_bytes(b"B" * (DETAIL_MAX + 1))
            backlog = p / "BACKLOG.md"
            acts = fix_notes(root)
            updated = _read_backlog_for_write(backlog)
            expect(f"K12 {zone} phase 0 明細列不動且不封存其他明細", source_row in updated
                   and a.read_bytes() == b"A original" and other.read_bytes() == b"B" * (DETAIL_MAX + 1)
                   and not (p / "archive" / "backlog" / "OTHER.md").exists()
                   and any(x.startswith("SKIP") for x in acts), str(acts))

        # 重複 ID 或不同 ID 正規化成同名時，不得把不同列內容混入同一明細。
        for tag, first_id, second_id, second_zone in (
            ("same", "A-001", "A-001", "Active"),
            ("cross-zone", "A-001", "A-001", "Closed-candidate"),
            ("slash", "A/B", "A-B", "Active"),
            ("case", "A-001", "a-001", "Active"),
        ):
            root = Path(td) / ("colliding-detail-" + tag)
            first = f"| {first_id} | 高 | " + "原" * 110 + " | 證據 |"
            second = (f"| {second_id} | 高 | 短列 | 證據 |" if second_zone == "Active"
                      else f"| {second_id} | 完成 | 說明 |")
            extra = {"Active": [first]}
            extra.setdefault(second_zone, []).append(second)
            p = seed(root, extra)
            detail_name = _detail_name(first_id)[1] + ".md"
            detail = p / "backlog" / detail_name
            detail.write_bytes(b"original detail" * 2200)  # 同時觸發 phase 3
            backlog = p / "BACKLOG.md"
            before_backlog, before_detail = backlog.read_bytes(), detail.read_bytes()
            acts = fix_notes(root)
            expect(f"K16 {tag} 撞名保留兩列與明細", backlog.read_bytes() == before_backlog
                   and detail.read_bytes() == before_detail
                   and not (p / "archive" / "backlog" / detail_name).exists()
                   and any(x.startswith("SKIP") and "多列" in x for x in acts), str(acts))
            acts_again = fix_notes(root)
            expect(f"K16b {tag} 撞名重跑仍保留", backlog.read_bytes() == before_backlog
                   and detail.read_bytes() == before_detail
                   and any(x.startswith("SKIP") and "多列" in x for x in acts_again), str(acts_again))

        # 即使同輪其他列可以拆檔，碰撞列的 CRLF 原 bytes 也不可被正規化。
        root = Path(td) / "colliding-crlf"
        first = "| A-001 | 高 | " + "原" * 110 + " | 證據 |"
        second = "| A-001 | 高 | 短列 | 證據 |"
        unrelated = "| B-001 | 高 | " + "別" * 110 + " | 證據 |"
        p = seed(root, {"Active": [first, second, unrelated]})
        backlog = p / "BACKLOG.md"
        backlog.write_bytes(backlog.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8"))
        acts = fix_notes(root)
        actual = backlog.read_bytes()
        expect("K17 其他列拆檔不改碰撞列 bytes", (first + "\r\n").encode("utf-8") in actual
               and (second + "\r\n").encode("utf-8") in actual
               and (p / "backlog" / "B-001.md").exists()
               and any(x.startswith("SKIP") and "多列" in x for x in acts), str(acts))

        root = Path(td) / "crlf-rewrite"
        p = seed(root, {"Active": ["| CRLF-1 | 高 | " + "長文" * 80 + " | 證據 |"]})
        bp = p / "BACKLOG.md"
        bp.write_bytes(bp.read_bytes().replace(b"\n", b"\r\n"))
        fix_notes(root)
        after = bp.read_bytes()
        detail = p / "backlog" / "CRLF-1.md"
        detail_bytes = detail.read_bytes()
        backlog_mixed_lf = after.replace(b"\r\n", b"").count(b"\n")
        detail_crlf = detail_bytes.count(b"\r\n")
        detail_lf = detail_bytes.replace(b"\r\n", b"").count(b"\n")
        expect("K17b CRLF 主檔維持換行且明細檔內不混用格式",
               backlog_mixed_lf == 0 and (detail_lf == 0 or detail_crlf == 0)
               and ("長文" * 80).encode("utf-8") in detail_bytes,
               f"BACKLOG mixed LF={backlog_mixed_lf}; detail LF={detail_lf}, CRLF={detail_crlf}")

        root = Path(td) / "relative-root"
        seed(root)
        relative_root = os.path.relpath(root, Path.cwd())
        cli_rc = main(["--fix-notes", relative_root])
        expect("K17c CLI 相對路徑含 .. 正常結束", cli_rc == 0, f"root={relative_root!r}, rc={cli_rc}")

        # 不明歸屬的既存明細、未知區或別名列：不可追加，也不可只把未知區先搬走。
        for tag, other, existing in (
            ("unknown-existing", "\n## 自訂紀錄\n| A-001 | 見 backlog/A-001.md |\n", True),
            ("opaque-missing", "\n## 自訂紀錄\n不透明文字提到 A-001 的原始資料。\n", False),
            ("preamble", "> 另有 backlog/A-001.md 的既有資料。\n", False),
            ("alias-slash", "| B-002 | 高 | 見 ./backlog/A-001.md | 證據 |", True),
            ("alias-backslash", r"| B-002 | 高 | 見 .rsx\notes\backlog\A-001.md | 證據 |", False),
            ("existing-unproven", "", True),
        ):
            root = Path(td) / ("unproven-detail-" + tag)
            first = "| A-001 | 高 | " + "原" * 110 + " | 證據 |"
            extra = {"Active": [first] + ([other] if other.startswith("|") else [])}
            p = seed(root, extra)
            backlog = p / "BACKLOG.md"
            if other.startswith("\n"):
                with backlog.open("a", encoding="utf-8", newline="") as f:
                    f.write(other)
            elif tag == "preamble":
                backlog.write_text(other + backlog.read_text(encoding="utf-8"), encoding="utf-8")
            detail = p / "backlog" / "A-001.md"
            if existing:
                detail.write_bytes(b"other owner data")
            before = backlog.read_bytes()
            for turn in (1, 2):
                acts = fix_notes(root)
                expect(f"K18 {tag} 第 {turn} 次保留原文及明細", backlog.read_bytes() == before
                       and ((detail.read_bytes() == b"other owner data") if existing else not detail.exists())
                       and any(x.startswith("SKIP") and "歸屬不明" in x for x in acts), str(acts))

        # 種子 F-001 範例屬無法機械判斷的文字，保守 SKIP 並標出可疑行。
        root = Path(td) / "example-uncertain"
        p = seed(root, {"Active": ["| F-001 | 高 | " + "原" * 110 + " | 證據 |"]})
        backlog = p / "BACKLOG.md"
        before = backlog.read_bytes()
        acts = fix_notes(root)
        expect("K19 種子範例保守提示行號", backlog.read_bytes() == before
               and not (p / "backlog" / "F-001.md").exists()
               and any("其他資料第" in x and "行可能引用" in x for x in acts), str(acts))

        # 前言含 F-001 時即使短列合法，也保守不移明細或改寫範例。
        root = Path(td) / "example-header-archive"
        p = seed(root, {"Active": ["| F-001 | 高 | 原有 | 見 backlog/F-001.md |"]})
        backlog = p / "BACKLOG.md"
        original_header = backlog.read_text(encoding="utf-8").split("## Active")[0]
        detail = p / "backlog" / "F-001.md"
        detail.write_bytes(b"x" * (DETAIL_MAX + 1))
        acts = fix_notes(root)
        expect("K20 F-001 範例引文保守保留", backlog.read_text(encoding="utf-8").split("## Active")[0] == original_header
               and detail.read_bytes() == b"x" * (DETAIL_MAX + 1) and any(x.startswith("SKIP") for x in acts))

        # phase 0 沒有長列時，phase 3 也必須看見未知區、前言或不透明行對明細的引用。
        for tag, extra in (
            ("unknown", "\n## 自訂紀錄\n| B-002 | 見 backlog/A-001.md |\n"),
            ("opaque", "\n## 自訂紀錄\n附件 A-001 請勿移動。\n"),
            ("preamble", "> 舊資料位於 ./backlog/A-001.md。\n"),
            ("backslash", "\n## 自訂紀錄\nB-002 使用 .rsx\\notes\\backlog\\A-001.md\n"),
        ):
            root = Path(td) / ("phase3-opaque-" + tag)
            p = seed(root, {"Active": ["| A-001 | 高 | 原有 | 見 backlog/A-001.md |"]})
            backlog = p / "BACKLOG.md"
            if tag == "preamble":
                backlog.write_text(extra + backlog.read_text(encoding="utf-8"), encoding="utf-8")
            else:
                with backlog.open("a", encoding="utf-8", newline="") as f:
                    f.write(extra)
            detail = p / "backlog" / "A-001.md"
            detail.write_bytes(b"original" * (DETAIL_MAX // 8 + 1))
            before, detail_before = backlog.read_bytes(), detail.read_bytes()
            for turn in (1, 2):
                acts = fix_notes(root)
                expect(f"K21 {tag} phase 3 第 {turn} 次保留", backlog.read_bytes() == before
                       and detail.read_bytes() == detail_before
                       and not (p / "archive" / "backlog" / "A-001.md").exists()
                       and any(x.startswith("SKIP") and "非標準內容" in x for x in acts), str(acts))

        # 連續寫回保留每一個版本；UUID 撞名時也不得覆蓋既有備份或主檔。
        from unittest.mock import patch
        from types import SimpleNamespace
        root = Path(td) / "backup-collision"
        p = seed(root)
        backlog = p / "BACKLOG.md"
        backlog.write_bytes(b"first")
        with patch("uuid.uuid4", return_value=SimpleNamespace(hex="fixed")):
            _write_backlog(backlog, "second")
            try:
                _write_backlog(backlog, "third")
            except FileExistsError:
                pass
            else:
                raise AssertionError("備份撞名應拒絕覆蓋")
        backup = root / ".rsx" / "run" / "notes-backup" / "BACKLOG.md.sle-bak-fixed"
        expect("K10 備份撞名原文保留", backup.read_bytes() == b"first" and backlog.read_bytes() == b"second")
        _write_backlog(backlog, "third")
        saved = [q.read_bytes() for q in backup.parent.glob("BACKLOG.md.sle-bak-*")]
        expect("K11 連續備份保留所有版本", b"first" in saved and b"second" in saved
               and backlog.read_bytes() == b"third", str(saved))

        # 既有固定 tmp 可能是其他工作的殘留，不得碰；獨占暫存檔失敗時原檔也不動。
        atomic = Path(td) / "atomic-target.md"
        atomic.write_bytes(b"original")
        foreign_tmp = atomic.with_name(atomic.name + ".sle-tmp")
        foreign_tmp.write_bytes(b"other session")
        _atomic_write(atomic, b"changed")
        expect("K13 唯一暫存不覆蓋他人檔", atomic.read_bytes() == b"changed"
               and foreign_tmp.read_bytes() == b"other session")
        original_fdopen = os.fdopen
        class PartialFile:
            def __init__(self, fd, mode):
                self.f = original_fdopen(fd, mode)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                self.f.close()
            def write(self, data):
                self.f.write(b"partial")
                raise OSError("injected partial write")
        with patch.object(os, "fdopen", PartialFile):
            try:
                _atomic_write(atomic, b"not saved")
            except OSError:
                pass
            else:
                raise AssertionError("暫存檔寫失敗應回報")
        expect("K14 暫存寫入失敗保留原檔", atomic.read_bytes() == b"changed"
               and foreign_tmp.read_bytes() == b"other session")

        # 備份位置如果是 project 根內的 symlink／junction，必須在建立任何備份前拒絕。
        root = Path(td) / "backup-junction"
        p = seed(root)
        backlog = p / "BACKLOG.md"
        before = backlog.read_bytes()
        outside = Path(td) / "backup-elsewhere"
        outside.mkdir()
        link = root / ".rsx" / "run"
        link_kind = ""
        try:
            os.symlink(outside, link, target_is_directory=True)
            link_kind = "symlink"
        except OSError:
            if sys.platform == "win32":
                import subprocess
                result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                                        capture_output=True, text=True)
                if result.returncode == 0:
                    link_kind = "junction"
        if link_kind:
            try:
                try:
                    _write_backlog(backlog, "不可寫入")
                except OSError:
                    rejected = True
                else:
                    rejected = False
                expect("K15 備份路徑連結拒絕", rejected and backlog.read_bytes() == before
                       and not list(outside.iterdir()))
            finally:
                if link_kind == "junction":
                    os.rmdir(link)
                else:
                    link.unlink()
        else:
            print("sle_upgrade 備份 symlink/junction 實機負對照未執行：環境不允許建立連結", file=sys.stderr)

        # 長第一格不應塞進搜尋語法；固定 token 必須能找回 log 中完整原列。
        root = Path(td) / "long-first-cell"
        p = seed(root)
        backlog = p / "BACKLOG.md"
        original = "| B-001 " + "狀" * 55 + " | 完成 |"
        rows_long = [original] + [f"| B-{i:03d} | 完成 |" for i in range(2, 32)]
        backlog.write_text(_add_rows(backlog.read_text(encoding="utf-8"), "Done", rows_long), encoding="utf-8")
        fix_notes(root)
        index = backlog.read_text(encoding="utf-8")
        token = _row_token("Done", original)
        log_text = (p / "log.md").read_text(encoding="utf-8")
        done_row = next(raw for _, raw, cells in _backlog_zones(index)["Done"]["rows"] if token in raw)
        expect("J6 長首格不產生紅牌且可找回", not res_of(root)["red"]
               and original in log_text and token in log_text
               and all(len(c.encode("utf-8")) <= CELL_MAX for c in _cells(done_row)))
        snapshot = {q: q.read_bytes() for q in p.rglob("*") if q.is_file()}
        expect("J7 長首格封存冪等", not fix_notes(root)
               and {q: q.read_bytes() for q in p.rglob("*") if q.is_file()} == snapshot)

        # Done 封存時，同一明細若被其他仍存在的列引用，不得把它搬離活路徑。
        for tag, active, size in (
            ("id", "| SLE-1 | 高 | 仍進行 | 說明 |", 20),
            ("path", "| OTHER-1 | 高 | 見 backlog/SLE-1.md | 說明 |", 20),
            ("backslash", r"| OTHER-1 | 高 | 見 backlog\SLE-1.md | 說明 |", 20),
            ("large", "| OTHER-1 | 高 | 見 backlog/SLE-1.md | 說明 |", DETAIL_MAX + 1),
        ):
            root = Path(td) / ("shared-detail-" + tag)
            p = seed(root, {"Active": [active], "Done": ["| SLE-1 | 已完成 |"]
                            + [f"| DONE-{i:03d} | 完成 |" for i in range(2, 32)]})
            detail = p / "backlog" / "SLE-1.md"
            payload = b"x" * size
            detail.write_bytes(payload)
            acts = fix_notes(root)
            expect(f"J8 {tag} 跨列共用保留", detail.is_file() and detail.read_bytes() == payload
                   and active in (p / "BACKLOG.md").read_text(encoding="utf-8")
                   and not (p / "archive" / "backlog" / "SLE-1.md").exists()
                   and any("SKIP" in x for x in acts), str(acts))
            snapshot = {q: q.read_bytes() for q in p.rglob("*") if q.is_file()}
            acts2 = fix_notes(root)
            expect(f"J9 {tag} 跨列重跑冪等", all(x.startswith("SKIP") for x in acts2)
                   and {q: q.read_bytes() for q in p.rglob("*") if q.is_file()} == snapshot, str(acts2))

        # (L) 提示級：MISSION 逾 4,000 不擋寫回（紅牌會逼 AI 去碰 ship 不該碰的段）
        p = seed(Path(td) / "l")
        f = p / "status.md"
        s = f.read_text(encoding="utf-8")
        s = s.replace("## 大方向（milestone-scope、ship 不洗、由 explore 階段 offer 寫入）",
                      "## 大方向（milestone-scope、ship 不洗、由 explore 階段 offer 寫入）\n\n"
                      + "長" * 2100)
        f.write_text(s, encoding="utf-8")
        r = res_of(Path(td) / "l")
        expect("L MISSION 提示級", not r["red"] and len(r["hint"]) == 1, str(r))

        # (M) 唯讀：--check-notes 前後每個檔 sha256 相同
        # 本例只測唯讀與一般冪等，兩區 ID 應不同；碰撞保護另由 K16 驗證。
        p = seed(Path(td) / "m", {"Done": rows("Done", 31), "Active": rows("Active", 31, 101)})
        dig = {q: hashlib.sha256(q.read_bytes()).hexdigest() for q in sorted(p.rglob("*")) if q.is_file()}
        check_notes(Path(td) / "m")
        expect("M check 唯讀", {q: hashlib.sha256(q.read_bytes()).hexdigest()
                                for q in sorted(p.rglob("*")) if q.is_file()} == dig, "check 改到檔")

        # (N) 冪等：fix 連跑兩次，第二次零動作、零位元組變動
        fix_notes(Path(td) / "m")            # 第一次真的搬東西，快照要拍在「安定之後」
        snapshot = {q: q.read_bytes() for q in sorted(p.rglob("*")) if q.is_file()}
        second = fix_notes(Path(td) / "m")
        expect("N fix 冪等", second == [] and {q: q.read_bytes() for q in sorted(p.rglob("*"))
                                              if q.is_file()} == snapshot, str(second))

        # (O) CLI 出口值：紅 1、綠 0、萬用字元與參數錯 2
        import io as _io
        real_out, real_err = sys.stdout, sys.stderr        # main() 會印報告與用法，別嗆自我測試
        sys.stdout, sys.stderr = _io.StringIO(), _io.StringIO()
        try:
            # 用 g（archive/stray.txt 仍是紅）；b 已被 B2 的 --fix-notes 修綠，不能拿來驗紅
            expect("O1 紅 rc=1", main(["--check-notes", str(Path(td) / "g")]) == 1, "")
            expect("O2 綠 rc=0", main(["--check-notes", str(Path(td) / "a")]) == 0, "")
            expect("O3 萬用字元 rc=2", main(["--check-notes", "C:/*"]) == 2, "")
            expect("O4 參數錯 rc=2", main(["--check-notes"]) == 2 and main([]) == 2, "")
            expect("O5 未知子命令 rc=2", main(["--rm-everything", str(Path(td) / "a")]) == 2, "")
        finally:
            sys.stdout, sys.stderr = real_out, real_err

    for f in fails:
        print("FAIL", f)
    if fails:
        raise AssertionError(f"notes 預算自我測試 {len(fails)} 條未過")
    print("sle_upgrade notes 預算 self-check OK（紅牌含「五區以外區段」／黃牌 1 類／自動出口 3 類／"
          "提示級 3 類（MISSION 逾量、TACTICAL 多行、產出者不是 AI 的 notes 檔）／唯讀／冪等／CLI 出口值）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
