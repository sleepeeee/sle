#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Provider-neutral persistence and command lifecycle primitives for web seats.

Transport, seat identity, protocol validation, and error types are supplied by
the seat module. This module intentionally knows nothing about a browser or a
provider's credentials.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterator

WEB_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .-]{0,63}")
WEB_EFFORTS = ("low", "medium", "high")


def web_model(seat: str) -> dict:
    """只讀使用者偏好，專案內容不能替使用者改網頁模型。"""
    path = Path.home() / ".sle" / "web-models.json"
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(config, dict) or config.keys() - {"chatgpt", "gemini_web"}:
        raise ValueError("invalid web-models.json")
    if seat not in config:
        return {}
    entry = config[seat]
    if (not isinstance(entry, dict) or set(entry) != {"model", "effort"}
            or not isinstance(entry["model"], str) or not WEB_MODEL_RE.fullmatch(entry["model"])
            or entry["effort"] not in WEB_EFFORTS):
        raise ValueError(f"invalid web-models.json: {seat}")
    return entry


_DID = re.compile(r"[A-Za-z0-9_.-]{8,64}")
_gateway_dispatch = threading.local()

# Only these proven channel failures (not arbitrary local input errors) activate Web fallback.
WEB_UNAVAILABLE_BEFORE_SEND = {"gemini_web": frozenset({"web_model_unavailable", "web_page_budget_exhausted"})}
REPLAN_HINT = ("選配網頁席無回覆，重讀原任務、宿主與階段的 dispatch-plan。保留已完成席，"
               "只按原輪與現行授權補缺。依計畫派其他可用 CLI，確實不可用時由全新獨立宿主子代理補足。"
               "選配網頁另按政策派遣與備援，CLI 派遣與補位無須等待網頁。"
               "不得替換具名必要席、降低席數或重複計席。")


@contextmanager
def gateway_dispatch_context(research_run: str | None = None, ledger_anchor: dict | None = None, *, natural=False):
    """Mark only the in-process provider call made by the policy gateway.

    `ledger_anchor` ({"sha256", "lines"}) is the ledger prefix that passed Direct Seat preflight; the initial
    reservation binds to it, so a freeze/final-check between preflight and send refuses the send."""
    previous = getattr(_gateway_dispatch, "active", False)
    previous_run = current_research_run()
    previous_natural = natural_review()
    _gateway_dispatch.natural = natural and not research_run
    previous_anchor = getattr(_gateway_dispatch, "ledger_anchor", None)
    _gateway_dispatch.active = True
    _gateway_dispatch.research_run = research_run
    _gateway_dispatch.ledger_anchor = ledger_anchor if research_run else None
    try:
        yield
    finally:
        _gateway_dispatch.active = previous
        _gateway_dispatch.research_run = previous_run
        _gateway_dispatch.natural = previous_natural
        _gateway_dispatch.ledger_anchor = previous_anchor


def current_research_run() -> str | None:
    return getattr(_gateway_dispatch, "research_run", None)


def current_ledger_anchor() -> dict | None:
    return getattr(_gateway_dispatch, "ledger_anchor", None)


@contextmanager
def _operation(a):
    """在取送出權時仍可讀取本次派發或補件的專案，不能拿橋接程式的工作目錄當政策來源。"""
    previous = getattr(_gateway_dispatch, "operation", None)
    _gateway_dispatch.operation = a
    try:
        yield
    finally:
        _gateway_dispatch.operation = previous


