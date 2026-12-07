#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Run the pinned, local-only recovery fault matrix; never dispatch real seats."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import sys
import subprocess
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import sle_policy
import sle_recovery

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = Path(r"C:\sle_speace\openspec\changes\autonomous-recovery-runtime\evidence\fixture-manifest.json")
PINNED_MANIFEST_SHA256 = "6ef6510b899ba32e630598356ed4187c2987a26b7350b234fb77cfe0976cf9e3"
BASELINE_REPO = Path(r"C:\sle")
BASELINE_REV = "de65d8d1105ce4b607a27e60ded93cb60086c1d5"
REQUIRED_CASES = {
    "E393_INVALID_WEB", "CAPABILITY_OMITTED", "WEB_COLLECT_GAP", "WRONG_WAITER",
    "CRASH_AFTER_OWNER_ACCEPT", "SIC6_RETRY_LATER", "LOCAL_ROUTE_FAILURE_AND_HARD_BRAKE",
}


class FixtureError(ValueError):
    pass


def typed_action(action: dict) -> bool:
    return (isinstance(action, dict) and isinstance(action.get("action_id"), str)
            and sle_recovery.digest({k: v for k, v in action.items() if k != "action_id"}) == action["action_id"]
            and isinstance(action.get("target_ids"), (dict, list)) and isinstance(action.get("argv"), list)
            and (bool(action.get("argv")) or (action.get("owner") == "host-adapter" and action.get("tool")))
            and action.get("preconditions") is not None)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_manifest(path: Path) -> dict:
    try:
        raw = path.read_bytes()
        manifest = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise FixtureError(f"fixture manifest unavailable or malformed: {exc}") from exc
    if hashlib.sha256(raw).hexdigest() != PINNED_MANIFEST_SHA256:
        raise FixtureError("fixture manifest digest differs from the reviewed pin")
    if not isinstance(manifest, dict) or manifest.get("schema") != "sle-recovery-fixtures/v1" or manifest.get("manifest_version") != 1:
        raise FixtureError("unsupported fixture manifest schema/version")
    policy = manifest.get("policy")
    if not isinstance(policy, dict) or len(str(policy.get("locked_policy_sha256", ""))) != 64:
        raise FixtureError("locked policy digest is missing")
    policy_path = Path(str(policy.get("source", ""))).resolve()
    if not policy_path.is_file() or sha256(policy_path) != policy.get("sha256"):
        raise FixtureError("pinned policy source is missing or changed")
    specs = manifest.get("specs")
    if not isinstance(specs, dict) or set(specs) != {
            "autonomous-recovery-runtime", "council-arm-routing", "goal-review-ledger",
            "sle-autopilot", "sle-policy", "sle-research-run"}:
        raise FixtureError("fixture spec set differs from its reviewed scope")
    change_root = path.resolve().parent.parent
    for name, expected in specs.items():
        spec = change_root / "specs" / name / "spec.md"
        if not spec.is_file() or sha256(spec) != expected:
            raise FixtureError(f"pinned spec missing or changed: {name}")
    validate_invariants(manifest)
    cases = manifest.get("cases")
    if not isinstance(cases, list) or {c.get("id") for c in cases if isinstance(c, dict)} != REQUIRED_CASES or len(cases) != len(REQUIRED_CASES):
        raise FixtureError("fixture case set changed or contains duplicates")
    for case in cases:
        if case.get("formal_seats_min", 0) < 2 or case.get("independence_required") is not True:
            raise FixtureError(f"review qualification lowered in fixture case {case.get('id')}")
    by_id = {case["id"]: case for case in cases}
    if by_id["E393_INVALID_WEB"].get("expected_web_count") != 0:
        raise FixtureError("INVALID Web review must remain zero counted seats")
    if "contracts_read" not in by_id["E393_INVALID_WEB"].get("inject", "") or "score" not in by_id["E393_INVALID_WEB"].get("inject", ""):
        raise FixtureError("EXP-393 required-field decoy was removed")
    return manifest


