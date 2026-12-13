#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""council.py 的三臂外層殼——從 council.py 搬出（系統性重構 0.8.85）。

codex / gemini(agy) / claude 三條臂各自的 argv、env、執行與輸出解析，以及三臂共用的
派工骨架（`run_arm`／`_run_one`／`_run_rung`／`_route_command`：階梯換級、重試、超時、
可信執行檔解析）。骨架與被 self-check 換掉的那 7 個 runner **必須同住本檔**：
偽裝品綁的是定義所在模組，呼叫端若住在別檔 fake 就打不到，self-check 會綠著測真派工
（design D2a、F-031）。共用常數與協作者經 `council_shared` 取用，本檔不準
`import council`（design D8）。

"""
from __future__ import annotations

import contextlib
import hashlib
import json
import locale
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import council_shared
from council_shared import (
    _SecureDirectory,
    _check_scan_root,
    _claude_arm_api_key,
    _usable_base_dir,
    _safe_home,
    _ArmUnavailable,
    _private_temp_subdirectory,
)

MIN_VERDICT_CHARS = DEFAULT_MIN_CHARS = 50


TRACE_CAP_BYTES = 1024 * 1024


# 任務讀取範圍：main() 由 `--scan-root` 填入（比照 COMMAND 的 module global）。這只是「任務要讀哪」，
# 不是權限隔離；隔離由 `isolation_of()` 從實際 argv 另行驗證。prompt 文字裡的 SCAN_ROOTS 行不再解析。
SCAN_ROOTS: list[Path] = []


def _validated_scan_roots() -> list[Path]:
    """唯讀席位實際要讀的根目錄：`--scan-root` 逐條過 `_check_scan_root`（只擋結構問題）。"""
    if COMMAND.replace("-", "_") in {"review", "drift_hunt"} and not SCAN_ROOTS:
        raise _ArmUnavailable("council seat has no --scan-root")
    return [_check_scan_root(root) for root in SCAN_ROOTS]


EXIT_OK = 0


EXIT_UNAVAILABLE = 3


# 4 已停用（原 EXIT_TIMEOUT）：總時長上限 2026-09-29 移除，碼位保留不重用，避免舊 log 被誤讀。
EXIT_WEAK = 5


EXIT_RATE_LIMIT = 6


EXIT_SILENT = 7


EXIT_PAUSE = 8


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


# 模型只由 `--model`（main() 寫入）／TIERS 決定。舊環境變數 SLE_GEMINI_MODEL／SLE_CODEX_MODEL 已退役：
# 不讀、只診斷（`retired_env_notices`），並從臂子程序 env 剝除。
CLI_MODEL_GEMINI = ""
RETIRED_MODEL_ENV = ("SLE_GEMINI_MODEL", "SLE_CODEX_MODEL", "SLE_CODEX_REASONING_EFFORT")  # 殘留的舊視窗環境變數會蓋掉 tier 的 effort，一律退役；改用 --effort


def retired_env_notices() -> dict[str, str]:
    """目前行程環境裡殘留的已退役模型 pin（舊視窗常見）；只供診斷與 log，不影響路由。"""
    return {k: os.environ[k].strip() for k in RETIRED_MODEL_ENV if os.environ.get(k, "").strip()}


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


POLICY_RESULT: dict | None = None


def _load_policy(path: Path | None = None) -> dict:
    """council.models 的載入：預設讀 sle_policy 的分層生效值（預設＋全域＋專案＋SLE_POLICY_SET）；
    給 path 時只讀該檔當模型表（自檢用壞檔）。驗證只有一份，在 sle_policy.validate_models。"""
    import sle_policy
    try:
        if path is None:
            global POLICY_RESULT  # 只解析一次：模型表與 council.py 的派發檢查／policy_sha 用同一份結果
            POLICY_RESULT = sle_policy.resolve(os.environ.get("SLE_POLICY_CWD") or None, run_id=os.environ.get("SLE_POLICY_RUN_ID") or None)
            return POLICY_RESULT["policy"]["council"]["models"]
        d = json.loads(path.read_text(encoding="utf-8"))
        sle_policy.validate_models(d)
        return d
    except (OSError, ValueError, sle_policy.PolicyError) as e:
        print(f"[POLICY-DENIED] 政策載入失敗：{e}", file=sys.stderr)
        raise SystemExit(2)  # 與 council.py 的政策拒絕同碼；不是 1


_POLICY = _load_policy()
CLI_MODEL_CODEX = ""


SLE_CODEX_REASONING_EFFORT = ""  # 已退役：不讀環境變數，恆為空（自檢可注入測 argv 組裝）；effort 只來自 --effort 或 tier


SLE_CODEX_PROFILE = os.environ.get("SLE_CODEX_PROFILE", "").strip()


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
# 2026-11-07 使用者定案改成依難度分級（取代 9/19「一律 Luna」與 9/30 的 luna/xhigh）：normal＝Terra(6.1)/high，
# 第二級備援 Luna/max；easy／saver 與 hard 的階梯在 TIERS["codex_ladder"]。備援一律是另一個模型，不因單一渠道
# 掛掉就整臂消失（2026-08-06 假熔斷教訓）。Sol 只給 hard（使用者明指）；舊一代 Sol 仍禁用（self-check 48）。
# 模型表在 sle_policy_defaults.json（council.models）（唯一權威）；下面的變數由它載入。決策歷史見 git log 與 council.md。
DEFAULT_MODEL_LADDER = [tuple(x) for x in _POLICY["codex_default_ladder"]]


# 舊 env `CLI_MODEL_CODEX_LADDER` 於 0.8.85（refactor-python-side）整條退役：不再讀取、
# 不再提示，設了也和沒設一樣。自動路由固定用上面的兩級；要單模型驗證請設 CLI_MODEL_CODEX。
MODEL_LADDER = list(DEFAULT_MODEL_LADDER)


# add-muse-command：caller identity，只有單一 process 跑單一 (arm, command)、故用 module
# global 而非逐層傳參（ponytail：council.py 每次調用只服務一組 arm+command，不需要線程隔離）。
# main() 依 --command 覆寫；預設 "review" 保持既有 live/trace/self-check 檔名不變。
COMMAND = "review"


# 難度分級：主 agent 依題目難度在呼叫 council.py 時帶 `--tier`；預設 normal＝分級前的行為。
# 優先序：`--model`／`--effort`（主代理明指）＞ 環境變數（CLI_MODEL_CODEX／
# CLI_MODEL_GEMINI）＞ 本表 ＞ 階梯自帶值。模型名只放程式、各宿主 manifest 都不得含具體模型名。
# gemini 的思考程度是模型名後綴（agy models），故不另傳 --effort；tier 一律明指模型。
# codex_ladder=None＝用 MODEL_LADDER（只有 normal）；claude=None＝用 CLAUDE_ARM_MODEL／CLAUDE_ARM_EFFORT 常數（normal）。
# ponytail: 本表手維護，新模型上線要手改；gemini 名稱以 `agy models` 為準。
TIER = "normal"
TIERS = {k: {"claude": tuple(v["claude"]) if v["claude"] else None,
             "codex_ladder": [tuple(x) for x in v["codex_ladder"]] if v["codex_ladder"] else None,
             "gemini": v["gemini"]} for k, v in _POLICY["tiers"].items()}
GEMINI_FALLBACK = _POLICY["gemini_fallback"]  # gemini 臂唯一後備（同池 gemini 不互為後備）

# 主 agent 查完 `--quota` 後可用 `--model`／`--effort` 明指。claude 走這兩個全域；codex 的 effort 走
# CODEX_CLI_EFFORT（`resolve_model` 用它蓋過階梯自帶值）、模型由 main() 設 CLI_MODEL_CODEX（等同 pin）；
# gemini 由 main() 設 CLI_MODEL_GEMINI。
CLAUDE_OVERRIDE_MODEL = ""
CLAUDE_OVERRIDE_EFFORT = ""
CODEX_CLI_EFFORT = ""


def _claude_pin() -> tuple[str, str]:
    m, e = TIERS[TIER]["claude"] or (CLAUDE_ARM_MODEL, CLAUDE_ARM_EFFORT)
    return (CLAUDE_OVERRIDE_MODEL or m, CLAUDE_OVERRIDE_EFFORT or e)


# --quota：codex／Gemini 低於 saver 門檻建議 saver，Gemini 另在更低的提醒門檻多印警告（門檻在 sle_policy_defaults.json（council.models））。
QUOTA_SAVER_BELOW = _POLICY["quota"]["saver_below"]
GEMINI_LOW_BELOW = _POLICY["quota"]["gemini_low_below"]
_MAX_CODEX_QUOTA_AGE_S = 300
_QUOTA_PROBE_TIMEOUT_S = 8
_AGY_GROUP_MODELS = {  # agy 額度群組 → 可用的模型代號前綴（各群組額度互相獨立）
    "Gemini Models": "gemini-*",
    # 使用者 2026-11-06 定案：gemini 席位其他群組用完時可用 claude 家族、不可用 gpt（council.py 會擋 gpt-*）。
    # 用了 claude 家族＝同源，報告要註明（Claude 開車時不再是獨立視角）。
    "Claude and GPT models": "claude-*（不含 gpt-oss；同源，報告要註明）",
}


def _is_num(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _quota_codex() -> dict:
    """讀 ~/.codex/sessions 最新 rollout 內最後一筆 rate_limits；是「上次用 codex 時」的快照，附 age_s。
    primary／secondary 兩個視窗取剩餘較少的；視窗的 resets_at 已過＝該視窗已重置，視為滿額（不留死鎖）。"""
    try:
        now = time.time()
        files = sorted(Path(_safe_home() or ".").glob(".codex/sessions/*/*/*/rollout-*.jsonl"),
                       key=lambda p: p.stat().st_mtime)
        for f in reversed(files[-5:]):
            try:
                lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for ln in reversed(lines):
                if '"rate_limits"' not in ln:
                    continue
                try:
                    obj = json.loads(ln)
                except ValueError:
                    continue
                payload = obj.get("payload") if isinstance(obj, dict) else None
                rl = payload.get("rate_limits") if isinstance(payload, dict) else None
                if not isinstance(rl, dict):
                    continue
                event_ts = obj.get("timestamp")
                if not isinstance(event_ts, str):
                    return {"remaining": None, "source": "codex-rollout-snapshot",
                            "note": "rate_limits 事件缺少有效 timestamp"}
                try:
                    event_dt = datetime.fromisoformat(event_ts.replace("Z", "+00:00"))
                    if event_dt.tzinfo is None:
                        raise ValueError("timestamp lacks timezone")
                    age_s = int(now - event_dt.timestamp())
                except ValueError:
                    return {"remaining": None, "source": "codex-rollout-snapshot",
                            "note": "rate_limits 事件 timestamp 無效"}
                if age_s < 0 or age_s > _MAX_CODEX_QUOTA_AGE_S:
                    return {"remaining": None, "age_s": age_s, "source": "codex-rollout-snapshot",
                            "note": f"rate_limits 快照過舊或時間異常（age_s={age_s}）"}
                wins = []
                for key in ("primary", "secondary"):
                    w = rl.get(key)
                    if isinstance(w, dict) and _is_num(w.get("used_percent")):
                        reset = w.get("resets_at")
                        rem = 1.0 if _is_num(reset) and reset <= now else max(0.0, min(1.0, 1 - w["used_percent"] / 100))
                        wins.append((rem, key, w))
                if wins:
                    rem, key, w = min(wins, key=lambda t: t[0])
                    return {"remaining": round(rem, 4), "window": key, "window_minutes": w.get("window_minutes"),
                            "resets_at_epoch": w.get("resets_at"), "age_s": age_s,
                            "source": "codex-rollout-snapshot",
                            # 兩視窗分開列（只供顯示；判斷仍用上面較緊的 remaining）
                            "windows": {k: {"remaining": round(r, 4), "window_minutes": x.get("window_minutes"),
                                            "resets_at_epoch": x.get("resets_at")} for r, k, x in wins}}
    except Exception as exc:  # noqa: BLE001 — 查額度不能讓呼叫端拿到 traceback
        return {"remaining": None, "note": f"讀 codex 快照失敗：{exc}"}
    return {"remaining": None, "note": "找不到 rate_limits 快照（先用過一次 codex 才有）"}


def _quota_agy() -> dict:
    """`agy -p "/quota" --output-format json`：不啟動 agent turn、不花額度。群組額度互相獨立。"""
    agy = _resolve_trusted_binary("agy")
    if not agy:
        return {"remaining": None, "note": "找不到 agy"}
    env = {**os.environ, "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
    try:
        cp = subprocess.run([agy, "-p", "/quota", "--output-format", "json", "--log-file", os.devnull],
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=_QUOTA_PROBE_TIMEOUT_S, env=env)
        data = json.loads(cp.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return {"remaining": None, "note": f"agy /quota 失敗：{exc}"}
    cmd = data.get("command") if isinstance(data, dict) else None
    groups = ((cmd or {}).get("data") or {}).get("groups") if isinstance(cmd, dict) else None
    if not isinstance(groups, list) or not groups:  # 沒被當成指令攔截（Git Bash 手打請加 MSYS_NO_PATHCONV=1）
        why = (data.get("error") or data.get("response") or "") if isinstance(data, dict) else ""
        return {"remaining": None, "note": "agy 沒回額度資料：" + str(why)[:200]}
    out = []
    for g in groups:
        if not isinstance(g, dict):
            continue
        name = str(g.get("name") or "?")
        raw_buckets = g.get("buckets")
        buckets = [b for b in (raw_buckets if isinstance(raw_buckets, list) else []) if isinstance(b, dict) and not b.get("disabled")]
        fracs = [b["remaining_fraction"] for b in buckets if _is_num(b.get("remaining_fraction"))]
        rem = min(fracs) if fracs else None  # 週限與 5 小時限取較緊的
        out.append({"group": name, "models": _AGY_GROUP_MODELS.get(name, "?"),
                    "remaining": None if rem is None else round(rem, 4),
                    "resets": {str(b.get("window")): b.get("reset_time") for b in buckets}})
    return {"groups": out}


def tier_for_difficulty(arm: str, difficulty: str) -> str:
    """難度 → tier：額度門檻政策只在這裡套用，skills 只需報難度。claude 額度腳本查不到＝照難度。"""
    if arm in ("codex", "gemini") and difficulty != "easy":
        if arm == "codex":
            r = _quota_codex().get("remaining")
        else:  # gemini 看 Gemini 群組；claude 群組是備援，不當依據
            rs = [g.get("remaining") for g in _quota_agy().get("groups", []) if _group_is(g.get("group"), "Gemini Models") and g.get("remaining") is not None]
            r = min(rs) if rs else None
        if r is not None and r < QUOTA_SAVER_BELOW:
            print(f"[TIER-AUTO] {arm} 剩餘 {r:.0%} < {QUOTA_SAVER_BELOW:.0%}，難度 {difficulty} → saver", file=sys.stderr)
            return "saver"
    return difficulty


def quota_report() -> dict:
    rep = {"codex": _quota_codex(), "gemini": _quota_agy(),
           "claude": {"remaining": None, "note": "腳本查不到；主 agent 用 get_usage 工具，或視為不明（不明＝照難度）"}}
    for name, arm in rep.items():
        for item in arm.get("groups", [arm]):
            r = item.get("remaining")
            item["suggest"] = ("unknown" if r is None else "exhausted" if r <= 0.01
                               else "saver" if r < QUOTA_SAVER_BELOW else "by-difficulty")
    return rep


GEMINI_RUNG: str | None = None  # run_arm 逐級設定本級模型（None＝沒走階梯，退回 pin／tier）
GEMINI_LIVE_APPEND = False  # 第二級起 append live log 並寫切級標記（與 codex 同，驗屍看得到第一級現場）
GEMINI_AUTO_SWITCH = os.environ.get("SLE_GEMINI_AUTO_SWITCH", "1") != "0"  # 設 0 關閉自動換額度群組
_AGY_DEFAULT_MARK = "(unknown:agy-default)"
_QUOTA_WALL_RE = re.compile(
    r"\bquota\b\s*(?:is\s+|has\s+been\s+)?(?:exceeded|reached|exhausted|depleted|limit)"
    r"|\b(?:insufficient|out\s+of)\s+quota\b|\bRESOURCE_EXHAUSTED\b"
    r"|\b(?:http|status|code|error)\s*[:=]?\s*429\b|\b429\s+(?:too\s+many\s+requests|resource_exhausted)\b"
    r"|\brate[\s_-]*limit(?:ed|\s+exceeded|\s+reached)?\b|\busage[\s_-]*limit\b"
    r"|\btoo\s+many\s+requests\b|\bcredits?\s+balance\s+(?:is\s+)?(?:too\s+low|exhausted|insufficient)\b",
    re.I,
)


def _gemini_model() -> str:
    if GEMINI_RUNG is not None:
        return "" if GEMINI_RUNG == _AGY_DEFAULT_MARK else GEMINI_RUNG
    primary = _gemini_primary()
    return "" if primary == _AGY_DEFAULT_MARK else primary


def _agy_group(model: str) -> str:
    m = model.lower().strip()
    if m.startswith("gemini-"):
        return "Gemini Models"
    return "Claude and GPT models" if m.startswith(("claude-", "gpt-")) else "unknown"


def _group_is(group_name: object, model_group: str) -> bool:
    """agy 回報的群組名 vs 本程式推斷的群組：用關鍵字比對，服務端改標籤（大小寫、加後綴）時不至於全部失靈。
    ponytail: 服務端若更換群組名稱而無法辨識，則不預濾，撞牆後再換級。"""
    g = str(group_name or "").lower()
    if model_group == "Claude and GPT models":
        return "claude" in g or "gpt" in g
    if model_group == "unknown":
        return False
    # 不能把未辨識的獨立 Gemini 群組視為 Gemini Models，否則新群組用完時會誤跳過 Hydrogen。
    return model_group == "Gemini Models" and bool(re.search(r"\bgemini\s+models\b", g))


def _gemini_expand(rungs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """gemini 臂自動換額度群組（agy 各群組額度互相獨立）：首選（--model／環境變數／tier）之後，固定補一個不同群組的
    claude-sonnet 當唯一後備，並先用 `/quota` 跳過已用完（remaining<=1%）的群組；撞額度牆時 run_arm 會換下一級。
    不含 gpt（使用者 2026-11-06 定案）；所有 gemini-* 同屬 Gemini Models 一池（2026-11-26 `/quota` 實測只剩兩池），
    同池換級沒有意義，所以後備固定只有 claude-sonnet（同源，報告要註明；Codex 開車時另一席也是 claude 臂＝雙席同源）。這段寫成程式而不是只寫在文件，
    因為 2026-11-07 實測 agent 跑了 --quota 卻沒帶 --model、撞牆直接派子代理（文字規則不可靠）。
    注意：`_quota_agy()` 的群組只有 remaining，沒有 suggest（suggest 是 quota_report 事後加的）——
    2026-11-07 drift 抓到這裡原本讀 suggest＝死碼，而 self-check 的假資料自己帶了 suggest 所以沒紅。
    ponytail: 後備清單手維護，新模型上線要手改；查不到額度時不過濾（寧可多試一級）。"""
    if not GEMINI_AUTO_SWITCH:
        return rungs
    pool = [GEMINI_FALLBACK]
    cands: list[str] = []
    for m in [rungs[0][0] if rungs else ""] + pool:
        if m.lower().startswith("gpt"):
            continue
        group = _agy_group(m)
        if m not in cands and (group == "unknown" or all(_agy_group(c) != group for c in cands)):
            cands.append(m)
    groups = _quota_agy().get("groups")
    if isinstance(groups, list):
        dead = [g.get("group") for g in groups if isinstance(g, dict) and _is_num(g.get("remaining")) and g["remaining"] <= 0.01]
        alive = [m for m in cands if not any(_group_is(d, _agy_group("" if m == _AGY_DEFAULT_MARK else m)) for d in dead)]
        cands = alive
    return [(m or _AGY_DEFAULT_MARK, "") for m in cands]


# ---- 模型世代檢查（--quota 與派臂時印出）：程式寫死的模型名會過期，這裡用本機實際清單對照。
_MODEL_RE = re.compile(r"^(?P<vendor>[a-z]+)-(?:(?P<fam1>[a-z]+)-(?P<v1>\d+(?:-\d+)*)|(?P<v2>\d+(?:\.\d+)*)-(?P<fam2>[a-z]+))"
                       r"(?:-(?:low|medium|high|xhigh|max))?$")


def _parse_model(m: str):
    x = _MODEL_RE.match(m.lower())
    if not x:
        return None
    return x["vendor"], x["fam1"] or x["fam2"], tuple(int(n) for n in re.split(r"[.-]", x["v1"] or x["v2"]))


def _available_models(arms: tuple = ("codex", "gemini")) -> dict[str, list[str]]:
    """本機實際可用的模型代號：codex 讀 ~/.codex/models_cache.json（visibility=list），agy 跑 `agy models`。"""
    out: dict[str, list[str]] = {"codex": [], "gemini": []}
    try:
        if "codex" not in arms:
            raise OSError
        d = json.loads((Path(_safe_home() or ".") / ".codex" / "models_cache.json").read_text(encoding="utf-8"))
        _age = time.time() - datetime.fromisoformat(str(d["fetched_at"]).replace("Z", "+00:00")).timestamp()
        if not -86400 <= _age <= _CACHE_MAX_AGE_S:
            raise ValueError("stale cache")  # 超過 14 天或時間戳在未來（時鐘錯誤）都視為查不到（fail-safe：保留政策值）
        out["codex"] = [m["slug"] for m in d.get("models", []) if isinstance(m, dict) and m.get("visibility") == "list" and isinstance(m.get("slug"), str)]  # 只含互動選單可見的：不等於「所有可呼叫」，所以 codex 不做 unavailable 判斷
    except (OSError, ValueError, AttributeError, TypeError, KeyError):  # 快取結構異常（頂層非 dict 等）一律當查不到，不能讓派臂失敗
        pass
    agy = _resolve_trusted_binary("agy") if "gemini" in arms else None
    if agy:
        try:
            cp = subprocess.run([agy, "models"], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=_QUOTA_PROBE_TIMEOUT_S, env={**os.environ, "AGY_CLI_DISABLE_AUTO_UPDATE": "true"})
            # 只在 agy 正常結束時採信，且只收「代號<TAB>顯示名」那種行：失敗時的錯誤文字不能被當成模型清單，
            # 否則 models_check 的 unavailable 會把整組 tier 模型誤報成下架（fail-safe 要保住：解析不到就當查不到）
            if cp.returncode == 0:
                out["gemini"] = [s for s in (ln.lstrip("\ufeff").split("\t", 1)[0].strip() for ln in cp.stdout.splitlines() if "\t" in ln)
                                 if s and not any(ch.isspace() for ch in s)]
        except (OSError, subprocess.TimeoutExpired):
            pass
    return out


_EFFORT_SUFFIX = ("low", "medium", "high", "xhigh", "max")
AUTO_UPGRADE = True  # 設 False 可關閉派臂時的自動升版（自檢用）
_AV_MEMO: dict[str, list[str]] = {}  # 每臂各查一次：codex 臂不必等 agy
_CACHE_MAX_AGE_S = 14 * 86400


def _auto_newest(m: str, available: list[str]) -> str:
    """政策表寫的模型若同廠牌同系列有更新版（同思考後綴），就換成最新版；查不到清單或解析不了就原樣（fail-safe）。
    只用在 tier／預設階梯；`--model` 明指的 pin 不經過這裡。"""
    # shortcut: 只信清單有列（codex 快取另有 14 天新鮮度）；模型被撤回但清單仍列時可能升到不可呼叫版，靠階梯第二級異模型備援兜底
    pm = _parse_model(m)
    if not pm or not available:
        return m
    suf = m.rsplit("-", 1)[-1] if m.rsplit("-", 1)[-1] in _EFFORT_SUFFIX else ""
    best, bv = m, pm[2]
    for n in available:
        pn = _parse_model(n)
        if pn and pn[:2] == pm[:2] and pn[2] > bv and (n.rsplit("-", 1)[-1] if n.rsplit("-", 1)[-1] in _EFFORT_SUFFIX else "") == suf:
            best, bv = n, pn[2]
    return best


def _upgraded(m: str, arm: str) -> str:
    if not AUTO_UPGRADE or not m or m == _AGY_DEFAULT_MARK:
        return m
    if arm not in _AV_MEMO:
        _AV_MEMO[arm] = _available_models((arm,)).get(arm, [])
    return _auto_newest(m, _AV_MEMO[arm])


def models_check(used: list[str], available: list[str], check_unavailable: bool = True) -> list[dict]:
    """對每個要用的模型：代號已不在清單＝unavailable（下架，tier 表要改）；同廠牌同系列有更高版本＝stale（該換）；
    同廠牌有更新一代但不同系列＝older-generation（提醒）。check_unavailable=False 時不判 unavailable（codex 的清單只含
    互動選單可見的模型，缺席不代表不能呼叫）。"""
    parsed = [(a_, _parse_model(a_)) for a_ in available]
    parsed = [(n, p_) for n, p_ in parsed if p_]
    res = []
    for m in used:
        if check_unavailable and available and m not in available:  # 要在解析前判斷，否則解析不了的代號會被下面 continue 略過
            res.append({"model": m, "status": "unavailable"})
            continue
        pm = _parse_model(m)
        if not pm or not parsed:
            continue
        vendor, fam, ver = pm
        same = sorted({n.rsplit("-", 1)[0] if n.rsplit("-", 1)[-1] in ("low", "medium", "high", "xhigh", "max") else n
                       for n, p_ in parsed if p_[0] == vendor and p_[1] == fam and p_[2] > ver})
        newest = max((p_[2] for n, p_ in parsed if p_[0] == vendor), default=ver)
        if same:
            res.append({"model": m, "status": "stale", "newer": same})
        elif newest > ver:
            gen = sorted({n.rsplit("-", 1)[0] if n.rsplit("-", 1)[-1] in ("low", "medium", "high", "xhigh", "max") else n
                          for n, p_ in parsed if p_[0] == vendor and p_[2] == newest})
            res.append({"model": m, "status": "older-generation", "newest_generation": gen})
    return res


def models_report() -> dict:
    """`--quota` 附帶：目前寫死在程式裡的模型，逐一對照本機實際清單（unavailable／stale／older-generation 才列出；codex 不判 unavailable）。"""
    av = _available_models()
    codex = list(dict.fromkeys([m for m, _ in DEFAULT_MODEL_LADDER] + [m for t in TIERS.values() for m, _ in (t["codex_ladder"] or [])]))
    gem = list(dict.fromkeys([t["gemini"] for t in TIERS.values() if t["gemini"]] + [GEMINI_FALLBACK]))
    return {"codex": models_check(codex, av["codex"], check_unavailable=False), "gemini": models_check(gem, av["gemini"]),
            "note": "空陣列＝沒發現問題，或模型清單查不到（agy 不在／查詢失敗／codex 快取不可讀時也是空，不代表已確認）；unavailable＝代號已不在清單（請更新 TIERS）；stale＝同系列有更新版（請更新 TIERS）；older-generation＝同廠牌有更新一代"}



def tiers_report() -> dict:
    """`--quota` 附帶：各 tier 實際會派的模型（由 TIERS 直接算出；文件不抄模型名，一律指向這裡）。"""
    return {tier: {"codex": [f"{_upgraded(m, 'codex')}/{e}" for m, e in (t["codex_ladder"] or DEFAULT_MODEL_LADDER)],
                   "claude": "/".join(t["claude"] or (CLAUDE_ARM_MODEL, CLAUDE_ARM_EFFORT)),
                   "gemini": [_upgraded(t["gemini"], "gemini"), GEMINI_FALLBACK]} for tier, t in TIERS.items()}  # 顯示實際會派的（已升版）名字


def announce_dispatch(arm: str, tier_defaulted: bool = False) -> None:
    """派臂前在 stderr 印計畫：難度、模型階梯、剩餘額度、過期模型。目的是讓主代理「看得到」而不是靠它記得先跑 --quota
    （2026-11-07 drift：一般派臂沒有任何額度與難度提示）。全程 best-effort，任何例外都吞掉不擋派臂。"""
    try:
        if tier_defaulted:
            print("[TIER-DEFAULTED] 沒帶 --tier，用 normal。設計取捨／跨多檔／安全／被打回過→hard；"
                  "單檔小改／文件／純確認事實→easy；其餘 normal；codex／Gemini 剩餘<saver 門檻且非 easy→saver", file=sys.stderr)
        decision = resolve_model(arm)
        rungs = decision.rungs
        print(f"[PLAN: {arm} tier={TIER} source={decision.source}] "
              + " → ".join(f"{m or _AGY_DEFAULT_MARK}" + (f"/{e}" if e else "") for m, e in rungs)
              + (f"  fallback原因：{decision.reason}" if decision.reason else ""), file=sys.stderr)
        for _k, _v in retired_env_notices().items():
            print(f"[ENV-IGNORED] {_k}={_v} 已退役、不影響路由（模型由 --model／--tier 決定）；"
                  f"請從 shell／settings／使用者環境變數移除", file=sys.stderr)
        low = []
        if arm == "codex":
            q = _quota_codex()
            r = q.get("remaining")
            print(f"[QUOTA: codex] " + ("不明" if r is None else f"剩餘 {r:.0%}（快照 {q.get('age_s', '?')}s 前）"), file=sys.stderr)
            if r is not None and r < QUOTA_SAVER_BELOW:
                low.append(f"codex {r:.0%}")
        elif arm == "gemini":
            for g in _quota_agy().get("groups", []):
                r = g.get("remaining")
                used = any(_group_is(g.get("group"), _agy_group("" if m == _AGY_DEFAULT_MARK else m)) for m, _ in rungs)
                if used:
                    print(f"[QUOTA: agy/{g.get('group')}] " + ("不明" if r is None else f"剩餘 {r:.0%}"), file=sys.stderr)
                    if r is not None and r < GEMINI_LOW_BELOW:
                        low.append(f"agy/{g.get('group')} {r:.0%}")
        else:
            print("[QUOTA: claude] 腳本查不到；請用 get_usage 工具確認（不明＝照難度）", file=sys.stderr)
        if low and (arm == "gemini" or TIER not in ("saver", "easy")):
            advice = "低額度提醒（用 --difficulty 派的非 easy 題，低於 saver 門檻已自動 saver）" if arm == "gemini" else f"建議改 --tier saver（目前 tier={TIER} 仍照用）"
            print(f"[QUOTA-LOW] {'、'.join(low)} 低於 {(GEMINI_LOW_BELOW if arm == 'gemini' else QUOTA_SAVER_BELOW):.0%}：{advice}", file=sys.stderr)
        av = _available_models((arm,)).get(arm, []) if arm != "claude" else []
        for item in models_check([m for m, _ in rungs if m and m != _AGY_DEFAULT_MARK], av, check_unavailable=(arm == "gemini")):
            if item["status"] == "unavailable":
                print(f"[MODEL-UNAVAILABLE] {item['model']} 已不在可用模型清單，請更新 TIERS／階梯", file=sys.stderr)
            elif item["status"] == "stale":
                print(f"[MODEL-STALE] {item['model']} 已有更新版 {item['newer']}，請更新 TIERS／階梯", file=sys.stderr)
            else:
                print(f"[MODEL-OLDGEN] {item['model']} 不是同廠牌最新一代（最新一代：{item['newest_generation']}）", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 — 提示失敗不能擋派臂
        print(f"[ANNOUNCE-FAILED] {exc}", file=sys.stderr)


WRITABLE_COMMANDS = frozenset({"ship"})


def _is_readonly_command(command: str | None = None) -> bool:
    normalized = (COMMAND if command is None else command).strip().casefold().replace("-", "_")
    return normalized not in WRITABLE_COMMANDS


COUNCIL_NESTED_ENV = "SLE_COUNCIL_NESTED"


# 跨 root 場景：user 用 env 加額外 workspace dir（agy --add-dir 多次）。
# **只有可寫入的 agy caller（ship 那條）吃它**；唯讀席位（review／drift-hunt／muse）一律忽略，
# 只印一行 `[EXTRA-DIRS-IGNORED: gemini]`——唯讀的讀取範圍只認派發單裡的 `SCAN_ROOTS：`。
SLE_GEMINI_EXTRA_DIRS = [d.strip() for d in os.environ.get("SLE_GEMINI_EXTRA_DIRS", "").split(os.pathsep) if d.strip()]


_RATE_LIMIT_RE = re.compile(r"rate.?limit|429|quota.?exceed", re.I)


def _codex_env() -> dict[str, str]:
    env = os.environ.copy()
    for key in list(env):
        if key.startswith("ANTHROPIC_") or key in RETIRED_MODEL_ENV:
            env.pop(key, None)
    home = _safe_home()
    if home is not None:
        shim_dir = Path(home) / ".local" / "shims"
        env["PATH"] = str(shim_dir) + os.pathsep + env.get("PATH", "")
    env["AGENT_CLI_HEADROOM_REQUIRED"] = "1"
    env[COUNCIL_NESTED_ENV] = "1"
    return env


# 權限隔離（與「任務讀取範圍」分開驗證）：從**真正組好的 argv** 推出唯讀旗標是否在。讀取不受限（read_confined 恆 False，
# council.md 2026-11-02 決定）；這裡只回答「argv 有沒有要求唯讀」——旗標只證明「要求了」，宿主是否真擋住屬實呼驗證（未做）。
_ISOLATION_FLAGS = {
    "codex": (("--sandbox", "read-only"),),
    "gemini": (("--mode", "plan"), ("--sandbox", None)),
    "claude": (("--permission-mode", "plan"),),
}
ISOLATION_SEEN: dict[str, dict] = {}


def isolation_of(arm: str, argv: list[str]) -> dict:
    def has(flag: str, value: "str | None") -> bool:
        return flag in argv and (value is None or argv[argv.index(flag) + 1:argv.index(flag) + 2] == [value])
    ok = all(has(f, v) for f, v in _ISOLATION_FLAGS.get(arm, ()))
    return {"write_restriction_requested": bool(_ISOLATION_FLAGS.get(arm)) and ok, "read_confined": False}


def _note_isolation(arm: str, argv: list[str]) -> list[str]:
    ISOLATION_SEEN[arm] = isolation_of(arm, argv)
    return argv


def _codex_argv(exe: str, model: str = "", effort: str = "") -> list[str]:
    """add-codex-model-ladder tasks 1.2／design D5：`model`/`effort` 是呼叫端（`_run_rung`）
    為當前這一級解析好的值，未走階梯（非 codex 臂／未設定階梯／pin 生效）時呼叫端傳空字串，
    此函式仍逐字回退既有行為。優先序：`CLI_MODEL_CODEX`（pin）非空時忽略傳入的階梯 model、
    只用 pin；effort 一律「傳入值優先」（`SLE_CODEX_REASONING_EFFORT` 已退役，恆為空）——pin 生效時
    呼叫端本就不會傳階梯 effort（階梯已停用），所以這條回退同時滿足 D5 表第一列「pin 生效時
    `SLE_CODEX_REASONING_EFFORT` 照既有行為使用」。"""
    argv = [exe, "exec"]
    if SLE_CODEX_PROFILE:
        argv += ["--profile", SLE_CODEX_PROFILE]
    use_model = CLI_MODEL_CODEX or model
    if use_model:
        argv += ["--model", use_model]
    # D5：pin 非空時忽略傳入的階梯 effort、只用全域 SLE_CODEX_REASONING_EFFORT（既有行為）；
    # 未 pin 時該級自帶 effort 優先、未寫則回退全域。自成一份完整的優先序，不依賴呼叫端
    # （`run_arm`）保證 pin 生效時不傳階梯 effort。
    use_effort = SLE_CODEX_REASONING_EFFORT if CLI_MODEL_CODEX else (effort or SLE_CODEX_REASONING_EFFORT)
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
    if _is_readonly_command():
        argv += ["--sandbox", "read-only"]
    argv += ["--json", "--skip-git-repo-check", "-"]
    return _note_isolation("codex", argv)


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
        if key.startswith("ANTHROPIC_") or key in RETIRED_MODEL_ENV:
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


_ANSI_CSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")


_ANSI_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


_OSC_BARE = re.compile(r"\x1b?\]0;[^\x07\n]*\x07?")


def _strip_terminal(raw: str) -> str:
    s = _ANSI_OSC.sub("", raw)
    s = _ANSI_CSI.sub("", s)
    s = _OSC_BARE.sub("", s)
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def _claude_result(stdout: str) -> dict:
    """claude -p 的 verdict 解析（add-claude-arm、ADR-22）。stream-json 的最後一行 result
    envelope 與舊 `--output-format json` 的單行物件同構；逐行從後往前找第一個 json.loads 成功的 dict。
    MUST NOT 用 rfind 或貪婪 regex——usage 是巢狀 {...}、rfind 誤抓內層、貪婪吞前綴雜訊。
    只回傳最後的結果，保留完成和錯誤旗標。"""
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
        return obj
    return {"is_error": True}


def _trust_partial(response):
    return ((POLICY_RESULT or {}).get("policy", {}).get("governance", {}).get("mode") == "trust"
            and response.get("subtype") == "success" and response.get("terminal_reason") == "completed"
            and response.get("stop_reason") == "end_turn" and isinstance(response.get("result"), str)
            and bool(response["result"].strip()))


def _parse_claude_json(stdout: str) -> tuple[str, dict | None, bool]:
    obj = _claude_result(stdout)
    return obj.get("result", "") or "", obj.get("usage"), bool(obj.get("is_error", False))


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


class _DispatchDenied(Exception):
    """確認撤權與無法核對都硬停，只有前者且整次未送才可退登記。"""

    def __init__(self, reason: str, *, confirmed: bool = False):
        super().__init__(reason)
        self.confirmed = confirmed


def _require_cli_permission(arm: str, cwd: Path) -> None:
    import sle_policy

    gate = DISPATCH.get("gate")
    if gate is None:  # 未經 Council 認領的離線自檢及獨立診斷
        return
    try:
        run_id = gate["run_id"]
        current = sle_policy.resolve(cwd, run_id=run_id, active=True)
        if run_id and current["sha"] != os.environ.get("SLE_POLICY_SHA"):
            raise sle_policy.PolicyError("原派發政策鎖已變更")
        if not isinstance(gate.get("resource_observation"), dict):
            raise sle_policy.PolicyError("原派發缺少資源觀測")
        why = sle_policy.check_cli_dispatch(current["policy"], arm, **gate)
    except Exception as exc:  # 讀鎖或授權失敗不能降級補位，也不能退回次數
        raise _DispatchDenied(f"無法核對派發授權：{exc}") from exc
    if why:
        raise _DispatchDenied(str(why), confirmed=True)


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
        self.read_denied = False
        self.tool_errors: list[str] = []
        self.phase = "PRE_FLIGHT"
        self.recovery: dict[str, object] = {}
        self.in_flight = False


def _gemini_quota_wall(result: _ArmResult) -> bool:
    """只讀失敗診斷與結構化錯誤，不把審查正文引用 quota 當成額度牆。"""
    # 未回收的程序樹必須先處理；不得因錯誤文字含 quota 而換池續派。
    if result.exit == EXIT_PAUSE or result.early_failed or result.idle_failed:
        return False
    if result.read_denied or (result.turn_failed_reason or "").startswith("Gemini denied "):
        return False
    failed = result.exit != 0 or result.turn_failed
    if failed and _QUOTA_WALL_RE.search((result.raw_stderr or "") + " " + (result.turn_failed_reason or "")):
        return True
    for line in (result.raw_stdout or "").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            if failed and _QUOTA_WALL_RE.search(line):
                return True
            continue
        if not isinstance(event, dict):
            continue
        payload = event.get(event.get("event"))
        if event.get("event") == "error" and _QUOTA_WALL_RE.search(str(event.get("error") or "")):
            return True
        if not isinstance(payload, dict):
            continue
        if event.get("event") == "result" and str(payload.get("status") or "").upper() in {"ERROR", "CANCELED"}:
            if _QUOTA_WALL_RE.search(str(payload.get("error") or "")):
                return True
    return False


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
    if not council_shared.ROUTE_SSOT:
        return None
    path = Path(council_shared.ROUTE_SSOT).expanduser()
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


_CAPTURE_DIR_NAME = "sle-council-capture"


@contextlib.contextmanager
def _capture_dir() -> Iterator[_SecureDirectory]:
    """驗證並固定專用 capture 目錄；路徑不可信時拋錯，不回退到系統暫存目錄。"""
    with _private_temp_subdirectory(_CAPTURE_DIR_NAME) as directory:
        yield directory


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

    Capture 以 pinned directory handle 建立暫存檔：Windows 使用具名 delete-on-close 檔案，
    POSIX 建立後立即 unlink 成匿名檔案。沒有 pipe 就沒有 EOF 要等，逾時後不需要 drain。
    直接 `Popen` 而非 `run()` 是為了取得 `proc.pid` 供 phase receipt 記錄——上一次
    調查只能靠外部程序表的 `CreationDate` 反推孤兒鏈，log 裡查不到任何 child PID。

    **handle 繼承的殘留怎麼處理**：Windows capture 使用專用目錄中的 delete-on-close 暫存檔，
    最後一個繼承 handle 關閉時由 OS 移除；POSIX 建檔後立即 unlink。兩者都不做 path-based 清理。

    契約與原本 `text=True` 對齊：`encoding` 未指定時用 `locale.getpreferredencoding(False)`
    （＝`text=True` 無 encoding 時的行為）、`errors` 預設 `"strict"`，並做 universal-newlines
    正規化（`\r\n`/`\r` → `\n`，同 `io.TextIOWrapper` 的 newline=None）。

    Returns: `(returncode, stdout, stderr, pid)`。逾時時 kill 子程序後照拋 `TimeoutExpired`。
    """
    enc = encoding or locale.getpreferredencoding(False)
    err_mode = errors or "strict"
    with _capture_dir() as cap_dir:
        with cap_dir.create_temporary_file() as fo, cap_dir.create_temporary_file() as fe:
            proc = subprocess.Popen(
                command, cwd=(str(cwd) if cwd is not None else None),
                stdout=fo, stderr=fe, stdin=subprocess.DEVNULL, shell=shell,
            )
            try:
                rc = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
            fo.seek(0); fe.seek(0)

            def _dec(raw: bytes) -> str:
                return raw.decode(enc, err_mode).replace("\r\n", "\n").replace("\r", "\n")

            return rc, _dec(fo.read()), _dec(fe.read()), proc.pid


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
        # capture tempfile 是 delete-on-close；程序退出時由 OS 關閉本程序的 handles。
        try:
            _log(cwd, {"ts": datetime.now(timezone.utc).isoformat(), "arm": arm,
                       "status": "watchdog_fired", "phase": phase, "limit_s": limit_s,
                       "exit": EXIT_PAUSE, "capture_tempfiles": "delete-on-close",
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
            # 首次唯讀查詢逾時時尚未派送。修復後複檢失敗仍要硬停。
            unavailable = allow_repair and isinstance(exc, subprocess.TimeoutExpired)
            result.phase = "PRE_FLIGHT" if unavailable else "PAUSE"
            result.recovery = {"action": "preflight", "status": "unavailable" if unavailable else "PAUSE",
                               "reason": type(exc).__name__, "arm": arm, "port": port}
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
    route = rec.get("route_ssot") or council_shared.ROUTE_SSOT or "<SLE_HEADROOM_ROUTE_SSOT>"
    detail = json.dumps({"before": rec.get("before"), "repair": repair.get("evidence") or repair.get("reason"),
                         "recheck": evidence}, ensure_ascii=False)[:600]
    return (f"[ARM-UNAVAILABLE: {arm}] Headroom {port} 自動修復＋複檢後仍不健康（失敗步驟={step}，原因={reason}）\n"
            f"  證據：{detail}\n"
            f"  下一步：pwsh -NoProfile -Command \". '{route}'; Invoke-HeadroomPortRepair -Port {port} | ConvertTo-Json -Depth 4\"\n"
            f"    回 status=ok 後核對原派發狀態。僅在確認未送出、原鎖與當前政策均允許且預算足夠時才可續送，狀態未知不重送。\n"
            f"    回 PAUSE 且 reason=owner_marker_or_active_session → port 被非 headroom 程序"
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


def _split_probe_cmd(cmd: str, *, posix: bool | None = None) -> list[str]:
    """`shlex.split(cmd, posix=(os.name != "nt"))`——Windows 上 `posix=` 這個參數不可省，
    預設 posix=True 會把路徑的反斜線當跳脫字元吃掉（round 2 review M-1）。但 Windows 用
    的 `posix=False` 非 posix 模式不會剝掉引號本身，含空格路徑加引號時 token 會帶著字面
    引號字元、當成 argv 執行必找不到檔案；逐 token 去掉一層對稱包覆的引號修正（tasks 4.6③）。
    """
    posix_mode = os.name != "nt" if posix is None else posix
    tokens = shlex.split(cmd, posix=posix_mode)
    if not posix_mode:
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
    _require_cli_permission("codex", cwd)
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
        _require_cli_permission("codex", cwd)
        proc.stdin.write(prompt)
        proc.stdin.close()
    except (_DispatchDenied, BrokenPipeError, OSError) as exc:
        proc.kill()
        t_out.join(timeout=2); t_err.join(timeout=2)
        live_out.close(); live_err.close()
        if isinstance(exc, _DispatchDenied):
            proc.wait(timeout=5)
            raise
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


def _gemini_argv(
    agy: str, prompt: str, cwd: Path, read_roots: "list[Path] | tuple[Path, ...]" = (),
) -> list[str]:
    argv = [agy]
    if _is_readonly_command():
        argv += ["--mode", "plan", "--sandbox"]
        # 席位直接讀真實目錄：SCAN_ROOTS 逐個當 workspace 根給它（呼叫端是唯讀 caller，
        # SLE_GEMINI_EXTRA_DIRS 不進這條路——要跨根就把該根寫進 SCAN_ROOTS 走同一道守門）。
        # 不吭聲的話呼叫端會以為偷偷越界成功了（實測過這種假綠），所以照 TIMEOUT-DEPRECATED
        # 的先例印一行點名。
        if SLE_GEMINI_EXTRA_DIRS:
            print(
                "[EXTRA-DIRS-IGNORED: gemini] 唯讀席位不吃 SLE_GEMINI_EXTRA_DIRS="
                f"{'、'.join(SLE_GEMINI_EXTRA_DIRS)}；要跨根就把該根寫進派發單的 SCAN_ROOTS"
                "（這不計審查輪次，也不是臂故障）",
                file=sys.stderr,
            )
        workspace_dirs: list[str] = [str(cwd), *(str(root) for root in read_roots)]
    else:
        argv += ["--dangerously-skip-permissions"]
        workspace_dirs = [str(cwd), *SLE_GEMINI_EXTRA_DIRS]
    for _dir in workspace_dirs:
        argv += ["--add-dir", _dir]
    if _gemini_model().lower().startswith("gpt"):
        raise _ArmUnavailable(f"gemini 席位不可用 gpt 系列模型（{_gemini_model()}）")
    if _gemini_model():
        argv += ["--model", _gemini_model()]
    # 不傳 `--print-timeout`（agy 預設 0＝等到 turn 結束）：傳了就是 agy 自己的總時長上限，
    # 會砍掉還在產出的臂；時間型截斷只交給 council 的閒置看門狗。
    argv += ["--output-format", "stream-json", "-p", prompt]
    return _note_isolation("gemini", argv)


def _gemini_tool_key(tool_name: object) -> str:
    """agy 的工具名正規化（大寫/連字號/空格都可能是同一工具的別寫法）。"""
    return str(tool_name or "").strip().lower().replace("-", "_").replace(" ", "_")


# 席位只有「讀不到該讀的東西」才算失敗：被擋讀取 → 報告不可信，fail closed。
# 名單來自 traces/ 實際出現過的讀取類工具名（view_file 4692、read_file 1040、
# grep_search 490、find_by_name 234、list_dir 176 次呼叫）。
# 寫入/命令/MCP/讀網址的 deny 是 `_gemini_readonly_settings` 自己設的規則，
# 被擋是設計不是故障（agy 照 plan mode 一定想寫自己的 brain 目錄）。
_GEMINI_READ_TOOLS = frozenset({
    "read_file", "view_file", "grep_search", "find_by_name", "list_dir",
})


# ponytail: 名單外的工具名（manage_task/invoke_subagent/schedule…）被 deny 一律不判死。
# 若agy 改版後用新名字拒讀取，帳本 tool_errors 會留痕，把新名字補進上面那個集合即可。
# agy 有時只回報 display_name（`ReadFile`），正規化後是 `readfile`，對不上 `read_file`；
# 比對時一併拿掉底線，read_file / ReadFile / read-file 才落到同一個 key。
_GEMINI_READ_TOOLS_COMPACT = frozenset(t.replace("_", "") for t in _GEMINI_READ_TOOLS)


# 「讀被擋」有兩種訊號來源：result.denied_actions，以及 step_update 自報。後者只認
# 明確的權限／沙盒拒絕——「file does not exist」是 agent 探路失敗，不是被擋，不該判死。
_GEMINI_DENY_MARKERS = ("denied", "permission", "not allowed", "sandbox", "blocked")


def _is_gemini_read_tool(tool_name: object) -> bool:
    return _gemini_tool_key(tool_name).replace("_", "") in _GEMINI_READ_TOOLS_COMPACT


# 2026-11-02 user 決定不做讀取隔離：席位可讀任何路徑（allow 是 `read_file(*)`）。原因是 agy 對
# 「不在 allow 內」的讀取會想問使用者、headless 無人可答而自動拒，整輪作廢零輸出（exit 3）。
# 只留 `.rsx/run/council|tmp` 的明確 deny——那裡放考題暫存與派發旁證（log／trace），讀到會破壞審查獨立性；
# 明確 deny 是可存活的工具錯誤，council 仍會判 turn_failed fail closed。
_GEMINI_DENY_SUBDIRS = (
    ".rsx/run/council",
    ".rsx/run/tmp",
)


def _gemini_deny_paths(*workspaces: Path) -> list[str]:
    """把每個工作區底下的敏感子路徑轉成 agy 的 deny 條目（目錄本身、一層、任意深度各一條）。"""
    out: list[str] = []
    for workspace in workspaces:
        base = workspace.as_posix().rstrip("/")
        for sub in _GEMINI_DENY_SUBDIRS:
            out.append(f"read_file({base}/{sub})")
            out.append(f"read_file({base}/{sub}/*)")
            # `**` 的 glob 語意未實測，純加分：agy 不認它就匹配不到東西，不會誤擋正常路徑。
            out.append(f"read_file({base}/{sub}/**)")
    return out


def _gemini_readonly_settings(workspace_cwd: Path, read_roots: list[Path]) -> dict[str, object]:
    """Build restrictive settings at the actual per-run Antigravity CLI profile path."""
    deny = ["write_file(*)", "command(*)", "mcp(*)", "read_url(*)", "execute_url(*)"]
    # 讀取一律放行；allow 不能收窄成清單（見 `_GEMINI_DENY_SUBDIRS` 上方），deny 不能加 `read_file(*)`（deny 優先）。
    settings: dict[str, object] = {
        "agentMode": "plan",
        "enableTerminalSandbox": True,
        "toolPermission": "request-review",
        "allowNonWorkspaceAccess": True,
        "trustedWorkspaces": [str(workspace_cwd), *(str(root) for root in read_roots)],
        "permissions": {
            "allow": ["read_file(*)"],
            "deny": [*deny, *_gemini_deny_paths(workspace_cwd, *read_roots)],
        },
    }
    return settings


def _gemini_readonly_env(profile_root: Path, temp_root: Path) -> dict[str, str]:
    """Use a per-run home/config/temp while retaining OS keyring authentication."""
    allowed = {
        "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "OS", "USERNAME",
        "GEMINI_API_KEY", "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION", "GOOGLE_CLOUD_QUOTA_PROJECT",
    }
    env = {key: value for key, value in os.environ.items() if key in allowed}
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        value = os.environ.get(key, "")
        if value and "@" not in value:
            env[key] = value
    env["HOME"] = str(profile_root)
    env["TEMP"] = str(temp_root)
    env["TMP"] = str(temp_root)
    if os.name == "nt":
        env["USERPROFILE"] = str(profile_root)
        env["HOMEDRIVE"] = profile_root.drive
        env["HOMEPATH"] = str(profile_root)[len(profile_root.drive):]
        env["APPDATA"] = str(profile_root / "AppData" / "Roaming")
        env["LOCALAPPDATA"] = str(profile_root / "AppData" / "Local")
    else:
        env["TMPDIR"] = str(temp_root)
    env[COUNCIL_NESTED_ENV] = "1"
    return env


def _run_gemini(prompt: str, cwd: Path, result: _ArmResult) -> None:
    """Run agy in the caller's workspace. 唯讀 caller 只多一個 per-run 隔離的 CLI profile，
    檔案照讀真實目錄（2026-10-26 不複製快照；2026-11-02 起不限讀取範圍，只剩 plan mode＋寫入／命令 deny）."""
    if not _is_readonly_command():
        _run_gemini_workspace(prompt, cwd, cwd, result)
        return

    try:
        read_roots = _validated_scan_roots()
        # cwd 進 trustedWorkspaces／--add-dir，跟宣告根走同一道（結構＋council/tmp）守門。
        workspace = _check_scan_root(cwd)
    except _ArmUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001 — 守門本身出錯也要 fail closed
        raise _ArmUnavailable(f"Gemini read-only SCAN_ROOTS guard unavailable: {exc}") from exc

    try:
        with _private_temp_subdirectory("council-readonly") as temp_root:
            run_temp = tempfile.TemporaryDirectory(
                prefix=f"{COMMAND.replace('-', '_')}-", dir=temp_root.path,
            )
            try:
                run_root = Path(run_temp.name)
                profile_root = run_root / "profile"
                profile_root.mkdir()
                temp_profile_tmp = run_root / "temp"
                temp_profile_tmp.mkdir()
                settings_path = profile_root / ".gemini" / "antigravity-cli" / "settings.json"
                settings_path.parent.mkdir(parents=True)
                settings_path.write_text(
                    json.dumps(_gemini_readonly_settings(workspace, read_roots)), encoding="utf-8",
                )
                gemini_env = _gemini_readonly_env(profile_root, temp_profile_tmp)
                _run_gemini_workspace(prompt, cwd, workspace, result, env=gemini_env, read_roots=read_roots)
            finally:
                try:
                    run_temp.cleanup()
                except Exception as cleanup_exc:  # noqa: BLE001 — report residual temp but preserve the arm result
                    warning = {
                        "ts": datetime.now(timezone.utc).isoformat(), "arm": "gemini",
                        "status": "cleanup_warning", "path": run_temp.name,
                        "reason": f"Gemini temporary profile cleanup failed: {cleanup_exc}",
                    }
                    try:
                        _log(cwd, warning)
                    except Exception as log_exc:  # noqa: BLE001 — stderr is the last visible fallback
                        sys.stderr.write(f"WARNING: {warning['reason']} (log failed: {log_exc})\n")
                        sys.stderr.flush()
    except (_ArmUnavailable, _DispatchDenied):
        raise
    except Exception as exc:  # noqa: BLE001 — profile setup/cleanup failures must fail closed
        raise _ArmUnavailable(f"Gemini read-only profile unavailable: {exc}") from exc


def _run_gemini_workspace(
    prompt: str,
    cwd: Path,
    workspace_cwd: Path,
    result: _ArmResult,
    env: dict[str, str] | None = None,
    read_roots: "list[Path] | tuple[Path, ...]" = (),
) -> None:
    """Run agy stream-json in a prepared workspace while keeping council logs under cwd."""
    workspace_prompt = prompt

    # prompt 長度預檢（字元數、近似 UTF-16 wchar）
    if GEMINI_PROMPT_LIMIT > 0 and len(workspace_prompt) > GEMINI_PROMPT_LIMIT:
        raise _ArmUnavailable(
            f"prompt 太長（{len(workspace_prompt)} 字元 > {GEMINI_PROMPT_LIMIT} 字元限制）、"
            f"agy 命令列吃 argv + Windows ARG_MAX 32767 wchar_t + subprocess escape 1.5-2x "
            f"膨脹 → spawn 必 fail；降級補位 subagent"
        )

    agy = _resolve_trusted_binary("agy")
    if agy is None:
        raise _ArmUnavailable("agy CLI 不在 PATH")

    # Read-only runs receive the isolated profile prepared by _run_gemini.
    argv = _gemini_argv(agy, workspace_prompt, workspace_cwd, read_roots)
    live_out = _setup_live_log(cwd, "gemini", append=GEMINI_LIVE_APPEND)
    live_err = _setup_live_log(cwd, "gemini", ".err", append=GEMINI_LIVE_APPEND)
    if GEMINI_LIVE_APPEND:
        marker = f"\n===== rung switch: model={_gemini_model() or '(agy default)'} =====\n"
        for lf in (live_out, live_err):
            try:
                lf.write(marker); lf.flush()
            except Exception:  # noqa: BLE001
                pass
    gemini_env = env.copy() if env is not None else os.environ.copy()
    gemini_env[COUNCIL_NESTED_ENV] = "1"
    try:
        _require_cli_permission("gemini", cwd)
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(workspace_cwd),
            env=gemini_env,
        )
    except Exception as exc:  # noqa: BLE001 — spawn fail
        live_out.close()
        live_err.close()
        if isinstance(exc, _DispatchDenied):
            raise
        raise _ArmUnavailable(f"agy Popen 失敗（{exc}）") from exc

    # review M-1：同 codex 臂，正常輪次也要留 dispatch_start ＋ 模型程序 PID。
    _log(cwd, {"ts": datetime.now(timezone.utc).isoformat(), "arm": "gemini",
               "status": "dispatch_start", "phase": "dispatch", "pid": proc.pid})

    assert proc.stdout is not None and proc.stderr is not None
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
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
                continue
            if not isinstance(evt, dict):
                state["unknown_lines"] += 1
                continue
            event = evt.get("event")
            payload = evt.get(event) if isinstance(event, str) else None
            if event == "step_update" and isinstance(payload, dict):
                tool_info = payload.get("tool_info")
                tool_error = tool_info.get("error") if isinstance(tool_info, dict) else None
                step_state = str(payload.get("state") or "").upper()
                if tool_error or step_state in {"ERROR", "CANCELED"}:
                    # 中途某一次工具呼叫失敗 **只記錄、不判死**。會自己試錯的 agent 探路
                    # 失敗是常態：掃全 traces 得到 199 次工具錯誤，其中 read 檔不存在 30、
                    # 被自家 deny 規則擋 13、provider 5xx 自己重試撐過去 2… 都與
                    # 「status=SUCCESS 且 1500 字以上的完整報告」同時出現。舊行為把旗標
                    # 黏住，讓 agy 正常退 0、燒 14 萬 token 寫完的報告在分類鏈被丟掉
                    # （帳本 59 筆 transport_fail 有 38 筆 phase=POST_FLIGHT_VERIFY）。
                    message = tool_error.get("message") if isinstance(tool_error, dict) else tool_error
                    reason = (
                        message.strip()[:200]
                        if isinstance(message, str) and message.strip()
                        else step_state or "tool_error"
                    )
                    _ti = tool_info if isinstance(tool_info, dict) else {}
                    name = payload.get("tool_name") or _ti.get("name") or _ti.get("display_name")
                    result.tool_errors.append(
                        f"{_gemini_tool_key(name) or 'unknown'}: {reason}"[:300]
                    )
                    # 只有 step_update 自報「讀被擋」（沒有 denied_actions）這條路：放過就會
                    # 收進「席位沒看到該讀的檔、卻交出一份長報告」的假成功。
                    if _is_gemini_read_tool(name) and any(
                            m in reason.lower() for m in _GEMINI_DENY_MARKERS):
                        result.turn_failed = True
                        result.read_denied = True
                        result.turn_failed_reason = f"Gemini denied read tool: {reason}"[:500]
            elif event == "error" and isinstance(payload, (dict, str)):
                result.turn_failed = True
                msg = payload.get("message") if isinstance(payload, dict) else payload
                if not result.read_denied:
                    result.turn_failed_reason = msg.strip()[:500] if isinstance(msg, str) and msg.strip() else "ERROR"
            elif event == "result" and isinstance(payload, dict):
                response = payload.get("response")
                if isinstance(response, str):
                    state["final_response"] = response
                usage = payload.get("usage")
                if isinstance(usage, dict):
                    state["token_usage"] = usage
                denied_actions = payload.get("denied_actions")
                if denied_actions:
                    names = [
                        str(action.get("action") or action.get("display_name") or "unknown")
                        for action in denied_actions if isinstance(action, dict)
                    ] if isinstance(denied_actions, list) else [str(denied_actions)]
                    keys = [_gemini_tool_key(n) for n in names]
                    result.tool_errors.extend(f"denied: {k or 'unknown'}" for k in keys)
                    # 只有被擋「讀」才致命：席位看不到該看的東西，報告不可信。
                    # 被設計規則擋下的寫檔/命令/MCP/讀網址不影響文字答案的品質。
                    unreadable = [k for k in keys if _is_gemini_read_tool(k)]
                    if unreadable:
                        result.turn_failed = True
                        result.read_denied = True
                        result.turn_failed_reason = f"Gemini denied tool actions: {', '.join(unreadable)}"[:500]
                status = str(payload.get("status") or "").upper()
                if status in {"ERROR", "CANCELED"}:
                    result.turn_failed = True
                    err = payload.get("error")
                    msg = err.get("message") if isinstance(err, dict) else err
                    if not result.read_denied:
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
    result.verdict_text = _strip_terminal(str(state["final_response"]))
    result.token_usage = state["token_usage"]
    result.unknown_event_lines = int(state["unknown_lines"])


def _is_rate_limited(stdout: str, stderr: str) -> bool:
    """掃 stdout + stderr 末尾 2000 字找 rate-limit pattern。"""
    tail = (stdout[-2000:] if stdout else "") + "\n" + (stderr[-2000:] if stderr else "")
    return bool(_RATE_LIMIT_RE.search(tail))


def session_tag() -> str:
    """派發者所屬對話的標記：SLE_SESSION_TAG 優先，其次 Claude／Codex 自帶的 session id；都沒有就空字串（舊行為）。"""
    for k in ("SLE_SESSION_TAG", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID"):
        v = os.environ.get(k, "").strip()
        if v:
            return v
    return ""


DISPATCH: dict = {"prompt_hash": "", "change": "", "round": None, "dispatch_id": ""}  # main() 填，比照 COMMAND；dispatch_id 由 _log 首次寫列時產生


def log_blocked(cwd: Path, arm: str, reason: str, exit_code: int, detail: str = "", *, caller_error=False) -> None:
    """被擋下、沒派出的派發也要留痕（以前只印 stderr，重複派臂與擋下次數量不到）。"""
    _log(cwd, {"ts": datetime.now(timezone.utc).isoformat(), "arm": arm,
               "status": "caller_error" if caller_error else "blocked", "exit": exit_code,
               "elapsed_s": 0.0, "blocked_reason": reason, "stderr_head": detail[:300]})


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
    rec.setdefault("session", session_tag())  # 查帳靠它分辨「哪個對話派的」，不再只靠時間窗
    rec.setdefault("event_id", uuid.uuid4().hex)
    # 一個 council.py 行程＝一次派發：同一行程寫的每一列（preflight／dispatch_start／終態…）共用 dispatch_id，
    # 等待器與帳才能把終態精確配回派發（2026-12-03：同 session／command／prompt_hash 的重派只靠時間窗配不準）；
    # council_pid＝council.py 自己的行程，用來判斷「沒有終態」是還在跑還是已被殺（模型子行程的 pid 在 dispatch_start 的 pid 欄）。
    if not DISPATCH.get("dispatch_id"):
        DISPATCH["dispatch_id"] = uuid.uuid4().hex[:12]
        print(f"[DISPATCH] dispatch_id={DISPATCH['dispatch_id']} council_pid={os.getpid()}（wait_council.py --dispatch-id 可精確等這一次）", file=sys.stderr)
    rec.setdefault("dispatch_id", DISPATCH["dispatch_id"])
    rec.setdefault("council_pid", os.getpid())
    if "research" in DISPATCH:
        rec["research"] = DISPATCH["research"]
    # 成本可量測：提示雜湊（不存原文）、change、輪次；範圍與隔離分開記（scope 不強制、isolation 由 argv 推得）
    if os.environ.get("SLE_POLICY_SHA"):  # 本次派發實際採用的政策身分（council.py 解析後設定）；追溯用
        rec.setdefault("policy_sha", os.environ["SLE_POLICY_SHA"])
        if os.environ.get("SLE_POLICY_RUN_ID"):
            rec.setdefault("policy_run_id", os.environ["SLE_POLICY_RUN_ID"])
    rec.setdefault("prompt_hash", DISPATCH["prompt_hash"])
    rec.setdefault("change", DISPATCH["change"])
    rec.setdefault("round", DISPATCH["round"])
    if SCAN_ROOTS:
        rec.setdefault("scan_roots", [str(r) for r in SCAN_ROOTS])
        rec.setdefault("scope_enforced", False)
    if arm in ISOLATION_SEEN:
        rec.setdefault("isolation", ISOLATION_SEEN[arm])
    if retired_env_notices():
        rec.setdefault("ignored_env", sorted(retired_env_notices()))
    with (d / f"log.{arm}.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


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


CLAUDE_ARM_MODEL = _POLICY["claude_default"][0]   # 別拿掉：不 pin 就吃 ~/.claude/settings.json 的 model（本機是 opus）——


# 席位該花多少與跑什麼模型，不能跟著駕駛自己的偏好漂移。用別名而非型號：CLI 永遠解析成該家族最新版。
CLAUDE_ARM_EFFORT = _POLICY["claude_default"][1]   # 合法值 low/medium/high/xhigh/max（實測 --effort 亂填會被忽略並用預設）。


def _claude_argv(claude_bin: str) -> list[str]:
    # stream-json 才有 mid-run 事件讓閒置看門狗判斷死活（舊 `json` 格式做完才一次吐）；
    # `-p` 模式下 stream-json 必須搭 `--verbose`，否則 CLI 直接報錯退出（2026-09-29 實測）。
    argv = [claude_bin, "-p", "--output-format", "stream-json", "--verbose", "--no-session-persistence"]
    if _is_readonly_command():
        argv += ["--permission-mode", "plan"]
    _m, _e = _claude_pin()
    argv += ["--model", _m, "--effort", _e]
    return _note_isolation("claude", argv)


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
        _require_cli_permission("claude", cwd)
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
        _require_cli_permission("claude", cwd)
        proc.stdin.write(prompt)
        proc.stdin.close()
        if "research" in DISPATCH:
            _log(cwd, {"ts": datetime.now(timezone.utc).isoformat(), "arm": "claude",
                       "status": "dispatch_start", "phase": "dispatch", "pid": proc.pid})
    except _DispatchDenied:
        cleanup_ok = lease.terminate_tree()
        t_out.join(timeout=5)
        t_err.join(timeout=5)
        live_out.close()
        live_err.close()
        if not cleanup_ok:
            raise _ArmLifecycleFailure("撤權後無法確認 Claude 已收回", {"owner": "claude", "cleanup": "failed"})
        raise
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
        if _claude_pin()[0] not in _model:
            _bad.append(f"宣告席位 {_claude_pin()[0]} 但 CLI 自報 model={_model or '（無）'}——pin 沒生效")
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
    response = _claude_result(result.raw_stdout)
    verdict_text = response.get("result") or ""
    token_usage = response.get("usage")
    is_error = response.get("is_error")
    # 工具受限仍可能有完整終答，保留原生錯誤與實讀限制，避免把這份意見當故障重送。
    if ((is_error or proc.returncode) and _trust_partial(response)):
        result.exit = EXIT_WEAK
        result.verdict_text, result.token_usage = verdict_text, token_usage
        result.turn_failed_reason = f"claude exit={proc.returncode}, is_error={is_error}，查原文及工具限制"
        return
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
    if _claude_pin()[0] not in model:
        problems.append(f"宣告席位 {_claude_pin()[0]} 但 CLI 自報 model={model or '（無）'}——pin 沒生效")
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
        global GEMINI_RUNG, GEMINI_LIVE_APPEND
        GEMINI_RUNG = model or None  # 空＝沿用 pin／tier（單級舊路徑）
        GEMINI_LIVE_APPEND = append_live_log
        _run_gemini(prompt, cwd, result)
    elif arm == "claude":
        _run_claude(prompt, cwd, result)
    else:
        raise _ArmUnavailable(f"未知 arm {arm}")


@dataclass(frozen=True)
class ModelDecision:
    """模型決策的唯一輸出。source：`--model`（呼叫端明指）／`tier`（TIERS 表或該 tier 的內建階梯）／
    `fallback`（首選不可用而改用後備，reason 寫原因）。rungs＝[(model, effort)]，第一級是首選。"""
    arm: str
    tier: str
    rungs: list
    source: str
    reason: str = ""


def _gemini_primary() -> str:
    return CLI_MODEL_GEMINI or _upgraded(TIERS[TIER]["gemini"], "gemini") or _AGY_DEFAULT_MARK


def resolve_model(arm: str) -> ModelDecision:
    """模型與推理強度的**唯一**決策點（取代 `_ladder_rungs_for`／`_claude_pin` 的各自決定）。
    優先序：`--model`／`--effort` ＞ TIERS ＞ 階梯自帶值；環境變數 SLE_*_MODEL 不參與。
    非 gemini 臂回傳空 rungs 時由呼叫端當單級預設（本函式不回空，除 gemini 額度全耗盡）。"""
    t = TIERS[TIER]
    if arm == "codex":
        if CLI_MODEL_CODEX:
            return ModelDecision(arm, TIER, [(CLI_MODEL_CODEX, SLE_CODEX_REASONING_EFFORT)], "--model")
        eff = CODEX_CLI_EFFORT or (SLE_CODEX_REASONING_EFFORT if t["codex_ladder"] else "")
        return ModelDecision(arm, TIER, [(_upgraded(m, "codex"), eff or e) for m, e in (t["codex_ladder"] or MODEL_LADDER)], "tier")
    if arm == "claude":
        return ModelDecision(arm, TIER, [_claude_pin()], "--model" if CLAUDE_OVERRIDE_MODEL else "tier")
    if arm == "gemini":
        primary = _gemini_primary()
        rungs = _gemini_expand([(primary, "")])
        src = "--model" if CLI_MODEL_GEMINI else "tier"
        reason = ""
        if rungs and rungs[0][0] != primary:
            src, reason = "fallback", f"首選 {primary} 的額度群組已耗盡，改用 {rungs[0][0]}"
        elif len(rungs) > 1:
            reason = f"後備 {rungs[1][0]} 僅在額度牆時換級"
        return ModelDecision(arm, TIER, rungs, src, reason)
    return ModelDecision(arm, TIER, [], "tier")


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
        # phase == "PAUSE"：授權拒絕、Headroom 預檢（首次唯讀逾時回 3 除外）／修復或 dispatcher 自身例外判定的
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

    def send() -> None:
        # 每一級與同級重試都須在等待後重核。傳輸端在交出提示詞前再核一次。
        dispatch_state["n"] += 1
        _require_cli_permission(arm, cwd)
        _run_one(arm, prompt, cwd, result, model=model, effort=effort, append_live_log=dispatch_state["n"] > 1)

    try:
        send()

        # rate-limit 偵測 → retry 1 次（既有同模型單次重試）。已帶已知死亡標記（早夭／
        # 閒置／哨兵／turn.failed）的 result 不進 retry。design D2a：MUST NOT 用
        # `not result.in_flight` 當前置條件——`_run_one` 派工前一律把 in_flight 設真，
        # 這個守衛恆假，會讓 rate-limit 重試永遠不會發生（本 change 修復的三個死碼之一）。
        # gemini 額度牆（Resets in 23h…）等多久都一樣：不做同模型重試，直接交給 run_arm 換額度群組。
        gemini_wall = arm == "gemini" and _gemini_quota_wall(result)
        if arm != "gemini" and result.exit not in (0, EXIT_PAUSE) and not _has_known_failure_marker(result) and _is_rate_limited(result.raw_stdout, result.raw_stderr):
            if RATE_LIMIT_RETRY_S > 0:
                print(
                    f"[RATE-LIMIT: {arm}] 偵測到 rate-limit pattern、sleep {RATE_LIMIT_RETRY_S}s retry 1 次",
                    file=sys.stderr,
                )
                time.sleep(RATE_LIMIT_RETRY_S)
                retry_count = 1
                # fresh result for retry
                result = _ArmResult()
                try:
                    send()
                    if result.exit != 0 and _is_rate_limited(result.raw_stdout, result.raw_stderr):
                        result.exit = EXIT_RATE_LIMIT
                except _DispatchDenied:
                    raise
                except _ArmLifecycleFailure as exc:
                    print(f"[RETRY-ORPHAN-REAP-FAILED: {arm}] {exc}", file=sys.stderr)
                    result.phase = "PAUSE"
                    result.recovery = exc.recovery
                    result.exit = EXIT_PAUSE
                    retry_terminal_status = "orphan_reap_failed"
                except _ArmUnavailable as exc:
                    print(f"[RETRY-UNAVAILABLE: {arm}] {exc}", file=sys.stderr)
                    result.exit = EXIT_UNAVAILABLE
                    # 不寫進帳本就查不出是 60 多個 raise 點裡的哪一個（stderr 只活在當下）
                    # 已存的原因更精準（來自解析器）就不被這層通用訊息頂掉
                    result.turn_failed_reason = result.turn_failed_reason or str(exc)[:500]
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
        elif result.exit == EXIT_PAUSE:
            status = "pause"
        elif result.early_failed or result.idle_failed:
            result.exit = EXIT_SILENT
            status = "silent"
        elif gemini_wall:
            result.exit = EXIT_RATE_LIMIT
            status = "rate_limit"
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
        if "research" not in DISPATCH and arm != "gemini" and result.verdict_text and not result.idle_failed:
            print(result.verdict_text)

        # transport-fail / silent / rate-limit：印 stderr_head 給主代理看根因
        if result.exit in (EXIT_UNAVAILABLE, EXIT_SILENT, EXIT_RATE_LIMIT):
            # codex impl-review m-1 修法：strip terminal codes 防 ANSI/OSC 汙染主代理可讀性
            head = _strip_terminal(result.raw_stderr or "")[:500]
            # 看原因有沒有、不看旗標：被守門擋那條路只填原因不設旗標（旗標的語意是「turn 自己掛」）
            turn_failed_note = f" turn_failed_reason={result.turn_failed_reason!r}" if result.turn_failed_reason else ""
            print(
                f"[ARM-{status.upper()}: {arm}] exit={result.exit} stderr_head={head!r}{turn_failed_note}",
                file=sys.stderr,
            )

    except _DispatchDenied as exc:
        import sle_policy
        print(f"[POLICY-DENIED] {arm}：{exc}", file=sys.stderr)
        result.phase = "PAUSE"
        status = "pause"
        result.exit = EXIT_PAUSE
        result.turn_failed_reason = str(exc)[:500]
        result.recovery = {"reason": "policy_denied" if exc.confirmed else "policy_unverified"}
        if exc.confirmed and dispatch_state["n"] == 1:
            result.recovery["not_sent"] = True
            sle_policy.void_round_admission(cwd, DISPATCH.get("admitted"))
        result.elapsed_s = time.monotonic() - t0
    except _ArmLifecycleFailure as exc:
        print(f"[ARM-ORPHAN-REAP-FAILED: {arm}] {exc}", file=sys.stderr)
        result.phase = "PAUSE"
        result.recovery = exc.recovery
        result.exit = EXIT_PAUSE
        status = "orphan_reap_failed"
        result.elapsed_s = time.monotonic() - t0
    except _ArmUnavailable as exc:
        print(f"[ARM-UNAVAILABLE: {arm}] {exc}", file=sys.stderr)
        # 同上：被守門擋掉的席位（例：SCAN_ROOTS 指進 .rsx/run）事後要能在帳本查出原因，
        # 否則 18 筆 status=unavailable、elapsed_s=0.0 那族永遠是一團迷雾。
        # 同上：已存原因優先，通用訊息只補空缺。
        result.turn_failed_reason = result.turn_failed_reason or str(exc)[:500]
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


def model_family(arm: str, model: str) -> str:
    """實際模型家族：照模型名判；Gemini 臂經 agy 換到 claude-* 記 claude（同源要看得出來）。
    沒有任何一級執行（空字串）記 unknown；codex／claude CLI 只會跑自家模型，名字認不出仍記自家；
    Gemini 臂認不出的名字（例如 agy 預設未回報）記 unknown，不猜。"""
    m = (model or "").lower()
    if not m:
        return "unknown"
    for prefix, family in (("claude", "claude"), ("gemini", "gemini"), ("gpt", "openai"), ("o3", "openai"), ("o4", "openai")):
        if m.startswith(prefix):
            return family
    return {"codex": "openai", "claude": "claude"}.get(arm, "unknown")


def run_arm(arm: str, prompt: str, cwd: Path, enforce_recovery: bool = False) -> int:
    """design D2：Headroom preflight（迴圈外、只跑一次）→ 解析階梯 → 迴圈呼叫
    `_run_rung` → 依 exit_code 決定續下一級或結束 → 收尾（健康探針、log）。codex 依失敗
    類別換級；gemini 只在額度牆換級（見 `_gemini_expand`）；claude 與 pin 生效時只跑一級。"""
    ts = datetime.now(timezone.utc).isoformat()
    t0 = time.monotonic()

    if enforce_recovery and _arm_uses_headroom(arm):
        preflight_result = _ArmResult()
        if not _preflight_arm(arm, cwd, preflight_result):
            elapsed_s = time.monotonic() - t0
            unavailable = preflight_result.recovery.get("status") == "unavailable"
            code = EXIT_UNAVAILABLE if unavailable else EXIT_PAUSE
            rec = {
                "ts": ts, "arm": arm, "status": "unavailable" if unavailable else "pause",
                "exit": code, "elapsed_s": round(elapsed_s, 1),
                "chars": 0, "retry_count": 0, "stderr_head": "", "trace_path": "",
                "token_usage": None, "report60s_chars": None, "unknown_event_lines": 0,
                "turn_failed_reason": "", "health_probe": "",
                "tool_error_count": 0, "tool_errors": [],
                "phase": preflight_result.phase, "recovery": preflight_result.recovery,
                "rungs": [],
            }
            _log(cwd, rec)
            if unavailable:
                print(f"[ARM-UNAVAILABLE: {arm}] Headroom 首次健康查詢逾時，未送至模型。", file=sys.stderr)
            else:
                print(_preflight_pause_message(arm, preflight_result.recovery), file=sys.stderr)
            return code

    # 2026-09-29：兩級不再共用時間預算。第一級因閒置或失敗結束就一定開第二級——舊設計
    # 讓第一級可吃光整臂預算，「第一級跑太久」正好是保證第二級永遠跑不到的那種失敗（F116）。
    if arm == "gemini" and CLI_MODEL_GEMINI.lower().startswith("gpt"):
        print("[ARM-UNAVAILABLE: gemini] 不允許 GPT 模型", file=sys.stderr)
        return EXIT_UNAVAILABLE
    ladder_rungs = resolve_model(arm).rungs
    rungs = ladder_rungs if arm == "gemini" else ladder_rungs or [("", "")]
    dispatch_state = {"n": 0}
    rung_records: list[dict] = []
    result: _ArmResult | None = None
    exit_code = EXIT_PAUSE
    status = "unknown"

    if not rungs:
        result = _ArmResult()
        result.exit = exit_code = EXIT_RATE_LIMIT
        result.turn_failed_reason = "所有可用的 Gemini 額度群組已耗盡"
        status = "rate_limit"
        print(f"[QUOTA-EXHAUSTED: gemini] {result.turn_failed_reason}", file=sys.stderr)

    for idx, (model, effort) in enumerate(rungs):
        result, exit_code, status = _run_rung(arm, prompt, cwd, model, effort, dispatch_state)
        rung_records.append({
            "rung": idx + 1, "model": model, "effort": effort,
            "status": status, "exit": exit_code, "elapsed_s": round(result.elapsed_s, 1),
            "token_usage": result.token_usage,  # 每級各自留痕；缺值保持 None（不補 0），總成本才算得出各級嘗試
            "stderr_head": _strip_terminal(result.raw_stderr or "")[:500],
            "turn_failed_reason": result.turn_failed_reason,
        })
        if idx == len(rungs) - 1:
            break
        if arm == "gemini":
            # gemini 只在撞額度牆時換級（其他失敗換模型也一樣會死）。不看分類結果：額度牆夾著部分答案時
            # review／drift_hunt 會被判 weak、muse 會被判成功，若先看分類就永遠換不了級（drift 實測）。
            if not _gemini_quota_wall(result):
                break
            dead_group = _agy_group("" if model == _AGY_DEFAULT_MARK else model)
            if dead_group != "unknown":
                rungs[idx + 1:] = [r for r in rungs[idx + 1:] if _agy_group("" if r[0] == _AGY_DEFAULT_MARK else r[0]) != dead_group]
            if idx == len(rungs) - 1:
                break  # 後備全在同一個已撞牆的群組
            print(f"[QUOTA-SWITCH: gemini] {model or _AGY_DEFAULT_MARK} 撞額度牆，換 {rungs[idx + 1][0]}", file=sys.stderr)
        elif not _should_advance_rung(exit_code, result):
            break

    assert result is not None
    if ("research" not in DISPATCH and arm == "gemini" and result.verdict_text and not result.idle_failed
            and not result.turn_failed and not result.read_denied
            and not _is_error_sentinel(result.verdict_text) and not _gemini_quota_wall(result)):
        print(result.verdict_text)
    global GEMINI_RUNG, GEMINI_LIVE_APPEND
    GEMINI_RUNG = None  # 不讓本次的 rung 模型殘留到下一次呼叫
    GEMINI_LIVE_APPEND = False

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
        # 觀測用，不影響 exit：中途工具錯誤不判死之後，要靠這兩欄看出席位一路撞了什麼
        "tool_error_count": len(result.tool_errors),
        "tool_errors": result.tool_errors[:5],
        "health_probe": health_probe,
        "phase": result.phase,
        "recovery": result.recovery,
        "rungs": rung_records,
        # 頂層一眼可查：終態那一級的模型／思考程度，加提示字元數（耗時回歸用，比對題目大小）；明細仍在 rungs
        "model": rung_records[-1]["model"] if rung_records else "",
        "model_family": model_family(arm, rung_records[-1]["model"] if rung_records else ""),
        "effort": rung_records[-1]["effort"] if rung_records else "",
        "prompt_chars": len(prompt),
    }
    if "research" in DISPATCH and status in ("ok", "weak", "ok_partial") and result.verdict_text.strip():
        # 使用本次程序的結構化事件或確切模型參數，絕不解析回答文字推測來源。
        init = _claude_init_event(result.raw_stdout) if arm == "claude" else {}
        rec["native_model"] = init.get("model") if arm == "claude" else rec["model"]
        if arm == "claude" and (init.get("type") != "system" or rec["model"] not in str(init.get("model"))):
            rec["native_model"] = None
        rec["native_context"] = init.get("session_id") if arm == "claude" else DISPATCH["dispatch_id"]
        rec["native_report_sha256"] = hashlib.sha256(result.verdict_text.strip().replace("\r\n", "\n").encode()).hexdigest()
        print(result.verdict_text)  # 只保存最後一級的原文，保留 weak／ok_partial 原狀態。
    _log(cwd, rec)
    return exit_code
