#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""sle_policy.py — SLE 政策的唯一解析入口（預設 < 全域 < 專案 < 單次覆寫，每輪鎖定）。

層級（後者蓋前者，逐鍵合併）：
  defaults  scripts/sle_policy_defaults.json   隨 plugin 發布，唯讀；外掛更新只換這層
  global    ~/.sle/policy.json                 使用者偏好（SLE_POLICY_GLOBAL 可改路徑）；外掛更新不碰
  project   <專案根>/.rsx/policy.json          專案覆寫（專案根＝--cwd 往上找到 .rsx 或 openspec）
  run       --set key=JSON（可重複）／環境變數 SLE_POLICY_SET（JSON 物件） 單次覆寫，不落檔

子命令：show／get／explain／set／unset／restore／validate／migrate／lock／dispatch-plan／git-check／wizard
輸出一律 JSON（wizard 除外）；退出碼 0＝成功、2＝政策或參數無效（不默默忽略）。
硬限制（HARD_LIMITS）不是政策鍵，任何層都無法放寬。
鎖定：`lock` 把本輪生效政策＋來源＋sha 存到 <專案根>/.rsx/run/policy/<run-id>.json；
之後帶 `--run-id` 的讀取只認鎖，設定檔改了要到下一次 `lock` 才生效。
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLI_RETRY_LIMIT = 2  # 同 run 同臂最多嘗試次數（首次＋原樣重試一次；council.md「普通失敗先原樣重試」），之後走補位
DEFAULTS_PATH = HERE / "sle_policy_defaults.json"
SCHEMA_VERSION = 1
STAGES = ("plan", "ship", "review", "drift_hunt", "muse")
CAPABILITY_TTL_S = 300
RUNTIME_CAPABILITIES = {
    "subagent": {
        "codex": {"status": "supported", "tool": "functions.collaboration.spawn_agent"},
        "claude": {"status": "unknown", "tool": "Agent"},
        "gemini": {"status": "unknown", "tool": "host-adapter-required"},
        "agy": {"status": "unknown", "tool": "host-adapter-required"},
    }
}
COMMANDS_BY_STAGE = {"plan": ("drift_hunt", "review"), "ship": ("review", "drift_hunt"),
                     "review": ("review",), "drift_hunt": ("drift_hunt",), "muse": ("muse",)}
import council_shared  # 席位名單的唯一正本；政策不再自己維護第二份

_DEF_SEATS = json.loads(DEFAULTS_PATH.read_text(encoding="utf-8"))["council"]["seats"]
# 名單來自席位登記表；預設檔還沒有項目的新席位不受政策管制（自檢斷言「登記表＝受管制名單」，所以在 source repo 不會漏）
WEB_PROVIDERS = tuple(p for p in council_shared.WEB_SEATS if p in _DEF_SEATS)
PROVIDERS = tuple(p for p in tuple(council_shared.CLI_ARMS) + tuple(council_shared.WEB_SEATS) if p in _DEF_SEATS)
HARD_LIMITS = ("force_push", "history_rewrite", "delete_remote_branch", "commit_out_of_scope_files",
               "commit_or_push_secrets", "bypass_review_release_land_or_ledger", "unauthorized_remote")
# 不是政策鍵：任何層都放寬不了。git-check 會原樣回報，呼叫端不得因政策 allow 就略過。
CUSTOM_BACKENDS = ("school-agent",)  # 使用者自備的降級後端（direct_seat profile 名）；沒列進 council.fallback.custom_backends 的一律不探測、不呼叫
ENUMS = {
    "governance.mode": ("guarded", "trust"),
    "council.seats.chatgpt.fallback": ("subagent", "absent"),
    "council.seats.gemini_web.fallback": ("subagent", "absent"),
    "git.commit": ("auto", "ask", "never"),
    "git.push": ("auto", "ask", "never"),
    "history.write": ("ask", "auto", "never"),
    "consent.web_transfer": ("unasked", "allow", "deny"),
    "consent.paid_resources": ("unasked", "allow", "deny"),
    "consent.cli_fallback": ("unasked", "allow", "deny"),
    "autonomy.mode": ("interactive", "assisted", "autonomous"),
}
for _p in PROVIDERS:
    for _s in STAGES:
        ENUMS[f"council.dispatch.{_p}.{_s}"] = ("off", "split", "merged", "fallback") if _p in WEB_PROVIDERS else ("off", "split", "merged")
# 誠實揭露：哪些鍵已被程式機械強制，其餘由技能照 dispatch-plan／git-check 的輸出執行
ENFORCED = {
    "governance.mode": "sle_policy.py 鎖定任務模式，續輪沿用原鎖。check_goal_ledger.py 與 direct_seat.py 核對研究入口，舊帳不可改綁 Trust",
    "consent.web_transfer": "網頁派發與補件須為 allow。有任務鎖時核對原鎖與現行許可，收取既有回程不等於新送件",
    "consent.cli_fallback": "未同意不列降級階梯。research_order 核對 CLI 失效補位的原鎖與現行許可，原生宿主席不一律屬降級",
    "council.fallback.custom_backends": "direct_seat.py 准入與研究補位核對原鎖和現行登記的交集，呼叫學校代理前重查登記",
    "council.seats.*.enabled": "web_seat.py 派發前檢查（網頁席位）；council.py 派 CLI 臂前檢查（[POLICY-DENIED]、exit 2）；dispatch-plan 決定本輪名單",
    "council.dispatch.*": "web_seat.py 與 web_seat_core.py 派發前檢查 --policy-stage／--command、policy SHA 及 required Web 的 run-bound 資源觀測；council.py 檢查 CLI 臂啟閉、階段／命令一致及 required Web 授權；dispatch-plan 給順序",
    "council.conversation.continue_within_change": "web_seat.py 拒絕 --continue-from（設為 false 時）",
    "council.models": "council_arms.py 載入；council.py 啟動前預掃 --cwd／--policy-run-id 設環境變數供它讀（專案層與鎖定值）",
    "git.*": "git-check 回 allow/deny；技能必須先問它",
    "council.review.max_rounds": "check_round_budget：council.py／web_seat.py／direct_seat.py 派發前依 --change／--round 擋超額輪與同席重派；政策層只能調低，加輪只認使用者手簽 grants",
}


class PolicyError(Exception):
    pass


def defaults() -> dict:
    return json.loads(DEFAULTS_PATH.read_text(encoding="utf-8"))


def global_path() -> Path:
    return Path(os.environ.get("SLE_POLICY_GLOBAL") or Path.home() / ".sle" / "policy.json")


def project_root(cwd: str | Path) -> Path:
    p = Path(cwd).resolve()
    for q in (p, *p.parents):
        if (q / ".rsx").is_dir() or (q / "openspec").is_dir():
            return q
    return p


def project_path(cwd: str | Path) -> Path:
    return project_root(cwd) / ".rsx" / "policy.json"


def capability_path(cwd: str | Path, run_id: str, host: str = "codex", capability: str = "subagent") -> Path:
    _validate_run_id(run_id)
    if host not in HOST_SELF_ARM or capability not in RUNTIME_CAPABILITIES:
        raise PolicyError("未知宿主或 capability")
    return project_root(cwd) / ".rsx" / "run" / "capabilities" / run_id / host / f"{capability}.json"


def _validate_run_id(run_id: str | None) -> None:
    if (not isinstance(run_id, str) or not run_id or run_id.startswith(".")
            or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for ch in run_id)):
        raise PolicyError(f"run-id 不合法：{run_id!r}")


def capability_probe_attempt(cwd: str | Path, run_id: str | None, host: str, capability: str) -> int | str | None:
    """Allow one fresh probe after an explicit host-adapter failure; never replay an unresolved intent."""
    if not run_id:
        return 1
    try:
        _validate_run_id(run_id)
    except PolicyError:
        return "corrupt"
    path = project_root(cwd) / ".rsx" / "run" / "recovery" / run_id / "execution-state.json"
    if not path.exists():
        return 1
    import sle_recovery
    try:
        state = sle_recovery.load_execution_journal(path)
    except (OSError, ValueError, sle_recovery.RecoveryError):
        return "corrupt"
    completed_probes = 0
    unresolved = False
    for row in state["actions"].values():
        result, action_doc = row.get("result"), row.get("action")
        if (isinstance(action_doc, dict) and action_doc.get("type") == "HOST_TOOL_PROBE"
                and action_doc.get("host") == host and action_doc.get("capability") == capability
                and row.get("status") in {"INTENT", "UNRESOLVED_EXTERNAL_EFFECT"}):
            unresolved = True
        if row.get("status") != "RECEIPTED":
            continue
        if (isinstance(result, dict) and isinstance(action_doc, dict)
                and result.get("status") in {"available", "unavailable", "failed"}
                and action_doc.get("type") == "HOST_TOOL_PROBE" and action_doc.get("host") == host
                and action_doc.get("capability") == capability):
            completed_probes += 1
    if unresolved:
        return "unresolved"
    return completed_probes + 1 if completed_probes < 2 else None


def read_capability_receipt(cwd: str | Path, run_id: str | None, host: str, capability: str = "subagent") -> dict:
    """只接受同一 run/host 的新鮮觀測；registry 支援聲明不等於即時工具可用。"""
    base = RUNTIME_CAPABILITIES.get(capability, {}).get(host, {"status": "unknown", "tool": "host-adapter-required"})
    unknown = {"schema": "sle-runtime-capability/v1", "capability": capability, "host": host,
               "registry_version": 1, "support": base["status"], "tool": base["tool"], "status": "unknown",
               "source": None, "observed_at": None, "expires_at": None}
    if not run_id:
        return unknown
    p = capability_path(cwd, run_id, host, capability)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if (d.get("schema") != unknown["schema"] or d.get("capability") != capability or d.get("host") != host
                or d.get("run_id") != run_id or d.get("registry_version") != 1
                or d.get("status") not in ("available", "unavailable")):
            return unknown
        observed_raw, expires_raw = d["observed_at_epoch"], d["expires_at_epoch"]
        if isinstance(observed_raw, bool) or isinstance(expires_raw, bool):
            return unknown
        observed, expires = float(observed_raw), float(expires_raw)
        now = time.time()
        if (not math.isfinite(observed) or not math.isfinite(expires) or observed > now + 30
                or expires < observed or expires <= now or expires - observed > CAPABILITY_TTL_S):
            return unknown
        return {**unknown, **d}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return unknown


def write_capability_receipt(cwd: str | Path, run_id: str, host: str, capability: str,
                             receipt_file: str | Path) -> dict:
    _validate_run_id(run_id)
    if host not in HOST_SELF_ARM or capability not in RUNTIME_CAPABILITIES:
        raise PolicyError("未知宿主或 capability")
    base = RUNTIME_CAPABILITIES[capability][host]
    if base["status"] != "supported":
        raise PolicyError(f"{host} 尚無已驗證的 {capability} host adapter；維持 UNKNOWN")
    receipt_path = Path(receipt_file).resolve()
    receipt_root = project_root(cwd) / ".rsx" / "run" / "recovery" / run_id / "receipts"
    if receipt_path.parent != receipt_root.resolve():
        raise PolicyError("probe receipt 必須位於此 run 的 recovery/receipts 目錄")
    import sle_recovery
    try:
        raw = receipt_path.read_bytes()
        probe = json.loads(raw)
        receipt_sha = hashlib.sha256(raw).hexdigest()
        state = sle_recovery.load_execution_journal(receipt_root.parent / "execution-state.json")
    except (OSError, ValueError, sle_recovery.RecoveryError) as exc:
        raise PolicyError(f"probe receipt 或 execution state 缺失／損壞：{exc}")
    if not isinstance(probe, dict):
        raise PolicyError("probe receipt 頂層必須是物件")
    if receipt_path.name != f"{probe.get('action_id')}.json":
        raise PolicyError("probe receipt filename must match its action id")
    action_rows = [row for row in state["actions"].values()
                   if isinstance(row.get("action"), dict)
                   and row["action"].get("action_id") == probe.get("action_id")]
    action_doc = action_rows[0].get("action") if len(action_rows) == 1 else {}
    action_result = action_rows[0].get("result") if len(action_rows) == 1 else {}
    if not isinstance(action_doc, dict):
        action_doc = {}
    if not isinstance(action_result, dict):
        action_result = {}
    if (probe.get("schema") != "sle-host-action-receipt/v1"
            or probe.get("run_id") != run_id or probe.get("host") != host
            or probe.get("capability") != capability or probe.get("tool") != base["tool"]
            or probe.get("status") not in {"available", "unavailable"}
            or len(action_rows) != 1 or action_rows[0].get("status") != "RECEIPTED"
            or action_doc.get("type") != "HOST_TOOL_PROBE"
            or action_doc.get("owner") != "host-adapter"
            or action_doc.get("host") != host
            or action_doc.get("capability") != capability
            or action_doc.get("tool") != base["tool"]
            or action_result.get("status", probe["status"]) != probe["status"]
            or action_result.get("receipt_sha256") != receipt_sha):
        raise PolicyError("probe receipt 與 run/host/tool 或已登記 host action 不符")
    now = time.time()
    observed_raw = probe.get("observed_at_epoch", 0)
    if isinstance(observed_raw, bool):
        raise PolicyError("probe receipt 時間格式無效")
    try:
        observed = float(observed_raw)
    except (TypeError, ValueError) as exc:
        raise PolicyError("probe receipt 時間格式無效") from exc
    if not math.isfinite(observed) or observed > now + 30 or now - observed >= CAPABILITY_TTL_S:
        raise PolicyError("probe receipt 已過期或時間在未來")
    d = {"schema": "sle-runtime-capability/v1", "registry_version": 1, "run_id": run_id,
         "capability": capability, "host": host, "support": base["status"], "tool": base["tool"],
         "status": probe["status"], "source": "host-adapter-receipt", "probe_action_id": probe["action_id"],
         "probe_receipt_sha256": receipt_sha, "observed_at_epoch": observed,
         "expires_at_epoch": observed + CAPABILITY_TTL_S}
    p = capability_path(cwd, run_id, host, capability)
    with sle_recovery.file_lock(p.with_suffix(".lock")) as acquired:
        if not acquired:
            raise PolicyError("能力快照忙碌，保留原收據待對帳")
        latest = read_capability_receipt(cwd, run_id, host, capability)
        if latest["status"] != "unknown":
            previous = float(latest["observed_at_epoch"])
            if previous > observed or (previous == observed and latest["status"] == "unavailable"):
                return latest
        sle_recovery.atomic_json(p, d)
    return d