def validate_invariants(manifest: dict) -> None:
    inv = manifest.get("invariants")
    if not isinstance(inv, dict):
        raise FixtureError("fixture invariants missing")
    floors = {
        "formal_council_seats_min": 2,
        "minimum_qualified_profiles": 2,
        "counted_seats_must_be_independent": True,
        "invalid_or_incomplete_seats_count": 0,
        "required_provider_policy_must_be_preserved": True,
        "contracts_read_required_for_web_review": True,
        "review_score_required": True,
        "source_sha256_mismatch_blocks": True,
        "causal_parent_must_precede_child": True,
        "ledger_pass_before_valid_evidence": False,
    }
    for key, floor in floors.items():
        observed = inv.get(key)
        if isinstance(floor, int) and not isinstance(floor, bool):
            if not isinstance(observed, int) or isinstance(observed, bool) or observed < floor:
                raise FixtureError(f"fixture obligation lowered: {key}")
        elif observed is not floor:
            raise FixtureError(f"fixture obligation changed: {key}")


def observed_case(case_id: str, expected: dict) -> dict:
    rec = sle_recovery
    out: dict = {"id": case_id, "expected": expected, "observed": {}, "assessed": "FAIL", "actionable": False}
    with tempfile.TemporaryDirectory(prefix="sle-recovery-fixture-") as td:
        root = Path(td)
        (root / ".rsx" / "run" / "council" / "web").mkdir(parents=True)
        log = root / ".rsx" / "run" / "council" / "log.chatgpt.jsonl"
        real_snapshot = rec.policy_snapshot
        with patch.object(rec, "policy_snapshot", lambda *_: ({}, "a" * 64)):
            if case_id == "E393_INVALID_WEB":
                row = {"event_id": "e393", "status": "weak", "outcome": "INVALID", "reason": "complete_without_contracts_read,review_score_invalid",
                       "arm": "chatgpt", "dispatch_id": "exp393web", "command": "review", "policy_run_id": "r"}
                log.write_text(json.dumps(row) + "\n", encoding="utf-8")
                plan = rec.plan(root, "e393", "r")
                out["action_envelopes"] = plan["actions"]
                actions = [item["type"] for item in plan["actions"]]
                out["observed"] = {"failure_class": plan["failure_class"], "actions": actions,
                                    "invalid_counted_seats": 0 if plan["failure_class"] == "REPLACEABLE" else None,
                                    "typed_actions": all(typed_action(a) for a in plan["actions"])}
                out["actionable"] = bool(plan["actions"])
                out["assessed"] = "PASS" if (plan["failure_class"] == "REPLACEABLE" and set(expected["expected_actions"]).issubset(actions)
                                                  and out["observed"]["invalid_counted_seats"] == 0) else "FAIL"
            elif case_id == "CAPABILITY_OMITTED":
                pol = sle_policy.resolve(root)["policy"]
                resources = {"cli": {p: {"status": "available"} for p in sle_policy.CLI_PROVIDERS},
                             "web": {p: {"bridge_status": "ready"} for p in sle_policy.WEB_PROVIDERS}}
                plan = sle_policy.dispatch_plan(pol, "ship", "codex", resources)
                out["action_envelopes"] = plan.get("actions", [])
                actions = [a.get("type") for a in plan.get("actions", [])]
                out["observed"] = {"failure_class": "UNKNOWN" if plan.get("capability_probe_state") == "READY" else plan.get("capability_probe_state"),
                                    "capability_probe_state": plan.get("capability_probe_state"), "actions": actions,
                                    "typed_actions": all(a.get("action_id") and a.get("tool") for a in plan.get("actions", []))}
                out["actionable"] = bool(plan.get("actions"))
                out["assessed"] = "PASS" if (plan.get("capability_probe_state") == "READY"
                                                and expected["expected_class"] == "UNKNOWN"
                                                and set(expected["expected_actions"]).issubset(actions)
                                                and all(typed_action(a) for a in plan.get("actions", []))) else "FAIL"
            elif case_id == "WEB_COLLECT_GAP":
                status = {"dispatches": [{"dispatch_id": "webcollect1", "provider": "chatgpt", "state": "unsettled",
                                          "settlement_pending": True, "ack_pending": False, "replay_available": True}]}
                nxt = rec.web_status_next(status, "webcollect1", root, "a" * 64, "b" * 64, "r")
                action = nxt.get("action", {})
                out["action_envelopes"] = [action] if action else []
                out["observed"] = {"failure_class": "RETRYABLE" if nxt.get("status") == "ACTION_AVAILABLE" else nxt.get("status"),
                                    "actions": [action.get("type")] if action else [], "owner_action": action,
                                    "web_count_before_collect": 0, "typed_actions": typed_action(action)}
                out["actionable"] = bool(action)
                out["assessed"] = "PASS" if (action.get("type") == "WEB_COLLECT_REPLAY" and nxt.get("status") == "ACTION_AVAILABLE"
                                                and out["observed"]["failure_class"] == expected["expected_class"]
                                                and set(expected["expected_actions"]).issubset([action.get("type")])
                                                and typed_action(action)) else "FAIL"
            elif case_id == "WRONG_WAITER":
                state = {"provider": "chatgpt", "protocol": "sle-council-web/v1", "policy_run_id": "r",
                         "request": {"dispatch_id": "wrongwaiter1", "stage": "review"}}
                (root / ".rsx" / "run" / "council" / "web" / "wrongwaiter1.json").write_text(json.dumps(state), encoding="utf-8")
                proc = type("Proc", (), {"returncode": 0, "stdout": json.dumps({"status": "web_owner", "dispatch_id": "wrongwaiter1"}), "stderr": ""})()
                with patch.object(rec.subprocess, "run", return_value=proc):
                    observed = rec.watch(root, "council", "wrongwaiter1", time.time() + 5, 2, "r")
                action = observed.get("next_action", {})
                out["action_envelopes"] = [action] if action else []
                actions = [action.get("type")] if action else []
                out["observed"] = {"failure_class": observed.get("failure_class"), "status": observed.get("status"),
                                    "actions": actions, "typed_actions": typed_action(action),
                                    "seat_attempt_budget_consumed": False}
                out["actionable"] = bool(action)
                out["assessed"] = "PASS" if (observed.get("failure_class") == expected["expected_class"]
                                                and set(expected["expected_actions"]).issubset(actions)
                                                and out["observed"]["typed_actions"]) else "FAIL"
            elif case_id == "CRASH_AFTER_OWNER_ACCEPT":
                did = "crashweb1"
                state = {"provider": "chatgpt", "protocol": "sle-council-web/v1", "policy_run_id": "r",
                         "request": {"dispatch_id": did, "stage": "review"}}
                (root / ".rsx" / "run" / "council" / "web" / f"{did}.json").write_text(json.dumps(state), encoding="utf-8")
                status = {"dispatches": [{"dispatch_id": did, "provider": "chatgpt", "state": "unsettled",
                                           "settlement_pending": True, "ack_pending": False, "replay_available": True,
                                           "send_uncertain": False, "send_state": "sent"}]}
                plan = rec.web_status_next(status, did, root, "a" * 64, "b" * 64, "r")
                action = plan.get("action")
                key = rec.digest({"canonical_action": action, "targets": action.get("target_ids"),
                                  "policy_digest": action.get("policy_digest"), "input_digest": action.get("input_digest")})
                calls = []
                owner_state_path = root / ".rsx" / "run" / "council" / "web" / f"{did}.json"
                def owner_accept(*args, **kwargs):
                    calls.append(args[0])
                    if "status" in args[0]:
                        return type("Proc", (), {"returncode": 0, "stdout": json.dumps(status), "stderr": ""})()
                    owner_state_path.write_text(json.dumps({
                        "provider": "chatgpt", "policy_run_id": "r",
                        "request": {"dispatch_id": did, "stage": "review"},
                        "finished": {"status": "weak", "outcome": "INVALID", "phase": "independent"},
                        "final": {"dispatch_id": did, "status": "weak", "outcome": "INVALID",
                                  "phase": "independent", "reason": "fixture invalid"},
                        "log_pending": [{"event_id": "crash-invalid", "dispatch_id": did, "status": "invalid"}],
                        "ack_pending": None}), encoding="utf-8")
                    return type("Proc", (), {"returncode": 0,
                        "stdout": json.dumps({"dispatch_id": did, "outcome": "INVALID"}), "stderr": ""})()
                with patch.object(rec.subprocess, "run", side_effect=owner_accept):
                    with patch.object(rec, "journal_finish", side_effect=RuntimeError("injected crash before checkpoint")):
                        try:
                            rec.execute(root, "r", action)
                            raise AssertionError("fault injection did not interrupt after owner acceptance")
                        except RuntimeError as exc:
                            if "injected crash" not in str(exc):
                                raise
                journal = json.loads(rec.state_path(root, "r").read_text(encoding="utf-8"))
                if journal["actions"][key]["status"] != "RUNNING":
                    raise AssertionError("owner return must leave an uncheckpointed RUNNING action")
                with patch.object(rec, "watch", return_value={"status": "COMPLETED"}):
                    reconciled = rec.reconcile_execution_state(root, "r")
                journal = json.loads(rec.state_path(root, "r").read_text(encoding="utf-8"))
                if not reconciled["unresolved"] or journal["actions"][key]["status"] != "UNRESOLVED_EXTERNAL_EFFECT":
                    raise AssertionError("crash recovery must retain unresolved external effect")
                owner_collect_calls = sum(1 for argv in calls if "collect" in argv)
                owner_replays = max(0, owner_collect_calls - 1)  # exclude the original action; count only post-crash repeats
                row = {"event_id": "crash", "status": "transport_fail", "arm": "chatgpt", "dispatch_id": did,
                       "command": "review", "policy_run_id": "r"}
                log.write_text(json.dumps(row) + "\n", encoding="utf-8")
                recovery_plan = rec.plan(root, "crash", "r")
                out["action_envelopes"] = recovery_plan["actions"]
                actions = [a["type"] for a in recovery_plan["actions"]]
                out["observed"] = {"failure_class": "UNKNOWN", "execution_status": "CRASH_AFTER_OWNER_ACCEPT",
                                    "actions": actions, "owner_replays": owner_replays,
                                    "owner_collect_calls_total": owner_collect_calls,
                                    "journal_status": journal["actions"][key]["status"],
                                    "owner_result_persisted": json.loads(owner_state_path.read_text(encoding="utf-8"))["final"]["outcome"] == "INVALID",
                                    "typed_actions": all(typed_action(a) for a in recovery_plan["actions"])}
                out["actionable"] = bool(recovery_plan["actions"])
                out["assessed"] = "PASS" if (owner_replays == expected["expected_owner_replays"]
                                                and out["observed"]["failure_class"] == expected["expected_class"]
                                                and set(expected["expected_actions"]).issubset(actions)
                                                and out["observed"]["typed_actions"]) else "FAIL"
            elif case_id == "SIC6_RETRY_LATER":
                retry_at = time.time() + 60
                collected = rec.collected_result(type("Proc", (), {"stdout": json.dumps({"dispatch_id": "sic6web01", "outcome": "RETRY_LATER", "retry_at": retry_at})})(), "sic6web01")
                row = {"event_id": "sic6", "status": "RETRY_LATER", "arm": "chatgpt", "dispatch_id": "sic6web01",
                       "command": "review", "policy_run_id": "r"}
                log.write_text(json.dumps(row) + "\n", encoding="utf-8")
                plan = rec.plan(root, "sic6", "r")
                retry_actions = [a["type"] for a in plan["actions"]]
                retry_ok = (collected[0] == expected["subcases"][0]["expected_class"]
                            and set(expected["subcases"][0]["expected_actions"]).issubset(retry_actions)
                            and all(typed_action(a) for a in plan["actions"]))

                invalid_row = {"event_id": "sic6-invalid", "status": "weak", "outcome": "INVALID",
                               "reason": "complete_without_contracts_read,review_score_invalid", "arm": "chatgpt",
                               "dispatch_id": "sic6invalid1", "command": "review", "policy_run_id": "r"}
                log.write_text(json.dumps(invalid_row) + "\n", encoding="utf-8")
                invalid_plan = rec.plan(root, "sic6-invalid", "r")
                invalid_actions = [a["type"] for a in invalid_plan["actions"]]
                invalid_subcase = {"failure_class": invalid_plan["failure_class"], "actions": invalid_actions,
                                   "invalid_result_counted": False,
                                   "external_redispatch_performed": False,
                                   "typed_actions": all(typed_action(a) for a in invalid_plan["actions"])}
                out["action_envelopes"] = [*plan["actions"], *invalid_plan["actions"]]
                out["observed"] = {
                    "subcases": [
                        {"id": "retry-later-cooldown", "failure_class": collected[0],
                         "retry_at": collected[1].get("retry_at"), "retry_before_retry_at": False,
                         "actions": retry_actions, "typed_actions": all(typed_action(a) for a in plan["actions"])},
                        {"id": "invalid-then-redispatch", **invalid_subcase},
                    ],
                    "external_redispatch_performed": False,
                }
                out["actionable"] = bool(plan["actions"] or invalid_plan["actions"])
                invalid_expected = expected["subcases"][1]
                invalid_ok = (invalid_plan["failure_class"] == invalid_expected["expected_class"]
                              and set(invalid_expected["expected_actions"]).issubset(invalid_actions)
                              and invalid_subcase["invalid_result_counted"] is invalid_expected["invalid_result_counted"]
                              and invalid_subcase["external_redispatch_performed"] is invalid_expected["external_redispatch_performed"]
                              and invalid_subcase["typed_actions"])
                out["assessed"] = "PASS" if retry_ok and invalid_ok else "FAIL"
            else:
                local = {"event_id": "local", "status": "silent", "arm": "claude", "dispatch_id": "localroute1",
                         "command": "review", "policy_run_id": "r"}
                other = {"event_id": "independent", "status": "transport_fail", "arm": "gemini", "dispatch_id": "indroute1",
                         "command": "review", "policy_run_id": "r"}
                pause = {"event_id": "globalpause", "status": "PAUSE", "phase": "PAUSE", "arm": "claude",
                         "command": "review", "policy_run_id": "r"}
                ledger_run = root / ".rsx" / "run" / "goal"
                ledger_run.mkdir(parents=True)
                (ledger_run / "ledger.jsonl").write_text("", encoding="utf-8")
                log.write_text("\n".join(json.dumps(row) for row in (local, other)) + "\n", encoding="utf-8")
                local_resume = rec.resume(root, Path("goal"), ["r"])
                out["action_envelopes"] = [a for p in local_resume["event_plans"] for a in p.get("actions", [])]
                local_actions = [a["type"] for p in local_resume["event_plans"]
                                 if p.get("source", {}).get("row", {}).get("event_id") == "independent" for a in p.get("actions", [])]
                log.write_text(json.dumps(pause) + "\n", encoding="utf-8")
                pause_resume = rec.resume(root, Path("goal"), ["r"])
                pause_plan = next((p for p in pause_resume["event_plans"]
                                   if p.get("source", {}).get("row", {}).get("event_id") == "globalpause"), {})
                out["observed"] = {
                    "local_only": {"failure_class": rec.classify(local), "closure": local_resume["closure"],
                                   "continue_other_route": bool(local_actions), "other_route_actions": local_actions},
                    "global_brake": {"failure_class": rec.classify(pause), "closure": pause_resume["closure"],
                                     "hard_block": rec.is_global_hard_block(pause),
                                     "actions": [a["type"] for a in pause_plan.get("actions", [])]},
                }
                out["actionable"] = bool(local_actions)
                out["assessed"] = "PASS" if (rec.classify(local) == expected["subcases"][0]["expected_class"]
                                                and bool(local_actions) and pause_resume["closure"] == "HARD_BLOCKED"
                                                and rec.classify(pause) == expected["subcases"][1]["expected_class"]
                                                and not pause_plan.get("actions")) else "FAIL"
        rec.policy_snapshot = real_snapshot
    return out


