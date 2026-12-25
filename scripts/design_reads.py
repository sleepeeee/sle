"""算設計 Goal 或提示詞前該讀的檔，這個對話實際看到幾成。

從宿主留在本機的對話紀錄算，不看代理自己怎麼說。只報數字，不擋任何動作。不連網、不寫檔。

python scripts/design_reads.py <清單檔> [...] [--prev <上一輪夾名>] [--root <專案根>] [--log <對話紀錄>]

清單檔有「一定要讀」那一節，就取那一節的路徑，沒有就取全文的。盤點檔和寫好的 goal 也能當清單檔，放在設計摘要後面。
- 認得的寫法：.md／.txt／.tex／.json 的路徑、資料夾、萬用字元、`.rsx` 的卡號（例如 UD-20261201-01、F604）。
- 路徑裡的 `<...>` 用 --prev 代入，可以給好幾個。同一行先寫資料夾再寫檔名，檔名算在那個夾裡。
- 路徑後面寫「挑著讀」的只報數字，不列進「沒讀完」。資料夾也一樣。前面的清單檔寫了挑著讀，後面的不會把它改成要讀完。
- 同一句寫著不要讀、不打開的不算，另外列出來。
只算主對話出現過的內容。子代理讀到的不算，搜尋只算印出來的那幾行。看到不等於看懂，也不證明內容還在眼前。

結束碼 0 算完（不管看到幾成），2 找不到對話紀錄或清單檔。
"""
import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path

FULL = 0.9                                   # 看到九成以上不再提醒：檔案後來小改、空白不同都會少一點
KEY = 12                                     # 用每行前 12 個字對行，短行不算
EXT = r"\.(?:md|txt|tex|json)"
NUM = re.compile(r"^\s*\d+(?: ?\||[\t→:-])\s?")   # 讀檔工具與 grep -n 加的行號
HIT = re.compile(r"^(?:[A-Za-z]:)?[^:\n]{1,240}?\.\w{1,6}[:-]\d+[:-]\s?")   # 搜尋工具加的「檔名:行號:」
HEAD = re.compile(r"^#+\s+(.+)|^\\(?:chapter|section|subsection)\*?\{(.+?)\}")
CARD = r"(?<![A-Za-z0-9_/.-])(?:F\d{2,4}|(?:UD|ADR|EXP|REF|LIT|DERIV)-[A-Za-z0-9-]*[A-Za-z0-9])(?![A-Za-z0-9_-])"
TOKEN = re.compile(r"`([^`\n]+)`|\]\(([^)\s]+)\)|(" + CARD + r")|((?:[A-Za-z]:/)?[\w./-]*(?:/|" + EXT + r")(?![\w/]))")
SKIP = re.compile(r"[不別勿](?:要|能|准|可|得|必|用)*(?:打開|開啟|讀)(?!到)")


def rows(text):
    """[(所屬標題, 內容)]，只留夠長、有字的行。整份都是短行就全留。"""
    head, out, every = "開頭", [], []
    for l in text.splitlines():
        l = l.strip()
        m = HEAD.match(l)
        if m:
            head = (m[1] or m[2]).strip()
        if l:
            every.append((head, l))
        if len(l) >= KEY and re.search(r"\w", l):
            out.append((head, l))
    return out or every


def strings(x):
    if isinstance(x, str):
        yield x
        if x[:1] in "{[" and "\\n" in x:     # 有的宿主把工具輸出再包一層 JSON
            try:
                yield from strings(json.loads(x))
            except ValueError:
                pass
    elif isinstance(x, dict):
        for k, v in x.items():
            if k != "toolUseResult":         # Claude 在這裡另存整份原檔，代理沒看到
                yield from strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from strings(v)


def seen_text(log):
    """依序吐出主對話裡出現過的文字；None 代表這裡壓縮過一次（agy 的紀錄看不出來）。

    代理自己寫的也算：自己寫的檔不用再讀一遍。
    """
    with log.open(encoding="utf-8", errors="replace") as f:
        for raw in f:
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(d, dict) or d.get("isSidechain"):
                continue
            if d.get("subtype") == "compact_boundary" or d.get("type") == "compacted":
                yield None
            elif d.get("type") in ("user", "assistant", "attachment", "response_item") or "step_index" in d:
                yield from strings(d)        # 依序是 Claude 三種、Codex、agy。進度、快照這類紀錄代理看不到


