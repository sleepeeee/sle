#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SLE bounded recovery planner and run-scoped execution journal.

This module reports only actions supported by existing SLE owners. It never
decides seat eligibility or invents retry budgets; those remain policy/ledger
responsibilities.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys

os.environ.setdefault("SLE_INTERNAL_CALL", "1")  # 本模組起的舊入口子行程（wait_council 等）屬內部呼叫
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMA = "sle-recovery/v1"
MAX_OWNER_RETRIES = 3
MAX_ACTION_TIMEOUT_S = 60
REGISTRY_VERSION = 1

# Each registered candidate is surfaced in every closure receipt, including
# candidates whose owner or admission state is unknown.
ACTION_REGISTRY = {
    "READ_WEB_STATUS": {"owner": "chatgpt_seat", "kind": "readonly", "script": "chatgpt_seat.py"},
    "READ_GEMINI_WEB_STATUS": {"owner": "gemini_web_seat", "kind": "readonly", "script": "gemini_web_seat.py"},
    "READ_COUNCIL_STATUS": {"owner": "wait_council", "kind": "readonly", "script": "wait_council.py"},
    "REPLAN_DISPATCH": {"owner": "sle_policy", "kind": "readonly", "script": "sle_policy.py"},
    "HOST_TOOL_PROBE": {"owner": "host-adapter", "kind": "host-tool"},
    "LEDGER_GAP_PLAN": {"owner": "check_goal_ledger", "kind": "readonly", "script": "check_goal_ledger.py"},
    "WEB_COLLECT_REPLAY": {"owner": "chatgpt_seat", "kind": "idempotent-owner-recovery", "script": "chatgpt_seat.py"},
    "GEMINI_WEB_COLLECT_REPLAY": {"owner": "gemini_web_seat", "kind": "idempotent-owner-recovery", "script": "gemini_web_seat.py"},
}


class RecoveryError(Exception):
    pass


class RecoveryBusy(RecoveryError):
    pass


class PolicyLockError(RecoveryError):
    pass


def canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def digest(value) -> str:
    return hashlib.sha256(value if isinstance(value, bytes) else canonical(value)).hexdigest()


def event_identity(row):
    """Use owner IDs when present; legacy rows get a deterministic content identity."""
    return row.get("event_id") or f"legacy:{digest(row)}"


def event_input_digest(event_id, row):
    return digest({"event_id": event_id, "row": row})


