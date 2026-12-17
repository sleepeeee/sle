#!/usr/bin/env python3
r"""direct_seat.py — 產生「研究帳本可計入的 direct seat」憑據（sle-seat-runtime/v1 artifact）。

信任模型（先讀這段）：憑據的可信度來自「登記表＋已持久化的來源列」，不是來自呼叫端給的旗標。
- 席位身分（seat_id／source／model_family）只能從下面的 PROFILES 登記表選，沒有任何旗標可自填或覆寫。
- `from-log` 只轉換 Council log 內「status=ok、outcome=COMPLETE」的來源列，並核對：來源列的 source 與登記表一致、
  發生在本 run 開始之後、報告原文的 sha256 出現在該派發的 state 檔裡、不是接續對話（接續＝看過前輪，不算盲審）、
  回程 JSON 內的 finding 嚴重度（有 Blocking／Critical／Major 即寫入 unresolved_blocking_findings，gate 會擋）。
- Guarded 機械計席要求結構化 findings。Trust 保留原文由主持者核實，不解析內容。兩者都要核對來源與允許的模型。
- `admit` 依登記表與非推論探測產生 admission；探測不過的 profile 不寫進合格清單。
- gate（check_goal_ledger v2）另外要求每席的 (source, model_family) 在 admission 的合格清單內。
這個腳本與 gate 仍在同一個本機信任域：它防的是錯配與誤用，不防同一 OS 帳號的惡意程序（威脅模型見 policy.md）。

用法：
  direct_seat.py admit    --cwd <專案根> --run-id R --policy-digest SHA256 --host codex --profile claude-cli --profile codex-subagent --profile school-agent [--profile chatgpt-web …]
  關帳／後繼依賴審查席：先 check_goal_ledger closure-snapshot，再 `--stage closure --kind review`（報告須含
  sle-batch-closure-review/v2 或 sle-route-dependency-review/v2 欄位，且須是該席正式回程物件本身的欄位、綁快照雜湊；正文另貼的 JSON 不算）；產出後 record-seat 只結清預派送、不入帳。
  同意欄位（schema、verdict、各雜湊、route_id）的位置：正式回程物件的頂層（ChatGPT），或 Gemini 模板定義的 analysis 內同名欄位；兩處都有時頂層為準。
  正式回程物件＝Web provider 收件時記在 owner 狀態的那一個（from-log 帶進憑據的 formal_return）；findings 與同意都只讀它。
  沒有 provider 記錄的來源（host／school agent、舊憑據）：正文中符合規則的物件必須唯一，多於一個就回報歧義、不取第一個。
  direct_seat.py run      --cwd <專案根> --run <帳本目錄> --profile claude-cli|codex-cli|gemini-cli|school-agent --round N --kind muse|review|drift
                          --prompt-file P.md --evidence F [F…] [--stage design]
  direct_seat.py from-log --cwd <專案根> --run <帳本目錄> --profile chatgpt-web --dispatch-id ID
                          --kind muse|review|drift --report <回程原文檔> --evidence F [F…] [--stage design]
  direct_seat.py --self-check
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_goal_ledger as ledger  # noqa: E402
import drift_inventory  # noqa: E402
import web_seat_core  # noqa: E402

KINDS = ("muse", "review", "drift")
FRESH = timedelta(hours=1)
# 登記表：席位身分的唯一來源在 check_goal_ledger.SEAT_PROFILES（gate 也只承認它）；這裡只補產生端需要的欄位。
# family 是平台標示（不猜底層廠牌）：學校模型只知道 edu-main，所以 family 就是 edu-main。
_SP = ledger.SEAT_PROFILES
PROFILES = {
    **{n: {**p, "type": "cli", "arm": n[:-4]} for n, p in _SP.items() if n.endswith("-cli")},
    "school-agent": {**_SP["school-agent"], "type": "agent", "models": ("edu-main",)},
    "claude-subagent": {**_SP["claude-subagent"], "type": "host"},
    "codex-subagent": {**_SP["codex-subagent"], "type": "host"},
    "agy-subagent": {**_SP["agy-subagent"], "type": "host"},
    "chatgpt-web": {**_SP["chatgpt-web"], "type": "web", "arm": "chatgpt", "seat": "chatgpt"},
    "gemini-web": {**_SP["gemini-web"], "type": "web", "arm": "gemini_web", "seat": "gemini_web"},
}


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat()


ROUND_PHASE = {"design": "plan", "conclusion": "ship", "close": "ship"}  # 第一關＝設計、第二關與第三關收尾 drift＝成果；closure 關帳席不計輪


def _round_gate(a, project: Path) -> list:
    """研究審查席與 plan／ship 共用 sle_policy.check_round_budget：同一 run 目錄、同關、每席每輪有界。
    回傳本次登記的 id 清單；登記後確定沒送出就要 _void 作廢。"""
    if a.stage not in ROUND_PHASE:
        return []
    import sle_policy
    unit = getattr(a, "task_id", a.run.name) + (f"/{a.unit}" if getattr(a, "unit", None) else "")  # 同一 run 多題各自計輪時用 --unit 分開
    admitted: list = []
    # 宿主子代理每個獨立 context 是一個席位：輪數帳按「profile:agent_id」計，N=3 時三個獨立子代理才湊得滿；同一 context 重試仍受上限
    seat_key = f"{a.profile}:{a.agent_id.strip()}" if PROFILES[a.profile]["type"] == "host" and (getattr(a, "agent_id", "") or "").strip() else a.profile
    if PROFILES[a.profile]["type"] == "host" and not getattr(a, "agent_id", None):
        seat_key = f"{a.profile}:slot-{a.seat_index}"
    resolved: dict = {}
    run_id = getattr(a, "policy_run_id", None)
    policy = sle_policy.resolve(project, run_id=run_id)["policy"]
    why = sle_policy.check_round_budget(policy, project, ROUND_PHASE[a.stage],
                                        unit, getattr(a, "round", None), seat_key, {"drift": "drift_hunt"}.get(a.kind, a.kind),
                                        admitted=admitted, resolved=resolved)
    if why:
        raise SystemExit(str(why))
    if "round" in resolved:
        a.round = resolved["round"]  # 閘門解析後的輪號回填：下游（--round 傳給 adapter）與輪數帳同一個數
    return admitted


def _effective_rounds(project: Path) -> int:
    """輪數帳的有效登記數（略過被作廢列指到的）。回歸測試用。"""
    import sle_policy
    path = project / sle_policy.ROUND_LEDGER
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.is_file() else []
    voided = {r["void"] for r in rows if "void" in r}
    return sum(1 for r in rows if "void" not in r and r.get("id") not in voided)


_REAL_GATE = None  # self-check 把真的 _round_gate 放這裡（舊夾具期間 _round_gate 被換成空閘）


@contextlib.contextmanager
def _real_gate():
    global _round_gate
    stub, _round_gate = _round_gate, _REAL_GATE
    try:
        yield
    finally:
        _round_gate = stub


def _void(project: Path, ids) -> None:
    if ids:
        import sle_policy
        sle_policy.void_round_admission(project, ids)


def _start(a) -> tuple[Path, list, dict]:
    project = a.cwd.resolve()
    if a.run.resolve().parent != project / ".rsx" / "run":
        raise SystemExit("研究目錄不屬於指定專案")
    if not (a.run / "ledger.jsonl").exists():
        ctx = ledger.trust_context(a.run)
        prior = []
        with ledger._ledger_lock(a.run, allow_closing=True) as authority:
            for did, reservation in authority["reservations"].items():
                if not reservation.get("artifact"):
                    try:
                        op = reservation.get("operation") or []
                        source = PROFILES.get(op[5], {}).get("type") if len(op) > 5 else None
                        web = source == "web"
                        prior.extend(web_seat_core.prior_web_reports(project, did, reservation.get("receipt_sha256"),
                                                                    required=web and reservation["state"] == "finished_unrecorded"))
                    except (OSError, ValueError, KeyError, TypeError) as exc:
                        raise SystemExit(f"無法核對 {did} 的盲審曝光，請查原件：{exc}") from exc
                    continue
                path = project / ".rsx/run/council/direct-seat" / Path(reservation["artifact"]).name
                raw = path.read_bytes()
                if hashlib.sha256(raw).hexdigest() != reservation["receipt_sha256"]:
                    raise SystemExit("已收回的席位原件變更，請核實後再續作")
                item = json.loads(raw)
                if ledger._sha(Path(item["report"])) != item["report_sha256"]:
                    raise SystemExit("席位報告已改變，無法核對曝光與派發版本")
                prior.append({**item, "event": "direct-seat", "event_id": item["source_event_id"],
                              "_operation": reservation.get("operation")})
        a.task_id, a.policy_run_id = ctx["task_id"], ctx["run_id"]
        return project, prior, ctx
    led = ledger._ledger(a.run)
    start = next((r for r in led if r["event"] == "start" and r.get("ledger_schema") == ledger.LEDGER_V2), None)
    if not start:
        raise SystemExit("只支援已建立 v2 的 run（先 check_goal_ledger start --ledger-schema v2）")
    if a.run.resolve().parent != project / ".rsx" / "run" or str(project) != start["project_id"]:
        raise SystemExit("--cwd 與 --run 必須指同一專案的帳本")
    import sle_policy
    if sle_policy.lock_path(project, start["run_id"]).exists():
        a.policy_run_id = start["run_id"]
    return project, led, start


# 第一關三類／第二關結論 review／第三關收尾 drift；closure＝關帳與後繼依賴審查席（帳本零寫入，record-seat 只結清預派送），
# 與科學第三關的 close／drift 義務分開，互不頂替。
STAGE_KIND = {"design": KINDS, "conclusion": ("review",), "close": ("drift",), "closure": ("review",)}


def _parents(led: list, start: dict, a) -> list:
    """閘門（_v2_stage_gate）要求的因果 parent：design＝start；conclusion＝freeze；close＝freeze＋全部 conclusion review。"""
    if a.kind not in STAGE_KIND[a.stage]:
        raise SystemExit(f"stage={a.stage} 只收 kind={STAGE_KIND[a.stage]}")
    if start.get("governance") == "trust":
        if a.stage == "closure":
            raise SystemExit("Trust 不建立機械關閉收據")
        return []
    if a.stage in {"design", "closure"}:
        return [start["event_id"]]
    freezes = [r for r in led if r["event"] == "freeze" and r.get("ledger_schema") == ledger.LEDGER_V2]
    if not freezes:
        raise SystemExit(f"stage={a.stage} 需要先有 freeze")
    if a.stage == "conclusion":
        return [freezes[0]["event_id"]]
    concl = [r["event_id"] for r in led if r["event"] == "direct-seat" and r.get("stage") == "conclusion" and r.get("kind") == "review"]
    if not concl:
        raise SystemExit("stage=close 需要先有 conclusion review 席位憑據")
    return [freezes[0]["event_id"], *concl]


def _hard_pause(project: Path, start: dict, kind: str) -> None:
    """送出／轉換前查同 run 的 Council 硬煞車（pause／blocked／orphan_reap_failed、log 無法確認）；有就拒絕。"""
    import sle_policy
    stage = {"muse": "muse", "review": "review", "drift": "drift_hunt"}[kind]
    # 派發時漏帶 --policy-run-id 的硬煞車列沒有 run 綁定：以本 run 開始時間為下界一併納入；規則只在 sle_policy.active_hard_pauses 一處
    _, pauses = sle_policy._run_resource_events(str(project), start["run_id"], stage, unbound_since=start.get("ts"))
    if start.get("governance") == "trust" and start["task_id"] != start["run_id"]:
        run = project / ".rsx/run" / start["run_id"]
        # 此處也在鎖內呼叫，只讀原子發布的快照，不能再取一次鎖。
        path = ledger._ledger_lock_path(run).with_suffix(".json")
        prior = json.loads(path.read_bytes()).get("prior_runs", []) if path.exists() else []
        for ident in set([start["task_id"], *prior]):
            pauses.extend(sle_policy._run_resource_events(str(project), ident, stage)[1])
    if pauses:
        raise SystemExit(f"同 run 有硬煞車（含未綁 run 的新列），不產生憑據：{pauses}；派發時請帶 --policy-run-id，先排除再產生憑據")


META_KEYS = ("dispatch_id", "head_sha", "base_sha", "sle_sha", "sle_repo", "target_repo", "protocol", "command", "phase", "stage", "change",
             "round", "status", "model", "host", "independence", "contract_repo", "contract_sha", "model_family", "context_id")
_INCOMPLETE_WORDS = r"(?:incomplete[-_ ]verification|驗證不完整|無法完成驗證|驗證未完成|未完成驗證)"
INCOMPLETE_CLAIM = re.compile(
    r"^[\s>*\-]*(?:(?:status|狀態|結論|result|pause_reason|驗證狀態)\s*\*{0,2}\s*[:：=]\s*\*{0,2}\s*)?[\"']?" + _INCOMPLETE_WORDS + r"[\"']?\s*(?:[:：，,。.]|$)"
    r"|^[\s>*\-]*[\"']?(?:status|狀態|驗證狀態)[\"']?\s*[:：=]\s*[\"']?(?:PAUSE[D]?|NEEDS?[_ ]EVIDENCE|未完成)"  # 正式停止格式：status PAUSE／PAUSED（review spec）、GPT 的 NEED_EVIDENCE
    r"|[\"'](?:status|pause_reason)[\"']\s*:\s*[\"'](?:PAUSE[D]?|NEEDS?[_ ]EVIDENCE|" + _INCOMPLETE_WORDS + r")[\"']", re.M | re.I)


def _report_text(raw: bytes) -> str:
    """Report bytes as text exactly the way `Path.read_text` would give it (newlines normalised): the one decode every report check uses."""
    return raw.decode("utf-8", errors="replace").replace(chr(13) + chr(10), chr(10)).replace(chr(13), chr(10))


def _incomplete(text: str) -> bool:
    """報告在「狀態宣告」位置自稱 incomplete-verification（行首或 status 欄位），才算驗證不完整；
    一般文句裡討論這個名稱（例：已完整驗證，incomplete-verification 分支已修）不算。"""
    t = (text or "").replace("*", "").replace("`", "")  # 剝 Markdown 粗體與反引號
    t = re.sub(r"(?m)^\s*\|\s*([^|\n]+?)\s*\|\s*", r"\1: ", t)  # 表格列「| status | PAUSE |」→「status: PAUSE |」
    return bool(INCOMPLETE_CLAIM.search(t))


_ID_TOKEN = re.compile(r"[A-Za-z0-9_./:+@\\-]{1,64}")  # 識別符樣式：sha、id、路徑、短代號；含空白或中文的敘述不是


def _short_scalar(v) -> bool:
    return isinstance(v, (int, float, bool)) or v is None or (isinstance(v, str) and bool(_ID_TOKEN.fullmatch(v)))


def _strip_meta(o):
    """去掉協定回顯的欄位：值是識別符樣式的短純量（sha、檔名、id、數字、布林、null）一律去掉，不論鍵名；含空白或中文的敘述不去掉。"""
    if isinstance(o, dict):
        return {k: _strip_meta(v) for k, v in o.items() if not _short_scalar(v)}  # 識別符樣式的值（含附件清單的 name／sha256／bytes）是協議回顯，不是內容
    if isinstance(o, list):
        return [_strip_meta(v) for v in o]
    return o


def _leaves(o) -> list:
    if isinstance(o, dict):
        return [x for v in o.values() for x in _leaves(v)]
    if isinstance(o, list):
        return [x for v in o for x in _leaves(v)]
    return [o] if isinstance(o, str) else []


def _nums(o) -> int:
    if isinstance(o, dict):
        return sum(_nums(v) for v in o.values())
    if isinstance(o, list):
        return sum(_nums(v) for v in o)
    return 1 if isinstance(o, (int, float)) and not isinstance(o, bool) else 0


def _canon_objects(text: str, min_len: int = 40) -> set:
    """文字裡所有能解析成 JSON 物件的區塊：去掉元資料後轉成正規化字串（鍵排序、無空白）。
    共同骨架不收：正規化後 <40 字、或實質內容少（字串葉子合計 <20 字且數字 <6 個）、或葉子全是本工具附的指令範例。"""
    instr = _ALL_INSTRUCTIONS  # 字串（本工具附的全部指令文字）
    out = set()
    for o in ledger._report_json_objects(text):
        s = _strip_meta(o)
        c = json.dumps(s, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        # 去元資料後正規化長度 ≥40、有實質內容，且至少有一個葉子不是本工具指令文字原樣（≥8 字才用子字串判，短的一律算內容）
        lv = _leaves(s)
        if (len(c) >= min_len and (sum(map(len, lv)) >= 20 or _nums(s) >= 6)
                and (not lv or any(not (len(x) >= 8 and x in instr) for x in lv))):  # 沒有字串葉子（純數字內容）照算
            out.add(c)
    return out


def _exposed_in_text(led: list, text: str) -> list:
    """prompt／request／證據檔內容含已登記席位報告的路徑、檔名、sha256，或報告內文的長句（≥40 字）＝已接觸他席結果。"""
    hits = []
    input_objects = None
    for r in led:
        if r["event"] != "direct-seat":
            continue
        report = Path(r["report"])
        for needle in (str(report.resolve()), report.name, r.get("report_sha256")):
            if needle and needle in text:
                hits.append(needle)
        try:
            body = report.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise SystemExit(f"已登記席位的報告讀不到，無法檢查盲審曝光：{report}（{exc}）")
        lines = []
        for line in body.splitlines():
            line = line.strip()
            structural = line in ("{", "}", "[", "]", "},", "],") or line.startswith("```")
            jsonish = line.startswith(("{", "[", '"'))
            if jsonish and _ID_TOKEN.fullmatch(line.split(":", 1)[-1].strip(' ,"')):
                continue  # 值是識別符樣式（sha、檔名、id、路徑、數字）的欄位不是報告內容：協議要求兩席各自回顯（dispatch_id、head_sha、附件清單的 name／sha256…）；含空白或中文的敘述照算
            if (not structural and len(line) >= (40 if jsonish else 4)  # JSON 風格的行要夠長才算內容（避免 {"findings": []} 這類共同骨架誤判）
                    and line not in _ALL_INSTRUCTIONS and line not in lines):
                lines.append(line)  # 排除 JSON／fence 結構行與本工具自己附的指令行（被前一席復述不算他席內容）
        # JSON 報告：按解析後的物件整個比對（縮排、空白、拆行都繞不過）；共同骨架（正規化後 <40 字）不算
        prior_objs = _canon_objects(body)
        if prior_objs:
            if input_objects is None:
                input_objects = _canon_objects(text)
            if prior_objs & input_objects:
                hits.append("整份 JSON 報告（解析後相同）")
        found = [ln for ln in lines if ln in text]
        # 任一長句（≥40 字）整句出現就算；短報告（行少）要大半整句出現；一般報告要有 3 行以上且過半。避免常見短語造成誤判。
        if any(len(ln) >= 40 for ln in found) or (lines and len(found) / len(lines) >= 0.5 and len(found) >= (1 if len(lines) <= 2 else 3)):
            hits.append(found[0][:40] + "…")
    return hits


def _prior_reports(led, files, message):
    """Trust 只隔離實際原件、逐位元副本和直接路徑。內容與獨立性留給主持者。"""
    paths = {Path(p).resolve() for p in files}
    digests = set(files.values())
    # 檔案路徑在 JSON、Markdown、Windows 可能分別使用雙反斜線、斜線與反斜線。
    text = os.path.normcase(message.replace("\\\\", "\\").replace("\\", "/"))
    return [r["report"] for r in led if r.get("report") and (
        Path(r["report"]).resolve() in paths or r.get("report_sha256") in digests
        or r.get("file_sha256") in digests or os.path.normcase(Path(r["report"]).resolve().as_posix()) in text)]


def _evidence_text(paths) -> str:
    out = []
    for p in paths:
        try:
            sealed = None
            if isinstance(p, tuple):  # (logical source, sealed CAS object): the object's bytes are the content, the source only names it
                p, sealed = p
            path = Path(p)
            if path.name.startswith("drift-inventory-") and path.suffix == ".jsonl":
                out.append(drift_inventory.read_metadata(path, Path(sealed).read_bytes() if sealed else None))
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if len(text) > 2_000_000:  # 一般證據不做串流掃描，超出可完整比對的範圍則拒絕。
                raise SystemExit(f"證據檔超過 200 萬字元，無法完整檢查盲審曝光（拒絕，不截斷）：{p}")
            out.append(text)
        except (OSError, ValueError) as exc:
            raise SystemExit(f"證據檔讀不到，無法檢查盲審曝光：{p}（{exc}）")
    return chr(10).join(out)


def _manifest(a, led: list) -> tuple[dict, list]:
    missing = [str(p) for p in a.evidence if not p.is_file()]
    if missing:
        hint = (f"。未核實前不計席。回覆 {a.report}，原件 {ledger._cas_packet_path(a.run, a.dispatch_id)}"
                if getattr(a, "report", None) and getattr(a, "dispatch_id", None) else "")
        raise SystemExit(f"evidence 不存在：{missing}{hint}")
    evidence = [p.resolve() for p in a.evidence]
    prior = {str(Path(r["report"]).resolve()) for r in led if r["event"] == "direct-seat" and r.get("report")}
    return {str(p): ledger._sha(p) for p in evidence}, [str(p) for p in evidence if str(p) in prior]


def _drift_inventory(project: Path, kind: str, files: dict) -> str | None:
    if kind != "drift":
        return None
    inventories = [Path(name) for name in files if drift_inventory.is_inventory(Path(name))]
    if len(inventories) != 1 or inventories[0].parent != project / ".rsx" / "run" / "review":
        raise SystemExit("正式漂移席位須附本專案的唯一機械清單，先執行 direct_seat.py inventory")
    return str(inventories[0])


def _check_initial_input_versions(start: dict, manifest: dict) -> None:
    if start.get("governance") != "trust" and (problem := ledger._v2_initial_input_problem(start, manifest)):
        raise SystemExit(problem)


def _verify_snapshots(run: Path, rows: list[dict]) -> None:
    if any(not ledger._cas_verify(run, row) for row in rows):
        raise SystemExit("派席 CAS 快照在傳輸前改變或缺失；未呼叫 provider，請重新 preflight")


def _reservation_packet(manifest: dict, evidence_objects: list[dict], transport_objects: list[dict] | None = None,
                        request_sha256: str | None = None) -> dict:
    transport_objects = transport_objects or []
    transport_manifest = {row["source_path"]: row["sha256"] for row in transport_objects}
    return {"evidence_manifest": manifest, "evidence_objects": evidence_objects,
            "transport_manifest": transport_manifest, "transport_evidence_objects": transport_objects,
            "transport_request_sha256": request_sha256}


def _reserve_dispatch(run: Path, start: dict, dispatch_id: str, packet: dict, *,
                      anchor=None, operation=None, pause_check=None) -> dict:
    return ledger.reserve_dispatch(run, dispatch_id=dispatch_id,
                                   ledger_sha256=anchor["sha256"] if anchor else ledger._sha(run / "ledger.jsonl"),
                                   ledger_lines=anchor["lines"] if anchor else None,
                                   operation=operation, pause_check=pause_check, task_digest=start.get("task_digest"),
                                   policy_digest=start["policy_digest"],
                                   packet_sha256=ledger._seat_packet_digest(packet))


def _require_reservation(run: Path, start: dict, dispatch_id: str, packet: dict) -> dict:
    expected = _reservation_packet(packet["evidence_manifest"], packet["evidence_objects"],
                                   packet.get("transport_evidence_objects"), packet.get("transport_request_sha256"))
    digest = ledger._seat_packet_digest(expected)
    with ledger._ledger_lock(run) as authority:
        reservation = authority.get("reservations", {}).get(dispatch_id)
        if (not reservation or reservation.get("state") not in {"reserved", "send_uncertain", "recorded"}
                or (start.get("governance") == "trust" and reservation.get("state") != "send_uncertain")
                or not ledger._ledger_prefix_ok(run, reservation)
                or reservation.get("policy_digest") != start.get("policy_digest")
                or reservation.get("packet_sha256") != digest):
            raise SystemExit(f"預派送 reservation 缺失或與本次 CAS packet 不符：{dispatch_id} "
                             f"state={reservation.get('state') if reservation else 'missing'} "
                             f"packet={reservation.get('packet_sha256') if reservation else None} expected={digest}")
        return reservation


def _mark_send_uncertain(run: Path, dispatch_id: str) -> None:
    with ledger._ledger_lock(run) as authority:
        reservation = authority.get("reservations", {}).get(dispatch_id)
        if not reservation:
            raise SystemExit(f"provider invocation has no dispatch reservation: {dispatch_id}")
        if reservation.get("state") == "recorded":
            return
    try:
        ledger.settle_dispatch(run, dispatch_id=dispatch_id, state="send_uncertain")
    except ValueError as exc:  # terminal reservation (not_sent / finished_unrecorded ...): refuse cleanly, not a traceback
        raise SystemExit(f"dispatch reservation 已終結，不能轉為送出不確定：{dispatch_id}（{exc}）")


def _host_dispatch_id(profile: str, kind: str, stage: str, agent_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", agent_id.strip())[:16]
    return f"{profile}-{kind}-{safe}-{hashlib.sha256((stage + ':' + agent_id.strip()).encode()).hexdigest()[:10]}"


def _require_registered_backend(project: Path, name: str) -> None:
    if PROFILES[name]["type"] != "agent":
        return
    import sle_policy
    if name not in sle_policy.resolve(str(project), active=True)["policy"]["council"]["fallback"]["custom_backends"]:
        raise SystemExit(f"{name} 是使用者自備後端，未列在 council.fallback.custom_backends：此環境沒有配置它，不探測、不呼叫")


def _dispatch_inputs(a, project: Path, led: list, start: dict, extra_prompt: str = "") -> tuple[dict, list]:
    """封存同一份派件，先核對來源、權限與原件。"""
    run = a.run.resolve()
    _require_registered_backend(project, a.profile)  # 探測與呼叫前都先看現行政策：撤銷登記立即生效，舊 admission 也不能繞過
    trust = start.get("governance") == "trust"
    problems = [] if trust else ledger._v2_admission_problems(run, start) + ledger._v2_initial_evidence_problems(run, start)
    profile = PROFILES[a.profile]
    if not trust and (profile["source"], profile["family"]) not in ledger._admission_quals(run, start):
        problems.append(f"{a.profile} 不在本 run 的 admission 合格清單")
    if profile["type"] == "web":
        import sle_policy
        try:
            if sle_policy.resolve(str(project), run_id=start["run_id"])["sha"] != start["policy_digest"]:
                problems.append("Web 派發政策 sha 與帳本 start 不符")
        except sle_policy.PolicyError as exc:
            problems.append(f"無法核對 Web 派發政策：{exc}")
    if a.stage == "design" and any(row["event"] == "freeze" for row in led):
        problems.append("已凍結，不能再派第一關席位")
    if a.stage != "closure" and any(row["event"] == "final-check" for row in led):
        problems.append("首次終驗已登記，不能再派 v2 席位")
    if problems:
        raise SystemExit("；".join(problems))
    parents = _parents(led, start, a)
    if not trust and a.stage == "close":
        freeze = next(row for row in led if row["event"] == "freeze")
        reviews = [row for row in led if row.get("stage") == "conclusion" and row.get("kind") == "review"]
        eligible, issues = ledger._v2_reviewed_seats(
            run, start, reviews, lower=ledger._ts(freeze["ts"]), required_parents={freeze["event_id"]})
        if issues:
            raise SystemExit("；".join(issues))
        if ledger._independent(eligible) < ledger._led_seats(led):
            raise SystemExit("收尾派發須等本帳本要求席數的獨立合格結論 review 回程並登記")
    _hard_pause(project, start, a.kind)
    # 先封存、再檢查：版本檢查、盲審曝光掃描、prompt 與 reservation 全部用封存後的同一批位元組（CAS 物件），
    # 不再各自重讀可變的工作檔。檢查不過就在呼叫任何 provider 之前拒絕。
    missing = [str(p) for p in a.evidence if not p.is_file()]
    if missing:
        raise SystemExit(f"evidence 不存在：{missing}")
    paths = [p.resolve() for p in a.evidence]
    prior = {str(Path(r["report"]).resolve()) for r in led if r["event"] == "direct-seat" and r.get("report")}
    exposed = [str(p) for p in paths if str(p) in prior]
    dispatch_id = getattr(a, "dispatch_id", None) or f"direct-{uuid.uuid4().hex}"
    a.dispatch_id = dispatch_id
    snapshots = [ledger._cas_capture(run, path, dispatch_id=dispatch_id, parents=parents) for path in paths]
    manifest = {row["source_path"]: row["sha256"] for row in snapshots}
    context = None
    command = "drift_hunt" if a.kind == "drift" else a.kind
    web_stage = ROUND_PHASE.get(a.stage, command) if a.kind != "muse" else command
    if getattr(a, "prompt_file", None):
        context = ledger._cas_capture(run, a.prompt_file, dispatch_id=dispatch_id, parents=parents)
        context["role"] = "context"
        if profile["type"] == "web":
            context["policy_stage"] = web_stage
    if any(not ledger._cas_verify(run, row) for row in (*snapshots, *([context] if context else []))):
        raise SystemExit("派席 CAS 快照在封存後即不一致；未派發")
    _check_initial_input_versions(start, manifest)
    a._evidence_snapshots = snapshots + ([context] if context else [])
    host = ledger._research_host(start)
    if host:
        import sle_policy
        if not trust and a.stage == "design" and a.kind == "muse":
            if problem := ledger._muse_problem(start, manifest, led):
                raise SystemExit(problem)
        if profile["type"] != "web":
            rows = [r for r in led if r.get("event") == "direct-seat" and r.get("stage") == a.stage
                    and r.get("kind") == a.kind and r.get("evidence_manifest") == manifest]
            import research_cli
            admitted = (set(sle_policy.CLI_PROVIDERS) if trust else
                        {source[:-4] for source, _ in ledger._admission_quals(run, start) if source.endswith("-cli")})
            capped, resolved = set(), {}
            if a.stage in ROUND_PHASE:
                unit = getattr(a, "task_id", run.name) + (f"/{a.unit}" if getattr(a, "unit", None) else "")
                locked = sle_policy.resolve(project, run_id=start["run_id"])["policy"]
                for arm in admitted:
                    resolved.clear()
                    denial = sle_policy.check_round_budget(
                        locked, project, ROUND_PHASE[a.stage], unit,
                        getattr(a, "round", None), arm + "-cli", "drift_hunt" if a.kind == "drift" else a.kind,
                        check_only=True, resolved=resolved)
                    if denial:
                        if getattr(denial, "kind", "") != "exhausted" or (trust and "round" not in resolved):
                            raise SystemExit(denial)
                        capped.add(arm)
            if trust:
                a.round = resolved.get("round") or getattr(a, "round", None)
                operation = _operation(start, a)
                rows = [r for r in rows if (r.get("_operation") or [])[:5] == operation[:5]
                        and not r.get("prior_seat_exposure") and r.get("blind") is not False
                        and r.get("authorization", {}).get("observation", {}).get("status") == "ok"]
                # 同一上下文只有一個來源。原話全保留，來源占用不等於主張獲得獨立支持。
                rows = list({r["context_id"]: r for r in rows if r.get("context_id")}.values())
            round_key = [getattr(a, "unit", None), resolved.get("round")]
            context["research_round"] = round_key
            order = sle_policy.research_order(str(project), start["run_id"], host, a.kind, rows,
                                              start["required_seats"] if trust else ledger._led_seats(led), admitted=admitted,
                                              web_stage=web_stage,
                                              rejected=research_cli.rejected_returns(run, a.stage, a.kind, manifest, round_key) if capped else {}, capped=capped)
            if order.get("policy_digest") != start["policy_digest"]:
                raise SystemExit("研究派席與起帳政策不符")
            # Trust 主持者調度已准來源，預約、啟動都不等於已完成審查。
            problem = (sle_policy.research_source_problem(order, a.profile) if trust else
                       sle_policy.research_order_problem(order, host, a.kind, start["run_id"], a.profile))
            if problem:
                raise SystemExit(f"{problem}；{order.get('reason')}；CLI={order.get('cli')}")
            context["research_order"] = order
            context["research_profile"] = a.profile
            if trust:
                context["research_prompt"] = "native-v1"
            a.research_host = host
        elif getattr(a, "host", host) != host:
            raise SystemExit("Web 席主持者與起帳不符")
    elif profile["type"] == "cli":
        raise SystemExit("舊帳不可增派原生 CLI")
    a._transport_evidence = [row["object_path"] for row in snapshots]
    if context:
        a._context_snapshot = context["object_path"]
    a._prompt_text = Path(context["object_path"]).read_text(encoding="utf-8") if context else ""
    if profile["type"] != "web":
        a._reviewer_prompt = reviewer_prompt(start, a.kind, a._prompt_text, snapshots, context)
    _drift_inventory(project, a.kind, manifest)
    if trust:
        exposed = _prior_reports(led, {r["source_path"]: r["sha256"] for r in a._evidence_snapshots},
                                 "\n".join([a._prompt_text, extra_prompt, _sealed_text(snapshots)]))
    else:
        exposed += _exposed_in_text(led, a._prompt_text + chr(10) + extra_prompt + chr(10) + chr(10).join(manifest))
        exposed += _exposed_in_text(led, _sealed_text(snapshots))
    if exposed:
        raise SystemExit(f"盲審輸入含已登記他席報告（{len(exposed)} 處）；未派發")
    if not (trust and profile["type"] == "host"):
        ledger._cas_write_packet(run, dispatch_id, a._evidence_snapshots, {"stage": a.stage, "kind": a.kind})
    return manifest, parents


def _sealed_text(snapshots: list[dict]) -> str:
    """Exposure-scan text read from the sealed CAS bytes. A mechanical drift inventory is validated through its working
    path (metadata shape) but only when that file still equals the sealed bytes."""
    out = []
    for row in snapshots:
        source, sealed = Path(row["source_path"]), Path(row["object_path"])
        if source.name.startswith("drift-inventory-") and source.suffix == ".jsonl":
            text = drift_inventory.read_metadata(source, sealed.read_bytes())
            if ledger._sha(source) != row["sha256"]:
                raise SystemExit(f"機械清單在封存後被改動，拒絕：{source}")
            out.append(text)
        else:
            out.append(_evidence_text([sealed]))
    return chr(10).join(out)


def _ledger_anchor(run: Path) -> dict:
    if not (run / "ledger.jsonl").exists():
        return {"task_digest": ledger.trust_context(run)["task_digest"], "sha256": None, "lines": None}
    raw = (run / "ledger.jsonl").read_bytes()
    return {"sha256": hashlib.sha256(raw).hexdigest(), "lines": len(raw.splitlines(keepends=True))}


def _operation(start, a):
    import sle_policy
    # 原件按內容比對，改路徑或順序不會建立新命題。漂移清單每次重建，不代表命題。
    digests = sorted({r["sha256"] for r in getattr(a, "_evidence_snapshots", [])
                      if r.get("role") != "context" and not (a.kind == "drift" and drift_inventory.is_inventory(Path(r["source_path"])))})
    inputs = hashlib.sha256("".join(digests).encode()).hexdigest() if digests else None
    slot = getattr(a, "seat_index", 1)
    if not 1 <= slot <= (start.get("required_seats", ledger.SEATS) if PROFILES[a.profile]["type"] == "host" else 1):
        raise SystemExit("宿主席次超出本題原訂席數")
    return [start.get("task_id", start["run_id"]), sle_policy._unit_key(getattr(a, "unit", None)),
            a.stage, a.kind, 1 if a.stage == "closure" else getattr(a, "round", None) or 1,
            a.profile, inputs, slot]


def preflight(a, *, probe=None, extra_prompt="") -> dict:
    anchor = _ledger_anchor(a.run.resolve())  # read before any qualification check: a later freeze can only invalidate it
    project, led, start = _start(a)
    prompt = a.prompt_file.read_text(encoding="utf-8") + "\n" + extra_prompt
    manifest, _ = _dispatch_inputs(a, project, led, start, prompt)
    ready, reason = (probe or _probe)(a.profile)
    if not ready:
        raise SystemExit(f"{a.profile} 不可派發：{reason}")
    command = "drift_hunt" if a.kind == "drift" else a.kind
    policy_stage = a._evidence_snapshots[-1].get("policy_stage", command)
    reservation = None
    anchor["operation"] = _operation(start, a)
    if PROFILES[a.profile]["type"] == "host":
        _verify_snapshots(a.run, a._evidence_snapshots)
        trust = start.get("governance") == "trust"
        context = a._evidence_snapshots[-1]

        def check_send():
            _hard_pause(project, start, a.kind)
            if trust and context["research_order"]["failures"]:
                import sle_policy
                locked = sle_policy.resolve(project, run_id=start["run_id"])["policy"]
                if any("host-subagent" not in sle_policy.fallback_ladder(p)
                       for p in sle_policy.dispatch_policies(locked, project, start["run_id"])):
                    raise SystemExit("CLI 失效後未獲宿主補位許可")

        admitted = _round_gate(a, project) if trust else []
        try:
            if trust:
                context["round_admissions"] = admitted
                ledger._cas_write_packet(a.run, a.dispatch_id, a._evidence_snapshots, {"stage": a.stage, "kind": a.kind})
                anchor["operation"] = _operation(start, a)
            reservation = _reserve_dispatch(a.run, start, a.dispatch_id,
                                           _reservation_packet(manifest, a._evidence_snapshots), anchor=anchor,
                                           operation=anchor["operation"], pause_check=check_send)
        except BaseException:
            _void(project, admitted)
            raise
    return {"status": "preflight_pass", "run_id": start["run_id"], "stage": a.stage,
            "kind": a.kind, "profile": a.profile, "policy_stage": policy_stage, "command": command,
            **({"reviewer_prompt": a._reviewer_prompt}
               if start.get("governance") == "trust" and PROFILES[a.profile]["type"] != "web" else {}),
            "evidence_manifest": manifest, "evidence_objects": a._evidence_snapshots,
            "transport_evidence": a._transport_evidence, "context_file": a._context_snapshot,
            "dispatch_id": a.dispatch_id, "reservation": reservation, "provider_probe": reason, "ledger_anchor": anchor}


def inventory(a) -> dict:
    project, led, _ = _start(a)
    protected = {Path(row["report"]).resolve() for row in led if row["event"] == "direct-seat"}
    path = drift_inventory.build(project, protected)
    return {"inventory_file": str(path), "sha256": ledger._sha(path), "bytes": path.stat().st_size}


def web_dispatch(a, *, probe=None, dispatch=None) -> int:
    """把帳本階段與 kind 轉為現有 Web gateway 的參數。"""
    import web_seat

    profile = PROFILES[a.profile]
    if profile["type"] != "web":
        raise SystemExit("web-dispatch 只接受 Web profile")
    if a.kind == "drift" and not a.inventory_file:
        raise SystemExit("網頁 drift 須帶 --inventory-file <機械清單>")
    if a.inventory_file:
        drift_inventory.read_metadata(a.inventory_file.resolve())
        a.evidence = [*a.evidence, a.inventory_file]
    result = preflight(a, probe=probe, extra_prompt="\n".join((a.mission, a.task, a.focus)))
    stage = result["policy_stage"]
    _verify_snapshots(a.run, a._evidence_snapshots)
    admitted = _round_gate(a, a.cwd.resolve()) or []  # 驗證都過、呼叫 provider 前才記 admission（與 run 一致）；閘門回填 a.round，args 在此之後組
    if result["ledger_anchor"].get("operation") and a.stage != "closure":
        result["ledger_anchor"]["operation"][4] = getattr(a, "round", None) or 1
    args = [profile["seat"], "dispatch", "--cwd", str(a.cwd.resolve()), "--command", result["command"],
            "--stage", stage, "--policy-stage", stage, "--policy-host", a.host, "--policy-run-id", result["run_id"],
            "--change", a.run.name, *(("--round", str(a.round)) if getattr(a, "round", None) is not None else ()),
            "--context-file", a._context_snapshot]
    for name in ("target_repo", "head_sha", "base_sha", "sle_sha", "mission", "task", "focus", "dispatch_id"):
        if value := getattr(a, name):
            args.append(f"--{name.replace('_', '-')}={value}")
    if getattr(a, "sle_repo_dir", None):
        args.append(f"--sle-repo-dir={a.sle_repo_dir.resolve()}")
    # the inventory travels once, as the sealed CAS object preflight already checked (name, digest and bytes from one descriptor)
    sealed = None
    if a.inventory_file:
        sealed = next(row["object_path"] for row in a._evidence_snapshots if row.get("source_path") == str(a.inventory_file.resolve()))
        args.append(f"--inventory-file={sealed}")
    args.extend(["--attach", *(p for p in a._transport_evidence if p != sealed)])
    call = (lambda: int(dispatch(args))) if dispatch is not None else (
        lambda: int(web_seat.main(args, research_run=str(a.run.resolve()), ledger_anchor=result.get("ledger_anchor"))))
    if not admitted:
        return call()
    pre = web_seat.state_exists(a.cwd.resolve(), a.dispatch_id)
    rc, out = web_seat.call_captured(call)  # 例外＝已進入派發，登記照計
    if web_seat.not_sent(a.cwd.resolve(), profile["seat"], a.dispatch_id, rc, out, existed_before=pre):
        _void(a.cwd.resolve(), admitted)
    return rc


PLACEHOLDER_MODEL = re.compile(r"unreported|unknown|unidentified|^\s*(n/?a|none|null|tbd|tba|todo|-+|\?+)?\s*$", re.I)


def report_findings(text: str, dispatch_id=None, recorded=None, *, start: dict, legacy=False) -> list | None:
    """Trust 新派件只拒絕空白，None 表示須讀原文，絕不當作零發現。"""
    if not text.strip():
        raise SystemExit("回程沒有報告內容")
    if start.get("governance") != "trust":
        return parse_findings(text, dispatch_id, recorded)
    if legacy:  # 升級前已在途的結構化請求仍保留當時的阻擋項
        try:
            return parse_findings(text, dispatch_id, recorded)
        except SystemExit:
            pass
    return None


def parse_findings(text: str, dispatch_id: str | None = None, recorded: dict | None = None) -> list:
    try:
        if _incomplete(text):
            raise ValueError("報告宣告驗證不完整（incomplete-verification），不能當成合格席位")
        return ledger.parse_report_findings(text, dispatch_id, recorded)
    except ValueError as e:
        raise SystemExit(str(e))


_blocking = ledger.blocking_findings


def _completion_authorization(project: Path, start: dict, profile_name: str, kind: str, completed: datetime,
                              *, fallback: bool = False, policy_stage: str | None = None) -> dict:
    """在收到回程的現場核對。收件後的觀測只能證明當下，不延長授權。"""
    import sle_policy
    result = {"status": "unknown", "profile": profile_name, "kind": kind, "completed_at": _iso(completed),
              "run_id": start["run_id"], "policy_digest": start["policy_digest"]}
    try:
        locked = sle_policy.resolve(project, run_id=start["run_id"])
        if locked["sha"] != start["policy_digest"] or ledger._ts(locked["locked_at"]) > completed:
            return {**result, "basis": "無法核對完成前的任務政策鎖"}
        current = sle_policy.resolve(project, active=True)
        observed = datetime.now(timezone.utc)
        result.update(observed_at=_iso(observed), active_policy_digest=current["sha"])
        if completed > observed:
            return {**result, "basis": "回程時間晚於授權觀測"}
        profile = PROFILES[profile_name]
        for policy in (locked["policy"], current["policy"]):
            if profile["type"] in ("web", "cli"):
                action = "drift_hunt" if kind == "drift" else kind
                stage = action if policy_stage is None else policy_stage
                result["policy_stage"] = stage
                why = sle_policy.dispatch_permission(policy, profile["arm"], stage)
                if why:
                    return {**result, "status": "denied", "basis": str(why)}
            elif profile["type"] == "agent" or fallback:
                target = profile_name if profile["type"] == "agent" else "host-subagent"
                if target not in sle_policy.fallback_ladder(policy):
                    return {**result, "status": "denied", "basis": "未登記此後端或無降級許可"}
        # 宿主原生子代理無逐席開關。降級席若完成後才改政策，不倒推當時已獲許可。
        if fallback and any(path.is_file() and path.stat().st_mtime > completed.timestamp()
                            for path in (sle_policy.global_path(), sle_policy.project_path(project))):
            return {**result, "basis": "宿主回報前降級政策已變動，缺完成時許可證據"}
    except (sle_policy.PolicyError, OSError, ValueError, KeyError, TypeError) as exc:
        return {**result, "basis": f"完成時許可無法核實：{exc}"}
    # 舊格式要求排他上界，只涵蓋這次觀測，不能拿來授權下一次行動。
    return {**result, "status": "ok", "expires_at": _iso(observed + timedelta(microseconds=1)),
            "basis": "原任務政策鎖及收件時的適用權限核對"}


def _web_authorization(row: dict, start: dict, profile_name: str, kind: str, completed: datetime) -> dict:
    """只接受該次完成事件的觀測，不用事後收件時的許可改判歷史。"""
    auth = row.get("completion_authorization")
    try:
        if (isinstance(auth, dict) and auth.get("status") in ("ok", "denied", "unknown")
                and auth["run_id"] == start["run_id"] and auth["policy_digest"] == start["policy_digest"]
                and auth["profile"] == profile_name and auth["kind"] == kind and auth["completed_at"] == _iso(completed)
                and (auth["status"] != "ok" or (ledger._SHA256.fullmatch(auth["active_policy_digest"])
                     and completed <= ledger._ts(auth["observed_at"]) < ledger._ts(auth["expires_at"])))):
            return auth
    except (KeyError, TypeError, ValueError):
        pass
    return {"status": "unknown", "basis": "Web 完成事件缺少相符的授權觀測"}


def trust_guidance(run, did, objects, authorization, *, exposed=False, partial=False):
    """只呈現收件時可知的缺口。封存版本與現行檔案分開，不據此計席。"""
    gaps = []
    if authorization.get("status") != "ok":
        gaps.append(authorization.get("basis") or "完成時授權未核實")
    if exposed:
        gaps.append("可能已讀其他席回覆，盲審未核實")
    if partial:
        gaps.append("供應者回報執行異常，完整報告未核實")
    evidence = [o for o in objects if o.get("role") != "context"]
    if not evidence:
        gaps.append("缺證據清單")
    if len(objects) == len(evidence):
        gaps.append("缺封存原題")
    for obj in objects:
        source = Path(obj["source_path"])
        if not ledger._cas_verify(run, obj):
            gaps.append(f"{source.name} 封存缺失或不符")
        elif obj.get("role") != "context":
            try:
                current = ledger._sha(source) if source.is_file() else None
            except OSError:
                current = None
            if current != obj["sha256"]:
                why = f"版本不符（現行 {current[:12]}）" if current else "現行檔缺失或無法讀取"
                gaps.append(f"{source.name} {why}，受審 {obj['sha256'][:12]} 見 {obj['object_path']}")
    message = "；".join(gaps) + "。未核實前不計席" if gaps else "原文已保存，未抽取結構化意見，請讀原文判斷"
    return (f"{message}。原題與證據（{len(evidence)} 份）見 {ledger._cas_packet_path(run, did)}。"
            "勿因格式重派，不自動計席。")


def _write_artifact(project: Path, start: dict, a, profile: dict, *, parents: list, model_id: str, context_id: str,
                    dispatch_id: str, reply_id: str, source_event_id: str, occurred: datetime, completed: datetime, report: Path,
                    manifest: dict, exposed: list, blind: bool, findings: list | None, authorization: dict, resource: dict,
                    notes: dict, report_sha256: str | None = None, formal_return: dict | None = None) -> dict:
    seat_dir = project / ".rsx" / "run" / "council" / "direct-seat"
    seat_dir.mkdir(parents=True, exist_ok=True)
    evidence_objects = getattr(a, "_evidence_snapshots", None)
    if evidence_objects is None and dispatch_id:
        try:
            packet = json.loads(ledger._cas_packet_path(a.run, dispatch_id).read_text(encoding="utf-8"))
            if packet.get("schema") == "sle-evidence-packet/cas-v1" and packet.get("dispatch_id") == dispatch_id:
                evidence_objects = packet.get("objects", [])
        except (OSError, ValueError):
            evidence_objects = []
    transport_objects = getattr(a, "_transport_evidence_objects", [])
    artifact = {
        "schema": "sle-seat-runtime/v1", "run_id": start["run_id"], "project_id": start["project_id"],
        "stage": a.stage, "kind": a.kind, "seat_id": a.profile, "source": profile["source"], "model_id": model_id,
        "model_family": profile["family"], "model_evidence_level": "runtime_attested", "context_id": context_id,
        "dispatch_id": dispatch_id, "reply_id": reply_id, "source_event_id": source_event_id,
        "occurred_at": _iso(occurred), "completed_at": _iso(completed),
        "causation_ids": [*parents, source_event_id],
        "evidence_manifest": manifest, "evidence_manifest_sha256": ledger._v2_manifest_digest(manifest),
        "evidence_objects": evidence_objects or [],
        "transport_evidence_objects": transport_objects,
        "transport_manifest": {row["source_path"]: row["sha256"] for row in transport_objects},
        "transport_manifest_sha256": ledger._v2_manifest_digest(
            {row["source_path"]: row["sha256"] for row in transport_objects}) if transport_objects else None,
        "transport_request_sha256": getattr(a, "_transport_request_sha256", None),
        "report": str(report.resolve()), "report_sha256": report_sha256 or ledger._sha(report), "policy_digest": start["policy_digest"],
        "round_policy_digest": hashlib.sha256(f"{start['policy_digest']}:{a.stage}:{a.kind}".encode()).hexdigest(),
        "authorization": authorization, "resource_observation": resource,
        "blind": blind and not exposed, "prior_seat_exposure": bool(exposed),
        "unresolved_blocking_findings": _blocking(findings) if findings is not None else None,
        **({"cli_receipt": a.cli_receipt} if hasattr(a, "cli_receipt") else {}),
        "notes": {**notes, "exposed_reports": exposed},
        **({"formal_return": formal_return} if formal_return is not None else {}),  # Web: the return the provider accepted, recorded at collect
    }
    trust = start.get("governance") == "trust"
    if trust:
        artifact.pop("causation_ids")
        # 沒有發現原件外洩，不等於已證明獨立。
        if artifact["blind"]:
            artifact["blind"] = None
        if findings is None:
            artifact["notes"]["findings_basis"] = "not-parsed"
        artifact.update(governance="trust", task_digest=start["task_digest"],
                        authorization={"status": "requires_review", "observation": authorization,
                                       "basis": "收回原件，另核對完成時許可與適用性"})
    if trust or authorization["status"] != "ok":
        reservation = _require_reservation(a.run, start, dispatch_id, artifact)
    payload = json.dumps(artifact, ensure_ascii=False, indent=2).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    path = seat_dir / f"{source_event_id}.{a.kind}.{digest[:16]}.json"
    # same-directory temp -> verified -> atomic create-only; a half-written leftover of the old direct write is replaced (audited)
    if not ledger._publish_replacing_torn(path, payload, seat_dir / "replaced-torn-artifacts.jsonl", ledger._unparseable_json_object):
        raise SystemExit(f"既有席位憑據無法核對：{path}")
    if authorization["status"] != "ok":
        if reservation["state"] != "recorded":
            ledger.settle_dispatch(a.run, dispatch_id=dispatch_id, state="finished_unrecorded", receipt_sha256=digest,
                                   artifact=path if trust else None)
        return {"artifact": str(path), "report": str(report), "governance": "trust" if trust else "guarded",
                "dispatch_id": dispatch_id, "authorization_observation": authorization["status"],
                "status": "finished_unrecorded", "next": "只保存原件，不計席。" + (
                    trust_guidance(a.run, dispatch_id, artifact["evidence_objects"], authorization, exposed=exposed)
                    if trust else authorization["basis"])}
    if trust:
        state = "recorded" if findings is not None else "finished_unrecorded"
        ledger.settle_dispatch(a.run, dispatch_id=dispatch_id, state=state, receipt_sha256=digest, artifact=path)
        return {"artifact": str(path), "report": str(report), "model_id": model_id, "context_id": context_id,
                "governance": "trust", "status": state, "dispatch_id": dispatch_id,
                "stage": a.stage, "kind": a.kind, "round": getattr(a, "round", None),
                "authorization_observation": authorization["status"],
                "guidance": (trust_guidance(a.run, dispatch_id, artifact["evidence_objects"], authorization,
                                            exposed=exposed or not blind,
                                            partial=artifact.get("cli_receipt", {}).get("status") == "weak")
                             if findings is None else "已保存原文，請核對來源、獨立性及實讀範圍。")}
    return {"artifact": str(path), "report": str(report), "model_id": model_id, "context_id": context_id,
            "next": f"python check_goal_ledger.py record-seat --run {a.run} --artifact {path}"}


# ---------------------------------------------------------------- admit

def _probe(profile_name: str) -> tuple[bool, str]:
    """非推論探測：不花模型額度。"""
    p = PROFILES[profile_name]
    if p["type"] == "cli":
        exe = "agy" if p["arm"] == "gemini" else p["arm"]
        return bool(shutil.which(exe)), f"{exe} 程式可見性，實際身份待派發核對"
    if p["type"] == "host":
        return True, "宿主子代理：沒有外部進程可探測（可用性由宿主主代理負責）；attestation 為 host-reported，可信度低於學校代理"
    if p["type"] == "agent":
        if not shutil.which("pwsh"):
            return False, "pwsh not found"
        done = subprocess.run(["pwsh", "-Command", "if (Get-Command cc-sh -ErrorAction SilentlyContinue) { exit 0 } else { exit 3 }"],
                              capture_output=True, text=True, timeout=60)
        return done.returncode == 0, "cc-sh 可呼叫（未做推論）" if done.returncode == 0 else "cc-sh 不存在"
    import web_seat
    r = web_seat._probe(web_seat._script(p["seat"]))
    return r["status"] == "ready", f"bridge {r['status']}"


def admit(a, probe=_probe) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", a.run_id):
        raise SystemExit("run-id 只能使用英數及 ._-")
    now = datetime.now(timezone.utc)
    quals, notes = [], {}
    import sle_policy
    try:  # 有本輪鎖就用鎖，且 --policy-digest 必須是那把鎖；沒鎖（舊流程）才讀現行政策
        res = sle_policy.resolve(str(a.cwd), run_id=a.run_id)
        if res["sha"] != a.policy_digest:
            raise SystemExit("--policy-digest 與本輪政策鎖不符：admission 必須記同一把鎖")
    except sle_policy.PolicyError as exc:
        if sle_policy.lock_path(str(a.cwd), a.run_id).is_file():  # 鎖在但無效：拒絕，不退回現行政策
            raise SystemExit(f"本輪政策鎖存在但無效，不寫 admission：{exc}")
        res = sle_policy.resolve(str(a.cwd))
    if res["policy"]["governance"]["mode"] == "trust":
        raise SystemExit("Trust 研究直接使用原任務鎖，不建立 Guarded admission")
    backends = res["policy"]["council"]["fallback"]["custom_backends"]
    current = sle_policy.resolve(str(a.cwd), active=True)["policy"]["council"]["fallback"]["custom_backends"]
    backends = [b for b in backends if b in current]  # 鎖有、但使用者之後撤銷登記的也不用
    host = getattr(a, "host", None)
    for name in a.profile:
        if host and (name == sle_policy.HOST_SELF_ARM[host] + "-cli" or
                     (name.endswith("-subagent") and name != host + "-subagent")):
            raise SystemExit(f"{host} 不接受此來源：{name}")
        if PROFILES[name]["type"] == "agent" and name not in backends:  # 個人自備後端：沒在政策登記就不探測、不呼叫
            notes[name] = "未列在 council.fallback.custom_backends：此環境沒有配置這個後端，不探測、不使用"
            continue
        ok, why = probe(name)
        notes[name] = why
        if ok:
            quals.append({"source": PROFILES[name]["source"], "model_family": PROFILES[name]["family"],
                          "evidence_level": "runtime_attested", "profile": name})
    if not quals:
        raise SystemExit(f"沒有任何 profile 通過非推論探測，不寫 admission：{notes}")
    project = a.cwd.resolve()
    path = project / ".rsx" / "run" / "council" / "direct-seat" / f"admission-{a.run_id}-{uuid.uuid4().hex[:12]}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    value = {
        "schema": "sle-run-admission/v1", "status": "admitted", "run_id": a.run_id, "project_id": str(project),
        "policy_digest": a.policy_digest,
        "resource_observation": {"status": "available", "observed_at": _iso(now), "fresh_until": _iso(now + FRESH),
                                 "basis": "非推論探測", "probes": notes},
        **({"research_host": host} if host else {}),
        "seat_qualifications": quals}
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
    return {"admission": str(path), "qualified": [q["profile"] for q in quals], "probes": notes}


# ---------------------------------------------------------------- run (agent)

def _run_agent(prompt: str, timeout_s: int, cwd: Path) -> dict:
    """Run the school agent once (read-only tools); return the parsed `--output-format json` object."""
    # 學校路由的模板支援 xhigh，兩個現行模型都拒絕某些宿主預設值。
    argv = ["pwsh", "-Command", "cc-sh -p $env:SLE_SUBAGENT_PROMPT --effort xhigh --permission-mode plan --output-format json --allowedTools 'Read Grep Glob'"]
    done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout_s, cwd=str(cwd),
                          # SLE_COUNCIL_NESTED：審查席內 SLE 知識鉤子靜默、也不可再呼叫 council（與 council 臂同一個旗標）
                          env={**os.environ, "SLE_SUBAGENT_PROMPT": prompt, "SLE_COUNCIL_NESTED": "1"})
    start = done.stdout.find("{")
    if done.returncode or start < 0:
        raise RuntimeError(f"子代理失敗 rc={done.returncode}: {(done.stderr or done.stdout)[-300:]}")
    obj = json.loads(done.stdout[start:])
    if obj.get("is_error") or obj.get("terminal_reason") != "completed" or not obj.get("result"):
        raise RuntimeError(f"子代理未正常完成：subtype={obj.get('subtype')} terminal_reason={obj.get('terminal_reason')} session_id={obj.get('session_id')}")
    return obj


FINDINGS_INSTRUCTION = (
    "\n\n【輸出格式要求】報告最後必須附一個 JSON 程式碼區塊（用三個反引號加 json 圍起來），內容為 "
    '{"findings": [{"id": "F1", "severity": "Major", "title": "…"}]}；沒有發現就給空陣列。'
    "有明確的檔案就加 file 欄位（檔名或路徑）；severity 只能是 Critical、Major、Minor 其中之一；Critical／Major 視為會阻擋放行，報告自稱已解決不算解決。沒有這個區塊的報告會被拒收。")
FINDINGS_INSTRUCTION_DRIFT = (
    "\n\n【輸出格式要求】報告最後必須附一個 JSON 程式碼區塊（用三個反引號加 json 圍起來），內容為 "
    '{"findings": [{"id": "D1", "type": "contract", "scope": "current-change", "title": "…", "verification": "真：證據"}]}；沒有發現就給空陣列。'
    "有明確的檔案就加 file 欄位（檔名或路徑）；Drift Hunt 的 finding 沒有 severity，用 scope（只能是 current-change、unrelated、unknown 其中之一）；"
    "current-change 且查證不是「假：…」的視為會阻擋放行；unrelated、unknown（依主規格不阻擋）與查證寫「假：理由」的不擋。沒有這個區塊的報告會被拒收。")
TRUST_INSTRUCTION = "\n\n請明示實讀範圍、證據、判斷、問題及限制。可用自然語言，未完成的部分請註明。"
_ALL_INSTRUCTIONS = FINDINGS_INSTRUCTION + FINDINGS_INSTRUCTION_DRIFT + TRUST_INSTRUCTION


def reviewer_prompt(start: dict, kind: str, question: str, inputs: list[dict], context: dict | None) -> str:
    """派發與覆核共用同一種組題方式。舊原件未標版本，原樣重建。"""
    trust = start.get("governance") == "trust"
    if context and "research_prompt" in context:
        if not trust or context["research_prompt"] != "native-v1":
            raise ValueError("研究題目版本與任務不符")
        lines = []
        for i, row in enumerate(inputs, 1):
            name = re.sub(r"[^\w.() -]", "_", Path(row["source_path"]).name)
            lines.append(f"{i}. {name} → {row['object_path']}")
        return question + "\n\n請只讀下列證據。檔名供對照，直接開啟箭頭右側的封存路徑。\n" + "\n".join(lines)
    instruction = TRUST_INSTRUCTION if trust else FINDINGS_INSTRUCTION_DRIFT if kind == "drift" else FINDINGS_INSTRUCTION
    return question + "\n\n證據檔（唯讀）：\n" + "\n".join(row["object_path"] for row in inputs) + instruction


def run(a, agent=_run_agent) -> dict:
    import sle_policy
    profile = PROFILES[a.profile]
    if profile["type"] not in ("agent", "cli"):
        raise SystemExit(f"{a.profile} 不是子代理 profile；Web 席位請用 from-log")
    anchor = _ledger_anchor(a.run.resolve())
    project, led, start = _start(a)
    manifest, parents = _dispatch_inputs(a, project, led, start)
    prompt = a._reviewer_prompt
    occurred = datetime.now(timezone.utc)
    _verify_snapshots(a.run, a._evidence_snapshots)
    packet = _reservation_packet(manifest, a._evidence_snapshots)

    def check_send():
        _hard_pause(project, start, a.kind)
        _require_registered_backend(project, a.profile)
        if ledger._research_host(start):
            locked = sle_policy.resolve(project, run_id=start["run_id"])
            if locked["sha"] != start["policy_digest"]:
                raise SystemExit("派發政策與起帳不符")
            if profile["type"] == "cli":
                return sle_policy.dispatch_permission(locked["policy"], profile["arm"],
                                                      "drift_hunt" if a.kind == "drift" else a.kind,
                                                      cwd=project, run_id=start["run_id"])
            if a.profile not in sle_policy.fallback_ladder(sle_policy.resolve(project, active=True)["policy"]):
                raise SystemExit("學校備援已停用或撤回降級授權")

    admitted = _round_gate(a, project) or []  # 驗證都過、預約前才記 admission：打錯參數、預約失敗不佔額度
    try:
        _reserve_dispatch(a.run, start, a.dispatch_id, packet, anchor=anchor,
                          operation=_operation(start, a), pause_check=check_send)
    except BaseException:
        _void(project, admitted)  # 還沒呼叫子代理
        raise
    import research_cli
    # 認領落盤可能耗時，將這段期間的新撤權也排除。此處尚未交給外部程序。
    try:
        if why := check_send():
            raise SystemExit(why)
    except (SystemExit, sle_policy.PolicyError, OSError):
        ledger.settle_dispatch(a.run, dispatch_id=a.dispatch_id, state="not_sent")
        _void(project, admitted)
        raise
    try:
        obj = (research_cli.invoke(profile["arm"], prompt, project, start, a) if profile["type"] == "cli"
               else agent(prompt, a.timeout_s, project))
    except research_cli.NotSent as exc:
        ledger.settle_dispatch(a.run, dispatch_id=a.dispatch_id, state="not_sent")
        _void(project, admitted)
        raise SystemExit(str(exc)) from exc
    except research_cli.FinishedError as exc:
        ledger.settle_dispatch(a.run, dispatch_id=a.dispatch_id, state="finished_unrecorded",
                               receipt_sha256=exc.receipt_sha256)
        raise SystemExit(str(exc)) from exc
    completed = datetime.now(timezone.utc)
    authorization = _completion_authorization(project, start, a.profile, a.kind, completed)
    council = project / ".rsx" / "run" / "council"
    dispatch_id = a.dispatch_id
    report = council / "direct-seat" / f"{dispatch_id}.report.md"
    if profile["type"] == "agent":
        # 保留服務實際回程、用量與完成時觀測。只有明確結束才可結清，例外或送達不明仍阻止再送。
        receipt = report.with_suffix(".json")
        raw = json.dumps({"dispatch_id": dispatch_id, "started": _iso(occurred), "finished_at": _iso(completed),
                          "completion_authorization": authorization, "response": obj}, ensure_ascii=False).encode()
        ledger._publish_create_only(receipt, raw)
        if receipt.read_bytes() != raw or obj.get("terminal_reason") != "completed":
            raise RuntimeError(f"無法核實學校席完成回程：{receipt}")
        receipt_sha256 = hashlib.sha256(raw).hexdigest()
    else:
        receipt_sha256 = obj["cli_receipt"]["sha256"]
    try:
        if not isinstance(obj.get("result"), str) or not obj["result"] or obj.get("is_error"):
            raise RuntimeError("子代理回程沒有有效報告")
        raw_report = obj["result"].encode("utf-8")
        ledger._publish_create_only(report, raw_report)
        if report.read_bytes() != raw_report:
            raise RuntimeError(f"既有報告與本次回程不符：{report}")
        models = list(obj.get("modelUsage") or {})
        if len(models) != 1 or not obj.get("session_id"):
            raise RuntimeError(f"子代理沒有回報單一模型與 session_id：{models} {obj.get('session_id')}")
        model_id, context_id = models[0], obj["session_id"]
        if profile["type"] == "agent" and model_id not in profile["models"]:
            raise RuntimeError(f"子代理實際模型 {model_id!r} 不在 profile {a.profile} 允許的 {profile['models']}：family 標示會錯")
        findings = report_findings(obj["result"], start=start)
        if obj.get("partial"):
            findings = None
    except (SystemExit, RuntimeError, TypeError, ValueError):
        ledger.settle_dispatch(a.run, dispatch_id=dispatch_id, state="finished_unrecorded", receipt_sha256=receipt_sha256)
        raise
    reply_id = f"reply-{uuid.uuid4().hex[:12]}"
    if profile["type"] == "cli":
        a.cli_receipt = obj["cli_receipt"]
    native = obj.get("cli_receipt", {})
    source_event_id = uuid.uuid4().hex
    usage = obj.get("usage")
    token_usage = {key: usage[key] for key in ("input_tokens", "output_tokens")
                   if isinstance(usage, dict) and type(usage.get(key)) is int and usage[key] >= 0}
    with (council / f"log.{a.profile}.jsonl").open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({
            "event_id": source_event_id, "ts": _iso(completed), "started": _iso(occurred), "finished_at": _iso(completed),
            "arm": a.profile, "source": profile["source"], "command": "drift_hunt" if a.kind == "drift" else a.kind,
            "dispatch_id": dispatch_id, "reply_id": reply_id,
            "status": native.get("status", "ok" if findings is not None else "ok_partial"),
            "outcome": "COMPLETE" if findings is not None else "OK_PARTIAL",
            "completion_authorization": authorization,
            "exit": native.get("exit", 0), "elapsed_s": (completed - occurred).total_seconds(), "token_usage": token_usage,
            "policy_run_id": start["run_id"], "policy_digest": start["policy_digest"], "report_sha256": ledger._sha(report),
            "reviewer": {"host": profile["source"], "model": model_id, "context_id": context_id,
                         "independence": "separate-process"}}, ensure_ascii=False) + "\n")
    return _write_artifact(
        project, start, a, profile, parents=parents, model_id=model_id, context_id=context_id, dispatch_id=dispatch_id,
        reply_id=reply_id, source_event_id=source_event_id, occurred=occurred, completed=completed, report=report,
        manifest=manifest, exposed=[], blind=True, findings=findings,
        authorization=authorization,
        resource={"status": "available", "observed_at": _iso(completed), "fresh_until": _iso(completed + FRESH),
                  "basis": "本次子代理執行成功"},
        notes={"model_id_basis": getattr(a, "cli_receipt", {}).get("basis", "agent-process-reported"), "findings_basis": "parsed-from-report"})


# ---------------------------------------------------------------- from-host-agent

# 這些工作代理不注入知識，仍不得擔任審查席。
_SILENT_WORK_AGENTS = ("worker", "explorer", "security-executor", "security-executor-terra")


def from_host_agent(a) -> dict:
    """宿主自己的子代理（Agent 工具）：宿主主代理把子代理的報告檔與 Agent 工具回報的 agent id／model 交進來。
    attestation 弱於學校代理（沒有外部進程可核 model／session）：artifact 與 Council 列都如實標 host-reported。"""
    profile = PROFILES[a.profile]
    if profile["type"] != "host":
        raise SystemExit(f"{a.profile} 不是宿主子代理 profile")
    import kb_index
    agent_type = (a.agent_type or "").strip().lower()
    if (not agent_type or agent_type == "fork" or agent_type.startswith(("sle:", "sle-"))
            or agent_type in kb_index.WORK_AGENTS or agent_type in _SILENT_WORK_AGENTS):
        raise SystemExit(f"--agent-type {a.agent_type!r} 不可當審查席：正式審查席必須是全新 context 的評估型代理（例如 verifier、general-purpose），"
                         "不得留空、fork、使用工作代理或 sle:／sle- 原生角色（回程只能當線索）")
    a.dispatch_id = a.dispatch_id or _host_dispatch_id(a.profile, a.kind, a.stage, a.agent_id)
    if not a.agent_id.strip() or PLACEHOLDER_MODEL.search(a.model or ""):
        raise SystemExit("agent id 與 model 必須是 Agent 工具回報的實際值（不可空白或占位）")
    project, led, start = _start(a)
    parents = _parents(led, start, a)
    _hard_pause(project, start, a.kind)
    manifest, exposed = _manifest(a, led)
    _check_initial_input_versions(start, manifest)
    if start.get("evidence_store") == "cas-v1":
        try:
            packet = json.loads(ledger._cas_packet_path(a.run, a.dispatch_id).read_text(encoding="utf-8"))
            objects = packet.get("objects", [])
            if (packet.get("schema") != "sle-evidence-packet/cas-v1" or packet.get("dispatch_id") != a.dispatch_id
                    or packet.get("manifest_sha256") != ledger._v2_manifest_digest(objects)
                    or any(not ledger._cas_verify(a.run, row) for row in objects)):
                raise ValueError("invalid dispatch packet")
            by_source = {row.get("source_path"): row for row in objects if isinstance(row, dict)}
            bad = [name for name in manifest if by_source.get(name, {}).get("sha256") != manifest[name]]
            if bad:
                raise ValueError(f"證據版本不符，未核實前不計席：{bad}。回覆 {a.report}，原件 {ledger._cas_packet_path(a.run, a.dispatch_id)}")
            a._evidence_snapshots = objects
        except (OSError, ValueError, TypeError) as exc:
            raise SystemExit(f"宿主子代理缺少 preflight CAS packet；正式 v2 席位不登記：{exc}")
    packet = _reservation_packet(manifest, getattr(a, "_evidence_snapshots", []))
    reservation = _require_reservation(a.run, start, a.dispatch_id, packet)
    operation = reservation.get("operation")
    if operation and start.get("governance") == "trust" and a.round is None:
        a.round = operation[4]
    if operation and operation != _operation(start, a)[:len(operation)]:
        raise SystemExit("宿主回程與原預約命題、席次或輪次不符")
    _mark_send_uncertain(a.run, a.dispatch_id)
    _drift_inventory(project, a.kind, manifest)
    if start.get("governance") == "trust":
        prompt_bytes = a.prompt_file.read_bytes()
        contexts = [row["sha256"] for row in a._evidence_snapshots if row.get("role") == "context"]
        if contexts != [hashlib.sha256(prompt_bytes).hexdigest()]:
            raise SystemExit("宿主回程與預檢題目版本不符")
        # 收回時別席可能已先完成，重新核對當初封存的所有輸入，受污染的原話仍可參考。
        objects = a._evidence_snapshots
        exposed += _prior_reports(led, {o["source_path"]: o["sha256"] for o in objects}, _sealed_text(objects))
    else:
        exposed += _exposed_in_text(led, _evidence_text(manifest))
        exposed += _exposed_in_text(led, a.prompt_file.read_text(encoding="utf-8"))
    if not a.report.is_file():
        raise SystemExit(f"報告檔不存在：{a.report}")
    raw_report = a.report.read_bytes()  # 只讀一次：reply_id、完整摘要、findings 與憑據雜湊都從這份位元組來
    report_text = _report_text(raw_report)
    legacy = not any(row.get("role") == "context" and row.get("research_prompt") == "native-v1"
                     for row in getattr(a, "_evidence_snapshots", ()))
    findings = report_findings(report_text, start=start, legacy=legacy)
    occurred = ledger._ts(a.started)
    completed = datetime.fromtimestamp(a.report.stat().st_mtime, timezone.utc)  # 完成時間取報告檔的實際 mtime，不自填
    if occurred < ledger._ts(start["ts"]) or completed < occurred:
        raise SystemExit("子代理的起訖時間不合理（早於 run 開始，或完成早於開始）")
    fallback = any((obj.get("research_order") or {}).get("failures") for obj in getattr(a, "_evidence_snapshots", []))
    authorization = _completion_authorization(project, start, a.profile, a.kind, completed, fallback=fallback)
    # 新 Trust 席已在送前扣額，沿用預約綁定的原輪。Guarded 與舊派件仍按原約登記。
    if start.get("governance") != "trust" or not any(
            o.get("role") == "context" and "round_admissions" in o for o in a._evidence_snapshots):
        _round_gate(a, project)
    council = project / ".rsx" / "run" / "council"
    (council / "direct-seat").mkdir(parents=True, exist_ok=True)
    context_id = f"{a.profile}:{a.agent_id.strip()}"
    # 截短只為了好讀；唯一性靠完整 agent id（連同 stage）的雜湊後綴——不能只截斷，兩個不同 agent 的長 id 前 24 字常相同
    dispatch_id = a.dispatch_id
    reply_sha256 = hashlib.sha256(report_text.encode("utf-8", "replace")).hexdigest()
    report_sha256 = hashlib.sha256(raw_report).hexdigest()
    reply_id = "reply-" + reply_sha256[:12]
    source_event_id = uuid.uuid4().hex
    with (council / f"log.{a.profile}.jsonl").open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({
            "event_id": source_event_id, "ts": _iso(completed), "started": _iso(occurred), "finished_at": _iso(completed),
            "arm": a.profile, "source": profile["source"], "command": "drift_hunt" if a.kind == "drift" else a.kind,
            "dispatch_id": dispatch_id, "reply_id": reply_id,
            "status": "ok" if findings is not None else "ok_partial", "outcome": "COMPLETE" if findings is not None else "OK_PARTIAL",
            "completion_authorization": authorization,
            "policy_run_id": start["run_id"], "policy_digest": start["policy_digest"],
            "reply_sha256": reply_sha256, "report_sha256": report_sha256,  # 完整摘要：closure／successor 回查用；身分證明等級仍是 host-reported
            "reviewer": {"host": profile["source"], "model": a.model, "context_id": context_id,
                         "independence": "host-subagent", "model_source": "host-reported"}}, ensure_ascii=False) + "\n")
    return _write_artifact(
        project, start, a, profile, parents=parents, model_id=a.model, context_id=context_id, dispatch_id=dispatch_id,
        reply_id=reply_id, source_event_id=source_event_id, occurred=occurred, completed=completed, report=a.report,
        manifest=manifest, exposed=exposed, blind=True, findings=findings, report_sha256=report_sha256,
        authorization=authorization,
        resource={"status": "available", "observed_at": _iso(completed), "fresh_until": _iso(completed + FRESH),
                  "basis": "宿主子代理已完成（宿主主代理自述）"},
        notes={"model_id_basis": "host-reported", "attestation": "host-subagent：沒有外部進程可核 model／session，可信度低於學校代理；"
               "context_id 取 Agent 工具回報的 agent id", "findings_basis": "parsed-from-report",
               "agent_type": agent_type})


# ---------------------------------------------------------------- from-log (web)

def _web_reply(state: dict, reply_id: str, sha: str) -> dict | None:
    # Gemini 的原文收據含補件世代，優先於用於顯示的 replies 摘要。
    for reply in [*(state.get("reply_hashes") or []), *(state.get("replies") or [])]:
        if isinstance(reply, dict) and reply.get("sha256") == sha and reply.get("reply_id", sha[:16]) == reply_id:
            return reply
    return None


def _transport_rows(state: dict) -> list[dict]:
    """Descriptors captured at send time (initial request plus every supplement), in capture order."""
    rows = [*(state.get("transport_evidence_objects") or [])]
    for supplement in state.get("supplements") or []:
        if isinstance(supplement, dict):
            rows.extend(supplement.get("transport_evidence_objects") or [])
    return [row for row in rows if isinstance(row, dict)]


def _attested(run: Path, rows: list[dict], digest, *, name: str | None = None, suffix: str | None = None) -> dict | None:
    """The CAS-verified send-time descriptor that carries `digest` for this input (or this transport message), else None."""
    if not isinstance(digest, str) or not ledger._SHA256.fullmatch(digest):
        return None
    for row in rows:
        source = str(row.get("source_path", ""))
        who = (source.startswith("transport://") and source.endswith(suffix)) if suffix else name in (source, row.get("object_path"))
        if who and row.get("sha256") == digest and ledger._cas_verify(run, row):
            return row
    return None


def _logical_sources(run: Path, dispatch_id: str) -> dict:
    """sealed object path -> logical source path, from the dispatch's verified CAS packet (empty when it cannot be verified).
    The sealed object is what was sent; its logical source is what it is (an inventory is recognised by this, not by where
    the original file lives now)."""
    try:
        objects = json.loads(ledger._cas_packet_path(run, dispatch_id).read_text(encoding="utf-8"))
        packet, objects = objects, objects.get("objects", [])
        if packet.get("manifest_sha256") != ledger._v2_manifest_digest(objects):
            return {}
        return {o["object_path"]: o["source_path"] for o in objects if isinstance(o, dict) and ledger._cas_verify(run, o)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def _web_inputs(state_path: Path, state: dict, *, reply: dict | None = None, run: Path | None = None,
                readable: list | None = None) -> tuple[dict, dict]:
    """重建這個回程前的實際送件。舊 state 缺快照時不能事後補造盲審憑據。

    CAS 研究派發（有 run 與 transport 描述）用送出當時的不可變描述核對「送了什麼」，不重讀可變的工作檔；
    之後工作檔被改只影響「現在是否仍適用」的另行檢查。`readable`（輸出參數）收「要掃文字時該讀的路徑」：CAS 模式是不可變物件。"""
    sent = state.get("input_digests")
    if not isinstance(sent, dict) or not sent:
        raise SystemExit("派發當時沒有記錄輸入檔雜湊（input_digests）")
    sent = dict(sent)
    messages = {str(state_path.with_suffix(".request.md")): state.get("request_sha256")}
    suffixes = {next(iter(messages)): "/request"}
    supplements = state.get("supplements", [])
    if (not isinstance(supplements, list) or state.get("transport_trace_incomplete")
            or state.get("supplement_rounds", len(supplements)) != len(supplements)):
        raise SystemExit("送件紀錄不全，無法驗證盲審曝光")
    if reply is not None:
        if supplements and "supplement_id" not in reply:
            raise SystemExit("此回程缺補件世代，無法確定當時收到的證據")
        if generation := reply.get("supplement_id"):
            index = next((idx for idx, sup in enumerate(supplements)
                          if isinstance(sup, dict) and sup.get("supplement_id") == generation), None)
            if index is None:
                raise SystemExit("回程的補件世代不在派發紀錄")
            supplements = supplements[:index + 1]
        else:
            supplements = []
    for gen, supplement in enumerate(supplements, 1):
        msg = str(state_path.with_suffix(f".supplement{gen}.md"))
        if (not isinstance(supplement, dict) or supplement.get("file") != msg
                or not isinstance(supplement.get("input_digests"), dict)):
            raise SystemExit("補件缺送出原文或證據雜湊，無法驗證盲審曝光")
        messages[msg] = supplement.get("sha256")
        suffixes[msg] = "/" + str(supplement.get("supplement_id"))
        for name, digest in supplement["input_digests"].items():
            if name in sent and sent[name] != digest:
                raise SystemExit(f"補件引用同一路徑的不同版本：{name}")
            sent[name] = digest
    rows = _transport_rows(state) if run is not None and state.get("transport_evidence_objects") else None
    inventories = {}  # sealed object path -> the mechanical inventory's working path (read by name, metadata only)
    if rows is not None:
        inventories = {obj: src for obj, src in _logical_sources(run, (state.get("request") or {}).get("dispatch_id")).items()
                       if drift_inventory.is_inventory(Path(src))}
    for name, digest in (*sent.items(), *messages.items()):
        if rows is not None:
            matches = _attested(run, rows, digest, name=name, suffix=suffixes.get(name))
            if readable is not None and matches:  # 機械清單：以封存物件的位元組為內容、邏輯來源路徑只作歸屬，不再碰原址
                readable.append((inventories[matches["object_path"]], matches["object_path"]) if matches["object_path"] in inventories
                                else matches["object_path"])
        else:
            try:
                matches = (isinstance(digest, str) and ledger._SHA256.fullmatch(digest)
                           and Path(name).is_file() and ledger._sha(Path(name)) == digest)
            except OSError:
                matches = False
            if readable is not None:
                readable.append(name)
        if not matches:
            raise SystemExit(f"送件原文或證據已變更、缺檔或無派發雜湊：{name}")
    return sent, messages


def check_web_supplement(cwd: Path, run: Path, state: dict, inputs: dict, message: str, exposure: bool = True) -> None:
    project, led, start = _start(SimpleNamespace(cwd=cwd, run=run))
    if state.get("policy_run_id") != start["run_id"] or state.get("policy_sha") != start["policy_digest"]:
        raise SystemExit("補件的派發政策或 run 與原帳不符")
    command = state["request"]["command"]
    kind = "drift" if command == "drift_hunt" else command
    _hard_pause(project, start, kind)
    state_path = project / ".rsx" / "run" / "council" / "web" / (state["request"]["dispatch_id"] + ".json")
    readable: list = []
    sent, messages = _web_inputs(state_path, state, run=run, readable=readable)
    if any(name in sent and sent[name] != digest for name, digest in inputs.items()):
        raise SystemExit("補件不能改用同一路徑的不同版本")
    _check_initial_input_versions(start, {**sent, **inputs})
    logical = _logical_sources(run, state["request"]["dispatch_id"])
    _drift_inventory(project, kind, {logical.get(name, name): digest for name, digest in {**sent, **inputs}.items()})
    if exposure:
        text = _evidence_text([*readable, *inputs]) + "\n" + message
        if (_prior_reports(led, {**sent, **inputs}, text) if start.get("governance") == "trust"
                else _exposed_in_text(led, text)):
            raise SystemExit("補件含他席報告，不能送給獨立盲審席")


def from_log(a) -> dict:
    profile = PROFILES[a.profile]
    if profile["type"] != "web":
        raise SystemExit(f"{a.profile} 不是 Web profile；子代理請用 run")
    project, led, start = _start(a)
    parents = _parents(led, start, a)
    _hard_pause(project, start, a.kind)
    if problem := ledger._packet_purpose_problem(a.run, a.dispatch_id, a.stage, a.kind):
        raise SystemExit(problem)  # before any settlement or ledger write
    manifest, exposed = _manifest(a, led)
    command = "drift_hunt" if a.kind == "drift" else a.kind
    council = project / ".rsx" / "run" / "council"
    logf = council / f"log.{profile['arm']}.jsonl"
    if not logf.is_file():
        raise SystemExit(f"找不到 {logf.name}")
    rows = [json.loads(ln) for ln in logf.read_text(encoding="utf-8").split("\n") if ln.strip()]
    row = next((r for r in reversed(rows) if r.get("dispatch_id") == a.dispatch_id and r.get("command") == command
                and r.get("status") == "ok" and r.get("outcome") == "COMPLETE"), None)
    if not row:
        if any(r.get("dispatch_id") == a.dispatch_id and r.get("command") == command and r.get("status") == "cross_review_ok"
               for r in rows):
            raise SystemExit(f"dispatch_id={a.dispatch_id} 只有 cross_review_ok 列：辯論回程已看過他席意見，不是盲審席位，不能登記；"
                             "登記獨立首輪的 status=ok 列（它的封包不受 cross_review 影響）")
        raise SystemExit(f"{logf.name} 找不到 dispatch_id={a.dispatch_id} command={command} 的 status=ok／outcome=COMPLETE 列")
    if row.get("source") != profile["source"]:
        raise SystemExit(f"來源列 source={row.get('source')!r} 與 profile {a.profile} 的 {profile['source']!r} 不符")
    if row.get("policy_run_id") != start["run_id"]:
        raise SystemExit(f"來源列的 policy_run_id={row.get('policy_run_id')!r} 與本 run 的 {start['run_id']!r} 不符："
                         "派發時要帶 --policy-run-id <帳本 run-id>，沒綁 run 的派發不計入本 run")
    reviewer = row.get("reviewer") or {}
    if PLACEHOLDER_MODEL.search(str(reviewer.get("model") or "")):
        raise SystemExit(f"reviewer.model 未回報或為占位值：{reviewer.get('model')!r}，不能當 runtime_attested")
    reply_id = row.get("reply_id") or row.get("shared_reply")
    if not (reply_id and reviewer.get("context_id") and reviewer.get("model") and row.get("event_id")):
        raise SystemExit("Council 列缺 reply_id／reviewer.context_id／reviewer.model／event_id，不能轉成憑據")
    occurred, completed = ledger._ts(row.get("started") or row["ts"]), ledger._ts(row.get("finished_at") or row["ts"])
    if occurred < ledger._ts(start["ts"]):
        raise SystemExit("來源列發生在本 run 開始之前，不能計入本 run")
    if not a.report.is_file():
        raise SystemExit(f"回程原文不存在：{a.report}")
    state_path = council / "web" / f"{a.dispatch_id}.json"
    if not state_path.is_file():
        raise SystemExit(f"找不到派發 state：{state_path}")
    # 報告只讀這一次：owner 對帳雜湊、incomplete 判斷、findings 與憑據雜湊都從這份位元組來（之後工作檔被改，record-seat 會對 owner 雜湊攔下）。
    # adapter 記的是「回程文字」的 sha256，存檔時 Windows 會把換行寫成 CRLF；所以文字換行還原後再雜湊，演算法與 persist_reply 相同
    raw_report = a.report.read_bytes()
    report_text = _report_text(raw_report)
    report_sha = hashlib.sha256(report_text.encode("utf-8", "replace")).hexdigest()
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if state.get("research_run") and Path(state["research_run"]).resolve() != a.run.resolve():
        raise SystemExit("Web 派發綁定的帳本目錄與 --run 不符")
    policy_shas = {source["policy_sha"] for source in (row, state) if source.get("policy_sha")}
    if policy_shas != {start["policy_digest"]}:
        raise SystemExit("Web 原始事件缺派發政策 sha，或與帳本 start 不符")
    reply = _web_reply(state, reply_id, report_sha)
    if reply is None:
        raise SystemExit(f"--report 不是來源列 reply_id={reply_id!r} 的回程原文（同一派發的其他回程不算）")
    readable: list = []
    sent, messages = _web_inputs(state_path, state, reply=reply, run=a.run, readable=readable)
    _check_initial_input_versions(start, sent)
    if start.get("evidence_store") == "cas-v1":
        packet_path = ledger._cas_packet_path(a.run, a.dispatch_id)
        packet = json.loads(packet_path.read_text(encoding="utf-8"))
        objects = packet.get("objects") if packet.get("schema") == "sle-evidence-packet/cas-v1" else None
        if (packet.get("dispatch_id") != a.dispatch_id or not isinstance(objects, list)
                or packet.get("manifest_sha256") != ledger._v2_manifest_digest(objects)):
            raise SystemExit("派發 CAS packet 缺失或 digest 不符；不能重建歷史證據")
        for obj in objects:
            if not ledger._cas_verify(a.run, obj) or sent.get(obj.get("object_path")) != obj.get("sha256"):
                raise SystemExit(f"實際送件與 CAS packet 不符：{obj.get('display_name')}")
        # 預派送 reservation 與這裡共用同一個封包建構函式：補證世代只算到這個回程為止，物件以角色與 transport:// 來源辨識，
        # 絕不看檔名（例如一份叫 analysis.supplement.md 的普通證據照樣算證據）。cross_review 不進獨立席的封包。
        sups = state.get("supplements") or []
        gen = reply.get("supplement_id")
        upto = next((i + 1 for i, sup in enumerate(sups) if isinstance(sup, dict) and sup.get("supplement_id") == gen), 0) if gen else 0
        shared = web_seat_core._supplement_packet(
            a.run, {**state, "request": {**(state.get("request") or {}), "dispatch_id": a.dispatch_id}, "supplements": sups[:upto]},
            profile["source"], "", [])
        evidence_objects = [obj for obj in shared["evidence_objects"] if isinstance(obj, dict) and obj.get("role") != "context"]
        requested = {Path(name).resolve(): digest for name, digest in manifest.items()}
        selected = [obj for obj in evidence_objects
                    if (obj.get("object_path") in sent and sent[obj["object_path"]] == obj.get("sha256"))
                    or (obj.get("source_path") in sent and sent[obj["source_path"]] == obj.get("sha256"))]
        # 逐個被要求的路徑去對：同位元組、不同邏輯來源的補件共用同一個 CAS 物件，不能讓一個要求被數成兩次
        requested_present = {key for obj in selected for field in ("object_path", "source_path")
                             if obj.get(field) and requested.get((key := Path(obj[field]).resolve())) == obj.get("sha256")}
        if len(requested_present) != len(requested):
            raise SystemExit("--evidence 未逐項對應這次派發封存的 CAS 證據")
        manifest = {obj["source_path"]: obj["sha256"] for obj in selected}
        a._evidence_snapshots = shared["evidence_objects"]
        transport_objects = shared["transport_evidence_objects"]
        request_objects = [obj for obj in transport_objects if isinstance(obj, dict)
                           and str(obj.get("source_path", "")).endswith(f"/{a.dispatch_id}/request")]
        if (not request_objects or not any(obj.get("sha256") == state.get("request_sha256") for obj in request_objects)
                or any(obj.get("dispatch_id") != a.dispatch_id or not ledger._cas_verify(a.run, obj)
                       for obj in transport_objects)):
            raise SystemExit("Web transport body CAS missing, mismatched, or corrupt; historical request cannot be reconstructed")
        a._transport_evidence_objects = transport_objects
        a._transport_request_sha256 = state.get("request_sha256")
        _drift_inventory(project, a.kind, manifest)
    else:
        unsent = [p for p in manifest if sent.get(p) != manifest[p]]
        if unsent:
            raise SystemExit(f"--evidence 不是派發當時送出的版本（路徑不在送出清單或雜湊不符）：{unsent}")
        _drift_inventory(project, a.kind, sent)
    text = _evidence_text(readable)
    exposed += (_prior_reports(led, sent, text) if start.get("governance") == "trust" else _exposed_in_text(led, text))
    # 新 Trust Web 在 collect 完成收件，from-log 僅承接原結構化派發。
    findings = report_findings(report_text, a.dispatch_id, reply.get("formal_return"), start=start, legacy=True)
    continued = bool(row.get("continuation")) or str(reviewer.get("independence", "")).startswith("continued")
    cross_review = row.get("phase") == "cross_review"
    _mark_send_uncertain(a.run, a.dispatch_id)  # 所有驗證通過之後才動 authority
    return _write_artifact(
        project, start, a, profile, parents=parents, model_id=reviewer["model"], context_id=reviewer["context_id"],
        dispatch_id=a.dispatch_id, reply_id=reply_id, source_event_id=row["event_id"], occurred=occurred,
        completed=completed, report=a.report, manifest=manifest if start.get("evidence_store") == "cas-v1" else sent,
        exposed=exposed, blind=not (continued or cross_review),
        findings=findings, report_sha256=hashlib.sha256(raw_report).hexdigest(),
        formal_return=reply.get("formal_return"),
        authorization=_web_authorization(row, start, a.profile, a.kind, completed),
        resource={"status": "available", "observed_at": _iso(completed), "fresh_until": _iso(completed + FRESH),
                  "basis": "該 Council 列 status=ok、outcome=COMPLETE"},
        notes={"model_id_basis": row.get("model_source") or reviewer.get("model_source") or "reported-by-seat",
               "continued_conversation": continued, "transport_messages": messages})


# ---------------------------------------------------------------- CLI

def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("admit")
    p.add_argument("--cwd", type=Path, required=True)
    p.add_argument("--run-id", required=True)
    p.add_argument("--policy-digest", required=True)
    p.add_argument("--host", choices=("claude", "codex", "agy"))
    p.add_argument("--profile", action="append", choices=sorted(PROFILES), required=True)
    p = sub.add_parser("handoff", help="由原主持者核對共享工作紀錄後，轉交 Trust 派發權")
    p.add_argument("--run", type=Path, required=True)
    p.add_argument("--to-run", type=Path, required=True)
    p.add_argument("--work-log", type=Path, required=True)
    p.add_argument("--sha256", required=True)
    p = sub.add_parser("inventory")
    p.add_argument("--cwd", type=Path, required=True)
    p.add_argument("--run", type=Path, required=True)
    for name in ("preflight", "web-dispatch", "run", "from-log", "from-host-agent"):
        p = sub.add_parser(name)
        p.add_argument("--cwd", type=Path, required=True)
        p.add_argument("--run", type=Path, required=True)
        p.add_argument("--profile", choices=sorted(PROFILES), required=True)
        p.add_argument("--kind", choices=KINDS, required=True)
        p.add_argument("--stage", choices=sorted(STAGE_KIND), default="design")
        p.add_argument("--evidence", type=Path, nargs="+", required=True)
        if name in ("from-host-agent", "run", "web-dispatch", "preflight"):
            p.add_argument("--round", type=int, default=None, help="該關第幾輪審查（輪數上限按 --run 目錄與關別計）")
            p.add_argument("--unit", default=None, help="同一 run 多個命題各自計輪時的命題代號（輪數帳鍵＝<run>/<unit>）")
        if name in ("preflight", "from-host-agent"):
            p.add_argument("--seat-index", type=int, default=1, help="同一宿主的獨立席序號，回程沿用預約值")
        if name == "from-host-agent":
            p.add_argument("--dispatch-id", required=True)
            p.add_argument("--prompt-file", type=Path, required=True)
            p.add_argument("--report", type=Path, required=True)
            p.add_argument("--agent-id", required=True, help="Agent 工具回報的 agent id")
            p.add_argument("--agent-type", required=True,
                           help="自報的全新 context 評估型代理，主持人須另驗資格。不得留空、fork、使用 sle:／sle- 原生角色、"
                                f"會注入知識的工作代理或 {'、'.join(_SILENT_WORK_AGENTS)}")
            p.add_argument("--model", required=True, help="Agent 工具回報的實際模型名")
            p.add_argument("--started", required=True, help="子代理開始時間（ISO，含時區）")
        elif name in ("preflight", "web-dispatch", "run"):
            p.add_argument("--prompt-file", type=Path, required=True)
            if name == "preflight":
                p.add_argument("--dispatch-id")
            if name == "run":
                p.add_argument("--timeout-s", type=int, default=1800)
            elif name == "web-dispatch":
                p.add_argument("--host", choices=("claude", "codex", "gemini", "agy"), required=True)
                for flag in ("--target-repo", "--head-sha", "--sle-sha", "--mission", "--task", "--focus"):
                    p.add_argument(flag, required=True)
                p.add_argument("--base-sha")
                p.add_argument("--sle-repo-dir", type=Path, help="本機契約庫，供支援的 Web adapter 查核推送")
                p.add_argument("--dispatch-id")
                p.add_argument("--inventory-file", type=Path)
        else:
            p.add_argument("--dispatch-id", required=True)
            p.add_argument("--report", type=Path, required=True)
    return ap


def _self_check() -> int:
    """模擬（不呼叫任何模型）：產生端輸出必須通過 check_goal_ledger 的 record-seat 與 v2 席位驗證，且各種錯配都被擋。"""
    os.environ["SLE_INTERNAL_CALL"] = "1"  # self-check 起的子行程屬內部呼叫
    os.environ["SLE_POLICY_GLOBAL"] = __import__("council_shared").selfcheck_global_policy(); os.environ.pop("SLE_POLICY_SET", None)  # 不讀使用者自己的 ~/.sle
    import chatgpt_seat
    import web_seat_core
    global _round_gate, _REAL_GATE
    _REAL_GATE = _round_gate
    real_gate, _round_gate = _round_gate, lambda a, project: []  # 舊夾具同席多次派發；輪數閘門另在檔尾單獨驗
    try:
        _self_check_body(chatgpt_seat, web_seat_core)
    finally:
        _round_gate = real_gate
    with tempfile.TemporaryDirectory(prefix="sle-direct-gate-") as td:
        import types
        proj = Path(td)
        (proj / ".rsx" / "run").mkdir(parents=True)
        ok = lambda stage, n, kind="review": _round_gate(types.SimpleNamespace(kind=kind, stage=stage, run=proj / ".rsx" / "run" / "g1",
                                                                             round=n, profile="school-agent"), proj)
        ok("design", 3); ok("design", 3); ok("closure", 9)
        for kind in ("muse", "drift"):
            try:
                ok("design", 9, kind)
                raise AssertionError(f"設計關 {kind} 也算輪")
            except SystemExit as exc:
                assert "ROUND-CAP" in str(exc)
        for stage, n in (("design", 4), ("conclusion", 3), ("design", 3)):
            try:
                ok(stage, n)
                raise AssertionError(f"{stage} 第 {n} 輪必須被輪數上限擋下")
            except SystemExit as exc:
                assert "ROUND-CAP" in str(exc)
        ok("conclusion", 2)
        _round_gate(types.SimpleNamespace(kind="review", stage="design", run=proj / ".rsx" / "run" / "g1", round=1,
                                          profile="school-agent", unit="q2"), proj)  # 另一個命題各自計輪
    print("direct_seat self-check OK")
    return 0


def _self_check_body(chatgpt_seat, web_seat_core) -> None:
    with tempfile.TemporaryDirectory(prefix="sle-direct-seat-") as td:
        project = Path(td) / "project"
        council = project / ".rsx" / "run" / "council"
        (council / "direct-seat").mkdir(parents=True)
        run_dir = project / ".rsx" / "run" / "goal-v2"
        gold = project / "criteria.md"
        gold.write_text("判準\n", encoding="utf-8")
        import sle_policy
        digest = sle_policy.lock(project, "r1")["sha"]
        P = _parser().parse_args
        adm = admit(P(["admit", "--cwd", str(project), "--run-id", "r1", "--policy-digest", digest,
                       "--profile", "school-agent", "--profile", "chatgpt-web", "--profile", "gemini-web"]),
                    probe=lambda n: (n != "gemini-web", "模擬探測"))
        assert adm["qualified"] == ["school-agent", "chatgpt-web"], "探測不過的 profile 不得進合格清單"
        try:
            admit(P(["admit", "--cwd", str(project), "--run-id", "r2", "--policy-digest", digest, "--profile", "gemini-web"]),
                  probe=lambda n: (False, "x"))
            raise AssertionError("全部探測失敗必須拒絕寫 admission")
        except SystemExit:
            pass
        assert ledger.main(["start", "--run", str(run_dir), "--ledger-schema", "v2", "--run-id", "r1",
                            "--project-id", str(project.resolve()),
                            "--contract-floor-digest", hashlib.sha256(b"f").hexdigest(), "--policy-digest", digest,
                            "--initial-evidence", str(gold), "--admission-artifact", adm["admission"]]) == 0
        prompt = project / "p.md"
        prompt.write_text("審查\n", encoding="utf-8")
        base = ["--cwd", str(project), "--run", str(run_dir)]
        fence = chr(96) * 3
        LONG = "這是一段超過四十個字元的審查結論句子，用來測試內容級的曝光偵測是否成立，並且不含任何路徑。"

        def report_with(findings, extra=LONG):
            return extra + chr(10) + fence + "json" + chr(10) + json.dumps({"findings": findings}) + chr(10) + fence

        def agent_returning(text, model="edu-main"):
            return lambda prompt, timeout, cwd: {"result": text, "session_id": "ctx-" + uuid.uuid4().hex[:8],
                                                  "modelUsage": {model: {}}, "terminal_reason": "completed"}

        def fake(prompt_text, timeout_s, cwd):
            with ledger._ledger_lock(run_dir) as authority:
                assert any(row.get("state") == "send_uncertain" and row.get("send_claimed_at")
                           for row in authority.get("reservations", {}).values()), "供應者呼叫前必須已原子認領"
            return agent_returning(report_with([]))(prompt_text, timeout_s, cwd)
        runargs = lambda kind, ev, stage="design": P(["run", *base, "--profile", "school-agent", "--kind", kind, "--stage", stage,
                                                     "--prompt-file", str(prompt), "--evidence", *map(str, ev)])
        # 席位身分與 finding 都不是旗標：這些旗標一律不存在
        for forbidden in ("--source", "--family", "--command", "--seat-id", "--findings"):
            try:
                P(["run", *base, "--profile", "school-agent", "--kind", "review", "--prompt-file", str(prompt),
                   "--evidence", str(gold), forbidden, "x"])
                raise AssertionError(f"{forbidden} 不得存在（席位身分只來自登記表；finding 只來自報告本身）")
            except SystemExit:
                pass
        out = run(runargs("review", [gold]), agent=fake)
        with ledger._ledger_lock(run_dir) as authority:
            assert authority["reservations"][json.loads(Path(out["artifact"]).read_text(encoding="utf-8"))["dispatch_id"]]["state"] == "send_uncertain"
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", out["artifact"]]) == 0, "run 的 artifact 必須能 record-seat"
        with ledger._ledger_lock(run_dir) as authority:
            assert authority["reservations"][json.loads(Path(out["artifact"]).read_text(encoding="utf-8"))["dispatch_id"]]["state"] == "recorded"
        led = ledger._ledger(run_dir)
        seat = next(r for r in led if r["event"] == "direct-seat")
        assert seat["seat_id"] == "school-agent" and seat["model_family"] == "edu-main" and not ledger._v2_seat_problems(run_dir, led[0], [seat])
        old_reservations = set(authority["reservations"])
        try:
            run(runargs("muse", [gold]), agent=lambda *_: (_ for _ in ()).throw(RuntimeError("provider interrupted")))
            raise AssertionError("provider interruption fixture must raise")
        except RuntimeError as exc:
            assert "provider interrupted" in str(exc)
        with ledger._ledger_lock(run_dir) as authority:
            new_reservations = set(authority["reservations"]) - old_reservations
            assert len(new_reservations) == 1 and authority["reservations"][new_reservations.pop()]["state"] == "send_uncertain", \
                "provider exception cannot be misclassified as not_sent"
        source_copy = gold.read_bytes()
        descriptor = seat["evidence_objects"][0]
        assert hashlib.sha256(Path(descriptor["object_path"]).read_bytes()).hexdigest() == descriptor["sha256"] == hashlib.sha256(source_copy).hexdigest()
        cas_path = Path(descriptor["object_path"])
        cas_bytes = cas_path.read_bytes()
        cas_path.write_bytes(b"corrupt")
        assert not ledger._cas_verify(run_dir, descriptor), "CAS corruption must be detected"
        cas_path.write_bytes(cas_bytes)
        gold.write_bytes(b"changed after dispatch")
        assert ledger._v2_seat_problems(run_dir, led[0], [seat]), "source drift must affect present applicability while exact historical bytes remain stored"
        gold.write_bytes(source_copy)
        assert not ledger._v2_seat_problems(run_dir, led[0], [seat]), "restoring identical bytes may recover applicability only when the CAS object remains intact"
        same_a, same_b = project / "left" / "same.md", project / "right" / "same.md"
        same_a.parent.mkdir(); same_b.parent.mkdir()
        same_a.write_bytes(b"one"); same_b.write_bytes(b"two")
        obj_a = ledger._cas_capture(run_dir, same_a, dispatch_id="same-name-0001")
        obj_b = ledger._cas_capture(run_dir, same_b, dispatch_id="same-name-0002")
        assert obj_a["display_name"] == obj_b["display_name"] and obj_a["source_id"] != obj_b["source_id"] and obj_a["sha256"] != obj_b["sha256"]
        old_admission = Path(led[0]["admission_artifact"])
        original_bytes = old_admission.read_bytes()
        refresh = admit(P(["admit", "--cwd", str(project), "--run-id", led[0]["run_id"], "--policy-digest", digest,
                           "--profile", "school-agent"]), probe=lambda _: (True, "fixture"))
        assert Path(refresh["admission"]) != old_admission and old_admission.read_bytes() == original_bytes
        (project / ".rsx" / "行\u2028名.md").write_text("metadata fixture", encoding="utf-8")
        inventory_path = Path(inventory(P(["inventory", *base]))["inventory_file"])
        metadata = drift_inventory.read_metadata(inventory_path)
        assert "[盲審保護]" in metadata and Path(out["report"]).name not in metadata and "行\u2028名.md" in metadata
        assert not _exposed_in_text(led, metadata), "全量清單須保留檔案 metadata 且不揭露已登記他席原稿"
        bad_inventory = inventory_path.with_name(f"drift-inventory-{uuid.uuid4().hex}.jsonl")
        bad_inventory.write_text(json.dumps({"path": str(project / ".rsx" / "run"), "body": "不是 stat 資料"}), encoding="utf-8")
        try:
            _evidence_text([bad_inventory])
        except SystemExit:
            pass
        else:
            raise AssertionError("任意文字不能假裝是合格的機械清單")
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", out["artifact"]]) == 2, "同一 artifact 重複登記要被擋"
        def cannot_dispatch(args, expected):
            try:
                run(args, agent=lambda *_: (_ for _ in ()).throw(AssertionError("不合規的輸入不得呼叫模型")))
            except SystemExit as exc:
                assert expected in str(exc), str(exc)
            else:
                raise AssertionError("不合規的輸入沒有被拒絕")

        # 曝光：evidence 是已登記席位的報告檔；回程入口仍有自己的零寫入防線。
        cannot_dispatch(runargs("muse", [Path(out["report"])]), "盲審輸入")
        n_seats = len(ledger._ledger(run_dir))
        exposed_artifact = Path(out["artifact"]).with_name("exposed-self-check.json")
        exposed_artifact.write_text(json.dumps({**json.loads(Path(out["artifact"]).read_text(encoding="utf-8")),
                                                "blind": False, "prior_seat_exposure": True}), encoding="utf-8")
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", str(exposed_artifact)]) == 2
        assert len(ledger._ledger(run_dir)) == n_seats
        exposed = {**seat, "kind": "muse", "blind": False, "prior_seat_exposure": True}  # gate 是第二道：就算有人繞過登記門口，帳上的曝光席位照樣被擋
        assert any("接觸其他席位" in p or "盲審" in p for p in ledger._v2_seat_problems(run_dir, led[0], [exposed])), "接觸他席報告必須被 gate 擋"
        # 曝光（R10-B3）：把他席報告「內容」複製進別的檔當證據，沒有路徑也沒有 sha，照樣要抓到
        pasted = project / "notes.md"
        pasted.write_text("前一席的結論：" + LONG + "\n", encoding="utf-8")
        cannot_dispatch(runargs("review", [pasted]), "盲審輸入")
        # finding 來自報告本身（R10-C02）：報告內的 Blocking 進 artifact，gate 擋；報告沒有 findings JSON／未知 severity／模型不符保留原件但不計席
        out3 = run(runargs("drift", [gold, inventory_path]), agent=agent_returning(report_with([{"id": "F1", "severity": "Blocking"}])))
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", out3["artifact"]]) == 0
        blocked = next(r for r in ledger._ledger(run_dir) if r["event"] == "direct-seat" and r["kind"] == "drift")
        assert any("blocking finding" in p for p in ledger._v2_seat_problems(run_dir, led[0], [blocked])), "報告內的 Blocking finding 必須被 gate 擋"
        # gate 第二道（R11 建議）：產生端宣告「沒有 finding」但報告原文有 Blocking → gate 自己重解析報告，必須抓到
        out_lie = run(runargs("drift", [gold, inventory_path]), agent=agent_returning(report_with([{"id": "F9", "severity": "Major"}])))
        lie = json.loads(Path(out_lie["artifact"]).read_text(encoding="utf-8"))
        lie["unresolved_blocking_findings"] = []  # 模擬產生端被改壞／說謊
        Path(out_lie["artifact"]).write_text(json.dumps(lie, ensure_ascii=False), encoding="utf-8")
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", out_lie["artifact"]]) == 0
        liar = [r for r in ledger._ledger(run_dir) if r["event"] == "direct-seat" and r["kind"] == "drift"][-1]
        assert any("gate 重解析" in p for p in ledger._v2_seat_problems(run_dir, led[0], [liar])), "產生端宣告空 finding 不能騙過 gate：報告原文有 Major"
        logf_school = council / "log.school-agent.jsonl"
        rows_before = len(logf_school.read_text(encoding="utf-8").splitlines())
        for label, ag, exc in (("報告沒有 findings JSON", agent_returning("只有文字結論"), SystemExit),
                               ("未知 severity", agent_returning(report_with([{"severity": "High"}])), SystemExit),
                               ("實際模型不在 profile 允許清單", agent_returning(report_with([]), model="other-model"), RuntimeError),
                               ("缺 session_id", lambda p, t, c: {"result": report_with([]), "modelUsage": {"edu-main": {}}, "terminal_reason": "completed"}, RuntimeError)):
            try:
                # 各自測試一種無法登記的回程，不重派前一個尚未核實的義務。
                scenario = project / "invalid-return-case.md"
                scenario.write_text(label, encoding="utf-8")
                case = runargs("review", [gold, scenario])
                case.unit = label
                run(case, agent=ag)
                raise AssertionError(f"必須拒絕：{label}")
            except exc:
                pass
        assert len(logf_school.read_text(encoding="utf-8").splitlines()) == rows_before, "被拒絕的 run 不得留下 Council 列"
        # 階段：沒有 freeze 時 conclusion／close 必拒；stage 與 kind 要對得上
        for stage, kind in (("conclusion", "review"), ("close", "drift"), ("conclusion", "muse")):
            try:
                run(runargs(kind, [gold], stage), agent=fake)
                raise AssertionError(f"stage={stage} kind={kind} 在沒有 freeze 時必須拒絕")
            except SystemExit:
                pass
        # 同 run 有硬煞車（綁 run 或沒綁 run 但在本 run 開始之後）→ 不產生憑據
        for pause_row in ({"policy_run_id": "r1", "command": "review", "status": "pause"},
                          {"command": "review", "status": "blocked", "ts": datetime.now(timezone.utc).isoformat()},
                          {"command": "review", "status": "blocked"}):  # 缺 ts 的未綁 run 硬煞車列也要擋（保守）
            (council / "log.codex.jsonl").write_text(json.dumps(pause_row) + chr(10), encoding="utf-8")
            try:
                run(runargs("review", [gold]), agent=fake)
                raise AssertionError(f"硬煞車列 {pause_row} 時 run 必須拒絕")
            except SystemExit:
                pass
        (council / "log.codex.jsonl").write_text("{壞行" + chr(10) + json.dumps({"command": "review", "status": "ok"}) + chr(10), encoding="utf-8")
        try:  # 非最後一行的壞行＝無法確認有無硬煞車，fail-closed
            run(runargs("review", [gold]), agent=fake)
            raise AssertionError("log 有非末行壞行時 run 必須拒絕")
        except SystemExit:
            pass
        (council / "log.codex.jsonl").write_text("", encoding="utf-8")
        # 輪數登記回歸：沒送出的派發不佔額度（run 的 _reserve_dispatch 失敗、web-dispatch 冷卻未送出）
        void_case = project / "void-run.md"
        void_case.write_text("預約失敗與兩次成功的獨立預算測試", encoding="utf-8")
        run_unit = [str(void_case), "--unit", "void-run"]
        real_reserve = globals()["_reserve_dispatch"]
        n0 = _effective_rounds(project)
        with _real_gate():
            globals()["_reserve_dispatch"] = lambda *a_, **k_: (_ for _ in ()).throw(SystemExit("預約失敗（模擬）"))
            try:
                for _ in range(3):
                    try:
                        run(P(["run", *base, "--profile", "school-agent", "--kind", "review", "--stage", "design",
                               "--prompt-file", str(prompt), "--evidence", str(gold), *run_unit]), agent=fake)
                        raise AssertionError("預約失敗必須拒絕")
                    except SystemExit as exc:
                        assert "預約失敗" in str(exc)
            finally:
                globals()["_reserve_dispatch"] = real_reserve
            assert _effective_rounds(project) == n0, "run 在 _reserve_dispatch 失敗後有效次數不得增加"
            for i in range(2):
                successful = run(P(["run", *base, "--profile", "school-agent", "--kind", "review", "--stage", "design",
                       "--prompt-file", str(prompt), "--evidence", str(gold), *run_unit]),
                    agent=agent_returning(report_with([], extra=f"第 {i} 個回歸測試席自己的獨立結論，句子彼此完全不同編號 void-run-{i}。")))
                assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", successful["artifact"]]) == 0
            assert _effective_rounds(project) == n0 + 2
            try:
                run(P(["run", *base, "--profile", "school-agent", "--kind", "review", "--stage", "design",
                       "--prompt-file", str(prompt), "--evidence", str(gold), *run_unit]), agent=fake)
                raise AssertionError("void 之後成功兩次，第 3 次必須被上限擋下")
            except SystemExit as exc:
                assert "ROUND-CAP" in str(exc), exc
            n1 = _effective_rounds(project)
            web_args = ["web-dispatch", *base, "--profile", "chatgpt-web", "--kind", "review", "--stage", "design", "--evidence", str(gold),
                        "--prompt-file", str(prompt), "--host", "claude", "--target-repo", "o/r", "--head-sha", "a" * 40,
                        "--sle-sha", "b" * 40, "--mission", "m", "--task", "t", "--focus", "f", "--unit", "void-web"]

            def cooldown(args_):
                print(json.dumps({"outcome": "RETRY_LATER"}))
                return 3

            def unavailable(args_):
                print(json.dumps({"outcome": "UNAVAILABLE"}))
                return 3
            import sle_policy
            real_resolve = sle_policy.resolve  # 夾具沒有 lock 檔：run-bound 解析回 start 的 digest，其餘照舊
            sle_policy.resolve = lambda root, run_id=None, **k: {**real_resolve(root), "sha": digest} if run_id else real_resolve(root, **k)
            try:
                for _ in range(3):
                    assert web_dispatch(P(web_args), probe=lambda _p: (True, "x"), dispatch=cooldown) == 3
                assert _effective_rounds(project) == n1, "web-dispatch 冷卻未送出後有效次數不得增加"
                assert web_dispatch(P(web_args), probe=lambda _p: (True, "x"), dispatch=unavailable) == 3
                assert _effective_rounds(project) == n1 + 1, "狀態檔不存在且結果不是送出前那幾種：照計"
                # M-2：快照驗證失敗（還沒呼叫 provider）不佔額度
                n2 = _effective_rounds(project)
                real_verify = globals()["_verify_snapshots"]
                globals()["_verify_snapshots"] = lambda *a_, **k_: (_ for _ in ()).throw(SystemExit("快照驗證失敗（模擬）"))
                try:
                    for _ in range(3):
                        try:
                            web_dispatch(P([*web_args[:-1], "void-snap"]), probe=lambda _p: (True, "x"), dispatch=cooldown)
                            raise AssertionError("快照驗證失敗必須拒絕")
                        except SystemExit as exc:
                            assert "快照驗證失敗" in str(exc), exc
                finally:
                    globals()["_verify_snapshots"] = real_verify
                assert _effective_rounds(project) == n2, "web-dispatch 快照驗證失敗後有效次數不得增加"
                # 輪號回顯：帳上第 2 輪、未帶 --round，傳給 adapter 的必須是 2
                import sle_policy as _sp
                _sp.check_round_budget(_sp.resolve(project)["policy"], project, "plan", P(web_args).run.name + "/void-rnd", 2, "chatgpt-web", "review")
                seen_args: list = []

                def capture(args_):
                    seen_args.append(list(args_))
                    print(json.dumps({"outcome": "SENT"}))
                    return 0
                web_dispatch(P([*web_args[:-1], "void-rnd"]), probe=lambda _p: (True, "x"), dispatch=capture)
                assert seen_args and seen_args[0][seen_args[0].index("--round") + 1] == "2", ("adapter 要收到解析後的輪號", seen_args)
            finally:
                sle_policy.resolve = real_resolve
        # 報告自稱 resolved 不算解決（R12-B1）；本工具自己附的指令行被前一席復述，不算曝光（R12-B2）
        assert len(_blocking([{"severity": "Major", "status": "resolved"}, {"severity": "Critical", "status": "closed"}])) == 2, "自稱已解決不得放行"
        echo = run(runargs("review", [gold]), agent=agent_returning(FINDINGS_INSTRUCTION.strip() + chr(10) + report_with([], extra="另一席自己的結論，句子完全不同。")))
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", echo["artifact"]]) == 0
        nxt = run(runargs("review", [gold]), agent=agent_returning(report_with([], extra="第三席自己的結論，句子也不同。")))
        assert json.loads(Path(nxt["artifact"]).read_text(encoding="utf-8"))["prior_seat_exposure"] is False, "前一席復述本工具的指令行，不得讓下一席被判曝光"
        # prompt 內含已登記席位報告路徑＝已接觸他席結果
        leaky = project / "leaky.md"
        leaky.write_text("參考：" + out["report"], encoding="utf-8")
        cannot_dispatch(P(["run", *base, "--profile", "school-agent", "--kind", "review", "--prompt-file", str(leaky),
                           "--evidence", str(gold)]), "盲審輸入")
        clean = runargs("muse", [gold])
        assert preflight(clean, probe=lambda _: (True, "fixture"))["policy_stage"] == "muse"
        try:
            preflight(clean, probe=lambda _: (False, "fixture unavailable"))
        except SystemExit as exc:
            assert "fixture unavailable" in str(exc)
        else:
            raise AssertionError("不可用席位須在派發前被拒絕")
        # parse_findings：三種合法回程形狀、fence 語言標記大小寫、無 fence JSON；解析不了一律拒絕
        top = fence + "JSON" + chr(10) + json.dumps({"dispatch_id": "d1", "findings": [{"severity": "Major"}]}) + chr(10) + fence
        assert len(_blocking(parse_findings(top, "d1"))) == 1, "ChatGPT 單 command 的頂層 findings（```JSON 大寫）"
        assert len(_blocking(parse_findings(json.dumps({"analysis": {"findings": [{"severity": "Critical"}]}})))) == 1, "Gemini 的 analysis.findings（無 fence）"
        assert len(_blocking(parse_findings(report_with([{"severity": " Major "}])))) == 1, "上游驗證器會 strip，帶空白的 severity 是合法回程，不得漏掉"
        noise = fence + "json" + chr(10) + json.dumps({"dispatch_id": "other", "findings": [{"severity": "Major"}]}) + chr(10) + fence
        mine_ok = fence + "json" + chr(10) + json.dumps({"dispatch_id": "mine", "findings": []}) + chr(10) + fence
        assert _blocking(parse_findings(mine_ok, "mine")) == [], "只有本派發的區塊：正常解析"
        try:  # R14-school-B1：別的 dispatch_id 卻帶 findings 的區塊（可能含 Critical）不得靜默丟掉，整個拒絕
            parse_findings(noise + chr(10) + mine_ok, "mine")
            raise AssertionError("外來 dispatch_id 且帶 findings 的區塊不得被靜默丟棄")
        except SystemExit:
            pass
        try:  # Web 格式回程裡，別的派發的區塊＋缺 dispatch_id 的區塊：缺 id 的區塊不能拿來蓋掉別的（R12），整個拒絕
            parse_findings(noise + chr(10) + report_with([]), "mine")
            raise AssertionError("缺 dispatch_id 的區塊不得被當成本派發的 findings")
        except SystemExit:
            pass
        gem = json.dumps({"identity": {"dispatch_id": "mine"}, "analysis": {"findings": [{"severity": "Major"}]}})
        assert len(_blocking(parse_findings(gem, "mine"))) == 1, "Gemini 的 identity.dispatch_id 要認得"
        # 曝光（R12-B2）：短報告整句被複製也要抓；常見短語不誤判
        short = project / "short-report.md"
        short.write_text(chr(10).join(["請補證。", fence + "json", json.dumps({"findings": []}), fence, ""]), encoding="utf-8")
        fake_led = [{"event": "direct-seat", "report": str(short)}]
        assert _exposed_in_text(fake_led, chr(10).join(["我的結論", "請補證。", "其他"])), "短報告整句複製必須算曝光"
        assert not _exposed_in_text(fake_led, "完全不相干的內容，沒有那句話"), "沒有複製就不算曝光"
        # B4：rate_limit 不可被閘門自己寫的 unavailable 蓋掉
        import sle_policy as _sp
        rl_dir = project / ".rsx" / "run" / "council"
        (rl_dir / "log.codex.jsonl").write_text(
            json.dumps({"policy_run_id": "r1", "command": "review", "status": "rate_limit", "ts": "2026-12-01T10:00:01+00:00"}) + chr(10)
            + json.dumps({"policy_run_id": "r1", "command": "review", "status": "unavailable", "phase": "policy_gate", "ts": "2026-12-01T10:00:09+00:00"}) + chr(10), encoding="utf-8")
        rl_recent, _ = _sp._run_resource_events(str(project), "r1", "review")
        assert rl_recent["codex"]["by_command"]["review"]["status"] == "rate_limit", rl_recent
        (rl_dir / "log.codex.jsonl").write_text(  # R14-B05：只有閘門自己的拒絕＝沒有真的失敗，不得出現在 recent（否則誤觸發 fallback）
            json.dumps({"policy_run_id": "r1", "command": "review", "status": "unavailable", "phase": "policy_gate", "ts": "2026-12-01T10:00:09+00:00"}) + chr(10), encoding="utf-8")
        gate_only, _ = _sp._run_resource_events(str(project), "r1", "review")
        assert "codex" not in gate_only, gate_only
        (rl_dir / "log.codex.jsonl").write_text("", encoding="utf-8")
        big = project / "big-evidence.txt"  # R14-B06：超過掃描上限必須拒絕，不能截斷後宣稱無曝光
        big.write_text("x" * 2_000_001, encoding="utf-8")
        try:
            _evidence_text([big])
            raise AssertionError("超過掃描上限的證據檔必須拒絕")
        except SystemExit:
            pass
        for bad in ("沒有結構", fence + "json" + chr(10) + "{壞掉" + chr(10) + fence, json.dumps({"status": "COMPLETE"})):
            try:
                parse_findings(bad)
                raise AssertionError(f"解析不了必須拒絕：{bad[:20]!r}")
            except SystemExit:
                pass
        # from-log：用真實的 ChatGPT 列產生器（chatgpt_seat._build_rows）做來源列，不手刻
        did = "web-0001"
        started = datetime.now(timezone.utc)  # 晚於本 run 的 start、早於列的 finished_at
        reply_text = fence + "json" + chr(10) + json.dumps({"dispatch_id": did, "findings": []}) + chr(10) + fence
        reply = council / "web" / f"{did}.reply1.txt"
        reply.parent.mkdir(parents=True, exist_ok=True)
        reply.write_text(reply_text, encoding="utf-8")
        sha = lambda t: hashlib.sha256(t.encode()).hexdigest()
        state_file = council / "web" / f"{did}.json"
        request = state_file.with_suffix(".request.md")
        original_request = "獨立檢查本案例的計算規格。\n"
        request.write_text(original_request, encoding="utf-8")
        web_object = ledger._cas_capture(run_dir, gold, dispatch_id=did, parents=[led[0]["event_id"]])
        ledger._cas_write_packet(run_dir, did, [web_object])
        request_object = ledger._cas_capture_bytes(run_dir, request.read_bytes(), source_path=f"transport://chatgpt-web/{did}/request",
            display_name=request.name, dispatch_id=did, parents=[led[0]["event_id"]])
        web_transport_object = ledger._cas_capture(run_dir, Path(web_object["object_path"]), dispatch_id=did,
            parents=[led[0]["event_id"]])

        def write_state(replies, digests="default"):
            st_ = {"replies": replies, "request_sha256": ledger._sha(request),
                   "transport_evidence_objects": [request_object, web_transport_object]}
            if digests == "default":
                st_["input_digests"] = {web_object["object_path"]: ledger._sha(Path(web_object["object_path"]))}
            elif digests is not None:
                st_["input_digests"] = digests
            state_file.write_text(json.dumps(st_), encoding="utf-8")

        write_state([{"reply_id": "rp-0", "sha256": sha("較早的 NEED_EVIDENCE 回程")}, {"reply_id": "rp-1", "sha256": sha(reply_text)}])
        st = {"request": {"command": "review", "change": "c", "round": 1, "dispatch_id": did}, "started": _iso(started),
              "expected_phase": "independent", "conv_url": "https://chatgpt.com/c/abc", "row_n": 0, "session": "s", "policy_sha": digest,
              "policy_run_id": "r1", "research_run": str(run_dir)}
        resp = {"reviewer": {"model": "GPT-6.2", "independence": "separate-conversation"}}
        row = chatgpt_seat._build_rows(st, reply_id="rp-1", status="ok", exit=0, elapsed_s=1.0, outcome="COMPLETE",
                                       reviewer=chatgpt_seat._log_reviewer(st, resp))[0]
        assert row["reply_id"] == "rp-1" and row["outcome"] == "COMPLETE" and row["reviewer"]["context_id"], "單 command 的真實 Web 列必須帶 reply_id／outcome／reviewer"
        logf = council / "log.chatgpt.jsonl"
        logf.write_text(json.dumps(row) + "\n", encoding="utf-8")
        with web_seat_core.gateway_dispatch_context(str(run_dir)):
            web_seat_core.reserve_research_dispatch(did, "chatgpt-web", [request_object, web_transport_object])
            web_seat_core.settle_research_dispatch(did, "send_uncertain")
        wargs = lambda kind="review", report=reply, profile="chatgpt-web", ev=Path(web_object["object_path"]): P(
            ["from-log", *base, "--profile", profile, "--dispatch-id", did, "--kind", kind, "--report", str(report),
             "--evidence", str(ev)])
        wout = from_log(wargs())
        receipts = Path(wout["artifact"])
        missing = json.loads(receipts.read_text(encoding="utf-8"))
        del missing["notes"]["transport_messages"]
        incomplete = receipts.with_name("missing-transport-messages.json")
        incomplete.write_text(json.dumps(missing), encoding="utf-8")
        old_book = (run_dir / "ledger.jsonl").read_bytes()
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", str(incomplete)]) == 2
        assert (run_dir / "ledger.jsonl").read_bytes() == old_book
        corrupt_transport = json.loads(receipts.read_text(encoding="utf-8"))
        corrupt_transport["transport_evidence_objects"] = []
        corrupt_transport_path = receipts.with_name("missing-transport-cas.json")
        corrupt_transport_path.write_text(json.dumps(corrupt_transport), encoding="utf-8")
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", str(corrupt_transport_path)]) == 2
        assert (run_dir / "ledger.jsonl").read_bytes() == old_book
        delivered = request.read_bytes()
        request.write_bytes(delivered.replace(b"\n", b"\r\n") + b"\r\n")  # 送出之後工作檔被改寫（CRLF、編輯器）：送了什麼由 CAS 描述證明，不得讓席位無法登記
        assert ledger.main(["record-seat", "--run", str(run_dir), "--artifact", wout["artifact"]]) == 0, "真實 Web 列轉出的 artifact 必須能 record-seat（含送件工作檔被改寫之後）"
        request.write_bytes(delivered)
        wseat = next(r for r in ledger._ledger(run_dir) if r["event"] == "direct-seat" and r["seat_id"] == "chatgpt-web")
        assert wseat["model_family"] == "openai" and not ledger._v2_seat_problems(run_dir, led[0], [wseat]), (ledger._v2_seat_problems(run_dir, led[0], [wseat]), wseat.get("transport_evidence_objects"), wseat.get("transport_manifest"), wseat.get("transport_manifest_sha256"), wseat.get("source"))
        clean_state = state_file.read_bytes()
        supplement_state = {**json.loads(clean_state), "policy_run_id": "r1", "policy_sha": digest,
                            "request": {"dispatch_id": did, "command": "review"}}
        check_web_supplement(project, run_dir, supplement_state, {}, "補充確認單位。")
        try:
            check_web_supplement(project, run_dir, supplement_state, {}, f"請讀他席報告 {reply.name}。")
            raise AssertionError("送出前須拒絕已知他席曝光")
        except SystemExit as exc:
            assert "含他席報告" in str(exc)
        msg = state_file.with_suffix(".supplement1.md")
        msg.write_text("補充如何核對單位。\n", encoding="utf-8")
        extra = project / "extra-evidence.md"
        extra.write_text("確認輸入單位為公尺。\n", encoding="utf-8")
        supplement = {"kind": "evidence", "supplement_id": did + "-s1", "file": str(msg), "sha256": ledger._sha(msg),
                      "input_digests": {str(extra): ledger._sha(extra)},
                      "transport_evidence_objects": [
                          ledger._cas_capture_bytes(run_dir, msg.read_bytes(),
                              source_path=f"transport://chatgpt-web/{did}/{did}-s1", display_name=msg.name,
                              dispatch_id=did, parents=[led[0]["event_id"]]),
                          ledger._cas_capture(run_dir, extra, dispatch_id=did, parents=[led[0]["event_id"]]) ]}
        supplied = {**json.loads(clean_state), "supplements": [supplement]}
        supplied["replies"][-1]["supplement_id"] = None
        state_file.write_text(json.dumps(supplied), encoding="utf-8")
        earlier = json.loads(Path(from_log(wargs())["artifact"]).read_text(encoding="utf-8"))
        assert str(extra) not in earlier["evidence_manifest"], "較早回程不能聲稱審過後送補件"
        supplied["replies"][-1]["supplement_id"] = supplement["supplement_id"]
        state_file.write_text(json.dumps(supplied), encoding="utf-8")
        packet = json.loads(Path(from_log(wargs())["artifact"]).read_text(encoding="utf-8"))
        assert packet["blind"] and packet["evidence_manifest"][str(extra)] == ledger._sha(extra)
        for artifact_path in (request, msg, extra):
            original = artifact_path.read_bytes()
            artifact_path.write_bytes(b"changed")
            assert not any("Web 送件原文" in p for p in ledger._v2_seat_problems(run_dir, led[0], [wseat])),                 "已送出的訊息以 CAS 描述為準，工作檔被改動不影響已登記席位"
            # 送了什麼由送出當時釘住的 CAS 描述證明；之後工作檔被改只影響「現在是否仍適用」，不改寫歷史
            assert from_log(wargs())["artifact"], f"送出之後改動工作檔不應讓歷史憑據無法重建：{artifact_path}"
            artifact_path.write_bytes(original)
        for sent_row in supplement["transport_evidence_objects"]:
            object_file = Path(sent_row["object_path"])
            original = object_file.read_bytes()
            object_file.write_bytes(b"cas changed")  # 不可變物件本身被動過：一律拒絕
            try:
                from_log(wargs())
                raise AssertionError(f"CAS 送件描述被改動須拒絕：{sent_row['source_path']}")
            except SystemExit as exc:
                assert "送件原文或證據已變更" in str(exc), exc
            finally:
                object_file.write_bytes(original)
        msg.write_text(f"已補送他席報告 {reply.name}\n", encoding="utf-8")
        supplement["sha256"] = ledger._sha(msg)
        supplement["transport_evidence_objects"][0] = ledger._cas_capture_bytes(  # 補件原文與它的 CAS 描述一起換成含曝光的版本
            run_dir, msg.read_bytes(), source_path=f"transport://chatgpt-web/{did}/{did}-s1", display_name=msg.name,
            dispatch_id=did, parents=[led[0]["event_id"]])
        state_file.write_text(json.dumps(supplied), encoding="utf-8")
        exposed_packet = json.loads(Path(from_log(wargs())["artifact"]).read_text(encoding="utf-8"))
        assert not exposed_packet["blind"] and exposed_packet["prior_seat_exposure"]
        state_file.write_bytes(clean_state)
        other = reply.with_name("other.txt")
        other.write_text("較早的 NEED_EVIDENCE 回程", encoding="utf-8")
        elsewhere = project / "elsewhere.md"
        elsewhere.write_text("沒送出去的證據\n", encoding="utf-8")
        for label, setup, kw in (
                ("command 不符", None, {"kind": "muse"}),
                ("profile 與來源列 source 不符", None, {"profile": "gemini-web"}),
                ("report 是同一派發的別次回程（R10-C03）", None, {"report": other}),
                ("evidence 不是派發當時送出的版本（R10-C04）", None, {"ev": elsewhere}),
                ("派發當時沒有記錄輸入雜湊", lambda: write_state([{"reply_id": "rp-1", "sha256": sha(reply_text)}], digests=None), {}),
                ("回程沒有結構化 findings（R10-C01）", lambda: (reply.write_text("只有文字", encoding="utf-8"),
                                                                  write_state([{"reply_id": "rp-1", "sha256": sha("只有文字")}])), {}),
                ("來源列早於 run 開始", lambda: (reply.write_text(reply_text, encoding="utf-8"), write_state([{"reply_id": "rp-1", "sha256": sha(reply_text)}]),
                                                  logf.write_text(json.dumps({**row, "started": "2000-01-01T00:00:00+00:00"}) + "\n", encoding="utf-8")), {}),
                ("占位 model", lambda: logf.write_text(json.dumps({**row, "reviewer": {**row["reviewer"], "model": "N/A"}}) + "\n", encoding="utf-8"), {}),
                ("缺 outcome", lambda: logf.write_text(json.dumps({k: v for k, v in row.items() if k != "outcome"}) + "\n", encoding="utf-8"), {})):
            if setup:
                setup()
            try:
                unexpected = from_log(wargs(**kw))
                raise AssertionError(f"from-log 必須拒絕：{label} result={unexpected}")
            except SystemExit:
                pass
        # 接續對話不算盲審；回程 JSON 有 Major finding → 寫進 unresolved_blocking_findings
        reply.write_text(reply_text, encoding="utf-8")
        write_state([{"reply_id": "rp-1", "sha256": sha(reply_text)}])
        logf.write_text(json.dumps({**row, "continuation": True}) + "\n", encoding="utf-8")
        cont = json.loads(Path(from_log(wargs())["artifact"]).read_text(encoding="utf-8"))
        assert cont["blind"] is False, "接續對話不得標盲審"
        major_text = fence + "json" + chr(10) + json.dumps({"dispatch_id": did, "findings": [{"id": "M1", "severity": "Major"}]}) + chr(10) + fence
        reply.write_text(major_text, encoding="utf-8")
        write_state([{"reply_id": "rp-1", "sha256": sha(major_text)}])
        logf.write_text(json.dumps(row) + "\n", encoding="utf-8")
        assert json.loads(Path(from_log(wargs())["artifact"]).read_text(encoding="utf-8"))["unresolved_blocking_findings"], "單 command 回程的頂層 Major finding 必須進 unresolved_blocking_findings"
    # ---- 宿主子代理（外部 CLI 後、學校模型前）＋第二席：異質只標示、不當硬閘門（使用者 2026-12-01 取捨）----
    fence = chr(96) * 3
    P = _parser().parse_args

    def scene(host_name: str, second: str, same_context: bool = False, full: bool = False) -> tuple:
        """建一個隔離 v2 帳：每類（muse／review／drift）一個宿主子代理席＋第二席（Web 席，或另一個宿主子代理），
        回傳 (freeze 前檢查的阻擋清單, 各關多樣性標示, record-seat 是否全數成功)。"""
        with tempfile.TemporaryDirectory(prefix="sle-pair-") as td2:
            proj = Path(td2) / "project"
            cdir = proj / ".rsx" / "run" / "council"
            (cdir / "direct-seat").mkdir(parents=True)
            (cdir / "web").mkdir()
            rd = proj / ".rsx" / "run" / "goal-v2"
            g = proj / "criteria.md"
            g.write_text("判準\n", encoding="utf-8")
            dg = sle_policy.lock(proj, "rp")["sha"]
            ad = admit(P(["admit", "--cwd", str(proj), "--run-id", "rp", "--policy-digest", dg, "--profile", host_name, "--profile", second]),
                       probe=lambda n: (True, "模擬探測"))
            assert ledger.main(["start", "--run", str(rd), "--ledger-schema", "v2", "--run-id", "rp", "--project-id", str(proj.resolve()),
                                "--contract-floor-digest", hashlib.sha256(b"f").hexdigest(), "--policy-digest", dg,
                                "--initial-evidence", str(g), "--admission-artifact", ad["admission"]]) == 0
            pr = proj / "p.md"
            pr.write_text("審查\n", encoding="utf-8")
            recorded = True
            seen_host_dispatches = set()

            def host_seat(profile: str, kind: str, agent_id: str, tag: str, stage: str, started: datetime, evidence: list[str]) -> None:
                nonlocal recorded
                rep = proj / f"{profile}-{stage}-{kind}-{tag}.md"
                # Drift 用原生格式（scope／verification，沒有 severity）；其餘用 severity。兩者都是「沒有阻擋項」的合法回程。
                fnd = ([{"id": "D0", "type": "contract", "scope": "unrelated", "title": "別條線的舊問題", "verification": "真：已查"}]
                       if kind == "drift" else [{"id": "M0", "severity": "Minor", "title": "次要意見"}])
                rep.write_text(f"{profile} 針對 {kind} 的獨特結論，這句話夠長且與其他席位的文字完全不同，編號 {stage}-{kind}-{tag}。\n"
                               + fence + "json\n" + json.dumps({"findings": fnd}) + "\n" + fence + "\n", encoding="utf-8")
                finished = datetime.now(timezone.utc).timestamp()  # 模擬席瞬間回報，Windows 檔案時鐘可能落後
                os.utime(rep, (finished, finished))
                dispatch_id = _host_dispatch_id(profile, kind, stage, agent_id)
                if dispatch_id in seen_host_dispatches:
                    recorded = False
                    return
                seen_host_dispatches.add(dispatch_id)
                preflight(P(["preflight", "--cwd", str(proj), "--run", str(rd), "--profile", profile,
                             "--kind", kind, "--stage", stage, "--prompt-file", str(pr), "--dispatch-id", dispatch_id,
                             "--evidence", *evidence]))
                out = from_host_agent(P(["from-host-agent", "--cwd", str(proj), "--run", str(rd), "--profile", profile, "--kind", kind, "--stage", stage,
                                         "--dispatch-id", dispatch_id, "--prompt-file", str(pr), "--evidence", *evidence, "--report", str(rep),
                                         "--agent-id", agent_id, "--agent-type", "verifier", "--model", "host-model-x", "--started", _iso(started)]))
                recorded = ledger.main(["record-seat", "--run", str(rd), "--artifact", out["artifact"]]) == 0 and recorded

            def pair(kind: str, stage: str) -> None:
                nonlocal recorded
                sent_inventory = (Path(inventory(P(["inventory", "--cwd", str(proj), "--run", str(rd)]))["inventory_file"])
                                  if kind == "drift" else None)
                evidence = [str(g)] + ([str(sent_inventory)] if sent_inventory else [])
                started = datetime.now(timezone.utc)
                host_seat(host_name, kind, f"agent-{stage}-{kind}-1", "a", stage, started, evidence)
                if second in ("claude-subagent", "codex-subagent", "agy-subagent"):
                    host_seat(second, kind, f"agent-{stage}-{kind}-1" if same_context else f"agent-{stage}-{kind}-2", "b", stage, started, evidence)
                    return
                did = f"web-{stage}-{kind}-0001"
                text = fence + "json\n" + json.dumps({"dispatch_id": did, "findings": []}) + "\n" + fence + f"\n另一席針對 {kind} 的不同結論 {stage}-{kind}-web。\n"
                h = hashlib.sha256(text.encode()).hexdigest()
                wrep = cdir / "web" / f"{did}.reply1.txt"
                wrep.write_text(text, encoding="utf-8")
                evidence_objects = [ledger._cas_capture(rd, Path(path), dispatch_id=did, parents=[ledger._ledger(rd)[0]["event_id"]])
                                    for path in evidence]
                ledger._cas_write_packet(rd, did, evidence_objects)
                digests = {obj["object_path"]: obj["sha256"] for obj in evidence_objects}
                request = cdir / "web" / f"{did}.request.md"
                request.write_text("這是一份盲審工作單。\n", encoding="utf-8")
                request_sha = ledger._sha(request)
                transport_objects = [ledger._cas_capture_bytes(rd, request.read_bytes(),
                    source_path=f"transport://{second}/{did}/request", display_name=request.name,
                    dispatch_id=did, parents=[ledger._ledger(rd)[0]["event_id"]])]
                transport_objects.extend(ledger._cas_capture(rd, Path(obj["object_path"]), dispatch_id=did,
                    parents=[ledger._ledger(rd)[0]["event_id"]]) for obj in evidence_objects)
                command = "drift_hunt" if kind == "drift" else kind
                now_s = _iso(datetime.now(timezone.utc))
                if second == "chatgpt-web":
                    (cdir / "web" / f"{did}.json").write_text(json.dumps({"replies": [{"reply_id": f"rp-{stage}-{kind}", "sha256": h}], "input_digests": digests, "request_sha256": request_sha,
                        "transport_evidence_objects": transport_objects}), encoding="utf-8")
                    st = {"request": {"command": command, "change": "c", "round": 1, "dispatch_id": did}, "started": now_s, "expected_phase": "independent",
                          "research_run": str(rd),
                          "conv_url": f"https://chatgpt.com/c/{stage}-{kind}", "row_n": 0, "session": "s", "policy_sha": dg, "policy_run_id": "rp",
                          "request_sha256": request_sha, "transport_evidence_objects": transport_objects}
                    row = chatgpt_seat._build_rows(st, reply_id=f"rp-{stage}-{kind}", status="ok", exit=0, elapsed_s=1.0, outcome="COMPLETE",
                                                   reviewer=chatgpt_seat._log_reviewer(st, {"reviewer": {"model": "GPT-6.2"}}))[0]
                    arm = "chatgpt"
                else:
                    (cdir / "web" / f"{did}.json").write_text(json.dumps({"reply_hashes": [{"sha256": h}], "input_digests": digests,
                                                                         "request_sha256": request_sha, "policy_sha": dg,
                                                                         "transport_evidence_objects": transport_objects}), encoding="utf-8")
                    row = {"event_id": uuid.uuid4().hex, "ts": now_s, "started": now_s, "finished_at": now_s, "arm": "gemini_web", "source": "gemini-web",
                           "command": command, "dispatch_id": did, "reply_id": h[:16], "status": "ok", "outcome": "COMPLETE", "policy_run_id": "rp",
                           "reviewer": {"host": "google-gemini-web", "model": "Hydrogen", "model_family": "gemini", "context_id": f"taskspace:1/p1/conversation:{stage}-{kind}"}}
                    row["completion_authorization"] = _completion_authorization(
                        proj, ledger._ledger(rd)[0], second, kind, ledger._ts(now_s))
                    arm = "gemini_web"
                with (cdir / f"log.{arm}.jsonl").open("a", encoding="utf-8", newline="\n") as f:
                    f.write(json.dumps(row) + "\n")
                _reserve_dispatch(rd, ledger._ledger(rd)[0], did,
                                  _reservation_packet({obj["source_path"]: obj["sha256"] for obj in evidence_objects},
                                                      evidence_objects, transport_objects, request_sha))
                args_web = P(["from-log", "--cwd", str(proj), "--run", str(rd), "--profile", second, "--dispatch-id", did, "--kind", kind, "--stage", stage,
                              "--report", str(wrep), "--evidence", evidence_objects[0]["object_path"]])
                if sent_inventory and stage == "design":
                    state_path = cdir / "web" / f"{did}.json"
                    original = state_path.read_bytes()
                    missing_metadata = json.loads(original)
                    del missing_metadata["input_digests"][evidence_objects[1]["object_path"]]
                    state_path.write_text(json.dumps(missing_metadata), encoding="utf-8")
                    try:
                        from_log(args_web)
                    except SystemExit as exc:
                        assert "CAS packet" in str(exc) or "唯一機械清單" in str(exc)
                    else:
                        raise AssertionError("舊 Web 入口沒送清單不能換成新直接席位憑據")
                    finally:
                        state_path.write_bytes(original)
                wout = from_log(args_web)
                if sent_inventory:
                    bound = json.loads(Path(wout["artifact"]).read_text(encoding="utf-8"))["evidence_manifest"]
                    assert bound[str(sent_inventory)] == evidence_objects[1]["sha256"], "回程須將實際送出的清單綁入證據，即使呼叫者沒重複列出"
                recorded = ledger.main(["record-seat", "--run", str(rd), "--artifact", wout["artifact"]]) == 0 and recorded

            for kind in ("muse", "review", "drift"):
                pair(kind, "design")
            info: dict = {}
            blockers = ledger._v2_first_freeze_blockers(rd, ledger._ledger(rd), datetime.now(timezone.utc), info)
            if not full:
                return blockers, info, recorded
            # 完整生命週期（模擬）：freeze → 第二關結論 review → 第三關收尾 drift → final-check → check PASS
            assert ledger.main(["freeze", "--run", str(rd), "--label", "life", str(g)]) == 0, "第一關齊備後 freeze 必須成功"
            from unittest.mock import patch
            later = _iso(datetime.now(timezone.utc) + timedelta(hours=49))
            for stage, kind, owner in (("conclusion", "review", "direct_seat"),
                                       ("close", "drift", "direct_seat"),
                                       ("final-check", None, "check_goal_ledger")):
                with patch.object(ledger, "_now", return_value=later):
                    gaps = ledger.gap_plan(rd, proj)["stage_gaps"]
                gap = next(row for row in gaps if row["stage"] == stage)
                assert gap["legal_owner"] == owner, f"等候 49 小時後診斷應與實際執行一致：{gap}"
                if kind:
                    pair(kind, stage)
            final_rep, deliv = proj / "final-report.md", proj / "deliverable.md"
            final_rep.write_text("終驗報告"+chr(10), encoding="utf-8")
            deliv.write_text("交付物"+chr(10), encoding="utf-8")
            (rd / "dispositions.md").write_text("逐條回覆表"+chr(10), encoding="utf-8")
            disp = proj / "dispositions.json"
            disp.write_text("{}", encoding="utf-8")  # 全部新席沒有 finding，仍保留結構化、可核對的處置表。
            assert ledger.main(["final-check", "--run", str(rd), "--report", str(final_rep), "--final", str(deliv), "--finding-dispositions", str(disp)]) == 0
            ok_, out_ = ledger.check(rd, proj)
            return ([] if ok_ else [out_]), {k.split("｜", 1)[-1]: v for k, v in (ln.split("：", 1) for ln in out_.splitlines() if ln.startswith("席位多樣性｜"))}, recorded

    # 異質配置：宿主子代理＋Web 席 → 標「異質」
    for host_name, web_name in (("claude-subagent", "chatgpt-web"), ("claude-subagent", "gemini-web"),
                                ("codex-subagent", "gemini-web"), ("agy-subagent", "chatgpt-web")):
        blockers, info, rec_ok = scene(host_name, web_name)
        assert rec_ok and not blockers, f"{host_name}＋{web_name} 應通過第一關 freeze 前檢查：{blockers}"
        assert len(info) == 3 and all(v.startswith("異質 2 席") for v in info.values()), f"{host_name}＋{web_name} 應標異質：{info}"
    # 同源配置：不再是硬閘門，照放行但必須標「同源」，且家族要如實寫出（不得寫成異質）
    for host_name, second in (("codex-subagent", "chatgpt-web"), ("claude-subagent", "claude-subagent")):
        blockers, info, rec_ok = scene(host_name, second)
        assert rec_ok and not blockers, f"{host_name}＋{second}（同家族）應放行：{blockers}"
        assert len(info) == 3 and all(v.startswith("同源 2 席") for v in info.values()), f"同家族必須標同源，不得標異質：{info}"
    assert "claude×2" in scene("claude-subagent", "claude-subagent")[1]["第一關 muse"] and "openai×2" in scene("codex-subagent", "chatgpt-web")[1]["第一關 review"]
    # 完整生命週期（模擬，真實的 freeze／stage gate／final-check／check）：首選配置異質、同源配置照過並標示
    for host_name, second, expect in (("claude-subagent", "gemini-web", "異質"), ("claude-subagent", "chatgpt-web", "異質"), ("claude-subagent", "claude-subagent", "同源")):
        blockers, info, rec_ok = scene(host_name, second, full=True)
        assert rec_ok and not blockers, f"{host_name}＋{second} 完整生命週期應 LEDGER PASS：{blockers}"
        assert set(info) == {"第一關 muse", "第一關 review", "第一關 drift", "第二關 review", "第三關 drift-hunt"} and all(v.startswith(expect) for v in info.values()), info
    # 仍然硬擋的：同 context（兩席其實是同一個子代理）→ 第二席 record-seat 就被拒（重複派發／context）
    blockers, info, rec_ok = scene("claude-subagent", "claude-subagent", same_context=True)
    assert not rec_ok or blockers, f"同 context 的兩席不得計為獨立席位：{blockers} {info}"
    # 取代語意（R12-M01）：含未解 blocking finding 的席位被同 kind 之後的合格重審取代後，不再永久擋住整個 run；其他硬問題照擋
    lg = ledger
    td = Path(tempfile.mkdtemp(prefix="sle-sup-"))
    for n in ("x.md", "y.md", "z.md"):
        (td / n).write_text(n, encoding="utf-8")
    X, Y, Z, GONE = (str(td / n) for n in ("x.md", "y.md", "z.md", "gone.md"))  # gone.md 沒有建立＝已刪除的檔案

    def report_of(name, title):
        rp = td / f"{name}.json"
        rp.write_text(json.dumps({"dispatch_id": name, "findings": [{"id": "F1", "severity": "Major", "title": title}]}, ensure_ascii=False), encoding="utf-8")
        return str(rp)

    def seat_row(eid, seq, occurred, completed, man, report=None):
        return {"event_id": eid, "dispatch_id": eid, "kind": "review", "stage": "design", "event_seq": seq, "occurred_at": occurred,
                "completed_at": completed, "evidence_manifest": man, "report": report or report_of(eid, "x.md 的判準缺失敗門檻")}
    T0, T1, T2, T3 = ("2026-12-01T10:0%d:00+00:00" % i for i in (0, 5, 1, 4))
    LATE, LATE_END = "2026-12-01T10:30:00+00:00", "2026-12-01T10:40:00+00:00"
    # 封存路徑、原始檔名與同一批中立問題。只改版本不補席、只補席不改版本都不算解除。
    q = str(td / "neutral.muse.md")
    sha = "a" * 64
    ref = ".rsx/evidence/cas-v1/aa/" + sha
    obj = {"source_path": q, "sha256": sha, "object_path": (td / ref).as_posix(), "dispatch_id": "m"}
    finding = {"id": "CE-1", "severity": "Major", "title": "需處理混淆", "file": ref}
    rp = td / "m.json"
    rp.write_text(json.dumps({"dispatch_id": "m", "findings": [finding]}), encoding="utf-8")
    old = dict(seat_row("m", 1, T0, T1, {q: sha}, str(rp)), kind="muse", evidence_objects=[obj])
    new = dict(seat_row("n", 2, LATE, LATE_END, {q: "b"*64}), kind="muse")
    issue = ["m: 尚有未解除 blocking finding"]
    assert lg._finding_sources(old, finding) == [q]
    assert not lg._finding_sources(dict(old, dispatch_id="other"), finding)
    other = str(td / "other" / "neutral.muse.md")
    twins = dict(old, evidence_manifest={q: sha, other: sha}, evidence_objects=[obj, dict(obj, source_path=other)])
    assert not lg._finding_sources(twins, finding)
    assert not lg._finding_sources(twins, {"file": "neutral.muse.md"})
    assert lg._muse_problem({}, {other: sha}, [old])
    assert lg._muse_problem({"initial_evidence_manifest": {q: sha}}, {q: sha}, [])
    assert not lg._muse_problem({}, new["evidence_manifest"], [old])
    assert not lg._drop_superseded(issue, [old, new], [new])
    for unchanged in ({q: sha}, {other: sha}):
        assert lg._drop_superseded(issue, [old], [dict(new, evidence_manifest=unchanged)]) == issue
    assert lg._drop_superseded(issue, [old], []) == issue
    blocked_row = seat_row("a", 2, T0, T1, {X: "h1"})
    probs_x = ["a: 報告原文含未解 blocking finding（gate 重解析）", "a: 重複報告 x", "c: 報告原文含未解 blocking finding"]
    kept = ["a: 重複報告 x", "c: 報告原文含未解 blocking finding"]
    same = seat_row("b", 5, LATE, LATE_END, {X: "h1", Y: "h"})
    assert lg._drop_superseded(probs_x, [blocked_row, same], [same]) == probs_x, "同一份內容（雜湊相同）的後席沒提到問題，只是意見不同，不能清除舊席的 blocker（R14-B01）"
    fixed = seat_row("b", 5, LATE, LATE_END, {X: "h2", Y: "h"})
    assert lg._drop_superseded(probs_x, [blocked_row, fixed], [fixed]) == kept, "完成後才派、涵蓋原檔、finding 點名的檔案已修正的合格重審才算取代；其他硬問題照擋"
    assert lg._drop_superseded(probs_x + ["a: evidence manifest 過期或檔案缺失 x.md"], [blocked_row, fixed], [fixed]) == kept, "被取代席位看過的檔案後來被修正（manifest 過期）也不再永久阻擋（R14-B02）"
    assert lg._drop_superseded(probs_x, [blocked_row, fixed], []) == probs_x, "沒有後續合格重審時全部保留"
    two = seat_row("a2", 3, T0, T1, {X: "h1", Y: "h1"})  # finding 只點名 x.md
    other_only = seat_row("b2", 6, LATE, LATE_END, {X: "h1", Y: "h2"})
    assert lg._drop_superseded(probs_x, [two, other_only], [other_only]) == probs_x, "只改了 finding 沒點名的檔案，不等於 finding 已修（R15-B1）"
    gone_blocked = seat_row("g", 4, T0, T1, {GONE: "h1", Y: "h"}, report_of("g", "gone.md 整個模組有除以零"))
    after_delete = seat_row("g2", 7, LATE, LATE_END, {Y: "h"})
    assert lg._drop_superseded(["g: 尚有未解除 blocking finding"], [gone_blocked, after_delete], [after_delete]) == [], "以刪檔修正：已刪除的檔案不必被後席涵蓋，視為已修正（R15-Codex-B2）"
    uncited = seat_row("u", 8, T0, T1, {X: "h1"}, report_of("u", "判準缺失敗門檻（沒點名任何檔案）"))
    assert lg._drop_superseded(["u: 尚有未解除 blocking finding"], [uncited, fixed], [fixed]) == ["u: 尚有未解除 blocking finding"], "finding 沒點名任何檔案＝無法連結修正，不取代"
    unparse = ["a: gate 無法從報告原文確認 finding 狀態（報告找不到結構化 findings：無法確認有無 blocking finding）"]
    assert lg._drop_superseded(unparse, [blocked_row, fixed], [fixed]) == unparse, "報告解析不了是結構失敗，不是已解的 finding，不得被重審清掉（R15-B2）"
    parallel = seat_row("p", 9, T2, T3, {X: "h2"})  # 與被擋席並行（開始在它完成之前）
    assert lg._drop_superseded(probs_x, [blocked_row, parallel], [parallel]) == probs_x, "與被擋席並行的盲審不是重審，不能清掉它的 blocker（R13-B1）"
    narrow = seat_row("n", 10, LATE, LATE_END, {Z: "h"})  # 完成後才派，但證據清單沒涵蓋仍存在的 x.md
    assert lg._drop_superseded(probs_x, [blocked_row, narrow], [narrow]) == probs_x, "證據清單沒涵蓋原檔的席位不能取代它"
    # R16：取代規則的反例（全刪光、逐條 finding、檔名邊界、只清兩種已知的 finding 問題）
    all_gone = seat_row("ag", 11, T0, T1, {GONE: "h1"}, report_of("ag", "gone.md 整個模組有除以零"))
    unrelated_seat = seat_row("ur", 12, LATE, LATE_END, {Z: "h"})
    assert lg._drop_superseded(["ag: 尚有未解除 blocking finding"], [all_gone, unrelated_seat], [unrelated_seat]) == ["ag: 尚有未解除 blocking finding"],         "被擋席看過的檔案全被刪光時，任何無關席位都不能清帳（R16-B1）"
    two_f = td / "two.json"
    two_f.write_text(json.dumps({"dispatch_id": "tf", "findings": [
        {"id": "F1", "severity": "Major", "title": "x.md 缺門檻"}, {"id": "F2", "severity": "Critical", "title": "整體預登記流程不可複現"}]}, ensure_ascii=False), encoding="utf-8")
    seat_tf = seat_row("tf", 13, T0, T1, {X: "h1", Y: "h1"}, str(two_f))
    assert lg._drop_superseded(["tf: 尚有未解除 blocking finding"], [seat_tf, fixed], [fixed]) == ["tf: 尚有未解除 blocking finding"],         "一席有兩條 blocking finding、只有一條點名檔案：另一條無法連結修正，整席不取代（R16-B2）"
    idx = td / "index.md"
    idx.write_text("i", encoding="utf-8")
    seat_ix = seat_row("ix", 14, T0, T1, {X: "h1", str(idx): "h1"}, report_of("ix", "index.md 的索引缺項"))
    fixed_x_only = seat_row("v3", 15, LATE, LATE_END, {X: "h2", str(idx): "h1"})
    assert lg._drop_superseded(["ix: 尚有未解除 blocking finding"], [seat_ix, fixed_x_only], [fixed_x_only]) == ["ix: 尚有未解除 blocking finding"],         "finding 只點名 index.md 時，x.md 不得因為子字串而被當成點名檔案（R16-Major）"
    fake_msg = ["a: severity 格式錯誤（finding 寫「blocking finding 尚未解決」未解）"]
    assert lg._drop_superseded(fake_msg, [blocked_row, fixed], [fixed]) == fake_msg, "只清兩種已知的 finding 問題，不看訊息裡剛好有沒有關鍵字（R16-Major）"
    # 乾淨席位的證據被合法修正（審查通過後發現筆誤→修檔→重審）：舊席的「證據清單過期」要能被重審清掉，不能讓 run 走進死路
    clean_rep = td / "clean.json"
    clean_rep.write_text(json.dumps({"dispatch_id": "cl", "findings": []}), encoding="utf-8")
    clean_old = seat_row("cl", 1, T0, T1, {X: "h1"}, str(clean_rep))
    stale = ["cl: evidence manifest 過期或檔案缺失 x.md", "cl: 重複報告 zz"]
    assert lg._drop_superseded(stale, [clean_old, fixed], [fixed]) == ["cl: 重複報告 zz"], "乾淨席位被修正後的重審取代：只清過期，其他硬問題照擋"
    assert lg._drop_superseded(stale, [clean_old, parallel], [parallel]) == stale, "並行席位不是重審"
    assert lg._drop_superseded(stale, [clean_old, narrow], [narrow]) == stale, "沒涵蓋它看過的檔案不算重審"
    old_full = dict(clean_old, evidence_manifest={X: "h1", Y: lg._sha(Path(Y))})
    delta = dict(fixed, evidence_manifest={X: "h2"})
    assert lg._drop_superseded(stale, [old_full, delta], [delta]) == ["cl: 重複報告 zz"], "乾淨舊席仍可沿用雜湊未變的原件"
    changed = dict(old_full, evidence_manifest={X: "h1", Y: "h-old"})
    assert lg._drop_superseded(stale, [changed, delta], [delta]) == stale, "差分漏掉另一個改動就不能清過期"
    # R16：短內容也要判曝光（正規化後 ≥60 字且不全是指令範例）
    for label, body_obj in (("短句結論", {"verdict": "判準缺少失敗門檻，目前不能認定成功，需補上拒絕條件後再送審", "findings": []}),
                            ("數字矩陣", {"verdict": "fail", "matrix": [[1, 2, 3], [4, 5, 6], [7, 8, 9]], "score": None, "findings": []})):
        pr = td / f"prior-{label}.md"
        pr.write_text(json.dumps(body_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        assert _exposed_in_text([{"event": "direct-seat", "report": str(pr)}], json.dumps(body_obj, ensure_ascii=False, separators=(",", ":"))), f"{label}整份複製必須判曝光（R16-B3）"
    # R16：Drift 指令也要求 file；驗證未完成宣告的 Markdown 與 PAUSED／NEED_EVIDENCE 變體
    assert "file 欄位" in FINDINGS_INSTRUCTION_DRIFT and "file 欄位" in FINDINGS_INSTRUCTION
    for claim in ("**驗證不完整**", "> 結論：**無法完成驗證**", "| status | PAUSE |", "驗證狀態：未完成", "status: PAUSED", "status: NEED_EVIDENCE",
                  json.dumps({"status": "NEED_EVIDENCE", "findings": []})):
        assert _incomplete(claim), f"驗證未完成的宣告必須被擋：{claim!r}"
    assert not _incomplete("status: COMPLETE" + chr(10) + "本輪已完整驗證。"), "COMPLETE 不是未完成"
    # R16-實測：GPT 回程照協議回顯附件清單（name／sha256／bytes），請求檔也列同一份，不得判成曝光
    att = {"attachment_verification": [{"name": "drift-inventory-5cac09d817ef40b694f3b78d160788fe.jsonl", "sha256": "ab" * 32, "bytes": 1234, "ok": True}], "findings": []}
    pa = td / "prior-att.md"
    pa.write_text(json.dumps(att, indent=2), encoding="utf-8")
    assert not _exposed_in_text([{"event": "direct-seat", "report": str(pa)}], json.dumps(att, indent=2) + chr(10) + "請審查附件。"), "附件清單的協議回顯不是他席內容"
    # R15：曝光比對的元資料略過只套在短值；物件比對去掉元資料後比實質內容
    long_conclusion = "前席的獨立結論：判準缺少失敗門檻，這份研究目前不能認定成功，請補上明確拒絕條件後再做正式審查。"
    pj = td / "prior.md"
    pj.write_text(json.dumps({"status": long_conclusion, "dispatch_id": "old", "head_sha": "a" * 40, "findings": []}, ensure_ascii=False, indent=2), encoding="utf-8")
    led_pj = [{"event": "direct-seat", "report": str(pj)}]
    repack = json.dumps({"status": long_conclusion, "dispatch_id": "new", "head_sha": "b" * 40, "findings": []}, ensure_ascii=False, separators=(",", ":"))
    assert _exposed_in_text(led_pj, repack), "長結論放在 status 欄、只換 dispatch_id／head_sha 並壓成單行＝完整複製，必須判曝光（R15-B3／Codex-B4）"
    pm = td / "prior-meta.md"
    pm.write_text(json.dumps({"status": "COMPLETE", "score": 9, "findings": [], "contracts_read": ["A", "B"]}, indent=2), encoding="utf-8")
    assert not _exposed_in_text([{"event": "direct-seat", "report": str(pm)}], json.dumps({"status": "COMPLETE", "score": 9, "findings": [], "contracts_read": ["A", "B"]}, indent=2)), \
        "實質內容不足 40 字的共同骨架（每行都很短）不得判曝光（R15-Codex-B4）"
    sha_only = td / "prior-sha.md"
    sha_only.write_text(json.dumps({"head_sha": "c" * 40, "findings": []}, indent=2), encoding="utf-8")
    assert not _exposed_in_text([{"event": "direct-seat", "report": str(sha_only)}], json.dumps({"head_sha": "c" * 40, "findings": []}, indent=2)), "只共用 head_sha 不算曝光"
    ex = FINDINGS_INSTRUCTION_DRIFT.split("內容為 ", 1)[1].split("；", 1)[0]
    assert ex.startswith("{"), ex
    # R15：incomplete 宣告的中文與 PAUSE 格式
    for claim in ("狀態：驗證不完整", "結論：無法完成驗證", "**status:** incomplete-verification", "驗證不完整：無法讀取 repo，本輪無發現",
                  "status: PAUSE" + chr(10) + "pause_reason: incomplete-verification", json.dumps({"status": "PAUSE", "findings": []})):
        assert _incomplete(claim), f"驗證未完成的宣告必須被擋：{claim!r}"
    assert not _incomplete("本輪檢查無法完成驗證碼欄位的 UI 測試，但全部契約條款已讀完。") and not _incomplete("驗證不完整性測試已通過。"), "一般文句不誤擋"
    # Drift 原生格式（R12-D03）：沒有 severity，用 scope／verification
    drift_ok = {"findings": [{"id": "D1", "type": "contract", "scope": "unrelated", "title": "t", "verification": "真"},
                             {"id": "D2", "type": "literal", "scope": "current-change", "title": "t", "verification": "假：查無此事"}]}
    assert _blocking(parse_findings(json.dumps(drift_ok))) == [], "unrelated 與查證為假的 drift finding 不擋"
    drift_bad = {"findings": [{"id": "D3", "type": "contract", "scope": "current-change", "title": "t", "verification": "真：證據"},
                              {"id": "D4", "type": "contract", "scope": "unknown", "title": "t"}]}
    assert len(_blocking(parse_findings(json.dumps(drift_bad)))) == 1, "current-change 且查證不是假的 drift finding 要擋；unknown 依主規格 drift-hunt 不阻擋"
    # R13-school-B1：有 id 的本派發區塊＋沒 id 卻帶 findings 的區塊 → 不可靜默丟掉後者（可能含 Critical），整個拒絕
    f3 = chr(96) * 3
    mixed = (f3 + "json" + chr(10) + json.dumps({"dispatch_id": "mine", "findings": []}) + chr(10) + f3 + chr(10)
             + f3 + "json" + chr(10) + json.dumps({"findings": [{"severity": "Critical", "title": "藏起來的"}]}) + chr(10) + f3)
    try:
        parse_findings(mixed, "mine")
        raise AssertionError("無 id 卻帶 findings 的區塊不得被靜默丟棄")
    except SystemExit:
        pass
    try:  # drift finding 要有實質欄位，只有合法 scope 不夠
        parse_findings(json.dumps({"findings": [{"scope": "unrelated"}]}))
        raise AssertionError("只有 scope 沒有實質欄位的 drift finding 必須拒絕")
    except SystemExit:
        pass
    # R13-B3：pretty-printed JSON 報告整份被複製也要算曝光（JSON 內容行不能整批跳過）
    jr = Path(tempfile.mkdtemp(prefix="sle-jr-")) / "json-report.md"
    jr.write_text(json.dumps({"report_markdown": "前席的獨立結論：判準缺少失敗門檻，這份研究目前不能認定成功，請補上明確拒絕條件後再做正式審查。",
                              "findings": []}, ensure_ascii=False, indent=2) + chr(10), encoding="utf-8")
    assert _exposed_in_text([{"event": "direct-seat", "report": str(jr)}], jr.read_text(encoding="utf-8")), "整份 JSON 報告被複製必須算曝光"
    assert not _exposed_in_text([{"event": "direct-seat", "report": str(jr)}], json.dumps({"findings": []}, indent=2)), "共同的 JSON 骨架不算曝光"
    # R14-B1：協定要求兩席共同回顯的元資料（head_sha、dispatch_id…）不算內容，不得誤判曝光
    meta_rep = Path(tempfile.mkdtemp(prefix="sle-meta-")) / "meta-report.md"
    meta_rep.write_text(chr(10).join(['{', '  "dispatch_id": "adaptive-ship-gpt-r14-20261201",',
                                      '  "head_sha": "0fbae064d60685bd68fc8c4848585e9f6b36848d",',
                                      '  "target_repo": "C:/sle-adaptive-council",', '  "findings": []', '}', ""]), encoding="utf-8")
    assert not _exposed_in_text([{"event": "direct-seat", "report": str(meta_rep)}], meta_rep.read_text(encoding="utf-8").replace('"findings": []', '"findings": [{"severity": "Minor"}]')), \
        "只共用 dispatch_id／head_sha／target_repo 這類協定回顯欄位不算曝光"
    # R14-B2：同一份 JSON 報告換縮排／單行／拆行輸出，解析後相同＝曝光
    obj = {"report_markdown": "前席的獨立結論：判準缺少失敗門檻，這份研究目前不能認定成功，請補上明確拒絕條件後再做正式審查。", "findings": []}
    assert _exposed_in_text([{"event": "direct-seat", "report": str(jr)}], json.dumps(obj, ensure_ascii=False)), "同一物件單行輸出必須算曝光"
    assert _exposed_in_text([{"event": "direct-seat", "report": str(jr)}], json.dumps(obj, ensure_ascii=False, indent=4)), "同一物件換縮排必須算曝光"
    # R14-B3：只有「狀態宣告位置」的 incomplete-verification 才算；普通文句討論它不誤擋
    assert _incomplete("status: incomplete-verification") and _incomplete(chr(10).join(["# 報告", "incomplete-verification：未能讀檔"]))
    assert _incomplete(json.dumps({"status": "incomplete-verification", "findings": []}))
    assert not _incomplete("已完整驗證；incomplete-verification 分支在上一輪已修，這輪無此狀況。"), "一般文句提到不算宣告"
    assert not _incomplete("本輪檢查無法完成驗證碼欄位的 UI 測試，但全部契約條款已讀完。"), "「無法完成驗證」的一般用法不算"
    # R14-M1：drift 實質欄位必須是非空字串（null／空字串不算）
    for hollow in ({"scope": "unrelated", "title": None}, {"scope": "unrelated", "title": "  "}, {"scope": "unrelated", "file": []}):
        try:
            parse_findings(json.dumps({"findings": [hollow]}))
            raise AssertionError(f"空殼 drift finding 必須拒絕：{hollow}")
        except SystemExit:
            pass
    # R14-minor：「假設…」不是查證為假；只有「假：」才算
    assert len(_blocking(parse_findings(json.dumps({"findings": [{"id": "D9", "type": "contract", "scope": "current-change", "title": "t", "verification": "假設成立時會壞"}]})))) == 1, \
        "查證寫「假設…」不是查證為假，仍要擋"
    # R13-B3（from-log）：派發時送出的輸入檔，派發後被改寫就無法證明當時沒曝光 → 整席拒絕（實際檢查在 from_log；這裡驗雜湊比對用的 helper 行為）
    assert ledger._diversity([]) == "無合格席位", "零席位不印「同源 0 席（）」"
    try:
        parse_findings(json.dumps({"findings": [{"id": "D5", "scope": "elsewhere", "title": "t"}]}))
        raise AssertionError("scope 不在枚舉內必須拒絕")
    except SystemExit:
        pass
    # 宿主子代理的取證弱於外部進程：artifact 必須如實標 host-reported；agent id／model 占位值拒絕
    with tempfile.TemporaryDirectory(prefix="sle-host-") as td3:
        proj = Path(td3) / "project"
        (proj / ".rsx" / "run" / "council" / "direct-seat").mkdir(parents=True)
        g = proj / "c.md"
        g.write_text("x\n", encoding="utf-8")
        dg = sle_policy.lock(proj, "rh")["sha"]
        ad = admit(P(["admit", "--cwd", str(proj), "--run-id", "rh", "--policy-digest", dg, "--profile", "claude-subagent"]), probe=lambda n: (True, "x"))
        rd = proj / ".rsx" / "run" / "goal-v2"
        assert ledger.main(["start", "--run", str(rd), "--ledger-schema", "v2", "--run-id", "rh", "--project-id", str(proj.resolve()),
                            "--contract-floor-digest", hashlib.sha256(b"f").hexdigest(), "--policy-digest", dg,
                            "--initial-evidence", str(g), "--admission-artifact", ad["admission"]]) == 0
        pr = proj / "p.md"
        pr.write_text("審查\n", encoding="utf-8")
        rep = proj / "r.md"
        sent_at = _iso(datetime.now(timezone.utc))
        rep.write_text("結論\n" + fence + "json\n" + json.dumps({"findings": []}) + "\n" + fence + "\n", encoding="utf-8")
        finished = datetime.now(timezone.utc).timestamp()
        os.utime(rep, (finished, finished))
        host_id = _host_dispatch_id("claude-subagent", "review", "design", "a1")
        host_preflight = preflight(P(["preflight", "--cwd", str(proj), "--run", str(rd), "--profile", "claude-subagent", "--kind", "review",
                                      "--stage", "design", "--prompt-file", str(pr), "--dispatch-id", host_id, "--evidence", str(g)]))
        assert host_preflight["reservation"]["state"] == "send_uncertain", "交給宿主前持久認領，重入不得再次取得外送權"
        host_packet = _reservation_packet(host_preflight["evidence_manifest"], host_preflight["evidence_objects"])
        try:
            _reserve_dispatch(rd, ledger._ledger(rd)[0], host_id, host_packet)
            raise AssertionError("同一份輸入也不能重複取得宿主送出權")
        except ValueError as exc:
            assert "already settled" in str(exc)
        try:
            _reserve_dispatch(rd, ledger._ledger(rd)[0], host_id,
                              _reservation_packet({str(g): "0" * 64}, []))
            raise AssertionError("同 dispatch_id 不得改綁另一份 evidence packet")
        except ValueError as exc:
            assert "different inputs" in str(exc)
        probe_failed_id = host_id + "-probe-failed"
        try:
            preflight(P(["preflight", "--cwd", str(proj), "--run", str(rd), "--profile", "claude-subagent", "--kind", "review",
                         "--stage", "design", "--prompt-file", str(pr), "--dispatch-id", probe_failed_id, "--evidence", str(g)]),
                      probe=lambda _: (False, "probe failed"))
            raise AssertionError("provider probe failure must stop before reservation")
        except SystemExit as exc:
            assert "probe failed" in str(exc)
        with ledger._ledger_lock(rd) as authority:
            assert probe_failed_id not in authority.get("reservations", {}), "probe fail cannot leave a dispatch reservation"
        base_args = ["from-host-agent", "--cwd", str(proj), "--run", str(rd), "--profile", "claude-subagent", "--kind", "review",
                     "--dispatch-id", host_id, "--prompt-file", str(pr), "--evidence", str(g), "--report", str(rep), "--started", sent_at, "--agent-type", "verifier"]
        ok_result = from_host_agent(P([*base_args, "--agent-id", "a1", "--model", "claude-x"]))
        ok_art = json.loads(Path(ok_result["artifact"]).read_text(encoding="utf-8"))
        assert ok_art["notes"]["model_id_basis"] == "host-reported" and "可信度低於" in ok_art["notes"]["attestation"], "宿主子代理必須如實標 host-reported"
        with ledger._ledger_lock(rd) as authority:
            assert authority["reservations"][host_id]["state"] == "send_uncertain", "外部呼叫回程尚未入帳時必須保留不確定狀態"
        assert ledger.main(["record-seat", "--run", str(rd), "--artifact", ok_result["artifact"]]) == 0
        with ledger._ledger_lock(rd) as authority:
            assert authority["reservations"][host_id]["state"] == "recorded", "只有 record-seat append 後才能結算 recorded"
        for bad_id, bad_model in (("a2", "TBD"), ("  ", "claude-x"), ("a3", "N/A")):
            try:
                from_host_agent(P([*base_args, "--agent-id", bad_id, "--model", bad_model]))
                raise AssertionError(f"agent id／model 占位必須拒絕：{bad_id!r} {bad_model!r}")
            except SystemExit:
                pass
        # R13-school-B2：報告自稱 incomplete-verification 不能登記成零 finding 的合格席
        inc = proj / "inc.md"
        sent_at = _iso(datetime.now(timezone.utc))
        inc.write_text("incomplete-verification：沒讀到證據" + chr(10) + fence + "json" + chr(10) + json.dumps({"findings": []}) + chr(10) + fence + chr(10), encoding="utf-8")
        inc_id = _host_dispatch_id("claude-subagent", "review", "design", "inc-1")
        preflight(P(["preflight", "--cwd", str(proj), "--run", str(rd), "--profile", "claude-subagent", "--kind", "review",
                     "--stage", "design", "--prompt-file", str(pr), "--dispatch-id", inc_id, "--evidence", str(g)]))
        try:
            from_host_agent(P(["from-host-agent", "--cwd", str(proj), "--run", str(rd), "--profile", "claude-subagent", "--kind", "review",
                               "--dispatch-id", inc_id, "--prompt-file", str(pr), "--evidence", str(g), "--report", str(inc), "--agent-id", "inc-1", "--agent-type", "verifier", "--model", "claude-x",
                               "--started", sent_at]))
            raise AssertionError("incomplete-verification 的報告必須拒絕")
        except SystemExit:
            pass
        rep.write_text("沒有 findings 的報告", encoding="utf-8")
        try:
            from_host_agent(P([*base_args, "--agent-id", "a4", "--model", "claude-x"]))
            raise AssertionError("沒有結構化 findings 的宿主子代理報告必須拒絕")
        except SystemExit:
            pass
        # 有效身分配不存在的 run，必須在讀帳前被型別關拒絕。
        import kb_index
        missing_run = rd.with_name("missing-run")
        assert not missing_run.exists()
        assert kb_index.WORK_AGENTS.isdisjoint(_SILENT_WORK_AGENTS)
        for bad_type in (" Fork ", "", "  ", "Scout", *kb_index.WORK_AGENTS, "sle:prior-art", " SLE:falsifier ",
                         " SLE-Knowledge ", " WoRkEr ", "explorer", "security-executor", "security-executor-terra"):
            try:
                from_host_agent(P([*base_args, "--run", str(missing_run), "--agent-type", bad_type, "--agent-id", "a5", "--model", "claude-x"]))
                raise AssertionError(f"--agent-type {bad_type!r} 必須拒絕")
            except SystemExit as exc:
                assert "全新 context" in str(exc), exc
        assert ok_art["notes"]["agent_type"] == "verifier", "型別要記進 artifact notes"
        for reported in ("my-worker", "general-purpose"):
            try:
                from_host_agent(P([*base_args, "--agent-type", reported, "--agent-id", "", "--model", "claude-x"]))
                raise AssertionError("自報型別不能跳過身分檢查")
            except SystemExit as exc:
                assert "agent id" in str(exc), exc
        # 輪數登記回歸：報告缺 findings JSON 被拒，有效次數不變；通過驗證才登記
        h0 = _effective_rounds(proj)
        with _real_gate():
            for _ in range(3):
                try:
                    from_host_agent(P([*base_args, "--agent-id", "a4", "--model", "claude-x"]))
                    raise AssertionError("沒有結構化 findings 的宿主子代理報告必須拒絕")
                except SystemExit:
                    pass
            assert _effective_rounds(proj) == h0, "from-host-agent 報告被拒後有效次數不得增加"
            ok_id = _host_dispatch_id("claude-subagent", "review", "design", "a6")
            rep.write_text("另一席獨立結論：這句話夠長且和前面所有席位完全不同，編號 void-host-a6。\n" + fence + "json\n"
                           + json.dumps({"findings": []}) + "\n" + fence + "\n", encoding="utf-8")
            os.utime(rep, (datetime.now(timezone.utc).timestamp(),) * 2)
            preflight(P(["preflight", "--cwd", str(proj), "--run", str(rd), "--profile", "claude-subagent", "--kind", "review",
                         "--stage", "design", "--prompt-file", str(pr), "--dispatch-id", ok_id, "--seat-index", "2", "--evidence", str(g)]))
            from_host_agent(P([*base_args[:base_args.index("--dispatch-id")], "--dispatch-id", ok_id, *base_args[base_args.index("--dispatch-id") + 2:],
                               "--agent-id", "a6", "--seat-index", "2", "--model", "claude-x"]))
            assert _effective_rounds(proj) == h0 + 1, "通過驗證的席位照常登記"
        ledger.begin_closing(rd)
        fenced_id = host_id + "-after-close"
        try:
            preflight(P(["preflight", "--cwd", str(proj), "--run", str(rd), "--profile", "claude-subagent", "--kind", "review",
                         "--stage", "design", "--prompt-file", str(pr), "--dispatch-id", fenced_id, "--evidence", str(g)]))
            raise AssertionError("CLOSING fence must reject a new host reservation")
        except OSError as exc:
            assert "fenced" in str(exc)
        with ledger._ledger_lock(rd, allow_closing=True) as authority:
            assert fenced_id not in authority.get("reservations", {}), "closure fence must prevent a new reservation"
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["--self-check"]:
        return _self_check()
    a = _parser().parse_args(argv)
    if a.cmd == "admit" and not a.host:
        raise SystemExit("新研究 admission 請指定 --host codex|claude|agy")
    commands = {"handoff": lambda x: ledger.handoff_dispatch(x.run, x.to_run, x.work_log, x.sha256),
                "admit": admit, "inventory": inventory, "preflight": preflight, "web-dispatch": web_dispatch,
                "run": run, "from-log": from_log, "from-host-agent": from_host_agent}
    if a.cmd not in commands:
        _parser().print_help()
        return 2
    try:
        result = commands[a.cmd](a)
    except (OSError, ValueError) as exc:
        print(f"{a.cmd} 失敗：{exc}", file=sys.stderr)
        return 2
    if a.cmd == "web-dispatch":
        return result
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    import council_shared
    council_shared.retired_entry_guard()
    sys.exit(main())
