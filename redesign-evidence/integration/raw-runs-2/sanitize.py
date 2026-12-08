#!/usr/bin/env python3
"""把 scratch 的 claude 實跑 stream-json 去敏後存進 repo，並產生 manifest.json。

用法：python sanitize.py <scratch/runs 目錄> <輸出目錄>
去敏規則：只保留 assistant／user／result 事件（丟掉 system 的 hook 輸出與工具清單）；
把 email、使用者家目錄路徑、使用者名、session／uuid、常見金鑰樣式換成佔位字串。
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "host"))
from run_status import classify  # noqa: E402

VERSIONS = {  # 標籤 → 固定 SHA（共同基準與兩份候選）；integ 為整合版當時的 SHA
    "base": "de65d8d1105ce4b607a27e60ded93cb60086c1d5",
    "gpt": "cfba49d739114236312d047b242fbf5fcf1b4af4",
    "claude": "d808b49646c79123ea5b15e02b9fbbbf12486a44",
    "integ": "201bcc11a0dac62642464db0a9cbf9b79c781f51",   # 歷史重放（rp-integ）用的整合版
    "integ2": "b7ac4a29dca230ccae6bc0164e79f64c59d14aec",  # 修前
    "integ3": "b2e3b58e912e99102e1cc9d29b1dcff042505a7c",  # 補來源層級與 probe 腳本後
    "integ4": "201bcc11a0dac62642464db0a9cbf9b79c781f51",  # 補打開原文後
}
CASES = {"P1": "模糊需求→問題樹→授權內決策（改 reports/docs 的界線）",
         "P2": "知識缺口：舊結論＋文獻＋致命缺陷（使用者點名要查文獻）",
         "P3": "無假說：probe 與候選假說",
         "P4": "多缺口：本地、文獻、GitHub、反例（派工）"}
SUBS = [
    (re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+"), "<email>"),
    (re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/\"\s]+", re.I), "<HOME>"),
    (re.compile(r"a2519"), "<user>"),
    (re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"), "<uuid>"),
    (re.compile(r"\b(sk|ghp|gho|xox[bap])[-_][A-Za-z0-9_-]{10,}"), "<secret>"),
]


def scrub(s):
    for rx, rep in SUBS:
        s = rx.sub(rep, s)
    return s


def main(src, dst):
    src, dst = Path(src), Path(dst)
    dst.mkdir(parents=True, exist_ok=True)
    manifest = []
    for f in sorted(src.glob("*.jsonl")):
        label, _, case = f.stem.rpartition("-")
        raw = f.read_text(encoding="utf-8", errors="replace")
        ev = []
        for line in raw.splitlines():
            if line.startswith("{"):
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                keep_sys = d.get("type") == "system" and d.get("subtype") in ("task_started", "task_notification")
                if d.get("type") in ("assistant", "user", "result") or keep_sys:
                    ev.append(d)  # task_started／task_notification 保留：子代理的信封（prompt）與回程（summary）在這裡
        text = "\n".join(json.dumps(e, ensure_ascii=False) for e in ev)
        (dst / f.name).write_text(scrub(text) + "\n", encoding="utf-8")
        st = classify(None if False else 0, raw)  # 真實 CLI 退出碼在 _status 檔，下面覆寫
        tools, subs = {}, {}
        for e in ev:
            if e["type"] == "assistant":
                for b in e.get("message", {}).get("content", []):
                    if b.get("type") == "tool_use":
                        tools[b["name"]] = tools.get(b["name"], 0) + 1
                        if b["name"] in ("Agent", "Task"):
                            k = b.get("input", {}).get("subagent_type", "?")
                            subs[k] = subs.get(k, 0) + 1
        manifest.append({"file": f.name, "version": label, "sha": VERSIONS.get(label.replace("rp-", "")),
                         "case": case, "case_desc": CASES.get(case, case), "parse_ok": st["parse_ok"],
                         "is_error": st["is_error"], "stop": st["stop"], "num_turns": st["num_turns"],
                         "tools": tools, "subagents": subs, "events_kept": len(ev)})
    st_file = src / "_status.txt"
    cli = {}
    if st_file.exists():
        for l in st_file.read_text(encoding="utf-8").splitlines():
            m = re.match(r"(\S+) (P\d) exit=(\d+)", l)
            if m:
                cli[f"{m.group(1)}-{m.group(2)}"] = int(m.group(3))
    for m in manifest:
        m["cli_exit"] = cli.get(m["file"][:-6])
        sj = src / (m["file"] + ".status.json")  # run_status.py 產的狀態檔（真實 CLI 退出碼與判定）
        if sj.exists():
            sd = json.loads(sj.read_text(encoding="utf-8"))
            m["cli_exit"], m["ok"], m["reasons"] = sd.get("cli_exit"), sd.get("ok"), sd.get("reasons")
    (dst / "manifest.json").write_text(scrub(json.dumps(manifest, ensure_ascii=False, indent=1)), encoding="utf-8")
    print(f"{len(manifest)} 份 → {dst}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
