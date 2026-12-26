"""算設計 Goal 或提示詞前該讀的檔，這個對話實際看到幾成。

從宿主留在本機的對話紀錄算，不看代理自己怎麼說。只報數字，不擋任何動作。不連網、不寫檔。

python scripts/design_reads.py <清單檔> [...] [--prev <上一輪夾名>] [--root <專案根>] [--log <對話紀錄>]

清單檔有「一定要讀」那一節，就取那一節的路徑，沒有就取全文的。盤點檔和寫好的 goal 也能當清單檔，放在設計摘要後面。
- 認得的寫法：.md／.txt／.tex／.json 的路徑、資料夾、萬用字元、`.rsx` 的卡號（例如 UD-20261201-01、F604）。
- 路徑裡的 `<...>` 用 --prev 代入，可以給好幾個。同一句先寫資料夾再寫檔名，檔名算在那個夾裡。
- 路徑後面寫「挑著讀」的只報數字，不列進「沒讀完」，只提到資料夾也一樣。「甲 或 乙（挑著讀）」兩份都算。後面的清單檔再提到它也不變，除非在旁邊寫「讀全文」。
- 旁邊寫著不要讀、不打開的不算，另外列出來，別份清單檔提到也不算。
數字是比對文字估的，只算主對話出現過的內容。子代理讀到的不算，搜尋只算印出來的那幾行。看到不等於看懂，也不證明內容還在眼前。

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
KEY = 12                                     # 用每行前 12 個字對行，更短的整行對
EXT = r"\.(?:md|txt|tex|json)"
NUM = re.compile(r"^\s*\d+(?: ?\||[\t→:-])\s?")   # 讀檔工具與 grep -n 加的行號
HIT = re.compile(r"^(?:[A-Za-z]:)?[^:\n]{1,240}?\.\w{1,6}[:-]\d+[:-]\s?")   # 搜尋工具加的「檔名:行號:」
HEAD = re.compile(r"^#+\s+(.+)|^\\(?:chapter|section|subsection)\*?\{(.+?)\}")
CARD = r"(?<![A-Za-z0-9_/.-])(?:F\d{2,4}|(?:UD|ADR|EXP|REF|LIT|DERIV)-[A-Za-z0-9-]*[A-Za-z0-9])(?![A-Za-z0-9_-])"
TOKEN = re.compile(r"`([^`\n]+)`|\]\(([^)\s]+)\)|(" + CARD + r")|((?:[A-Za-z]:/)?[\w./-]*(?:/|" + EXT + r")(?![\w/]))")
SKIP = re.compile(r"[不別勿](?:要|能|准|可|得|必|用)*(?:打開|開啟|讀)(?!到|全文|完)")
WHOLE = re.compile(r"(?<![不別][要必用])(?:讀全文|全文讀|讀完|從頭讀到尾)")
OTHER = re.compile(r"[^\s`（(]+\.(?:pdf|csv|docx|xlsx|pptx|ipynb)\b", re.I)      # 對不了文字的檔


def rows(text):
    """[(所屬標題, 內容)]，沒有字的行（分隔線、括號）不留。"""
    head, out = "開頭", []
    for l in text.splitlines():
        l = l.strip()
        m = HEAD.match(l)
        if m:
            head = (m[1] or m[2]).strip()
        if re.search(r"\w", l):
            out.append((head, l))
    return out


def strings(x):
    if isinstance(x, str):
        yield x
        if x[:1] in ("{", "["):              # 有的宿主把工具輸出再包一層 JSON
            try:
                yield from strings(json.loads(x))
            except ValueError:
                pass
    elif isinstance(x, (dict, list)):
        for v in x.values() if isinstance(x, dict) else x:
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
                # 種類依序是 Claude 三種、Codex、agy。欄位也只取這幾個：Claude 在 toolUseResult 另存整份原檔，代理沒看到
                yield from strings([d.get(k) for k in ("message", "attachment", "payload", "content", "tool_calls")])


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
                got = [q for q in b.iterdir() if q.is_file() and re.search(EXT + "$", q.name) and re.search(r"(?<![A-Za-z0-9_-])" + re.escape(q.name) + "$", name)]
            found += got
        except (ValueError, NotImplementedError, OSError):
            pass
    return found


def wanted(src, root, prev):
    """從一份清單檔取出 [(路徑, 程度, 群組名或 None)]，和找不到的、缺 --prev 的、寫著不要讀的、對不了文字的。

    程度：-1 不要讀，0 挑著讀，1 要讀，2 旁邊寫明讀全文。
    """
    text = src.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"^(#+)\s*[^\n]*一定要讀[^\n]*\n(.*?)(?=^#{1,6}\s|\Z)", text, re.M | re.S)
    out, lost, holes, no, other = [], [], [], [], []
    for part in re.split(r"[\n。；]|(?<!\\)\|", m[2] if m else text):       # 一句一句看，表格一格一格看
        other += OTHER.findall(part)
        hits = []
        for h in TOKEN.finditer(part):
            tok = next(g for g in h.groups() if g).replace("\\", "/").split("#")[0].strip()
            if ("://" not in tok and re.search(r"[\w*]", tok) and re.search(r"/$|" + EXT + "$|^" + CARD + "$", tok)
                    and not re.search(r"\s", re.sub(r"<[^>]+>", "", tok))):
                hits.append((h.start(), h.end(), tok))
        gaps = [part[a[1]:b[0]] for a, b in zip(hits, hits[1:])]
        levels = []
        for i, (start, end, tok) in enumerate(hits):
            before = re.split("[，,]", gaps[i - 1] if i else part[:start])[-1]
            after = part[end:] if i == len(gaps) else gaps[i] if re.search("[，,]", gaps[i]) else ""     # 逗號後面緊跟著下一個檔的那段算下一個的
            after = after if i == len(gaps) else after[:max(after.rfind("，"), after.rfind(","))]
            around = before + part[start:end] + after
            levels.append(0 if "挑著讀" in (part[end:] if i == len(gaps) else gaps[i]) else -1 if SKIP.search(around) else 2 if WHOLE.search(around) else 1)
        for step in (range(1, len(hits)), range(len(hits) - 1, 0, -1)):       # 「不要打開 甲、乙」「甲、乙 都讀全文」：並列的一起算
            for i in step:
                if re.fullmatch(r"[`*\s、和與及或]*", gaps[i - 1]):
                    a, b = (i - 1, i) if step.step > 0 else (i, i - 1)
                    same = (-1, 0, 2) if re.sub(r"[`*\s]", "", gaps[i - 1]) == "或" else (-1, 2)      # 「甲 或 乙（挑著讀）」是同一份檔的兩種檔名
                    levels[b] = levels[a] if levels[b] == 1 and levels[a] in same else levels[b]
        here, only, gone = [], False, {}     # 這一句最近提到的夾；only：剛寫了資料夾，檔名只能在裡面找；gone：上一個檔在哪幾夾找不到
        for i, ((start, end, tok), level) in enumerate(zip(hits, levels)):
            if level < 0:
                no.append(tok)
            if re.fullmatch(CARD, tok):
                got = [q for g in (f".rsx/*/{tok}*.md", f"experiments/{tok}*/{tok}*.md") for q in sorted(root.glob(g))
                       if not q.name[len(tok)].isalnum()]
                if tok.startswith("ADR-"):
                    got += sorted(root.glob(f".rsx/decisions/{tok[4:]}_*.md"))
                out += [(q.resolve(), level, None) for q in got]
                lost += [] if got else [tok]
                continue
            if only and "/" not in tok:      # 前面剛寫了資料夾，每一個夾都要有
                tries = [(d, f"{d.name}/{tok}", find(tok, [d])) for d in here]
            elif re.search(r"<[^>]+>", tok):
                tries = [(v, n, find(n, [src.parent]) or find(n, [root])) for v in prev for n in [re.sub(r"<[^>]+>", v, tok)]]
                holes += [] if prev else [tok]
            else:
                tries = [(None, tok, find(tok, here) or find(tok, [src.parent]) or find(tok, [root]))]
            either = i and re.sub(r"[`*\s]", "", gaps[i - 1]) == "或"
            miss, near = {}, []
            for key, shown, found in tries:
                if not found and not (either and key not in gone):            # 甲 或 乙：甲有了，乙就不用有
                    miss[key] = shown
                if found and either and key in gone:
                    lost.remove(gone[key])
                group = tok if tok.endswith("/") or ("*" in tok and level == 0) else None
                for q in found:
                    near.append(q if q.is_dir() else q.parent)
                    out += [(f.resolve(), min(level, 0) if group and level < 2 else level, shown if group and level < 2 else None)
                            for f in (sorted(q.iterdir()) if q.is_dir() else [q]) if f.is_file() and re.search(EXT + "$", f.name)]
            lost += [] if either and gone else miss.values()
            gone = miss
            if "/" in tok:
                here, only = list(dict.fromkeys(near)), tok.endswith("/")
    return out, lost, holes, no, other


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
    need = {s.resolve(): (1, None) for s in sources}
    ban, notes = set(), [[], [], [], []]
    prev = [Path(v).name for v in prev]
    for s in sources:
        found, *more = wanted(s, root, prev)
        notes = [a + b for a, b in zip(notes, more)]
        for p, level, group in found:
            if level < 0:
                ban.add(p)
            elif p not in need or level == 2 or (need[p][1] and not group):    # 先寫的算數，除非寫明讀全文，或從一整夾裡單獨點名
                need[p] = (level, group)
    need = {p: v for p, v in need.items() if p not in ban}
    cov = coverage(list(need), log)

    def name(p):
        return p.relative_to(root).as_posix() if p.is_relative_to(root) else p.as_posix()
    out = ["| 看到（估計） | 字數 | 檔 | 沒看到的主要段落 |", "|---|---|---|---|"]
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
        again = f"（壓縮後又看到 {late:.0%}）" if late is not None and late < got - 0.005 else ""
        note = "、".join(g[:40] for g in gaps) if got < FULL else ""
        out.append(f"| {got:.0%}{again} | {total} | {name(p)}{'' if full else '（挑著讀）'} | {note.replace('|', '／')} |")
    for g, ps in groups.items():
        g += " 裡沒單獨點名的" if g.endswith("/") else ""
        same = len({p.name for p, _ in ps}) < len(ps)
        some = [f"{p.parent.name + '/' if same else ''}{p.name} {got:.0%}" for p, got in ps if got >= 0.05]
        shut += [] if some else [g]
        out.append(f"| — | — | {g} 共 {len(ps)} 個檔 | 看過一些的 {len(some)} 個：{'、'.join(some[:12]) or '無'} |")
    out += ["", f"對話紀錄：{log.name}", f"沒讀完（看到不到九成）{len(short)} 個" + ("：" + "、".join(short) if short else "。")]
    for title, xs in zip(("挑著讀但等於沒打開：", "清單寫了但找不到：", "沒給 --prev，這些沒算：", "寫著不要讀，沒算：",
                          "這種檔對不了文字，讀了哪裡要自己寫："), [shut] + notes):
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
        assert "ch/ 裡沒單獨點名的 共 2 個檔" in text and "看過一些的 1 個：c1.tex" in text, text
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
        assert not short and "找不到：h/沒這個夾/" in text, f"不能拿專案根目錄的同名檔充數：{text}"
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
        assert "找不到：h/x.md" in one("`h/x.md` 或 `h/y.md`")[0]
        text, short = one("`h/R-1/` 的 `README.md`、`工作.md` 或 `work.md`（挑著讀）")
        assert short == ["h/R-1/README.md"] and "等於沒打開：h/R-1/工作.md" in text, text
        one("依據 docs/long.md，題目會改 ch/c2.tex。")
        short = report([brief, root / "one.md"], root, [], log)[1]
        assert "docs/long.md" not in short, "摘要寫挑著讀的，後面的檔提到不能變成要讀完"
        assert "ch/c2.tex" in short, "一整夾裡被單獨點名的那個要讀完"
        # 第二輪審查找到的
        twice = lambda *a: report([brief, root / "one.md"], root, *a, log)[1]
        one("題目會改 docs/long.md（讀全文）。")
        assert "docs/long.md" in twice([]), "寫明讀全文的，要能蓋過挑著讀"
        one("封存的 docs/a.md 不要打開。")
        assert "docs/a.md" not in twice([]), "一份寫了不要讀，別份提到也不能叫人去讀"
        (root / "h/R-0/README.md").write_text(body["壬"], encoding="utf-8")
        (root / "h/R-0/工作.md").rename(root / "h/R-0/work.md")
        (root / "h/R-2").mkdir()
        text, short = one("| 上一輪 | `h/<上一輪>/` 的 `README.md`、`工作.md` 或 `work.md` |", "R-1", "R-0", "R-2")
        assert "找不到：R-2/README.md、R-2/工作.md" in text and sorted(short) == ["h/R-0/README.md", "h/R-0/work.md", "h/R-1/README.md", "h/R-1/工作.md"], text
        text, short = one("| 上一輪 | `h/<上一輪>/` 的 `工作.md` | [說明](README.md) |")
        assert "找不到" not in text and short == ["README.md"], f"資料夾只管同一格：{text}"
        for x, want in (("讀 `docs/a.md`，不要打開 `docs/long.md`。", ["docs/a.md"]), ("封存的 docs/long.md 不打開，要看的是 docs/a.md。", ["docs/a.md"]),
                        ("考卷是 `docs/long.md`，還封存著，不准打開。", []), ("`docs/a.md`、`docs/long.md` 都不要打開。", []),
                        ("不要打開 `docs/a.md`、`docs/long.md`，先讀 `README.md`。", ["README.md"]), ("`docs/a.md` 和 `docs/long.md`，還封存著，不准打開", []),
                        ("`docs/a.md` 不必讀完", ["docs/a.md"]), ("`docs/a.md` / `README.md`", ["README.md", "docs/a.md"]), ("看 metadata.md", [])):
            text, short = one(x)
            assert sorted(short) == want, (x, text)
        (root / "mix.md").write_text("這是一行比較長的說明文字，可以拿來測試\n禁止外傳\n不得加費\n限學校主機\n沒有授權\n不能作答", encoding="utf-8")
        assert one("看 `mix.md`", seen=tool("這是一行比較長的說明文字，可以拿來測試"))[1] == ["mix.md"], "短行也要算"
        assert "ch/c1.tex" in one("請讀 `ch/` 全文，要從頭讀到尾")[1] and "等於沒打開：ch/" in one("在 `ch/` 裡")[0]
        assert "自己寫：papers/x.pdf" in one("全文在 `papers/x.pdf`")[0]
        assert one("看 docs/a.md", seen=json.dumps({"type": "response_item", "metadata": body["甲"]}, ensure_ascii=False))[1] == ["docs/a.md"]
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