def coverage(files, log):
    """{路徑: (看到幾成, 上次壓縮後看到幾成或 None, 字數, [最多沒看到的標題])}"""
    data = {p: rows(p.read_text(encoding="utf-8", errors="replace")) for p in files}
    idx = {}
    for p, rs in data.items():
        for n, (_, l) in enumerate(rs):
            idx.setdefault(l[:KEY], []).append((p, n, l))
    seen, since = {}, None
    for text in seen_text(log):
        if text is None:
            since = {}
            continue
        for raw in text.splitlines():
            for l in {raw.strip(), NUM.sub("", raw, count=1).strip(), HIT.sub("", raw, count=1).strip()}:
                for p, n, full in idx.get(l[:KEY], ()):
                    m = len(full) if l.startswith(full) else len(os.path.commonprefix([l, full]))
                    for s in (seen, since):
                        if s is not None and m > s.get((p, n), 0):
                            s[p, n] = m
    out = {}
    for p, rs in data.items():
        total = sum(len(l) for _, l in rs) or 1
        miss = {}
        for n, (h, l) in enumerate(rs):
            miss[h] = miss.get(h, 0) + len(l) - seen.get((p, n), 0)
        got = sum(seen.get((p, n), 0) for n in range(len(rs))) / total
        late = None if since is None else sum(since.get((p, n), 0) for n in range(len(rs))) / total
        gaps = [h for h, v in sorted(miss.items(), key=lambda x: -x[1]) if v > 0.03 * total][:3]
        out[p] = (got if rs else 1.0, late, total, gaps)
    return out


def find(name, dirs):
    """在這幾個夾裡找 name，可能是檔、資料夾或萬用字元。"""
    found = []
    for b in dirs:
        try:
            got = [q for q in (sorted(b.glob(name.strip("/"))) if "*" in name else [b / name]) if q.exists()]
            if not got and not re.search(r"[/*]", name):          # 「寫在同夾工作.md」前面黏著別的字
                got = [q for q in b.iterdir() if q.is_file() and re.search(EXT + "$", q.name) and name.endswith(q.name)]
            found += got
        except (ValueError, NotImplementedError, OSError):
            pass
    return found


def wanted(src, root, prev):
    """從一份清單檔取出 [(路徑, 要不要讀完, 群組名或 None)]、找不到的、缺 --prev 的占位、寫著不要讀的。"""
    text = src.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"^(#+)\s*[^\n]*一定要讀[^\n]*\n(.*?)(?=^#{1,6}\s|\Z)", text, re.M | re.S)
    out, lost, holes, no = [], [], [], []
    for line in (m[2] if m else text).splitlines():
        here, only = [], False               # 這一行最近提到的夾；only：剛寫了資料夾，檔名只能在裡面找
        for cell in re.split(r"(?<!\\)\|", line):
            hits = []
            for h in TOKEN.finditer(cell):
                tok = next(g for g in h.groups() if g).replace("\\", "/").split("#")[0].strip()
                if ("://" not in tok and re.search(r"/$|" + EXT + "$|^" + CARD + "$", tok)
                        and not re.search(r"\s", re.sub(r"<[^>]+>", "", tok))):
                    hits.append((h.start(), h.end(), tok))
            before = None                    # 上一個有沒有找到，給「甲 或 乙」用
            for i, (start, end, tok) in enumerate(hits):
                pick = "挑著讀" in cell[end:hits[i + 1][0] if i + 1 < len(hits) else None]
                if SKIP.search(re.split("[。；]", cell[:start])[-1] + re.split("[。；]", cell[end:])[0]):
                    no.append(tok)
                    continue
                if re.fullmatch(CARD, tok):
                    got = [q for g in (f".rsx/*/{tok}*.md", f"experiments/{tok}*/{tok}*.md") for q in sorted(root.glob(g))
                           if not q.name[len(tok)].isalnum()]
                    if tok.startswith("ADR-"):
                        got += sorted(root.glob(f".rsx/decisions/{tok[4:]}_*.md"))
                    out += [(q.resolve(), not pick, None) for q in got]
                    lost += [] if got else [tok]
                    continue
                names = [re.sub(r"<[^>]+>", v, tok) for v in prev] if re.search(r"<[^>]+>", tok) else [tok]
                holes += [] if names else [tok]
                near, missing = [], []
                for name in names:
                    found = find(name, here)
                    if not found and not (only and "/" not in name):
                        found = find(name, [src.parent]) or find(name, [root])
                    group = name if name.endswith("/") or ("*" in name and pick) else None
                    for q in found:
                        near.append(q if q.is_dir() else q.parent)
                        out += [(f.resolve(), not pick and not group, group) for f in (sorted(q.iterdir()) if q.is_dir() else [q])
                                if f.is_file() and re.search(EXT + "$", f.name)]
                    missing += [] if found else [name]
                either = before is not None and re.sub(r"[`*\s]", "", cell[hits[i - 1][1]:start]) == "或"
                if either and before and not missing:
                    del lost[-len(before):]                       # 甲沒有、乙有：甲不算找不到
                elif not (either and not before):
                    lost += missing
                before = missing
                if "/" in tok:
                    here, only = list(dict.fromkeys(near)), tok.endswith("/")
    return out, lost, holes, no