def _read_layer(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise PolicyError(f"{path} 讀不到或不是 JSON：{e}")
    if not isinstance(d, dict):
        raise PolicyError(f"{path} 頂層必須是物件")
    return migrate_data(d, path)


def migrate_data(d: dict, path: Path | None = None) -> dict:
    """設定檔遷移鏈：沒有 schema_version 視為 v0（只缺戳記）；比現行新的拒收（不降級解讀）。
    之後 schema 改版就在 MIGRATIONS 加一個 {from_version: fn}；舊使用者檔升級時偏好原樣保留。"""
    v = d.get("schema_version", 0)
    if not isinstance(v, int) or isinstance(v, bool) or v < 0:
        raise PolicyError(f"{path or '設定'} 的 schema_version 無效：{v!r}")
    if v > SCHEMA_VERSION:
        raise PolicyError(f"{path or '設定'} 是 schema v{v}，本版只懂到 v{SCHEMA_VERSION}；請升級 SLE，不默默忽略")
    out = copy.deepcopy(d)
    if isinstance(out.get("git"), dict):
        out["git"].pop("autopilot", None)  # 已移除的舊鍵：讀得進來、不報未知鍵，也不再生效
        if not out["git"]:
            out.pop("git")  # 只剩舊鍵時別留下空物件，否則 validate 會把空 git 當未知葉子
    while v < SCHEMA_VERSION:
        out = MIGRATIONS[v](out)
        v += 1
    out["schema_version"] = SCHEMA_VERSION
    return out


MIGRATIONS: dict = {0: lambda d: d}  # v0→v1 只補戳記


def _merge(base: dict, over: dict) -> dict:
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = copy.deepcopy(v)
    return base


def _is_models(p: str) -> bool:
    return p == "council.models" or p.startswith("council.models.")  # 精確比對：council.modelsX 不是 models 子樹


def _leaves(d: dict, pre: str = ""):
    for k, v in d.items():
        p = f"{pre}.{k}" if pre else k
        if isinstance(v, dict) and v and not _is_models(p):
            yield from _leaves(v, p)
        else:
            yield p, v


def _walk(d: dict, pre: str = ""):
    """到最深的純量／陣列葉（含 council.models 內部），給來源追蹤用。"""
    for k, v in d.items():
        p = f"{pre}.{k}" if pre else k
        if isinstance(v, dict) and v:
            yield from _walk(v, p)
        else:
            yield p, v


def _get(d: dict, key: str):
    cur = d
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise KeyError(key)
        cur = cur[part]
    return cur


def _set(d: dict, key: str, val) -> None:
    parts = key.split(".")
    cur = d
    for part in parts[:-1]:
        cur = cur.setdefault(part, {})
        if not isinstance(cur, dict):
            raise PolicyError(f"{key} 的上層不是物件")
    cur[parts[-1]] = val


def _del(d: dict, key: str) -> bool:
    parts = key.split(".")
    cur = d
    chain = [d]
    for part in parts[:-1]:
        cur = cur.get(part)
        if not isinstance(cur, dict):
            return False
        chain.append(cur)
    hit = cur.pop(parts[-1], _MISSING) is not _MISSING
    for parent, part, child in reversed(list(zip(chain, parts, chain[1:]))):  # 刪空的上層，免得留下空物件被當未知鍵
        if not child:
            parent.pop(part, None)
    return hit


_MISSING = object()


def validate_models(d: dict) -> None:
    """council.models 的結構驗證（原 council_arms._load_policy 的檢查，搬到這裡成唯一份）。"""
    def pair(r):
        return isinstance(r, (list, tuple)) and len(r) == 2 and all(isinstance(x, str) and x.strip() for x in r)

    def ladder(x):
        return isinstance(x, list) and bool(x) and all(pair(r) for r in x)
    try:
        q = d["quota"]
        assert all(isinstance(q[k], float) and not isinstance(q[k], bool) for k in ("saver_below", "gemini_low_below")) \
            and 0 < q["gemini_low_below"] <= q["saver_below"] <= 1, "quota 門檻需為 0<gemini_low<=saver<=1 的小數"
        assert pair(d["claude_default"]) and isinstance(d["gemini_fallback"], str) and d["gemini_fallback"].strip(), "claude_default／gemini_fallback 格式錯"
        assert ladder(d["codex_default_ladder"]) and len(d["codex_default_ladder"]) >= 2, "codex_default_ladder 至少兩級、每級 [model, effort]"
        assert set(d) == {"quota", "claude_default", "gemini_fallback", "codex_default_ladder", "tiers"}, f"council.models 只允許 quota／claude_default／gemini_fallback／codex_default_ladder／tiers，多或少：{sorted(set(d) ^ {'quota', 'claude_default', 'gemini_fallback', 'codex_default_ladder', 'tiers'})}"
        assert set(q) == {"saver_below", "gemini_low_below"}, "quota 只允許 saver_below／gemini_low_below"
        assert set(d["tiers"]) == {"easy", "normal", "hard", "saver"}, "tiers 必須剛好是 easy／normal／hard／saver"
        assert all(set(t) == {"claude", "codex_ladder", "gemini"} for t in d["tiers"].values()), "每個 tier 只允許 claude／codex_ladder／gemini"
        for k, t_ in d["tiers"].items():
            assert isinstance(t_["gemini"], str) and t_["gemini"].strip(), f"{k}.gemini 不可空"
            assert t_["claude"] is None or pair(t_["claude"]), f"{k}.claude 須為 null 或 [model, effort]"
            assert t_["codex_ladder"] is None or ladder(t_["codex_ladder"]), f"{k}.codex_ladder 須為 null 或 [[model, effort]…]"
    except (AssertionError, KeyError, TypeError) as e:
        raise PolicyError(f"council.models 無效：{e!r}")


def validate(eff: dict) -> list[str]:
    """回傳錯誤清單（空＝有效）。未知鍵、型別不符、列舉外的值、不支援的組合都列出，不默默忽略。"""
    errs: list[str] = []
    ref = dict(_leaves(defaults()))
    got = dict(_leaves(eff))
    for k in got:
        if k == "_doc" or k == "schema_version":
            continue
        if k not in ref and not _is_models(k):
            errs.append(f"未知政策鍵 {k}")
    for k, rv in ref.items():
        if k in ("_doc", "schema_version") or _is_models(k):
            continue
        if k not in got:
            errs.append(f"缺少政策鍵 {k}")
            continue
        v = got[k]
        if type(v) is not type(rv):
            errs.append(f"{k} 型別應為 {type(rv).__name__}，收到 {type(v).__name__}")
        elif k in ENUMS and v not in ENUMS[k]:
            errs.append(f"{k} 只能是 {ENUMS[k]}，收到 {v!r}")
        elif isinstance(v, int) and not isinstance(v, bool) and v < 0:
            errs.append(f"{k} 不可為負數")
    try:
        validate_models(eff["council"]["models"])
    except (PolicyError, KeyError) as e:
        errs.append(str(e))
    if errs:
        return errs
    c = eff["council"]
    for p in CLI_PROVIDERS:
        for s in STAGES:
            if c["dispatch"][p][s] == "merged":
                errs.append(f"council.dispatch.{p}.{s}=merged 不支援：CLI 席位的 review 與 drift_hunt 是兩個獨立呼叫，只有網頁席位能合併派發（改 split 或 off）")
    for s in ("review", "drift_hunt", "muse"):
        for p in PROVIDERS:
            if c["dispatch"][p][s] == "merged":
                errs.append(f"council.dispatch.{p}.{s}=merged 不支援：{s} 階段只有單一 command，沒有可合併的對象（合併只屬於 plan／ship）")
    bad_be = [x for x in eff["council"]["fallback"]["custom_backends"] if x not in CUSTOM_BACKENDS]
    if bad_be:
        errs.append(f"council.fallback.custom_backends 只能列 {CUSTOM_BACKENDS}，收到 {bad_be!r}")
    if not all(isinstance(x, str) for x in eff["setup"]["acknowledged"]):
        errs.append("setup.acknowledged 只能是字串清單")
    if not 1 <= eff["research"]["min_seats"] <= 3:
        errs.append("research.min_seats 只能是 1–3（適用新建 Guarded 帳本與 Trust 任務，不追溯變更既有席數）")
    for p in WEB_PROVIDERS:
        if c["seats"][p]["required"] and not c["seats"][p]["enabled"]:
            errs.append(f"council.seats.{p}.required=true 但 enabled=false：必要席不能同時關閉")
        if c["seats"][p]["required"]:
            fallback = [st for st in ("plan", "ship", "review", "drift_hunt") if c["dispatch"][p][st] == "fallback"]
            if fallback:
                errs.append(f"council.seats.{p}.required=true 但 council.dispatch.{p}.{'/'.join(fallback)}=fallback：必要席不能條件式待命")
            off = [st for st in ("plan", "ship", "review", "drift_hunt") if c["dispatch"][p][st] == "off"]
            if off:
                errs.append(f"council.seats.{p}.required=true 但 council.dispatch.{p}.{'/'.join(off)}=off：必要席在審查階段不能被關掉")
    return errs


def validate_layer(content: dict) -> list[str]:
    """單層檢查：每個出現的鍵都必須是已知鍵、型別與列舉正確。合併後才驗會讓高層的合法值蓋掉低層的壞值，所以逐層再驗一次。"""
    errs: list[str] = []
    ref = dict(_leaves(defaults()))
    for k, v in _leaves(content):
        if k in ("_doc", "schema_version") or _is_models(k):
            continue
        if k not in ref:
            errs.append(f"未知政策鍵 {k}")
        elif type(v) is not type(ref[k]):
            errs.append(f"{k} 型別應為 {type(ref[k]).__name__}，收到 {type(v).__name__}")
        elif k == "council.fallback.custom_backends" and any(x not in CUSTOM_BACKENDS for x in v):
            errs.append(f"{k} 只能列 {CUSTOM_BACKENDS}，收到 {v!r}")
        elif k in ENUMS and v not in ENUMS[k]:
            errs.append(f"{k} 只能是 {ENUMS[k]}，收到 {v!r}")
        elif isinstance(v, int) and not isinstance(v, bool) and v < 0:
            errs.append(f"{k} 不可為負數")
    co = content.get("council")
    if co is not None and not isinstance(co, dict):
        errs.append("council 必須是物件")
    elif isinstance(co, dict) and "models" in co:  # models 子樹：把這層疊在預設上單獨驗，避免高層合法值蓋掉低層壞值
        cm = co["models"]
        if not isinstance(cm, dict):
            errs.append("council.models 必須是物件")
        else:
            try:
                validate_models(_merge(copy.deepcopy(defaults()["council"]["models"]), copy.deepcopy(cm)))
            except (PolicyError, AttributeError, TypeError) as e:
                errs.append(f"council.models 無效：{e}")
    return errs


CLI_PROVIDERS = tuple(p for p in PROVIDERS if p not in WEB_PROVIDERS)


def _parse_set(items) -> dict:
    out: dict = {}
    for it in items or []:
        if "=" not in it:
            raise PolicyError(f"--set 要 key=JSON，收到 {it!r}")
        k, v = it.split("=", 1)
        try:
            val = json.loads(v)
        except ValueError:
            val = v
        _set(out, k.strip(), val)
    return out


def layers(cwd: str | Path | None = None, sets=None) -> list[tuple[str, str, dict]]:
    """[(層名, 來源描述, 內容)]，由低到高。"""
    ls = [("defaults", str(DEFAULTS_PATH), defaults()),
          ("global", str(global_path()), _read_layer(global_path()))]
    if cwd is not None:
        pp = project_path(cwd)
        ls.append(("project", str(pp), _read_layer(pp)))
    env = os.environ.get("SLE_POLICY_SET", "").strip()
    run: dict = {}
    if env:
        try:
            run = json.loads(env)
        except ValueError as e:
            raise PolicyError(f"SLE_POLICY_SET 不是 JSON：{e}")
        if not isinstance(run, dict):
            raise PolicyError("SLE_POLICY_SET 頂層必須是 JSON 物件")
    run = _merge(run, _parse_set(sets))
    if run:
        run = migrate_data(run, None)  # run 層也要過 schema_version 檢查（99 之類直接拒）；補上戳記後再當一般層合併
        run.pop("schema_version", None)
    ls.append(("run", "--set／SLE_POLICY_SET", run))
    return ls


def resolve(cwd=None, sets=None, run_id: str | None = None, *, active=False) -> dict:
    """回 {policy, provenance, sha, locked}。無效政策丟 PolicyError（不降級成預設）。"""
    if run_id:
        if cwd is None:
            raise PolicyError("--run-id 需要 --cwd")
        lp = lock_path(cwd, run_id)
        if not lp.is_file():
            raise PolicyError(f"找不到鎖 {lp}；先 `lock`")
        return read_lock(lp)
    eff: dict = {}
    prov: dict[str, str] = {}
    snap = layers(cwd, sets)  # 只讀一次：合併、逐層驗證、sources 都用同一份快照，不會被中途改檔拆成不同版本
    for name, src, content in snap:
        for k, _ in _walk(content):
            if k != "_doc" and k != "schema_version":
                prov[k] = name
        _merge(eff, content)
    gdeny = [k for k, v in (snap[1][2].get("consent") or {}).items() if v == "deny"]  # 全域層的拒絕不能被專案層（隨 repo 帶來）改成同意；要改只能改全域或本次 --set
    run_c = snap[-1][2].get("consent") or {}
    for k in gdeny:
        if isinstance(eff.get("consent"), dict) and k not in run_c:
            eff["consent"][k] = "deny"
    for name, src, content in snap:
        if name != "defaults" and content:
            bad = validate_layer(content)
            if bad:
                raise PolicyError(f"{name} 層（{src}）無效：" + "；".join(bad))
    if active:
        # 驗過各層再收緊實際許可。未明設清單沿用原值，明設 [] 即撤回所有登記。
        for name, _, layer in snap[1:-1]:
            for key, value in _walk(layer):
                if key == "council.fallback.custom_backends":
                    value = [x for x in _get(eff, key) if x in value]
                elif not ((key.startswith("consent.") and value != "allow")
                          or (key.startswith("council.seats.") and key.endswith(".enabled") and value is False)
                          or (key.startswith("council.seats.") and key.endswith(".required") and value is True)
                          or (key == "council.conversation.continue_within_change" and value is False)
                          or (key.startswith("council.dispatch.") and (
                              value == "off" or value == "fallback" and _get(eff, key) != "off"
                              or value == "split" and _get(eff, key) == "merged"))):
                    continue
                if _get(eff, key) != value:
                    _set(eff, key, value)
                    prov[key] = name
    # 舊設定只啟用或指定 GPT 必到時，沿用原派發形態；不鬆綁明訂的待命或停用。
    council = eff["council"]
    for stage in STAGES:
        key = f"council.dispatch.chatgpt.{stage}"
        if prov.get(key) != "defaults" or not council["seats"]["chatgpt"]["enabled"]:
            continue
        if (council["seats"]["chatgpt"]["required"] or not council["seats"]["gemini_web"]["enabled"]
                or council["dispatch"]["gemini_web"][stage] == "off"):
            _set(eff, key, "merged" if stage in ("plan", "ship") else "split")
            prov[key] = "chatgpt-only-or-required"
    errs = validate(eff)
    if errs:
        raise PolicyError("政策無效：" + "；".join(errs))
    sha = hashlib.sha256(json.dumps(eff, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {"policy": eff, "provenance": prov, "sha": sha, "locked": False,
            "sources": {n: s for n, s, c in snap if c}}


def models(cwd=None, run_id: str | None = None) -> dict:
    """council_arms 載入用：生效的 council.models（預設＋全域＋專案＋SLE_POLICY_SET）；帶 run_id 就讀該輪鎖定值。"""
    return resolve(cwd, run_id=run_id)["policy"]["council"]["models"]


def _fill_missing(dst: dict, src: dict) -> None:
    for k, v in src.items():
        if k == "_doc":
            continue
        if k not in dst:
            dst[k] = copy.deepcopy(v)
        elif isinstance(v, dict) and isinstance(dst[k], dict) and not _is_models(k):
            _fill_missing(dst[k], v)


def _task_digest(record: dict) -> str:
    """保留原政策 SHA，另將任務、起點及本輪政策綁在同一鎖內。"""
    fields = [record[k] for k in ("task_id", "started_at", "run_id", "locked_at", "sha", "host")]
    if "natural_review" in record:
        fields.append(record["natural_review"])
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()


def _verify_task(record: dict, path: Path) -> None:
    try:
        task = record["task_id"]
        _validate_run_id(task)
        first = datetime.fromisoformat(record["started_at"])
        current = datetime.fromisoformat(record["locked_at"])
        if (not first.tzinfo or not current.tzinfo or first > current
                or record.get("task_digest") != _task_digest(record)):
            raise ValueError("起點或識別不符")
        if task == record["run_id"]:
            if first != current:
                raise ValueError("首次起點不符")
        else:
            original = read_lock(path.with_name(task + ".json"), _first=True)
            if (original.get("task_id") != task or original.get("started_at") != record["started_at"]
                    or original.get("natural_review") != record.get("natural_review")
                    or original["sha"] != record["sha"]):
                raise ValueError("與原任務或治理模式不符")
    except (ValueError, TypeError, KeyError) as exc:
        raise PolicyError(f"鎖檔 {path} 任務識別無效：{exc}") from exc


def read_lock(lp: Path, *, _first=False) -> dict:
    """讀鎖檔並驗 sha 與結構；任何不符都拒絕（不降級讀未鎖定政策）。"""
    try:
        d = json.loads(lp.read_text(encoding="utf-8"))
        pol = d["policy"]
        if not isinstance(pol, dict):
            raise TypeError("policy 不是物件")
        want = hashlib.sha256(json.dumps(pol, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise PolicyError(f"鎖檔損壞 {lp}：{e!r}")
    if d.get("run_id") != lp.stem or not isinstance(d.get("sources"), dict) or not isinstance(d.get("provenance"), dict):
        raise PolicyError(f"鎖檔 {lp} 的 run_id／sources／provenance 與檔案不符或缺漏：拒絕採用")
    if want == d.get("sha") and ("governance" in pol or "task_digest" in d):
        if _first and d.get("task_id") != lp.stem:
            raise PolicyError(f"鎖檔 {lp} 並非首次任務鎖")
        _verify_task(d, lp)
    original_policy = pol
    if want == d.get("sha"):
        # 回傳的 sha 對應鎖檔原文（遷移前），用來證明鎖沒被改；生效政策是原文丟掉已移除舊鍵後的結果
        pol = d["policy"] = migrate_data(pol, lp)  # 舊版鎖仍可 --reuse
        _fill_missing(pol, defaults())  # 之後版本新增的鍵（任何深度）：舊鎖沒有就補預設，已有的值一律不動；鎖雜湊仍以原文為準
    if want != d.get("sha") or validate(pol):
        raise PolicyError(f"鎖檔 {lp} 的內容與記載的 sha 不符或不再有效：拒絕採用（不降級讀未鎖定政策）")
    if _first:
        d["policy"] = original_policy  # 續輪只複製已驗過的原文，不能把補上的預設值寫進舊雜湊。
    d["locked"] = True
    return d


def lock_path(cwd, run_id: str) -> Path:
    _validate_run_id(run_id)
    return project_root(cwd) / ".rsx" / "run" / "policy" / f"{run_id}.json"


def _guard_plugin_root(cwd) -> None:
    root = project_root(cwd)
    here = Path(cwd).resolve()  # 也直接檢查傳入的 cwd：project_root 可能往上爬到無關祖先（例如家目錄的 .rsx），那時只看 root 會漏
    if root == HERE.parent or HERE.parent in root.parents or here == HERE.parent or HERE.parent in here.parents or (root / "scripts" / "sle_policy.py").is_file():
        raise PolicyError(f"--cwd 指到 plugin 本體 {root}：政策檔與鎖不可寫進 source repo（指向目標專案目錄，見 AGENTS.md）")


def lock(cwd, run_id: str, sets=None, reuse: bool = False, *, task_id: str | None = None, host=None) -> dict:
    _guard_plugin_root(cwd)
    lp = lock_path(cwd, run_id)
    if lp.exists():
        if reuse:  # 同一輪暫時性故障重試：沿用原鎖（內容不變，仍驗 sha 與結構）
            previous = read_lock(lp)
            if (task_id and task_id != previous.get("task_id", run_id)) or (host and host != previous.get("host")):
                raise PolicyError("不能改綁既有任務")
            return previous
        raise PolicyError(f"{lp} 已存在：同一輪的鎖不可覆寫（重試同一輪加 --reuse，下一輪用新的 run-id）")
    r = resolve(cwd, sets)
    task_id = task_id or run_id
    root = project_root(cwd)
    first = read_lock(lock_path(cwd, task_id), _first=True) if task_id != run_id else None
    mode = r["policy"]["governance"]["mode"]
    if first:
        if not first.get("task_digest"):
            raise PolicyError("舊版鎖請按原識別續用，不自動移轉")
        locked_mode = first["policy"]["governance"]["mode"]
        if mode != locked_mode and r["provenance"].get("governance.mode") == "run":
            raise PolicyError("同一任務不可改變治理模式")
        if any(_get(first["policy"], key) != value for key, value in _walk(_parse_set(sets or []))):
            raise PolicyError("續輪不得覆寫原任務政策；外送仍取現行授權交集")
        # 續輪的模型、席數、預算及許可上限均沿用首次鎖，現行政策只在行動時收緊。
        r, mode = dict(first), locked_mode
    if mode == "trust" and any((root / ".rsx/run" / ident / "ledger.jsonl").exists() for ident in {task_id, run_id}):
        raise PolicyError("已有機械帳本，拒絕改綁 Trust")
    now = datetime.now(timezone.utc).isoformat()
    r.update(run_id=run_id, locked_at=now, task_id=task_id, started_at=first["started_at"] if first else now,
             host=host or (first and first["host"]))
    if not first and mode == "trust":
        r["natural_review"] = True  # 只標明新任務的回覆契約，舊鎖與續輪均不改約。
    r["task_digest"] = _task_digest(r)
    lp.parent.mkdir(parents=True, exist_ok=True)
    tmp = lp.with_name(f".{lp.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        os.link(tmp, lp)  # 原子且「不覆寫」：兩個同時 lock 同一 run-id，只有一個成功，另一個得到 FileExistsError
    except FileExistsError:
        raise PolicyError(f"{lp} 已存在：同一輪的鎖不可覆寫（重試同一輪加 --reuse，下一輪用新的 run-id）")
    finally:
        tmp.unlink(missing_ok=True)
    return read_lock(lp) if first else r


HOST_SELF_ARM = {"claude": "claude", "codex": "codex", "gemini": "gemini", "agy": "gemini"}  # 不自審：主駕駛同源的 CLI 臂不派


def norm_command(c: str) -> str:
    return (c or "").replace("-", "_")


HARD_PAUSE_STATUSES = ("pause", "blocked", "orphan_reap_failed")


def _not_older(ts, since) -> bool:
    """Is a log row's `ts` at or after `since`? A missing or unparseable time counts as "yes" (conservative)."""
    try:
        t, lo = datetime.fromisoformat(str(ts)), datetime.fromisoformat(str(since))
    except ValueError:
        return True
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)) >= (lo if lo.tzinfo else lo.replace(tzinfo=timezone.utc))


def active_hard_pauses(rows: list, run_id: str, commands=None, *, split: bool = False,
                       unbound_since: str | None = None) -> dict[str, str]:
    """One owner log's still-active hard brakes for one run, per command (component): the SINGLE rule.

    Used by policy resolution (`_run_resource_events`), `direct_seat._hard_pause` and batch closure.
    - A row bound to `run_id` is that run's brake; only a later status=ok of the SAME run in the SAME log clears it.
    - A row bound to no run (the dispatch forgot --policy-run-id) counts only when `unbound_since` (the run's start
      time) is given and the row is not older than it; any later ok row of that command in the same log, from any
      run, clears it (the arm demonstrably recovered). A stale brake from before the run can never block it.
      `unbound_since=None` is the legacy reading (unbound rows ignored): the only caller that omits it is the
      non-research path, whose behaviour must stay what it was before research runs existed.
    - Rows of other runs never count as brakes of this run, and only their `ok` can clear an UNBOUND brake.
    split=True treats "a+b" as two components; commands=None keeps all."""
    bound: dict[str, str] = {}
    unbound: dict[str, str] = {}
    for row in rows:
        row_run, status = row.get("policy_run_id"), row.get("status")
        names = ({norm_command(part.strip()) for part in str(row.get("command") or "").split("+") if part.strip()}
                 if split else {row.get("command")}) or {"unknown"}
        for name in names:
            if commands is not None and name not in commands:
                continue
            if status == "ok":
                unbound.pop(name, None)
                if run_id and row_run == run_id:
                    bound.pop(name, None)
            elif status in HARD_PAUSE_STATUSES:
                if run_id and row_run == run_id:
                    bound[name] = status
                elif not row_run and unbound_since is not None and _not_older(row.get("ts"), unbound_since):
                    unbound[name] = status
    return {**unbound, **bound}


def _web_dispatch_failures(cwd, run_id: str | None, commands=None, seat="chatgpt", *, stage=None) -> dict:
    """同 run、同階段命令的網頁席最新結清結果是 UNAVAILABLE（橋接 ready 仍可能登入或額度失敗）才算渠道不可用；
    之後同命令成功就清除。呼叫端放棄、補證用完（INCOMPLETE）、INVALID 與硬煞車都不算；log 讀不到時
    _run_resource_events 已另記硬煞車。
    shortcut: ENV_ERROR／RESULT_LOST 目前只出現在命令輸出、不寫成 log 列，偵測不到；要涵蓋得由 adapter 寫事件列。"""
    if not cwd or not run_id:
        return {}
    try:
        parts = (Path(project_root(cwd)) / ".rsx" / "run" / "council" / f"log.{seat}.jsonl").read_text(encoding="utf-8").split("\n")
    except OSError:
        return {}
    rows = []
    for i, part in enumerate(parts):
        if part.strip():
            try:
                rows.append(json.loads(part))
            except ValueError:
                if i != len(parts) - 1:  # 只容忍還沒寫完的最後一行，與 _run_resource_events 同規則
                    return {}
    from web_seat_core import WEB_UNAVAILABLE_BEFORE_SEND, original_web_stage
    latest = {}
    for r in rows:
        # Only explicit adapter evidence of channel failure can turn not_sent into fallback.
        if isinstance(r, dict) and r.get("policy_run_id") == run_id and r.get("outcome") \
                and (not stage or not r.get("stage") or r["stage"] == stage) \
                and (r.get("status") != "not_sent" or r.get("reason") in WEB_UNAVAILABLE_BEFORE_SEND.get(seat, ())) \
                and r.get("status") != "cross_review_failed" and r.get("phase") != "cross_review" \
                and (commands is None or r.get("command") in commands):
            if stage and not r.get("stage") and r.get("dispatch_id") and r.get("arm") == seat:
                if original_web_stage(Path(project_root(cwd)), r) not in (None, stage):
                    continue
            latest[r.get("command")] = r
    failed = [r for r in latest.values() if r.get("outcome") == "UNAVAILABLE"]
    return {seat: {k: failed[-1].get(k) for k in ("outcome", "reason", "ts", "command", "dispatch_id")}} if failed else {}


def _run_resource_events(cwd, run_id: str | None, stage: str, *, unbound_since: str | None = None) -> tuple[dict, list[str]]:
    """Resource events of one run. Without `unbound_since` (every non-research caller) unbound rows never count, exactly
    as before the research lifecycle; research dispatch and closure pass the run start and get the stricter reading."""
    if not cwd or not run_id:
        return {}, []
    cwd = project_root(cwd)
    commands = COMMANDS_BY_STAGE[stage]
    recent, hard_pauses = {}, []
    root = Path(cwd) / ".rsx" / "run" / "council"
    for arm in council_shared.CLI_ARMS:
        path = root / f"log.{arm}.jsonl"
        try:
            parts = path.read_text(encoding="utf-8").split("\n")  # 最後一段＝沒有結尾換行的內容（檔尾剛好換行時為空字串）
            rows = []
            for i, part in enumerate(parts):
                if not part.strip():
                    continue
                try:
                    rows.append(json.loads(part))
                except ValueError:
                    # 只容忍「沒有結尾換行、還沒寫完的最後一行」（並行追加）；已換行的壞行與中間壞行＝無法確認有無硬煞車，fail-closed
                    if i != len(parts) - 1:
                        raise
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            hard_pauses.append(f"cli:{arm}:resource_log_unreadable:{type(exc).__name__}")
            continue
        if any(not isinstance(row, dict) for row in rows):
            hard_pauses.append(f"cli:{arm}:resource_log_invalid_row")
            continue
        paused = active_hard_pauses(rows, run_id, commands, unbound_since=unbound_since)  # 解除規則見 active_hard_pauses
        failures: dict = {}  # command -> 該 command 自上次成功以來的失敗列（同 command 後續 status=ok 就清掉）
        for r in rows:
            if r.get("policy_run_id") != run_id or r.get("command") not in commands:
                continue
            status = r.get("status")
            if status == "ok":
                failures.pop(r["command"], None)
            elif status in ("unavailable", "transport_fail", "rate_limit", "silent"):
                failures.setdefault(r["command"], []).append(r)
        for status in paused.values():
            hard_pauses.append(f"cli:{arm}:{status}")
        if failures:
            flat = [r for rs in failures.values() for r in rs]
            last = max(flat, key=lambda r: str(r.get("ts") or ""))  # 時間上最新的一筆（不是最後一個 command 的）
            def _cmd_status(rs):  # 額度牆（rate_limit）只要出現過就算；其餘取最新一筆「真的嘗試過」的失敗，閘門自己的拒絕只在沒有嘗試紀錄時才參考
                real = [r for r in rs if r.get("phase") != "policy_gate"]
                if any(r.get("status") == "rate_limit" for r in real):
                    return "rate_limit"
                return max(real or rs, key=lambda r: str(r.get("ts") or "")).get("status")

            by_command = {c: {"count": sum(1 for r in rs if r.get("phase") != "policy_gate"),  # 政策閘門自己的拒絕不算「嘗試過」
                              "status": _cmd_status(rs)} for c, rs in failures.items()
                          if any(r.get("phase") != "policy_gate" for r in rs)}  # 只有閘門拒絕、沒真的嘗試過的 command 不列入
            if by_command:  # 只有政策閘門自己的拒絕＝沒有真的失敗，不建立 recent（否則 fallback 會被誤觸發，R14-B05）
                recent[arm] = {"status": last.get("status"), "command": last.get("command"), "ts": last.get("ts"),
                               "reason": last.get("turn_failed_reason") or last.get("blocked_reason"),
                               "count": sum(v["count"] for v in by_command.values()), "by_command": by_command}
    # Web 席位各自保存追加式日誌；同一政策 run 的 Web 硬煞車必須先於恢復與派發判定。
    for provider in WEB_PROVIDERS:
        path = root / f"log.{provider}.jsonl"
        try:
            parts = path.read_text(encoding="utf-8").split("\n")
            rows = []
            for i, part in enumerate(parts):
                if not part.strip():
                    continue
                try:
                    rows.append(json.loads(part))
                except ValueError:
                    if i != len(parts) - 1:
                        raise
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            hard_pauses.append(f"web:{provider}:resource_log_unreadable:{type(exc).__name__}")
            continue
        if any(not isinstance(row, dict) for row in rows):
            hard_pauses.append(f"web:{provider}:resource_log_invalid_row")
            continue
        paused = active_hard_pauses(rows, run_id, commands, split=True, unbound_since=unbound_since)
        hard_pauses.extend(f"web:{provider}:{status}" for status in paused.values())
    return recent, hard_pauses


def probe_scope(pol: dict, stage: str) -> tuple[list, list]:
    """只探測政策真的會用到的席位：關閉或該階段 off 的不啟動外部程式；網頁席還要首次設定已確認（未同意就不碰網頁橋接）。"""
    c = pol["council"]
    cli = [p for p in ("codex", "gemini") if c["seats"][p]["enabled"] and c["dispatch"][p][stage] != "off"]
    web = [p for p in WEB_PROVIDERS if pol["consent"]["web_transfer"] == "allow" and c["seats"][p]["enabled"] and c["dispatch"][p][stage] != "off"]
    return cli, web


def live_resource_observation(cwd=None, run_id: str | None = None, stage: str = "review", probe_cli=None, probe_web=None,
                              unbound_since: str | None = None) -> dict:
    """Read fresh quota pools and adapter probes; missing/failed observations remain unknown.
    probe_cli：只探測這些 CLI 臂（codex／gemini；None＝全部）。沒探測的臂標 unknown/not_probed，不當可用也不當耗盡；
    probe_web 同理（None＝全部，與 CLI 探測並行；Gemini Web 暖機約 0.4 s、冷啟動分頁約 3.5 s）。
    agy /quota 要啟動外部程式約 3 s，派 Codex 時不需要等它（2026-12-01 實測）。"""
    from concurrent.futures import ThreadPoolExecutor
    import council_arms
    import web_seat
    from datetime import datetime, timezone

    recent_failures, hard_pauses = _run_resource_events(cwd, run_id, stage, unbound_since=unbound_since)
    with ThreadPoolExecutor(max_workers=4) as pool:
        want = {"codex", "gemini"} if probe_cli is None else set(probe_cli)
        codex_future = pool.submit(council_arms._quota_codex) if "codex" in want else None
        agy_future = pool.submit(council_arms._quota_agy) if "gemini" in want else None
        web_want = WEB_PROVIDERS if probe_web is None else tuple(probe_web)
        web_futures = {seat: pool.submit(web_seat._probe, web_seat._script(seat)) for seat in web_want}
        codex = codex_future.result() if codex_future else {"remaining": None, "reason": "not_probed"}
        agy = agy_future.result() if agy_future else {"groups": [], "reason": "not_probed"}
        web = {seat: future.result() for seat, future in web_futures.items()}

    def quota_state(value):
        return "unknown" if value is None else "exhausted" if value <= 0.01 else "available"

    groups = agy.get("groups", [])
    gemini_pool = next((g.get("remaining") for g in groups if g.get("group") == "Gemini Models"), None)
    alt_pool = next((g.get("remaining") for g in groups if g.get("group") == "Claude and GPT models"), None)
    gemini_status = ("available" if (gemini_pool is not None and gemini_pool > 0.01)
                     or (alt_pool is not None and alt_pool > 0.01)
                     else "exhausted" if gemini_pool is not None and alt_pool is not None else "unknown")
    codex_status = quota_state(codex.get("remaining"))
    observed_at = datetime.now(timezone.utc).isoformat()  # 探測完成後才取：慢探測不會把新鮮度吃掉
    return {
        "schema": "sle-resource-observation/v1", "observed_at": observed_at,
        "policy_run_id": run_id, "recent_cli_failures": recent_failures, "hard_pauses": hard_pauses,
        "recent_web_failures": {k: v for seat in WEB_PROVIDERS
                                for k, v in _web_dispatch_failures(cwd, run_id, COMMANDS_BY_STAGE[stage], seat, stage=stage).items()},
        "cli": {
            "codex": {**codex, "status": codex_status},
            "gemini": {"status": gemini_status, "pool": "Gemini Models", "remaining": gemini_pool,
                       "source": "agy /quota", "other_pool": "Claude and GPT models", "other_pool_remaining": alt_pool},
            "claude": {"status": "unknown", "source": "manual get_usage", "reason": "no non-inference probe"},
        },
        "web": {**{seat: {"bridge_status": "unknown", "reason": "not_probed", "elapsed_ms": 0,
                          "authenticated_dispatch": "unknown"} for seat in WEB_PROVIDERS if seat not in web},
                **{seat: {"bridge_status": result["status"], "reason": result["reason"],
                          "elapsed_ms": result["elapsed_ms"], "authenticated_dispatch": "unknown"}
                   for seat, result in web.items()}},
    }


def _fallback_trigger(observation: dict | None, council: dict, stage: str) -> list[str]:
    """依階段找主席，舊政策鎖仍可由 ChatGPT 優先。"""
    if not isinstance(observation, dict) or stage not in STAGES:
        return []
    for seat in WEB_PROVIDERS:
        if not council["seats"][seat]["enabled"] or council["dispatch"][seat][stage] not in ("split", "merged"):
            continue
        bridge = observation.get("web", {}).get(seat)
        if isinstance(bridge, dict) and bridge.get("bridge_status") == "unavailable":
            return [f"web:{seat}:unavailable"]
        failed = observation.get("recent_web_failures", {}).get(seat)
        if isinstance(failed, dict) and failed.get("outcome") == "UNAVAILABLE":
            return [f"web:{seat}:dispatch_UNAVAILABLE"]
    return []


def _cli_degraded(observation: dict | None, host: str) -> list[str]:
    """非自審 CLI 臂的明確失效（耗盡／本輪失敗），只供報告與補位，不影響 Web 派席。"""
    if not isinstance(observation, dict):
        return []
    reasons = []
    for arm, failure in observation.get("recent_cli_failures", {}).items():
        if arm != HOST_SELF_ARM[host]:
            reasons.append(f"cli:{arm}:{failure.get('status', 'unavailable')}")
    for arm, state in observation.get("cli", {}).items():
        if arm != HOST_SELF_ARM[host] and isinstance(state, dict) and state.get("status") in ("exhausted", "unavailable"):
            reason = f"cli:{arm}:{state['status']}"
            if reason not in reasons:
                reasons.append(reason)
    return reasons


def dispatch_plan(pol: dict, stage: str, host: str, resource_observation: dict | None = None,
                  *, subagent_available: bool | None = None, capability_receipt: dict | None = None,
                  probe_attempt: int | None = 1, live_policy: dict | None = None) -> dict:
    """依政策選席與排程。host 排除同源臂，當前宿主回報子代理工具能力。"""
    if stage not in STAGES:
        raise PolicyError(f"stage 只能是 {STAGES}")
    if host not in HOST_SELF_ARM:
        raise PolicyError(f"host 必填且只能是 {tuple(HOST_SELF_ARM)}")
    capability = capability_receipt or {"status": "unknown", "host": host, "capability": "subagent",
                                         "registry_version": 1,
                                         "tool": RUNTIME_CAPABILITIES["subagent"][host]["tool"],
                                         "source": "legacy-explicit-flag" if subagent_available is not None else None,
                                         "declared_available": subagent_available}
    if capability.get("host") != host or capability.get("capability") != "subagent":
        capability = {"status": "unknown", "host": host, "capability": "subagent", "registry_version": 1,
                      "tool": RUNTIME_CAPABILITIES["subagent"][host]["tool"], "source": None}
    if subagent_available is False:
        capability = {**capability, "declared_available": False}
    subagent_status = capability.get("status")
    subagent_available = subagent_status == "available"
    # Decide conditional Web availability before intersecting the two plans. Disabling
    # a failed primary must not erase the original reason to activate its backup.
    current = None
    if live_policy is not None and live_policy != pol:
        current = dispatch_plan(live_policy, stage, host, resource_observation,
                                capability_receipt=capability, subagent_available=capability.get("declared_available"))
        pol = _planning_policy(pol, live_policy, stage)
    c = pol["council"]
    fallback_reasons = _fallback_trigger(resource_observation, c, stage)
    cli_degraded = _cli_degraded(resource_observation, host)
    fallback_skip_reasons = []
    if resource_observation and resource_observation.get("hard_pauses"):
        return {"stage": stage, "host": host, "web": {}, "cli": {}, "off": list(PROVIDERS),
                "resource_observation": resource_observation, "fallback_reasons": [],
                "fallback_skip_reasons": [], "resource_excluded": {},
                "resource_unknown": [], "dispatch_status": "PAUSE",
                "pause_reasons": resource_observation["hard_pauses"],
                "excluded_self": HOST_SELF_ARM[host], "order": [],
                "max_rounds": _eff_rounds(c, stage)}
    web, cli, off = {}, {}, []
    resource_excluded = {}
    resource_unknown = []
    partial_failed: dict = {}  # 臂 -> 這個階段已失敗過的 command（只扣掉它們，不整臂排除）
    for p in PROVIDERS:
        mode = c["dispatch"][p][stage]
        if resource_observation is not None and p in CLI_PROVIDERS and p != HOST_SELF_ARM[host]:
            prior_failure = resource_observation.get("recent_cli_failures", {}).get(p)
            if prior_failure and isinstance(prior_failure.get("by_command"), dict):
                # 失敗按 command 隔離（與 check_cli_dispatch 同一規則）：這個階段的每個 command 都失敗過才整臂排除；只失敗一部分就保留該臂、只扣掉失敗的 command
                stage_failed = [cm for cm in COMMANDS_BY_STAGE[stage] if cm in prior_failure["by_command"]]
                if len(stage_failed) < len(COMMANDS_BY_STAGE[stage]):
                    partial_failed[p] = stage_failed
                    prior_failure = None
            status = "unavailable" if prior_failure else resource_observation.get("cli", {}).get(p, {}).get("status", "unknown")
            if status in ("exhausted", "unavailable"):
                off.append(p)
                resource_excluded[p] = prior_failure or status
                continue
            if status != "available":
                resource_unknown.append(f"cli:{p}")
                if p != "claude":
                    off.append(p)
                    continue
                # Claude 臂天生沒有非推論額度探測，unknown ≠ 耗盡：列入計畫、派發即探測（與 check_cli_dispatch 同規則），Codex／AGY 主代理才派得到它
        if resource_observation is not None and p in WEB_PROVIDERS:
            bridge = resource_observation.get("web", {}).get(p, {}).get("bridge_status", "unknown")
            if isinstance(resource_observation.get("recent_web_failures", {}).get(p), dict):
                off.append(p)  # 本輪實際派發已回渠道不可用：不再列為可派（required 時由下方照常 PAUSE）
                resource_excluded[p] = "dispatch_unavailable"
                continue
            if bridge != "ready" and mode != "fallback":
                off.append(p)
                if bridge == "unavailable":
                    resource_excluded[p] = f"bridge_{bridge}"
                else:
                    resource_unknown.append(f"web:{p}")
                continue
        if mode == "fallback":
            # 舊政策兩席皆待命時，保留 GPT 作為 CLI 備援的既有設定。
            cli_backup = p == "chatgpt" and c["dispatch"]["gemini_web"][stage] == "fallback"
            if not (cli_degraded if cli_backup else fallback_reasons):
                off.append(p)
                continue
            bridge = resource_observation.get("web", {}).get(p, {}).get("bridge_status") if resource_observation is not None else None
            if bridge != "ready":
                off.append(p)
                fallback_skip_reasons.append(f"web:{p}:bridge_{bridge or 'unknown'}")
                continue
            # Only ChatGPT currently implements the merged review+drift protocol; keep other web adapters on the supported single-command path.
            mode = "merged" if p == "chatgpt" and stage in ("plan", "ship") else "split"
        if not c["seats"][p]["enabled"] or mode == "off" or (p in WEB_PROVIDERS and pol["consent"]["web_transfer"] != "allow"):
            off.append(p)  # 網頁席沒有「允許傳送」就不排進計畫：計畫與實際派發閘門同一個條件
            continue
        if p in WEB_PROVIDERS:
            if current is not None:
                if p not in current["web"]:
                    off.append(p)
                    continue
                if mode == "merged" and "review+drift_hunt" not in current["web"][p]["commands"]:
                    mode = "split"
            if stage == "muse":
                cmds = ["muse"]
            elif mode == "merged":
                cmds = ["review+drift_hunt"]
            elif stage in ("plan", "ship"):
                cmds = ["review", "drift_hunt"]  # split 的 plan／ship＝各自獨立派發兩次
            else:
                cmds = [stage]
            web[p] = {"commands": cmds, "required": c["seats"][p]["required"],
                      "continue_within_change": c["conversation"]["continue_within_change"] and stage != "muse",
                      "invalid_redispatch": c["retry"]["invalid_redispatch"],
                      "fresh_conversation": stage == "muse" or not c["conversation"]["continue_within_change"],
                      "fallback": ("absent" if c["seats"][p]["fallback"] == "absent" or c["seats"][p]["required"] or pol["consent"]["cli_fallback"] != "allow" or subagent_status == "unavailable" or capability.get("declared_available") is False else
                                   c["seats"][p]["fallback"] if subagent_status == "available" else "unknown"),
                      "fallback_note": ("資源不足，依即時觀測啟用" if c["dispatch"][p][stage] == "fallback" else
                                        "caller declared host tool unavailable; this fallback is suppressed" if capability.get("declared_available") is False else
                                        "host tool capability is unknown; run the listed HOST_TOOL_PROBE before fallback" if subagent_status == "unknown" and not c["seats"][p]["required"] else
                                        None if subagent_status == "available" else "host tool unavailable or named seat required")}
        elif p == HOST_SELF_ARM[host]:
            off.append(p)  # 不自審
        else:
            cli[p] = {"commands": [cm for cm in COMMANDS_BY_STAGE[stage] if cm not in partial_failed.get(p, [])]}
    required_missing = ([p for p in WEB_PROVIDERS if c["seats"][p]["required"] and p not in web]
                        if stage in ("plan", "ship", "review", "drift_hunt") else [])
    if required_missing:
        return {"stage": stage, "host": host, "web": {}, "cli": {}, "off": list(PROVIDERS),
                "resource_observation": resource_observation, "fallback_reasons": fallback_reasons,
                "fallback_skip_reasons": fallback_skip_reasons, "resource_excluded": resource_excluded,
                "resource_unknown": resource_unknown, "dispatch_status": "PAUSE",
                "pause_reasons": [f"required-seat-unavailable:{p}" for p in required_missing], "fallback_ladder": [],
                "excluded_self": HOST_SELF_ARM[host], "order": [],
                "max_rounds": _eff_rounds(c, stage)}
    has = lambda cmd: [f"web:{p}:{cmd}" for p, v in web.items() if cmd in v["commands"]]
    merged = [f"web:{p}:review+drift_hunt" for p, v in web.items() if "review+drift_hunt" in v["commands"]]
    cl = lambda cmd: [f"cli:{p}:{cmd}" for p in cli if cmd in cli[p]["commands"]]
    if stage == "plan":  # 先掃漂移（網頁合併派發與 CLI drift 並行），再 CLI review；review 讀本輪 CLI drift 報告
        order = [{"parallel": merged + has("drift_hunt") + cl("drift_hunt")}, {"then_parallel": has("review") + cl("review")}]
    elif stage == "ship":  # 實作完成後：審查（網頁合併派發與 CLI review 並行），再 drift
        order = [{"after": "implement"}, {"parallel": merged + has("review") + cl("review")}, {"then_parallel": has("drift_hunt") + cl("drift_hunt")}]
    else:
        order = [{"parallel": [f"cli:{p}:{stage}" for p in cli if stage in cli[p]["commands"]] + [f"web:{p}:{cm}" for p, v in web.items() for cm in v["commands"]]}]
    dispatch_status = "degraded" if fallback_reasons or cli_degraded else "normal"
    if not web and not cli:
        # 直派席位全空：CLI 有明確失效證據就交給降級階梯（fallback_ladder：宿主子代理＋使用者自備的後端），不是硬停；
        # 連失效證據都沒有（全 unknown）才暫停。真正硬煞車與 required 席位在上面已先回 PAUSE。
        peers = [p for p in CLI_PROVIDERS if p != HOST_SELF_ARM[host] and c["seats"][p]["enabled"]
                 and c["dispatch"][p][stage] != "off"]
        spent = lambda v: not isinstance(v, dict) or v.get("status") == "rate_limit" or v.get("count", 0) >= CLI_RETRY_LIMIT
        # 只有每個非自審臂都明確失效、且沒有可重試次數時才算雙臂失效；還能重試或待探測的照舊暫停並由 council.py 顯式派
        dispatch_status = ("fallback-only" if peers and all(p in resource_excluded and spent(resource_excluded[p]) for p in peers)
                           else "pause-no-eligible-resource")
        # 沒有對等 CLI 時沿用宿主保底。選配 Web 探測未知仍如實列出，不阻擋獨立席。
        # 具名必要席和硬停已在上方處理，CLI 仍待探測時 peers 非空。
        if not peers and subagent_status != "unavailable" and capability.get("declared_available") is not False:
            dispatch_status = "subagent-only"
        elif not peers and pol["consent"]["cli_fallback"] == "allow" and pol["council"]["fallback"]["custom_backends"]:
            dispatch_status = "fallback-only"  # 宿主子代理不可用，但使用者登記了自備後端：照階梯補，不是無席可派
        if dispatch_status == "fallback-only" and pol["consent"]["cli_fallback"] == "allow" and not fallback_ladder(pol, subagent_status, capability):
            return {"stage": stage, "host": host, "web": {}, "cli": {}, "off": list(PROVIDERS), "resource_observation": resource_observation,
                    "fallback_reasons": fallback_reasons, "fallback_skip_reasons": fallback_skip_reasons, "resource_excluded": resource_excluded,
                    "resource_unknown": resource_unknown, "dispatch_status": "PAUSE", "pause_reasons": ["no-fallback-source"],
                    "excluded_self": HOST_SELF_ARM[host], "order": [], "max_rounds": _eff_rounds(c, stage), "fallback_ladder": []}
        if dispatch_status == "fallback-only" and pol["consent"]["cli_fallback"] != "allow":
            # 異質臂都耗盡時改派降級來源要使用者事先同意；沒同意就暫停等人決定，不自行降級
            return {"stage": stage, "host": host, "web": {}, "cli": {}, "off": list(PROVIDERS), "resource_observation": resource_observation,
                    "fallback_reasons": fallback_reasons, "fallback_skip_reasons": fallback_skip_reasons, "resource_excluded": resource_excluded,
                    "resource_unknown": resource_unknown, "dispatch_status": "PAUSE", "pause_reasons": ["cli-fallback-consent-required"], "fallback_ladder": [],
                    "excluded_self": HOST_SELF_ARM[host], "order": [], "max_rounds": _eff_rounds(c, stage)}
    actions = []
    probe_supported = RUNTIME_CAPABILITIES["subagent"][host]["status"] == "supported"
    if subagent_status == "unknown" and capability.get("declared_available") is not False and probe_supported and probe_attempt in {1, 2} and any(c["seats"][p]["enabled"] and not c["seats"][p]["required"]
                                               and c["seats"][p]["fallback"] != "absent" for p in WEB_PROVIDERS):
        probe = {"schema": "sle-recovery-action/v1", "type": "HOST_TOOL_PROBE", "owner": "host-adapter",
                 "host": host, "capability": "subagent", "tool": capability.get("tool"),
                 "stage": stage,
                 "attempt": probe_attempt,
                 "target_ids": [], "argv": [],
                 "preconditions": ["current run policy locked", "host tool inventory available"]}
        probe["action_id"] = hashlib.sha256(json.dumps(probe, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        actions.append(probe)
    return {"stage": stage, "host": host, "web": web, "cli": cli, "off": off,
            "resource_observation": resource_observation,
            "fallback_reasons": fallback_reasons, "cli_degraded": cli_degraded,
            "fallback_skip_reasons": fallback_skip_reasons,
            "resource_excluded": resource_excluded, "resource_unknown": resource_unknown,
            "dispatch_status": dispatch_status,
            "excluded_self": HOST_SELF_ARM[host], "order": [o for o in order if any(o.values()) or "after" in o],
            "max_rounds": _eff_rounds(c, stage),
            "critical_drift_into_review_verdict": True,
            "staleness": "實作或計畫在審查後又改：只重審受影響的席位／component，影響範圍不明就完整重審；head_sha 已變的審查結果不得拿來放行",
            "independence": "web 續審（continue）不是盲審；CLI 席位保持新對話" if any(v["continue_within_change"] for v in web.values()) else "所有席位新對話",
            "baseline_seat": ({"kind": "subagent", "origin": "same-host", "heterogeneous": False} if dispatch_status == "subagent-only" and stage != "muse" else None),
            "fallback_ladder": fallback_ladder(pol, subagent_status, capability),
            "capabilities": {"subagent": capability}, "capability_probe_attempt": probe_attempt,
            "capability_probe_exhausted": subagent_status == "unknown" and probe_supported and probe_attempt is None,
            "capability_probe_state": ("CORRUPT" if probe_attempt == "corrupt" else
                                       "UNRESOLVED_EXTERNAL_EFFECT" if probe_attempt == "unresolved" else
                                       "DECLARED_UNAVAILABLE" if capability.get("declared_available") is False else
                                       "PROBE_REQUIRED" if any(item.get("type") == "HOST_TOOL_PROBE" for item in actions) else
                                       "OBSERVED" if subagent_status != "unknown" else
                                       "UNVERIFIED" if not probe_supported else
                                       "EXHAUSTED" if probe_attempt is None else "READY"),
            "capability_probe_unverified_host": subagent_status == "unknown" and not probe_supported,
            "actions": actions}


def research_continuity_hint(plan: dict) -> str:
    """派席受限時說明研究可做的工作，不授權新操作或改寫派遣狀態。"""
    status = plan["dispatch_status"]
    if (plan.get("resource_observation") or {}).get("hard_pauses"):
        return ""
    if status == "PAUSE":
        reasons = plan.get("pause_reasons") or []
        if not reasons or not all(r in ("no-fallback-source", "cli-fallback-consent-required")
                                  or r.startswith("required-seat-unavailable:") for r in reasons):
            return ""
        action = "保留派遣限制，查明缺席原因。在原授權內排障並驗證，不能替換具名必要席或越權降級。"
    elif status == "pause-no-eligible-resource":
        action = ("先查明未知來源或可重試的操作，核對送達狀態，修復後用原任務重查派席。"
                  "確屬未知的 CLI 不擋全新獨立宿主子代理補缺，研究派席順序要求先派的 CLI 照辦。")
    elif status in ("fallback-only", "subagent-only", "degraded"):
        action = "保留合格回程，依研究派席順序及授權用全新獨立席補缺，不等選配網頁。"
    else:
        return ""
    return ("研究任務遇到派席限制時，" + action + "不能僅憑缺席判定 Goal 受阻。暫緩相依決策，立即續做已授權的獨立工作，"
            "例如核對原件或重現既有計算。記錄恢復條件，條件改變時主動接回，不自審或降低席數。")


def fallback_ladder(pol: dict, subagent_status: str = "available", capability: dict | None = None) -> list[str]:
    """失效席位的補位來源，依序試；空清單＝不得按此階梯降級，不能據此推定 Goal 終態。
    宿主子代理是各宿主的基本能力；自訂後端（學校 LLM 等）只有使用者列進 custom_backends 才會出現。"""
    if pol["consent"]["cli_fallback"] != "allow":
        return []
    host_ok = subagent_status != "unavailable" and (capability or {}).get("declared_available") is not False
    return (["host-subagent"] if host_ok else []) + list(pol["council"]["fallback"]["custom_backends"])


def require_dispatch_host(locked, host):
    # 舊鎖未綁宿主時沿用舊約。交接以接手當輪的鎖為準。
    if locked.get("host") and locked["host"] != host:
        raise PolicyError("派發宿主與任務鎖不符，請核對原主持者")


def dispatch_policies(pol: dict, cwd, run_id: str | None, *, host=None) -> tuple[dict, ...]:
    """同一次判定共用原鎖與一份現行快照。未鎖呼叫沿用實際傳入的政策。"""
    if run_id and cwd and host is not None:
        require_dispatch_host(resolve(cwd, run_id=run_id), host)
    return (pol, resolve(cwd, active=True)["policy"]) if run_id and cwd else (pol,)


def _required_web(policies, stage):
    return [seat for seat in WEB_PROVIDERS if stage in ("plan", "ship", "review", "drift_hunt")
            and any(p["council"]["seats"][seat]["required"] for p in policies)]


def web_dispatch_guards(policies, seat, stage):
    fallback = stage in STAGES and any(p["council"]["dispatch"][seat][stage] == "fallback" for p in policies)
    return fallback, bool(_required_web(policies, stage))


def web_observation(policies, cwd, run_id, stage, *, unbound_since=None):
    """只探測兩端都允許的來源。補位與必要席共用同一份觀測。"""
    scopes = [probe_scope(p, stage) for p in policies]
    return live_resource_observation(cwd, run_id, stage, unbound_since=unbound_since,
                                     probe_cli=[a for a in scopes[0][0] if all(a in cli for cli, _ in scopes)],
                                     probe_web=[w for w in scopes[0][1] if all(w in web for _, web in scopes)])


def _planning_policy(locked, live, stage):
    """Narrow permissions without rewriting Web modes or the lock's resource triggers."""
    effective = copy.deepcopy(locked)
    council = effective["council"]
    for key in ("web_transfer", "cli_fallback"):
        if live["consent"][key] != "allow":
            effective["consent"][key] = live["consent"][key]
    backends = live["council"]["fallback"]["custom_backends"]
    council["fallback"]["custom_backends"] = [x for x in council["fallback"]["custom_backends"] if x in backends]
    if not live["council"]["conversation"]["continue_within_change"]:
        council["conversation"]["continue_within_change"] = False
    for arm in CLI_PROVIDERS:
        if _dispatch_permission((locked, live), arm, stage):
            council["dispatch"][arm][stage] = "off"
    for arm in WEB_PROVIDERS:
        if arm in _required_web((locked, live), stage):
            council["seats"][arm]["required"] = True
        if live["council"]["seats"][arm]["fallback"] == "absent":
            council["seats"][arm]["fallback"] = "absent"
    return effective


def dispatch_permission(pol: dict, seat: str, stage: str, *, cwd=None, run_id: str | None = None) -> str | None:
    """新送件須同時獲得原政策與現行授權。鎖內的模型、預算與既有審查不隨撤權更動。"""
    return _dispatch_permission(dispatch_policies(pol, cwd, run_id), seat, stage)


def _dispatch_permission(policies, seat, stage):
    if seat not in PROVIDERS or stage not in STAGES:
        return f"無法確認派發席位或階段：{seat}／{stage}"
    for policy in policies:
        if seat in WEB_PROVIDERS and policy["consent"]["web_transfer"] != "allow":
            return f"未獲網頁資料傳輸同意（consent.web_transfer={policy['consent']['web_transfer']}）"
        if not policy["council"]["seats"][seat]["enabled"]:
            return f"政策已關閉 {seat}（council.seats.{seat}.enabled=false）"
        if policy["council"]["dispatch"][seat][stage] == "off":
            return f"政策在 {stage} 階段關閉 {seat}（council.dispatch.{seat}.{stage}=off）"
    return None


def check_web_dispatch(pol: dict, seat: str, command: str, continue_from: bool, stage: str | None, host: str = "claude",
                       resource_observation: dict | None = None, run_id: str | None = None,
                       cwd: str | None = None, *, allow_probe: bool = True) -> str | None:
    """web_seat.py 派發前的機械檢查；回 None＝放行，否則回拒絕原因（呼叫端錯，不降級）。
    受政策管制的席位必須帶 stage；--command 只對該階段的允許形態放行（drift-hunt 視同 drift_hunt）。"""
    if seat not in WEB_PROVIDERS:
        return None  # 已在 WEB_SEATS 登記但政策檔還沒有它的項目：不受政策管制（要管制就在 defaults 加 council.seats／dispatch 項）
    if stage not in STAGES:
        return f"{seat} 受政策管制：dispatch 必須帶 --policy-stage {'|'.join(STAGES)}（收到 {stage!r}）"
    policies = dispatch_policies(pol, cwd, run_id, host=host)
    if why := _dispatch_permission(policies, seat, stage):
        return why
    fallback, required = web_dispatch_guards(policies, seat, stage)
    if (fallback or required) and resource_observation is None:
        if not allow_probe or not cwd:
            return "fallback／required Web 席位需要本輪派發時的資源觀測"
        resource_observation = web_observation(policies, cwd, run_id, stage)
    if fallback and resource_observation.get("policy_run_id") != run_id:
        return "fallback resource observation 與 dispatch policy-run-id 不一致"
    if resource_observation and resource_observation.get("hard_pauses"):
        return "Council 同一 policy run 已有 PAUSE／blocked 記錄，不得改走 fallback"
    if block := _required_dispatch_pause(policies, stage, host, resource_observation, run_id):
        return block
    command = norm_command(command)
    for policy in policies:
        ok = list(dispatch_plan(policy, stage, host, resource_observation)["web"].get(seat, {}).get("commands", []))
        if "review+drift_hunt" in ok and stage in ("plan", "ship"):
            ok += ["review", "drift_hunt"]  # 原合併派發缺項可單項補派，缺項事實仍由技能核對。
        if command not in ok:
            return f"政策不允許 {seat} 在 {stage} 階段派 {command or '(空)'}（允許：{ok}；看 council.dispatch.{seat}.{stage}）"
        if continue_from and (stage == "muse" or not policy["council"]["conversation"]["continue_within_change"]):
            return "政策不允許接續對話（muse 恆為新對話；或 council.conversation.continue_within_change=false）"
    return None


class Denial(str):
    """check_cli_dispatch 的拒絕原因；是 str（舊呼叫端照舊），另帶 kind 供 council.py 分流：
    usage＝用法／政策錯誤；unavailable＝該臂此刻不可用（可補位）；pause＝硬煞車／required 席不可用（停研究）。"""
    kind = "usage"

    def __new__(cls, text, kind="usage"):
        obj = super().__new__(cls, text)
        obj.kind = kind
        return obj


ROUND_PHASES = ("plan", "ship")  # 設計審查、成果審查；其餘 stage 依同一工作單位最近的實質階段計
ROUND_LEDGER = Path(".rsx") / "run" / "review_rounds.jsonl"
GRANTS_DIR = Path.home() / ".sle" / "qualification" / "grants"  # 使用者手簽區（hook 擋代理寫檔工具）；格式見 policy.md


def _eff_rounds(c: dict, stage: str):
    """dispatch-plan 輸出的實際上限：政策層只能調低隨版預設，調高要走使用者手簽加輪（round_cap）。"""
    v = c["review"]["max_rounds"].get(stage)
    d = defaults()["council"]["review"]["max_rounds"].get(stage)
    return v if v is None or d is None else min(v, d)


def round_cap(pol: dict, phase: str, change: str, grants_dir: Path | None = None, cwd=None) -> int:
    """實際上限＝各層（預設、全域、專案、單次、本次解析值）裡最小的那個 + 使用者手簽加輪。
    任何一層調低都生效、沒有一層能調高：代理 set 高的值不生效，也蓋不掉使用者在別層調低的值。"""
    vals = [pol["council"]["review"]["max_rounds"][phase]]
    for _n, _src, layer in layers(cwd):
        v = layer
        for k in ("council", "review", "max_rounds", phase):
            v = v.get(k) if isinstance(v, dict) else None
        if type(v) is int:
            vals.append(v)
    base = min(int(v) for v in vals)
    root = str(project_root(cwd)).casefold() if cwd is not None else None
    seen: dict = {}
    for p in sorted((grants_dir or GRANTS_DIR).glob("rounds-*.json")):
        try:
            g = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(g, dict) or type(g.get("extra")) is not int or g["extra"] <= 0:
            continue
        quote = g.get("user_quote")
        if not (isinstance(quote, str) and quote.strip() and isinstance(g.get("change"), str)
                and isinstance(g.get("project"), str)):
            continue
        if _unit_key(g["change"]) != _unit_key(change) or g.get("phase") != phase:
            continue
        if not Path(g["project"]).is_absolute() or (root is not None and str(Path(g["project"]).resolve()).casefold() != root):
            continue
        q = quote.strip()
        seen[q] = max(seen.get(q, 0), g["extra"])  # 同一句授權只算一次；數字不同取大的，不疊加
    return base + sum(seen.values())


def _unit_key(x) -> str:
    """工作單位／席位／命令的比對鍵：NFKC、去掉格式字元（零寬等）、去頭尾空白與斜線、不分大小寫。寫帳與比對共用。"""
    import unicodedata
    t = unicodedata.normalize("NFKC", str(x or ""))
    return "".join(ch for ch in t if unicodedata.category(ch) != "Cf").strip().strip("/\\").strip().casefold()


class _RoundLock:
    """輪數帳的跨程序鎖：作業系統檔案鎖（持有行程死掉就自動釋放，不靠「看過期就刪」）。讀、判、寫都在鎖內。"""
    def __init__(self, path: Path):
        self.path = path.with_suffix(".lock")

    def __enter__(self):
        self.fh = open(self.path, "a+b")
        if os.name == "nt":
            import msvcrt
            deadline = time.time() + 30
            while True:
                try:
                    self.fh.seek(0)
                    msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
                    return self
                except OSError:
                    if time.time() > deadline:
                        self.fh.close()
                        raise PolicyError(f"輪數帳鎖逾時（30s，另一個派發持鎖中）：{self.path}")
                    time.sleep(0.05)
        import fcntl
        fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            self.fh.close()


def _round_rows(path: Path) -> tuple[list, set]:
    """讀輪數帳：回 (登記列, 已作廢的登記 id)。作廢列 {"void": id} 先分離，不進任何計數與型別檢查。"""
    try:
        rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    except FileNotFoundError:
        return [], set()
    voided = {r["void"] for r in rows if isinstance(r, dict) and set(r) == {"void"} and isinstance(r["void"], str)}
    return [r for r in rows if not (isinstance(r, dict) and set(r) == {"void"})], voided


def void_round_admission(cwd, ids) -> bool:
    """登記後確定沒送出：在同一把鎖內追加作廢列（不改寫舊列）。重複作廢無副作用。取鎖失敗回 False 並在 stderr 說明（登記照計）。"""
    ids = [i for i in (ids or []) if isinstance(i, str) and i]
    if not ids:
        return True
    path = project_root(cwd) / ROUND_LEDGER
    try:
        lk = _RoundLock(path).__enter__()
    except PolicyError as exc:
        print(f"[ROUND-VOID] 作廢失敗，這次登記照計：{exc}", file=sys.stderr)
        return False
    try:
        try:
            _, done = _round_rows(path)
        except (OSError, ValueError):
            done = set()
        with path.open("a", encoding="utf-8", newline="\n") as fh:
            for i in ids:
                if i not in done:
                    fh.write(json.dumps({"void": i}) + "\n")
    finally:
        lk.__exit__(None, None, None)
    return True


def check_round_budget(pol: dict, cwd, stage: str | None, change: str | None, round_no: int | None,
                       seat: str, command: str, *, grants_dir: Path | None = None,
                       admitted: list | None = None, resolved: dict | None = None, check_only: bool = False) -> str | None:
    """審查輪數的程式上限（每個入口派發前呼叫；通過就記一筆 admission，id 放進 admitted）。

    登記是送出前的最後一關：登記之後確定沒送出（參數錯、冷卻、預約失敗）的派發，入口必須用
    void_round_admission 作廢這次登記；已送出或狀態不明的照計。
    同一工作單位（--change，大小寫不分）同一實質階段：每席每個 command（合併派發拆開計）每一輪最多
    CLI_RETRY_LIMIT 次，輪號不得超過 round_cap。輪號單向推進：帳上已有該階段紀錄時只能是目前輪
    （最大輪號）或下一輪；未帶輪號就當目前輪（沒紀錄則第 1 輪）。帳上已有 ship 就不能再以 plan 派。
    review／drift_hunt／muse 帶已有紀錄的 change 時：帳上有 ship 就算 ship，否則算 plan。
    沒帶 change 的 review／drift_hunt／muse 不受管（模型遵守範圍，見 policy.md）。
    resolved 不為 None 時，通過後寫入 resolved["round"]＝實際採用的輪號，入口要原樣傳給 adapter／寫進紀錄。"""
    st = norm_command(stage or "")
    if st not in ROUND_PHASES and not change:
        return None
    path = project_root(cwd) / ROUND_LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    key = _unit_key(change)
    seat_k = _unit_key(seat)
    try:
        lk = _RoundLock(path).__enter__()
    except PolicyError as exc:
        return Denial(str(exc), "pause")
    try:
        try:
            rows, voided = _round_rows(path)
        except (OSError, ValueError) as exc:
            return Denial(f"輪數帳無法讀取（{type(exc).__name__}），不派實質審查；修好或移走壞行再派：{path}", "pause")
        if any(not isinstance(r, dict) for r in rows):
            return Denial(f"輪數帳有非物件列，不派實質審查；修好或移走壞行再派：{path}", "pause")
        if any(not isinstance(r.get(f), (str, int, type(None))) for r in rows for f in ("change", "phase", "round", "seat", "command")):
            return Denial(f"輪數帳有型別錯誤的欄位，不派實質審查；修好或移走壞行再派：{path}", "pause")
        if any(not isinstance(r.get("id"), (str, type(None))) for r in rows):
            return Denial(f"輪數帳有型別錯誤的 id，不派實質審查；修好或移走壞行再派：{path}", "pause")
        mine = [r for r in rows if _unit_key(r.get("change")) == key and r.get("id") not in voided]
        phases = {r.get("phase") for r in mine}
        if st in ROUND_PHASES:
            phase = st
            if phase == "plan" and "ship" in phases:
                return Denial(f"[ROUND-CAP] {change} 已進入成果審查，不得再以 plan 階段派發", "exhausted")
        else:
            phase = "ship" if "ship" in phases else ("plan" if "plan" in phases else None)
        if phase is None:
            return None
        if not key:
            return Denial(f"{st} 階段派發必須帶 --change（工作單位），輪數上限才算得出來")
        seen = [r["round"] for r in mine if r.get("phase") == phase and type(r.get("round")) is int]
        top = max(seen) if seen else None
        if round_no is None:
            round_no = top or 1
        if type(round_no) is not int or round_no < 1:
            return Denial(f"{change} 已在 {phase} 審查計輪：派發必須帶 --round N（N≥1）")
        cap = round_cap(pol, phase, change, grants_dir, cwd)
        if round_no > cap:
            return Denial(f"[ROUND-CAP] {change} 的 {phase} 審查上限 {cap} 輪已用完（要求第 {round_no} 輪）："
                          f"只能處置既有 finding、測試、驗證與收尾；加輪只認使用者手簽 {GRANTS_DIR / 'rounds-<名>.json'}",
                          "exhausted")
        if top is not None and round_no not in (top, top + 1):
            return Denial(f"[ROUND-CAP] {change} 的 {phase} 審查目前第 {top} 輪：只能帶 --round {top}（同輪補位、重試）"
                          f"或 {top + 1}（下一輪），不得{'倒退' if round_no < top else '跳號'}到第 {round_no} 輪", "exhausted")
        if top is None and round_no > 1:
            print(f"[ROUND-CAP] 警示：{change} 的 {phase} 帳上沒有紀錄，確認這真的是第 {round_no} 輪"
                  "（之後只能停在這輪或往下一輪）", file=sys.stderr)
        if check_only and resolved is not None:
            resolved["round"] = round_no
        parts = [norm_command(_unit_key(c)) for c in str(command).split("+") if _unit_key(c)] or [""]
        for cmd in parts:
            n = sum(1 for r in mine if r.get("phase") == phase and r.get("round") == round_no
                    and _unit_key(r.get("seat")) == seat_k and r.get("command") == cmd)
            if n >= CLI_RETRY_LIMIT:
                return Denial(f"[ROUND-CAP] {change} {phase} 第 {round_no} 輪 {seat}:{cmd} 已派 {n} 次"
                              f"（上限 {CLI_RETRY_LIMIT}，含重試）；改派其他席或進處置收尾", "exhausted")
        if check_only:
            return None
        if resolved is not None:
            resolved["round"] = round_no
        now = datetime.now(timezone.utc).isoformat()
        with path.open("a", encoding="utf-8", newline="\n") as fh:
            for cmd in parts:
                rid = uuid.uuid4().hex
                fh.write(json.dumps({"ts": now, "change": key, "phase": phase, "round": round_no, "seat": seat_k,
                                     "command": cmd, "stage": st, "id": rid}, ensure_ascii=False) + "\n")
                if admitted is not None:
                    admitted.append(rid)
    finally:
        lk.__exit__(None, None, None)
    return None


def check_cli_dispatch(pol: dict, arm: str, stage: str | None, *, cwd: str | None = None,
                       run_id: str | None = None, command: str | None = None, host: str | None = None,
                       resource_observation: dict | None = None, resolved: dict | None = None) -> str | None:
    """council.py 派 CLI 臂前的機械檢查：席位被關、或該階段 dispatch=off 就拒絕（回原因）；未登記的臂不受管。
    stage 可為 plan／ship／review／drift_hunt／muse；council 的 --command drift-hunt 視同 drift_hunt。"""
    if arm not in CLI_PROVIDERS:
        return None
    st = norm_command(stage or "")
    if st not in STAGES:
        return f"{arm}：階段 {stage!r} 不在 {STAGES}"
    actual_command = norm_command(command or stage or "")
    if actual_command not in COMMANDS_BY_STAGE[st]:
        return f"{arm}：Council command {actual_command!r} 與 policy stage {st!r} 不相符"
    policies = dispatch_policies(pol, cwd, run_id, host=host)
    if why := _dispatch_permission(policies, arm, st):
        return why
    if host not in HOST_SELF_ARM:
        return "CLI 派發必須以 --policy-host 指定目前主駕駛宿主"
    required = _required_web(policies, st)
    if required and not run_id:
        return "required Web 席位派發必須提供 policy-run-id"
    if resource_observation is None:
        if not cwd:
            return "CLI dispatch 必須提供 cwd 以取得最新 Council 資源觀測"
        web = [w for w in required if not _dispatch_permission(policies, w, st)]
        resource_observation = live_resource_observation(cwd, run_id, st, probe_cli=(arm,), probe_web=web)
    if resolved is not None:
        resolved["resource_observation"] = resource_observation  # 提交前沿用同一次觀測，勿在送出鎖內重探。
    if block := _required_dispatch_pause(policies, st, host, resource_observation, run_id):
        return Denial(block, "pause")
    # 這是「正在執行的那一次派發」本身：該臂在同 run 的舊失敗不能擋它自己的有限重試（council.md「普通失敗先原樣重試」）；
    # 舊失敗仍留在觀測裡，供規劃其他席位（fallback）使用。
    if isinstance(resource_observation, dict) and resource_observation.get("hard_pauses"):  # 硬煞車優先於重試上限：停研究，不是補位
        return Denial(f"Council 派發暫停：{resource_observation['hard_pauses']}", "pause")
    own_failure = (resource_observation or {}).get("recent_cli_failures", {}).get(arm) if isinstance(resource_observation, dict) else None
    if own_failure and "by_command" in own_failure:  # 只看這次要派的那個 command 的失敗，不跨 command 聚合
        own_failure = own_failure["by_command"].get(actual_command)
    if own_failure and (own_failure.get("count", 0) >= CLI_RETRY_LIMIT or own_failure.get("status") == "rate_limit"):
        # 「普通失敗先原樣重試一次」：同 run 已嘗試過上限次就不再放行，改走補位；額度牆（rate_limit）重試沒有意義，直接不放行
        return Denial(f"dispatch-plan 未選擇 {arm}:{actual_command}（同 run 該臂已失敗 {own_failure.get('count', 0)} 次、最近狀態 {own_failure.get('status')}；重試上限 {CLI_RETRY_LIMIT}，額度牆不重試）", "unavailable")
    if isinstance(resource_observation, dict) and arm in resource_observation.get("recent_cli_failures", {}):
        resource_observation = {**resource_observation, "recent_cli_failures": {
            k: v for k, v in resource_observation["recent_cli_failures"].items() if k != arm}}
    for policy in policies:
        decision = dispatch_plan(policy, st, host, resource_observation)
        if decision["dispatch_status"] in ("PAUSE", "pause-no-eligible-resource") and decision.get("pause_reasons"):
            return Denial(f"Council 派發暫停：{decision['pause_reasons']}", "pause")
        allowed = decision.get("cli", {}).get(arm, {}).get("commands", [])
        if actual_command not in allowed:
            # unknown（探測不到，例如 Claude 沒有非推論探測）≠ exhausted：這次執行本身就是探測，失敗會寫進 log 成為下一輪的 recent failure。
            # 明確 exhausted／unavailable、政策關閉、自審一律照拒。
            if f"cli:{arm}" in decision.get("resource_unknown", []) and arm != HOST_SELF_ARM[host]:
                continue
            reasons = decision.get("resource_excluded") or decision.get("resource_unknown")
            return Denial(f"dispatch-plan 未選擇 {arm}:{actual_command}（host={host}，允許：{allowed}；{reasons or 'no eligible resources'}）", "unavailable")
    return None


def _required_dispatch_pause(policies, stage: str, host: str, observation: dict | None,
                             run_id: str | None) -> str | None:
    """必要席取聯集，同一份資源觀測必須在兩份政策下都允許派發。"""
    required = _required_web(policies, stage)
    if not required:
        return None
    if not run_id:
        return "required Web 席位派發必須提供 policy-run-id"
    if not isinstance(observation, dict) or not observation:
        return "required Web 席位資源觀測為 unknown，拒絕直接派發"
    if observation.get("policy_run_id") != run_id:
        return "required Web 席位資源觀測與 policy-run-id 不一致"
    for policy in policies:
        decision = dispatch_plan(policy, stage, host, observation)
        missing = [seat for seat in required if seat not in decision["web"]]
        if missing:
            return f"required-review-seats-unavailable：{decision.get('pause_reasons') or missing}"
    return None


def research_order(cwd, run_id, host, kind, rows, required, *, admitted=None, rejected=None, capped=(), web_stage=None) -> dict:
    """研究專用。rows 只含同階段、同種類、同版本的在先登記席；Web 另循原政策。"""
    if host not in ("codex", "claude", "agy") or kind not in ("muse", "review", "drift"):
        raise PolicyError("研究宿主或席位種類錯誤")
    stage = "drift_hunt" if kind == "drift" else kind
    locked = resolve(cwd, run_id=run_id)
    require_dispatch_host(locked, host)
    policies = dispatch_policies(locked["policy"], cwd, run_id)
    peers = [arm for arm in CLI_PROVIDERS if arm != HOST_SELF_ARM[host]]
    enabled = [arm for arm in peers if all(p["council"]["seats"][arm]["enabled"]
               and p["council"]["dispatch"][arm][stage] != "off" for p in policies)]
    # CLI arms use single commands. A required Web seat may have failed under plan/ship.
    web_stage = web_stage or stage
    web = [w for w in _required_web(policies, web_stage) if not _dispatch_permission(policies, w, web_stage)]
    obs = live_resource_observation(cwd, run_id, stage, probe_cli=enabled, probe_web=web)
    web_obs = obs
    if web and web_stage != stage:
        web_obs = {**obs, "recent_web_failures": {
            k: v for w in web for k, v in _web_dispatch_failures(
                cwd, run_id, COMMANDS_BY_STAGE[web_stage], w, stage=web_stage).items()}}
    pause = _required_dispatch_pause(policies, web_stage, host, web_obs, run_id)
    if pause or obs.get("hard_pauses"):
        raise PolicyError(pause or "研究派席遇到硬煞車")
    states, failures = {}, {}
    for arm in peers:
        if arm not in enabled:
            states[arm] = "off"
        elif any(r.get("seat_id") == arm + "-cli" for r in rows):
            states[arm] = "used"
        elif admitted is not None and arm not in admitted:
            # 起帳漏列不是耗盡證據，准宿主補位但禁止直接派學校。
            states[arm] = "unknown"
        elif arm in capped and len((rejected or {}).get(arm, [])) >= CLI_RETRY_LIMIT:
            states[arm] = "unavailable"
            failures[arm] = {"quota": "unknown", "status": "finished_unrecorded",
                             "count": len(rejected[arm]), "dispatch_ids": rejected[arm]}
        elif arm in capped:
            # 本輪額度已滿，沒有足夠的失敗證據時只能改派宿主，不推定外部模型失效。
            states[arm] = "unknown"
        else:
            # 沿用 Council 的同輪有限重試、額度牆與必要 Web 檢查，Claude 未知可派發即探測。
            denials = [check_cli_dispatch(p, arm, stage, host=host, run_id=run_id,
                                          resource_observation=obs) for p in policies]
            if any(d and getattr(d, "kind", None) != "unavailable" for d in denials):
                raise PolicyError(next(d for d in denials if d))
            status = obs["cli"][arm]["status"]
            states[arm] = ("unavailable" if any(denials) else
                           "unknown" if status == "unknown" and arm != "claude" else "ready")
            if states[arm] == "unavailable":
                failure = obs.get("recent_cli_failures", {}).get(arm, {})
                command = failure.get("by_command", {}).get(stage, failure)
                failures[arm] = {"quota": status, "status": command.get("status"), "count": command.get("count", 0)}
    # 已配置但失效的席位才屬降級。原本關閉的 CLI 不妨礙宿主原生席補足既定席數。
    if failures and "ready" not in states.values() and any(p["consent"]["cli_fallback"] != "allow" for p in policies):
        raise PolicyError("CLI 失效後補位需 consent.cli_fallback=allow")
    cap = read_capability_receipt(cwd, run_id, host)
    order = {"schema": "sle-research-order/v1", "host": host, "kind": kind, "run_id": run_id,
             "policy_digest": locked["sha"], "observed_at_epoch": time.time(), "receipt": cap,
             "host_status": cap["status"], "states": states, "failures": failures, "required": required,
             "prior": [r["event_id"] for r in rows],
             "registered": all("school-agent" in fallback_ladder(p) for p in policies)}
    order["cli"] = [arm for arm in peers if states[arm] == "ready"]
    reason = _school_problem(order)
    order.update(school_allowed=reason is None, reason=reason or "優先來源已用完或確認不可用，學校可補缺席")
    return order


def _school_problem(order):
    if order["registered"] is not True:
        return "未登記學校備援或沒有降級同意"
    if len(order["prior"]) >= order["required"]:
        return "本版已登記足額席次"
    if any(v not in ("used", "unavailable", "off") for v in order["states"].values()):
        return "先派外部 CLI 或核實未知來源"
    cap = order["receipt"]
    observed, expires = cap.get("observed_at_epoch"), cap.get("expires_at_epoch")
    if not (cap.get("schema") == "sle-runtime-capability/v1" and cap.get("registry_version") == 1
            and cap.get("host") == order["host"] and cap.get("run_id") == order["run_id"]
            and cap.get("capability") == "subagent" and cap.get("source") == "host-adapter-receipt"
            and cap.get("tool") == RUNTIME_CAPABILITIES["subagent"][order["host"]]["tool"]
            and cap.get("status") == order["host_status"] == "unavailable"
            and all(isinstance(cap.get(k), str) and len(cap[k]) == 64
                    and all(c in "0123456789abcdef" for c in cap[k]) for k in ("probe_action_id", "probe_receipt_sha256"))
            and type(observed) in (int, float) and type(expires) in (int, float)
            and observed - 30 <= order["observed_at_epoch"] < expires
            and 0 < expires - observed <= CAPABILITY_TTL_S):
        return "先派宿主子代理或取得當輪有效的不可用收據"
    return None


def research_order_problem(order, host, kind, run_id, profile) -> str | None:
    """重驗派席當時的順序，不用今日額度或已過期的即時狀態改判歷史。"""
    try:
        if (host not in ("codex", "claude", "agy") or kind not in ("muse", "review", "drift")
                or order["schema"] != "sle-research-order/v1" or order["host"] != host
                or order["kind"] != kind or order["run_id"] != run_id
                or type(order["required"]) is not int or order["required"] < 1
                or not isinstance(order["prior"], list) or not order["policy_digest"]
                or order["host_status"] not in ("available", "unknown", "unavailable")
                or order["host_status"] != order["receipt"]["status"]
                or set(order["states"]) != set(CLI_PROVIDERS) - {HOST_SELF_ARM[host]}
                or set(order["states"].values()) - {"off", "used", "unavailable", "unknown", "ready"}
                or list(order["states"].values()).count("used") > len(order["prior"])
                or set(order["failures"]) != {a for a, s in order["states"].items() if s == "unavailable"}
                or set(order["cli"]) != {a for a, s in order["states"].items() if s == "ready"}
                or order["school_allowed"] is not (_school_problem(order) is None)):
            return "研究派席憑據不符"
        for failure in order["failures"].values():
            if failure["status"] == "finished_unrecorded":
                ids = failure.get("dispatch_ids")
                if not isinstance(ids, list) or len(set(ids)) != failure["count"]:
                    return "拒收派發缺少不重複的終態憑據"
            if (failure["quota"] not in ("exhausted", "unavailable") and failure["status"] != "rate_limit"
                    and (type(failure["count"]) is not int or failure["count"] < CLI_RETRY_LIMIT)):
                return "缺少額度耗盡或同輪失敗的依據"
        if (profile == host + "-subagent" and order["cli"] and "used" not in order["states"].values()):
            return "請先派外部 CLI：" + "、".join(order["cli"])
        return research_source_problem(order, profile)
    except (KeyError, TypeError, AttributeError, ValueError):
        return "研究派席憑據缺漏"


def research_source_problem(order, profile) -> str | None:
    """共用送前來源檢查。只有 Guarded 的存檔重驗需要檢查憑據格式。"""
    if profile == "school-agent":
        return _school_problem(order)
    if profile == order["host"] + "-subagent":
        if order["host_status"] == "unavailable":
            return "宿主子代理已確認不可用"
        return None
    if profile not in [arm + "-cli" for arm in order["cli"]]:
        return "研究席來源未獲派發或與主持者同源"
    return None


def git_check(pol: dict, action: str, gates_passed: bool = False, purpose: str | None = None) -> dict:
    g = pol["git"]
    if action not in ("commit", "push", "archive"):
        raise PolicyError("action 只能是 commit／push／archive")
    if action == "push" and purpose not in ("snapshot", "release"):
        raise PolicyError("git-check --action push 必須明確帶 --purpose snapshot（未放行的審查快照）或 release（正式放行後）")
    mode = g[action] if action != "archive" else ("auto" if g["archive_after_release"] else "never")
    allow, reason = mode == "auto", f"policy {action}={mode}"
    if action == "archive" and allow and not gates_passed:
        allow, reason = False, "歸檔只在審查／驗收／release land 閘門全過後才放行（--gates-passed）"
    ask = mode == "ask"
    if action == "push" and purpose == "snapshot" and not g["push_review_snapshots"] and mode != "never":
        allow, ask, reason = False, False, "git.push_review_snapshots=false：未放行的審查快照不推，也不可用一次同意繞過（正式放行後用 --purpose release）"
    return {"action": action, "purpose": purpose, "mode": mode, "allow": allow, "ask_user": ask, "reason": reason,
            "hard_limits": list(HARD_LIMITS), "note": "allow 只代表政策不擋；專案硬性限制與 hard_limits 仍適用"}


def _guard_dest(path: Path) -> None:
    rp = path.resolve()  # 所有寫入入口（set／unset／restore／migrate）共用：目的檔不可落在 plugin 本體內（含 SLE_POLICY_GLOBAL 指過去）
    if rp == HERE.parent or HERE.parent in rp.parents:
        raise PolicyError(f"拒絕寫入 plugin 本體內的檔案 {rp}（政策檔屬於使用者或專案，不屬於 source repo）")


def _guard_all(*paths: Path) -> None:
    """每個實際會被寫的檔（主檔、備份、暫存）都要過守門，且不得是 symlink（write_text 會跟著連結寫到別處）。"""
    for q in paths:
        _guard_dest(q)
        if q.is_symlink():
            raise PolicyError(f"拒絕寫入符號連結 {q}（會寫到連結指向的檔案）")


def _write_layer(path: Path, data: dict) -> None:
    pv, tmp = _prev_path(path), path.with_suffix(".json.tmp")
    _guard_all(path, pv, tmp)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        pv.parent.mkdir(parents=True, exist_ok=True)
        pv.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _prev_path(path: Path) -> Path:
    """上一版備份：專案層放 .rsx/run/policy/（ignored，不讓 .rsx/ 根目錄多一個白名單外檔）；全域層放原檔旁。"""
    if path.parent.name == ".rsx":
        return path.parent / "run" / "policy" / (path.name + ".prev")
    return path.with_suffix(".json.prev")


def _scope_path(scope: str, cwd) -> Path:
    if scope == "global":
        return global_path()
    if scope == "project":
        if cwd is None:
            raise PolicyError("project 範圍需要 --cwd")
        _guard_plugin_root(cwd)
        return project_path(cwd)
    raise PolicyError("--scope 只能是 global 或 project")


def _edit(scope, cwd, mutate) -> dict:
    path = _scope_path(scope, cwd)
    cur = _read_layer(path)
    mutate(cur)
    # 先在記憶體算出新的生效政策並驗證，無效就不寫檔
    eff: dict = {}
    errs: list[str] = []
    for name, src, content in layers(cwd if scope == "project" or cwd else None):
        if name == scope:
            content = cur
        if name != "defaults" and content:  # 套用本次修改後，每一層都要單獨合格（其他層本來就壞的也要擋，否則寫入成功但之後 resolve 全拒）
            errs += [f"{name} 層：{e}" for e in validate_layer(content)]
        _merge(eff, content)
    errs += validate(eff)
    if errs:
        raise PolicyError("拒絕寫入，結果無效：" + "；".join(errs))
    cur["schema_version"] = SCHEMA_VERSION
    _write_layer(path, cur)
    return {"path": str(path), "written": True}


def wizard(scope: str, cwd) -> int:
    """互動式：逐項列出常用鍵，Enter 保留、輸入值（JSON）修改；寫入前驗證。"""
    keys = [k for k, _ in _leaves(defaults()) if not k.startswith("council.models") and k not in ("_doc", "schema_version")]
    r = resolve(cwd if scope == "project" else None)
    changes = {}
    print(f"範圍：{scope}　（Enter＝保留，輸入 JSON 值＝修改，q＝結束）")
    for k in keys:
        cur = _get(r["policy"], k)
        opt = f" 選項{ENUMS[k]}" if k in ENUMS else ""
        ans = input(f"{k} = {json.dumps(cur, ensure_ascii=False)}{opt} → ").strip()
        if ans == "q":
            break
        if ans:
            try:
                changes[k] = json.loads(ans)
            except ValueError:
                changes[k] = ans
    if not changes:
        print("沒有變更")
        return 0

    def mut(d):
        for k, v in changes.items():
            _set(d, k, v)
    print(json.dumps(_edit(scope, cwd, mut), ensure_ascii=False))
    return 0


def self_check() -> int:
    import contextlib, io, subprocess, tempfile
    def cli(*args, env=None, raw=False):
        if args[0] == "dispatch-plan" and "--host" not in args and not raw:
            args = (*args, "--host", "claude")
        e = {**os.environ, "SLE_POLICY_STATIC_RESOURCES": "1", **(env or {})}
        p = subprocess.run([sys.executable, str(Path(__file__)), *args], capture_output=True, text=True, encoding="utf-8", env=e)
        return p.returncode, (json.loads(p.stdout) if p.stdout.strip() else None)
    with tempfile.TemporaryDirectory() as td:
        td = Path(td); proj = td / "proj"; (proj / ".rsx").mkdir(parents=True)
        # 公開預設網頁席位關閉（未經使用者同意不送內容）；本自檢大多驗網頁席位行為，所以測試環境先「同意」
        WEB_ON = json.dumps({"setup": {"confirmed": True}, "consent": {"web_transfer": "allow", "paid_resources": "allow", "cli_fallback": "allow"}, "council": {"seats": {"chatgpt": {"enabled": True}, "gemini_web": {"enabled": True}}}})
        # 以下舊約回歸明確指定 GPT 主席。
        legacy = json.loads(WEB_ON)
        legacy["council"]["dispatch"] = {**defaults()["council"]["dispatch"],
            "chatgpt": {st: "merged" if st in ("plan", "ship") else "split" for st in STAGES},
            "gemini_web": dict.fromkeys(STAGES, "fallback")}
        legacy["council"]["seats"]["chatgpt"]["fallback"] = "subagent"
        legacy["council"]["seats"]["gemini_web"]["fallback"] = "absent"
        WEB_ON = json.dumps(legacy)
        (td / "g.json").write_text(WEB_ON, encoding="utf-8")
        G = {"SLE_POLICY_GLOBAL": str(td / "g.json"), "SLE_POLICY_SET": ""}
        C = ["--cwd", str(proj)]
        assert validate(defaults()) == [], "預設層必須有效"
        # 0 審查輪數程式上限（check_round_budget）
        gd = td / "grants"; gd.mkdir()
        P = defaults()
        rb = lambda st, ch, n, seat="codex", cmd="review", pol=P: check_round_budget(pol, proj, st, ch, n, seat, cmd, grants_dir=gd)
        assert rb("plan", "c1", 1) is None and rb("plan", "c1", 1, cmd="drift_hunt") is None and rb("plan", "c1", 1, seat="gemini") is None, "同輪多席＋漂移檢查放行"
        assert rb("plan", "c1", 1) is None, "同席同輪可重試一次"
        assert getattr(rb("plan", "c1", 1), "kind", None) == "exhausted", "同席同輪第三次＝變相加輪"
        assert "跳號" in rb("plan", "c1", 3), "帳上第 1 輪時不得跳到第 3 輪"
        assert rb("plan", "c1", 2) is None, "下一輪放行"
        for s_, c_ in (("codex", "review"), ("gemini", "review"), ("chatgpt", "drift_hunt"), ("claude", "muse")):
            d_ = rb("plan", "c1", 1, seat=s_, cmd=c_)
            assert getattr(d_, "kind", None) == "exhausted" and "第 2 輪" in d_, ("倒退輪號不論席位與命令都拒絕", s_, c_, d_)
        assert rb("plan", "c1", None, seat="gemini") is None, "未帶輪號＝目前輪（第 2 輪）"
        assert rb("plan", "c1", 3) is None and getattr(rb("plan", "c1", 4), "kind", None) == "exhausted", "設計第四輪不派"
        assert rb("ship", "c1", 2) is None and getattr(rb("ship", "c1", 3), "kind", None) == "exhausted", "成果第三輪不派"
        assert getattr(rb("drift_hunt", "c1", 3, cmd="drift_hunt"), "kind", None) == "exhausted", "換技能名仍依該 change 的實質階段計"
        assert getattr(rb("review", "c1", 3), "kind", None) == "exhausted" and getattr(rb("muse", "c1", 3, cmd="muse"), "kind", None) == "exhausted"
        assert rb("review", "adhoc", None) is None, "沒有紀錄的 change／獨立 review 不受管（模型遵守範圍）"
        assert rb("ship", "", 1), "實質階段必須帶 change"
        hi = copy.deepcopy(P); hi["council"]["review"]["max_rounds"]["ship"] = 9
        assert getattr(rb("ship", "c1", 3, pol=hi), "kind", None) == "exhausted", "代理自行調高 max_rounds 不生效"
        (gd / "rounds-c1.json").write_text(json.dumps({"change": "c1", "phase": "ship", "extra": 1}), encoding="utf-8")
        assert getattr(rb("ship", "c1", 3), "kind", None) == "exhausted", "沒有使用者原話的加輪不算"
        (gd / "rounds-c1.json").write_text(json.dumps({"change": "c1", "phase": "ship", "extra": 1, "user_quote": "成果審查多給一輪",
                                                       "project": str(td / "別的專案")}), encoding="utf-8")
        assert getattr(rb("ship", "c1", 3), "kind", None) == "exhausted", "手簽綁專案：別專案的授權不算"
        (gd / "rounds-c1.json").write_text(json.dumps({"change": "c1", "phase": "ship", "extra": True, "user_quote": "x",
                                                       "project": str(proj)}), encoding="utf-8")
        assert getattr(rb("ship", "c1", 3), "kind", None) == "exhausted", "extra:true 不是整數"
        grant = {"change": "C1", "phase": "ship", "extra": 1, "user_quote": "成果審查多給一輪", "project": str(proj)}
        (gd / "rounds-c1.json").write_text(json.dumps(grant), encoding="utf-8")
        (gd / "rounds-c1-copy.json").write_text(json.dumps(grant), encoding="utf-8")
        assert rb("ship", "c1", 3) is None and getattr(rb("ship", "c1", 4), "kind", None) == "exhausted", "手簽加輪只加一次（複製不重複加）"
        assert getattr(rb("plan", "c1", 1, seat="claude"), "kind", None) == "exhausted", "已進成果審查不得退回 plan 派"
        assert rb("ship", "C1", 3) is None and getattr(rb("ship", "c1", 3), "kind", None) == "exhausted", "change 大小寫不分（同一槽第三次）"
        assert rb("ship", "c4", True), "布林不是輪號"
        for alias in ("c1 ", " C1/", "c1\u200b", "ｃ１"):
            assert getattr(rb("plan", alias, 1, seat="gemini"), "kind", None) == "exhausted", ("拼字變體不得拿到新額度", alias)
        assert getattr(rb("ship", "c1", 3, seat=" CODEX"), "kind", None) == "exhausted", "席位名也正規化"
        assert rb("ship", "c4", 1, cmd="review+drift_hunt") is None and rb("ship", "c4", 1, cmd="review") is None
        assert getattr(rb("ship", "c4", 1, cmd="review+drift_hunt"), "kind", None) == "exhausted", "合併派發按項目拆開計（review 已兩次）"
        low = copy.deepcopy(P); low["council"]["review"]["max_rounds"]["plan"] = 1
        assert getattr(rb("plan", "c5", 2, pol=low), "kind", None) == "exhausted", "任一層調低就生效"
        (proj / ROUND_LEDGER).write_text("{壞行\n", encoding="utf-8")
        assert getattr(rb("plan", "c3", 1), "kind", None) == "pause", "輪數帳壞掉 fail-closed"
        assert rb("review", "", None) is None, "不受管的派發不讀帳，壞帳不凍結它"
        (proj / ROUND_LEDGER).write_text('{"change": "x", "phase": ["a"]}\n', encoding="utf-8")
        assert getattr(rb("plan", "x", 1), "kind", None) == "pause", "欄位型別錯 fail-closed、不崩潰"
        (proj / ROUND_LEDGER).write_text("null\n", encoding="utf-8")
        assert getattr(rb("plan", "c3", 1), "kind", None) == "pause", "非物件列 fail-closed、不崩潰"
        for bad_id in (["a"], {"a": 1}, 7):
            (proj / ROUND_LEDGER).write_text(json.dumps({"change": "x", "phase": "plan", "round": 1, "seat": "codex", "command": "review", "id": bad_id}) + "\n", encoding="utf-8")
            assert getattr(rb("plan", "x", 1), "kind", None) == "pause", ("id 型別錯 fail-closed、不崩潰", bad_id)
        (proj / ROUND_LEDGER).unlink()
        # resolved：未帶輪號時回報實際採用的輪號（帳上第 2 輪 → 2；帳空 → 1）
        got = {}
        assert check_round_budget(P, proj, "plan", "rz", None, "codex", "review", grants_dir=gd, resolved=got) is None and got["round"] == 1
        assert check_round_budget(P, proj, "plan", "rz", 2, "codex", "review", grants_dir=gd) is None
        got = {}
        assert check_round_budget(P, proj, "plan", "rz", None, "gemini", "review", grants_dir=gd, resolved=got) is None and got["round"] == 2
        (proj / ROUND_LEDGER).unlink()
        # 0b 作廢沒送出的登記；帳空時的輪號；型別怪異列
        ids = []
        assert check_round_budget(P, proj, "ship", "v1", 1, "chatgpt", "review+drift_hunt", grants_dir=gd, admitted=ids) is None and len(ids) == 2
        assert void_round_admission(proj, ids) and void_round_admission(proj, ids), "重複作廢無副作用"
        assert sum('"void"' in x for x in (proj / ROUND_LEDGER).read_text(encoding="utf-8").splitlines()) == 2, "作廢列只追加一次"
        assert rb("ship", "v1", 1, seat="chatgpt") is None and rb("ship", "v1", 1, seat="chatgpt") is None, "作廢後同席同輪仍有 2 次"
        assert getattr(rb("ship", "v1", 1, seat="chatgpt"), "kind", None) == "exhausted", "未作廢的照計"
        j = []
        assert check_round_budget(P, proj, "ship", "v1", 2, "codex", "review", grants_dir=gd, admitted=j) is None
        void_round_admission(proj, j)
        assert rb("ship", "v1", 1, seat="codex") is None, "作廢後 top 退回第 1 輪"
        assert rb("plan", "v2", None) is None and rb("plan", "v2", 2) is None, "帳空未帶輪號＝第 1 輪"
        assert rb("plan", "v3", 3) is None and "倒退" in rb("plan", "v3", 1), "帳空可填實際輪號（在途工作），之後不得倒退"
        with (proj / ROUND_LEDGER).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"change": "v4", "phase": "plan", "round": None, "seat": "x", "command": "review"}) + "\n")
            fh.write(json.dumps({"change": "v4", "phase": "plan", "round": "2", "seat": "x", "command": "review"}) + "\n")
        assert rb("plan", "v4", 1) is None, "非整數輪號列不參與 top、也不崩潰"
        (proj / ROUND_LEDGER).unlink()
        import threading
        res = []
        ths = [threading.Thread(target=lambda: res.append(rb("ship", "race", 1))) for _ in range(8)]
        [t.start() for t in ths]; [t.join() for t in ths]
        assert sum(r is None for r in res) == CLI_RETRY_LIMIT, ("並行派發不得超派", res)
        rc, o = cli("set", "council.review.max_rounds.ship", "5", "--scope", "project", *C, env=G)
        assert rc == 0 and "不生效" in o.get("warning", ""), ("調高輪數要明說不生效", o)
        rc, o = cli("set", "council.review.max_rounds.ship", "1", "--scope", "project", *C, env=G); assert "warning" not in o
        rc, _ = cli("unset", "council.review.max_rounds.ship", "--scope", "project", *C, env=G); assert rc == 0
        # 1 層級優先序與來源
        rc, _ = cli("set", "git.push", '"ask"', "--scope", "global", env=G); assert rc == 0
        rc, o = cli("explain", "git.push", *C, env=G); assert o["effective"] == "ask" and o["from"] == "global"
        rc, _ = cli("set", "git.push", '"never"', "--scope", "project", *C, env=G); assert rc == 0
        rc, o = cli("explain", "git.push", *C, env=G); assert o["effective"] == "never" and o["from"] == "project" and o["per_layer"]["defaults"] == "ask"
        rc, o = cli("get", "git.push", *C, "--set", 'git.push="auto"', env=G); assert o == "auto", "單次覆寫最高"
        rc, o = cli("get", "git.push", *C, env=G); assert o == "never", "單次覆寫不落檔"
        # 2 無效政策一律拒絕
        for bad, why in (("git.nope", "未知鍵"), ("git.push", "列舉外")):
            rc, o = cli("set", bad, '"xx"', "--scope", "global", env=G); assert rc == 2, why
        rc, o = cli("set", "council.dispatch.codex.plan", '"merged"', "--scope", "global", env=G); assert rc == 2 and "不支援" in o["error"]
        rc, o = cli("set", "council.seats.chatgpt.required", "true", "--scope", "global", "--cwd", str(proj), env={**G, "SLE_POLICY_SET": '{"council":{"seats":{"chatgpt":{"enabled":false}}}}'}); assert rc == 2
        # 3 切換即生效（不改程式）：GPT 啟閉、合併、續審、對話、輪數、Git
        rc, o = cli("dispatch-plan", "--stage", "plan", *C, env=G); assert o["web"]["chatgpt"]["commands"] == ["review+drift_hunt"] and o["order"][0].get("parallel")
        rc, o = cli("dispatch-plan", "--stage", "muse", *C, env=G); assert o["web"]["chatgpt"]["fresh_conversation"] and not o["web"]["chatgpt"]["continue_within_change"]
        rc, o = cli("dispatch-plan", "--stage", "review", *C, env=G); assert o["web"]["chatgpt"]["commands"] == ["review"], "獨立呼叫預設只跑指定技能"
        rc, o = cli("dispatch-plan", "--stage", "plan", "--host", "codex", *C, env=G); assert o["web"]["chatgpt"]["fallback"] == "unknown" and o["actions"][0]["type"] == "HOST_TOOL_PROBE"
        for sets, check in (
            (["council.seats.chatgpt.enabled=false"], lambda o: "chatgpt" in o["off"] and not o["web"]),
            (['council.dispatch.chatgpt.plan="split"'], lambda o: o["web"]["chatgpt"]["commands"] == ["review", "drift_hunt"]),
            (["council.conversation.continue_within_change=false"], lambda o: not o["web"]["chatgpt"]["continue_within_change"]),
            (["council.review.max_rounds.plan=5"], lambda o: o["max_rounds"] == 3),  # 代理自行調高不生效
            (["council.review.max_rounds.plan=2"], lambda o: o["max_rounds"] == 2),
            (['council.dispatch.gemini.plan="off"'], lambda o: "gemini" in o["off"] and "gemini" not in o["cli"]),
            (['council.seats.chatgpt.fallback="absent"'], lambda o: o["web"]["chatgpt"]["fallback"] == "absent")):
            rc, o = cli("dispatch-plan", "--stage", "plan", *C, *[x for kv in sets for x in ("--set", kv)], env=G); assert rc == 0 and check(o), sets
        rc, o = cli("get", "council.models.tiers.hard.claude", *C, "--set", 'council.models.tiers.hard.claude=["sonnet","max"]', env=G); assert o == ["sonnet", "max"], "模型與思考強度可由設定切換"
        rc, o = cli("get", "council.models.tiers", *C, "--set", 'council.models.tiers.easy.claude=["x"]', env=G); assert rc == 2, "壞模型表必須被拒"
        # 4 Git 政策
        rc, o = cli("git-check", "--action", "commit", *C, env=G); assert rc == 1 and not o["allow"], "公開預設 commit=ask：未授權不得放行"
        rc, o = cli("git-check", "--action", "commit", *C, "--set", 'git.commit="auto"', env=G); assert rc == 0 and o["allow"] and "force_push" in o["hard_limits"]
        rc, o = cli("git-check", "--action", "archive", *C, env=G); assert rc == 1 and "閘門" in o["reason"], "沒過閘門不得歸檔"
        rc, o = cli("git-check", "--action", "archive", "--gates-passed", *C, env=G); assert rc == 0
        rc, o = cli("git-check", "--action", "commit", *C, "--set", 'git.commit="never"', env=G); assert rc == 1
        rc, o = cli("git-check", "--action", "commit", *C, "--set", 'git.commit="never"', env=G); assert rc == 1
        # 5 鎖定：本輪不變、下一輪生效
        rc, o = cli("lock", *C, "--run-id", "r1", env=G); assert rc == 0
        rc, _ = cli("set", "council.review.max_rounds.plan", "2", "--scope", "project", *C, env=G); assert rc == 0
        rc, o = cli("dispatch-plan", "--stage", "plan", *C, "--run-id", "r1", env=G); assert o["max_rounds"] == 3 and o["locked"], "本輪鎖定值不被中途改動影響"
        rc, o = cli("dispatch-plan", "--stage", "plan", *C, env=G); assert o["max_rounds"] == 2
        rc, _ = cli("lock", *C, "--run-id", "r1", env=G); assert rc == 2, "同輪鎖不可覆寫"
        rc, _ = cli("lock", *C, "--run-id", "r2", env=G); rc, o = cli("dispatch-plan", "--stage", "plan", *C, "--run-id", "r2", env=G); assert o["max_rounds"] == 2, "下一輪生效"
        # 6 還原與遷移
        rc, _ = cli("restore", "--scope", "project", *C, env=G); assert rc == 0
        rc, o = cli("get", "council.review.max_rounds.plan", *C, env=G); assert o == 3
        (td / "g.json").write_text(json.dumps({"git": {"push": "ask"}}), encoding="utf-8")  # v0：無戳記的舊使用者檔
        rc, o = cli("migrate", env=G); assert str(td / "g.json") in o["migrated"]
        assert json.loads((td / "g.json").read_text(encoding="utf-8")) == {"git": {"push": "ask"}, "schema_version": 1}, "遷移保留偏好"
        (td / "g.json").write_text(json.dumps({"schema_version": 99}), encoding="utf-8")
        rc, o = cli("validate", *C, env=G); assert rc == 2 and "99" in o["error"], "比現行新的設定檔必須拒收"
        (td / "g.json").write_text(WEB_ON, encoding="utf-8")
        # 6b 互動精靈：第一項（claude 席）改成 false，其餘跳過
        w = subprocess.run([sys.executable, str(Path(__file__)), "wizard", "--scope", "project", *C], input="false\nq\n", capture_output=True, text=True, encoding="utf-8", env={**os.environ, **G})
        assert w.returncode == 0, w.stderr
        rc, o = cli("get", "council.seats.claude.enabled", *C, env=G); assert o is False, "精靈寫入專案層"
        # 6c 不自審、host 必填、快照推送、鎖重試
        rc, o = cli("dispatch-plan", "--stage", "review", *C, raw=True, env=G); assert rc == 2 and "host" in o["error"]
        rc, o = cli("dispatch-plan", "--stage", "plan", "--host", "claude", *C, env=G); assert "claude" not in o["cli"] and o["excluded_self"] == "claude" and set(o["cli"]) == {"codex", "gemini"}, o
        rc, o = cli("dispatch-plan", "--stage", "plan", "--host", "agy", *C, env=G); assert "gemini" not in o["cli"] and "codex" in o["cli"]
        rc, o = cli("dispatch-plan", "--stage", "plan", "--host", "claude", *C, "--set", 'council.dispatch.chatgpt.plan="split"', env=G)
        flat = json.dumps(o["order"]); assert flat.index("web:chatgpt:drift_hunt") < flat.index("cli:codex:review"), "split 的網頁 drift 先於 CLI review"
        rc, o = cli("git-check", "--action", "push", "--purpose", "snapshot", *C, "--set", 'git.push="auto"', "--set", "git.push_review_snapshots=false", env=G); assert rc == 1 and not o["allow"]
        rc, o = cli("git-check", "--action", "push", "--purpose", "release", *C, "--set", 'git.push="auto"', "--set", "git.push_review_snapshots=false", env=G); assert rc == 0
        rc, o = cli("validate", *C, "--set", "council.seats.chatgpt.required=true", "--set", 'council.dispatch.chatgpt.plan="off"', env=G); assert rc == 2 and "必要席" in o["error"], "required 與 off 互斥"
        rc, o = cli("git-check", "--action", "push", *C, env=G); assert rc == 2 and "purpose" in o["error"], "push 必須明確用途"
        lk = proj / ".rsx" / "run" / "policy" / "r1.json"; raw = lk.read_text(encoding="utf-8"); lk.write_text(raw.replace('"max_rounds"', '"max_rounds"').replace('"plan": 3', '"plan": 9', 1), encoding="utf-8")
        rc, o = cli("dispatch-plan", "--stage", "plan", *C, "--run-id", "r1", env=G); assert rc == 2 and "sha" in o["error"], "被改過的鎖必須拒絕"
        lk.write_text(raw, encoding="utf-8")
        old = json.loads(raw); old["policy"]["git"]["autopilot"] = {"commit": "inherit", "push": "inherit", "archive": "inherit"}
        for key in ("task_id", "task_digest", "started_at"):
            old.pop(key)
        old["policy"].pop("governance")
        old["run_id"] = "rold"; old["sha"] = hashlib.sha256(json.dumps(old["policy"], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        (lk.parent / "rold.json").write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
        rc, o = cli("dispatch-plan", "--stage", "plan", *C, "--run-id", "rold", env=G); assert rc == 0 and o["max_rounds"] == 3, ("0.9.66 以前的鎖含 git.autopilot 仍須可續用", o)
        rc, o = cli("enforced", env=G); assert "council.py" in json.dumps(o, ensure_ascii=False), "ENFORCED 必須涵蓋 council.py 的強制"
        gp = HERE / "sle_policy_defaults.json"; before = gp.read_bytes()
        rc, o = cli("set", "git.push", '"ask"', "--scope", "global", env={**G, "SLE_POLICY_GLOBAL": str(gp)}); assert rc == 2 and "plugin 本體" in o["error"] and gp.read_bytes() == before, "SLE_POLICY_GLOBAL 指到 plugin 本體也要擋"
        (td / "g.json").write_text('{"git": {"commit": "maybe"}}', encoding="utf-8")
        rc, o = cli("validate", *C, "--set", 'git.commit="auto"', env=G); assert rc == 2 and "global" in o["error"], "低層壞值不可被高層合法值掩蓋"
        (td / "g.json").write_text(WEB_ON, encoding="utf-8")
        (td / "g.json").write_text('{"council": {"models": {"claude_default": 5}}}', encoding="utf-8")
        rc, o = cli("validate", *C, "--set", 'council.models.claude_default=["sonnet","high"]', env=G); assert rc == 2 and "global" in o["error"], "低層壞的 models 不可被高層合法值掩蓋"
        (td / "g.json").write_text('{"council": {"review": {"max_rounds": {"plan": -1}}}}', encoding="utf-8")
        rc, o = cli("validate", *C, "--set", "council.review.max_rounds.plan=3", env=G); assert rc == 2 and "負數" in o["error"]
        (td / "g.json").write_text(WEB_ON, encoding="utf-8")
        rc, o = cli("validate", *C, "--set", "council.models=123", env=G); assert rc == 2 and "traceback" not in (o if isinstance(o, str) else json.dumps(o)).lower(), "council.models 非物件要 exit 2 而不是崩潰"
        rc, o = cli("validate", *C, env={**G, "SLE_POLICY_SET": '{"council":{"models":[]}}'}); assert rc == 2
        cli("set", "git.commit", '"auto"', "--scope", "project", *C, env=G)
        rc, o = cli("set", "git.commit", '"maybe"', "--scope", "global", *C, env=G); assert rc == 2 and not (td / "g.json").read_text(encoding="utf-8").count("maybe"), "被高層蓋住的壞值也不可寫進全域檔"
        (td / "g.json").write_text('{"git": {"commit": "maybe"}}', encoding="utf-8")
        rc, o = cli("set", "git.push", '"ask"', "--scope", "project", *C, env=G); assert rc == 2 and "global" in o["error"], "別層本來就壞時，改這層也要拒（否則寫了之後 resolve 全拒）"
        (td / "g.json").write_text(WEB_ON, encoding="utf-8")
        sl = td / "linkproj"; (sl / ".rsx" / "run" / "policy").mkdir(parents=True); target = td / "victim.txt"; target.write_text("keep", encoding="utf-8")
        try:
            os.symlink(target, sl / ".rsx" / "run" / "policy" / "policy.json.prev"); can_link = True
        except OSError:
            can_link = False  # Windows 無權建 symlink 時跳過
        if can_link:
            (sl / ".rsx" / "policy.json").write_text('{"schema_version": 1}', encoding="utf-8")
            rc, o = cli("set", "git.push", '"ask"', "--scope", "project", "--cwd", str(sl), env=G); assert rc == 2 and "符號連結" in o["error"] and target.read_text(encoding="utf-8") == "keep"
        rc, o = cli("validate", *C, "--set", "council.modelsX=1", env=G); assert rc == 2, "council.models 前綴不可豁免 council.modelsX"
        lk2 = proj / ".rsx" / "run" / "policy" / "r2.json"; raw2 = lk2.read_text(encoding="utf-8"); lk2.write_text(raw2.replace('"run_id": "r2"', '"run_id": "zz"'), encoding="utf-8")
        rc, o = cli("dispatch-plan", "--stage", "plan", *C, "--run-id", "r2", env=G); assert rc == 2 and "run_id" in o["error"], "鎖檔 envelope 被改要拒"
        lk2.write_text(raw2, encoding="utf-8")
        import concurrent.futures as cf
        with cf.ThreadPoolExecutor(4) as ex:
            rcs = sorted(f.result()[0] for f in [ex.submit(cli, "lock", *C, "--run-id", "par9", env=G) for _ in range(4)])
        assert rcs == [0, 2, 2, 2], f"同 run-id 並行 lock 只能有一個成功：{rcs}"
        rc, o = cli("validate", *C, "--set", "schema_version=99", env=G); assert rc == 2 and "99" in o["error"], "run 層 schema_version 也要檢查"
        rc, o = cli("validate", *C, "--set", "council.unknown={}", env=G); assert rc == 2, "空物件未知鍵不可默默放行"
        rc, o = cli("lock", *C, "--run-id", "r3", env=G); rc2, o2 = cli("lock", *C, "--run-id", "r3", "--reuse", env=G); assert rc == 0 and rc2 == 0 and o["sha"] == o2["sha"]
        rc, o = cli("lock", "--cwd", str(HERE.parent), "--run-id", "x", env=G); assert rc == 2 and "plugin 本體" in o["error"]
        rc, o = cli("validate", *C, env={**G, "SLE_POLICY_SET": "[]"}); assert rc == 2, "非物件的 SLE_POLICY_SET 要走 PolicyError"
        rc, o = cli("unset", *C, env=G); assert rc == 2
        rc, o = cli("set", "council.models.bogus", "1", "--scope", "project", *C, env=G); assert rc == 2, "council.models 未知鍵必須被拒"
        rc, o = cli("explain", "council.models.tiers.hard.claude", *C, "--set", 'council.models.tiers.hard.claude=["sonnet","max"]', env=G); assert o["from"] == "run"
        # 7a web_seat.py 端到端（真的走入口腳本）：旗標寫法繞不過、階段必帶、drift-hunt 不誤殺
        ws = HERE / "web_seat.py"
        def seat(*args, env=None):
            p = subprocess.run([sys.executable, str(ws), "chatgpt", "dispatch", "--cwd", str(proj), *args], capture_output=True, text=True, encoding="utf-8", env={**os.environ, **G, **(env or {})})
            return p.returncode, p.stdout
        rc, out = seat("--command", "review"); assert rc == 4 and "policy-stage" in out, "沒帶階段要被拒"
        rc, out = seat("--command", "muse", "--policy-stage", "muse", "--continue-from=abc"); assert rc == 4 and "接續" in out, "--flag=value 寫法不能繞過"
        rc, out = seat("--command", "muse", "--policy-stage", "plan"); assert rc == 4 and "不允許" in out, "階段與命令不符要被拒"
        rc, out = seat("--command", "review", "--policy-stage", "review", "--policy-run-id="); assert rc == 4 and "不可為空" in out
        rc, out = seat("--command", "review+drift_hunt", "--policy-stage", "review"); assert rc == 4, "review 階段預設是 split，不准合併形態"
        rc, out = seat("--command", "drift-hunt", "--policy-stage", "drift_hunt"); assert "policy_denied" not in out, "drift-hunt 別名不可被誤殺：" + out
        # 6d CLI 臂強制、git 即時撤權、席位名單單一來源
        import council_shared
        assert set(PROVIDERS) == set(council_shared.CLI_ARMS) | set(council_shared.WEB_SEATS), "政策 provider 名單必須等於席位登記表（council_shared）"
        cli_resources = {"cli": {p: {"status": "available"} for p in CLI_PROVIDERS},
                         "web": {p: {"bridge_status": "ready"} for p in WEB_PROVIDERS}}
        assert check_cli_dispatch(defaults(), "codex", "review", host="claude",
                                  resource_observation=cli_resources) is None \
            and check_cli_dispatch(defaults(), "codex", "drift-hunt", host="claude",
                                   resource_observation=cli_resources) is None
        assert check_cli_dispatch(defaults(), "codex", "review", command="muse", host="claude",
                                  resource_observation=cli_resources), "CLI stage-command mismatch must be denied"
        assert check_cli_dispatch(defaults(), "codex", "review", host="codex",
                                  resource_observation=cli_resources), "dispatch-plan must exclude the active host's own CLI seat"
        pc = copy.deepcopy(defaults()); pc["council"]["seats"]["codex"]["enabled"] = False
        assert check_cli_dispatch(pc, "codex", "review", host="claude", resource_observation=cli_resources) \
            and check_cli_dispatch(pc, "gemini", "review", host="claude", resource_observation=cli_resources) is None
        pc = copy.deepcopy(defaults()); pc["council"]["dispatch"]["gemini"]["muse"] = "off"
        assert check_cli_dispatch(pc, "gemini", "muse", host="claude", resource_observation=cli_resources) \
            and check_cli_dispatch(pc, "gemini", "review", host="claude", resource_observation=cli_resources) is None
        cm = HERE / "council.py"
        pr = subprocess.run([sys.executable, str(cm), "--arm", "codex", "--prompt-file", str(td / "p.md"), "--cwd", str(proj), "--command", "review"], capture_output=True, text=True, encoding="utf-8",
                            env={**os.environ, **G, "SLE_INTERNAL_CALL": "1", "SLE_POLICY_SET": '{"council":{"seats":{"codex":{"enabled":false}}}}'})
        assert pr.returncode == 2 and "POLICY-DENIED" in pr.stderr, "council.py 要真的擋掉被政策關掉的 CLI 臂：" + pr.stderr[-300:]
        bad = td / "badproj"; (bad / ".rsx").mkdir(parents=True); (bad / ".rsx" / "policy.json").write_text('{"git": {"commit": "maybe"}}', encoding="utf-8")
        pr = subprocess.run([sys.executable, str(cm), "--arm", "codex", "--prompt-file", str(td / "p.md"), "--cwd", str(bad)], capture_output=True, text=True, encoding="utf-8", env={**os.environ, **G})
        assert pr.returncode == 2 and "POLICY-DENIED" in pr.stderr, "無效專案政策在 council.py 匯入期也要 exit 2：" + pr.stderr[-200:]
        rc, _ = cli("lock", *C, "--run-id", "g1", env=G); rc, o = cli("git-check", "--action", "commit", *C, "--run-id", "g1", "--set", 'git.commit="never"', env=G); assert rc == 1, "git-check 不吃鎖，撤權即時生效"
        # 6e 派發 log 帶 policy_sha（追溯）：council_arms._log 讀環境變數
        lg = subprocess.run([sys.executable, "-c", "import sys,json,pathlib;sys.path.insert(0,sys.argv[1]);import council_arms as c;d=pathlib.Path(sys.argv[2]);c._log(d,{'arm':'codex','status':'ok'});print(open(d/'.rsx/run/council/log.codex.jsonl',encoding='utf-8').read())", str(HERE), str(td / "lg")],
                            capture_output=True, text=True, encoding="utf-8", env={**os.environ, **G, "SLE_POLICY_SHA": "abc123"})
        assert lg.returncode == 0 and '"policy_sha": "abc123"' in lg.stdout, lg.stdout + lg.stderr[-300:]
        # 7 web_seat 派發前檢查
        pol = defaults()
        pol["council"]["seats"]["chatgpt"]["enabled"] = pol["council"]["seats"]["gemini_web"]["enabled"] = True; pol["setup"]["confirmed"] = True; pol["consent"] = {"web_transfer": "allow", "paid_resources": "allow", "cli_fallback": "allow"}
        for stage in STAGES:
            obs = {"web": {p: {"bridge_status": "ready"} for p in WEB_PROVIDERS}, "policy_run_id": "web-test"}
            assert list(dispatch_plan(pol, stage, "claude", obs)["web"]) == ["gemini_web"]
            obs["web"]["gemini_web"]["bridge_status"] = "unknown"
            assert not dispatch_plan(pol, stage, "claude", obs)["web"]
            obs["web"]["gemini_web"]["bridge_status"] = "unavailable"
            plan = dispatch_plan(pol, stage, "claude", obs)
            assert list(plan["web"]) == ["chatgpt"] and plan["fallback_reasons"] == ["web:gemini_web:unavailable"]
            assert check_web_dispatch(pol, "chatgpt", plan["web"]["chatgpt"]["commands"][0], False, stage,
                                      resource_observation=obs, run_id="web-test") is None
        pol["council"]["dispatch"] = legacy["council"]["dispatch"]
        for seat in WEB_PROVIDERS:
            pol["council"]["seats"][seat].update(legacy["council"]["seats"][seat])
        assert check_web_dispatch(pol, "chatgpt", "review+drift_hunt", False, "plan") is None
        assert check_web_dispatch(pol, "chatgpt", "muse", True, "muse") and check_web_dispatch(pol, "nope", "review", False, None) is None
        assert check_web_dispatch(pol, "chatgpt", "review+drift_hunt", False, "review"), "獨立 review 階段預設 split，不准合併"
        assert check_web_dispatch(pol, "chatgpt", "drift_hunt", False, "plan") is None, "merged 階段允許單項補派（INCOMPLETE 後重派）"
        assert check_web_dispatch(pol, "chatgpt", "muse", False, "plan"), "補派只限 review／drift_hunt"
        pol2 = copy.deepcopy(pol); pol2["council"]["dispatch"]["chatgpt"].update(plan="split")
        assert check_web_dispatch(pol2, "chatgpt", "review+drift_hunt", False, "plan"), "只關 plan 的合併：plan 階段被擋（不再被 ship 的合併放行）"
        assert check_web_dispatch(pol2, "chatgpt", "review+drift_hunt", False, "ship") is None
        pol2["council"]["seats"]["chatgpt"]["enabled"] = False
        assert check_web_dispatch(pol2, "chatgpt", "review", False, "review")
        unknown_resources = {"cli": {"codex": {"status": "unknown"}, "gemini": {"status": "unknown"},
                                     "claude": {"status": "unknown"}},
                             "web": {"chatgpt": {"bridge_status": "unknown"}}}
        assert not dispatch_plan(pol, "plan", "claude", unknown_resources)["web"].get("gemini_web"), \
            "資源狀態 unknown 不可觸發 fallback"
        depleted_resources = copy.deepcopy(unknown_resources)
        depleted_resources["cli"]["gemini"] = {"status": "exhausted", "remaining": 0}
        depleted_resources["web"]["gemini_web"] = {"bridge_status": "ready"}
        planned = dispatch_plan(pol, "plan", "claude", depleted_resources)
        assert not planned["web"].get("gemini_web") and planned["fallback_reasons"] == [] \
            and planned["cli_degraded"] == ["cli:gemini:exhausted"] and "gemini" not in planned["cli"], \
            "CLI 耗盡不得觸發 Web 備援（Web 降級獨立於 CLI）"
        probed = {"cli": {"codex": {"status": "available"}, "gemini": {"status": "available"},
                          "claude": {"status": "unknown", "reason": "no non-inference probe"}},
                  "web": {"chatgpt": {"bridge_status": "ready"}}}
        for host, peers in (("claude", {"codex", "gemini"}), ("codex", {"claude", "gemini"}), ("agy", {"claude", "codex"})):
            assert set(dispatch_plan(pol, "review", host, probed)["cli"]) == peers, \
                f"宿主對稱：{host} 主代理要派 {peers}（Claude 臂 unknown 派發即探測）"
        assert set(dispatch_plan(pol, "review", "codex", unknown_resources)["cli"]) == {"claude"}, \
            "Codex／Gemini 的 unknown 是探測失敗，照舊不列入計畫"
        depleted_resources["web"]["chatgpt"] = {"bridge_status": "unavailable"}
        planned = dispatch_plan(pol, "plan", "claude", depleted_resources)
        assert planned["web"]["gemini_web"]["commands"] == ["review", "drift_hunt"] \
            and planned["fallback_reasons"] == ["web:chatgpt:unavailable"], planned
        assert check_web_dispatch(pol, "gemini_web", "review+drift_hunt", False, "plan",
                                  resource_observation=depleted_resources), "Gemini adapter 不支援合併命令"
        assert check_web_dispatch(pol, "gemini_web", "review", False, "plan",
                                  resource_observation=depleted_resources) is None, "ChatGPT 不可用允許 Gemini Web review fallback"
        assert check_web_dispatch(pol, "gemini_web", "drift_hunt", False, "plan",
                                  resource_observation=depleted_resources) is None, "ChatGPT 不可用允許 Gemini Web drift fallback"
        unknown_bridge = copy.deepcopy(depleted_resources)
        unknown_bridge["web"]["gemini_web"] = {"bridge_status": "unknown"}
        assert not dispatch_plan(pol, "plan", "claude", unknown_bridge)["web"].get("gemini_web"), \
            "Gemini Web bridge unknown 不可當成 ready 派發"
        disabled_fallback = copy.deepcopy(pol)
        disabled_fallback["council"]["dispatch"]["gemini_web"]["plan"] = "off"
        assert not dispatch_plan(disabled_fallback, "plan", "claude", depleted_resources)["web"].get("gemini_web"), \
            "政策明確 off 優先於資源 fallback"
        paused_resources = copy.deepcopy(depleted_resources)
        paused_resources["hard_pauses"] = ["cli:claude:pause"]
        paused = dispatch_plan(pol, "plan", "claude", paused_resources)
        assert paused["dispatch_status"] == "PAUSE" and not paused["web"] and not paused["cli"], \
            "真正 PAUSE 不得以 Gemini Web fallback 繞過"
        required_policy = copy.deepcopy(pol)
        required_policy["council"]["seats"]["chatgpt"]["required"] = True
        healthy_resources = {"cli": {p: {"status": "available"} for p in CLI_PROVIDERS},
                             "web": {p: {"bridge_status": "ready"} for p in WEB_PROVIDERS}}
        codex_with_tool = dispatch_plan(pol, "ship", "codex", healthy_resources, subagent_available=True)
        assert codex_with_tool["web"]["chatgpt"]["fallback"] == "unknown" and "codex" not in codex_with_tool["cli"]
        assert codex_with_tool["capabilities"]["subagent"]["declared_available"] is True
        assert codex_with_tool["capability_probe_state"] == "PROBE_REQUIRED" and codex_with_tool["actions"][0]["type"] == "HOST_TOOL_PROBE"
        assert dispatch_plan(pol, "ship", "codex", healthy_resources)["web"]["chatgpt"]["fallback"] == "unknown"
        negative_declaration = dispatch_plan(pol, "ship", "claude", healthy_resources, subagent_available=False)
        assert negative_declaration["web"]["chatgpt"]["fallback"] == "absent"
        assert negative_declaration["capability_probe_state"] == "DECLARED_UNAVAILABLE" and not negative_declaration["actions"]
        assert negative_declaration["web"]["chatgpt"]["fallback_note"] == \
            "caller declared host tool unavailable; this fallback is suppressed"
        fresh_available = {"host": "codex", "capability": "subagent", "status": "available"}
        fresh_and_declared_unavailable = dispatch_plan(pol, "ship", "codex", healthy_resources,
                                                       subagent_available=False, capability_receipt=fresh_available)
        assert fresh_and_declared_unavailable["web"]["chatgpt"]["fallback"] == "absent"
        assert fresh_and_declared_unavailable["web"]["chatgpt"]["fallback_note"] == \
            "caller declared host tool unavailable; this fallback is suppressed"
        fresh_unavailable = {"host": "codex", "capability": "subagent", "status": "unavailable"}
        assert dispatch_plan(pol, "ship", "codex", healthy_resources, subagent_available=True,
                             capability_receipt=fresh_unavailable)["web"]["chatgpt"]["fallback"] == "absent", \
            "legacy positive flag must not override a fresh negative host receipt"
        for unverified_host in ("claude", "gemini", "agy"):
            unverified = dispatch_plan(pol, "ship", unverified_host, healthy_resources)
            assert unverified["capability_probe_unverified_host"] and unverified["capability_probe_state"] == "UNVERIFIED"
            assert not unverified["actions"] and unverified["web"]["chatgpt"]["fallback"] == "unknown"
        assert dispatch_plan(pol, "ship", "codex", healthy_resources, subagent_available=True)["capability_probe_state"] == "PROBE_REQUIRED"
        assert not dispatch_plan(pol, "ship", "claude", healthy_resources)["actions"], "unverified hosts must not get an executable probe"
        assert dispatch_plan(required_policy, "ship", "codex", healthy_resources, subagent_available=True)["web"]["chatgpt"]["fallback"] == "absent"
        with tempfile.TemporaryDirectory() as cap_td:
            cap_cwd = Path(cap_td); (cap_cwd / ".rsx").mkdir()
            rid = "r1"
            import sle_recovery
            def recovery_key(action_doc):
                return sle_recovery.digest({"canonical_action": action_doc, "targets": action_doc.get("target_ids"),
                                            "policy_digest": action_doc.get("policy_digest"),
                                            "input_digest": action_doc.get("input_digest")})
            assert capability_path(cap_cwd, rid, "codex") != capability_path(cap_cwd, rid, "gemini"), \
                "capability observations for different hosts must not overwrite one another"
            assert capability_path(cap_cwd, "release.0.9.32", "codex").name == "subagent.json"
            try:
                capability_path(cap_cwd, "..", "codex")
                raise AssertionError("path traversal run-id must be rejected")
            except PolicyError:
                pass
            receipt_root = cap_cwd / ".rsx" / "run" / "recovery" / rid / "receipts"
            receipt_root.mkdir(parents=True)
            receipt_action = {"action_id": "probe-1", "type": "HOST_TOOL_PROBE", "owner": "host-adapter",
                              "host": "codex", "capability": "subagent", "tool": "functions.collaboration.spawn_agent"}
            receipt_action.pop("action_id")
            receipt_action["action_id"] = hashlib.sha256(json.dumps(receipt_action, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            receipt_file = receipt_root / f"{receipt_action['action_id']}.json"
            probe = {"schema": "sle-host-action-receipt/v1", "run_id": rid, "action_id": receipt_action["action_id"],
                     "host": "codex", "capability": "subagent", "tool": "functions.collaboration.spawn_agent",
                     "status": "available", "observed_at_epoch": time.time()}
            receipt_file.write_text(json.dumps(probe), encoding="utf-8")
            receipt_hash = hashlib.sha256(receipt_file.read_bytes()).hexdigest()
            state = {"schema": "sle-recovery/v1", "actions": {recovery_key(receipt_action): {"status": "RECEIPTED",
                     "action": receipt_action, "result": {"receipt_sha256": receipt_hash}}}}
            (receipt_root.parent / "execution-state.json").write_text(json.dumps(state), encoding="utf-8")
            write_capability_receipt(cap_cwd, rid, "codex", "subagent", receipt_file)
            receipt = read_capability_receipt(cap_cwd, "r1", "codex")
            assert receipt["status"] == "available" and receipt["tool"] == "functions.collaboration.spawn_agent"
            assert read_capability_receipt(cap_cwd, "r2", "codex")["status"] == "unknown"
            assert read_capability_receipt(cap_cwd, "r1", "gemini")["status"] == "unknown"
            # 原件仍有效也不能蓋過較新的拒絕。
            rejected = dict(receipt, status="unavailable", observed_at_epoch=time.time())
            capability_path(cap_cwd, rid).write_text(json.dumps(rejected), encoding="utf-8")
            write_capability_receipt(cap_cwd, rid, "codex", "subagent", receipt_file)
            assert read_capability_receipt(cap_cwd, rid, "codex")["status"] == "unavailable"
            saved = json.loads(capability_path(cap_cwd, "r1").read_text(encoding="utf-8"))
            saved["observed_at_epoch"], saved["expires_at_epoch"] = float("nan"), time.time() + 10
            capability_path(cap_cwd, "r1").write_text(json.dumps(saved), encoding="utf-8")
            assert read_capability_receipt(cap_cwd, "r1", "codex")["status"] == "unknown", \
                "non-finite receipt timestamps must not be accepted"
            saved["observed_at_epoch"], saved["expires_at_epoch"] = time.time(), time.time() + 10
            capability_path(cap_cwd, "r1").write_text(json.dumps(saved), encoding="utf-8")
            saved["observed_at_epoch"] -= CAPABILITY_TTL_S + 1
            capability_path(cap_cwd, "r1").write_text(json.dumps(saved), encoding="utf-8")
            assert read_capability_receipt(cap_cwd, "r1", "codex")["status"] == "unknown"
            failed_state = {"schema": "sle-recovery/v1", "actions": {}}
            for n in (1,):
                failed_action = {"type": "HOST_TOOL_PROBE", "host": "codex", "capability": "subagent"}
                failed_state["actions"][recovery_key(failed_action)] = {"status": "RECEIPTED", "action": failed_action,
                    "result": {"status": "failed"}}
            (receipt_root.parent / "execution-state.json").write_text(json.dumps(failed_state), encoding="utf-8")
            assert capability_probe_attempt(cap_cwd, rid, "codex", "subagent") == 2
            assert dispatch_plan(pol, "review", "codex", {"cli": {}, "web": {}}, probe_attempt=2)["actions"][0]["attempt"] == 2
            failed_action = {"type": "HOST_TOOL_PROBE", "host": "codex", "capability": "subagent", "attempt": 2}
            failed_state["actions"][recovery_key(failed_action)] = {"status": "RECEIPTED", "action": failed_action,
                "result": {"status": "failed"}}
            (receipt_root.parent / "execution-state.json").write_text(json.dumps(failed_state), encoding="utf-8")
            assert capability_probe_attempt(cap_cwd, rid, "codex", "subagent") is None
            exhausted = dispatch_plan(pol, "review", "codex", {"cli": {}, "web": {}}, probe_attempt=None)
            assert exhausted["capability_probe_exhausted"] and not exhausted["actions"]
            unresolved_action = {"type": "HOST_TOOL_PROBE", "host": "codex", "capability": "subagent"}
            unresolved_state = {"schema": "sle-recovery/v1", "actions": {recovery_key(unresolved_action): {
                "status": "UNRESOLVED_EXTERNAL_EFFECT", "action": unresolved_action}}}
            (receipt_root.parent / "execution-state.json").write_text(json.dumps(unresolved_state), encoding="utf-8")
            assert capability_probe_attempt(cap_cwd, rid, "codex", "subagent") == "unresolved", \
                "uncertain host-tool calls must not open a parallel probe attempt"
            (receipt_root.parent / "execution-state.json").write_text(json.dumps({
                "schema": "sle-recovery/v1", "actions": {"broken": "not-an-action-record"}}), encoding="utf-8")
            assert capability_probe_attempt(cap_cwd, rid, "codex", "subagent") == "corrupt"
            corrupt_plan = dispatch_plan(pol, "review", "codex", {"cli": {}, "web": {}}, probe_attempt="corrupt")
            assert corrupt_plan["capability_probe_state"] == "CORRUPT" \
                   and not corrupt_plan["capability_probe_exhausted"] and not corrupt_plan["actions"], corrupt_plan
        with tempfile.TemporaryDirectory() as relative_td:
            relative_root = Path(relative_td)
            council = relative_root / ".rsx" / "run" / "council"
            council.mkdir(parents=True)
            (council / "log.codex.jsonl").write_text(json.dumps({
                "policy_run_id": "relative-run", "command": "review", "status": "pause"}) + "\n", encoding="utf-8")
            old_cwd = Path.cwd()
            try:
                os.chdir(relative_root)
                _, pauses = _run_resource_events(".", "relative-run", "review")
                assert "cli:codex:pause" in pauses, "relative cwd must not hide a persisted hard pause"
            finally:
                os.chdir(old_cwd)
        rc, _ = cli("lock", *C, "--run-id", "caprun", "--host", "codex", "--stage", "plan", env=G)
        assert rc == 0, "capability receipt requires a locked run"
        rc, plan_before_probe = cli("dispatch-plan", "--stage", "plan", "--host", "codex", *C, "--run-id", "caprun", env=G)
        probe_action = plan_before_probe["actions"][0]
        cap_root = Path(C[1]) / ".rsx" / "run" / "recovery" / "caprun" / "receipts"
        cap_root.mkdir(parents=True, exist_ok=True)
        probe_file = cap_root / f"{probe_action['action_id']}.json"
        probe_receipt = {"schema": "sle-host-action-receipt/v1", "run_id": "caprun",
                         "action_id": probe_action["action_id"], "host": "codex", "capability": "subagent",
                         "tool": "functions.collaboration.spawn_agent", "status": "available",
                         "observed_at_epoch": time.time()}
        probe_file.write_text(json.dumps(probe_receipt), encoding="utf-8")
        probe_hash = hashlib.sha256(probe_file.read_bytes()).hexdigest()
        probe_state = {"schema": "sle-recovery/v1", "actions": {recovery_key(probe_action): {"status": "RECEIPTED",
                        "action": probe_action, "result": {"receipt_sha256": probe_hash}}}}
        (cap_root.parent / "execution-state.json").write_text(json.dumps(probe_state), encoding="utf-8")
        rc, observed = cli("capability-observe", *C, "--run-id", "caprun", "--host", "codex", "--probe-receipt", str(probe_file), env=G)
        assert rc == 0 and observed["status"] == "available"
        rc, observed_plan = cli("dispatch-plan", "--stage", "plan", "--host", "codex", *C, "--run-id", "caprun", env=G)
        assert rc == 0 and observed_plan["web"]["chatgpt"]["fallback"] == "subagent" and not observed_plan["actions"]
        rc, legacy_lock = cli("lock", *C, "--run-id", "legacy-run", "--host", "codex", "--stage", "plan", env=G)
        assert rc == 0
        rc, legacy_yes = cli("dispatch-plan", "--stage", "plan", "--host", "codex", *C, "--run-id", "legacy-run",
                            "--subagent-available", env=G)
        assert rc == 0 and legacy_yes["web"]["chatgpt"]["fallback"] == "unknown" \
            and legacy_yes["capability_probe_state"] == "PROBE_REQUIRED" and legacy_yes["actions"][0]["type"] == "HOST_TOOL_PROBE"
        rc, legacy_no = cli("dispatch-plan", "--stage", "plan", "--host", "codex", *C, "--run-id", "legacy-run",
                            "--no-subagent-available", env=G)
        assert rc == 0 and legacy_no["web"]["chatgpt"]["fallback"] == "absent" \
            and legacy_no["capability_probe_state"] == "DECLARED_UNAVAILABLE" and not legacy_no["actions"] \
            and legacy_no["web"]["chatgpt"]["fallback_note"] == \
                "caller declared host tool unavailable; this fallback is suppressed"
        muse_policy = copy.deepcopy(required_policy)
        muse_policy["council"]["dispatch"]["chatgpt"]["muse"] = "off"
        assert dispatch_plan(muse_policy, "muse", "claude", healthy_resources)["dispatch_status"] == "normal", \
            "required Web 不得推翻合法的 Muse off 政策"
        unavailable_required_resources = copy.deepcopy(healthy_resources)
        unavailable_required_resources["web"]["chatgpt"] = {"bridge_status": "unavailable"}
        unavailable_required = dispatch_plan(required_policy, "plan", "claude", unavailable_required_resources)
        assert unavailable_required["dispatch_status"] == "PAUSE" and not unavailable_required["web"] \
            and not unavailable_required["cli"] and not unavailable_required["order"] \
            and unavailable_required["off"] == list(PROVIDERS) \
            and "required-seat-unavailable:chatgpt" in unavailable_required["pause_reasons"], \
            "required Web 不可用時必須停止整輪，連健康 CLI 也不得派發"
        direct_resources = copy.deepcopy(unavailable_required_resources)
        direct_resources["policy_run_id"] = "direct-guard"
        assert check_web_dispatch(required_policy, "chatgpt", "review+drift_hunt", False, "plan",
                                  resource_observation=direct_resources, run_id="direct-guard") \
            and check_cli_dispatch(required_policy, "codex", "plan", cwd=str(proj), run_id="direct-guard",
                                   host="claude", resource_observation=direct_resources), \
            "Web 與 CLI 直接入口都必須消費同一 run-bound 必要席位停止決策"
        assert check_web_dispatch(required_policy, "chatgpt", "review+drift_hunt", False, "plan") \
            and check_cli_dispatch(required_policy, "codex", "plan", host="claude"), \
            "缺必要席位即時觀測及 cwd 時直接派發必須拒絕"
        assert check_cli_dispatch(required_policy, "codex", "plan", cwd=str(proj), host="claude",
                                  resource_observation=healthy_resources), \
            "required Web 派發不得缺 policy-run-id"
        gemini_required_policy = copy.deepcopy(pol)
        gemini_required_policy["council"]["seats"]["gemini_web"]["required"] = True
        for stage in ("plan", "ship", "review", "drift_hunt"):
            gemini_required_policy["council"]["dispatch"]["gemini_web"][stage] = "split"
        assert not validate(gemini_required_policy), "Gemini required 測試 fixture 必須符合完整政策驗證"
        for stage in ("plan", "ship", "review", "drift_hunt"):
            for bridge in ("unknown", "unavailable"):
                bad = copy.deepcopy(healthy_resources)
                bad["web"]["gemini_web"] = {"bridge_status": bridge}
                paused_required = dispatch_plan(gemini_required_policy, stage, "claude", bad)
                assert paused_required["dispatch_status"] == "PAUSE" and not paused_required["web"] \
                    and not paused_required["cli"] and not paused_required["order"] \
                    and paused_required["off"] == list(PROVIDERS) \
                    and paused_required["pause_reasons"] == ["required-seat-unavailable:gemini_web"], paused_required
        both_required_policy = copy.deepcopy(gemini_required_policy)
        both_required_policy["council"]["seats"]["chatgpt"]["required"] = True
        both_unavailable = copy.deepcopy(healthy_resources)
        both_unavailable["web"]["chatgpt"] = {"bridge_status": "unknown"}
        both_unavailable["web"]["gemini_web"] = {"bridge_status": "unavailable"}
        both_paused = dispatch_plan(both_required_policy, "ship", "claude", both_unavailable)
        assert both_paused["dispatch_status"] == "PAUSE" and not both_paused["web"] \
            and not both_paused["cli"] and not both_paused["order"] \
            and both_paused["pause_reasons"] == ["required-seat-unavailable:chatgpt", "required-seat-unavailable:gemini_web"], both_paused
        recovered = copy.deepcopy(healthy_resources)
        recovered["cli"]["gemini"] = {"status": "exhausted", "remaining": 0}
        recovered["web"]["gemini_web"] = {"bridge_status": "ready"}
        recovered_plan = dispatch_plan(required_policy, "plan", "claude", recovered)
        assert recovered_plan["dispatch_status"] == "degraded" and recovered_plan["web"].get("chatgpt"), \
            "required Web 健康時不得因另一 CLI 耗盡而誤 PAUSE"
        both_out = {"cli": {"codex": {"status": "exhausted"}, "gemini": {"status": "exhausted"}, "claude": {"status": "unknown"}},
                    "web": {"chatgpt": {"bridge_status": "unknown"}, "gemini_web": {"bridge_status": "ready"}}}
        assert dispatch_plan(pol, "review", "claude", both_out)["dispatch_status"] == "fallback-only", \
            "兩臂明確耗盡：交給降級階梯（子代理＋學校 LLM），不得回 pause-no-eligible-resource"
        half_out = copy.deepcopy(both_out)
        half_out["cli"]["gemini"] = {"status": "unknown"}
        retryable = copy.deepcopy(both_out)
        retryable["cli"]["codex"] = {"status": "available"}
        retryable["recent_cli_failures"] = {"codex": {"status": "transport_fail", "count": 1}}
        assert dispatch_plan(pol, "review", "claude", half_out)["dispatch_status"] == "pause-no-eligible-resource" \
            and dispatch_plan(pol, "review", "claude", retryable)["dispatch_status"] == "pause-no-eligible-resource", \
            "一臂 unknown 或還有重試次數：不是雙臂失效，不得回 fallback-only"
        gemini_off = copy.deepcopy(pol)
        gemini_off["council"]["dispatch"]["gemini"]["review"] = "off"
        assert dispatch_plan(gemini_off, "review", "claude", half_out)["dispatch_status"] == "fallback-only", \
            "政策關掉的臂不算待補，另一臂耗盡就該進降級階梯"
        web_failed = copy.deepcopy(both_out)
        web_failed["web"]["chatgpt"] = {"bridge_status": "ready"}
        web_failed["recent_web_failures"] = {"chatgpt": {"outcome": "UNAVAILABLE", "reason": "handoff"}}
        assert "gemini_web" in dispatch_plan(pol, "review", "claude", web_failed)["web"], \
            "ChatGPT 橋接 ready 但同 run 派發回報渠道不可用：改派 Gemini Web"
        gpt_as_cli_backup = copy.deepcopy(pol)
        gpt_as_cli_backup["council"]["dispatch"]["chatgpt"]["review"] = "fallback"
        failed_once = {"cli": {"codex": {"status": "available"}, "gemini": {"status": "available"}, "claude": {"status": "unknown"}},
                       "web": {"chatgpt": {"bridge_status": "ready"}},
                       "recent_cli_failures": {"codex": {"status": "transport_fail", "count": 2}}}
        assert "chatgpt" in dispatch_plan(gpt_as_cli_backup, "review", "claude", failed_once)["web"] \
            and "chatgpt" not in dispatch_plan(gpt_as_cli_backup, "review", "claude", {**failed_once, "recent_cli_failures": {}})["web"], \
            "自訂成 CLI 備援的 ChatGPT 只看 cli_degraded"
        _lp = copy.deepcopy(pol); _lp["consent"]["cli_fallback"] = "allow"; _lp["council"]["fallback"]["custom_backends"] = []
        assert fallback_ladder(_lp) == ["host-subagent"], "沒配置自訂後端：降級只有宿主子代理，不碰學校 LLM"
        _lp["council"]["fallback"]["custom_backends"] = ["school-agent"]
        assert fallback_ladder(_lp) == ["host-subagent", "school-agent"] and fallback_ladder(_lp, "unavailable") == ["school-agent"]
        # 研究派席按快照重驗；此處只替換觀測，不呼叫模型、額度或網頁服務。
        from unittest.mock import patch
        research = defaults()
        research["consent"]["cli_fallback"] = "allow"
        research["council"]["fallback"]["custom_backends"] = ["school-agent"]
        snapshot = {"policy": research, "sha": "a" * 64}
        observation = {"policy_run_id": "r", "cli": {"claude": {"status": "unknown"},
                       "gemini": {"status": "exhausted"}, "codex": {"status": "available"}}}
        cap = {"status": "unknown"}
        with patch.dict(globals(), resolve=lambda *a, **kw: snapshot,
                        live_resource_observation=lambda *a, **kw: observation,
                        read_capability_receipt=lambda *a: dict(cap)):
            def plan_for(host="codex", rows=()):
                return research_order(proj, "r", host, "muse", rows, 2)
            def denied(order, profile):
                return research_order_problem(order, "codex", "muse", "r", profile)
            first = plan_for()
            assert first["cli"] == ["claude"] and not denied(first, "claude-cli")
            assert denied(first, "codex-cli") and denied(first, "codex-subagent") and denied(first, "school-agent")
            assert plan_for("claude")["cli"] == ["codex"] and set(plan_for("agy")["cli"]) == {"claude", "codex"}
            seen = [{"seat_id": "claude-cli", "event_id": "e"}]
            assert not denied(plan_for(rows=seen), "codex-subagent") and denied(plan_for(rows=seen), "school-agent")
            cap.update(schema="sle-runtime-capability/v1", registry_version=1, run_id="r",
                       host="codex", capability="subagent", source="host-adapter-receipt",
                       tool=RUNTIME_CAPABILITIES["subagent"]["codex"]["tool"], status="unavailable",
                       probe_action_id="a" * 64, probe_receipt_sha256="b" * 64,
                       observed_at_epoch=time.time() - 1, expires_at_epoch=time.time() + 10)
            last = json.loads(json.dumps(plan_for(rows=seen)))
            assert last["school_allowed"] and not denied(last, "school-agent")
            assert denied({**last, "failures": {}}, "school-agent")
            assert denied({**last, "prior": ["e", "f"]}, "school-agent")
            assert denied({**last, "observed_at_epoch": time.time() + 20}, "school-agent")
            assert denied({**last, "run_id": "wrong"}, "school-agent")
            observation["cli"]["gemini"]["status"] = "unknown"
            assert denied(plan_for(rows=seen), "school-agent") and not denied(last, "school-agent")
            observation["cli"]["gemini"]["status"] = "exhausted"
            research["council"]["fallback"]["custom_backends"] = []
            assert denied(plan_for(rows=seen), "school-agent")
        _lp["consent"]["cli_fallback"] = "deny"; assert fallback_ladder(_lp) == [], "沒同意降級：空階梯"
        _bad = copy.deepcopy(pol); _bad["council"]["fallback"]["custom_backends"] = ["cc-sh-random"]; assert validate(_bad), "未知後端名要被拒"
        _nf = copy.deepcopy(pol); _nf["consent"]["cli_fallback"] = "unasked"
        _r = dispatch_plan(_nf, "review", "claude", both_out)
        assert _r["dispatch_status"] == "PAUSE" and _r["pause_reasons"] == ["cli-fallback-consent-required"], "未同意降級：異質臂耗盡時不得自行改派同源／學校 LLM"
        empty_observation = dispatch_plan(pol, "plan", "claude", {})
        assert empty_observation["dispatch_status"] == "pause-no-eligible-resource" \
            and not empty_observation["web"] and not empty_observation["cli"], \
            "明確空觀測必須視為 unknown，不可走無觀測的靜態派發路徑"
        solo = json.loads(json.dumps(pol))
        for _p in PROVIDERS:
            solo["council"]["seats"][_p]["enabled"] = False
        web_unknown = json.loads(json.dumps(pol))
        for _p in CLI_PROVIDERS:
            web_unknown["council"]["seats"][_p]["enabled"] = False
        uncertain = dispatch_plan(web_unknown, "review", "claude", {})
        assert uncertain["dispatch_status"] == "subagent-only" and not uncertain["web"] and any(
            item.startswith("web:") for item in uncertain["resource_unknown"]), "選配網頁未知應揭露，但不阻擋宿主獨立席"
        _cli, _web = probe_scope(solo, "review")
        assert _cli == [] and _web == [], "全部席位關閉：不得啟動任何外部探測"
        _on = copy.deepcopy(pol); _on["consent"]["web_transfer"] = "unasked"; _on["setup"]["confirmed"] = False
        assert probe_scope(_on, "review")[1] == [], "尚未同意網頁傳輸：不探測網頁橋接"
        solo_plan = dispatch_plan(solo, "review", "claude", {})
        assert solo_plan["dispatch_status"] == "subagent-only" and solo_plan["baseline_seat"]["heterogeneous"] is False, \
            "單一訂閱（異質席位全關）：保底同源獨立子代理，必須標非異質、不得暫停"
        assert "baseline_must_probe" not in solo_plan, "子代理是各宿主的基本能力：保底席位不另設探測前置"
        assert dispatch_plan(solo, "muse", "claude", {})["baseline_seat"] is None, "muse 不補單席"
        assert not dispatch_plan(solo, "review", "codex", {})["actions"], "subagent-only 不發探測動作"
        snap = copy.deepcopy(defaults()); snap["git"]["push_review_snapshots"] = False
        for _m in ("ask", "auto"):
            snap["git"]["push"] = _m
            _g = git_check(snap, "push", purpose="snapshot")
            assert _g["allow"] is False and _g["ask_user"] is False, f"快照禁令在 push={_m} 下不可被一次同意繞過"
        _old = copy.deepcopy(defaults()); _old.pop("history"); _old.pop("setup"); _old.pop("governance")
        _lp = proj / ".rsx" / "run" / "policy" / "old-lock.json"; _lp.parent.mkdir(parents=True, exist_ok=True)
        _lp.write_text(json.dumps({"run_id": "old-lock", "policy": _old, "sources": {}, "provenance": {},
                                   "sha": hashlib.sha256(json.dumps(_old, sort_keys=True, ensure_ascii=False).encode()).hexdigest()}), encoding="utf-8")
        assert read_lock(_lp)["policy"]["setup"]["confirmed"] is False, "0.9.733 前建立的鎖升級後仍要能續用"
        assert dispatch_plan(solo, "review", "claude", {}, subagent_available=False)["dispatch_status"] == "pause-no-eligible-resource", \
            "子代理明確不可用：不得偽造席位"
        council_logs = proj / ".rsx" / "run" / "council"
        council_logs.mkdir(parents=True, exist_ok=True)
        (council_logs / "log.gemini.jsonl").write_text(
            json.dumps({"policy_run_id": "same-run", "command": "review", "status": "transport_fail"}) + "\n"
            + json.dumps({"policy_run_id": "old-run", "command": "review", "status": "pause"}) + "\n", encoding="utf-8")
        observed_failure, observed_pause = _run_resource_events(proj, "same-run", "review")
        assert observed_failure.get("gemini", {}).get("status") == "transport_fail" and not observed_pause, \
            "只讀取同 policy run 的 resource failure，不能讓舊 PAUSE 串帳"
        (council_logs / "log.chatgpt.jsonl").write_text(
            json.dumps({"policy_run_id": "old-run", "command": "review", "status": "pause"}) + "\n"
            + json.dumps({"policy_run_id": "same-run", "command": "review", "status": "pause"}) + "\n"
            + json.dumps({"policy_run_id": "same-run", "command": "review", "status": "dispatch_start"}) + "\n",
            encoding="utf-8")
        _, web_pause = _run_resource_events(proj, "same-run", "review")
        assert "web:chatgpt:pause" in web_pause, "Web owner hard pause must guard the same policy run"
        blocked_by_web = dispatch_plan(defaults(), "review", "claude",
                                       {"cli": {}, "web": {}, "hard_pauses": web_pause})
        assert blocked_by_web["dispatch_status"] == "PAUSE" and not blocked_by_web["web"] and not blocked_by_web["cli"], \
            "Web hard pause must stop the policy planner before fallback selection"
        with (council_logs / "log.chatgpt.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"policy_run_id": "same-run", "command": "review", "status": "ok"}) + "\n")
        assert not any(item.startswith("web:chatgpt:") for item in _run_resource_events(proj, "same-run", "review")[1]), \
            "only a same-command Web success may clear that run's hard pause"
        (council_logs / "log.chatgpt.jsonl").write_text("", encoding="utf-8")
        (council_logs / "log.codex.jsonl").write_text(
            json.dumps({"policy_run_id": "same-run", "command": "review", "status": "pause"}) + "\n{" ,
            encoding="utf-8")
        _, torn_tail = _run_resource_events(proj, "same-run", "review")
        assert torn_tail == ["cli:codex:pause"], f"未寫完的最後一行只被略過，先前合法的硬煞車事件仍要生效：{torn_tail}"
        (council_logs / "log.codex.jsonl").write_text(
            "{\n" + json.dumps({"policy_run_id": "same-run", "command": "review", "status": "pause"}) + "\n", encoding="utf-8")
        _, corrupt_pause = _run_resource_events(proj, "same-run", "review")
        assert any(item.startswith("cli:codex:resource_log_unreadable:") for item in corrupt_pause), \
            "中間壞行＝無法確認有無硬煞車，必須 fail-closed"
        (council_logs / "log.codex.jsonl").write_text("{", encoding="utf-8")
        lone_fail, lone_pause = _run_resource_events(proj, "same-run", "review")
        assert "codex" not in lone_fail and not any(p.startswith("cli:codex") for p in lone_pause), \
            "只有一行未寫完的尾行＝尚無事件，不當成壞檔"
        assert check_cli_dispatch(defaults(), "codex", "review", command="drift_hunt"), \
            "review stage must not authorize a drift-hunt command"
        # B03：已換行的壞尾行是「已持久化的損壞」，不是「還在寫」→ fail-closed
        for torn in ("{\n", '{"policy_run_id":"same-run","command":"review","status":"pause"\n'):
            (council_logs / "log.codex.jsonl").write_text(torn, encoding="utf-8")
            _, bad_tail = _run_resource_events(proj, "same-run", "review")
            assert any(p.startswith("cli:codex:resource_log_unreadable:") for p in bad_tail), f"已換行的壞尾行必須 fail-closed：{torn!r}"
        # B04：某 command 的硬煞車不能被同臂「另一個 command」的後續成功抹掉；同 command 後續成功才算解除
        rows = [{"policy_run_id": "same-run", "command": "review", "status": "pause"},
                {"policy_run_id": "same-run", "command": "drift_hunt", "status": "ok"}]
        (council_logs / "log.codex.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        assert "cli:codex:pause" in _run_resource_events(proj, "same-run", "ship")[1], "他 command 的成功不得抹掉 review 的 pause"
        rows.append({"policy_run_id": "same-run", "command": "review", "status": "ok"})
        (council_logs / "log.codex.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        assert not any(p.startswith("cli:codex") for p in _run_resource_events(proj, "same-run", "ship")[1]), "同 command 後續成功解除 pause"
        # R9-B1：PAUSE 只能被「同 command 後續成功」解除；同 command 的失敗或 dispatch_start 都不行
        for later in ({"status": "unavailable"}, {"status": "transport_fail"}, {"status": "dispatch_start"}):
            rows = [{"policy_run_id": "same-run", "command": "review", "status": "pause"},
                    {"policy_run_id": "same-run", "command": "review", **later}]
            (council_logs / "log.codex.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
            assert "cli:codex:pause" in _run_resource_events(proj, "same-run", "review")[1], f"{later} 不得解除 pause"
        # R9-B2：已換行的壞行後面只有空白（沒換行）仍是已持久化的損壞
        (council_logs / "log.codex.jsonl").write_text("{" + chr(10) + " ", encoding="utf-8")
        assert any(p.startswith("cli:codex:resource_log_unreadable:") for p in _run_resource_events(proj, "same-run", "review")[1]), \
            "壞行後接空白不得被當成殘尾"
        # R9-M5：同 run 重試有上限；R9-Minor1：最新失敗按時間不按 command 順序；政策閘門自己的拒絕不算嘗試
        rows = [{"policy_run_id": "same-run", "command": "review", "status": "transport_fail", "ts": "2026-12-01T10:00:02+00:00"},
                {"policy_run_id": "same-run", "command": "drift_hunt", "status": "rate_limit", "ts": "2026-12-01T10:00:01+00:00"},
                {"policy_run_id": "same-run", "command": "review", "status": "unavailable", "phase": "policy_gate", "ts": "2026-12-01T10:00:03+00:00"}]
        (council_logs / "log.codex.jsonl").write_text("".join(json.dumps(r) + chr(10) for r in rows), encoding="utf-8")
        failed, _ = _run_resource_events(proj, "same-run", "ship")
        assert failed["codex"]["count"] == 2 and failed["codex"]["ts"].endswith("10:00:03+00:00"), failed
        # R10-M01：同 command 後續 status=ok 清掉該 command 的失敗；重試計數按 command 分，不跨 command 聚合
        rows.append({"policy_run_id": "same-run", "command": "review", "status": "ok", "ts": "2026-12-01T10:00:04+00:00"})
        (council_logs / "log.codex.jsonl").write_text("".join(json.dumps(r) + chr(10) for r in rows), encoding="utf-8")
        after_ok, _ = _run_resource_events(proj, "same-run", "ship")
        assert set(after_ok["codex"]["by_command"]) == {"drift_hunt"} and after_ok["codex"]["count"] == 1, f"review 成功後只剩 drift_hunt 的失敗：{after_ok}"
        (council_logs / "log.chatgpt.jsonl").write_text(
            json.dumps({"policy_run_id": "same-run", "command": "review+drift_hunt", "status": "pause"}) + "\n",
            encoding="utf-8")
        assert "web:chatgpt:pause" in _run_resource_events(proj, "same-run", "review")[1]
        assert "web:chatgpt:pause" in _run_resource_events(proj, "same-run", "drift_hunt")[1], \
            "a composite Web review+drift_hunt hard pause must guard either individual stage"
        (council_logs / "log.chatgpt.jsonl").write_text("\n".join(json.dumps(r) for r in (
            {"policy_run_id": "same-run", "command": "review", "outcome": "INCOMPLETE", "reason": "abandoned_by_caller"},
            {"policy_run_id": "other-run", "command": "review", "outcome": "UNAVAILABLE"})) + "\n", encoding="utf-8")
        assert _web_dispatch_failures(proj, "same-run") == {}, "呼叫端放棄與他 run 的失敗不算 ChatGPT 渠道不可用"
        with (council_logs / "log.chatgpt.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"policy_run_id": "same-run", "command": "review", "outcome": "UNAVAILABLE", "reason": "handoff"}) + "\n")
        assert _web_dispatch_failures(proj, "same-run")["chatgpt"]["outcome"] == "UNAVAILABLE"
        assert _web_dispatch_failures(proj, "same-run", ["muse"]) == {}, "別的命令的失敗不得觸發本階段補位"
        with (council_logs / "log.chatgpt.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"policy_run_id": "same-run", "command": "review", "outcome": "COMPLETE", "status": "ok"}) + "\n{\"torn")
        assert _web_dispatch_failures(proj, "same-run") == {}, "同命令後續成功清除失敗；未寫完的最後一行被容忍"
        (council_logs / "log.chatgpt.jsonl").write_text(json.dumps(
            {"policy_run_id": "same-run", "command": "review", "outcome": "UNAVAILABLE", "status": "not_sent",
             "reason": "EVIDENCE_CHANGED_BEFORE_SEND"}) + "\n", encoding="utf-8")
        assert _web_dispatch_failures(proj, "same-run") == {}, "not_sent（provider 沒被呼叫）不算渠道不可用"
        (council_logs / "log.chatgpt.jsonl").write_text("", encoding="utf-8")
        # R10-M03：硬煞車優先於重試上限（兩者同時成立要回 pause，不是可補位的 unavailable）
        both = {"cli": {p: {"status": "available"} for p in CLI_PROVIDERS}, "web": {p: {"bridge_status": "ready"} for p in WEB_PROVIDERS},
                "hard_pauses": ["cli:gemini:pause"],
                "recent_cli_failures": {"codex": {"status": "transport_fail", "count": 5, "by_command": {"review": {"count": 5, "status": "transport_fail"}}}}}
        assert check_cli_dispatch(defaults(), "codex", "review", host="claude", resource_observation=both).kind == "pause"
        # R12-M02：planner 也按 command 隔離失敗——ship 階段只有 review 失敗過，codex 仍可派 drift_hunt；兩個都失敗才整臂排除
        part = {"cli": {p: {"status": "available"} for p in CLI_PROVIDERS}, "web": {p: {"bridge_status": "ready"} for p in WEB_PROVIDERS}, "hard_pauses": [],
                "recent_cli_failures": {"codex": {"status": "transport_fail", "count": 1, "by_command": {"review": {"count": 1, "status": "transport_fail"}}}}}
        plan_part = dispatch_plan(defaults(), "ship", "claude", part)
        assert plan_part["cli"].get("codex", {}).get("commands") == ["drift_hunt"], plan_part["cli"]
        flat_order = json.dumps(plan_part["order"])
        assert "cli:codex:review" not in flat_order and "cli:codex:drift_hunt" in flat_order, f"order 也要按 command 過濾（R13-M1）：{plan_part['order']}"
        part["recent_cli_failures"]["codex"]["by_command"]["drift_hunt"] = {"count": 1, "status": "transport_fail"}
        assert "codex" not in dispatch_plan(defaults(), "ship", "claude", part)["cli"], "兩個 command 都失敗過才整臂排除"
        (council_logs / "log.codex.jsonl").unlink()
        # B05／B06：CLI 派發本身——自己的舊失敗不擋有限重試；unknown（如 Claude 無非推論探測）不等於耗盡；exhausted 照拒
        healthy = {"cli": {p: {"status": "available", "remaining": 1.0} for p in CLI_PROVIDERS},
                   "web": {p: {"bridge_status": "ready"} for p in WEB_PROVIDERS}, "recent_cli_failures": {}}
        retry = copy.deepcopy(healthy)
        retry["recent_cli_failures"] = {"codex": {"status": "transport_fail", "command": "review"}}
        assert check_cli_dispatch(defaults(), "codex", "review", host="claude", resource_observation=retry) is None, \
            "同 run 的舊 transport_fail 不得永久封鎖該臂自己的重試"
        unknown_claude = copy.deepcopy(healthy)
        unknown_claude["cli"]["claude"] = {"status": "unknown", "reason": "no non-inference probe"}
        assert check_cli_dispatch(defaults(), "claude", "review", host="codex", resource_observation=unknown_claude) is None, \
            "unknown 不等於耗盡：非 Claude 主駕駛仍可顯式派 Claude 臂"
        exhausted = copy.deepcopy(healthy)
        exhausted["cli"]["codex"] = {"status": "exhausted", "remaining": 0}
        why = check_cli_dispatch(defaults(), "codex", "review", host="claude", resource_observation=exhausted)
        assert why and why.kind == "unavailable", "明確耗盡必須拒絕，且分類為 unavailable（exit 3＋補位）"
        limit = copy.deepcopy(healthy)
        limit["recent_cli_failures"] = {"codex": {"status": "transport_fail", "command": "review", "count": CLI_RETRY_LIMIT}}
        why = check_cli_dispatch(defaults(), "codex", "review", host="claude", resource_observation=limit)
        assert why and why.kind == "unavailable" and "重試上限" in why, "達重試上限不再放行"
        wall = copy.deepcopy(healthy)
        wall["recent_cli_failures"] = {"codex": {"status": "rate_limit", "command": "review", "count": 1}}
        why = check_cli_dispatch(defaults(), "codex", "review", host="claude", resource_observation=wall)
        assert why and why.kind == "unavailable", "額度牆（rate_limit）不得被當成可重試"
        paused = copy.deepcopy(healthy)
        paused["hard_pauses"] = ["cli:gemini:pause"]
        why = check_cli_dispatch(defaults(), "codex", "review", host="claude", resource_observation=paused)
        assert why and why.kind == "pause", "硬煞車分類為 pause"
        req = copy.deepcopy(defaults())
        req["council"]["seats"]["chatgpt"]["required"] = True
        req["council"]["dispatch"]["chatgpt"]["review"] = "split"
        down = copy.deepcopy(healthy)
        down["web"]["chatgpt"] = {"bridge_status": "unavailable"}
        why = check_cli_dispatch(req, "codex", "review", host="claude", run_id="r", resource_observation=down)
        assert why and why.kind == "pause", f"required 席不可用分類為 pause：{why!r}"
        assert getattr(check_cli_dispatch(defaults(), "codex", "review", command="muse", host="claude", resource_observation=healthy), "kind", "usage") == "usage", "用法錯誤分類為 usage（一般 str 即 usage）"
        # B07：合併派發只屬於 plan／ship；review／drift_hunt 設 merged 是無效政策
        for st in ("review", "drift_hunt"):
            bad = copy.deepcopy(defaults())
            bad["council"]["dispatch"]["chatgpt"][st] = "merged"
            assert any("merged 不支援" in e for e in validate(bad)), f"{st}=merged 必須被政策驗證拒絕"
        # B2：observed_at 在探測「完成後」取；慢探測（這裡 1.2 s）不得把新鮮度吃掉
        import council_arms
        import web_seat
        from datetime import datetime as _dt, timedelta as _td, timezone as _tz
        saved_probe = (council_arms._quota_codex, council_arms._quota_agy, web_seat._probe)
        try:
            council_arms._quota_codex = lambda: {"remaining": 1.0}
            council_arms._quota_agy = lambda: (time.sleep(1.2) or {"groups": []})
            web_seat._probe = lambda script: {"status": "ready", "reason": None, "elapsed_ms": 1}
            t0 = _dt.now(_tz.utc)
            slow_obs = live_resource_observation(None, None, "review")
            assert _dt.fromisoformat(slow_obs["observed_at"]) - t0 >= _td(seconds=1.0), "observed_at 不得早於探測完成"
            # 只探測要派的臂：派 Codex 不等 agy（慢探測 1.2 s 不得出現在延遲裡），沒探測的標 unknown/not_probed（不當可用也不當耗盡）
            t1 = time.perf_counter()
            fast_obs = live_resource_observation(None, None, "review", probe_cli=("codex",), probe_web=[])
            assert time.perf_counter() - t1 < 0.8, "只探測 codex 時不得等 agy"
            assert fast_obs["cli"]["codex"]["status"] == "available" and fast_obs["cli"]["gemini"]["status"] == "unknown", fast_obs["cli"]
            assert all(v["bridge_status"] == "unknown" and v["reason"] == "not_probed" for v in fast_obs["web"].values()), fast_obs["web"]
        finally:
            council_arms._quota_codex, council_arms._quota_agy, web_seat._probe = saved_probe
    assert "autopilot" not in migrate_data({"git": {"autopilot": {"commit": "never"}, "commit": "auto"}})["git"], "舊 git.autopilot 鍵應被丟棄且不報未知鍵"
    assert "git" not in migrate_data({"git": {"autopilot": {"commit": "never"}}}), "只剩舊鍵時不得留下空 git"
    print("sle_policy self-check OK")
    return 0


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if argv is None and "--self-check" in sys.argv[1:]:
        return self_check()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["show", "get", "explain", "set", "unset", "restore", "validate", "migrate", "lock",
                                    "dispatch-plan", "capability-observe", "git-check", "wizard", "enforced"])
    ap.add_argument("key", nargs="?")
    ap.add_argument("value", nargs="?")
    ap.add_argument("--cwd")
    ap.add_argument("--scope", default="project", choices=["global", "project"])
    ap.add_argument("--set", dest="sets", action="append", default=[], metavar="KEY=JSON")
    ap.add_argument("--run-id", "--policy-run-id", dest="run_id")
    ap.add_argument("--stage", default="plan")
    ap.add_argument("--host", default=None, choices=["claude", "codex", "gemini", "agy"], help="dispatch-plan 必填：目前主駕駛宿主")
    ap.add_argument("--capability", choices=tuple(RUNTIME_CAPABILITIES), default="subagent")
    ap.add_argument("--probe-receipt", type=Path, help="capability-observe：同 run 已完成的宿主探測 receipt")
    legacy_capability = ap.add_mutually_exclusive_group()
    legacy_capability.add_argument("--subagent-available", dest="subagent_available", action="store_true")
    legacy_capability.add_argument("--no-subagent-available", dest="subagent_available", action="store_false")
    ap.set_defaults(subagent_available=None)
    ap.add_argument("--purpose", default=None, choices=["release", "snapshot"], help="git-check --action push 必填：snapshot＝未放行的審查快照")
    ap.add_argument("--task-id", help="lock：接續時引用首次任務鎖，不以新輪次重設起始時間")
    ap.add_argument("--reuse", action="store_true", help="lock：同一輪重試沿用既有鎖")
    ap.add_argument("--action", default="commit")
    ap.add_argument("--gates-passed", action="store_true")
    a = ap.parse_args(argv)
    out = lambda o: print(json.dumps(o, ensure_ascii=False, indent=1))
    try:
        if a.cmd == "wizard":
            return wizard(a.scope, a.cwd)
        if a.cmd == "enforced":
            out(ENFORCED); return 0
        if a.cmd == "set":
            if not a.key or a.value is None:
                raise PolicyError("set 需要 key 與 JSON 值")
            try:
                val = json.loads(a.value)
            except ValueError:
                val = a.value
            r = _edit(a.scope, a.cwd, lambda d: _set(d, a.key, val))
            if a.key.startswith("council.review.max_rounds") and isinstance(val, int):
                dv = _get(defaults(), a.key) if a.key.count(".") == 3 else None
                if isinstance(dv, int) and val > dv:
                    r["warning"] = f"已寫入但不生效：審查輪數只能調低（隨版預設 {dv}）；加輪只認使用者手簽 grants（policy.md）"
            out(r); return 0
        if a.cmd == "unset":
            if not a.key:
                raise PolicyError("unset 需要 key")
            res = []
            o = _edit(a.scope, a.cwd, lambda d: res.append(_del(d, a.key)))
            o["removed"] = bool(res and res[0]); out(o); return 0
        if a.cmd == "restore":
            p = _scope_path(a.scope, a.cwd)
            prev = _prev_path(p)
            if not prev.is_file():
                raise PolicyError(f"沒有 {prev}，無從還原")
            cur = p.read_text(encoding="utf-8") if p.exists() else "{}"
            try:
                raw_prev = json.loads(prev.read_text(encoding="utf-8"))
            except ValueError as e:
                raise PolicyError(f"{prev} 損壞：{e}")
            if not isinstance(raw_prev, dict):
                raise PolicyError(f"{prev} 頂層必須是物件")
            restored = migrate_data(raw_prev, prev)
            eff: dict = {}
            for name, _, content in layers(a.cwd if a.scope == "project" else None):
                _merge(eff, restored if name == a.scope else content)
            errs = [f"{a.scope} 層：{e}" for e in validate_layer(restored)] + [f"{n} 層：{e}" for n, _, c in layers(a.cwd if a.scope == "project" else None) if n not in ("defaults", a.scope) and c for e in validate_layer(c)] + validate(eff)
            if errs:
                raise PolicyError("拒絕還原，上一版在目前 schema 下無效：" + "；".join(errs))
            tmp = p.with_suffix(".json.tmp")
            _guard_all(p, prev, tmp)
            tmp.write_text(json.dumps(restored, ensure_ascii=False, indent=1), encoding="utf-8"); os.replace(tmp, p)
            prev.write_text(cur, encoding="utf-8")
            out({"restored": str(p)}); return 0
        if a.cmd == "migrate":
            n = []
            if a.cwd:
                _guard_plugin_root(a.cwd)
            for name, path in (("global", global_path()), ("project", project_path(a.cwd) if a.cwd else None)):
                if path and path.is_file():
                    try:
                        raw = json.loads(path.read_text(encoding="utf-8"))
                    except ValueError as e:
                        raise PolicyError(f"{path} 不是 JSON：{e}")
                    if not isinstance(raw, dict):
                        raise PolicyError(f"{path} 頂層必須是物件")
                    new = migrate_data(raw, path)
                    if new != raw:
                        _write_layer(path, new); n.append(str(path))
            out({"migrated": n}); return 0
        if a.cmd == "lock":
            out(lock(a.cwd, a.run_id or "", a.sets, a.reuse, task_id=a.task_id, host=a.host)); return 0
        # git-check 永遠讀即時政策：撤回授權（git.push=never、秘密保護）必須立刻生效，不等下一輪鎖
        r = resolve(a.cwd, a.sets, None if a.cmd == "git-check" else a.run_id)
        if a.cmd == "validate":
            out({"valid": True, "sha": r["sha"], "sources": r.get("sources")}); return 0
        if a.cmd == "show":
            out(r); return 0
        if a.cmd == "get":
            if not a.key:
                raise PolicyError("get 需要 key")
            out(_get(r["policy"], a.key)); return 0
        if a.cmd == "explain":
            if not a.key:
                raise PolicyError("explain 需要 key")
            vals = {} if a.run_id else {n: _get(c, a.key) for n, _, c in layers(a.cwd, a.sets) if _has(c, a.key)}
            out({"key": a.key, "effective": _get(r["policy"], a.key), "from": r["provenance"].get(a.key, "defaults"),
                 "per_layer": vals, "enforced_by": next((v for k, v in ENFORCED.items() if _glob(k, a.key)), "技能照 dispatch-plan／git-check 輸出執行（無程式強制）")}); return 0
        if a.cmd == "dispatch-plan":
            require_dispatch_host(r, a.host)
            policies = dispatch_policies(r["policy"], a.cwd, a.run_id)
            observation = None if os.environ.get("SLE_POLICY_STATIC_RESOURCES") == "1" else web_observation(
                policies, a.cwd, a.run_id, a.stage)
            cap = read_capability_receipt(a.cwd, a.run_id, a.host or "", a.capability)
            if cap and cap.get("status") == "unknown":
                cap = None
            probe_attempt = capability_probe_attempt(a.cwd, a.run_id, a.host or "", a.capability)
            p = dispatch_plan(r["policy"], a.stage, a.host or "", observation, live_policy=policies[-1],
                              subagent_available=a.subagent_available,
                              capability_receipt=cap if a.subagent_available is not False else None,
                              probe_attempt=probe_attempt)
            for action in p.get("actions", []):
                action["target_ids"] = [a.run_id] if a.run_id else []
                action["policy_run_id"] = a.run_id
                action["policy_digest"] = r["sha"]
                action.pop("action_id", None)
                action["action_id"] = hashlib.sha256(json.dumps(action, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            if r["locked"] and (hint := research_continuity_hint(p)):
                p["research_continuity"] = hint
            if r["locked"] and r["policy"]["governance"]["mode"] == "trust" and p["dispatch_status"] != "PAUSE":
                import web_seat_core as web
                root = Path(project_root(a.cwd))
                for provider, failure in (observation or {}).get("recent_web_failures", {}).items():
                    did = failure.get("dispatch_id")
                    if not did:
                        continue
                    try:
                        state = web.read_state(root, did, ValueError, expected_seat=provider)
                        if state.get("policy_run_id") == a.run_id and state["request"].get("stage") == a.stage:
                            recovery = web.research_recovery(root, state)
                            if recovery:
                                p.setdefault("research_recovery", {})[did] = recovery
                    except (OSError, ValueError, TypeError, AttributeError):
                        p.setdefault("research_recovery", {})[did] = {"next": "reconcile_original"}
            p["policy_sha"] = r["sha"]; p["locked"] = r["locked"]
            out(p); return 0
        if a.cmd == "capability-observe":
            if not a.cwd or not a.run_id or not a.host or not a.probe_receipt:
                raise PolicyError("capability-observe 需要 --cwd、--run-id、--host 與 --probe-receipt")
            out(write_capability_receipt(a.cwd, a.run_id, a.host, a.capability, a.probe_receipt)); return 0
        if a.cmd == "git-check":
            g = git_check(r["policy"], a.action, a.gates_passed, a.purpose)
            g["policy_sha"] = r["sha"]
            out(g); return 0 if g["allow"] else 1
    except PolicyError as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False))
        return 2
    except KeyError as e:
        print(json.dumps({"error": f"沒有這個鍵 {e}"}, ensure_ascii=False))
        return 2
    return 0


def _has(d: dict, key: str) -> bool:
    try:
        _get(d, key); return True
    except KeyError:
        return False


def _glob(pat: str, key: str) -> bool:
    import fnmatch
    return fnmatch.fnmatch(key, pat) or key.startswith(pat.rstrip("*").rstrip("."))


if __name__ == "__main__":
    sys.exit(main())
