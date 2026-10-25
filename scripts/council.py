#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""council.py — sle 雙臂對抗審查（harden v2）。

兩個原則同時補：**觀察**（codex --json streaming + live tee + 60s 報告卡 + structured
trace）+ **韌性**（Popen 並行 reader thread 防死鎖 + 60s 0 event 早夭 + rate-limit
自動 retry 一次 + gemini prompt 長度預檢防 ARG_MAX + size cap 防 trace 撐爆）。

## CLI 調用
- 執行檔解析（harden-council-arm-binary-resolution）：codex/gemini(agy)/claude/pwsh 一律經
  `_resolve_trusted_binary(name, env_path=None)`——已知 shim/安裝路徑候選優先命中；未命中才
  對過濾後的 PATH 子集呼叫 `shutil.which`，不對完整 PATH 做無界掃描。
- codex：`codex exec [SLE_CODEX_* overrides] --json --skip-git-repo-check -` 吃 stdin。
  已知候選是 `~/.local/shims/codex.exe`，仍是 Headroom shim；不要改成 real binary 絕對路徑，
  否則會繞過 Headroom required-mode。
  Popen + 兩條 daemon thread
  各讀 stdout/stderr 並行 drain（**stderr 不可不讀**：E-2 實證會死鎖 ≥ 2 分鐘+；
  `proc.wait()` 後 SHALL `thread.join()` 防 race condition 切斷尾巴 events）。
  verdict text = join 所有 `item.completed` 含 `item.text` 的 events（不挑 item.type、
  forward-compat reasoning / thinking 等）。token usage 從 `turn.completed.usage` 取；
  `turn.failed`（取代 turn.completed 的官方失敗信號）標 `result.turn_failed`，歸入
  `_has_known_failure_marker`，分類鏈視同錯誤哨兵 → EXIT_UNAVAILABLE。
- gemini：`agy --output-format stream-json -p <prompt>` via stdlib
  `subprocess.Popen`。JSONL events 即時 tee 到 live log、`result.response` 作 verdict。
  不傳 `--print-timeout`（agy 預設 0＝等到做完），否則 agy 自己會在固定秒數砍掉還在產出的臂。
- claude：`claude -p --output-format stream-json --verbose --no-session-persistence
  --model sonnet --effort xhigh` 吃 stdin，事件即時 tee 到 live log，
  最後一行 result envelope 作 verdict；owned process lease 保證中止時連子孫一起收回。
  模型與 effort 由 `CLAUDE_ARM_MODEL`／`CLAUDE_ARM_EFFORT` 釘死，不吃駕駛 ~/.claude/settings.json。

## 時間型截斷（2026-09-29 起只剩一種）
三臂都**沒有總時長上限**：只要 live log／stdout 事件在長，就一直跑到做完。唯一的時間型截斷是
閒置看門狗——距最後一次新輸出超過 `SLE_IDLE_TIMEOUT_S` 才判定卡死（exit 7，`[ARM-IDLE: <arm>]`）；
外加 codex／gemini 的啟動早夭（`--early-fail-s`，60 秒內 0 事件）。`--timeout` 與
`SLE_CODEX_TIMEOUT_S`、`SLE_CODEX_MIN_RUNG_S` 已退役：仍接受但不生效，設了會印一行提示。
  **prompt 超 16000 字元預檢**：
  Windows CreateProcess UTF-16 wchar_t 32767 上限 + subprocess escape 1.5-2x 膨脹、
  留 buffer 後 16k 字元為穩定門檻；超過直接 raise _ArmUnavailable、不嘗試 spawn。

## Exit codes
- 0  = ok（verdict ≥ MIN_VERDICT_CHARS 字；muse 呼叫另有輸出保全分支見下）
- 3  = CLI/runtime 不可用（codex/agy missing、prompt 過長、spawn fail、
       transport fail = rc != 0 且 stdout 空、輸出整體命中已知錯誤哨兵、codex 收到
       turn.failed 事件——provider 熔斷等後端路由失敗，rc 仍可能乾淨 0）
- 4  = 已停用（原為總時長逾時；2026-09-29 移除總時長上限後不再產生，碼位保留不重用）
- 5  = weak verdict（rc 0 但 verdict < MIN_VERDICT_CHARS；muse 傳 `--min-chars 0` 免疫）
- 6  = rate-limit（retry 一次仍 match `rate.?limit|429|quota.?exceed`）
- 7  = silent-arm（60s 0 event/chunk 提早 fail，或啟動後閒置超過 `SLE_IDLE_TIMEOUT_S` 停止產出；
       兩者同碼——對呼叫端而言「臂沒東西出來」是同一件事。muse 傳 `--early-fail-s 0` 只關早夭，
       閒置 watchdog 另由 `SLE_IDLE_TIMEOUT_S` 控制、設 0 關閉。三臂都適用；claude 臂閒置中止後
       owned tree 已收回時 `recovery.cleanup=reaped`）
- 8  = PAUSE。包含 owned tree 無法證明已收回的 `orphan_reap_failed`；其餘兩種來源、`phase` 欄位區分：
        `phase == "PAUSE"` 是 Headroom preflight／repair
       或 dispatcher 自身非預期例外判定的「換模型也沒用」；`phase != "PAUSE"`（多半停在
       `IN_FLIGHT`）是已派工但沒命中任何已知失敗標記的未分類異常，codex 臂會依階梯換下
       一級（design add-codex-model-ladder D3）。健康探針豁免與換級判定共用同一個
       `phase` 判準，見 `_should_advance_rung`。

## Codex 臂模型降級階梯
自動階梯固定為 `gpt-6-luna:xhigh → gpt-5.6-terra:xhigh`（`max` = gpt-6-luna 支援的最高 reasoning
effort）。第一級命中可換級失敗類別（exit
3／6／7；exit 5 僅 verdict 為空；exit 8 僅 `phase != "PAUSE"`）就一定嘗試 Terra——沒有時間預算，
不會因「第一級跑太久」而跳過第二級。`SLE_CODEX_MODEL` 是使用者明確的單模型 pin，會停用自動階梯且不被改寫。

## env vars（README 有小表）
- SLE_EARLY_FAIL_S=60        60s 早夭門檻；設 0 關閉（CLI `--early-fail-s` 優先覆寫）
- SLE_RATE_LIMIT_RETRY_S=30  rate-limit 偵測到 sleep 多久 retry；設 0 關 retry
- SLE_COUNCIL_TRACE=1        structured trace 開關；設 0 為隱私逃生口（trace 可能含 prompt 回顯）
- SLE_GEMINI_PROMPT_LIMIT=16000  gemini prompt 字元數預檢（agy argv 物理上限、muse 不放寬）
- SLE_GEMINI_MODEL=""           agy 模型 pin；非空時顯式傳入 --model，避開預設模型初始化失敗
- SLE_PROMPT_LIMIT=8000      prompt-file 字元數 gate（CLI `--prompt-limit` 優先覆寫、--command muse 自動關閉）
- SLE_IDLE_TIMEOUT_S=600     距最後一次新輸出多久判定臂閒置卡死（exit 7），三臂都適用；這是唯一的
                             時間型截斷。設 0 關閉＝完全不截斷、一直等到臂自己結束
- SLE_HEALTH_PROBE_CMD=""    臂失敗（exit ≥ 3）時執行的健康探針指令；預設未設＝完全不執行、
                             MUST NOT 假設任何機器特有工具；必須是可直接執行的指令，不能是 shell 函式或 alias
                             不支援帶空格的引號化參數值（如 --config="a b"）；整個路徑加引號可以。
- SLE_HEALTH_PROBE_TIMEOUT_S=10  健康探針執行逾時
- SLE_CODEX_MODEL=""             Codex 臂單一模型 pin；非空時停用 SLE_CODEX_MODEL_LADDER，只跑
                                 該模型一次，僅供單獨驗證特定模型時臨時使用、MUST NOT 常駐
- SLE_CODEX_REASONING_EFFORT=""  Codex 臂 model_reasoning_effort override（未走階梯時）；
                                 pin 生效時／階梯某級未寫 effort 時的回退值；例 xhigh
- SLE_CODEX_PROFILE=""           Codex 臂 --profile override；空字串＝不傳
- SLE_CODEX_MODEL_LADDER=""      已退役；非空值會被忽略並提示。自動階梯固定 Luna/xhigh → Terra/xhigh
- SLE_CODEX_TIMEOUT_S／SLE_CODEX_MIN_RUNG_S  已退役（2026-09-29，總時長上限與階梯預算一起移除）；
                                 設了會印 `[TIMEOUT-DEPRECATED]` 提示後忽略
- SLE_CLAUDE_ARM_API_KEY=""      claude 臂改吃訂閱附的 Claude Platform API 額度（見 `_claude_arm_api_key`）：
                                 設了才注入 `ANTHROPIC_API_KEY`、把 shim 從 PATH 與已知候選摘掉、跳過 claude 的
                                 Headroom 預檢。env 查無會回查 User 層註冊表（桌面 app 繼承不到 User 層 env）；
                                 設成**空字串**是明言關掉、不回查。未設時走訂閱 OAuth（argv 不變，只差錢包與 PATH）
- SLE_HEADROOM_ROUTE_SSOT=""     Headroom route 的 PowerShell SSOT 絕對路徑；設定時
                                 `run_arm` 在階梯迴圈外執行一次 preflight（`_preflight_arm`／
                                 `_repair_headroom`）確認/修復 codex／claude 臂的 Headroom port
                                 健康，判定失敗回 EXIT_PAUSE（`phase == "PAUSE"`，不觸發階梯換級
                                 也不觸發健康探針）；未設定時完全不執行、行為與階梯導入前相同

## --command（caller identity；muse 由 add-muse-command 加）
`review` / `drift_hunt`（預設 `review`，向後相容，不影響既有 live/trace 檔名）/ `muse`。
`--command muse` 時自動等同 `--prompt-limit 0 --min-chars 0 --early-fail-s 0`（呼叫端顯式傳值仍優先）——
muse 是發想（會呼叫工具深挖、輸出可能精煉），三個 review 專用機制（8000 字 prompt gate / 60s 早夭 /
weak verdict）對它不適配（時間上只剩 idle watchdog 一道閘門）。`--command` != `review` 時 live/trace 檔名帶 command 前綴防並行覆蓋；
`log.<arm>.jsonl` 每筆 rec 一律含 `command` 欄位（含 default review），供 `--merge-log`（見下）
合併 per-arm log 時按 `command` 過濾、避免並行時誤併 muse 的行。
muse 專屬輸出保全（run_arm 內 `if COMMAND == "muse"` 分支，不影響 review/drift 的 default 行為）：
非 0 退出碼但有輸出 → 不轉 weak。閒置中止（exit 7）不保全。

## --merge-log（cut-prompt-duplication-and-grill-explore）
把 per-arm log（`log.codex.jsonl`/`log.gemini.jsonl`/`log.claude.jsonl`）合併進 master
`log.jsonl`，程式碼原生實作（固定枚舉三個 arm 名、不用 glob；跳過 `command=="muse"` 的行；
以 `ts` 去重；per-arm 檔或 master 檔不存在時視為 0 行/空集合，不 crash）。取代原本由
skills/review/SKILL.md 教 AI 手動讀寫組 JSON 的做法。`--merge-log` 只需 `--cwd`，不需要
`--command`/`--change`——合併邏輯只看每筆記錄自帶的 `command` 欄位，不需要知道 caller 是誰。

## 用法
    python council.py --arm codex  --prompt-file PROMPT.md [--cwd DIR]
    python council.py --arm gemini --prompt-file PROMPT.md [--cwd DIR]
    python council.py --arm codex  --prompt-file MUSE.md --command muse
    python council.py --merge-log [--cwd DIR]
    python council.py --self-check

主代理在 skills/{review,drift-hunt,muse,autopilot}/SKILL.md 內派發（autopilot 為決策諮詢、沿用 --command review，已知限制＝trace 身分與一般 review 混用）；雙臂並行用 background Bash + TaskOutput
block=true 收尾（ADR-01）；mid-run 用 TaskOutput block=false 看 .rsx/run/council/live.<arm>.log。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import contextlib
import locale
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

# ---- Constants ----
MIN_VERDICT_CHARS = 50
TRACE_CAP_BYTES = 1024 * 1024
# 審查輸出的 verdict 行；兩臂寫法不同（`Verdict：**X**`、`**Verdict**：**X**`），中間容忍 8 個符號
VERDICT_LINE_RE = re.compile(r"Verdict\W{0,8}(PROCEED|CONDITIONAL|FAIL)", re.I)
QUESTIONS_LINE_RE = re.compile(r"^[\s#>*\-]*\**本輪題號\**\s*[：:](.*)$", re.M)
LEDGER_QNUM_RE = re.compile(r"題\s*([0-9]+)(?:\s*[-–~至到]\s*([0-9]+))?|第\s*([0-9]+)\s*題")


def _ledger_qnums(text: str) -> list[int]:
    """「題 N」「題 N–M」「第 N 題」；全形先轉半形。check_goal_ledger.py 有同義的一份。"""
    out: set[int] = set()
    for a, b, c in LEDGER_QNUM_RE.findall(unicodedata.normalize("NFKC", text)):
        lo = int(a or c)
        out.update(range(lo, min(int(b) if b else lo, lo + 50) + 1))
    return sorted(out)


def _ledger_fields(prompt: str, verdict_text: str) -> dict:
    """check_goal_ledger.py 審查帳用：prompt 最後一個「本輪題號：」行的題號、輸出的 verdict 原值與有無「已讀證據」段。"""
    heads = QUESTIONS_LINE_RE.findall(prompt)
    m = VERDICT_LINE_RE.search(verdict_text)
    from check_goal_ledger import evidence_ok  # 延遲匯入：判準只住一處，兩邊不會各改各的
    return {"questions": _ledger_qnums(heads[-1]) if heads else [],
            "has_verdict": bool(m), "verdict": m.group(1).upper() if m else None,
            "has_evidence": evidence_ok(verdict_text)}


# 前綴含 `#`：手組 prompt 常寫成 markdown 標題 `## SCAN_ROOTS（...）`（2026-10-25 事故，兩關一起靜默）。
# 分隔符可省：標題寫法用 `（）` 而非 `：` 接說明。宣告與檢查必須認同一種寫法，故兩關共用這一份。
SCAN_ROOTS_LINE_RE = re.compile(r"^[\s>#*\-]*\**SCAN_ROOTS\**\s*[：:=]?\s*(.*)$")
ABS_PATH_RE = re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/][^\s；;，,、。：（）()「」『』【】\[\]<>`'\"’”]+")
BULLET_LINE_RE = re.compile(r"^\s*[-*]\s")


FENCE_LINE_RE = re.compile(r"^\s*(?:```|~~~)")


def _unfenced(lines: list[str]) -> list[str]:
    """把 code fence 內部的行抹成空行（保留索引）。範例區塊裡寫的 `## SCAN_ROOTS` ＋假路徑不是宣告
    （2026-10-25 雙臂實測：只有範例的 prompt 也算已宣告，真的漏宣告時閘門被範例壓掉）。"""
    out, open_fence = [], False
    for ln in lines:
        if FENCE_LINE_RE.match(ln):
            open_fence = not open_fence
            out.append("")
            continue
        out.append("" if open_fence else ln)
    return out


def _scan_roots_chunk(lines: list[str], i: int) -> list[str]:
    """標籤行之後緊接的條列行。跳過空行、遇非條列行才停（2026-10-25 雙臂實測：原本遇空行就 break，
    `## SCAN_ROOTS` 後照 markdown 習慣留一個空行，整段條列就逃過控制字元檢查、也算沒宣告）。"""
    chunk: list[str] = []
    for nxt in lines[i + 1:]:
        if not nxt.strip():
            continue
        if not BULLET_LINE_RE.match(nxt):
            break
        chunk.append(nxt)
    return chunk


def _scan_roots_problems(prompt: str) -> tuple[list[str], list[str]]:
    """prompt 裡 `SCAN_ROOTS：` 那行（與緊接的條列行）→ (控制字元, 不存在的路徑)。
    控制字元＝反斜線在字串裡被吃掉的痕跡（`\\f`、`\\r`、`\\t`…，2026-10-17 事故），擋派發；
    路徑不存在只警告：真實 prompt 的路徑常帶標點、空格、萬用字元，解析不保證準。"""
    ctrl: list[str] = []
    missing: list[str] = []
    lines = _unfenced(re.split(r"\n", prompt))
    for i, line in enumerate(lines):
        m = SCAN_ROOTS_LINE_RE.match(line.rstrip("\r"))
        if not m:
            continue
        chunk = [line] + _scan_roots_chunk(lines, i)
        for c in chunk:
            # Tab 只在夾在路徑字元中間時算（`\tests` 被吃成 TAB）；條列縮排、bullet 後的 Tab 不算
            # 前綴要跟 SCAN_ROOTS_LINE_RE 同一套字元組，否則 `## SCAN_ROOTS:\tC:/x` 的 `## ` 留下，
            # 下一行就清不掉冒號後的排版 Tab，把排版誤判成被吃掉的 \t（2026-10-25 雙臂實測）
            body = re.sub(r"^[\s>#*\-]+", "", c.rstrip("\r"))
            # 「SCAN_ROOTS：」標籤與路徑之間的 Tab 也是排版（`:` 接 `C` 會被上一條誤判成被吃掉的 \t）
            body = re.sub(r"^\**SCAN_ROOTS\**\s*[：:=][ \t]+", "", body, count=1, flags=re.I)
            bad = sorted({repr(ch) for ch in body if ord(ch) < 32 and ch != "\t"}
                         | ({"'\\t'"} if re.search(r"[^\s]\t[A-Za-z0-9_]", body) else set()))
            if bad:
                ctrl.append(f"{c.strip()[:80]!r} 含 {'、'.join(bad)}")
        for p in ABS_PATH_RE.findall(" ".join(chunk)):
            p = p.rstrip(".\\/:")
            base = Path(p.split("*")[0]).parent if "*" in p else Path(p)
            if not base.exists():
                missing.append(p)
    return ctrl, missing


def _scan_roots_declared(prompt: str) -> bool:
    """prompt 有沒有 SCAN_ROOTS 那行**且抓得到至少一條絕對路徑**（連緊接的條列行一起看，取值方式照 _scan_roots_problems）。
    模板被截斷有兩種形態：整段消失、或標籤留著而下面的路徑清單被截掉。兩種守門都等於沒跑——不能靜默當通過。"""
    lines = _unfenced(prompt.splitlines())
    for i, line in enumerate(lines):
        m = SCAN_ROOTS_LINE_RE.match(line.rstrip("\r"))
        if not m:
            continue
        if ABS_PATH_RE.match(m.group(1).lstrip()):
            return True
        # 條列行要**以絕對路徑開頭**才算宣告。只看「下面有沒有出現路徑」會把說明句當宣告
        # （`## SCAN_ROOTS 規範與禁止路徑` ＋ `- 嚴禁越界讀取 C:/Windows`），真的漏宣告時警告就被吞掉
        for c in _scan_roots_chunk(lines, i):
            if re.match(r"^[A-Za-z]:[\\/]", re.sub(r"^[\s>#*\-`]+", "", c.rstrip("\r"))):
                return True
    return False

EXIT_OK = 0
EXIT_UNAVAILABLE = 3
# 4 已停用（原 EXIT_TIMEOUT）：總時長上限 2026-09-29 移除，碼位保留不重用，避免舊 log 被誤讀。
EXIT_WEAK = 5
EXIT_RATE_LIMIT = 6
EXIT_SILENT = 7
EXIT_PAUSE = 8

# ---- env config ----
def _safe_env_int(key: str, default: int) -> int:
    """env 空字串 / 非整數 → 回 default（ship review gemini M-2 防 ValueError crash）。"""
    val = os.environ.get(key, "").strip()
    if not val:
        return default
    try:
        return int(val)
    except ValueError:
        return default


EARLY_FAIL_S = _safe_env_int("SLE_EARLY_FAIL_S", 60)
RATE_LIMIT_RETRY_S = _safe_env_int("SLE_RATE_LIMIT_RETRY_S", 30)
HEADROOM_PREFLIGHT_TIMEOUT_S = 30
COUNCIL_TRACE = os.environ.get("SLE_COUNCIL_TRACE", "1") != "0"
GEMINI_PROMPT_LIMIT = _safe_env_int("SLE_GEMINI_PROMPT_LIMIT", 16000)
SLE_GEMINI_MODEL = os.environ.get("SLE_GEMINI_MODEL", "").strip()
# surface-arm-failure-diagnosis：距最後一次新輸出多久判定臂閒置卡死。600 秒依實測本機
# `.rsx/run/council/log.*.jsonl`：成功結束（status: ok）的 codex 臂常態跑 500–880 秒。
# **逐事件間隔分布未被量測**（現有 log 不記每個 event 的時間戳），單一工具呼叫是否可能靜默
# 超過 600 秒仍未證偽（design.md D2）。2026-09-29 起這是三臂**唯一**的時間型截斷：使用者要求
# 「有輸出就不截斷、沒輸出又卡很久才截斷」，總時長上限整個拿掉。設 0 關閉＝完全不截斷。
IDLE_TIMEOUT_S = _safe_env_int("SLE_IDLE_TIMEOUT_S", 600)
# surface-arm-failure-diagnosis D3：臂失敗（exit >= 3）時可設定的健康探針。預設未設＝
# 完全不執行——可分發 plugin MUST NOT 假設任何機器特有診斷工具存在。
HEALTH_PROBE_CMD = os.environ.get("SLE_HEALTH_PROBE_CMD", "")
HEALTH_PROBE_TIMEOUT_S = _safe_env_int("SLE_HEALTH_PROBE_TIMEOUT_S", 10)
SLE_CODEX_MODEL = os.environ.get("SLE_CODEX_MODEL", "").strip()
SLE_CODEX_REASONING_EFFORT = os.environ.get("SLE_CODEX_REASONING_EFFORT", "").strip()
SLE_CODEX_PROFILE = os.environ.get("SLE_CODEX_PROFILE", "").strip()
ROUTE_SSOT = os.environ.get("SLE_HEADROOM_ROUTE_SSOT", "").strip()


# 兩級都具名、都用 `xhigh`（次高；2026-09-30 使用者從原本的 `max` 改成次高）：使用者 2026-09-19 明確要求
# 「透過 SLE 呼叫的 Codex 一律 Luna、思考程度最大」。`max` 曾是 luna 支援清單裡的最高級
# （`~/.codex/models_cache.json`：luna 支援 low/medium/high/xhigh/max，沒有 `ultra`）。
# 2026-09-23 使用者再指定第一級改用 `gpt-6-luna`（同樣支援到 `max`、沒有 `ultra`）。
# 此設定只作用於 SLE 呼叫的 codex 臂，MUST NOT 改寫使用者 `~/.codex/config.toml`——
# 互動式 Codex 仍用使用者自己選的模型。
# 第二級保留具名 Terra 當備援：第一級真的失敗時仍有一個獨立席位，不會因單一渠道掛掉就整臂
# 消失。2026-08-06「假熔斷」事故的根因是「寫死單一模型且沒有備援」，不是「有模型偏好」；
# 備援仍在，故不複製該失敗模式。翻案條件：luna 渠道再次整個掛掉且症狀偽裝成站方問題時，
# 第一個要懷疑的就是這個 pin。
DEFAULT_MODEL_LADDER = [("gpt-6-luna", "xhigh"), ("gpt-5.6-terra", "xhigh")]


def _parse_model_ladder(raw: str) -> list[tuple[str, str]]:
    """保留舊 env 名作診斷相容，不允許舊設定改變自動模型路由。"""
    if raw.strip():
        print(
            "[LADDER-DEPRECATED] SLE_CODEX_MODEL_LADDER 已退役；"
            "自動階梯固定為「gpt-6-luna:xhigh → gpt-5.6-terra:xhigh」。"
            "如需單一模型驗證，請明確設定 SLE_CODEX_MODEL。",
            file=sys.stderr,
        )
    return list(DEFAULT_MODEL_LADDER)


_SLE_CODEX_MODEL_LADDER_RAW = os.environ.get("SLE_CODEX_MODEL_LADDER", "").strip()
MODEL_LADDER = _parse_model_ladder(_SLE_CODEX_MODEL_LADDER_RAW)
# add-muse-command：caller identity，只有單一 process 跑單一 (arm, command)、故用 module
# global 而非逐層傳參（ponytail：council.py 每次調用只服務一組 arm+command，不需要線程隔離）。
# main() 依 --command 覆寫；預設 "review" 保持既有 live/trace/self-check 檔名不變。
COMMAND = "review"
COUNCIL_NESTED_ENV = "SLE_COUNCIL_NESTED"
# switch-review-to-file-path-mode：file-path mode 後 prompt 該 ≤ 8000、兩臂共用機械 gate
SLE_PROMPT_LIMIT_DEFAULT = _safe_env_int("SLE_PROMPT_LIMIT", 8000)
# 跨 root 場景：user 用 env 加額外 workspace dir（agy --add-dir 多次）
SLE_GEMINI_EXTRA_DIRS = [d.strip() for d in os.environ.get("SLE_GEMINI_EXTRA_DIRS", "").split(os.pathsep) if d.strip()]

_RATE_LIMIT_RE = re.compile(r"rate.?limit|429|quota.?exceed", re.I)


def _codex_env() -> dict[str, str]:
    env = os.environ.copy()
    for key in list(env):
        if key.startswith("ANTHROPIC_"):
            env.pop(key, None)
    home = _safe_home()
    if home is not None:
        shim_dir = Path(home) / ".local" / "shims"
        env["PATH"] = str(shim_dir) + os.pathsep + env.get("PATH", "")
    env["AGENT_CLI_HEADROOM_REQUIRED"] = "1"
    env[COUNCIL_NESTED_ENV] = "1"
    return env


def _codex_argv(exe: str, model: str = "", effort: str = "") -> list[str]:
    """add-codex-model-ladder tasks 1.2／design D5：`model`/`effort` 是呼叫端（`_run_rung`）
    為當前這一級解析好的值，未走階梯（非 codex 臂／未設定階梯／pin 生效）時呼叫端傳空字串，
    此函式仍逐字回退既有行為。優先序：`SLE_CODEX_MODEL`（pin）非空時忽略傳入的階梯 model、
    只用 pin；effort 一律「傳入值優先、空則回退 `SLE_CODEX_REASONING_EFFORT`」——pin 生效時
    呼叫端本就不會傳階梯 effort（階梯已停用），所以這條回退同時滿足 D5 表第一列「pin 生效時
    `SLE_CODEX_REASONING_EFFORT` 照既有行為使用」。"""
    argv = [exe, "exec"]
    if SLE_CODEX_PROFILE:
        argv += ["--profile", SLE_CODEX_PROFILE]
    use_model = SLE_CODEX_MODEL or model
    if use_model:
        argv += ["--model", use_model]
    # D5：pin 非空時忽略傳入的階梯 effort、只用全域 SLE_CODEX_REASONING_EFFORT（既有行為）；
    # 未 pin 時該級自帶 effort 優先、未寫則回退全域。自成一份完整的優先序，不依賴呼叫端
    # （`run_arm`）保證 pin 生效時不傳階梯 effort。
    use_effort = SLE_CODEX_REASONING_EFFORT if SLE_CODEX_MODEL else (effort or SLE_CODEX_REASONING_EFFORT)
    if use_effort:
        argv += [
            "--config",
            f"model_reasoning_effort={json.dumps(use_effort)}",
        ]
    else:
        # 2026-08-08 實測（D:\Dbug §30）：`~/.local/shims/codex.exe` 注入 Headroom base_url
        # override 時，若我方 argv 完全不含任一 -c/--config 旗標（含只有 --model、沒有
        # --config 的情況），會漏注 `model_providers.custom.name`，codex 以
        # 「provider name must not be empty」exit=1 崩潰。任一 --config（甚至與 provider
        # 無關）即可讓 shim 正確注入兩者。用本機已是全域基準值的 approval_policy 當無害錨點
        # ——不改變實際行為，純粹避開 shim 的插入 bug。MUST NOT 拿掉，也 MUST NOT 改回
        # 「兩者皆無不傳 --config」。
        argv += ["--config", 'approval_policy="never"']
    argv += ["--sandbox", "read-only", "--json", "--skip-git-repo-check", "-"]
    return argv


CLAUDE_ARM_API_KEY_ENV = "SLE_CLAUDE_ARM_API_KEY"


def _claude_arm_key_from_registry() -> str:
    """os.environ 查無 key 時補讀 User 層註冊表（HKCU\\Environment）。
    實測 2026-10-25：桌面 app（Code tab）在金鑰建立前就開著了，User 層環境變數進不到它、也進不到它之後
    開的每個 session；只讀 os.environ 就會判定「沒設 key」、照扣訂閱額度並留下 billing=shim_oauth＝假綠。"""
    if os.name != "nt":
        return ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            return str(winreg.QueryValueEx(key, CLAUDE_ARM_API_KEY_ENV)[0] or "")
    except OSError:  # 查無該值／無權限／非 Windows：視為沒設，走訂閱那條
        return ""


def _claude_arm_api_key() -> str:
    """顯式 pin 的官方 API key。設了＝叫 claude 臂吃訂閱附的 Claude Platform API 額度（Max 5x 每月 $100 促銷額度，
    2026-10-25 實測從該額度扣、非訂閱 OAuth），不走訂閱 OAuth／Headroom。
    讀序：process env → User 層註冊表；**設成空字串是明言關掉**，此時不回查註冊表（不必重開 app 就能切回訂閱）。
    只認這一個專屬變數、不直接放行 `ANTHROPIC_API_KEY`：後者在本機可能是 driver 自己的 proxy 憑證，
    放行等於讓審查臂回到駕駛的後端=自審（ADR-22 剝 ANTHROPIC_* 的理由照舊成立）。"""
    # 正規化只放在這個唯一消費點：兩個來源（env／註冊表）都收斂到這裡，stub 掉來源也漏不掉
    if CLAUDE_ARM_API_KEY_ENV in os.environ:
        return (os.environ.get(CLAUDE_ARM_API_KEY_ENV) or "").strip()
    return _claude_arm_key_from_registry().strip()


def _claude_arm_path(env: dict[str, str]) -> str:
    """claude 臂要用的 PATH。api-key 模式把 shim 目錄摘掉——理由**不是**「不摘 key 就不吃效」：
    實測 2026-10-25 shim 留在 PATH 時 key 照樣吃效（假鑰被官方退回、真鑰成功 $0.0062，走
    shim→18787→官方）。摘它是為了不讓臂的成敗依賴 Headroom proxy 活不活——proxy 沒起來時 shim
    直接 exit 1，那次審查就在測 proxy 而不是測審查。未設 key 時 PATH 原樣。"""
    path = env.get("PATH") or ""
    if not _claude_arm_api_key():
        return path
    home = _safe_home()
    if home is None:
        return path
    shim = str(Path(home) / ".local" / "shims").lower()
    return os.pathsep.join(p for p in path.split(os.pathsep) if p and p.lower() != shim)


CLAUDE_ARM_HOST_ENV = (  # 桌面 app（Code tab）的 session 會把這組變數傳給被 spawn 的 claude，
    "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST", "CLAUDE_CODE_HOST_AUTH_ENV_VAR", "CLAUDE_CODE_HOST_SESSION_ID",
    "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_AGENT_SDK_VERSION", "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_MESSAGING_SOCKET")
# 子 claude 因此去等宿主憑證、既不讀 ~/.claude/.credentials.json 也不認 API key，一律報 Not logged in
# （實測 2026-10-25：user 幾十秒前才登入成功）。留著它們，補位前那一次真 CLI 重試必然再敗同一次。


def _claude_env() -> dict[str, str]:
    """claude 審查臂 env（add-claude-arm、ADR-22）。剝**全** ANTHROPIC_* 對稱 _codex_env——
    BASE_URL 防路由回 driver 後端=又自審、AUTH_TOKEN/API_KEY 防殘留 proxy token 依 SDK 認證
    優先序覆蓋 OAuth 打官方得 401；claude 臂純依 shim/headroom Claude profile 或 ~/.claude.json OAuth。
    例外：設了 `SLE_CLAUDE_ARM_API_KEY`（env 或 User 層註冊表，見 `_claude_arm_api_key`）時改用該 key
    直打官方，計費落在訂閱附的 Claude Platform API 額度（非另行儲值）——實測 2026-10-25 於桌面 app 內 spawn：
    $100 促銷額度 100.00→99.56、
    `total_cost_usd` 0.4315，官方 FAQ「桌面 app 發起的也算 Claude Code 用量、even with `-p` 吃不到額度」
    在帶 key 時不成立。此時不置頂 shim、不設 required mode——那條路根本沒有 Headroom 可繞。"""
    env = os.environ.copy()
    for key in list(env):
        if key.startswith("ANTHROPIC_"):
            env.pop(key, None)
    # CLAUDECODE 防臂誤認自己在開車（review m-1）；其餘防宿主憑證接管。
    # CLAUDE_CODE_EFFORT_LEVEL 官方優先於 `--effort`：不剝的話駕駛 shell profile 設一個 low
    # 就把席位靜默降級，而 log 查不出來（review 2026-10-25 #1）。
    for key in ("CLAUDECODE", "CLAUDE_CODE_EFFORT_LEVEL", *CLAUDE_ARM_HOST_ENV):
        env.pop(key, None)
    api_key = _claude_arm_api_key()
    if api_key:
        env["ANTHROPIC_API_KEY"] = api_key
        env[COUNCIL_NESTED_ENV] = "1"
        return env
    home = _safe_home()
    if home is not None:
        shim_dir = Path(home) / ".local" / "shims"
        env["PATH"] = str(shim_dir) + os.pathsep + env.get("PATH", "")
    env["AGENT_CLI_HEADROOM_REQUIRED"] = "1"
    env[COUNCIL_NESTED_ENV] = "1"
    return env


def _usable_base_dir(value: str | None) -> str | None:
    """Return an absolute local-looking base directory, else ``None``."""
    if not value:
        return None
    candidate = Path(value)
    if not candidate.is_absolute():
        return None
    if str(candidate).startswith(("\\\\", "//")):
        return None
    return value