def find_log():
    home, env = Path.home(), os.environ.get
    # Claude 常叫 agy、Codex 起來做事，它們會繼承 Claude 的編號，所以 Claude 排最後
    for key, base, pat in (("ANTIGRAVITY_CONVERSATION_ID", home / ".gemini", "*/brain/{}/.system_generated/logs/transcript_full.jsonl"),
                           ("CODEX_THREAD_ID", Path(env("CODEX_HOME") or home / ".codex"), "sessions/*/*/*/rollout-*{}.jsonl"),
                           ("CLAUDE_CODE_SESSION_ID", Path(env("CLAUDE_CONFIG_DIR") or home / ".claude"), "projects/*/{}.jsonl")):
        if env(key):
            for p in base.glob(pat.format(env(key))):
                return p
    return None


def report(sources, root, prev, log):
    need, lost, holes, no = {}, [], [], []
    prev = [Path(v).name for v in prev]
    for s in sources:
        need.setdefault(s.resolve(), (True, None))
        a, b, c, d = wanted(s, root, prev)
        lost, holes, no = lost + b, holes + c, no + d
        for p, full, group in a:
            if p not in need or (need[p][1] and not group):       # 先寫的算數，只有「一整夾」裡的可以再被單獨點名
                need[p] = (full, group)
    cov = coverage(list(need), log)

    def name(p):
        return p.relative_to(root).as_posix() if p.is_relative_to(root) else p.as_posix()
    out = ["| 看到 | 字數 | 檔 | 沒看到的主要段落 |", "|---|---|---|---|"]
    short, shut, groups = [], [], {}
    for p, (full, group) in sorted(need.items(), key=lambda x: cov[x[0]][0]):
        got, late, total, gaps = cov[p]
        if group:
            groups.setdefault(group, []).append((p, got))
            continue
        if full and got < FULL:
            short.append(name(p))
        elif got < 0.02:
            shut.append(name(p))
        again = f"（壓縮後又看到 {late:.0%}）" if late is not None and late < got - 0.1 else ""
        note = "、".join(g[:40] for g in gaps) if got < FULL else ""
        out.append(f"| {got:.0%}{again} | {total} | {name(p)}{'' if full else '（挑著讀）'} | {note.replace('|', '／')} |")
    for g, ps in groups.items():
        same = len({p.name for p, _ in ps}) < len(ps)
        some = [f"{p.parent.name + '/' if same else ''}{p.name} {got:.0%}" for p, got in ps if got >= 0.05]
        out.append(f"| — | — | {g} 共 {len(ps)} 個檔 | 看過一些的 {len(some)} 個：{'、'.join(some[:12]) or '無'} |")
    out += ["", f"對話紀錄：{log.name}", f"沒讀完（看到不到九成）{len(short)} 個" + ("：" + "、".join(short) if short else "。")]
    for title, xs in (("挑著讀但等於沒打開：", shut), ("清單寫了但找不到：", lost),
                      ("沒給 --prev，這些沒算：", holes), ("同一句寫著不要讀，沒算：", no)):
        if xs:
            out.append(title + "、".join(dict.fromkeys(xs)))
    return "\n".join(out), short


