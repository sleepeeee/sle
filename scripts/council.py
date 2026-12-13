#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""council.py — sle 雙臂對抗審查（harden v2）。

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
  - gemini：唯讀 caller **不複製檔案**，直接在呼叫端的真實 workspace 執行，`--add-dir` 逐個給 `SCAN_ROOTS` 宣告的根目錄（先過 `_check_scan_root` 守門），搭配 `--mode plan --sandbox` 與 per-run 隔離 profile（2026-10-26 user 決定：席位直接讀，不要複製一份）。其他 caller 沿用 `--dangerously-skip-permissions` 與原 workspace。
  `agy --output-format stream-json -p <prompt>` via stdlib `subprocess.Popen`。JSONL events 即時 tee 到 live log、`result.response` 作 verdict。
  不傳 `--print-timeout`（agy 預設 0＝等到做完），否則 agy 自己會在固定秒數砍掉還在產出的臂。
- claude：`claude -p --output-format stream-json --verbose --no-session-persistence
  --model sonnet --effort high` 吃 stdin，事件即時 tee 到 live log，
  最後一行 result envelope 作 verdict；owned process lease 保證中止時連子孫一起收回。
  模型與 effort 釘死（預設 `CLAUDE_ARM_MODEL`／`CLAUDE_ARM_EFFORT`，`--tier easy|hard|saver` 或 `--model`／`--effort` 換成 `TIERS` 表或明指的值），不吃駕駛 ~/.claude/settings.json。

## 時間型截斷（2026-09-29 起只剩一種）
三臂都**沒有總時長上限**：只要 live log／stdout 事件在長，就一直跑到做完。唯一的時間型截斷是
閒置看門狗——距最後一次新輸出超過 `SLE_IDLE_TIMEOUT_S` 才判定卡死（exit 7，`[ARM-IDLE: <arm>]`）；
外加 codex／gemini 的啟動早夭（`--early-fail-s`，60 秒內 0 事件）。`--timeout` 與
`SLE_CODEX_TIMEOUT_S`、`SLE_CODEX_MIN_RUNG_S` 已退役：仍接受但不生效，傳非零的 `--timeout`、或把環境變數設成
非空且非 `0` 才印一行提示（傳 `0`、設 `0` 或空值都不印——self-check 79b 鎖住這個邊界）。
  **prompt 超 16000 字元預檢**：
  Windows CreateProcess UTF-16 wchar_t 32767 上限 + subprocess escape 1.5-2x 膨脹、
  留 buffer 後 16k 字元為穩定門檻；超過直接 raise _ArmUnavailable、不嘗試 spawn。

## Exit codes
- 0  = ok（非空終答，Guarded 預設至少 50 字。Trust 與 muse 預設不設字數線）
- 3  = CLI/runtime 不可用（Headroom 首次唯讀查詢逾時且未送至模型、codex/agy missing、prompt 過長、spawn fail、
       transport fail = rc != 0 且 stdout 空、輸出整體命中已知錯誤哨兵、codex 收到
       turn.failed 事件——provider 熔斷等後端路由失敗，rc 仍可能乾淨 0）
- 4  = 已停用（原為總時長逾時；2026-09-29 移除總時長上限後不再產生，碼位保留不重用）
- 5  = weak verdict（空答、未達門檻或保留受限的終答，Trust 先讀原文）
- 6  = rate-limit（retry 一次仍 match `rate.?limit|429|quota.?exceed`）
- 7  = silent-arm（60s 0 event/chunk 提早 fail，或啟動後閒置超過 `SLE_IDLE_TIMEOUT_S` 停止產出；
       兩者同碼——對呼叫端而言「臂沒東西出來」是同一件事。muse 傳 `--early-fail-s 0` 只關早夭，
       閒置 watchdog 另由 `SLE_IDLE_TIMEOUT_S` 控制、設 0 關閉。三臂都適用；claude 臂閒置中止後
       owned tree 已收回時 `recovery.cleanup=reaped`）
- 8  = PAUSE。包含 owned tree 無法證明已收回的 `orphan_reap_failed`；其餘兩種來源、`phase` 欄位區分：
        `phase == "PAUSE"` 是送件前授權失效、Headroom 其餘預檢／修復失敗
       或 dispatcher 自身非預期例外判定的「換模型也沒用」；`phase != "PAUSE"`（多半停在
       `IN_FLIGHT`）是已派工但沒命中任何已知失敗標記的未分類異常，codex 臂會依階梯換下
       一級（design add-codex-model-ladder D3）。健康探針豁免與換級判定共用同一個
       `phase` 判準，見 `_should_advance_rung`。

## Codex 臂模型降級階梯
自動階梯依 `--tier` 分級；各級模型與 effort 的唯一權威是 `sle_policy_defaults.json（council.models）`（用 `--quota` 看生效值）。
第一級命中可換級失敗類別（exit
3／6／7；exit 5 僅 verdict 為空；exit 8 僅 `phase != "PAUSE"`）就一定嘗試第二級——沒有時間預算，
不會因「第一級跑太久」而跳過第二級。`CLI_MODEL_CODEX` 是使用者明確的單模型 pin，會停用自動階梯且不被改寫。

## env vars
見 skills/about/references/council.md「環境變數與 CLI 覆寫」（唯一正本；此處不抄）。

## --command（caller identity；muse 由 add-muse-command 加）
`review` / `drift_hunt`（接受 `drift-hunt` 別名；預設 `review`，向後相容）/ `muse`。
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
    python council.py --arm codex  --prompt-file PROMPT.md --cwd DIR --policy-host HOST
    python council.py --arm gemini --prompt-file PROMPT.md --cwd DIR --policy-host HOST
    python council.py --arm codex  --prompt-file MUSE.md --command muse --policy-host HOST
    python council.py --merge-log [--cwd DIR]
    python council.py --quota                      # 唯讀列各臂剩餘額度與 suggest（不花額度）
    python council.py --arm codex --prompt-file PROMPT.md --tier {easy,normal,hard,saver}
    python council.py --arm gemini --prompt-file PROMPT.md --model <agy 代號>   # 明指，優先於環境變數與 tier
    python council.py --self-check

主代理在 skills/{review,drift-hunt,muse}/SKILL.md 內派發；雙臂並行用 background Bash + TaskOutput
block=true 收尾（ADR-01）；mid-run 用 TaskOutput block=false 看 .rsx/run/council/live.<arm>.log。
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

# 政策層要在 council_arms 載入前就知道 --cwd／--policy-run-id（鎖定值）；--self-check 一律用隔離的預設政策，不吃使用者覆寫
def _prescan(flag):
    found = None  # argparse 取最後一個出現的值，這裡一致
    for i, a_ in enumerate(sys.argv[1:], 1):
        if a_ == flag and i + 1 < len(sys.argv):
            found = sys.argv[i + 1]
        elif a_.startswith(flag + "="):
            found = a_.split("=", 1)[1]
    return found
if "--self-check" in sys.argv[1:]:
    os.environ["SLE_POLICY_GLOBAL"] = __import__("council_shared").selfcheck_global_policy(); os.environ.pop("SLE_POLICY_SET", None)
    os.environ.pop("SLE_POLICY_CWD", None); os.environ.pop("SLE_POLICY_RUN_ID", None)
    # 離線自檢不吃使用者環境的真實健康探針（本機設了就會每個失敗情境都真跑一次外部腳本 3–8 秒）；要驗探針的情境自己顯式設 HEALTH_PROBE_CMD
    os.environ.pop("SLE_HEALTH_PROBE_CMD", None)
    import tempfile as _tf_sc  # 自檢專用：假臂行程剛結束時暫存目錄偶被佔住（Windows WinError 32）；只吞清理錯誤，斷言照常拋

    class _TdTolerant(_tf_sc.TemporaryDirectory):
        def __init__(self, *a, **k):
            k.setdefault("ignore_cleanup_errors", True)
            super().__init__(*a, **k)
    _tf_sc.TemporaryDirectory = _TdTolerant
else:
    for _f, _e in (("--cwd", "SLE_POLICY_CWD"), ("--policy-run-id", "SLE_POLICY_RUN_ID")):
        _v = _prescan(_f)
        if _v is not None and not _v.strip():
            print(f"[POLICY-DENIED] {_f} 不可為空（要用鎖定值就給 run-id，不要用就整個不帶）", file=sys.stderr); sys.exit(2)
        if _v is not None:
            os.environ[_e] = _v
        else:
            os.environ.pop(_e, None)  # 沒帶旗標就不吃環境殘留（舊鎖、他專案）
    if "SLE_POLICY_CWD" not in os.environ:
        os.environ["SLE_POLICY_CWD"] = "."  # --cwd 預設值（與 main() 的預設一致，模型層與階段檢查讀同一個專案層）


import council_arms
import council_shared
from council_shared import (
    _SecureDirectory,
    _secure_directory,
    _check_scan_root,
    _claude_arm_api_key,
    _usable_base_dir,
    _safe_home,
    _ArmUnavailable,
    _validate_posix_capture_directory,
    _private_temp_root,
    _windows_security_descriptor,
    _windows_private_temp_security,
    _validate_windows_private_temp_acl,
    _private_temp_subdirectory,
)
from council_arms import (
    _codex_env,
    _claude_arm_path,
    _sanitized_path_dirs,
    _strip_terminal,
    _parse_claude_json,
    _ClaudeProcessLease,
    _gemini_argv,
    _gemini_readonly_settings,
    _is_rate_limited,
    _claude_init_event,
    _run_claude,
    run_arm,
    _route_command,
    _live_arm_probe,
    CLAUDE_ARM_EFFORT,
    CLAUDE_ARM_HOST_ENV,
    CLAUDE_ARM_MODEL,
    COUNCIL_NESTED_ENV,
    EXIT_OK,
    EXIT_PAUSE,
    EXIT_RATE_LIMIT,
    EXIT_SILENT,
    EXIT_UNAVAILABLE,
    EXIT_WEAK,
    GEMINI_PROMPT_LIMIT,
    _ArmLifecycleFailure,
    _ArmResult,
    _GEMINI_DENY_SUBDIRS,
    _arm_uses_headroom,
    _is_readonly_command,
    _preflight_pause_message,
    _setup_live_log,
    _should_advance_rung,
    _validated_scan_roots,
    _wait_idle,
    _write_trace,
    ARM_ERROR_SENTINELS,
    COUNCIL_TRACE,
    _preflight_watchdog,
    _safe_env_int,
    _split_probe_cmd,
    _truncate_cap,
    TRACE_CAP_BYTES,
    DEFAULT_MODEL_LADDER,
    _CAPTURE_DIR_NAME,
)
# ---- Constants ----






SCAN_ROOT_LEFT_BOUNDARY = r"(?<![\w./\\:-])"
SCAN_ROOT_BOUNDARY = r"(?=$|[\\/]|[^\w./\\-]|[.](?=$|[\s,;，、。:：)）\]】}'\"’”`?!*|]))"
MAX_SNAPSHOT_ENTRIES = 50000
MAX_SNAPSHOT_BYTES = 1024 * 1024 * 1024
SENSITIVE_SCAN_FILES = frozenset({
    ".npmrc", ".netrc", ".pypirc", ".pgpass", ".git-credentials", "credentials", "credentials.json", "secrets.json",
    "cookies", "login data", "web data", "local state",
})








def _resolve_scan_root(raw: str) -> Path:
    """`--scan-root` 的解析入口：只過 `_check_scan_root` 的結構守門（含存在且為目錄）。"""
    if not Path(raw).is_absolute():  # 相對路徑會依 council 行程 cwd 而非 --cwd 解析，等於錯誤範圍
        raise _ArmUnavailable(f"--scan-root 必須是絕對路徑：{raw}")
    return _check_scan_root(Path(raw))  # 結構守門（先驗 reparse／相對路徑，再由它 resolve）已擋「不存在／不是目錄」


def _checked_cwd_arg(raw: str) -> Path:
    """`--cwd` 唯一的解析入口：派臂、合併 log、live-arm 探針三條路都過同一道守門。

    以前只有 gemini 臂在 `_run_gemini` 內驗 cwd，codex／claude 兩臂與兩個工具旗標
    都直接把呼叫端給的路徑拿去用（2026-10-26 gemini NEW-2.1／2.2／2.3）。守門寫在
    呼叫端等於每條新分支都要記得再寫一次，集中在這裡才補不完。
    """
    return _check_scan_root(Path(raw).resolve())




# ---- env config ----








COUNCIL_COMMANDS = frozenset({"review", "drift_hunt", "muse"})




def _normalize_command(command: str) -> str:
    normalized = command.strip().casefold().replace("-", "_")
    if normalized not in COUNCIL_COMMANDS:
        raise argparse.ArgumentTypeError(f"unsupported council command: {command}")
    return normalized


# Guarded 預設上限。Trust 只套用明訂值與傳輸端限制。
SLE_PROMPT_LIMIT_DEFAULT = _safe_env_int("SLE_PROMPT_LIMIT", 8000)















# 子 claude 因此去等宿主憑證、既不讀 ~/.claude/.credentials.json 也不認 API key，一律報 Not logged in
# （實測 2026-10-25：user 幾十秒前才登入成功）。留著它們，補位前那一次真 CLI 重試必然再敗同一次。














# ---- ANSI / terminal sequence strip ----








# ---- Exceptions ----








# ---- 已知錯誤哨兵（surface-arm-failure-diagnosis D1）----
















































# ---- codex 臂（--json mode）----


# ---- gemini 臂（agy stream-json + stdlib subprocess）----







# 自檢用的第二份清單（2026-11-02 起只剩 council／tmp 兩個「考題與 verdict」目錄，不再擋憑證目錄）。
# 它同是被測的源碼常數，真正的獨立地板是 self-check 第 6 節寫死的 `_CREDENTIAL_DENY_NAMES`。
_MANDATORY_DENY_SUBDIRS = (
    ".rsx/run/council",
    ".rsx/run/tmp",
)












# ---- rate-limit 偵測 ----


# ---- log + trace ----


# cut-prompt-duplication-and-grill-explore：固定枚舉、不用 glob（避免誤吃 master log 自己
# 或 self-check 遺留的雜項 jsonl 檔）。
_MERGE_ARMS = council_shared.ALL_SEATS


def _merge_log(cwd: Path) -> int:
    """把 per-arm log 合併進 master `.rsx/run/council/log.jsonl`，程式碼原生實作、不靠 AI 手動組 JSON。

    以 `event_id` 去重；舊列沒有 event_id 時才以 `ts` 相容去重。保留所有 command，
    包括 muse；per-arm 檔或 master 檔不存在時視為 0 行 / 空去重集合，不 raise。
    """
    d = cwd / ".rsx" / "run" / "council"
    master = d / "log.jsonl"
    seen_ids: set[str] = set()
    seen_legacy_ts: set[str] = set()
    if master.exists():
        for line in master.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if row.get("event_id"):
                    seen_ids.add(row["event_id"])
                else:
                    seen_legacy_ts.add(row.get("ts", ""))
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
            event_id = rec.get("event_id")
            ts = rec.get("ts", "")
            if event_id:
                if event_id in seen_ids:
                    continue
                seen_ids.add(event_id)
            else:
                if ts in seen_legacy_ts:
                    continue
                seen_legacy_ts.add(ts)
            new_lines.append(json.dumps(rec, ensure_ascii=False))
    if new_lines:
        d.mkdir(parents=True, exist_ok=True)
        with master.open("a", encoding="utf-8") as f:
            for line in new_lines:
                f.write(line + "\n")
    print(f"[MERGE-LOG] merged {len(new_lines)} new line(s) into {master}")
    return 0




# 審查席要的是想得深，不是省 token；要降先降這格。












# ---- 主 dispatch ----