def _request_stage(state: dict) -> str:
    """舊件明載單項動作，缺階段或與原決策矛盾不能當舊件。"""
    import sle_policy
    request = state["request"]
    stage = sle_policy.norm_command(request.get("stage") or "")
    if state.get("research_run"):
        import direct_seat
        try:
            packet = _packet(Path(state["research_run"]), request["dispatch_id"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError("policy_denied: 缺原派件封包，階段未核實") from exc
        command = sle_policy.norm_command(request.get("command"))
        kind = _KIND_OF_COMMAND.get(command)
        if not kind:
            raise ValueError("policy_denied: 研究派件缺單項動作")
        if "purpose" in packet:
            purpose = packet["purpose"]
            if (not isinstance(purpose, dict) or purpose.get("kind") != kind
                    or kind not in direct_seat.STAGE_KIND.get(purpose.get("stage"), ())):
                raise ValueError("policy_denied: 派遣階段或動作與封存用途不符")
        elif not stage:
            stage = command  # 用途欄出現前的歷史單項派件
        # 舊版只派單項。新件另有封存的政策階段，不能用可變的請求狀態補值。
        sealed = [obj["policy_stage"] for obj in packet["objects"] if "policy_stage" in obj]
        if sealed and ("purpose" not in packet or sealed != [
                direct_seat.ROUND_PHASE.get(purpose["stage"], command) if kind != "muse" else command]):
            raise ValueError("policy_denied: 封存階段與用途不符")
        if (sealed or [command]) != [stage]:
            raise ValueError("policy_denied: 派遣階段與封包不符")
    decision = (state.get("resource_observation") or {}).get("decision") or {}
    if (not stage or decision.get("stage", stage) != stage
            or any(part not in sle_policy.COMMANDS_BY_STAGE.get(stage, ())
                   for part in sle_policy.norm_command(request.get("command", stage)).split("+"))):
        raise ValueError("policy_denied: 原派件階段或動作不明，請核對原件")
    return stage


def _check_send_permission(state: dict | None = None, *, cwd: Path | None = None) -> None:
    a = getattr(_gateway_dispatch, "operation", None)
    if a is None and cwd is None:  # 純預約／對帳工具沒有進入 adapter 的傳輸操作
        return
    import sle_policy
    try:
        if state is None:
            # 原始派發沿用同一份閘道憑據。送出前重核政策、硬停、形態及觀測效期，不重探。
            why = authorize_dispatch(a, a.policy_seat)
        else:
            request = state.get("request") or {}
            seat = state_owner(state)
            stage = _request_stage(state)
            run_id = state.get("policy_run_id")
            project = cwd or a.cwd
            original = sle_policy.resolve(project, run_id=run_id, active=True)
            if run_id and state.get("policy_sha") and original["sha"] != state["policy_sha"]:
                raise ValueError("policy_denied: 補件政策與原派發不符")
            pol = original["policy"]
            policies = sle_policy.dispatch_policies(pol, project, run_id)
            if why := sle_policy.dispatch_permission(pol, seat, stage, cwd=project, run_id=run_id):
                raise ValueError(f"policy_denied: {why}")
            host = original.get("host") or ((state.get("resource_observation") or {}).get("decision") or {}).get("host")
            observation = None
            if any(sle_policy.web_dispatch_guards(policies, seat, stage)):
                if not run_id or host not in sle_policy.HOST_SELF_ARM:
                    raise ValueError("policy_denied: 補件缺原任務或主持者")
                if cwd is not None:  # 補件準備時才可探測，送出權檢查只消費本次觀測。
                    observation = sle_policy.web_observation(policies, project, run_id, stage)
                    if a is not None:
                        a._supplement_observation = observation
                else:
                    observation = getattr(a, "_supplement_observation", None)
                if why := _observation_problem(observation, run_id):
                    raise ValueError(f"policy_denied: {why}")
            why = sle_policy.check_web_dispatch(pol, seat, request.get("command") or stage, False, stage,
                                                host=host or "claude", resource_observation=observation,
                                                run_id=run_id, cwd=project, allow_probe=False)
    except sle_policy.PolicyError as exc:
        raise ValueError(f"policy_denied: {exc}") from exc
    if why:
        raise ValueError(f"policy_denied: {why}")


def check_research_supplement(cwd: Path, state: dict, a, message: str, error_type: type[Exception],
                              exposure: bool = True) -> None:
    """Policy, hard-brake and input-version checks for every research follow-up; `exposure` (blind-seat leak check
    against other seats' reports) applies only to independent-phase evidence, never to a cross_review."""
    try:
        _check_send_permission(state, cwd=cwd)
    except ValueError as exc:
        raise error_type(str(exc)) from exc
    if not (run := state.get("research_run")):
        return
    from direct_seat import check_web_supplement

    try:
        with gateway_dispatch_context(run):  # CAS 根由本派發的研究 run 決定
            digests = input_digests(a)
        check_web_supplement(cwd, Path(run), state, digests, message, exposure=exposure)
    except SystemExit as exc:
        raise error_type(str(exc)) from exc


def invoke_transport(transport: Callable, argv: list[str], cwd: str, timeout_s: int) -> dict:
    """Call an injected seat transport using the shared argv/cwd/timeout shape."""
    return transport(argv, cwd, timeout_s)


def build_log_row(state: dict, *, seat: str, source: str, now: str, duplicate: int = 0, **fields) -> dict:
    """Build a provider-labelled council row while keeping timestamp semantics shared."""
    request = state["request"]
    started = datetime.fromisoformat(state["started"])
    if fields.get("status") == "dispatch_start":
        timestamp = started + timedelta(microseconds=duplicate)
    else:
        state["row_n"] = state.get("row_n", 0) + 1
        timestamp = started - timedelta(microseconds=state["row_n"])
    record = {"event_id": uuid.uuid4().hex,
              "ts": timestamp.isoformat(), "started": state["started"], "arm": seat, "command": request["command"],
              **({"policy_sha": state["policy_sha"], "policy_run_id": state.get("policy_run_id")} if state.get("policy_sha") else {}),
              "session": state.get("session", ""), "change": request["change"], "round": request["round"],
              "dispatch_id": request["dispatch_id"], "phase": state["expected_phase"], "conv_url": state.get("conv_url"),
              **({"resource_observation": state["resource_observation"]} if state.get("resource_observation") else {}),
              "source": source, **fields}
    if request.get("continuation"):
        record.update(continuation=True, prior_dispatch_id=request.get("prior_dispatch_id"))
    if request.get("stage"):
        record["stage"] = request["stage"]
    if fields.get("status") != "dispatch_start":
        record.setdefault("finished_at", now)
        read_stats = state.get("read_stats") or {}
        record.setdefault("reads", read_stats.get("read", 0))
        record.setdefault("r429", read_stats.get("r429", 0))
    if state.get("research_run") and record.get("status") == "ok" and record.get("outcome") == "COMPLETE":
        capture_authorization(state, record, source, record["finished_at"], record["command"])
    return record


def capture_authorization(state, record, source, completed_at, command=None, *, cwd=None):
    """封存時核對。格式不影響授權證據，事後確認不得補寫。"""
    if state.get("research_run") or natural_reply(state):
        import check_goal_ledger as ledger
        import direct_seat
        import sle_policy
        try:
            stage = _request_stage(state)
            if not state.get("research_run"):
                start = {"run_id": state["policy_run_id"], "policy_digest": state["policy_sha"]}
                if not cwd or not all(start.values()):
                    raise ValueError("缺原派件政策")
                auth = direct_seat._completion_authorization(
                    Path(cwd), start, source, state["request"]["command"], ledger._ts(completed_at), policy_stage=stage)
                auth["received_at"] = auth.pop("completed_at", completed_at)
                record["completion_authorization"] = auth
                return
            run = Path(state["research_run"]).resolve()
            if command is None:
                if (run / "ledger.jsonl").exists():
                    return
                record["received_at"] = completed_at
                command = state["request"]["command"]
            if command not in state["request"]["command"].split("+"):
                raise ValueError("回程與原動作不符")
            record["completion_authorization"] = direct_seat._completion_authorization(
                run.parents[2], ledger.transport_context(run), source, _KIND_OF_COMMAND.get(command, command),
                ledger._ts(completed_at), policy_stage=stage)
            if native_research(state):
                auth = record["completion_authorization"]
                auth["received_at"] = auth.pop("completed_at", completed_at)  # 只觀察到收件，不能推定網站產生時間
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, sle_policy.PolicyError):
            record["completion_authorization"] = {"status": "unknown", "basis": "完成時授權無法核對，保留回程原件"}


def is_cas_object(path, run_text: str | None = None) -> bool:
    """True only for a file under THIS research run's content-addressed store; a folder that is merely named cas-v1 is not."""
    run_text = run_text or current_research_run()
    if not run_text:
        return False
    try:
        root = (Path(run_text).resolve().parent.parent / "evidence" / "cas-v1").resolve()
        return root in Path(path).resolve().parents
    except (OSError, ValueError):
        return False


def input_digests(a) -> dict:
    """本次派發實際送出的輸入檔（--attach／context／inventory）的 {絕對路徑: sha256}，記進 state：之後 direct seat 的證據 manifest
    必須是它的子集，才能證明審查者收到的就是這個版本。"""
    out = {}
    for path in [*(getattr(a, "attach", None) or []), getattr(a, "context_file", None),
                 getattr(a, "inventory_file", None), getattr(a, "evidence_file", None)]:
        if path and Path(path).is_file():
            resolved = Path(path).resolve()
            digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
            if is_cas_object(resolved) and resolved.name != digest:
                raise ValueError(f"CAS input changed before dispatch: {resolved}")
            out[str(resolved)] = digest
    return out


def research_names(dispatch_id: str) -> dict[str, str] | None:
    """原鎖與送件預檢決定入口。還原授權材料的檔名，不帶出目錄。"""
    anchor = current_ledger_anchor()
    if not current_research_run() or not (anchor or {}).get("task_digest"):
        return None
    import check_goal_ledger as ledger
    run = Path(current_research_run())
    if ledger.trust_context(run)["task_digest"] != anchor["task_digest"]:
        raise ValueError("研究派件與原任務不符")
    names, used = {}, set()
    for row in _packet(run, dispatch_id)["objects"]:
        path = row["object_path"]
        source = Path(row["source_path"])
        if not ledger._cas_verify(run, row) or not source.is_absolute() or source.name in ("", ".", ".."):
            raise ValueError("研究材料無法核實")
        name = re.sub(r"[^\w.() -]", "_", source.name)
        if path in names:
            # 相同位元組只傳一次，保留兩個名稱讓讀者對照。
            name = names[path] + "、" + name
        while name.casefold() in used:
            name = "另份-" + name
        names[path] = name
        used.add(name.casefold())
    return names


def research_prompt(a, evidence: str) -> str:
    parts = (a.mission, a.task, a.focus, evidence, "請根據提供的材料獨立判斷。若有疑問、反例或沒讀到的部分，請直接說明。")
    return "\n\n".join(dict.fromkeys(s.strip() for s in parts if s and s.strip()))


def natural_review():
    return getattr(_gateway_dispatch, "natural", False)


def review_prompt(a, evidence):
    scope = f"由 {a.base_sha} 至 {a.head_sha}" if a.base_sha else f"為快照 {a.head_sha}"
    return (f"請獨立審查 {a.target_repo} 的 {a.change}，{a.stage} 第 {a.round} 輪，"
            f"工作為 {a.command}。範圍{scope}。SLE 契約為 {a.sle_repo}@{a.sle_sha}。"
            "請說明實讀範圍、判斷和可核對的依據。漂移請找連帶影響及漏改處。\n\n"
            + research_prompt(a, evidence))


def engineering_question(cwd, state):
    path = state_path(Path(cwd), state["request"]["dispatch_id"], ValueError).with_suffix(".request.md")
    if path.is_symlink() or not path.is_file():
        raise ValueError("找不到原派件")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != state["request_sha256"]:
        raise ValueError("原派件已變更，請核對原對話")
    return raw.decode()


def natural_reply(state):
    return native_research(state) or (not state.get("research_run") and state.get("natural_reply") is True)


def native_research(state: dict) -> bool:
    """讀送出當時封存的契約。舊派件不因升級而改道。"""
    objects = state.get("transport_evidence_objects")
    return bool(state.get("research_run") and objects and objects[0].get("native_research") is True)


def _packet(run: Path, dispatch_id: str) -> dict:
    import check_goal_ledger as ledger
    packet = json.loads(ledger._cas_packet_path(run, dispatch_id).read_text(encoding="utf-8"))
    if (packet.get("schema") != "sle-evidence-packet/cas-v1" or packet.get("dispatch_id") != dispatch_id
            or not isinstance(packet.get("objects"), list)
            or packet.get("manifest_sha256") != ledger._v2_manifest_digest(packet["objects"])):
        raise ValueError("dispatch requires the matching immutable evidence packet")
    return packet


def capture_transport(dispatch_id: str, payload: str, input_digests: dict, provider: str,
                      payload_id: str = "request", *, names: dict | None = None) -> list[dict]:
    """Pin the exact Web request body and its attachments for new v2 research runs."""
    run_text = current_research_run()
    if not run_text:
        return []
    import check_goal_ledger as ledger
    run = Path(run_text).resolve()
    context = ledger.transport_context(run)
    if context.get("evidence_store") != "cas-v1":
        return []
    parents = [context["event_id"]] if context.get("event_id") else []
    objects = [ledger._cas_capture_bytes(run, payload.encode("utf-8"),
                source_path=f"transport://{provider}/{dispatch_id}/{payload_id}",
                display_name=f"{dispatch_id}.{payload_id}.md", dispatch_id=dispatch_id, parents=parents)]
    if names is not None:
        if context.get("governance") != "trust" or set(names) != set(input_digests) or payload_id != "request":
            raise ValueError("研究派件輸入與封存不符")
        objects[0]["native_research"] = True
    for path, expected in input_digests.items():
        descriptor = ledger._cas_capture(run, Path(path), dispatch_id=dispatch_id, parents=parents)
        if names is not None:
            descriptor["display_name"] = names[path]
        if descriptor["sha256"] != expected:
            raise ValueError(f"Web input changed while transport snapshot was captured: {path}")
        objects.append(descriptor)
    if any(not ledger._cas_verify(run, row) for row in objects):
        raise ValueError("Web transport CAS verification failed before provider invocation")
    return objects


def verify_transport(dispatch_id: str, objects: list[dict]) -> None:
    """Recheck immutable payload and live attachment sources at the provider boundary."""
    run_text = current_research_run()
    if not run_text or not objects:
        return
    import check_goal_ledger as ledger
    run = Path(run_text).resolve()
    for row in objects:
        source = row.get("source_path", "")
        if (row.get("dispatch_id") != dispatch_id or not ledger._cas_verify(run, row)
                or (not str(source).startswith("transport://")
                    and (not Path(source).is_file() or ledger._sha(Path(source)) != row.get("sha256")))):
            raise ValueError(f"Web transport evidence changed before provider invocation: {source}")


def transport_payload(objects: list[dict], source_path: str) -> str:
    """The exact request body: ONE read of its CAS object, digest-checked on that buffer, decoded from that same buffer,
    so what is verified is what is delivered (a swap between a verify and a second read cannot reach the provider)."""
    import check_goal_ledger as ledger
    row = next((row for row in objects if row.get("source_path") == source_path), None)
    run_text = current_research_run()
    data = ledger._cas_object_bytes(Path(run_text).resolve(), row) if row and run_text else None
    if data is None:
        raise ValueError(f"exact transport payload missing or corrupt: {source_path}")
    return data.decode("utf-8")


def stage_transport(dispatch_id: str, objects: list[dict], attempt_key: str) -> dict[str, str]:
    """Materialize verified CAS bytes into create-only, read-only files that a path-only bridge reads.

    Returns {source_path: staged_path}. The bridge never opens the mutable source path; `verify_staged`
    re-hashes these files after the provider call. shortcut: a write-and-restore of the private staging file
    inside the send window is not detectable without a bridge-side digest receipt."""
    run_text = current_research_run()
    if not run_text or not objects:
        return {}
    import check_goal_ledger as ledger
    run = Path(run_text).resolve()
    root = run.parent.parent / "evidence" / "transport-staging" / dispatch_id / attempt_key
    staged = {}
    for index, row in enumerate(objects):
        if row.get("dispatch_id") != dispatch_id or not ledger._cas_verify(run, row):
            raise ValueError(f"Web transport CAS object missing or corrupt: {row.get('source_path')}")
        name = Path(str(row.get("display_name") or "")).name
        if not name:
            raise ValueError("transport object has no display name")
        target = root / f"{index:02d}" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = Path(row["object_path"]).read_bytes()
        try:
            with target.open("xb") as stream:
                stream.write(payload)
            os.chmod(target, stat.S_IREAD)
        except FileExistsError:  # resumed unclaimed attempt: the staged copy must still be the same bytes
            pass
        if ledger._sha(target) != row["sha256"]:
            raise ValueError(f"staged transport bytes do not match CAS: {target}")
        staged[row["source_path"]] = str(target)
    return staged


def verify_staged(staged: dict[str, str], objects: list[dict]) -> bool:
    import check_goal_ledger as ledger
    digests = {row.get("source_path"): row.get("sha256") for row in objects}
    try:
        return all(ledger._sha(Path(path)) == digests.get(source) for source, path in staged.items())
    except OSError:
        return False


def reserve_research_dispatch(dispatch_id: str, provider: str, objects: list[dict]) -> None:
    """Reserve the exact Direct Seat packet after CAS verification and immediately before send."""
    run_text = current_research_run()
    if not run_text:
        return
    import check_goal_ledger as ledger
    run = Path(run_text).resolve()
    evidence_objects = _packet(run, dispatch_id)["objects"]
    evidence_manifest = {row["source_path"]: row["sha256"] for row in evidence_objects
                         if isinstance(row, dict) and row.get("role") != "context"}
    transport_manifest = {row["source_path"]: row["sha256"] for row in objects}
    request_key = f"transport://{provider}/{dispatch_id}/request"
    request = next((row for row in objects if row.get("source_path") == request_key), None)
    if not evidence_manifest or not request:
        raise ValueError("exact Web request or original evidence manifest missing")
    start = ledger.transport_context(run)
    if not start or start.get("evidence_store") != "cas-v1":
        raise ValueError("research dispatch reservation requires a v2 CAS start")
    packet_row = {"evidence_manifest": evidence_manifest, "evidence_objects": evidence_objects,
                  "transport_manifest": transport_manifest, "transport_evidence_objects": objects,
                  "transport_request_sha256": request["sha256"]}
    anchor = current_ledger_anchor()
    ledger.reserve_dispatch(run, dispatch_id=dispatch_id,
                           ledger_sha256=anchor["sha256"] if anchor else ledger._sha(run / "ledger.jsonl"),
                           policy_digest=start["policy_digest"],
                           packet_sha256=ledger._seat_packet_digest(packet_row),
                           ledger_lines=anchor["lines"] if anchor else None,
                           task_digest=(anchor or {}).get("task_digest"), operation=(anchor or {}).get("operation"), claim=False)


_KIND_OF_COMMAND = {"review": "review", "drift_hunt": "drift", "drift": "drift", "muse": "muse"}


def send_pause_check(run_text: str, command: str | None, state: dict | None = None) -> Callable[[], str | None]:
    """Hard-brake re-evaluation handed to the Goal authority's send claim (it must not import provider code).

    Same derivation as the dispatcher's preflight (`direct_seat._hard_pause`: bound rows via sle_policy.active_hard_pauses
    plus unbound rows after the run start). Returns the refusal text, or None. Unreadable logs refuse (fail closed).
    shortcut: Council log writers are not under the Goal lock, so a pause appended in the instant after this read still
    cannot stop the send; the residual window is one read wide. Upgrade path: pause writers take the Goal lock."""
    kinds = sorted({_KIND_OF_COMMAND[c] for c in str(command or "").split("+") if c in _KIND_OF_COMMAND}
                   or set(_KIND_OF_COMMAND.values()))

    def check() -> str | None:
        try:
            _check_send_permission(state)
            import check_goal_ledger as ledger
            import direct_seat
            run = Path(run_text).resolve()
            start = ledger.transport_context(run)
            if not start:
                raise ValueError("找不到任務原件")
            for kind in kinds:
                direct_seat._hard_pause(run.parent.parent.parent, start, kind)
        except (SystemExit, ValueError) as exc:
            return str(exc)
        except Exception as exc:  # noqa: BLE001 - an unreadable brake state must not allow a send
            return f"hard pause state unreadable: {type(exc).__name__}: {exc}"
        return None
    return check


def claim_research_dispatch_send(dispatch_id: str, recheck: bool = False) -> None:
    """The initial send token: refuses unless the preflight ledger prefix, lifecycle, generation and hard brake still hold.
    `recheck` runs the same gate again before a provider retry of the same claim (no new token)."""
    run_text = current_research_run()
    if run_text:
        import check_goal_ledger as ledger
        ledger.claim_dispatch_send(Path(run_text).resolve(), dispatch_id=dispatch_id, recheck=recheck,
                                   pause_check=send_pause_check(run_text, os.environ.get("SLE_POLICY_COMMAND")))
    else:
        _check_send_permission()


def reserve_and_claim_dispatch(dispatch_id: str, provider: str, objects: list[dict]) -> None:
    """Reserve then claim the initial send; a refusal raises (OSError/ValueError) and nothing is sent.

    A reservation that was admitted but whose claim was refused is settled `not_sent`, so it cannot block closure."""
    reserve_research_dispatch(dispatch_id, provider, objects)
    try:
        claim_research_dispatch_send(dispatch_id)
    except (OSError, ValueError):
        run_text = current_research_run()
        if run_text:
            import check_goal_ledger as ledger
            try:
                with ledger._ledger_lock(Path(run_text).resolve(), allow_closing=True) as authority:
                    still_reserved = (authority.get("reservations", {}).get(dispatch_id) or {}).get("state") == "reserved"
                if still_reserved:
                    settle_research_dispatch(dispatch_id, "not_sent")
            except (OSError, ValueError):
                pass
        raise


def _supplement_packet(run: Path, state: dict, provider: str, skip: str, extra: list[dict]) -> dict:
    """Packet row for this dispatch plus every live supplement except `skip`, plus `extra`.

    Physical CAS bytes may be shared; provenance stays keyed by (logical source, digest)."""
    import check_goal_ledger as ledger
    dispatch_id = state["request"]["dispatch_id"]
    evidence_objects = _packet(run, dispatch_id)["objects"]
    transport_objects = [*(state.get("transport_evidence_objects") or [])]
    for row in state.get("supplements") or []:
        # a cross_review shows another seat's opinion to this seat: it is its own effect (own request bytes, own receipt)
        # and never part of the independent seat's evidence packet, so the first reply stays recordable after it.
        if row.get("supplement_id") != skip and row.get("kind") != "cross_review":
            transport_objects.extend(row.get("transport_evidence_objects") or [])
    transport_objects.extend(extra)
    # Production attaches the packet's own CAS objects, so a transport row's source_path is the packet object's
    # object_path: that is the same object, never a new supplement. Equal bytes under another logical source stay.
    known = {(row.get(field), row.get("sha256")) for row in evidence_objects if isinstance(row, dict)
             for field in ("source_path", "object_path")}
    for row in transport_objects:
        key = (row.get("source_path"), row.get("sha256")) if isinstance(row, dict) else None
        if key and not str(key[0] or "").startswith("transport://") and key not in known:
            evidence_objects.append({**row, "role": "supplement"})
            known.add(key)
    initial_request = next((row for row in state.get("transport_evidence_objects") or []
                            if row.get("source_path") == f"transport://{provider}/{dispatch_id}/request"), None)
    if not initial_request:
        raise ValueError("supplement reservation requires the original Web request snapshot")
    return {"evidence_manifest": {row["source_path"]: row["sha256"] for row in evidence_objects
                                  if isinstance(row, dict) and row.get("role") != "context"},
            "evidence_objects": evidence_objects,
            "transport_manifest": {row["source_path"]: row["sha256"] for row in transport_objects if isinstance(row, dict)},
            "transport_evidence_objects": transport_objects, "transport_request_sha256": initial_request["sha256"]}


def reserve_research_supplement(state: dict, supplement_id: str, provider: str,
                                new_objects: list[dict]) -> dict | None:
    """Reserve one supplement attempt (state `reserved`) bound to the previous and the new packet digest.

    Only a fresh `RESERVED` attempt is returned; an open or settled effect raises so no caller can send again."""
    run_text = state.get("research_run")
    if not run_text:
        return None
    import check_goal_ledger as ledger
    run = Path(run_text).resolve()
    dispatch_id = state["request"]["dispatch_id"]
    request = next((row for row in new_objects
                    if row.get("source_path") == f"transport://{provider}/{dispatch_id}/{supplement_id}"), None)
    start = ledger.transport_context(run)
    if not request or not start or start.get("evidence_store") != "cas-v1":
        raise ValueError("supplement reservation requires the exact request snapshot and a v2 CAS start")
    previous = _supplement_packet(run, state, provider, supplement_id, [])
    cross = any(row.get("supplement_id") == supplement_id and row.get("kind") == "cross_review"
                for row in state.get("supplements") or [])
    current = previous if cross else _supplement_packet(run, state, provider, supplement_id, new_objects)
    if not current["evidence_manifest"]:
        raise ValueError("supplement reservation requires evidence snapshots")
    effect = ledger.extend_dispatch_reservation(
        run, dispatch_id=dispatch_id, effect_id=supplement_id, effect_sha256=request["sha256"],
        ledger_sha256=None if start.get("task_digest") else ledger._sha(run / "ledger.jsonl"), policy_digest=start["policy_digest"],
        packet_sha256=ledger._seat_packet_digest(current),
        expected_previous_packet_sha256=ledger._seat_packet_digest(previous))
    if effect.pop("authorization") != "RESERVED":
        raise ValueError(f"supplement {supplement_id} already {effect.get('state')}; collect to reconcile, never send again")
    return effect


def supplement_attempt(state: dict, supplement_id: str) -> dict | None:
    """Latest authority attempt for an owner-side supplement, for restart reconciliation (read-only)."""
    run_text = state.get("research_run")
    if not run_text:
        return None
    import check_goal_ledger as ledger
    with ledger._ledger_lock(Path(run_text).resolve(), allow_closing=True) as authority:
        reservation = authority.get("reservations", {}).get(state["request"]["dispatch_id"]) or {}
        attempts = [dict(row) for row in reservation.get("supplements", []) if row.get("effect_id") == supplement_id]
    return attempts[-1] if attempts else None


def claim_research_supplement(state: dict, effect: dict | None) -> None:
    if not effect:
        _check_send_permission(state)
        return
    import check_goal_ledger as ledger
    ledger.claim_supplement_send(Path(state["research_run"]).resolve(), dispatch_id=state["request"]["dispatch_id"],
                                 effect_id=effect["effect_id"], attempt=effect["attempt"],
                                 pause_check=send_pause_check(state["research_run"], state["request"].get("command"), state))


def mark_research_supplement(state: dict, effect: dict | None, outcome: str, *, receipt: dict | None = None,
                             reason: str | None = None, integrity_failed: bool = False) -> None:
    if not effect or not state.get("research_run"):
        return
    import check_goal_ledger as ledger
    ledger.mark_supplement(Path(state["research_run"]).resolve(), dispatch_id=state["request"]["dispatch_id"],
                           effect_id=effect["effect_id"], attempt=effect.get("attempt", 1), outcome=outcome,
                           receipt=receipt, reason=reason, integrity_failed=integrity_failed)


RECEIPT_ABANDONED = "abandoned_by_operator"


def receipt_research_supplement(state: dict, supplement: dict | None, provider: str, reply_sha256: str) -> str | None:
    """The reply that echoed this supplement id is the owner-observed receipt for its latest attempt.

    The receipt is written into owner state first (`pending_receipt`) and then pushed to the authority; a failed
    push stays pending and is retried by `flush_pending_receipt`. Three answers: None = receipt verified and recorded,
    RECEIPT_ABANDONED = the operator abandoned this effect (the late reply is audit-only, never adopted), any other
    text = still pending (the failure reason)."""
    if not supplement or not state.get("research_run"):
        return None
    state["pending_receipt"] = {"supplement_id": supplement["supplement_id"], "attempt": supplement.get("attempt", 1),
                                "reply_sha256": reply_sha256, "provider": provider,
                                "dispatch_id": state["request"]["dispatch_id"]}
    why = flush_pending_receipt(state)
    if why is None and (research_abandoned(state) or research_abandoned(state, supplement["supplement_id"])):
        return RECEIPT_ABANDONED  # flush clears an abandoned receipt silently; a recorded receipt can never coexist with abandonment
    return why


ABANDON_HINT = ("先讀已收原件。Trust 能唯一對應時依 policy.md 處理，勿因格式放棄。"
                "確實無法核實且沒有在途時才由操作者授權放棄："
                "check_goal_ledger.py abandon-effect --run <run> --dispatch-id <id> [--effect-id <id>] --reason <原因> --actor <誰>"
                "（不重送、不採用其結果、不放行任何審查）；前批已結清（CLOSED_INCOMPLETE）時，只有後繼審查窗口內的派發／補證可收："
                "先設 SLE_SUCCESSOR_REVIEW_CLOSURE=<前批 closure receipt>，不追加前批帳本列，記錄寫入 evidence/closures/<run>/window-abandons.jsonl")


def research_abandoned(state: dict, effect_id: str | None = None) -> bool:
    """Did the Goal authority abandon this dispatch (or just this supplement attempt)? The authority is the only truth."""
    if not state.get("research_run"):
        return False
    import check_goal_ledger as ledger
    try:
        with ledger._ledger_lock(Path(state["research_run"]).resolve(), allow_closing=True) as authority:
            reservation = authority.get("reservations", {}).get(state["request"]["dispatch_id"]) or {}
            if effect_id:
                return any(e.get("effect_id") == effect_id and e.get("state") == "abandoned"
                           for e in reservation.get("supplements", []))
            return reservation.get("state") == "abandoned"
    except (OSError, ValueError, KeyError):
        return False


def flush_pending_receipt(state: dict) -> str | None:
    """Idempotently push a persisted receipt to the Goal authority; returns an error text while it is still pending."""
    pending = state.get("pending_receipt")
    if not pending or not state.get("research_run"):
        return None
    try:
        if pending.get("settle"):  # the first dispatch's own settlement (an observed reply that is not a recordable seat)
            settle_research_dispatch(pending["dispatch_id"], pending["settle"], pending["reply_sha256"], state["research_run"])
        else:
            mark_research_supplement(state, {"effect_id": pending["supplement_id"], "attempt": pending.get("attempt", 1)},
                                     "receipt_verified",
                                     receipt={key: pending[key] for key in ("supplement_id", "reply_sha256", "provider", "dispatch_id")})
    except (OSError, ValueError, KeyError) as exc:
        if research_abandoned(state) or (not pending.get("settle") and research_abandoned(state, pending.get("supplement_id"))):
            state["pending_receipt"] = None  # abandoned is final: a late reply never back-fills a receipt
            return None
        return str(exc)
    state["pending_receipt"] = None
    return None


def rollback_research_supplement(state: dict, supplement_id: str, effect_sha256: str, reason: str | None = None) -> None:
    run_text = state.get("research_run")
    if not run_text:
        return
    import check_goal_ledger as ledger
    ledger.rollback_dispatch_supplement(Path(run_text).resolve(), dispatch_id=state["request"]["dispatch_id"],
                                        effect_id=supplement_id, effect_sha256=effect_sha256, reason=reason)


def settle_research_dispatch(dispatch_id: str, state: str, receipt_sha256: str | None = None,
                             run_text: str | None = None) -> None:
    run_text = run_text or current_research_run()
    if not run_text:
        return
    import check_goal_ledger as ledger
    ledger.settle_dispatch(Path(run_text).resolve(), dispatch_id=dispatch_id, state=state, receipt_sha256=receipt_sha256)


def flag_research_integrity(dispatch_id: str) -> None:
    run_text = current_research_run()
    if run_text:
        import check_goal_ledger as ledger
        ledger.flag_transport_integrity(Path(run_text).resolve(), dispatch_id=dispatch_id)


def _reply_original(cwd, did, last, digest):
    path = Path(last.get("saved") or last.get("path") or "").resolve()
    if path.parent != council_dir(cwd).resolve() / "web" or not path.name.startswith(did + ".reply"):
        raise ValueError("回覆原件位置不符")
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    if not text.strip() or digest not in (hashlib.sha256(raw).hexdigest(), hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest()):
        raise ValueError("回覆原件已變更或空白")
    return path, text


def replay_original(cwd, state, final):
    """只驗原件與當時授權，不重讀網站或重新計席。"""
    replies = state.get("reply_hashes") or state.get("replies") or []
    try:
        reply = replies[-1]
        digest = final["reply_sha256"]
        report, _ = _reply_original(cwd, state["request"]["dispatch_id"], reply, digest)
        return (digest == reply["sha256"] and str(report) == final["report"]
                and reply["native_conversation"] == state["conv_url"]
                and reply.get("completion_authorization", {"status": "unknown"}) == final["completion_authorization"])
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return False


def prior_web_reports(cwd, did, receipt, *, required=False):
    """沿原派發找回未轉成正式憑據的原文，僅供盲審防曝光。"""
    if not required and not (council_dir(cwd) / "web" / (did + ".json")).is_file():
        return
    state = read_state(cwd, did, ValueError)
    replies = state.get("reply_hashes") or state.get("replies") or []
    for item in replies:
        if isinstance(item, dict) and (item.get("path") or item.get("saved")):
            digest = item["sha256"]
            path, text = _reply_original(cwd, did, item, digest)
            yield {"event": "direct-seat", "event_id": did, "report": str(path), "report_sha256": digest,
                   "file_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}
    if receipt and not any(isinstance(r, dict) and r.get("sha256") == receipt and (r.get("path") or r.get("saved")) for r in replies):
        raise ValueError("已結清的網頁回覆與原件不符")


def confirm_trust_reply(cwd: Path, state: dict, digest: str) -> dict:
    """舊派件或人工對帳用。不得用舊命令跳過新對話的來源核實。"""
    if native_research(state):
        raise ValueError("由本席 collect 依原對話收回")
    return _receive_original(cwd, state, digest)


def receive_original(cwd: Path, state: dict, digest: str) -> dict:
    if not natural_reply(state):
        raise ValueError("非本次自然語言派件")
    if not state.get("research_run"):
        # 工程原件只供讀取。不得寫成已審通過，也不呼叫研究帳本。
        did = state["request"]["dispatch_id"]
        replies = state.get("reply_hashes") or state.get("replies") or []
        if (len(replies) != 1 or not state.get("conv_url") or state.get("send_uncertain")
                or state.get("send_state") != "sent" or state.get("supplements")
                or replies[0].get("native_conversation") != state["conv_url"] or replies[0]["sha256"] != digest):
            raise ValueError("回到原對話核對，勿重送")
        path, _ = _reply_original(cwd, did, replies[0], digest)
        return {"outcome": "OK_PARTIAL", "dispatch_id": did, "reply_sha256": digest, "report": str(path),
                "late": replies[0].get("late", False),
                "completion_authorization": replies[0].get("completion_authorization", {"status": "unknown"})}
    return _receive_original(cwd, state, digest)


def _receive_original(cwd: Path, state: dict, digest: str) -> dict:
    """結清送達，科學判斷由主代理閱讀原件。"""
    import check_goal_ledger as ledger
    req = state["request"]
    did = req["dispatch_id"]
    run = Path(state.get("research_run") or "").resolve()
    if run.parent != cwd.resolve() / ".rsx/run" or run.name != state.get("policy_run_id"):
        raise ValueError("回程不屬於此研究批次")
    ctx = ledger.trust_context(run)
    if (ctx["policy_digest"] != state.get("policy_sha") or state.get("send_state") != "sent"
            or state.get("expected_phase") != "independent" or state.get("awaiting") == "evidence"
            or (state.get("finished") or {}).get("outcome") == "COMPLETE"
            or any(state.get(k) for k in ("send_uncertain", "pending", "pending_receipt", "ack_pending", "log_pending",
                                         "transport_trace_incomplete", "transport_integrity_failed", "continues",
                                         "successor", "cross_used", "supplements", "supplement_id"))):
        raise ValueError("須核對原鎖、送達及補件世代。標準成功回程走 from-log")
    gpt = state_owner(state) == "chatgpt"
    provider = "chatgpt-web" if gpt else "gemini-web"
    replies = state.get("replies" if gpt else "reply_hashes") or []
    last = replies[-1] if replies else {}
    if (not isinstance(last, dict) or not last.get("reply_id") or last.get("sha256") != digest or last.get("supplement_id")
            or last["reply_id"] in state.get("prior_collected", []) or not state.get("conv_url")):
        raise ValueError("須唯一對應原對話及最新回覆")
    if last.get("received_at") and ledger._ts(last["received_at"]) < ledger._ts(state["started"]):
        raise ValueError("回覆早於本次派發")
    path, text = _reply_original(cwd, did, last, digest)
    if not native_research(state):  # 舊版結清仍查回顯矛盾
        # 缺欄交由主持者核實。明示錯配不能靠確認按掉。
        expected = {**req, "protocol": "sle-council-web/v1" if gpt else "sle-council-gemini/v1"}
        for obj in ledger._report_json_objects(text):
            if not ("dispatch_id" in obj or "identity" in obj or str(obj.get("protocol", "")).startswith("sle-council-")):
                continue
            for row in (obj, obj.get("identity") or {}):
                if not isinstance(row, dict) or any(k in row and row[k] != expected.get(k) for k in
                        ("dispatch_id", "supplement_id", "command", "phase", "head_sha", "round", "protocol",
                         "target_repo", "base_sha", "sle_repo", "sle_sha", "contract_repo", "contract_sha",
                         "stage", "change", "prior_dispatch_id", "continuation")):
                    raise ValueError("回覆明示的派發、版本或世代不符")
    packet = _supplement_packet(run, state, provider, "", [])
    if (packet["transport_request_sha256"] != state.get("request_sha256")
            or any(not ledger._cas_verify(run, x) for x in packet["transport_evidence_objects"] + packet["evidence_objects"])):
        raise ValueError("原送件封存不符")
    with ledger._ledger_lock(run) as authority:
        row = authority.get("reservations", {}).get(did, {})
        if (authority.get("owner") != ctx["task_digest"] or row.get("task_digest") != ctx["task_digest"]
                or row.get("packet_sha256") != ledger._seat_packet_digest(packet)
                or row.get("transport_integrity") == "failed"):
            raise ValueError("主持權或原派發封包不符")
    ledger.settle_dispatch(run, dispatch_id=did, state="finished_unrecorded", receipt_sha256=digest)
    import direct_seat
    auth = last.get("completion_authorization") or {"status": "unknown"}
    return {"outcome": "OK_PARTIAL", "dispatch_id": did, "reply_sha256": digest, "report": str(path),
            "completion_authorization": auth,
            "guidance": direct_seat.trust_guidance(run, did, packet["evidence_objects"], auth)}


def settle_finished_unrecorded(state: dict, reply_sha256: str | None) -> str | None:
    """A terminal non-COMPLETE outcome after an observed reply settles the dispatch; returns a pending reason."""
    if not state.get("research_run") or not reply_sha256:
        return None
    # the intent is persisted with the caller's next state save (same slot as a supplement receipt) and retried by every collect
    state["pending_receipt"] = {"settle": "finished_unrecorded", "reply_sha256": reply_sha256,
                                "dispatch_id": state["request"]["dispatch_id"]}
    return flush_pending_receipt(state)


def council_dir(cwd: Path) -> Path:
    return cwd / ".rsx" / "run" / "council"


def state_path(cwd: Path, dispatch_id: str, error_type: type[Exception]) -> Path:
    if not _DID.fullmatch(dispatch_id or ""):
        raise error_type("dispatch_id 只可含英數與 ._-，長度 8–64")
    return council_dir(cwd) / "web" / f"{dispatch_id}.json"


def state_owner(state: dict) -> str | None:
    """Identify persisted Web state without letting one provider load another's work."""
    provider = state.get("provider")
    if provider in {"chatgpt", "gemini_web"}:
        return provider
    protocol = state.get("protocol") or (state.get("request") or {}).get("protocol")
    if protocol == "sle-council-gemini/v1":
        return "gemini_web"
    if protocol == "sle-council-web/v1" or "topic" in state:
        return "chatgpt"
    return None


def read_state(cwd: Path, dispatch_id: str, error_type: type[Exception], expected_seat: str | None = None) -> dict:
    path = state_path(cwd, dispatch_id, error_type)
    if not path.is_file():
        raise error_type(f"找不到派發狀態：{path}")
    for attempt in range(8):
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            break
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(0.02 * (attempt + 1))
    owner = state_owner(state)
    if expected_seat and owner != expected_seat:
        raise error_type(f"Web state owner mismatch: expected {expected_seat}, observed {owner or 'unknown'}")
    if not isinstance(state.get("request"), dict) or state["request"].get("dispatch_id") != dispatch_id:
        raise error_type(f"Web state dispatch mismatch: requested {dispatch_id}, observed "
                         f"{(state.get('request') or {}).get('dispatch_id') if isinstance(state.get('request'), dict) else 'unknown'}")
    for key, value in (("collected", []), ("replies", []), ("supplements", []), ("send_uncertain", False), ("row_n", 0),
                       ("awaiting", "reply"), ("pending", None), ("ack_pending", None), ("last_need", None), ("final", None),
                       ("cross_used", False), ("session", ""), ("read_errors", 0), ("log_pending", None),
                       ("read_stats", {"read": 0, "r429": 0, "r5xx": 0, "timeout": 0, "waited_s": 0}), ("send_state", None),
                       ("continues", None), ("successor", None), ("prior_collected", []), ("chain_bytes", None), ("replay_pending", False)):
        state.setdefault(key, value)
    if isinstance(state.get("log_pending"), dict):
        state["log_pending"] = [state["log_pending"]]
    if isinstance(state.get("finished"), str):
        state["finished"] = {"ts": state["finished"], "status": "unknown", "outcome": "", "phase": ""}
    return state


def read_web_record(path: Path) -> dict | None:
    """舊請求副本沒有狀態外層。Gemini 的合法派件編號也可能以 .request 結尾。"""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("state envelope is invalid")
    if path.name.endswith(".request.json") and "request" not in raw:
        return None
    return raw


def create_state(cwd: Path, state: dict, error_type: type[Exception], expected_seat: str | None = None) -> None:
    if expected_seat and state_owner(state) != expected_seat:
        raise error_type(f"Web state owner mismatch: expected {expected_seat}, observed {state_owner(state) or 'unknown'}")
    path = state_path(cwd, state["request"]["dispatch_id"], error_type)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f".new-{uuid.uuid4().hex}")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        if not natural_review() or state.get("research_run"):
            os.link(temp, path)
            return
        # 編號只代表單次派發。用現有原件確認同一工程工作沒有未對帳派件。
        req = state["request"]
        keys = ("target_repo", "change", "stage", "round", "head_sha")
        with file_lock(path.parent / ".dispatch.lock", error_type) as acquired:
            if not acquired:
                raise error_type("policy_denied: 網頁席正在保存派件，請查原件")
            for prior in path.parent.glob("*.json"):
                old = read_web_record(prior)
                if old is None:
                    continue
                if old.get("research_run") or (old.get("send_state") == "not_sent" and not old.get("send_uncertain")):
                    continue
                if old.get("finished") and not old.get("send_uncertain") and old.get("send_state") == "sent":
                    continue
                other = old.get("request") or {}
                if (all(req.get(k) == other.get(k) for k in keys)
                        and set(req["command"].split("+")).intersection(other.get("command", "").split("+"))):
                    # 僅允許同一鎖明訂的不同並行席。交付不明或事後補位仍先對帳。
                    run = state.get("policy_run_id")
                    owners = {state_owner(old), state_owner(state)}
                    if (run and old.get("policy_run_id") == run and owners == {"chatgpt", "gemini_web"}
                            and old.get("send_state") == "sent" and not old.get("send_uncertain")):
                        import sle_policy
                        council = sle_policy.resolve(cwd, run_id=run)["policy"]["council"]
                        if all(council["seats"][seat]["enabled"] and
                               council["dispatch"][seat].get(req["stage"]) in ("split", "merged")
                               for seat in owners):
                            continue
                    raise error_type(f"policy_denied: 同一工作尚待對帳，請查 {prior.stem}，不要重送")
            os.link(temp, path)
    except FileExistsError:
        raise error_type(f"dispatch_id 已用過：{state['request']['dispatch_id']}（不可重用；要補證請用 supplement）")
    finally:
        temp.unlink(missing_ok=True)


def write_state(cwd: Path, state: dict, error_type: type[Exception], expected_seat: str | None = None) -> None:
    if expected_seat and state_owner(state) != expected_seat:
        raise error_type(f"Web state owner mismatch: expected {expected_seat}, observed {state_owner(state) or 'unknown'}")
    path = state_path(cwd, state["request"]["dispatch_id"], error_type)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    for attempt in range(6):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.02 * (attempt + 1))