def self_check():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td).resolve()
        mark = ("## ", "- ", "| ", "", "1. ")                     # 標題、條列、表格、內文、編號，行號後面接哪一種都要認得
        body = {n: "\n".join(f"{mark[i % 5]}{n} 第 {i} 行，這是夠長的內容文字" for i in range(40))
                for n in "甲乙丙丁戊己庚辛壬"}
        put = {"甲": "docs/a.md", "乙": "h/R-1/工作.md", "丙": "h/R-1/README.md", "丁": "ch/c1.tex",
               "戊": "ch/c2.tex", "己": ".rsx/user-decisions/UD-20260101-01.md", "庚": "docs/long.md"}
        for k, p in put.items():
            (root / p).parent.mkdir(parents=True, exist_ok=True)
            (root / p).write_text(body[k], encoding="utf-8")
        brief = root / "docs/brief.md"
        brief.write_text("# 摘要\n\n## 一定要讀\n\n| 看什麼 | 哪裡 |\n|---|---|\n| 現況 | `docs/a.md`、`docs/long.md`（很長，挑著讀） |\n"
                         "| 上一輪 | `h/<上一輪 編號>/` 的 `README.md` 和**`工作.md`**，照 UD-20260101-01 |\n| 論文 | `ch/` 的相關章 |\n| 舊的 | `docs/gone.md` |\n\n"
                         "## 其他\n\n不該算進來：`docs/none.md`\n", encoding="utf-8")
        cat = lambda k, a=0, b=99: "\n".join(f"{i + 1}\t{l}" for i, l in enumerate(body[k].splitlines()) if a <= i < b)
        tool = lambda t, **k: json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": t}]}, **k}, ensure_ascii=False)
        log = root / "log.jsonl"
        log.write_text("\n".join([
            tool(brief.read_text(encoding="utf-8")), tool(cat("甲")),
            json.dumps({"type": "system", "subtype": "compact_boundary"}),
            tool("\n".join(f"h/R-1/工作.md:{i + 1}:{l}" for i, l in enumerate(body["乙"].splitlines()) if i < 3)),
            tool(cat("丙"), isSidechain=True), tool("改好了", toolUseResult={"originalFile": body["丙"]}),
            json.dumps({"type": "progress", "data": body["丙"]}),
            tool([{"type": "text", "text": cat("丁", 0, 20)}]), tool(json.dumps({"output": body["己"]}))]), encoding="utf-8")
        text, short = report([brief], root, ["R-1"], log)
        assert short == ["h/R-1/README.md", "h/R-1/工作.md"], f"搜尋三行、子代理讀的、進度紀錄、工具另存的原檔都不能算讀過：{short}\n{text}"
        assert "100%（壓縮後又看到 0%）" in next(l for l in text.splitlines() if "docs/a.md" in l), text
        assert "docs/long.md（挑著讀）" in text and "等於沒打開：docs/long.md" in text, text
        assert "ch/ 共 2 個檔" in text and "看過一些的 1 個：c1.tex" in text, text
        assert "找不到：docs/gone.md" in text and "none.md" not in text, text
        assert next(l for l in text.splitlines() if "UD-20260101-01" in l).startswith("| 100% |"), text
        assert "沒給 --prev" in report([brief], root, [], log)[0]
        assert report([brief], root, ["some/h/R-1/"], log)[1] == short, "--prev 給成路徑也要認得"
        (root / "h/R-0").mkdir()
        (root / "h/R-0/工作.md").write_text(body["辛"], encoding="utf-8")
        assert "h/R-0/工作.md" in report([brief], root, ["R-1", "R-0"], log)[1], "好幾個上一輪，每一個夾的檔都要算"
        agy = root / "agy.jsonl"
        agy.write_text(json.dumps({"step_index": 2, "type": "GENERIC", "content": "Showing lines 1-40 of 40\n" + body["乙"]}, ensure_ascii=False), encoding="utf-8")
        assert "h/R-1/工作.md" not in report([brief], root, ["R-1"], agy)[1], "agy 的紀錄要讀得出來"

        def one(line, *prev, seen=""):       # 一行清單、一段看過的內容
            f = root / "one.md"
            f.write_text(line, encoding="utf-8")
            log.write_text(tool(line) + "\n" + seen, encoding="utf-8")
            return report([f], root, list(prev), log)
        text, short = one("產物放 ch/，上一輪從 h/R-1/README.md 進入，放棄的做法在同夾工作.md。先讀 docs/a.md 的清單。")
        assert sorted(short) == ["docs/a.md", "h/R-1/README.md", "h/R-1/工作.md"], text
        (root / "README.md").write_text(body["壬"], encoding="utf-8")
        assert "沒給 --prev" in one("| 上一輪 | `h/<上一輪>/` 的 `工作.md` |")[0], "占位在第一個也不能當掉"
        text, short = one("| 上一輪 | `h/<上一輪>/` 的 `README.md` |", "沒這個夾")
        assert not short and "找不到：h/沒這個夾/、README.md" in text, f"不能拿專案根目錄的同名檔充數：{text}"
        (root / "s.json").write_text('{\n "a": 1,\n "b": 2\n}', encoding="utf-8")
        assert one("看 `s.json`")[1] == ["s.json"], "整份都是短行、沒讀過，不能算讀完"
        (root / "raw.json").write_text('{\n  "approved_scope": "第一行\\n第二行",\n  "approved_version": "v1.1"\n}', encoding="utf-8")
        assert not one("看 `raw.json`", seen=tool((root / "raw.json").read_text(encoding="utf-8")))[1], "讀過的 JSON 不能算沒讀"
        assert not one("看 docs/a.md", seen=tool("\n".join(f"  {i} | {l}" for i, l in enumerate(body["甲"].splitlines()))))[1]
        for n, k in (("decisions/10_a.md", "甲"), ("decisions/100_b.md", "乙"), ("findings/F604_c.md", "丙")):
            (root / ".rsx" / n).parent.mkdir(exist_ok=True)
            (root / ".rsx" / n).write_text(body[k], encoding="utf-8")
        text, short = one("照 ADR-10、F604 和 UD-20990101-09。封存的 `docs/long.md` 不要打開。")
        assert sorted(short) == [".rsx/decisions/10_a.md", ".rsx/findings/F604_c.md"], text
        assert "找不到：UD-20990101-09" in text and "沒算：docs/long.md" in text, text
        text, short = one("`ch/c*.tex`、`docs/no*.md`")
        assert sorted(short) == ["ch/c1.tex", "ch/c2.tex"] and "找不到：docs/no*.md" in text, text
        for x in ("`h/R-1/` 的 `work.md` 或 `工作.md`", "`h/R-1/` 的 `工作.md` 或 `work.md`"):
            text, short = one(x)
            assert "找不到" not in text and short == ["h/R-1/工作.md"], text
        assert "找不到：h/x.md、h/y.md" in one("`h/x.md` 或 `h/y.md`")[0]
        one("依據 docs/long.md，題目會改 ch/c2.tex。")
        short = report([brief, root / "one.md"], root, [], log)[1]
        assert "docs/long.md" not in short, "摘要寫挑著讀的，後面的檔提到不能變成要讀完"
        assert "ch/c2.tex" in short, "一整夾裡被單獨點名的那個要讀完"
    print("design_reads self-check OK")
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    if argv == ["--self-check"]:
        return self_check()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sources", nargs="+")
    ap.add_argument("--prev", action="append", default=[])
    ap.add_argument("--root", default=".")
    ap.add_argument("--log")
    a = ap.parse_args(argv)
    root = Path(a.root).resolve()
    src = [p if p.is_absolute() else root / p for p in map(Path, a.sources)]
    gone = [str(p) for p in src if not p.is_file()]
    log = Path(a.log) if a.log else find_log()
    if gone or not log or not log.is_file():
        print("找不到清單檔：" + "、".join(gone) if gone else
              "找不到這個對話的紀錄，用 --log 指定。真的沒有就寫「沒核對」和原因，不憑印象填比例。", file=sys.stderr)
        return 2
    print(report(src, root, a.prev, log)[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