# ---- self-check ----
def _self_check() -> int:
    """Inline tests，不調 real codex/agy。"""
    import tempfile
    import sle_policy
    council_arms.GEMINI_AUTO_SWITCH = False  # 既有 fake 測試假設 gemini 單級；第 102 段才顯式開啟
    council_arms.AUTO_UPGRADE = False  # 既有測試釘政策表原值；自動升版在下方單獨測（_auto_newest 純函式）
    _an = council_arms._auto_newest
    _av_c = ["gpt-6.2-sol", "gpt-6.1-terra", "gpt-6.1-sol", "gpt-6-luna"]
    assert _an("gpt-6.1-sol", _av_c) == "gpt-6.2-sol", "自動升版：同系列有新版要換"
    assert _an("gpt-6.1-terra", _av_c) == "gpt-6.1-terra" and _an("gpt-6-luna", _av_c) == "gpt-6-luna", "沒新版不動、不跨系列"
    assert _an("gpt-6.1-sol", []) == "gpt-6.1-sol", "清單查不到時原樣（fail-safe）"
    _av_g = ["gemini-5-hydrogen-high", "gemini-5-hydrogen-xhigh", "gemini-4-hydrogen-high", "gemini-5-neon-high"]
    assert _an("gemini-4-hydrogen-high", _av_g) == "gemini-5-hydrogen-high", "gemini 升版要保留思考後綴與系列"
    assert _an("gemini-4-hydrogen-xhigh", _av_g) == "gemini-5-hydrogen-xhigh", "xhigh 後綴不能被換成 high"
    assert _an("gemini-4-neon-high", ["gemini-4-neon-high"]) == "gemini-4-neon-high"
    # 快取結構異常（頂層陣列、slug 非字串）不得讓 _available_models 丟例外
    _oh, _oa = council_arms._safe_home, council_arms._resolve_trusted_binary
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as _h:
            (Path(_h) / ".codex").mkdir()
            council_arms._safe_home = lambda: _h
            council_arms._resolve_trusted_binary = lambda n: None  # 不真呼 agy
            _fresh = datetime.now(timezone.utc).isoformat()  # 結構測例要帶「新鮮」時間戳，否則會在新鮮度檢查就提前結束、沒測到結構
            for _bad in ("[]", json.dumps({"fetched_at": _fresh, "models": [{"slug": 5, "visibility": "list"}]}), json.dumps({"fetched_at": _fresh, "models": 7})):
                (Path(_h) / ".codex" / "models_cache.json").write_text(_bad, encoding="utf-8")
                assert council_arms._available_models()["codex"] == [], f"異常快取要當查不到：{_bad}"
            # 新鮮度：14 天內的快取採信、更舊的當查不到
            for _ts, _want in ((_fresh, ["gpt-6.2-sol"]), ("2020-01-01T00:00:00Z", []), ("2099-01-01T00:00:00Z", [])):  # 新鮮／過期／未來時鐘
                (Path(_h) / ".codex" / "models_cache.json").write_text(
                    json.dumps({"fetched_at": _ts, "models": [{"slug": "gpt-6.2-sol", "visibility": "list"}]}), encoding="utf-8")
                assert council_arms._available_models(("codex",))["codex"] == _want, f"快取新鮮度：{_ts}"
    finally:
        council_arms._safe_home, council_arms._resolve_trusted_binary = _oh, _oa
    # 接線：真的走 resolve_model（突變：拿掉 _upgraded 呼叫這裡會紅）；--model pin 不升版
    _o_up, _o_av, _o_memo, _o_tier, _o_pin = council_arms.AUTO_UPGRADE, council_arms._available_models, council_arms._AV_MEMO, council_arms.TIER, council_arms.CLI_MODEL_CODEX
    try:
        council_arms.AUTO_UPGRADE, council_arms._AV_MEMO, council_arms.TIER, council_arms.CLI_MODEL_CODEX = True, {}, "hard", ""
        council_arms._available_models = lambda arms=("codex", "gemini"): {"codex": ["gpt-6.2-sol", "gpt-6.1-terra"], "gemini": []}
        _rg = council_arms.resolve_model("codex").rungs
        assert [m for m, _ in _rg] == ["gpt-6.2-sol", "gpt-6.1-terra"], f"接線：hard 階梯第一級要升到 6.2-sol，got {_rg}"
        council_arms.CLI_MODEL_CODEX = "gpt-6.1-sol"
        assert council_arms.resolve_model("codex").rungs[0][0] == "gpt-6.1-sol", "--model 明指不得升版"
    finally:
        council_arms.AUTO_UPGRADE, council_arms._available_models, council_arms._AV_MEMO, council_arms.TIER, council_arms.CLI_MODEL_CODEX = _o_up, _o_av, _o_memo, _o_tier, _o_pin
    # 離線確定性：main() 內的 check_cli_dispatch 會探測真實額度／橋接，self-check 一律改用「全部可用」的假觀測（模擬，非真實資源證據）
    sle_policy.live_resource_observation = lambda *a, **k: {
        "cli": {p: {"status": "available", "remaining": 1.0} for p in sle_policy.CLI_PROVIDERS},
        "web": {p: {"bridge_status": "ready"} for p in sle_policy.WEB_PROVIDERS},
    }


    # task 5.13 monkeypatch `_run_gemini` 較晚才需要，但 `_run_gemini` 在 case 6 已被
    # 呼叫（唯讀）——`global` 宣告 MUST 在函式內任何使用之前，故提前在此宣告一次。

    # 1. log per-arm 分流
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        cwd = Path(td)
        council_arms._log(cwd, {"ts": "t", "arm": "test", "status": "ok"})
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
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        assert run_arm("nonexistent-arm", "x", Path(td)) == EXIT_UNAVAILABLE, "unknown arm"

    # 6. gemini model pin 與 prompt 長度預檢
    _orig_gemini_model = council_arms.CLI_MODEL_GEMINI
    _orig_gemini_command = council_arms.COMMAND
    _orig_gemini_extra_dirs = council_arms.SLE_GEMINI_EXTRA_DIRS
    council_arms.CLI_MODEL_GEMINI = "gemini-test-model"
    council_arms.SLE_GEMINI_EXTRA_DIRS = ["C:/must-not-reach-readonly-gemini"]
    try:
        council_arms.COMMAND = "review"
        _declared_96 = [Path("C:/declared/root"), Path("D:/declared/second")]
        _argv = _gemini_argv("agy", "prompt", Path("workspace"), _declared_96)
        assert _argv[_argv.index("--mode") + 1] == "plan", \
            "Gemini review arms MUST start in read-only plan mode"
        assert "--sandbox" in _argv, "Gemini read-only arms MUST enable terminal sandboxing"
        _readonly_add_dirs = [_argv[i + 1] for i, arg in enumerate(_argv[:-1]) if arg == "--add-dir"]
        assert _readonly_add_dirs == [str(Path("workspace")), *(str(p) for p in _declared_96)], \
            "Gemini read-only arms MUST read the declared SCAN_ROOTS in place（不複製快照），" \
            "且不拿 cwd 之外的東西進 workspace"
        assert "C:/must-not-reach-readonly-gemini" not in _argv, \
            "唯讀席位不得拿到 SLE_GEMINI_EXTRA_DIRS——要跨根就寫進 SCAN_ROOTS 走同一道守門"
        assert "--dangerously-skip-permissions" not in _argv, \
            "Gemini review arms MUST NOT auto-approve tool permissions"
        assert _argv.count("--model") == 1 and _argv[_argv.index("--model") + 1] == council_arms.CLI_MODEL_GEMINI, \
            "CLI_MODEL_GEMINI 非空時必須顯式傳給 agy"
        assert _argv[_argv.index("--output-format") + 1] == "stream-json", \
            "Gemini 臂必須走 agy 原生 stream-json，不能再依賴 pywinpty"
        assert "--print-timeout" not in _argv, \
            "Gemini 臂不得傳 --print-timeout（那是 agy 自己的總時長上限，會砍掉還在產出的臂）"
        for _readonly_command in ("drift_hunt", "drift-hunt", "muse"):
            council_arms.COMMAND = _readonly_command
            _readonly_argv = _gemini_argv("agy", "prompt", Path("workspace"))
            assert _readonly_argv[_readonly_argv.index("--mode") + 1] == "plan", \
                f"{_readonly_command} Gemini arm MUST start in read-only plan mode"
            assert "--sandbox" in _readonly_argv, \
                f"{_readonly_command} Gemini arm MUST enable terminal sandboxing"
            assert "--dangerously-skip-permissions" not in _readonly_argv, \
                f"{_readonly_command} Gemini arm MUST NOT auto-approve tool permissions"
        council_arms.COMMAND = "ship"
        _writable_gemini_argv = _gemini_argv("agy", "prompt", Path("workspace"))
        assert "--dangerously-skip-permissions" in _writable_gemini_argv and "--mode" not in _writable_gemini_argv, \
            "writable Gemini callers MUST preserve prior permission behavior"
        assert "C:/must-not-reach-readonly-gemini" in _writable_gemini_argv, \
            "writable Gemini callers MUST preserve configured extra workspace dirs"
        # `permissions.allow` 決定席位被**授權**讀哪些根（`--add-dir` 既不給也不擋）；
        # `permissions.deny` 才是能實際拒絕某條讀取的那層。allow 漏掉 cwd
        # 就是 2026-10-26「gemini 席位幾乎每次都掛」的根因，所以這裡把三件事釘死：
        # cwd 在 allow、敏感子路徑在 deny、muse（不宣告 SCAN_ROOTS）也不會拿到空 allow。
        _settings = _gemini_readonly_settings(Path("C:/work/repo"), _declared_96)
        _perms = _settings["permissions"]  # type: ignore[index]
        assert _perms["allow"] == ["read_file(*)"],             "席位 allow 必須是 read_file(*)——清單外的讀取 agy 無人可答覆，會整輪作廢（2026-11-02 根因）"  # type: ignore[index]
        # 預期值用 `_MANDATORY_DENY_SUBDIRS`，不能用被測的 `_GEMINI_DENY_SUBDIRS`。注意它**不是**獨立地板：
        # 它同是被測的源碼清單，兩份一起改樣時這條照樣綠，真正的獨立地板是下方的 `_CREDENTIAL_DENY_NAMES`。
        for _ws in ("C:/work/repo", "C:/declared/root", "D:/declared/second"):
            for _sub in _MANDATORY_DENY_SUBDIRS:
                assert f"read_file({_ws}/{_sub})" in _perms["deny"], \
                    f"每個工作區的敏感子目錄都要有 deny 條目（{_ws}/{_sub}）"  # type: ignore[index]
                assert f"read_file({_ws}/{_sub}/*)" in _perms["deny"], \
                    f"deny 也要蓋到該子目錄的一層內容（{_ws}/{_sub}/*）"  # type: ignore[index]
                assert f"read_file({_ws}/{_sub}/**)" in _perms["deny"], \
                    f"deny 也要蓋到更深一層（{_ws}/{_sub}/**），否則 x/{_sub}/y 繞得過去"  # type: ignore[index]
            # 反向計數：上面只比「地板有的實際一定要有」，測不到「實際多出一項」。有人往
            # `_GEMINI_DENY_SUBDIRS` 加項卻忘了同步地板清單時，子集斷言永遠綠（2026-10-26 codex
            # 三審 M-1、gemini 三審 D-2 各抓到一次）。多擋不是保守：命中 deny 即 turn_failed →
            # 整席 exit 3。兩份同步改（真的要多擋一個目錄）時這裡照樣綠。
            _ws_secret_deny = [
                _d for _d in _perms["deny"] if _d.startswith(f"read_file({_ws}/")  # type: ignore[index]
            ]
            assert len(_ws_secret_deny) == 3 * len(_MANDATORY_DENY_SUBDIRS), (
                f"工作區 {_ws} 生成的敏感子目錄 deny 有 {len(_ws_secret_deny)} 條，不等於地板清單 "
                f"{len(_MANDATORY_DENY_SUBDIRS)} 項 ×3；兩份清單被單邊改動了")
        # 2026-10-26 四席 codex 審查 Critical C-2 說「只比長度」抓不到把 `.ssh` 換成重複的 `.aws`。
        # 當時補的三條（內部不重複、兩份同組）仍然是**從那兩份被測清單推導**出來的，同一天變異測試
        # 實證照樣漏：兩份都把 `.ssh` 改名成 `.cargo` 時，長度仍 9、各自不重複、彼此仍同組 →
        # self-check 全綠，而 `.ssh` 的 deny 憑空消失。地板必須獨立於被測物：這九個名字在這裡寫死一次，
        # 要改擋哪些目錄就得連這條一起改才會綠。`frozenset` 會把重複值折疊，光比集合抓不到
        # 「兩份清單各塞一個重複的 `.aws`」（2026-10-26 gemini M-1a、codex Minor 1），所以再比一次
        # **長度**：這樣縮小、加項、重複、換名四種破壞都由這條抓，而且不像逐位元組比 tuple
        # 那樣把「無害地改順序」也判紅。
        # 這條的天花板（誠實寫，2026-10-26 codex Major 3）：地板與檢查同在本檔，同一個人把
        # `_CREDENTIAL_DENY_NAMES` 一起改掉、或把整個比較迴圈刪掉，self-check 照樣全綠。
        # 它擋的是無意與單邊改動，擋不了同檔協同修改——那是 code review 的活，不再疊新機制。
        _CREDENTIAL_DENY_NAMES = (".rsx/run/council", ".rsx/run/tmp")
        for _deny_label, _deny_got in (("實際", _GEMINI_DENY_SUBDIRS), ("地板", _MANDATORY_DENY_SUBDIRS)):
            assert len(_deny_got) == len(_CREDENTIAL_DENY_NAMES), (
                f"{_deny_label} deny 清單有 {len(_deny_got)} 項，地板寫死 {len(_CREDENTIAL_DENY_NAMES)} 項；"
                f"集合比對會折疊重複值，長度不同代表有人塞了重複項或多／少了目錄")
            assert frozenset(_deny_got) == frozenset(_CREDENTIAL_DENY_NAMES), (
                f"{_deny_label} deny 清單與 self-check 寫死的憑證目錄清單不是同一組，差異在："
                f"{set(_deny_got) ^ set(_CREDENTIAL_DENY_NAMES)}")
        assert "write_file(*)" in _perms["deny"] and "command(*)" in _perms["deny"], \
            "放行 cwd 之後，寫檔與命令的 deny 必須原樣存在"  # type: ignore[index]
        _muse_perms = _gemini_readonly_settings(Path("C:/work/repo"), [])["permissions"]  # type: ignore[index]
        assert _muse_perms["allow"] == ["read_file(*)"],             "muse 不宣告 SCAN_ROOTS，allow 仍必須是 read_file(*)"  # type: ignore[index]
    finally:
        council_arms.CLI_MODEL_GEMINI = _orig_gemini_model
        council_arms.SLE_GEMINI_EXTRA_DIRS = _orig_gemini_extra_dirs
        council_arms.COMMAND = _orig_gemini_command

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

    _orig_gemini_stream_command = council_arms.COMMAND
    council_arms.COMMAND = "ship"  # stream/parser tests use the original writable-path fake process
    _orig_gemini_popen = subprocess.Popen
    _orig_gemini_which = shutil.which
    def _fake_gemini_which(name, path=None):
        assert name == "agy", f"Gemini resolver 應查詢 agy，實際收到 {name!r}"
        return "agy"

    subprocess.Popen = _FakeGeminiProcess
    shutil.which = _fake_gemini_which
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            r = _ArmResult()
            council_arms._run_gemini("prompt", Path(td), r)
            assert r.exit == 0 and r.verdict_text == "GEMINI_STDLIB_OK", \
                f"Gemini stdlib stream-json 應成功解析 verdict，實際 exit={r.exit} verdict={r.verdict_text!r}"
            assert r.token_usage == {"total_tokens": 2}, "Gemini result usage 應保留"
    finally:
        subprocess.Popen = _orig_gemini_popen
        shutil.which = _orig_gemini_which

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        long_prompt = "x" * (GEMINI_PROMPT_LIMIT + 100)
        # 直接呼 _run_gemini 拿 _ArmUnavailable
        try:
            r = _ArmResult()
            council_arms._run_gemini(long_prompt, Path(td), r)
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

    _orig_gemini_error_command = council_arms.COMMAND
    council_arms.COMMAND = "ship"
    try:
        subprocess.Popen = _fake_gemini_events([
            {"event": "step_update", "step_update": {"text_delta": "partial text " * 20}},
            {"event": "result", "result": {"status": "SUCCESS", "response": ""}},
        ])
        shutil.which = _fake_gemini_which
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            rc = run_arm("gemini", "prompt", Path(td))
            assert rc == EXIT_WEAK, \
                f"Gemini 空的 final response 不得用長串流片段冒充成功，got {rc}"

        subprocess.Popen = _fake_gemini_events([
            {
                "event": "step_update",
                "step_update": {
                    "state": "ERROR",
                    "step_type": "tool",
                    "tool_name": "read_file",
                    "tool_info": {"error": {"type": "TOOL_ERROR", "message": "permission denied"}},
                },
            },
            {
                "event": "result",
                "result": {
                    "status": "SUCCESS",
                    "response": "A complete-looking answer that must not pass after a denied read." * 3,
                    "denied_actions": [{"action": "read_file", "display_name": "ReadFile"}],
                },
            },
        ])
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            rc = run_arm("gemini", "prompt", Path(td))
            assert rc == EXIT_UNAVAILABLE, \
                f"Gemini sandbox 拒絕讀取時，即使 final response 非空也必須 fail closed，got {rc}"
    finally:
        council_arms.COMMAND = _orig_gemini_error_command
        subprocess.Popen = _orig_gemini_popen
        shutil.which = _orig_gemini_which

    # 2.1: CANCELED + dict error 超過 500 字元 → 截斷至 500
    subprocess.Popen = _fake_gemini_events([
        {"event": "result", "result": {"status": "CANCELED", "error": {"message": "e" * 600}, "response": ""}},
    ])
    shutil.which = _fake_gemini_which
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            r = _ArmResult()
            council_arms._run_gemini("prompt", Path(td), r)
            assert r.turn_failed is True, "2.1：CANCELED + dict error 應標記 turn_failed"
            assert r.turn_failed_reason == ("e" * 600)[:500], \
                f"2.1：turn_failed_reason 應截斷至 500 字元，got len={len(r.turn_failed_reason)}"
    finally:
        subprocess.Popen = _orig_gemini_popen
        shutil.which = _orig_gemini_which

    # 2.1c: 讀只 profile 故意 deny 掉 write_file → agy 寫自己 brain 的 plan 檔必被拒、
    # 回一條 write_file 的工具錯誤。這是設計上必然發生的，不該把整套 turn 判死（否則
    # 完整答案被丟、muse 保全被短路、上層誤判席位掛掉去降級）。對照：被擋「讀」仍要
    # fail closed（見上方 read_file + denied_actions → EXIT_UNAVAILABLE 測試）。
    subprocess.Popen = _fake_gemini_events([
        {"event": "step_update", "step_update": {
            "state": "ERROR", "step_type": "tool", "tool_name": "write_file",
            "tool_info": {"error": {"type": "TOOL_ERROR", "message":
                'permission check failed for write_file "brain/browser_architecture_plan.md": '
                'Permission denied for write_file'}}}},
        {"event": "result", "result": {
            "status": "SUCCESS",
            "response": "A complete answer delivered even though the agent's own plan "
                        "write was denied by the read-only sandbox. " * 3}},
    ])
    shutil.which = _fake_gemini_which
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            r = _ArmResult()
            council_arms._run_gemini("prompt", Path(td), r)
            assert r.turn_failed is False, \
                "2.1c：被唯讀沙盒設計擋下的 write_file 不該標記 turn_failed"
            assert r.turn_failed_reason == "", \
                f"2.1c：write_file 拒絕不該留下 turn_failed_reason，got {r.turn_failed_reason!r}"
    finally:
        subprocess.Popen = _orig_gemini_popen
        shutil.which = _orig_gemini_which

    # 2.1d: 讀取被擋**只有** step_update 自報、result 沒有 denied_actions（2026-10-26 codex 席位
    # 點名的漏判形狀）：放過就會收進「席位沒看到該讀的檔、卻交出一份長報告」的假成功。
    subprocess.Popen = _fake_gemini_events([
        {"event": "step_update", "step_update": {
            "state": "ERROR", "step_type": "tool", "tool_name": "read_file",
            "tool_info": {"error": {"type": "TOOL_ERROR", "message":
                'permission check failed for read_file "C:/etc/secret": user denied permission'}}}},
        {"event": "result", "result": {
            "status": "SUCCESS",
            "response": "A confident long review written without ever reading the file. " * 3}},
    ])
    shutil.which = _fake_gemini_which
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            r = _ArmResult()
            council_arms._run_gemini("prompt", Path(td), r)
            assert r.turn_failed is True, \
                "2.1d：只有 step_update 自報讀取被拒也要標記 turn_failed"
            assert "denied read tool" in r.turn_failed_reason, \
                f"2.1d：原因要點名是被擋的讀取，got {r.turn_failed_reason!r}"
            assert len(r.tool_errors) == 1, \
                f"2.1d：工具錯誤要進 tool_errors 供帳本觀測，got {r.tool_errors!r}"
    finally:
        subprocess.Popen = _orig_gemini_popen
        shutil.which = _orig_gemini_which

    # 2.1e: denied_actions 只給 display_name（agy 有時不給 action 欄）→ 別名不能繞過拒讀判斷。
    # `_gemini_tool_key` 把 ReadFile 正規化成 readfile，靠比對時一併去掉底線才落到 read_file。
    subprocess.Popen = _fake_gemini_events([
        {"event": "result", "result": {
            "status": "SUCCESS",
            "denied_actions": [{"display_name": "ReadFile"}],
            "response": "A confident long review written without ever reading the file. " * 3}},
    ])
    shutil.which = _fake_gemini_which
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            r = _ArmResult()
            council_arms._run_gemini("prompt", Path(td), r)
            assert r.turn_failed is True, \
                "2.1e：只有 display_name=ReadFile 的拒讀記錄也要標記 turn_failed"
    finally:
        subprocess.Popen = _orig_gemini_popen
        shutil.which = _orig_gemini_which

    # 2.2: CANCELED + 純字串 error 501 字元 → 截斷至 500
    subprocess.Popen = _fake_gemini_events([
        {"event": "result", "result": {"status": "CANCELED", "error": "x" * 501, "response": ""}},
    ])
    shutil.which = _fake_gemini_which
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            r = _ArmResult()
            council_arms._run_gemini("prompt", Path(td), r)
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
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
                r = _ArmResult()
                council_arms._run_gemini("prompt", Path(td), r)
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
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            r = _ArmResult()
            council_arms._run_gemini("prompt", Path(td), r)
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
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
                r = _ArmResult()
                council_arms._run_gemini("prompt", Path(td), r)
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
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            r = _ArmResult()
            council_arms._run_gemini("prompt", Path(td), r)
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
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
                r = _ArmResult()
                council_arms._run_gemini("prompt", Path(td), r)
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
    _orig_health_probe_cmd_27 = council_arms.HEALTH_PROBE_CMD
    council_arms.HEALTH_PROBE_CMD = ""
    subprocess.Popen = _fake_gemini_events([
        {"event": "result", "result": {"status": "CANCELED", "error": "exit status 1536", "response": ""}},
    ])
    shutil.which = _fake_gemini_which
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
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
        council_arms.HEALTH_PROBE_CMD = _orig_health_probe_cmd_27
        council_arms.COMMAND = _orig_gemini_stream_command

    # 真 parser + run_arm：拒讀不得被後續 ERROR/CANCELED 掩蓋；exit 0 的明確 error 事件仍換池。
    _parser_env = (council_arms._quota_agy, council_arms.CLI_MODEL_GEMINI, council_arms.TIER,
                   council_arms.COMMAND, council_arms.GEMINI_AUTO_SWITCH, council_arms.HEALTH_PROBE_CMD,
                   council_arms._run_gemini, council_arms.COUNCIL_TRACE)
    try:
        council_arms._quota_agy = lambda: {"groups": []}
        council_arms.CLI_MODEL_GEMINI = ""
        council_arms.TIER = "normal"
        council_arms.COMMAND = "ship"
        council_arms.GEMINI_AUTO_SWITCH = True
        council_arms.HEALTH_PROBE_CMD = ""
        shutil.which = _fake_gemini_which
        assert council_arms._QUOTA_WALL_RE.search("quota exceeded"), "2.8：反例必須命中額度正則"
        for _deny_source in ("step", "result"):
            _events = []
            if _deny_source == "step":
                _events.append({"event": "step_update", "step_update": {"state": "ERROR", "tool_name": "read_file",
                    "tool_info": {"error": {"message": "permission denied: quota exceeded"}}}})
            _result = {"status": "ERROR" if _deny_source == "step" else "CANCELED", "error": "quota exceeded", "response": ""}
            if _deny_source == "result":
                _result["denied_actions"] = [{"action": "read_file"}]
            _events.append({"event": "result", "result": _result})
            _calls = []
            def _deny_popen(*args, **kwargs):
                _calls.append(1)
                return _fake_gemini_events(_events)(*args, **kwargs)
            subprocess.Popen = _deny_popen
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
                assert run_arm("gemini", "prompt", Path(td)) == EXIT_UNAVAILABLE and len(_calls) == 1, \
                    f"2.8：{_deny_source} 拒讀與 quota 錯誤並存不得換池"
                _lines = (Path(td) / ".rsx" / "run" / "council" / "log.gemini.jsonl").read_text(encoding="utf-8").splitlines()
                assert "Gemini denied " in json.loads(_lines[-1])["turn_failed_reason"], "2.8：拒讀原因不可被覆蓋"

        _calls = []
        def _error_then_success(*args, **kwargs):
            _calls.append(1)
            events = ([{"event": "error", "error": {"message": "quota exceeded"}}] if len(_calls) == 1 else
                      [{"event": "result", "result": {"status": "SUCCESS", "response": "成功結果" * 30}}])
            return _fake_gemini_events(events)(*args, **kwargs)
        subprocess.Popen = _error_then_success
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            assert run_arm("gemini", "prompt", Path(td)) == EXIT_OK and len(_calls) == 2, \
                "2.9：真正 parser 收到 exit 0 的 error 事件應換池"

        # 真 parser 產生的不可信正文不印到 stdout，仍保留在 trace。
        council_arms.COUNCIL_TRACE = True
        for _event_case in ("denied", "result_error", "event_error"):
            _response = "不可信結果" * 20
            _events = []
            if _event_case == "denied":
                _events.append({"event": "step_update", "step_update": {"state": "ERROR", "tool_name": "read_file",
                    "tool_info": {"error": {"message": "permission denied"}}}})
            if _event_case == "event_error":
                _events.append({"event": "error", "error": {"message": "provider failure"}})
            _events.append({"event": "result", "result": {"status": "ERROR" if _event_case == "result_error" else "SUCCESS",
                                                              "error": "provider failure" if _event_case == "result_error" else "",
                                                              "response": _response}})
            subprocess.Popen = _fake_gemini_events(_events)
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
                _buf = _gemini_io.StringIO()
                with contextlib.redirect_stdout(_buf):
                    _rc = run_arm("gemini", "prompt", Path(td))
                assert _rc == EXIT_UNAVAILABLE and _response not in _buf.getvalue(), f"2.10：{_event_case} 不可信正文不可輸出"
                _lines = (Path(td) / ".rsx" / "run" / "council" / "log.gemini.jsonl").read_text(encoding="utf-8").splitlines()
                _trace = Path(json.loads(_lines[-1])["trace_path"]).read_text(encoding="utf-8")
                assert json.dumps(_response)[1:-1] in _trace, f"2.10：{_event_case} 失敗正文仍須保留在 trace"

        # muse 非零退出但無結構化失敗時，沿用部分回答保全。
        council_arms.COMMAND = "muse"
        council_arms._run_gemini = lambda prompt, cwd, result: council_arms._run_gemini_workspace(prompt, cwd, cwd, result)
        class _PartialProcess(_fake_gemini_events([{"event": "result", "result": {"status": "SUCCESS", "response": "合法部分回答"}}])):
            def wait(self, timeout=None):
                self.returncode = 1
                return 1
        subprocess.Popen = _PartialProcess
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            _buf = _gemini_io.StringIO()
            with contextlib.redirect_stdout(_buf):
                _rc = run_arm("gemini", "prompt", Path(td))
            assert _rc == EXIT_OK and "合法部分回答" in _buf.getvalue(), "2.11：合法 muse partial 須繼續輸出"
    finally:
        (council_arms._quota_agy, council_arms.CLI_MODEL_GEMINI, council_arms.TIER,
         council_arms.COMMAND, council_arms.GEMINI_AUTO_SWITCH, council_arms.HEALTH_PROBE_CMD,
         council_arms._run_gemini, council_arms.COUNCIL_TRACE) = _parser_env
        subprocess.Popen = _orig_gemini_popen
        shutil.which = _orig_gemini_which

    # 7. case A: stderr-only flood 200KB（防 Popen stderr deadlock、E-2 修法）
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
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
    _orig_run_one = council_arms._run_one
    _orig_sleep = time.sleep
    call_count = [0]

    def _fake_run_one(arm: str, prompt: str, cwd: Path, result: _ArmResult, **_kw) -> None:
        call_count[0] += 1
        result.exit = 1
        result.raw_stdout = ""
        result.raw_stderr = "Rate limit exceeded for org-xxx\nplease retry later\n"
        result.verdict_text = ""

    council_arms._run_one = _fake_run_one
    time.sleep = lambda _s: None  # type: ignore[assignment]
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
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
        council_arms._run_one = _orig_run_one
        time.sleep = _orig_sleep  # type: ignore[assignment]

    # 9. live log file 命名（v0.7.0 改 `.rsx/run/council/live.<arm>.log`；functional-state-no-git）
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        fp_codex = _setup_live_log(Path(td), "codex")
        fp_codex.write("test"); fp_codex.close()
        assert (Path(td) / ".rsx" / "run" / "council" / "live.codex.log").exists(), "codex live log 落 .rsx/run/council/"
        assert not (Path(td) / ".sle" / "live.codex.log").exists(), "live log MUST NOT 寫 .sle/（v0.7.0 已廢）"
        fp_codex_err = _setup_live_log(Path(td), "codex", ".err")
        fp_codex_err.write("err"); fp_codex_err.close()
        assert (Path(td) / ".rsx" / "run" / "council" / "live.codex.err.log").exists(), "codex stderr 落 .rsx/run/council/"

    # 10. add-muse-command：--command 覆寫 live/trace 檔名、default 不變
    _orig_command = council_arms.COMMAND
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.COMMAND = "muse"
            fp = _setup_live_log(Path(td), "codex")
            fp.write("x"); fp.close()
            assert (Path(td) / ".rsx" / "run" / "council" / "live.muse.codex.log").exists(), \
                "muse live log 帶 command 前綴"
            r = _ArmResult(); r.exit = 0; r.elapsed_s = 0.1
            path = _write_trace(Path(td), "codex", "p", r, "ok")
            if COUNCIL_TRACE:
                assert "-muse-codex.log" in path, "muse trace 檔名帶 command"
            council_arms._log(Path(td), {"ts": "t", "arm": "musecheck", "status": "ok"})
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.musecheck.jsonl").read_text(encoding="utf-8")
            rec_log = json.loads(log_text.strip().splitlines()[-1])
            assert rec_log["command"] == "muse", "log rec 帶 command=muse"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.COMMAND = "review"
            fp = _setup_live_log(Path(td), "codex")
            fp.write("x"); fp.close()
            assert (Path(td) / ".rsx" / "run" / "council" / "live.codex.log").exists(), \
                "review（預設）live log 檔名回歸不變"
            assert not (Path(td) / ".rsx" / "run" / "council" / "live.review.codex.log").exists(), \
                "review 不應加 command 前綴"
    finally:
        council_arms.COMMAND = _orig_command

    # 11. add-muse-command：muse 非 0 exit + 有輸出 → 保全為 EXIT_OK（review/drift 仍走 weak）
    _orig_run_one2 = council_arms._run_one

    def _fake_nonzero_with_output(arm: str, prompt: str, cwd: Path, result: _ArmResult, **_kw) -> None:
        result.exit = 1
        result.raw_stdout = "some partial idea output"
        result.raw_stderr = ""
        result.verdict_text = "some partial idea output"

    council_arms._run_one = _fake_nonzero_with_output
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.COMMAND = "muse"
            rc = run_arm("codex", "fake prompt", Path(td))
            assert rc == EXIT_OK, f"muse 非 0 exit + 有輸出應保全為 EXIT_OK，got {rc}"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.COMMAND = "review"
            rc = run_arm("codex", "fake prompt", Path(td))
            assert rc == EXIT_WEAK, f"review（預設）行為不變、非 0 exit + 有輸出仍應 EXIT_WEAK，got {rc}"
    finally:
        council_arms._run_one = _orig_run_one2
        council_arms.COMMAND = _orig_command

    # 12. add-muse-command：--min-chars/--early-fail-s CLI 覆寫全域生效 + 回歸預設不變
    _orig_min_chars = council_arms.MIN_VERDICT_CHARS
    _orig_early_fail = council_arms.EARLY_FAIL_S
    try:
        council_arms.MIN_VERDICT_CHARS = 0
        assert council_arms.MIN_VERDICT_CHARS == 0, "MIN_VERDICT_CHARS 可被覆寫（模組全域、main() 用 --min-chars 賦值）"
        council_arms.EARLY_FAIL_S = 0
        assert council_arms.EARLY_FAIL_S == 0, "EARLY_FAIL_S 可被覆寫（模組全域、main() 用 --early-fail-s 賦值）"
    finally:
        council_arms.MIN_VERDICT_CHARS = _orig_min_chars
        council_arms.EARLY_FAIL_S = _orig_early_fail
    assert council_arms.MIN_VERDICT_CHARS == _orig_min_chars and council_arms.EARLY_FAIL_S == _orig_early_fail, \
        "回歸：review/drift 預設值（env 或內建 default）恢復不變"

    # 13. add-muse-command：走真正的 main() argv 解析路徑（防 review m-1：case 10-12 只手動改
    # 全域、沒驗 argparse → global 這條線真的接上，未來 main() 若漏寫回綁會被這裡抓到）
    _orig_min_chars2 = council_arms.MIN_VERDICT_CHARS
    _orig_early_fail2 = council_arms.EARLY_FAIL_S
    _orig_command2 = council_arms.COMMAND
    _orig_run_one3 = council_arms._run_one
    _orig_preflight_13 = council_arms._preflight_arm
    council_arms._preflight_arm = lambda *_a, **_k: True  # 本格測旗標接線、不測 preflight；不假冒會真呼 pwsh 探測 headroom（每次 2–4s）
    seen: dict = {}

    def _fake_run_one2(arm: str, prompt: str, cwd: Path, result: _ArmResult, **_kw) -> None:
        seen["min_chars"] = council_arms.MIN_VERDICT_CHARS
        seen["early_fail"] = council_arms.EARLY_FAIL_S
        seen["command"] = council_arms.COMMAND
        result.exit = 0
        result.verdict_text = "x"

    council_arms._run_one = _fake_run_one2
    _orig_argv = sys.argv
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            pf = Path(td) / "p.md"
            # 超過 8000 字預設上限：只傳 --command muse 也不該被 prompt gate 擋
            pf.write_text("dummy muse prompt " + "x" * 9000, encoding="utf-8")
            explicit = ["--prompt-limit", "0", "--min-chars", "0", "--early-fail-s", "0"]
            for label, extra in (("顯式傳三旗標", explicit), ("只傳 --command muse", [])):
                seen.clear()
                council_arms.MIN_VERDICT_CHARS, council_arms.EARLY_FAIL_S = _orig_min_chars2, _orig_early_fail2
                sys.argv = ["council.py", "--arm", "codex", "--prompt-file", str(pf), "--cwd", td,
                            "--policy-host", "claude",
                            *extra, "--command", "muse"]
                rc = main()
                assert rc == EXIT_OK, f"{label}：main() CLI 全鏈路 muse 呼叫應 EXIT_OK，got {rc}"
                assert seen["min_chars"] == 0, f"{label}：run_arm 呼叫時 MIN_VERDICT_CHARS 應為 0"
                assert seen["early_fail"] == 0, f"{label}：run_arm 呼叫時 EARLY_FAIL_S 應為 0"
                assert seen["command"] == "muse", f"{label}：--command muse 應傳到 run_arm"
    finally:
        sys.argv = _orig_argv
        council_arms._run_one = _orig_run_one3
        council_arms._preflight_arm = _orig_preflight_13
        council_arms.MIN_VERDICT_CHARS = _orig_min_chars2
        council_arms.EARLY_FAIL_S = _orig_early_fail2
        council_arms.COMMAND = _orig_command2

    # 13b. R8-M06：三類拒絕要有不同的退出碼與帳本記錄（用法／政策錯誤、資源不可用、硬煞車）
    _probe_13b = sle_policy.live_resource_observation
    _argv_13b = sys.argv
    _ok_obs = {"cli": {p: {"status": "available", "remaining": 1.0} for p in sle_policy.CLI_PROVIDERS},
               "web": {p: {"bridge_status": "ready"} for p in sle_policy.WEB_PROVIDERS}, "recent_cli_failures": {}, "hard_pauses": []}
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            pf = Path(td) / "p.md"
            pf.write_text("x", encoding="utf-8")
            base = ["council.py", "--arm", "codex", "--prompt-file", str(pf), "--cwd", td, "--policy-host", "claude",
                    "--command", "review", "--scan-root", td]
            logf = Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl"

            def last_row() -> dict:
                return json.loads(logf.read_text(encoding="utf-8").strip().splitlines()[-1])

            sys.argv = [*base, "--policy-stage", "muse"]  # 階段與命令不符＝用法／政策錯誤
            assert main() == 2 and not logf.exists(), "用法／政策錯誤：exit 2 且不記帳"
            sle_policy.live_resource_observation = lambda *a, **k: _ok_obs
            sys.argv = [*base, "--policy-stage", "ship", "--change", "capped", "--round", "3"]  # 成果審查第三輪
            assert main() == 2 and not logf.exists(), "輪數上限：exit 2、不派臂、不記 council 帳"
            sys.argv = [*base, "--policy-stage", "ship", "--round", "1"]
            assert main() == 2 and not logf.exists(), "實質階段沒帶 --change：exit 2"
            sle_policy.live_resource_observation = lambda *a, **k: {**_ok_obs, "cli": {**_ok_obs["cli"], "codex": {"status": "exhausted", "remaining": 0}}}
            sys.argv = [*base, "--change", "intended-change", "--round", "2"]
            assert main() == EXIT_UNAVAILABLE and last_row()["status"] == "unavailable" and last_row()["command"] == "review", \
                "資源不可用：exit 3（臂故障碼，讓呼叫端補位）並記 unavailable"
            assert last_row()["change"] == "intended-change" and last_row()["round"] == 2, "留痕要帶 --change／--round，v1 補位配對才認得"
            sle_policy.live_resource_observation = lambda *a, **k: {**_ok_obs, "hard_pauses": ["cli:gemini:pause"]}
            assert main() == EXIT_PAUSE and last_row()["status"] == "gate_paused", "硬煞車：EXIT_PAUSE，只留痕（gate_paused，不新寫 blocked）"
            sle_policy.live_resource_observation = lambda *a, **k: {
                **_ok_obs, "web": {**_ok_obs["web"], "chatgpt": {"bridge_status": "unavailable"}}}
            os.environ["SLE_POLICY_SET"] = json.dumps({"council": {"seats": {"chatgpt": {"required": True}},
                                                                    "dispatch": {"chatgpt": {"review": "split"}}}})
            os.environ["SLE_POLICY_RUN_ID"] = "r13b"
            _saved_pr = council_arms.POLICY_RESULT
            try:
                council_arms.POLICY_RESULT = sle_policy.lock(td, "r13b", host="claude")  # 同實際派發，先綁定本輪宿主
                sys.argv = [*base, "--policy-run-id", "r13b"]
                assert main() == EXIT_PAUSE and last_row()["status"] == "gate_paused", "required Web 不可用：EXIT_PAUSE"
            finally:
                council_arms.POLICY_RESULT = _saved_pr
                os.environ.pop("SLE_POLICY_SET", None)
                os.environ.pop("SLE_POLICY_RUN_ID", None)
    finally:
        sle_policy.live_resource_observation = _probe_13b
        sys.argv = _argv_13b
        council_arms.COMMAND = _orig_command2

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
    _orig_codex_model = council_arms.CLI_MODEL_CODEX
    _orig_codex_effort = council_arms.SLE_CODEX_REASONING_EFFORT
    _orig_codex_profile = council_arms.SLE_CODEX_PROFILE
    _orig_codex_command = council_arms.COMMAND
    try:
        council_arms.COMMAND = "review"
        council_arms.CLI_MODEL_CODEX = "gpt-5.6-luna"
        council_arms.SLE_CODEX_REASONING_EFFORT = "xhigh"
        council_arms.SLE_CODEX_PROFILE = "luna-council"
        argv = council_arms._codex_argv("codex")
        assert argv[:2] == ["codex", "exec"], "codex argv MUST start with codex exec"
        assert argv[-5:] == ["--sandbox", "read-only", "--json", "--skip-git-repo-check", "-"], \
            "codex review arms MUST enforce read-only sandbox and preserve json/stdin mode"
        assert argv[2:4] == ["--profile", "luna-council"], "codex argv MUST pass profile before model/config"
        assert "--model" in argv and argv[argv.index("--model") + 1] == "gpt-5.6-luna", "codex argv MUST pass CLI_MODEL_CODEX"
        assert "--config" in argv and 'model_reasoning_effort="xhigh"' in argv, "codex argv MUST pass SLE_CODEX_REASONING_EFFORT"
        council_arms.CLI_MODEL_CODEX = ""
        council_arms.SLE_CODEX_REASONING_EFFORT = ""
        council_arms.SLE_CODEX_PROFILE = ""
        assert council_arms._codex_argv("codex") == [
            "codex", "exec", "--config", 'approval_policy="never"',
            "--sandbox", "read-only", "--json", "--skip-git-repo-check", "-",
        ], "codex argv default MUST carry readonly sandbox and anti-shim-bug --config anchor（見 §30）"
        for _readonly_command in ("drift_hunt", "drift-hunt", "muse"):
            council_arms.COMMAND = _readonly_command
            _readonly_codex_argv = council_arms._codex_argv("codex")
            assert _readonly_codex_argv[_readonly_codex_argv.index("--sandbox") + 1] == "read-only", \
                f"{_readonly_command} Codex arm MUST use the read-only sandbox"
        council_arms.COMMAND = "ship"
        _writable_codex_argv = council_arms._codex_argv("codex")
        assert "--sandbox" not in _writable_codex_argv, \
            "writable Codex callers MUST preserve prior sandbox behavior"
    finally:
        council_arms.CLI_MODEL_CODEX = _orig_codex_model
        council_arms.SLE_CODEX_REASONING_EFFORT = _orig_codex_effort
        council_arms.SLE_CODEX_PROFILE = _orig_codex_profile
        council_arms.COMMAND = _orig_codex_command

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
    _saved_ak = os.environ.pop(council_shared.CLAUDE_ARM_API_KEY_ENV, None)
    _registry_reader = council_shared._claude_arm_key_from_registry
    council_shared._claude_arm_key_from_registry = lambda: ""

    # 20. claude 臂 _claude_env 剝除（review m-1）：ANTHROPIC_* 全剝 + CLAUDECODE 剝 + shim 置頂。
    _saved = {k: os.environ.get(k) for k in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDECODE")}
    try:
        os.environ["ANTHROPIC_AUTH_TOKEN"] = "leak-tok"
        os.environ["ANTHROPIC_BASE_URL"] = "http://proxy"
        os.environ["CLAUDECODE"] = "1"
        _ce = council_arms._claude_env()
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
    os.environ[council_shared.CLAUDE_ARM_API_KEY_ENV] = "  sk-ant-test  "
    _ce_ak = council_arms._claude_env()
    assert _ce_ak["ANTHROPIC_API_KEY"] == "sk-ant-test", "20b：去空白後注入 ANTHROPIC_API_KEY"
    _ce_ak["PATH"] = str(Path.home() / ".local" / "shims") + os.pathsep + "C:/real/cli"
    assert _claude_arm_path(_ce_ak) == "C:/real/cli", "20b：api-key 模式把 shim 從 PATH 摘掉（否則臂的成敗卡在 Headroom proxy 活不活；key 本身照樣吃效，理由見 _claude_arm_path docstring）"
    assert "AGENT_CLI_HEADROOM_REQUIRED" not in _ce_ak, "20b：api-key 模式不設 required mode（無 Headroom 可繞）"
    assert _ce_ak.get(COUNCIL_NESTED_ENV) == "1", "20b：api-key 模式仍要帶巢狀防遞迴旗標"
    assert _arm_uses_headroom("claude") is False, "20b：api-key 模式跳過 claude 的 Headroom preflight"
    assert _arm_uses_headroom("codex") is True, "20b：api-key 模式不影響 codex 臂"
    # 實測踩過的坑：只摘 PATH 裡的 shim 沒用，_known_binary_candidates 寫死 shim 會先贏 → 還是扣訂閱
    assert council_arms._known_binary_candidates("claude") == [], "20b：api-key 模式不得把 shim 當 claude 的已知候選"
    assert any("shims" in str(p).lower() for p in council_arms._known_binary_candidates("codex")), \
        "20b：api-key 模式只影響 claude，codex 照舊用 shim 走 Headroom"
    os.environ.pop(council_shared.CLAUDE_ARM_API_KEY_ENV, None)
    # 未設 key 的四條走外層的訂閱基準（註冊表已釘成空字串），不再自己疊一層 try/finally
    assert _arm_uses_headroom("claude") is True, "20b：未設 api-key 時 claude 仍走 Headroom"
    assert "ANTHROPIC_API_KEY" not in council_arms._claude_env(), "20b：未設 api-key 不得憑空注入 key"
    assert _claude_arm_path(_ce_ak) == _ce_ak["PATH"], "20b：未設 api-key 時 PATH 原樣（shim 照走）"
    assert any("shims" in str(p).lower() for p in council_arms._known_binary_candidates("claude")), \
        "20b：未設 api-key 時 shim 仍是 claude 的首選（訂閱模式不得被改到）"
    # 20d. 桌面 app 的 session 繼承不到 User 層環境變數（實測 2026-10-25 billing=shim_oauth 假綠），
    #      所以 env 查無時要回查註冊表；但 env 設成空字串是使用者明言關掉，不得回查
    council_shared._claude_arm_key_from_registry = lambda: " sk-ant-from-registry "
    assert _claude_arm_api_key() == "sk-ant-from-registry", "20d：env 缺時讀 User 層註冊表並去空白"
    assert council_arms._claude_env().get("ANTHROPIC_API_KEY") == "sk-ant-from-registry", \
        "20d：只有註冊表有 key 時也要注入（桌面 app 才是常態情境）"
    # 字面空字串與純空白都要測：只測「   」的話，把實作改成 `if v: return v.strip()` 這種變異版
    # 照樣綠，但使用者拿 `""` 關掉時會漏去讀註冊表、照扣 API 額度（review 2026-10-25 #2 實測）
    for _blank in ("", "   "):
        os.environ[council_shared.CLAUDE_ARM_API_KEY_ENV] = _blank
        assert _claude_arm_api_key() == "", f"20d：env={_blank!r} 是明言關掉，不得回查註冊表"
        assert "ANTHROPIC_API_KEY" not in council_arms._claude_env(), f"20d：env={_blank!r} 關掉時不得注入註冊表的 key"
    os.environ.pop(council_shared.CLAUDE_ARM_API_KEY_ENV, None)
    council_shared._claude_arm_key_from_registry = lambda: ""  # 還給後面的 20c 當訂閱基準

    # 20e. 席位用的模型與思考深度由 council 決定，不跟著駕駛 ~/.claude/settings.json 漂移（本機預設 opus）
    _orig_claude_command = council_arms.COMMAND
    try:
        council_arms.COMMAND = "review"
        _av = council_arms._claude_argv("claude")
        assert _av[_av.index("--permission-mode") + 1] == "plan", \
            "20e：claude review arms MUST start in read-only plan mode"
        council_arms.COMMAND = "ship"
        _writable_claude_argv = council_arms._claude_argv("claude")
        assert "--permission-mode" not in _writable_claude_argv, \
            "writable Claude callers MUST preserve prior permission behavior"
        for _readonly_command in ("drift_hunt", "drift-hunt", "muse"):
            council_arms.COMMAND = _readonly_command
            _readonly_claude_argv = council_arms._claude_argv("claude")
            assert _readonly_claude_argv[_readonly_claude_argv.index("--permission-mode") + 1] == "plan", \
                f"{_readonly_command} Claude arm MUST start in read-only plan mode"
    finally:
        council_arms.COMMAND = _orig_claude_command
    assert _av[_av.index("--model") + 1] == CLAUDE_ARM_MODEL, "20e：claude 臂要 pin 模型別名"
    assert _av[_av.index("--effort") + 1] == CLAUDE_ARM_EFFORT, "20e：claude 臂要 pin 思考深度"
    assert CLAUDE_ARM_EFFORT in ("low", "medium", "high", "xhigh", "max"), "20e：effort 要是 CLI 認得的值"
    # argv 帶了 --effort 不等於生效：官方讓 CLAUDE_CODE_EFFORT_LEVEL 贏過旗標，得從 env 剝掉
    os.environ["CLAUDE_CODE_EFFORT_LEVEL"] = "low"
    try:
        assert "CLAUDE_CODE_EFFORT_LEVEL" not in council_arms._claude_env(), \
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
        _ce_sub = council_arms._claude_env()
        assert not any(k in _ce_sub for k in CLAUDE_ARM_HOST_ENV), "20c：訂閱模式把宿主 env 傳下去了（臂會假稱未登入）"
        os.environ[council_shared.CLAUDE_ARM_API_KEY_ENV] = "sk-ant-test"
        _ce_key = council_arms._claude_env()
        assert _ce_key.get("ANTHROPIC_API_KEY") == "sk-ant-test", "20c：api-key 模式仍要注入 key"
        assert not any(k in _ce_key for k in CLAUDE_ARM_HOST_ENV), "20c：api-key 模式也要剝宿主 env"
        os.environ.pop(council_shared.CLAUDE_ARM_API_KEY_ENV, None)  # 回到外層的未設 key 基準
    finally:
        for k, v in _saved_host.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    council_shared._claude_arm_key_from_registry = _registry_reader
    if _saved_ak is not None:
        os.environ[council_shared.CLAUDE_ARM_API_KEY_ENV] = _saved_ak
    # 20f. 真讀一次 User 層註冊表：上面全部 stub 掉 reader，所以機碼名／值名打錯、winreg 用錯 API，
    #      九十多條照樣綠（實測過改壞也不會紅）。這條用真 winreg 走一輪，Windows 以外跳過。
    if os.name == "nt":
        import winreg
        _probe_name = "SLE_CLAUDE_ARM_KEY_SELFCHECK_PROBE"
        _saved_env_name = council_shared.CLAUDE_ARM_API_KEY_ENV
        council_shared.CLAUDE_ARM_API_KEY_ENV = _probe_name  # 讓 reader 改讀探針值名
        _hk = winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE)
        try:
            try:  # 上一輪被殺在 finally 之前會殘留，先清掉再寫（self-check 要能重複跑）
                winreg.DeleteValue(_hk, _probe_name)
            except FileNotFoundError:
                pass
            winreg.SetValueEx(_hk, _probe_name, 0, winreg.REG_SZ, "sk-ant-selfcheck")
            assert council_shared._claude_arm_key_from_registry() == "sk-ant-selfcheck", \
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
            assert council_shared._claude_arm_key_from_registry() == "", "20f：探針值刪不掉，會污染下一次的 self-check"
            council_shared.CLAUDE_ARM_API_KEY_ENV = _saved_env_name

    # 20g. CLI 自報的 init 事件是「錢包與席位有沒有生效」的唯一外部證據（review 2026-10-25 #3）：
    #      billing_mode 那筆是 spawn 前自己算的，PATH 過濾壞掉照樣寫 api_key
    _ie = _claude_init_event(
        '{"type":"system","subtype":"init","apiKeySource":"ANTHROPIC_API_KEY","model":"claude-sonnet-5-5"}\n'
        '{"type":"assistant","message":{}}\n')
    assert _ie.get("apiKeySource") == "ANTHROPIC_API_KEY" and _ie.get("model") == "claude-sonnet-5-5", \
        "20g：要從 event 流裡讀到 init 自報"
    assert _claude_init_event("not json\n{}\n[]\n") == {}, "20g：沒有 init 事件時回空 dict，不 crash"
    assert _claude_init_event("") == {}, "20g：空輸出回空 dict"

    # 21. --merge-log：固定枚舉、event_id 去重、保留 muse 與同時間不同事件、缺檔不 crash
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        council_dir = Path(td) / ".rsx" / "run" / "council"
        council_dir.mkdir(parents=True)
        # (e) master 與 per-arm 皆不存在時應正常回 0、不 crash（不預先建立任何檔案）
        rc = _merge_log(Path(td))
        assert rc == 0, "merge-log：master/per-arm 皆不存在時應正常回 0，不 crash"

        # (a)(b) 同 timestamp 不同事件皆保留，muse 也必須能進 master ledger。
        codex_rec = {"event_id": "event-review", "ts": "2026-01-01T00:00:00+00:00", "arm": "codex", "command": "review", "exit": 0}
        muse_rec = {"event_id": "event-muse", "ts": "2026-01-01T00:00:00+00:00", "arm": "codex", "command": "muse", "exit": 0}
        with (council_dir / "log.codex.jsonl").open("w", encoding="utf-8") as f:
            f.write(json.dumps(codex_rec) + "\n")
            f.write(json.dumps(muse_rec) + "\n")
        # (d) gemini/claude 對應 per-arm 檔不存在（單臂模式）應直接跳過、不 crash
        rc = _merge_log(Path(td))
        assert rc == 0, "merge-log：單臂模式缺其他 arm per-arm 檔應正常回 0"
        master_lines = (council_dir / "log.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(master_lines) == 2, f"merge-log：不同 event_id（含 muse）都應合併，實際 {len(master_lines)}"
        assert {json.loads(line)["event_id"] for line in master_lines} == {"event-review", "event-muse"}

        # (c) 重複呼叫不重複合併（event_id 去重）
        rc = _merge_log(Path(td))
        assert rc == 0
        master_lines2 = (council_dir / "log.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(master_lines2) == 2, f"merge-log：重複呼叫不應重複合併，實際 {len(master_lines2)} 行"

    # ---- surface-arm-failure-diagnosis: 2. 錯誤哨兵（tasks 2.6，四條）----
    _orig_run_one4 = council_arms._run_one
    _orig_command3 = council_arms.COMMAND
    SENTINEL = ARM_ERROR_SENTINELS[0]

    # 22. ① exit != 0 + 哨兵字串 + COMMAND="muse" → 期望 EXIT_UNAVAILABLE
    #     （對應唯一實測案例：muse 的輸出保全分支 MUST NOT 繞過哨兵）
    def _fake_sentinel_nonzero(arm, prompt, cwd, result, **_kw):
        result.exit = 1
        result.raw_stdout = SENTINEL
        result.raw_stderr = ""
        result.verdict_text = SENTINEL

    council_arms._run_one = _fake_sentinel_nonzero
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.COMMAND = "muse"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_UNAVAILABLE, f"哨兵 22①：exit!=0+muse 應 EXIT_UNAVAILABLE，got {rc}"
    finally:
        council_arms._run_one = _orig_run_one4
        council_arms.COMMAND = _orig_command3

    # 23. ② exit 0 + 哨兵字串 + MIN_VERDICT_CHARS=0 → 期望 EXIT_UNAVAILABLE（不受 --min-chars 影響）
    def _fake_sentinel_zero(arm, prompt, cwd, result, **_kw):
        result.exit = 0
        result.raw_stdout = SENTINEL
        result.raw_stderr = ""
        result.verdict_text = SENTINEL

    council_arms._run_one = _fake_sentinel_zero
    _orig_min_chars3 = council_arms.MIN_VERDICT_CHARS
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.COMMAND = "muse"
            council_arms.MIN_VERDICT_CHARS = 0
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_UNAVAILABLE, f"哨兵 23②：exit 0+min-chars 0 仍應 EXIT_UNAVAILABLE，got {rc}"
    finally:
        council_arms._run_one = _orig_run_one4
        council_arms.COMMAND = _orig_command3
        council_arms.MIN_VERDICT_CHARS = _orig_min_chars3

    # 24. （原 ③ _ArmTimeout+muse+哨兵：總時長上限 2026-09-29 移除後沒有 _ArmTimeout，整條刪除）
    # 25. ④ 正文包含（非整體等於）哨兵字串的合法長 verdict → 期望維持 EXIT_OK（防子字串誤殺）
    def _fake_sentinel_substring(arm, prompt, cwd, result, **_kw):
        result.exit = 0
        text = ("這是一份合法的審查意見，前一輪臂失敗時吐了：" + SENTINEL +
                "，本輪已排除該根因並補充以下具體證據與建議" * 3)
        result.raw_stdout = text
        result.verdict_text = text

    council_arms._run_one = _fake_sentinel_substring
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_OK, f"哨兵 25④：正文含哨兵子字串的合法長 verdict 不應被誤殺，got {rc}"
    finally:
        council_arms._run_one = _orig_run_one4
        council_arms.COMMAND = _orig_command3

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

    council_arms._run_one = _fake_idle_partial
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.COMMAND = "muse"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_SILENT, f"idle 29④：idle_failed+muse+部分輸出應 EXIT_SILENT，got {rc}"
    finally:
        council_arms._run_one = _orig_run_one4
        council_arms.COMMAND = _orig_command3

    # 30. ⑤ idle_failed=True + 輸出含 rate-limit 字樣 → 不觸發重試、直接 EXIT_SILENT
    _call_count30 = [0]

    def _fake_idle_ratelimit(arm, prompt, cwd, result, **_kw):
        _call_count30[0] += 1
        result.exit = 1
        result.raw_stdout = "Rate limit exceeded for org-xxx"
        result.raw_stderr = ""
        result.verdict_text = ""
        result.idle_failed = True

    council_arms._run_one = _fake_idle_ratelimit
    # 單級隔離：只驗「級內不重試」。原本靠傳 timeout=10（< 舊 MIN_RUNG 60 秒）讓預算守衛
    # 偷偷擋掉第二級才恰好 1 次；2026-09-29 拿掉預算後第二級照跑，要明確隔離。
    _orig_ladder30 = council_arms.MODEL_LADDER
    council_arms.MODEL_LADDER = []
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_SILENT, f"idle 30⑤：idle_failed 命中 rate-limit 樣式仍應 EXIT_SILENT，got {rc}"
            assert _call_count30[0] == 1, f"idle 30⑤：MUST NOT 觸發 rate-limit 重試，got {_call_count30[0]} 次呼叫"
    finally:
        council_arms._run_one = _orig_run_one4
        council_arms.COMMAND = _orig_command3
        council_arms.MODEL_LADDER = _orig_ladder30

    # 31. ⑥ idle_failed=True 時 stdout 不含半截 verdict（內容仍留 trace/log，只是不印 stdout）
    import contextlib
    import io as _io

    def _fake_idle_stdout(arm, prompt, cwd, result, **_kw):
        result.exit = -9
        result.raw_stdout = "半截內容不該出現在 stdout"
        result.verdict_text = "半截內容不該出現在 stdout"
        result.idle_failed = True

    council_arms._run_one = _fake_idle_stdout
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.COMMAND = "review"
            buf = _io.StringIO()
            with contextlib.redirect_stdout(buf):
                run_arm("codex", "p", Path(td))
            assert "半截內容不該出現在 stdout" not in buf.getvalue(), \
                "idle 31⑥：idle_failed 時 MUST NOT 把半截 verdict 印到 stdout"
    finally:
        council_arms._run_one = _orig_run_one4
        council_arms.COMMAND = _orig_command3

    # 32-33.（原 ⑦⑧ 驗 _ArmTimeout+muse 保全不得吃掉早夭／閒置旗標；_ArmTimeout 已隨總時長
    #     上限移除，閒置中止改由 29④ 覆蓋）

    # ---- surface-arm-failure-diagnosis: 4. 健康探針攤出（tasks 4.6，三條）----
    # HEALTH_PROBE_CMD 已在函式開頭宣告 global（case 2.7 也用到），
    # 此處不可重複宣告（Python 對同一函式內重複 global 同名變數會拋
    # SyntaxError: used prior to global declaration）。
    _orig_health_cmd = council_arms.HEALTH_PROBE_CMD

    # 34. ① 未設 SLE_HEALTH_PROBE_CMD 時失敗路徑行為與現行完全一致（health_probe 空、exit 不變）
    def _fake_unavailable(arm, prompt, cwd, result, **_kw):
        raise _ArmUnavailable("模擬 CLI 不可用")

    council_arms._run_one = _fake_unavailable
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.HEALTH_PROBE_CMD = ""
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_UNAVAILABLE, f"probe 34①：未設探針時 exit 應維持 EXIT_UNAVAILABLE，got {rc}"
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            rec_last = json.loads(log_text.strip().splitlines()[-1])
            assert rec_last["health_probe"] == "", "probe 34①：未設探針時 health_probe 欄位應為空字串"
    finally:
        council_arms._run_one = _orig_run_one4
        council_arms.HEALTH_PROBE_CMD = _orig_health_cmd

    # 35. ② 設一個必定失敗的假指令時，臂的 exit code 不受影響、health_probe 記下失敗原因
    council_arms._run_one = _fake_unavailable
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.HEALTH_PROBE_CMD = "sle-council-selfcheck-nonexistent-cmd-xyz --json"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_UNAVAILABLE, f"probe 35②：探針失敗 MUST NOT 影響臂的 exit code，got {rc}"
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            rec_last = json.loads(log_text.strip().splitlines()[-1])
            assert rec_last["health_probe"], "probe 35②：health_probe 欄位應記下探針失敗原因"
    finally:
        council_arms._run_one = _orig_run_one4
        council_arms.HEALTH_PROBE_CMD = _orig_health_cmd

    # 36. ③ 含空格與引號的 Windows 路徑經 _split_probe_cmd（posix=False + 去引號）能正確拆成可執行 argv
    _quoted_cmd = '"C:\\Program Files\\python.exe" x.py --json'
    # Explicit Windows parsing lets the rest of the self-check run on POSIX too.
    _argv = _split_probe_cmd(_quoted_cmd, posix=False)
    assert _argv == ["C:\\Program Files\\python.exe", "x.py", "--json"], \
        f"probe 36③：含空格引號路徑應拆成不帶引號的可執行 argv，got {_argv}"
    # 反向確認：不帶引號的路徑（無空格）在 posix=False 下反斜線不被吃掉
    _unquoted_argv = _split_probe_cmd(r"python D:\Dbug\tests\gg-route-health.py --json", posix=False)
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

    council_arms._run_one = _fake_turn_failed
    _orig_min_chars4 = council_arms.MIN_VERDICT_CHARS
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.COMMAND = "muse"
            council_arms.MIN_VERDICT_CHARS = 0
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_UNAVAILABLE, f"turn.failed 37：provider 熔斷應 EXIT_UNAVAILABLE，got {rc}"
    finally:
        council_arms._run_one = _orig_run_one4
        council_arms.COMMAND = _orig_command3
        council_arms.MIN_VERDICT_CHARS = _orig_min_chars4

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

    council_arms._run_one = _fake_unclassified_inflight
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.HEALTH_PROBE_CMD = "sle-council-selfcheck-nonexistent-cmd-xyz --json"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_PAUSE, f"probe 38：未分類 in-flight 失敗應仍是 EXIT_PAUSE，got {rc}"
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            rec_last = json.loads(log_text.strip().splitlines()[-1])
            assert rec_last["phase"] != "PAUSE", f"probe 38：本案例的 phase 不該是 PAUSE，got {rec_last['phase']!r}"
            assert rec_last["health_probe"], "probe 38：未命中已知標記的 in-flight PAUSE 仍應觸發健康探針"
    finally:
        council_arms._run_one = _orig_run_one4
        council_arms.HEALTH_PROBE_CMD = _orig_health_cmd

    # 39. 反向對照：Headroom preflight/repair 機制本身判定的 PAUSE（phase 明確設為
    #     "PAUSE"）維持原行為——不觸發探針，探針查的是同一層基礎設施、重跑是白工
    def _fake_preflight_pause(arm, prompt, cwd, result, **_kw):
        # 對照真實路徑（_preflight_arm 失敗）：phase 先設 PAUSE，再拋 _ArmUnavailable，
        # 不落分類鏈——直接命中 except _ArmUnavailable 的 phase=="PAUSE" 分支。
        result.phase = "PAUSE"
        result.recovery = {"status": "PAUSE", "reason": "route_ssot_missing_or_invalid"}
        raise _ArmUnavailable("required Headroom preflight/repair failed")

    council_arms._run_one = _fake_preflight_pause
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.HEALTH_PROBE_CMD = "sle-council-selfcheck-nonexistent-cmd-xyz --json"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_PAUSE, f"probe 39：Headroom preflight PAUSE 應維持 EXIT_PAUSE，got {rc}"
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            rec_last = json.loads(log_text.strip().splitlines()[-1])
            assert rec_last["phase"] == "PAUSE", f"probe 39：本案例的 phase 應是 PAUSE，got {rec_last['phase']!r}"
            assert rec_last["health_probe"] == "", "probe 39：Headroom preflight 自己判定的 PAUSE 不該觸發探針"
    finally:
        council_arms._run_one = _orig_run_one4
        council_arms.HEALTH_PROBE_CMD = _orig_health_cmd

    # ---- add-codex-model-ladder ----
    # 注意：`_run_codex_json` 已在 case 15（上方）宣告過 global，此處不可重複宣告
    # （Python: 同一函式內對同名再次 `global` 若其間已有使用會是 SyntaxError）。
    _orig_ladder = council_arms.MODEL_LADDER
    _orig_run_codex_json5 = council_arms._run_codex_json
    _orig_preflight_fn = council_arms._preflight_arm
    _orig_probe_fn = council_arms._run_health_probe
    _orig_route_ssot = council_shared.ROUTE_SSOT
    _orig_pin5 = council_arms.CLI_MODEL_CODEX
    _orig_effort5 = council_arms.SLE_CODEX_REASONING_EFFORT
    _orig_command5 = council_arms.COMMAND
    # 本機部署常駐設定 CLI_MODEL_CODEX（pin）用於平時單模型驗證；以下階梯相關 case 都要在
    # 「未 pin」的前提下測（design D5：pin 非空會整個停用階梯），案 44 除外——它就是在測
    # pin 生效的那一分支。真正的機器原始值留到本節結尾才還原。
    council_arms.CLI_MODEL_CODEX = ""

    # 40.（空號）2026-09-19 review 已砍掉「拿常數跟自己比」的那條，2026-10-27 0.8.85
    # （refactor-python-side）把剩下的 `_parse_model_ladder("legacy:model")` 一起移除：
    # 讀該 env 的程式碼已整個退役，「舊值不改變路由」在結構上不可能，留斷言等於對不存在的
    # 機制做假綠宣稱。階梯字面值仍由下面第 48 條負責、實際派工由 48b 負責。

    # 41. _codex_argv 優先序（design D5，tasks 5.15）：pin 生效忽略傳入階梯 model/effort；
    # 未 pin 時該級自帶 effort 優先、未寫回退全域、兩者皆無不傳 --config。
    try:
        council_arms.CLI_MODEL_CODEX = "gpt-5.6-luna"
        council_arms.SLE_CODEX_REASONING_EFFORT = "xhigh"
        argv = council_arms._codex_argv("codex", model="gpt-5.6-terra", effort="high")
        assert argv[argv.index("--model") + 1] == "gpt-5.6-luna", "ladder argv：pin 非空時忽略傳入的階梯 model"
        assert argv[argv.index("--config") + 1] == 'model_reasoning_effort="xhigh"', \
            "ladder argv：pin 生效時 effort 用 SLE_CODEX_REASONING_EFFORT"
        council_arms.CLI_MODEL_CODEX = ""
        council_arms.SLE_CODEX_REASONING_EFFORT = ""
        argv2 = council_arms._codex_argv("codex", model="gpt-5.6-terra", effort="high")
        assert argv2[argv2.index("--model") + 1] == "gpt-5.6-terra", "ladder argv：無 pin 時用傳入的階梯 model"
        assert argv2[argv2.index("--config") + 1] == 'model_reasoning_effort="high"', \
            "ladder argv：無 pin 時該級自帶 effort 優先"
        council_arms.SLE_CODEX_REASONING_EFFORT = "xhigh"
        argv3 = council_arms._codex_argv("codex", model="gpt-5.6-terra", effort="")
        assert argv3[argv3.index("--config") + 1] == 'model_reasoning_effort="xhigh"', \
            "ladder argv：該級未寫 effort 時回退全域 SLE_CODEX_REASONING_EFFORT"
        council_arms.SLE_CODEX_REASONING_EFFORT = ""
        argv4 = council_arms._codex_argv("codex", model="gpt-5.6-terra", effort="")
        assert argv4[argv4.index("--config") + 1] == 'approval_policy="never"', \
            "ladder argv：兩者皆無時仍傳無害 --config 錨點（防 shim 插入 bug，見 §30）"
    finally:
        council_arms.CLI_MODEL_CODEX = ""  # 本節其餘 case 需要未 pin 的前提，真正原始值留到本節結尾還原
        council_arms.SLE_CODEX_REASONING_EFFORT = _orig_effort5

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
            result.token_usage = None  # 失敗級常無 token：必須原樣記 None，不補 0
        else:
            result.exit = 0
            result.verdict_text = "第二級成功、內容長度足夠通過長度閘門測試測試測試測試測試" * 2
            result.token_usage = {"input_tokens": 7, "output_tokens": 3}

    council_arms.MODEL_LADDER = [("model-a", "high"), ("model-b", "medium")]
    council_arms._run_codex_json = _fake_ladder_switch
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_OK, f"5.2：第一級失敗換到第二級成功應整體 EXIT_OK，got {rc}"
            assert _call_log43 == ["model-a", "model-b"], f"5.2：應依序打 model-a 再 model-b，got {_call_log43}"
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            rec_last = json.loads(log_text.strip().splitlines()[-1])
            assert len(rec_last["rungs"]) == 2, f"5.21：log rec 應含兩級證據，got {len(rec_last['rungs'])}"
            assert rec_last["rungs"][0]["model"] == "model-a" and rec_last["rungs"][1]["model"] == "model-b", \
                "5.21：逐級證據矩陣應依序記錄兩級的 model"
            assert rec_last["model"] == "model-b" and rec_last["prompt_chars"] == 1 and rec_last.get("model_family"),                 "頂層 model／effort／prompt_chars：取終態那一級（耗時統計不必展開 rungs）"
            assert rec_last["rungs"][0]["token_usage"] is None and rec_last["rungs"][1]["token_usage"] == {"input_tokens": 7, "output_tokens": 3},                 "5.21b：每級 token_usage 逐級留痕（失敗級缺值保持 None、成功級有值）"
    finally:
        council_arms.MODEL_LADDER = _orig_ladder
        council_arms._run_codex_json = _orig_run_codex_json5
        council_arms.COMMAND = _orig_command5

    # 44. pin 生效時停用階梯（design D5，tasks 5.4）：只呼叫一次
    _seen_models44: list[str] = []

    def _fake_pin_check(prompt, cwd, result, model="", effort="", **kw):
        _seen_models44.append(model)
        result.exit = 0
        result.verdict_text = "pin 生效時只應派工一次、內容長度足夠通過門檻測試測試測試" * 2

    council_arms.CLI_MODEL_CODEX = "pinned-model"
    council_arms.MODEL_LADDER = [("model-a", "high"), ("model-b", "medium")]
    council_arms._run_codex_json = _fake_pin_check
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_OK, f"5.4：pin 生效時應正常成功，got {rc}"
            assert len(_seen_models44) == 1, f"5.4：pin 生效時只應呼叫一次（停用階梯），got {len(_seen_models44)}"
    finally:
        council_arms.CLI_MODEL_CODEX = ""  # 本節其餘 case 需要未 pin 的前提，真正原始值留到本節結尾還原
        council_arms.MODEL_LADDER = _orig_ladder
        council_arms._run_codex_json = _orig_run_codex_json5
        council_arms.COMMAND = _orig_command5

    # 45. 階梯沒有時間預算（2026-09-29 翻轉原 tasks 5.5 的預算守衛）：前面的級跑再久，
    # 失敗後下一級都一定開跑，不會出現 budget_exhausted／LADDER-BUDGET 跳級。
    _calls45: list[str] = []

    def _fake_slow_fail45(prompt, cwd, result, model="", effort="", **kw):
        _calls45.append(model)
        time.sleep(0.3)
        result.exit = 1
        result.raw_stdout = ""
        result.verdict_text = ""

    council_arms.MODEL_LADDER = [("model-a", "high"), ("model-b", "medium"), ("model-c", "low")]
    council_arms._run_codex_json = _fake_slow_fail45
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.COMMAND = "review"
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
        council_arms.MODEL_LADDER = _orig_ladder
        council_arms._run_codex_json = _orig_run_codex_json5
        council_arms.COMMAND = _orig_command5

    # 46. 健康探針只在階梯耗盡後跑一次（design D6，tasks 5.6）
    _probe_calls46 = [0]

    def _fake_probe46(arm):
        _probe_calls46[0] += 1
        return "[HEALTH-PROBE:test]"

    def _fake_always_fail46(prompt, cwd, result, model="", effort="", **kw):
        result.exit = 1
        result.raw_stdout = ""
        result.verdict_text = ""

    council_arms._run_health_probe = _fake_probe46
    council_arms.MODEL_LADDER = [("model-a", "high"), ("model-b", "medium")]
    council_arms._run_codex_json = _fake_always_fail46
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.COMMAND = "review"
            run_arm("codex", "p", Path(td))
            assert _probe_calls46[0] == 1, f"5.6：探針只應在階梯耗盡後跑一次，got {_probe_calls46[0]}"
    finally:
        council_arms._run_health_probe = _orig_probe_fn
        council_arms.MODEL_LADDER = _orig_ladder
        council_arms._run_codex_json = _orig_run_codex_json5
        council_arms.COMMAND = _orig_command5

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

    council_arms._preflight_arm = _fake_preflight_ok
    council_shared.ROUTE_SSOT = "dummy-route-ssot"
    council_arms.MODEL_LADDER = [("model-a", "high"), ("model-b", "medium"), ("model-c", "low")]
    council_arms._run_codex_json = _fake_fail_all47
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            council_arms.COMMAND = "review"
            run_arm("codex", "p", Path(td), enforce_recovery=True)
            assert _preflight_calls47[0] == 1, f"5.19：preflight 應只呼叫一次（迴圈外），got {_preflight_calls47[0]}"
    finally:
        council_arms._preflight_arm = _orig_preflight_fn
        council_shared.ROUTE_SSOT = _orig_route_ssot
        council_arms.MODEL_LADDER = _orig_ladder
        council_arms._run_codex_json = _orig_run_codex_json5
        council_arms.COMMAND = _orig_command5

    # 48. 自動路由紅線：內建階梯依 tier 固定（normal＝Terra(6.1)/high → Luna/max），manifest 不得塞模型名。
    _model_name_pattern = re.compile(r"gpt-(5\.6|6(\.1)?)-(luna|terra|sol)\b|gemini-[0-9]|(?<![a-z])(?:argon|hydrogen|neon|flash|opus|sonnet)(?![a-z])", re.I)  # 用英文字母邊界：\b 遇到緊鄰的漢字會失效
    _repo_root = Path(__file__).resolve().parent.parent
    _council_text = (_repo_root / "scripts" / "council.py").read_text(encoding="utf-8")
    _self_check_start = _council_text.index("def _self_check")
    _module_level_src = _council_text[:_self_check_start]
    # 2026-10-26 拆檔後，階梯與 argv 全搬到 council_arms.py：只讀入口等於什么都沒驗
    # （實測：把 gpt-5.6-sol 塞進 arms，下面那條照綠）。路由紅線要讀真正放路由的那個檔。
    _arms_text = (_repo_root / "scripts" / "council_arms.py").read_text(encoding="utf-8")
    # design D3a 第三段：常數也可能落在共用模組（ROUTE_SSOT 那類），只掃入口＋arms 會留一個
    # 沒人看的落點。council_shared.py 目前不含模型名（實測 grep 0 命中），掃它是免費的。
    _shared_text = (_repo_root / "scripts" / "council_shared.py").read_text(encoding="utf-8")
    # 模型值的權威是 sle_policy_defaults.json（council.models）；這裡只守結構不變量（備援必須是另一個模型——2026-08-06 假熔斷教訓），不複製值
    for _name, _lad in [("default", DEFAULT_MODEL_LADDER)] + [(k, v["codex_ladder"]) for k, v in council_arms.TIERS.items() if v["codex_ladder"]]:
        assert len(_lad) >= 2 and len({m for m, _ in _lad}) == len(_lad) and all(m and e for m, e in _lad), f"5.22：{_name} 階梯至少兩級、各級不同模型、都有 effort"
    # 使用者定案的硬規則（與值無關的獨立約束）：Sol 只給 hard；已公告下架的模型不得出現在政策裡
    _all = [(k, m) for k, v in council_arms.TIERS.items() for m, _ in (v["codex_ladder"] or [])] + [(k, v["gemini"]) for k, v in council_arms.TIERS.items()]
    assert not [x for x in _all if "sol" in x[1] and x[0] != "hard"], "5.22b：Sol 只能出現在 hard"
    assert not [x for x in _all if any(d in x[1] for d in ("gemini-3.8-flash", "argon"))], "5.22c：已下架模型（3.8 flash／argon）不得出現在政策"
    # 兩級都具名：SLE 呼叫的 codex 臂不再沿用 ~/.codex/config.toml 的模型與 effort。
    assert council_arms._codex_argv("codex", model="gpt-6-luna", effort="xhigh").count("--model") == 1, \
        "5.22：階梯 SHALL 顯式指定模型"
    # 三段都要掃（design D3a）：入口只取檔頭（self-check 區本身就含 "gpt-5.6-sol" 這個字串，
    # 掃全檔會自己咬自己），另外兩檔掃全文。
    assert ("gpt-5.6-sol" not in _module_level_src
            and "gpt-5.6-sol" not in _arms_text
            and "gpt-5.6-sol" not in _shared_text), \
        "5.22：自動路由（入口檔頭、council_arms.py、council_shared.py）不得含舊一代 Sol（2026-11-07 起 hard 允許 6.1 代 Sol）"

    # 20h. claude 臂的 spawn／auth／plugin 三項由 --live-arm 探針覆蓋（花錢、需顯式開關，不自動跑）。
    # 離線這幾條只驗「探針在、旗標有宣告、旗標有接到分派、只有那一條路進得去」；
    # 真證據要人顯式喊 --live-arm。needle 一律串接：本檔到處含這些字串，直接寫會把自己算進去
    # （2026-10-25 突變測試實測：不串接時「探針被刪掉」與「旗標被摘掉」兩種破壞都照綠）。
    _probe_def = "def _live_arm_probe" + "(cwd: Path) -> int:"
    _probe_call = "_live_arm_probe" + "("
    _flag_decl = 'ap.add_argument("' + '--live-arm"'
    # 拆檔後探針本體在 council_arms.py、呼叫端留在入口的 main()：def 去 arms 找，
    # 分派在入口找，兩邊各一處。少任何一邊都照紅（原本兩處都在同一檔，==2 那條）。
    # 用「行首」而不是「子字串」判定探針 def：整段註解掉的探針，那些行仍**含** def 那整段文字
    # （`# def ...` 也含 `def ...` 這個子字串），子字串檢查會放過「函式被註解掉、字串還在」這種
    # 破壞。兩側都實測過（2026-10-27，證據檔在 C:/sle_speace 的 change 目錄）：把斷言退回子字串版
    # 再註解掉探針 → 照綠 exit 0（negctl-4.1c.txt），改成數行首後同一突變變紅（mutate-4.4e.txt 的 M6）。
    _probe_defs = [ln for ln in _arms_text.splitlines() if ln.lstrip().startswith(_probe_def)]
    assert len(_probe_defs) == 1, \
        "20h：--live-arm 探針 def 應在 council_arms.py 恰好一處，被註解掉或搬丟都算紅，" \
        f"got {len(_probe_defs)}"
    assert _flag_decl in _council_text, "20h：--live-arm 沒在 argparse 宣告，探針變成死碼"
    assert "if a.live_" + "arm:" in _council_text, "20h：旗標沒接到分派，喊了也不會跑"
    assert _arms_text.count(_probe_call) == 1 and _council_text.count(_probe_call) == 1, \
        f"20h：探針應是 arms 一處 def、入口一處呼叫，" \
        f"got arms={_arms_text.count(_probe_call)} 入口={_council_text.count(_probe_call)}"
    _sc_only = _council_text[_self_check_start:_council_text.index("def main(")]  # self-check 本體，不含 main
    assert _probe_call not in _sc_only, \
        "20h：self-check 裡出現了探針呼叫——離線跑 --self-check 會偷偷花錢"

    # 48b. 行為測試（review M-3）：上面幾條只比對常數，擋不住「run_arm 忘了把第一級傳下去」
    # 這種回歸——那正是 2026-08-22～09-19 之間實際發生過的事。這條**不覆寫 MODEL_LADDER**，
    # 用真正的預設值跑一次 run_arm，斷言第一級確實派出 Terra(6.1)/high。
    _seen_48b: list[tuple[str, str]] = []

    def _fake_48b(prompt, cwd, result, model="", effort="", **kw):
        _seen_48b.append((model, effort))
        result.exit = 0
        result.verdict_text = "預設階梯第一級行為測試、內容長度足夠通過長度閘門測試測試" * 2

    _orig_ladder_48b = council_arms.MODEL_LADDER
    _orig_run_48b = council_arms._run_codex_json
    _orig_command_48b = council_arms.COMMAND
    council_arms.MODEL_LADDER = list(DEFAULT_MODEL_LADDER)
    council_arms._run_codex_json = _fake_48b
    try:
        with tempfile.TemporaryDirectory() as td:
            council_arms.COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_OK, f"48b：預設階梯第一級成功應 EXIT_OK，got {rc}"
            assert _seen_48b == [council_arms.DEFAULT_MODEL_LADDER[0]], \
                f"48b：未 pin 時 run_arm 第一級 SHALL 派出預設階梯首級，got {_seen_48b}"
    finally:
        council_arms.MODEL_LADDER = _orig_ladder_48b
        council_arms._run_codex_json = _orig_run_48b
        council_arms.COMMAND = _orig_command_48b
    for _manifest_rel in (
        ".claude-plugin/plugin.json", ".codex-plugin/plugin.json",
        "plugin.json", ".claude-plugin/marketplace.json",
    ):
        _manifest_path = _repo_root / _manifest_rel
        if _manifest_path.exists():
            _manifest_text = _manifest_path.read_text(encoding="utf-8")
            assert not _model_name_pattern.search(_manifest_text), f"5.22：{_manifest_rel} MUST NOT 含具體模型名"

    # 49-52. 分類鏈修復的正向驗證（design D2a／tasks 5.12）：MUST NOT fake _run_one，
    # 改 fake 更底層的 _run_codex_json，讓真正的 _run_one（含設 in_flight 那段）被執行到。
    council_arms.MODEL_LADDER = []  # 這四條驗證分類鏈本身、非階梯，確保只跑一級

    # 49.（原 muse 逾時保全：總時長上限 2026-09-29 移除後不再有逾時，整條刪除）
    # 50. 非零退出且 verdict 非空、非 muse → weak，而非 PAUSE
    def _fake_50(prompt, cwd, result, model="", effort="", **kw):
        result.exit = 1
        result.raw_stdout = "有雜訊但仍有 verdict"
        result.verdict_text = "非零退出但確實有內容的 verdict、應歸類 weak 而非未分類 PAUSE" * 2

    council_arms._run_codex_json = _fake_50
    try:
        with tempfile.TemporaryDirectory() as td:
            council_arms.COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_WEAK, f"5.12②：非零退出+verdict非空+非muse 應 weak，got {rc}"
    finally:
        council_arms.COMMAND = _orig_command5

    # 51. 連續 rate-limit → dispatch 發生 2 次且回 exit 6（修復前實跑為 1 次、exit 8）
    _call51 = [0]

    def _fake_51(prompt, cwd, result, model="", effort="", **kw):
        _call51[0] += 1
        result.exit = 1
        result.raw_stdout = ""
        result.raw_stderr = "Rate limit exceeded for org-xxx"
        result.verdict_text = ""

    council_arms._run_codex_json = _fake_51
    _orig_sleep3 = time.sleep
    time.sleep = lambda _s: None  # type: ignore[assignment]
    try:
        with tempfile.TemporaryDirectory() as td:
            council_arms.COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_RATE_LIMIT, f"5.12③：連續 rate-limit 應 exit=6，got {rc}"
            assert _call51[0] == 2, f"5.12③：應 dispatch 2 次（原始+重試），got {_call51[0]}"
    finally:
        time.sleep = _orig_sleep3  # type: ignore[assignment]
        council_arms.COMMAND = _orig_command5

    # 52. 非零退出、原始 stdout 為空或只有空白、無 turn.failed 與哨兵、verdict 空 → transport_fail
    def _fake_52(prompt, cwd, result, model="", effort="", **kw):
        result.exit = 1
        result.raw_stdout = "   \n\t "
        result.raw_stderr = "connection reset"
        result.verdict_text = ""

    council_arms._run_codex_json = _fake_52
    try:
        with tempfile.TemporaryDirectory() as td:
            council_arms.COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_UNAVAILABLE, f"5.12④：無 stdout 無 verdict 非零退出應 transport_fail(3)，got {rc}"
    finally:
        council_arms.COMMAND = _orig_command5
        council_arms.MODEL_LADDER = _orig_ladder
        council_arms._run_codex_json = _orig_run_codex_json5
        council_arms.CLI_MODEL_CODEX = _orig_pin5  # 本節結尾還原機器真正的 pin 設定

    # 5.6c-5.20（本機部署常駐 CLI_MODEL_CODEX pin 會整個停用階梯，design D5）：以下六條
    # 新案例多數要測未 pin 前提下的階梯行為，比照上一節做法先清 pin、於本節最末統一還原。
    council_arms.CLI_MODEL_CODEX = ""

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

    council_arms.MODEL_LADDER = []
    council_arms._run_codex_json = _fake_5_6c
    try:
        with tempfile.TemporaryDirectory() as td:
            council_arms.COMMAND = "muse"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_UNAVAILABLE, f"5.6c：turn_failed+非空 verdict+muse 應 EXIT_UNAVAILABLE，got {rc}"
    finally:
        council_arms.COMMAND = _orig_command5
        council_arms.MODEL_LADDER = _orig_ladder
        council_arms._run_codex_json = _orig_run_codex_json5

    # 5.13：add-codex-model-ladder task 5.13 — 跨臂回歸：`_run_rung` 抽取後 gemini／claude
    # 臂行為不變（這兩臂不套用 model ladder，仍走既有單級路徑）：正常成功 → EXIT_OK。
    # （原 (b) 逾時+muse 保全已隨總時長上限移除。）`_run_gemini` 已在函式開頭宣告過 global。
    _orig_run_gemini5_13 = council_arms._run_gemini

    def _fake_gemini_ok_5_13(prompt, cwd, result, **kw):
        result.exit = 0
        result.verdict_text = "gemini 臂單級成功、內容長度足夠通過長度閘門測試測試測試" * 2

    council_arms._run_gemini = _fake_gemini_ok_5_13
    try:
        with tempfile.TemporaryDirectory() as td:
            council_arms.COMMAND = "review"
            rc = run_arm("gemini", "p", Path(td))
            assert rc == EXIT_OK, f"5.13(a)：gemini 臂正常成功應 EXIT_OK，got {rc}"
    finally:
        council_arms._run_gemini = _orig_run_gemini5_13
        council_arms.COMMAND = _orig_command5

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

    council_arms.MODEL_LADDER = [("modelA", "low"), ("modelB", "medium")]
    council_arms._run_codex_json = _fake_5_14
    _orig_sleep_5_14 = time.sleep
    time.sleep = lambda _s: None  # type: ignore[assignment]
    try:
        with tempfile.TemporaryDirectory() as td:
            council_arms.COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_OK, f"5.14：級內重試後換級成功應 EXIT_OK，got {rc}"
            assert _call_count_5_14[0] == 3, \
                f"5.14：應恰好 3 次派工（第一級初次+級內重試+第二級），got {_call_count_5_14[0]}"
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            rec_last = json.loads(log_text.strip().splitlines()[-1])
            assert len(rec_last["rungs"]) == 2, f"5.14：應進到第二級，got rungs={rec_last['rungs']}"
    finally:
        time.sleep = _orig_sleep_5_14  # type: ignore[assignment]
        council_arms.MODEL_LADDER = _orig_ladder
        council_arms._run_codex_json = _orig_run_codex_json5
        council_arms.COMMAND = _orig_command5

    # 5.17：add-codex-model-ladder task 5.17 — Headroom preflight/repair 覆蓋（原本零覆蓋）。
    # `_preflight_arm`／`_repair_headroom` 已存在於模組內（見上方函式定義，非本 case 新增），
    # 用 monkeypatch `_run_capture` 驗證（不起真 PowerShell）。fix-council-preflight-hang：
    # 原本 patch 的是 `subprocess.run`，preflight/repair 改走 `_run_capture` 後必須跟著換
    # 目標，否則這四格會因為「沒人呼叫 subprocess.run」而假綠、實際零覆蓋。
    _orig_run_capture_5_17 = council_arms._run_capture

    # ① ROUTE_SSOT 未設定 → main() 會把 enforce_recovery 設為 False（`bool(ROUTE_SSOT)`），
    # run_arm 完全不碰 preflight／_run_capture，派工行為不受影響。
    _calls_5_17a = [0]

    def _counting_run_5_17a(*a, **kw):
        _calls_5_17a[0] += 1
        raise AssertionError("5.17①：不該呼叫 _run_capture")

    def _fake_ok_5_17a(prompt, cwd, result, model="", effort="", **kw):
        result.exit = 0
        result.verdict_text = "未設 ROUTE_SSOT 時派工正常成功、內容長度足夠測試測試測試測試" * 2

    council_arms._run_capture = _counting_run_5_17a
    council_arms.MODEL_LADDER = []
    council_shared.ROUTE_SSOT = ""
    council_arms._run_codex_json = _fake_ok_5_17a
    try:
        with tempfile.TemporaryDirectory() as td:
            council_arms.COMMAND = "review"
            rc = run_arm("codex", "p", Path(td), enforce_recovery=bool(council_shared.ROUTE_SSOT))
            assert rc == EXIT_OK, f"5.17①：未設 ROUTE_SSOT 時派工應正常成功，got {rc}"
            assert _calls_5_17a[0] == 0, f"5.17①：未設 ROUTE_SSOT 完全不該呼叫 _run_capture，got {_calls_5_17a[0]} 次"
    finally:
        council_arms._run_capture = _orig_run_capture_5_17
        council_arms.MODEL_LADDER = _orig_ladder
        council_arms._run_codex_json = _orig_run_codex_json5
        council_arms.COMMAND = _orig_command5
        council_shared.ROUTE_SSOT = _orig_route_ssot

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

        council_arms._run_capture = _run_5_17b
        council_shared.ROUTE_SSOT = str(_fake_route_5_17)
        council_arms.MODEL_LADDER = []
        council_arms._run_codex_json = _fake_ok_after_preflight_5_17
        try:
            with tempfile.TemporaryDirectory() as td:
                council_arms.COMMAND = "review"
                rc = run_arm("codex", "p", Path(td), enforce_recovery=True)
                assert rc == EXIT_OK, f"5.17②：健康預檢後應正常派工成功，got {rc}"
                assert not any("Repair" in c for c in _calls_5_17b), "5.17②：健康時不應再呼叫修復"
                assert len(_calls_5_17b) == 1, f"5.17②：只該呼叫一次 preflight probe，got {len(_calls_5_17b)}"
        finally:
            council_arms._run_capture = _orig_run_capture_5_17
            council_arms.MODEL_LADDER = _orig_ladder
            council_arms._run_codex_json = _orig_run_codex_json5
            council_arms.COMMAND = _orig_command5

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

        council_arms._run_capture = _run_5_17c
        council_shared.ROUTE_SSOT = str(_fake_route_5_17)
        council_arms.MODEL_LADDER = []
        council_arms._run_codex_json = _fake_should_not_dispatch_5_17
        try:
            with tempfile.TemporaryDirectory() as td:
                council_arms.COMMAND = "review"
                rc = run_arm("codex", "p", Path(td), enforce_recovery=True)
                assert rc == EXIT_PAUSE, f"5.17③：修復後重驗仍不健康應回 EXIT_PAUSE，got {rc}"
                repair_calls = [c for c in _calls_5_17c if "Repair" in c]
                assert len(repair_calls) == 1, \
                    f"5.17③：修復呼叫次數應恰好 1 次（不可無限重試），got {len(repair_calls)}"
        finally:
            council_arms._run_capture = _orig_run_capture_5_17
            council_arms.MODEL_LADDER = _orig_ladder
            council_arms._run_codex_json = _orig_run_codex_json5
            council_arms.COMMAND = _orig_command5

    council_shared.ROUTE_SSOT = _orig_route_ssot

    # ⑤ council.py 只消費 SSOT 回傳的結構化結果、不自行重新判斷 port 健康：整個模組
    # 只有一處把探針結果轉成布林（`_preflight_arm` 內、依 `evidence.get("status")`），
    # 沒有第二條獨立的 port-check 邏輯。用既有 `_council_text`（case 48 讀入）grep 對照。
    # 拆檔後 `_preflight_arm`（唯一那一處）住在 council_arms.py，兩邊一起數才不會數到 0 變假紅、
    # 也不會因為入口乾淨就放過「入口又長出第二條 port 判斷」這種回歸。council_shared.py 一起數
    # （現況 0 命中，免費）：常數與共用工具住那邊，第二條 port 判斷也可能從那邊長出來。
    _healthy_flag_count = len(re.findall(r"healthy\s*=",
                                         _council_text + _arms_text + _shared_text))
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

    council_arms._run_capture = _run_5_17d
    council_shared.ROUTE_SSOT = str(_fake_route_5_17)
    council_arms.MODEL_LADDER = []
    council_arms._run_codex_json = _fake_no_dispatch_5_17d
    try:
        with tempfile.TemporaryDirectory() as td:
            council_arms.COMMAND = "review"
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
        council_arms._run_capture = _orig_run_capture_5_17
        council_shared.ROUTE_SSOT = _orig_route_ssot
        council_arms.MODEL_LADDER = _orig_ladder
        council_arms._run_codex_json = _orig_run_codex_json5
        council_arms.COMMAND = _orig_command5

    # 5.17⑤：refactor-python-side task 7.3 — 「route SSOT 設了但值不可用」這條分支以前零覆蓋。
    # 主 spec 舊 Scenario 把它算進「未設定＝不執行預檢」，程式卻走預檢失敗回 exit 8；兩邊只能
    # 有一個對，本案例把**程式這邊**的行為固化（spec 已照此改寫）。四件事一起斷言：exit code、
    # 有沒有派工、log 裡的 reason、以及「設了但壞掉」≠「完全沒設」（後者由 5.17② 覆蓋）。
    # 只靠讀程式確認不視為已覆蓋——該分支此前正是「讀起來對、其實沒人驗過」的那種。
    calls_5_17e = []

    def _fake_should_not_dispatch_5_17e(prompt, cwd, result, model="", effort="", **kw):
        # 不 raise：讓它成功派工並留下足供長度閘門的內容。原因：raise 會被 dispatcher 收成
        # phase=PAUSE、exit 8，把「有派工」這個事實蓋掉，紅的時候看不出是哪一個政策被改壞。
        calls_5_17e.append(prompt)
        result.exit = 0
        result.verdict_text = "不該走到這裡；走到代表 route SSOT 壞掉卻被當成沒設定" * 3

    council_shared.ROUTE_SSOT = "relative/nope-does-not-exist.json"  # 非空、但不是存在的絕對路徑
    council_arms.MODEL_LADDER = []
    council_arms._run_codex_json = _fake_should_not_dispatch_5_17e
    try:
        with tempfile.TemporaryDirectory() as td:
            council_arms.COMMAND = "review"
            rc = run_arm("codex", "p", Path(td), enforce_recovery=bool(council_shared.ROUTE_SSOT))
            # 斷言順序：先查「有沒有派工」——政策被翻成「壞值視同未設定」時要紅在這條，而不是
            # 紅在後面讀 log 的條目（mutate_74 第一輪實測：三條突變全紅在 reason 那條，
            # 前面的斷言等於沒驗）。
            assert not calls_5_17e, \
                f"5.17⑤：route SSOT 值不可用時不該派工（把它當成未設定是錯的），實測派工 {len(calls_5_17e)} 次"
            assert rc == EXIT_PAUSE, f"5.17⑤：route SSOT 值不可用應回 EXIT_PAUSE，got {rc}"
            log_path_5_17e = Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl"
            log_text_5_17e = log_path_5_17e.read_text(encoding="utf-8") if log_path_5_17e.exists() else ""
            assert "route_ssot_missing_or_invalid" in log_text_5_17e, \
                f"5.17⑤：log 應記下 reason=route_ssot_missing_or_invalid，got {log_text_5_17e[-400:]!r}"
    finally:
        council_shared.ROUTE_SSOT = _orig_route_ssot
        council_arms.MODEL_LADDER = _orig_ladder
        council_arms._run_codex_json = _orig_run_codex_json5
        council_arms.COMMAND = _orig_command5

    # 5.19b：add-codex-model-ladder task 5.19b — stdin.write 失敗（BrokenPipeError）情境：
    # 真正的 `_run_codex_json`（見 663-677 行）在 stdin 寫失敗時轉成 `_ArmUnavailable`、
    # MUST NOT 設 phase="PAUSE"（那是「換模型也沒用」的語意，stdin 寫不進去恰好相反、
    # 最該換下一級試）。① 單級：轉換後應是 EXIT_UNAVAILABLE、phase 不可為 PAUSE。
    # ② 兩級：應換到下一級並在下一級成功。
    def _fake_5_19b_single(prompt, cwd, result, model="", effort="", **kw):
        raise _ArmUnavailable("codex stdin write 失敗（BrokenPipeError）")

    council_arms.MODEL_LADDER = []
    council_arms._run_codex_json = _fake_5_19b_single
    try:
        with tempfile.TemporaryDirectory() as td:
            council_arms.COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_UNAVAILABLE, f"5.19b①：BrokenPipeError 應轉成 EXIT_UNAVAILABLE，got {rc}"
            log_text = (Path(td) / ".rsx" / "run" / "council" / "log.codex.jsonl").read_text(encoding="utf-8")
            rec_last = json.loads(log_text.strip().splitlines()[-1])
            assert rec_last["phase"] != "PAUSE", \
                f"5.19b①：BrokenPipeError 轉換後不可標成 phase=PAUSE，got {rec_last['phase']!r}"
    finally:
        council_arms.MODEL_LADDER = _orig_ladder
        council_arms._run_codex_json = _orig_run_codex_json5
        council_arms.COMMAND = _orig_command5

    _call_log_5_19b: list[str] = []

    def _fake_5_19b_switch(prompt, cwd, result, model="", effort="", **kw):
        _call_log_5_19b.append(model)
        if model == "modelA":
            raise _ArmUnavailable("codex stdin write 失敗（BrokenPipeError）")
        result.exit = 0
        result.verdict_text = "第二級成功、內容長度足夠通過長度閘門測試測試測試測試" * 2

    council_arms.MODEL_LADDER = [("modelA", "low"), ("modelB", "medium")]
    council_arms._run_codex_json = _fake_5_19b_switch
    try:
        with tempfile.TemporaryDirectory() as td:
            council_arms.COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_OK, f"5.19b②：BrokenPipeError 換級後成功應 EXIT_OK，got {rc}"
            assert _call_log_5_19b == ["modelA", "modelB"], \
                f"5.19b②：應依序打 modelA 再 modelB，got {_call_log_5_19b}"
    finally:
        council_arms.MODEL_LADDER = _orig_ladder
        council_arms._run_codex_json = _orig_run_codex_json5
        council_arms.COMMAND = _orig_command5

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

    council_arms.MODEL_LADDER = [("modelA", "low"), ("modelB", "medium")]
    council_arms._run_codex_json = _fake_5_20
    try:
        with tempfile.TemporaryDirectory() as td:
            council_arms.COMMAND = "review"
            rc = run_arm("codex", "p", Path(td))
            assert rc == EXIT_OK, f"5.20：兩級跑完成功應 EXIT_OK，got {rc}"
            live_text = (Path(td) / ".rsx" / "run" / "council" / "live.codex.log").read_text(encoding="utf-8")
            assert "RUNG1-OUTPUT-MARKER" in live_text, "5.20：live log 應保留第一級輸出"
            assert "RUNG2-OUTPUT-MARKER" in live_text, "5.20：live log 應保留第二級輸出（不覆蓋第一級）"
            assert re.search(r"rung switch:.*model=.*effort=", live_text), \
                "5.20：切級處應有一行含 model/effort 的分級標記"
    finally:
        council_arms.MODEL_LADDER = _orig_ladder
        council_arms._run_codex_json = _orig_run_codex_json5
        council_arms.COMMAND = _orig_command5
        council_arms.CLI_MODEL_CODEX = _orig_pin5  # 本節（5.6c-5.20）結尾還原機器真正的 pin 設定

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

    council_arms._run_codex_json = _fake_61
    _orig_sleep_61 = time.sleep
    time.sleep = lambda _s: None
    council_arms.MODEL_LADDER = [("model-a", "high"), ("model-b", "medium")]
    try:
        with tempfile.TemporaryDirectory() as td:
            council_arms.COMMAND = "review"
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
        council_arms.MODEL_LADDER = _orig_ladder
        council_arms._run_codex_json = _orig_run_codex_json5
        council_arms.COMMAND = _orig_command5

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
            "from council_arms import _ClaudeProcessLease\n"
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
    _orig_run_one_lifecycle = council_arms._run_one
    _orig_command_lifecycle = council_arms.COMMAND
    _orig_ladder_lifecycle = council_arms.MODEL_LADDER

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

    council_arms._run_one = _fake_reaped_idle
    try:
        with tempfile.TemporaryDirectory() as td:
            council_arms.COMMAND = "muse"
            council_arms.MODEL_LADDER = []
            rc = run_arm("claude", "p", Path(td))
            assert rc == EXIT_SILENT, f"64：claude 閒置中止應 exit 7，got {rc}"
            rec = json.loads((Path(td) / ".rsx" / "run" / "council" / "log.claude.jsonl").read_text(encoding="utf-8").strip().splitlines()[-1])
            assert rec["status"] == "silent", f"64：status 應為 silent，got {rec['status']!r}"
            assert rec["recovery"].get("cleanup") == "reaped", f"64：應保留 recovery.cleanup，got {rec['recovery']!r}"
    finally:
        council_arms._run_one = _fake_orphan_reap_failed
        try:
            with tempfile.TemporaryDirectory() as td:
                council_arms.COMMAND = "review"
                council_arms.MODEL_LADDER = []
                rc = run_arm("claude", "p", Path(td))
                assert rc == EXIT_PAUSE, f"65：orphan_reap_failed 應 PAUSE，got {rc}"
                rec = json.loads((Path(td) / ".rsx" / "run" / "council" / "log.claude.jsonl").read_text(encoding="utf-8").strip().splitlines()[-1])
                assert rec["status"] == "orphan_reap_failed", f"65：status 應明確，got {rec['status']!r}"
                assert rec["phase"] == "PAUSE", f"65：cleanup failure 不得 fallback，got phase={rec['phase']!r}"
        finally:
            council_arms._run_one = _orig_run_one_lifecycle
            council_arms.COMMAND = _orig_command_lifecycle
            council_arms.MODEL_LADDER = _orig_ladder_lifecycle

    # 66-78. harden-council-arm-binary-resolution + nested council guard。
    _orig_resolver_66 = council_arms._resolve_trusted_binary
    _orig_which_66 = shutil.which
    _orig_is_file_66 = Path.is_file
    Path.is_file = lambda _self: True
    shutil.which = lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AssertionError("66：已知候選命中時不應掃描 PATH")
    )
    try:
        candidate_66 = council_arms._known_binary_candidates("codex")[0]
        assert council_arms._resolve_trusted_binary("codex") == str(candidate_66), "66：應直接命中已知 shim"
    finally:
        Path.is_file = _orig_is_file_66
        shutil.which = _orig_which_66
        council_arms._resolve_trusted_binary = _orig_resolver_66

    _orig_os_name_67 = os.name
    _orig_pathsep_67 = os.pathsep
    _orig_known_67 = council_arms._known_binary_candidates
    _orig_which_67 = shutil.which
    calls_67: list[tuple[str, str | None]] = []
    council_arms._known_binary_candidates = lambda _name: []
    shutil.which = lambda name, path=None: (calls_67.append((name, path)) or None)
    os.name = "nt"
    os.pathsep = ";"
    try:
        assert council_arms._resolve_trusted_binary("claude", r"\\server\share;C:\safe;relative") is None, "67：找不到候選應回傳 None"
        assert calls_67 == [("claude", r"C:\safe")], f"67：PATH 應只傳合法本機項目，got {calls_67}"
    finally:
        os.name = _orig_os_name_67
        os.pathsep = _orig_pathsep_67
        council_arms._known_binary_candidates = _orig_known_67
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
        assert council_arms._known_binary_candidates("unknown-arm") == [], "69：未知名稱不應產生候選"
        assert council_arms._resolve_trusted_binary("unknown-arm", r"C:\safe") is None
        assert calls_69 == [("unknown-arm", r"C:\safe")], "69：未知名稱仍應走有限 PATH fallback"
    finally:
        shutil.which = _orig_which_69
        os.name = _orig_os_name_69
        os.pathsep = _orig_pathsep_69

    _orig_resolver_70 = council_arms._resolve_trusted_binary
    council_arms._resolve_trusted_binary = lambda name, env_path=None: "FAKE_PWSH" if name == "pwsh" else _orig_resolver_70(name, env_path)
    try:
        with tempfile.TemporaryDirectory() as td:
            route_70 = Path(td) / "route.ps1"
            route_70.write_text("# test", encoding="utf-8")
            assert _route_command(route_70, "Get-HeadroomPortStatus", 18787)[0] == "FAKE_PWSH", "70：route 應使用 resolver"
    finally:
        council_arms._resolve_trusted_binary = _orig_resolver_70
    _orig_resolver_70b = council_arms._resolve_trusted_binary
    # fix-council-preflight-hang：spawn-guard 的 patch 目標跟著 preflight 換成 `_run_capture`，
    # 否則這道保護會靜默失效（preflight 已不再直接呼叫 `subprocess.run`）。
    _orig_run_capture_70 = council_arms._run_capture
    council_arms._resolve_trusted_binary = lambda name, env_path=None: None if name == "pwsh" else _orig_resolver_70b(name, env_path)
    council_arms._run_capture = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("70：pwsh 缺失時不應 spawn"))
    _orig_route_ssot_70 = council_shared.ROUTE_SSOT
    try:
        with tempfile.TemporaryDirectory() as td:
            route_70 = Path(td) / "route.ps1"
            route_70.write_text("# test", encoding="utf-8")
            council_shared.ROUTE_SSOT = str(route_70)
            r_70 = _ArmResult()
            assert not council_arms._preflight_arm("codex", Path(td), r_70) and r_70.phase == "PAUSE", "70：pwsh 缺失應 PAUSE"
            assert r_70.recovery.get("reason") == "pwsh_not_found", "70：應記錄 pwsh_not_found"
    finally:
        council_shared.ROUTE_SSOT = _orig_route_ssot_70
        council_arms._run_capture = _orig_run_capture_70
        council_arms._resolve_trusted_binary = _orig_resolver_70b

    # 70a：2026-10-13 — 修復逾時（pwsh 被砍）但 proxy 已起來，複檢健康就放行；仍不健康則 PAUSE，
    # 且 stderr 訊息要點名失敗步驟與下一步指令。
    _orig_resolver_70a, _orig_run_capture_70a, _orig_route_ssot_70a = council_arms._resolve_trusted_binary, council_arms._run_capture, council_shared.ROUTE_SSOT
    council_arms._resolve_trusted_binary = lambda name, env_path=None: "FAKE_PWSH" if name == "pwsh" else _orig_resolver_70a(name, env_path)
    try:
        with tempfile.TemporaryDirectory() as td:
            route_70a = Path(td) / "route.ps1"
            route_70a.write_text("# test", encoding="utf-8")
            council_shared.ROUTE_SSOT = str(route_70a)
            for recheck_ok in (True, False):
                probes = iter(['{"status":"repairable","listener":false}',
                               '{"status":"ok"}' if recheck_ok else '{"status":"repairable","listener":false}'])

                def _fake_cap_70a(command, *_a, **_k):
                    if "Invoke-HeadroomPortRepair" in command[-1]:
                        raise subprocess.TimeoutExpired(command, 90)
                    return 0, next(probes), "", 1
                council_arms._run_capture = _fake_cap_70a
                r_70a = _ArmResult()
                got = council_arms._preflight_arm("codex", Path(td), r_70a)
                assert got is recheck_ok, f"70a：recheck_ok={recheck_ok} 應回 {recheck_ok}"
                if not recheck_ok:
                    assert r_70a.phase == "PAUSE", "70a：複檢仍壞應 PAUSE"
                    msg = _preflight_pause_message("codex", r_70a.recovery)
                    assert "失敗步驟=repair" in msg and "TimeoutExpired" in msg and "Invoke-HeadroomPortRepair -Port 18788" in msg, msg
    finally:
        council_shared.ROUTE_SSOT, council_arms._run_capture, council_arms._resolve_trusted_binary = _orig_route_ssot_70a, _orig_run_capture_70a, _orig_resolver_70a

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
            f"subprocess.run([sys.executable, r'{_fx_70b}'], capture_output=True, timeout=1)\n",
            encoding="utf-8",
        )

        # ①-a 對照組：舊實作在此 fixture 下**必須**卡住。若它 8 秒內就返回，代表 fixture 沒有
        #      命中觸發條件，這格等於沒測到東西——直接把測試判失敗，不要靜靜地假綠。
        _ctl_70b = subprocess.Popen(
            [sys.executable, str(_old_70b)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
        )
        try:
            _ctl_70b.wait(timeout=3)  # 舊實作 timeout=1：fixture 失效時約 1s 返回；真卡住則永遠不返回，等 3s 已有 2s 餘裕
            raise AssertionError(
                "70b①-a：fixture 失效——舊 subprocess.run(capture_output,timeout=2) 竟在 3s 內返回，"
                "代表沒造出繼承 handle 的孫程序，本格測不到迴歸"
            )
        except subprocess.TimeoutExpired:
            _ctl_70b.kill(); _ctl_70b.wait()  # fixture 有效（舊實作確實卡住）

        # ①-b 實驗組：同一個 fixture，新實作必須在設定秒數附近返回。
        _capture_temp_70b = Path(tempfile.gettempdir())
        _orig_gettempdir_capture_70b = tempfile.gettempdir
        tempfile.gettempdir = lambda: str(_capture_temp_70b)  # type: ignore[assignment]
        _t0_70b = time.monotonic()
        try:
            council_arms._run_capture([sys.executable, str(_fx_70b)], timeout=1)
            raise AssertionError("70b①-b：逾時應拋 TimeoutExpired")
        except subprocess.TimeoutExpired:
            pass
        finally:
            tempfile.gettempdir = _orig_gettempdir_capture_70b  # type: ignore[assignment]
        _elapsed_70b = time.monotonic() - _t0_70b
        assert _elapsed_70b < 8, \
            f"70b①-b：逾時應在秒級返回（無界 drain 的迴歸），got {_elapsed_70b:.1f}s"

    # ② 契約：回傳 4-tuple、pid 有值、universal-newlines 正規化（`\r\n` → `\n`）。

    _rc_70b, _out_70b, _err_70b, _pid_70b = council_arms._run_capture(
        # buffer.write：走 binary 避開 Windows text mode 把 `\n` 再轉成 `\r\n`（否則測的是
        # 子程序的換行行為、不是 `_run_capture` 的正規化）。
        [sys.executable, "-c", r"import sys; sys.stdout.buffer.write(b'a\r\nb\rc'); sys.stderr.buffer.write(b'e')"],
        timeout=30, encoding="utf-8", errors="strict",
    )
    assert (_rc_70b, _out_70b, _err_70b) == (0, "a\nb\nc", "e"), \
        f"70b②：contract 應為 (rc, 正規化 stdout, stderr)，got {(_rc_70b, _out_70b, _err_70b)!r}"
    assert isinstance(_pid_70b, int) and _pid_70b > 0, f"70b②：pid 應可供 receipt 記錄，got {_pid_70b!r}"
    if os.name == "nt":
        with council_arms._capture_dir() as _exclusive_capture_dir_70b:
            _capture_names_before_70b = set(_exclusive_capture_dir_70b.path.glob("sle-capture-*.tmp"))
            _exclusive_file_70b = _exclusive_capture_dir_70b.create_temporary_file()
            _exclusive_names_70b = list(
                set(_exclusive_capture_dir_70b.path.glob("sle-capture-*.tmp")) - _capture_names_before_70b
            )
            assert len(_exclusive_names_70b) == 1, "70b：Windows capture 必須建立一個具名 delete-on-close 檔案"
            _exclusive_path_70b = _exclusive_names_70b[0]
            for _open_flags_70b in (os.O_RDONLY, os.O_WRONLY | os.O_APPEND):
                try:
                    _competing_fd_70b = os.open(_exclusive_path_70b, _open_flags_70b)
                except OSError:
                    pass
                else:
                    os.close(_competing_fd_70b)
                    raise AssertionError("70b：Windows capture 開啟時必須拒絕其他程序 read/write open")
            try:
                os.unlink(_exclusive_path_70b)
            except OSError:
                pass
            else:
                raise AssertionError("70b：Windows capture 開啟時必須拒絕其他程序 delete")
            _exclusive_file_70b.close()
        assert not _exclusive_path_70b.exists(), "70b：Windows capture handle 關閉後 delete-on-close 必須移除檔案"

    _orig_popen_error_70b = subprocess.Popen

    def _raise_capture_popen_error_70b(*_args, **_kwargs):
        raise OSError("capture spawn fixture")

    subprocess.Popen = _raise_capture_popen_error_70b  # type: ignore[assignment]
    try:
        try:
            council_arms._run_capture([sys.executable, "-c", "pass"], timeout=2)
            raise AssertionError("70b：Popen OSError 必須向 caller 傳遞")
        except _ArmUnavailable as _capture_error_70b:
            raise AssertionError(f"70b：Popen OSError 不得包裝成 setup failure：{_capture_error_70b}")
        except OSError as _capture_error_70b:
            assert "capture spawn fixture" in str(_capture_error_70b), \
                f"70b：Popen OSError 訊息需原樣保留：{_capture_error_70b}"
    finally:
        subprocess.Popen = _orig_popen_error_70b  # type: ignore[assignment]

    # 70b: an untrusted capture root must fail before subprocess launch.
    _capture_parent_70b = _private_temp_root()
    _capture_parent_70b.mkdir(mode=0o700, parents=True, exist_ok=True)
    _orig_gettempdir_70b = tempfile.gettempdir
    _orig_popen_70b = subprocess.Popen
    with tempfile.TemporaryDirectory(prefix="council-capture-selfcheck-", dir=_capture_parent_70b) as _capture_fixture_str_70b:
        _capture_fixture_70b = Path(_capture_fixture_str_70b)
        tempfile.gettempdir = lambda: str(_capture_fixture_70b)  # type: ignore[assignment]
        _bad_capture_entry_70b = _private_temp_root()
        _bad_capture_entry_70b.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _bad_capture_entry_70b.write_text("not a directory", encoding="utf-8")
        _spawn_attempt_70b: dict[str, bool] = {}
        subprocess.Popen = lambda *_a, **_k: (_spawn_attempt_70b.update({"called": True}) or (_ for _ in ()).throw(AssertionError("untrusted capture root must not spawn")))  # type: ignore[assignment]
        try:
            try:
                council_arms._run_capture([sys.executable, "-c", "pass"], timeout=2)
                raise AssertionError("untrusted capture root must fail closed")
            except _ArmUnavailable as _bad_capture_exc_70b:
                assert "not a directory" in str(_bad_capture_exc_70b).lower(), \
                    f"untrusted capture root error should identify directory setup: {_bad_capture_exc_70b}"
            assert not _spawn_attempt_70b.get("called", False), "untrusted capture root must not start a child"
            assert _bad_capture_entry_70b.is_file(), "fail-closed capture must not modify the untrusted entry"
        finally:
            tempfile.gettempdir = _orig_gettempdir_70b  # type: ignore[assignment]
            subprocess.Popen = _orig_popen_70b  # type: ignore[assignment]

    # 只有 self-check 用它，所以住在 self-check 內（原在生產區）；呼叫端在下方 os.name == "nt" 分支。
    def _verify_windows_private_temp_acl() -> None:
        import ctypes
        from ctypes import wintypes

        original_gettempdir = tempfile.gettempdir
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_file = kernel32.CreateFileW
        create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        create_file.restype = wintypes.HANDLE
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL
        invalid_handle = ctypes.c_void_p(-1).value

        try:
            with tempfile.TemporaryDirectory(prefix="council-private-acl-selfcheck-") as fixture:
                fixture_path = Path(fixture)
                tempfile.gettempdir = lambda: str(fixture_path)  # type: ignore[assignment]
                with _windows_private_temp_security() as (user_sid, _descriptor, sid_text):
                    with _private_temp_subdirectory("safe") as directory:
                        with directory.ensure_child("nested") as nested:
                            _orig_open_child = directory._open_child
                            open_calls = 0

                            def _race_open_child(parent: int, name: str) -> int:
                                nonlocal open_calls
                                open_calls += 1
                                if open_calls == 1:
                                    raise FileNotFoundError(name)
                                assert _orig_open_child is not None
                                return _orig_open_child(parent, name)

                            race_directory = _SecureDirectory(
                                directory.path, directory.handle, directory._close_handle,
                                directory._create_child, directory._create_file, directory._create_temporary_file,
                                _race_open_child,
                            )
                            with race_directory.ensure_child("nested"):
                                pass
                            _validate_windows_private_temp_acl(nested.handle, user_sid, require_protected=False)
                            file_path = nested.path / "probe.bin"
                            with nested.create_file(file_path.name) as stream:
                                stream.write(b"private snapshot")
                            file_handle = create_file(str(file_path), 0x00020000, 0x1 | 0x2 | 0x4, None,
                                                      3, 0x00200000, None)
                            if file_handle is None or file_handle == invalid_handle:
                                raise AssertionError("Windows ACL self-check could not reopen its test file")
                            try:
                                _validate_windows_private_temp_acl(int(file_handle), user_sid,
                                                                  require_protected=False, is_directory=False)
                            finally:
                                if not close_handle(file_handle):
                                    raise AssertionError("Windows ACL self-check could not close its test file")
                    with _secure_directory(_private_temp_root(), read_control=True) as private_root:
                        _validate_windows_private_temp_acl(private_root.handle, user_sid, require_protected=True)
                    assert _private_temp_root(windows_sid=sid_text).name == f"sle-council-{sid_text}", \
                        "Windows private temp root must be namespaced by the current SID"
                    assert _private_temp_root(windows_sid=sid_text).parent.name == "claude", \
                        "Windows private temp root must stay under the scheduled temp cleanup root"

            tempfile.gettempdir = original_gettempdir  # type: ignore[assignment]
            with tempfile.TemporaryDirectory(prefix="council-private-acl-reject-") as fixture:
                fixture_path = Path(fixture)
                tempfile.gettempdir = lambda: str(fixture_path)  # type: ignore[assignment]
                with _windows_private_temp_security() as (_user_sid, _descriptor, sid_text):
                    broad_root = fixture_path / "claude" / f"sle-council-{sid_text}"
                with _windows_security_descriptor("D:P(A;OICI;FA;;;WD)") as broad_descriptor:
                    with _secure_directory(broad_root, read_control=True,
                                           creation_security_descriptor=broad_descriptor):
                        pass
                try:
                    with _private_temp_subdirectory("must-not-be-created"):
                        raise AssertionError("broad Windows private-temp DACL must fail closed")
                except _ArmUnavailable:
                    pass
                assert list(broad_root.iterdir()) == [], "broad temp root was rejected only after creating a child"
        finally:
            tempfile.gettempdir = original_gettempdir  # type: ignore[assignment]

    # POSIX capture guards: Windows runs the validator/handle dispatch as a simulation;
    # a native POSIX self-check also swaps the verified path to a symlink during capture.
    if os.name == "nt":
        _sim_uid_70b = 1001
        for _owner_70b, _mode_70b in (
            (_sim_uid_70b + 1, stat.S_IFDIR | 0o700),
            (_sim_uid_70b, stat.S_IFDIR | 0o720),
        ):
            _orig_capture_dir_70b = council_arms._capture_dir
            _orig_popen_posix_70b = subprocess.Popen
            _spawned_posix_70b: dict[str, bool] = {}

            @contextlib.contextmanager
            def _reject_posix_capture_70b() -> Iterator[_SecureDirectory]:
                _validate_posix_capture_directory(
                    _owner_70b, _mode_70b, _sim_uid_70b, Path("simulated-posix-capture"),
                )
                yield None  # type: ignore[misc]

            def _unexpected_popen_posix_70b(*_a, **_k):
                _spawned_posix_70b["called"] = True
                raise AssertionError("invalid POSIX root must not spawn")

            council_arms._capture_dir = _reject_posix_capture_70b
            subprocess.Popen = _unexpected_popen_posix_70b  # type: ignore[assignment]
            try:
                try:
                    council_arms._run_capture([sys.executable, "-c", "pass"], timeout=2)
                    raise AssertionError("simulated invalid POSIX owner/mode must fail closed")
                except _ArmUnavailable:
                    pass
                assert not _spawned_posix_70b.get("called", False), "invalid POSIX owner/mode must not start Popen"
            finally:
                council_arms._capture_dir = _orig_capture_dir_70b
                subprocess.Popen = _orig_popen_posix_70b  # type: ignore[assignment]

        _handle_dispatch_70b: list[int] = []
        _simulated_directory_70b = _SecureDirectory(
            Path("verified-capture-path"), 731, lambda _fd: None,
            lambda *_a: 0, lambda *_a: _gemini_io.BytesIO(),
            lambda fd: (_handle_dispatch_70b.append(fd) or _gemini_io.BytesIO()),
        )
        _simulated_directory_70b.path = Path("replacement-symlink-target")
        _simulated_directory_70b.create_temporary_file().close()
        assert _handle_dispatch_70b == [731], "Windows simulation: temp creation must use the pinned handle, not .path"
        _verify_windows_private_temp_acl()
    else:
        _orig_gettempdir_posix_70b = tempfile.gettempdir
        _orig_popen_posix_70b = subprocess.Popen
        with tempfile.TemporaryDirectory() as _posix_fixture_70b:
            _mode_base_70b = Path(_posix_fixture_70b).resolve() / "claude" / f"sle-council-{os.geteuid()}"
            _mode_base_70b.parent.mkdir(mode=0o700)
            _mode_base_70b.mkdir(mode=0o700)
            _mode_root_70b = _mode_base_70b / _CAPTURE_DIR_NAME
            _mode_root_70b.mkdir(mode=0o777)
            os.chmod(_mode_root_70b, 0o777)
            _spawned_posix_70b: dict[str, bool] = {}

            def _unexpected_mode_popen_70b(*_a, **_k):
                _spawned_posix_70b["called"] = True
                raise AssertionError("invalid POSIX root must not spawn")

            tempfile.gettempdir = lambda: _posix_fixture_70b  # type: ignore[assignment]
            subprocess.Popen = _unexpected_mode_popen_70b  # type: ignore[assignment]
            try:
                try:
                    council_arms._run_capture([sys.executable, "-c", "pass"], timeout=2)
                    raise AssertionError("POSIX group/world-writable capture root must fail closed")
                except _ArmUnavailable:
                    pass
                assert not _spawned_posix_70b.get("called", False), "untrusted POSIX mode must not start Popen"
                try:
                    _validate_posix_capture_directory(
                        os.geteuid() + 1, stat.S_IFDIR | 0o700, os.geteuid(), _mode_root_70b,
                    )
                    raise AssertionError("POSIX capture validator accepted a mismatched owner")
                except _ArmUnavailable:
                    pass
            finally:
                tempfile.gettempdir = _orig_gettempdir_posix_70b  # type: ignore[assignment]
                subprocess.Popen = _orig_popen_posix_70b  # type: ignore[assignment]

            _race_root_70b = Path(_posix_fixture_70b) / "race-root"
            _race_root_70b.mkdir(mode=0o700)
            _race_base_70b = _race_root_70b / "claude" / f"sle-council-{os.geteuid()}"
            _race_base_70b.parent.mkdir(mode=0o700)
            _race_base_70b.mkdir(mode=0o700)
            _race_alt_70b = _race_base_70b / "alternate"
            _race_alt_70b.mkdir(mode=0o700)
            _orig_gettempdir_race_70b = tempfile.gettempdir
            _orig_capture_dir_race_70b = council_arms._capture_dir
            _orig_tempfile_create_race_70b = tempfile.TemporaryFile
            _real_open_race_70b, _real_unlink_race_70b = os.open, os.unlink
            _open_dirfds_race_70b: list[int | None] = []
            _unlink_dirfds_race_70b: list[int | None] = []
            tempfile.gettempdir = lambda: str(_race_root_70b)  # type: ignore[assignment]

            @contextlib.contextmanager
            def _swap_capture_path_70b() -> Iterator[_SecureDirectory]:
                with _orig_capture_dir_race_70b() as _pinned_70b:
                    _moved_70b = _pinned_70b.path.with_name(_pinned_70b.path.name + "-moved")
                    os.rename(_pinned_70b.path, _moved_70b)
                    os.symlink(_race_alt_70b, _pinned_70b.path)

                    def _tracked_open_70b(file: str, flags: int, *args, **kwargs) -> int:
                        if file.startswith(".sle-capture-"):
                            _open_dirfds_race_70b.append(kwargs.get("dir_fd"))
                        return _real_open_race_70b(file, flags, *args, **kwargs)

                    def _tracked_unlink_70b(file: str, *args, **kwargs) -> None:
                        if file.startswith(".sle-capture-"):
                            _unlink_dirfds_race_70b.append(kwargs.get("dir_fd"))
                        _real_unlink_race_70b(file, *args, **kwargs)

                    os.open = _tracked_open_70b  # type: ignore[assignment]
                    os.unlink = _tracked_unlink_70b  # type: ignore[assignment]
                    tempfile.TemporaryFile = lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("capture must not reopen its path"))  # type: ignore[assignment]
                    try:
                        yield _pinned_70b
                        assert _open_dirfds_race_70b == [_pinned_70b.handle, _pinned_70b.handle], \
                            f"POSIX capture openat must use pinned dir_fd: {_open_dirfds_race_70b}"
                        assert _unlink_dirfds_race_70b == [_pinned_70b.handle, _pinned_70b.handle], \
                            f"POSIX capture unlinkat must use the same dir_fd: {_unlink_dirfds_race_70b}"
                    finally:
                        os.open, os.unlink = _real_open_race_70b, _real_unlink_race_70b
                        tempfile.TemporaryFile = _orig_tempfile_create_race_70b  # type: ignore[assignment]
                        os.unlink(_pinned_70b.path)
                        os.rename(_moved_70b, _pinned_70b.path)

            council_arms._capture_dir = _swap_capture_path_70b
            try:
                _race_result_70b = council_arms._run_capture(
                    [sys.executable, "-c", "print('dirfd-capture-ok')"], timeout=10, encoding="utf-8",
                )
                assert _race_result_70b[1] == "dirfd-capture-ok\n", "POSIX capture must preserve output after symlink swap"
                assert list(_race_alt_70b.iterdir()) == [], "POSIX capture output must not land in the symlink target"
            finally:
                council_arms._capture_dir = _orig_capture_dir_race_70b
                tempfile.gettempdir = _orig_gettempdir_race_70b  # type: ignore[assignment]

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
            # 拆檔後葉模組（council_arms／council_shared）住在本體同目錄，但按路徑載入時
            # sys.path[0] 是這個暫存目錄，不先把 scripts 放進去就會 ModuleNotFoundError，
            # 子程序帶著 rc=1 死掉、watchdog 根本沒開火（實測 2026-10-26）。
            f"sys.path.insert(0, r'{Path(__file__).resolve().parent}')\n"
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
        assert _fired_70d[0].get("exit") == EXIT_PAUSE and _fired_70d[0].get("capture_tempfiles") == "delete-on-close", \
            f"70d：receipt 應記錄 capture 的 OS 清理策略，got {sorted(_fired_70d[0])}"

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

    _orig_known_73 = council_arms._known_binary_candidates
    _orig_which_73 = shutil.which
    council_arms._known_binary_candidates = lambda _name: []
    shutil.which = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("73：空 PATH 不應呼叫 which"))
    try:
        assert council_arms._resolve_trusted_binary("codex", r"\\server\share") is None, "73：空的過濾 PATH 應短路"
    finally:
        council_arms._known_binary_candidates = _orig_known_73
        shutil.which = _orig_which_73

    sentinel_env_74 = {"PATH": "SENTINEL"}
    calls_74: dict[str, object] = {}
    _orig_claude_env_74 = council_arms._claude_env
    _orig_resolver_74 = council_arms._resolve_trusted_binary
    _orig_lease_start_74 = _ClaudeProcessLease.start
    council_arms._claude_env = lambda: sentinel_env_74
    council_arms._resolve_trusted_binary = lambda name, env_path=None: calls_74.update({"name": name, "path": env_path}) or "FAKE_CLAUDE"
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
        council_arms._claude_env = _orig_claude_env_74
        council_arms._resolve_trusted_binary = _orig_resolver_74
        _ClaudeProcessLease.start = _orig_lease_start_74

    _orig_resolver_75 = council_arms._resolve_trusted_binary
    _orig_popen_75 = subprocess.Popen
    _orig_command_75 = council_arms.COMMAND
    council_arms.COMMAND = "ship"
    captured_75: dict[str, object] = {}
    def _fake_resolver_75(name, env_path=None):
        captured_75.setdefault("calls", []).append((name, env_path))
        return {"codex": "FAKE_CODEX", "agy": "FAKE_AGY"}.get(name)
    def _fake_popen_75(argv, **kwargs):
        captured_75.setdefault("argvs", []).append(argv)
        captured_75.setdefault("envs", []).append(kwargs.get("env"))
        raise OSError("75: wiring")
    council_arms._resolve_trusted_binary = _fake_resolver_75
    subprocess.Popen = _fake_popen_75
    try:
        with tempfile.TemporaryDirectory() as td:
            try:
                council_arms._run_codex_json("p", Path(td), _ArmResult())
            except _ArmUnavailable:
                pass
            try:
                council_arms._run_gemini("p", Path(td), _ArmResult())
            except _ArmUnavailable:
                pass
        assert [c[0] for c in captured_75["calls"]] == ["codex", "agy"], "75：四臂 resolver 呼叫名稱錯誤"
        assert all(env.get(COUNCIL_NESTED_ENV) == "1" for env in captured_75["envs"]), "75：外部臂子程序應繼承 nested marker"
    finally:
        council_arms._resolve_trusted_binary = _orig_resolver_75
        subprocess.Popen = _orig_popen_75
        council_arms.COMMAND = _orig_command_75

    # 76-77：home 防護也必須覆蓋兩個外部 env builder，且不得污染 parent env。
    _orig_home_76 = Path.home
    baseline_path_76 = os.environ.get("PATH", "")
    Path.home = staticmethod(lambda: (_ for _ in ()).throw(RuntimeError("home unavailable")))
    try:
        assert _codex_env()["PATH"] == baseline_path_76 and council_arms._claude_env()["PATH"] == baseline_path_76, "76：home 失敗不得注入 shim PATH"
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
    # 閒置看門狗 → 分類鏈。假臂讀完 stdin 後，silent 模式整段不出聲；其餘模式每 0.1 秒吐一個
    # 事件、持續 secs 秒，最後吐 codex 的 item.completed 或 claude 的 result envelope。
    _fake_arm_src = (
        "import json, sys, time\n"
        "kind, secs = sys.argv[1], float(sys.argv[2])\n"
        "sys.stdin.read()\n"
        "if kind == 'silent':\n"
        "    time.sleep(secs); sys.exit(0)\n"
        "end = time.monotonic() + secs\n"
        "while time.monotonic() < end:\n"
        "    print(json.dumps({'type': 'item.started'}), flush=True); time.sleep(0.1)\n"
        "text = 'FAKE-ARM-VERDICT ' * 10\n"
        "if kind == 'codex':\n"
        "    print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': text}}), flush=True)\n"
        "else:\n"
        "    print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': text, 'usage': {}}), flush=True)\n"
    )
    _arm_plan: dict[str, tuple[str, str]] = {}
    _saved_79 = (council_arms.IDLE_TIMEOUT_S, council_arms.EARLY_FAIL_S, council_arms.MIN_VERDICT_CHARS, council_arms.COMMAND, council_shared.ROUTE_SSOT, council_arms.MODEL_LADDER,
                 council_arms.CLI_MODEL_CODEX, council_arms.HEALTH_PROBE_CMD, council_arms._resolve_trusted_binary, council_arms._codex_argv, council_arms._claude_argv, sys.argv)
    council_arms.IDLE_TIMEOUT_S = 0.8      # 自檢用短閒置門檻（正式預設 600s）；各情境的時長／斷言下限都相對它設定
    council_arms.EARLY_FAIL_S = 0          # 隔離早夭，只驗閒置看門狗
    council_arms.COMMAND = "review"
    council_shared.ROUTE_SSOT = ""           # 不跑真的 Headroom preflight
    council_arms.HEALTH_PROBE_CMD = ""     # 不跑真的健康探針
    council_arms.CLI_MODEL_CODEX = ""
    council_arms._resolve_trusted_binary = lambda name, env_path=None: sys.executable
    council_arms._codex_argv = lambda exe, model="", effort="": [exe, "-c", _fake_arm_src, *_arm_plan[model]]
    council_arms._claude_argv = lambda exe: [exe, "-c", _fake_arm_src, *_arm_plan["claude"]]

    def _last_rec(td_: str, arm_: str) -> dict:
        _p = Path(td_) / ".rsx" / "run" / "council" / f"log.{arm_}.jsonl"
        return json.loads(_p.read_text(encoding="utf-8").strip().splitlines()[-1])

    try:
        # 79. 有輸出就不截斷：假 codex 臂持續吐事件 1.2 秒（> 閒置門檻 0.8 秒、> 舊 `--timeout 1`），呼叫端還傳了舊的
        #     `--timeout 1`——應跑到做完 exit 0，並明講 --timeout 已不生效。
        council_arms.MODEL_LADDER = []
        _arm_plan[""] = ("codex", "1.2")
        with tempfile.TemporaryDirectory() as td:
            _pf = Path(td) / "prompt.md"
            # 邊界宣告是派發閘門（review 沒宣告直接 EXIT_PAUSE），這測的是閒置看門狗，先給合法 prompt
            _pf.write_text("SCAN_ROOTS：\n- C:/sle/scripts\n", encoding="utf-8")
            sys.argv = ["council.py", "--arm", "codex", "--prompt-file", str(_pf), "--cwd", td,
                        "--policy-host", "claude", "--scan-root", "C:/sle/scripts", "--timeout", "1"]
            _err, _out = _gemini_io.StringIO(), _gemini_io.StringIO()
            _t0 = time.monotonic()
            with contextlib.redirect_stderr(_err), contextlib.redirect_stdout(_out):
                rc = main()
            _took = time.monotonic() - _t0
            assert rc == EXIT_OK, f"79：持續有輸出應跑完 exit 0，got {rc}；stderr={_err.getvalue()[-500:]!r}"
            assert _took >= 1.0, f"79：應跑滿假臂的 1.2 秒，實際 {_took:.1f}s（被提早截斷？）"
            assert "FAKE-ARM-VERDICT" in _out.getvalue(), "79：verdict 應印到 stdout"
            assert "[TIMEOUT-DEPRECATED]" in _err.getvalue() and "--timeout 1" in _err.getvalue(), \
                "79：傳了 --timeout 應明講已不生效"
            assert "[ARM-IDLE" not in _err.getvalue(), "79：持續有輸出不應觸發閒置看門狗"

        # 79b. 退役提示的**負半邊**（2026-10-27 drift-hunt 第 6 輪）：提示只在傳進「非零、非空」的值時才印——
        #      `--timeout 0`、`SLE_CODEX_TIMEOUT_S=0`、空字串或純空白都不印（實作 `retired` 那兩條條件）。
        #      79 只測了 `--timeout 1` 會印，負半邊零覆蓋，所以 10 處文案能一路寫成「傳了或設了就會印」
        #      而沒有斷言會紅。補這四態就是為了讓那種過度承諾下次自己被打紅。
        for _lbl_79b, _argv_79b, _env_79b, _want_79b in (
            ("--timeout 0", ["--timeout", "0"], {}, False),
            ("env=0", [], {"SLE_CODEX_TIMEOUT_S": "0", "SLE_CODEX_MIN_RUNG_S": "0"}, False),
            ("env 純空白", [], {"SLE_CODEX_TIMEOUT_S": "  "}, False),
            ("env=120", [], {"SLE_CODEX_TIMEOUT_S": "120"}, True),
        ):
            _arm_plan[""] = ("codex", "0.2")
            with tempfile.TemporaryDirectory() as td:
                _pf = Path(td) / "prompt.md"
                _pf.write_text("SCAN_ROOTS：\n- C:/sle/scripts\n", encoding="utf-8")
                sys.argv = ["council.py", "--arm", "codex", "--prompt-file", str(_pf), "--cwd", td,
                            "--policy-host", "claude", "--scan-root", "C:/sle/scripts", *_argv_79b]
                _err, _out = _gemini_io.StringIO(), _gemini_io.StringIO()
                _saved_env_79b = {k: os.environ.get(k) for k in _env_79b}
                os.environ.update(_env_79b)
                try:
                    with contextlib.redirect_stderr(_err), contextlib.redirect_stdout(_out):
                        rc = main()
                finally:
                    for _k, _v in _saved_env_79b.items():
                        if _v is None:
                            os.environ.pop(_k, None)
                        else:
                            os.environ[_k] = _v
                _printed_79b = "[TIMEOUT-DEPRECATED]" in _err.getvalue()
                assert rc == EXIT_OK, f"79b-{_lbl_79b}：退役旗標不該影響執行，got {rc}；stderr={_err.getvalue()[-300:]!r}"
                assert _printed_79b is _want_79b, (
                    f"79b-{_lbl_79b}：提示應{'印' if _want_79b else '不印'}，"
                    f"實際{'印了' if _printed_79b else '沒印'}；stderr={_err.getvalue()[-300:]!r}")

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
            assert 0.7 <= _took < 10, f"80：應在閒置門檻（0.8s）後不久中止，實際 {_took:.1f}s"

        # 81. 階梯第一級閒置 → 一定進第二級（不再有「預算不足跳過」）。
        council_arms.MODEL_LADDER = [("model-a", "max"), ("model-b", "max")]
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
        council_arms.MODEL_LADDER = []

        # 82. claude 臂串流：持續吐事件 1.5 秒（> 閒置門檻）後吐 result envelope → exit 0，
        #     事件同步 tee 到 live log。走真的 owned process lease。
        _arm_plan["claude"] = ("claude", "1.0")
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
            for _ in range(30):  # Windows 上程序收回後 PID 的釋放有短暫延遲（高負載下偶發誤報）；最多等 3 秒再判
                if not _pid_alive(int(_rec["recovery"]["root_pid"])):
                    break
                time.sleep(0.1)
            assert not _pid_alive(int(_rec["recovery"]["root_pid"])), "83：閒置中止後 claude root 不得存活"
    finally:
        (council_arms.IDLE_TIMEOUT_S, council_arms.EARLY_FAIL_S, council_arms.MIN_VERDICT_CHARS, council_arms.COMMAND, council_shared.ROUTE_SSOT, council_arms.MODEL_LADDER,
         council_arms.CLI_MODEL_CODEX, council_arms.HEALTH_PROBE_CMD, council_arms._resolve_trusted_binary, council_arms._codex_argv, council_arms._claude_argv, sys.argv) = _saved_79

    # 91-96（prompt SCAN_ROOTS regex 解析）已隨解析器整段刪除；取代它們的是下方的 --scan-root 測試（#106）。

    # 97. Gemini 唯讀席位的 workspace／allow 只覆蓋宣告的 SCAN_ROOTS＋cwd，Plan 升 YOLO 也不會寫回原始根目錄。
    #     下方幾段驗的是唯讀席位的**開機參數**（spawn 的 argv／cwd／env 與 antigravity settings.json
    #     的 workspace、allow、deny），不是複製動作——複製快照的機制 0.8.85 已整個拔除，
    #     席位一律就地讀宣告的 SCAN_ROOTS（見 `council_arms.py` 的 `_run_gemini` docstring）。
    _orig_seat_command = council_arms.COMMAND

    def _vsr_97(root):
        council_arms.SCAN_ROOTS[:] = [Path(root)]
        return _validated_scan_roots()
    try:
        council_arms.COMMAND = "review"
        _approved_temp_97 = _private_temp_root()
        _approved_temp_97.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=_approved_temp_97) as _seat_td:
            _seat_source = Path(_seat_td) / "source tree"
            _seat_prompt = (
                "## SCAN_ROOTS\n"
                f"- `{_seat_source.as_posix()}` — source, example path: {(_seat_source / 'nested').as_posix()}\n"
                f"讀取 ({_seat_source.as_posix()}/evidence.md),\n"
            )
        assert _is_readonly_command("drift-hunt") and _is_readonly_command("drift_hunt"), \
            "97：drift-hunt 兩種拼法都必須走唯讀分支"
        assert not _is_readonly_command("ship") and _is_readonly_command("typo"), \
            "97：只有明確內部可寫 caller 可寫，未知名稱必須 fail closed"
        assert _normalize_command("DRIFT-HUNT") == "drift_hunt", "97：命令大小寫與連字號要正規化"
        try:
            _normalize_command("typo")
            raise AssertionError("97：未知 CLI command 必須拒絕")
        except argparse.ArgumentTypeError:
            pass

        with tempfile.TemporaryDirectory() as _security_td:
            _rsx_run_root = Path(_security_td) / "repo" / ".RSX" / "RUN"
            _rsx_run_root.mkdir(parents=True)
            (_rsx_run_root / "log.gemini.jsonl").write_text("sibling log", encoding="utf-8")
            try:
                _vsr_97(_rsx_run_root)
                raise AssertionError("97：直接宣告 .rsx/run root 必須拒絕")
            except _ArmUnavailable as _rsx_run_exc:
                assert "root inside .rsx/run" in str(_rsx_run_exc), \
                    f"97：.rsx/run 根拒絕訊息不明確：{_rsx_run_exc}"
            # 縮窄：`.rsx/run` 下只有裝考題與答案的 council／tmp 拒絕（research-run 把研究證據
            # 釘在 `.rsx/run/<goal>/evidence`，整包擋掉等於 gemini 席位在研究案全面不可用）。
            _run_base = Path(_security_td) / "repo2" / ".rsx" / "run"
            (_run_base / "p-wallet" / "evidence").mkdir(parents=True)
            (_run_base / "p-wallet" / "evidence" / "ev.txt").write_text("evidence", encoding="utf-8")
            for _blocked in ("council", "tmp"):
                (_run_base / _blocked).mkdir()
                (_run_base / _blocked / "secret.txt").write_text("exam", encoding="utf-8")
            _allowed = _vsr_97(_run_base / 'p-wallet' / 'evidence')
            assert [str(p) for p in _allowed] == [str((_run_base / "p-wallet" / "evidence").resolve())], \
                "97：.rsx/run 下呼叫端自己的證據子目錄必須能當 SCAN_ROOTS（研究案 gemini 席位靠這條活）"
            for _blocked in ("council", "tmp"):
                try:
                    _vsr_97(_run_base / _blocked)
                    raise AssertionError(f"97：.rsx/run/{_blocked} 必須拒絕（考題與答案不得給席位讀）")
                except _ArmUnavailable as _blocked_exc:
                    assert f".rsx/run/{_blocked}" in str(_blocked_exc), \
                        f"97：.rsx/run/{_blocked} 拒絕訊息未點位子目錄：{_blocked_exc}"


            try:
                _resolve_scan_root(str(Path(_security_td) / "no" / ".." / "such_dir"))
                raise AssertionError("97：不存在的目錄必須拒絕")
            except _ArmUnavailable:
                pass
            try:
                council_shared._is_reparse_entry(Path(_security_td) / "missing-entry")
                raise AssertionError("97：lstat 失敗必須 fail closed，不能靜默當成 reparse")
            except _ArmUnavailable:
                pass
            _reparse_root = Path(_security_td) / "reparse-child"
            _reparse_root.mkdir()
            _orig_is_reparse_entry = council_shared._is_reparse_entry
            try:
                council_shared._is_reparse_entry = lambda path: Path(path) == _reparse_root.parent  # type: ignore[assignment]
                _vsr_97(_reparse_root)
                raise AssertionError("97：reparse-point ancestor 必須拒絕")
            except _ArmUnavailable:
                pass
            finally:
                council_shared._is_reparse_entry = _orig_is_reparse_entry

        _orig_seat_resolver = council_arms._resolve_trusted_binary
        _orig_seat_popen = subprocess.Popen
        _env_keys = ("SANDBOX_MOUNTS", "SANDBOX_FLAGS", "ANTHROPIC_API_KEY", "OPENAI_API_KEY")
        _saved_env = {key: os.environ.get(key) for key in _env_keys}
        _seat_spawn: dict[str, object] = {}

        def _capture_readonly_gemini(argv, **kwargs):
            _seat_spawn["argv"] = argv
            _seat_spawn["cwd"] = kwargs.get("cwd")
            _seat_spawn["env"] = kwargs.get("env")
            _seat_spawn["prompt"] = argv[-1]
            _seat_spawn["settings_path"] = Path(kwargs["env"]["HOME"]) / ".gemini" / "antigravity-cli" / "settings.json"
            _seat_spawn["settings"] = json.loads(Path(_seat_spawn["settings_path"]).read_text(encoding="utf-8"))
            _seat_spawn["spawn_cwd"] = kwargs["cwd"]
            return _FakeGeminiProcess(argv, **kwargs)

        council_arms._resolve_trusted_binary = lambda name, env_path=None: "agy"  # type: ignore[assignment]
        subprocess.Popen = _capture_readonly_gemini  # type: ignore[assignment]
        council_arms.COMMAND = "drift-hunt"
        _orig_gettempdir = tempfile.gettempdir
        try:
            with tempfile.TemporaryDirectory() as _runtime_td:
                tempfile.gettempdir = lambda: _runtime_td  # type: ignore[assignment]
                _runtime_root = Path(_runtime_td) / "runtime source"
                _runtime_root.mkdir()
                _runtime_second = Path(_runtime_td) / "second source"
                _runtime_second.mkdir()
                (_runtime_root / "read.md").write_text("snapshot runtime", encoding="utf-8")
                (_runtime_second / "read.md").write_text("second root", encoding="utf-8")
                _runtime_cwd = Path(_runtime_td) / "runner"
                _runtime_cwd.mkdir()
                _runtime_prompt = (
                    "SCAN_ROOTS: "
                    f"`{_runtime_root.as_posix()}`; `{_runtime_second.as_posix()}` — evidence\n"
                    f"讀取 ({_runtime_root.as_posix()}/read.md), and `{_runtime_second.as_posix()}/read.md`.\n"
                )
                council_arms.SCAN_ROOTS[:] = [_runtime_root, _runtime_second]
                os.environ["SANDBOX_MOUNTS"] = "C:/Users"
                os.environ["SANDBOX_FLAGS"] = "--privileged"
                os.environ["ANTHROPIC_API_KEY"] = "test-only"
                os.environ["OPENAI_API_KEY"] = "test-only"
                _runtime_result = _ArmResult()
                _orig_tempdir_factory_97 = tempfile.TemporaryDirectory
                _orig_log_cleanup_97 = council_arms._log
                _cleanup_records_97: list[dict] = []

                class _FailingCleanupTempDirectory97:
                    def __init__(self, *args, **kwargs):
                        self._inner = _orig_tempdir_factory_97(*args, **kwargs)
                        self.name = self._inner.name

                    def cleanup(self) -> None:
                        self._inner.cleanup()
                        raise OSError("self-check cleanup warning")

                def _record_cleanup_warning_97(_cwd: Path, record: dict) -> None:
                    _cleanup_records_97.append(record)
                    _orig_log_cleanup_97(_cwd, record)

                tempfile.TemporaryDirectory = _FailingCleanupTempDirectory97  # type: ignore[assignment]
                council_arms._log = _record_cleanup_warning_97
                try:
                    council_arms._run_gemini(_runtime_prompt, _runtime_cwd, _runtime_result)
                finally:
                    tempfile.TemporaryDirectory = _orig_tempdir_factory_97  # type: ignore[assignment]
                    council_arms._log = _orig_log_cleanup_97
                _runtime_argv = _seat_spawn["argv"]
                _runtime_add_dirs = [_runtime_argv[i + 1] for i, arg in enumerate(_runtime_argv[:-1]) if arg == "--add-dir"]
                assert Path(_seat_spawn["spawn_cwd"]) == _runtime_cwd, \
                    "97：唯讀席位必須在呼叫端真實 workspace 執行（2026-10-26 起不複製快照）"
                _runtime_roots = _validated_scan_roots()
                assert _runtime_add_dirs == [str(_runtime_cwd), *(str(root) for root in _runtime_roots)], \
                    "97：--add-dir 必須是真實 workspace 加上逐條 SCAN_ROOTS，不能多給別的根"
                _runtime_prompt_arg = _runtime_argv[-1]
                assert _runtime_prompt_arg == _runtime_prompt, \
                    "97：席位直接讀真實目錄，SCAN_ROOTS 路徑不得被改寫"
                assert not any(key in _seat_spawn["settings"] for key in ("modelProvider", "model", "gcp")), \
                    "97：隔離 profile 不得讀取或複製使用者全域 agy 選擇"
                assert _seat_spawn["settings"]["agentMode"] == "plan" and \
                    _seat_spawn["settings"]["enableTerminalSandbox"] is True and \
                    _seat_spawn["settings"]["toolPermission"] == "request-review" and \
                    _seat_spawn["settings"]["allowNonWorkspaceAccess"] is True, \
                    "97：必須在 Antigravity CLI 真正讀取的 profile 設定唯讀模式與 sandbox"
                assert _seat_spawn["settings"]["permissions"]["allow"] == ["read_file(*)"],                     "97：agy 讀取一律放行；收窄成清單會讓清單外的讀取整輪作廢 → exit 3"
                assert _seat_spawn["settings"]["trustedWorkspaces"] == [
                    str(_runtime_cwd), *(str(root) for root in _runtime_roots)
                ], "97：workspace 信任清單必須與 --add-dir 一致"
                _expected_deny = [
                    "write_file(*)", "command(*)", "mcp(*)", "read_url(*)", "execute_url(*)"
                ]
                # 放行 cwd 之後，每個工作區底下的敏感子目錄（含裝考題與暫存 prompt 的 run/council、
                # run/tmp）都要有 deny 條目。預期值用**獨立寫死**的 `_MANDATORY_DENY_SUBDIRS` 逐條拼，
                # 不叫被測的 `_gemini_deny_paths` 自己產生——那樣有人把清單縮小（例如漏掉 .codex）
                # 這條永遠綠（2026-10-26 雙臂同一輪各自抓到）。比子集而非相等：多擋是保守，少擋才是漏洞。
                _expected_deny += [
                    f"read_file({ws.as_posix().rstrip('/')}/{_sub}{_sep}{_tail})"
                    for ws in (_runtime_cwd, *_runtime_roots)
                    for _sub in _MANDATORY_DENY_SUBDIRS
                    for _sep, _tail in (("", ""), ("/", "*"), ("/", "**"))
                ]
                # 比**相等**而不是子集：子集只測「地板有的實際一定要有」，測不到實際多出或憑空換掉一項
                # （2026-10-26 四席 gemini 審查 Minor m-1）。命中 deny 即 turn_failed → 整席 exit 3，
                # 所以「多擋一個目錄」不是保守，是把席位打死，必須變紅。
                assert set(_expected_deny) == set(_seat_spawn["settings"]["permissions"]["deny"]), (
                    "97：agy 的 deny 必須**恰好**是「不能讀各工作區的 run/council 與 run/tmp、"
                    "不能寫檔／執行命令／呼叫 MCP／操作網頁」這一組，多出或缺少一項都是改動了邊界。差異在："
                    f"{set(_expected_deny) ^ set(_seat_spawn['settings']['permissions']['deny'])}")
                # `--cwd` 與掃描根的負向／正向路徑。把 `_run_gemini` 那行的守門呼叫刪掉，self-check
                # 必須變紅（codex 二審 Major、gemini 二審飄移席 blocker）。此時 `subprocess.Popen`
                # 已是擷取用的假裝裝器，所以這幾段都不會真開 agy。
                (_runtime_td_path := Path(_runtime_td) / "repo").mkdir(parents=True, exist_ok=True)
                assert _checked_cwd_arg(str(Path(_runtime_td) / "repo")) == (
                    Path(_runtime_td) / "repo").resolve(), \
                    "97：正常專案根要照常放行，中央守門不准把合法 cwd 一起擋掉"
                _worktree_cwd = Path(_runtime_td) / "repo" / ".claude" / "worktrees" / "br"
                _worktree_cwd.mkdir(parents=True, exist_ok=True)
                try:
                    council_arms._run_gemini(_runtime_prompt, _worktree_cwd, _ArmResult())
                except _ArmUnavailable as _exc:
                    raise AssertionError(
                        f"97：`--cwd` 指到工作樹（{_worktree_cwd}）必須放行——Claude Code 的活動工作樹"
                        f"就放在 <repo>/.claude/worktrees/ 底下，擋掉等於在 worktree 跑的 session"
                        f"派不出 gemini 席位：{_exc}"
                    ) from _exc
                assert Path(_seat_spawn["spawn_cwd"]) == _worktree_cwd.resolve(), \
                    "97：放行的 `--cwd` 要真的進到 spawn 的工作區，不能被中途換掉"
                # 2026-10-26 四席 gemini 飄移席 blocker D-1：上一輪把 `--cwd` 放寬、掃描根那條留嚴格，
                # 同一條 worktree 路徑當 cwd 能過、宣告成 SCAN_ROOTS 卻被擋 → 呼叫端一律要宣告掃描根
                # （`skills/review/SKILL.md`、`skills/drift-hunt/SKILL.md`），整席照樣 exit 3，放寬等於沒放。
                # 兩邊現在共用同一條檢查，這條斷言反過來釘「掃描根也必須放行」，誰再把兩條拆開就變紅。
                try:
                    _check_scan_root(_worktree_cwd)
                except _ArmUnavailable as _exc:
                    raise AssertionError(
                        f"97：工作樹（{_worktree_cwd}）宣告成掃描根必須放行——`--cwd` 過、掃描根不過"
                        f"就是兩條檢查又分岔了，在 worktree 跑的 session 還是派不出席位：{_exc}"
                    ) from _exc
                if os.name == "nt":
                    assert Path(_seat_spawn["env"]["USERPROFILE"]) == Path(_seat_spawn["env"]["HOME"]), \
                        "97：Windows settings home 必須導向每次執行的暫存 profile"
                assert Path(_seat_spawn["settings_path"]).is_relative_to(Path(_seat_spawn["env"]["HOME"])), \
                    "97：設定檔必須位於 Antigravity 實際 profile 路徑"
                _runtime_temp = Path(_seat_spawn["env"]["TEMP"])
                assert _runtime_temp.name == "temp" and \
                    _runtime_temp.is_relative_to(_private_temp_root() / "council-readonly"), \
                    "97：子行程暫存與隔離 profile 必須留在本次可回收的 run 目錄"
                assert not any(key in _seat_spawn["env"] for key in (
                    "GEMINI_CLI_SYSTEM_SETTINGS_PATH", "GEMINI_SANDBOX", "GEMINI_CLI_HOME", "GOOGLE_API_KEY"
                )), "97：不得誤用 Gemini CLI 設定鍵或繼承無效的 sandbox override"
                assert not any(key in _seat_spawn["env"] for key in _env_keys), \
                    "97：不應繼承自訂 mount、sandbox flags 或其他模型金鑰"
                assert _runtime_result.exit == 0, "97：隔離 profile 下的 Gemini stream smoke 必須完成"
                assert _runtime_result.verdict_text == "GEMINI_STDLIB_OK", \
                    "97：cleanup failure 不得抹除已完成的 Gemini verdict"
                assert any(record.get("status") == "cleanup_warning" for record in _cleanup_records_97), \
                    "97：cleanup failure 必須留下可見 warning 記錄"
                assert not _runtime_temp.parent.exists() and not Path(_seat_spawn["settings_path"]).exists(), \
                    "97：Gemini 執行結束後暫存 run 目錄（隔離 profile＋settings）必須清除"
        finally:
            tempfile.gettempdir = _orig_gettempdir  # type: ignore[assignment]
            for key, value in _saved_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            council_arms._resolve_trusted_binary = _orig_seat_resolver
            subprocess.Popen = _orig_seat_popen
    finally:
        council_arms.COMMAND = _orig_seat_command

    # 98. SLE-142：非階梯的單級路徑也要在 log 的 rungs 裡記得出席位身分。2026-10-27
    #     冒煙實測 gemini 席 rungs 是 `model=""`、`effort=""`，而席位自報的名字不可信
    #     （同測 codex 自報 GPT-6、log 實為 gpt-6-luna）→「這一輪是誰審的」查不到。
    #     這裡測的是解析器本身；`run_arm` 寫 log 那段由 5.21／5.14 的 rungs 斷言覆蓋。
    _g98 = council_arms.CLI_MODEL_GEMINI
    _p98 = council_arms.CLI_MODEL_CODEX
    try:
        council_arms.CLI_MODEL_GEMINI = "gemini-pin-x"
        _r98 = council_arms.resolve_model("gemini").rungs[:1]
        assert _r98 == [("gemini-pin-x", "")], f"98a：gemini pin 時 rungs 要帶 pin 值，got {_r98}"
        council_arms.CLI_MODEL_GEMINI = ""
        _r98 = council_arms.resolve_model("gemini").rungs[:1]
        assert _r98 == [(council_arms.TIERS["normal"]["gemini"], "")], \
            f"98b：未 pin 的 gemini 由 normal tier 指定，got {_r98}"
        _r98 = council_arms.resolve_model("claude").rungs
        assert _r98 == [(council_arms.CLAUDE_ARM_MODEL, council_arms.CLAUDE_ARM_EFFORT)] and all(_r98[0]), \
            f"98c：claude 單級要帶 pin 的 model 與 effort，got {_r98}"
        council_arms.CLI_MODEL_CODEX = "some-pinned-model"
        _r98 = council_arms.resolve_model("codex").rungs
        assert _r98 == [("some-pinned-model", council_arms.SLE_CODEX_REASONING_EFFORT)], \
            f"98d：codex pin 時 rungs 要帶 pin 值（與 _codex_argv 的回退逐字等價），got {_r98}"
        council_arms.CLI_MODEL_CODEX = ""
        assert council_arms.resolve_model("codex").rungs == council_arms.MODEL_LADDER, \
            "98e：未 pin 的 codex 仍走 MODEL_LADDER，別被這輪改動改成單級"
        assert council_arms.resolve_model("bogus-arm").rungs == [], \
            "98f：未知 arm 照舊回空 list（由 _dispatch_arm 判死），不能憑空造一個席位"
    finally:
        council_arms.CLI_MODEL_GEMINI = _g98
        council_arms.CLI_MODEL_CODEX = _p98

    # 99：--tier 難度分級。normal 必須與分級前逐字相同；easy／hard 換模型與 effort；env 仍優先。
    _t99, _g99, _c99, _e99 = (council_arms.TIER, council_arms.CLI_MODEL_GEMINI,
                              council_arms.CLI_MODEL_CODEX, council_arms.SLE_CODEX_REASONING_EFFORT)
    try:
        council_arms.CLI_MODEL_GEMINI = council_arms.CLI_MODEL_CODEX = council_arms.SLE_CODEX_REASONING_EFFORT = ""
        council_arms.TIER = "normal"
        _ag0 = council_arms._gemini_argv("agy", "p", Path("."))
        assert _ag0[_ag0.index("--model") + 1] == council_arms.TIERS["normal"]["gemini"], "99a：normal 的 gemini 走 TIERS"
        _av = council_arms._claude_argv("claude")
        assert (_av[_av.index("--model") + 1], _av[_av.index("--effort") + 1]) == ("sonnet", "high"), "99b：normal 的 claude 要等於分級前"
        assert council_arms.resolve_model("codex").rungs == council_arms.MODEL_LADDER, "99c：normal 的 codex 階梯不變"
        council_arms.TIER = "easy"
        _av = council_arms._claude_argv("claude")
        assert (_av[_av.index("--model") + 1], _av[_av.index("--effort") + 1]) == ("sonnet", "medium"), "99d：easy 的 claude"
        assert council_arms.resolve_model("codex").rungs == council_arms.TIERS["easy"]["codex_ladder"], "99e：easy 的 codex 走 TIERS 的階梯"
        _ag = council_arms._gemini_argv("agy", "p", Path("."))
        assert _ag[_ag.index("--model") + 1] == council_arms.TIERS["easy"]["gemini"], "99g：easy 的 gemini 模型走 TIERS"
        council_arms.TIER = "hard"
        assert council_arms.resolve_model("codex").rungs == council_arms.TIERS["hard"]["codex_ladder"], "99h2：hard 的 codex 走 TIERS 的階梯"
        _av = council_arms._claude_argv("claude")
        assert (_av[_av.index("--model") + 1], _av[_av.index("--effort") + 1]) == ("sonnet", "xhigh"), "99h：hard 的 claude"
        _ag = council_arms._gemini_argv("agy", "p", Path("."))
        assert _ag[_ag.index("--model") + 1] == council_arms.TIERS["hard"]["gemini"], "99i：hard 的 gemini 模型走 TIERS"
        council_arms.TIER = "saver"
        _ag = council_arms._gemini_argv("agy", "p", Path("."))
        assert _ag[_ag.index("--model") + 1] == council_arms.TIERS["saver"]["gemini"], "99i2：saver 的 gemini 模型走 TIERS"
        council_arms.CLI_MODEL_GEMINI = "gemini-pin-x"
        _ag = council_arms._gemini_argv("agy", "p", Path("."))
        assert _ag[_ag.index("--model") + 1] == "gemini-pin-x", "99j：CLI_MODEL_GEMINI 優先於 tier"
        council_arms.CLI_MODEL_CODEX = "pin-m"
        assert council_arms.resolve_model("codex").rungs == [("pin-m", "")], "99k：codex pin 優先於 tier"
        council_arms.CLI_MODEL_CODEX = ""
        council_arms.TIER = "easy"
        council_arms.SLE_CODEX_REASONING_EFFORT = "low"
        assert all(e == "low" for _, e in council_arms.resolve_model("codex").rungs), "99l：環境變數 effort 優先於 easy tier（模型不變）"
    finally:
        (council_arms.TIER, council_arms.CLI_MODEL_GEMINI,
         council_arms.CLI_MODEL_CODEX, council_arms.SLE_CODEX_REASONING_EFFORT) = _t99, _g99, _c99, _e99

    # 100：--quota 的建議判定、saver tier、--model／--effort 明指。
    _qc, _qa = council_arms._quota_codex, council_arms._quota_agy
    _t100, _g100, _co, _ce = (council_arms.TIER, council_arms.CLI_MODEL_GEMINI,
                              council_arms.CLAUDE_OVERRIDE_MODEL, council_arms.CLAUDE_OVERRIDE_EFFORT)
    try:
        council_arms._quota_codex = lambda: {"remaining": 0.2}
        council_arms._quota_agy = lambda: {"groups": [{"remaining": 0.0}, {"remaining": 0.29}, {"remaining": 0.3}, {"remaining": None}]}
        _rep = council_arms.quota_report()
        assert _rep["codex"]["suggest"] == "saver", "100a：<50% 建議 saver"
        assert [g["suggest"] for g in _rep["gemini"]["groups"]] == ["exhausted", "saver", "saver", "unknown"], "100b：agy <門檻建議 saver"
        assert _rep["claude"]["suggest"] == "unknown", "100c：claude 查不到＝unknown（照難度）"
        council_arms.CLI_MODEL_GEMINI = ""
        council_arms.TIER = "saver"
        assert council_arms.resolve_model("codex").rungs[0] == council_arms.TIERS["saver"]["codex_ladder"][0], "100d：saver 的 codex 走 TIERS 首級"
        _av = council_arms._claude_argv("claude")
        assert (_av[_av.index("--model") + 1], _av[_av.index("--effort") + 1]) == ("sonnet", "medium"), "100e：saver 的 claude"
        council_arms.CLAUDE_OVERRIDE_MODEL, council_arms.CLAUDE_OVERRIDE_EFFORT = "opus", "high"
        _av = council_arms._claude_argv("claude")
        assert (_av[_av.index("--model") + 1], _av[_av.index("--effort") + 1]) == ("opus", "high"), "100f：--model/--effort 明指優先於 tier"
    finally:
        council_arms._quota_codex, council_arms._quota_agy = _qc, _qa
        (council_arms.TIER, council_arms.CLI_MODEL_GEMINI,
         council_arms.CLAUDE_OVERRIDE_MODEL, council_arms.CLAUDE_OVERRIDE_EFFORT) = _t100, _g100, _co, _ce

    # 101：--quota 真函式吃壞輸入不崩、codex 取緊視窗與過期視窗；--model／--effort 明指接線（不 stub 解析本體）。
    import tempfile
    import types as _types
    _sh, _rb, _run, _cl = (council_arms._safe_home, council_arms._resolve_trusted_binary,
                           council_arms.subprocess.run, council_arms.CODEX_CLI_EFFORT)
    _env101 = (council_arms.CLI_MODEL_CODEX, council_arms.SLE_CODEX_REASONING_EFFORT, council_arms.CLI_MODEL_GEMINI,
               council_arms.CLAUDE_OVERRIDE_MODEL, council_arms.CLAUDE_OVERRIDE_EFFORT, council_arms.TIER)
    try:
        with tempfile.TemporaryDirectory() as _td:
            _day = Path(_td) / ".codex" / "sessions" / "2026" / "11" / "06"
            _day.mkdir(parents=True)
            _now = time.time()

            def _rollout(*rls: object, timestamp: float | None = None) -> None:
                event_ts = datetime.fromtimestamp(_now if timestamp is None else timestamp, timezone.utc).isoformat()
                _lines = ['not json "rate_limits"', json.dumps({"payload": None, "x": '"rate_limits"'})]
                _lines += [json.dumps({"timestamp": event_ts, "payload": {"rate_limits": r}}) for r in rls]
                (_day / "rollout-a.jsonl").write_text("\n".join(_lines), encoding="utf-8")

            council_arms._safe_home = lambda: _td
            _rollout({"primary": {"used_percent": 40, "resets_at": _now + 999},
                      "secondary": {"used_percent": 90, "resets_at": _now + 999}})
            _q = council_arms._quota_codex()
            assert _q["remaining"] == 0.1 and _q["window"] == "secondary", f"101a：兩視窗取較緊的，got {_q}"
            _rollout({"primary": {"used_percent": 40, "resets_at": _now + 999},
                      "secondary": {"used_percent": 100, "resets_at": _now - 10}})
            assert council_arms._quota_codex()["remaining"] == 0.6, "101b：resets_at 已過的視窗視為重置、不留死鎖"
            _rollout({"primary": {"used_percent": "40"}}, {"primary": None})
            assert council_arms._quota_codex()["remaining"] is None, "101c：型別壞的快照＝unknown、不崩"
            _rollout({"primary": {"used_percent": 40, "resets_at": _now + 999}},
                     timestamp=_now - council_arms._MAX_CODEX_QUOTA_AGE_S - 1)
            _stale = _day / "rollout-a.jsonl"
            _q = council_arms._quota_codex()
            assert _q["remaining"] is None and _q["age_s"] > council_arms._MAX_CODEX_QUOTA_AGE_S, \
                f"101c2：超過五分鐘的快照必須 unknown，got {_q}"
            _rollout({"primary": {"used_percent": 40, "resets_at": _now + 999}})
            os.utime(_stale, (_now - 1000, _now - 1000))
            assert council_arms._quota_codex()["remaining"] == 0.6, "101c3：新鮮快照仍可用"

        council_arms._resolve_trusted_binary = lambda name, env_path=None: "agy"

        _probe_timeout = []
        def _fake_agy(out: str):
            def _run_agy(*a_, **k_):
                _probe_timeout.append(k_.get("timeout"))
                return _types.SimpleNamespace(stdout=out)
            council_arms.subprocess.run = _run_agy

        for _bad in ("[]", "null", '{"command":null}', '{"command":{"data":{"groups":"x"}}}', "oops"):
            _fake_agy(_bad)
            assert council_arms._quota_agy()["remaining"] is None, f"101d：壞輸出 {_bad!r} 要回 unknown"
        _fake_agy(json.dumps({"command": {"data": {"groups": [
            {"name": "A", "buckets": [{"remaining_fraction": "x"}, {"remaining_fraction": 0.5, "window": "weekly"},
                                      {"remaining_fraction": 0.1, "window": "5h", "disabled": True}]},
            {"buckets": None}, "zz"]}}}))
        _g = council_arms._quota_agy()["groups"]
        assert _g[0]["remaining"] == 0.5 and _g[1]["remaining"] is None, f"101e：disabled 不算、缺欄位不崩，got {_g}"
        assert _probe_timeout and set(_probe_timeout) == {council_arms._QUOTA_PROBE_TIMEOUT_S}, \
            f"101e2：額度探測必須使用短逾時，got {_probe_timeout}"
        council_arms.subprocess.run = lambda *a_, **k_: (_ for _ in ()).throw(
            subprocess.TimeoutExpired(a_[0], k_["timeout"]))
        _timed_out = council_arms._quota_agy()
        assert _timed_out.get("remaining") is None and "timed out" in _timed_out.get("note", "").lower(), \
            f"101e3：慢探測必須回 unknown 並結束，got {_timed_out}"
    finally:
        council_arms._safe_home, council_arms._resolve_trusted_binary = _sh, _rb
        council_arms.subprocess.run, council_arms.CODEX_CLI_EFFORT = _run, _cl
    try:
        _ca = council_arms
        _ns = lambda **k: _types.SimpleNamespace(**{"arm": "codex", "model": "", "effort": "", "tier": "normal", **k})  # noqa: E731
        _ca.CLI_MODEL_CODEX = _ca.SLE_CODEX_REASONING_EFFORT = _ca.CLI_MODEL_GEMINI = ""
        _ca.TIER = "normal"
        assert _apply_cli_pin(_ns(effort="low")) is None
        assert all(e == "low" for _, e in _ca.resolve_model("codex").rungs), "101f：--effort 在 normal 也要蓋過階梯自帶值"
        _ca.CODEX_CLI_EFFORT = _ca.SLE_CODEX_REASONING_EFFORT = ""
        assert _apply_cli_pin(_ns(model="m-x")) is None
        assert _ca.resolve_model("codex").rungs == [("m-x", "high")] and _ca.SLE_CODEX_REASONING_EFFORT == "high", \
            "101g：只給 --model 要補 effort（不可退回 ~/.codex/config.toml）"
        assert "gpt" in (_apply_cli_pin(_ns(arm="gemini", model="gpt-oss-120b-medium")) or ""), "101h：gemini 席位擋 gpt"
        assert _apply_cli_pin(_ns(arm="gemini", model="claude-sonnet-5-5-high")) is None and _ca.CLI_MODEL_GEMINI == "claude-sonnet-5-5-high", "101i：gemini 席位可用 claude 家族"
        assert _apply_cli_pin(_ns(arm=None, model="opus", effort="high")) is None and _ca._claude_pin() == ("opus", "high"), "101j：--live-arm（無 --arm）走 claude 覆寫"
    finally:
        (council_arms.CLI_MODEL_CODEX, council_arms.SLE_CODEX_REASONING_EFFORT, council_arms.CLI_MODEL_GEMINI,
         council_arms.CLAUDE_OVERRIDE_MODEL, council_arms.CLAUDE_OVERRIDE_EFFORT, council_arms.TIER) = _env101
        council_arms.CODEX_CLI_EFFORT = _cl

    # 102：gemini 臂自動換額度群組。用「真的 _quota_agy 解析」吃 agy 形狀的 JSON（不 stub 解析函式，也不手塞 suggest——
    # 2026-11-07 drift 抓到舊版測試自己帶 suggest，真函式沒有，預濾是死碼卻全綠）。
    _ca2 = council_arms
    _sv102 = (_ca2.GEMINI_AUTO_SWITCH, _ca2._run_gemini, _ca2.CLI_MODEL_GEMINI, _ca2.TIER, _ca2.COMMAND, _ca2.GEMINI_RUNG,
              _ca2._resolve_trusted_binary, _ca2.subprocess.run)
    _seen102: list[str] = []
    _plans102: list[tuple[str, int]] = []  # (stderr 文字, 退出碼)

    def _agy_json(dead: str = "", garbage: bool = False) -> str:
        if garbage:
            return json.dumps({"command": {"data": {"groups": [{"name": "Gemini Models", "buckets": 7}, "zz", {"buckets": None}]}}})
        groups = []
        for g in ("Gemini Models", "Claude and GPT models"):
            frac = 0.0 if g == dead else 0.9
            groups.append({"name": g, "buckets": [{"id": "w", "window": "weekly", "remaining_fraction": frac},
                                                  {"id": "h", "window": "5h", "remaining_fraction": 0.5, "disabled": True}]})
        return json.dumps({"command": {"data": {"groups": groups}}})

    def _fake_run(out: str):
        _ca2.subprocess.run = lambda *a_, **k_: types.SimpleNamespace(stdout=out, stderr="", returncode=0)

    def _fake_gemini_102(prompt, cwd, result, **kw):
        _seen102.append(_ca2._gemini_model())
        err, rc = _plans102.pop(0)
        result.exit = rc
        result.raw_stderr = err
        if rc == 0:
            result.verdict_text = "gemini 臂換群組後成功、內容長度足夠通過長度閘門測試測試測試" * 2
    import types
    try:
        _ca2.GEMINI_AUTO_SWITCH = True
        _ca2.CLI_MODEL_GEMINI = ""
        _ca2.COMMAND = "review"
        _ca2._run_gemini = _fake_gemini_102
        _ca2._resolve_trusted_binary = lambda name, env_path=None: "agy"
        _ca2.TIER = "normal"
        _fake_run(_agy_json(dead="Gemini Models"))
        assert [m for m, _ in _ca2._gemini_expand([("gemini-4-hydrogen-xhigh", "")])] == [council_arms.GEMINI_FALLBACK], "102：Gemini Models 用完時所有 gemini-* 都被剔除，只剩 claude-sonnet"
        _fake_run(_agy_json(dead="Claude and GPT models"))
        assert [m for m, _ in _ca2._gemini_expand([("gemini-4-hydrogen-xhigh", "")])] == ["gemini-4-hydrogen-xhigh"], "102a：用完的群組要被預先跳過（真 _quota_agy 解析）；Claude 池用完時不留後備"
        _fake_run(_agy_json(garbage=True))
        assert _ca2._quota_agy()["groups"][0]["remaining"] is None, "102b：壞形狀（buckets 非 list、群組非 dict）不崩"
        _ca2.CLI_MODEL_GEMINI = "gpt-oss-120b-medium"
        _fake_run(_agy_json())
        assert not any(m.startswith("gpt") for m, _ in _ca2._gemini_expand([("gpt-oss-120b-medium", "")])), "102c：後備清單不得含 gpt"
        _ca2.GEMINI_AUTO_SWITCH = False
        try:
            _ca2._gemini_argv("agy", "p", Path("."))
            raise AssertionError("102c2：關掉自動換級時 gpt pin 也要被擋")
        except _ca2._ArmUnavailable:
            pass
        _ca2.GEMINI_AUTO_SWITCH = True
        _ca2.CLI_MODEL_GEMINI = ""
        _ca2.TIER = "hard"
        assert [m for m, _ in _ca2._gemini_expand([("gemini-4-neon-high", "")])] == ["gemini-4-neon-high", council_arms.GEMINI_FALLBACK], "102d：hard 的後備只有 claude-sonnet（不含同池 gemini）"
        _ca2.TIER = "saver"
        assert [m for m, _ in _ca2._gemini_expand([("gemini-4-hydrogen-high", "")])] == ["gemini-4-hydrogen-high", council_arms.GEMINI_FALLBACK], "102e：saver 同樣只退 claude-sonnet"
        _ca2.TIER = "normal"
        with tempfile.TemporaryDirectory() as td:
            _fake_run(_agy_json())
            for _stderr, _rc, _why in (("error: Individual quota reached", 3, "quota"), ("HTTP 429", 3, "429"), ("usage_limit hit", 1, "usage_limit")):
                _seen102.clear(); _plans102[:] = [(_stderr, _rc), ("", 0)]
                assert run_arm("gemini", "p", Path(td)) == EXIT_OK and len(_seen102) == 2 and _seen102[0] != _seen102[1], f"102f：{_why} 要換下一組模型，got {_seen102}"
            _seen102.clear(); _plans102[:] = [("boom", 3), ("", 0)]
            assert run_arm("gemini", "p", Path(td)) != EXIT_OK and len(_seen102) == 1, f"102g：非額度失敗不換模型，got {_seen102}"
            # 撞牆後換到不同群組（neon 撞牆 → claude-sonnet；不再試同池的 hydrogen）
            _ca2.CLI_MODEL_GEMINI = "gemini-4-neon-high"
            _seen102.clear(); _plans102[:] = [("quota reached", 3), ("", 0)]
            assert run_arm("gemini", "p", Path(td)) == EXIT_OK and _seen102[1].startswith("claude-sonnet"), f"102h：撞牆後跳到不同群組，got {_seen102}"
            # 102h2（鑑別力）：塞多級同池候選，run_arm 的「執行期剔除同池」若被刪就會多派一次 hydrogen
            _sx = _ca2._gemini_expand
            _ca2._gemini_expand = lambda r_: [("gemini-4-neon-high", ""), ("gemini-4-hydrogen-high", ""), (council_arms.GEMINI_FALLBACK, "")]
            try:
                _ca2.CLI_MODEL_GEMINI = ""
                _seen102.clear(); _plans102[:] = [("quota reached", 3), ("", 0)]
                assert run_arm("gemini", "p", Path(td)) == EXIT_OK and _seen102[-1] == council_arms.GEMINI_FALLBACK and len(_seen102) == 2 and "gemini-4-hydrogen-high" not in _seen102, f"102h2：撞牆後須剔除同池 hydrogen 直接換 claude，got {_seen102}"
            finally:
                _ca2._gemini_expand = _sx
            _ca2.CLI_MODEL_GEMINI = ""
            _ca2._quota_agy = lambda: {"groups": [{"group": n, "remaining": 0.0} for n in
                                                   ("Gemini Models", "Claude and GPT models")]}
            _seen102.clear()
            assert _ca2.run_arm("gemini", "p", Path(td)) == EXIT_RATE_LIMIT and not _seen102, "102i：全池耗盡不可派預設模型"
            assert _ca2._agy_group("custom-provider") == "unknown" and _ca2._gemini_expand([("custom-provider", "")]) == [("custom-provider", "")], "102j：未知池不能推定耗盡"
            _ca2._quota_agy = lambda: {"groups": [{"group": "Gemini 5 Ultra", "remaining": 0.0},
                                                   {"group": "Gemini Models (weekly)", "remaining": 0.5}]}
            assert _ca2._gemini_expand([("gemini-4-hydrogen-high", "")])[0][0] == "gemini-4-hydrogen-high", "102j2：未知 Gemini 群組用盡不可誤跳共用池"
            assert _ca2._group_is("GEMINI MODELS (weekly)", "Gemini Models") and not _ca2._group_is("Gemini 5 Ultra", "Gemini Models"), "102j3：已知名稱大小寫與後綴可辨識，未知名稱 fail-open"
            # 102j4（鑑別力）：三個新表 gemini 模型都屬 Gemini Models 池；該池耗盡時 hard 首選 neon 被預先剔除、只剩 claude-sonnet
            assert all(_ca2._agy_group(m_) == "Gemini Models" for m_ in ("gemini-4-hydrogen-high", "gemini-4-hydrogen-xhigh", "gemini-4-neon-high")), "102j4a：新表三個模型同池"
            _ca2._quota_agy = lambda: {"groups": [{"group": "Gemini Models", "remaining": 0.0}, {"group": "Claude and GPT models", "remaining": 0.9}]}
            _ca2.TIER = "hard"
            assert [m for m, _ in _ca2._gemini_expand([("gemini-4-neon-high", "")])] == [council_arms.GEMINI_FALLBACK], "102j4b：Gemini 池耗盡，hard 首選被剔除"
            # 102j5（鑑別力）：首選本身是 Claude 池時，同池去重不可再附 claude-sonnet
            _ca2._quota_agy = lambda: {"groups": [{"group": "Gemini Models", "remaining": 0.9}, {"group": "Claude and GPT models", "remaining": 0.9}]}
            assert _ca2._gemini_expand([("claude-opus-5-5-high", "")]) == [("claude-opus-5-5-high", "")], "102j5：同池去重"
            _ca2.TIER = "normal"
            _ca2._quota_agy = lambda: {"groups": []}
            _ca2.CLI_MODEL_GEMINI = "gpt-oss-120b-medium"
            _seen102.clear()
            assert _ca2.run_arm("gemini", "p", Path(td)) == EXIT_UNAVAILABLE and not _seen102, "102k：環境 pin GPT 直接拒絕"
            _ca2.CLI_MODEL_GEMINI = ""
            _qres = _ca2._ArmResult()
            _qres.exit = 0
            _qres.raw_stdout = json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "quota 429"}})
            assert not _ca2._gemini_quota_wall(_qres), "102l：正常正文提 quota 不可誤判"
            _qres.raw_stdout = json.dumps({"event": "result", "result": {"status": "ERROR", "error": {"message": "quota exceeded"}, "response": "partial"}})
            assert _ca2._gemini_quota_wall(_qres), "102m：exit 0 的結構化錯誤仍須換池"
            _ca2.COMMAND = "muse"
            _seen102.clear()
            def _fake_partial(_p, _cwd, res, **_kw):
                _seen102.append(_ca2._gemini_model())
                if len(_seen102) == 1:
                    res.exit = 0
                    res.raw_stdout = json.dumps({"event": "result", "result": {"status": "ERROR", "error": "quota exceeded", "response": "失敗殘文"}})
                    res.verdict_text = "失敗殘文"
                else:
                    res.exit = 0
                    res.verdict_text = "成功輸出內容足夠通過長度檢查" * 5
            _ca2._run_gemini = _fake_partial
            _out = _io.StringIO()
            with contextlib.redirect_stdout(_out):
                assert _ca2.run_arm("gemini", "p", Path(td)) == EXIT_OK
            assert len(_seen102) == 2 and "失敗殘文" not in _out.getvalue() and "成功輸出" in _out.getvalue(), "102n：部分失敗不洩漏並換池"
            for _pause_phase in ("PAUSE", "PRE_FLIGHT"):
                _seen102.clear()
                def _fake_pause(_p, _cwd, res, **_kw):
                    _seen102.append(_ca2._gemini_model())
                    res.exit = EXIT_PAUSE
                    res.phase = _pause_phase
                    res.raw_stderr = "quota exceeded"
                _ca2._run_gemini = _fake_pause
                assert _ca2.run_arm("gemini", "p", Path(td)) == EXIT_PAUSE and len(_seen102) == 1, f"102o：exit 8/{_pause_phase} 即使含 quota 也不能重試或換池"
            _seen102.clear()
            def _fake_error_event(_p, _cwd, res, **_kw):
                _seen102.append(_ca2._gemini_model())
                if len(_seen102) == 1:
                    res.exit = 1
                    res.raw_stdout = json.dumps({"event": "error", "error": {"message": "quota exceeded"}})
                else:
                    res.exit = 0
                    res.verdict_text = "第二池成功結果" * 12
            _ca2._run_gemini = _fake_error_event
            assert _ca2.run_arm("gemini", "p", Path(td)) == EXIT_OK and len(_seen102) == 2 and _seen102[0] != _seen102[1], "102p：stdout 錯誤事件直接換池，不重試同模型"
            _ca2.COMMAND = "review"
            _seen102.clear()
            def _fake_quoted_quota(_p, _cwd, res, **_kw):
                _seen102.append(_ca2._gemini_model())
                res.exit = 1
                res.raw_stdout = json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "文件引用 quota exceeded、HTTP 429"}})
                res.verdict_text = "文件引用 quota exceeded、HTTP 429"
            _ca2._run_gemini = _fake_quoted_quota
            _rc = _ca2.run_arm("gemini", "p", Path(td))
            assert _rc != EXIT_RATE_LIMIT and len(_seen102) == 1, "102q：非零退出的正常正文引用 quota 不得重試或換池"
            _seen102.clear()
            def _fake_denied_quota(_p, _cwd, res, **_kw):
                _seen102.append(_ca2._gemini_model())
                res.exit = 1
                res.turn_failed = True
                res.turn_failed_reason = "Gemini denied read tool: permission denied: C:/gemini-quota-pool-routing"
                res.raw_stderr = "permission denied C:/gemini-quota-pool-routing"
            _ca2._run_gemini = _fake_denied_quota
            assert _ca2.run_arm("gemini", "p", Path(td)) == EXIT_UNAVAILABLE and len(_seen102) == 1, "102r：拒讀 quota 路徑不可被視為額度牆"
            _seen102.clear()
            def _fake_idle_quota(_p, _cwd, res, **_kw):
                _seen102.append(_ca2._gemini_model())
                res.exit = 1
                res.idle_failed = True
                res.raw_stderr = "quota exceeded"
            _ca2._run_gemini = _fake_idle_quota
            assert _ca2.run_arm("gemini", "p", Path(td)) == EXIT_SILENT and len(_seen102) == 1, "102s：閒置失敗不可誤換池"
    finally:
        (_ca2.GEMINI_AUTO_SWITCH, _ca2._run_gemini, _ca2.CLI_MODEL_GEMINI, _ca2.TIER, _ca2.COMMAND, _ca2.GEMINI_RUNG,
         _ca2._resolve_trusted_binary, _ca2.subprocess.run) = _sv102
        _ca2._quota_agy = _qa

    # 103：模型世代檢查（同系列有更新版＝stale；同廠牌有更新一代＝older-generation）
    _mc = council_arms.models_check(["gpt-6-luna", "gpt-6.1-terra", "gemini-4-hydrogen-high", "gemini-4-neon-high", "gemini-4-gone-high"],
                                    ["gpt-6.2-terra", "gpt-6.1-terra", "gpt-6-luna", "gemini-4-hydrogen-high", "gemini-4-neon-high", "gemini-5-hydrogen-high"])
    _mcd = {x["model"]: x for x in _mc}
    assert _mcd["gpt-6.1-terra"]["status"] == "stale" and _mcd["gpt-6.1-terra"]["newer"] == ["gpt-6.2-terra"], "103a：同系列有更高版本＝stale"
    assert _mcd["gemini-4-neon-high"]["status"] == "older-generation", "103b：同廠牌有更新一代（假想 5 代）但不同系列＝older-generation（新表全是第 4 代，要放更新一代才測得到這支）"
    assert _mcd["gemini-4-hydrogen-high"]["status"] == "stale", "103b2：同系列有更高版本＝stale"
    assert _mcd["gemini-4-gone-high"]["status"] == "unavailable", "103c：代號已不在清單＝unavailable（tier 表引用的模型下架）"
    assert council_arms.models_check(["gemini-4-gone-high"], []) == [], "103d：查不到清單時不誤報 unavailable"
    assert [council_arms.model_family(a, m) for a, m in (("gemini", "claude-sonnet-5-5"), ("gemini", "gemini-4-pro"),
            ("codex", "gpt-6-luna"), ("codex", "(default)"), ("claude", ""), ("gemini", "(unknown:agy-default)"))] \
            == ["claude", "gemini", "openai", "openai", "unknown", "unknown"], \
        "103f：model_family 照實際模型名判；Gemini 臂換到 claude-* 必須記 claude"
    assert council_arms._parse_model("gemini-legacy-preview") is None, "103e 前提：此代號解析不了"
    assert council_arms.models_check(["gemini-legacy-preview"], ["gemini-4-neon-high"]) == [{"model": "gemini-legacy-preview", "status": "unavailable"}], \
        "103e：解析不了的代號也要判 unavailable（unavailable 判斷必須在 `if not pm` 之前，挪到後面就紅）"
    assert [x["status"] for x in council_arms.models_check(["gpt-6-luna"], ["gpt-6.1-terra"], check_unavailable=False)] == ["older-generation"], \
        "103f：codex 清單只含選單可見的模型，缺席不可報 unavailable"

    # 104：announce_dispatch 任何例外都不擋派臂；沒帶 --tier 要提醒
    import io
    import contextlib
    _ann = (council_arms._quota_codex, council_arms._available_models, council_arms._quota_agy,
            council_arms.CLI_MODEL_GEMINI, council_arms.CLI_MODEL_CODEX, council_arms.GEMINI_AUTO_SWITCH)
    _pol104 = (council_arms.TIERS, council_arms.MODEL_LADDER, council_arms.GEMINI_FALLBACK)
    try:
        # 104 系列測世代／下架判斷，用自己的假政策（不讀 sle_policy_defaults.json（council.models）），換模型時不會連動壞
        _lad104 = [("gpt-6.1-terra", "high"), ("gpt-6-luna", "max")]
        council_arms.TIERS = {k: {"claude": None, "codex_ladder": list(_lad104) if k != "saver" else list(reversed(_lad104)),
                                  "gemini": "gemini-4-hydrogen-xhigh"} for k in ("easy", "normal", "hard", "saver")}
        council_arms.MODEL_LADDER = list(_lad104)
        council_arms.GEMINI_FALLBACK = "claude-sonnet-5-5-high"
        council_arms.CLI_MODEL_GEMINI = council_arms.CLI_MODEL_CODEX = ""  # 未重啟的視窗可能殘留舊 pin，不隔離會讓 104c 假紅
        council_arms.GEMINI_AUTO_SWITCH = True
        council_arms._quota_codex = lambda: {"remaining": 0.1, "age_s": 5}
        council_arms._available_models = lambda arms=("codex", "gemini"): {"codex": ["gpt-6.1-terra", "gpt-6-luna"], "gemini": []}
        council_arms.TIER = "normal"
        _buf = io.StringIO()
        with contextlib.redirect_stderr(_buf):
            council_arms.announce_dispatch("codex", tier_defaulted=True)
        _txt = _buf.getvalue()
        assert "[TIER-DEFAULTED]" in _txt and "[PLAN: codex tier=normal source=tier]" in _txt and "[QUOTA-LOW]" in _txt, f"104a：提示要齊全，got {_txt}"
        council_arms._quota_codex = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
        _buf = io.StringIO()
        with contextlib.redirect_stderr(_buf):
            council_arms.announce_dispatch("codex")
        assert "[ANNOUNCE-FAILED]" in _buf.getvalue(), "104b：提示失敗要吞掉不擋派臂"
        # 104c：tier 表引用的 gemini 模型不在 agy 清單時要印 [MODEL-UNAVAILABLE]，不能被吞成 [ANNOUNCE-FAILED]
        council_arms._quota_agy = lambda: {"groups": []}
        council_arms._available_models = lambda arms=("codex", "gemini"): {"codex": ["gpt-6.1-terra"], "gemini": ["gemini-4-neon-high"]}
        council_arms.TIER = "normal"
        _buf = io.StringIO()
        with contextlib.redirect_stderr(_buf):
            council_arms.announce_dispatch("gemini")
        assert f"[MODEL-UNAVAILABLE] {council_arms.TIERS['normal']['gemini']}" in _buf.getvalue() and "[ANNOUNCE-FAILED]" not in _buf.getvalue(), f"104c：下架提示要印出，got {_buf.getvalue()}"
        # 104d：models_report 要把後備 claude-sonnet 併入檢查，note 要提 unavailable
        _rep = council_arms.models_report()
        assert any(x["model"] == council_arms.GEMINI_FALLBACK and x["status"] == "unavailable" for x in _rep["gemini"]) and "unavailable" in _rep["note"], f"104d：models_report，got {_rep}"
        assert _rep["codex"] and all(x["status"] != "unavailable" for x in _rep["codex"]), f"104d2：models_report 的 codex 不判 unavailable（清單裡沒有 luna 也只能是 older-generation），got {_rep['codex']}"
        # 104e：codex 臂的清單只含選單可見的模型，luna 缺席時不可印 [MODEL-UNAVAILABLE]
        council_arms._available_models = lambda arms=("codex", "gemini"): {"codex": ["gpt-6.1-terra"], "gemini": []}
        council_arms._quota_codex = lambda: {"remaining": 0.9, "age_s": 5}
        _buf = io.StringIO()
        with contextlib.redirect_stderr(_buf):
            council_arms.announce_dispatch("codex")
        assert "[MODEL-UNAVAILABLE]" not in _buf.getvalue() and "[ANNOUNCE-FAILED]" not in _buf.getvalue() and f"[MODEL-OLDGEN] {council_arms.TIERS['saver']['codex_ladder'][0][0]}" in _buf.getvalue(), \
            f"104e：codex 不判 unavailable、也不可因例外被吞成 ANNOUNCE-FAILED（正常應印 OLDGEN），got {_buf.getvalue()}"
        # 104g：Gemini 池高於門檻不提醒、低於門檻才提醒（門檻取自政策檔，不抄值）
        for _r, _want in ((council_arms.GEMINI_LOW_BELOW + 0.01, False), (council_arms.GEMINI_LOW_BELOW - 0.01, True)):
            council_arms._quota_agy = lambda r_=_r: {"groups": [{"group": "Gemini Models", "remaining": r_}]}
            _buf = io.StringIO()
            with contextlib.redirect_stderr(_buf):
                council_arms.announce_dispatch("gemini")
            assert ("[QUOTA-LOW]" in _buf.getvalue()) == _want, f"104g：gemini {_r:.0%} 提醒判定錯，got {_buf.getvalue()}"
        # 104i：壞政策檔必須響亮失敗（缺檔／壞 JSON／格式錯／單級階梯／門檻反序），好檔載得進來
        import sle_policy
        _good = sle_policy.defaults()["council"]["models"]
        def _bad(mut):
            d_ = json.loads(json.dumps(_good)); mut(d_)
            with tempfile.TemporaryDirectory() as td_:
                pf_ = Path(td_) / "p.json"; pf_.write_text(json.dumps(d_), encoding="utf-8")
                try:
                    council_arms._load_policy(pf_)
                except SystemExit:
                    return True
            return False
        assert council_arms._load_policy() , "104i：好檔要能載"
        for _nm, _mut in (("claude 單元素", lambda d: d["tiers"]["easy"].update(claude=["sonnet"])), ("gemini 非字串", lambda d: d["tiers"]["hard"].update(gemini=123)),
                          ("階梯字串", lambda d: d["tiers"]["easy"].update(codex_ladder=["ab", "cd"])), ("門檻 bool", lambda d: d["quota"].update(saver_below=True)),
                          ("門檻反序", lambda d: d["quota"].update(gemini_low_below=0.9)), ("單級預設階梯", lambda d: d.update(codex_default_ladder=d["codex_default_ladder"][:1])),
                          ("少一個 tier", lambda d: d["tiers"].pop("saver"))):
            assert _bad(_mut), f"104i：壞政策『{_nm}』必須被拒"
        try:
            council_arms._load_policy(Path("不存在.json")); raise AssertionError("104i：缺檔必須失敗")
        except SystemExit:
            pass
        # 104h：--difficulty 由程式套額度政策（skills 不再各抄門檻）
        council_arms._quota_codex = lambda: {"remaining": council_arms.QUOTA_SAVER_BELOW - 0.01}
        with contextlib.redirect_stderr(io.StringIO()):
            assert [council_arms.tier_for_difficulty("codex", d) for d in ("easy", "normal", "hard")] == ["easy", "saver", "saver"], "104h：codex 40% 非 easy 轉 saver"
            assert council_arms.tier_for_difficulty("claude", "normal") == "normal", "104h2：claude 不自動 saver"
            council_arms._quota_agy = lambda: {"groups": [{"group": "Gemini Models", "remaining": council_arms.QUOTA_SAVER_BELOW - 0.01}, {"group": "Claude and GPT models", "remaining": 1.0}]}
            assert [council_arms.tier_for_difficulty("gemini", d) for d in ("easy", "normal", "hard")] == ["easy", "saver", "saver"], "104h4：gemini 低於門檻非 easy 轉 saver"
            council_arms._quota_agy = lambda: {"groups": [{"group": "Gemini Models", "remaining": 0.9}, {"group": "Claude and GPT models", "remaining": 0.0}]}
            assert council_arms.tier_for_difficulty("gemini", "hard") == "hard", "104h5：只有 claude 群組低不影響 gemini"
        council_arms._quota_codex = lambda: {"remaining": None}
        assert council_arms.tier_for_difficulty("codex", "hard") == "hard", "104h3：額度不明照難度"
        # 104f：agy models 失敗時（rc≠0）stdout 裡的錯誤文字不可當成模型清單；成功時只收「代號<TAB>顯示名」行
        _sr, _rb = council_arms.subprocess.run, council_arms._resolve_trusted_binary
        try:
            council_arms._resolve_trusted_binary = lambda name, env_path=None: "agy"
            council_arms.subprocess.run = lambda *a_, **k_: types.SimpleNamespace(stdout="Error: boom\ngemini-4-neon-high\tGemini 4 Neon (High)\n", stderr="", returncode=1)
            assert _ann[1]()["gemini"] == [], "104f：agy models 失敗（rc≠0）時，即使輸出有長得像模型的行也不採信（fail-safe）"
            council_arms.subprocess.run = lambda *a_, **k_: types.SimpleNamespace(
                stdout="Fetching available models...\ngemini-4-neon-high\tGemini 4 Neon (High)\nnoise line without tab\n", stderr="", returncode=0)
            assert _ann[1]()["gemini"] == ["gemini-4-neon-high"], "104f2：只收代號<TAB>顯示名的行"
        finally:
            council_arms.subprocess.run, council_arms._resolve_trusted_binary = _sr, _rb
    finally:
        (council_arms._quota_codex, council_arms._available_models, council_arms._quota_agy,
         council_arms.CLI_MODEL_GEMINI, council_arms.CLI_MODEL_CODEX, council_arms.GEMINI_AUTO_SWITCH) = _ann
        council_arms.TIERS, council_arms.MODEL_LADDER, council_arms.GEMINI_FALLBACK = _pol104
        council_arms.TIER = "normal"

    # 105. F-051：`--merge-log`／`--live-arm` 搶在派發之前 return。與 `--arm`／`--prompt-file` 同給時
    #      必須 fail-loud（舊行為是靜默只做合併並 exit 0，臂從未被派）；兩個旗標走同一條守門，
    #      所以兩條都要測到——只測第一個等於沒修第二份。正向對照證明獨立動作單獨給時照樣跑得通。
    with tempfile.TemporaryDirectory() as td:
        _pf_105 = Path(td) / "p.md"
        _pf_105.write_text("SCAN_ROOTS：C:/sle/scripts\n- council.py:1\n", encoding="utf-8")
        _argv_105, _probe_105 = sys.argv, globals()["_live_arm_probe"]
        _hits_105 = []
        try:
            for _flag in ("--merge-log", "--live-arm"):
                sys.argv = ["council.py", _flag, "--cwd", td, "--policy-host", "claude", "--arm", "codex",
                            "--prompt-file", str(_pf_105), "--scan-root", "C:/sle/scripts"]
                _err_105 = io.StringIO()
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(_err_105):
                    _rc_105 = main()
                assert _rc_105 == EXIT_UNAVAILABLE, f"105：{_flag} 與 --arm／--prompt-file 同給應 exit {EXIT_UNAVAILABLE}，got {_rc_105}"
                _msg_105 = _err_105.getvalue()
                assert _flag in _msg_105 and "--arm" in _msg_105, f"105：{_flag} 的拒絕理由要點名衝突的旗標，got {_msg_105}"
            # 探針用 stub：本條只驗「守門沒誤擋獨立動作」這條路由，不驗探針本身對不對（那會花錢，屬 20h）
            globals()["_live_arm_probe"] = lambda cwd: _hits_105.append("probe") or EXIT_OK
            sys.argv = ["council.py", "--live-arm", "--cwd", td]
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                assert main() == EXIT_OK and _hits_105 == ["probe"], "105：只給 --live-arm 時仍要走到探針"
            sys.argv = ["council.py", "--merge-log", "--cwd", td]
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                assert main() == EXIT_OK, "105：只給 --merge-log 時仍要正常合併"
        finally:
            sys.argv = _argv_105
            globals()["_live_arm_probe"] = _probe_105

    # 106. 結構化派發介面（change council-structured-dispatch-interface）：--scan-root／模型單一入口／log 與 blocked 留痕。
    #      「範圍」（scope）與「隔離」（isolation）各自驗證、互不替代。歷史失敗字串（log.gemini.jsonl 實錄）當 fixture 重播。
    _HIST_106 = (  # 70 筆 SCAN_ROOTS 失敗裡的代表字串：說明文字寫進行內、控制字元、敏感說明
        "SCAN_ROOTS：C:\\sle （唯一允許讀取的根目錄；說明文字）\n",
        "## SCAN_ROOTS（讀取範圍）\n\n- C:/x\ty\n",
        "SCAN_ROOTS: C:/x/.rsx\run\n",
        "SCAN_ROOTS: no root list; e.g. C:/Windows is forbidden\n",
    )
    _saved_106 = (council_arms.SCAN_ROOTS[:], dict(council_arms.DISPATCH), council_arms.COMMAND, globals()["run_arm"],
                  council_arms.announce_dispatch, dict(council_arms.ISOLATION_SEEN))
    _resource_probe_106 = sle_policy.live_resource_observation
    sle_policy.live_resource_observation = lambda *a, **k: {
        "cli": {p: {"status": "available", "remaining": 1.0} for p in sle_policy.CLI_PROVIDERS},
        "web": {p: {"bridge_status": "ready"} for p in sle_policy.WEB_PROVIDERS},
    }
    _env_106 = {k: os.environ.get(k) for k in ("SLE_GEMINI_MODEL", "SLE_CODEX_MODEL", "SLE_ALLOW_PLACEHOLDER")}
    try:
        with tempfile.TemporaryDirectory() as td106:
            _root = Path(td106) / "src"
            _root.mkdir()
            (_root / "status.md").write_text("x", encoding="utf-8")
            _cwd = Path(td106) / "cwd"
            _cwd.mkdir()
            _hits: list = []
            _prompts: list = []
            globals()["run_arm"] = lambda arm, prompt, *a, **k: (_hits.append("ran"), _prompts.append(prompt), EXIT_OK)[2]
            council_arms.announce_dispatch = lambda *a, **k: None

            def _main106(prompt: str, *extra: str, cmd: str = "review") -> tuple[int, str]:
                _pf = Path(td106) / "p.md"
                _pf.write_text(prompt, encoding="utf-8")
                _saved_argv = sys.argv
                sys.argv = ["council.py", "--arm", "gemini", "--tier", "normal", "--command", cmd, "--cwd", str(_cwd),
                            "--policy-host", "claude", "--prompt-file", str(_pf), *extra]
                _e = io.StringIO()
                try:
                    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(_e):
                        _rc = main()
                finally:
                    sys.argv = _saved_argv
                return _rc, _e.getvalue()

            def _blocked_recs() -> list:
                _f = _cwd / ".rsx" / "run" / "council" / "log.gemini.jsonl"
                return [json.loads(x) for x in _f.read_text(encoding="utf-8").splitlines()] if _f.exists() else []

            # a. 歷史壞字串只是 prompt 文字：給合法 --scan-root 就照派，且不產生 blocked（舊版會被 regex 擋或誤判）
            for _h in _HIST_106:
                _hits.clear()
                _rc, _err = _main106("審查本變更\n" + _h, "--scan-root", str(_root), "--change", "chg-x", "--round", "2")
                assert _rc == EXIT_OK and _hits == ["ran"], f"106a：歷史字串不該影響派發：{_h!r} → rc={_rc} {_err}"
            assert council_arms.SCAN_ROOTS == [_root.resolve()] and council_arms.DISPATCH["change"] == "chg-x" \
                and council_arms.DISPATCH["round"] == 2 and len(council_arms.DISPATCH["prompt_hash"]) == 16, "106a：範圍與派發資訊要進全域"
            assert not _blocked_recs(), "106a：正常派發不該寫 blocked"
            assert _prompts[-1].startswith("SCAN_ROOTS（council 驗證後") and f"- {_root.resolve().as_posix()}" in _prompts[-1] \
                and "審查本變更" in _prompts[-1], "106a：驗證後的範圍必須送到席位收到的 prompt（單一權威）"
            # b. 沒給 --scan-root：擋下＋留痕；prompt 裡寫了 SCAN_ROOTS 也一樣（不再解析）
            _hits.clear()
            _rc, _err = _main106("SCAN_ROOTS：" + _root.as_posix() + "\n審查")
            assert _rc == EXIT_PAUSE and not _hits and "SCAN-ROOTS-MISSING" in _err and "--scan-root" in _err, f"106b：{_rc} {_err}"
            _r = _blocked_recs()[-1]
            assert _r["status"] == "blocked" and _r["blocked_reason"] == "scan_roots_missing" and len(_r["prompt_hash"]) == 16, f"106b：{_r}"
            # c. muse 不必給根；review 給不存在／檔案／說明文字當根 → 參數錯 exit 3 且留痕
            _hits.clear()
            assert _main106("想一下", cmd="muse")[0] == EXIT_OK and _hits == ["ran"], "106c：muse 不需要 --scan-root"
            for _bad in ("relative/dir", ".", str(_root / "status.md"), str(_root / "no_such"), "C:\\sle （唯一允許讀取的根目錄；說明文字）"):
                _hits.clear()
                _rc, _err = _main106("審查", "--scan-root", _bad)
                assert _rc == EXIT_UNAVAILABLE and not _hits and "SCAN-ROOT-REFUSED" in _err, f"106c：{_bad!r} → {_rc} {_err}"
                assert _blocked_recs()[-1]["blocked_reason"] == "scan_root_refused", "106c：被擋要留痕"
            # d. 佔位符與超長也留痕
            os.environ.pop("SLE_ALLOW_PLACEHOLDER", None)
            _rc, _err = _main106("填 {{TARGET_LABEL}}", "--scan-root", str(_root))
            assert _rc == EXIT_PAUSE and _blocked_recs()[-1]["blocked_reason"] == "placeholder_left", "106d：佔位符要留痕"
            _rc, _err = _main106("x" * 9000, "--scan-root", str(_root))
            assert _rc == EXIT_UNAVAILABLE and _blocked_recs()[-1]["blocked_reason"] == "prompt_too_long", "106d：超長要留痕"
            # d2. 回歸：被擋的派發不寫輪數帳（登記必須在所有檢查之後）；合法派發才登記
            _rl = _cwd / sle_policy.ROUND_LEDGER
            _rn = lambda: len(_rl.read_text(encoding="utf-8").splitlines()) if _rl.exists() else 0
            _rr = ("--policy-stage", "plan", "--change", "chg-void", "--round", "1")
            _n0 = _rn()
            _rc, _err = _main106("填 {{TARGET_LABEL}}", "--scan-root", str(_root), *_rr)
            assert "PLACEHOLDER-LEFT" in _err and _rn() == _n0, f"106d2：佔位符被擋不得寫輪數帳：{_err}"
            _rc, _err = _main106("審查", "--scan-root", "relative/dir", *_rr)
            assert "SCAN-ROOT-REFUSED" in _err and _rn() == _n0, f"106d2：scan-root 被擋不得寫輪數帳：{_err}"
            _rc, _err = _main106("審查", "--scan-root", str(_root), *_rr)
            assert _rc == EXIT_OK and _rn() == _n0 + 1, f"106d2：合法派發要登記（確認測試真的走得到帳）：{_rc} {_err}"
            # Trust 的本機失誤不產生全輪硬停。範圍與明訂限制仍有效。
            from unittest.mock import patch as _patch106
            _local = sle_policy.resolve(_cwd)
            _local["policy"]["governance"]["mode"] = "trust"
            with _patch106.object(council_arms, "POLICY_RESULT", _local):
                _hits.clear()
                assert _main106("問題", *_rr)[0] == 2 and not _hits
                assert _main106("太長", "--scan-root", str(_root), "--prompt-limit", "1", *_rr)[0] == 2
                with _patch106.object(council_arms, "GEMINI_PROMPT_LIMIT", 16000):
                    assert _main106("x" * 16000, "--scan-root", str(_root), *_rr)[0] == 2
                _errors = _blocked_recs()[-3:]
                assert all(r["status"] == "caller_error" for r in _errors)
                assert not sle_policy.active_hard_pauses(_errors, "same", unbound_since="2000-01-01")
                assert _rn() == _n0 + 1 and not _hits
                assert _main106("{{TEXT}}" + "x" * 10467, "--scan-root", str(_root), *_rr)[0] == EXIT_OK
                assert _hits == ["ran"] and _rn() == _n0 + 2
            # e. 範圍（scope）與隔離（isolation）分開驗證
            council_arms.COMMAND = "review"
            _gv = council_arms._gemini_argv("agy", "p", _cwd, [_root])
            assert [_gv[i + 1] for i, x in enumerate(_gv) if x == "--add-dir"] == [str(_cwd), str(_root)], "106e-scope：roots 進 --add-dir"
            assert council_arms.ISOLATION_SEEN["gemini"] == {"write_restriction_requested": True, "read_confined": False}, "106e-isolation：gemini 唯讀旗標"
            _ca = council_arms._codex_argv("codex")
            assert council_arms.isolation_of("codex", _ca)["write_restriction_requested"] is True, "106e：codex read-only sandbox"
            _mut = [x for x in _ca if x not in ("--sandbox", "read-only")]
            assert council_arms.isolation_of("codex", _mut)["write_restriction_requested"] is False, "106e：拿掉 sandbox 旗標 isolation 必須變紅"
            assert council_arms.isolation_of("gemini", [x for x in _gv if x != "plan"])["write_restriction_requested"] is False, "106e：gemini 缺 plan 要變紅"
            assert council_arms.isolation_of("claude", ["claude", "-p"])["write_restriction_requested"] is False, "106e：claude 缺 plan 要變紅"
            # f. 模型單一入口：來源／env 退役
            council_arms.TIER = "normal"
            _q_106 = (council_arms._quota_agy, council_arms._available_models)  # 離線確定性：不真呼 agy
            council_arms._quota_agy = lambda: {"groups": [{"group": "Gemini Models", "remaining": 0.9}]}
            council_arms._available_models = lambda arms=("codex", "gemini"): {}
            os.environ["SLE_GEMINI_MODEL"] = "stale-pin-x"
            os.environ["SLE_CODEX_MODEL"] = "stale-pin-y"
            assert council_arms.resolve_model("gemini").rungs[0][0] != "stale-pin-x" and council_arms.resolve_model("gemini").source == "tier", "106f：舊 env 不得影響路由"
            assert all(m != "stale-pin-y" for m, _ in council_arms.resolve_model("codex").rungs), "106f：舊 codex env 不得影響路由"
            assert set(council_arms.retired_env_notices()) >= {"SLE_GEMINI_MODEL", "SLE_CODEX_MODEL"}, "106f：要偵測殘留"
            assert not (set(council_arms.RETIRED_MODEL_ENV) & set(council_arms._codex_env())), "106f：codex 子程序 env 不得帶退役變數"
            assert not (set(council_arms.RETIRED_MODEL_ENV) & set(council_arms._claude_env())), "106f：claude 子程序 env 不得帶退役變數"
            _eb = io.StringIO()
            with contextlib.redirect_stderr(_eb):
                _saved_106[4]("gemini")
            assert "[ENV-IGNORED] SLE_GEMINI_MODEL=stale-pin-x" in _eb.getvalue() and "source=tier" in _eb.getvalue(), f"106f：{_eb.getvalue()[:300]}"
            _cm, _gm = council_arms.CLI_MODEL_CODEX, council_arms.CLI_MODEL_GEMINI
            try:
                council_arms.CLI_MODEL_CODEX = "cli-m"
                assert council_arms.resolve_model("codex").source == "--model", "106f：--model 來源"
            finally:
                council_arms.CLI_MODEL_CODEX, council_arms.CLI_MODEL_GEMINI = _cm, _gm
            # g. 每筆 log 帶 prompt_hash／change／round／scan_roots／ignored_env（不存 prompt 原文）
            council_arms.DISPATCH.update(change="chg-x", round=2)
            council_arms._log(_cwd, {"arm": "gemini", "status": "ok", "exit": 0})
            _r = _blocked_recs()[-1]
            assert _r["prompt_hash"] and _r["change"] == "chg-x" and _r["round"] == 2 and _r["scan_roots"] == [str(_root.resolve())] \
                and _r["scope_enforced"] is False and {"SLE_CODEX_MODEL", "SLE_GEMINI_MODEL"} <= set(_r["ignored_env"]), f"106g：{_r}"
            assert "審查" not in json.dumps(_r, ensure_ascii=False), "106g：log 不得存 prompt 原文"
    finally:
        sle_policy.live_resource_observation = _resource_probe_106
        council_arms.SCAN_ROOTS[:] = _saved_106[0]
        council_arms.DISPATCH.update(_saved_106[1])
        council_arms.COMMAND = _saved_106[2]
        globals()["run_arm"] = _saved_106[3]
        council_arms.announce_dispatch = _saved_106[4]
        council_arms.ISOLATION_SEEN.clear()
        council_arms.ISOLATION_SEEN.update(_saved_106[5])
        if "_q_106" in locals():
            council_arms._quota_agy, council_arms._available_models = _q_106
        for _k, _v in _env_106.items():
            os.environ.pop(_k, None) if _v is None else os.environ.__setitem__(_k, _v)

    print("council.py self-check OK")
    return EXIT_OK


