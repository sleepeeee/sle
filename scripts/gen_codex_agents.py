#!/usr/bin/env python3
"""把 agents/*.md（Claude 原生角色正本）轉成 Codex 的 sle-<name>.toml。

用法：
  python scripts/gen_codex_agents.py --dest <目錄> [--dry-run]
  python scripts/gen_codex_agents.py --self-check

--dest 必填，不預設寫 ~/.codex/agents（那是使用者全域設定）。
TOML 不寫 sandbox_mode：Codex 官方說 agent 檔裡的 sandbox_mode 不會覆寫父 session，
要硬唯讀請以 `codex exec -s read-only` 啟動父 session。只用標準函式庫。
"""
import argparse
import json
import sys
import tempfile
import tomllib
from pathlib import Path

AGENTS_DIR = Path(__file__).resolve().parent.parent / "agents"
READONLY_NOTE = ("唯讀為工作紀律，技術權限繼承父 session；"
                 "要硬唯讀請以 `codex exec -s read-only` 啟動父 session。")
ENVELOPE = ["問題", "why-now", "決策準則", "已知", "授權邊界", "來源版本"]


def parse(path):
    """回傳 (frontmatter dict, body)；frontmatter 只支援單行 key: value。"""
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    if not text.startswith("---\n"):
        raise ValueError(f"{path.name}: 缺 frontmatter")
    head, _, body = text[4:].partition("\n---\n")
    fm = {}
    for line in head.splitlines():
        k, sep, v = line.partition(":")
        if sep:
            fm[k.strip()] = v.strip()
    for k in ("name", "description"):
        if not fm.get(k):
            raise ValueError(f"{path.name}: frontmatter 缺 {k}")
    return fm, body.strip()


def to_toml(fm, body):
    instr = (body + "\n\n" + READONLY_NOTE).replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
    return (f'name = {json.dumps("sle-" + fm["name"])}\n'
            f'description = {json.dumps(fm["description"], ensure_ascii=False)}\n'
            f'developer_instructions = """\n{instr}\n"""\n')


def generate(dest, dry_run=False, src=AGENTS_DIR):
    files = sorted(src.glob("*.md"))
    if not files:
        raise SystemExit(f"{src} 下沒有角色檔")
    out = []
    for f in files:
        fm, body = parse(f)
        target = Path(dest) / f"sle-{fm['name']}.toml"
        content = to_toml(fm, body)
        if dry_run:
            print(f"--- {target}\n{content}")
        else:
            Path(dest).mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode("utf-8"))  # 固定 LF
            print(f"wrote {target}")
        out.append((fm, body, target))
    return out


def self_check():
    names = set()
    with tempfile.TemporaryDirectory() as d:
        for fm, body, target in generate(d):
            names.add(fm["name"])
            t = tomllib.loads(target.read_text(encoding="utf-8"))
            assert {"name", "description", "developer_instructions"} <= set(t), target
            assert "sandbox_mode" not in t, target
            assert t["name"] == "sle-" + fm["name"], target
            assert t["developer_instructions"].startswith(body[:40]), target
            assert READONLY_NOTE in t["developer_instructions"], target
            assert "INVALID_BRIEF" in body, f"{fm['name']} 缺 INVALID_BRIEF"
            for k in ENVELOPE:
                assert k in body, f"{fm['name']} 缺信封欄 {k}"
            if fm["name"] == "falsifier":
                tools = {x.strip() for x in fm.get("tools", "").split(",")}
                assert tools and not tools & {"Bash", "Edit", "Write"}, tools
            if fm["name"] == "knowledge":
                assert {"Write", "Edit"} <= {x.strip() for x in fm.get("disallowedTools", "").split(",")}, fm
    assert names == {"prior-art", "lit-scout", "falsifier", "knowledge"}, names
    print("gen_codex_agents self-check OK")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dest", help="輸出目錄（必填，除非 --self-check）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args()
    if a.self_check:
        return self_check()
    if not a.dest:
        ap.error("--dest 必填：請明確指定輸出目錄（不預設寫 ~/.codex/agents）")
    generate(a.dest, a.dry_run)


if __name__ == "__main__":
    sys.exit(main())