def flush_log(cwd: Path, state: dict, seat: str, save: Callable[[Path, dict], None]) -> None:
    """Idempotently finish a log write recorded in state before interruption."""
    if state_owner(state) != seat:
        raise ValueError(f"Web log owner mismatch: expected {seat}, observed {state_owner(state) or 'unknown'}")
    records = state.get("log_pending")
    if not records:
        return
    directory = council_dir(cwd)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"log.{seat}.jsonl"
    seen_ids = set()
    seen_legacy_ts = set()
    for line in (path.read_text(encoding="utf-8").splitlines() if path.exists() else []):
        try:
            row = json.loads(line)
            if row.get("event_id"):
                seen_ids.add(row["event_id"])
            else:
                seen_legacy_ts.add(row.get("ts"))
        except ValueError:
            continue
    with path.open("a", encoding="utf-8") as stream:
        for record in records:
            event_id = record.get("event_id")
            if (event_id and event_id not in seen_ids) or (not event_id and record.get("ts") not in seen_legacy_ts):
                if event_id:
                    seen_ids.add(event_id)
                else:
                    seen_legacy_ts.add(record.get("ts"))
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    state["log_pending"] = None
    save(cwd, state)


def ensure_not_sent_row(cwd: Path, state: dict, seat: str, source: str, now: str, save: Callable[[Path, dict], None],
                        reason: str) -> None:
    """Idempotently give a definitely-not-sent research dispatch its terminal owner row (status `not_sent`).

    The `dispatch_start` row alone reads as an unsettled external effect forever; this row (deterministic event id,
    de-duplicated by flush_log) closes it. Callers write it in the same state transition that marks the dispatch not
    sent; every later collect re-runs this to repair a crash between the two."""
    if seat == "gemini_web" and reason == "error:web_model_unavailable:model_unavailable":
        reason = "web_model_unavailable"
    if reason not in WEB_UNAVAILABLE_BEFORE_SEND.get(seat, ()) and not state.get("research_run"):
        return
    event_id = f"{state['request']['dispatch_id']}:not_sent"
    path = council_dir(cwd) / f"log.{seat}.jsonl"
    if path.is_file() and event_id in path.read_text(encoding="utf-8"):
        return
    pending = state.get("log_pending") or []
    if isinstance(pending, dict):
        pending = [pending]
    if not any(row.get("event_id") == event_id for row in pending):
        pending = [*pending, build_log_row(state, seat=seat, source=source, now=now, status="not_sent",
                                           outcome="UNAVAILABLE", reason=reason, event_id=event_id)]
    state["log_pending"] = pending
    save(cwd, state)
    flush_log(cwd, state, seat, save)


