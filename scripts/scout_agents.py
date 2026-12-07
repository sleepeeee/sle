"""Generate named scout roles from shared prompts. No host writes by default."""
import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMMON = "你是只讀探索角色，不是正式 Council 席位。遵守父任務授權及宿主權限，不寫檔、不外送私有資料、不接觸留出、不新增付費。任務 brief 提供 ONE_LINE_WHAT、WHY_NOW、DECISION_CRITERIA、LOCAL_KNOWLEDGE；首欄或第三欄缺失回 INVALID_BRIEF，不搜尋。回報實際工具、原件、版本、限制及未知，不能虛構。"

def outputs(root):
    roles = json.loads((root / "prompts/scouts/roles.json").read_text(encoding="utf-8"))
    seen = set()
    result = {}
    def quote(s):
        return json.dumps(s, ensure_ascii=False)
    for role in roles:
        ident, name, desc = (role[k] for k in ("id", "name", "description"))
        if not re.fullmatch(r"[a-z][a-z0-9-]*", ident) or name != "sle-" + ident or name in seen or not desc.strip():
            raise ValueError("invalid or duplicate role")
        seen.add(name)
        text = (root / "prompts/scouts" / (ident + ".md")).read_text(encoding="utf-8")
        text = re.sub(r"^<!--[\s\S]*?-->\s*", "", text)
        start, end = text.index("## 信封"), text.index("## 怎麼找")
        if start >= end:
            raise ValueError("invalid brief section")
        body = COMMON + "\n\n" + text[:start].strip() + "\n\n" + text[end:].strip() + "\n"
        result[Path("agents") / (name + ".md")] = (
            f"---\nname: {name}\ndescription: {quote(desc)}\nmodel: inherit\n"
            "disallowedTools: Write, Edit, NotebookEdit\n---\n\n" + body
        )
        result[Path("agents/codex") / (name + ".toml")] = (
            f"name = {quote(name)}\ndescription = {quote(desc)}\nsandbox_mode = \"read-only\"\n"
            f"developer_instructions = {quote(body)}\n"
        )
    return result

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--generate", action="store_true")
    mode.add_argument("--stage-codex", type=Path, metavar="EMPTY_AGENTS_DIR")
    args = parser.parse_args()
    items = outputs(ROOT)
    if args.check:
        bad = [str(p) for p, text in items.items() if not (ROOT / p).is_file() or (ROOT / p).read_bytes() != text.encode("utf-8")]
        if bad:
            raise SystemExit("generated agent drift: " + ", ".join(bad))
        print(f"OK: {len(items)} generated definitions")
    elif args.generate:
        for path, text in items.items():
            dest = ROOT / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(text.encode("utf-8"))
    else:
        dest = args.stage_codex
        if dest.is_symlink() or (dest.exists() and (not dest.is_dir() or any(dest.iterdir()))):
            raise SystemExit("destination must be an empty, non-symlink directory")
        dest.mkdir(parents=True, exist_ok=True)
        for path, text in items.items():
            if path.suffix == ".toml":
                with (dest / path.name).open("xb") as handle:
                    handle.write(text.encode("utf-8"))
        print("Staged Codex definitions; host discovery must still be verified.")

if __name__ == "__main__":
    main()