def _safe_home() -> str | None:
    """Return a trusted local home path without allowing home lookup exceptions."""
    try:
        home = str(Path.home())
    except (RuntimeError, OSError):
        return None
    return _usable_base_dir(home)


def _known_binary_candidates(name: str) -> list[Path]:
    """Return known local install candidates before any PATH scan."""
    if name in ("codex", "claude"):
        if name == "claude" and _claude_arm_api_key():
            return []  # api-key 模式不要 shim 當候選：摘 shim 的真正理由見 `_claude_arm_path` docstring（不是「不摘 key 就不吃效」）。讓它落回 PATH 上的真 CLI。
        home = _safe_home()
        if home is None:
            return []
        suffix = ".exe" if os.name == "nt" else ""
        return [Path(home) / ".local" / "shims" / f"{name}{suffix}"]
    if name == "agy":
        if os.name != "nt":
            return []
        local_appdata = _usable_base_dir(os.environ.get("LOCALAPPDATA"))
        if local_appdata is None:
            home = _safe_home()
            if home is None:
                return []
            local_appdata = str(Path(home) / "AppData" / "Local")
        return [Path(local_appdata) / "agy" / "bin" / "agy.exe"]
    if name == "pwsh":
        if os.name != "nt":
            return []
        program_files = _usable_base_dir(os.environ.get("ProgramFiles")) or r"C:\Program Files"
        return [Path(program_files) / "PowerShell" / "7" / "pwsh.exe"]
    return []


def _sanitized_path_dirs(raw_path: str) -> list[str]:
    """Filter PATH text only; this function MUST NOT perform filesystem I/O."""
    dirs: list[str] = []
    for part in raw_path.split(os.pathsep):
        item = part.strip().strip('"').strip("'")
        if os.name == "nt":
            if len(item) < 3 or item.startswith(("\\\\", "//")):
                continue
            if not (item[0].isalpha() and item[1] == ":" and item[2] in ("\\", "/")):
                continue
        elif not item or not item.startswith("/"):
            continue
        dirs.append(item)
    return dirs


def _resolve_trusted_binary(name: str, env_path: str | None = None) -> str | None:
    """Resolve known local binaries first, then search only filtered PATH text."""
    for candidate in _known_binary_candidates(name):
        if candidate.is_file():
            return str(candidate)
    raw_path = os.environ.get("PATH", "") if env_path is None else env_path
    dirs = _sanitized_path_dirs(raw_path)
    if not dirs:
        return None
    return shutil.which(name, path=os.pathsep.join(dirs))


# ---- ANSI / terminal sequence strip ----
_ANSI_CSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
_ANSI_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_OSC_BARE = re.compile(r"\x1b?\]0;[^\x07\n]*\x07?")