@contextmanager
def file_lock(path: Path, env_error: type[Exception]) -> Iterator[bool]:
    """A process lock whose ownership is released by the OS when a process exits."""
    fd = os.open(path, os.O_CREAT | os.O_RDWR)
    got = False
    try:
        try:
            if sys.platform == "win32":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            got = True
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) and getattr(exc, "winerror", None) not in (33,):
                raise env_error(f"取鎖失敗（不是鎖衝突，可能是不支援鎖的檔案系統或權限）：{exc}")
        if got:
            try:
                os.lseek(fd, 1, os.SEEK_SET)
                os.write(fd, str(os.getpid()).encode().ljust(16))
            except OSError:
                pass
        yield got
    finally:
        if got and sys.platform == "win32":
            try:
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        os.close(fd)


def run_locked(a, *, error_type, state_path_fn, lock, holder_pid, orphan, orphan_note, tracking, handler):
    """Shared recovery guard for collect/supplement entrypoints."""
    cwd = Path(a.cwd)
    if not cwd.is_absolute():
        raise error_type("--cwd 必須是絕對路徑")
    path = state_path_fn(cwd, a.dispatch_id)
    if not path.is_file():
        raise error_type(f"找不到派發狀態：{path}")
    with lock(cwd, a.dispatch_id) as acquired:
        if not acquired:
            return {"outcome": "BUSY", "dispatch_id": a.dispatch_id,
                    "reason": "another_process_is_working_on_this_dispatch",
                    "holder_pid": holder_pid(cwd, a.dispatch_id)}, 3
        pid = orphan(cwd, a.dispatch_id)
        if pid:
            return {"outcome": "BUSY", "dispatch_id": a.dispatch_id,
                    "reason": "orphan_bridge_still_running", "holder_pid": pid,
                    "note": orphan_note}, 3
        with tracking(cwd, a.dispatch_id), _operation(a):
            return handler(a)


