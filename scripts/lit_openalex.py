#!/usr/bin/env python3
"""OpenAlex 批次摘要補值（/sle:lit design D3；stdlib only、防 shell 轉義地獄）。

用法：
    python lit_openalex.py <doi> [<doi> ...]     # 批次補值、輸出 JSON 到 stdout
    python lit_openalex.py --selfcheck           # 內建自測（不打網路）

輸出 JSON：
    {"<doi>": {"status": "ok|no-abstract|not-found|transient-fail|skipped-circuit-break",
               "abstract": "<重建文字或空>"},
     ...,
     "_meta": {"circuit_broken": bool}}

行為契約（spec sle-lit / design D3）：
  - 3s timeout / 篇；HTTP 404 = not-found（該源真沒有）
  - HTTP 403/429/5xx、timeout、網路錯 = transient-fail
  - 連續 3 次 transient → 熔斷：剩餘 DOI 標 skipped-circuit-break、不再打 API
  - 消費端（lit.md 主代理）對 ok 以外的一切走「標題明顯無關才剔、其餘下載」統一過濾
"""
import json
import sys
import urllib.error
import urllib.parse
import urllib.request

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")  # Windows cp950 對摘要內學術符號會炸 UnicodeEncodeError

TIMEOUT_S = 3
BREAK_AFTER = 3  # 連續 transient 次數達此值即熔斷
# OpenAlex polite pool（帶 mailto 可提高 rate limit）
UA = "sle-lit/0.7.6" + (" (mailto:%s)" % __import__("os").environ["SLE_CONTACT_EMAIL"] if __import__("os").environ.get("SLE_CONTACT_EMAIL") else "")  # 信箱由使用者用環境變數自己提供，原始碼不內建


def rebuild_abstract(aii):
    """abstract_inverted_index（{word: [pos,...]}）→ 原文字串。"""
    if not aii:
        return ""
    pos = {}
    for word, positions in aii.items():
        for p in positions:
            pos[p] = word
    return " ".join(pos[k] for k in sorted(pos))


def fetch_one(doi):
    url = "https://api.openalex.org/works/doi:" + urllib.parse.quote(doi, safe="/()")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            d = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code in (400, 404, 422):
            # 400/422 = DOI 格式壞（metadata 碎片等），永久失敗——歸 not-found、
            # 不累 transient streak（否則 3 個壞 DOI 就誤觸熔斷、殺掉整輪補值）
            return {"status": "not-found", "abstract": ""}
        return {"status": "transient-fail", "abstract": ""}
    except Exception:  # timeout / URLError / JSON 壞 → 一律 transient
        return {"status": "transient-fail", "abstract": ""}
    ab = rebuild_abstract(d.get("abstract_inverted_index"))
    return {"status": "ok" if ab else "no-abstract", "abstract": ab}


def run(dois):
    out, streak, broken = {}, 0, False
    for doi in dois:
        if broken:
            out[doi] = {"status": "skipped-circuit-break", "abstract": ""}
            continue
        rec = fetch_one(doi)
        out[doi] = rec
        if rec["status"] == "transient-fail":
            streak += 1
            if streak >= BREAK_AFTER:
                broken = True
        elif rec["status"] in ("ok", "no-abstract"):
            # 只有真正成功的呼叫才重置 streak；not-found（壞 DOI）不增不減——
            # 否則壞 DOI 與網路異常交錯時 streak 一直被歸零、熔斷永不觸發
            streak = 0
    out["_meta"] = {"circuit_broken": broken}
    return out


def selfcheck():
    # 1) 倒排索引重建
    assert rebuild_abstract({"b": [1], "a": [0]}) == "a b"
    assert rebuild_abstract(None) == ""
    assert rebuild_abstract({}) == ""
    # 2) 熔斷：連 3 次 transient 後剩餘 skipped、meta 標記
    global fetch_one
    orig = fetch_one
    fetch_one = lambda d: {"status": "transient-fail", "abstract": ""}
    out = run(["a", "b", "c", "d", "e"])
    assert out["_meta"]["circuit_broken"] is True
    assert out["c"]["status"] == "transient-fail"
    assert out["d"]["status"] == "skipped-circuit-break"
    assert out["e"]["status"] == "skipped-circuit-break"
    # 3) streak 中斷歸零：ok 打斷連續計數
    seq = iter(["transient-fail", "transient-fail", "ok", "transient-fail", "transient-fail"])
    fetch_one = lambda d: {"status": next(seq), "abstract": "x"}
    out = run(["a", "b", "c", "d", "e"])
    assert out["_meta"]["circuit_broken"] is False
    # 4) 永久失敗（400/422→not-found）不累 streak：3 個壞 DOI 不得觸發熔斷
    seq = iter(["not-found", "not-found", "not-found", "ok"])
    fetch_one = lambda d: {"status": next(seq), "abstract": ""}
    out = run(["a", "b", "c", "d"])
    assert out["_meta"]["circuit_broken"] is False
    assert out["d"]["status"] == "ok"
    # 5) 交錯場景：not-found 不歸零 streak——transient 與壞 DOI 交錯時熔斷仍要觸發
    seq = iter(["transient-fail", "not-found", "transient-fail", "not-found", "transient-fail"])
    fetch_one = lambda d: {"status": next(seq), "abstract": ""}
    out = run(["a", "b", "c", "d", "e"])
    assert out["_meta"]["circuit_broken"] is True
    fetch_one = orig
    print("selfcheck OK（rebuild ×3 + circuit-break + streak-reset + permanent-no-streak + interleaved-break）")
    # 註：fetch_one 內部的 HTTP code → status 分類分支（400/404/422 → not-found）未被
    # mock 覆蓋（selfcheck 不架 urllib mock、ponytail）；改該 except 段須手測真 DOI。


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        sys.exit(2)
    if args[0] == "--selfcheck":
        selfcheck()
    else:
        print(json.dumps(run(args), ensure_ascii=False, indent=1))
