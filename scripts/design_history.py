"""把設計紀錄追加到使用者的 Google 歷史文件：算插入位置、查重複、逐字核對。

本程式不連網。文件由宿主的 Google Docs 連接器讀寫，這裡只處理讀回來的 JSON 檔。

python scripts/design_history.py list   --dump <讀回檔> [--grep 關鍵字] [--last 20]
python scripts/design_history.py show   --dump <讀回檔> --title <完整標題>
python scripts/design_history.py plan   --dump <讀回檔> --entry <標題> <正文檔> [--entry ...]
python scripts/design_history.py verify --dump <重讀檔> --entry <標題> <正文檔> [--entry ...]

plan 印出的 JSON 原樣交給連接器的批次更新工具。結束碼 0 完成，1 核對不符，2 輸入有問題。
"""
import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

HEAD = ("TITLE", "HEADING_1")
DEAD = "｜已被取代"                         # 舊稿被取代時，標題尾端會補這個標記
# Google Docs 會默默丟掉這些字元，寫進去就對不上
DROPPED = re.compile("[\x00-\x08\x0c-\x1f\ue000-\uf8ff]")


class HistoryError(Exception):
    pass


def u16(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def norm(s: str) -> str:
    return s.replace("\r\n", "\n")


def find_doc(x):
    """連接器外層包法不一，找到帶 tabs 或 body 的那一層。"""
    if isinstance(x, str) and x.lstrip()[:1] in "{[":
        try:
            x = json.loads(x)
        except ValueError:
            return None
    if isinstance(x, dict):
        if isinstance(x.get("tabs"), list) or isinstance((x.get("body") or {}), dict) and (x.get("body") or {}).get("content"):
            return x
        x = list(x.values())
    if isinstance(x, list):
        for v in x:
            r = find_doc(v)
            if r:
                return r
    return None


def load(path) -> dict:
    """回傳第一個分頁的段落 [(樣式, 文字不含段末換行)]、文末索引、版本與識別碼。"""
    try:
        doc = find_doc(json.loads(Path(path).read_text(encoding="utf-8")))
    except (OSError, ValueError) as e:
        raise HistoryError(f"讀不了讀回檔：{e}")
    if not doc:
        raise HistoryError("讀回檔裡沒有文件內容，請用連接器重讀整份文件並存成 JSON")
    tab = (doc.get("tabs") or [{}])[0]
    body = (tab.get("documentTab") or {}).get("body") or doc.get("body") or {}
    content = body.get("content") or []
    paras = []
    for e in content:
        p = e.get("paragraph")
        if p is None:
            if "sectionBreak" not in e:
                paras.append(("OTHER", ""))
            continue
        text = "".join((x.get("textRun") or {}).get("content", "") for x in p.get("elements", []))
        paras.append(((p.get("paragraphStyle") or {}).get("namedStyleType") or "", text[:-1] if text.endswith("\n") else text))
    if not paras or not isinstance(content[-1].get("endIndex"), int):
        raise HistoryError("讀回檔缺段落或索引，無法算出文末位置")
    last = content[-1]
    return dict(paras=paras, end=last["endIndex"], filled=last["endIndex"] - last.get("startIndex", 0) > 1,
                bullet="bullet" in (last.get("paragraph") or {}), rev=doc.get("revisionId"), id=doc.get("documentId"),
                tab=(tab.get("tabProperties") or {}).get("tabId"))


def sections(d: dict) -> list:
    out = []
    for style, text in d["paras"]:
        if style in HEAD:
            out.append((text, []))
        elif out:
            out[-1][1].append(text)
    return [(t, "\n".join(b)) for t, b in out]


def entries(pairs) -> list:
    out = []
    for title, file in pairs:
        title = title.strip()
        if not title or "\n" in title:
            raise HistoryError("標題必須是一行文字")
        try:
            body = norm(Path(file).read_text(encoding="utf-8")).rstrip("\n")
        except (OSError, ValueError) as e:
            raise HistoryError(f"讀不了正文檔 {file}：{e}")
        if not body.strip():
            raise HistoryError(f"正文檔是空的：{file}")
        if DROPPED.search(title + body):
            raise HistoryError(f"正文檔含 Google 文件存不下的控制字元，先清掉：{file}")
        out.append((title, body))
    if len({t for t, _ in out}) != len(out):
        raise HistoryError("同一批有重複標題")
    return out


def status(d: dict, items: list) -> dict:
    """每一則是 saved（逐字相同）、missing 或 different。"""
    have = {}
    for t, b in sections(d):
        have.setdefault(t.split(DEAD)[0], []).append(b.rstrip("\n"))
    return {t: "missing" if t not in have else "saved" if b in have[t] else "different" for t, b in items}


def plan(d: dict, items: list) -> dict:
    st = status(d, items)
    bad = [t for t, s in st.items() if s == "different"]
    if bad:
        raise HistoryError(f"已有同名條目但內容不同，不覆蓋舊稿。改標題（例如加「修訂」）後再試：{bad}")
    todo = [(t, b) for t, b in items if st[t] == "missing"]
    if not todo:
        return dict(status="already_saved", requests=[])
    lead = "\n" if d["filled"] else ""      # 末段只有圖片時沒有文字，仍要另起一段
    at = d["end"] - 1                       # 最後一個換行字元之前
    text, pos, styles = lead, at + u16(lead), []
    tab = {"tabId": d["tab"]} if d["tab"] else {}
    for i, (t, b) in enumerate(todo):
        chunk = t + "\n" + b + ("\n" if i < len(todo) - 1 else "")
        mid = pos + u16(t) + 1
        for lo, hi, name in ((pos, mid, "HEADING_1"), (mid, pos + u16(chunk) + (1 if i == len(todo) - 1 else 0), "NORMAL_TEXT")):
            styles.append({"updateParagraphStyle": {"range": {"startIndex": lo, "endIndex": hi, **tab},
                                                    "paragraphStyle": {"namedStyleType": name}, "fields": "namedStyleType"}})
        text += chunk
        pos += u16(chunk)
    if d["bullet"]:                         # 新段落會繼承文末的清單符號
        styles.append({"deleteParagraphBullets": {"range": {"startIndex": at + u16(lead), "endIndex": pos + 1, **tab}}})
    out = dict(documentId=d["id"], requests=[{"insertText": {"location": {"index": at, **tab}, "text": text}}] + styles)
    if d["rev"]:
        out["writeControl"] = {"requiredRevisionId": d["rev"]}
    return out


def self_check() -> int:
    def dump(paras, rev="r1", pic=False, bullet=()):
        content, i = [{"endIndex": 1, "sectionBreak": {}}], 1
        for s, t in paras:
            n = u16(t) + 1
            p = {"elements": [{"textRun": {"content": t + "\n"}}], "paragraphStyle": {"namedStyleType": s}}
            if len(content) in bullet:
                p["bullet"] = {"listId": "L"}
            content.append({"startIndex": i, "endIndex": i + n, "paragraph": p})
            i += n
        if pic:                             # 末段只有一張圖
            content.append({"startIndex": i, "endIndex": i + 2, "paragraph": {
                "elements": [{"inlineObjectElement": {}}, {"textRun": {"content": "\n"}}], "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}}})
        return {"content": {"documentId": "D", "revisionId": rev, "tabs": [{"tabProperties": {"tabId": "t.0"}, "documentTab": {"body": {"content": content}}}]}}

    def apply(j, p):
        """照 Google Docs 的規則套用：插入純文字，再依範圍改段落樣式。"""
        d = load_obj(j)
        raw = "".join(t + "\n" for _, t in d["paras"]).encode("utf-16-le")
        ins = p["requests"][0]["insertText"]
        k = (ins["location"]["index"] - 1) * 2
        raw = (raw[:k] + ins["text"].encode("utf-16-le") + raw[k:]).decode("utf-16-le")
        paras, i, old = [], 1, [s for s, _ in d["paras"]]
        for n, t in enumerate(raw[:-1].split("\n")):
            s = old[n] if n < len(old) else old[-1]
            for r in p["requests"][1:]:
                g = r.get("updateParagraphStyle")
                if not g:
                    continue
                if g["range"]["startIndex"] < i + u16(t) + 1 and g["range"]["endIndex"] > i:
                    s = g["paragraphStyle"]["namedStyleType"]
            paras.append((s, t))
            i += u16(t) + 1
        return dump(paras, "r2")

    def load_obj(o):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "d.json"
            f.write_text(json.dumps(o, ensure_ascii=False), encoding="utf-8")
            return load(f)

    base = [("TITLE", "歷史"), ("NORMAL_TEXT", "說明"), ("HEADING_1", "2026-01-01｜Goal｜甲"), ("NORMAL_TEXT", "舊文𝑥")]
    items = [("2026-01-02｜設計討論｜乙", "第一行\n\n第三行 𝒙²"), ("2026-01-02｜Goal｜乙", "/goal 做這件事\n結尾")]
    for tail in ([], [("NORMAL_TEXT", "")], [("HEADING_1", "只有標題")]):
        j = dump(base + tail)
        d = load_obj(j)
        p = plan(d, items)
        assert p["writeControl"] == {"requiredRevisionId": "r1"} and p["documentId"] == "D"
        d2 = load_obj(apply(j, p))
        assert set(status(d2, items).values()) == {"saved"}, (tail, sections(d2))
        assert sections(d2)[:2] == sections(d)[:2] or tail == [("NORMAL_TEXT", "")], "舊內容不可變"
        assert [s for s, t in d2["paras"] if t in dict(items)] == ["HEADING_1", "HEADING_1"]
        assert plan(d2, items) == {"status": "already_saved", "requests": []}, "重複執行不得再寫一次"
        assert plan(d2, items + [("新", "x")])["requests"][0]["insertText"]["text"].endswith("新\nx")
    p = plan(load_obj(dump(base, pic=True)), items)
    assert p["requests"][0]["insertText"]["text"].startswith("\n"), "末段只有圖片時要另起一段"
    assert not any("deleteParagraphBullets" in r for r in p["requests"])
    d3 = load_obj(dump(base, bullet=(len(base),)))
    p = plan(d3, items)
    r = [x["deleteParagraphBullets"]["range"] for x in p["requests"] if "deleteParagraphBullets" in x]
    text = p["requests"][0]["insertText"]["text"]
    assert len(r) == 1 and (r[0]["startIndex"], r[0]["endIndex"]) == (d3["end"], d3["end"] + u16(text)), (r, d3["end"])
    dead = load_obj(dump(base + [("HEADING_1", items[0][0] + "｜已被取代→丙"), ("NORMAL_TEXT", "第一行"), ("NORMAL_TEXT", ""), ("NORMAL_TEXT", "第三行 𝒙²")]))
    assert status(dead, items[:1]) == {items[0][0]: "saved"}, "標了已被取代的舊稿不得重存"
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "b.txt"
        for raw, ok in (("a\r\nb\tc\n", True), ("a\x1b[0m", False), (" \n", False)):
            f.write_bytes(raw.encode())
            try:
                assert entries([("題", str(f))]) == [("題", "a\nb\tc")] and ok, raw
            except HistoryError:
                assert not ok, raw
    for title, body, want in ((items[0][0], "第一行\n第三行 𝒙²", "different"), (items[0][0], "第一行\n\n第三行 𝒙² ", "different"), ("沒有", "x", "missing")):
        assert status(d2, [(title, body)])[title] == want, (title, body)
    try:
        plan(d2, [(items[0][0], "改過")])
        raise AssertionError("同名不同文必須拒絕")
    except HistoryError as e:
        assert "不覆蓋" in str(e)
    assert load_obj({"result": json.dumps(j["content"], ensure_ascii=False)})["id"] == "D", "外層包成字串也要讀得到"
    for bad in ({}, {"content": {"tabs": []}}):
        try:
            load_obj(bad)
            raise AssertionError("沒有內容必須報錯")
        except HistoryError:
            pass
    print("design_history self-check OK")
    return 0


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    if argv is None:
        argv = sys.argv[1:]
    if argv == ["--self-check"]:
        return self_check()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["list", "show", "plan", "verify"])
    ap.add_argument("--dump", required=True)
    ap.add_argument("--grep")
    ap.add_argument("--last", type=int)
    ap.add_argument("--title")
    ap.add_argument("--entry", nargs=2, action="append", metavar=("標題", "正文檔"))
    a = ap.parse_args(argv)
    try:
        d = load(a.dump)
        if a.cmd == "list":
            t = [t for t, _ in sections(d) if not a.grep or a.grep.lower() in t.lower()]
            print("\n".join(t[-a.last:] if a.last else t))
            return 0
        if a.cmd == "show":
            hit = [b for t, b in sections(d) if t == a.title]
            if not hit:
                raise HistoryError("找不到這個標題，先用 list 查")
            print("\n\n".join(hit))
            return 0
        if not a.entry:
            raise HistoryError("plan 與 verify 要給 --entry 標題 正文檔")
        items = entries(a.entry)
        if a.cmd == "plan":
            print(json.dumps(plan(d, items), ensure_ascii=False, indent=1))
            return 0
        st = status(d, items)
        print(json.dumps(st, ensure_ascii=False, indent=1))
        return 0 if set(st.values()) == {"saved"} else 1
    except HistoryError as e:
        print(f"[design_history] {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