def _strip_terminal(raw: str) -> str:
    s = _ANSI_OSC.sub("", raw)
    s = _ANSI_CSI.sub("", s)
    s = _OSC_BARE.sub("", s)
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def _parse_claude_json(stdout: str) -> tuple[str, dict | None, bool]:
    """claude -p 的 verdict 解析（add-claude-arm、ADR-22）。stream-json 的最後一行 result
    envelope 與舊 `--output-format json` 的單行物件同構；逐行從後往前找第一個 json.loads 成功的 dict。
    MUST NOT 用 rfind 或貪婪 regex——usage 是巢狀 {...}、rfind 誤抓內層、貪婪吞前綴雜訊。
    回 (verdict_text, token_usage, is_error)；全失敗 fail-safe 回 ("", None, True)。"""
    cleaned = _strip_terminal(stdout or "")
    for line in reversed(cleaned.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(obj, dict):
            continue
        if "result" not in obj and "is_error" not in obj:
            continue  # 只認 claude result envelope（防尾部非-envelope JSON 行如 shim 洩漏被劫、gemini C-1）
        return obj.get("result", "") or "", obj.get("usage"), bool(obj.get("is_error", False))
    return "", None, True


def _truncate_cap(s: str, cap: int = TRACE_CAP_BYTES) -> str:
    """Cap to `cap` bytes; SHALL break at last newline boundary (防 JSONL 行截斷壞 parser、
    gemini m-2 修法）。"""
    if not s:
        return s
    b = s.encode("utf-8", errors="replace")
    if len(b) <= cap:
        return s
    head = b[:cap]
    nl = head.rfind(b"\n")
    if nl > 0:
        head = head[:nl]
    truncated = len(b) - len(head)
    return head.decode("utf-8", errors="replace") + f"\n... [truncated {truncated} bytes]"


# ---- Exceptions ----
class _ArmUnavailable(Exception):
    """CLI / runtime / 預檢 fail → 主代理依降級鏈處理（drift-hunt 序列 / review 補 subagent）"""


class _ArmLifecycleFailure(Exception):
    """無法證明外部臂的 owned process scope 已清理，必須 PAUSE。"""

    def __init__(self, message: str, recovery: dict[str, object]) -> None:
        super().__init__(message)
        self.recovery = recovery


class _ClaudeProcessLease:
    """Own exactly one Claude root and its descendants for this invocation.

    Windows uses a Job Object with KILL_ON_JOB_CLOSE; POSIX uses a fresh
    process group.  The lease is deliberately Claude-only so existing Codex
    and Headroom ownership rules remain unchanged.
    """

    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000

    def __init__(self, proc: subprocess.Popen[str], scope: str, job_handle: int | None = None) -> None:
        self.proc = proc
        self.scope = scope
        self.job_handle = job_handle

    @classmethod
    def start(cls, argv: list[str], cwd: Path, env: dict[str, str]) -> "_ClaudeProcessLease":
        kwargs: dict[str, object] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "env": env,
            "cwd": str(cwd),
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True

        try:
            proc = subprocess.Popen(argv, **kwargs)
        except OSError as exc:
            raise _ArmUnavailable(f"claude spawn 失敗：{exc}") from exc

        try:
            if os.name == "nt":
                job_handle = cls._attach_windows_job(proc)
                return cls(proc, "windows_job_object", job_handle)
            return cls(proc, "posix_process_group")
        except Exception as exc:  # noqa: BLE001 — owned scope 建立失敗，fail closed
            root_reaped = cls._kill_root(proc)
            recovery = {
                "owner": "claude",
                "scope": "windows_job_object" if os.name == "nt" else "posix_process_group",
                "root_pid": proc.pid,
                "cleanup": "failed",
                "root_reaped": root_reaped,
                "reason": type(exc).__name__,
            }
            raise _ArmLifecycleFailure(f"claude owned process scope 建立失敗：{exc}", recovery) from exc

    @classmethod
    def _attach_windows_job(cls, proc: subprocess.Popen[str]) -> int:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle_type = ctypes.c_void_p

        class _BasicLimitInformation(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class _IoCounters(ctypes.Structure):
            _fields_ = [("ReadOperationCount", ctypes.c_uint64),
                        ("WriteOperationCount", ctypes.c_uint64),
                        ("OtherOperationCount", ctypes.c_uint64),
                        ("ReadTransferCount", ctypes.c_uint64),
                        ("WriteTransferCount", ctypes.c_uint64),
                        ("OtherTransferCount", ctypes.c_uint64)]

        class _ExtendedLimitInformation(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimitInformation),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32.CreateJobObjectW.argtypes = [handle_type, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = handle_type
        kernel32.SetInformationJobObject.argtypes = [
            handle_type, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
        ]
        kernel32.SetInformationJobObject.restype = ctypes.c_int
        kernel32.AssignProcessToJobObject.argtypes = [handle_type, handle_type]
        kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [handle_type]
        kernel32.CloseHandle.restype = ctypes.c_int

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW")
        try:
            info = _ExtendedLimitInformation()
            info.BasicLimitInformation.LimitFlags = cls._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not kernel32.SetInformationJobObject(
                job,
                cls._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info),
                ctypes.sizeof(info),
            ):
                raise OSError(ctypes.get_last_error(), "SetInformationJobObject")
            process_handle = getattr(proc, "_handle", None)
            if process_handle is None or not kernel32.AssignProcessToJobObject(job, process_handle):
                raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject")
            return int(job)
        except Exception:
            kernel32.CloseHandle(job)
            raise

    @staticmethod
    def _kill_root(proc: subprocess.Popen[str]) -> bool:
        try:
            proc.kill()
            proc.wait(timeout=5)
            return True
        except (OSError, subprocess.TimeoutExpired):
            return proc.poll() is not None

    def _close_job(self) -> bool:
        if self.job_handle is None:
            return True
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        handle = self.job_handle
        closed = bool(kernel32.CloseHandle(ctypes.c_void_p(handle)))
        if closed:
            self.job_handle = None
        return closed

    def close(self) -> bool:
        """Release the owned scope after the root has been reaped."""
        if os.name == "nt":
            return self._close_job()
        return True

    def terminate_tree(self) -> bool:
        """Kill only this lease, then boundedly reap the root. 不讀 pipe——stdout/stderr 由
        呼叫端的 reader thread 在收，這裡再 communicate() 會跟它搶同一條 pipe、把輸出拆散。"""
        cleanup_ok = True
        if os.name == "nt":
            cleanup_ok = self._close_job()
        else:
            try:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError:
                cleanup_ok = False
        return self._kill_root(self.proc) and cleanup_ok


class _ArmResult:
    """Mutable bag passed to _run_* fillers, consumed by run_arm."""

    def __init__(self) -> None:
        self.verdict_text = ""
        self.raw_stdout = ""
        self.raw_stderr = ""
        self.exit = -1
        self.elapsed_s = 0.0
        self.token_usage: dict | None = None
        self.retry_count = 0
        self.report60s_chars: int | None = None
        self.early_failed = False
        self.idle_failed = False
        self.unknown_event_lines = 0
        self.turn_failed = False
        self.turn_failed_reason = ""
        self.phase = "PRE_FLIGHT"
        self.recovery: dict[str, object] = {}
        self.in_flight = False


# ---- 已知錯誤哨兵（surface-arm-failure-diagnosis D1）----
# 只收實測觀察並留有證據的樣式（tasks 1.1：字元碼逐字核對過
# `.rsx/run/council/traces/20260728T073905-muse-gemini.log`）；MUST NOT 憑推測擴充。
# 漏判（新死法未收錄）退回既有行為、誤判（誤殺合法 verdict）比漏判嚴重——寧漏不誤。
ARM_ERROR_SENTINELS = (
    "Error: Agent execution terminated due to error.",
)


def _is_error_sentinel(text: str) -> bool:
    """整體比對（strip 後完全相等），MUST NOT 用子字串 `in` 包含——正文引用這句話的
    合法 verdict（例如審查報告描述上一輪臂失敗）不該被誤殺。"""
    return (text or "").strip() in ARM_ERROR_SENTINELS


def _has_known_failure_marker(result: "_ArmResult") -> bool:
    """單一共用述詞（design.md D2a）：`early_failed`／`idle_failed`／錯誤哨兵是「result
    已帶有已知死亡標記」的封閉集合。呼叫處是 rate-limit 重試 guard（防重試建新 result
    抹掉旗標）；原本另一處 `except _ArmTimeout` 的 muse 保全 guard 已隨總時長上限一起移除。
    """
    return (
        result.early_failed
        or result.idle_failed
        or result.turn_failed
        or _is_error_sentinel(result.verdict_text)
    )


def _route_ssot_path() -> Path | None:
    if not ROUTE_SSOT:
        return None
    path = Path(ROUTE_SSOT).expanduser()
    if not path.is_absolute() or not path.is_file():
        return None
    return path.resolve()


def _headroom_port(arm: str) -> int:
    return {"claude": 18787, "codex": 18788}.get(arm, 0)


def _arm_uses_headroom(arm: str) -> bool:
    if arm == "claude" and _claude_arm_api_key():
        return False  # api-key 模式直打官方，18787 那條 Headroom 路由與它無關，探針/修復一律跳過
    return _headroom_port(arm) > 0


def _route_command(route: Path, function_name: str, port: int) -> list[str] | None:
    pwsh = _resolve_trusted_binary("pwsh")
    if pwsh is None:
        return None
    source = str(route).replace("'", "''")
    command = f"& {{ . '{source}'; {function_name} -Port {port} | ConvertTo-Json -Compress }}"
    return [pwsh, "-NoProfile", "-NonInteractive", "-Command", command]


# review C-1：watchdog 走 `os._exit`，會跳過 `_run_capture` 的 finally。這份清單讓 watchdog
# 在結束前仍能盡力清掉暫存檔（best-effort，刪不掉就印 `[CAPTURE-LEAK]` 留證據）。
_CAPTURE_TEMPFILES: set[str] = set()

# review R2 X-1：**檔名前綴不是所有權證明**。原本 reaper 直接 glob `%TEMP%/sle-cap-*`，
# 任何別的程式（或舊版本）留下同名檔都會被刪。改成只在自己建的專用子目錄裡活動——
# 目錄即邊界，reaper 永遠碰不到目錄外的東西。
_CAPTURE_DIR_NAME = "sle-council-capture"
_CAPTURE_PREFIX = "sle-cap-"


def _capture_dir() -> Path | None:
    """回傳可信的專用暫存目錄；驗不過就回 None（**fail-closed**）。

    review R3 X-1a：「我建的目錄」不等於「這個目錄是我的」——`mkdir(exist_ok=True)` 遇到
    早就存在的同名 reparse point（symlink／junction）會安靜地成功，之後 reaper 就在**別人的
    目錄**裡刪東西。所以建完必須驗：是真目錄、且不是 reparse point。

    Windows 的 junction 用 `Path.is_symlink()` 驗不出來（那是 3.13 才有的 `is_junction`），
    改查 `st_file_attributes` 的 `FILE_ATTRIBUTE_REPARSE_POINT` 位元。
    驗不過就回 None，呼叫端退回系統預設 `%TEMP%`——寧可洩漏可見，也不要在可疑目錄裡刪檔。
    """
    d = Path(tempfile.gettempdir()) / _CAPTURE_DIR_NAME
    try:
        d.mkdir(parents=True, exist_ok=True)
        st = os.lstat(d)
    except OSError:
        return None
    if not stat.S_ISDIR(st.st_mode):
        return None
    if getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return None  # symlink／junction：不是我們建的，不碰
    return d


def _cleanup_capture_tempfile(name: str, close=None) -> bool:
    """關檔並刪除一個 capture 暫存檔；刪不掉就把洩漏印成一行（不拋例外）。回傳有沒有刪掉。"""
    try:
        if close is not None:
            close.close()
        os.unlink(name)
        _CAPTURE_TEMPFILES.discard(name)
        return True
    except FileNotFoundError:
        # 已經不在了（例如另一個 council 的 reaper 先刪掉）——目的達成，不是洩漏，別誤報
        _CAPTURE_TEMPFILES.discard(name)
        return True
    except OSError as exc:  # 刪不掉 == 還有人持有 handle（就是我們在追的那個洩漏）
        print(f"[CAPTURE-LEAK] 暫存檔刪除失敗，可能仍被孫程序持有：{name}（{exc}）",
              file=sys.stderr, flush=True)
        return False


def _reap_stale_capture_tempfiles() -> int:
    """回收前幾輪留下、當時刪不掉的 capture 暫存檔。回傳回收數量。

    review M-3：`_cleanup_capture_tempfile` 只能把洩漏「變可見」——孫程序活著時
    `unlink` 必定失敗（實測：fixture 造出繼承 handle 的孫程序後就會留下殘留）。
    真正讓它不累積的是這一步：**下次啟動時再刪一次**，那時持有 handle 的孫程序多半
    已經結束。刪不掉就跳過（代表還在用），下一輪再試。

    review R2 X-1／R3 X-1a：所有權要三個條件同時成立才算數——
    (1) 在**驗證過**的專用目錄裡（`_capture_dir()` 已排除 reparse point，驗不過回 None 就整個不做），
    (2) 檔名是我們的前綴，
    (3) 是普通檔案（不是子目錄／連結）。
    只滿足其中一項都不刪。目錄外的東西不管叫什麼名字都碰不到。

    併發安全靠 Windows 的 handle 鎖：別的 council 正在用的檔案 `unlink` 會拿到
    WinError 32，直接跳過，下一輪再試。
    """
    d = _capture_dir()
    if d is None:
        return 0  # fail-closed：目錄不可信就什麼都不刪
    reaped = 0
    try:
        for p in d.iterdir():
            if not p.name.startswith(_CAPTURE_PREFIX):
                continue  # 目錄裡有別人的東西也不碰
            try:
                if not stat.S_ISREG(os.lstat(p).st_mode):
                    continue  # 只刪普通檔案
                p.unlink()
                reaped += 1
            except OSError:
                pass  # 還有人持有 handle，留給下一輪
    except OSError:
        pass
    return reaped


def _run_capture(command, timeout: float, cwd: Path | None = None,
                 encoding: str | None = None, errors: str | None = None,
                 shell: bool = False) -> tuple[int, str, str, int | None]:
    """有界的 capture 版 subprocess，取代 `subprocess.run(capture_output=True, timeout=N)`。

    **為什麼不能用 `subprocess.run`**（fix-council-preflight-hang，2026-09-01）：
    `run()` 逾時後會跑一次**沒有 timeout 參數**的 `communicate()`（CPython 3.11
    `subprocess.py:548-560`）。Windows 上若子程序留下繼承同一組 stdout/stderr pipe
    handle 的常駐孫程序（Headroom repair 的 `Start-Process -Redirect*` 正是如此），
    pipe 永遠等不到 EOF，那次 `communicate()` 無限阻塞——實測 codex 臂因此卡 20.9 小時，
    `SLE_IDLE_TIMEOUT_S` / `SLE_<ARM>_TIMEOUT_S` 都沒開火（它們掛在模型啟動之後的
    監看迴圈，preflight 卡住時迴圈根本還沒開始）。A/B：pipe 版 `timeout=3` 拖過 100s
    未返回；本函式 3.03s 準時拋 `TimeoutExpired`。

    改用 `tempfile.TemporaryFile()`：沒有 pipe 就沒有 EOF 要等，逾時後不需要 drain。
    直接 `Popen` 而非 `run()` 是為了取得 `proc.pid` 供 phase receipt 記錄——上一次
    調查只能靠外部程序表的 `CreationDate` 反推孤兒鏈，log 裡查不到任何 child PID。

    **handle 繼承的殘留怎麼處理**：孫程序仍會繼承這兩個暫存檔的 handle。真正的根治在
    route 端（`agent-cli-routing.ps1` 的 `Start-Process -RedirectStandard*` 讓 daemon 繼承
    std handle），那不在本 repo。這裡改用具名暫存檔並在收尾主動 `unlink`：Windows 上
    若還有人持有 handle，刪除會失敗——**於是原本不可見的洩漏變成 stderr 上的一行**。
    不做 handle 追蹤（要靠 handle.exe / WMI），代價與收益不成比例：殘留是幾百 bytes 的
    探針輸出、孫程序結束後 OS 自然回收，屬有界洩漏，不是本次要修的無界卡死。

    契約與原本 `text=True` 對齊：`encoding` 未指定時用 `locale.getpreferredencoding(False)`
    （＝`text=True` 無 encoding 時的行為）、`errors` 預設 `"strict"`，並做 universal-newlines
    正規化（`\r\n`/`\r` → `\n`，同 `io.TextIOWrapper` 的 newline=None）。

    Returns: `(returncode, stdout, stderr, pid)`。逾時時 kill 子程序後照拋 `TimeoutExpired`。
    """
    enc = encoding or locale.getpreferredencoding(False)
    err_mode = errors or "strict"
    # review C-1/M-3：兩個暫存檔都要在同一個 finally 的守備範圍內。原本 fe 的建立在 try 之外，
    # 它一拋錯 fo 就永遠留在 %TEMP%。用 ExitStack 統一收尾，順序與例外路徑都不會漏。
    fo = fe = None
    try:
        # review R2 X-1／R3 X-1a：專用目錄即所有權邊界；驗不過（None）就退回系統預設
        # `%TEMP%`——那時 reaper 管不到，洩漏只會被印出來不會被回收，但不會誤刪別人的東西。
        _cap_dir = _capture_dir()
        if _cap_dir is None:
            print(f"[CAPTURE-DIR] {_CAPTURE_DIR_NAME} 不可信（非目錄或為連結），"
                  f"本次退回系統預設暫存目錄，殘留不會被自動回收", file=sys.stderr, flush=True)
        fo = tempfile.NamedTemporaryFile(dir=_cap_dir, prefix=_CAPTURE_PREFIX, suffix=".out", delete=False)
        fe = tempfile.NamedTemporaryFile(dir=_cap_dir, prefix=_CAPTURE_PREFIX, suffix=".err", delete=False)
        _CAPTURE_TEMPFILES.update({fo.name, fe.name})  # watchdog 開火時（os._exit 跳過 finally）的清理清單
        proc = subprocess.Popen(
            command, cwd=(str(cwd) if cwd is not None else None),
            stdout=fo, stderr=fe, stdin=subprocess.DEVNULL, shell=shell,
        )
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()  # 只等自己的 handle，暫存檔不需要 drain
            raise
        fo.seek(0); fe.seek(0)

        def _dec(raw: bytes) -> str:
            return raw.decode(enc, err_mode).replace("\r\n", "\n").replace("\r", "\n")

        return rc, _dec(fo.read()), _dec(fe.read()), proc.pid
    finally:
        for f in (fo, fe):
            if f is None:
                continue
            _cleanup_capture_tempfile(f.name, close=f)


@contextlib.contextmanager
def _preflight_watchdog(cwd: Path, arm: str, limit_s: float, phase: str = "preflight"):
    """看門狗：preflight 區塊超過 `limit_s` 未離開就寫 log 並強制結束整個 process。

    `_run_capture` 只能保證「`Popen` 已返回之後」有界；`CreateProcess` 本身卡住時
    `wait(timeout)` 根本還沒開始計時。這一層是那個縫隙的唯一覆蓋。

    用 daemon thread + `os._exit`：`os._exit` 是 syscall，不經直譯器，主執行緒卡在
    不可中斷的 Win32 wait 也攔不住。不用獨立 process，因為那會引入「看門狗自己變孤兒」
    ——正是我們在修的病。**必須先 `_log` 再 `_exit`**，不能靜默消失。

    limit 用固定值而非「距上次輸出」：preflight 是一次性探針、本來就不產串流輸出，
    沒有「上次輸出」可比；串流階段的 idle 判定由 `_wait_idle` 負責。

    # ponytail: daemon thread + os._exit；若日後發現 thread 排程也被餓死，再上獨立 process
    """
    done = threading.Event()

    def _watch() -> None:
        if done.wait(limit_s):
            return
        # review C-1：`os._exit` 跳過所有 finally，所以清理與 final receipt 都得在這裡自己做完。
        leftovers = sorted(_CAPTURE_TEMPFILES)
        for name in leftovers:
            _cleanup_capture_tempfile(name)
        try:
            _log(cwd, {"ts": datetime.now(timezone.utc).isoformat(), "arm": arm,
                       "status": "watchdog_fired", "phase": phase, "limit_s": limit_s,
                       "exit": EXIT_PAUSE, "tempfiles_at_fire": leftovers,
                       "tempfiles_still_held": sorted(_CAPTURE_TEMPFILES),
                       "reason": f"{phase} 超過上限仍未返回，強制結束避免無限等待"})
            print(f"[ARM-UNAVAILABLE: {arm}] {phase} 卡死（>{limit_s}s 未返回），已強制結束。"
                  f"不重試、不換臂——見 log 的 {phase}_start／{phase}_done receipt。",
                  file=sys.stderr, flush=True)
        finally:
            os._exit(EXIT_PAUSE)

    t = threading.Thread(target=_watch, name=f"preflight-watchdog-{arm}", daemon=True)
    t.start()
    try:
        yield
    finally:
        done.set()


def _repair_headroom(arm: str, cwd: Path, result: _ArmResult) -> bool:
    """Repair one marked Headroom port through the tracked PowerShell SSOT."""
    route = _route_ssot_path()
    port = _headroom_port(arm)
    if route is None or not port:
        result.phase = "PAUSE"
        result.recovery = {"action": "repair", "status": "PAUSE", "reason": "route_ssot_missing_or_invalid", "arm": arm, "port": port}
        return False
    result.phase = "REPAIR"
    command = _route_command(route, "Invoke-HeadroomPortRepair", port)
    if command is None:
        result.phase = "PAUSE"
        result.recovery = {"action": "repair", "status": "PAUSE", "reason": "pwsh_not_found", "arm": arm, "port": port}
        return False
    _log(cwd, {"ts": datetime.now(timezone.utc).isoformat(), "arm": arm,
               "status": "repair_start", "port": port})
    started = time.time()
    try:
        # 90s：pwsh 啟動＋探針約 8s、proxy 冷啟動實測約 25s（route 端等健康上限 60s）、複檢約 5s。
        # 舊值 30s 在 2026-10-13 差 0.7s 誤判失敗。
        with _preflight_watchdog(cwd, arm, 120, phase="repair"):  # 90s 本層 timeout + 30s 收尾緩衝
            rc, out, err, pid = _run_capture(command, 90, cwd=cwd, encoding="utf-8", errors="strict")
    except Exception as exc:  # noqa: BLE001
        result.phase = "PAUSE"
        result.recovery = {"action": "repair", "status": "PAUSE", "reason": type(exc).__name__, "arm": arm, "port": port}
        _log(cwd, {"ts": datetime.now(timezone.utc).isoformat(), "arm": arm,
                   "status": "repair_failed", "port": port, "reason": type(exc).__name__,
                   "elapsed_s": round(time.time() - started, 2)})
        return False
    evidence = (out or err or "").strip()[:2000]
    ok = rc == 0
    _log(cwd, {"ts": datetime.now(timezone.utc).isoformat(), "arm": arm,
               "status": "repair_done", "port": port, "child_pid": pid, "exit": rc,
               "elapsed_s": round(time.time() - started, 2)})
    result.recovery = {
        "action": "repair",
        "status": "ok" if ok else "PAUSE",
        "arm": arm,
        "port": port,
        "route_ssot": str(route),
        "exit": rc,
        "child_pid": pid,
        "evidence": evidence,
    }
    if not ok:
        result.phase = "PAUSE"
    return ok


def _preflight_arm(arm: str, cwd: Path, result: _ArmResult, allow_repair: bool = True) -> bool:
    """Require an explicit route source; repair only when its probe reports failure."""
    port = _headroom_port(arm)
    route = _route_ssot_path()
    if not port or route is None:
        result.phase = "PAUSE"
        result.recovery = {"action": "preflight", "status": "PAUSE", "reason": "route_ssot_missing_or_invalid", "arm": arm, "port": port}
        return False
    command = _route_command(route, "Get-HeadroomPortStatus", port)
    if command is None:
        result.phase = "PAUSE"
        result.recovery = {"action": "preflight", "status": "PAUSE", "reason": "pwsh_not_found", "arm": arm, "port": port}
        return False
    _log(cwd, {"ts": datetime.now(timezone.utc).isoformat(), "arm": arm,
               "status": "preflight_start", "port": port, "allow_repair": allow_repair})
    started = time.time()
    with _preflight_watchdog(cwd, arm, HEADROOM_PREFLIGHT_TIMEOUT_S + 30):
        try:
            rc, out, _err, pid = _run_capture(
                command, HEADROOM_PREFLIGHT_TIMEOUT_S, cwd=cwd,
                encoding="utf-8", errors="strict",
            )
        except Exception as exc:  # noqa: BLE001
            result.phase = "PAUSE"
            result.recovery = {"action": "preflight", "status": "PAUSE", "reason": type(exc).__name__, "arm": arm, "port": port}
            _log(cwd, {"ts": datetime.now(timezone.utc).isoformat(), "arm": arm,
                       "status": "preflight_failed", "port": port, "reason": type(exc).__name__,
                       "elapsed_s": round(time.time() - started, 2)})
            return False
    try:
        evidence = json.loads((out or "").strip() or "{}")
    except json.JSONDecodeError:
        evidence = {"status": "PAUSE", "reason": "invalid_probe_output"}
    healthy = rc == 0 and evidence.get("status") == "ok"
    _log(cwd, {"ts": datetime.now(timezone.utc).isoformat(), "arm": arm,
               "status": "preflight_done", "port": port, "child_pid": pid, "exit": rc,
               "healthy": healthy, "evidence": evidence, "elapsed_s": round(time.time() - started, 2)})
    result.recovery = {
        "action": "preflight",
        "arm": arm,
        "port": port,
        "route_ssot": str(route),
        "child_pid": pid,
        "evidence": evidence,
    }
    if healthy:
        result.phase = "READY"
        return True
    if not allow_repair:
        result.phase = "PAUSE"
        return False
    # 修復「失敗」也要複檢：2026-10-13 修復在逾時前 0.7s 已把 proxy 拉起（marker 已寫），
    # 卻因 pwsh 被砍判 PAUSE。複檢只在 proxy 真的健康（health 200＋marker＋owner 是 headroom）才放行，
    # required mode 仍 fail-loud。
    before = result.recovery
    _repair_headroom(arm, cwd, result)
    repair = result.recovery
    result.phase = "RECHECK"
    if _preflight_arm(arm, cwd, result, allow_repair=False):
        return True
    result.recovery = {**result.recovery, "before": before.get("evidence"), "repair": repair}
    return False


def _preflight_pause_message(arm: str, rec: dict | None) -> str:
    """exit 8 的 stderr：哪一步失敗、證據、下一步指令（給接手的 agent 照做）。"""
    rec = rec or {}
    port = rec.get("port") or _headroom_port(arm)
    repair = rec.get("repair") or {}
    evidence = rec.get("evidence")
    try:  # repair 的 evidence 是 route 端 Invoke-HeadroomPortRepair 回的 JSON 字串，reason 在裡面
        repair_reason = json.loads(repair.get("evidence") or "{}").get("reason")
    except (json.JSONDecodeError, AttributeError):
        repair_reason = None
    reason = (rec.get("reason") or repair.get("reason") or repair_reason
              or (evidence or {}).get("status", "unknown"))
    step = "repair" if repair else rec.get("action", "preflight")
    route = rec.get("route_ssot") or ROUTE_SSOT or "<SLE_HEADROOM_ROUTE_SSOT>"
    detail = json.dumps({"before": rec.get("before"), "repair": repair.get("evidence") or repair.get("reason"),
                         "recheck": evidence}, ensure_ascii=False)[:600]
    return (f"[ARM-UNAVAILABLE: {arm}] Headroom {port} 自動修復＋複檢後仍不健康（失敗步驟={step}，原因={reason}）\n"
            f"  證據：{detail}\n"
            f"  下一步：pwsh -NoProfile -Command \". '{route}'; Invoke-HeadroomPortRepair -Port {port} | ConvertTo-Json -Depth 4\"\n"
            f"    回 status=ok → 原指令原樣重跑；回 PAUSE 且 reason=owner_marker_or_active_session → port 被非 headroom 程序"
            f"或進行中的 cc/gg session 佔用，先確認佔用者，不要強殺、不要換臂。")


def _wait_idle(is_done, get_output_count, native_wait, idle_timeout_s: float,
               poll_interval_s: float = 1.0) -> str:
    """三臂共用 idle watchdog 輪詢迴圈（tasks 3.3）。回傳 `"done"` / `"idle"`。

    - `is_done()`：非阻塞檢查行程是否已結束。
    - `get_output_count()`：目前累積輸出的計數（各臂 `len(stdout_lines)`）。
    - `native_wait(timeout_s)`：原生阻塞等待，行程於期限內結束回 True、否則回 False
      （包一層 `proc.wait` 吞 `TimeoutExpired`；`None`＝等到結束）。

    沒有總時長上限（2026-09-29）：輸出計數有在長就一直等。`idle_timeout_s <= 0` 時直接
    `native_wait(None)` 等到結束、完全不進輪詢迴圈（round 1 review M-2：關閉狀態下還跑
    `time.sleep` 輪詢是無謂 CPU 開銷）。
    """
    if idle_timeout_s <= 0:
        native_wait(None)
        return "done"

    last_activity = time.monotonic()
    last_count = get_output_count()
    while True:
        remaining_idle = idle_timeout_s - (time.monotonic() - last_activity)
        if remaining_idle <= 0:
            return "idle"
        wait_slice = max(0.05, min(poll_interval_s, remaining_idle))
        if native_wait(wait_slice):
            return "done"
        if is_done():
            return "done"
        count = get_output_count()
        if count > last_count:
            last_count = count
            last_activity = time.monotonic()


def _split_probe_cmd(cmd: str) -> list[str]:
    """`shlex.split(cmd, posix=(os.name != "nt"))`——Windows 上 `posix=` 這個參數不可省，
    預設 posix=True 會把路徑的反斜線當跳脫字元吃掉（round 2 review M-1）。但 Windows 用
    的 `posix=False` 非 posix 模式不會剝掉引號本身，含空格路徑加引號時 token 會帶著字面
    引號字元、當成 argv 執行必找不到檔案；逐 token 去掉一層對稱包覆的引號修正（tasks 4.6③）。
    """
    tokens = shlex.split(cmd, posix=(os.name != "nt"))
    if os.name == "nt":
        tokens = [
            t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'" else t
            for t in tokens
        ]
    return tokens


def _run_health_probe(arm: str) -> str:
    """臂失敗時攤出可設定的健康探針（design.md D3）。未設 `SLE_HEALTH_PROBE_CMD` 時
    完全不執行、回傳空字串。只攤出純文字，不解析、不自動執行任何修法；探針自身故障
    （不存在／非零 exit／逾時／任何例外）一律捕捉並在區塊內註記一行，MUST NOT 影響
    呼叫端已判定的臂失敗 exit code / status。"""
    if not HEALTH_PROBE_CMD:
        return ""
    try:
        argv = _split_probe_cmd(HEALTH_PROBE_CMD)  # round 1 review M-3：MUST NOT shell=True
        # fix-council-preflight-hang：不傳 encoding/errors，保持原本 `text=True` 無 encoding
        # 的系統預設行為（此處與 preflight 的 utf-8 strict 契約本來就不同，不要順手統一）。
        rc, out, err, _pid = _run_capture(argv, HEALTH_PROBE_TIMEOUT_S, shell=False)
        output = ((out or "") + (err or "")).strip()
        block = f"[HEALTH-PROBE: {arm}] exit={rc}\n{output}"
    except subprocess.TimeoutExpired:
        block = f"[HEALTH-PROBE: {arm}] 逾時（>{HEALTH_PROBE_TIMEOUT_S}s）"
    except Exception as exc:  # noqa: BLE001 — 探針故障不得掩蓋原本的臂失敗
        block = f"[HEALTH-PROBE: {arm}] 執行失敗：{exc}"
    print(block, file=sys.stderr)
    return block


def _setup_live_log(cwd: Path, arm: str, suffix: str = "", append: bool = False):
    """Open live log file。預設 `"w"`（truncate per run）；`append=True` 時 `"a"`
    （add-codex-model-ladder design D10：階梯第二級起追加，讓單一檔案保留整個階梯過程，
    `tail -f` 觀察窗口不用跟著改檔名）。

    v0.7.0：path 改 `.rsx/run/council/`（functional-state-no-git；ADR-08 supersede ADR-07）。
    mkdir(parents=True) 自舉、init 不預建 ignored 空目錄。

    add-muse-command：COMMAND != "review"（預設）時檔名加 command 前綴防並行覆蓋；
    default 檔名保持 `live.<arm>[suffix].log` 不變（回歸相容、既有 self-check/commands 引用）。
    """
    d = cwd / ".rsx" / "run" / "council"
    d.mkdir(parents=True, exist_ok=True)
    prefix = "" if COMMAND == "review" else f"{COMMAND}."
    name = f"live.{prefix}{arm}{suffix}.log"
    return (d / name).open("a" if append else "w", encoding="utf-8", errors="replace")


# ---- codex 臂（--json mode）----
def _run_codex_json(
    prompt: str, cwd: Path, result: _ArmResult,
    model: str = "", effort: str = "", append_live_log: bool = False,
) -> None:
    """Run `codex exec --json` + Popen 並行 reader、parse JSONL events、fill result。

    See ADR-02 for design rationale。`model`/`effort` 為本次呼叫要用的階梯級（由
    `_run_rung` 解析好傳入，見 add-codex-model-ladder design D5）。`append_live_log`
    為 True 時追加寫入並在檔首標記本級 model/effort（design D10：階梯第二級起不再
    truncate 前一級的即時輸出）。
    """
    codex_env = _codex_env()
    exe = _resolve_trusted_binary("codex", codex_env.get("PATH"))
    if exe is None:
        raise _ArmUnavailable("codex CLI 不在 PATH")

    # v0.7.0：commands 統一輪詢 `.rsx/run/council/live.<arm>.log`、所以 codex stdout
    # 寫 `.rsx/run/council/live.codex.log`；stderr 單獨 `.rsx/run/council/live.codex.err.log`。
    # 兩臂 mid-run 觀察介面統一（gemini 也是 `live.gemini.log`）。
    live_out = _setup_live_log(cwd, "codex", append=append_live_log)
    live_err = _setup_live_log(cwd, "codex", ".err", append=append_live_log)
    if append_live_log:
        marker = f"\n===== rung switch: model={model or '(default)'} effort={effort or '(default)'} =====\n"
        try:
            live_out.write(marker); live_out.flush()
            live_err.write(marker); live_err.flush()
        except Exception:  # noqa: BLE001
            pass

    try:
        proc = subprocess.Popen(
            _codex_argv(exe, model, effort),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", cwd=str(cwd), env=codex_env,
        )
    except Exception as exc:  # noqa: BLE001 — spawn fail
        live_out.close(); live_err.close()
        raise _ArmUnavailable(f"codex Popen 失敗（{exc}）") from exc

    # review M-1：lifecycle spec 要求正常輪次留 dispatch_start，且帶得到模型程序 PID。
    _log(cwd, {"ts": datetime.now(timezone.utc).isoformat(), "arm": "codex",
               "status": "dispatch_start", "phase": "dispatch", "pid": proc.pid,
               "model": model or "(default)", "effort": effort or "(default)"})

    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    verdict_texts: list[str] = []
    # nonlocal-capture via list-of-1 for token_usage / unknown_lines
    state = {"token_usage": None, "unknown_lines": 0}

    def _stdout_reader() -> None:
        for line in proc.stdout:  # iterates until EOF
            stdout_lines.append(line)
            try:
                live_out.write(line); live_out.flush()
            except Exception:  # noqa: BLE001
                pass
            stripped = line.strip()
            if not stripped:
                continue
            try:
                evt = json.loads(stripped)
            except json.JSONDecodeError:
                state["unknown_lines"] += 1
                continue
            t = evt.get("type")
            if t == "item.completed":
                item = evt.get("item") or {}
                # gemini C-2 修法：不挑 item.type、所有含 text 的都收（forward-compat
                # reasoning / thinking 等未來 type）
                if isinstance(item, dict) and "text" in item and isinstance(item["text"], str):
                    verdict_texts.append(item["text"])
            elif t == "turn.completed":
                usage = evt.get("usage")
                if isinstance(usage, dict):
                    state["token_usage"] = usage
            elif t == "turn.failed":
                # codex 官方行為：失敗時發 turn.failed 取代 turn.completed，verdict_texts
                # 留空但 proc 仍乾淨 rc=0——不收這個信號會被分類鏈誤判成功（今天實測案例：
                # Headroom 路由 provider 熔斷，codex 收到 turn.failed，council.py 舊版完全無視）。
                result.turn_failed = True
                err = evt.get("error")
                msg = err.get("message") if isinstance(err, dict) else None
                result.turn_failed_reason = str(msg or "")[:500]

    def _stderr_reader() -> None:
        for line in proc.stderr:
            stderr_lines.append(line)
            try:
                live_err.write(line); live_err.flush()
            except Exception:  # noqa: BLE001
                pass

    # codex impl-review C-1 修法：reader threads SHALL 啟動於 stdin.write 之前。
    # 否則若 codex/hook 在讀 stdin 前就先寫 stderr 大量訊息（HOOKS、debug log、版本檢查），
    # stderr pipe 塞滿 → 子程序卡寫 stderr → 父程序卡寫 stdin → 死鎖窗口出現於 reader 啟動前
    # （E-2 雖驗了「stderr 灌滿後 stdout readline 不卡」、但沒驗「stdin 寫前就壅塞」這條路徑）。
    t_out = threading.Thread(target=_stdout_reader, daemon=True)
    t_err = threading.Thread(target=_stderr_reader, daemon=True)
    t_out.start()
    t_err.start()

    # 啟動 reader 後才寫 stdin（保證 stderr 有持續 drain）。tasks 2.0b：`phase`／`in_flight`
    # 已由 `_run_one` 在派工前設過一次，這裡是冪等重複、順手清掉（design D2 抽 _run_rung 時）。
    try:
        proc.stdin.write(prompt)
        proc.stdin.close()
    except (BrokenPipeError, OSError) as exc:
        proc.kill()
        t_out.join(timeout=2); t_err.join(timeout=2)
        live_out.close(); live_err.close()
        # add-codex-model-ladder design D2a／D3：MUST NOT 設 phase="PAUSE"——stdin 送不出去
        # 很可能正是這一級的模型/渠道不被路由接受，是最該換下一級試的情況，不是「換模型也
        # 沒用」。循 _ArmUnavailable 一般路徑得 EXIT_UNAVAILABLE(3)，依 D3 換級並觸發健康探針。
        # recovery 同步拿掉硬編碼的 "status": "PAUSE"（同一個被推翻的舊語意），只留 reason／in_flight。
        result.recovery = {"reason": type(exc).__name__, "in_flight": True}
        raise _ArmUnavailable(f"codex stdin write 失敗（{exc}）") from exc

    # 60s timer
    timer: threading.Timer | None = None
    if EARLY_FAIL_S > 0:
        def _report60s() -> None:
            chars = sum(len(s) for s in list(verdict_texts))
            event_count = len(stdout_lines)
            tail_head = (stdout_lines[-1][:200] if stdout_lines else "")
            result.report60s_chars = chars
            print(
                f"[REPORT60s: codex] chars={chars} events={event_count} (early-fail-if-0={EARLY_FAIL_S}s)",
                file=sys.stderr,
            )
            # codex impl-review M-2 修法：寫 structured log rec（非僅 print stderr 揮發），
            # 給後驗排查、雙臂衝突攤牌時有中段觀察證據。
            _log(cwd, {
                "ts": datetime.now(timezone.utc).isoformat(), "arm": "codex",
                "status": "report60s", "chars": chars, "events": event_count,
                "tail_head": tail_head,
            })
            if event_count == 0:
                result.early_failed = True
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        timer = threading.Timer(EARLY_FAIL_S, _report60s)
        timer.start()

    # surface-arm-failure-diagnosis tasks 3.4：共用 idle watchdog helper（結束判定
    # `proc.poll()`、輸出計數 `len(stdout_lines)`）。沒有總時長上限：有輸出就一直等。
    def _codex_native_wait(t: float | None) -> bool:
        try:
            proc.wait(timeout=t)
            return True
        except subprocess.TimeoutExpired:
            return False

    outcome = _wait_idle(
        is_done=lambda: proc.poll() is not None,
        get_output_count=lambda: len(stdout_lines),
        native_wait=_codex_native_wait,
        idle_timeout_s=IDLE_TIMEOUT_S,
    )

    if outcome == "idle":
        # tasks 3.6：比照既有 EARLY_FAIL_S 的 _report60s 做法——設 flag + kill，讓原本
        # 的 proc.wait() 自然返回，不拋任何例外。MUST NOT 新增 exception 類別。
        result.idle_failed = True
        print(
            f"[ARM-IDLE: codex] 閒置超過 {IDLE_TIMEOUT_S}s 沒有新輸出、中止",
            file=sys.stderr,
        )
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass

    if timer:
        timer.cancel()

    # gemini M-1 修法：proc.wait() 後 SHALL thread.join() 等兩條 reader 收 EOF 完成、
    # 才能讀 stdout_lines/stderr_lines/verdict_texts（防 race condition 切斷尾巴 events）
    t_out.join(timeout=5)
    t_err.join(timeout=5)

    live_out.close()
    live_err.close()

    # 正常結束（proc.poll() 已回真實 rc）或 idle-kill 後上面已 proc.wait() 過，
    # returncode 此刻必已 populate；防禦性 fallback -1（理論上不會走到）。
    rc = proc.returncode if proc.returncode is not None else -1
    result.exit = rc
    result.raw_stdout = "".join(list(stdout_lines))
    result.raw_stderr = "".join(list(stderr_lines))
    result.verdict_text = "".join(list(verdict_texts))
    result.token_usage = state["token_usage"]
    result.unknown_event_lines = state["unknown_lines"]


# ---- gemini 臂（agy stream-json + stdlib subprocess）----
def _gemini_argv(agy: str, prompt: str, cwd: Path) -> list[str]:
    argv = [agy, "--mode", "plan", "--add-dir", str(cwd)]
    if SLE_GEMINI_MODEL:
        argv += ["--model", SLE_GEMINI_MODEL]
    for extra in SLE_GEMINI_EXTRA_DIRS:
        argv += ["--add-dir", extra]
    # 不傳 `--print-timeout`（agy 預設 0＝等到 turn 結束）：傳了就是 agy 自己的總時長上限，
    # 會砍掉還在產出的臂；時間型截斷只交給 council 的閒置看門狗。
    argv += ["--output-format", "stream-json", "-p", prompt]
    return argv


def _run_gemini(prompt: str, cwd: Path, result: _ArmResult) -> None:
    """Run agy stream-json via stdlib Popen，保留 live tee、早夭與 idle watchdog。"""
    # prompt 長度預檢（字元數、近似 UTF-16 wchar）
    if GEMINI_PROMPT_LIMIT > 0 and len(prompt) > GEMINI_PROMPT_LIMIT:
        raise _ArmUnavailable(
            f"prompt 太長（{len(prompt)} 字元 > {GEMINI_PROMPT_LIMIT} 字元限制）、"
            f"agy 命令列吃 argv + Windows ARG_MAX 32767 wchar_t + subprocess escape 1.5-2x "
            f"膨脹 → spawn 必 fail；降級補位 subagent"
        )

    agy = _resolve_trusted_binary("agy")
    if agy is None:
        raise _ArmUnavailable("agy CLI 不在 PATH")

    # review／drift-hunt／muse 全部只讀：agy 以 plan mode 限制工具，跨 root 透過 --add-dir 提供讀取範圍。
    # 不用 --dangerously-skip-permissions，避免掃描臂能改動 source repo 或執行 git 寫入。
    argv = _gemini_argv(agy, prompt, cwd)
    live_out = _setup_live_log(cwd, "gemini")
    live_err = _setup_live_log(cwd, "gemini", ".err")
    gemini_env = os.environ.copy()
    gemini_env[COUNCIL_NESTED_ENV] = "1"
    try:
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(cwd),
            env=gemini_env,
        )
    except Exception as exc:  # noqa: BLE001 — spawn fail
        live_out.close()
        live_err.close()
        raise _ArmUnavailable(f"agy Popen 失敗（{exc}）") from exc

    # review M-1：同 codex 臂，正常輪次也要留 dispatch_start ＋ 模型程序 PID。
    _log(cwd, {"ts": datetime.now(timezone.utc).isoformat(), "arm": "gemini",
               "status": "dispatch_start", "phase": "dispatch", "pid": proc.pid})

    assert proc.stdout is not None and proc.stderr is not None
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    partial_texts: list[str] = []
    state = {"final_response": "", "token_usage": None, "unknown_lines": 0}

    def _stdout_reader() -> None:
        for line in proc.stdout:
            stdout_lines.append(line)
            try:
                live_out.write(line)
                live_out.flush()
            except Exception:  # noqa: BLE001
                pass
            stripped = line.strip()
            if not stripped:
                continue
            try:
                evt = json.loads(stripped)
            except json.JSONDecodeError:
                state["unknown_lines"] += 1
                partial_texts.append(line)
                continue
            if not isinstance(evt, dict):
                state["unknown_lines"] += 1
                continue
            event = evt.get("event")
            payload = evt.get(event) if isinstance(event, str) else None
            if event == "step_update" and isinstance(payload, dict):
                delta = payload.get("text_delta")
                if isinstance(delta, str):
                    partial_texts.append(delta)
            elif event == "result" and isinstance(payload, dict):
                response = payload.get("response")
                if isinstance(response, str):
                    state["final_response"] = response
                usage = payload.get("usage")
                if isinstance(usage, dict):
                    state["token_usage"] = usage
                status = str(payload.get("status") or "").upper()
                if status in {"ERROR", "CANCELED"}:
                    result.turn_failed = True
                    err = payload.get("error")
                    msg = err.get("message") if isinstance(err, dict) else err
                    result.turn_failed_reason = (
                        msg.strip()[:500] if isinstance(msg, str) and msg.strip() else status
                    )

    def _stderr_reader() -> None:
        for line in proc.stderr:
            stderr_lines.append(line)
            try:
                live_err.write(line)
                live_err.flush()
            except Exception:  # noqa: BLE001
                pass

    t_out = threading.Thread(target=_stdout_reader, daemon=True)
    t_err = threading.Thread(target=_stderr_reader, daemon=True)
    t_out.start()
    t_err.start()

    timer: threading.Timer | None = None
    if EARLY_FAIL_S > 0:
        def _report60s() -> None:
            chars = sum(len(line) for line in list(stdout_lines))
            event_count = len(stdout_lines)
            tail_head = (stdout_lines[-1][:200] if stdout_lines else "")
            result.report60s_chars = chars
            print(
                f"[REPORT60s: gemini] chars={chars} events={event_count} "
                f"(early-fail-if-0={EARLY_FAIL_S}s)",
                file=sys.stderr,
            )
            _log(cwd, {
                "ts": datetime.now(timezone.utc).isoformat(), "arm": "gemini",
                "status": "report60s", "chars": chars, "events": event_count,
                "tail_head": tail_head,
            })
            if event_count == 0:
                result.early_failed = True
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        timer = threading.Timer(EARLY_FAIL_S, _report60s)
        timer.start()

    def _native_wait(t: float | None) -> bool:
        try:
            proc.wait(timeout=t)
            return True
        except subprocess.TimeoutExpired:
            return False

    outcome = _wait_idle(
        is_done=lambda: proc.poll() is not None,
        get_output_count=lambda: len(stdout_lines),
        native_wait=_native_wait,
        idle_timeout_s=IDLE_TIMEOUT_S,
    )
    if timer:
        timer.cancel()

    if outcome == "idle":
        result.idle_failed = True
        print(
            f"[ARM-IDLE: gemini] 閒置超過 {IDLE_TIMEOUT_S}s 沒有新輸出、中止",
            file=sys.stderr,
        )
        try:
            proc.kill()
        except Exception as exc:  # noqa: BLE001
            print(f"[ARM-IDLE: gemini] kill 例外：{exc}", file=sys.stderr)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass

    t_out.join(timeout=5)
    t_err.join(timeout=5)
    live_out.close()
    live_err.close()

    rc = proc.returncode if proc.returncode is not None else -1
    result.exit = rc
    result.raw_stdout = "".join(list(stdout_lines))
    result.raw_stderr = "".join(list(stderr_lines))
    result.verdict_text = _strip_terminal(
        str(state["final_response"]) or "".join(list(partial_texts))
    )
    result.token_usage = state["token_usage"]
    result.unknown_event_lines = int(state["unknown_lines"])


# ---- rate-limit 偵測 ----
def _is_rate_limited(stdout: str, stderr: str) -> bool:
    """掃 stdout + stderr 末尾 2000 字找 rate-limit pattern。"""
    tail = (stdout[-2000:] if stdout else "") + "\n" + (stderr[-2000:] if stderr else "")
    return bool(_RATE_LIMIT_RE.search(tail))


# ---- log + trace ----
def _log(cwd: Path, rec: dict) -> None:
    """寫 per-arm jsonl 防雙臂並行 race；`--merge-log` 原生合併到 master `.rsx/run/council/log.jsonl`。

    v0.7.0：functional state 全 ignored、路徑改 `.rsx/run/council/`（functional-state-no-git、
    ADR-08 supersede ADR-07）。mkdir(parents=True) 自舉、init 不預建。

    add-muse-command：每筆 rec 一律補 `command`（不覆蓋呼叫端已顯式帶的值），供
    `_merge_log()` 合併時過濾掉並行跑的 muse 行。
    """
    d = cwd / ".rsx" / "run" / "council"
    d.mkdir(parents=True, exist_ok=True)
    arm = rec.get("arm", "unknown")
    rec.setdefault("command", COMMAND)
    with (d / f"log.{arm}.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


# cut-prompt-duplication-and-grill-explore：固定枚舉、不用 glob（避免誤吃 master log 自己
# 或 self-check 遺留的雜項 jsonl 檔）。
_MERGE_ARMS = ("codex", "gemini", "claude")


def _merge_log(cwd: Path) -> int:
    """把 per-arm log 合併進 master `.rsx/run/council/log.jsonl`，程式碼原生實作、不靠 AI 手動組 JSON。

    跳過 `command == "muse"` 的行（防與 `/sle:muse` 並行跑時誤併）；以 `ts` 去重，只 append
    本次真正新增的行。per-arm 檔或 master 檔不存在時視為 0 行 / 空去重集合，不 raise。
    """
    d = cwd / ".rsx" / "run" / "council"
    master = d / "log.jsonl"
    seen_ts: set[str] = set()
    if master.exists():
        for line in master.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                seen_ts.add(json.loads(line).get("ts", ""))
            except (json.JSONDecodeError, ValueError):
                continue
    new_lines: list[str] = []
    for arm in _MERGE_ARMS:
        per_arm = d / f"log.{arm}.jsonl"
        if not per_arm.exists():
            continue
        for line in per_arm.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if rec.get("command") == "muse":
                continue
            ts = rec.get("ts", "")
            if ts in seen_ts:
                continue
            seen_ts.add(ts)
            new_lines.append(json.dumps(rec, ensure_ascii=False))
    if new_lines:
        d.mkdir(parents=True, exist_ok=True)
        with master.open("a", encoding="utf-8") as f:
            for line in new_lines:
                f.write(line + "\n")
    print(f"[MERGE-LOG] merged {len(new_lines)} new line(s) into {master}")
    return 0


def _write_trace(cwd: Path, arm: str, prompt: str, result: _ArmResult, status: str) -> str:
    """寫 structured trace；可調 SLE_COUNCIL_TRACE=0 關（隱私逃生口）。

    v0.7.0：trace 落 `.rsx/run/council/traces/`（functional-state-no-git）。
    """
    if not COUNCIL_TRACE:
        return ""
    d = cwd / ".rsx" / "run" / "council" / "traces"
    d.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    # add-muse-command：非 default command 檔名加中段防覆蓋；review 保持既有 `{ts}-{arm}.log`
    stem = f"{ts}-{arm}" if COMMAND == "review" else f"{ts}-{COMMAND}-{arm}"
    path = d / f"{stem}.log"
    token_usage_str = json.dumps(result.token_usage, ensure_ascii=False) if result.token_usage else "null"
    parts = [
        f"# council_trace arm={arm} status={status}",
        f"# ts={ts} exit={result.exit} elapsed_s={result.elapsed_s:.2f} retry_count={result.retry_count}",
        f"# token_usage={token_usage_str}",
        f"# prompt_total_len={len(prompt)} prompt_head_len=0 (redacted)",
        f"# phase={result.phase} recovery={json.dumps(result.recovery, ensure_ascii=False)}",
        f"# unknown_event_lines={result.unknown_event_lines}",
        "",
        "## PROMPT HEAD (redacted)",
        "[redacted]",
        "",
        "## STDOUT (cap 1MB, newline-bounded)",
        _truncate_cap(result.raw_stdout),
        "",
        "## STDERR (cap 1MB, newline-bounded)",
        _truncate_cap(result.raw_stderr),
    ]
    try:
        path.write_text("\n".join(parts), encoding="utf-8")
        return str(path)
    except Exception as exc:  # noqa: BLE001
        print(f"[TRACE-WRITE-FAIL: {arm}] {exc}", file=sys.stderr)
        return ""


CLAUDE_ARM_MODEL = "sonnet"   # 別拿掉：不 pin 就吃 ~/.claude/settings.json 的 model（本機是 opus）——
# 席位該花多少與跑什麼模型，不能跟著駕駛自己的偏好漂移。用別名而非型號：CLI 永遠解析成該家族最新版。
CLAUDE_ARM_EFFORT = "xhigh"   # 合法值 low/medium/high/xhigh/max（實測 --effort 亂填會被忽略並用預設）。
# 審查席要的是想得深，不是省 token；要降先降這格。


def _claude_argv(claude_bin: str) -> list[str]:
    # stream-json 才有 mid-run 事件讓閒置看門狗判斷死活（舊 `json` 格式做完才一次吐）；
    # `-p` 模式下 stream-json 必須搭 `--verbose`，否則 CLI 直接報錯退出（2026-09-29 實測）。
    return [claude_bin, "-p", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
            "--permission-mode", "plan",
            "--model", CLAUDE_ARM_MODEL, "--effort", CLAUDE_ARM_EFFORT]


def _claude_init_event(raw: str) -> dict:
    """取 stream-json 第一條 init 事件——CLI 在裡面自報 `apiKeySource` 與 `model`。

    這是**唯一**能反駁「council 自稱在用 key／在用 pin 的模型」的證據來源：
    `status=billing_mode` 那筆是 spawn 前用我們自己的狀態算的，PATH 過濾壞了照樣寫 api_key。"""
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except (ValueError, TypeError):
            continue
        if isinstance(obj, dict) and obj.get("subtype") == "init":
            return obj
    return {}


def _run_claude(prompt: str, cwd: Path, result: _ArmResult) -> None:
    """claude 審查臂（add-claude-arm、ADR-22）。headless `claude -p --output-format stream-json`，
    事件即時 tee 到 live log，與 codex／gemini 共用閒置看門狗：有輸出就不截斷、閒置超過
    `IDLE_TIMEOUT_S` 才中止（exit 7）。不套 60s 早夭（沿用既有決定）。owned process lease
    保證中止或正常結束時都連子孫一起收回，收不回就 PAUSE。"""
    claude_env = _claude_env()
    claude_env["PATH"] = _claude_arm_path(claude_env)
    _log(cwd, {"ts": datetime.now(timezone.utc).isoformat(), "arm": "claude", "status": "billing_mode",
               "billing": "api_key" if _claude_arm_api_key() else "shim_oauth"})
    claude_bin = _resolve_trusted_binary("claude", claude_env.get("PATH"))
    if not claude_bin:
        raise _ArmUnavailable("claude CLI 不在 PATH")
    try:
        lease = _ClaudeProcessLease.start(_claude_argv(claude_bin), cwd, claude_env)
    except _ArmLifecycleFailure as exc:
        result.phase = "PAUSE"
        result.recovery = exc.recovery
        raise
    proc = lease.proc
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

    live_out = _setup_live_log(cwd, "claude")
    live_err = _setup_live_log(cwd, "claude", ".err")
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []

    def _reader(stream, lines: list[str], live) -> None:
        for line in stream:
            lines.append(line)
            try:
                live.write(line); live.flush()
            except Exception:  # noqa: BLE001
                pass

    t_out = threading.Thread(target=_reader, args=(proc.stdout, stdout_lines, live_out), daemon=True)
    t_err = threading.Thread(target=_reader, args=(proc.stderr, stderr_lines, live_err), daemon=True)
    t_out.start()
    t_err.start()
    # 同 codex impl-review C-1：reader 先啟動才寫 stdin。寫不進去（子程序已先退出）比照
    # communicate() 忽略，交給下面的結束碼／輸出分類。
    try:
        proc.stdin.write(prompt)
        proc.stdin.close()
    except OSError:
        pass

    def _native_wait(t: float | None) -> bool:
        try:
            proc.wait(timeout=t)
            return True
        except subprocess.TimeoutExpired:
            return False

    outcome = _wait_idle(
        is_done=lambda: proc.poll() is not None,
        get_output_count=lambda: len(stdout_lines),
        native_wait=_native_wait,
        idle_timeout_s=IDLE_TIMEOUT_S,
    )
    if outcome == "idle":
        result.idle_failed = True
        print(f"[ARM-IDLE: claude] 閒置超過 {IDLE_TIMEOUT_S}s 沒有新輸出、中止", file=sys.stderr)
        cleanup_ok = lease.terminate_tree()
    else:
        cleanup_ok = lease.close()
    # owned scope 收回後子孫都已結束，pipe 才等得到 EOF；join 有上限防 POSIX 殘留 handle。
    t_out.join(timeout=5)
    t_err.join(timeout=5)
    live_out.close()
    live_err.close()
    result.raw_stdout = "".join(stdout_lines)
    result.raw_stderr = "".join(stderr_lines)
    # 拿 CLI 的自報對帳我們自己的宣稱（上面那筆 billing_mode 是 spawn 前自己算的，不是證據）：
    # 宣告用 key 就必須看到 apiKeySource=ANTHROPIC_API_KEY；宣告 sonnet 席位，model 就要含這個家族名
    _init = _claude_init_event(result.raw_stdout)
    if _init:
        _src = str(_init.get("apiKeySource") or "")
        _model = str(_init.get("model") or "")
        _bad = []
        if _claude_arm_api_key() and _src != "ANTHROPIC_API_KEY":
            _bad.append(f"宣告用 key 但 CLI 自報 apiKeySource={_src or '（無）'}——很可能還在扣訂閱 OAuth")
        if CLAUDE_ARM_MODEL not in _model:
            _bad.append(f"宣告席位 {CLAUDE_ARM_MODEL} 但 CLI 自報 model={_model or '（無）'}——pin 沒生效")
        _log(cwd, {"ts": datetime.now(timezone.utc).isoformat(), "arm": "claude",
                   "status": "arm_selfreport", "api_key_source": _src, "model": _model,
                   "mismatch": _bad or None})
        for _m in _bad:
            print(f"[ARM-SELFREPORT-MISMATCH: claude] {_m}", file=sys.stderr)
    result.recovery = {
        "owner": "claude",
        "scope": lease.scope,
        "root_pid": proc.pid,
        "cleanup": "reaped" if cleanup_ok else "failed",
    }
    if not cleanup_ok:
        result.phase = "PAUSE"
        result.recovery["reason"] = "idle terminate failed" if result.idle_failed else "owned scope close failed"
        raise _ArmLifecycleFailure("claude 無法證明 owned process tree 已收回", result.recovery)
    if result.idle_failed:
        result.exit = proc.returncode if proc.returncode is not None else -1
        return
    proc_stderr = result.raw_stderr
    verdict_text, token_usage, is_error = _parse_claude_json(result.raw_stdout)
    # is_error 或 CLI 非 0 退出 → EXIT_UNAVAILABLE（spec：is_error SHALL 映 3）。走 _ArmUnavailable
    # 既有 except 慣例（不用 `result.exit=3; return`——那會落 run_arm 非 0 分支、因 stdout 非空被重分類為
    # weak(5)、且漏 proc.returncode 檢查讓「非 0 退出但 stdout 有 JSON 無 is_error」誤判 ok。review 兩臂 M-1）。
    if is_error or proc.returncode != 0:
        raise _ArmUnavailable(
            verdict_text or proc_stderr.strip() or f"claude exit={proc.returncode}"
        )
    result.verdict_text = verdict_text
    result.token_usage = token_usage
    result.exit = 0


LIVE_ARM_PROBE_PROMPT = "不要使用任何工具，也不要讀檔。只回覆這五個字：PROBE-OK"


def _live_arm_probe(cwd: Path) -> int:
    """`--live-arm`：真呼一次 claude 臂，補離線 self-check stub 掉的三件事——能不能 spawn、
    憑證來源對不對、plugin 層有沒有載起來。走的是派工時同一支 `_run_claude`，測的就是真路。
    **花錢**：單次約 US$0.43，扣訂閱附的 Claude Platform API 促銷額度；離線 self-check 永不呼叫本函式。"""
    result = _ArmResult()
    try:
        _run_claude(LIVE_ARM_PROBE_PROMPT, cwd, result)
    except _ArmLifecycleFailure as exc:
        print(f"[LIVE-ARM][FAIL] spawn／收回失敗：{exc}", file=sys.stderr)
        return EXIT_PAUSE
    except _ArmUnavailable as exc:
        print(f"[LIVE-ARM][FAIL] 臂起不來：{exc}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    init = _claude_init_event(result.raw_stdout)
    if not init:
        print("[LIVE-ARM][FAIL] 沒有 init 事件——CLI 沒正常起來，spawn 層就是壞的", file=sys.stderr)
        return EXIT_UNAVAILABLE
    src = str(init.get("apiKeySource") or "")
    model = str(init.get("model") or "")
    plugins = init.get("plugins")
    problems = []
    if _claude_arm_api_key() and src != "ANTHROPIC_API_KEY":
        problems.append(f"設了 key 但 CLI 自報 apiKeySource={src or '（無）'}——很可能還在扣訂閱 OAuth")
    if CLAUDE_ARM_MODEL not in model:
        problems.append(f"宣告席位 {CLAUDE_ARM_MODEL} 但 CLI 自報 model={model or '（無）'}——pin 沒生效")
    if not isinstance(plugins, list):
        problems.append(f"plugins 欄位是 {type(plugins).__name__} 不是 list——plugin 層沒載起來")
    names = [str(p.get("name")) for p in plugins if isinstance(p, dict)] if isinstance(plugins, list) else []
    cost = (result.token_usage or {}).get("total_cost_usd")
    if cost is None:  # total_cost_usd 落在 result 事件頂層、不在 usage 裡
        for _line in result.raw_stdout.splitlines():
            if '"total_cost_usd"' in _line:
                try:
                    cost = json.loads(_line.strip()).get("total_cost_usd")
                except (ValueError, TypeError):
                    pass
    _log(cwd, {"ts": datetime.now(timezone.utc).isoformat(), "arm": "claude", "status": "live_arm_probe",
               "api_key_source": src, "model": model, "plugin_count": len(names),
               "sle_plugin": "sle" in names, "claude_code_version": str(init.get("claude_code_version") or ""),
               "cost_usd": cost, "problems": problems or None})
    print(f"[LIVE-ARM] spawn OK｜apiKeySource={src or '（無）'}｜model={model or '（無）'}｜"
          f"plugins={len(names)}（含 sle：{'是' if 'sle' in names else '否'}）｜"
          f"claude {init.get('claude_code_version')}｜cost_usd={cost}")
    for _p in problems:
        print(f"[LIVE-ARM][FAIL] {_p}", file=sys.stderr)
    return EXIT_OK if not problems else EXIT_UNAVAILABLE


# ---- 主 dispatch ----
def _run_one(
    arm: str, prompt: str, cwd: Path, result: _ArmResult,
    model: str = "", effort: str = "", append_live_log: bool = False,
) -> None:
    # argv/PTY dispatch is already a possible request boundary for non-Codex arms.
    if not result.in_flight:
        result.phase = "IN_FLIGHT"
        result.in_flight = True
    if arm == "codex":
        _run_codex_json(prompt, cwd, result, model=model, effort=effort, append_live_log=append_live_log)
    elif arm == "gemini":
        _run_gemini(prompt, cwd, result)
    elif arm == "claude":
        _run_claude(prompt, cwd, result)
    else:
        raise _ArmUnavailable(f"未知 arm {arm}")


def _ladder_rungs_for(arm: str) -> list[tuple[str, str]]:
    """add-codex-model-ladder design D1／D5：階梯只對 codex 臂生效；`SLE_CODEX_MODEL`
    （pin）非空時停用階梯（單獨測某個模型時不該被階梯靜默切走）。回傳空 list 代表
    「這次只跑一級、不走階梯」，由呼叫端統一處理成單級迴圈（逐字等價既有行為）。"""
    if arm != "codex" or SLE_CODEX_MODEL:
        return []
    return MODEL_LADDER


def _should_advance_rung(exit_code: int, result: _ArmResult) -> bool:
    """add-codex-model-ladder design D3：換級判定不是看 exit code 本身，是看「這一級
    有沒有產出答案」。換級與健康探針豁免共用同一個 `phase` 判準（design D3 末段），
    不各自寫一份。"""
    if exit_code in (EXIT_UNAVAILABLE, EXIT_RATE_LIMIT, EXIT_SILENT):
        return True
    if exit_code == EXIT_WEAK:
        # weak 且完全沒有答案（verdict 空）與 silent 同義、換級；weak 但確實答了（只是短）
        # 不換——業界共識不把輸出品質納入 fallback。
        return not result.verdict_text.strip()
    if exit_code == EXIT_PAUSE:
        # phase == "PAUSE"：Headroom preflight／repair 或 dispatcher 自身例外判定的
        # 「換模型也沒用」，不換級。phase != "PAUSE"：in-flight 未分類失敗的 fallback，換級。
        return result.phase != "PAUSE"
    return False


def _run_rung(
    arm: str, prompt: str, cwd: Path,
    model: str, effort: str, dispatch_state: dict[str, int],
) -> tuple[_ArmResult, int, str]:
    """add-codex-model-ladder design D2：執行單一級的派工與分類，內部吸收
    `_ArmUnavailable` 等例外，不再往上拋；回傳 `(result, exit_code, status)`。
    `dispatch_state["n"]` 是本次 `run_arm` 呼叫內累計的實際派工次數（跨級與級內
    rate-limit 重試共用同一個計數器）——第一次派工用 `"w"` truncate live log、
    之後每次派工（無論是換級還是同級重試）都 append + 分級標記（design D10）。
    沒有時間預算（2026-09-29）：rate-limit 重試一律照做，不因「剩餘時間不足」略過。"""
    t0 = time.monotonic()
    result = _ArmResult()
    retry_count = 0
    status = "unknown"
    # ship review C-2（兩個審查席位獨立發現、其中一席附可執行重現）：級內 rate-limit 重試的
    # except 分支已經定案分類（unavailable／pause），但控制流會繼續往下走進通用分類
    # 鏈；重試用的是全新的 `_ArmResult()`，stdout 與 verdict 都是空的，於是命中「無輸出 →
    # transport_fail」把已定案的 exit 覆寫成 3。最嚴重的是 `EXIT_PAUSE`(8) 被蓋成 3——
    # `_should_advance_rung` 對 3 判定換級，於是 design D3 明文要求「不換級」的 dispatcher
    # 自身例外，反而會拿下一級去重演同一個崩潰。用旗標讓分類鏈對已定案的結果短路。
    retry_terminal_status = ""

    try:
        is_first_dispatch = dispatch_state["n"] == 0
        dispatch_state["n"] += 1
        _run_one(arm, prompt, cwd, result, model=model, effort=effort, append_live_log=not is_first_dispatch)

        # rate-limit 偵測 → retry 1 次（既有同模型單次重試）。已帶已知死亡標記（早夭／
        # 閒置／哨兵／turn.failed）的 result 不進 retry。design D2a：MUST NOT 用
        # `not result.in_flight` 當前置條件——`_run_one` 派工前一律把 in_flight 設真，
        # 這個守衛恆假，會讓 rate-limit 重試永遠不會發生（本 change 修復的三個死碼之一）。
        if result.exit != 0 and not _has_known_failure_marker(result) and _is_rate_limited(result.raw_stdout, result.raw_stderr):
            if RATE_LIMIT_RETRY_S > 0:
                print(
                    f"[RATE-LIMIT: {arm}] 偵測到 rate-limit pattern、sleep {RATE_LIMIT_RETRY_S}s retry 1 次",
                    file=sys.stderr,
                )
                time.sleep(RATE_LIMIT_RETRY_S)
                retry_count = 1
                # fresh result for retry
                result = _ArmResult()
                dispatch_state["n"] += 1
                try:
                    _run_one(arm, prompt, cwd, result, model=model, effort=effort, append_live_log=True)
                    if result.exit != 0 and _is_rate_limited(result.raw_stdout, result.raw_stderr):
                        result.exit = EXIT_RATE_LIMIT
                except _ArmLifecycleFailure as exc:
                    print(f"[RETRY-ORPHAN-REAP-FAILED: {arm}] {exc}", file=sys.stderr)
                    result.phase = "PAUSE"
                    result.recovery = exc.recovery
                    result.exit = EXIT_PAUSE
                    retry_terminal_status = "orphan_reap_failed"
                except _ArmUnavailable as exc:
                    print(f"[RETRY-UNAVAILABLE: {arm}] {exc}", file=sys.stderr)
                    result.exit = EXIT_UNAVAILABLE
                    retry_terminal_status = "unavailable"
                except Exception as exc:  # noqa: BLE001 — dispatcher 自身 bug，換模型會撞同段程式碼
                    result.phase = "PAUSE"
                    result.recovery = {"reason": type(exc).__name__, "in_flight": result.in_flight}
                    result.exit = EXIT_PAUSE
                    retry_terminal_status = "pause"
            else:
                result.exit = EXIT_RATE_LIMIT

        result.retry_count = retry_count
        result.elapsed_s = time.monotonic() - t0

        # A zero exit only proves the child stopped cleanly.  Validate the
        # parsed response before marking the arm successful. tasks 2.0b（第四處）：
        # `in_flight` 派工前一律真、`and result.in_flight` 恆真無行為差異，改純 exit==0。
        if result.exit == 0:
            result.phase = "POST_FLIGHT_VERIFY"

        # 分類鏈順序（design.md D2a 修好後的順序，MUST NOT 再依 in_flight 二分）：
        # 1. 早夭／閒置 → EXIT_SILENT
        # 2. turn.failed／哨兵 → EXIT_UNAVAILABLE（工具自己講明它失敗了，不受 --min-chars
        #    影響、不被 muse 保全繞過）
        # 3. rate-limit → EXIT_RATE_LIMIT
        # 4. exit == 0 → 長度閘門
        # 5. exit != 0 且完全沒有 stdout 也沒有 verdict → transport_fail
        # 6. exit != 0 且 verdict 非空 → muse 保全（ok_partial）／其餘 weak
        # 7. 以上皆不符（exit != 0、有 stdout 雜訊但沒有 verdict）→ 未分類 PAUSE。
        #    不再依 `in_flight` 二分：能走到這裡必然已經派工過（派工前失敗會拋
        #    _ArmUnavailable、由 except 分支處理、到不了這裡），「否則 UNAVAILABLE」
        #    是不可達分支，直接刪掉。
        if retry_terminal_status:
            # 級內重試自己拋例外時，分類已在 except 分支定案，MUST NOT 再讓通用分類鏈
            # 對這個空 result 重新歸類（見上方 `retry_terminal_status` 宣告處的說明）。
            status = retry_terminal_status
        elif result.early_failed or result.idle_failed:
            result.exit = EXIT_SILENT
            status = "silent"
        elif result.turn_failed or _is_error_sentinel(result.verdict_text):
            result.exit = EXIT_UNAVAILABLE
            status = "transport_fail"
        elif result.exit == EXIT_RATE_LIMIT:
            status = "rate_limit"
        elif result.exit == 0:
            # ship review M-1 修法：verdict 完全為空要獨立判定，MUST NOT 只靠長度閘門。
            # muse 傳 `--min-chars 0` 時 `0 < 0` 為假，空答案會被放行成 EXIT_OK——那是
            # 「臂什麼都沒產出」卻回報成功，呼叫端會以為席位已完成而不補位。tasks 4.1 只
            # 修了 `exit != 0` 的保全分支，這條 `exit == 0` 的路徑是同一顆 bug 的另一半。
            # 判為 weak（非 unavailable）讓階梯依既有規則換級：空 verdict 的 weak 要續下一級。
            if not result.verdict_text.strip():
                result.exit = EXIT_WEAK
                status = "weak"
            elif len(result.verdict_text) < MIN_VERDICT_CHARS:
                result.exit = EXIT_WEAK
                status = "weak"
            else:
                status = "ok"
        elif not result.raw_stdout.strip() and not result.verdict_text.strip():
            result.exit = EXIT_UNAVAILABLE
            status = "transport_fail"
        elif result.verdict_text.strip():
            if COMMAND == "muse":
                # add-muse-command：非 0 但有輸出，muse 發想不該被誤判失敗（review/drift 仍走 weak）。
                # tasks 4.1：保全 SHALL 要求 verdict 本身非空（上面 elif 已守住）。
                result.exit = EXIT_OK
                status = "ok_partial"
            else:
                result.exit = EXIT_WEAK
                status = "weak"
        else:
            # design D2a 第 7 條：exit != 0、有 stdout 雜訊但沒有 verdict，未分類 PAUSE。
            result.exit = EXIT_PAUSE
            status = "pause"

        # 印 verdict。tasks 3.11：閒置中止時不把半截內容印到 stdout——呼叫端拿到失敗
        # exit code 卻同時收到看似完整的破碎內容容易誤判；內容仍留在 trace 與 log。
        if result.verdict_text and not result.idle_failed:
            print(result.verdict_text)

        # transport-fail / silent / rate-limit：印 stderr_head 給主代理看根因
        if result.exit in (EXIT_UNAVAILABLE, EXIT_SILENT, EXIT_RATE_LIMIT):
            # codex impl-review m-1 修法：strip terminal codes 防 ANSI/OSC 汙染主代理可讀性
            head = _strip_terminal(result.raw_stderr or "")[:500]
            turn_failed_note = f" turn_failed_reason={result.turn_failed_reason!r}" if result.turn_failed else ""
            print(
                f"[ARM-{status.upper()}: {arm}] exit={result.exit} stderr_head={head!r}{turn_failed_note}",
                file=sys.stderr,
            )

    except _ArmLifecycleFailure as exc:
        print(f"[ARM-ORPHAN-REAP-FAILED: {arm}] {exc}", file=sys.stderr)
        result.phase = "PAUSE"
        result.recovery = exc.recovery
        result.exit = EXIT_PAUSE
        status = "orphan_reap_failed"
        result.elapsed_s = time.monotonic() - t0
    except _ArmUnavailable as exc:
        print(f"[ARM-UNAVAILABLE: {arm}] {exc}", file=sys.stderr)
        if result.phase == "PAUSE" or result.exit == EXIT_PAUSE:
            result.exit = EXIT_PAUSE
            status = "pause"
        else:
            result.exit = EXIT_UNAVAILABLE
            status = "unavailable"
        result.elapsed_s = time.monotonic() - t0
    except Exception as exc:  # noqa: BLE001 — unknown controller/runtime failure，換模型會撞同段程式碼、不換級
        result.phase = "PAUSE"
        result.recovery = {"reason": type(exc).__name__, "in_flight": result.in_flight}
        result.exit = EXIT_PAUSE
        status = "pause"
        result.elapsed_s = time.monotonic() - t0

    return result, result.exit, status


def run_arm(arm: str, prompt: str, cwd: Path, enforce_recovery: bool = False) -> int:
    """design D2：Headroom preflight（迴圈外、只跑一次）→ 解析階梯 → 迴圈呼叫
    `_run_rung` → 依 exit_code 決定續下一級或結束 → 收尾（健康探針、log）。非 codex
    臂與未設定階梯時只跑一級，控制流與階梯導入前逐字等價。"""
    ts = datetime.now(timezone.utc).isoformat()
    t0 = time.monotonic()

    if enforce_recovery and _arm_uses_headroom(arm):
        preflight_result = _ArmResult()
        if not _preflight_arm(arm, cwd, preflight_result):
            elapsed_s = time.monotonic() - t0
            rec = {
                "ts": ts, "arm": arm, "status": "pause",
                "exit": EXIT_PAUSE, "elapsed_s": round(elapsed_s, 1),
                "chars": 0, "retry_count": 0, "stderr_head": "", "trace_path": "",
                "token_usage": None, "report60s_chars": None, "unknown_event_lines": 0,
                "turn_failed_reason": "", "health_probe": "",
                "phase": preflight_result.phase, "recovery": preflight_result.recovery,
                "rungs": [],
            }
            _log(cwd, rec)
            print(_preflight_pause_message(arm, preflight_result.recovery), file=sys.stderr)
            return EXIT_PAUSE

    # 2026-09-29：兩級不再共用時間預算。第一級因閒置或失敗結束就一定開第二級——舊設計
    # 讓第一級可吃光整臂預算，「第一級跑太久」正好是保證第二級永遠跑不到的那種失敗（F116）。
    ladder_rungs = _ladder_rungs_for(arm)
    rungs = ladder_rungs or [("", "")]
    dispatch_state = {"n": 0}
    rung_records: list[dict] = []
    result: _ArmResult | None = None
    exit_code = EXIT_PAUSE
    status = "unknown"

    for idx, (model, effort) in enumerate(rungs):
        result, exit_code, status = _run_rung(arm, prompt, cwd, model, effort, dispatch_state)
        rung_records.append({
            "rung": idx + 1, "model": model, "effort": effort,
            "status": status, "exit": exit_code, "elapsed_s": round(result.elapsed_s, 1),
            "stderr_head": _strip_terminal(result.raw_stderr or "")[:500],
            "turn_failed_reason": result.turn_failed_reason,
        })
        if idx == len(rungs) - 1 or not _should_advance_rung(exit_code, result):
            break

    assert result is not None  # rungs 至少一級，迴圈至少執行一次

    elapsed_s = time.monotonic() - t0

    # design.md D3／D6：探針只在階梯耗盡後執行一次，涵蓋所有走到這裡的控制流；
    # 成功路徑（exit_code < 3）完全不觸發。EXIT_PAUSE 的排除只適用於 Headroom
    # preflight/repair 或 dispatcher 自身例外判定的 PAUSE（`phase == "PAUSE"`）——
    # 那種情況下探針去查的是同一層基礎設施，再跑一次是重複勞動；未分類的
    # in-flight PAUSE fallback（phase 不是 "PAUSE"）正是探針最該介入診斷的情況。
    skip_probe = exit_code == EXIT_PAUSE and result.phase == "PAUSE"
    health_probe = _run_health_probe(arm) if exit_code >= 3 and not skip_probe else ""

    trace_path = _write_trace(cwd, arm, prompt, result, status)

    # design D4：多級時印一份可讀摘要，判讀「各級死法是否相同」。
    if len(rung_records) > 1:
        shapes = {(r["status"], r["exit"]) for r in rung_records}
        same_shape_note = (
            "  各級死法相同（可能為路由或站方問題，非單一模型渠道問題）"
            if len(shapes) == 1 else ""
        )
        summary_lines = [
            f"  rung{r['rung']} model={r['model'] or '(default)'} effort={r['effort'] or '(default)'} "
            f"status={r['status']} exit={r['exit']} elapsed={r['elapsed_s']}s"
            for r in rung_records
        ]
        print(
            f"[LADDER-SUMMARY: {arm}]\n" + "\n".join(summary_lines) + (f"\n{same_shape_note}" if same_shape_note else ""),
            file=sys.stderr,
        )

    rec = {
        "ts": ts, "arm": arm, "status": status,
        "exit": exit_code, "elapsed_s": round(elapsed_s, 1),
        "chars": len(result.verdict_text),
        "retry_count": result.retry_count,
        # codex impl-review m-1 修法：stderr_head SHALL strip terminal codes
        "stderr_head": _strip_terminal(result.raw_stderr or "")[:500],
        "trace_path": trace_path,
        "token_usage": result.token_usage,
        "report60s_chars": result.report60s_chars,
        "unknown_event_lines": result.unknown_event_lines,
        "turn_failed_reason": result.turn_failed_reason,
        "health_probe": health_probe,
        "phase": result.phase,
        "recovery": result.recovery,
        "rungs": rung_records,
        **_ledger_fields(prompt, result.verdict_text),  # check_goal_ledger.py 審查帳
    }
    _log(cwd, rec)
    return exit_code


# ---- self-check ----
def _self_check() -> int:
    """Inline tests，不調 real codex/agy。"""
    import tempfile

    global HEALTH_PROBE_CMD
    global _resolve_trusted_binary, _known_binary_candidates, _claude_env
    global _codex_argv, _claude_argv, IDLE_TIMEOUT_S  # 79-83 用真子程序假臂時要暫時改寫
    global _run_capture  # fix-council-preflight-hang：preflight/repair 改走 _run_capture
    global _CAPTURE_DIR_NAME  # 70b③(ii) 要暫時指到一個不可信的路徑測 fail-closed

    # task 5.13 monkeypatch `_run_gemini` 較晚才需要，但 `_run_gemini` 在 case 6 已被
    # 呼叫（唯讀）——`global` 宣告 MUST 在函式內任何使用之前，故提前在此宣告一次。
    global _run_gemini

    # 1. log per-arm 分流
    with tempfile.TemporaryDirectory() as td:
        cwd = Path(td)
        _log(cwd, {"ts": "t", "arm": "test", "status": "ok"})
        logf = cwd / ".rsx" / "run" / "council" / "log.test.jsonl"
        assert logf.exists() and logf.read_text(encoding="utf-8").count("\n") == 1, "per-arm log 寫入 .rsx/run/council/"
        # 反向驗：functional 不在舊路徑 .sle/ 或 .rsx/council/
        assert not (cwd / ".sle" / "council_log.test.jsonl").exists(), "log 不應寫 .sle/"
        assert not (cwd / ".rsx" / "council" / "log.test.jsonl").exists(), "log 不應寫 .rsx/council/（v0.6.0 已廢、ADR-08）"

    # 1b. _write_trace 反向 assert（plan review Codex Major #1 採納）
    import tempfile as _tmp
    with _tmp.TemporaryDirectory() as td:
        cwd = Path(td)
        result = _ArmResult()
        result.exit = 0
        result.elapsed_s = 0.1
        path = _write_trace(cwd, "test", "p", result, "ok")
        if COUNCIL_TRACE:
            assert path and (cwd / ".rsx" / "run" / "council" / "traces").is_dir(), "trace 寫 .rsx/run/council/traces/"
            assert not (cwd / ".sle" / "council_traces").exists(), "trace 不應寫 .sle/council_traces/"
            assert not (cwd / ".rsx" / "council" / "traces").exists(), "trace 不應寫 .rsx/council/traces/（v0.6.0 已廢）"

    # 2. 終端碼 strip
    assert _strip_terminal("\x1b]0;title\x07\x1b[31mPASS\x1b[0m\r\n") == "PASS", "ANSI/OSC strip"

    # 3. truncate_cap newline boundary（gemini m-2）
    text = ("hello\n" * 1000) + ("X" * (2 * TRACE_CAP_BYTES))
    truncated = _truncate_cap(text, cap=100)
    assert "\n" in truncated and "[truncated" in truncated, "size cap newline boundary"
    # 確保不在 X 中間切（最後字元應該是 newline 或文字、非 'X'）
    assert truncated.endswith(" bytes]") or not truncated.split("\n")[-2].endswith("X"), \
        "size cap 不切壞 line"

    # 4. rate-limit 偵測
    assert _is_rate_limited("", "Rate limit exceeded for org-xxx"), "rate-limit stderr"
    assert _is_rate_limited("HTTP/1.1 429 Too Many Requests", ""), "429 stdout"
    assert _is_rate_limited("", "quota exceeded"), "quota stderr"
    assert not _is_rate_limited("normal output", "normal stderr"), "normal not flagged"

    # 5. 未知 arm → unavailable
    with tempfile.TemporaryDirectory() as td:
        assert run_arm("nonexistent-arm", "x", Path(td)) == EXIT_UNAVAILABLE, "unknown arm"

    # 6. gemini model pin 與 prompt 長度預檢
    global SLE_GEMINI_MODEL
    _orig_gemini_model = SLE_GEMINI_MODEL
    SLE_GEMINI_MODEL = "gemini-test-model"
    try:
        _argv = _gemini_argv("agy", "prompt", Path("workspace"))
        assert _argv[_argv.index("--mode") + 1] == "plan", \
            "Gemini review arms MUST start in read-only plan mode"
        assert "--dangerously-skip-permissions" not in _argv, \
            "Gemini review arms MUST NOT auto-approve tool permissions"
        assert _argv.count("--model") == 1 and _argv[_argv.index("--model") + 1] == SLE_GEMINI_MODEL, \
            "SLE_GEMINI_MODEL 非空時必須顯式傳給 agy"
        assert _argv[_argv.index("--output-format") + 1] == "stream-json", \
            "Gemini 臂必須走 agy 原生 stream-json，不能再依賴 pywinpty"
        assert "--print-timeout" not in _argv, \
            "Gemini 臂不得傳 --print-timeout（那是 agy 自己的總時長上限，會砍掉還在產出的臂）"
    finally:
        SLE_GEMINI_MODEL = _orig_gemini_model

    # 6b. 無 pywinpty 的 stdlib Popen 路徑仍可解析 Gemini result event。
    import io as _gemini_io

    class _FakeGeminiProcess:
        def __init__(self, *_args, **_kwargs):
            events = [
                {"event": "init", "init": {"model": "gemini-test-model"}},
                {"event": "step_update", "step_update": {"text_delta": "GEMINI_STDLIB_OK"}},
                {
                    "event": "result",
                    "result": {
                        "status": "SUCCESS",
                        "response": "GEMINI_STDLIB_OK\n",
                        "usage": {"total_tokens": 2},
                    },
                },
            ]
            self.stdout = _gemini_io.StringIO("".join(json.dumps(e) + "\n" for e in events))
            self.stderr = _gemini_io.StringIO("")
            self.returncode = None
            self.pid = 424242  # fix-council-preflight-hang：dispatch_start receipt 要讀 proc.pid

        def wait(self, timeout=None):
            self.returncode = 0
            return 0

        def poll(self):
            return self.returncode

        def kill(self):
            self.returncode = -9

    _orig_gemini_popen = subprocess.Popen
    _orig_gemini_which = shutil.which
    def _fake_gemini_which(name, path=None):
        assert name == "agy", f"Gemini resolver 應查詢 agy，實際收到 {name!r}"
        return "agy"

    subprocess.Popen = _FakeGeminiProcess
    shutil.which = _fake_gemini_which
    try:
        with tempfile.TemporaryDirectory() as td:
            r = _ArmResult()
            _run_gemini("prompt", Path(td), r)
            assert r.exit == 0 and r.verdict_text == "GEMINI_STDLIB_OK", \
                f"Gemini stdlib stream-json 應成功解析 verdict，實際 exit={r.exit} verdict={r.verdict_text!r}"
            assert r.token_usage == {"total_tokens": 2}, "Gemini result usage 應保留"
    finally:
        subprocess.Popen = _orig_gemini_popen
        shutil.which = _orig_gemini_which

    with tempfile.TemporaryDirectory() as td:
        long_prompt = "x" * (GEMINI_PROMPT_LIMIT + 100)
        # 直接呼 _run_gemini 拿 _ArmUnavailable
        try:
            r = _ArmResult()
            _run_gemini(long_prompt, Path(td), r)
            print("  WARN: 預檢沒擋住 25k prompt（agy 可能不裝、後續 spawn 才掛）", file=sys.stderr)
        except _ArmUnavailable as exc:
            assert "太長" in str(exc), f"預檢訊息應含「太長」、實際 {exc}"

    # 6c-6i (tasks.md 2.1-2.7) add-gemini-arm-error-diagnostics：turn_failed_reason 優先
    # 讀 result event 的 error 欄位、CANCELED/ERROR 判定集合訂正。共用 6b 的 _FakeGeminiProcess
    # 模式，抽成 factory 減少重複。
    def _fake_gemini_events(events):
        class _P:
            def __init__(self, *_a, **_kw):
                self.stdout = _gemini_io.StringIO("".join(json.dumps(e) + "\n" for e in events))
                self.stderr = _gemini_io.StringIO("")
                self.returncode = None
                self.pid = 424243  # dispatch_start receipt 要讀 proc.pid

            def wait(self, timeout=None):
                self.returncode = 0
                return 0

            def poll(self):
                return self.returncode

            def kill(self):
                self.returncode = -9
        return _P

    # 2.1: CANCELED + dict error 超過 500 字元 → 截斷至 500
    subprocess.Popen = _fake_gemini_events([
        {"event": "result", "result": {"status": "CANCELED", "error": {"message": "e" * 600}, "response": ""}},
    ])
    shutil.which = _fake_gemini_which
    try:
        with tempfile.TemporaryDirectory() as td:
            r = _ArmResult()
            _run_gemini("prompt", Path(td), r)
            assert r.turn_failed is True, "2.1：CANCELED + dict error 應標記 turn_failed"
            assert r.turn_failed_reason == ("e" * 600)[:500], \
                f"2.1：turn_failed_reason 應截斷至 500 字元，got len={len(r.turn_failed_reason)}"
    finally:
        subprocess.Popen = _orig_gemini_popen
        shutil.which = _orig_gemini_which

    # 2.2: CANCELED + 純字串 error 501 字元 → 截斷至 500
    subprocess.Popen = _fake_gemini_events([
        {"event": "result", "result": {"status": "CANCELED", "error": "x" * 501, "response": ""}},
    ])
    shutil.which = _fake_gemini_which
    try:
        with tempfile.TemporaryDirectory() as td:
            r = _ArmResult()
            _run_gemini("prompt", Path(td), r)
            assert r.turn_failed_reason == ("x" * 501)[:500], \
                "2.2：純字串 error 應截斷至 500 字元"
            assert len(r.turn_failed_reason) == 500, \
                f"2.2：turn_failed_reason 長度應為 500，got {len(r.turn_failed_reason)}"
    finally:
        subprocess.Popen = _orig_gemini_popen
        shutil.which = _orig_gemini_which

    # 2.2b: 正向分支的頭尾空白要被 strip 掉，不能原樣保留（純字串與 dict 兩種型態）
    for _padded_error in ("  actual  ", {"message": "  actual  "}):
        subprocess.Popen = _fake_gemini_events([
            {"event": "result", "result": {"status": "CANCELED", "error": _padded_error, "response": ""}},
        ])
        shutil.which = _fake_gemini_which
        try:
            with tempfile.TemporaryDirectory() as td:
                r = _ArmResult()
                _run_gemini("prompt", Path(td), r)
                assert r.turn_failed_reason == "actual", \
                    f"2.2b：error={_padded_error!r} 應 strip 頭尾空白後得到 'actual'，got {r.turn_failed_reason!r}"
        finally:
            subprocess.Popen = _orig_gemini_popen
            shutil.which = _orig_gemini_which

    # 2.3: ERROR 且 error 欄位缺失 → fallback 回 status
    subprocess.Popen = _fake_gemini_events([
        {"event": "result", "result": {"status": "ERROR", "response": ""}},
    ])
    shutil.which = _fake_gemini_which
    try:
        with tempfile.TemporaryDirectory() as td:
            r = _ArmResult()
            _run_gemini("prompt", Path(td), r)
            assert r.turn_failed_reason == "ERROR", \
                f"2.3：error 欄位缺失應 fallback 為 status，got {r.turn_failed_reason!r}"
    finally:
        subprocess.Popen = _orig_gemini_popen
        shutil.which = _orig_gemini_which

    # 2.4: ERROR 且 error 為空字串／空 dict／{"message": ""}／純空白／非字串型態 → 皆 fallback 回 status
    for _bad_error in ("", {}, {"message": ""}, "   \t\n", {"message": "  "}, {"message": 1}, [], True):
        subprocess.Popen = _fake_gemini_events([
            {"event": "result", "result": {"status": "ERROR", "error": _bad_error, "response": ""}},
        ])
        shutil.which = _fake_gemini_which
        try:
            with tempfile.TemporaryDirectory() as td:
                r = _ArmResult()
                _run_gemini("prompt", Path(td), r)
                assert r.turn_failed_reason == "ERROR", \
                    f"2.4：error={_bad_error!r} 應 fallback 為 status，got {r.turn_failed_reason!r}"
        finally:
            subprocess.Popen = _orig_gemini_popen
            shutil.which = _orig_gemini_which

    # 2.5: result.error 與 step_update.tool_info.error（巢狀、不同層）並存 → 只取 result.error
    subprocess.Popen = _fake_gemini_events([
        {"event": "step_update", "step_update": {"tool_info": {"error": "unrelated tool error"}}},
        {"event": "result", "result": {"status": "ERROR", "error": "actual result error", "response": ""}},
    ])
    shutil.which = _fake_gemini_which
    try:
        with tempfile.TemporaryDirectory() as td:
            r = _ArmResult()
            _run_gemini("prompt", Path(td), r)
            assert r.turn_failed_reason == "actual result error", \
                f"2.5：應只取 result.error、不受 step_update.tool_info.error 干擾，got {r.turn_failed_reason!r}"
    finally:
        subprocess.Popen = _orig_gemini_popen
        shutil.which = _orig_gemini_which

    # 2.6: 官方 enum 不存在的 FAILED/FAILURE 已從判定集合移除 → turn_failed 維持 False
    for _dead_status in ("FAILED", "FAILURE"):
        subprocess.Popen = _fake_gemini_events([
            {"event": "result", "result": {"status": _dead_status, "response": "ok"}},
        ])
        shutil.which = _fake_gemini_which
        try:
            with tempfile.TemporaryDirectory() as td:
                r = _ArmResult()
                _run_gemini("prompt", Path(td), r)
                assert r.turn_failed is False, \
                    f"2.6：status={_dead_status!r} 已從判定集合移除、turn_failed 應維持 False，got {r.turn_failed}"
        finally:
            subprocess.Popen = _orig_gemini_popen
            shutil.which = _orig_gemini_which

    # 2.7: 端到端經 run_arm("gemini", ...) 驗證分類鏈／stderr／_log() 三條下游都拿到
    # turn_failed_reason，不只是 _ArmResult 欄位本身填對（mock 錨點限於 Popen/which，
    # 不 patch _run_one/_run_gemini/_log，見 tasks.md 2.7）。
    # ship 審實作 round 3 codex M-1：全域 Popen mock 若部署環境設了 SLE_HEALTH_PROBE_CMD，
    # 會連 run_arm 內部呼叫的健康探針 subprocess.run 一起攔截、探針例外被吞掉、case 仍綠但
    # 測不到真實探針路徑——本 case 隔離期間暫時清空 HEALTH_PROBE_CMD，跟其他 case 一樣不測探針。
    import contextlib
    global HEALTH_PROBE_CMD
    _orig_health_probe_cmd_27 = HEALTH_PROBE_CMD
    HEALTH_PROBE_CMD = ""
    subprocess.Popen = _fake_gemini_events([
        {"event": "result", "result": {"status": "CANCELED", "error": "exit status 1536", "response": ""}},
    ])
    shutil.which = _fake_gemini_which
    try:
        with tempfile.TemporaryDirectory() as td:
            _stderr_buf = _gemini_io.StringIO()
            with contextlib.redirect_stderr(_stderr_buf):
                rc = run_arm("gemini", "p", Path(td))
            assert rc == EXIT_UNAVAILABLE, f"2.7：CANCELED+error 應 EXIT_UNAVAILABLE，got {rc}"
            assert "exit status 1536" in _stderr_buf.getvalue(), \
                "2.7：stderr 應含 turn_failed_reason 內容"
            log_path = Path(td) / ".rsx" / "run" / "council" / "log.gemini.jsonl"
            last_line = log_path.read_text(encoding="utf-8").strip().splitlines()[-1]
            log_rec = json.loads(last_line)
            assert "exit status 1536" in log_rec.get("turn_failed_reason", ""), \
                f"2.7：_log() 寫入的 rec 應帶 turn_failed_reason，got {log_rec.get('turn_failed_reason')!r}"
    finally:
        subprocess.Popen = _orig_gemini_popen
        shutil.which = _orig_gemini_which
        HEALTH_PROBE_CMD = _orig_health_probe_cmd_27

    # 7. case A: stderr-only flood 200KB（防 Popen stderr deadlock、E-2 修法）
    with tempfile.TemporaryDirectory() as td:
        flood = Path(td) / "flood.py"
        flood.write_text(
            "import sys\n"
            "for i in range(2048): sys.stderr.write('X'*100+'\\n'); sys.stderr.flush()\n"
            "sys.stdout.write('DONE\\n'); sys.stdout.flush()\n",
            encoding="utf-8",
        )
        # 用 Popen 兩條 daemon reader 跑（仿 _run_codex_json 邏輯精簡版）
        proc = subprocess.Popen(
            [sys.executable, str(flood)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        out_lines: list[str] = []
        err_lines: list[str] = []
        t_o = threading.Thread(target=lambda: out_lines.extend(proc.stdout), daemon=True)
        t_e = threading.Thread(target=lambda: err_lines.extend(proc.stderr), daemon=True)
        t_o.start(); t_e.start()
        t0 = time.monotonic()
        rc = proc.wait(timeout=10)
        t_o.join(timeout=2); t_e.join(timeout=2)
        elapsed = time.monotonic() - t0
        assert rc == 0, f"flood exit code {rc}"
        assert elapsed < 8, f"並行 reader 卡住、elapsed {elapsed:.1f}s（>= 8s 視為失敗）"
        assert "DONE" in "".join(out_lines), "stdout DONE missing"
        assert len("".join(err_lines)) >= 200000, "stderr drain 不完整"

    # 8. case B: rate-limit retry 完整路徑（codex impl-review M-3 修法）
    # 透過 monkey-patch `_run_one` + `time.sleep` 注入 fake runner，驗 run_arm 真的會：
    # (a) 偵測到 rate-limit pattern → sleep + retry 1 次
    # (b) 第二次仍 rate-limit → 回 EXIT_RATE_LIMIT + retry_count=1
    global _run_one  # noqa: PLW0603 — 故意暫時 rebind 跑測試
    _orig_run_one = _run_one
    _orig_sleep = time.sleep
    call_count = [0]

    def _fake_run_one(arm: str, prompt: str, cwd: Path, result: _ArmResult, **_kw) -> None:
        call_count[0] += 1
        result.exit = 1
        result.raw_stdout = ""
        result.raw_stderr = "Rate limit exceeded for org-xxx\nplease retry later\n"
        result.verdict_text = ""

    _run_one = _fake_run_one
    time.sleep = lambda _s: None  # type: ignore[assignment]
    try:
        with tempfile.TemporaryDirectory() as td:
            rc = run_arm("codex", "fake prompt", Path(td))
            assert rc == EXIT_RATE_LIMIT, f"rate-limit retry path: expected {EXIT_RATE_LIMIT}, got {rc}"
            assert call_count[0] == 4, f"expected Luna/Terra each initial + retry, got {call_count[0]}"
            # 驗 log rec 有 retry_count=1
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            log_lines = [json.loads(l) for l in log_text.strip().split("\n") if l]
            final_rec = log_lines[-1]
            assert final_rec["retry_count"] == 1, f"log rec retry_count expected 1, got {final_rec['retry_count']}"
            assert final_rec["status"] == "rate_limit", f"status expected rate_limit, got {final_rec['status']}"
    finally:
        _run_one = _orig_run_one
        time.sleep = _orig_sleep  # type: ignore[assignment]

    # 9. live log file 命名（v0.7.0 改 `.rsx/run/council/live.<arm>.log`；functional-state-no-git）
    with tempfile.TemporaryDirectory() as td:
        fp_codex = _setup_live_log(Path(td), "codex")
        fp_codex.write("test"); fp_codex.close()
        assert (Path(td) / ".rsx" / "run" / "council" / "live.codex.log").exists(), "codex live log 落 .rsx/run/council/"
        assert not (Path(td) / ".sle" / "live.codex.log").exists(), "live log MUST NOT 寫 .sle/（v0.7.0 已廢）"
        fp_codex_err = _setup_live_log(Path(td), "codex", ".err")
        fp_codex_err.write("err"); fp_codex_err.close()
        assert (Path(td) / ".rsx" / "run" / "council" / "live.codex.err.log").exists(), "codex stderr 落 .rsx/run/council/"

    # 10. add-muse-command：--command 覆寫 live/trace 檔名、default 不變
    global COMMAND
    _orig_command = COMMAND
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "muse"
            fp = _setup_live_log(Path(td), "codex")
            fp.write("x"); fp.close()
            assert (Path(td) / ".rsx" / "run" / "council" / "live.muse.codex.log").exists(), \
                "muse live log 帶 command 前綴"
            r = _ArmResult(); r.exit = 0; r.elapsed_s = 0.1
            path = _write_trace(Path(td), "codex", "p", r, "ok")
            if COUNCIL_TRACE:
                assert "-muse-codex.log" in path, "muse trace 檔名帶 command"
            _log(Path(td), {"ts": "t", "arm": "musecheck", "status": "ok"})
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.musecheck.jsonl").read_text(encoding="utf-8")
            rec_log = json.loads(log_text.strip().splitlines()[-1])
            assert rec_log["command"] == "muse", "log rec 帶 command=muse"
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            fp = _setup_live_log(Path(td), "codex")
            fp.write("x"); fp.close()
            assert (Path(td) / ".rsx" / "run" / "council" / "live.codex.log").exists(), \
                "review（預設）live log 檔名回歸不變"
            assert not (Path(td) / ".rsx" / "run" / "council" / "live.review.codex.log").exists(), \
                "review 不應加 command 前綴"
    finally:
        COMMAND = _orig_command

    # 11. add-muse-command：muse 非 0 exit + 有輸出 → 保全為 EXIT_OK（review/drift 仍走 weak）
    _orig_run_one2 = _run_one

    def _fake_nonzero_with_output(arm: str, prompt: str, cwd: Path, result: _ArmResult, **_kw) -> None:
        result.exit = 1
        result.raw_stdout = "some partial idea output"
        result.raw_stderr = ""
        result.verdict_text = "some partial idea output"

    _run_one = _fake_nonzero_with_output
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "muse"
            rc = run_arm("codex", "fake prompt", Path(td))
            assert rc == EXIT_OK, f"muse 非 0 exit + 有輸出應保全為 EXIT_OK，got {rc}"
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            rc = run_arm("codex", "fake prompt", Path(td))
            assert rc == EXIT_WEAK, f"review（預設）行為不變、非 0 exit + 有輸出仍應 EXIT_WEAK，got {rc}"
    finally:
        _run_one = _orig_run_one2
        COMMAND = _orig_command

    # 12. add-muse-command：--min-chars/--early-fail-s CLI 覆寫全域生效 + 回歸預設不變
    global MIN_VERDICT_CHARS, EARLY_FAIL_S
    _orig_min_chars = MIN_VERDICT_CHARS
    _orig_early_fail = EARLY_FAIL_S
    try:
        MIN_VERDICT_CHARS = 0
        assert MIN_VERDICT_CHARS == 0, "MIN_VERDICT_CHARS 可被覆寫（模組全域、main() 用 --min-chars 賦值）"
        EARLY_FAIL_S = 0
        assert EARLY_FAIL_S == 0, "EARLY_FAIL_S 可被覆寫（模組全域、main() 用 --early-fail-s 賦值）"
    finally:
        MIN_VERDICT_CHARS = _orig_min_chars
        EARLY_FAIL_S = _orig_early_fail
    assert MIN_VERDICT_CHARS == _orig_min_chars and EARLY_FAIL_S == _orig_early_fail, \
        "回歸：review/drift 預設值（env 或內建 default）恢復不變"

    # 13. add-muse-command：走真正的 main() argv 解析路徑（防 review m-1：case 10-12 只手動改
    # 全域、沒驗 argparse → global 這條線真的接上，未來 main() 若漏寫回綁會被這裡抓到）
    _orig_min_chars2 = MIN_VERDICT_CHARS
    _orig_early_fail2 = EARLY_FAIL_S
    _orig_command2 = COMMAND
    _orig_run_one3 = _run_one
    seen: dict = {}

    def _fake_run_one2(arm: str, prompt: str, cwd: Path, result: _ArmResult, **_kw) -> None:
        seen["min_chars"] = MIN_VERDICT_CHARS
        seen["early_fail"] = EARLY_FAIL_S
        seen["command"] = COMMAND
        result.exit = 0
        result.verdict_text = "x"

    _run_one = _fake_run_one2
    _orig_argv = sys.argv
    try:
        with tempfile.TemporaryDirectory() as td:
            pf = Path(td) / "p.md"
            # 超過 8000 字預設上限：只傳 --command muse 也不該被 prompt gate 擋
            pf.write_text("dummy muse prompt " + "x" * 9000, encoding="utf-8")
            explicit = ["--prompt-limit", "0", "--min-chars", "0", "--early-fail-s", "0"]
            for label, extra in (("顯式傳三旗標", explicit), ("只傳 --command muse", [])):
                seen.clear()
                MIN_VERDICT_CHARS, EARLY_FAIL_S = _orig_min_chars2, _orig_early_fail2
                sys.argv = ["council.py", "--arm", "codex", "--prompt-file", str(pf), "--cwd", td,
                            *extra, "--command", "muse"]
                rc = main()
                assert rc == EXIT_OK, f"{label}：main() CLI 全鏈路 muse 呼叫應 EXIT_OK，got {rc}"
                assert seen["min_chars"] == 0, f"{label}：run_arm 呼叫時 MIN_VERDICT_CHARS 應為 0"
                assert seen["early_fail"] == 0, f"{label}：run_arm 呼叫時 EARLY_FAIL_S 應為 0"
                assert seen["command"] == "muse", f"{label}：--command muse 應傳到 run_arm"
    finally:
        sys.argv = _orig_argv
        _run_one = _orig_run_one3
        MIN_VERDICT_CHARS = _orig_min_chars2
        EARLY_FAIL_S = _orig_early_fail2
        COMMAND = _orig_command2

    # 14. codex env isolation：Claude/Anthropic proxy env 不可外洩到 Codex 子程序。
    _orig_auth = os.environ.get("ANTHROPIC_AUTH_TOKEN")
    _orig_base = os.environ.get("ANTHROPIC_BASE_URL")
    try:
        os.environ["ANTHROPIC_AUTH_TOKEN"] = "PROXY_MANAGED"
        os.environ["ANTHROPIC_BASE_URL"] = "http://127.0.0.1:15721"
        env = _codex_env()
        assert "ANTHROPIC_AUTH_TOKEN" not in env, "codex env MUST strip ANTHROPIC_AUTH_TOKEN"
        assert "ANTHROPIC_BASE_URL" not in env, "codex env MUST strip ANTHROPIC_BASE_URL"
        assert env["AGENT_CLI_HEADROOM_REQUIRED"] == "1", "codex env MUST require Headroom routing"
        assert Path(env["PATH"].split(os.pathsep)[0]).name == "shims", "codex env MUST put shim dir first"
    finally:
        if _orig_auth is None:
            os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)
        else:
            os.environ["ANTHROPIC_AUTH_TOKEN"] = _orig_auth
        if _orig_base is None:
            os.environ.pop("ANTHROPIC_BASE_URL", None)
        else:
            os.environ["ANTHROPIC_BASE_URL"] = _orig_base

    # 15. Codex 臂可用 env 顯式覆寫 model/profile/reasoning；未設時回歸既有 argv。
    # （原本另驗 SLE_CODEX_TIMEOUT_S 覆寫總預算；該變數 2026-09-29 退役，改由 79 驗「不生效＋提示」。）
    global SLE_CODEX_MODEL, SLE_CODEX_REASONING_EFFORT, SLE_CODEX_PROFILE, _run_codex_json
    global MODEL_LADDER  # 後面階梯相關 case 要暫時改寫
    _orig_codex_model = SLE_CODEX_MODEL
    _orig_codex_effort = SLE_CODEX_REASONING_EFFORT
    _orig_codex_profile = SLE_CODEX_PROFILE
    try:
        SLE_CODEX_MODEL = "gpt-5.6-luna"
        SLE_CODEX_REASONING_EFFORT = "xhigh"
        SLE_CODEX_PROFILE = "luna-council"
        argv = _codex_argv("codex")
        assert argv[:2] == ["codex", "exec"], "codex argv MUST start with codex exec"
        assert argv[-5:] == ["--sandbox", "read-only", "--json", "--skip-git-repo-check", "-"], \
            "codex review arms MUST enforce read-only sandbox and preserve json/stdin mode"
        assert argv[2:4] == ["--profile", "luna-council"], "codex argv MUST pass profile before model/config"
        assert "--model" in argv and argv[argv.index("--model") + 1] == "gpt-5.6-luna", "codex argv MUST pass SLE_CODEX_MODEL"
        assert "--config" in argv and 'model_reasoning_effort="xhigh"' in argv, "codex argv MUST pass SLE_CODEX_REASONING_EFFORT"
        SLE_CODEX_MODEL = ""
        SLE_CODEX_REASONING_EFFORT = ""
        SLE_CODEX_PROFILE = ""
        assert _codex_argv("codex") == [
            "codex", "exec", "--config", 'approval_policy="never"',
            "--sandbox", "read-only", "--json", "--skip-git-repo-check", "-",
        ], "codex argv default MUST carry readonly sandbox and anti-shim-bug --config anchor（見 §30）"
    finally:
        SLE_CODEX_MODEL = _orig_codex_model
        SLE_CODEX_REASONING_EFFORT = _orig_codex_effort
        SLE_CODEX_PROFILE = _orig_codex_profile

    # 16-20g. claude 臂（add-claude-arm、ADR-22）。pure-parse 之外，20b–20g 已覆蓋 env 剝除、
    # argv pin、錢包兩條路、key 讀序與真註冊表來回、init 自報解讀；仍未自動化的是 spawn／auth／
    # plugin 載入——那三項由 `--live-arm` 探針補（見 20h）：要顯式開關、會花錢，離線 self-check 不跑。
    _v, _u, _e = _parse_claude_json('{"result":"審查通過","usage":{"input_tokens":5},"is_error":false}')
    assert _v == "審查通過" and _u == {"input_tokens": 5} and _e is False, "claude parse: 正常含巢狀 usage"
    _v, _u, _e = _parse_claude_json('{"result":"Not logged in","is_error":true}')
    assert _e is True and _v == "Not logged in", "claude parse: is_error=true 取到訊息"
    _v, _u, _e = _parse_claude_json('headroom shim error: exit 1\n{"result":"ok","is_error":false}')
    assert _v == "ok" and _e is False, "claude parse: 前綴雜訊行後仍取對（逐行、非貪婪 rfind）"
    _v, _u, _e = _parse_claude_json('not json at all')
    assert _e is True and _v == "", "claude parse: 壞 json fail-safe 回 error"
    # envelope 守衛（gemini C-1）：尾部非-result-envelope JSON 行（如 shim 洩漏）不得劫走 verdict
    _v, _u, _e = _parse_claude_json('{"result":"真 verdict","is_error":false}\n{"debug":"trailing noise"}')
    assert _v == "真 verdict" and _e is False, "claude parse: 尾部非-envelope JSON 被跳過、取真 result"

    # ── claude 臂這組（20／20b／20d／20e／20c）一律以「未設 key 的訂閱機」為基準 ──
    # 本機可能真的有 key，而且可能有兩份：User 層註冊表一份、app 重開後 process env 一份。
    # 進這組前不先剝掉／釘死，「訂閱那條」的斷言就會被實值污染：實測 2026-10-25 帶 env key 時案例 20 直接紅，
    # 而 20c 聲稱的訂閱模式其實一路走 api-key 路徑（假綠）。紅了整個 self-check 就退出，
    # 來不及還原也只是讓這個即將結束的行程環境髒掉，不值得為它多套兩層 try/finally。
    _saved_ak = os.environ.pop(CLAUDE_ARM_API_KEY_ENV, None)
    _registry_reader = _claude_arm_key_from_registry
    globals()["_claude_arm_key_from_registry"] = lambda: ""

    # 20. claude 臂 _claude_env 剝除（review m-1）：ANTHROPIC_* 全剝 + CLAUDECODE 剝 + shim 置頂。
    _saved = {k: os.environ.get(k) for k in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDECODE")}
    try:
        os.environ["ANTHROPIC_AUTH_TOKEN"] = "leak-tok"
        os.environ["ANTHROPIC_BASE_URL"] = "http://proxy"
        os.environ["CLAUDECODE"] = "1"
        _ce = _claude_env()
        assert not any(k.startswith("ANTHROPIC_") for k in _ce), "claude env: ANTHROPIC_* 全剝"
        assert "CLAUDECODE" not in _ce, "claude env: CLAUDECODE 剝（防誤認自己開車）"
        assert _ce["PATH"].startswith(str(Path.home() / ".local" / "shims")), "claude env: shim 置頂"
    finally:
        for k, v in _saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # 20b. claude 臂 api-key 模式（設 SLE_CLAUDE_ARM_API_KEY 時計費落訂閱附的 Platform API 額度，不走訂閱 OAuth／Headroom）
    os.environ[CLAUDE_ARM_API_KEY_ENV] = "  sk-ant-test  "
    _ce_ak = _claude_env()
    assert _ce_ak["ANTHROPIC_API_KEY"] == "sk-ant-test", "20b：去空白後注入 ANTHROPIC_API_KEY"
    _ce_ak["PATH"] = str(Path.home() / ".local" / "shims") + os.pathsep + "C:/real/cli"
    assert _claude_arm_path(_ce_ak) == "C:/real/cli", "20b：api-key 模式把 shim 從 PATH 摘掉（否則臂的成敗卡在 Headroom proxy 活不活；key 本身照樣吃效，理由見 _claude_arm_path docstring）"
    assert "AGENT_CLI_HEADROOM_REQUIRED" not in _ce_ak, "20b：api-key 模式不設 required mode（無 Headroom 可繞）"
    assert _ce_ak.get(COUNCIL_NESTED_ENV) == "1", "20b：api-key 模式仍要帶巢狀防遞迴旗標"
    assert _arm_uses_headroom("claude") is False, "20b：api-key 模式跳過 claude 的 Headroom preflight"
    assert _arm_uses_headroom("codex") is True, "20b：api-key 模式不影響 codex 臂"
    # 實測踩過的坑：只摘 PATH 裡的 shim 沒用，_known_binary_candidates 寫死 shim 會先贏 → 還是扣訂閱
    assert _known_binary_candidates("claude") == [], "20b：api-key 模式不得把 shim 當 claude 的已知候選"
    assert any("shims" in str(p).lower() for p in _known_binary_candidates("codex")), \
        "20b：api-key 模式只影響 claude，codex 照舊用 shim 走 Headroom"
    os.environ.pop(CLAUDE_ARM_API_KEY_ENV, None)
    # 未設 key 的四條走外層的訂閱基準（註冊表已釘成空字串），不再自己疊一層 try/finally
    assert _arm_uses_headroom("claude") is True, "20b：未設 api-key 時 claude 仍走 Headroom"
    assert "ANTHROPIC_API_KEY" not in _claude_env(), "20b：未設 api-key 不得憑空注入 key"
    assert _claude_arm_path(_ce_ak) == _ce_ak["PATH"], "20b：未設 api-key 時 PATH 原樣（shim 照走）"
    assert any("shims" in str(p).lower() for p in _known_binary_candidates("claude")), \
        "20b：未設 api-key 時 shim 仍是 claude 的首選（訂閱模式不得被改到）"
    # 20d. 桌面 app 的 session 繼承不到 User 層環境變數（實測 2026-10-25 billing=shim_oauth 假綠），
    #      所以 env 查無時要回查註冊表；但 env 設成空字串是使用者明言關掉，不得回查
    globals()["_claude_arm_key_from_registry"] = lambda: " sk-ant-from-registry "
    assert _claude_arm_api_key() == "sk-ant-from-registry", "20d：env 缺時讀 User 層註冊表並去空白"
    assert _claude_env().get("ANTHROPIC_API_KEY") == "sk-ant-from-registry", \
        "20d：只有註冊表有 key 時也要注入（桌面 app 才是常態情境）"
    # 字面空字串與純空白都要測：只測「   」的話，把實作改成 `if v: return v.strip()` 這種變異版
    # 照樣綠，但使用者拿 `""` 關掉時會漏去讀註冊表、照扣 API 額度（review 2026-10-25 #2 實測）
    for _blank in ("", "   "):
        os.environ[CLAUDE_ARM_API_KEY_ENV] = _blank
        assert _claude_arm_api_key() == "", f"20d：env={_blank!r} 是明言關掉，不得回查註冊表"
        assert "ANTHROPIC_API_KEY" not in _claude_env(), f"20d：env={_blank!r} 關掉時不得注入註冊表的 key"
    os.environ.pop(CLAUDE_ARM_API_KEY_ENV, None)
    globals()["_claude_arm_key_from_registry"] = lambda: ""  # 還給後面的 20c 當訂閱基準

    # 20e. 席位用的模型與思考深度由 council 決定，不跟著駕駛 ~/.claude/settings.json 漂移（本機預設 opus）
    _av = _claude_argv("claude")
    assert _av[_av.index("--permission-mode") + 1] == "plan", \
        "20e：claude review arms MUST start in read-only plan mode"
    assert _av[_av.index("--model") + 1] == CLAUDE_ARM_MODEL, "20e：claude 臂要 pin 模型別名"
    assert _av[_av.index("--effort") + 1] == CLAUDE_ARM_EFFORT, "20e：claude 臂要 pin 思考深度"
    assert CLAUDE_ARM_EFFORT in ("low", "medium", "high", "xhigh", "max"), "20e：effort 要是 CLI 認得的值"
    # argv 帶了 --effort 不等於生效：官方讓 CLAUDE_CODE_EFFORT_LEVEL 贏過旗標，得從 env 剝掉
    os.environ["CLAUDE_CODE_EFFORT_LEVEL"] = "low"
    try:
        assert "CLAUDE_CODE_EFFORT_LEVEL" not in _claude_env(), \
            "20e：沒剝 CLAUDE_CODE_EFFORT_LEVEL——駕駛 shell profile 設一個 low 就靜默降級席位"
    finally:
        os.environ.pop("CLAUDE_CODE_EFFORT_LEVEL", None)

    # 20c. 桌面 app 注入的宿主 env 不得傳給 claude 臂，否則子 claude 等宿主憑證、報 Not logged in，
    #      主代理就跳去派 subagent 補位（實測 2026-10-25：user 幾十秒前才登入成功）。訂閱與 api-key 兩條路都要剝。
    _saved_host = {k: os.environ.get(k) for k in CLAUDE_ARM_HOST_ENV}
    try:
        for _k in CLAUDE_ARM_HOST_ENV:
            os.environ[_k] = "host-injected"
        # 清單要罩住實測那 8 個：只斷言「元兇在清單上」抓不到別人從 tuple 裡刪掉一個（實測漏刪即 GREEN）
        assert set(CLAUDE_ARM_HOST_ENV) == {
            "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST", "CLAUDE_CODE_HOST_AUTH_ENV_VAR", "CLAUDE_CODE_HOST_SESSION_ID",
            "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_AGENT_SDK_VERSION", "CLAUDE_CODE_CHILD_SESSION",
            "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_MESSAGING_SOCKET"}, "20c：剝除清單與實測元兇不符"
        _ce_sub = _claude_env()
        assert not any(k in _ce_sub for k in CLAUDE_ARM_HOST_ENV), "20c：訂閱模式把宿主 env 傳下去了（臂會假稱未登入）"
        os.environ[CLAUDE_ARM_API_KEY_ENV] = "sk-ant-test"
        _ce_key = _claude_env()
        assert _ce_key.get("ANTHROPIC_API_KEY") == "sk-ant-test", "20c：api-key 模式仍要注入 key"
        assert not any(k in _ce_key for k in CLAUDE_ARM_HOST_ENV), "20c：api-key 模式也要剝宿主 env"
        os.environ.pop(CLAUDE_ARM_API_KEY_ENV, None)  # 回到外層的未設 key 基準
    finally:
        for k, v in _saved_host.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    globals()["_claude_arm_key_from_registry"] = _registry_reader
    if _saved_ak is not None:
        os.environ[CLAUDE_ARM_API_KEY_ENV] = _saved_ak
    # 20f. 真讀一次 User 層註冊表：上面全部 stub 掉 reader，所以機碼名／值名打錯、winreg 用錯 API，
    #      九十多條照樣綠（實測過改壞也不會紅）。這條用真 winreg 走一輪，Windows 以外跳過。
    if os.name == "nt":
        import winreg
        _probe_name = "SLE_CLAUDE_ARM_KEY_SELFCHECK_PROBE"
        _saved_env_name = globals()["CLAUDE_ARM_API_KEY_ENV"]
        globals()["CLAUDE_ARM_API_KEY_ENV"] = _probe_name  # 讓 reader 改讀探針值名
        _hk = winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE)
        try:
            try:  # 上一輪被殺在 finally 之前會殘留，先清掉再寫（self-check 要能重複跑）
                winreg.DeleteValue(_hk, _probe_name)
            except FileNotFoundError:
                pass
            winreg.SetValueEx(_hk, _probe_name, 0, winreg.REG_SZ, "sk-ant-selfcheck")
            assert _claude_arm_key_from_registry() == "sk-ant-selfcheck", \
                "20f：讀不到剛寫進 HKCU\\Environment 的探針值（機碼名或值名錯了）"
        finally:
            # DeleteValue 第一參數是開好的把手、第二才是值名；誤傳 "Environment\\值名" 會 WinError 2、
            # 被 except 吞掉就變成「刪乾淨了」的假綠（實測踩過，探針值留在 HKCU\\Environment）
            try:
                winreg.DeleteValue(_hk, _probe_name)
            except FileNotFoundError:  # 寫入就失敗時值根本不存在，別蓋掉真正的錯
                pass
            _hk.Close()
            # 還原名之前先確認刪乾淨：還原後 reader 讀的是本機真正的 key，斷言會在正常機器上紅
            assert _claude_arm_key_from_registry() == "", "20f：探針值刪不掉，會污染下一次的 self-check"
            globals()["CLAUDE_ARM_API_KEY_ENV"] = _saved_env_name

    # 20g. CLI 自報的 init 事件是「錢包與席位有沒有生效」的唯一外部證據（review 2026-10-25 #3）：
    #      billing_mode 那筆是 spawn 前自己算的，PATH 過濾壞掉照樣寫 api_key
    _ie = _claude_init_event(
        '{"type":"system","subtype":"init","apiKeySource":"ANTHROPIC_API_KEY","model":"claude-sonnet-5-5"}\n'
        '{"type":"assistant","message":{}}\n')
    assert _ie.get("apiKeySource") == "ANTHROPIC_API_KEY" and _ie.get("model") == "claude-sonnet-5-5", \
        "20g：要從 event 流裡讀到 init 自報"
    assert _claude_init_event("not json\n{}\n[]\n") == {}, "20g：沒有 init 事件時回空 dict，不 crash"
    assert _claude_init_event("") == {}, "20g：空輸出回空 dict"

    # 21. --merge-log（cut-prompt-duplication-and-grill-explore）：固定枚舉、排除 muse、ts 去重、缺檔不 crash
    with tempfile.TemporaryDirectory() as td:
        council_dir = Path(td) / ".rsx" / "run" / "council"
        council_dir.mkdir(parents=True)
        # (e) master 與 per-arm 皆不存在時應正常回 0、不 crash（不預先建立任何檔案）
        rc = _merge_log(Path(td))
        assert rc == 0, "merge-log：master/per-arm 皆不存在時應正常回 0，不 crash"

        # (a)(b) 正常合併 + 排除 muse 行
        codex_rec = {"ts": "2026-01-01T00:00:00.000001+00:00", "arm": "codex", "command": "review", "exit": 0}
        muse_rec = {"ts": "2026-01-01T00:00:00.000002+00:00", "arm": "codex", "command": "muse", "exit": 0}
        with (council_dir / "log.codex.jsonl").open("w", encoding="utf-8") as f:
            f.write(json.dumps(codex_rec) + "\n")
            f.write(json.dumps(muse_rec) + "\n")
        # (d) gemini/claude 對應 per-arm 檔不存在（單臂模式）應直接跳過、不 crash
        rc = _merge_log(Path(td))
        assert rc == 0, "merge-log：單臂模式缺其他 arm per-arm 檔應正常回 0"
        master_lines = (council_dir / "log.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(master_lines) == 1, f"merge-log：應只合併 1 行（排除 muse），實際 {len(master_lines)}"
        assert json.loads(master_lines[0])["command"] == "review", "merge-log：合併進主檔的應是 review 那行、非 muse"

        # (c) 重複呼叫不重複合併（ts 去重）
        rc = _merge_log(Path(td))
        assert rc == 0
        master_lines2 = (council_dir / "log.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(master_lines2) == 1, f"merge-log：重複呼叫不應重複合併，實際 {len(master_lines2)} 行"

    # ---- surface-arm-failure-diagnosis: 2. 錯誤哨兵（tasks 2.6，四條）----
    _orig_run_one4 = _run_one
    _orig_command3 = COMMAND
    SENTINEL = ARM_ERROR_SENTINELS[0]

    # 22. ① exit != 0 + 哨兵字串 + COMMAND="muse" → 期望 EXIT_UNAVAILABLE
    #     （對應唯一實測案例：muse 的輸出保全分支 MUST NOT 繞過哨兵）
    def _fake_sentinel_nonzero(arm, prompt, cwd, result, **_kw):
        result.exit = 1
        result.raw_stdout = SENTINEL
        result.raw_stderr = ""
        result.verdict_text = SENTINEL

    _run_one = _fake_sentinel_nonzero
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "muse"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_UNAVAILABLE, f"哨兵 22①：exit!=0+muse 應 EXIT_UNAVAILABLE，got {rc}"
    finally:
        _run_one = _orig_run_one4
        COMMAND = _orig_command3

    # 23. ② exit 0 + 哨兵字串 + MIN_VERDICT_CHARS=0 → 期望 EXIT_UNAVAILABLE（不受 --min-chars 影響）
    def _fake_sentinel_zero(arm, prompt, cwd, result, **_kw):
        result.exit = 0
        result.raw_stdout = SENTINEL
        result.raw_stderr = ""
        result.verdict_text = SENTINEL

    _run_one = _fake_sentinel_zero
    _orig_min_chars3 = MIN_VERDICT_CHARS
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "muse"
            MIN_VERDICT_CHARS = 0
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_UNAVAILABLE, f"哨兵 23②：exit 0+min-chars 0 仍應 EXIT_UNAVAILABLE，got {rc}"
    finally:
        _run_one = _orig_run_one4
        COMMAND = _orig_command3
        MIN_VERDICT_CHARS = _orig_min_chars3

    # 24. （原 ③ _ArmTimeout+muse+哨兵：總時長上限 2026-09-29 移除後沒有 _ArmTimeout，整條刪除）
    # 25. ④ 正文包含（非整體等於）哨兵字串的合法長 verdict → 期望維持 EXIT_OK（防子字串誤殺）
    def _fake_sentinel_substring(arm, prompt, cwd, result, **_kw):
        result.exit = 0
        text = ("這是一份合法的審查意見，前一輪臂失敗時吐了：" + SENTINEL +
                "，本輪已排除該根因並補充以下具體證據與建議" * 3)
        result.raw_stdout = text
        result.verdict_text = text

    _run_one = _fake_sentinel_substring
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_OK, f"哨兵 25④：正文含哨兵子字串的合法長 verdict 不應被誤殺，got {rc}"
    finally:
        _run_one = _orig_run_one4
        COMMAND = _orig_command3

    # ---- surface-arm-failure-diagnosis: 3. idle watchdog（tasks 3.9，八條）----

    # 26. ① IDLE_TIMEOUT_S<=0 時直接呼叫一次「等到結束」的原生阻塞等待（timeout=None）、
    #     不進輪詢迴圈；沒有總時長上限可以回 hard_timeout。
    _native_calls: list[object] = []

    def _native_wait_count(t):
        _native_calls.append(t)
        return True

    outcome = _wait_idle(
        is_done=lambda: True, get_output_count=lambda: 0,
        native_wait=_native_wait_count, idle_timeout_s=0,
    )
    assert outcome == "done" and _native_calls == [None], \
        f"idle 26①：idle_timeout_s<=0 應只呼叫一次 native_wait(None)，got outcome={outcome} calls={_native_calls}"

    # 27. ② 輸出計數持續長大（模擬長工作）不被 idle 砍、直到自然完成
    _poll_state = {"n": 0}

    def _native_wait_grow(t):
        _poll_state["n"] += 1
        time.sleep(min(t, 0.02))
        return _poll_state["n"] >= 5

    outcome = _wait_idle(
        is_done=lambda: False, get_output_count=lambda: _poll_state["n"],
        native_wait=_native_wait_grow, idle_timeout_s=1,
        poll_interval_s=0.02,
    )
    assert outcome == "done", f"idle 27②：持續有新輸出不應被 idle 砍，got {outcome}"

    # 28. ③ 計數停止成長超過 idle 閾值 → 被砍、回 "idle"
    def _native_wait_stall(t):
        time.sleep(min(t, 0.02))
        return False

    outcome = _wait_idle(
        is_done=lambda: False, get_output_count=lambda: 3,
        native_wait=_native_wait_stall, idle_timeout_s=0.15,
        poll_interval_s=0.02,
    )
    assert outcome == "idle", f"idle 28③：計數停止成長超過閾值應回 idle，got {outcome}"

    # 29. ④ COMMAND="muse" + 有部分輸出 + idle_failed=True → 期望 EXIT_SILENT，MUST NOT EXIT_OK
    #     （本節最重要的一條：idle 中止不可被 muse 保全轉成成功）
    def _fake_idle_partial(arm, prompt, cwd, result, **_kw):
        result.exit = -9
        result.raw_stdout = "部分輸出，中途被閒置中止"
        result.verdict_text = "部分輸出，中途被閒置中止"
        result.idle_failed = True

    _run_one = _fake_idle_partial
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "muse"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_SILENT, f"idle 29④：idle_failed+muse+部分輸出應 EXIT_SILENT，got {rc}"
    finally:
        _run_one = _orig_run_one4
        COMMAND = _orig_command3

    # 30. ⑤ idle_failed=True + 輸出含 rate-limit 字樣 → 不觸發重試、直接 EXIT_SILENT
    _call_count30 = [0]

    def _fake_idle_ratelimit(arm, prompt, cwd, result, **_kw):
        _call_count30[0] += 1
        result.exit = 1
        result.raw_stdout = "Rate limit exceeded for org-xxx"
        result.raw_stderr = ""
        result.verdict_text = ""
        result.idle_failed = True

    _run_one = _fake_idle_ratelimit
    # 單級隔離：只驗「級內不重試」。原本靠傳 timeout=10（< 舊 MIN_RUNG 60 秒）讓預算守衛
    # 偷偷擋掉第二級才恰好 1 次；2026-09-29 拿掉預算後第二級照跑，要明確隔離。
    _orig_ladder30 = MODEL_LADDER
    MODEL_LADDER = []
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_SILENT, f"idle 30⑤：idle_failed 命中 rate-limit 樣式仍應 EXIT_SILENT，got {rc}"
            assert _call_count30[0] == 1, f"idle 30⑤：MUST NOT 觸發 rate-limit 重試，got {_call_count30[0]} 次呼叫"
    finally:
        _run_one = _orig_run_one4
        COMMAND = _orig_command3
        MODEL_LADDER = _orig_ladder30

    # 31. ⑥ idle_failed=True 時 stdout 不含半截 verdict（內容仍留 trace/log，只是不印 stdout）
    import contextlib
    import io as _io

    def _fake_idle_stdout(arm, prompt, cwd, result, **_kw):
        result.exit = -9
        result.raw_stdout = "半截內容不該出現在 stdout"
        result.verdict_text = "半截內容不該出現在 stdout"
        result.idle_failed = True

    _run_one = _fake_idle_stdout
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            buf = _io.StringIO()
            with contextlib.redirect_stdout(buf):
                run_arm("codex", "p", Path(td))
            assert "半截內容不該出現在 stdout" not in buf.getvalue(), \
                "idle 31⑥：idle_failed 時 MUST NOT 把半截 verdict 印到 stdout"
    finally:
        _run_one = _orig_run_one4
        COMMAND = _orig_command3

    # 32-33.（原 ⑦⑧ 驗 _ArmTimeout+muse 保全不得吃掉早夭／閒置旗標；_ArmTimeout 已隨總時長
    #     上限移除，閒置中止改由 29④ 覆蓋）

    # ---- surface-arm-failure-diagnosis: 4. 健康探針攤出（tasks 4.6，三條）----
    # HEALTH_PROBE_CMD 已在函式開頭宣告 global（case 2.7 也用到），
    # 此處不可重複宣告（Python 對同一函式內重複 global 同名變數會拋
    # SyntaxError: used prior to global declaration）。
    _orig_health_cmd = HEALTH_PROBE_CMD

    # 34. ① 未設 SLE_HEALTH_PROBE_CMD 時失敗路徑行為與現行完全一致（health_probe 空、exit 不變）
    def _fake_unavailable(arm, prompt, cwd, result, **_kw):
        raise _ArmUnavailable("模擬 CLI 不可用")

    _run_one = _fake_unavailable
    try:
        with tempfile.TemporaryDirectory() as td:
            HEALTH_PROBE_CMD = ""
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_UNAVAILABLE, f"probe 34①：未設探針時 exit 應維持 EXIT_UNAVAILABLE，got {rc}"
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            rec_last = json.loads(log_text.strip().splitlines()[-1])
            assert rec_last["health_probe"] == "", "probe 34①：未設探針時 health_probe 欄位應為空字串"
    finally:
        _run_one = _orig_run_one4
        HEALTH_PROBE_CMD = _orig_health_cmd

    # 35. ② 設一個必定失敗的假指令時，臂的 exit code 不受影響、health_probe 記下失敗原因
    _run_one = _fake_unavailable
    try:
        with tempfile.TemporaryDirectory() as td:
            HEALTH_PROBE_CMD = "sle-council-selfcheck-nonexistent-cmd-xyz --json"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_UNAVAILABLE, f"probe 35②：探針失敗 MUST NOT 影響臂的 exit code，got {rc}"
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            rec_last = json.loads(log_text.strip().splitlines()[-1])
            assert rec_last["health_probe"], "probe 35②：health_probe 欄位應記下探針失敗原因"
    finally:
        _run_one = _orig_run_one4
        HEALTH_PROBE_CMD = _orig_health_cmd

    # 36. ③ 含空格與引號的 Windows 路徑經 _split_probe_cmd（posix=False + 去引號）能正確拆成可執行 argv
    _quoted_cmd = '"C:\\Program Files\\python.exe" x.py --json'
    _argv = _split_probe_cmd(_quoted_cmd)
    assert _argv == ["C:\\Program Files\\python.exe", "x.py", "--json"], \
        f"probe 36③：含空格引號路徑應拆成不帶引號的可執行 argv，got {_argv}"
    # 反向確認：不帶引號的路徑（無空格）在 posix=False 下反斜線不被吃掉
    _unquoted_argv = _split_probe_cmd(r"python D:\Dbug\tests\gg-route-health.py --json")
    assert _unquoted_argv == ["python", "D:\\Dbug\\tests\\gg-route-health.py", "--json"], \
        f"probe 36③（回歸）：不帶引號路徑反斜線不應被吃掉，got {_unquoted_argv}"

    # 37. codex turn.failed（provider 熔斷等）：exit 0 + verdict 空 + MIN_VERDICT_CHARS=0 +
    #     COMMAND="muse" 仍應 EXIT_UNAVAILABLE，MUST NOT 被 muse 的 min-chars 豁免誤判成功
    #     （今天實測案例：Headroom 路由 provider 全部熔斷，codex 回 turn.failed、rc 仍 0）
    def _fake_turn_failed(arm, prompt, cwd, result, **_kw):
        result.exit = 0
        result.raw_stdout = '{"type":"turn.failed","error":{"message":"所有供應商已熔斷"}}\n'
        result.verdict_text = ""
        result.turn_failed = True
        result.turn_failed_reason = "所有供應商已熔斷"

    _run_one = _fake_turn_failed
    _orig_min_chars4 = MIN_VERDICT_CHARS
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "muse"
            MIN_VERDICT_CHARS = 0
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_UNAVAILABLE, f"turn.failed 37：provider 熔斷應 EXIT_UNAVAILABLE，got {rc}"
    finally:
        _run_one = _orig_run_one4
        COMMAND = _orig_command3
        MIN_VERDICT_CHARS = _orig_min_chars4

    # 38. 未命中任何已知失敗標記的 in-flight 失敗（phase 停在非 PAUSE，例如 Headroom
    #     本身連不上導致 codex 連線被拒、非零退出但沒有 turn.failed／哨兵／早夭／閒置）
    #     → 分類鏈落到 in_flight+exit!=0 的 PAUSE fallback，MUST 仍觸發健康探針；
    #     只有 Headroom preflight/repair 機制自己判定的 PAUSE（phase=="PAUSE"）才該跳過
    def _fake_unclassified_inflight(arm, prompt, cwd, result, **_kw):
        # tasks 2.0c：分類鏈重排後不再依 in_flight 二分，這裡不再手動設該旗標——
        # 真正代表這個情境的是「有 stdout 雜訊但無 verdict」本身。
        result.exit = 1
        result.raw_stdout = "connection refused（非 JSON、無法解析成任何已知事件）"
        result.raw_stderr = "connection refused"
        result.verdict_text = ""

    _run_one = _fake_unclassified_inflight
    try:
        with tempfile.TemporaryDirectory() as td:
            HEALTH_PROBE_CMD = "sle-council-selfcheck-nonexistent-cmd-xyz --json"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_PAUSE, f"probe 38：未分類 in-flight 失敗應仍是 EXIT_PAUSE，got {rc}"
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            rec_last = json.loads(log_text.strip().splitlines()[-1])
            assert rec_last["phase"] != "PAUSE", f"probe 38：本案例的 phase 不該是 PAUSE，got {rec_last['phase']!r}"
            assert rec_last["health_probe"], "probe 38：未命中已知標記的 in-flight PAUSE 仍應觸發健康探針"
    finally:
        _run_one = _orig_run_one4
        HEALTH_PROBE_CMD = _orig_health_cmd

    # 39. 反向對照：Headroom preflight/repair 機制本身判定的 PAUSE（phase 明確設為
    #     "PAUSE"）維持原行為——不觸發探針，探針查的是同一層基礎設施、重跑是白工
    def _fake_preflight_pause(arm, prompt, cwd, result, **_kw):
        # 對照真實路徑（_preflight_arm 失敗）：phase 先設 PAUSE，再拋 _ArmUnavailable，
        # 不落分類鏈——直接命中 except _ArmUnavailable 的 phase=="PAUSE" 分支。
        result.phase = "PAUSE"
        result.recovery = {"status": "PAUSE", "reason": "route_ssot_missing_or_invalid"}
        raise _ArmUnavailable("required Headroom preflight/repair failed")

    _run_one = _fake_preflight_pause
    try:
        with tempfile.TemporaryDirectory() as td:
            HEALTH_PROBE_CMD = "sle-council-selfcheck-nonexistent-cmd-xyz --json"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_PAUSE, f"probe 39：Headroom preflight PAUSE 應維持 EXIT_PAUSE，got {rc}"
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            rec_last = json.loads(log_text.strip().splitlines()[-1])
            assert rec_last["phase"] == "PAUSE", f"probe 39：本案例的 phase 應是 PAUSE，got {rec_last['phase']!r}"
            assert rec_last["health_probe"] == "", "probe 39：Headroom preflight 自己判定的 PAUSE 不該觸發探針"
    finally:
        _run_one = _orig_run_one4
        HEALTH_PROBE_CMD = _orig_health_cmd

    # ---- add-codex-model-ladder ----
    # 注意：`_run_codex_json` 已在 case 15（上方）宣告過 global，此處不可重複宣告
    # （Python: 同一函式內對同名再次 `global` 若其間已有使用會是 SyntaxError）。
    global _preflight_arm, _run_health_probe, ROUTE_SSOT
    _orig_ladder = MODEL_LADDER
    _orig_run_codex_json5 = _run_codex_json
    _orig_preflight_fn = _preflight_arm
    _orig_probe_fn = _run_health_probe
    _orig_route_ssot = ROUTE_SSOT
    _orig_pin5 = SLE_CODEX_MODEL
    _orig_effort5 = SLE_CODEX_REASONING_EFFORT
    _orig_command5 = COMMAND
    # 本機部署常駐設定 SLE_CODEX_MODEL（pin）用於平時單模型驗證；以下階梯相關 case 都要在
    # 「未 pin」的前提下測（design D5：pin 非空會整個停用階梯），案 44 除外——它就是在測
    # pin 生效的那一分支。真正的機器原始值留到本節結尾才還原。
    SLE_CODEX_MODEL = ""

    # 40. 舊 env 不得改變自動路由。（原本還有一條 `_parse_model_ladder("") == DEFAULT_MODEL_LADDER`，
    # 2026-09-19 review 指出它是拿常數跟自己比、DEFAULT 改成什麼都會綠，反而讓人以為階梯值被驗過了；
    # 階梯字面值由下面第 48 條負責、實際派工由 48b 負責，這裡只留真正在驗「舊值被忽略」的那條。）
    assert _parse_model_ladder("legacy:model") == DEFAULT_MODEL_LADDER, "舊 ladder 不得改變自動模型路由"

    # 41. _codex_argv 優先序（design D5，tasks 5.15）：pin 生效忽略傳入階梯 model/effort；
    # 未 pin 時該級自帶 effort 優先、未寫回退全域、兩者皆無不傳 --config。
    try:
        SLE_CODEX_MODEL = "gpt-5.6-luna"
        SLE_CODEX_REASONING_EFFORT = "xhigh"
        argv = _codex_argv("codex", model="gpt-5.6-terra", effort="high")
        assert argv[argv.index("--model") + 1] == "gpt-5.6-luna", "ladder argv：pin 非空時忽略傳入的階梯 model"
        assert argv[argv.index("--config") + 1] == 'model_reasoning_effort="xhigh"', \
            "ladder argv：pin 生效時 effort 用 SLE_CODEX_REASONING_EFFORT"
        SLE_CODEX_MODEL = ""
        SLE_CODEX_REASONING_EFFORT = ""
        argv2 = _codex_argv("codex", model="gpt-5.6-terra", effort="high")
        assert argv2[argv2.index("--model") + 1] == "gpt-5.6-terra", "ladder argv：無 pin 時用傳入的階梯 model"
        assert argv2[argv2.index("--config") + 1] == 'model_reasoning_effort="high"', \
            "ladder argv：無 pin 時該級自帶 effort 優先"
        SLE_CODEX_REASONING_EFFORT = "xhigh"
        argv3 = _codex_argv("codex", model="gpt-5.6-terra", effort="")
        assert argv3[argv3.index("--config") + 1] == 'model_reasoning_effort="xhigh"', \
            "ladder argv：該級未寫 effort 時回退全域 SLE_CODEX_REASONING_EFFORT"
        SLE_CODEX_REASONING_EFFORT = ""
        argv4 = _codex_argv("codex", model="gpt-5.6-terra", effort="")
        assert argv4[argv4.index("--config") + 1] == 'approval_policy="never"', \
            "ladder argv：兩者皆無時仍傳無害 --config 錨點（防 shim 插入 bug，見 §30）"
    finally:
        SLE_CODEX_MODEL = ""  # 本節其餘 case 需要未 pin 的前提，真正原始值留到本節結尾還原
        SLE_CODEX_REASONING_EFFORT = _orig_effort5

    # 42. 換級判定（design D3，tasks 5.9/5.10）：exit 5／8 各自的兩種分流 + 其餘一律換級
    r_weak_empty = _ArmResult(); r_weak_empty.verdict_text = ""
    assert _should_advance_rung(EXIT_WEAK, r_weak_empty) is True, "D3：weak 且 verdict 空應換級（等同無答案）"
    r_weak_short = _ArmResult(); r_weak_short.verdict_text = "短但非空"
    assert _should_advance_rung(EXIT_WEAK, r_weak_short) is False, "D3：weak 但 verdict 非空不換級"
    r_pause_infra = _ArmResult(); r_pause_infra.phase = "PAUSE"
    assert _should_advance_rung(EXIT_PAUSE, r_pause_infra) is False, "D3：phase==PAUSE（基建自判）不換級"
    r_pause_unclassified = _ArmResult(); r_pause_unclassified.phase = "IN_FLIGHT"
    assert _should_advance_rung(EXIT_PAUSE, r_pause_unclassified) is True, "D3：phase!=PAUSE 的未分類 fallback 換級"
    for _code in (EXIT_UNAVAILABLE, EXIT_RATE_LIMIT, EXIT_SILENT):
        assert _should_advance_rung(_code, _ArmResult()) is True, f"D3：exit={_code} 應換級"
    assert _should_advance_rung(EXIT_OK, _ArmResult()) is False, "D3：exit 0 成功不換級"

    # 43. 換級路徑 e2e（tasks 5.2）：第一級 transport 失敗 → 換到第二級 → 成功，整體回 EXIT_OK；
    # 逐級證據矩陣（tasks 5.21）含兩級的 model。
    _call_log43: list[str] = []

    def _fake_ladder_switch(prompt, cwd, result, model="", effort="", **kw):
        _call_log43.append(model)
        if model == "model-a":
            result.exit = 1
            result.raw_stdout = ""
            result.verdict_text = ""
        else:
            result.exit = 0
            result.verdict_text = "第二級成功、內容長度足夠通過長度閘門測試測試測試測試測試" * 2

    MODEL_LADDER = [("model-a", "high"), ("model-b", "medium")]
    _run_codex_json = _fake_ladder_switch
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_OK, f"5.2：第一級失敗換到第二級成功應整體 EXIT_OK，got {rc}"
            assert _call_log43 == ["model-a", "model-b"], f"5.2：應依序打 model-a 再 model-b，got {_call_log43}"
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            rec_last = json.loads(log_text.strip().splitlines()[-1])
            assert len(rec_last["rungs"]) == 2, f"5.21：log rec 應含兩級證據，got {len(rec_last['rungs'])}"
            assert rec_last["rungs"][0]["model"] == "model-a" and rec_last["rungs"][1]["model"] == "model-b", \
                "5.21：逐級證據矩陣應依序記錄兩級的 model"
    finally:
        MODEL_LADDER = _orig_ladder
        _run_codex_json = _orig_run_codex_json5
        COMMAND = _orig_command5

    # 44. pin 生效時停用階梯（design D5，tasks 5.4）：只呼叫一次
    _seen_models44: list[str] = []

    def _fake_pin_check(prompt, cwd, result, model="", effort="", **kw):
        _seen_models44.append(model)
        result.exit = 0
        result.verdict_text = "pin 生效時只應派工一次、內容長度足夠通過門檻測試測試測試" * 2

    SLE_CODEX_MODEL = "pinned-model"
    MODEL_LADDER = [("model-a", "high"), ("model-b", "medium")]
    _run_codex_json = _fake_pin_check
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_OK, f"5.4：pin 生效時應正常成功，got {rc}"
            assert len(_seen_models44) == 1, f"5.4：pin 生效時只應呼叫一次（停用階梯），got {len(_seen_models44)}"
    finally:
        SLE_CODEX_MODEL = ""  # 本節其餘 case 需要未 pin 的前提，真正原始值留到本節結尾還原
        MODEL_LADDER = _orig_ladder
        _run_codex_json = _orig_run_codex_json5
        COMMAND = _orig_command5

    # 45. 階梯沒有時間預算（2026-09-29 翻轉原 tasks 5.5 的預算守衛）：前面的級跑再久，
    # 失敗後下一級都一定開跑，不會出現 budget_exhausted／LADDER-BUDGET 跳級。
    _calls45: list[str] = []

    def _fake_slow_fail45(prompt, cwd, result, model="", effort="", **kw):
        _calls45.append(model)
        time.sleep(0.3)
        result.exit = 1
        result.raw_stdout = ""
        result.verdict_text = ""

    MODEL_LADDER = [("model-a", "high"), ("model-b", "medium"), ("model-c", "low")]
    _run_codex_json = _fake_slow_fail45
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            _err45 = _gemini_io.StringIO()
            with contextlib.redirect_stderr(_err45):
                rc = run_arm("codex", "p", Path(td))
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            rec_last = json.loads(log_text.strip().splitlines()[-1])
            assert _calls45 == ["model-a", "model-b", "model-c"], f"45：每一級都應開跑，got {_calls45}"
            assert all(r["status"] != "budget_exhausted" for r in rec_last["rungs"]), \
                f"45：不應再有 budget_exhausted，got {rec_last['rungs']}"
            assert "LADDER-BUDGET" not in _err45.getvalue(), "45：不應再印 LADDER-BUDGET"
            assert rc == EXIT_UNAVAILABLE, f"45：三級都 transport 失敗應 exit 3，got {rc}"
    finally:
        MODEL_LADDER = _orig_ladder
        _run_codex_json = _orig_run_codex_json5
        COMMAND = _orig_command5

    # 46. 健康探針只在階梯耗盡後跑一次（design D6，tasks 5.6）
    _probe_calls46 = [0]

    def _fake_probe46(arm):
        _probe_calls46[0] += 1
        return "[HEALTH-PROBE:test]"

    def _fake_always_fail46(prompt, cwd, result, model="", effort="", **kw):
        result.exit = 1
        result.raw_stdout = ""
        result.verdict_text = ""

    _run_health_probe = _fake_probe46
    MODEL_LADDER = [("model-a", "high"), ("model-b", "medium")]
    _run_codex_json = _fake_always_fail46
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            run_arm("codex", "p", Path(td))
            assert _probe_calls46[0] == 1, f"5.6：探針只應在階梯耗盡後跑一次，got {_probe_calls46[0]}"
    finally:
        _run_health_probe = _orig_probe_fn
        MODEL_LADDER = _orig_ladder
        _run_codex_json = _orig_run_codex_json5
        COMMAND = _orig_command5

    # 47. Headroom preflight 只在階梯迴圈外執行一次（design D2，tasks 5.19）
    _preflight_calls47 = [0]

    def _fake_preflight_ok(arm, cwd, result, allow_repair=True):
        _preflight_calls47[0] += 1
        result.phase = "READY"
        return True

    def _fake_fail_all47(prompt, cwd, result, model="", effort="", **kw):
        result.exit = 1
        result.raw_stdout = ""
        result.verdict_text = ""

    _preflight_arm = _fake_preflight_ok
    ROUTE_SSOT = "dummy-route-ssot"
    MODEL_LADDER = [("model-a", "high"), ("model-b", "medium"), ("model-c", "low")]
    _run_codex_json = _fake_fail_all47
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            run_arm("codex", "p", Path(td), enforce_recovery=True)
            assert _preflight_calls47[0] == 1, f"5.19：preflight 應只呼叫一次（迴圈外），got {_preflight_calls47[0]}"
    finally:
        _preflight_arm = _orig_preflight_fn
        ROUTE_SSOT = _orig_route_ssot
        MODEL_LADDER = _orig_ladder
        _run_codex_json = _orig_run_codex_json5
        COMMAND = _orig_command5

    # 48. 自動路由紅線：唯一內建階梯為「Luna/xhigh → Terra/xhigh」，manifest 不得塞模型名。
    _model_name_pattern = re.compile(r"gpt-(5\.6|6)-(luna|terra|sol)\b")
    _repo_root = Path(__file__).resolve().parent.parent
    _council_text = (_repo_root / "scripts" / "council.py").read_text(encoding="utf-8")
    _self_check_start = _council_text.index("def _self_check")
    _module_level_src = _council_text[:_self_check_start]
    assert DEFAULT_MODEL_LADDER == [("gpt-6-luna", "xhigh"), ("gpt-5.6-terra", "xhigh")], \
        "5.22：自動階梯必須固定 Luna/xhigh → Terra/xhigh"
    # 兩級都具名：SLE 呼叫的 codex 臂不再沿用 ~/.codex/config.toml 的模型與 effort。
    assert _codex_argv("codex", model="gpt-6-luna", effort="xhigh").count("--model") == 1, \
        "5.22：階梯第一級 SHALL 顯式指定 Luna"
    assert "gpt-5.6-sol" not in _module_level_src, \
        "5.22：council.py 自動路由不得含 Sol"

    # 20h. claude 臂的 spawn／auth／plugin 三項由 --live-arm 探針覆蓋（花錢、需顯式開關，不自動跑）。
    # 離線這幾條只驗「探針在、旗標有宣告、旗標有接到分派、只有那一條路進得去」；
    # 真證據要人顯式喊 --live-arm。needle 一律串接：本檔到處含這些字串，直接寫會把自己算進去
    # （2026-10-25 突變測試實測：不串接時「探針被刪掉」與「旗標被摘掉」兩種破壞都照綠）。
    _probe_def = "def _live_arm_probe" + "(cwd: Path) -> int:"
    _probe_call = "_live_arm_probe" + "("
    _flag_decl = 'ap.add_argument("' + '--live-arm"'
    assert _probe_def in _council_text, "20h：--live-arm 探針函式不見了"
    assert _flag_decl in _council_text, "20h：--live-arm 沒在 argparse 宣告，探針變成死碼"
    assert "if a.live_" + "arm:" in _council_text, "20h：旗標沒接到分派，喊了也不會跑"
    assert _council_text.count(_probe_call) == 2, \
        f"20h：探針應只有 def 與分派兩處，got {_council_text.count(_probe_call)} 處"
    _sc_only = _council_text[_self_check_start:_council_text.index("def main(")]  # self-check 本體，不含 main
    assert _probe_call not in _sc_only, \
        "20h：self-check 裡出現了探針呼叫——離線跑 --self-check 會偷偷花錢"

    # 48b. 行為測試（review M-3）：上面幾條只比對常數，擋不住「run_arm 忘了把第一級傳下去」
    # 這種回歸——那正是 2026-08-22～09-19 之間實際發生過的事。這條**不覆寫 MODEL_LADDER**，
    # 用真正的預設值跑一次 run_arm，斷言第一級確實派出 Luna/xhigh。
    _seen_48b: list[tuple[str, str]] = []

    def _fake_48b(prompt, cwd, result, model="", effort="", **kw):
        _seen_48b.append((model, effort))
        result.exit = 0
        result.verdict_text = "預設階梯第一級行為測試、內容長度足夠通過長度閘門測試測試" * 2

    _orig_ladder_48b = MODEL_LADDER
    _orig_run_48b = _run_codex_json
    _orig_command_48b = COMMAND
    MODEL_LADDER = list(DEFAULT_MODEL_LADDER)
    _run_codex_json = _fake_48b
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_OK, f"48b：預設階梯第一級成功應 EXIT_OK，got {rc}"
            assert _seen_48b == [("gpt-6-luna", "xhigh")], \
                f"48b：未 pin 時 run_arm 第一級 SHALL 派出 Luna/xhigh，got {_seen_48b}"
    finally:
        MODEL_LADDER = _orig_ladder_48b
        _run_codex_json = _orig_run_48b
        COMMAND = _orig_command_48b
    for _manifest_rel in (
        ".claude-plugin/plugin.json", ".codex-plugin/plugin.json",
        "gemini-extension.json", "plugin.json",
    ):
        _manifest_path = _repo_root / _manifest_rel
        if _manifest_path.exists():
            _manifest_text = _manifest_path.read_text(encoding="utf-8")
            assert not _model_name_pattern.search(_manifest_text), f"5.22：{_manifest_rel} MUST NOT 含具體模型名"

    # 49-52. 分類鏈修復的正向驗證（design D2a／tasks 5.12）：MUST NOT fake _run_one，
    # 改 fake 更底層的 _run_codex_json，讓真正的 _run_one（含設 in_flight 那段）被執行到。
    MODEL_LADDER = []  # 這四條驗證分類鏈本身、非階梯，確保只跑一級

    # 49.（原 muse 逾時保全：總時長上限 2026-09-29 移除後不再有逾時，整條刪除）
    # 50. 非零退出且 verdict 非空、非 muse → weak，而非 PAUSE
    def _fake_50(prompt, cwd, result, model="", effort="", **kw):
        result.exit = 1
        result.raw_stdout = "有雜訊但仍有 verdict"
        result.verdict_text = "非零退出但確實有內容的 verdict、應歸類 weak 而非未分類 PAUSE" * 2

    _run_codex_json = _fake_50
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_WEAK, f"5.12②：非零退出+verdict非空+非muse 應 weak，got {rc}"
    finally:
        COMMAND = _orig_command5

    # 51. 連續 rate-limit → dispatch 發生 2 次且回 exit 6（修復前實跑為 1 次、exit 8）
    _call51 = [0]

    def _fake_51(prompt, cwd, result, model="", effort="", **kw):
        _call51[0] += 1
        result.exit = 1
        result.raw_stdout = ""
        result.raw_stderr = "Rate limit exceeded for org-xxx"
        result.verdict_text = ""

    _run_codex_json = _fake_51
    _orig_sleep3 = time.sleep
    time.sleep = lambda _s: None  # type: ignore[assignment]
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_RATE_LIMIT, f"5.12③：連續 rate-limit 應 exit=6，got {rc}"
            assert _call51[0] == 2, f"5.12③：應 dispatch 2 次（原始+重試），got {_call51[0]}"
    finally:
        time.sleep = _orig_sleep3  # type: ignore[assignment]
        COMMAND = _orig_command5

    # 52. 非零退出、原始 stdout 為空或只有空白、無 turn.failed 與哨兵、verdict 空 → transport_fail
    def _fake_52(prompt, cwd, result, model="", effort="", **kw):
        result.exit = 1
        result.raw_stdout = "   \n\t "
        result.raw_stderr = "connection reset"
        result.verdict_text = ""

    _run_codex_json = _fake_52
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_UNAVAILABLE, f"5.12④：無 stdout 無 verdict 非零退出應 transport_fail(3)，got {rc}"
    finally:
        COMMAND = _orig_command5
        MODEL_LADDER = _orig_ladder
        _run_codex_json = _orig_run_codex_json5
        SLE_CODEX_MODEL = _orig_pin5  # 本節結尾還原機器真正的 pin 設定

    # 5.6c-5.20（本機部署常駐 SLE_CODEX_MODEL pin 會整個停用階梯，design D5）：以下六條
    # 新案例多數要測未 pin 前提下的階梯行為，比照上一節做法先清 pin、於本節最末統一還原。
    SLE_CODEX_MODEL = ""

    # 5.6c：add-codex-model-ladder task 5.6c — turn_failed=True 且 verdict_text 非空、
    # COMMAND="muse" 時 MUST NOT 被判為 ok_partial，應仍回 EXIT_UNAVAILABLE。哨兵／
    # turn.failed 是工具自己講明已失敗，分類鏈在 muse 保全分支之前就攔下（見 case 37：
    # 那一條是 verdict 空、本案改驗 verdict 非空同樣不可被 muse 保全繞過）。
    def _fake_5_6c(prompt, cwd, result, model="", effort="", **kw):
        result.exit = 0
        result.raw_stdout = "有部分輸出但 turn.failed"
        result.verdict_text = "turn.failed 但仍有非空 verdict、不該被 muse 保全繞過判成功" * 2
        result.turn_failed = True
        result.turn_failed_reason = "provider 熔斷（模擬）"

    MODEL_LADDER = []
    _run_codex_json = _fake_5_6c
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "muse"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_UNAVAILABLE, f"5.6c：turn_failed+非空 verdict+muse 應 EXIT_UNAVAILABLE，got {rc}"
    finally:
        COMMAND = _orig_command5
        MODEL_LADDER = _orig_ladder
        _run_codex_json = _orig_run_codex_json5

    # 5.13：add-codex-model-ladder task 5.13 — 跨臂回歸：`_run_rung` 抽取後 gemini／claude
    # 臂行為不變（這兩臂不套用 model ladder，仍走既有單級路徑）：正常成功 → EXIT_OK。
    # （原 (b) 逾時+muse 保全已隨總時長上限移除。）`_run_gemini` 已在函式開頭宣告過 global。
    _orig_run_gemini5_13 = _run_gemini

    def _fake_gemini_ok_5_13(prompt, cwd, result, **kw):
        result.exit = 0
        result.verdict_text = "gemini 臂單級成功、內容長度足夠通過長度閘門測試測試測試" * 2

    _run_gemini = _fake_gemini_ok_5_13
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            rc = run_arm("gemini", "p", Path(td))
            assert rc == EXIT_OK, f"5.13(a)：gemini 臂正常成功應 EXIT_OK，got {rc}"
    finally:
        _run_gemini = _orig_run_gemini5_13
        COMMAND = _orig_command5

    # 5.14：add-codex-model-ladder task 5.14 — rate-limit 與階梯組合順序：第一級遇到
    # rate-limit 要先做「級內單次重試」，重試仍 rate-limit 才換到第二級。驗總派工次數
    # 恰好 3（第一級初次 + 級內重試 + 第二級）且 log rec 確實含兩級證據。
    _call_count_5_14 = [0]

    def _fake_5_14(prompt, cwd, result, model="", effort="", **kw):
        _call_count_5_14[0] += 1
        if _call_count_5_14[0] <= 2:
            result.exit = 1
            result.raw_stdout = ""
            result.raw_stderr = "Rate limit exceeded for org-xxx"
            result.verdict_text = ""
        else:
            result.exit = 0
            result.verdict_text = "第二級成功、內容長度足夠通過長度閘門測試測試測試測試" * 2

    MODEL_LADDER = [("modelA", "low"), ("modelB", "medium")]
    _run_codex_json = _fake_5_14
    _orig_sleep_5_14 = time.sleep
    time.sleep = lambda _s: None  # type: ignore[assignment]
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_OK, f"5.14：級內重試後換級成功應 EXIT_OK，got {rc}"
            assert _call_count_5_14[0] == 3, \
                f"5.14：應恰好 3 次派工（第一級初次+級內重試+第二級），got {_call_count_5_14[0]}"
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            rec_last = json.loads(log_text.strip().splitlines()[-1])
            assert len(rec_last["rungs"]) == 2, f"5.14：應進到第二級，got rungs={rec_last['rungs']}"
    finally:
        time.sleep = _orig_sleep_5_14  # type: ignore[assignment]
        MODEL_LADDER = _orig_ladder
        _run_codex_json = _orig_run_codex_json5
        COMMAND = _orig_command5

    # 5.17：add-codex-model-ladder task 5.17 — Headroom preflight/repair 覆蓋（原本零覆蓋）。
    # `_preflight_arm`／`_repair_headroom` 已存在於模組內（見上方函式定義，非本 case 新增），
    # 用 monkeypatch `_run_capture` 驗證（不起真 PowerShell）。fix-council-preflight-hang：
    # 原本 patch 的是 `subprocess.run`，preflight/repair 改走 `_run_capture` 後必須跟著換
    # 目標，否則這四格會因為「沒人呼叫 subprocess.run」而假綠、實際零覆蓋。
    _orig_run_capture_5_17 = _run_capture

    # ① ROUTE_SSOT 未設定 → main() 會把 enforce_recovery 設為 False（`bool(ROUTE_SSOT)`），
    # run_arm 完全不碰 preflight／_run_capture，派工行為不受影響。
    _calls_5_17a = [0]

    def _counting_run_5_17a(*a, **kw):
        _calls_5_17a[0] += 1
        raise AssertionError("5.17①：不該呼叫 _run_capture")

    def _fake_ok_5_17a(prompt, cwd, result, model="", effort="", **kw):
        result.exit = 0
        result.verdict_text = "未設 ROUTE_SSOT 時派工正常成功、內容長度足夠測試測試測試測試" * 2

    _run_capture = _counting_run_5_17a
    MODEL_LADDER = []
    ROUTE_SSOT = ""
    _run_codex_json = _fake_ok_5_17a
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            rc = run_arm("codex", "p", Path(td), enforce_recovery=bool(ROUTE_SSOT))
            assert rc == EXIT_OK, f"5.17①：未設 ROUTE_SSOT 時派工應正常成功，got {rc}"
            assert _calls_5_17a[0] == 0, f"5.17①：未設 ROUTE_SSOT 完全不該呼叫 _run_capture，got {_calls_5_17a[0]} 次"
    finally:
        _run_capture = _orig_run_capture_5_17
        MODEL_LADDER = _orig_ladder
        _run_codex_json = _orig_run_codex_json5
        COMMAND = _orig_command5
        ROUTE_SSOT = _orig_route_ssot

    with tempfile.TemporaryDirectory() as _route_td_5_17:
        _fake_route_5_17 = Path(_route_td_5_17) / "route.ps1"
        _fake_route_5_17.write_text("# fake route ssot", encoding="utf-8")

        # ② 預檢回報健康 → 不再呼叫修復（只有一次 subprocess.run 呼叫、且不含 Repair）
        _calls_5_17b: list[str] = []

        def _run_5_17b(cmd, *a, **kw):
            _calls_5_17b.append(" ".join(cmd))
            return 0, json.dumps({"status": "ok"}), "", 4242

        def _fake_ok_after_preflight_5_17(prompt, cwd, result, model="", effort="", **kw):
            result.exit = 0
            result.verdict_text = "健康預檢後正常派工、內容長度足夠通過長度閘門測試測試測試測試" * 2

        _run_capture = _run_5_17b
        ROUTE_SSOT = str(_fake_route_5_17)
        MODEL_LADDER = []
        _run_codex_json = _fake_ok_after_preflight_5_17
        try:
            with tempfile.TemporaryDirectory() as td:
                COMMAND = "review"
                rc = run_arm("codex", "p", Path(td), enforce_recovery=True)
                assert rc == EXIT_OK, f"5.17②：健康預檢後應正常派工成功，got {rc}"
                assert not any("Repair" in c for c in _calls_5_17b), "5.17②：健康時不應再呼叫修復"
                assert len(_calls_5_17b) == 1, f"5.17②：只該呼叫一次 preflight probe，got {len(_calls_5_17b)}"
        finally:
            _run_capture = _orig_run_capture_5_17
            MODEL_LADDER = _orig_ladder
            _run_codex_json = _orig_run_codex_json5
            COMMAND = _orig_command5

        # ③ 預檢不健康且可修 → 修一次、再驗一次；重驗仍不健康 → EXIT_PAUSE，
        # 且修復呼叫次數恰好 1 次（不可無限重試）。
        _calls_5_17c: list[str] = []

        def _run_5_17c(cmd, *a, **kw):
            joined = " ".join(cmd)
            _calls_5_17c.append(joined)
            status = {"status": "ok"} if "Repair" in joined else {"status": "not_ok"}
            return 0, json.dumps(status), "", 4243

        def _fake_should_not_dispatch_5_17(prompt, cwd, result, model="", effort="", **kw):
            raise AssertionError("5.17③：preflight 失敗不該派工")

        _run_capture = _run_5_17c
        ROUTE_SSOT = str(_fake_route_5_17)
        MODEL_LADDER = []
        _run_codex_json = _fake_should_not_dispatch_5_17
        try:
            with tempfile.TemporaryDirectory() as td:
                COMMAND = "review"
                rc = run_arm("codex", "p", Path(td), enforce_recovery=True)
                assert rc == EXIT_PAUSE, f"5.17③：修復後重驗仍不健康應回 EXIT_PAUSE，got {rc}"
                repair_calls = [c for c in _calls_5_17c if "Repair" in c]
                assert len(repair_calls) == 1, \
                    f"5.17③：修復呼叫次數應恰好 1 次（不可無限重試），got {len(repair_calls)}"
        finally:
            _run_capture = _orig_run_capture_5_17
            MODEL_LADDER = _orig_ladder
            _run_codex_json = _orig_run_codex_json5
            COMMAND = _orig_command5

    ROUTE_SSOT = _orig_route_ssot

    # ⑤ council.py 只消費 SSOT 回傳的結構化結果、不自行重新判斷 port 健康：整個模組
    # 只有一處把探針結果轉成布林（`_preflight_arm` 內、依 `evidence.get("status")`），
    # 沒有第二條獨立的 port-check 邏輯。用既有 `_council_text`（case 48 讀入）grep 對照。
    _healthy_flag_count = len(re.findall(r"healthy\s*=", _council_text))
    assert _healthy_flag_count == 1, \
        f"5.17⑤：port 健康判斷應唯一來自 SSOT 探針回傳、不該有第二處獨立判斷，got {_healthy_flag_count} 處"
    # ④ port 被他人持有或有活躍 session：契約要求的是「MUST NOT 終止該行程」，**不是**
    # 「不得呼叫修復」。安全保證住在 route SSOT 那一側——`Invoke-HeadroomPortRepair` 一開頭
    # 就先取狀態，遇到 `PAUSE`（owner_marker_or_active_session）直接返回，走不到 `Stop-Process`。
    # council.py 這側只負責委派並消費結果，這正是同組 Requirement「判定與修復都委派給 SSOT」
    # 要的分工；若改成 Python 自己先判斷「這種不健康不要修」，反而是把 SSOT 的判斷邏輯複製一份。
    # 因此本格驗兩件事：委派後拿到 PAUSE 就收手回 EXIT_PAUSE、且 council.py 自己沒有發出
    # 任何 SSOT 兩個進入點以外的命令（沒有自行終止行程的路徑）。
    _calls_5_17d: list[list[str]] = []

    def _run_5_17d(cmd, *a, **kw):
        _calls_5_17d.append(list(cmd))
        # 探針與修復都回報 PAUSE：port 被非預期行程持有／有活躍 session。
        return 0, json.dumps({"status": "PAUSE", "reason": "owner_marker_or_active_session"}), "", 4244

    def _fake_no_dispatch_5_17d(prompt, cwd, result, model="", effort="", **kw):
        raise AssertionError("5.17④：preflight 判定 PAUSE 時不該派工")

    _run_capture = _run_5_17d
    ROUTE_SSOT = str(_fake_route_5_17)
    MODEL_LADDER = []
    _run_codex_json = _fake_no_dispatch_5_17d
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            rc = run_arm("codex", "p", Path(td), enforce_recovery=True)
            assert rc == EXIT_PAUSE, f"5.17④：port 被佔用時應回 EXIT_PAUSE，got {rc}"
            joined = [" ".join(c) for c in _calls_5_17d]
            assert all(
                ("Get-HeadroomPortStatus" in c) or ("Invoke-HeadroomPortRepair" in c)
                for c in joined
            ), f"5.17④：council.py 只該呼叫 SSOT 的兩個進入點，got {joined}"
            assert not any(
                tok in c for c in joined for tok in ("Stop-Process", "taskkill", "kill")
            ), f"5.17④：council.py 自身 MUST NOT 發出終止行程的命令，got {joined}"
    finally:
        _run_capture = _orig_run_capture_5_17
        ROUTE_SSOT = _orig_route_ssot
        MODEL_LADDER = _orig_ladder
        _run_codex_json = _orig_run_codex_json5
        COMMAND = _orig_command5

    # 5.19b：add-codex-model-ladder task 5.19b — stdin.write 失敗（BrokenPipeError）情境：
    # 真正的 `_run_codex_json`（見 663-677 行）在 stdin 寫失敗時轉成 `_ArmUnavailable`、
    # MUST NOT 設 phase="PAUSE"（那是「換模型也沒用」的語意，stdin 寫不進去恰好相反、
    # 最該換下一級試）。① 單級：轉換後應是 EXIT_UNAVAILABLE、phase 不可為 PAUSE。
    # ② 兩級：應換到下一級並在下一級成功。
    def _fake_5_19b_single(prompt, cwd, result, model="", effort="", **kw):
        raise _ArmUnavailable("codex stdin write 失敗（BrokenPipeError）")

    MODEL_LADDER = []
    _run_codex_json = _fake_5_19b_single
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_UNAVAILABLE, f"5.19b①：BrokenPipeError 應轉成 EXIT_UNAVAILABLE，got {rc}"
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            rec_last = json.loads(log_text.strip().splitlines()[-1])
            assert rec_last["phase"] != "PAUSE", \
                f"5.19b①：BrokenPipeError 轉換後不可標成 phase=PAUSE，got {rec_last['phase']!r}"
    finally:
        MODEL_LADDER = _orig_ladder
        _run_codex_json = _orig_run_codex_json5
        COMMAND = _orig_command5

    _call_log_5_19b: list[str] = []

    def _fake_5_19b_switch(prompt, cwd, result, model="", effort="", **kw):
        _call_log_5_19b.append(model)
        if model == "modelA":
            raise _ArmUnavailable("codex stdin write 失敗（BrokenPipeError）")
        result.exit = 0
        result.verdict_text = "第二級成功、內容長度足夠通過長度閘門測試測試測試測試" * 2

    MODEL_LADDER = [("modelA", "low"), ("modelB", "medium")]
    _run_codex_json = _fake_5_19b_switch
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_OK, f"5.19b②：BrokenPipeError 換級後成功應 EXIT_OK，got {rc}"
            assert _call_log_5_19b == ["modelA", "modelB"], \
                f"5.19b②：應依序打 modelA 再 modelB，got {_call_log_5_19b}"
    finally:
        MODEL_LADDER = _orig_ladder
        _run_codex_json = _orig_run_codex_json5
        COMMAND = _orig_command5

    # 5.20：add-codex-model-ladder task 5.20 — live log 分級保留：階梯跑兩級時
    # `.rsx/run/council/live.codex.log` 應同時含第一級與第二級輸出、第二級不可覆蓋
    # 第一級，且切級處有一行含 model/effort 的分級標記（`_setup_live_log(..., append=True)`
    # + 663-591 行標記寫法；此處在 fake 內原樣重現該段行為，讓 self-check 不需真跑 codex CLI）。
    def _fake_5_20(prompt, cwd, result, model="", effort="", append_live_log=False, **kw):
        live_out = _setup_live_log(cwd, "codex", append=append_live_log)
        if append_live_log:
            live_out.write(f"\n===== rung switch: model={model or '(default)'} effort={effort or '(default)'} =====\n")
        if model == "modelA":
            live_out.write("RUNG1-OUTPUT-MARKER\n")
            live_out.close()
            result.exit = 1
            result.raw_stdout = ""
            result.verdict_text = ""
        else:
            live_out.write("RUNG2-OUTPUT-MARKER\n")
            live_out.close()
            result.exit = 0
            result.verdict_text = "第二級成功、內容長度足夠通過長度閘門測試測試測試測試" * 2

    MODEL_LADDER = [("modelA", "low"), ("modelB", "medium")]
    _run_codex_json = _fake_5_20
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_OK, f"5.20：兩級跑完成功應 EXIT_OK，got {rc}"
            live_text = (Path(td) / ".rsx" / "run" / "council" / "live.codex.log").read_text(encoding="utf-8")
            assert "RUNG1-OUTPUT-MARKER" in live_text, "5.20：live log 應保留第一級輸出"
            assert "RUNG2-OUTPUT-MARKER" in live_text, "5.20：live log 應保留第二級輸出（不覆蓋第一級）"
            assert re.search(r"rung switch:.*model=.*effort=", live_text), \
                "5.20：切級處應有一行含 model/effort 的分級標記"
    finally:
        MODEL_LADDER = _orig_ladder
        _run_codex_json = _orig_run_codex_json5
        COMMAND = _orig_command5
        SLE_CODEX_MODEL = _orig_pin5  # 本節（5.6c-5.20）結尾還原機器真正的 pin 設定

    # 61. ship review C-2 迴歸案例：級內 rate-limit 重試若自己拋出非預期例外（dispatcher
    # 自身 bug，而非模型/渠道問題），`retry_terminal_status` 短路 SHALL 讓分類鏈維持
    # `except Exception` 分支定案的 PAUSE，MUST NOT 被通用分類鏈的 transport_fail 覆寫成
    # exit=3 而誤觸發換級（delta review Minor-1：此前 60 case 全綠但無一條覆蓋這條路徑）。
    _calls_61 = [0]

    def _fake_61(prompt, cwd, result, model="", effort="", **kw):
        _calls_61[0] += 1
        if _calls_61[0] == 1:
            result.exit = 1
            result.raw_stdout = ""
            result.raw_stderr = "Rate limit exceeded for org-xxx\n"
            result.verdict_text = ""
        else:
            raise RuntimeError("dispatcher 自身非預期例外（模擬）")

    _run_codex_json = _fake_61
    _orig_sleep_61 = time.sleep
    time.sleep = lambda _s: None
    MODEL_LADDER = [("model-a", "high"), ("model-b", "medium")]
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_PAUSE, f"61：重試自身例外應維持 EXIT_PAUSE，got {rc}"
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            rec_last = json.loads(log_text.strip().splitlines()[-1])
            assert rec_last["phase"] == "PAUSE", \
                f"61：分類鏈 MUST NOT 覆寫例外分支已定案的 phase，got {rec_last['phase']!r}"
            rungs = rec_last.get("rungs") or []
            assert len(rungs) == 1 and rungs[0]["status"] == "pause", \
                f"61：dispatcher 自身例外 MUST NOT 觸發換級（只應嘗試第一級），got {rungs}"
    finally:
        time.sleep = _orig_sleep_61
        MODEL_LADDER = _orig_ladder
        _run_codex_json = _orig_run_codex_json5
        COMMAND = _orig_command5

    # 62. council-arm-lifecycle：owned scope 必須同時收回 root 與它在 lease 內建立的 child。
    # gate 讓 child 在 Job Object / process group 已掛上後才 spawn，避免把 race 當成測試結果。
    def _pid_alive(_pid: int) -> bool:
        if os.name == "nt":
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            kernel32.WaitForSingleObject.restype = ctypes.c_uint32
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int
            # SYNCHRONIZE：等程序物件 signaled（handle 含工作目錄都已放掉）才算死。只看
            # GetExitCodeProcess 會在結束碼已設、handle 還沒放完的空窗判死，收尾刪暫存目錄時
            # 撞 WinError 32（2026-09-29 實測）。
            handle = kernel32.OpenProcess(0x00100000, False, _pid)
            if not handle:
                return False
            still_running = kernel32.WaitForSingleObject(handle, 0) == 0x102  # WAIT_TIMEOUT
            kernel32.CloseHandle(handle)
            return still_running
        try:
            os.kill(_pid, 0)
            return True
        except OSError:
            return False

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        ready = root / "ready"
        gate = root / "gate"
        child_pid_file = root / "child.pid"
        root_script = (
            "import pathlib, subprocess, sys, time\n"
            "ready, gate, child_pid = map(pathlib.Path, sys.argv[1:])\n"
            "ready.write_text('ready', encoding='utf-8')\n"
            "while not gate.exists(): time.sleep(0.01)\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
            "child_pid.write_text(str(child.pid), encoding='ascii')\n"
            "time.sleep(120)\n"
        )
        lease = _ClaudeProcessLease.start(
            [sys.executable, "-c", root_script, str(ready), str(gate), str(child_pid_file)],
            root,
            os.environ.copy(),
        )
        try:
            _deadline = time.monotonic() + 3
            while not ready.exists() and time.monotonic() < _deadline:
                time.sleep(0.01)
            assert ready.exists(), "62：owned lease 測試 root 未進入 ready"
            gate.write_text("go", encoding="ascii")
            # 等「有內容」而非只等「檔案存在」：write_text 先建檔再寫，機器忙時中間那一瞬
            # 讀到的是空字串、int() 會 ValueError（本輪加的 70b① fixture 放大了這個 race）。
            _deadline = time.monotonic() + 5
            while time.monotonic() < _deadline:
                if child_pid_file.exists() and child_pid_file.read_text(encoding="ascii").strip():
                    break
                time.sleep(0.01)
            _pid_text = child_pid_file.read_text(encoding="ascii").strip() if child_pid_file.exists() else ""
            assert _pid_text, "62：owned lease 測試 child 未建立（或 pid 檔未寫入）"
            child_pid = int(_pid_text)
            cleanup_ok = lease.terminate_tree()
            assert cleanup_ok, "62：閒置中止 cleanup 應收回 owned root/tree"
            _deadline = time.monotonic() + 2
            while _pid_alive(child_pid) and time.monotonic() < _deadline:
                time.sleep(0.01)
            assert not _pid_alive(child_pid), "62：owned child 不得在中止後存活"
        finally:
            if lease.proc.poll() is None:
                lease.terminate_tree()

    # 63. outer-runner termination：wrapper 被精確終止後，Job Object handle close
    # 必須仍收回 Claude root/tree；不使用 broad process kill。
    with tempfile.TemporaryDirectory() as td:
        state = Path(td)
        wrapper_script = (
            "import os, pathlib, subprocess, sys, time\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from council import _ClaudeProcessLease\n"
            "state = pathlib.Path(sys.argv[2])\n"
            "ready = state / 'ready'\n"
            "gate = state / 'gate'\n"
            "child_pid_file = state / 'child.pid'\n"
            "root_script = (\n"
            "  \"import pathlib, subprocess, sys, time\\n\"\n"
            "  \"ready, gate, child_pid = map(pathlib.Path, sys.argv[1:])\\n\"\n"
            "  \"ready.write_text('ready', encoding='utf-8')\\n\"\n"
            "  \"while not gate.exists(): time.sleep(0.01)\\n\"\n"
            "  \"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\\n\"\n"
            "  \"child_pid.write_text(str(child.pid), encoding='ascii')\\n\"\n"
            "  \"time.sleep(120)\\n\"\n"
            ")\n"
            "lease = _ClaudeProcessLease.start([sys.executable, '-c', root_script, str(ready), str(gate), str(child_pid_file)], state, os.environ.copy())\n"
            "deadline = time.monotonic() + 3\n"
            "while not ready.exists() and time.monotonic() < deadline: time.sleep(0.01)\n"
            "gate.write_text('go', encoding='ascii')\n"
            "deadline = time.monotonic() + 5\n"
            # 同 case 62：等內容不只等存在，否則忙碌時會把空字串寫進 pids
            "while time.monotonic() < deadline:\n"
            "    if child_pid_file.exists() and child_pid_file.read_text(encoding='ascii').strip(): break\n"
            "    time.sleep(0.01)\n"
            "(state / 'pids').write_text(f'{lease.proc.pid},{child_pid_file.read_text(encoding=\"ascii\").strip()}', encoding='ascii')\n"
            "while True: time.sleep(1)\n"
        )
        wrapper = subprocess.Popen(
            [sys.executable, "-c", wrapper_script, str(Path(__file__).resolve().parent), str(state)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            # 同 case 62：等「兩個 pid 都寫進去」而非只等檔案存在（review R2 (4)：
            # 原本只檢查 exists，忙碌時會拿到半寫入的內容再炸在 int()）。
            _deadline = time.monotonic() + 6
            _pids_txt = ""
            while time.monotonic() < _deadline:
                if (state / "pids").exists():
                    _pids_txt = (state / "pids").read_text(encoding="ascii").strip()
                    if _pids_txt.count(",") == 1 and all(v.strip() for v in _pids_txt.split(",")):
                        break
                time.sleep(0.02)
            assert _pids_txt.count(",") == 1 and all(v.strip() for v in _pids_txt.split(",")), \
                f"63：outer wrapper 未建立 lifecycle fixture（pids 內容={_pids_txt!r}）"
            root_pid, child_pid = [int(v) for v in _pids_txt.split(",")]
            wrapper.kill()
            wrapper.wait(timeout=5)
            _deadline = time.monotonic() + 3
            while (_pid_alive(root_pid) or _pid_alive(child_pid)) and time.monotonic() < _deadline:
                time.sleep(0.02)
            assert not _pid_alive(root_pid), "63：outer wrapper 終止後 root 不得存活"
            assert not _pid_alive(child_pid), "63：outer wrapper 終止後 child 不得存活"
        finally:
            if wrapper.poll() is None:
                wrapper.kill()
                wrapper.wait(timeout=5)

    # 64-65. lifecycle status 不得被既有 muse 保全或 ladder fallback 混成成功／換級。
    _orig_run_one_lifecycle = _run_one
    _orig_command_lifecycle = COMMAND
    _orig_ladder_lifecycle = MODEL_LADDER

    def _fake_reaped_idle(arm, prompt, cwd, result, **_kw):
        # claude 臂閒置中止且 owned tree 已收回：有半截內容、又是 muse，也不得被保全成成功。
        result.recovery = {"owner": "claude", "scope": "windows_job_object", "cleanup": "reaped"}
        result.idle_failed = True
        result.exit = -9
        result.raw_stdout = result.verdict_text = "閒置中止前的半截內容"

    def _fake_orphan_reap_failed(arm, prompt, cwd, result, **_kw):
        raise _ArmLifecycleFailure(
            "模擬 owned cleanup failure",
            {"owner": "claude", "scope": "windows_job_object", "cleanup": "failed"},
        )

    _run_one = _fake_reaped_idle
    try:
        with tempfile.TemporaryDirectory() as td:
            COMMAND = "muse"
            MODEL_LADDER = []
            rc = run_arm("claude", "p", Path(td))
            assert rc == EXIT_SILENT, f"64：claude 閒置中止應 exit 7，got {rc}"
            rec = json.loads((Path(td) / ".rsx" / "run" / "council" / "log.claude.jsonl").read_text(encoding="utf-8").strip().splitlines()[-1])
            assert rec["status"] == "silent", f"64：status 應為 silent，got {rec['status']!r}"
            assert rec["recovery"].get("cleanup") == "reaped", f"64：應保留 recovery.cleanup，got {rec['recovery']!r}"
    finally:
        _run_one = _fake_orphan_reap_failed
        try:
            with tempfile.TemporaryDirectory() as td:
                COMMAND = "review"
                MODEL_LADDER = []
                rc = run_arm("claude", "p", Path(td))
                assert rc == EXIT_PAUSE, f"65：orphan_reap_failed 應 PAUSE，got {rc}"
                rec = json.loads((Path(td) / ".rsx" / "run" / "council" / "log.claude.jsonl").read_text(encoding="utf-8").strip().splitlines()[-1])
                assert rec["status"] == "orphan_reap_failed", f"65：status 應明確，got {rec['status']!r}"
                assert rec["phase"] == "PAUSE", f"65：cleanup failure 不得 fallback，got phase={rec['phase']!r}"
        finally:
            _run_one = _orig_run_one_lifecycle
            COMMAND = _orig_command_lifecycle
            MODEL_LADDER = _orig_ladder_lifecycle

    # 66-78. harden-council-arm-binary-resolution + nested council guard。
    _orig_resolver_66 = _resolve_trusted_binary
    _orig_which_66 = shutil.which
    _orig_is_file_66 = Path.is_file
    Path.is_file = lambda _self: True
    shutil.which = lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AssertionError("66：已知候選命中時不應掃描 PATH")
    )
    try:
        candidate_66 = _known_binary_candidates("codex")[0]
        assert _resolve_trusted_binary("codex") == str(candidate_66), "66：應直接命中已知 shim"
    finally:
        Path.is_file = _orig_is_file_66
        shutil.which = _orig_which_66
        _resolve_trusted_binary = _orig_resolver_66

    _orig_os_name_67 = os.name
    _orig_pathsep_67 = os.pathsep
    _orig_known_67 = _known_binary_candidates
    _orig_which_67 = shutil.which
    calls_67: list[tuple[str, str | None]] = []
    _known_binary_candidates = lambda _name: []
    shutil.which = lambda name, path=None: (calls_67.append((name, path)) or None)
    os.name = "nt"
    os.pathsep = ";"
    try:
        assert _resolve_trusted_binary("claude", r"\\server\share;C:\safe;relative") is None, "67：找不到候選應回傳 None"
        assert calls_67 == [("claude", r"C:\safe")], f"67：PATH 應只傳合法本機項目，got {calls_67}"
    finally:
        os.name = _orig_os_name_67
        os.pathsep = _orig_pathsep_67
        _known_binary_candidates = _orig_known_67
        shutil.which = _orig_which_67

    _orig_os_name_68 = os.name
    _orig_pathsep_68 = os.pathsep
    os.name = "nt"
    os.pathsep = ";"
    try:
        assert _sanitized_path_dirs(r"C:\ok;\\server\share;relative;D:/also-ok") == [r"C:\ok", "D:/also-ok"], "68：Windows PATH 過濾錯誤"
    finally:
        os.name = _orig_os_name_68
        os.pathsep = _orig_pathsep_68
    _orig_os_name_68b = os.name
    _orig_pathsep_68b = os.pathsep
    os.name = "posix"
    os.pathsep = ":"
    try:
        assert _sanitized_path_dirs("/usr/bin::relative") == ["/usr/bin"], "68：POSIX PATH 過濾錯誤"
    finally:
        os.name = _orig_os_name_68b
        os.pathsep = _orig_pathsep_68b

    _orig_which_69 = shutil.which
    _orig_os_name_69 = os.name
    _orig_pathsep_69 = os.pathsep
    calls_69: list[tuple[str, str | None]] = []
    shutil.which = lambda name, path=None: (calls_69.append((name, path)) or None)
    os.name = "nt"
    os.pathsep = ";"
    try:
        assert _known_binary_candidates("unknown-arm") == [], "69：未知名稱不應產生候選"
        assert _resolve_trusted_binary("unknown-arm", r"C:\safe") is None
        assert calls_69 == [("unknown-arm", r"C:\safe")], "69：未知名稱仍應走有限 PATH fallback"
    finally:
        shutil.which = _orig_which_69
        os.name = _orig_os_name_69
        os.pathsep = _orig_pathsep_69

    _orig_resolver_70 = _resolve_trusted_binary
    _resolve_trusted_binary = lambda name, env_path=None: "FAKE_PWSH" if name == "pwsh" else _orig_resolver_70(name, env_path)
    try:
        with tempfile.TemporaryDirectory() as td:
            route_70 = Path(td) / "route.ps1"
            route_70.write_text("# test", encoding="utf-8")
            assert _route_command(route_70, "Get-HeadroomPortStatus", 18787)[0] == "FAKE_PWSH", "70：route 應使用 resolver"
    finally:
        _resolve_trusted_binary = _orig_resolver_70
    _orig_resolver_70b = _resolve_trusted_binary
    # fix-council-preflight-hang：spawn-guard 的 patch 目標跟著 preflight 換成 `_run_capture`，
    # 否則這道保護會靜默失效（preflight 已不再直接呼叫 `subprocess.run`）。
    _orig_run_capture_70 = _run_capture
    _resolve_trusted_binary = lambda name, env_path=None: None if name == "pwsh" else _orig_resolver_70b(name, env_path)
    _run_capture = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("70：pwsh 缺失時不應 spawn"))
    _orig_route_ssot_70 = ROUTE_SSOT
    try:
        with tempfile.TemporaryDirectory() as td:
            route_70 = Path(td) / "route.ps1"
            route_70.write_text("# test", encoding="utf-8")
            ROUTE_SSOT = str(route_70)
            r_70 = _ArmResult()
            assert not _preflight_arm("codex", Path(td), r_70) and r_70.phase == "PAUSE", "70：pwsh 缺失應 PAUSE"
            assert r_70.recovery.get("reason") == "pwsh_not_found", "70：應記錄 pwsh_not_found"
    finally:
        ROUTE_SSOT = _orig_route_ssot_70
        _run_capture = _orig_run_capture_70
        _resolve_trusted_binary = _orig_resolver_70b

    # 70a：2026-10-13 — 修復逾時（pwsh 被砍）但 proxy 已起來，複檢健康就放行；仍不健康則 PAUSE，
    # 且 stderr 訊息要點名失敗步驟與下一步指令。
    _orig_resolver_70a, _orig_run_capture_70a, _orig_route_ssot_70a = _resolve_trusted_binary, _run_capture, ROUTE_SSOT
    _resolve_trusted_binary = lambda name, env_path=None: "FAKE_PWSH" if name == "pwsh" else _orig_resolver_70a(name, env_path)
    try:
        with tempfile.TemporaryDirectory() as td:
            route_70a = Path(td) / "route.ps1"
            route_70a.write_text("# test", encoding="utf-8")
            ROUTE_SSOT = str(route_70a)
            for recheck_ok in (True, False):
                probes = iter(['{"status":"repairable","listener":false}',
                               '{"status":"ok"}' if recheck_ok else '{"status":"repairable","listener":false}'])

                def _fake_cap_70a(command, *_a, **_k):
                    if "Invoke-HeadroomPortRepair" in command[-1]:
                        raise subprocess.TimeoutExpired(command, 90)
                    return 0, next(probes), "", 1
                _run_capture = _fake_cap_70a
                r_70a = _ArmResult()
                got = _preflight_arm("codex", Path(td), r_70a)
                assert got is recheck_ok, f"70a：recheck_ok={recheck_ok} 應回 {recheck_ok}"
                if not recheck_ok:
                    assert r_70a.phase == "PAUSE", "70a：複檢仍壞應 PAUSE"
                    msg = _preflight_pause_message("codex", r_70a.recovery)
                    assert "失敗步驟=repair" in msg and "TimeoutExpired" in msg and "Invoke-HeadroomPortRepair -Port 18788" in msg, msg
    finally:
        ROUTE_SSOT, _run_capture, _resolve_trusted_binary = _orig_route_ssot_70a, _orig_run_capture_70a, _orig_resolver_70a

    # 70b：fix-council-preflight-hang — `_run_capture` 的核心保證。
    #
    # ⚠️ review M-2 修正：**第一版的 fixture 是假綠**。當時只跑 `time.sleep(30)`，沒有孫程序
    # 繼承 stdout/stderr handle，舊的 `subprocess.run(capture_output=True, timeout=2)` 實測也
    # 只要 2.09s 就返回——那格根本測不到迴歸。真正的觸發條件是「子程序留下**繼承同一組 pipe
    # handle 的常駐孫程序**」，所以 fixture 必須自己 spawn 一個孫程序（Popen 預設繼承父的
    # stdout/stderr）。本格因此分兩步：先用對照組證明 fixture 真的能卡住舊實作，再驗新實作有界。
    with tempfile.TemporaryDirectory() as _td_70b:
        _fx_70b = Path(_td_70b) / "hang_fixture.py"
        _fx_70b.write_text(
            "import subprocess, sys, time\n"
            # 孫程序繼承父的 stdout/stderr handle：pipe 因此等不到 EOF
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(25)'])\n"
            "time.sleep(20)\n",
            encoding="utf-8",
        )
        _old_70b = Path(_td_70b) / "old_impl.py"
        _old_70b.write_text(
            "import subprocess, sys\n"
            f"subprocess.run([sys.executable, r'{_fx_70b}'], capture_output=True, timeout=2)\n",
            encoding="utf-8",
        )

        # ①-a 對照組：舊實作在此 fixture 下**必須**卡住。若它 8 秒內就返回，代表 fixture 沒有
        #      命中觸發條件，這格等於沒測到東西——直接把測試判失敗，不要靜靜地假綠。
        _ctl_70b = subprocess.Popen(
            [sys.executable, str(_old_70b)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
        )
        try:
            _ctl_70b.wait(timeout=8)
            raise AssertionError(
                "70b①-a：fixture 失效——舊 subprocess.run(capture_output,timeout=2) 竟在 8s 內返回，"
                "代表沒造出繼承 handle 的孫程序，本格測不到迴歸"
            )
        except subprocess.TimeoutExpired:
            _ctl_70b.kill(); _ctl_70b.wait()  # fixture 有效（舊實作確實卡住）

        # ①-b 實驗組：同一個 fixture，新實作必須在設定秒數附近返回。
        _t0_70b = time.monotonic()
        try:
            _run_capture([sys.executable, str(_fx_70b)], timeout=2)
            raise AssertionError("70b①-b：逾時應拋 TimeoutExpired")
        except subprocess.TimeoutExpired:
            pass
        _elapsed_70b = time.monotonic() - _t0_70b
        assert _elapsed_70b < 8, \
            f"70b①-b：逾時應在秒級返回（無界 drain 的迴歸），got {_elapsed_70b:.1f}s"

    # ② 契約：回傳 4-tuple、pid 有值、universal-newlines 正規化（`\r\n` → `\n`）。

    _rc_70b, _out_70b, _err_70b, _pid_70b = _run_capture(
        # buffer.write：走 binary 避開 Windows text mode 把 `\n` 再轉成 `\r\n`（否則測的是
        # 子程序的換行行為、不是 `_run_capture` 的正規化）。
        [sys.executable, "-c", r"import sys; sys.stdout.buffer.write(b'a\r\nb\rc'); sys.stderr.buffer.write(b'e')"],
        timeout=30, encoding="utf-8", errors="strict",
    )
    assert (_rc_70b, _out_70b, _err_70b) == (0, "a\nb\nc", "e"), \
        f"70b②：contract 應為 (rc, 正規化 stdout, stderr)，got {(_rc_70b, _out_70b, _err_70b)!r}"
    assert isinstance(_pid_70b, int) and _pid_70b > 0, f"70b②：pid 應可供 receipt 記錄，got {_pid_70b!r}"

    # 70b③：Patch E 的兩段式處置。
    #
    # ⚠️ review M-3 修正：**第一版斷言「不該留下暫存檔」是錯的**。70b① 的 fixture 造出繼承
    # handle 的孫程序後，`unlink` 必定失敗、`%TEMP%` 一定留下 `sle-cap-*`——這正是我們在追的
    # 洩漏本身。所以正確的斷言不是「沒有殘留」，而是：
    #   (i) 洩漏當下**被印成一行**（可見化，不是靜默）
    #   (ii) 下次啟動時**真的被回收**（不累積）
    # 前者靠 `_cleanup_capture_tempfile` 的 `[CAPTURE-LEAK]`，後者靠 `_reap_stale_capture_tempfiles`。
    _capdir_70b = _capture_dir()
    assert _capdir_70b is not None, "70b③：正常環境下專用暫存目錄應通過驗證"
    _leaked_70b = sorted(_capdir_70b.iterdir())
    assert _leaked_70b, \
        "70b③：70b① 的 fixture 應造出至少一個刪不掉的暫存檔，否則代表 fixture 沒命中繼承條件"

    # (i) review R2：洩漏必須**印得出來**，不能只是靜靜地留檔。直接餵一個「刪不掉」的
    #     情境給 `_cleanup_capture_tempfile`（開著自己的 handle 就刪不掉），驗 marker 出現。
    _io_70b = _gemini_io.StringIO()
    _held_70b = tempfile.NamedTemporaryFile(dir=_capdir_70b, prefix="sle-cap-", suffix=".held", delete=False)
    try:
        _orig_stderr_70b = sys.stderr
        sys.stderr = _io_70b
        try:
            _ok_70b = _cleanup_capture_tempfile(_held_70b.name)  # 不傳 close：handle 仍開著
        finally:
            sys.stderr = _orig_stderr_70b
        assert _ok_70b is False and "[CAPTURE-LEAK]" in _io_70b.getvalue(), \
            f"70b③(i)：刪不掉時必須印出 [CAPTURE-LEAK]，got ok={_ok_70b} out={_io_70b.getvalue()[:120]!r}"
    finally:
        _held_70b.close()
        try:
            os.unlink(_held_70b.name)
        except OSError:
            pass
    _leaked_70b = sorted(_capdir_70b.iterdir())

    # (i-b) review R2 X-1：reaper 的邊界是專用目錄，**不是檔名前綴**。目錄外同名檔不得被碰。
    _decoy_70b = Path(tempfile.gettempdir()) / "sle-cap-not-ours.out"
    _decoy_70b.write_text("someone else's file", encoding="utf-8")

    # (ii) 孫程序此時多半已結束（fixture 的 sleep(25) 未必到期，所以只斷言「有回收動作、
    #      且回收後不會比原本更多」；真正的不累積保證是每次啟動都跑一次）。
    _reaped_70b = _reap_stale_capture_tempfiles()
    _after_70b = sorted(_capdir_70b.iterdir())
    assert len(_after_70b) <= len(_leaked_70b), \
        f"70b③：回收後不該變多，before={len(_leaked_70b)} after={len(_after_70b)}"
    assert _reaped_70b == len(_leaked_70b) - len(_after_70b), \
        f"70b③：回收計數應與實際減少數一致，reaped={_reaped_70b} delta={len(_leaked_70b) - len(_after_70b)}"
    try:
        assert _decoy_70b.exists(), \
            "70b③(i-b)：reaper 只該碰專用目錄，目錄外的同名檔 MUST NOT 被刪（ownership 邊界）"
    finally:
        _decoy_70b.unlink(missing_ok=True)

    # 70b③(i-c)：review R3 X-1a — 目錄「裡面」也要有邊界。前綴不符的檔案、以及子目錄，
    # reaper MUST NOT 碰（`mkdir(exist_ok=True)` 可能撿到早就存在、裡面有別人東西的目錄）。
    _intruder_70b = _capdir_70b / "not-ours.txt"
    _intruder_70b.write_text("someone else put this here", encoding="utf-8")
    _subdir_70b = _capdir_70b / f"{_CAPTURE_PREFIX}subdir"
    _subdir_70b.mkdir(exist_ok=True)
    try:
        _reap_stale_capture_tempfiles()
        assert _intruder_70b.exists(), "70b③(i-c)：前綴不符的檔案 MUST NOT 被回收"
        assert _subdir_70b.is_dir(), "70b③(i-c)：即使前綴相符，子目錄也 MUST NOT 被回收"
    finally:
        _intruder_70b.unlink(missing_ok=True)
        _subdir_70b.rmdir()

    # 70b③(ii)：fail-closed — 專用目錄驗不過時，reaper MUST NOT 刪任何東西。
    _orig_capname_70b = _CAPTURE_DIR_NAME
    _CAPTURE_DIR_NAME = "sle-council-capture-selfcheck-notadir"
    _fakefile_70b = Path(tempfile.gettempdir()) / _CAPTURE_DIR_NAME
    _fakefile_70b.write_text("我是檔案不是目錄", encoding="utf-8")  # mkdir 會 FileExistsError
    try:
        assert _capture_dir() is None, "70b③(ii)：同名的是檔案而非目錄時應 fail-closed 回 None"
        assert _reap_stale_capture_tempfiles() == 0, "70b③(ii)：目錄不可信時 reaper 不得刪任何東西"
        assert _fakefile_70b.exists(), "70b③(ii)：fail-closed 時 MUST NOT 動到那個同名檔"
    finally:
        _CAPTURE_DIR_NAME = _orig_capname_70b
        _fakefile_70b.unlink(missing_ok=True)

    # 70c：watchdog 在區塊正常結束時 MUST NOT 開火（否則每輪 preflight 都會被誤殺）。
    with tempfile.TemporaryDirectory() as _td_70c:
        with _preflight_watchdog(Path(_td_70c), "codex", 0.3):
            pass
        time.sleep(0.6)  # 超過 limit：若 done.set() 沒生效，這裡整個 process 已被 _exit
        assert not (Path(_td_70c) / ".rsx" / "run" / "council" / "log.codex.jsonl").exists(), \
            "70c：正常結束不該留下 watchdog 開火紀錄"

    # 70d：review C-1/M-2 — watchdog **真的會開火**，而且開火時留下完整證據。
    # 70c 只驗「不誤殺」，不驗「該殺時有殺」。這格在**隔離子程序**裡跑（watchdog 會 os._exit，
    # 在本程序內測會把 self-check 一起帶走），斷言三件事：exit code = EXIT_PAUSE、
    # receipt 帶得到 phase、暫存檔清單有被記錄下來。
    with tempfile.TemporaryDirectory() as _td_70d:
        _wd_70d = Path(_td_70d) / "watchdog_probe.py"
        _wd_70d.write_text(
            "import importlib.util, sys, time\n"
            "from pathlib import Path\n"
            f"spec = importlib.util.spec_from_file_location('c', r'{Path(__file__).resolve()}')\n"
            "m = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(m)\n"
            "with m._preflight_watchdog(Path(sys.argv[1]), 'codex', 0.5, phase='preflight'):\n"
            "    time.sleep(30)\n",
            encoding="utf-8",
        )
        _p_70d = subprocess.run(
            [sys.executable, str(_wd_70d), _td_70d],
            capture_output=True, text=True, timeout=60,
        )
        assert _p_70d.returncode == EXIT_PAUSE, \
            f"70d：watchdog 開火應以 EXIT_PAUSE({EXIT_PAUSE}) 結束，got {_p_70d.returncode}"
        assert "[ARM-UNAVAILABLE" in _p_70d.stderr, \
            f"70d：開火應印出 ARM-UNAVAILABLE，got stderr={_p_70d.stderr[:200]!r}"
        _wdlog_70d = Path(_td_70d) / ".rsx" / "run" / "council" / "log.codex.jsonl"
        assert _wdlog_70d.exists(), "70d：開火前必須先寫 receipt（os._exit 不能靜默消失）"
        _recs_70d = [json.loads(x) for x in _wdlog_70d.read_text(encoding="utf-8").splitlines() if x.strip()]
        _fired_70d = [r for r in _recs_70d if r.get("status") == "watchdog_fired"]
        assert len(_fired_70d) == 1, f"70d：應恰有一筆 watchdog_fired，got {len(_fired_70d)}"
        assert _fired_70d[0].get("phase") == "preflight", \
            f"70d：receipt 必須帶 phase 才能定位卡點，got {_fired_70d[0].get('phase')!r}"
        assert _fired_70d[0].get("exit") == EXIT_PAUSE and "tempfiles_at_fire" in _fired_70d[0], \
            f"70d：receipt 應含 exit 與暫存檔清單，got {sorted(_fired_70d[0])}"

    _orig_is_file_71 = Path.is_file
    Path.is_file = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("71：sanitizer 不得 I/O"))
    try:
        assert _sanitized_path_dirs(r"C:\safe;D:\other") == [r"C:\safe", r"D:\other"], "71：sanitizer 應為純字串"
    finally:
        Path.is_file = _orig_is_file_71

    assert _usable_base_dir("relative") is None and _usable_base_dir(r"\\server\share") is None, "72：不可信 base 應拒絕"
    _orig_home_72 = Path.home
    Path.home = staticmethod(lambda: (_ for _ in ()).throw(RuntimeError("home unavailable")))
    try:
        assert _safe_home() is None, "72：home lookup 例外應安全回傳 None"
    finally:
        Path.home = _orig_home_72

    _orig_known_73 = _known_binary_candidates
    _orig_which_73 = shutil.which
    _known_binary_candidates = lambda _name: []
    shutil.which = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("73：空 PATH 不應呼叫 which"))
    try:
        assert _resolve_trusted_binary("codex", r"\\server\share") is None, "73：空的過濾 PATH 應短路"
    finally:
        _known_binary_candidates = _orig_known_73
        shutil.which = _orig_which_73

    sentinel_env_74 = {"PATH": "SENTINEL"}
    calls_74: dict[str, object] = {}
    _orig_claude_env_74 = _claude_env
    _orig_resolver_74 = _resolve_trusted_binary
    _orig_lease_start_74 = _ClaudeProcessLease.start
    _claude_env = lambda: sentinel_env_74
    _resolve_trusted_binary = lambda name, env_path=None: calls_74.update({"name": name, "path": env_path}) or "FAKE_CLAUDE"
    def _fake_lease_start_74(argv, cwd, env):
        calls_74.update({"argv": argv, "env": env})
        raise _ArmLifecycleFailure("74: wiring", {"scope": "test", "cleanup": "n/a"})
    _ClaudeProcessLease.start = _fake_lease_start_74
    try:
        with tempfile.TemporaryDirectory() as td:
            try:
                _run_claude("p", Path(td), _ArmResult())
            except _ArmLifecycleFailure:
                pass
        assert calls_74["name"] == "claude" and calls_74["path"] == "SENTINEL", "74：Claude resolver 接線錯誤"
        assert calls_74["argv"][0] == "FAKE_CLAUDE" and calls_74["env"] is sentinel_env_74, "74：Claude lease 接線錯誤"
        _argv74 = calls_74["argv"]
        assert _argv74[_argv74.index("--output-format") + 1] == "stream-json" and "--verbose" in _argv74, \
            f"74：claude 臂須走 stream-json＋--verbose 才有 mid-run 事件給閒置看門狗，got {_argv74}"
    finally:
        _claude_env = _orig_claude_env_74
        _resolve_trusted_binary = _orig_resolver_74
        _ClaudeProcessLease.start = _orig_lease_start_74

    _orig_resolver_75 = _resolve_trusted_binary
    _orig_popen_75 = subprocess.Popen
    captured_75: dict[str, object] = {}
    def _fake_resolver_75(name, env_path=None):
        captured_75.setdefault("calls", []).append((name, env_path))
        return {"codex": "FAKE_CODEX", "agy": "FAKE_AGY"}.get(name)
    def _fake_popen_75(argv, **kwargs):
        captured_75.setdefault("argvs", []).append(argv)
        captured_75.setdefault("envs", []).append(kwargs.get("env"))
        raise OSError("75: wiring")
    _resolve_trusted_binary = _fake_resolver_75
    subprocess.Popen = _fake_popen_75
    try:
        with tempfile.TemporaryDirectory() as td:
            try:
                _run_codex_json("p", Path(td), _ArmResult())
            except _ArmUnavailable:
                pass
            try:
                _run_gemini("p", Path(td), _ArmResult())
            except _ArmUnavailable:
                pass
        assert [c[0] for c in captured_75["calls"]] == ["codex", "agy"], "75：四臂 resolver 呼叫名稱錯誤"
        assert all(env.get(COUNCIL_NESTED_ENV) == "1" for env in captured_75["envs"]), "75：外部臂子程序應繼承 nested marker"
    finally:
        _resolve_trusted_binary = _orig_resolver_75
        subprocess.Popen = _orig_popen_75

    # 76-77：home 防護也必須覆蓋兩個外部 env builder，且不得污染 parent env。
    _orig_home_76 = Path.home
    baseline_path_76 = os.environ.get("PATH", "")
    Path.home = staticmethod(lambda: (_ for _ in ()).throw(RuntimeError("home unavailable")))
    try:
        assert _codex_env()["PATH"] == baseline_path_76 and _claude_env()["PATH"] == baseline_path_76, "76：home 失敗不得注入 shim PATH"
        assert os.environ.get(COUNCIL_NESTED_ENV) != "1", "77：parent env 不得被 builder 改寫"
    finally:
        Path.home = _orig_home_76

    # 78：真實子程序 fixture；guard 必須早於 parser、prompt、Headroom、binary 與 self-check。
    with tempfile.TemporaryDirectory() as td:
        for args_78 in (
            ["--help"],
            ["--not-a-real-option"],
            ["--self-check"],
            ["--merge-log", "--cwd", td],
            ["--arm", "claude", "--prompt-file", str(Path(td) / "missing")],
        ):
            child_env_78 = os.environ.copy()
            child_env_78[COUNCIL_NESTED_ENV] = "1"
            child_78 = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), *args_78],
                env=child_env_78, capture_output=True, text=True, encoding="utf-8", timeout=5,
            )
            assert child_78.returncode == EXIT_UNAVAILABLE, f"78：{args_78} 應快速回 EXIT_UNAVAILABLE"
            assert COUNCIL_NESTED_ENV in child_78.stderr and "nested council invocation blocked" in child_78.stderr, "78：nested guard 訊息缺失"

    # 79-83. 沒有總時長上限（2026-09-29）：用真的子程序當假臂，走完整的 pipe → reader →
    # 閒置看門狗 → 分類鏈。假臂讀完 stdin 後，silent 模式整段不出聲；其餘模式每 0.2 秒吐一個
    # 事件、持續 secs 秒，最後吐 codex 的 item.completed 或 claude 的 result envelope。
    _fake_arm_src = (
        "import json, sys, time\n"
        "kind, secs = sys.argv[1], float(sys.argv[2])\n"
        "sys.stdin.read()\n"
        "if kind == 'silent':\n"
        "    time.sleep(secs); sys.exit(0)\n"
        "end = time.monotonic() + secs\n"
        "while time.monotonic() < end:\n"
        "    print(json.dumps({'type': 'item.started'}), flush=True); time.sleep(0.2)\n"
        "text = 'FAKE-ARM-VERDICT ' * 10\n"
        "if kind == 'codex':\n"
        "    print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': text}}), flush=True)\n"
        "else:\n"
        "    print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': text, 'usage': {}}), flush=True)\n"
    )
    _arm_plan: dict[str, tuple[str, str]] = {}
    _saved_79 = (IDLE_TIMEOUT_S, EARLY_FAIL_S, MIN_VERDICT_CHARS, COMMAND, ROUTE_SSOT, MODEL_LADDER,
                 SLE_CODEX_MODEL, HEALTH_PROBE_CMD, _resolve_trusted_binary, _codex_argv, _claude_argv, sys.argv)
    IDLE_TIMEOUT_S = 1
    EARLY_FAIL_S = 0          # 隔離早夭，只驗閒置看門狗
    COMMAND = "review"
    ROUTE_SSOT = ""           # 不跑真的 Headroom preflight
    HEALTH_PROBE_CMD = ""     # 不跑真的健康探針
    SLE_CODEX_MODEL = ""
    _resolve_trusted_binary = lambda name, env_path=None: sys.executable
    _codex_argv = lambda exe, model="", effort="": [exe, "-c", _fake_arm_src, *_arm_plan[model]]
    _claude_argv = lambda exe: [exe, "-c", _fake_arm_src, *_arm_plan["claude"]]

    def _last_rec(td_: str, arm_: str) -> dict:
        _p = Path(td_) / ".rsx" / "run" / "council" / f"log.{arm_}.jsonl"
        return json.loads(_p.read_text(encoding="utf-8").strip().splitlines()[-1])

    try:
        # 79. 有輸出就不截斷：假 codex 臂持續吐事件 3 秒（> 閒置門檻 1 秒），呼叫端還傳了舊的
        #     `--timeout 1`——應跑到做完 exit 0，並明講 --timeout 已不生效。
        MODEL_LADDER = []
        _arm_plan[""] = ("codex", "3")
        with tempfile.TemporaryDirectory() as td:
            _pf = Path(td) / "prompt.md"
            # 邊界宣告是派發閘門（review 沒宣告直接 EXIT_PAUSE），這測的是閒置看門狗，先給合法 prompt
            _pf.write_text("SCAN_ROOTS：\n- C:/sle/scripts\n", encoding="utf-8")
            sys.argv = ["council.py", "--arm", "codex", "--prompt-file", str(_pf), "--cwd", td, "--timeout", "1"]
            _err, _out = _gemini_io.StringIO(), _gemini_io.StringIO()
            _t0 = time.monotonic()
            with contextlib.redirect_stderr(_err), contextlib.redirect_stdout(_out):
                rc = main()
            _took = time.monotonic() - _t0
            assert rc == EXIT_OK, f"79：持續有輸出應跑完 exit 0，got {rc}；stderr={_err.getvalue()[-500:]!r}"
            assert _took >= 2.5, f"79：應跑滿假臂的 3 秒，實際 {_took:.1f}s（被提早截斷？）"
            assert "FAKE-ARM-VERDICT" in _out.getvalue(), "79：verdict 應印到 stdout"
            assert "[TIMEOUT-DEPRECATED]" in _err.getvalue() and "--timeout 1" in _err.getvalue(), \
                "79：傳了 --timeout 應明講已不生效"
            assert "[ARM-IDLE" not in _err.getvalue(), "79：持續有輸出不應觸發閒置看門狗"

        # 80. 啟動後完全沒輸出 → 閒置門檻後 exit 7、印 [ARM-IDLE: codex]。
        _arm_plan[""] = ("silent", "30")
        with tempfile.TemporaryDirectory() as td:
            _err = _gemini_io.StringIO()
            _t0 = time.monotonic()
            with contextlib.redirect_stderr(_err):
                rc = run_arm("codex", "p", Path(td))
            _took = time.monotonic() - _t0
            assert rc == EXIT_SILENT, f"80：完全無輸出應 exit 7，got {rc}"
            assert "[ARM-IDLE: codex]" in _err.getvalue(), "80：應印 [ARM-IDLE: codex]"
            assert 0.9 <= _took < 10, f"80：應在閒置門檻（1s）後不久中止，實際 {_took:.1f}s"

        # 81. 階梯第一級閒置 → 一定進第二級（不再有「預算不足跳過」）。
        MODEL_LADDER = [("model-a", "max"), ("model-b", "max")]
        _arm_plan["model-a"] = ("silent", "30")
        _arm_plan["model-b"] = ("codex", "0.5")
        with tempfile.TemporaryDirectory() as td:
            _err = _gemini_io.StringIO()
            with contextlib.redirect_stderr(_err), contextlib.redirect_stdout(_gemini_io.StringIO()):
                rc = run_arm("codex", "p", Path(td))
            _rungs = _last_rec(td, "codex")["rungs"]
            assert rc == EXIT_OK, f"81：第二級成功應整體 exit 0，got {rc}"
            assert [(r["model"], r["status"], r["exit"]) for r in _rungs] == [
                ("model-a", "silent", EXIT_SILENT), ("model-b", "ok", EXIT_OK),
            ], f"81：第一級閒置後應進第二級並成功，got {_rungs}"
            assert "LADDER-BUDGET" not in _err.getvalue(), "81：不應再有預算不足跳級"
        MODEL_LADDER = []

        # 82. claude 臂串流：持續吐事件 1.5 秒（> 閒置門檻）後吐 result envelope → exit 0，
        #     事件同步 tee 到 live log。走真的 owned process lease。
        _arm_plan["claude"] = ("claude", "1.5")
        with tempfile.TemporaryDirectory() as td:
            with contextlib.redirect_stderr(_gemini_io.StringIO()), contextlib.redirect_stdout(_gemini_io.StringIO()):
                rc = run_arm("claude", "p", Path(td))
            _rec = _last_rec(td, "claude")
            assert rc == EXIT_OK, f"82：claude 串流臂持續有輸出應 exit 0，got {rc}；rec={_rec}"
            assert _rec["recovery"].get("cleanup") == "reaped", f"82：正常結束也要收回 owned scope，got {_rec['recovery']}"
            _live = (Path(td) / ".rsx" / "run" / "council" / "live.claude.log").read_text(encoding="utf-8")
            assert "item.started" in _live and '"type": "result"' in _live, "82：claude 事件應即時 tee 到 live log"

        # 83. claude 臂完全沒輸出 → 閒置中止 exit 7，owned tree 已收回（root 不得存活）。
        _arm_plan["claude"] = ("silent", "30")
        with tempfile.TemporaryDirectory() as td:
            _err = _gemini_io.StringIO()
            with contextlib.redirect_stderr(_err):
                rc = run_arm("claude", "p", Path(td))
            _rec = _last_rec(td, "claude")
            assert rc == EXIT_SILENT, f"83：claude 完全無輸出應 exit 7，got {rc}"
            assert "[ARM-IDLE: claude]" in _err.getvalue(), "83：應印 [ARM-IDLE: claude]"
            assert _rec["recovery"].get("cleanup") == "reaped", f"83：閒置中止後應收回 owned tree，got {_rec['recovery']}"
            assert not _pid_alive(int(_rec["recovery"]["root_pid"])), "83：閒置中止後 claude root 不得存活"
    finally:
        (IDLE_TIMEOUT_S, EARLY_FAIL_S, MIN_VERDICT_CHARS, COMMAND, ROUTE_SSOT, MODEL_LADDER,
         SLE_CODEX_MODEL, HEALTH_PROBE_CMD, _resolve_trusted_binary, _codex_argv, _claude_argv, sys.argv) = _saved_79

    # 90. check_goal_ledger 審查帳欄位：只認「本輪題號：」行（背景提到的題號不算）、全形數字轉半形、兩臂 verdict 寫法
    _f = _ledger_fields("背景提到題 9\n本輪題號：題１ 題3\n", "- **Verdict**：**CONDITIONAL**\n## 已讀證據\n- a.py:1\n")
    assert _f == {"questions": [1, 3], "has_verdict": True, "verdict": "CONDITIONAL", "has_evidence": True}, f"90：{_f}"
    _f = _ledger_fields("題 2 的背景", "Verdict 未定")
    assert _f == {"questions": [], "has_verdict": False, "verdict": None, "has_evidence": False}, f"90：{_f}"
    for _p, _want in (("- **本輪題號**：題1–3\n", [1, 2, 3]), ("> 本輪題號：題1（第2輪，EXP-157 v2.3）\n", [1]),
                      ("本輪題號：題9\n引用舊 prompt\n## 本輪題號：第2題\n", [2])):
        assert _ledger_fields(_p, "")["questions"] == _want, f"90：{_p!r}"

    # 91. SCAN_ROOTS：反斜線被吃成控制字元（\f \r \t）→ 擋；路徑不存在只警告；說明文字裡的 `C:\`、中文標點、
    #     萬用字元段、網址都不誤報
    with tempfile.TemporaryDirectory() as td:
        _ok = Path(td).as_posix()
        (Path(td) / "graph").mkdir()
        _p = (f"`SCAN_ROOTS` 是硬性資源邊界，禁止 `find C:\\`\nSCAN_ROOTS：{_ok}（程式）；{_ok}/graph。只讀：不要改；"
              f"{_ok}/graph/F236_*.md；https://example.com/x；{_ok}/no_such_dir（文件）\n說明行 D:/not/listed\n")
        _c, _m = _scan_roots_problems(_p)
        assert _c == [] and len(_m) == 1 and _m[0].endswith("no_such_dir"), f"91：{_c} {_m}"
        for _eaten in ("\f", "\r", "\t", "\x0b"):
            _c, _ = _scan_roots_problems(f"SCAN_ROOTS：C:/x{_eaten}indings\n- {_ok}\n")
            assert len(_c) == 1, f"91：{_eaten!r} 應被擋"
        assert _scan_roots_problems(f"SCAN_ROOTS: {_ok}\r\n") == ([], []), "91：CRLF 行尾與存在的根不該被擋"
        assert _scan_roots_problems(f"SCAN_ROOTS：\n-\t{_ok}\n\t- {_ok}\n") == ([], []), "91：條列縮排的 Tab 不該被擋"
        _pf = Path(td) / "p.md"  # 走真實派發路徑的讀法：檔案裡的裸 \r 不能被換行吞掉
        _pf.write_bytes(f"SCAN_ROOTS：C:/x/.rsx\run\n".encode("utf-8"))
        assert len(_scan_roots_problems(_pf.read_bytes().decode("utf-8", "replace"))[0]) == 1, "91：檔案裡的裸 \\r 應被擋"

    # 92. 「SCAN_ROOTS：」後的 Tab 是排版不是控制字元（誤擋修復）；整段缺失要能被查出來（不能靜默當通過）
    assert _scan_roots_problems("SCAN_ROOTS:\tC:/x\n")[0] == [], "92：冒號後的 Tab 不該誤判成被吃掉的 \\t"
    assert len(_scan_roots_problems("SCAN_ROOTS：C:/x\ty\n")[0]) == 1, "92：路徑中間的 Tab 仍要擋"
    assert _scan_roots_declared("SCAN_ROOTS:\tC:/x\n") and _scan_roots_declared("- **SCAN_ROOTS**：C:/x"), "92：有這行要認得出"
    assert not _scan_roots_declared("請審查以下變更：\n沒有資源邊界\n"), "92：整段缺失要能被查出來"

    # 93. 「標籤留著、下面的路徑清單被截掉」是最常見的截斷形態，不能靜默當通過；證據判準與 ledger 共用同一份
    assert not _scan_roots_declared("SCAN_ROOTS：\n背景任務如下\n"), "93：有標籤但一條路徑也沒有，仍算整段缺失"
    assert not _scan_roots_declared("- **SCAN_ROOTS**：（見下）\n這行被截斷了\n"), "93：粗體標籤＋無條列路徑"
    assert _scan_roots_declared("- SCAN_ROOTS：\n  - C:/sle/scripts\n"), "93：路徑寫在緊接的條列行也要算"
    # 2026-10-25 事故：正則前綴不認 `#`，主 session 手組的 `## SCAN_ROOTS（...）` 判定為未宣告，
    # 只印警告照樣派發——邊界檢查整輪靜默沒跑。標題寫法兩關都要認。
    assert _scan_roots_declared("## SCAN_ROOTS（只能在這些根目錄下讀取）\n- C:/sle/scripts\n"), \
        "93：markdown 標題寫法要算已宣告"
    assert _scan_roots_declared("### **SCAN_ROOTS** 讀取範圍\n- C:/sle/scripts\n"), \
        "93：標題＋無 `：` 分隔符也要算已宣告"
    assert len(_scan_roots_problems("## SCAN_ROOTS（讀取範圍）\n- C:/x\ty\n")[0]) == 1, \
        "93：標題寫法也要跑控制字元檢查"
    assert not _scan_roots_declared("## SCAN_ROOTS（讀取範圍）\n被截斷了\n"), "93：標題寫法無路徑仍算缺失"
    assert not _ledger_fields("本輪題號：題1\n", "Verdict：**PROCEED**\n本報告不含已讀證據\n")["has_evidence"], \
        "93：arm 端自簽報告（只在句子裡提四個字）不能算讀過證據"
    assert _ledger_fields("本輪題號：題1\n",
                          "Verdict：**PROCEED**\n## 已讀證據（防偷懶）\n- scripts/council.py:162\n")["has_evidence"], \
        "93：範本 adversarial_review.md 要求的標題寫法被誤擋"

    # 94. 2026-10-25 雙臂覆核實測到的三條：空行斷裂、標題帶 Tab、說明句冒充宣告
    assert _scan_roots_declared("## SCAN_ROOTS（讀取範圍）\n\n- C:/sle/scripts\n"), \
        "94：標題與條列之間照 markdown 習慣留空行，仍要算已宣告（原本 break 掉→假缺失）"
    assert len(_scan_roots_problems("## SCAN_ROOTS\n\n- C:/x\ty\n")[0]) == 1, \
        "94：空行之後的條列帶控制字元，不能漏檢（原本漏檢→假綠）"
    assert _scan_roots_problems("## SCAN_ROOTS:\tC:/x\n")[0] == [], \
        "94：標題帶 `## ` 前綴時冒號後的排版 Tab 不該誤判成被吃掉的 \\t（誤判會 EXIT_PAUSE 擋派發）"
    assert not _scan_roots_declared("## SCAN_ROOTS 規範與禁止路徑\n- 嚴禁越界讀取 C:/Windows\n"), \
        "94：說明句開頭＋條列內出現路徑，不是宣告（誤認會讓真的缺失靜默通過）"

    # 96. 標籤行的說明文字不能冒充 root；單行路徑宣告仍須接受
    assert not _scan_roots_declared("## SCAN_ROOTS (forbidden example C:/Windows)\n"), \
        "96：標題括號內的示例路徑不是 SCAN_ROOTS 宣告"
    assert not _scan_roots_declared("SCAN_ROOTS: no root list; e.g. C:/Windows is forbidden\n"), \
        "96：標籤行說明文字中的路徑不是 root 宣告"
    assert _scan_roots_declared("SCAN_ROOTS: C:/sle/scripts - plugin source\n"), \
        "96：行內有效 root 宣告仍應接受"

    # 95. code fence 裡的範例不是宣告（2026-10-25 雙臂實測：只有範例也算已宣告）
    assert not _scan_roots_declared("範例長這樣：\n```markdown\n## SCAN_ROOTS\n- C:/sle/scripts\n```\n照着寫就好\n"), \
        "95：整段 SCAN_ROOTS 只在圍欄範例裡，不是宣告"
    assert _scan_roots_declared("SCAN_ROOTS：\n- C:/sle/scripts\n\n範例：\n```\n## SCAN_ROOTS\n- C:/fake\n```\n"), \
        "95：真宣告在圍欄外，仍要算已宣告（圍欄不能把真的也抹掉）"
    assert _scan_roots_problems("```\nSCAN_ROOTS：\n- C:/x\ty\n```\n") == ([], []), \
        "95：圍欄內範例帶控制字元，不該擋派發（那是範例不是真邊界）"

    print("council.py self-check OK")
    return EXIT_OK


def main() -> int:
    if os.environ.get(COUNCIL_NESTED_ENV) == "1":
        print(
            f"[ARM-UNAVAILABLE] nested council invocation blocked: {COUNCIL_NESTED_ENV}=1",
            file=sys.stderr,
        )
        return EXIT_UNAVAILABLE
    _reap_stale_capture_tempfiles()  # review M-3：回收前幾輪因 handle 被持有而刪不掉的暫存檔
    ap = argparse.ArgumentParser(description="sle 雙臂對抗審查（harden v2）")
    ap.add_argument("--arm", choices=["codex", "gemini", "claude"])
    ap.add_argument("--prompt-file")
    ap.add_argument("--cwd", default=".")
    ap.add_argument("--timeout", type=int, default=None,
                    help="已退役（2026-09-29）：不再有總時長上限，傳了只印提示；時間型截斷只剩 SLE_IDLE_TIMEOUT_S")
    ap.add_argument("--prompt-limit", type=int, default=None,
                    help="prompt-file 字元數上限（CLI > env SLE_PROMPT_LIMIT > 8000）；switch-review-to-file-path-mode v2 加")
    ap.add_argument("--min-chars", type=int, default=None,
                    help="覆寫 MIN_VERDICT_CHARS（default 50）；--command muse 時自動為 0。add-muse-command 加")
    ap.add_argument("--early-fail-s", type=int, default=None,
                    help="覆寫 EARLY_FAIL_S（default 60、優先於 env SLE_EARLY_FAIL_S）；--command muse 時自動為 0"
                         "（muse 會呼叫工具深挖、期間無 stdout）。add-muse-command 加")
    ap.add_argument("--command", default="review",
                    help="caller identity：review（預設，向後相容）/ drift_hunt / muse。"
                         "非 review 時 live/trace 檔名帶前綴；所有 log rec 皆含此欄位供合併過濾。add-muse-command 加")
    ap.add_argument("--route-ssot", default=None, help="Headroom route SSOT absolute path")
    ap.add_argument("--self-check", action="store_true")
    ap.add_argument("--live-arm", action="store_true",
                    help="真呼一次 claude 臂探針（**會花錢**，單次約 US$0.43，扣訂閱附的 Platform API 促銷額度）："
                         "驗 spawn／憑證來源／plugin 載入——離線 self-check stub 掉、驗不到的那三項。需 --cwd。")
    ap.add_argument("--merge-log", action="store_true",
                    help="把 per-arm log 合併進 master log.jsonl（程式碼原生實作，只需 --cwd）。"
                         "cut-prompt-duplication-and-grill-explore 加")
    a = ap.parse_args()
    if a.self_check:
        return _self_check()
    if a.live_arm:
        return _live_arm_probe(Path(a.cwd).resolve())
    if a.merge_log:
        return _merge_log(Path(a.cwd).resolve())
    if not a.arm or not a.prompt_file:
        ap.error("--arm 與 --prompt-file 必填")
    global COMMAND, EARLY_FAIL_S, MIN_VERDICT_CHARS, ROUTE_SSOT
    COMMAND = a.command
    if COMMAND == "muse":  # 發想不套 review 專用的三道檢查；呼叫端顯式傳的值仍優先
        a.prompt_limit = 0 if a.prompt_limit is None else a.prompt_limit
        a.min_chars = 0 if a.min_chars is None else a.min_chars
        a.early_fail_s = 0 if a.early_fail_s is None else a.early_fail_s
    if a.route_ssot is not None:
        ROUTE_SSOT = a.route_ssot
    if a.early_fail_s is not None:
        EARLY_FAIL_S = a.early_fail_s
    if a.min_chars is not None:
        MIN_VERDICT_CHARS = a.min_chars
    prompt = Path(a.prompt_file).read_text(encoding="utf-8")
    # 用原始位元組檢查：read_text 會把裸 `\r`（`\run` 被吃掉）轉成換行，就看不到了
    ctrl_roots, missing_roots = _scan_roots_problems(Path(a.prompt_file).read_bytes().decode("utf-8", "replace"))
    if ctrl_roots:
        print(f"[SCAN-ROOTS-BROKEN: {a.arm}] 不派臂：SCAN_ROOTS 含控制字元 {ctrl_roots}；"
              f"反斜線在字串裡被吃掉了，改用正斜線絕對路徑後重派（不算輪、不是臂故障、不補位）", file=sys.stderr)
        return EXIT_PAUSE
    if missing_roots:
        print(f"[SCAN-ROOTS-WARN: {a.arm}] SCAN_ROOTS 這些路徑找不到 {missing_roots}；照樣派發，"
              f"主代理確認是解析誤差還是真的寫錯", file=sys.stderr)
    if a.command.replace("-", "_") in ("review", "drift_hunt") and not _scan_roots_declared(prompt):
        # 比底線前先歸一：check_goal_ledger.py 的 KINDS 同時認 drift_hunt 與 drift-hunt，只比底線會讓連字號永遠不警告
        # 擋下來而不是只警告：review/drift-hunt 的 SKILL.md 白紙黑字寫「沒有 SCAN_ROOTS 不得派發」，
        # 只警告等於閘門是裝飾（2026-10-25 codex 臂 C-1）。muse 不在此列（它本來不需要邊界）；
        # autopilot 的自組提問走 --command review，所以要照 skills/autopilot/SKILL.md 一起列 SCAN_ROOTS。
        print(f"[SCAN-ROOTS-MISSING: {a.arm}] 不派臂：prompt 裡沒有 SCAN_ROOTS 行、或有那行卻抓不到任何絕對路徑。"
              f"範本產出的審查 prompt 出現這行代表範本被截斷，先補齊絕對路徑根目錄再派（不算輪、不是臂故障、不補位）",
              file=sys.stderr)
        return EXIT_PAUSE
    # switch-review-to-file-path-mode：mechanical gate（CLI > env > default）
    limit = a.prompt_limit if a.prompt_limit is not None else SLE_PROMPT_LIMIT_DEFAULT
    if limit > 0 and len(prompt) > limit:
        print(
            f"[ARM-UNAVAILABLE: {a.arm}] prompt-file 字元數 {len(prompt)} > {limit} "
            f"上限；file-path mode 該列路徑 + 摘要、不貼全文。修法：縮摘要 / 列檔案路徑讓 reviewer 自讀 / "
            f"--prompt-limit N 覆寫（debug only）",
            file=sys.stderr,
        )
        return EXIT_UNAVAILABLE
    # 舊的總時長旋鈕仍接受（既有呼叫端照傳不會炸），但要明講它們不生效——F116 的教訓是
    # 「呼叫端以為自己控制著時間、其實沒有」。
    retired = [f"--timeout {a.timeout}"] if a.timeout else []
    retired += [
        f"{k}={os.environ[k].strip()}" for k in ("SLE_CODEX_TIMEOUT_S", "SLE_CODEX_MIN_RUNG_S")
        if os.environ.get(k, "").strip() not in ("", "0")
    ]
    if retired:
        print(
            f"[TIMEOUT-DEPRECATED] {'、'.join(retired)} 已不生效：臂有輸出就不截斷，"
            f"唯一的時間型截斷是閒置 {IDLE_TIMEOUT_S}s（SLE_IDLE_TIMEOUT_S）",
            file=sys.stderr,
        )
    return run_arm(a.arm, prompt, Path(a.cwd).resolve(), enforce_recovery=bool(ROUTE_SSOT))


if __name__ == "__main__":
    sys.exit(main())
