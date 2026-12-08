"""I3 離線測試：新範本開出的探索卡 hypothesis-check 必為 not_applicable；加了選用判別段才變確認級。
用法：python redesign-evidence/claude/i3-template-test.py   （臨時檔寫系統暫存，不碰工作樹）"""
import json, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import check_goal_ledger as L

ls = (ROOT / "templates" / "exp.md").read_text(encoding="utf-8").splitlines()
s = next(i for i, l in enumerate(ls) if l.strip() == "```markdown" and ls[i + 1].strip() == "---")
e = next(i for i in range(s, len(ls)) if ls[i].strip() == "```")
card = "\n".join(ls[s + 1:e]).replace("<NN>", "99").replace("<短題>", "t").replace("<YYYY-MM-DD>", "2026-12-08")
opt_s = next(i for i, l in enumerate(ls) if l.strip() == "```markdown" and ls[i + 1].startswith("## 事前判別對照"))
opt_e = next(i for i in range(opt_s, len(ls)) if ls[i].strip() == "```")
opt = "\n".join(ls[opt_s + 1:opt_e])

assert not L._has_causal_section(card), "預設範本卡不得帶判別段"
assert L._card_lane(card)[0] == "exploratory", L._card_lane(card)   # mode: exploratory 預設 → 探索層
with_opt = card + "\n" + opt + "\n"
assert L._has_causal_section(with_opt) and L._card_lane(with_opt)[0] == "causal"

def hc(text):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "EXP-99.md"; p.write_text(text, encoding="utf-8", newline="\n")
        r = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/check_goal_ledger.py"), "hypothesis-check",
                            "--project", d, "--exp", str(p)], capture_output=True, text=True, encoding="utf-8")
        return r.returncode, r.stdout
c, o = hc(card)
assert c == 0 and "NOT_APPLICABLE" in o, (c, o)
c, o = hc(with_opt)   # 加了段卻沒假說引用 → unknown(2)
assert c == 2, (c, o)
print("OK: 預設卡 NOT_APPLICABLE/exploratory；加選用段 → causal 且 hypothesis-check exit 2（需補假說引用）")