def run_dispatch(a, *, lock, holder_pid, tracking, handler):
    """Serialize a fresh dispatch and track its transport process."""
    cwd = Path(a.cwd)
    seat = getattr(a, "policy_seat", None)
    if not seat:
        return {"outcome": "ERROR", "error": "policy_denied: dispatch must enter through scripts/web_seat.py"}, 4
    why = authorize_dispatch(a, seat)
    if why:
        return {"outcome": "ERROR", "error": f"policy_denied: {why}"}, 4
    with lock(cwd, a.dispatch_id) as acquired:
        if not acquired:
            return {"outcome": "BUSY", "dispatch_id": a.dispatch_id,
                    "reason": "another_process_is_working_on_this_dispatch",
                    "holder_pid": holder_pid(cwd, a.dispatch_id)}, 3
        why = authorize_dispatch(a, seat)  # 等鎖期間可能撤權、出現硬煞車或觀測過期
        if why:
            return {"outcome": "ERROR", "error": f"policy_denied: {why}"}, 4
        with tracking(cwd, a.dispatch_id), _operation(a):
            return handler()


def _hard_pause(a, env=None):
    """同一 policy run 的 Council log 已有硬煞車（pause／blocked／orphan_reap_failed）或 log 無法確認時回原因；與觀測模式無關。"""
    import sle_policy
    env = os.environ if env is None else env
    run_id, stage = env.get("SLE_POLICY_RUN_ID"), sle_policy.norm_command(env.get("SLE_POLICY_STAGE") or "")
    if not run_id or stage not in sle_policy.COMMANDS_BY_STAGE:
        return None
    _, pauses = sle_policy._run_resource_events(a.cwd, run_id, stage)
    return f"Council run has a hard pause: {pauses}" if pauses else None