def _apply_cli_pin(a: argparse.Namespace) -> str | None:
    """`--model`／`--effort` 明指：優先於環境變數與 tier。回傳非空字串＝拒絕（理由）。
    codex：模型走既有 pin 通道（CLI_MODEL_CODEX）；pin 時 `_codex_argv` 只讀 SLE_CODEX_REASONING_EFFORT，
    所以沒給 effort 時補 環境變數 ＞ tier ＞ 階梯第一級，避免退回使用者 ~/.codex/config.toml 的 effort。
    gemini：使用者 2026-11-06 定案可用 claude 家族、不可用 gpt（agy 的 Claude and GPT 群組共用額度）。"""
    if not (a.model or a.effort):
        return None
    arm = a.arm or "claude"  # --live-arm 沒帶 --arm：探針跑的是 claude 臂
    if arm == "codex":
        ca = council_arms
        ca.CODEX_CLI_EFFORT = a.effort
        if a.model:
            ca.CLI_MODEL_CODEX = a.model
            ca.SLE_CODEX_REASONING_EFFORT = (a.effort or ca.SLE_CODEX_REASONING_EFFORT
                                             or (ca.TIERS[a.tier]["codex_ladder"] or ca.DEFAULT_MODEL_LADDER)[0][1])
        elif a.effort:
            ca.SLE_CODEX_REASONING_EFFORT = a.effort
    elif arm == "gemini":
        if a.model.strip().lower().startswith("gpt"):
            return f"gemini 席位不可用 gpt 系列模型（--model {a.model}）"
        council_arms.CLI_MODEL_GEMINI = a.model or council_arms.CLI_MODEL_GEMINI
        if a.effort:
            print("[EFFORT-IGNORED: gemini] agy 的思考程度是模型名後綴，--effort 不生效", file=sys.stderr)
    else:
        council_arms.CLAUDE_OVERRIDE_MODEL, council_arms.CLAUDE_OVERRIDE_EFFORT = a.model, a.effort
    return None


