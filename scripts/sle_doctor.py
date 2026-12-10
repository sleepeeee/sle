#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sle_doctor.py — 依 docs/dependencies.json 探測本機，印 JSON 報告。只讀、可重跑；不安裝、不登入。
退出碼：0＝核心齊全（含至少一個宿主）；1＝核心缺件。
用法：python scripts/sle_doctor.py [--self-check]"""
import json, shutil, sys, subprocess
from pathlib import Path

DEPS = Path(__file__).resolve().parent.parent / "docs" / "dependencies.json"


def _ver(t: str):
    import re
    m = re.search(r"(\d+)\.(\d+)", t or "")
    return (int(m[1]), int(m[2])) if m else None


def probe(item: dict, run=subprocess.run, which=shutil.which) -> dict:
    cmds = item.get("probe") or []
    if not cmds:
        return {"status": "manual", "detail": "無法用指令探測，需使用者確認"}
    for c in cmds:
        path = which(c)
        if not path:
            continue
        try:  # 找到不等於能用：真的跑一次 --version，非零或逾時都不算 ok
            r = run([path, *item.get("version_args", ["--version"])], capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError) as e:
            return {"status": "broken", "path": path, "detail": f"無法執行：{type(e).__name__}"}
        out = (r.stdout or r.stderr or "").strip().splitlines()
        if r.returncode != 0:
            return {"status": "broken", "path": path, "detail": f"--version 退出碼 {r.returncode}"}
        v = out[0] if out else None
        need = item.get("min")  # 最低版本驗的是 PATH 上的這支，不是跑 doctor 的這支
        if need and (_ver(v) is None or _ver(v) < tuple(int(x) for x in need.split("."))):
            return {"status": "too_old", "path": path, "version": v}
        return {"status": "ok", "path": path, "version": v}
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
    R = lambda rc, out="x 3.11.2": (lambda *a, **k: type("R", (), {"returncode": rc, "stdout": out, "stderr": ""})())
    W = lambda c: "C:/fake/" + c
    assert probe({"probe": ["x"]}, R(0), W)["status"] == "ok"
    assert probe({"probe": ["x"]}, R(127), W)["status"] == "broken", "非零退出不得判 ok"
    assert probe({"probe": ["x"]}, lambda *a, **k: (_ for _ in ()).throw(OSError("boom")), W)["status"] == "broken"
    assert probe({"probe": ["x"]}, R(0), lambda c: None)["status"] == "missing"
    assert probe({"probe": ["x"], "min": "3.11"}, R(0, "Python 3.10.4"), W)["status"] == "too_old"
    assert probe({"probe": ["x"], "min": "3.11"}, R(0, "Python 3.12.1"), W)["status"] == "ok"
    json.loads(DEPS.read_text(encoding="utf-8"))
    print("sle_doctor self-check OK")
    return 0


if __name__ == "__main__":
    if "--self-check" in sys.argv:
        sys.exit(self_check())
    r = report(json.loads(DEPS.read_text(encoding="utf-8")))
    print(json.dumps(r, ensure_ascii=False, indent=1))
    sys.exit(0 if r["core_ok"] else 1)