def _observation_problem(observation, run_id):
    if not run_id or not observation:
        return "fallback/required Web dispatch needs a run-bound resource observation"
    if observation.get("schema") != "sle-resource-observation/v1" or observation.get("policy_run_id") != run_id:
        return "resource observation schema or policy run ID does not match dispatch"
    try:
        observed_at = datetime.fromisoformat(observation["observed_at"].replace("Z", "+00:00")).timestamp()
        age_s = time.time() - observed_at
    except (KeyError, TypeError, ValueError, OverflowError):
        return "resource observation timestamp is invalid"
    if age_s < -5 or age_s > 30:
        return f"resource observation is stale or from the future ({age_s:.1f}s)"
    return None


def authorize_dispatch(a, seat, env=None):
    """Recheck the gateway's policy receipt at the provider boundary."""
    import sle_policy
    if not getattr(_gateway_dispatch, "active", False):
        return "dispatch must be invoked in-process by scripts/web_seat.py"
    env = os.environ if env is None else env
    stage, command, host = (env.get("SLE_POLICY_STAGE"), env.get("SLE_POLICY_COMMAND"),
                            env.get("SLE_POLICY_HOST"))
    policy_sha = env.get("SLE_POLICY_SHA")
    if not all((stage, command, host, policy_sha)):
        return "dispatch authorization is missing; use scripts/web_seat.py"
    try:
        resolved = sle_policy.resolve(a.cwd, run_id=env.get("SLE_POLICY_RUN_ID") or None)
        if resolved["sha"] != policy_sha:
            return "dispatch authorization policy SHA is stale"
        request_stage = sle_policy.norm_command(getattr(a, "stage", ""))
        if request_stage != sle_policy.norm_command(stage):
            return "dispatch authorization policy stage does not match Web request stage"
        if sle_policy.norm_command(command) != sle_policy.norm_command(getattr(a, "command", "")):
            return "dispatch authorization command does not match adapter request"
        run_id = env.get("SLE_POLICY_RUN_ID") or None
        policies = sle_policy.dispatch_policies(resolved["policy"], a.cwd, run_id)
        raw_observation = env.get("SLE_RESOURCE_OBSERVATION")
        observation = json.loads(raw_observation) if raw_observation else None
        if raw_observation and not isinstance(observation, dict):
            return "dispatch authorization resource observation is invalid"
        if any(sle_policy.web_dispatch_guards(policies, seat, stage)):
            if why := _observation_problem(observation, run_id):
                return why
            decision = observation.get("decision")
            if not isinstance(decision, dict) or any(decision.get(key) != expected for key, expected in (
                    ("host", host), ("stage", stage), ("policy_sha", policy_sha), ("policy_run_id", run_id))):
                return "resource observation decision does not match host, stage, policy SHA, and run ID"
        pause = _hard_pause(a, env)
        if pause:
            return pause
        return sle_policy.check_web_dispatch(
            resolved["policy"], seat, command, getattr(a, "continue_from", None) is not None,
            stage, host=host, resource_observation=observation,
            run_id=run_id, cwd=a.cwd, allow_probe=False)
    except Exception as exc:
        return f"dispatch authorization could not be verified: {exc}"


def sealed_attachments(state: dict) -> list[dict]:
    """研究封存輸入，按原件與補件分列。傳輸名稱可能是雜湊，封存不能證明實讀。"""
    did = state["request"]["dispatch_id"]
    originals = {}
    if state.get("research_run") and state.get("transport_evidence_objects"):
        try:
            for obj in _packet(Path(state["research_run"]), did)["objects"]:
                key = (obj["object_path"], obj["sha256"])
                names = originals.setdefault(key, [])
                if obj.get("role") != "context":
                    names.append(Path(obj["source_path"]).name)
        except (OSError, ValueError, KeyError, TypeError):
            originals = {}
    rows = []
    for packet in (state, *state.get("supplements", [])):
        for row in packet.get("transport_evidence_objects") or []:
            source = row.get("source_path", "")
            if source.startswith("transport://") or not row.get("display_name") or not row.get("sha256"):
                continue
            names = originals.get((source, row["sha256"]))
            if packet is state and names == []:
                continue
            rows.append({"name": Path(row["display_name"]).name, "sha256": row["sha256"],
                         "original_names": (names or []) if packet is state else [Path(source).name],
                         "packet": did if packet is state else packet.get("supplement_id"),
                         "send": state.get("send_state") if packet is state else packet.get("send")})
    return rows


def original_web_stage(cwd, row):
    """Return None for a legacy log without owner state, empty for contradictory evidence."""
    did = row.get("dispatch_id")
    if not isinstance(did, str) or not _DID.fullmatch(did) or not state_path(cwd, did, ValueError).exists():
        return None
    try:
        state = read_state(cwd, did, ValueError, expected_seat=row.get("arm"))
        req = state["request"]
        if (row.get("policy_run_id") != state.get("policy_run_id") or row.get("round") != req.get("round")
                or row.get("command") not in req["command"].split("+")):
            return ""
        stage = _request_stage(state)
        return stage if row.get("stage", stage) == stage else ""
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return ""


def with_recovery(cwd, state, output):
    # Recompute on replay too. Advice must not become a persisted permission.
    recovery = research_recovery(cwd, state)
    if not recovery:
        return output
    return {**output, "research_recovery": recovery, "operator_hint": recovery["operator_hint"]}


def research_recovery(cwd: Path, state: dict) -> dict:
    """Read an atomic Goal snapshot for advice only. Never claim, refund or release a send here."""
    final = state.get("final") or {}
    if not (native_research(state) and state.get("finished") and final.get("outcome") == "UNAVAILABLE"
            and final.get("reason") in ("timeout", "web_page_budget_exhausted")):
        return {}
    import check_goal_ledger as ledger
    import sle_policy
    check = {"next": "reconcile_original", "operator_hint": "請先核對原件與共用鎖，不重送本席。"}
    try:
        run = Path(state["research_run"]).resolve()
        if run.parent != cwd.resolve() / ".rsx/run" or run.name != state["policy_run_id"]:
            return check
        ctx = ledger.trust_context(run)
        req = state["request"]
        stage = _request_stage(state)
        provider = state_owner(state)
        authority = json.loads(ledger._ledger_lock_path(run, ctx["task_id"], create=False).with_suffix(".json").read_bytes())
        row = authority["reservations"][req["dispatch_id"]]
        op = row["operation"]
        if (authority["schema"] != "sle-goal-lock-state/v1" or authority["lifecycle"] != "ACTIVE"
                or authority["owner"] != ctx["task_digest"] or authority["owner_run"] != run.name
                or row["task_digest"] != ctx["task_digest"] or row["generation"] != authority["generation"]
                or row["policy_digest"] != ctx["policy_digest"] or row["dispatch_id"] != req["dispatch_id"]
                or op[0] != ctx["task_id"] or op[3] != _KIND_OF_COMMAND[req["command"]]
                or op[4] != req["round"] or op[5] != {"gemini_web": "gemini-web", "chatgpt": "chatgpt-web"}[provider]
                or row.get("receipt_sha256") or row.get("supplements") or row.get("transport_integrity") == "failed"
                or any(state.get(k) for k in ("replies", "reply_hashes", "reply_file", "reply_sha256", "pending",
                                              "supplements", "ack_pending", "pending_receipt", "log_pending",
                                              "transport_integrity_failed", "format_repair", "replay_pending"))):
            return check
        unsent = final["reason"] == "web_page_budget_exhausted"
        if (state["finished"]["status"] != ("not_sent" if unsent else "unavailable")
                or (not unsent and (state["send_state"], state["send_uncertain"]) not in (("uncertain", True), ("sent", False)))
                or row["state"] != ("not_sent" if unsent else "send_uncertain")
                or (unsent and (state["send_state"] != "not_sent" or state["send_uncertain"]))):
            return check
        locked = sle_policy.resolve(cwd, run_id=run.name)["policy"]
        policies = sle_policy.dispatch_policies(locked, cwd, run.name, host=ctx["research_host"])
        if provider in sle_policy._required_web(policies, stage):
            return {**check, "next": "required_seat_unavailable", "operator_hint": "具名必要席不可替換。只停相依工作。"}
        return {"next": "replan_missing_seat", "goal_dispatch_state": row["state"],
                "run_id": run.name, "host": ctx["research_host"], "stage": stage, "round": req["round"],
                "operator_hint": REPLAN_HINT + ("" if unsent else "逾時不證明未送，原席禁止重送，不退額度、不代為結清或交接。")}
    except (OSError, KeyError, IndexError, TypeError, ValueError, AttributeError, sle_policy.PolicyError):
        return check


