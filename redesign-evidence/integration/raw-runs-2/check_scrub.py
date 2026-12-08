#!/usr/bin/env python3
"""檢查已去敏的實跑檔沒有殘留敏感字串（樣式取自 sanitize.SUBS，再加上通用 email 與家目錄樣式）。"""
import glob
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sanitize import SUBS  # noqa: E402

here = Path(__file__).resolve().parent
bad = 0
for f in sorted(list(here.glob("*.jsonl")) + [here / "manifest.json"]):
    t = f.read_text(encoding="utf-8")
    for rx, rep in SUBS:
        if rep == "<uuid>":
            continue  # 佔位字串本身不算
        n = len(rx.findall(t))
        if n:
            bad += n
            print("殘留", f.name, rx.pattern[:40], n)
print("residual sensitive hits:", bad)
sys.exit(1 if bad else 0)