@contextmanager
def file_lock(path: Path):
    """Small cross-platform nonblocking OS lock; process death releases it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    locked = False
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError:
                yield False
                return
        else:
            import fcntl
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except OSError:
                yield False
                return
        yield True
    finally:
        if locked:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def atomic_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def project_root(cwd: Path) -> Path:
    import sle_policy
    return sle_policy.project_root(cwd)


def policy_snapshot(cwd: Path, run_id: str | None):
    import sle_policy
    try:
        pol = sle_policy.resolve(cwd, run_id=run_id)
    except sle_policy.PolicyError as exc:
        raise PolicyLockError(f"locked policy unavailable: {exc}") from exc
    return pol, str(pol["sha"])


def locate_event(cwd: Path, event_id: str):
    root = cwd / ".rsx" / "run" / "council"
    matches, malformed = [], []
    if not root.is_dir():
        return None, ["council log directory missing"]
    for path in sorted(root.glob("log*.jsonl")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError) as exc:
            malformed.append(f"{path.name}: {exc}")
            continue
        for i, line in enumerate(lines, 1):
            try:
                if not line.strip():
                    continue
                row = json.loads(line)
                if not isinstance(row, dict):
                    malformed.append(f"{path.name}:{i}: non-object JSON row")
                    continue
            except json.JSONDecodeError:
                malformed.append(f"{path.name}:{i}: malformed JSON")
                continue
            if event_identity(row) == event_id:
                matches.append((path, row))
    unique = {canonical(row): (path, row) for path, row in matches}
    conflicts = [f"event id has {len(unique)} conflicting payloads"] if len(unique) > 1 else []
    return (next(iter(unique.values())) if len(unique) == 1 else None), malformed + conflicts


def locate_dispatch(cwd: Path, dispatch_id: str):
    root = cwd / ".rsx" / "run" / "council"
    if not root.is_dir():
        return None
    for path in sorted(root.glob("log*.jsonl")):
        if path.name in {"log.chatgpt.jsonl", "log.gemini_web.jsonl"}:
            continue
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                if (isinstance(row, dict) and row.get("dispatch_id") == dispatch_id
                        and str(row.get("arm") or row.get("seat") or "").lower() not in {"chatgpt", "chatgpt_web", "gemini_web", "gemini-web"}):
                    return path, row
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
    return None


def policy_run_for_event(cwd: Path, event_id: str):
    """Resolve a terminal Council event to one explicit locked policy run."""
    root = cwd / ".rsx" / "run" / "council"
    if not root.is_dir():
        return None, "Council event log directory is missing"
    matches = {}
    for path in sorted(root.glob("log*.jsonl")):
        try:
            for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if not line.strip():
                    continue
                row = json.loads(line)
                if not isinstance(row, dict) or row.get("event_id") != event_id:
                    continue
                matches[event_id, canonical(row)] = row
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            return None, f"Council event log cannot be reconciled: {path.name}: {exc}"
    runs = {row.get("policy_run_id") for row in matches.values()
            if isinstance(row.get("policy_run_id"), str) and row.get("policy_run_id")}
    if len(matches) == 0:
        return None, "terminal event_id is absent from the named Council logs"
    if len(matches) != 1 or len(runs) != 1 or any(not row.get("policy_run_id") for row in matches.values()):
        return None, "terminal event_id does not have one explicit policy_run_id binding"
    return next(iter(runs)), None


def events_for_run(cwd: Path, run_id: str):
    root = cwd / ".rsx" / "run" / "council"
    rows, errors = [], []
    if not root.is_dir():
        return rows, ["council log directory missing"]
    for path in sorted(root.glob("log*.jsonl")):
        try:
            for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    errors.append(f"{path.name}:{line_no}: malformed JSON")
                    continue
                if not isinstance(row, dict):
                    errors.append(f"{path.name}:{line_no}: non-object JSON row")
                    continue
                if isinstance(row, dict) and (row.get("policy_run_id") == run_id
                                               or (not row.get("policy_run_id") and row.get("change") == run_id)):
                    rows.append((path, row))
        except (OSError, UnicodeError) as exc:
            errors.append(f"{path.name}: {exc}")
    # The master log mirrors arm logs. Deduplicate identical event IDs, but
    # fail closed if the same ID names different evidence.
    by_id = {}
    for path, row in rows:
        event_id = event_identity(row)
        if not row.get("event_id"):
            row = {**row, "event_id": event_id, "legacy_event_id": True}
        payload = canonical(row)
        previous = by_id.get(event_id)
        if previous and previous[0] != payload:
            errors.append(f"event id {event_id} has conflicting payloads")
        else:
            by_id[event_id] = (payload, path, row)
    rows = [(path, row) for _, path, row in by_id.values()]
    return rows, errors


def lifecycle_key(row):
    """Pair owner start/terminal rows despite legacy timestamp and phase differences."""
    arm = str(row.get("arm") or "").lower()
    is_web = arm in {"chatgpt", "chatgpt_web", "gemini_web", "gemini-web"}
    phase = str(row.get("phase") or "independent") if is_web else "cli"
    if is_web and phase == "dispatch":
        phase = "independent"
    return (str(row.get("policy_run_id") or row.get("change") or ""), str(row.get("dispatch_id") or ""),
            str(row.get("component") or row.get("command") or row.get("stage") or ""), phase)


def merged_web_start_closed(rows, start_row):
    command = str(start_row.get("command") or "").replace("-", "_").lower()
    if not {"review", "drift_hunt"}.issubset(command.split("+")):
        return False
    run_id, dispatch_id, _, phase = lifecycle_key(start_row)
    completed = set()
    telemetry = {"dispatch_start", "report60s", "progress", "telemetry", "billing_telemetry", "billing_mode",
                 "live_arm_probe", "arm_selfreport", "watchdog_fired"}
    terminal = {"ok", "ok_partial", "cross_review_ok", "cross_review_failed", "invalid", "incomplete", "weak", "silent",
                "transport_fail", "transport_error", "rate_limit", "rate_limited", "unavailable", "blocked", "caller_error",
                "pause", "orphan_reap_failed", "error"}
    for _, row in rows:
        status = str(row.get("status") or "").lower()
        if status in telemetry or status not in terminal or not row.get("dispatch_id"):
            continue
        row_run, row_dispatch, _, row_phase = lifecycle_key(row)
        if (row_run, row_dispatch, row_phase) != (run_id, dispatch_id, phase):
            continue
        component = str(row.get("component") or row.get("command") or row.get("stage") or "").replace("-", "_").lower()
        completed.update(component.split("+"))
    return {"review", "drift_hunt"}.issubset(completed)


def merged_web_start_observed(rows, start_row):
    """A component event, including NEED_EVIDENCE, supersedes its synthetic merged start row."""
    command = str(start_row.get("command") or "").replace("-", "_").lower()
    if not {"review", "drift_hunt"}.issubset(command.split("+")):
        return False
    run_id, dispatch_id, _, phase = lifecycle_key(start_row)
    telemetry = {"dispatch_start", "report60s", "progress", "telemetry", "billing_telemetry", "billing_mode",
                 "live_arm_probe", "arm_selfreport", "watchdog_fired"}
    for _, row in rows:
        status = str(row.get("status") or "").lower()
        if status in telemetry or not row.get("dispatch_id"):
            continue
        row_run, row_dispatch, _, row_phase = lifecycle_key(row)
        if (row_run, row_dispatch, row_phase) == (run_id, dispatch_id, phase) and row.get("event_id") != start_row.get("event_id"):
            return True
    return False


def classify(row):
    phase = str(row.get("phase") or "").upper()
    try:
        exit_code = int(row.get("exit"))
    except (TypeError, ValueError):
        exit_code = None
    raw_status = str(row.get("status") or "").upper()
    if is_global_hard_block(row) or raw_status in {"BLOCKED", "DENIED"}:
        return "HARD_BLOCK"
    outcome = str(row.get("outcome") or "").upper()
    status = outcome if outcome in {"INVALID", "INCOMPLETE", "WEAK", "OK_PARTIAL", "RETRY_LATER", "COOLDOWN", "RATE_LIMITED",
                                    "TIMEOUT", "TRANSPORT_ERROR", "UNAVAILABLE", "ERROR", "BLOCKED", "PAUSED", "HARD_BLOCK",
                                    "DENIED", "CALLER_ERROR", "BAD_ARGS", "INVALID_ARGUMENT", "PAUSE"} else str(row.get("status") or "").upper()
    if status in {"INVALID", "INCOMPLETE", "WEAK", "OK_PARTIAL"}:
        return "REPLACEABLE" if status == "INVALID" else "LOCAL_UNRECOVERABLE"
    if status in {"RETRY_LATER", "COOLDOWN", "RATE_LIMITED", "RATE_LIMIT"}:
        return "TRANSIENT"
    if status in {"NEED_EVIDENCE", "NEED_FORMAT", "PENDING"}:
        return "TRANSIENT"
    if status == "DISPATCH_START":
        return "TRANSIENT"
    if status in {"TIMEOUT", "TRANSPORT_ERROR", "TRANSPORT_FAIL", "UNAVAILABLE", "ERROR"}:
        return "RETRYABLE"
    if status in {"CALLER_ERROR", "BAD_ARGS", "INVALID_ARGUMENT"}:
        return "CALLER_ERROR"
    if status in {"SILENT", "WEAK", "OK_PARTIAL", "INCOMPLETE", "ORPHAN_REAP_FAILED"}:
        return "LOCAL_UNRECOVERABLE"
    return "UNKNOWN"


def is_global_hard_block(row):
    try:
        exit_code = int(row.get("exit"))
    except (TypeError, ValueError):
        exit_code = None
    status = str(row.get("status") or "").upper()
    phase = str(row.get("phase") or "").upper()
    if exit_code == 8 or phase == "PAUSE" or status in {
            "PAUSE", "PAUSED", "GATE_PAUSED", "HARD_BLOCK", "ORPHAN_REAP_FAILED"}:
        return True
    reason = str(row.get("blocked_reason") or row.get("pause_reason") or "").strip().lower().replace("_", "-")
    return reason in {"authorization-hard-pause", "budget-hard-pause", "policy-gate-pause",
                      "orphan-reap-failed", "required-review-seats-unavailable"} \
           or reason.startswith("required-seat-unavailable:")


def route_closure(row, failure):
    """Keep event-local failure separate from policy-run and Goal closure."""
    if is_global_hard_block(row):
        return {"status": "HARD_PAUSE", "scope": "policy_run", "goal_effect": "UNRESOLVED"}
    if failure == "REPLACEABLE":
        return {"status": "REPLACEMENT_REQUIRED", "scope": "dispatch", "goal_effect": "UNRESOLVED",
                "exhaustive": False}
    if failure == "LOCAL_UNRECOVERABLE":
        return {"status": "LOCAL_UNRECOVERABLE", "scope": "dispatch", "goal_effect": "UNRESOLVED",
                "exhaustive": False}
    if failure == "HARD_BLOCK":
        return {"status": "LOCAL_HARD_BLOCK", "scope": "dispatch", "goal_effect": "UNRESOLVED",
                "exhaustive": False}
    if failure == "CALLER_ERROR":
        return {"status": "CALLER_CORRECTION_REQUIRED", "scope": "invocation", "goal_effect": "UNRESOLVED"}
    if failure in {"TRANSIENT", "RETRYABLE"}:
        return {"status": failure, "scope": "dispatch", "goal_effect": "UNRESOLVED", "exhaustive": False}
    return {"status": "UNKNOWN", "scope": "event", "goal_effect": "UNRESOLVED", "exhaustive": False}


def action(action_type, owner, target_ids, argv, preconditions, policy_digest, input_digest, policy_run_id=None):
    payload = {"type": action_type, "owner": owner, "target_ids": target_ids, "argv": argv,
               "preconditions": preconditions, "policy_digest": policy_digest, "input_digest": input_digest,
               "policy_run_id": policy_run_id}
    if ACTION_REGISTRY.get(action_type, {}).get("kind") == "readonly":
        payload["observation_id"] = uuid.uuid4().hex
    doc = {"schema": "sle-recovery-action/v1", **payload}
    return {"action_id": digest(doc), **doc}


def web_status_next(status_doc, dispatch_id, cwd, policy_digest, input_digest, run_id=None):
    rows = status_doc.get("dispatches", []) if isinstance(status_doc, dict) else []
    matches = [r for r in rows if r.get("dispatch_id") == dispatch_id]
    if len(matches) != 1:
        return {"status": "UNKNOWN", "reason": "Web dispatch missing or ambiguous"}
    row = matches[0]
    state = str(row.get("state") or "")
    if run_id and row.get("run_id") and row["run_id"] != run_id:
        return {"status": "OWNER_RECONCILIATION_REQUIRED", "reason": "Web dispatch belongs to a different run"}
    if state == "pending" and row.get("collect_due") is True:
        return {"status": "COLLECT_DUE", "observed_state": state, "provider": row.get("provider"),
                "reason": "已到原派遣期限，請以原服務、原編號執行 collect。不得重送或以監看代替回收。"}
    if state in {"pending", "need_evidence", "need_format"}:
        return {"status": "IN_PROGRESS", "observed_state": state, "deadline_left_s": row.get("deadline_left_s")}
    finished = state.startswith("finished:")
    if state != "unsettled" and not finished:
        return {"status": "UNKNOWN", "observed_state": state}
    if finished and not row.get("settlement_pending"):
        terminal = str(row.get("terminal_outcome") or state.partition(":")[2]).upper()
        return {"status": "NO_ACTION", "observed_state": state, "terminal_status": terminal,
                **({"research_recovery": row["research_recovery"]} if row.get("research_recovery") else {}),
                "failure_class": classify({"status": terminal})}
    provider = row.get("provider")
    provider_meta = {"chatgpt": ("WEB_COLLECT_REPLAY", "chatgpt_seat", "chatgpt_seat.py"),
                     "gemini_web": ("GEMINI_WEB_COLLECT_REPLAY", "gemini_web_seat", "gemini_web_seat.py")}.get(provider)
    if not provider_meta:
        return {"status": "OWNER_RECONCILIATION_REQUIRED", "observed_state": state,
                "reason": "this Web provider has no registered recovery replay action"}
    if not run_id:
        try:
            import web_seat_core
            owner_state = web_seat_core.read_state(cwd, dispatch_id, RecoveryError,
                                                  expected_seat=provider)
            run_id = owner_state.get("policy_run_id")
        except (OSError, ValueError, RecoveryError):
            run_id = None
    if not isinstance(run_id, str) or not run_id:
        return {"status": "POLICY_RUN_REQUIRED", "observed_state": state,
                "reason": "owner state does not identify the dispatch's locked policy run"}
    if not policy_digest:
        policy_digest = policy_snapshot(cwd, run_id)[1]
    action_type, owner, script = provider_meta
    argv = [sys.executable, str(HERE / script), "collect", "--cwd", str(cwd),
            "--dispatch-id", dispatch_id, "--replay"]
    state_digest = digest({key: row.get(key) for key in ("dispatch_id", "provider", "state", "ack_pending", "send_uncertain",
                                                         "send_state", "replay_available", "settlement_pending", "terminal_outcome")})
    return {"status": "ACTION_AVAILABLE", "action": action(
        action_type, owner, {"dispatch_id": dispatch_id}, argv,
        ["Web owner has a persisted result that can be replayed", "no new review dispatch will be created"],
        policy_digest, state_digest, run_id)}


def web_status_action(cwd: Path, dispatch_id: str, observed, run_id: str | None = None):
    state_path = cwd / ".rsx" / "run" / "council" / "web" / f"{dispatch_id}.json"
    try:
        owner_state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(owner_state, dict) or not isinstance(owner_state.get("request"), dict):
        return None
    if owner_state["request"].get("dispatch_id") != dispatch_id:
        return None
    from web_seat_core import state_owner
    provider = state_owner(owner_state)
    if provider == "gemini_web":
        action_type, owner, script = "READ_GEMINI_WEB_STATUS", "gemini_web_seat", "gemini_web_seat.py"
    elif provider == "chatgpt":
        action_type, owner, script = "READ_WEB_STATUS", "chatgpt_seat", "chatgpt_seat.py"
    else:
        return None
    bound_run_id = run_id or owner_state.get("policy_run_id")
    if not isinstance(bound_run_id, str) or not bound_run_id:
        return None
    return action(action_type, owner, {"dispatch_id": dispatch_id},
                  [sys.executable, str(HERE / script), "status", "--cwd", str(cwd), "--dispatch-id", dispatch_id],
                  ["dispatch id exists in the matching Web owner state"], policy_snapshot(cwd, bound_run_id)[1], digest(observed), bound_run_id)


def unresolved_event_actions(cwd: Path, run_id: str, event_id: str, dispatch_id: str | None):
    """Block replacement planning while an owner action for this event is unsettled."""
    if not run_id:
        return {"status": "UNKNOWN", "actions": [], "reason": "locked policy run is missing"}
    path = state_path(cwd, run_id)
    state = read_execution_state(path)
    if state.get("status") == "STATE_CORRUPT":
        return {"status": "UNKNOWN", "actions": [], "reason": state.get("reason") or "execution journal is corrupt"}
    if state.get("status") == "EMPTY":
        return {"status": "CLEAR", "actions": []}
    try:
        journal = load_execution_journal(path)
    except RecoveryError as exc:
        return {"status": "UNKNOWN", "actions": [], "reason": str(exc)}
    pending = []
    for item in journal["actions"].values():
        action_doc = item.get("action") or {}
        action_type = action_doc.get("type")
        if item.get("status") not in {"INTENT", "RUNNING", "UNRESOLVED_EXTERNAL_EFFECT"}:
            continue
        if action_type not in {"HOST_TOOL_PROBE", "WEB_COLLECT_REPLAY", "GEMINI_WEB_COLLECT_REPLAY"}:
            continue
        targets = action_doc.get("target_ids") or {}
        if (targets.get("event_id") == event_id
                or (dispatch_id and targets.get("dispatch_id") == dispatch_id)):
            pending.append({"action_id": action_doc.get("action_id"), "type": action_type,
                            "status": item.get("status"), "dispatch_id": targets.get("dispatch_id")})
    return {"status": "RECONCILIATION_REQUIRED" if pending else "CLEAR", "actions": pending}


def _replan_stage(cwd, row):
    """Recover the Web policy stage (plan/ship may both use command=review)."""
    seat = row.get("arm")
    if seat not in ("gemini_web", "chatgpt") or not row.get("dispatch_id"):
        return str(row.get("command") or row.get("stage") or "").lower()
    import web_seat_core as web
    stage = web.original_web_stage(cwd, row)
    return str(row.get("stage") or row.get("command") or "").lower() if stage is None else stage


def plan(cwd: Path, event_id: str, run_id: str | None = None, host: str = "codex"):
    cwd = project_root(Path(cwd).resolve())
    pol, pdig = policy_snapshot(cwd, run_id)
    located, errors = locate_event(cwd, event_id)
    if errors:
        row, source_path = {}, None
        failure = "UNKNOWN"
    elif located is None:
        row, source_path = {}, None
        failure = "CALLER_ERROR" if any("matches" in e for e in errors) else "UNKNOWN"
    else:
        source_path, row = located
        failure = classify(row)
    idig = event_input_digest(event_id, row)
    candidates = []
    cmds = []
    target_ids = {"event_id": event_id, "host": host}
    if row.get("dispatch_id"):
        target_ids["dispatch_id"] = row["dispatch_id"]
        seat = str(row.get("arm") or row.get("seat") or "").lower()
        if seat in {"chatgpt", "chatgpt_web"}:
            cmds.append(("READ_WEB_STATUS", "chatgpt_seat", [sys.executable, str(HERE / "chatgpt_seat.py"), "status", "--cwd", str(cwd), "--dispatch-id", str(row["dispatch_id"])], "status is read-only"))
        elif seat in {"gemini_web", "gemini-web"}:
            cmds.append(("READ_GEMINI_WEB_STATUS", "gemini_web_seat", [sys.executable, str(HERE / "gemini_web_seat.py"), "status", "--cwd", str(cwd), "--dispatch-id", str(row["dispatch_id"])], "status is read-only"))
        else:
            cmds.append(("READ_COUNCIL_STATUS", "wait_council", [sys.executable, str(HERE / "wait_council.py"), "--cwd", str(cwd), "--dispatch-id", str(row["dispatch_id"]), "--status-only"], "status-only; does not wait"))
    stage = _replan_stage(cwd, row)
    policy_run_id = str(row.get("policy_run_id") or row.get("run_id") or run_id or "")
    reconciliation = unresolved_event_actions(cwd, policy_run_id, event_id, row.get("dispatch_id"))
    replan_blocked = failure in {"REPLACEABLE", "RETRYABLE"} and reconciliation.get("status") != "CLEAR"
    if (failure in {"REPLACEABLE", "RETRYABLE"} and not replan_blocked
            and stage in {"plan", "review", "ship", "drift_hunt", "muse"} and policy_run_id):
        cmds.append(("REPLAN_DISPATCH", "sle_policy", [sys.executable, str(HERE / "sle_policy.py"),
                     "dispatch-plan", "--cwd", str(cwd), "--stage", stage, "--host", host,
                     "--run-id", policy_run_id], "read-only Policy plan; carries existing fallback and host capability gates"))
    if failure == "REPLACEABLE":
        # Admission/qualification is intentionally delegated to existing policy and host tools.
        candidates.append({"type": "HOST_TOOL_PROBE", "owner": "host-adapter", "eligible": False,
                          "reason": "INVALID 未通過機械驗證。Trust 先依 policy.md 判讀原件。確有未滿足的必要席才依政策補位"})
    for kind, owner, argv, condition in cmds:
        candidates.append({"type": kind, "owner": owner, "eligible": True, "reason": condition,
                           "action": action(kind, owner, target_ids, argv, [condition], pdig, idig, policy_run_id or run_id)})
    for name, meta in ACTION_REGISTRY.items():
        if not any(c["type"] == name for c in candidates):
            candidates.append({"type": name, "owner": meta["owner"], "eligible": False,
                               "reason": {"REPLAN_DISPATCH": "dispatch plan 僅可在取得既有 policy/resource admission 後由宿主重算",
                                          "HOST_TOOL_PROBE": "本程序無法呼叫桌面 host tool；需 adapter 消費 typed action",
                                          "LEDGER_GAP_PLAN": "需 resume 提供唯一 ledger run，僅可執行唯讀 gap-plan",
                                          "WEB_COLLECT_REPLAY": "僅在 Web status 明示 unsettled 且無待確認的人類訊息時才能由 owner replay"}.get(name, "目前無足夠證據可執行")})
    local_closure = ({"status": "RECONCILIATION_REQUIRED", "scope": "dispatch", "goal_effect": "UNRESOLVED",
                      "exhaustive": False, "owner_actions": reconciliation.get("actions", []),
                      "reason": reconciliation.get("reason")}
                     if replan_blocked else route_closure(row, failure))
    available_actions = [c["type"] for c in candidates if c.get("eligible") and c.get("action")]
    receipt = {"registry_version": REGISTRY_VERSION, "candidates": candidates,
               # Lack of an action in this planner is not proof that the system has
               # no legal route: host capability and ledger/direct-seat admission
               # are owned by their respective adapters.
               "closure": ("PROGRESS_AVAILABLE" if "WEB_COLLECT_REPLAY" in available_actions
                                                           or "GEMINI_WEB_COLLECT_REPLAY" in available_actions else
                           "UNKNOWN" if local_closure["status"] in {"REPLACEMENT_REQUIRED", "LOCAL_UNRECOVERABLE",
                                                                    "LOCAL_HARD_BLOCK", "HARD_PAUSE",
                                                                    "RECONCILIATION_REQUIRED"} else
                           "DIAGNOSTICS_AVAILABLE" if any(c.get("eligible") for c in candidates) else "UNKNOWN"),
               "reasons": errors,
               "next_action_types": available_actions,
               "route_closure": local_closure}
    return {"schema": SCHEMA, "operation": "plan", "source": {"event_id": event_id, "path": str(source_path) if source_path else None,
              "row": row}, "failure_class": failure, "route_closure": local_closure,
            "policy_digest": pdig, "input_digest": idig,
            "actions": [c["action"] for c in candidates if c.get("action")], "closure_receipt": receipt}


def resume(cwd: Path, ledger_run: Path, policy_run_ids: list[str] | None = None, host: str = "codex"):
    cwd = project_root(Path(cwd).resolve())
    ledger_path = Path(ledger_run)
    if not ledger_path.is_absolute():
        ledger_path = project_root(cwd) / ".rsx" / "run" / ledger_path
    ledger_path = ledger_path.resolve()
    ledger_id = ledger_path.name
    state_path(cwd, ledger_id)
    policy_run_ids = policy_run_ids or [ledger_id]
    rows, errors = [], []
    event_policy_hints = {}
    for policy_id in policy_run_ids:
        state_path(cwd, policy_id)
        found, bad = events_for_run(cwd, policy_id)
        rows.extend(found)
        for _path, row in found:
            event_policy_hints.setdefault(event_identity(row), set()).add(policy_id)
        errors.extend(bad)
    rows.sort(key=lambda pair: (*lifecycle_key(pair[1]),
                                0 if str(pair[1].get("status") or "").lower() == "dispatch_start" else 1,
                                str(pair[1].get("finished_at") or pair[1].get("ts") or ""),
                                str(pair[1].get("event_id") or "")))
    rows = [(path, row) for path, row in rows if not (
        str(row.get("status") or "").lower() == "dispatch_start" and merged_web_start_observed(rows, row))]
    plans = []
    latest = {}
    for path, row in rows:
        if str(row.get("status") or "").lower() in {"report60s", "arm_selfreport", "billing_telemetry", "billing_mode",
                                                       "live_arm_probe", "telemetry", "progress"}:
            continue
        # A merged Web dispatch can emit independent and cross-review rows under
        # one dispatch id; retain the latest row per run, component and phase.
        # Without a component label, keep each event rather than risk dropping a failure.
        run_key = row.get("policy_run_id") or row.get("change")
        component = row.get("component") or row.get("command") or row.get("stage")
        key = lifecycle_key(row) if run_key and component and row.get("dispatch_id") else (str(row.get("event_id")),)
        latest[key] = (path, row)
    for _path, row in latest.values():
        status = str(row.get("status") or "").lower()
        if status in {"report60s", "arm_selfreport", "billing_telemetry", "billing_mode", "live_arm_probe", "telemetry", "progress"}:
            continue
        if status in {"ok", "cross_review_ok"} and str(row.get("outcome") or "").upper() in {"", "COMPLETE", "OK", "PROCEED"}:
            continue
        event_id = row.get("event_id")
        if event_id:
            policy_id = row.get("policy_run_id")
            if not policy_id:
                hints = event_policy_hints.get(event_identity(row), set())
                policy_id = next(iter(hints)) if len(hints) == 1 else None
            if policy_id:
                plans.append(plan(cwd, str(event_id), str(policy_id), host))
            else:
                message = f"event {event_id} has no unique locked policy run"
                errors.append(message)
                plans.append({"schema": SCHEMA, "operation": "plan", "source": {"event_id": event_id, "row": row},
                              "failure_class": "UNKNOWN", "actions": [],
                              "closure_receipt": {"closure": "UNKNOWN", "reasons": [message]}})
    ledger_command = [sys.executable, str(HERE / "check_goal_ledger.py"), "gap-plan",
                      "--run", str(ledger_path), "--cwd", str(cwd)]
    ledger_bytes = (ledger_path / "ledger.jsonl").read_bytes() if (ledger_path / "ledger.jsonl").is_file() else None
    ledger_policy_run = policy_run_ids[0] if policy_run_ids else None
    _, ledger_policy_digest = policy_snapshot(cwd, ledger_policy_run)
    ledger_gap_action = action("LEDGER_GAP_PLAN", "check_goal_ledger", {"ledger_run": str(ledger_path)},
                               ledger_command, ["read-only owner diagnostic"], ledger_policy_digest,
                               digest(ledger_bytes), ledger_policy_run)
    for event_plan in plans:
        event_plan["ledger_gap_action_id"] = ledger_gap_action["action_id"]
    try:
        import check_goal_ledger
        ledger_gap_plan = check_goal_ledger.gap_plan(ledger_path, cwd)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        ledger_gap_plan = {"schema": "sle-ledger-gap-plan/v1", "status": "UNKNOWN", "closure": "UNKNOWN",
                           "blockers": [str(exc)], "actions": [], "evidence_routes": [], "ledger_mutated": False}
    execution_states = {run: reconcile_execution_state(cwd, run)
                        for run in dict.fromkeys([ledger_id, *policy_run_ids])}
    import sle_policy
    hard_pauses = []
    try:
        for policy_id in policy_run_ids:
            for stage in sle_policy.STAGES:
                _, pauses = sle_policy._run_resource_events(cwd, policy_id, stage)
                hard_pauses.extend(f"{policy_id}:{pause}" for pause in pauses)
    except (OSError, ValueError, KeyError, sle_policy.PolicyError) as exc:
        errors.append(f"run resource scan incomplete: {exc}")
    closure = ("HARD_BLOCKED" if hard_pauses or any(
                   is_global_hard_block(p.get("source", {}).get("row", {})) for p in plans) else
               "PROGRESS_AVAILABLE" if any(p.get("closure_receipt", {}).get("closure") == "PROGRESS_AVAILABLE" for p in plans) else
               "DIAGNOSTICS_AVAILABLE" if any(p.get("actions") for p in plans) else
               "CALLER_CORRECTION_REQUIRED" if plans and all(p.get("failure_class") == "CALLER_ERROR" for p in plans) else "UNKNOWN")
    actions = [a for p in plans for a in p.get("actions", [])]
    actions.append(ledger_gap_action)
    return {"schema": SCHEMA, "operation": "resume", "ledger_run": str(ledger_path),
            "policy_run_ids": policy_run_ids, "host": host,
            "event_plans": plans,
            "route_closures": [{"event_id": p.get("source", {}).get("event_id"),
                                **p.get("route_closure", route_closure(p.get("source", {}).get("row", {}),
                                                                        p.get("failure_class", "UNKNOWN"))),
                                "action_types": [a.get("type") for a in p.get("actions", [])],
                                "ledger_gap_action_id": p.get("ledger_gap_action_id")}
                               for p in plans],
            "ledger_stage_gaps": ledger_gap_plan.get("stage_gaps", []),
            "actions": actions,
            "execution_states": execution_states,
            "hard_pauses": hard_pauses,
            "ledger_gap_action": ledger_gap_action,
            "ledger_gap_plan": ledger_gap_plan,
            "evidence_routes": ledger_gap_plan.get("evidence_routes", []),
            "closure": "UNKNOWN" if errors or any(state.get("status") == "STATE_CORRUPT"
                                                       for state in execution_states.values()) else closure,
            "reasons": errors if errors else ([] if rows else ["no Council events found for run; absence does not prove no legal operation"]) }


def state_path(cwd: Path, run_id: str):
    if (not isinstance(run_id, str) or not run_id or run_id.startswith(".")
            or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for ch in run_id)):
        raise RecoveryError("run-id 必須是安全的路徑識別符")
    return project_root(cwd) / ".rsx" / "run" / "recovery" / run_id / "execution-state.json"


def validate_execution_journal(state):
    valid_statuses = {"INTENT", "RUNNING", "DONE", "OWNER_FAILED", "UNRESOLVED_EXTERNAL_EFFECT",
                      "TRANSIENT", "RETRYABLE", "IN_PROGRESS", "RETRY_EXHAUSTED", "RECEIPTED",
                      "LOCAL_UNRECOVERABLE", "HUMAN_ACK_REQUIRED", "HARD_BLOCK"}
    if (not isinstance(state, dict) or state.get("schema") != SCHEMA or not isinstance(state.get("actions"), dict)
            or any(not isinstance(key, str) or not isinstance(item, dict)
                   or not isinstance(item.get("action"), dict) or not isinstance(item.get("status"), str)
                   or item.get("status") not in valid_statuses
                   or ("result" in item and not isinstance(item["result"], dict))
                   or ("attempt_count" in item and (isinstance(item["attempt_count"], bool)
                       or not isinstance(item["attempt_count"], int) or not 0 <= item["attempt_count"] <= MAX_OWNER_RETRIES))
                   or (item["action"].get("action_id") is not None and not isinstance(item["action"].get("action_id"), str))
                   or (item["action"].get("action_id") is not None
                       and digest({k: v for k, v in item["action"].items() if k != "action_id"}) != item["action"].get("action_id"))
                   or key != digest({"canonical_action": item["action"], "targets": item["action"].get("target_ids"),
                                     "policy_digest": item["action"].get("policy_digest"),
                                     "input_digest": item["action"].get("input_digest")})
                   for key, item in state["actions"].items())):
        raise RecoveryError("execution state schema corrupt")
    return state


def load_execution_journal(path: Path, create: bool = False):
    if not path.exists() and create:
        return {"schema": SCHEMA, "actions": {}}
    try:
        return validate_execution_journal(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RecoveryError(f"execution state unreadable: {exc}") from exc


def read_execution_state(path: Path):
    if not path.exists():
        return {"status": "EMPTY", "pending": [], "unresolved": []}
    try:
        state = load_execution_journal(path)
    except RecoveryError as exc:
        return {"status": "STATE_CORRUPT", "pending": [], "unresolved": [], "reason": str(exc)}
    pending, unresolved = [], []
    for key, item in state["actions"].items():
        row = {"action_key": key, "action_id": (item.get("action") or {}).get("action_id"),
               "type": (item.get("action") or {}).get("type"), "status": item.get("status")}
        if row["status"] in {"INTENT", "RUNNING", "TRANSIENT", "RETRYABLE", "IN_PROGRESS"}:
            pending.append(row)
        elif row["status"] == "UNRESOLVED_EXTERNAL_EFFECT":
            unresolved.append(row)
    return {"status": "READY", "pending": pending, "unresolved": unresolved}


def reconcile_execution_state(cwd: Path, run_id: str):
    """Close only intents that an existing owner can prove completed; never replay uncertain effects."""
    path = state_path(cwd, run_id)
    state_view = read_execution_state(path)
    if state_view.get("status") != "READY":
        return state_view
    try:
        state = load_execution_journal(path)
    except RecoveryError:
        return read_execution_state(path)
    import sle_policy
    reconciled = []
    for key, item in state["actions"].items():
        action_doc = item.get("action") or {}
        action_type = action_doc.get("type")
        target_ids = action_doc.get("target_ids") or {}
        if action_type == "HOST_TOOL_PROBE":
            receipt = path.parent / "receipts" / f"{action_doc.get('action_id')}.json"
            if not receipt.is_file():
                continue
            try:
                if item.get("status") == "RECEIPTED":
                    if _observe_probe(cwd, run_id, receipt, item["result"]) != "unknown":
                        reconciled.append(action_doc["action_id"])
                elif item.get("status") in {"INTENT", "UNRESOLVED_EXTERNAL_EFFECT"}:
                    result = finish_host_action(cwd, run_id, action_doc["action_id"], receipt)
                    if result.get("status") == "RECEIPTED":
                        reconciled.append(action_doc["action_id"])
            except (RecoveryBusy, RecoveryError, OSError, ValueError, KeyError, TypeError):
                continue
            continue
        if item.get("status") not in {"INTENT", "RUNNING", "UNRESOLVED_EXTERNAL_EFFECT"}:
            continue
        if action_type in {"WEB_COLLECT_REPLAY", "GEMINI_WEB_COLLECT_REPLAY"} and target_ids.get("dispatch_id"):
            try:
                observed = watch(cwd, "web", str(target_ids["dispatch_id"]), time.time() + 10, 5,
                                 action_doc.get("policy_run_id"))
            except (OSError, ValueError, KeyError, RecoveryError, RecoveryBusy, sle_policy.PolicyError):
                continue
            if observed.get("status") == "HARD_BLOCK" or observed.get("failure_class") == "HARD_BLOCK":
                try:
                    journal_finish(path, key, "HARD_BLOCK", {"owner_status": observed.get("status"),
                        "failure_class": "HARD_BLOCK", "outcome": observed.get("outcome"),
                        "reason": observed.get("reason") or "waiter reported a hard brake",
                        "dispatch_id": target_ids["dispatch_id"], "observed_at_epoch": time.time()})
                except (RecoveryBusy, RecoveryError, json.JSONDecodeError):
                    pass
                continue
            if observed.get("status") in {"COLLECT_REQUIRED", "COMPLETED", "INVALID", "INCOMPLETE", "TERMINAL"}:
                outcome = execute(cwd, run_id, action_doc)
                if outcome.get("status") == "DONE" or (outcome.get("status") == "REPLAYED"
                                                           and outcome.get("recorded_status") == "DONE"):
                    reconciled.append(action_doc.get("action_id"))
                elif outcome.get("status") not in {"TRANSIENT", "IN_PROGRESS", "RETRY_EXHAUSTED", "UNRESOLVED_EXTERNAL_EFFECT"}:
                    try:
                        journal_finish(path, key, "UNRESOLVED_EXTERNAL_EFFECT", {
                            "owner_status": observed.get("status"), "recovery_status": outcome.get("status"),
                            "reason": outcome.get("reason") or "owner replay could not prove the saved payload",
                            "dispatch_id": target_ids["dispatch_id"], "observed_at_epoch": time.time()})
                    except (RecoveryBusy, RecoveryError, json.JSONDecodeError):
                        pass
    return {**read_execution_state(path), "reconciled_action_ids": reconciled}


def journal_intent(path: Path, action_obj):
    lock = path.with_suffix(".lock")
    with file_lock(lock) as acquired:
        if not acquired:
            raise RecoveryBusy("execution-state lock busy")
        state = load_execution_journal(path, create=True)
        key = digest({"canonical_action": action_obj, "targets": action_obj.get("target_ids"),
                      "policy_digest": action_obj.get("policy_digest"), "input_digest": action_obj.get("input_digest")})
        previous = state["actions"].get(key)
        if previous:
            return key, previous, False
        if action_obj.get("type") == "HOST_TOOL_PROBE":
            host, capability = action_obj.get("host"), action_obj.get("capability")
            if any(isinstance(value.get("action"), dict)
                   and value["action"].get("type") == "HOST_TOOL_PROBE"
                   and value["action"].get("host") == host
                   and value["action"].get("capability") == capability
                   and value.get("status") in {"INTENT", "UNRESOLVED_EXTERNAL_EFFECT"}
                   for value in state["actions"].values()):
                raise RecoveryBusy("a capability probe for this host/capability already has an open intent")
        intent = {"status": "INTENT", "action": action_obj, "updated_at": time.time()}
        state["actions"][key] = intent
        atomic_json(path, state)
        return key, intent, True


def journal_finish(path: Path, key: str, status: str, result):
    with file_lock(path.with_suffix(".lock")) as acquired:
        if not acquired:
            raise RecoveryBusy("execution-state lock busy")
        state = load_execution_journal(path)
        if key not in state["actions"]:
            raise RecoveryError("execution action is missing from journal")
        state["actions"][key].update({"status": status, "result": result, "updated_at": time.time()})
        atomic_json(path, state)


def journal_get(path: Path, key: str):
    """Read one action checkpoint under its owner lock without creating an intent."""
    if not path.exists():
        return None
    with file_lock(path.with_suffix(".lock")) as acquired:
        if not acquired:
            raise RecoveryBusy("execution-state lock busy")
        state = load_execution_journal(path)
        return state["actions"].get(key)


def journal_claim_intent(path: Path, key: str):
    """Atomically give one caller the owner action; a concurrent claimant gets TRANSIENT."""
    with file_lock(path.with_suffix(".lock")) as acquired:
        if not acquired:
            raise RecoveryBusy("execution-state lock busy")
        state = load_execution_journal(path)
        item = state.get("actions", {}).get(key)
        if not isinstance(item, dict):
            return False
        if item.get("status") == "RUNNING":
            raise RecoveryBusy("uncertain owner action requires read-only reconciliation before any retry")
        elif item.get("status") != "INTENT":
            return False
        attempts = int(item.get("attempt_count", 0))
        if attempts >= MAX_OWNER_RETRIES:
            item["status"] = "RETRY_EXHAUSTED"
            atomic_json(path, state)
            return False
        now = time.time()
        item.update({"status": "RUNNING", "attempt_count": attempts + 1,
                     "started_at": now, "updated_at": now})
        atomic_json(path, state)
        return True

def retry_epoch(result):
    value = (result or {}).get("settlement", {}).get("retry_at")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def journal_retry(path: Path, key: str, action_obj):
    """Reopen an owner retry only after cooldown and within a fixed attempt bound."""
    with file_lock(path.with_suffix(".lock")) as acquired:
        if not acquired:
            raise RecoveryBusy("execution-state lock busy")
        state = load_execution_journal(path)
        item = state.get("actions", {}).get(key)
        if not isinstance(item, dict) or item.get("status") not in {"TRANSIENT", "RETRYABLE", "IN_PROGRESS"}:
            return False, item
        attempts = int(item.get("attempt_count", 0))
        if attempts >= MAX_OWNER_RETRIES:
            item["status"] = "RETRY_EXHAUSTED"
            atomic_json(path, state)
            return False, item
        retry_at = retry_epoch(item.get("result"))
        if retry_at is None or retry_at > time.time():
            return False, item
        now = time.time()
        item.update({"status": "RUNNING", "action": action_obj, "attempt_count": attempts + 1,
                     "started_at": now, "updated_at": now})
        atomic_json(path, state)
        return True, item


def collected_result(proc, dispatch_id):
    """Only a matching, structured owner result settles a replay; PENDING is retryable."""
    try:
        doc = json.loads(proc.stdout)
    except (ValueError, TypeError):
        return "OWNER_FAILED", {"reason": "collect replay returned non-JSON output"}
    if not isinstance(doc, dict) or doc.get("dispatch_id") != dispatch_id:
        return "OWNER_FAILED", {"reason": "collect replay result is missing or bound to another dispatch"}
    outcome = str(doc.get("outcome") or "").upper()
    if outcome in {"PENDING", "RETRY_LATER", "COOLDOWN", "RATE_LIMITED", "BUSY", "ACK_PENDING"}:
        retry_at = doc.get("retry_at") or (time.time() + 2)
        return "TRANSIENT", {"owner_outcome": outcome, "retry_at": retry_at, "result": doc}
    if outcome in {"HUMAN_INPUT", "HUMAN_ACK_REQUIRED"}:
        return "HUMAN_ACK_REQUIRED", {"owner_outcome": outcome, "result": doc}
    if outcome == "RESULT_LOST":
        return "LOCAL_UNRECOVERABLE", {"owner_outcome": outcome, "result": doc}
    if outcome not in {"COMPLETE", "NEED_EVIDENCE", "NEED_FORMAT", "INCOMPLETE", "INVALID", "WEAK", "OK_PARTIAL", "UNAVAILABLE"}:
        return "OWNER_FAILED", {"owner_outcome": outcome or "missing", "result": doc}
    return "DONE", {"owner_outcome": outcome, "result": doc}


def saved_web_result(cwd: Path, dispatch_id: str, provider: str):
    """Read an already settled owner result locally; do not re-enter the browser bridge."""
    try:
        import web_seat_core
        state = web_seat_core.read_state(cwd, dispatch_id, RecoveryError, expected_seat=provider)
    except (OSError, ValueError, RecoveryError):
        return None
    if (not isinstance(state.get("request"), dict) or state["request"].get("dispatch_id") != dispatch_id
            or not state.get("finished") or not isinstance(state.get("final"), dict)
            or state.get("log_pending") or state.get("ack_pending")):
        return None
    final = state["final"]
    if provider == "chatgpt" and state.get("last_final") == "cross":
        final = state.get("cross_final")
    if (final.get("dispatch_id") not in {None, dispatch_id}
            or str(final.get("outcome") or "").upper() not in {
            "COMPLETE", "NEED_EVIDENCE", "NEED_FORMAT", "INCOMPLETE", "INVALID", "WEAK", "OK_PARTIAL", "UNAVAILABLE"}):
        return None
    expected_hash = final.get("reply_sha256") or state.get("reply_sha256")
    saved_file = final.get("reply_file") or state.get("reply_file")
    if provider == "chatgpt":
        replies = state.get("replies")
        reply = replies[-1] if isinstance(replies, list) and replies else None
        if not isinstance(reply, dict):
            return None
        expected_hash = reply.get("sha256")
        saved_file = reply.get("saved")
    if (not isinstance(expected_hash, str) or len(expected_hash) != 64 or not isinstance(saved_file, str)
            or not Path(saved_file).is_file()):
        return None
    try:
        actual_hash = hashlib.sha256(Path(saved_file).read_bytes()).hexdigest()
    except OSError:
        return None
    if actual_hash != expected_hash:
        return None
    return {"owner_outcome": str(final["outcome"]).upper(), "result": final, "reply_sha256": expected_hash}


def prepare_host_action(cwd: Path, run_id: str, action_obj):
    if action_obj.get("type") != "HOST_TOOL_PROBE" or action_obj.get("owner") != "host-adapter":
        return {"status": "DENIED", "reason": "only typed host-tool probes may cross this boundary"}
    if not action_obj.get("action_id") or not action_obj.get("tool") or not action_obj.get("host") or not action_obj.get("capability"):
        return {"status": "CALLER_ERROR", "reason": "host probe action must bind id, tool, host and capability"}
    if digest({k: v for k, v in action_obj.items() if k != "action_id"}) != action_obj["action_id"]:
        return {"status": "CALLER_ERROR", "reason": "host probe action id does not match its canonical payload"}
    path = state_path(cwd, run_id)
    key, previous, fresh = journal_intent(path, action_obj)
    if not fresh:
        if previous.get("status") == "INTENT":
            return {"status": "IN_PROGRESS", "action_key": key,
                    "reason": "host action already reserved; reconcile its receipt before another probe"}
        return {"status": "REPLAYED", "action_key": key, "recorded_status": previous.get("status"), "result": previous.get("result")}
    return {"status": "HOST_TOOL_REQUIRED", "action_key": key, "action": action_obj}


def _observe_probe(cwd: Path, run_id: str, receipt_file: Path, result: dict) -> str:
    """正常完成與恢復共用原收據，不用恢復時間延長效期。"""
    import sle_policy
    if result.get("status") not in ("available", "unavailable"):
        return "unknown"
    try:
        probe = json.loads(receipt_file.read_bytes())
        return sle_policy.write_capability_receipt(cwd, run_id, probe["host"], probe["capability"], receipt_file)["status"]
    except (OSError, ValueError, KeyError, TypeError, sle_policy.PolicyError):
        return "unknown"


def finish_host_action(cwd: Path, run_id: str, action_id: str, receipt_file: Path):
    path = state_path(cwd, run_id)
    receipt_file = Path(receipt_file).resolve()
    receipt_dir = path.parent / "receipts"
    if receipt_file.parent != receipt_dir.resolve() or receipt_file.name != f"{action_id}.json":
        return {"status": "CALLER_ERROR", "reason": "receipt must be <run>/receipts/<action_id>.json"}
    try:
        raw = receipt_file.read_bytes()
        receipt = json.loads(raw)
    except (OSError, ValueError):
        return {"status": "CALLER_ERROR", "reason": "host receipt missing or invalid JSON"}
    receipt_sha256 = hashlib.sha256(raw).hexdigest()
    if (not isinstance(receipt, dict) or receipt.get("schema") != "sle-host-action-receipt/v1"
            or receipt.get("action_id") != action_id or receipt.get("run_id") != run_id
            or receipt.get("status") not in {"available", "unavailable", "failed"}
            or not isinstance(receipt.get("observed_at_epoch"), (int, float))):
        return {"status": "CALLER_ERROR", "reason": "host receipt schema, action, run or status mismatch"}
    with file_lock(path.with_suffix(".lock")) as acquired:
        if not acquired:
            return {"status": "TRANSIENT", "reason": "execution-state lock busy"}
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"status": "STATE_CORRUPT", "reason": "persistent action journal is unreadable"}
        if (not isinstance(state, dict) or not isinstance(state.get("actions"), dict)
                or any(not isinstance(value, dict) for value in state["actions"].values())):
            return {"status": "STATE_CORRUPT", "reason": "persistent action journal schema is invalid"}
        matches = [(key, value) for key, value in state.get("actions", {}).items()
                   if isinstance(value.get("action"), dict) and value["action"].get("action_id") == action_id]
        if len(matches) != 1 or matches[0][1].get("status") not in {"INTENT", "UNRESOLVED_EXTERNAL_EFFECT"}:
            return {"status": "CALLER_ERROR", "reason": "no unique open intent for action id"}
        key = matches[0][0]
        action_doc = matches[0][1]["action"]
        if any(receipt.get(k) != action_doc.get(k) for k in ("host", "capability", "tool")):
            return {"status": "CALLER_ERROR", "reason": "receipt host/tool/capability do not match the reserved action"}
        state["actions"][key].update({"status": "RECEIPTED", "result": {"status": receipt["status"],
            "receipt_sha256": receipt_sha256, "receipt_file": str(receipt_file)}, "updated_at": time.time()})
        atomic_json(path, state)
        result = state["actions"][key]["result"]
    capability = _observe_probe(cwd, run_id, receipt_file, result)
    return {"status": "RECEIPTED", "action_key": key, "result": result, "capability": capability,
            "next": "依原鎖重查 dispatch-plan，仍須核對授權及獨立性。" if capability != "unknown" else
                    "能力未確認，依原收據與政策查核，不自動重派。"}


def _execute(cwd: Path, run_id: str, action_obj, timeout: int = 60):
    cwd = project_root(Path(cwd).resolve())
    if action_obj.get("type") == "HOST_TOOL_PROBE":
        try:
            target_ids = action_obj.get("target_ids")
            if not isinstance(target_ids, list) or len(target_ids) != 1:
                return {"status": "CALLER_ERROR", "reason": "host probe target_ids must contain exactly one policy run id"}
            policy_run_id = target_ids[0]
            if policy_run_id != run_id:
                return {"status": "CALLER_ERROR", "reason": "host probe run id must match the policy action target"}
            if action_obj.get("schema") != "sle-recovery-action/v1" or digest({k: v for k, v in action_obj.items() if k != "action_id"}) != action_obj.get("action_id"):
                return {"status": "CALLER_ERROR", "reason": "host probe action schema/hash mismatch"}
            import sle_policy
            if action_obj.get("policy_run_id") != run_id or action_obj.get("target_ids") != [run_id]:
                return {"status": "CALLER_ERROR", "reason": "host probe must be bound to its locked policy run"}
            policy = sle_policy.resolve(cwd, run_id=run_id)
            if not policy.get("locked") or policy.get("sha") != action_obj.get("policy_digest"):
                return {"status": "STALE_POLICY", "reason": "host probe requires the current locked policy snapshot"}
            stage = action_obj.get("stage")
            if stage not in sle_policy.STAGES:
                return {"status": "CALLER_ERROR", "reason": "host probe stage is missing or invalid"}
            _, hard_pauses = sle_policy._run_resource_events(cwd, run_id, stage)
            if hard_pauses:
                return {"status": "HARD_BLOCK", "failure_class": "HARD_BLOCK", "hard_pauses": hard_pauses,
                        "next_steps": [{"argv": [sys.executable, str(HERE / "sle_policy.py"), "show", "--cwd",
                                                    str(cwd), "--run-id", run_id],
                                        "side_effect": False, "reason": "inspect the locked policy and pause source"}]}
            capability = sle_policy.read_capability_receipt(cwd, run_id, action_obj.get("host"), action_obj.get("capability"))
            if capability.get("status") == "unknown":
                capability = None
            expected_plan = sle_policy.dispatch_plan(policy["policy"], stage, action_obj.get("host"),
                capability_receipt=capability,
                probe_attempt=sle_policy.capability_probe_attempt(cwd, run_id, action_obj.get("host"), action_obj.get("capability")))
            expected = next((item.copy() for item in expected_plan.get("actions", [])
                             if item.get("type") == "HOST_TOOL_PROBE"), None)
            if not expected:
                prior = read_execution_state(state_path(cwd, run_id))
                existing = next((item for item in prior.get("pending", []) + prior.get("unresolved", [])
                                 if item.get("action_id") == action_obj.get("action_id")), None)
                if existing:
                    return {"status": "IN_PROGRESS" if existing.get("status") == "INTENT" else "UNRESOLVED_EXTERNAL_EFFECT",
                            "action_id": action_obj["action_id"], "reason": "prior host action has no receipt; reconcile before retry"}
                return {"status": "DENIED", "reason": "current Policy no longer permits a host capability probe"}
            expected.update(target_ids=[run_id], policy_run_id=run_id, policy_digest=policy["sha"])
            expected["action_id"] = digest({k: v for k, v in expected.items() if k != "action_id"})
            if expected != action_obj:
                return {"status": "DENIED", "reason": "host probe action does not match the current Policy admission"}
            expected_tool = sle_policy.RUNTIME_CAPABILITIES.get(action_obj.get("capability"), {}).get(action_obj.get("host"), {}).get("tool")
            if expected_tool != action_obj.get("tool"):
                return {"status": "DENIED", "reason": "host tool is not registered for this host/capability"}
            allowed_attempt = sle_policy.capability_probe_attempt(cwd, run_id, action_obj.get("host"), action_obj.get("capability"))
            if action_obj.get("attempt") != allowed_attempt:
                prior = read_execution_state(state_path(cwd, run_id))
                unresolved = next((item for item in prior.get("unresolved", []) + prior.get("pending", [])
                                   if item.get("action_id") == action_obj.get("action_id")), None)
                if unresolved:
                    return {"status": "IN_PROGRESS" if unresolved.get("status") == "INTENT" else "UNRESOLVED_EXTERNAL_EFFECT",
                            "action_id": action_obj["action_id"], "reason": "prior host action has no receipt; reconcile before retry"}
                return {"status": "DENIED", "reason": "host probe attempt is stale, out of order, or over the two-attempt limit"}
            return prepare_host_action(cwd, run_id, action_obj)
        except RecoveryBusy as exc:
            return {"status": "TRANSIENT", "reason": str(exc)}
        except (json.JSONDecodeError, RecoveryError):
            return {"status": "STATE_CORRUPT", "reason": "persistent action journal is unreadable"}
        except sle_policy.PolicyError as exc:
            return {"status": "CALLER_ERROR", "reason": f"policy rejected host probe: {exc}"}
    if action_obj.get("owner") == "host-adapter":
        return {"status": "DENIED", "reason": "unknown host action type"}
    action_type = action_obj.get("type")
    registry_entry = ACTION_REGISTRY.get(action_type)
    if not registry_entry or "script" not in registry_entry:
        return {"status": "DENIED", "reason": "action type is not in executable owner allowlist"}
    if not action_obj.get("policy_run_id") or action_obj.get("policy_run_id") != run_id:
        return {"status": "CALLER_ERROR", "reason": "action policy run does not match execution-state run"}
    web_replay_types = {"WEB_COLLECT_REPLAY", "GEMINI_WEB_COLLECT_REPLAY"}
    if action_type in {"REPLAN_DISPATCH", "LEDGER_GAP_PLAN", *web_replay_types} and not action_obj.get("policy_run_id"):
        return {"status": "CALLER_ERROR", "reason": "recovery action requires a locked policy run"}
    argv = action_obj.get("argv")
    expected_script = HERE / registry_entry["script"]
    if (action_obj.get("schema") != "sle-recovery-action/v1" or not isinstance(argv, list)
            or digest({k: v for k, v in action_obj.items() if k != "action_id"}) != action_obj.get("action_id")):
        return {"status": "CALLER_ERROR", "reason": "action schema/hash mismatch"}
    if len(argv) < 2 or Path(argv[0]).resolve() != Path(sys.executable).resolve() or Path(argv[1]).resolve() != expected_script.resolve():
        return {"status": "DENIED", "reason": "argv does not match owner allowlist"}
    pol, pdig = policy_snapshot(cwd, action_obj.get("policy_run_id"))
    if action_obj.get("policy_digest") != pdig:
        return {"status": "STALE_POLICY", "reason": "policy digest changed"}
    if action_obj.get("preconditions") is None or not action_obj.get("target_ids"):
        return {"status": "CALLER_ERROR", "reason": "missing preconditions/targets"}
    if action_obj["type"] == "LEDGER_GAP_PLAN":
        ledger_path = Path(action_obj["target_ids"].get("ledger_run", "")).resolve()
        try:
            ledger_path.relative_to((project_root(cwd) / ".rsx" / "run").resolve())
        except ValueError:
            return {"status": "DENIED", "reason": "ledger gap action is outside the project run directory"}
        expected_argv = [sys.executable, str(expected_script), "gap-plan", "--run", str(ledger_path), "--cwd", str(cwd)]
        ledger_file = ledger_path / "ledger.jsonl"
        current_digest = digest(ledger_file.read_bytes() if ledger_file.is_file() else None)
        if action_obj.get("owner") != "check_goal_ledger" or argv != expected_argv:
            return {"status": "DENIED", "reason": "Ledger gap-plan owner/argv mismatch"}
        if action_obj.get("input_digest") != current_digest:
            return {"status": "STALE_INPUT", "reason": "Goal Ledger changed after gap-plan was created"}
        path = state_path(cwd, run_id)
        try:
            key, previous, fresh = journal_intent(path, action_obj)
        except RecoveryBusy as exc:
            return {"status": "TRANSIENT", "reason": str(exc)}
        except (json.JSONDecodeError, RecoveryError):
            return {"status": "STATE_CORRUPT", "reason": "persistent action journal is unreadable"}
        if not fresh:
            if previous.get("status") in {"INTENT", "UNRESOLVED_EXTERNAL_EFFECT"}:
                # This owner operation is read-only and bound to the same ledger digest.
                # Re-running closes a crash window without repeating an external effect.
                fresh = True
            else:
                return {"status": "REPLAYED", "action_key": key, "recorded_status": previous.get("status"),
                        "result": previous.get("result")}
        try:
            proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False, shell=False)
            result = {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}
            if proc.returncode == 0:
                status = "DONE"
            else:
                try:
                    diagnostic = json.loads(proc.stdout)
                except (json.JSONDecodeError, TypeError):
                    diagnostic = None
                if (isinstance(diagnostic, dict) and diagnostic.get("schema") == "sle-ledger-gap-plan/v1"
                        and diagnostic.get("status") in {"PASS", "EXPLORATORY_PASS", "GAPS", "UNKNOWN"}):
                    status = "DONE"
                    result["diagnostic_status"] = diagnostic["status"]
                    result["diagnostic"] = diagnostic
                    result["next_steps"] = [step for step in diagnostic.get("actions", [])
                                            if isinstance(step, dict) and step.get("side_effect") is False
                                            and isinstance(step.get("argv"), list)]
                else:
                    status = "TRANSIENT"
                    result.update(status="OBSERVATION_FAILED", read_only=True, failure_class="TRANSIENT")
            journal_finish(path, key, status, result)
            return {"status": status, "action_key": key, "result": result}
        except subprocess.TimeoutExpired as exc:
            result = {"status": "OBSERVATION_TIMEOUT", "read_only": True, "reason": "ledger gap-plan timed out"}
            journal_finish(path, key, "TRANSIENT", result)
            return {**result, "failure_class": "TRANSIENT", "action_key": key}
        except OSError as exc:
            result = {"status": "OBSERVATION_FAILED", "read_only": True, "reason": str(exc)}
            journal_finish(path, key, "TRANSIENT", result)
            return {**result, "failure_class": "TRANSIENT", "action_key": key}
    if action_obj["type"] in web_replay_types:
        dispatch_id = action_obj["target_ids"].get("dispatch_id")
        owner = registry_entry["owner"]
        expected_argv = [sys.executable, str(expected_script), "collect", "--cwd", str(cwd),
                         "--dispatch-id", str(dispatch_id), "--replay"]
        if action_obj.get("owner") != owner or not dispatch_id or argv != expected_argv:
            return {"status": "DENIED", "reason": "Web collect replay argv/target mismatch"}
        action_id = action_obj.get("action_id")
        if not isinstance(action_id, str) or not re.fullmatch(r"[0-9a-f]{64}", action_id):
            return {"status": "CALLER_ERROR", "reason": "Web collect replay requires a typed action id"}
        owner_payload_digest = digest({k: v for k, v in action_obj.items() if k != "action_id"})
        owner_argv = [*expected_argv, "--recovery-action-id", action_id,
                      "--recovery-action-payload-digest", owner_payload_digest]
        pol, pdig = policy_snapshot(cwd, action_obj.get("policy_run_id"))
        if action_obj.get("policy_digest") != pdig:
            return {"status": "STALE_POLICY", "reason": "policy digest changed"}
        provider = "chatgpt" if action_type == "WEB_COLLECT_REPLAY" else "gemini_web"
        try:
            import web_seat_core
            owner_state = web_seat_core.read_state(cwd, str(dispatch_id), RecoveryError, expected_seat=provider)
        except (OSError, ValueError, RecoveryError):
            return {"status": "STALE_INPUT", "reason": "Web owner state is missing or belongs to another provider"}
        if owner_state.get("policy_run_id") != action_obj.get("policy_run_id"):
            return {"status": "STALE_POLICY", "reason": "Web owner policy run does not match replay action"}
        try:
            import sle_policy
            stage = str(owner_state.get("request", {}).get("stage") or "review")
            _, hard_pauses = sle_policy._run_resource_events(cwd, action_obj.get("policy_run_id"), stage)
        except (sle_policy.PolicyError, KeyError, TypeError, ValueError) as exc:
            return {"status": "CALLER_ERROR", "reason": f"could not revalidate run hard pauses: {exc}"}
        if hard_pauses:
            return {"status": "HARD_BLOCK", "failure_class": "HARD_BLOCK", "hard_pauses": hard_pauses}
        path = state_path(cwd, run_id)
        key = digest({"canonical_action": action_obj, "targets": action_obj.get("target_ids"),
                      "policy_digest": action_obj.get("policy_digest"), "input_digest": action_obj.get("input_digest")})
        try:
            previous = journal_get(path, key)
        except RecoveryBusy as exc:
            return {"status": "TRANSIENT", "reason": str(exc)}
        except (RecoveryError, json.JSONDecodeError):
            return {"status": "STATE_CORRUPT", "reason": "persistent action journal is invalid"}
        owner_actions = owner_state.get("recovery_actions") or {}
        if not isinstance(owner_actions, dict):
            return {"status": "STATE_CORRUPT", "action_key": key,
                    "reason": "Web owner recovery action journal is invalid"}
        owner_record = owner_actions.get(action_id)
        if owner_record:
            if not isinstance(owner_record, dict) or owner_record.get("payload_digest") != owner_payload_digest:
                return {"status": "OWNER_RECONCILIATION_REQUIRED", "action_key": key,
                        "reason": "owner recovery action id is bound to a conflicting payload"}
            if owner_record.get("status") == "SETTLED" and isinstance(owner_record.get("result"), dict):
                if previous and previous.get("status") == "DONE":
                    return {"status": "REPLAYED", "action_key": key, "recorded_status": "DONE",
                            "result": previous.get("result")}
                result = {"returncode": 0,
                          "settlement": {"owner_outcome": owner_record["result"].get("outcome"),
                                         "result": owner_record["result"]},
                          "owner_recovery_action_id": action_id}
                try:
                    if previous is None:
                        key, previous, _ = journal_intent(path, action_obj)
                    journal_finish(path, key, "DONE", result)
                except (RecoveryBusy, RecoveryError, json.JSONDecodeError) as exc:
                    return {"status": "OWNER_RECONCILIATION_REQUIRED", "action_key": key,
                            "reason": f"owner settlement is durable but controller journal could not reconcile: {exc}"}
                return {"status": "DONE", "action_key": key, "result": result}
        fresh = previous is None
        if not fresh and previous.get("status") == "UNRESOLVED_EXTERNAL_EFFECT":
            settlement = saved_web_result(cwd, str(dispatch_id), provider)
            if settlement is not None:
                result = {"returncode": 0, "settlement": settlement}
                try:
                    journal_finish(path, key, "DONE", result)
                except RecoveryBusy as exc:
                    return {"status": "UNRESOLVED_EXTERNAL_EFFECT", "action_key": key,
                            "reason": "owner result is saved; checkpoint lock is busy, reconcile read-only", "owner_result": settlement}
                return {"status": "DONE", "action_key": key, "result": result}
            return {"status": "UNRESOLVED_EXTERNAL_EFFECT", "action_key": key, "result": previous.get("result")}
        if not fresh and previous.get("status") not in {"INTENT", "RUNNING", "TRANSIENT", "RETRYABLE", "IN_PROGRESS"}:
            if previous.get("status") == "UNRESOLVED_EXTERNAL_EFFECT":
                return {"status": "UNRESOLVED_EXTERNAL_EFFECT", "action_key": key, "result": previous.get("result")}
            return {"status": "REPLAYED", "action_key": key, "recorded_status": previous.get("status"),
                    "result": previous.get("result")}
        if owner_record and owner_record.get("status") == "INTENT":
            # The same ID was accepted by this owner; its recovery-only path can only
            # flush local evidence and settle the saved result, so do not require a
            # stale unsettled status row after a crash between flush and receipt.
            current = {"status": "ACTION_AVAILABLE", "action": action_obj}
            fresh = True
        else:
            try:
                probe = subprocess.run([sys.executable, str(expected_script), "status", "--cwd", str(cwd),
                                        "--dispatch-id", str(dispatch_id)], cwd=cwd,
                                       capture_output=True, text=True, timeout=min(timeout, 15), check=False, shell=False)
                status_doc = json.loads(probe.stdout)
                current = web_status_next(status_doc, str(dispatch_id), cwd, pdig,
                                          action_obj.get("input_digest", ""), action_obj.get("policy_run_id"))
            except (OSError, subprocess.TimeoutExpired, ValueError, TypeError):
                return {"status": "UNKNOWN", "reason": "could not revalidate Web collect preconditions"}
        current_action = current.get("action", {})
        current_payload = {k: v for k, v in current_action.items() if k not in {"action_id", "observation_id"}}
        submitted_payload = {k: v for k, v in action_obj.items() if k not in {"action_id", "observation_id"}}
        if current.get("status") != "ACTION_AVAILABLE" or current_payload != submitted_payload:
            if current.get("status") == "IN_PROGRESS" and not fresh and previous.get("status") in {"INTENT", "RUNNING"}:
                started_at = previous.get("started_at")
                if (previous.get("status") == "RUNNING" and isinstance(started_at, (int, float))
                        and started_at > time.time() - 65):
                    return {"status": "IN_PROGRESS", "action_key": key,
                            "reason": "owner action is recent; observing only until its bounded lease expires"}
            elif current.get("status") != "NO_ACTION":
                if not fresh and previous.get("status") in {"INTENT", "RUNNING"}:
                    try:
                        journal_finish(path, key, "UNRESOLVED_EXTERNAL_EFFECT", {
                            "owner_status": current.get("status"),
                            "reason": "recovered intent has no owner action-id proof; replay is forbidden",
                            "dispatch_id": dispatch_id, "observed_at_epoch": time.time()})
                    except RecoveryBusy as exc:
                        return {"status": "UNRESOLVED_EXTERNAL_EFFECT", "action_key": key,
                                "reason": f"recovered owner state needs reconciliation; journal lock is busy: {exc}"}
                    return {"status": "UNRESOLVED_EXTERNAL_EFFECT", "action_key": key}
                return {"status": "STALE_INPUT", "reason": "Web owner state changed before replay"}
        if current.get("status") == "NO_ACTION":
            settlement = saved_web_result(cwd, str(dispatch_id), provider)
            if settlement is not None:
                result = {"returncode": 0, "settlement": settlement}
                try:
                    journal_finish(path, key, "DONE", result)
                except RecoveryBusy as exc:
                    return {"status": "UNRESOLVED_EXTERNAL_EFFECT", "action_key": key,
                            "reason": f"owner is settled but checkpoint lock is busy: {exc}",
                            "owner_result": settlement}
                return {"status": "DONE", "action_key": key, "result": result}
            if not fresh:
                try:
                    journal_finish(path, key, "UNRESOLVED_EXTERNAL_EFFECT", {
                        "owner_status": "NO_ACTION", "reason": "owner is settled but its saved payload is unavailable",
                        "dispatch_id": dispatch_id, "observed_at_epoch": time.time()})
                except RecoveryBusy as exc:
                    return {"status": "UNRESOLVED_EXTERNAL_EFFECT", "action_key": key,
                            "reason": f"owner is settled without readable payload; journal lock is busy: {exc}"}
                return {"status": "UNRESOLVED_EXTERNAL_EFFECT", "action_key": key}
            return {"status": "STALE_INPUT", "reason": "Web owner settled before a replay intent was created"}
        if not fresh and previous.get("status") in {"INTENT", "RUNNING"}:
            if previous.get("status") == "RUNNING":
                started_at = previous.get("started_at")
                if isinstance(started_at, (int, float)) and started_at > time.time() - 65:
                    return {"status": "IN_PROGRESS", "action_key": key,
                            "reason": "owner action is recent; observing only until its bounded lease expires"}
            try:
                journal_finish(path, key, "UNRESOLVED_EXTERNAL_EFFECT", {
                    "owner_status": current.get("status"),
                    "reason": "recovered intent has no owner action-id proof; replay is forbidden",
                    "dispatch_id": dispatch_id, "observed_at_epoch": time.time()})
            except RecoveryBusy as exc:
                return {"status": "UNRESOLVED_EXTERNAL_EFFECT", "action_key": key,
                        "reason": f"owner action outcome is uncertain; journal lock is busy: {exc}"}
            return {"status": "UNRESOLVED_EXTERNAL_EFFECT", "action_key": key}
        if fresh:
            try:
                key, previous, fresh = journal_intent(path, action_obj)
                if not fresh:
                    if previous.get("status") in {"INTENT", "RUNNING"}:
                        if not journal_claim_intent(path, key):
                            return {"status": "RETRY_EXHAUSTED", "action_key": key}
                        fresh = True
                    else:
                        return {"status": "REPLAYED", "action_key": key, "recorded_status": previous.get("status"),
                                "result": previous.get("result")}
                elif not journal_claim_intent(path, key):
                    return {"status": "RETRY_EXHAUSTED", "action_key": key}
            except RecoveryBusy as exc:
                return {"status": "TRANSIENT", "reason": str(exc)}
            except (RecoveryError, json.JSONDecodeError):
                return {"status": "STATE_CORRUPT", "reason": "persistent action journal is invalid"}
        if not fresh:
            if previous.get("status") in {"TRANSIENT", "RETRYABLE", "IN_PROGRESS"}:
                retried, current = journal_retry(path, key, action_obj)
                if not retried:
                    retry_at = retry_epoch((current or {}).get("result"))
                    return {"status": (current or {}).get("status") if (current or {}).get("status") == "RETRY_EXHAUSTED"
                            else "TRANSIENT" if retry_at else "IN_PROGRESS", "action_key": key,
                            "recorded_status": (current or {}).get("status"), "retry_at": retry_at}
                fresh = True
            else:
                return {"status": "UNRESOLVED_EXTERNAL_EFFECT" if previous.get("status") == "UNRESOLVED_EXTERNAL_EFFECT" else "REPLAYED",
                        "action_key": key, "recorded_status": previous.get("status"), "result": previous.get("result")}
        if current.get("status") == "NO_ACTION":
            settlement = saved_web_result(cwd, str(dispatch_id), provider)
            if settlement is not None:
                result = {"returncode": 0, "settlement": settlement}
                try:
                    journal_finish(path, key, "DONE", result)
                except RecoveryBusy as exc:
                    return {"status": "TRANSIENT", "action_key": key, "reason": str(exc)}
                return {"status": "DONE", "action_key": key, "result": result}
        try:
            proc = subprocess.run(owner_argv, cwd=cwd, capture_output=True, text=True, timeout=min(timeout, 60), check=False, shell=False)
            try:
                settled_state = web_seat_core.read_state(cwd, str(dispatch_id), RecoveryError, expected_seat=provider)
            except (OSError, ValueError, RecoveryError):
                return {"status": "UNKNOWN", "action_key": key,
                        "reason": "owner response received but durable owner recovery state is unreadable"}
            settled_record = (settled_state.get("recovery_actions") or {}).get(action_id)
            if (not isinstance(settled_record, dict) or settled_record.get("payload_digest") != owner_payload_digest
                    or settled_record.get("status") != "SETTLED" or not isinstance(settled_record.get("result"), dict)):
                owner_doc = None
                try:
                    owner_doc = json.loads(proc.stdout)
                except (json.JSONDecodeError, TypeError):
                    pass
                if not isinstance(owner_doc, dict):
                    owner_doc = None
                reason = (owner_doc or {}).get("reason") or "owner response is not backed by a matching durable settlement receipt"
                result = {"status": "UNKNOWN", "reason": reason,
                          "owner_recovery_action_id": action_id, "owner_state": settled_record}
                try:
                    journal_finish(path, key, "LOCAL_UNRECOVERABLE", result)
                except (RecoveryBusy, RecoveryError, json.JSONDecodeError):
                    return {"status": "UNKNOWN", "action_key": key, **result}
                return {"status": "LOCAL_UNRECOVERABLE", "action_key": key, **result}
            try:
                owner_doc = json.loads(proc.stdout)
            except (json.JSONDecodeError, TypeError):
                return {"status": "UNKNOWN", "action_key": key,
                        "reason": "owner durable settlement receipt exists but response is not JSON"}
            if not isinstance(owner_doc, dict):
                return {"status": "UNKNOWN", "action_key": key,
                        "reason": "owner durable settlement receipt exists but response is not an object"}
            if (owner_doc.get("recovery_action_id") != action_id
                    or {k: v for k, v in owner_doc.items() if k != "recovered"} !=
                    {k: v for k, v in settled_record["result"].items() if k != "recovered"}):
                return {"status": "UNKNOWN", "action_key": key,
                        "reason": "owner response conflicts with its durable settlement receipt"}
            result = {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}
            status, settlement = collected_result(proc, str(dispatch_id))
            if settlement.get("result", {}).get("recovery_action_id") != action_id:
                return {"status": "UNKNOWN", "action_key": key,
                        "reason": "owner response recovery action id does not match the typed action"}
            result["settlement"] = settlement
            try:
                journal_finish(path, key, status, result)
            except RecoveryBusy:
                return {"status": "UNRESOLVED_EXTERNAL_EFFECT", "action_key": key,
                        "reason": "owner returned; checkpoint lock is busy, reconcile from Web owner state",
                        "owner_result": result}
            return {"status": status, "action_key": key, "result": result}
        except (OSError, subprocess.TimeoutExpired) as exc:
            try:
                journal_finish(path, key, "UNRESOLVED_EXTERNAL_EFFECT", {
                    "reason": str(exc), "effect_uncertain": True, "dispatch_id": dispatch_id,
                    "owner_action_id": action_id, "observed_at_epoch": time.time()})
            except (RecoveryBusy, RecoveryError, json.JSONDecodeError):
                pass
            return {"status": "UNRESOLVED_EXTERNAL_EFFECT", "failure_class": "UNKNOWN", "action_key": key,
                    "reason": "Web owner replay may have persisted its result; reconcile owner state before any replacement"}
    if action_obj.get("type") in {"READ_WEB_STATUS", "READ_GEMINI_WEB_STATUS", "READ_COUNCIL_STATUS"} and not action_obj.get("target_ids", {}).get("event_id"):
        dispatch_id = action_obj.get("target_ids", {}).get("dispatch_id")
        if not dispatch_id:
            return {"status": "CALLER_ERROR", "reason": "status action requires a dispatch_id"}
        if not action_obj.get("policy_run_id") or action_obj.get("policy_run_id") != run_id:
            return {"status": "CALLER_ERROR", "reason": "status action requires its matching locked policy run"}
        if action_obj.get("type") == "READ_COUNCIL_STATUS":
            expected_argv = [sys.executable, str(HERE / "wait_council.py"), "--cwd", str(cwd),
                             "--dispatch-id", str(dispatch_id), "--status-only"]
            if action_obj.get("owner") != "wait_council" or action_obj.get("argv") != expected_argv:
                return {"status": "DENIED", "reason": "Council status owner/argv mismatch"}
        else:
            expected_action = web_status_action(cwd, str(dispatch_id), {}, action_obj.get("policy_run_id"))
            if not expected_action or expected_action.get("type") != action_obj.get("type"):
                return {"status": "STALE_INPUT", "reason": "Web owner state missing or provider changed"}
            expected_argv = expected_action.get("argv")
        pol, pdig = policy_snapshot(cwd, action_obj.get("policy_run_id"))
        if action_obj.get("policy_digest") != pdig or action_obj.get("argv") != expected_argv:
            return {"status": "STALE_POLICY" if action_obj.get("policy_digest") != pdig else "DENIED",
                    "reason": "Web status policy or owner argv changed"}
        path = state_path(cwd, run_id)
        try:
            key, previous, fresh = journal_intent(path, action_obj)
        except RecoveryBusy as exc:
            return {"status": "TRANSIENT", "reason": str(exc)}
        except (json.JSONDecodeError, RecoveryError):
            return {"status": "STATE_CORRUPT", "reason": "persistent action journal is unreadable"}
        if not fresh:
            if previous.get("status") == "INTENT":
                fresh = True  # read-only status owners are safe to rerun after a crash
            else:
                return {"status": "REPLAYED", "action_key": key, "result": previous.get("result")}
        try:
            proc = subprocess.run(action_obj["argv"], cwd=cwd, capture_output=True, text=True,
                                  timeout=timeout, check=False, shell=False)
            result = {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}
            journal_finish(path, key, "DONE" if proc.returncode == 0 else "OWNER_FAILED", result)
            return {"status": "DONE" if proc.returncode == 0 else "OWNER_FAILED", "action_key": key, "result": result}
        except subprocess.TimeoutExpired as exc:
            result = {"status": "OBSERVATION_TIMEOUT", "read_only": True, "reason": "status-only owner timed out"}
            journal_finish(path, key, "TRANSIENT", result)
            return {**result, "failure_class": "TRANSIENT", "action_key": key}
        except OSError as exc:
            result = {"status": "OBSERVATION_FAILED", "read_only": True, "reason": str(exc)}
            journal_finish(path, key, "TRANSIENT", result)
            return {**result, "failure_class": "TRANSIENT", "action_key": key}
    event_id = action_obj["target_ids"].get("event_id")
    if not event_id:
        return {"status": "CALLER_ERROR", "reason": "source event cause is required"}
    located, _ = locate_event(cwd, event_id)
    if located is None:
        return {"status": "STALE_INPUT", "reason": "source event is missing or ambiguous"}
    source_path, source_row = located
    current_input_digest = event_input_digest(event_id, source_row)
    if action_obj.get("input_digest") != current_input_digest:
        return {"status": "STALE_INPUT", "reason": "source event changed"}
    dispatch_id = str(source_row.get("dispatch_id") or "")
    if action_obj["type"] == "READ_WEB_STATUS":
        expected_argv = [sys.executable, str(expected_script), "status", "--cwd", str(cwd), "--dispatch-id", dispatch_id]
        if action_obj.get("owner") != "chatgpt_seat" or action_obj["target_ids"].get("dispatch_id") != dispatch_id or argv != expected_argv:
            return {"status": "DENIED", "reason": "Web status argv/target mismatch"}
        if str(source_row.get("arm") or "").lower() not in {"chatgpt", "chatgpt_web"}:
            return {"status": "DENIED", "reason": "ChatGPT Web status owner does not match source provider"}
    elif action_obj["type"] == "READ_GEMINI_WEB_STATUS":
        expected_argv = [sys.executable, str(expected_script), "status", "--cwd", str(cwd), "--dispatch-id", dispatch_id]
        if (action_obj.get("owner") != "gemini_web_seat" or action_obj["target_ids"].get("dispatch_id") != dispatch_id
                or argv != expected_argv or str(source_row.get("arm") or "").lower() not in {"gemini_web", "gemini-web"}):
            return {"status": "DENIED", "reason": "Gemini Web status owner/target mismatch"}
    elif action_obj["type"] == "READ_COUNCIL_STATUS":
        expected_argv = [sys.executable, str(expected_script), "--cwd", str(cwd), "--dispatch-id", dispatch_id, "--status-only"]
        if action_obj.get("owner") != "wait_council" or action_obj["target_ids"].get("dispatch_id") != dispatch_id or argv != expected_argv:
            return {"status": "DENIED", "reason": "Council status argv/target mismatch"}
    else:
        stage = _replan_stage(cwd, source_row)
        if stage not in {"plan", "review", "ship", "drift_hunt", "muse"} or action_obj.get("owner") != "sle_policy":
            return {"status": "DENIED", "reason": "Policy replan stage/owner mismatch"}
        expected_argv = [sys.executable, str(expected_script), "dispatch-plan", "--cwd", str(cwd),
                         "--stage", stage, "--host", str(action_obj["target_ids"].get("host") or ""),
                         "--run-id", str(action_obj.get("policy_run_id") or "")]
        if argv != expected_argv:
            return {"status": "DENIED", "reason": "Policy replan argv mismatch"}
    path = state_path(cwd, run_id)
    try:
        key, previous, fresh = journal_intent(path, action_obj)
    except RecoveryBusy as exc:
        return {"status": "TRANSIENT", "reason": str(exc)}
    except (json.JSONDecodeError, RecoveryError):
        return {"status": "STATE_CORRUPT", "reason": "persistent action journal is unreadable; no owner call made"}
    if not fresh:
        status = previous.get("status")
        if status == "INTENT":
            if ACTION_REGISTRY.get(action_obj.get("type"), {}).get("kind") == "readonly":
                fresh = True
            else:
                return {"status": "UNRESOLVED_EXTERNAL_EFFECT", "action_key": key,
                        "reason": "an external-effect intent has no final receipt"}
        else:
            return {"status": "REPLAYED", "action_key": key, "recorded_status": status, "result": previous.get("result")}
    try:
        proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False, shell=False)
        result = {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}
        if action_obj["type"] == "READ_WEB_STATUS" and proc.returncode == 0:
            try:
                status_doc = json.loads(proc.stdout)
                nxt = web_status_next(status_doc, str(action_obj["target_ids"].get("dispatch_id", "")), cwd,
                                      pdig, action_obj["input_digest"], action_obj.get("policy_run_id"))
                result["recovery"] = nxt
            except (ValueError, TypeError):
                result["recovery"] = {"status": "UNKNOWN", "reason": "Web status response is not valid JSON"}
        elif action_obj["type"] == "READ_GEMINI_WEB_STATUS" and proc.returncode == 0:
            try:
                status_doc = json.loads(proc.stdout)
                result["recovery"] = web_status_next(status_doc,
                    str(action_obj["target_ids"].get("dispatch_id", "")), cwd,
                    pdig, action_obj["input_digest"], action_obj.get("policy_run_id"))
            except (ValueError, TypeError):
                result["recovery"] = {"status": "UNKNOWN", "reason": "Gemini Web status response is not valid JSON"}
        if proc.returncode == 0:
            journal_finish(path, key, "DONE", result)
            return {"status": "DONE", "action_key": key, "result": result}
        journal_finish(path, key, "TRANSIENT", {**result, "read_only": True})
        return {"status": "OBSERVATION_FAILED", "failure_class": "TRANSIENT", "action_key": key, "result": result}
    except subprocess.TimeoutExpired as exc:
        result = {"status": "OBSERVATION_TIMEOUT", "read_only": True,
                  "stdout": str(exc.stdout or ""), "stderr": str(exc.stderr or "")}
        journal_finish(path, key, "TRANSIENT", result)
        return {**result, "failure_class": "TRANSIENT", "action_key": key}
    except OSError as exc:
        if ACTION_REGISTRY.get(action_obj.get("type"), {}).get("kind") == "readonly":
            result = {"status": "OBSERVATION_FAILED", "read_only": True, "reason": str(exc)}
            journal_finish(path, key, "TRANSIENT", result)
            return {**result, "failure_class": "TRANSIENT", "action_key": key}
        journal_finish(path, key, "UNRESOLVED_EXTERNAL_EFFECT", {"reason": str(exc)})
        return {"status": "UNRESOLVED_EXTERNAL_EFFECT", "action_key": key}


def execute(cwd: Path, run_id: str, action_obj, timeout: int = 60):
    """Keep expected journal and policy failures machine-readable at the public boundary."""
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        return {"status": "CALLER_ERROR", "failure_class": "CALLER_ERROR",
                "reason": "recovery action timeout must be a positive integer"}
    try:
        return _execute(cwd, run_id, action_obj, min(timeout, MAX_ACTION_TIMEOUT_S))
    except RecoveryBusy as exc:
        return {"status": "TRANSIENT", "failure_class": "TRANSIENT", "reason": str(exc),
                "retry_after_seconds": 2, "retry_action": action_obj}
    except PolicyLockError as exc:
        return {"status": "CALLER_ERROR", "failure_class": "CALLER_ERROR", "reason": str(exc)}
    except (RecoveryError, json.JSONDecodeError) as exc:
        return {"status": "STATE_CORRUPT", "failure_class": "LOCAL_UNRECOVERABLE", "reason": str(exc)}
    except Exception as exc:
        try:
            import sle_policy
            if isinstance(exc, sle_policy.PolicyError):
                return {"status": "CALLER_ERROR", "failure_class": "CALLER_ERROR", "reason": str(exc)}
        except (ImportError, AttributeError):
            pass
        raise


def watch(cwd: Path, target_type: str, target_id: str, deadline: float, timeout: float, run_id: str | None = None):
    cwd = project_root(Path(cwd).resolve())
    if deadline <= time.time():
        return {"schema": SCHEMA, "operation": "watch", "status": "DEADLINE_EXPIRED", "target_id": target_id}
    if timeout <= 0:
        return {"schema": SCHEMA, "operation": "watch", "status": "CALLER_ERROR", "reason": "probe timeout must be positive"}
    if target_type == "council":
        argv = [sys.executable, str(HERE / "wait_council.py"), "--cwd", str(cwd), "--dispatch-id", target_id, "--status-only"]
    elif target_type == "web":
        # Resolve the provider from its persisted state before choosing a read-only owner.
        provider_action = web_status_action(cwd, target_id, {}, run_id)
        if not provider_action:
            return {"schema": SCHEMA, "operation": "watch", "status": "UNKNOWN", "target_id": target_id,
                    "reason": "Web dispatch owner is missing or unknown"}
        argv = provider_action["argv"]
        run_id = run_id or provider_action.get("policy_run_id")
        if not run_id:
            return {"schema": SCHEMA, "operation": "watch", "status": "UNKNOWN", "target_id": target_id,
                    "reason": "Web owner state does not identify a locked policy run"}
    else:
        return {"schema": SCHEMA, "operation": "watch", "status": "CALLER_ERROR", "reason": "target type must be council or web"}
    remaining = deadline - time.time()
    probe_timeout = min(timeout, remaining)
    try:
        proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=probe_timeout, check=False, shell=False)
        result = {"schema": SCHEMA, "operation": "watch", "status": "PROBED" if proc.returncode == 0 else "OBSERVATION_FAILED",
                  "target_id": target_id, "read_only": True, "argv": argv, "timeout_s": probe_timeout,
                  "returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}
        if proc.returncode != 0:
            result["failure_class"] = "TRANSIENT"
        try:
            observed = json.loads(proc.stdout)
            if not isinstance(observed, dict):
                raise ValueError("status owner returned non-object JSON")
        except (ValueError, TypeError):
            return {**result, "status": "UNKNOWN", "reason": "status owner returned non-JSON output"}
        if target_type == "council":
            council_status = str(observed.get("status") or "").lower()
            if council_status in {"missing", "web_owner"}:
                next_action = web_status_action(cwd, target_id, observed, run_id)
                if next_action:
                    result.update(status="OWNER_REDIRECT_REQUIRED", failure_class="CALLER_ERROR",
                                  reason="Web dispatch was sent to the Council waiter",
                                  next_action=next_action, actions=[next_action])
            elif observed.get("terminal"):
                event_id = observed.get("event_id")
                if observed.get("hard_block") or str(observed.get("outcome") or "").upper() == "HARD_BLOCK":
                    result.update(status="HARD_BLOCK", failure_class="HARD_BLOCK", terminal_status=council_status.upper(),
                                  outcome=observed.get("outcome"), hard_block=observed.get("hard_block", True))
                    return result
                if not run_id and event_id:
                    run_id, binding_error = policy_run_for_event(cwd, str(event_id))
                    if not run_id:
                        result.update(status="RECONCILIATION_REQUIRED", failure_class="UNKNOWN",
                                      reason=binding_error, event_id=event_id)
                        return result
                failure_class = classify({"status": council_status, "phase": observed.get("phase"),
                                          "exit": observed.get("exit"),
                                          "reason": observed.get("reason") or observed.get("blocked_reason")})
                if council_status in {"ok", "complete", "proceed"}:
                    result.update(status="COMPLETED", terminal_status=council_status.upper())
                else:
                    result.update(status=failure_class, terminal_status=council_status.upper(), failure_class=failure_class)
                    if event_id:
                        recovery_plan = plan(cwd, str(event_id), run_id)
                        result.update(recovery_plan=recovery_plan, actions=recovery_plan.get("actions", []))
            elif council_status in {"active", "running", "pending", "in_progress"}:
                result.update(status="IN_PROGRESS")
            elif council_status == "orphan":
                event_id = observed.get("event_id")
                if not run_id and event_id:
                    run_id, binding_error = policy_run_for_event(cwd, str(event_id))
                    if not run_id:
                        return {**result, "status": "RECONCILIATION_REQUIRED", "failure_class": "UNKNOWN",
                                "reason": binding_error, "event_id": event_id}
                if not event_id or not run_id:
                    return {**result, "status": "RECONCILIATION_REQUIRED", "failure_class": "UNKNOWN",
                            "reason": "orphan recovery requires a named event and locked policy run"}
                recovery_plan = plan(cwd, str(event_id), run_id)
                result.update(status="ORPHANED", failure_class="RETRYABLE", recovery_plan=recovery_plan,
                              actions=recovery_plan.get("actions", []), closure_receipt=recovery_plan.get("closure_receipt"))
            else:
                result.update(status="UNKNOWN", reason="Council status does not establish a terminal or active dispatch state")
        elif target_type == "web":
            rows = observed.get("dispatches", [])
            if any(row.get("dispatch_id") == target_id for row in rows):
                pdig = policy_snapshot(cwd, run_id)[1]
                next_step = web_status_next(observed, target_id, cwd, pdig, digest(observed), run_id)
                if next_step.get("status") == "ACTION_AVAILABLE":
                    result.update(status="COLLECT_REQUIRED", next_action=next_step["action"], actions=[next_step["action"]])
                elif next_step.get("status") == "COLLECT_DUE":
                    result.update(next_step)
                elif next_step.get("status") == "OWNER_RECONCILIATION_REQUIRED":
                    result.update(status="OWNER_RECONCILIATION_REQUIRED", reason=next_step.get("reason"))
                elif next_step.get("status") == "HUMAN_ACK_REQUIRED":
                    result.update(status="HUMAN_ACK_REQUIRED")
                elif next_step.get("status") == "POLICY_RUN_REQUIRED":
                    result.update(status="CALLER_ERROR", reason=next_step.get("reason"))
                elif next_step.get("status") == "IN_PROGRESS":
                    result.update(status="IN_PROGRESS", deadline_left_s=next_step.get("deadline_left_s"))
                elif next_step.get("status") == "NO_ACTION":
                    if next_step.get("research_recovery"):
                        result["research_recovery"] = next_step["research_recovery"]
                    terminal = next_step.get("terminal_status")
                    result.update(status=("COMPLETED" if terminal in {"OK", "COMPLETE", "PROCEED"} else
                                          "INVALID" if terminal == "INVALID" else
                                          "INCOMPLETE" if terminal in {"INCOMPLETE", "WEAK", "OK_PARTIAL"} else "TERMINAL"),
                                  terminal_status=terminal, failure_class=next_step.get("failure_class"))
                else:
                    result.update(status="UNKNOWN", reason=next_step.get("reason") or next_step.get("observed_state"))
            else:
                found = locate_dispatch(cwd, target_id)
                if found:
                    policy_run_id = found[1].get("policy_run_id")
                    if not policy_run_id:
                        return {**result, "status": "UNKNOWN", "failure_class": "UNKNOWN",
                                "reason": "Council dispatch lacks explicit policy_run_id; refusing to infer lock identity from change"}
                    next_action = action("READ_COUNCIL_STATUS", "wait_council", {"dispatch_id": target_id},
                                         [sys.executable, str(HERE / "wait_council.py"), "--cwd", str(cwd),
                                          "--dispatch-id", target_id, "--status-only"],
                                         ["dispatch id exists in Council event log"], policy_snapshot(cwd, policy_run_id)[1],
                                         digest(observed), policy_run_id)
                    result.update(status="CALLER_ERROR", reason="Council dispatch was sent to the Web status owner",
                                  next_action=next_action, actions=[next_action])
                else:
                    result.update(status="UNKNOWN", reason="target id is absent from both named owners")
        result["observed_at_epoch"] = time.time()
        return result
    except subprocess.TimeoutExpired:
        return {"schema": SCHEMA, "operation": "watch", "status": "OBSERVATION_TIMEOUT", "target_id": target_id,
                "read_only": True, "timeout_s": probe_timeout}


def self_check():
    import contextlib
    import io
    import tempfile
    assert state_path(Path("."), "release.0.9.32").name == "execution-state.json"
    try:
        state_path(Path("."), "..")
        raise AssertionError("path traversal run-id must be rejected")
    except RecoveryError:
        pass
    row = {"event_id": "x", "status": "weak", "outcome": "INVALID", "reason": "complete_without_contracts_read,review_score_invalid",
           "arm": "chatgpt", "dispatch_id": "d", "command": "review", "policy_run_id": "r"}
    wrong_dispatch, wrong_dispatch_result = collected_result(
        subprocess.CompletedProcess([], 0, json.dumps({"dispatch_id": "other", "outcome": "COMPLETE"}), ""), "expected")
    assert wrong_dispatch == "OWNER_FAILED" and "another dispatch" in wrong_dispatch_result["reason"], \
        "Recovery must reject a persisted owner result bound to another dispatch"
    assert classify(row) == "REPLACEABLE", "authoritative INVALID outcome must override the transport weak status"
    invalid_route = route_closure(row, classify(row))
    assert invalid_route == {"status": "REPLACEMENT_REQUIRED", "scope": "dispatch",
                             "goal_effect": "UNRESOLVED", "exhaustive": False}, invalid_route
    assert route_closure({"status": "blocked", "blocked_reason": "budget-hard-pause"}, "HARD_BLOCK")["scope"] == "policy_run"
    assert route_closure({"status": "blocked", "reason": "seat route failed"}, "HARD_BLOCK")["scope"] == "dispatch"
    assert classify({"status": "blocked", "outcome": "INVALID"}) == "HARD_BLOCK", \
        "raw policy hard brakes dominate contradictory review outcome fields"
    assert classify({"status": "transport_fail", "reason": "missing_required_field"}) == "RETRYABLE", \
        "a generic required-field diagnostic is not a policy hard brake"
    assert classify(row) == "REPLACEABLE"
    assert classify({"status": "RETRY_LATER"}) == "TRANSIENT"
    assert classify({"status": "need_evidence"}) == "TRANSIENT"
    assert classify({"status": "need_format"}) == "TRANSIENT", "NEED_FORMAT 是非終態（主代理要 supplement --format-repair）"
    assert classify({"status": "rate_limit"}) == "TRANSIENT"
    assert classify({"status": "transport_fail"}) == "RETRYABLE"
    assert classify({"status": "orphan_reap_failed"}) == "HARD_BLOCK"
    assert classify({"status": "invalid", "phase": "PAUSE"}) == "HARD_BLOCK"
    assert classify({"status": "weak", "exit": 8}) == "HARD_BLOCK"
    assert classify({"status": "gate_paused"}) == "HARD_BLOCK"
    assert classify({"status": "silent"}) == "LOCAL_UNRECOVERABLE"
    schema_action = action("READ_COUNCIL_STATUS", "wait_council", {"dispatch_id": "d"},
        [sys.executable, str(HERE / "wait_council.py"), "--cwd", ".", "--dispatch-id", "d", "--status-only"],
        [], "p", "i", "r")
    schema_key = digest({"canonical_action": schema_action, "targets": schema_action.get("target_ids"),
                         "policy_digest": schema_action.get("policy_digest"), "input_digest": schema_action.get("input_digest")})
    valid_journal = {"schema": SCHEMA, "actions": {schema_key: {"status": "INTENT", "action": schema_action, "attempt_count": 0}}}
    assert validate_execution_journal(valid_journal) is valid_journal
    for invalid_item in ({"status": [], "action": schema_action},
                         {"status": "INTENT", "action": schema_action, "attempt_count": True},
                         {"status": "INTENT", "action": schema_action, "attempt_count": MAX_OWNER_RETRIES + 1},
                         {"status": "INTENT", "action": schema_action, "result": []}):
        try:
            validate_execution_journal({"schema": SCHEMA, "actions": {schema_key: invalid_item}})
        except RecoveryError:
            pass
        else:
            raise AssertionError(f"execution-state schema validator accepted malformed item: {invalid_item!r}")
    assert classify({"status": "blocked", "blocked_reason": "budget-hard-pause"}) == "HARD_BLOCK"
    assert classify({"status": "unavailable", "blocked_reason": "required-review-seats-unavailable"}) == "HARD_BLOCK"
    assert classify({"status": "blocked", "reason": "not a hard pause; local route can retry"}) == "HARD_BLOCK"
    assert not is_global_hard_block({"status": "blocked", "reason": "not a hard pause; local route can retry"})
    assert classify({"status": "??"}) == "UNKNOWN"
    assert is_global_hard_block({"status": "blocked", "blocked_reason": "budget-hard-pause"})
    assert not is_global_hard_block({"status": "blocked", "reason": "one local route is unavailable"})
    merged_rows = [(Path("."), {"policy_run_id": "r", "dispatch_id": "merged-0001", "arm": "chatgpt",
        "phase": "independent", "command": command, "status": status}) for command, status in (
            ("review+drift_hunt", "dispatch_start"), ("review", "weak"), ("drift_hunt", "ok"))]
    assert merged_web_start_closed(merged_rows, merged_rows[0][1])
    assert not merged_web_start_closed(merged_rows[:2], merged_rows[0][1])
    assert not merged_web_start_closed(merged_rows[:2] + [(Path("."), {**merged_rows[0][1],
        "command": "drift_hunt", "status": "report60s"})], merged_rows[0][1]), \
        "a telemetry row cannot close a merged review component"
    assert not merged_web_start_closed(merged_rows[:2] + [(Path("."), {**merged_rows[0][1],
        "command": "drift_hunt", "status": "need_evidence"})], merged_rows[0][1]), \
        "NEED_EVIDENCE is active, not terminal lifecycle closure"
    assert merged_web_start_observed(merged_rows[:1] + [(Path("."), {**merged_rows[0][1],
        "event_id": "merged-need-evidence", "command": "review", "status": "need_evidence"})], merged_rows[0][1]), \
        "an active component result supersedes the synthetic merged dispatch_start"
    assert web_status_next({"dispatches": [{"dispatch_id": "d", "provider": "chatgpt", "state": "unsettled", "ack_pending": False}]},
                           "d", Path("."), "p", "i")["status"] == "POLICY_RUN_REQUIRED"
    gemini_replay = web_status_next({"dispatches": [{"dispatch_id": "d", "provider": "gemini_web", "state": "unsettled",
                                                       "settlement_pending": True, "ack_pending": False}]},
                                    "d", Path("."), "p", "i", "r")
    assert gemini_replay["status"] == "ACTION_AVAILABLE" and gemini_replay["action"]["type"] == "GEMINI_WEB_COLLECT_REPLAY"
    assert web_status_next({"dispatches": [{"dispatch_id": "d", "provider": "chatgpt", "state": "unsettled", "settlement_pending": True}]},
                           "d", Path("."), "p", "i", "r")["status"] == "ACTION_AVAILABLE"
    assert route_closure({"status": "dispatch_start"}, classify({"status": "dispatch_start"}))["status"] == "TRANSIENT"
    assert web_status_next({"dispatches": [{"dispatch_id": "d", "state": "pending", "ack_pending": False}]},
                           "d", Path("."), "p", "i")["status"] == "IN_PROGRESS"
    assert web_status_next({"dispatches": [{"dispatch_id": "d", "state": "finished:ok"}]},
                           "d", Path("."), "p", "i")["terminal_status"] == "OK"
    assert collected_result(subprocess.CompletedProcess([], 0, '{"outcome":"PENDING","dispatch_id":"d","retry_at":123}', ""), "d")[0] == "TRANSIENT"
    assert collected_result(subprocess.CompletedProcess([], 0, '{"outcome":"PENDING","dispatch_id":"d"}', ""), "d")[0] == "TRANSIENT"
    assert collected_result(subprocess.CompletedProcess([], 0, '{"outcome":"ACK_PENDING","dispatch_id":"d"}', ""), "d")[0] == "TRANSIENT"
    assert collected_result(subprocess.CompletedProcess([], 1, '{"outcome":"RETRY_LATER","dispatch_id":"d","retry_at":123}', ""), "d")[0] == "TRANSIENT"
    assert collected_result(subprocess.CompletedProcess([], 0, '{"outcome":"COMPLETE","dispatch_id":"other"}', ""), "d")[0] == "OWNER_FAILED"
    assert collected_result(subprocess.CompletedProcess([], 0, '{"outcome":"COMPLETE","dispatch_id":"d"}', ""), "d")[0] == "DONE"
    assert collected_result(subprocess.CompletedProcess([], 1, '{"outcome":"INVALID","dispatch_id":"d"}', "validation failed"), "d")[0] == "DONE", \
        "valid terminal Web payloads settle even when the owner uses nonzero for invalid review content"
    with tempfile.TemporaryDirectory() as td:
        executable_types = {name for name, meta in ACTION_REGISTRY.items() if "script" in meta}
        assert executable_types == {"READ_WEB_STATUS", "READ_GEMINI_WEB_STATUS", "READ_COUNCIL_STATUS", "REPLAN_DISPATCH",
                                    "LEDGER_GAP_PLAN", "WEB_COLLECT_REPLAY", "GEMINI_WEB_COLLECT_REPLAY"}
        assert all((HERE / meta["script"]).is_file() for meta in ACTION_REGISTRY.values() if "script" in meta)
        cwd = Path(td)
        webdir = cwd / ".rsx" / "run" / "council" / "web"
        webdir.mkdir(parents=True)
        (webdir / "web-1.json").write_text('{"provider":"chatgpt","policy_run_id":"watch-r","request":{"dispatch_id":"web-1"},"topic":"sle-web-1"}', encoding="utf-8")
        (webdir / "web-gemini.json").write_text('{"provider":"gemini_web","policy_run_id":"watch-r","request":{"dispatch_id":"web-gemini"}}', encoding="utf-8")
        (webdir / "web-0002.json").write_text(json.dumps({"provider": "chatgpt", "policy_run_id": "r",
            "request": {"dispatch_id": "web-0002", "stage": "review"}, "topic": "sle-web-0002"}), encoding="utf-8")
        import unittest.mock
        policy_before_watch = policy_snapshot
        try:
            globals()["policy_snapshot"] = lambda *_: ({}, "policy")
            with unittest.mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, '{"dispatch_id":"web-1","status":"missing"}', "")):
                wrong = watch(cwd, "council", "web-1", time.time() + 10, 1, "watch-r")
            with unittest.mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, '{"dispatch_id":"web-gemini","status":"missing"}', "")):
                wrong_gemini = watch(cwd, "council", "web-gemini", time.time() + 10, 1, "watch-r")
        finally:
            globals()["policy_snapshot"] = policy_before_watch
        assert wrong["status"] == "OWNER_REDIRECT_REQUIRED" and wrong["next_action"]["type"] == "READ_WEB_STATUS"
        assert wrong_gemini["actions"][0]["type"] == "READ_GEMINI_WEB_STATUS"
        policy_before_inferred_web = policy_snapshot
        try:
            globals()["policy_snapshot"] = lambda *_: ({}, "policy")
            inferred_replay = web_status_next({"dispatches": [{"dispatch_id": "web-0002", "provider": "chatgpt",
                "state": "unsettled", "settlement_pending": True, "replay_available": True, "ack_pending": False}]},
                "web-0002", cwd, "policy", "snapshot")
            with unittest.mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0,
                    json.dumps({"dispatches": [{"dispatch_id": "web-0002", "provider": "chatgpt", "state": "unsettled",
                        "settlement_pending": True, "replay_available": True, "ack_pending": False}]}), "")):
                inferred_watch = watch(cwd, "web", "web-0002", time.time() + 10, 1)
        finally:
            globals()["policy_snapshot"] = policy_before_inferred_web
        assert inferred_replay["status"] == "ACTION_AVAILABLE" and inferred_replay["action"]["policy_run_id"] == "r"
        assert inferred_watch["status"] == "COLLECT_REQUIRED" and inferred_watch["next_action"]["policy_run_id"] == "r", \
            "Web recovery must bind to the owner state's locked run when caller omits run-id"
        with unittest.mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0,
                '{"dispatch_id":"cli-done","status":"ok","terminal":true}', "")):
            cli_done = watch(cwd, "council", "cli-done", time.time() + 10, 1)
        with unittest.mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0,
                '{"dispatch_id":"cli-live","status":"active","terminal":false}', "")):
            cli_live = watch(cwd, "council", "cli-live", time.time() + 10, 1)
        with unittest.mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("wait_council", 1)):
            cli_timeout = watch(cwd, "council", "cli-timeout", time.time() + 10, 1)
        assert cli_done["status"] == "COMPLETED" and cli_live["status"] == "IN_PROGRESS"
        assert cli_timeout["status"] == "OBSERVATION_TIMEOUT"
        policy_before_execute = policy_snapshot
        try:
            globals()["policy_snapshot"] = lambda *_: ({}, "policy")
            import sle_policy
            replay_result = web_status_next({"dispatches": [{"dispatch_id": "web-0002", "provider": "chatgpt",
                "state": "unsettled", "settlement_pending": True, "replay_available": True, "ack_pending": False}]},
                "web-0002", cwd, "policy", "snapshot", "r")
            assert replay_result["status"] == "ACTION_AVAILABLE" and replay_result["action"]["type"] == "WEB_COLLECT_REPLAY"
            with unittest.mock.patch("sle_policy._run_resource_events", return_value=([], ["authorization-hard-pause"])), unittest.mock.patch("subprocess.run") as blocked_owner:
                hard_blocked = execute(cwd, "r", replay_result["action"])
            assert hard_blocked["status"] == "HARD_BLOCK" and blocked_owner.call_count == 0, \
                "a policy hard pause must block Web owner execution before any subprocess call"
            invalid_owner_status = {"outcome": "STATUS", "dispatches": [{"dispatch_id": "web-0002", "provider": "chatgpt",
                "state": "unsettled", "settlement_pending": True, "replay_available": True, "ack_pending": False}]}
            def owner_call(argv, **_kwargs):
                if "status" in argv:
                    return subprocess.CompletedProcess(argv, 0, json.dumps(invalid_owner_status), "")
                owner_action_id = argv[argv.index("--recovery-action-id") + 1]
                owner_payload_digest = argv[argv.index("--recovery-action-payload-digest") + 1]
                owner_result = {"dispatch_id": "web-0002", "outcome": "INVALID", "recovered": True,
                                "recovery_action_id": owner_action_id}
                state_file = webdir / "web-0002.json"
                owner_state = json.loads(state_file.read_text(encoding="utf-8"))
                owner_state["recovery_actions"] = {owner_action_id: {"payload_digest": owner_payload_digest,
                    "status": "SETTLED", "result": owner_result, "exit_code": 3}}
                state_file.write_text(json.dumps(owner_state), encoding="utf-8")
                return subprocess.CompletedProcess(argv, 1, json.dumps(owner_result), "invalid review payload")
            with unittest.mock.patch("subprocess.run", side_effect=owner_call) as owner_mock:
                collected = execute(cwd, "r", replay_result["action"])
                replayed_collect = execute(cwd, "r", replay_result["action"])
            assert collected["status"] == "DONE" and collected["result"]["settlement"]["owner_outcome"] == "INVALID", \
                f"collect must preserve the structured invalid result without counting it: {collected!r}"
            assert owner_mock.call_count == 2 and replayed_collect["result"] == collected["result"], \
                "replayed action returns its saved payload without re-running the collect operation"
            with unittest.mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, '{"outcome":"STATUS"}', "")):
                web_status_result = execute(cwd, "watch-r", wrong["next_action"])
                gemini_status_result = execute(cwd, "watch-r", wrong_gemini["actions"][0])
                assert web_status_result["status"] == "DONE", web_status_result
                assert gemini_status_result["status"] == "DONE", gemini_status_result
        finally:
            globals()["policy_snapshot"] = policy_before_execute
        for state, expected in (("unsettled", "COLLECT_REQUIRED"), ("pending", "IN_PROGRESS")):
            body = json.dumps({"outcome": "STATUS", "dispatches": [{"dispatch_id": "web-0002", "provider": "chatgpt", "state": state,
                                 "ack_pending": False, "deadline_left_s": 100}]})
            policy_before_web_watch = policy_snapshot
            try:
                globals()["policy_snapshot"] = lambda *_: ({}, "policy")
                with unittest.mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, body, "")):
                    observed = watch(cwd, "web", "web-0002", time.time() + 10, 1, "r")
            finally:
                globals()["policy_snapshot"] = policy_before_web_watch
            assert observed["status"] == expected
            if expected == "COLLECT_REQUIRED":
                assert observed["next_action"]["type"] == "WEB_COLLECT_REPLAY"
                assert observed["actions"] == [observed["next_action"]]
    with tempfile.TemporaryDirectory() as td:
        cwd = Path(td)
        (cwd / ".rsx" / "run" / "council").mkdir(parents=True)
        log = cwd / ".rsx" / "run" / "council" / "log.chatgpt.jsonl"
        log.write_text(json.dumps(row) + "\n", encoding="utf-8")
        master = log.parent / "log.jsonl"
        if master.exists():
            master.unlink()
        original_policy_snapshot = policy_snapshot
        try:
            globals()["policy_snapshot"] = lambda *_: ({}, "policy")
            plan_before_merge = plan(cwd, "x", "r")
            master.write_text(log.read_text(encoding="utf-8"), encoding="utf-8")
            plan_after_merge = plan(cwd, "x", "r")
        finally:
            globals()["policy_snapshot"] = original_policy_snapshot
        assert plan_before_merge["input_digest"] == plan_after_merge["input_digest"], \
            "log merge/source filename changes must not stale a content-identical recovery plan"
        duplicate_rows, duplicate_errors = events_for_run(cwd, "r")
        assert not duplicate_errors and len(duplicate_rows) == 1, "master/arm mirror rows must deduplicate by identical event ID"
        assert policy_run_for_event(cwd, "x") == ("r", None), "named Council event resolves its explicit locked run"
        assert policy_run_for_event(cwd, "absent")[0] is None, "missing event cannot infer an unlocked policy"
        original_plan = plan
        planned_runs = []
        try:
            globals()["plan"] = lambda _cwd, event_id, run_id=None, **_kwargs: (
                planned_runs.append((event_id, run_id)) or {"actions": [], "closure_receipt": {}})
            with unittest.mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0,
                    json.dumps({"dispatch_id": "d", "status": "weak", "terminal": True, "outcome": "INVALID",
                                "event_id": "x"}), "")):
                council_watch = watch(cwd, "council", "d", time.time() + 10, 1)
        finally:
            globals()["plan"] = original_plan
        assert council_watch["status"] == "LOCAL_UNRECOVERABLE" and planned_runs == [("x", "r")], \
            "Council watch must pass the unique event's locked policy run to recovery planning"
        foreign = {**row, "event_id": "foreign-policy", "policy_run_id": "another-run", "change": "r"}
        log.write_text(json.dumps(foreign) + "\n", encoding="utf-8")
        master.write_text(log.read_text(encoding="utf-8"), encoding="utf-8")
        ambiguous = {**row, "policy_run_id": "another-run"}
        log.write_text(json.dumps(row) + "\n" + json.dumps(ambiguous) + "\n", encoding="utf-8")
        master.write_text(log.read_text(encoding="utf-8"), encoding="utf-8")
        assert policy_run_for_event(cwd, "x")[0] is None, "conflicting event bindings must fail closed"
        prior_plan_count = len(planned_runs)
        with unittest.mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0,
                json.dumps({"dispatch_id": "d", "status": "weak", "terminal": True, "outcome": "INVALID",
                            "event_id": "x"}), "")):
            ambiguous_watch = watch(cwd, "council", "d", time.time() + 10, 1)
        assert ambiguous_watch["status"] == "RECONCILIATION_REQUIRED" and len(planned_runs) == prior_plan_count, \
            "ambiguous terminal event must not invoke recovery planning"
        scoped_rows, scoped_errors = events_for_run(cwd, "r")
        assert not scoped_errors and all(item[1].get("event_id") != "foreign-policy" for item in scoped_rows), \
            "a change label must not pull events from another locked policy run"
        log.write_text(json.dumps(row) + "\n", encoding="utf-8")
        master.write_text(log.read_text(encoding="utf-8"), encoding="utf-8")
        state_fixture = state_path(cwd, "retry-fixture")
        retry_action = action("WEB_COLLECT_REPLAY", "chatgpt_seat", {"dispatch_id": "retry-fixture"},
            [sys.executable, str(HERE / "chatgpt_seat.py"), "collect", "--cwd", str(cwd), "--dispatch-id", "retry-fixture", "--replay"],
            [], "p", "i", "retry-fixture")
        retry_key, _, _ = journal_intent(state_fixture, retry_action)
        future = time.time() + 60
        journal_finish(state_fixture, retry_key, "TRANSIENT", {"settlement": {"retry_at": future}})
        assert not journal_retry(state_fixture, retry_key, retry_action)[0], "cooldown prevents early replay"
        iso_future = datetime.fromtimestamp(time.time() + 60).astimezone().isoformat()
        journal_finish(state_fixture, retry_key, "TRANSIENT", {"settlement": {"retry_at": iso_future}})
        assert not journal_retry(state_fixture, retry_key, retry_action)[0], "ISO-8601 owner retry_at prevents early replay"
        iso_past = datetime.fromtimestamp(time.time() - 1).astimezone().isoformat()
        journal_finish(state_fixture, retry_key, "TRANSIENT", {"settlement": {"retry_at": iso_past}})
        assert journal_retry(state_fixture, retry_key, retry_action)[0], "owner-declared expired cooldown permits one bounded retry"
        try:
            journal_claim_intent(state_fixture, retry_key)
            raise AssertionError("concurrent replay claimant must not duplicate an in-flight owner call")
        except RecoveryBusy:
            pass
        for _ in range(MAX_OWNER_RETRIES - 2):
            journal_finish(state_fixture, retry_key, "TRANSIENT", {"settlement": {"retry_at": time.time() - 1}})
            assert journal_retry(state_fixture, retry_key, retry_action)[0], "retry follows an expired cooldown within its bound"
        journal_finish(state_fixture, retry_key, "TRANSIENT", {"settlement": {"retry_at": time.time() - 1}})
        assert journal_retry(state_fixture, retry_key, retry_action)[0], "third and final owner attempt remains available"
        journal_finish(state_fixture, retry_key, "TRANSIENT", {"settlement": {"retry_at": time.time() - 1}})
        assert not journal_retry(state_fixture, retry_key, retry_action)[0]
        assert json.loads(state_fixture.read_text(encoding="utf-8"))["actions"][retry_key]["status"] == "RETRY_EXHAUSTED"
        started = "2026-12-07T10:00:00+00:00"
        lifecycle = [
            {"event_id": "web-start", "ts": "2026-12-07T10:00:00.000001+00:00", "started": started,
             "status": "dispatch_start", "arm": "chatgpt", "dispatch_id": "d", "command": "review",
             "phase": "independent", "policy_run_id": "r"},
            {**row, "event_id": "web-invalid-terminal", "ts": "2026-12-07T09:59:59.999999+00:00",
             "started": started, "finished_at": "2026-12-07T10:03:00+00:00", "phase": "independent"},
        ]
        log.write_text("\n".join(json.dumps(item) for item in lifecycle) + "\n", encoding="utf-8")
        master.write_text(log.read_text(encoding="utf-8"), encoding="utf-8")
        real_policy_snapshot = policy_snapshot
        try:
            globals()["policy_snapshot"] = lambda *_: ({}, "policy")
            replayed = resume(cwd, Path("r"), ["r"])
        finally:
            globals()["policy_snapshot"] = real_policy_snapshot
        assert [p["source"]["row"]["event_id"] for p in replayed["event_plans"]] == ["web-invalid-terminal"], \
            "finished_at/lifecycle ordering must retain INVALID over reverse-ts dispatch_start"
        invalid_plan = replayed["event_plans"][0]
        assert invalid_plan["route_closure"]["status"] == "REPLACEMENT_REQUIRED"
        assert invalid_plan["route_closure"]["scope"] == "dispatch" and invalid_plan["closure_receipt"]["closure"] == "UNKNOWN"
        assert any(action_doc["type"] == "REPLAN_DISPATCH" for action_doc in invalid_plan["actions"]), \
            "INVALID keeps the existing locked Policy replan executable without pretending a seat was dispatched"
        assert invalid_plan["ledger_gap_action_id"] == replayed["ledger_gap_action"]["action_id"]
        assert replayed["route_closures"][0]["status"] == "REPLACEMENT_REQUIRED"
        assert replayed["route_closures"][0]["ledger_gap_action_id"] == replayed["ledger_gap_action"]["action_id"]
        replan_action = next(a for a in invalid_plan["actions"] if a["type"] == "REPLAN_DISPATCH")
        policy_before_probe_cases = policy_snapshot
        try:
            globals()["policy_snapshot"] = lambda *_: ({}, "policy")
            corrupt_path = state_path(cwd, "r")
            corrupt_path.parent.mkdir(parents=True, exist_ok=True)
            corrupt_path.write_text("{broken", encoding="utf-8")
            with unittest.mock.patch("subprocess.run") as forbidden_owner:
                corrupt_result = execute(cwd, "r", replan_action)
            assert corrupt_result["status"] == "STATE_CORRUPT" and forbidden_owner.call_count == 0, corrupt_result
            corrupt_path.unlink()
            with unittest.mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired(replan_action["argv"], 1)) as readonly_timeout:
                timeout_result = execute(cwd, "r", replan_action)
                repeated_timeout = execute(cwd, "r", replan_action)
            assert timeout_result["status"] == "OBSERVATION_TIMEOUT" and timeout_result["failure_class"] == "TRANSIENT"
            assert repeated_timeout["status"] == "REPLAYED" and readonly_timeout.call_count == 1, \
                "read-only timeout is recorded as transient, never unresolved external effect or unbounded same-action retry"
            corrupt_path.unlink()
            stale_action = {**replan_action, "policy_digest": "stale-policy", "action_id": ""}
            stale_action["action_id"] = digest({k: v for k, v in stale_action.items() if k != "action_id"})
            with unittest.mock.patch(__name__ + ".policy_snapshot", return_value=({}, "policy")), unittest.mock.patch("subprocess.run") as stale_owner:
                stale_result = execute(cwd, "r", stale_action)
            assert stale_result["status"] == "STALE_POLICY" and stale_owner.call_count == 0
            with unittest.mock.patch(__name__ + ".policy_snapshot", return_value=({}, "policy")), unittest.mock.patch("subprocess.run") as invalid_timeout_owner:
                invalid_timeout = execute(cwd, "r", replan_action, timeout=0)
            assert invalid_timeout["status"] == "CALLER_ERROR" and invalid_timeout_owner.call_count == 0
            timeout_probe = {**replan_action, "timeout_probe": uuid.uuid4().hex, "action_id": ""}
            timeout_probe["action_id"] = digest({k: v for k, v in timeout_probe.items() if k != "action_id"})
            with unittest.mock.patch(__name__ + ".policy_snapshot", return_value=({}, "policy")), unittest.mock.patch(
                    "subprocess.run", return_value=subprocess.CompletedProcess([], 0, "{}", "")) as bounded_owner:
                bounded = execute(cwd, "r", timeout_probe, timeout=MAX_ACTION_TIMEOUT_S + 10)
            assert bounded["status"] == "DONE" and bounded_owner.call_args.kwargs["timeout"] == MAX_ACTION_TIMEOUT_S
        finally:
            globals()["policy_snapshot"] = policy_before_probe_cases
        active_start = {"event_id": "merged-active-start", "status": "dispatch_start", "arm": "chatgpt",
                        "dispatch_id": "merged-active", "command": "review+drift_hunt", "phase": "independent",
                        "policy_run_id": "r"}
        active_component = {"event_id": "merged-active-need-evidence", "status": "need_evidence", "outcome": "NEED_EVIDENCE",
                            "arm": "chatgpt", "dispatch_id": "merged-active", "command": "review",
                            "phase": "independent", "policy_run_id": "r"}
        log.write_text("\n".join(json.dumps(item) for item in (active_start, active_component)) + "\n", encoding="utf-8")
        master.write_text(log.read_text(encoding="utf-8"), encoding="utf-8")
        policy_before_merged_pending = policy_snapshot
        try:
            globals()["policy_snapshot"] = lambda *_: ({}, "policy")
            active_resume = resume(cwd, Path("r"), ["r"])
        finally:
            globals()["policy_snapshot"] = policy_before_merged_pending
        assert not any(p.get("source", {}).get("event_id") == "merged-active-start" for p in active_resume["event_plans"])
        pending_plan = next(p for p in active_resume["event_plans"]
                            if p.get("source", {}).get("event_id") == "merged-active-need-evidence")
        assert pending_plan["failure_class"] == "TRANSIENT", pending_plan
        telemetry_and_cli = [
            {"event_id": "cli-success-no-outcome", "ts": "2026-12-07T10:04:00+00:00", "status": "ok",
             "arm": "claude", "dispatch_id": "cli-done", "command": "review", "policy_run_id": "r"},
            {"event_id": "late-report", "ts": "2026-12-07T10:05:00+00:00", "status": "report60s",
             "arm": "claude", "dispatch_id": "cli-done", "command": "review", "policy_run_id": "r"},
            {"event_id": "real-cli-failure", "ts": "2026-12-07T10:01:00+00:00", "status": "transport_fail",
             "arm": "gemini", "dispatch_id": "cli-fail", "command": "review", "policy_run_id": "r"},
            {"event_id": "late-selfreport", "ts": "2026-12-07T10:06:00+00:00", "status": "arm_selfreport",
             "arm": "gemini", "dispatch_id": "cli-fail", "command": "review", "policy_run_id": "r"},
        ]
        log.write_text("\n".join(json.dumps(item) for item in telemetry_and_cli) + "\n", encoding="utf-8")
        master.write_text(log.read_text(encoding="utf-8"), encoding="utf-8")
        real_policy_snapshot = policy_snapshot
        try:
            globals()["policy_snapshot"] = lambda *_: ({}, "policy")
            telemetry_resume = resume(cwd, Path("r"), ["r"])
        finally:
            globals()["policy_snapshot"] = real_policy_snapshot
        assert {p["source"]["row"]["event_id"] for p in telemetry_resume["event_plans"]} == {"real-cli-failure"}, \
            "telemetry cannot overwrite a completed CLI result or mask an earlier failure"
        log.write_text(json.dumps(row) + "\n", encoding="utf-8")
        master.unlink()
        # Plan reads logs only and does not alter any source bytes.
        before = log.read_bytes()
        original = policy_snapshot
        try:
            globals()["policy_snapshot"] = lambda *_: ({}, "policy")
            p = plan(cwd, "x")
            assert p["schema"] == SCHEMA and p["failure_class"] == "REPLACEABLE"
            assert p["route_closure"]["status"] == "REPLACEMENT_REQUIRED" and p["route_closure"]["scope"] == "dispatch"
            assert p["closure_receipt"]["closure"] == "UNKNOWN", "Policy replan alone does not prove a replacement was dispatched"
            assert "REPLAN_DISPATCH" in p["closure_receipt"]["next_action_types"]
            assert log.read_bytes() == before
            assert {c["type"] for c in p["closure_receipt"]["candidates"]} == set(ACTION_REGISTRY)
            replan = next(a for a in p["actions"] if a["type"] == "REPLAN_DISPATCH")
            assert replan["argv"][2:4] == ["dispatch-plan", "--cwd"] and replan["policy_run_id"] == "r"
            tampered = next(a for a in p["actions"] if a["type"] == "READ_WEB_STATUS").copy()
            tampered["argv"] = [*tampered["argv"]]
            tampered["argv"][2] = "dispatch"
            tampered["action_id"] = digest({k: v for k, v in tampered.items() if k != "action_id"})
            assert execute(cwd, "r", tampered)["status"] == "DENIED", "recomputed tampered argv must fail exact owner grammar"
            assert next(a for a in p["actions"] if a["type"] == "READ_WEB_STATUS")["argv"][1].endswith("chatgpt_seat.py")
            fresh_replan = next(a for a in plan(cwd, "x")["actions"] if a["type"] == "REPLAN_DISPATCH")
            assert replan["action_id"] != fresh_replan["action_id"] and replan["observation_id"] != fresh_replan["observation_id"]
            gemini_row = {**row, "event_id": "gemini-invalid", "arm": "gemini_web", "dispatch_id": "gemini-d"}
            log.write_text(json.dumps(gemini_row) + "\n", encoding="utf-8")
            gemini_plan = plan(cwd, "gemini-invalid", "r")
            gemini_status = next(a for a in gemini_plan["actions"] if a["type"] == "READ_GEMINI_WEB_STATUS")
            assert gemini_status["argv"][1].endswith("gemini_web_seat.py") and gemini_status["owner"] == "gemini_web_seat"
            log.write_text(json.dumps(row) + "\n", encoding="utf-8")
            injected = [
                {"event_id": "sic6-retry", "status": "RETRY_LATER", "arm": "chatgpt", "dispatch_id": "d2", "command": "review", "policy_run_id": "r"},
                {"event_id": "hard-brake", "status": "PAUSE", "reason": "authorization", "arm": "chatgpt", "dispatch_id": "d3", "command": "review", "policy_run_id": "r"},
            ]
            log.write_text("\n".join(json.dumps(item) for item in [row, *injected]) + "\n", encoding="utf-8")
            assert classify(injected[0]) == "TRANSIENT"
            assert classify(injected[1]) == "HARD_BLOCK"
            assert not any(a["type"] == "REPLAN_DISPATCH" for a in plan(cwd, "sic6-retry")["actions"])
            assert not any(a["type"] == "REPLAN_DISPATCH" for a in plan(cwd, "hard-brake")["actions"])
            resumed = resume(cwd, Path("r"), ["r"])
            assert resumed["operation"] == "resume" and len(resumed["event_plans"]) == 3
            assert resumed["actions"] and all("action_id" in item for item in resumed["actions"]), "resume actions must be CLI-consumable envelopes"
            assert resumed["ledger_gap_plan"]["status"] == "GAPS" and resumed["ledger_gap_plan"]["ledger_mutated"] is False
            assert resumed["evidence_routes"] == resumed["ledger_gap_plan"].get("evidence_routes", [])
            cli_plan = cwd / "resume-plan.json"
            cli_plan.write_text(json.dumps(resumed), encoding="utf-8")
            cli_action = next(a for a in resumed["actions"] if a["type"] == "READ_WEB_STATUS")
            with unittest.mock.patch("subprocess.run", return_value=subprocess.CompletedProcess(cli_action["argv"], 0, '{"outcome":"STATUS"}', "")):
                captured = io.StringIO()
                with contextlib.redirect_stdout(captured):
                    cli_rc = main(["execute", "--cwd", str(cwd), "--run-id", "r", "--plan-file", str(cli_plan),
                                   "--action-id", cli_action["action_id"]])
            assert cli_rc == 0 and json.loads(captured.getvalue())["status"] == "DONE", \
                "resume top-level action must execute through the actual CLI path"
            assert execute(cwd, "other-run", cli_action)["status"] == "CALLER_ERROR", \
                "an action envelope cannot be replayed into another run's execution state"
            assert resumed["ledger_gap_action"]["argv"][2:3] == ["gap-plan"]
            assert resumed["ledger_gap_action"]["schema"] == "sle-recovery-action/v1"
            gap_action = resumed["ledger_gap_action"]
            gap_payload = ('{"schema":"sle-ledger-gap-plan/v1","status":"GAPS","formal_status":"GAPS",'
                           '"blockers":["missing row"],"actions":[{"type":"LEDGER_RECHECK",'
                           '"owner":"check_goal_ledger","argv":["python","check_goal_ledger.py","check"],"side_effect":false}]}')
            with unittest.mock.patch("subprocess.run", return_value=subprocess.CompletedProcess(gap_action["argv"], 2, gap_payload, "")) as run_mock:
                gap_result = execute(cwd, "r", gap_action)
            assert gap_result["status"] == "DONE" and gap_result["result"]["diagnostic_status"] == "GAPS"
            assert {step["type"] for step in gap_result["result"]["next_steps"]} == {"LEDGER_RECHECK"}, \
                "Ledger GAPS must surface exact safe owner diagnostics as machine-readable next steps"
            assert gap_result["result"]["diagnostic"]["formal_status"] == "GAPS", \
                "exploratory/read-only Ledger output cannot clear formal gate failures"
            assert execute(cwd, "r", gap_action)["result"]["stdout"] == gap_payload
            assert run_mock.call_count == 1, "completed read-only diagnosis replays its recorded result"
            pending_action = dict(gap_action, action_id="")
            pending_action.pop("action_id")
            pending_action["fresh_recovery_fixture"] = True
            pending_action["action_id"] = digest({k: v for k, v in pending_action.items() if k != "action_id"})
            pending_key, _, _ = journal_intent(state_path(cwd, "r"), pending_action)
            with file_lock(state_path(cwd, "r").with_suffix(".lock")) as acquired:
                assert acquired
                journal_state = json.loads(state_path(cwd, "r").read_text(encoding="utf-8"))
                journal_state["actions"][pending_key]["status"] = "INTENT"
                atomic_json(state_path(cwd, "r"), journal_state)
            with unittest.mock.patch("subprocess.run", return_value=subprocess.CompletedProcess(gap_action["argv"], 2, gap_payload, "")) as retry_mock:
                recovered = execute(cwd, "r", pending_action)
            assert recovered["status"] == "DONE" and retry_mock.call_count == 1, "read-only crash intent is safely retried"
            log.write_text("\n".join(json.dumps(item) for item in [
                {"event_id": "merged-invalid", "status": "weak", "outcome": "INVALID", "arm": "chatgpt",
                 "dispatch_id": "merged", "command": "review", "phase": "independent", "policy_run_id": "r"},
                {"event_id": "merged-complete", "status": "ok", "outcome": "COMPLETE", "arm": "chatgpt",
                 "dispatch_id": "merged", "command": "drift_hunt", "phase": "independent", "policy_run_id": "r"},
                {"event_id": "cross-run-invalid", "status": "weak", "outcome": "INVALID", "arm": "chatgpt",
                 "dispatch_id": "collision", "command": "review", "phase": "independent", "policy_run_id": "r1"},
                {"event_id": "cross-run-complete", "status": "ok", "outcome": "COMPLETE", "arm": "chatgpt",
                 "dispatch_id": "collision", "command": "review", "phase": "independent", "policy_run_id": "r2"},
            ]) + "\n", encoding="utf-8")
            merged_resume = resume(cwd, Path("r"), ["r", "r1", "r2"])
            assert {p["source"]["row"]["event_id"] for p in merged_resume["event_plans"]} == {"merged-invalid", "cross-run-invalid"}
            blocked_log = {"event_id": "blocked", "status": "BLOCKED", "blocked_reason": "budget-hard-pause",
                           "arm": "chatgpt", "command": "review", "dispatch_id": "blocked-dispatch", "policy_run_id": "r"}
            log.write_text(json.dumps(blocked_log) + "\n", encoding="utf-8")
            master.write_text(log.read_text(encoding="utf-8"), encoding="utf-8")
            blocked_resume = resume(cwd, Path("r"), ["r"])
            assert blocked_resume["closure"] == "HARD_BLOCKED", blocked_resume["closure"]
            mixed = [blocked_log, {"event_id": "other-transient", "status": "transport_fail", "arm": "gemini",
                                   "command": "review", "dispatch_id": "transient-dispatch", "policy_run_id": "r"}]
            log.write_text("\n".join(json.dumps(item) for item in mixed) + "\n", encoding="utf-8")
            master.write_text(log.read_text(encoding="utf-8"), encoding="utf-8")
            mixed_resume = resume(cwd, Path("r"), ["r"])
            assert mixed_resume["closure"] == "HARD_BLOCKED" and any(
                action_doc["type"] == "REPLAN_DISPATCH" and action_doc["target_ids"]["event_id"] == "other-transient"
                for action_doc in mixed_resume["actions"]), \
                "global hard pauses remain visible alongside independently eligible diagnostics"
            local_block = {**blocked_log, "event_id": "local-block", "blocked_reason": None,
                           "reason": "not a hard pause; local route can retry"}
            log.write_text("\n".join(json.dumps(item) for item in (local_block, mixed[1])) + "\n", encoding="utf-8")
            master.write_text(log.read_text(encoding="utf-8"), encoding="utf-8")
            local_block_resume = resume(cwd, Path("r"), ["r"])
            assert local_block_resume["closure"] != "HARD_BLOCKED" and any(
                action_doc["type"] == "REPLAN_DISPATCH" and action_doc["target_ids"]["event_id"] == "other-transient"
                for action_doc in local_block_resume["actions"]), \
                ("a local hard-blocked route does not become a Goal-wide hard brake", local_block_resume)
            local_and_live = [
                {"event_id": "local-incomplete", "status": "incomplete", "outcome": "INCOMPLETE", "arm": "chatgpt",
                 "dispatch_id": "local-route", "command": "review", "policy_run_id": "r"},
                {"event_id": "other-retryable", "status": "transport_fail", "arm": "gemini", "dispatch_id": "other-route",
                 "command": "review", "policy_run_id": "r"},
            ]
            log.write_text("\n".join(json.dumps(item) for item in local_and_live) + "\n", encoding="utf-8")
            local_resume = resume(cwd, Path("r"), ["r"])
            assert local_resume["closure"] != "EVENTS_BLOCKED" and any(
                action_doc["type"] == "REPLAN_DISPATCH" and action_doc["target_ids"]["event_id"] == "other-retryable"
                for action_doc in local_resume["actions"]), \
                "a route-local INCOMPLETE must not hide an independent route with policy replan available"
            telemetry = [
                {"event_id": "billing", "status": "billing_mode", "arm": "claude", "command": "review", "policy_run_id": "r"},
                {"event_id": "probe", "status": "live_arm_probe", "arm": "codex", "command": "review", "policy_run_id": "r"},
            ]
            for arm_log in log.parent.glob("log.*.jsonl"):
                arm_log.unlink()
            log.write_text("\n".join(json.dumps(item) for item in telemetry) + "\n", encoding="utf-8")
            telemetry_resume = resume(cwd, Path("r"), ["r"])
            assert telemetry_resume["closure"] != "HARD_BLOCKED" and any(
                action_doc["type"] == "REPLAN_DISPATCH" for action_doc in telemetry_resume["actions"]), \
                "local Web status diagnostics and independent route replan must remain available"
            collect_action = action("WEB_COLLECT_REPLAY", "chatgpt_seat", {"dispatch_id": "web-crash"},
                [sys.executable, str(HERE / "chatgpt_seat.py"), "collect", "--cwd", str(cwd), "--dispatch-id", "web-crash", "--replay"],
                [], "p", "i", "crash-run")
            collect_path = state_path(cwd, "crash-run")
            collect_key, _, _ = journal_intent(collect_path, collect_action)
            with unittest.mock.patch(__name__ + ".watch", return_value={"status": "COMPLETED"}) as watch_mock:
                reconciled = reconcile_execution_state(cwd, "crash-run")
                assert watch_mock.call_args.args[2] == "web-crash" and watch_mock.call_args.args[5] == "crash-run", \
                    "Web intent reconciliation must query the named dispatch under its locked policy run"
            assert reconciled["unresolved"], "owner terminal status alone cannot prove the replay payload reached the caller"
            collect_state = json.loads(collect_path.read_text(encoding="utf-8"))
            assert collect_state["actions"][collect_key]["status"] == "UNRESOLVED_EXTERNAL_EFFECT"
            live_web = {"outcome": "STATUS", "dispatches": [{"dispatch_id": "web-crash", "provider": "chatgpt", "state": "unsettled",
                                                                  "ack_pending": False, "send_uncertain": False, "send_state": "sent"}]}
            web_action = web_status_next(live_web, "web-crash", cwd, "policy", "status-snapshot", "crash-run")["action"]
            owner_state_path = cwd / ".rsx" / "run" / "council" / "web" / "web-crash.json"
            owner_state_path.parent.mkdir(parents=True, exist_ok=True)
            owner_state_path.write_text(json.dumps({
                "provider": "chatgpt", "policy_run_id": "crash-run",
                "request": {"dispatch_id": "web-crash", "stage": "review"},
                "finished": {"status": "weak", "outcome": "INVALID", "phase": "independent"},
                "final": {"dispatch_id": "web-crash", "status": "weak", "outcome": "INVALID",
                          "phase": "independent", "reason": "fixture invalid"},
                "log_pending": [{"event_id": "crash-invalid", "dispatch_id": "web-crash", "status": "invalid"}],
                "ack_pending": None}), encoding="utf-8")
            results = iter([
                subprocess.CompletedProcess([], 0, json.dumps(live_web), ""),
                subprocess.CompletedProcess([], 0, '{"outcome":"COMPLETE"}', ""),
            ])
            web_key = digest({"canonical_action": web_action, "targets": web_action.get("target_ids"),
                              "policy_digest": web_action.get("policy_digest"), "input_digest": web_action.get("input_digest")})
            with unittest.mock.patch("subprocess.run", side_effect=lambda *args, **kwargs: next(results)):
                with unittest.mock.patch(__name__ + ".policy_snapshot", return_value=({}, "policy")):
                    with unittest.mock.patch("sle_policy._run_resource_events", return_value=([], [])):
                        with unittest.mock.patch(__name__ + ".journal_finish", side_effect=RuntimeError("injected crash before checkpoint")):
                            try:
                                execute(cwd, "crash-run", web_action)
                                raise AssertionError("fault injection did not interrupt after owner acceptance")
                            except RuntimeError as exc:
                                assert "injected crash" in str(exc)
            crash_state = json.loads(collect_path.read_text(encoding="utf-8"))
            assert crash_state["actions"][web_key]["status"] == "RUNNING"
            crash_state["actions"][web_key]["started_at"] = 0
            collect_path.write_text(json.dumps(crash_state), encoding="utf-8")
            with unittest.mock.patch(__name__ + ".watch", return_value={"status": "COMPLETED"}):
                reconciled = reconcile_execution_state(cwd, "crash-run")
            assert reconciled["unresolved"]
            crash_state = json.loads(collect_path.read_text(encoding="utf-8"))
            assert crash_state["actions"][web_key]["status"] == "UNRESOLVED_EXTERNAL_EFFECT", crash_state["actions"][web_key]
            unresolved_row = {"event_id": "crash-invalid", "status": "weak", "outcome": "INVALID",
                              "arm": "chatgpt", "dispatch_id": "web-crash", "command": "review",
                              "policy_run_id": "crash-run"}
            log.write_text(json.dumps(unresolved_row) + "\n", encoding="utf-8")
            pending_plan = plan(cwd, "crash-invalid", "crash-run")
            pending_actions = [item["type"] for item in pending_plan["actions"]]
            assert pending_actions == ["READ_WEB_STATUS"] and pending_plan["closure_receipt"]["closure"] == "UNKNOWN", \
                "replacement planning must wait until accepted owner action is reconciled"
            timeout_action = web_status_next(live_web, "web-crash", cwd, "policy", "timeout-snapshot", "crash-run")["action"]
            timeout_results = iter([
                subprocess.CompletedProcess([], 0, json.dumps(live_web), ""),
                subprocess.TimeoutExpired(timeout_action["argv"], 1),
            ])
            with unittest.mock.patch("subprocess.run", side_effect=lambda *args, **kwargs: next(timeout_results)), \
                 unittest.mock.patch(__name__ + ".policy_snapshot", return_value=({}, "policy")), \
                 unittest.mock.patch("sle_policy._run_resource_events", return_value=([], [])):
                timed_out = execute(cwd, "crash-run", timeout_action, timeout=1)
            assert timed_out["status"] == "UNRESOLVED_EXTERNAL_EFFECT", timed_out
            timeout_state = json.loads(state_path(cwd, "crash-run").read_text(encoding="utf-8"))
            assert timeout_state["actions"][timed_out["action_key"]]["status"] == "UNRESOLVED_EXTERNAL_EFFECT"
            timeout_plan = plan(cwd, "crash-invalid", "crash-run")
            assert [item["type"] for item in timeout_plan["actions"]] == ["READ_WEB_STATUS"], \
                "uncertain Web timeout must expose reconciliation only, never replacement"
            collect_path.write_text("{broken", encoding="utf-8")
            corrupt_plan = plan(cwd, "crash-invalid", "crash-run")
            assert [item["type"] for item in corrupt_plan["actions"]] == ["READ_WEB_STATUS"]
            assert corrupt_plan["route_closure"]["status"] == "RECONCILIATION_REQUIRED", \
                "corrupt execution state must fail closed without triggering replacement dispatch"
            owner_argv = [sys.executable, str(HERE / "chatgpt_seat.py"), "status", "--cwd", str(cwd)]
            a = action("READ_WEB_STATUS", "chatgpt_seat", {"event_id": "x", "dispatch_id": "d"}, owner_argv, [], "p", "i", "r")
            b = action("READ_WEB_STATUS", "chatgpt_seat", {"event_id": "x", "dispatch_id": "d"}, owner_argv, [], "p", "i2")
            assert a["action_id"] != b["action_id"]
            state = cwd / "execution-state.json"
            key, _, fresh = journal_intent(state, a)
            assert fresh
            key2, prior, fresh2 = journal_intent(state, a)
            assert key == key2 and not fresh2 and prior["status"] == "INTENT"
            # Replay recovery is explicitly unresolved and never invokes a command.
            journal_finish(state, key, "UNRESOLVED_EXTERNAL_EFFECT", {"reason": "injected"})
            key3, prior3, fresh3 = journal_intent(state, a)
            assert key3 == key and not fresh3 and prior3["status"] == "UNRESOLVED_EXTERNAL_EFFECT"
            state.write_text("{broken", encoding="utf-8")
            try:
                journal_intent(state, a)
                raise AssertionError("corrupt checkpoint was accepted")
            except RecoveryError:
                pass
            state.write_text('{"schema":"bad","actions":[]}', encoding="utf-8")
            try:
                journal_intent(state, a)
                raise AssertionError("structurally corrupt checkpoint was accepted")
            except RecoveryError:
                pass
            corrupt_path = state_path(cwd, "corrupt-run")
            status_argv = [sys.executable, str(HERE / "wait_council.py"), "--cwd", str(cwd),
                           "--dispatch-id", "dispatch-corrupt", "--status-only"]
            status_action = action("READ_COUNCIL_STATUS", "wait_council", {"dispatch_id": "dispatch-corrupt"},
                                   status_argv, [], "policy", "input", "corrupt-run")
            for corrupt_doc in ([], None, {"schema": SCHEMA, "actions": {"bad": "row"}},
                                {"schema": SCHEMA, "actions": {"bad": {"action": [], "status": "INTENT"}}}):
                atomic_json(corrupt_path, corrupt_doc)
                assert read_execution_state(corrupt_path)["status"] == "STATE_CORRUPT"
                with unittest.mock.patch(__name__ + ".policy_snapshot", return_value=({}, "policy")):
                    assert execute(cwd, "corrupt-run", status_action)["status"] == "STATE_CORRUPT", corrupt_doc
            import sle_policy
            (cwd / ".rsx").mkdir(exist_ok=True)
            locked = sle_policy.lock(cwd, "r")
            class PolicyOutput(io.StringIO):
                def reconfigure(self, **_kwargs):
                    pass
            policy_output = PolicyOutput()
            with unittest.mock.patch.dict(os.environ, {"SLE_POLICY_STATIC_RESOURCES": "1"}), contextlib.redirect_stdout(policy_output):
                assert sle_policy.main(["dispatch-plan", "--stage", "plan", "--host", "codex",
                                        "--cwd", str(cwd), "--run-id", "r"]) == 0
            policy_plan = json.loads(policy_output.getvalue())
            host_action = next(item for item in policy_plan["actions"] if item["type"] == "HOST_TOOL_PROBE")
            assert host_action["target_ids"] == ["r"] and host_action["policy_run_id"] == "r" \
                and host_action["policy_digest"] == locked["sha"], \
                "the normal Policy CLI must emit a locked-run-bound host probe action"
            pause_log = cwd / ".rsx" / "run" / "council" / "log.codex.jsonl"
            pause_log.parent.mkdir(parents=True, exist_ok=True)
            pause_log.write_text(json.dumps({"policy_run_id": "r", "command": "review", "status": "pause"}) + "\n",
                                 encoding="utf-8")
            assert execute(cwd, "r", host_action)["status"] == "HARD_BLOCK"
            pause_log.unlink()
            prepared = execute(cwd, "r", host_action)
            assert prepared["status"] == "HOST_TOOL_REQUIRED" and prepared["action_key"]
            duplicate_host = execute(cwd, "r", host_action)
            assert duplicate_host["status"] == "IN_PROGRESS", duplicate_host
            host_state = json.loads(state_path(cwd, "r").read_text(encoding="utf-8"))
            host_item = next(item for item in host_state["actions"].values()
                             if item["action"].get("action_id") == host_action["action_id"])
            assert host_item["status"] == "INTENT", \
                "duplicate host probe must not convert a live intent into a false unresolved failure"
            second_probe = {**host_action, "stage": "review", "action_id": ""}
            second_probe["action_id"] = digest({k: v for k, v in second_probe.items() if k != "action_id"})
            try:
                journal_intent(state_path(cwd, "r"), second_probe)
                raise AssertionError("overlapping capability probe was admitted")
            except RecoveryBusy:
                pass
            host_action2 = {**host_action, "target_ids": ["r", "second"]}
            host_action2["action_id"] = digest({k: v for k, v in host_action2.items() if k != "action_id"})
            assert execute(cwd, "r", host_action2)["status"] == "CALLER_ERROR"
            receipt_dir = state_path(cwd, "r").parent / "receipts"
            receipt_dir.mkdir(parents=True)
            receipt_file = receipt_dir / f"{host_action['action_id']}.json"
            receipt_doc = {"schema": "sle-host-action-receipt/v1", "run_id": "r", "action_id": host_action["action_id"],
                           "host": "codex", "capability": "subagent", "tool": host_action["tool"],
                           "status": "available", "observed_at_epoch": time.time()}
            receipt_file.write_text(json.dumps(receipt_doc), encoding="utf-8")
            result = finish_host_action(cwd, "r", host_action["action_id"], receipt_file)
            assert result["status"] == "RECEIPTED" and result["capability"] == "available"
            original = sle_policy.read_capability_receipt(cwd, "r", "codex")
            assert original["status"] == "available"
            # 模擬核實原件後、能力快照落盤前中斷。
            sle_policy.capability_path(cwd, "r").rename(receipt_dir / "before.json")
            assert sle_policy.read_capability_receipt(cwd, "r", "codex")["status"] == "unknown"
            reconcile_execution_state(cwd, "r")
            assert sle_policy.read_capability_receipt(cwd, "r", "codex") == original
            resumed_state = resume(cwd, Path("r"), ["r"])["execution_states"]["r"]
            assert not resumed_state["unresolved"] and not resumed_state["pending"], "valid host receipt closes the one permitted probe intent"
            stale_result = execute(cwd, "r", a)
            assert stale_result["status"] == "STALE_POLICY", stale_result
            assert execute(cwd, "r", {**a, "type": "RETRY_EXTERNAL", "owner": "external-owner"})["status"] == "DENIED"
            assert watch(cwd, "council", "d", time.time() - 1, 1)["status"] == "DEADLINE_EXPIRED"
        finally:
            globals()["policy_snapshot"] = original
    with tempfile.TemporaryDirectory(prefix="sle-web-owner-e2e-") as td:
        cwd = Path(td)
        did = "web-fixture-0001"
        web_dir = cwd / ".rsx" / "run" / "council" / "web"
        web_dir.mkdir(parents=True)
        owner_file = web_dir / f"{did}.json"
        owner_state = {"provider": "chatgpt", "protocol": "sle-council-web/v1", "policy_run_id": "owner-e2e-run",
            "topic": f"sle-{did}",
            "request": {"dispatch_id": did, "command": "review", "change": "fixture", "round": 1},
            "started": datetime.now().astimezone().isoformat(), "expected_phase": "independent",
            "deadline": time.time() + 300, "send_state": "sent", "send_uncertain": False,
            "awaiting": "done", "finished": {"status": "weak", "outcome": "INVALID", "phase": "independent"},
            "final": {"status": "weak", "outcome": "INVALID", "phase": "independent", "log_status": "weak",
                      "reason": "required contract fields missing", "extra": {}, "code": 3},
            "ack_pending": None, "log_pending": [{"event_id": "fixture-invalid", "status": "invalid",
                "dispatch_id": did, "command": "review", "arm": "chatgpt", "phase": "independent"}],
            "read_stats": {"read": 1, "r429": 0, "r5xx": 0, "timeout": 0, "waited_s": 0}}
        owner_file.write_text(json.dumps(owner_state), encoding="utf-8")
        status_argv = [sys.executable, str(HERE / "chatgpt_seat.py"), "status", "--cwd", str(cwd), "--dispatch-id", did]
        owner_status = subprocess.run(status_argv, cwd=HERE.parent, capture_output=True, text=True, check=False, shell=False)
        assert owner_status.returncode == 0
        status_doc = json.loads(owner_status.stdout)
        action_doc = web_status_next(status_doc, did, cwd, "policy", digest(status_doc), "owner-e2e-run")["action"]
        original = policy_snapshot
        try:
            globals()["policy_snapshot"] = lambda *_: ({}, "policy")
            action_key, _, fresh = journal_intent(state_path(cwd, "owner-e2e-run"), action_doc)
            assert fresh
            reconciled = reconcile_execution_state(cwd, "owner-e2e-run")
            assert action_doc["action_id"] not in reconciled["reconciled_action_ids"] and reconciled["unresolved"], \
                "missing source reply text cannot be replayed as a validated result"
            checkpoint = json.loads(state_path(cwd, "owner-e2e-run").read_text(encoding="utf-8"))
            first = {"status": checkpoint["actions"][action_key]["status"],
                     "result": checkpoint["actions"][action_key]["result"]}
            second = execute(cwd, "owner-e2e-run", action_doc)
            assert first["status"] == "UNRESOLVED_EXTERNAL_EFFECT" and second["status"] == "UNRESOLVED_EXTERNAL_EFFECT", (first, second)
            saved_id = "web-saved-local"
            saved_reply = web_dir / f"{saved_id}.reply.txt"
            saved_reply.write_text("validated invalid review body", encoding="utf-8")
            saved_reply_sha = hashlib.sha256(saved_reply.read_bytes()).hexdigest()
            saved_state = {"provider": "chatgpt", "policy_run_id": "saved-run",
                           "request": {"dispatch_id": saved_id},
                           "finished": {"status": "weak", "outcome": "INVALID"},
                           "final": {"status": "weak", "outcome": "INVALID", "log_status": "weak", "extra": {}, "code": 3},
                           "replies": [{"saved": str(saved_reply), "sha256": saved_reply_sha}],
                           "log_pending": [], "ack_pending": None, "reply_sha256": saved_reply_sha}
            (web_dir / f"{saved_id}.json").write_text(json.dumps(saved_state), encoding="utf-8")
            assert saved_web_result(cwd, saved_id, "chatgpt")["owner_outcome"] == "INVALID"
            saved_reply.write_text("tampered after receipt", encoding="utf-8")
            assert saved_web_result(cwd, saved_id, "chatgpt") is None, "a saved report hash mismatch must not settle COMPLETE/INVALID"
            saved_reply.write_text("validated invalid review body", encoding="utf-8")
            assert saved_web_result(cwd, "other-dispatch", "chatgpt") is None
            live = {"dispatches": [{"dispatch_id": saved_id, "provider": "chatgpt", "state": "finished:invalid",
                                     "terminal_outcome": "INVALID", "settlement_pending": False}]}
            replay = web_status_next({"dispatches": [{"dispatch_id": saved_id, "provider": "chatgpt",
                "state": "unsettled", "settlement_pending": True}]}, saved_id, cwd, "policy", "input", "saved-run")["action"]
            replay_key, _, _ = journal_intent(state_path(cwd, "saved-run"), replay)
            saved_checkpoint = json.loads(state_path(cwd, "saved-run").read_text(encoding="utf-8"))
            saved_checkpoint["actions"][replay_key].update(status="RUNNING", started_at=time.time() - 90)
            atomic_json(state_path(cwd, "saved-run"), saved_checkpoint)
            with unittest.mock.patch(__name__ + ".policy_snapshot", return_value=({}, "policy")), \
                 unittest.mock.patch("sle_policy._run_resource_events", return_value=([], [])), \
                 unittest.mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, json.dumps(live), "")) as run_mock:
                recovered = execute(cwd, "saved-run", replay)
            assert recovered["status"] == "DONE" and recovered.get("result", {}).get("settlement", {}).get("owner_outcome") == "INVALID", recovered
            assert run_mock.call_count == 1, "a settled replay intent recovers from the owner result without another collect call"
            lock_id = "web-lock-local"
            locked_owner = {**saved_state, "policy_run_id": "locked-run",
                            "request": {"dispatch_id": lock_id}}
            (web_dir / f"{lock_id}.json").write_text(json.dumps(locked_owner), encoding="utf-8")
            available_row = {"dispatch_id": lock_id, "provider": "chatgpt", "state": "unsettled",
                             "ack_pending": False, "send_uncertain": False, "send_state": "sent",
                             "replay_available": True, "settlement_pending": True, "terminal_outcome": None}
            replay_with_lock = web_status_next({"dispatches": [available_row]}, lock_id, cwd,
                                               "policy", "input", "locked-run")["action"]
            run_lock_key, _, _ = journal_intent(state_path(cwd, "locked-run"), replay_with_lock)
            live_row = {**available_row, "state": "finished:invalid", "settlement_pending": False,
                        "replay_available": False, "terminal_outcome": "INVALID"}
            responses = iter([
                subprocess.CompletedProcess([], 0, json.dumps({"dispatches": [live_row]}), ""),
            ])
            with unittest.mock.patch(__name__ + ".policy_snapshot", return_value=({}, "policy")), \
                 unittest.mock.patch("sle_policy._run_resource_events", return_value=([], [])), \
                 unittest.mock.patch("subprocess.run", side_effect=lambda *args, **kwargs: next(responses)) as run_mock, \
                 unittest.mock.patch(__name__ + ".journal_finish", side_effect=RecoveryBusy("injected journal contention")):
                uncertain = execute(cwd, "locked-run", replay_with_lock)
            assert uncertain["status"] == "UNRESOLVED_EXTERNAL_EFFECT" and uncertain.get("owner_result"), uncertain
            pending = json.loads(state_path(cwd, "locked-run").read_text(encoding="utf-8"))["actions"][run_lock_key]
            assert pending["status"] == "INTENT", "the failed checkpoint remains visibly reserved for reconciliation"
            with unittest.mock.patch(__name__ + ".policy_snapshot", return_value=({}, "policy")), \
                 unittest.mock.patch("sle_policy._run_resource_events", return_value=([], [])), \
                 unittest.mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0,
                     json.dumps({"dispatches": [live_row]}), "")) as reconcile_mock:
                settled = execute(cwd, "locked-run", replay_with_lock)
            assert settled["status"] == "DONE" and settled["result"]["settlement"]["owner_outcome"] == "INVALID"
            assert run_mock.call_count == 1 and reconcile_mock.call_count == 1, \
                "checkpoint lock recovery reconciles from the owner without repeating collect"
            intent_id = "web-owner-intent"
            intent_run = "owner-intent-run"
            intent_owner = {**saved_state, "policy_run_id": intent_run,
                            "request": {"dispatch_id": intent_id, "stage": "review"},
                            "recovery_actions": {}}
            (web_dir / f"{intent_id}.json").write_text(json.dumps(intent_owner), encoding="utf-8")
            intent_row = {**available_row, "dispatch_id": intent_id, "state": "unsettled",
                          "terminal_outcome": None, "replay_available": True, "settlement_pending": True}
            intent_action = web_status_next({"dispatches": [intent_row]}, intent_id, cwd,
                                            "policy", "intent-input", intent_run)["action"]
            intent_action_id = intent_action["action_id"]
            intent_payload_digest = digest({k: v for k, v in intent_action.items() if k != "action_id"})
            intent_owner["recovery_actions"][intent_action_id] = {
                "payload_digest": intent_payload_digest, "status": "INTENT", "dispatch_id": intent_id}
            (web_dir / f"{intent_id}.json").write_text(json.dumps(intent_owner), encoding="utf-8")
            intent_key, _, _ = journal_intent(state_path(cwd, intent_run), intent_action)
            settled_intent_result = {**intent_owner["final"], "dispatch_id": intent_id,
                                     "recovered": True, "recovery_action_id": intent_action_id}
            def settle_owner_intent(*args, **kwargs):
                intent_owner["recovery_actions"][intent_action_id].update(
                    status="SETTLED", result=settled_intent_result, exit_code=0)
                (web_dir / f"{intent_id}.json").write_text(json.dumps(intent_owner), encoding="utf-8")
                return subprocess.CompletedProcess([], 0, json.dumps(settled_intent_result), "")
            with unittest.mock.patch(__name__ + ".policy_snapshot", return_value=({}, "policy")), \
                 unittest.mock.patch("sle_policy._run_resource_events", return_value=([], [])), \
                 unittest.mock.patch("subprocess.run", side_effect=settle_owner_intent) as intent_mock:
                recovered_intent = execute(cwd, intent_run, intent_action)
            assert recovered_intent["status"] == "DONE" and recovered_intent["result"]["settlement"]["owner_outcome"] == "INVALID", \
                recovered_intent
            assert intent_mock.call_count == 1 and json.loads(state_path(cwd, intent_run).read_text(encoding="utf-8"))[
                "actions"][intent_key]["status"] == "DONE", \
                "matching owner INTENT must resume the same idempotent action after the crash window"
        finally:
            globals()["policy_snapshot"] = original
    import contextlib
    import io
    original_resume = resume
    resume_calls = []
    try:
        def busy_resume(cwd, ledger_run, policy_run_ids=None, host="codex"):
            raise RecoveryBusy("fixture journal lock contention")
        globals()["resume"] = busy_resume
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            code = main(["resume", "--cwd", str(tempfile.gettempdir()), "--ledger-run", "busy-ledger",
                         "--policy-run-id", "policy-a", "--policy-run-id", "policy-b", "--host", "gemini"])
        busy_result = json.loads(captured.getvalue())
        assert code == 3 and busy_result["status"] == "TRANSIENT", busy_result
        next_argv = busy_result["next_steps"][0]["argv"]
        assert busy_result["next_steps"][0]["side_effect"] is False, busy_result
        assert next_argv[5:] == ["--ledger-run", "busy-ledger", "--policy-run-id", "policy-a",
                                 "--policy-run-id", "policy-b", "--host", "gemini"], next_argv
        def recovered_resume(cwd, ledger_run, policy_run_ids=None, host="codex"):
            resume_calls.append((str(cwd), str(ledger_run), policy_run_ids, host))
            return {"status": "RESUMED"}
        globals()["resume"] = recovered_resume
        retried = io.StringIO()
        with contextlib.redirect_stdout(retried):
            retry_code = main(next_argv[2:])
        assert retry_code == 0 and json.loads(retried.getvalue())["status"] == "RESUMED", retried.getvalue()
        assert resume_calls == [(tempfile.gettempdir(), "busy-ledger", ["policy-a", "policy-b"], "gemini")], resume_calls
    finally:
        globals()["resume"] = original_resume
    print("sle_recovery self-check OK")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--cwd", type=Path, required=True)
    p.add_argument("--event-id", required=True)
    p.add_argument("--run-id")
    p.add_argument("--host", default="codex", choices=("codex", "claude", "gemini", "agy"))
    p = sub.add_parser("resume", help="重建指定 run 的 Council/Web 與 Goal Ledger 恢復狀態")
    p.add_argument("--cwd", type=Path, required=True)
    p.add_argument("--run-id", help="相容舊形式：同時當 ledger 與 policy run ID")
    p.add_argument("--ledger-run", type=Path, help="Goal Ledger run 名稱或目錄；可與政策鎖 ID 不同")
    p.add_argument("--policy-run-id", action="append", help="可重複；要恢復的 policy lock ID")
    p.add_argument("--host", default="codex", choices=("codex", "claude", "gemini", "agy"))
    e = sub.add_parser("execute")
    e.add_argument("--cwd", type=Path, required=True)
    e.add_argument("--run-id", required=True)
    e.add_argument("--plan-file", type=Path, required=True)
    e.add_argument("--action-id", required=True)
    e.add_argument("--timeout", type=int, default=60)
    w = sub.add_parser("watch")
    w.add_argument("--cwd", type=Path, required=True)
    w.add_argument("--target-type", choices=("council", "web"), required=True)
    w.add_argument("--target-id", required=True)
    w.add_argument("--deadline", type=float, required=True)
    w.add_argument("--timeout", type=float, required=True)
    w.add_argument("--run-id", help="同一派發所屬的鎖定 Policy run")
    h = sub.add_parser("finish-host-action")
    h.add_argument("--cwd", type=Path, required=True)
    h.add_argument("--run-id", required=True)
    h.add_argument("--action-id", required=True)
    h.add_argument("--receipt-file", type=Path, required=True)
    if argv == ["--self-check"]:
        return self_check()
    a = ap.parse_args(argv)
    try:
        if a.cmd == "plan":
            result = plan(a.cwd, a.event_id, a.run_id, a.host)
        elif a.cmd == "resume":
            ledger_run = a.ledger_run or a.run_id
            if not ledger_run:
                raise RecoveryError("resume 需要 --ledger-run；舊形式可用 --run-id")
            result = resume(a.cwd, ledger_run, a.policy_run_id, a.host)
        elif a.cmd == "watch":
            result = watch(a.cwd, a.target_type, a.target_id, a.deadline, a.timeout, a.run_id)
        elif a.cmd == "finish-host-action":
            result = finish_host_action(a.cwd, a.run_id, a.action_id, a.receipt_file)
        else:
            plan_doc = json.loads(a.plan_file.read_text(encoding="utf-8"))
            matches = [x for x in plan_doc.get("actions", []) if x.get("action_id") == a.action_id]
            result = execute(a.cwd, a.run_id, matches[0], a.timeout) if len(matches) == 1 else {"status": "CALLER_ERROR", "reason": "action id not uniquely present in plan"}
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except RecoveryBusy as exc:
        next_argv = [sys.executable, str(HERE / "sle_recovery.py"), "resume", "--cwd", str(a.cwd)]
        if a.cmd == "resume":
            if a.ledger_run:
                next_argv.extend(["--ledger-run", str(a.ledger_run)])
            elif a.run_id:
                next_argv.extend(["--run-id", a.run_id])
            for policy_run_id in (a.policy_run_id or []):
                next_argv.extend(["--policy-run-id", policy_run_id])
            if a.host != "codex":
                next_argv.extend(["--host", a.host])
        elif getattr(a, "run_id", None):
            recovery_run_id = a.run_id
            next_argv.extend(["--run-id", recovery_run_id])
        print(json.dumps({"schema": SCHEMA, "status": "TRANSIENT", "failure_class": "TRANSIENT",
                          "reason": str(exc), "next_steps": [{"argv": next_argv, "side_effect": False,
                                                                  "reason": "reconcile the persisted action after the journal lock clears"}]},
                         ensure_ascii=False))
        return 3
    except (RecoveryError, OSError, ValueError, KeyError) as exc:
        result = {"schema": SCHEMA, "status": "CALLER_ERROR", "failure_class": "CALLER_ERROR", "error": str(exc)}
        if "locked policy unavailable" in str(exc):
            policy_argv = [sys.executable, str(HERE / "sle_policy.py"), "show", "--cwd", str(a.cwd)]
            policy_run_id = getattr(a, "run_id", None)
            if policy_run_id:
                policy_argv.extend(["--run-id", policy_run_id])
            result["next_steps"] = [{"argv": policy_argv, "side_effect": False,
                                     "reason": "inspect the exact policy lock before replanning"}]
        print(json.dumps(result, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
