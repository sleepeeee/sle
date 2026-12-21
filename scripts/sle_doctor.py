#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sle_doctor.py — 依 docs/dependencies.json 探測本機，印 JSON 報告。只讀、可重跑；不安裝、不登入。
退出碼：0＝核心齊全（含至少一個宿主）；1＝核心缺件。
用法：python scripts/sle_doctor.py [--self-check]"""
import json
import re
import os, shutil, sys, subprocess
from pathlib import Path

DEPS = Path(__file__).resolve().parent.parent / "docs" / "dependencies.json"


def _ver(t: str):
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


MANUAL_ACK = ("prompt-architect", "productivity-plugin")  # 只有這兩個無法探測的網頁外掛可由使用者口頭確認；Docs 要有網址、Ego 要探測得到


def report(deps: dict, prober=probe, history_doc_url: str = "", acknowledged=()) -> dict:
    res = {i["id"]: {**{k: i[k] for k in ("tier", "affects") if k in i}, **prober(i)} for i in deps["items"]}
    if "google-docs-history" in res:  # Docs 連動的實際證據是使用者已設定文件網址，不是任何執行檔
        good = bool(re.match(r"https://docs\.google\.com/document/d/[A-Za-z0-9_-]+(?:[/?#]|$)", history_doc_url))  # 只驗形狀；連得上與否是執行期的事
        res["google-docs-history"].update(status="ok" if good else "pending", detail="已設定 history.doc_url" if good else "尚未設定有效的 history.doc_url（需 https://docs.google.com/document/d/… 網址）")
    for k in acknowledged:  # 網頁版外掛這類無法探測的項目：使用者明說「已安裝」才算；拒絕或沒回答仍是未完成
        if k in MANUAL_ACK and k in res and res[k]["status"] in ("manual", "pending"):
            res[k].update(status="ok", detail="使用者已確認安裝")
    hosts = [i["id"] for i in deps["items"] if i.get("anyof") == "host" and res[i["id"]]["status"] == "ok"]
    missing_core = [i["id"] for i in deps["items"] if i["tier"] == "core" and not i.get("anyof") and res[i["id"]]["status"] != "ok"]
    if not hosts:
        missing_core.append("host（claude／codex／agy 至少一個）")
    # 完整安裝：核心之外，使用者決策列為「首次安裝必須」的項目；manual／pending 代表還要使用者確認，不能算完成
    incomplete_full = [i["id"] for i in deps["items"] if i.get("full_install") and res[i["id"]]["status"] != "ok"]
    return {"core_ok": not missing_core, "missing_core": missing_core, "hosts": hosts,
            "full_ok": not missing_core and not incomplete_full, "incomplete_full": incomplete_full,
            "incomplete_full_affects": {k: res[k].get("affects", "") for k in incomplete_full}, "items": res}


def _policy_bits() -> tuple:
    try:
        import sle_policy
        p = sle_policy.resolve(os.getcwd())["policy"]
        return p["history"]["doc_url"] or "", tuple(x for x in p["setup"]["acknowledged"] if isinstance(x, str))
    except Exception:  # noqa: BLE001  讀不到政策就當沒設定，不讓 doctor 掛掉
        return "", ()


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
    fd = {"items": [{"id": "git", "tier": "core", "probe": ["x"]}, {"id": "host.a", "tier": "core", "anyof": "host", "probe": ["a"]},
                    {"id": "ego-browser", "tier": "standard", "probe": ["e"], "full_install": True},
                    {"id": "google-docs-history", "tier": "standard", "probe": [], "full_install": True}]}
    GOOD = "https://docs.google.com/document/d/" + "x" * 30
    ok = lambda i: {"status": "ok"}
    r = report(fd, ok, "")
    assert r["core_ok"] and not r["full_ok"] and r["incomplete_full"] == ["google-docs-history"], "沒設 Docs 網址：核心可用但完整安裝未完成"
    assert not report(fd, ok, "https://docs.google.com/document/d/?usp=sharing")["full_ok"]
    assert report(fd, ok, GOOD + "/edit")["full_ok"]
    assert not report(fd, ok, "not-a-url")["full_ok"], "非網址不算已設定 Docs"
    assert not report(fd, ok, "", ["google-docs-history"])["full_ok"], "Docs 不能靠口頭確認蓋過沒網址"
    assert report(fd, ok, "https://docs.google.com/document/d/" + "x" * 30)["full_ok"]
    fd["items"].append({"id": "prompt-architect", "tier": "standard", "probe": [], "full_install": True})
    manual = lambda i: {"status": "manual"} if i["id"] == "prompt-architect" else {"status": "ok"}
    assert not report(fd, manual, GOOD)["full_ok"] and report(fd, manual, GOOD, ["prompt-architect"])["full_ok"], "網頁外掛要使用者明說已安裝才算完成"
    assert not report(fd, lambda i: {"status": "missing"} if i["id"] == "ego-browser" else {"status": "ok"}, GOOD)["full_ok"], "Ego 缺：完整安裝未完成，但 core_ok 不受影響"
    json.loads(DEPS.read_text(encoding="utf-8"))
    print("sle_doctor self-check OK")
    return 0


if __name__ == "__main__":
    if "--self-check" in sys.argv:
        sys.exit(self_check())
    r = report(json.loads(DEPS.read_text(encoding="utf-8")), probe, *_policy_bits())
    print(json.dumps(r, ensure_ascii=False, indent=1))
    sys.exit(0 if r["core_ok"] else 1)