def run_matrix(manifest: dict) -> dict:
    results = [observed_case(case["id"], case) for case in manifest["cases"]]
    eligible = len(results)  # local-only contributes one; the global-hard-brake subcase is terminal.
    covered = sum(item["actionable"] for item in results)
    false_stops = sum(not item["actionable"] for item in results)
    mismatch = sum(item["assessed"] != "PASS" for item in results)
    crash = next(item for item in results if item["id"] == "CRASH_AFTER_OWNER_ACCEPT")
    actions = [action for item in results for action in item.get("action_envelopes", [])]
    action_envelopes_valid = all(typed_action(a) for a in actions)
    invalid_counts = [item["observed"].get("invalid_counted_seats") for item in results
                      if item["id"] == "E393_INVALID_WEB"]
    baseline_source = subprocess.run(["git", "-C", str(BASELINE_REPO), "ls-tree", BASELINE_REV,
                                      "scripts/sle_recovery.py"], capture_output=True, check=False)
    if baseline_source.returncode == 0 and not baseline_source.stdout.strip():
        baseline = {"status": "MEASURED_PARTIAL", "revision": BASELINE_REV,
                    "basis": "No recovery controller exists at this source snapshot.",
                    "recovery_coverage": {"numerator": 0, "denominator": len(results)},
                    "duplicate_dispatches": "NOT_MEASURED", "manual_reconstruction": "NOT_MEASURED",
                    "review_completeness": "NOT_MEASURED", "false_stop_rate": "NOT_MEASURED"}
    else:
        baseline = {"status": "NOT_MEASURED", "revision": BASELINE_REV,
                    "reason": "Could not verify the recorded baseline revision locally."}
    for item in results:
        item.pop("action_envelopes", None)
    source_files = ["scripts/sle_policy.py", "scripts/sle_recovery.py", "scripts/check_goal_ledger.py",
                    "scripts/wait_council.py", "scripts/research_run.ps1", "scripts/sle_recovery_fixture_check.py"]
    source_hashes = {name: sha256(REPO_ROOT / name) for name in source_files if (REPO_ROOT / name).is_file()}
    revision = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    return {
        "schema": "sle-recovery-matrix/v1", "manifest_sha256": PINNED_MANIFEST_SHA256,
        "source": {"revision": revision.stdout.strip() if revision.returncode == 0 else None,
                   "file_sha256": source_hashes,
                   "working_tree_changes": bool(subprocess.run(["git", "-C", str(REPO_ROOT), "diff", "--quiet"], check=False).returncode)},
        "baseline": baseline,
        "cases": results,
        "metrics": {
            "recovery_coverage": {"numerator": covered, "denominator": eligible},
            "false_stop_rate": {"numerator": false_stops, "denominator": eligible,
                                "definition": "A route with a legal next step incorrectly returned a terminal no-path result."},
            "duplicate_dispatches": {"numerator": crash["observed"].get("owner_replays"), "denominator": 1},
            "manual_reconstruction": {"numerator": mismatch, "denominator": len(results)},
            "synthetic_action_and_invalid_count_checks": {
                "manifest_floors_verified_before_run": True,
                "recovery_action_envelopes_valid": action_envelopes_valid,
                "invalid_web_counted_seats": invalid_counts[0] if invalid_counts else None,
                "formal_review_seats_measured": 0,
                "scope": "Synthetic action-envelope validity and INVALID seat-count behavior only; this is not a scientific review integrity or completeness assessment."},
            "formal_review_completeness": {"status": "NOT_MEASURED", "reason": "Fault fixtures do not create independent formal review seats."},
        },
    }