def main() -> int:
    if os.environ.get(COUNCIL_NESTED_ENV) == "1":
        print(
            f"[ARM-UNAVAILABLE] nested council invocation blocked: {COUNCIL_NESTED_ENV}=1",
            file=sys.stderr,
        )
        return EXIT_UNAVAILABLE
    council_arms.DISPATCH["dispatch_id"] = ""  # 每次 main() 一個新的派發身分（程式化重用同行程時不跨派發共用）
    ap = argparse.ArgumentParser(description="sle 雙臂對抗審查（harden v2）", allow_abbrev=False)  # 縮寫會繞過啟動前的政策旗標預掃
    ap.add_argument("--arm", choices=list(council_shared.CLI_ARMS))
    ap.add_argument("--prompt-file")
    ap.add_argument("--cwd", default=".")
    ap.add_argument("--timeout", type=int, default=None,
                    help="已退役（2026-09-29）：不再有總時長上限，傳非零值才印提示（傳 0 不印，self-check 79b）；"
                         "時間型截斷只剩 SLE_IDLE_TIMEOUT_S")
    ap.add_argument("--prompt-limit", type=int, default=None,
                    help="明訂 prompt-file 字元上限，未指定時 Guarded 預設 8000，Trust 依傳輸端限制")
    ap.add_argument("--min-chars", type=int, default=None,
                    help="覆寫短答門檻。Guarded 預設 50，Trust 或 muse 預設 0。空白仍判無答案。")
    ap.add_argument("--early-fail-s", type=int, default=None,
                    help="覆寫 EARLY_FAIL_S（default 60、優先於 env SLE_EARLY_FAIL_S）；--command muse 時自動為 0"
                         "（muse 會呼叫工具深挖、期間無 stdout）。add-muse-command 加")
    ap.add_argument("--command", type=_normalize_command, choices=sorted(COUNCIL_COMMANDS), default="review",
                    help="caller identity：review（預設，向後相容）/ drift_hunt（接受 drift-hunt）/ muse。"
                         "非 review 時 live/trace 檔名帶前綴；所有 log rec 皆含此欄位供合併過濾。add-muse-command 加")
    ap.add_argument("--tier", choices=["easy", "normal", "hard", "saver"], default=None,
                    help="題目難度（主 agent 判斷）：easy 省、hard 用最強模型與較高思考程度（各臂對照表見 council.md）；額度門檻見 sle_policy_defaults.json（council.models）（不抄數字）；saver "
                         "時用較便宜的模型（codex 開滿思考；各 tier 實際模型看 --quota 輸出的 tiers）；不帶會在 stderr 印 [TIER-DEFAULTED] 提醒並用 normal。準則見 skills/about/references/council.md")
    ap.add_argument("--difficulty", choices=["easy", "normal", "hard"], default=None,
                    help="只報難度，額度政策由本程式套用（codex／gemini 剩餘低於 saver 門檻且非 easy → saver，印 [TIER-AUTO]；claude 查不到額度＝照難度）；"
                         "與 --tier 擇一，--tier 是明指、不再自動調整")
    ap.add_argument("--model", default="", help="明指該臂模型（優先於環境變數與 tier）；查完 --quota 後由主 agent 決定")
    ap.add_argument("--effort", default="", help="明指思考程度（codex／claude 用；agy 的思考程度是模型名後綴，忽略此值）")
    ap.add_argument("--scan-root", action="append", default=[], metavar="ABS_DIR",
                    help="任務讀取範圍（可重複；review／drift_hunt 必給）。只是任務範圍、不是權限隔離；"
                         "prompt 內的 SCAN_ROOTS 文字不再解析")
    ap.add_argument("--change", default="", help="這次派發屬於哪個 change（寫進 log，量重複派臂用）")
    ap.add_argument("--policy-stage", default=None, choices=list(("plan", "ship", "review", "drift_hunt", "muse")), help="本次派發屬於哪個階段（政策檢查用；沒給就以 --command 當階段）")
    ap.add_argument("--policy-host", default=None, choices=("claude", "codex", "gemini", "agy"), help="目前主駕駛宿主；CLI 派發以同一 dispatch-plan 排除自審與不合格席位")
    ap.add_argument("--policy-run-id", default=None, help="用該輪鎖定的政策（sle_policy.py lock）載入模型表；council.py 啟動前就已讀取，這裡只是讓 argparse 認得")
    ap.add_argument("--round", type=int, default=None, help="該 change 的審查輪次（寫進 log）")
    ap.add_argument("--quota", action="store_true", help="印出各臂剩餘額度與建議（JSON，唯讀、不花額度）後結束")
    ap.add_argument("--route-ssot", default=None, help="Headroom route SSOT absolute path")
    ap.add_argument("--self-check", action="store_true")
    ap.add_argument("--live-arm", action="store_true",
                    help="真呼一次 claude 臂探針（**會花錢**，費用依模型與使用量而變，扣訂閱附的 Platform API 促銷額度）："
                         "驗 spawn／憑證來源／plugin 載入——離線 self-check stub 掉、驗不到的那三項。需 --cwd。")
    ap.add_argument("--merge-log", action="store_true",
                    help="把 per-arm log 合併進 master log.jsonl（程式碼原生實作，只需 --cwd）。"
                         "cut-prompt-duplication-and-grill-explore 加")
    a = ap.parse_args()
    if a.self_check:
        return _self_check()
    if a.quota:
        # These read-only reports launch independent local agy probes; overlap them to
        # avoid serial CLI startup latency while keeping every value freshly observed.
        with ThreadPoolExecutor(max_workers=2) as _pool:
            _quota_future = _pool.submit(council_arms.quota_report)
            _models_future = _pool.submit(council_arms.models_report)
            _rep = _quota_future.result()
            _rep["models"] = _models_future.result()
        _rep["tiers"] = council_arms.tiers_report()
        print(json.dumps(_rep, ensure_ascii=False, indent=2))
        return EXIT_OK
    if a.difficulty and a.tier:
        ap.error("--difficulty 與 --tier 擇一")
    if a.difficulty:
        a.tier = council_arms.tier_for_difficulty(a.arm, a.difficulty)
    if not a.change and not council_arms.session_tag():  # 缺少歸屬資訊時提醒帶 --change，Guarded 帳本不計此席
        print("[UNATTRIBUTED] 這次派發沒有 --change，也沒有對話標記，Guarded 帳本無法歸屬，不計此席。研究 Goal 請帶 --change <研究目錄名>", file=sys.stderr)
    tier_defaulted = a.tier is None
    a.tier = a.tier or "normal"
    council_arms.TIER = a.tier  # 必須早於 --live-arm 早退，否則探針永遠只跑 normal
    bad_pin = _apply_cli_pin(a)
    if bad_pin:
        print(f"[PIN-REFUSED] {bad_pin}（不派臂、不算輪、不是臂故障）", file=sys.stderr)
        return EXIT_UNAVAILABLE
    try:
        cwd = _checked_cwd_arg(a.cwd)
    except _ArmUnavailable as exc:
        print(f"[CWD-REFUSED] --cwd 被守門擋下：{exc}（不算輪、不是臂故障、不補位）", file=sys.stderr)
        return EXIT_UNAVAILABLE
    # `--live-arm`／`--merge-log` 是獨立動作，它的 `return` 排在派發之前：與 `--arm`／`--prompt-file`
    # 同給時會靜默只做自己那件事就 exit 0，臂從未被派出（F-051）。兩個旗標共用同一條守門——同一缺陷
    # 有第二份時只堵第一個等於沒修。
    # ponytail: 只蓋這兩個旗標；`--quota`／`--self-check` 是同形的早退，但它們是文件寫明的唯讀報告模式、
    #           不是派發替代品。要擴大就把清單加長，別再各寫一條 if。
    _solo_flag = next((f for f, on in (("--live-arm", a.live_arm), ("--merge-log", a.merge_log)) if on), None)
    if _solo_flag and (a.arm or a.prompt_file):
        print(f"[FLAG-CONFLICT] {_solo_flag} 是獨立動作，不能與 --arm／--prompt-file 同給：它搶在派發之前 return，"
              f"臂從未派出卻 exit 0（F-051）。拆成兩次呼叫。", file=sys.stderr)
        return EXIT_UNAVAILABLE
    if a.live_arm:
        return _live_arm_probe(cwd)
    if a.merge_log:
        return _merge_log(cwd)
    if not a.arm or not a.prompt_file:
        ap.error("--arm 與 --prompt-file 必填")
    # 政策強制：CLI 席被政策關掉（seats.<arm>.enabled=false 或該階段 dispatch=off）就拒絕派發，不靠技能自律
    # 研究派發與 Council 各有自己的 ID。只把關聯留在本程序，不傳入席位。
    council_arms.DISPATCH.pop("research", None)
    if seat := os.environ.pop("SLE_RESEARCH_DISPATCH_ID", ""):
        council_arms.DISPATCH["research"] = {"dispatch_id": seat, "host": a.policy_host}
    import sle_policy
    _res = None
    try:
        _res = council_arms.POLICY_RESULT or sle_policy.resolve(cwd, run_id=os.environ.get("SLE_POLICY_RUN_ID") or None)
        _pol = _res["policy"]
        os.environ["SLE_POLICY_SHA"] = _res["sha"]
        # 同次派發沿用原認領、宿主及資源觀測。送件前只重驗授權，不啟動另一輪探測。
        _gate = dict(stage=a.policy_stage or a.command, cwd=str(cwd), run_id=os.environ.get("SLE_POLICY_RUN_ID"),
                     command=a.command, host=a.policy_host)
        _observed = {}
        _why = sle_policy.check_cli_dispatch(_pol, a.arm, **_gate, resolved=_observed)
    except sle_policy.PolicyError as e_:
        _why = f"政策無法解析：{e_}"
    if "research" in council_arms.DISPATCH:
        # 送前拒絕也要能與原研究請求對帳。沿用同一份提示，避免二次讀取。
        prompt = Path(a.prompt_file).read_text(encoding="utf-8")
        council_arms.DISPATCH["research"]["prompt_sha256"] = hashlib.sha256(prompt.encode()).hexdigest()
    if _why:
        print(f"[POLICY-DENIED] {a.arm}：{_why}", file=sys.stderr)
        _kind = getattr(_why, "kind", "usage")  # 結構化分類（sle_policy.Denial），不靠訊息字串
        if _kind == "usage":
            if "research" in council_arms.DISPATCH and _res and _res.get("locked"):
                council_arms.COMMAND = a.command
                council_arms._log(cwd, {"ts": datetime.now(timezone.utc).isoformat(), "arm": a.arm,
                    "phase": "policy_gate", "status": "caller_error", "exit": 2, "elapsed_s": 0.0,
                    "stderr_head": str(_why)[:300]})
            return 2  # 用法／政策錯誤：同 argparse 用法錯誤碼，不記帳、不補位；4 是已停用碼位
        council_arms.COMMAND = a.command  # 留痕要帶 command／change／round，同 run 的資源記憶與 v1 補位配對才對得上
        council_arms.DISPATCH.update(change=a.change, round=a.round)
        _row = {"ts": datetime.now(timezone.utc).isoformat(), "arm": a.arm, "phase": "policy_gate", "elapsed_s": 0.0,
                "stderr_head": _why[:300]}
        if _kind == "pause":  # 硬煞車（同 run 的 pause／blocked／log 無法確認）或 required 席不可用：停研究。只留痕，不新寫硬煞車
            council_arms._log(cwd, {**_row, "status": "gate_paused", "exit": EXIT_PAUSE, "blocked_reason": "policy_gate_pause"})
            return EXIT_PAUSE
        # unavailable：該臂此刻不可用（額度耗盡／探測明確不可用／同 run 重試上限）：記 unavailable 讓同 run 規劃補位，回臂故障碼
        council_arms._log(cwd, {**_row, "status": "unavailable", "exit": EXIT_UNAVAILABLE, "turn_failed_reason": "resource_not_selected"})
        return EXIT_UNAVAILABLE
    council_arms.COMMAND = a.command
    trust = _pol["governance"]["mode"] == "trust"
    if a.command == "muse":  # 發想不套 review 專用的三道檢查；呼叫端顯式傳的值仍優先
        a.prompt_limit = 0 if a.prompt_limit is None else a.prompt_limit
        a.min_chars = 0 if a.min_chars is None else a.min_chars
        a.early_fail_s = 0 if a.early_fail_s is None else a.early_fail_s
    if a.route_ssot is not None:
        council_shared.ROUTE_SSOT = a.route_ssot
    if a.early_fail_s is not None:
        council_arms.EARLY_FAIL_S = a.early_fail_s
    council_arms.MIN_VERDICT_CHARS = (a.min_chars if a.min_chars is not None else
                                       0 if trust else council_arms.DEFAULT_MIN_CHARS)
    if "research" not in council_arms.DISPATCH:
        prompt = Path(a.prompt_file).read_text(encoding="utf-8")
    council_arms.DISPATCH.update(prompt_hash=hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16],
                                 change=a.change, round=a.round)

    def _blocked(tag: str, code: int, msg: str, reason: str) -> int:
        print(f"[{tag}: {a.arm}] {msg}", file=sys.stderr)
        # 此處尚未登記輪次或交付供應者。輸入修正不影響其他派件。
        if trust:
            code = 2
        council_arms.log_blocked(cwd, a.arm, reason, code, msg, caller_error=trust)
        return code

    try:
        council_arms.SCAN_ROOTS[:] = [_resolve_scan_root(r) for r in a.scan_root]
    except _ArmUnavailable as exc:
        return _blocked("SCAN-ROOT-REFUSED", EXIT_UNAVAILABLE,
                        f"--scan-root 被守門擋下：{exc}（參數錯，不算輪、不是臂故障、不補位）", "scan_root_refused")
    if a.command in ("review", "drift_hunt") and not council_arms.SCAN_ROOTS:
        return _blocked("SCAN-ROOTS-MISSING", EXIT_PAUSE,
                        "不派臂：review／drift_hunt 必須用 --scan-root <絕對目錄> 宣告讀取範圍（可重複）；"
                        "prompt 內的 SCAN_ROOTS 文字已不再解析（不算輪、不是臂故障、不補位）", "scan_roots_missing")
    leftover = sorted(set(re.findall(r"\{\{[A-Z][A-Z0-9_]{2,}\}\}", prompt)))
    if not trust and leftover and os.environ.get("SLE_ALLOW_PLACEHOLDER") != "1":
        return _blocked("PLACEHOLDER-LEFT", EXIT_PAUSE,
                        f"不派臂：prompt 還有沒填的範本空格 {leftover}；填完再派"
                        f"（不算輪、不是臂故障、不補位；審查對象本身就含這種字串時設 SLE_ALLOW_PLACEHOLDER=1）", "placeholder_left")
    limit = a.prompt_limit
    if limit is None:
        limit = 0 if trust and "SLE_PROMPT_LIMIT" not in os.environ else SLE_PROMPT_LIMIT_DEFAULT
    if limit > 0 and len(prompt) > limit:
        return _blocked("PROMPT-LIMIT" if trust else "ARM-UNAVAILABLE", EXIT_UNAVAILABLE,
                        f"prompt-file 字元數 {len(prompt)} > {limit} 上限；file-path mode 該列路徑 + 摘要、不貼全文。"
                        f"修法：縮摘要 / 列檔案路徑讓 reviewer 自讀 / --prompt-limit N 覆寫（debug only）", "prompt_too_long")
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
            f"唯一的時間型截斷是閒置 {council_arms.IDLE_TIMEOUT_S}s（SLE_IDLE_TIMEOUT_S）",
            file=sys.stderr,
        )
    if council_arms.SCAN_ROOTS:  # 範圍只有一個權威：council 驗證過的 --scan-root，自動送給三臂（prompt 內舊宣告僅是文字）
        prompt = ("SCAN_ROOTS（council 驗證後的唯一權威讀取範圍；以此為準，prompt 內其他 SCAN_ROOTS 字樣只是說明）：\n"
                  + "".join(f"- {r.as_posix()}\n" for r in council_arms.SCAN_ROOTS) + "\n" + prompt)
    if trust and a.arm == "gemini" and 0 < council_arms.GEMINI_PROMPT_LIMIT < len(prompt):
        return _blocked("PROMPT-LIMIT", 2, "含讀取範圍的派文超過 agy 傳輸限制，請改用檔案引用", "prompt_too_long")
    admitted = []
    _cap = sle_policy.check_round_budget(_pol, cwd, _gate["stage"], a.change, a.round, a.arm, a.command, admitted=admitted)
    if _cap:  # 輪數上限：其他檢查都過了才記 admission，被擋的派發不佔額度；不寫 blocked 列（那會變成同 run 硬煞車）
        print(f"[ROUND-CAP: {a.arm}] {_cap}（不派臂、不補位）", file=sys.stderr)
        return EXIT_PAUSE if getattr(_cap, "kind", "usage") == "pause" else 2
    council_arms.announce_dispatch(a.arm, tier_defaulted)
    council_arms.DISPATCH["gate"] = {**_gate, **_observed}
    council_arms.DISPATCH["admitted"] = admitted
    try:
        return run_arm(a.arm, prompt, cwd, enforce_recovery=bool(council_shared.ROUTE_SSOT))
    finally:
        council_arms.DISPATCH.pop("gate", None)
        council_arms.DISPATCH.pop("admitted", None)


if __name__ == "__main__":
    sys.exit(main())
