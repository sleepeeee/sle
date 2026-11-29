"""接收宿主支援紀錄的產生者（資格四維的第三維；規格在 sle_speace 的 research-qualification-producers）。

為什麼要有這個檔案：`check_goal_ledger.py contract-check` 判「接收宿主支援」那一維時只讀一份 JSON。
在那之前任何人都能自己寫一份說「支援」，讀取端查得出格式對不對，查不出有沒有人真的驗過。
本檔把產生者收在一個地方：**只有四個宿主的 L1（逐檔 hash）與 L2（本地載入）真的跑過、
而且安裝處那份契約檔與被驗 commit 逐位元組相同，才寫得出紀錄**。驗不過就不寫，也不刪舊檔。

邊界（照 change 的 design.md §2／§3）：
  - 支援紀錄（`~/.sle/qualification/support/`）：本檔寫。代理用宿主工具寫不進去，見
    `hooks/pre_tool_use_qualification_guard.py`。
  - 授權紀錄（`~/.sle/qualification/grants/`）：只由使用者手簽，本檔只印位置、永不寫它。
  - 讀取端一律由 `check_goal_ledger.py contract-check` 現算；本檔不判狀態、不執行 `verify_command`。

上限（誠實記帳，不是漏掉）：七個欄位仍是寫的人自己填，`verify_command` 從不執行，真正的支點是
「L1∧L2 不過就寫不出來」與「誰能寫那個目錄」；那個守門擋得住宿主工具的寫檔呼叫，擋不住 shell 重定向。
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import release as R
import release_verify as RV

QUAL_ROOT = Path.home() / ".sle" / "qualification"   # 一個地方放兩類紀錄，hook 守的就是這整顆
SUPPORT_DIRNAME = "support"
GRANTS_DIRNAME = "grants"                              # 使用者手簽區：本檔只讀不寫
SUPPORT_TTL_DAYS = 14                                  # 安裝處會被升級與改快取，支援紀錄不能永生
CONTRACT_REL = "skills/research-run/references/scientific-hypothesis-lifecycle-v1.md"


def contract_bytes(cwd: Path, commit: str) -> bytes | None:
    """被驗 commit 裡那份隨版契約的位元組；None＝這個 commit 根本沒有契約檔，後面什麼都不必查。"""
    return R.git_bytes("show", f"{commit}:{CONTRACT_REL}", cwd=cwd)


def qual_root(qual_dir: Path | None = None) -> Path:
    return qual_dir or QUAL_ROOT


def support_path(host: str, qual_dir: Path | None = None) -> Path:
    return qual_root(qual_dir) / SUPPORT_DIRNAME / f"support-{host}.json"


def grants_dir(qual_dir: Path | None = None) -> Path:
    return qual_root(qual_dir) / GRANTS_DIRNAME


def record_support(cwd: Path, version: str, commit: str, hosts: list[str], results: dict,
                   home: Path, local: Path, qual_dir: Path | None = None) -> dict:
    """把「這次真的驗過這個宿主」記成一份 JSON；條件不成立就回 not_written 並講卡在哪一步。

    results 是 `release_verify.run_verify` 的輸出（本函數不自己跑核驗，避免重複掃一次 git）。
    不刪舊檔：舊紀錄留在原位會被判 expired／incompatible，比蓋成空白好查。
    """
    import check_goal_ledger as cgl  # 契約 id／version 的正本在讀取端，這裡不再寫一份

    want = contract_bytes(cwd, commit)
    if want is None:
        return {h: {"status": "not_written", "why": f"{commit[:7]} 裡找不到 {CONTRACT_REL}"} for h in hosts}
    roots = RV.host_roots(version, home, local)
    now = datetime.now(timezone.utc)
    out: dict = {}
    for h in hosts:
        r = results.get(h, {})
        inst, loaded = r.get("installed", {}), r.get("loaded", {})
        if inst.get("status") != "ok" or loaded.get("status") != "ok":
            out[h] = {"status": "not_written", "why": f"L1={inst.get('status')} L2={loaded.get('status')}"}
            continue
        installed_file = roots[h] / CONTRACT_REL
        got = installed_file.read_bytes() if installed_file.is_file() else None
        if got is None:
            out[h] = {"status": "not_written", "why": f"安裝處沒有 {CONTRACT_REL}"}
            continue
        if got != want:
            out[h] = {"status": "not_written", "why": "安裝處那份契約與被驗 commit 的位元組不同"}
            continue
        rec = {"host": h,
               "contract_id": cgl._PROTOTYPE_CONTRACT_ID,
               "contract_version": cgl._PROTOTYPE_VERSION,
               "file": installed_file.as_posix(),
               "file_sha256": RV.sha(got),
               "verify_command": f'python -B "{(R.ROOT / "scripts" / "release.py").as_posix()}" verify --level all --host {h}',
               "verified_at": now.isoformat(),
               "expires_at": (now + timedelta(days=SUPPORT_TTL_DAYS)).isoformat()}
        p = support_path(h, qual_dir)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, p)  # 原子換檔：中途斷掉不會留半截 JSON 讓讀取端判 unknown
        out[h] = {"status": "ok", "file": p.as_posix(), "expires_at": rec["expires_at"]}
    return out


def write(cwd: Path, commit: str, hosts: list[str] | None = None, home: Path | None = None,
          local: Path | None = None, qual_dir: Path | None = None) -> dict:
    """跑一次全量部署核驗（L1＋L2，免費、不連網、不跑 L3），通過的宿主才寫支援紀錄。"""
    hosts = list(hosts or RV.HOSTS)
    if contract_bytes(cwd, commit) is None:
        # 先花一次 git 問有沒有契約檔：沒有就別去掃四個安裝根（release 的 self-check 用暫存 repo 跑 land，
        # 那些 repo 沒有這個檔，先問一次省掉近百次 git 子行程）。
        return {h: {"status": "not_written", "why": f"{commit[:7]} 裡找不到 {CONTRACT_REL}"} for h in hosts}
    home = home or Path.home()
    local = local or Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
    version = R.read_json(R.VERSIONED[0], cwd, commit)["version"]
    res = RV.run_verify(cwd, "all", hosts, False, home, local, record=False)
    return record_support(cwd, version, commit, hosts, res, home, local, qual_dir)


def readback_hint(host: str, qual_dir: Path | None = None) -> str:
    """給使用者一條能把這維真的核起來的命令（缺件時輸出要講得出補法，不能只講缺）。"""
    import check_goal_ledger as cgl  # id／version 的正本在讀取端，這邊不留第二份副本（副本會漂）

    p = support_path(host, qual_dir)
    ledger = (Path(__file__).resolve().parent / "check_goal_ledger.py").as_posix()
    contract = (R.ROOT / CONTRACT_REL).as_posix()
    return (f'python -B "{ledger}" contract-check --contract "{contract}" '
            f'--contract-id {cgl._PROTOTYPE_CONTRACT_ID} --version {cgl._PROTOTYPE_VERSION} '
            f'--source-repo "{R.ROOT.as_posix()}" --from-pin --host {host} --support-record "{p}"')


def main(argv: list[str]) -> int:
    if argv and argv[0] == "--self-check":
        return self_check()
    hosts, qual_dir = None, None
    if "--hosts" in argv:
        hosts = [h for h in argv[argv.index("--hosts") + 1].split(",") if h]
        bad = [h for h in hosts if h not in RV.HOSTS]
        if bad:
            print(f"[qualification] 不認識的宿主 {bad}；可用：{list(RV.HOSTS)}", file=sys.stderr)
            return 2
    if "--qual-dir" in argv:
        qual_dir = Path(argv[argv.index("--qual-dir") + 1])
    commit = R.git("rev-parse", "HEAD", cwd=R.ROOT).stdout.strip()
    out = write(R.ROOT, commit, hosts, qual_dir=qual_dir)
    for h, v in out.items():
        print(f"[qualification] {h}: {v['status']}"
              + (f" → {v['file']}（效期到 {v['expires_at'][:10]}）" if v["status"] == "ok"
                 else f"（{v['why']}；保持缺件，補法：{readback_hint(h, qual_dir)}）"))
    return 0 if any(v["status"] == "ok" for v in out.values()) else 1


def self_check() -> int:
    """兩個方向都驗：合法綠燈路徑必須寫得出來且讀取端判 ok；三種「其實沒驗過」必須一個字都不寫。"""
    import inspect
    import tempfile

    import check_goal_ledger as cgl

    # 本檔靠 record=False 叫核驗別自己落盤；他線改掉這個參數時，這裡先紅，不要等 land 的時候才靜默失敗
    assert "record" in inspect.signature(RV.run_verify).parameters, \
        "release_verify.run_verify 沒有 record 參數——本檔的 write() 會 TypeError，支援維永遠寫不出來"
    version, commit = "9.9.9-selfcheck", "HEAD"
    want = R.git_bytes("show", f"{commit}:{CONTRACT_REL}", cwd=R.ROOT)
    assert want is not None, f"HEAD 裡找不到隨版契約 {CONTRACT_REL}——本 self-check 的前提不見了"
    home, local = Path("home"), Path("local")
    good = {"installed": {"status": "ok"}, "loaded": {"status": "ok"}}
    with tempfile.TemporaryDirectory() as td:
        tmp, qual = Path(td) / "q", Path(td) / "qual"
        def install(host: str, data: bytes | None) -> Path:
            f = RV.host_roots(version, tmp / home, tmp / local)[host] / CONTRACT_REL
            f.parent.mkdir(parents=True, exist_ok=True)
            if data is not None:
                f.write_bytes(data)
            return f

        # ① 合法路徑：L1∧L2 過、位元組相符 → 寫得出來，而且讀取端逐欄重算判 ok（產生與消費必須對得上）
        install("claude", want)
        res = record_support(R.ROOT, version, commit, ["claude"], {"claude": good}, tmp / home, tmp / local, qual)
        assert res["claude"]["status"] == "ok", res
        rec = json.loads(support_path("claude", qual).read_text(encoding="utf-8"))
        assert {rec["contract_id"], rec["contract_version"]} == {cgl._PROTOTYPE_CONTRACT_ID, cgl._PROTOTYPE_VERSION}, rec
        assert rec["host"] == "claude" and rec["file_sha256"] == RV.sha(want), rec
        assert "verify --level all --host claude" in rec["verify_command"], rec
        assert datetime.fromisoformat(rec["expires_at"]) > datetime.now(timezone.utc), rec
        own_copy = tmp / "contract-copy.md"
        own_copy.write_bytes(want)  # 讀取端拿它自己這份契約比內容，路徑不同不影響
        st, why = cgl._qualification(support_path("claude", qual), "receiver_support",
                                     contract_id=cgl._PROTOTYPE_CONTRACT_ID, version=cgl._PROTOTYPE_VERSION,
                                     host="claude", contract_path=own_copy)
        assert st == "ok", (st, why)
        hint = readback_hint("claude", qual)  # 補法要真的能把剛剛那份讀成 ok，不能只講缺件
        assert f'--contract-id {cgl._PROTOTYPE_CONTRACT_ID}' in hint \
            and f'--version {cgl._PROTOTYPE_VERSION}' in hint, hint
        # 路徑比正斜線還是反斜線都行（這條是要貼進 PowerShell 的），所以比正規化後的同一個檔案
        assert os.path.normpath(hint.split('--support-record "')[1].split('"')[0]) \
            == os.path.normpath(support_path("claude", qual)), hint
        # ② L1 不過（安裝副本跟來源不一致）→ 不寫，而且既有的舊檔一個位元組都不動、也不被刪
        old = support_path("codex", qual)
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_text('{"host":"codex","note":"舊紀錄"}', encoding="utf-8")
        before = old.read_bytes()
        install("codex", want)
        res = record_support(R.ROOT, version, commit, ["codex"],
                             {"codex": {"installed": {"status": "fail", "diff": ["x.md"]}, "loaded": {"status": "ok"}}},
                             tmp / home, tmp / local, qual)
        assert res["codex"]["status"] == "not_written" and "L1=fail" in res["codex"]["why"], res
        assert old.read_bytes() == before, "驗不過卻動了舊紀錄"
        # ③ 裝的地方被動過（契約位元組不同）→ 不寫
        install("agy", want + b"\r\n# tampered")
        res = record_support(R.ROOT, version, commit, ["agy"], {"agy": good}, tmp / home, tmp / local, qual)
        assert res["agy"]["status"] == "not_written" and "位元組不同" in res["agy"]["why"], res
        assert not support_path("agy", qual).exists()
        # ④ 只跑過 L1（沒查載入）→ 不算通過，不寫
        install("gemini", want)
        res = record_support(R.ROOT, version, commit, ["gemini"], {"gemini": {"installed": {"status": "ok"}}},
                             tmp / home, tmp / local, qual)
        assert res["gemini"]["status"] == "not_written" and "L2=None" in res["gemini"]["why"], res
        assert not support_path("gemini", qual).exists()
        # ⑤ commit 裡沒有契約檔 → 四家全不寫（不能靠「沒有基準就跳過比對」放行）
        res = record_support(R.ROOT, version, "0" * 40, ["claude"], {"claude": good}, tmp / home, tmp / local, qual)
        assert res["claude"]["status"] == "not_written" and CONTRACT_REL in res["claude"]["why"], res
    print("qualification_records self-check：全部情境通過")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
