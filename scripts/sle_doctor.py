#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sle_doctor.py — 依 docs/dependencies.json 探測本機，印 JSON 報告。只讀、可重跑；不安裝、不登入。
退出碼：0＝核心齊全（含至少一個宿主）；1＝核心缺件。
用法：python scripts/sle_doctor.py [--self-check]"""
import json, shutil, sys, subprocess
from pathlib import Path

DEPS = Path(__file__).resolve().parent.parent / "docs" / "dependencies.json"


def probe(item: dict) -> dict:
    cmds = item.get("probe") or []
    if not cmds:
        return {"status": "manual", "detail": "無法用指令探測，需使用者確認"}
    if item["id"] == "python" and sys.version_info < tuple(int(x) for x in item.get("min", "0").split(".")):
        return {"status": "too_old", "version": sys.version.split()[0]}
    for c in cmds:
        path = shutil.which(c)
        if path:
            try:
                v = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=10).stdout.strip().splitlines()
            except (OSError, subprocess.SubprocessError):
                v = []
            return {"status": "ok", "path": path, "version": v[0] if v else None}
    return {"status": "missing"}


def report(deps: dict, prober=probe) -> dict:
    res = {i["id"]: {**{k: i[k] for k in ("tier", "affects") if k in i}, **prober(i)} for i in deps["items"]}
    hosts = [i["id"] for i in deps["items"] if i.get("anyof") == "host" and res[i["id"]]["status"] == "ok"]
    missing_core = [i["id"] for i in deps["items"] if i["tier"] == "core" and not i.get("anyof") and res[i["id"]]["status"] != "ok"]
    if not hosts:
        missing_core.append("host（claude／codex／agy 至少一個）")
    return {"core_ok": not missing_core, "missing_core": missing_core, "hosts": hosts, "items": res}


def self_check() -> int:
    deps = {"items": [{"id": "git", "tier": "core", "probe": ["x"]}, {"id": "host.a", "tier": "core", "anyof": "host", "probe": ["a"]},
                      {"id": "opt", "tier": "optional", "probe": ["o"]}]}
    r = report(deps, lambda i: {"status": "missing"})
    assert not r["core_ok"] and "git" in r["missing_core"] and any("host" in m for m in r["missing_core"]) and r["hosts"] == []
    r = report(deps, lambda i: {"status": "ok"} if i["id"] != "opt" else {"status": "missing"})
    assert r["core_ok"] and r["hosts"] == ["host.a"], "選配缺件不得擋核心"
    json.loads(DEPS.read_text(encoding="utf-8"))
    print("sle_doctor self-check OK")
    return 0


if __name__ == "__main__":
    if "--self-check" in sys.argv:
        sys.exit(self_check())
    r = report(json.loads(DEPS.read_text(encoding="utf-8")))
    print(json.dumps(r, ensure_ascii=False, indent=1))
    sys.exit(0 if r["core_ok"] else 1)
