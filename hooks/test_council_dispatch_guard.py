"""council_dispatch_guard 自檢：事故當時的真實指令必須被擋；正常研究／council 用法必須放行。
執行：python hooks/test_council_dispatch_guard.py（案例搬自研究專案，2026-12-09 整合進 SLE）"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import council_dispatch_guard as G  # noqa: E402


def d(cmd, tool="Bash"):
    return G.decide({"tool_name": tool, "tool_input": {"command": cmd}})


COUNCIL = "python C:/sle/scripts/council.py --arm codex --policy-host claude --prompt-file C:/x/p.md --cwd C:/proj --command muse --change b4"

DENY = {
    "PowerShell 管線 Select-Object -Last": f"{COUNCIL} 2>&1 | Select-Object -Last 5",
    "放行標記不在註解裡（commit 訊息）仍擋": f"git commit -m 'council-guard:allow' ; nohup {COUNCIL} &",
    "nohup+& 派臂（事故原指令）": f"for arm in codex gemini; do nohup {COUNCIL} > a.txt 2> a.err & done; sleep 12",
    "單獨 nohup": f"nohup {COUNCIL} > a.txt 2> a.err",
    "結尾 &": f"{COUNCIL} > a.txt 2> a.err &",
    "setsid": f"setsid {COUNCIL} > a.txt",
    "Start-Process": f"powershell -Command \"Start-Process python -ArgumentList 'C:/sle/scripts/council.py --arm codex'\"",
    "管 tail": f"{COUNCIL} 2>&1 | tail -5",
    "管 head": f"{COUNCIL} | head -20",
    "全機行程名稱等待（事故原指令）": "until [ -s g3.txt ] && ! powershell -NoProfile -Command \"if (Get-CimInstance Win32_Process | Where-Object {$_.CommandLine -match 'council.py --arm codex'}) {exit 0} else {exit 1}\"; do sleep 20; done",
    "pgrep 等 codex": "while pgrep -f codex >/dev/null; do sleep 5; done",
    "無逾時等輸出檔（事故原指令二）": "until [ -s g1-muse-codex.txt ] && [ $(find g1-muse-codex.txt -mmin +0.7 | wc -l) -eq 1 ]; do sleep 20; done; wc -c g1-muse-codex.txt",
    "bash -c 內層 nohup": f"bash -c \"nohup {COUNCIL} &\"",
}
ALLOW = {
    "前景派臂（run_in_background 由工具參數決定）": f"{COUNCIL} > g1-muse-codex.txt 2> g1-muse-codex.err",
    "2>&1 重導不是背景符號": f"{COUNCIL} > a.txt 2>&1",
    "&& 串接": f"cd C:/proj && {COUNCIL} > a.txt",
    "council 自檢": "python C:/sle/scripts/council.py --self-check",
    "wait_council 帶逾時": "python C:/sle/scripts/wait_council.py --cwd C:/proj --since 60m --command muse --arms codex --timeout 1500",
    "wait_council --foreign": "python C:/sle/scripts/wait_council.py --cwd C:/proj --foreign",
    "只查行程（沒有迴圈）": "powershell -NoProfile -Command \"Get-CimInstance Win32_Process | Where-Object {$_.CommandLine -match 'council.py'}\"",
    "一般 KMC 背景工作": "nohup python run363.py run rows.jsonl out.jsonl > log 2>&1 &",
    "等學校主機旗標（單引號 ssh，無 codex）": "ssh ubuntu@h 'until [ -f GO_x_DONE ]; do sleep 15; done; cat GO_x_DONE'",
    "本機等旗標檔（無臂名稱）": "until [ -f GO_x_DONE ]; do sleep 15; done",
    "有逾時的迴圈": "end=$((SECONDS+600)); until [ -s g.txt ] || [ $SECONDS -ge $end ]; do sleep 10; done  # codex",
    "heredoc 內提到 nohup 與 council.py &": "cat > note.md <<'E'\n不要寫 nohup python council.py --arm codex &\nE\ngit add note.md",
    "commit 訊息提到": "git commit -m \"文件：說明 nohup council.py & 為何被擋\"",
    "放行標記": f"nohup {COUNCIL} & # council-guard:allow: 測試用",
    "grep council.py 接 head（讀它不是執行它）": "grep -n dispatch_start scripts/council.py scripts/council_arms.py | head -20",
    "cat council.py 接 tail": "cat C:/sle/scripts/council.py | tail -50",
    "git 查 council.py 並背景符號之外": "git log --oneline -3 -- scripts/council.py | head -3",
    "多個 .py 檔名一起 grep 接 head（.py 的 py 不是直譯器）": "grep -n x council_shared.py council_arms.py council.py | head -30",
    "council 自檢可接 tail": "python scripts/council.py --self-check 2>&1 | tail -3",
    "council --quota 可接 head": "python C:/sle/scripts/council.py --quota | head -20",
    "council 派發（導向檔）之後另一段用 head 看輸出": "python C:/sle/scripts/council.py --arm codex --prompt-file p.md > o.txt 2> e.txt; cat o.txt | head -c 300",
    "先等 KMC（pgrep 與臂名稱不在同一迴圈）再派臂": f"while pgrep -f kmc; do sleep 30; done; {COUNCIL} > o 2> e",
    "迴圈用 wait_council 輪詢": "until python C:/sle/scripts/wait_council.py --cwd C:/x --since 10m; do sleep 5; done",
    "超長指令 fail-open": "echo " + "a " * 11000 + f"; nohup {COUNCIL} &",
    "PowerShell 呼叫運算子 & 不是背景化": "powershell -Command \"& python C:/sle/scripts/council.py --arm codex --prompt-file p.md > o.txt\"",
    "別的 .py 腳本把 council.py 當參數再接 tail": "python scripts/review_pin.py pin --out f --scope scripts/council.py scripts/wait_council.py 2>&1 | tail -6",
    "非 Bash 工具": None,
}


def main() -> int:
    bad = 0
    for tool, key in (("exec_command", "cmd"), ("shell", "CommandLine")):
        assert G.decide({"tool_name": tool, "tool_input": {key: next(iter(DENY.values()))}})
    for k, c in DENY.items():
        r = d(c)
        if not r:
            print("應擋卻放行：", k); bad += 1
    for k, c in ALLOW.items():
        r = d(c) if c is not None else d("nohup council.py &", tool="Read")
        if r:
            print("應放行卻被擋：", k, "→", r[:40]); bad += 1
    # fail-safe：壞輸入不炸
    assert G.decide({}) is None and G.decide({"tool_name": "Bash", "tool_input": {}}) is None
    print(f"council_dispatch_guard 自檢：擋 {len(DENY)} 例、放行 {len(ALLOW)} 例，錯 {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