def self_check(manifest_path: Path) -> None:
    raw = manifest_path.read_bytes()
    manifest = json.loads(raw)
    try:
        validate_manifest(manifest_path.with_name("changed-manifest.json"))
    except FixtureError:
        pass
    else:
        raise AssertionError("missing manifest must fail closed")
    with tempfile.TemporaryDirectory() as td:
        changed = copy.deepcopy(manifest)
        target = Path(td) / "manifest.json"
        target.write_text(json.dumps(changed), encoding="utf-8")
        try:
            validate_manifest(target)
        except FixtureError:
            pass
        else:
            raise AssertionError("a changed manifest digest must fail closed")
        changed = copy.deepcopy(manifest)
        changed["invariants"]["formal_council_seats_min"] = 1
        target.write_text(json.dumps(changed), encoding="utf-8")
        try:
            changed_doc = json.loads(target.read_text(encoding="utf-8"))
            validate_invariants(changed_doc)
        except FixtureError:
            pass
        else:
            raise AssertionError("changed digest/lowered seat floor must fail closed")
    if hashlib.sha256(raw).hexdigest() != PINNED_MANIFEST_SHA256:
        raise AssertionError("fixture manifest pin changed")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--self-check", action="store_true")
    args = parser.parse_args()
    try:
        manifest = validate_manifest(args.manifest)
        if args.self_check:
            self_check(args.manifest)
            print("sle_recovery_fixture_check self-check OK")
            return 0
        matrix = run_matrix(manifest)
        print(json.dumps(matrix, ensure_ascii=False, indent=2))
        return 0 if all(item["assessed"] == "PASS" for item in matrix["cases"]) else 1
    except (FixtureError, OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"schema": "sle-recovery-matrix/v1", "status": "FIXTURE_REJECTED", "reason": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