def status_rows(cwd: Path, *, load, send_state, lock, expected_seat: str | None = None, clock=time.time) -> tuple[list[dict], list[str]]:
    rows = []
    directory = council_dir(cwd) / "web"
    for path in sorted(directory.glob("*.json")):
        try:
            raw = read_web_record(path)
            if raw is None:
                continue
            if not isinstance(raw.get("request"), dict):
                raise ValueError("state envelope/request is invalid")
            owner = state_owner(raw)
            if expected_seat and owner and owner != expected_seat:
                continue
            if expected_seat and owner is None:
                rows.append({"dispatch_id": path.stem, "command": "?", "phase": "?", "state": "owner_unknown",
                             "error": "provider identity is missing; refusing to expose this state to an adapter"})
                continue
            state = load(cwd, path.stem)
            finished = state.get("finished")
            send = send_state(state)
            if not finished and send == "intent":
                with lock(cwd, path.stem) as acquired:
                    if acquired:
                        send, finished = "not_sent", {"status": "not_sent"}
            label = (f"finished:{finished['status']}" if finished else "need_evidence" if state["awaiting"] == "evidence" else "need_format" if state["awaiting"] == "format" else "pending")
            settlement_pending = bool(state.get("log_pending") or state.get("ack_pending"))
            if settlement_pending:
                label = "unsettled"
            remaining = state["deadline"] - clock()
            recovery = research_recovery(cwd, state)
            rows.append({"dispatch_id": path.stem, "provider": state_owner(state), "command": state["request"]["command"], "phase": state["expected_phase"], "state": label,
                         "stage": state["request"].get("stage"), "round": state["request"].get("round"),
                         "run_id": state.get("policy_run_id"), "change": state["request"].get("change"),
                         "reply_count": len(state.get("reply_hashes") or state.get("replies") or []),
                         "sealed_attachments": sealed_attachments(state),
                         "ack_pending": bool(state.get("ack_pending")), "send_uncertain": state["send_uncertain"], "send_state": send,
                         "replay_available": settlement_pending,
                         "settlement_pending": settlement_pending,
                         "terminal_outcome": ((state.get("final") or {}).get("outcome") if finished else
                                              "NEED_EVIDENCE" if settlement_pending and state.get("awaiting") == "evidence" else
                                              "NEED_FORMAT" if settlement_pending and state.get("awaiting") == "format" else None),
                         "continues": state.get("continues"), "read_stats": state["read_stats"], "started": state["started"],
                         "deadline_left_s": round(remaining), "collect_due": label == "pending" and remaining < 0,
                         **({"research_recovery": recovery} if recovery else {})})
        except Exception as exc:
            rows.append({"dispatch_id": path.stem, "command": "?", "phase": "?", "state": "corrupt",
                         "error": f"{type(exc).__name__}: {exc}"[:120]})
    return rows, [row["dispatch_id"] for row in rows if not row["state"].startswith("finished")]


def self_check() -> None:
    """Small checks for the injected provider identity and transport seams."""
    state = {"request": {"command": "review", "change": "c", "round": 1, "dispatch_id": "seat-0001"},
             "started": "2026-01-01T00:00:00+00:00", "expected_phase": "independent", "row_n": 0,
             "policy_sha": None, "session": "s", "read_stats": {"read": 2, "r429": 1}}
    row = build_log_row(state, seat="independent-seat", source="web", now="done", status="ok", elapsed_s=1)
    assert row["arm"] == "independent-seat" and row["source"] == "web" and row["finished_at"] == "done"
    assert row["ts"] == "2025-12-31T23:59:59.999999+00:00" and row["reads"] == 2 and row["r429"] == 1
    assert state_owner({"protocol": "sle-council-gemini/v1"}) == "gemini_web"
    assert state_owner({"topic": "chatgpt", "request": {}}) == "chatgpt"
    seen = []
    assert invoke_transport(lambda argv, cwd, timeout: seen.append((argv, cwd, timeout)) or {"status": "ok"},
                            ["read"], "repo", 7) == {"status": "ok"}
    assert seen == [(["read"], "repo", 7)]
    from types import SimpleNamespace
    denied_calls = []
    denied, code = run_dispatch(SimpleNamespace(cwd="repo", dispatch_id="seat-0003"),
                                lock=lambda *_: denied_calls.append("lock"), holder_pid=lambda *_: None,
                                tracking=lambda *_: None, handler=lambda: denied_calls.append("send"))
    assert code == 4 and denied["outcome"] == "ERROR" and not denied_calls, \
        "provider dispatch without gateway authorization must be denied before lock or send"
    for seat in ("chatgpt", "gemini_web"):
        denied_calls = []
        denied, code = run_dispatch(SimpleNamespace(cwd="repo", dispatch_id="seat-0004", policy_seat=seat),
                                    lock=lambda *_: denied_calls.append("lock"), holder_pid=lambda *_: None,
                                    tracking=lambda *_: None, handler=lambda: denied_calls.append("send"))
        assert code == 4 and "scripts/web_seat.py" in denied["error"] and not denied_calls, \
            f"{seat} direct adapter dispatch must require the gateway policy receipt"
    import sle_policy
    from unittest.mock import patch
    plain_policy = sle_policy.defaults()
    plain_policy["council"]["dispatch"]["chatgpt"]["review"] = "split"
    with tempfile.TemporaryDirectory(prefix="sle-web-auth-") as temp, patch.object(
            sle_policy, "resolve", return_value={"sha": "policy-sha", "policy": {**plain_policy, "setup": {"confirmed": True}, "consent": {"web_transfer": "allow", "paid_resources": "allow", "cli_fallback": "allow"}}}):
        a = SimpleNamespace(cwd=temp, command="review", stage="review", continue_from=None)
        receipt = {"SLE_POLICY_SHA": "policy-sha", "SLE_POLICY_STAGE": "review",
                   "SLE_POLICY_COMMAND": "review", "SLE_POLICY_HOST": "claude"}
        assert authorize_dispatch(a, "chatgpt", receipt), "a forged environment receipt without gateway context must fail"
        with gateway_dispatch_context():
            assert authorize_dispatch(a, "chatgpt", receipt) is None, "valid gateway context and receipt should pass"
            assert authorize_dispatch(a, "chatgpt", {**receipt, "SLE_POLICY_SHA": "stale"}), \
                "stale gateway policy receipt must fail closed"
            assert authorize_dispatch(a, "chatgpt", {**receipt, "SLE_POLICY_COMMAND": "muse"}), \
                "gateway command must match the provider request"
            assert authorize_dispatch(a, "chatgpt", {**receipt, "SLE_POLICY_STAGE": "ship"}), \
                "policy stage must match the Web request stage"
        fallback_policy = sle_policy.defaults()
        fallback_policy["setup"]["confirmed"] = True; fallback_policy["consent"] = {"web_transfer": "allow", "paid_resources": "allow", "cli_fallback": "allow"}
        fallback_policy["council"]["dispatch"]["chatgpt"]["review"] = "fallback"
        with patch.object(sle_policy, "resolve", return_value={"sha": "policy-sha", "policy": fallback_policy}):
            fallback_env = {**receipt, "SLE_POLICY_RUN_ID": "run-1", "SLE_RESOURCE_OBSERVATION": json.dumps({
                "schema": "sle-resource-observation/v1", "observed_at": "2000-01-01T00:00:00+00:00",
                "policy_run_id": "run-1", "decision": {"host": "claude", "stage": "review",
                "policy_sha": "policy-sha", "policy_run_id": "run-1"}})}
            with gateway_dispatch_context():
                assert "stale" in authorize_dispatch(a, "chatgpt", fallback_env), \
                    "fallback resource observation freshness must be checked at the provider boundary"
                fresh = json.loads(fallback_env["SLE_RESOURCE_OBSERVATION"])
                fresh["observed_at"] = datetime.now().astimezone().isoformat()
                fresh["decision"]["host"] = "codex"
                assert "decision does not match" in authorize_dispatch(
                    a, "chatgpt", {**fallback_env, "SLE_RESOURCE_OBSERVATION": json.dumps(fresh)}), \
                    "fallback observation must be bound to the active host"
                fresh["decision"]["host"] = "claude"
                fresh["cli"] = {"codex": {"status": "exhausted"}}  # fallback 要有真實觸發原因才放行
                fresh["web"] = {"chatgpt": {"bridge_status": "ready"}, "gemini_web": {"bridge_status": "unavailable"}}
                ok_env = {**fallback_env, "SLE_RESOURCE_OBSERVATION": json.dumps(fresh)}
                assert authorize_dispatch(a, "chatgpt", ok_env) is None, "fresh, bound observation should pass"
                log_dir = Path(temp) / ".rsx" / "run" / "council"
                log_dir.mkdir(parents=True)
                (log_dir / "log.codex.jsonl").write_text(
                    json.dumps({"policy_run_id": "run-1", "command": "review", "status": "pause"}) + "\n", encoding="utf-8")
                assert "hard pause" in authorize_dispatch(a, "chatgpt", ok_env), \
                    "a hard pause logged after the observation must deny the send"
        # B01：一般（非 fallback／required）派發只要帶 run-id，同樣要查硬煞車
        plain_env = {**receipt, "SLE_POLICY_RUN_ID": "run-1"}
        with gateway_dispatch_context():
            assert "hard pause" in authorize_dispatch(a, "chatgpt", plain_env), "optional Web 派發不得繞過同 run 的硬煞車"
            assert authorize_dispatch(a, "chatgpt", {**plain_env, "SLE_POLICY_RUN_ID": "other-run"}) is None, "他 run 的 pause 不串帳"
        # B02：授權通過後、取鎖之後才出現的硬煞車，送出前最後一道必須擋下（真實 run_dispatch，替身只在 lock／handler）
        (log_dir / "log.codex.jsonl").unlink()
        sent: list = []

        @contextmanager
        def lock_then_pause(cwd, did):
            (log_dir / "log.codex.jsonl").write_text(
                json.dumps({"policy_run_id": "run-1", "command": "review", "status": "pause"}) + "\n", encoding="utf-8")
            yield True

        b = SimpleNamespace(cwd=temp, command="review", stage="review", continue_from=None, dispatch_id="seat-0099",
                            policy_seat="chatgpt")
        saved_env = {k: os.environ.get(k) for k in plain_env}
        os.environ.update(plain_env)
        try:
            with gateway_dispatch_context():
                out, code = run_dispatch(b, lock=lock_then_pause, holder_pid=lambda *_: None,
                                         tracking=lambda *_: contextlib.nullcontext(), handler=lambda: sent.append("send"))
        finally:
            for k, v in saved_env.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        assert code == 4 and "hard pause" in out["error"] and not sent, f"取鎖後才出現的硬煞車必須在送出前擋下：{out} {sent}"
    with tempfile.TemporaryDirectory(prefix="sle-web-core-") as temp:
        cwd = Path(temp)
        shared_dir = council_dir(cwd) / "web"
        shared_dir.mkdir(parents=True)
        gemini_state = {"provider": "gemini_web", "protocol": "sle-council-gemini/v1",
                        "request": {"command": "review", "dispatch_id": "gemini-0001"},
                        "expected_phase": "independent", "started": "2026-01-01T00:00:00+00:00",
                        "finished": {"status": "ok"}, "log_pending": [{"event_id": "pending"}],
                        "ack_pending": None, "send_uncertain": False, "send_state": "sent",
                        "awaiting": "reply", "read_stats": {}}
        (shared_dir / "gemini-0001.json").write_text(json.dumps(gemini_state), encoding="utf-8")
        try:
            read_state(cwd, "gemini-0001", RuntimeError, expected_seat="chatgpt")
            raise AssertionError("ChatGPT loader accepted Gemini-owned state")
        except RuntimeError as exc:
            assert "owner mismatch" in str(exc)
        mismatched_dispatch = {**gemini_state, "provider": "chatgpt", "protocol": "sle-council-web/v1",
                               "request": {**gemini_state["request"], "dispatch_id": "dispatch-B"}}
        (shared_dir / "dispatch-A.json").write_text(json.dumps(mismatched_dispatch), encoding="utf-8")
        try:
            read_state(cwd, "dispatch-A", RuntimeError, expected_seat="chatgpt")
            raise AssertionError("Web owner loader accepted an embedded dispatch id that differs from its filename")
        except RuntimeError as exc:
            assert "dispatch mismatch" in str(exc)
        (shared_dir / "dispatch-A.json").unlink()
        rows, open_ids = status_rows(cwd, load=lambda *_: gemini_state, send_state=lambda s:s.get("send_state"),
                                     lock=lambda *_: None, expected_seat="chatgpt")
        assert rows == [] and open_ids == [], "provider status must not expose or settle another provider's state"
        evidence_state = {"provider": "chatgpt", "protocol": "sle-council-web/v1",
                          "request": {"command": "review", "dispatch_id": "evidence-0001"},
                          "expected_phase": "independent", "started": "2026-01-01T00:00:00+00:00",
                          "finished": None, "last_need": {"outcome": "NEED_EVIDENCE"},
                          "log_pending": [{"status": "need_evidence"}], "ack_pending": {"reply_id": "reply-1"},
                          "send_uncertain": False, "send_state": "sent", "awaiting": "evidence",
                          "read_stats": {}, "deadline": time.time() + 60}
        (shared_dir / "evidence-0001.json").write_text(json.dumps(evidence_state), encoding="utf-8")
        rows, open_ids = status_rows(cwd, load=lambda *_: evidence_state, send_state=lambda s: s.get("send_state"),
                                     lock=lambda *_: None, expected_seat="chatgpt")
        assert len(rows) == 1 and rows[0]["state"] == "unsettled" and rows[0]["replay_available"] \
               and rows[0]["settlement_pending"] and rows[0]["terminal_outcome"] == "NEED_EVIDENCE", rows
        assert open_ids == ["evidence-0001"], "NEED_EVIDENCE with pending acknowledgement remains open until owner settlement"
        format_state = {**evidence_state, "request": {"command": "review", "dispatch_id": "format-0001"}, "awaiting": "format",
                        "last_need": {"outcome": "NEED_FORMAT"}, "log_pending": None, "ack_pending": None}
        (shared_dir / "format-0001.json").write_text(json.dumps(format_state), encoding="utf-8")
        rows, _ = status_rows(cwd, load=lambda *_: format_state, send_state=lambda s: s.get("send_state"),
                              lock=lambda *_: None, expected_seat="chatgpt")
        assert any(r["dispatch_id"] == "format-0001" and r["state"] == "need_format" for r in rows), ("awaiting=format 要顯示 need_format、不是 pending", rows)
        state = {"provider": "chatgpt", "request": {"command": "review", "change": "c", "round": 1, "dispatch_id": "seat-0002"}}
        def save(root: Path, value: dict) -> None:
            path = root / "state.json"
            path.write_text(json.dumps(value), encoding="utf-8")
        first = {"event_id": "event-a", "ts": "same", "status": "ok"}
        second = {"event_id": "event-b", "ts": "same", "status": "ok"}
        state["log_pending"] = [first, second]
        flush_log(cwd, state, "chatgpt", save)
        state["log_pending"] = [first]
        flush_log(cwd, state, "chatgpt", save)
        rows = [json.loads(line) for line in (council_dir(cwd) / "log.chatgpt.jsonl").read_text(encoding="utf-8").splitlines()]
        assert [row["event_id"] for row in rows] == ["event-a", "event-b"]
    import check_goal_ledger as ledger
    from unittest.mock import patch
    with tempfile.TemporaryDirectory(prefix="sle-web-transport-cas-") as temp:
        run = Path(temp) / ".rsx" / "run" / "goal"
        source = Path(temp) / "criteria.md"
        source.write_text("sent evidence", encoding="utf-8")
        expected = {str(source.resolve()): ledger._sha(source)}
        start = {"event": "start", "event_id": "start-event", "evidence_store": "cas-v1"}
        with patch(__name__ + ".current_research_run", return_value=str(run)), \
             patch.object(ledger, "transport_context", return_value=start):
            objects = capture_transport("dispatch-cas-001", "exact request", expected, "chatgpt")
            verify_transport("dispatch-cas-001", objects)
            assert ledger._cas_path(run, objects[0]["sha256"]).read_bytes() == b"exact request"
            source.write_text("mutated evidence", encoding="utf-8")
            try:
                verify_transport("dispatch-cas-001", objects)
                raise AssertionError("changed attachment must be rejected immediately before provider send")
            except ValueError as exc:
                assert "changed before provider invocation" in str(exc)
    with tempfile.TemporaryDirectory(prefix="sle-web-supplement-reservation-") as temp:
        run = Path(temp) / ".rsx" / "run" / "goal"
        run.mkdir(parents=True)
        (run / "ledger.jsonl").write_text("fixture-ledger\n", encoding="utf-8")
        source = Path(temp) / "initial.md"
        source.write_text("initial evidence", encoding="utf-8")
        policy_digest = hashlib.sha256(b"policy").hexdigest()
        start = {"event": "start", "event_id": "start-event", "evidence_store": "cas-v1", "run_id": "run-1",
                 "policy_digest": policy_digest}
        dispatch_id = "dispatch-supplement-001"
        with patch.object(ledger, "_ledger", return_value=[start]):
            with gateway_dispatch_context(str(run)):
                initial_transport = capture_transport(dispatch_id, "initial request", {str(source.resolve()): ledger._sha(source)},
                                                      "chatgpt-web")
            evidence = ledger._cas_capture(run, source, dispatch_id=dispatch_id, parents=["start-event"])
            evidence["role"] = "evidence"
            packet = {"schema": "sle-evidence-packet/cas-v1", "dispatch_id": dispatch_id,
                      "objects": [evidence], "manifest_sha256": ledger._v2_manifest_digest([evidence])}
            packet_path = ledger._cas_packet_path(run, dispatch_id)
            packet_path.parent.mkdir(parents=True, exist_ok=True)
            packet_path.write_text(json.dumps(packet), encoding="utf-8")
            with gateway_dispatch_context(str(run)):
                reserve_research_dispatch(dispatch_id, "chatgpt-web", initial_transport)
            extra = Path(temp) / "supplement.md"
            extra.write_text("supplement evidence", encoding="utf-8")
            with gateway_dispatch_context(str(run)):
                supplement_transport = capture_transport(dispatch_id, "supplement request",
                    {str(extra.resolve()): ledger._sha(extra)}, "chatgpt-web", "supplement-1")
            state = {"research_run": str(run), "request": {"dispatch_id": dispatch_id},
                     "transport_evidence_objects": initial_transport,
                     "supplements": [{"supplement_id": "supplement-1",
                                      "transport_evidence_objects": supplement_transport}]}
            effect = reserve_research_supplement(state, "supplement-1", "chatgpt-web", supplement_transport)
            assert effect["state"] == "reserved" and effect["attempt"] == 1
            evidence_objects = [evidence, {**supplement_transport[1], "role": "supplement"}]
            transport_objects = [*initial_transport, *supplement_transport]
            manifest = {row["source_path"]: row["sha256"] for row in evidence_objects}
            transport_manifest = {row["source_path"]: row["sha256"] for row in transport_objects}
            expected = {"evidence_manifest": manifest, "evidence_objects": evidence_objects,
                        "transport_manifest": transport_manifest, "transport_evidence_objects": transport_objects,
                        "transport_request_sha256": initial_transport[0]["sha256"]}
            assert effect["packet_sha256"] == ledger._seat_packet_digest(expected), "supplement reservation must match the eventual Direct Seat packet"
            assert reserve_research_supplement(state, "supplement-1", "chatgpt-web", supplement_transport)["attempt"] == 1, \
                "an unclaimed attempt is resumable after a crash"
            assert is_cas_object(evidence["object_path"], str(run)) and not is_cas_object(source, str(run)),                 "CAS is decided by the run's own store, not by a folder name"
            assert not is_cas_object(Path(temp) / "cas-v1" / "x", str(run)) and not is_cas_object(evidence["object_path"]),                 "a folder named cas-v1 (or no research run) is an ordinary path"
            claim_research_supplement(state, effect)
            try:
                reserve_research_supplement(state, "supplement-1", "chatgpt-web", supplement_transport)
                raise AssertionError("a claimed supplement must not authorize another provider send")
            except ValueError as exc:
                assert "never send again" in str(exc)
            mark_research_supplement(state, effect, "not_sent", reason="http_429_before_send")
            retried = reserve_research_supplement(state, "supplement-1", "chatgpt-web", supplement_transport)
            assert retried["state"] == "reserved" and retried["attempt"] == 2
            rollback_research_supplement(state, "supplement-1", supplement_transport[0]["sha256"])
            # M07: equal bytes under another logical source keep their own provenance entry
            twin = Path(temp) / "twin" / "initial.md"
            twin.parent.mkdir()
            twin.write_bytes(source.read_bytes())
            with gateway_dispatch_context(str(run)):
                twin_transport = capture_transport(dispatch_id, "twin request",
                    {str(twin.resolve()): ledger._sha(twin)}, "chatgpt-web", "supplement-2")
            assert twin_transport[1]["object_path"] == evidence["object_path"], "CAS stores identical bytes once"
            twin_packet = _supplement_packet(run, {**state, "supplements": []}, "chatgpt-web", "supplement-2", twin_transport)
            assert {str(source.resolve()), str(twin.resolve())} <= set(twin_packet["evidence_manifest"]), \
                "provenance must not be deduplicated by physical object path"
            # C02: the bridge reads staged read-only copies of the verified CAS bytes, not the live source
            with gateway_dispatch_context(str(run)):
                staged = stage_transport(dispatch_id, supplement_transport, "supplement-1-a3")
                extra.write_text("mutated after staging", encoding="utf-8")
                staged_extra = Path(staged[str(extra.resolve())])
                assert staged_extra.read_text(encoding="utf-8") == "supplement evidence"
                assert verify_staged(staged, supplement_transport)
                assert transport_payload(supplement_transport, supplement_transport[0]["source_path"]) == "supplement request"
                os.chmod(staged_extra, stat.S_IWRITE | stat.S_IREAD)
                staged_extra.write_text("tampered", encoding="utf-8")
                assert not verify_staged(staged, supplement_transport), "a staged byte change must be detected after send"
            with ledger._ledger_lock(run) as authority:
                assert authority["reservations"][dispatch_id]["packet_sha256"] == ledger._seat_packet_digest(
                    {"evidence_manifest": {evidence["source_path"]: evidence["sha256"]},
                     "evidence_objects": [evidence],
                     "transport_manifest": {row["source_path"]: row["sha256"] for row in initial_transport},
                     "transport_evidence_objects": initial_transport,
                     "transport_request_sha256": initial_transport[0]["sha256"]})


if __name__ == "__main__":
    if sys.argv[1:] == ["--self-check"]:
        self_check()
        print("web_seat_core self-check OK")
        sys.exit(0)
    print("web_seat_core 是共用函式庫；只有 --self-check 可直接執行", file=sys.stderr)
    sys.exit(2)
